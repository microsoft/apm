"""#5828: packages from a repository with Git LFS files install for git-lfs users.

A user who ran ``git lfs install`` has ``filter.lfs.required=true``. APM's
caches hold no LFS objects, so before the fix every checkout of such a
repository ran the smudge filter against an LFS store that does not exist:
fetching the marketplace catalog and resolving the plugin ref both failed
with a bare ``git fetch failed``. The loopback HTTPS Git server here has no LFS
API, exactly like an unreachable LFS store; it records every request, so the
cell also proves that no LFS download is attempted.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from apm_cli.core.remediation import LFS_POINTER_NOT_FETCHED
from apm_cli.core.tls_trust import configure_process_tls_trust
from tests.integration.test_marketplace_generic_https_credential_lifecycle import (
    _configure_git_https_fixture,
    _git_exec_path,
    _real_git,
    _write_tls_certificate,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_http_server import LocalGitHttpServerFactory
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-INV-I7"),
    pytest.mark.promise("P-OWN-marketplace-catalog-origin"),
]

_OID = "a" * 64
_POINTER = f"version https://git-lfs.github.com/spec/v1\noid sha256:{_OID}\nsize 2371213\n"
_LFS_FILTER = (
    ("filter.lfs.clean", "git-lfs clean -- %f"),
    ("filter.lfs.smudge", "git-lfs smudge -- %f"),
    ("filter.lfs.process", "git-lfs filter-process"),
    ("filter.lfs.required", "true"),
)


def _install_user_lfs_filter(git: Path, config_paths: tuple[Path, ...]) -> None:
    """Write what ``git lfs install`` writes to the user's global config."""
    for config_path in config_paths:
        for key, value in _LFS_FILTER:
            subprocess.run(
                (str(git), "config", "--file", str(config_path), key, value),
                check=True,
                capture_output=True,
                text=True,
            )


def test_marketplace_plugin_with_lfs_files_installs_and_reports_pointers(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    if (
        shutil.which("git-lfs") is None
        and subprocess.run(("git", "lfs", "version"), capture_output=True, check=False).returncode
    ):
        pytest.skip("git-lfs is required to reproduce a git-lfs user's config")
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=os.environ)
    real_git = _real_git()
    environment = isolated.subprocess_env()
    environment["GIT_EXEC_PATH"] = os.environ.get("GIT_EXEC_PATH") or _git_exec_path(real_git)
    environment["GIT_ALLOW_PROTOCOL"] = "file:http:https"
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        environment.pop(name, None)
    environment["NO_PROXY"] = "127.0.0.1"

    repositories = LocalGitRepositoryFactory(isolated.repository_root / "acme", env=environment)
    repository = repositories.create("agent-resources")
    skill = repository.worktree / "skills" / "slides"
    (skill / "assets").mkdir(parents=True)
    (repository.worktree / ".gitattributes").write_text(
        "skills/slides/assets/** filter=lfs diff=lfs merge=lfs -text\n", encoding="ascii"
    )
    (skill / "SKILL.md").write_text(
        "---\nname: slides\ndescription: Build slides\n---\n# Slides\n", encoding="ascii"
    )
    (skill / "assets" / "template.pptx").write_text(_POINTER, encoding="ascii", newline="\n")
    server_factory = LocalGitHttpServerFactory(
        isolated.repository_root, real_git=real_git, env=environment
    )
    certificate, key = _write_tls_certificate(isolated.root)
    configure_process_tls_trust()
    with server_factory.start(
        (repository,), password="unused", certfile=certificate, keyfile=key
    ) as server:
        remote_url = server.remote_url(repository)
        (repository.worktree / "marketplace.json").write_text(
            json.dumps(
                {
                    "name": "acme",
                    "owner": {"name": "acme"},
                    "plugins": [
                        {
                            "name": "slides",
                            "version": "0.1.0",
                            "description": "slides",
                            "source": {
                                "source": "git-subdir",
                                "url": remote_url,
                                "path": "skills/slides",
                                "ref": "main",
                            },
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        repositories.commit(repository, message="seed")
        # Dumb HTTP serves refs from info/refs: refresh it after the late commit.
        subprocess.run(
            (str(real_git), "--git-dir", str(repository.origin), "update-server-info"),
            check=True,
            capture_output=True,
            env=environment,
        )
        global_configs = (Path(environment["GIT_CONFIG_GLOBAL"]), isolated.home / ".gitconfig")
        _configure_git_https_fixture(
            real_git, remote_base_url=server.proxy_url, config_paths=global_configs
        )
        _install_user_lfs_filter(real_git, global_configs)
        (isolated.work_root / "apm.yml").write_text(
            "name: consumer\nversion: 0.0.1\ntargets: [copilot]\n", encoding="utf-8"
        )
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        add = runner.run(
            ("marketplace", "add", remote_url, "--name", "acme"),
            scenario_id="lfs-marketplace",
            cwd=isolated.work_root,
            env=environment,
        )
        install = runner.run(
            ("install", "slides@acme"),
            scenario_id="lfs-marketplace",
            cwd=isolated.work_root,
            env=environment,
        )
        requests = server.observations

    assert add.returncode == 0, f"stdout={add.stdout!r}\nstderr={add.stderr!r}"
    assert install.returncode == 0, f"stdout={install.stdout!r}\nstderr={install.stderr!r}"
    assert not [r.path for r in requests if "/info/lfs" in r.path], requests
    installed = list(isolated.work_root.rglob("template.pptx"))
    assert installed, "the skill asset must be installed"
    output = install.stdout + install.stderr
    assert output.count("assets/template.pptx is a Git LFS pointer") == 1, output
    assert LFS_POINTER_NOT_FETCHED.sentence() in output
    output.encode("ascii")
