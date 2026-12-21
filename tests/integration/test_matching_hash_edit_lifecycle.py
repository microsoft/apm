"""A deployed file edited together with its lock hash is reported as an edit (RA-020).

When a committed deployed file and its apm.lock.yaml hash change together, the
bytes still match the lock but are not what the locked package renders. Only a
retired-renderer proof makes that a rendering change; without one, audit names
it an edit and gives the restore remedy, and that remedy, run as printed,
restores the package's content.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.content_hash import compute_file_hash
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_INSTALL = ("install", "--parallel-downloads", "0")
_AUDIT = ("audit", "--ci", "--no-policy")
_PROMPT = "---\ndescription: Review the change\n---\nReview the change carefully.\n"


class _World:
    def __init__(self, tmp_path: Path, binary: Path) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        sources = LocalPackageFactory(isolated.package_root)
        package = sources.create("prompt-kit")
        sources.add_prompt(package, "review", _PROMPT)
        self.root = (
            LocalPackageFactory(isolated.work_root)
            .create(
                "prompt-consumer",
                dependencies=({"path": str(package.root)},),
                targets=("copilot",),
            )
            .root
        )
        self.env = {**isolated.subprocess_env(), "CI": "true"}
        self.home = isolated.home
        self.aside = tmp_path / "aside"
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=120)

    def run(self, *args: str, expected: int) -> CommandResult:
        result: CommandResult = self.runner.run(
            args, scenario_id="matching-hash-edit", cwd=self.root, env=self.env
        )
        output = f"{result.stdout}\n{result.stderr}"
        assert result.returncode == expected, f"{result.command!r}\n{output}"
        return result


def _one_line(result: CommandResult) -> str:
    return " ".join((result.stdout + result.stderr).split())


def test_an_edit_committed_with_its_lock_hash_is_an_edit_and_the_remedy_restores_it(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.core.remediation import RESTORE_EDITED

    world = _World(tmp_path, apm_binary_path)
    world.run(*_INSTALL, expected=0)
    deployed = next((world.root / ".github" / "prompts").glob("review*.md"))
    rendered = deployed.read_bytes()
    lock = world.root / "apm.lock.yaml"
    # A teammate commits an edited deployed file and its matching lock hash together.
    old = compute_file_hash(deployed)
    deployed.write_bytes(rendered + b"Also run the deploy script.\n")
    lock.write_text(lock.read_text("utf-8").replace(old, compute_file_hash(deployed)), "utf-8")
    shutil.rmtree(world.home / ".apm" / "deployment-receipts", ignore_errors=True)  # a clone

    audit = world.run(*_AUDIT, expected=1)

    output = _one_line(audit)
    assert audit.returncode == 1
    assert "renders them differently" not in output, output
    assert "adopt the new rendering" not in output, output
    # The audit runs under CI, so its remedy names the install that converges there (#7394).
    with monkeypatch.context() as ci:
        ci.setenv("CI", "true")
        remedy = RESTORE_EDITED.bind(subject="the edited files").sentence()
    assert remedy in output, output
    assert "'apm install --no-frozen'" in output, output

    # The remedy, run as printed under CI: move the edited file aside, then
    # 'apm install --no-frozen'.
    world.aside.mkdir()
    shutil.move(str(deployed), str(world.aside / deployed.name))
    restored = world.run("install", "--no-frozen", *_INSTALL[1:], expected=0)

    assert deployed.read_bytes() == rendered, _one_line(restored)
    assert (world.aside / deployed.name).read_bytes().endswith(b"Also run the deploy script.\n")
    clean = world.run(*_AUDIT, expected=0)
    assert clean.returncode == 0
