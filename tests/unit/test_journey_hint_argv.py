"""A journey hint runs the command the CLI printed as one argv per word (#6575)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.lifecycle import driver
from tests.lifecycle.journeys.test_journeys import JourneyRun

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-remediation-advice")]


@pytest.mark.parametrize(
    "path",
    [r"C:\Users\runner\home\.codex\AGENTS.md", "/home/runner/.codex/AGENTS.md"],
    ids=["windows", "posix"],
)
def test_a_hint_keeps_a_printed_path_as_one_argument(path: str) -> None:
    """A native C:\\ path survives the runner's POSIX shlex split intact."""
    printed = f"WARNING user_root_context: -- run 'apm audit --file {path}' to inspect\n"
    command = SimpleNamespace(result=SimpleNamespace(stdout=printed, stderr=""))
    stub = SimpleNamespace(outputs={1: [command]})
    stub._printed = lambda n: JourneyRun._printed(stub, n)
    hint = {"from": 1, "advice": "apm audit --file <path>", "values": {"<path>": "x"}}
    line, missing = JourneyRun._hint(stub, hint)
    assert missing == ""
    assert driver.command_args(line) == ("audit", "--file", path)


@pytest.mark.parametrize(
    ("printed", "path"),
    [
        ('"C:\\Users\\me\\My Docs\\AGENTS.md"', r"C:\Users\me\My Docs\AGENTS.md"),
        ("'/home/u/My Docs/AGENTS.md'", "/home/u/My Docs/AGENTS.md"),
        ('"/home/u/AGENTS.md"', "/home/u/AGENTS.md"),
    ],
    ids=["double-windows-spaces", "single-posix-spaces", "double-posix"],
)
def test_a_hint_takes_a_quoted_printed_path_without_its_quotes(printed: str, path: str) -> None:
    """A quoted value the CLI printed is the path inside the quotes, one argument (#6620)."""
    text = f"[i] Inspect it: apm audit --file {printed}\n"
    command = SimpleNamespace(result=SimpleNamespace(stdout=text, stderr=""))
    stub = SimpleNamespace(outputs={1: [command]})
    stub._printed = lambda n: JourneyRun._printed(stub, n)
    hint = {"from": 1, "advice": "apm audit --file <path>", "values": {"<path>": "x"}}
    line, missing = JourneyRun._hint(stub, hint)
    assert missing == ""
    assert driver.command_args(line) == ("audit", "--file", path)


def _applied(tmp_path, state: str, digest: str) -> None:
    import json

    copy = tmp_path / ".claude/skills/my-notes/SKILL.md"
    copy.parent.mkdir(parents=True)
    copy.write_text("My notes.\n", encoding="utf-8")
    record = tmp_path / ".git/apm/personal-skills.json"
    record.parent.mkdir(parents=True)
    files = {".claude/skills/my-notes/SKILL.md": digest}
    body = {"profiles": {"mine": {"state": state, "files": files}}}
    record.write_text(json.dumps(body), encoding="utf-8")


def test_a_recorded_personal_copy_is_not_a_lock_finding(tmp_path) -> None:
    """J28: an applied profile copy is the personal record's, not the lock's (I1)."""
    import hashlib

    from tests.lifecycle.journeys.test_journeys import _personal_copies

    digest = "sha256:" + hashlib.sha256(b"My notes.\n").hexdigest()
    _applied(tmp_path, "applied", digest)
    assert _personal_copies(tmp_path) == {".claude/skills/my-notes/SKILL.md"}


@pytest.mark.parametrize(
    ("state", "digest"),
    [("applied", "sha256:" + "0" * 64), ("applying", None)],
    ids=["changed-bytes", "unfinished-apply"],
)
def test_an_unproven_personal_copy_stays_a_lock_finding(tmp_path, state, digest) -> None:
    """Negative control: other bytes or an unfinished apply earn no I1 exemption."""
    import hashlib

    from tests.lifecycle.journeys.test_journeys import _personal_copies

    _applied(tmp_path, state, digest or "sha256:" + hashlib.sha256(b"My notes.\n").hexdigest())
    assert _personal_copies(tmp_path) == set()


_ENVELOPE = '{"ok": false, "errors": [{"code": "x", "message": "refused"}]}'


@pytest.mark.parametrize(
    ("line", "code", "stdout", "announced"),
    [
        ("apm update --check --format json", 1, _ENVELOPE, True),
        ("apm deps why x --json", 1, _ENVELOPE, True),
        ("apm update --check --format json", 0, _ENVELOPE, False),
        ("apm update --check --format json", 1, '{"ok": false, "errors": []}', False),
        ("apm update --check", 1, _ENVELOPE, False),
    ],
    ids=["format-json", "json-flag", "exit-0", "no-errors", "text-mode"],
)
def test_only_a_json_mode_failure_envelope_announces_it(line, code, stdout, announced) -> None:
    """O5 (#6617, QL): JSON mode, nonzero exit and listed errors, or it stays silent."""
    from tests.lifecycle.journeys.test_journeys import _json_error

    assert _json_error(line, code, stdout) is announced
