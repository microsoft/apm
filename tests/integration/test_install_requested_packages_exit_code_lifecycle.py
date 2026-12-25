"""APMLifecycle: ``apm install`` exits 0 only when every requested package is in place (#7762).

PROMISE: P-LAW-outcome.status_matches_state -- exit 1 on "any reported install
error"; the one mixed result that exits 0 is an Agent Plugin skipped by target
exclusion while another package deploys
(source: docs/src/content/docs/reference/cli/install.md, Exit codes)
CELL: OP=install SRC=local|git-ssh PRIM=skill SCOPE=project|user TGT=claude
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.agent_plugins.constants import PLUGIN_SCHEMA_ID
from tests.lifecycle.known import KnownFailure
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_NOTHING_DEPLOYED = KnownFailure(
    "#7677", "a fetched sibling that deploys nothing counts", r"expected exit 1, got 0"
)
_CODEX_ONLY = "https://git.example.com/acme/codex-only"


@dataclass(frozen=True)
class Outcome:
    """What the first requested package does, and what the install must then report."""

    first: str
    exit_code: int
    message: str
    sibling: str = "good"
    # What the ssh stub prints before it fails; only these rows allow the ssh transport.
    ssh_error: str = ""


_OUTCOMES = {
    "all-install": Outcome("other", 0, "Installed 2 APM dependencies"),
    "connection-refused": Outcome(
        "ssh://git@127.0.0.1:1/acme/gone.git",
        1,
        "acme/gone",
        ssh_error="ssh stub: connect to host 127.0.0.1 port 1: Connection refused",
    ),
    "authentication": Outcome(
        "ssh://git@127.0.0.1:1/acme/private.git",
        1,
        "acme/private",
        ssh_error="ssh stub: Permission denied (publickey).",
    ),
    "not-found": Outcome("missing", 1, "missing"),
    "plugin-skipped": Outcome("plugin", 0, "No selected target received this package"),
    "nothing-deployed": Outcome(
        "plugin", 1, "No selected target received this package", sibling=_CODEX_ONLY
    ),
}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")


def _packages(root: Path) -> None:
    for name, targets in (("good", ""), ("other", ""), ("codex-only", "targets: [codex]\n")):
        _write(root / name / "apm.yml", f"name: {name}\nversion: 1.0.0\n{targets}")
        _write(
            root / name / ".apm" / "skills" / name / "SKILL.md",
            f"---\nname: {name}\ndescription: Skill {name}.\n---\n# {name}\n",
        )
    # Only a Copilot install can receive this one, so a claude target excludes it.
    _write(
        root / "plugin" / "plugin.json",
        json.dumps({"$schema": PLUGIN_SCHEMA_ID, "name": "plugin", "version": "1.0.0"}),
    )
    _write(
        root / "plugin" / "skills" / "plugin" / "SKILL.md",
        "---\nname: plugin\ndescription: Skill plugin.\n---\n# plugin\n",
    )


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("named_in", ["argv", "manifest"])
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(name, marks=[_NOTHING_DEPLOYED.mark()] if name == "nothing-deployed" else [])
        for name in _OUTCOMES
    ],
)
def test_exit_code_message_and_files_agree(
    tmp_path: Path, apm_binary_path: Path, case: str, named_in: str, scope: str
) -> None:
    outcome = _OUTCOMES[case]
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    if outcome.ssh_error:
        # The stub replaces ssh, so no row opens a connection.
        ssh = tmp_path / "ssh"
        _write(ssh, f"#!/bin/sh\necho '{outcome.ssh_error}' >&2\nexit 255\n")
        ssh.chmod(0o755)
        env["GIT_ALLOW_PROTOCOL"] = "file:ssh"
        env["GIT_SSH_COMMAND"] = ssh.as_posix()

    packages = isolated.package_root
    _packages(packages)
    if outcome.sibling == _CODEX_ONLY:
        # Fetched over git: only a freshly fetched sibling shows #7677.
        repos = LocalGitRepositoryFactory(isolated.repository_root, env=env)
        repo = repos.create("codex-only", source_tree=packages / "codex-only")
        repos.commit(repo, message="codex-only package")
        env = repos.url_rewrite_subprocess_env(repo, _CODEX_ONLY)
    project = isolated.work_root / "project"
    project.mkdir(parents=True)
    user = scope == "user"
    deploy_root = isolated.home if user else project
    manifest = (isolated.config_root if user else project) / "apm.yml"
    (deploy_root / ".claude").mkdir(parents=True, exist_ok=True)

    requested = [
        name if "://" in name else (packages / name).as_posix()
        for name in (outcome.first, outcome.sibling)
    ]
    listed = requested if named_in == "manifest" else []
    entries = "".join(f"\n    - {name}" for name in listed) or " []"
    _write(
        manifest,
        f"name: demo\nversion: 1.0.0\ntargets:\n  - claude\ndependencies:\n  apm:{entries}\n",
    )

    argv = ("install", *(("-g",) if user else ()), *(requested if named_in == "argv" else ()))
    if outcome.ssh_error and named_in == "argv":
        argv += ("--verbose",)  # git's own error for a named package is printed only then
    result = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120).run(
        argv, cwd=project, env=env
    )

    output = result.stdout + result.stderr
    evidence = f"args={argv}\nstdout={result.stdout}\nstderr={result.stderr}"
    # What #7677 leaves alone is checked before the exit code, so it cannot hide a regression.
    assert outcome.message in output, evidence
    assert outcome.ssh_error in output, evidence
    assert output.isascii(), evidence

    # A failed apm.yml entry stops the install; a failed argument leaves the others installed.
    failed = outcome.exit_code == 1
    deployed = {path.name for path in (deploy_root / ".claude" / "skills").glob("*")}
    expected = (
        set()
        if outcome.sibling == _CODEX_ONLY or (failed and named_in == "manifest")
        else {outcome.sibling}
    )
    if case == "all-install":
        expected.add("other")
    assert deployed == expected, evidence
    assert result.returncode == outcome.exit_code, (
        f"expected exit {outcome.exit_code}, got {result.returncode}\n{evidence}"
    )
    # After the exit code: #7677 also records the packages it should have refused.
    recorded = manifest.read_text(encoding="utf-8")
    assert (requested[0] in recorded) == (named_in == "manifest" or not failed), evidence
