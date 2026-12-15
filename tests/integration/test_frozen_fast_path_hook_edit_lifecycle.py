"""A warm --frozen install judges an edited managed hook entry like a full one.

PROMISE: P-LAW-replay.equals_full_run -- the install fast path answers exactly as the
full run would. A managed hook entry lives in a merged config
(``.claude/settings.json``), outside the re-hash of deployed files; the frozen fast
path now runs the same refusal owner the full run uses
(``local_edits.edited_hook_refusal``), so a warm ``apm install --frozen`` refuses an
edited entry as a fresh clone and ``apm audit --ci`` do.
CELL: OP=install --frozen SRC=git PRIM=hook SCOPE=project TGT=claude
STATE=warm(after a converged install) EDIT={managed hook command, none}
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-replay.equals_full_run", "P-LAW-lockfile.frozen_preserves_bytes"),
]

_HOST = "git.example.invalid"
_REMOTE = f"{_HOST}/acme/hooks"
_REFUSAL = "--frozen: an APM-managed hook entry was edited or removed."
_HOOKS = {
    "hooks": {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "bash ./scripts/hk.sh"}]}
        ]
    }
}


def _evidence(result: CommandResult) -> str:
    return f"argv={result.command!r} exit={result.returncode}\n{result.stdout}\n{result.stderr}"


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        package = LocalPackageFactory(self.isolated.package_root).create("hooks")
        hooks = package.root / ".apm" / "hooks"
        (hooks / "scripts").mkdir(parents=True)
        (hooks / "hk.json").write_text(json.dumps(_HOOKS), encoding="utf-8")
        (hooks / "scripts" / "hk.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        repositories = LocalGitRepositoryFactory(
            self.isolated.repository_root, env=self.isolated.subprocess_env()
        )
        repository = repositories.create("hooks", source_tree=package.root)
        repositories.tag(repository, "v1.0.0", repositories.commit(repository, message="v1"))
        self.env = repositories.url_rewrite_subprocess_env(repository, f"https://{_REMOTE}.git")
        self.project = self.isolated.work_root / "project"
        self.project.mkdir()
        (self.project / "apm.yml").write_text(
            "name: consumer\nversion: 1.0.0\ntargets: [claude]\n"
            f"dependencies:\n  apm:\n    - {_REMOTE}#v1.0.0\n",
            encoding="ascii",
        )
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(self, *args: str, full: bool = False) -> CommandResult:
        env = {**self.env, "APM_INSTALL_FAST_PATH": "0" if full else "trace"}
        return self.runner.run(args, cwd=self.project, env=env)

    def converge(self) -> None:
        for _ in range(2):  # the second install is the warm state a user holds
            result = self.apm("install")
            assert result.returncode == 0, _evidence(result)

    def edit_hook(self) -> Path:
        settings = self.project / ".claude" / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        for entry in data["hooks"]["PreToolUse"]:
            for hook in entry["hooks"]:
                hook["command"] += " --edited"
        settings.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return settings


def _refusal_lines(result: CommandResult) -> list[str]:
    """The refusal a user reads, without the fast path's own trace line."""
    return [
        line
        for line in (result.stdout + result.stderr).splitlines()
        if line.strip() and "install fast path" not in line and "Install failed after" not in line
    ]


def test_a_warm_frozen_install_refuses_an_edited_managed_hook_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.converge()
    settings = world.edit_hook()
    edited = settings.read_bytes()

    frozen = world.apm("install", "--frozen")

    assert frozen.returncode == 1, _evidence(frozen)
    assert _REFUSAL in frozen.stdout + frozen.stderr, _evidence(frozen)
    assert "Deployed files verified" not in frozen.stdout + frozen.stderr, _evidence(frozen)
    assert settings.read_bytes() == edited, "a refused frozen install changed the config"
    audit = world.apm("audit", "--ci")
    assert audit.returncode == 1, _evidence(audit)


@pytest.mark.parametrize("edited", [True, False], ids=["edited-hook", "unedited"])
def test_the_frozen_fast_path_answers_as_the_full_run(
    tmp_path: Path, apm_binary_path: Path, edited: bool
) -> None:
    """Parity: the same warm state, judged by the fast path and by the full run
    (APM_INSTALL_FAST_PATH=0), exits alike and prints the same refusal."""
    world = _World(tmp_path, apm_binary_path)
    world.converge()
    if edited:
        world.edit_hook()

    fast = world.apm("install", "--frozen")
    full = world.apm("install", "--frozen", full=True)

    assert (fast.returncode, full.returncode) == ((1, 1) if edited else (0, 0)), _evidence(
        fast
    ) + _evidence(full)
    if edited:
        assert _refusal_lines(fast) == _refusal_lines(full), _evidence(fast) + _evidence(full)
