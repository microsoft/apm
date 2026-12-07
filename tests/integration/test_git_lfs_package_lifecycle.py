"""#5828: packages from a repository with Git LFS files install for git-lfs users.

A user who ran ``git lfs install`` has ``filter.lfs.required=true``. APM's
caches hold no LFS objects, so before the fix every checkout of such a
repository ran the smudge filter: fetching the marketplace catalog and resolving
the plugin ref both failed with a bare ``git fetch failed``. Now checkouts keep
LFS inert, and install hydrates each LFS file from the dependency's HTTPS origin
(verified against the pointer's oid and size) or keeps the pointer and says so.

The loopback HTTPS server serves dumb Git plus the LFS batch API and records
every request with its Authorization header; a second server stands in for
another host.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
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
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_lfs_server import (
    LfsObservation,
    LfsServerState,
    basic_authorization,
    lfs_git_server,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-INV-I7"),
    pytest.mark.promise("P-OWN-marketplace-catalog-origin"),
]

_CONTENT = bytes(range(256)) * 37
_OID = hashlib.sha256(_CONTENT).hexdigest()
_USER = "x-access-token"
_PASSWORD = "fixture-lfs-password"
_ORIGIN_HOST = [""]  # the origin's host:port, as the credential helper sees it
_LFS_FILTER = (
    ("filter.lfs.clean", "git-lfs clean -- %f"),
    ("filter.lfs.smudge", "git-lfs smudge -- %f"),
    ("filter.lfs.process", "git-lfs filter-process"),
    ("filter.lfs.required", "true"),
)


def _pointer(oid: str = _OID, size: int = len(_CONTENT)) -> str:
    return f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {size}\n"


@dataclass(frozen=True)
class _Outcome:
    add: CommandResult
    install: CommandResult
    catalog_requests: tuple[LfsObservation, ...]
    origin: tuple[LfsObservation, ...]
    other: tuple[LfsObservation, ...]
    deployed: tuple[bytes, ...]
    then: object = None
    helper_hosts: tuple[str, ...] = ()

    @property
    def output(self) -> str:
        return self.install.stdout + self.install.stderr


def _git(git: Path, env: dict[str, str], *args: str) -> None:
    subprocess.run((str(git), *args), check=True, capture_output=True, env=env)


def _run(
    tmp_path: Path,
    apm_binary_path: Path,
    *,
    mode: str = "serve",
    pointer: str | None = None,
    lfsconfig_to_other: bool = False,
    href_to_other: bool = False,
    redirect_to_other: bool = False,
    private: bool = False,
    lfs_private: bool = False,
    other_private: bool = False,
    then: Callable[..., object] | None = None,
) -> _Outcome:
    if (
        shutil.which("git-lfs") is None
        and subprocess.run(("git", "lfs", "version"), capture_output=True, check=False).returncode
    ):
        pytest.skip("git-lfs is required for a git-lfs user's world")
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=os.environ)
    git = _real_git()
    env = isolated.subprocess_env()
    env["GIT_EXEC_PATH"] = os.environ.get("GIT_EXEC_PATH") or _git_exec_path(git)
    env["GIT_ALLOW_PROTOCOL"] = "file:http:https"
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        env.pop(name, None)
    env["NO_PROXY"] = "127.0.0.1"
    repositories = LocalGitRepositoryFactory(isolated.repository_root / "acme", env=env)
    repository = repositories.create("agent-resources")
    skill = repository.worktree / "skills" / "slides"
    (skill / "assets").mkdir(parents=True)
    (repository.worktree / ".gitattributes").write_text(
        "skills/slides/assets/** filter=lfs diff=lfs merge=lfs -text\n", encoding="ascii"
    )
    (skill / "SKILL.md").write_text(
        "---\nname: slides\ndescription: Build slides\n---\n# Slides\n", encoding="ascii"
    )
    (skill / "assets" / "template.pptx").write_text(
        pointer or _pointer(), encoding="ascii", newline="\n"
    )
    certificate, key = _write_tls_certificate(isolated.root)
    configure_process_tls_trust()
    origin_state = LfsServerState(objects={_OID: _CONTENT}, mode=mode)
    other_state = LfsServerState(objects={_OID: _CONTENT})
    if private:
        # The Git repository is private; its LFS endpoint challenges only when lfs_private.
        origin_state.private_prefixes = tuple(
            f"acme/agent-resources.git/{part}" for part in ("info/refs", "HEAD", "objects/")
        )
        origin_state.expected_authorization = basic_authorization(_USER, _PASSWORD)
    if lfs_private:
        origin_state.private_prefixes += ("acme/agent-resources.git/info/lfs",)
    if other_private:
        other_state.private_prefixes = ("acme/",)
        other_state.expected_authorization = basic_authorization(_USER, _PASSWORD)
    root = isolated.repository_root
    helper_log = isolated.root / "helper-hosts.log"
    helper = isolated.root / "helper.py"
    # Logs the host it is asked for (path baked in) and answers with the sentinel.
    helper.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if sys.argv[-1] == 'get':\n"
        "    host = next((l[5:].strip() for l in sys.stdin if l.startswith('host=')), '')\n"
        f"    open({str(helper_log)!r}, 'a').write(host + '\\n')\n"
        f"    print('username={_USER}')\n"
        f"    print('password={_PASSWORD}')\n",
        encoding="ascii",
        newline="\n",
    )
    helper.chmod(0o755)
    with (
        lfs_git_server(root, origin_state, certfile=certificate, keyfile=key) as origin,
        lfs_git_server(
            root, other_state, certfile=certificate, keyfile=key, host="localhost"
        ) as other,
    ):
        remote_url = f"{origin.base_url}/acme/agent-resources.git"
        _ORIGIN_HOST[0] = origin.base_url.removeprefix("https://")
        if href_to_other:
            origin_state.href_base = other.base_url
        if redirect_to_other:
            origin_state.redirect_to = other.base_url
        if lfsconfig_to_other:
            (repository.worktree / ".lfsconfig").write_text(
                f'[lfs]\n\turl = "{other.base_url}/acme/agent-resources.git/info/lfs"\n',
                encoding="ascii",
            )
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
        _git(git, env, "--git-dir", str(repository.origin), "update-server-info")
        configs = (Path(env["GIT_CONFIG_GLOBAL"]), isolated.home / ".gitconfig")
        for base in (origin.base_url, other.base_url):
            _configure_git_https_fixture(git, remote_base_url=base, config_paths=configs)
        for config in configs:
            for name, value in _LFS_FILTER:
                _git(git, env, "config", "--file", str(config), name, value)
            if private:
                _git(git, env, "config", "--file", str(config), "credential.helper", "")
                _git(
                    git,
                    env,
                    "config",
                    "--file",
                    str(config),
                    "--add",
                    "credential.helper",
                    f"!{helper.as_posix()}",
                )
        (isolated.work_root / "apm.yml").write_text(
            "name: consumer\nversion: 0.0.1\ntargets: [copilot]\n", encoding="utf-8"
        )
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        add = runner.run(
            ("marketplace", "add", remote_url, "--name", "acme"),
            scenario_id="lfs",
            cwd=isolated.work_root,
            env=env,
        )
        with origin_state.lock:
            catalog_requests = tuple(origin_state.observations)
        install = runner.run(
            ("install", "slides@acme"), scenario_id="lfs", cwd=isolated.work_root, env=env
        )
        after = then(runner, env, isolated, origin_state) if then else None
    deployed = tuple(
        path.read_bytes() for path in sorted(isolated.work_root.rglob("template.pptx"))
    )
    return _Outcome(
        add,
        install,
        catalog_requests,
        tuple(origin_state.observations),
        tuple(other_state.observations),
        deployed,
        after,
        tuple(helper_log.read_text().split()) if helper_log.exists() else (),
    )


def _batch_posts(observations: tuple[LfsObservation, ...]) -> list[LfsObservation]:
    return [o for o in observations if o.method == "POST" and o.path.endswith("/objects/batch")]


def _assert_installed(outcome: _Outcome) -> None:
    assert outcome.add.returncode == 0, (outcome.add.stdout, outcome.add.stderr)
    assert outcome.install.returncode == 0, (outcome.install.stdout, outcome.install.stderr)
    assert not [o for o in outcome.catalog_requests if "/info/lfs" in o.path]
    assert outcome.deployed, "the skill asset must be installed (apm_modules and target)"
    outcome.output.encode("ascii")


def _assert_pointer_kept(outcome: _Outcome, reason: str) -> None:
    _assert_installed(outcome)
    assert all(data.startswith(b"version https://git-lfs") for data in outcome.deployed)
    assert outcome.output.count("assets/template.pptx is a Git LFS pointer") == 1, outcome.output
    assert reason in outcome.output, outcome.output
    assert LFS_POINTER_NOT_FETCHED.sentence() in outcome.output


def test_lfs_content_is_hydrated_from_the_origin(tmp_path: Path, apm_binary_path: Path) -> None:
    outcome = _run(tmp_path, apm_binary_path)

    _assert_installed(outcome)
    assert outcome.deployed and all(data == _CONTENT for data in outcome.deployed)
    assert "Git LFS pointer" not in outcome.output
    assert len(_batch_posts(outcome.origin)) == 1, outcome.origin
    assert not outcome.other


def test_bc1_helper_only_lfs_store_is_hydrated_through_the_scoped_helper(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """BC1: an origin only the user's helper opens hydrates; the helper sees only it."""
    outcome = _run(tmp_path, apm_binary_path, private=True, lfs_private=True)

    _assert_installed(outcome)
    assert all(data == _CONTENT for data in outcome.deployed)
    assert any(o.authorization for o in _batch_posts(outcome.origin))
    assert outcome.helper_hosts and set(outcome.helper_hosts) == {_ORIGIN_HOST[0]}


