"""Installed-CLI Windows proof: the remedy `apm deps clean` prints for a linked apm_modules.

When ``apm_modules`` is a directory symlink or a junction, ``apm deps clean``
refuses and prints one command that removes only the link. This cell runs that
command exactly as printed, from ``cmd.exe`` and from Windows PowerShell, and
proves the link is gone while every byte of its target survives (#7889).
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-outcome.printed_remedy_converges"),
    pytest.mark.requires_apm_binary,
    pytest.mark.windows_compat,
    pytest.mark.skipif(os.name != "nt", reason="the remedy under test is the Windows line"),
]

_HINT = re.compile(r"\[i\] Run '([^']+)' to remove only the link\.")


def _link(kind: str, link: Path, target: Path) -> None:
    """Make *link* a directory symlink or a junction to *target*, as a user would."""
    if kind == "junction":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        return
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314 or os.environ.get("CI"):
            raise
        pytest.skip("creating a symlink needs Developer Mode or admin on this host")


def _shell(shell: str, command: str) -> list[str] | str:
    """The printed line, unchanged, as the named Windows shell receives it."""
    if shell == "cmd":
        return command
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", command]


def _said(result: CommandResult | subprocess.CompletedProcess[str]) -> str:
    return f"rc={result.returncode} stdout={result.stdout!r} stderr={result.stderr!r}"


@pytest.mark.parametrize("shell", ["cmd", "powershell"])
@pytest.mark.parametrize("kind", ["symlink", "junction"])
def test_the_printed_remedy_removes_only_the_link(
    tmp_path: Path, apm_binary_path: Path, kind: str, shell: str
) -> None:
    """Run as printed, the remedy removes the link and leaves its target byte-identical."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=os.environ)
    env = isolated.subprocess_env(overrides={"PYTHONDONTWRITEBYTECODE": "1"})
    project = isolated.work_root / "project"
    project.mkdir()
    (project / "apm.yml").write_text("name: project\nversion: 1.0.0\n", encoding="ascii")
    target = isolated.package_root / "shared modules"
    (target / "acme" / "pkg").mkdir(parents=True)
    (target / "acme" / "pkg" / "apm.yml").write_text(
        "name: pkg\nversion: 1.0.0\n", encoding="ascii"
    )
    (target / "keep.bin").write_bytes(b"keep\x00\xff")
    roots = {"project": project, "target": target}
    unlinked = ArtifactSnapshotSet.capture(roots)
    _link(kind, project / "apm_modules", target)
    linked = ArtifactSnapshotSet.capture(roots)
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    refused = runner.run(("deps", "clean", "--yes"), cwd=project, env=env)

    assert refused.returncode == 1, _said(refused)
    assert refused.stdout.isascii() and refused.stderr.isascii(), _said(refused)
    assert ArtifactSnapshotSet.capture(roots) == linked
    # One printed remedy, on whichever stream carries the refusal's details (#7899).
    lines = (refused.stdout + refused.stderr).splitlines()
    hints = [m[1] for line in lines if (m := _HINT.fullmatch(line))]
    assert len(hints) == 1, _said(refused)

    removed = subprocess.run(
        _shell(shell, hints[0]),
        shell=shell == "cmd",
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert removed.returncode == 0, _said(removed)
    assert removed.stdout.isascii() and removed.stderr.isascii(), _said(removed)
    assert not os.path.lexists(project / "apm_modules")
    assert ArtifactSnapshotSet.capture(roots) == unlinked

    cleaned = runner.run(("deps", "clean", "--yes"), cwd=project, env=env)

    assert cleaned.returncode == 0, _said(cleaned)
    assert cleaned.stdout.isascii() and cleaned.stderr.isascii(), _said(cleaned)
    assert ArtifactSnapshotSet.capture(roots) == unlinked
