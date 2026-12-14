"""``apm audit --ci`` reports a file an older APM rendered as stale, not drift (#6382).

A deployed file is stale only when its lock content hash matches AND its bytes
equal what a known retired APM renderer produces from the same locked inputs.
A stale file prints one warning naming ``apm install``, is counted, and alone
does not fail the run; every other mismatch stays a failing drift.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.legacy_lock import record_as_pre_037_lock
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_INSTALL = ("install", "--parallel-downloads", "0")
_AUDIT = ("audit", "--ci", "--no-policy")
_PACKAGE = "stale-hook-kit"
_COPILOT = f".github/hooks/{_PACKAGE}-events.json"
_STALE_LINE = f"{_COPILOT}: rendered by an older apm; run 'apm install'"


def _group(command: str, *, matcher: str | None = None, timeout: int | None = None) -> dict:
    handler: dict[str, Any] = {"type": "command", "command": command}
    if timeout is not None:
        handler["timeout"] = timeout
    group: dict[str, Any] = {"hooks": [handler]}
    if matcher is not None:
        group["matcher"] = matcher
    return group


_DOCUMENT = {
    "hooks": {
        "SessionStart": [_group("echo start", timeout=10)],
        "PreToolUse": [_group("echo any-tool", matcher="*"), _group("echo bash", matcher="Bash")],
    }
}

# What APM 0.39.x (before #6162) wrote for _DOCUMENT: the package's Claude
# groups, events renamed for Copilot, then ``version`` appended.
_RETIRED_NESTED = {
    "hooks": {
        "sessionStart": [_group("echo start", timeout=10)],
        "preToolUse": [_group("echo any-tool", matcher="*"), _group("echo bash", matcher="Bash")],
    },
    "version": 1,
}


class _World:
    def __init__(self, tmp_path: Path, binary: Path) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        sources = LocalPackageFactory(isolated.package_root)
        package = sources.create(_PACKAGE)
        sources.add_hook(package, "events", _DOCUMENT)
        self.root = (
            LocalPackageFactory(isolated.work_root)
            .create(
                "stale-hook-consumer",
                dependencies=({"path": str(package.root)},),
                targets=("copilot",),
            )
            .root
        )
        self.env = isolated.subprocess_env()
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=120)
        self.hook = self.root / _COPILOT
        self.lock = self.root / "apm.lock.yaml"

    def run(self, *args: str, expected: int) -> str:
        result: CommandResult = self.runner.run(
            args, scenario_id="audit-stale-renderer", cwd=self.root, env=self.env
        )
        output = f"{result.stdout}\n{result.stderr}"
        assert result.returncode == expected, f"{result.command!r}\n{output}"
        return output

    def seed_retired(self, document: dict = _RETIRED_NESTED) -> bytes:
        """Leave the hook file and its lock hash as APM 0.39.x left them."""
        content = (json.dumps(document, indent=2) + "\n").encode()
        self.hook.write_bytes(content)
        record_as_pre_037_lock(self.lock, self.root, version="0.39.2")
        return content

    def state(self) -> tuple:
        snapshot = LifecycleStateSnapshot.capture(self.root, targets=("copilot",))
        return snapshot.manifest_bytes, snapshot.lockfile_bytes, snapshot.files


@pytest.fixture
def world(tmp_path: Path, apm_binary_path: Path) -> _World:
    built = _World(tmp_path, apm_binary_path)
    built.run(*_INSTALL, expected=0)
    built.run(*_AUDIT, expected=0)
    return built


def test_a_retired_copilot_hook_render_is_stale_not_drift(world: _World) -> None:
    seeded = world.seed_retired()
    before = world.state()

    output = world.run(*_AUDIT, expected=0)

    assert output.count(_STALE_LINE) == 1, output
    assert world.state() == before
    assert world.hook.read_bytes() == seeded