def test_bc3_download_href_on_another_host_gets_no_credential(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """BC3/B-4: no helper query and no APM Authorization for the href host."""
    outcome = _run(tmp_path, apm_binary_path, private=True, lfs_private=True, href_to_other=True)

    _assert_installed(outcome)
    assert all(data == _CONTENT for data in outcome.deployed)
    assert outcome.other and not any(o.authorization for o in outcome.other)
    assert set(outcome.helper_hosts) == {_ORIGIN_HOST[0]}


def test_bc5_lfsconfig_cannot_move_the_lfs_endpoint(tmp_path: Path, apm_binary_path: Path) -> None:
    """BC5/L1: a .lfsconfig naming another host gets zero requests and no helper query."""
    outcome = _run(
        tmp_path, apm_binary_path, lfsconfig_to_other=True, private=True, lfs_private=True
    )

    _assert_installed(outcome)
    assert all(data == _CONTENT for data in outcome.deployed)
    assert outcome.other == ()
    assert set(outcome.helper_hosts) == {_ORIGIN_HOST[0]}


def test_throttled_lfs_endpoint_keeps_the_pointer(tmp_path: Path, apm_binary_path: Path) -> None:
    """C3: a throttle sends no credential; the pointer stays and is reported."""
    outcome = _run(tmp_path, apm_binary_path, mode="throttle", private=False)

    _assert_pointer_kept(outcome, "could not be fetched")
    assert not any(o.authorization for o in outcome.origin)


def test_bc2_off_origin_redirect_gets_no_credential(tmp_path: Path, apm_binary_path: Path) -> None:
    """BC2/L3: a 302 from the LFS API to another host: no Authorization, no helper query."""
    outcome = _run(
        tmp_path,
        apm_binary_path,
        mode="redirect",
        redirect_to_other=True,
        private=True,
        lfs_private=True,
        other_private=True,
    )

    _assert_pointer_kept(outcome, "could not be fetched")
    assert not any(o.authorization for o in outcome.other)
    assert set(outcome.helper_hosts) <= {_ORIGIN_HOST[0]}


def test_missing_lfs_object_keeps_the_pointer(tmp_path: Path, apm_binary_path: Path) -> None:
    outcome = _run(tmp_path, apm_binary_path, mode="missing")

    _assert_pointer_kept(outcome, "could not be fetched")


def test_over_limit_object_is_never_requested(tmp_path: Path, apm_binary_path: Path) -> None:
    """C4/L6: the size cap is checked before any LFS request."""
    outcome = _run(tmp_path, apm_binary_path, pointer=_pointer(size=4 * 1024**3))

    _assert_pointer_kept(outcome, "exceeds APM's download size limit")
    assert _batch_posts(outcome.origin) == []


def _lock_rows(work_root: Path) -> list[tuple[object, object]]:
    import yaml

    lock = yaml.safe_load((work_root / "apm.lock.yaml").read_text(encoding="utf-8"))
    return [
        (row.get("content_hash"), row.get("deployed_file_hashes"))
        for row in lock.get("dependencies") or []
    ]


def _reinstall_without_lfs_content(runner, env, isolated, origin_state) -> dict:
    """Same lock, LFS content now unavailable: frozen install and audit must agree."""
    rows = _lock_rows(isolated.work_root)
    hydrated = [p.read_bytes() for p in isolated.work_root.rglob("template.pptx")]
    lock_bytes = (isolated.work_root / "apm.lock.yaml").read_bytes()
    with_lfs_audit = runner.run(
        ("audit", "--ci"), scenario_id="lfs", cwd=isolated.work_root, env=env
    )
    origin_state.objects.clear()
    shutil.rmtree(isolated.work_root / "apm_modules")
    for deployed in list(isolated.work_root.rglob("template.pptx")):
        deployed.unlink()
    shutil.rmtree(isolated.root / "cache", ignore_errors=True)
    frozen = runner.run(("install", "--frozen"), scenario_id="lfs", cwd=isolated.work_root, env=env)
    audit = runner.run(("audit", "--ci"), scenario_id="lfs", cwd=isolated.work_root, env=env)
    return {
        "rows": rows,
        "hydrated": hydrated,
        "with_lfs_audit": with_lfs_audit,
        "frozen": frozen,
        "audit": audit,
        "lock_unchanged": (isolated.work_root / "apm.lock.yaml").read_bytes() == lock_bytes,
        "deployed": [p.read_bytes() for p in isolated.work_root.rglob("template.pptx")],
    }


def test_the_same_lock_verifies_with_and_without_lfs_content(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """C2: hashes are canonical (pointer form), so frozen and audit agree on both."""
    outcome = _run(tmp_path, apm_binary_path, then=_reinstall_without_lfs_content)
    after = outcome.then

    assert outcome.install.returncode == 0, (outcome.install.stdout, outcome.install.stderr)
    assert after["hydrated"] and all(data == _CONTENT for data in after["hydrated"])
    assert after["with_lfs_audit"].returncode == 0, after["with_lfs_audit"].stdout
    frozen = after["frozen"]
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    assert after["lock_unchanged"]
    assert after["deployed"] and all(
        d.startswith(b"version https://git-lfs") for d in after["deployed"]
    )
    assert (frozen.stdout + frozen.stderr).count("is a Git LFS pointer") == 1
    assert after["audit"].returncode == 0, (after["audit"].stdout, after["audit"].stderr)


_EVIL = b"swapped content" * 9


def _forge_sidecar(runner, env, isolated, origin_state) -> object:
    """Swap the hydrated bytes and forge every sidecar entry to vouch for them."""
    for path in isolated.work_root.rglob("template.pptx"):
        path.write_bytes(_EVIL)
    for sidecar in (isolated.work_root / "apm_modules").rglob(".apm-lfs.json"):
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        for entry in data["objects"].values():
            entry.update(oid=hashlib.sha256(_EVIL).hexdigest(), size=len(_EVIL))
        sidecar.write_text(json.dumps(data), encoding="utf-8")
    return runner.run(("audit", "--ci"), scenario_id="lfs", cwd=isolated.work_root, env=env)


def test_forged_lfs_sidecar_fails_audit(tmp_path: Path, apm_binary_path: Path) -> None:
    """L8: a sidecar forged to vouch for swapped content cannot hide the swap."""
    outcome = _run(tmp_path, apm_binary_path, then=_forge_sidecar)

    _assert_installed(outcome)
    assert outcome.then.returncode != 0, (outcome.then.stdout, outcome.then.stderr)
    assert "template.pptx" in outcome.then.stdout + outcome.then.stderr
