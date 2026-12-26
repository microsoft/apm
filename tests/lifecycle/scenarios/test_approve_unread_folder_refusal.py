"""The unread-folder refusal of ``apm approve`` and ``apm deny`` without apm.lock.yaml.

#7899: the refusal's folder list goes to stderr with its lead line; the ``--pending``
warning and its list keep stdout. #7898: each folder name prints as printable ASCII
on one line. #7912: an ``apm_modules/_local`` that cannot be read is listed with the
lockfile remedy like any other unread folder, never a PermissionError.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.world.contract import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX folder names and modes"),
    pytest.mark.promise("P-LAW-outcome.printed_remedy_converges"),
]

_HOOKY = (
    "---\nname: hooky\ndescription: d\nhooks:\n  PreToolUse:\n    - matcher: Bash\n"
    "      hooks:\n        - type: command\n          command: echo hi\n---\nbody\n"
)
_REMEDY = "apm.lock.yaml is missing, so the installed packages cannot be checked."
_UNREAD_LOCAL = "  _local: cannot be checked without apm.lock.yaml"


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="ascii")


def _said(result) -> str:
    return f"rc={result.returncode}\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


def _named(lines: list[str]) -> list[str]:
    """The folder each unread line names, for the two folders whose names hold a control
    character: each must be one line, its name escaped as printable ASCII."""
    return sorted(line.split(": ", 1)[0] for line in lines if "name/skills/s" in line)


def _unread_world(world: World) -> None:
    """No lockfile; ``flat`` is a known package; ``bad<newline>name`` and ``tab<tab>name``
    each hold an unread skill."""
    modules = world.project / "apm_modules"
    _write(modules / "flat", {"SKILL.md": _HOOKY})
    _write(modules / "bad\nname", {"skills/s/SKILL.md": _HOOKY})
    _write(modules / "tab\tname", {"skills/s/SKILL.md": _HOOKY})
    (world.project / "apm.lock.yaml").unlink(missing_ok=True)


@pytest.mark.parametrize(
    "argv", [("approve", "--all"), ("deny", "flat")], ids=["approve-all", "deny"]
)
def test_the_unread_refusal_names_each_folder_on_stderr_on_one_line(
    lifecycle_world: World, argv: tuple[str, ...]
) -> None:
    """#7899 and #7898: the refusal, its remedy and every folder it names are on stderr,
    none on stdout; a folder name holding a newline or a tab is one escaped line. Red on
    beed596d: the folder lines are on stdout, the name split in two. Red on 1133712b: the
    tab is printed raw."""
    _unread_world(lifecycle_world)
    manifest = lifecycle_world.project / "apm.yml"
    before = manifest.read_bytes()

    refused = driver.run(lifecycle_world, argv)

    assert refused.returncode == 1, _said(refused)
    assert refused.stdout == "", _said(refused)
    lines = refused.stderr.splitlines()
    assert refused.stderr.isascii(), _said(refused)
    assert any(_REMEDY in line for line in lines), _said(refused)
    assert _named(lines) == ["  bad\\x0aname/skills/s", "  tab\\x09name/skills/s"], _said(refused)
    assert "\t" not in refused.stderr, _said(refused)
    assert manifest.read_bytes() == before


def test_pending_keeps_its_warning_and_folders_on_stdout(lifecycle_world: World) -> None:
    """Control for #7899: ``--pending`` is no refusal; its warning and list stay on stdout
    (green on beed596d for the stream; the escaped name is #7898)."""
    _unread_world(lifecycle_world)

    pending = driver.run(lifecycle_world, ("approve", "--pending"))

    assert pending.returncode == 0, _said(pending)
    assert pending.stdout.isascii() and _REMEDY not in pending.stderr, _said(pending)
    lines = pending.stdout.splitlines()
    assert any(_REMEDY in line for line in lines), _said(pending)
    assert _named(lines) == ["  bad\\x0aname/skills/s", "  tab\\x09name/skills/s"], _said(pending)
    assert "\t" not in pending.stdout, _said(pending)


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX modes a non-root user obeys"
)
@pytest.mark.parametrize("mode", [0o000, 0o111], ids=["no-access", "search-only"])
@pytest.mark.parametrize(
    ("argv", "rc", "stream"),
    [(("approve", "--pending"), 0, "stdout"), (("approve", "--all"), 1, "stderr")],
    ids=["pending", "all"],
)
def test_an_unreadable_local_folder_is_named_with_the_lockfile_remedy(
    lifecycle_world: World, mode: int, argv: tuple[str, ...], rc: int, stream: str
) -> None:
    """#7912: with apm.lock.yaml missing and ``apm_modules/_local`` unreadable, approve
    lists ``_local`` with the lockfile remedy and exits as for any other unread folder.
    Red on beed596d as a non-root user: "Error: [Errno 13] Permission denied" and exit 1,
    with no remedy and no ``_local`` line."""
    local = lifecycle_world.project / "apm_modules" / "_local"
    _write(local / "hooky", {"SKILL.md": _HOOKY})
    local.chmod(mode)
    try:
        result = driver.run(lifecycle_world, argv)
    finally:
        local.chmod(0o755)

    shown = getattr(result, stream)
    assert "Traceback" not in result.stdout + result.stderr, _said(result)
    assert result.returncode == rc, _said(result)
    assert (result.stdout + result.stderr).isascii(), _said(result)
    assert _REMEDY in shown and _UNREAD_LOCAL in shown.splitlines(), _said(result)
