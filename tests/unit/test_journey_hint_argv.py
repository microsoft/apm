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
    """A valid personal record for the checkout at *tmp_path*, written by its owner."""
    from apm_cli.personal.store import AppliedProfile, Record, find_checkout, write_record

    copy = tmp_path / ".claude/skills/my-notes/SKILL.md"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(b"My notes.\n")
    (tmp_path / ".git").mkdir(exist_ok=True)
    files = {".claude/skills/my-notes/SKILL.md": digest}
    record = Record(profiles={"mine": AppliedProfile(state=state, files=files)})
    write_record(find_checkout(tmp_path), record)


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
        ("apm update --check --format json", 1, '{"ok": false, "errors": true}', False),
        ("apm update --check --format json", 1, '{"ok": false, "errors": ["refused"]}', False),
    ],
    ids=[
        "format-json",
        "json-flag",
        "exit-0",
        "no-errors",
        "text-mode",
        "errors-flag",
        "errors-text",
    ],
)
def test_only_a_json_mode_failure_envelope_announces_it(line, code, stdout, announced) -> None:
    """O5 (#6617, QL): JSON mode, nonzero exit and listed errors, or it stays silent."""
    from tests.lifecycle.journeys.test_journeys import _json_error

    assert _json_error(line, code, stdout) is announced


def _hint_from(printed: str, advice: str, values: dict) -> tuple[str | None, str]:
    command = SimpleNamespace(result=SimpleNamespace(stdout=printed, stderr=""))
    stub = SimpleNamespace(outputs={1: [command]})
    stub._printed = lambda n: JourneyRun._printed(stub, n)
    return JourneyRun._hint(stub, {"from": 1, "advice": advice, "values": values})


def test_a_broken_delete_reset_hint_fails_its_isolated_step() -> None:
    """J28:7-8 (#6668 review): delete's own output is the only hint source.

    A trailing argument the advice does not name is not the advice, so a broken
    delete hint is missing; only apply's 'Undo with:' in the same step would
    have matched it, which is why J28 runs delete alone.
    """
    advice, values = "apm profile reset <name>", {"<name>": "mine"}
    broken = "[i] Applied copies stay until: apm profile reset mine --bogus\n"
    line, missing = _hint_from(broken, advice, values)
    assert line is None
    assert "does not print the advice" in missing
    with_apply = "[i] Undo with: apm profile reset mine\n" + broken
    assert _hint_from(with_apply, advice, values)[0] == "apm profile reset mine"


def _killed_step_facts():
    from tests.lifecycle.journeys.test_journeys import _Command, _StepFacts

    killed = _Command(
        "apm install ./pkg",
        SimpleNamespace(stdout="", stderr="", returncode=137, command=("install",)),
        "",
        "",
        killed=True,
    )
    return _StepFacts({"n": 1, "run": ["apm install ./pkg"]}, [killed], [(killed, 137)], None, None)


def test_a_killed_only_step_records_and_credits_no_output_law() -> None:
    """J32:1/:4 (#6668 review): no apm output, so O4 records nothing and earns no credit."""
    from tests.lifecycle.journeys.test_journeys import JourneyRun

    facts = _killed_step_facts()
    stub = SimpleNamespace(journey={})
    assert JourneyRun._o4(stub, facts) == []
    assert "O4" not in facts.evidence
    assert JourneyRun._credits(stub, facts, {"O4", "I1"}, []) == []


def test_a_delta_law_still_records_on_a_killed_only_step() -> None:
    """Control: O9 reads the filesystem delta, which the kill left, so it still records."""
    from tests.lifecycle.oracles import Evidence

    facts = _killed_step_facts()
    facts.record("O9", Evidence(expected=[], observed=[]), facts.commands[0].result)
    assert "O9" in facts.evidence


@pytest.mark.parametrize(
    ("args", "declared"),
    [
        (("profile", "apply", "mine", "--dry-run"), False),
        (("profile", "apply", "mine"), False),
        (("profile", "reset", "mine"), False),
        (("profile", "save", "mine", "/src"), True),
        (("profile", "delete", "mine"), True),
    ],
    ids=["apply-preview", "apply", "reset", "save-control", "delete-control"],
)
def test_only_profile_save_and_delete_may_write_saved_selections(tmp_path, args, declared):
    """#6668 review: a preview or an apply stays read-only under APM_HOME (I5)."""
    home = tmp_path / "home"
    world = SimpleNamespace(home=home, apm_home=home / ".apm")
    writes = JourneyRun._user_writes(SimpleNamespace(world=world), args)
    assert writes == ((".apm/profiles",) if declared else ())


@pytest.mark.parametrize(
    "args",
    [
        ("install", "--dry-run"),
        ("install", "./pkg", "--dry-run"),
        ("update", "--dry-run"),
        ("marketplace", "add", "acme/market", "--dry-run"),
    ],
    ids=["install-preview", "install-pkg-preview", "update-preview", "marketplace-preview"],
)
def test_a_preview_declares_no_user_write(tmp_path, args):
    """#6668 review (I5): a --dry-run writes nothing under APM_HOME, recovery records too."""
    home = tmp_path / "home"
    world = SimpleNamespace(home=home, apm_home=home / ".apm")
    assert JourneyRun._user_writes(SimpleNamespace(world=world), args) == ()


def test_an_install_still_declares_its_recovery_records(tmp_path):
    """Control: without --dry-run an install may replay and retire its journal (J32)."""
    home = tmp_path / "home"
    world = SimpleNamespace(home=home, apm_home=home / ".apm")
    writes = JourneyRun._user_writes(SimpleNamespace(world=world), ("install",))
    assert ".apm/install-snapshots" in writes


def test_a_personal_copy_reached_through_a_link_is_not_exempt(tmp_path) -> None:
    """#6668 review: a copy swapped for a link to identical bytes stays a lock finding."""
    import hashlib

    from tests.lifecycle.journeys.test_journeys import _personal_copies

    digest = "sha256:" + hashlib.sha256(b"My notes.\n").hexdigest()
    _applied(tmp_path, "applied", digest)
    copy = tmp_path / ".claude/skills/my-notes/SKILL.md"
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_bytes(b"My notes.\n")
    copy.unlink()
    try:
        copy.symlink_to(elsewhere)
    except OSError:
        pytest.skip("symlinks are not permitted here")
    assert _personal_copies(tmp_path) == set()


def test_a_record_copied_from_another_checkout_exempts_nothing(tmp_path) -> None:
    """#6668 review: the owner rejects a foreign record, so its paths stay lock findings."""
    import hashlib
    import shutil

    from tests.lifecycle.journeys.test_journeys import _personal_copies

    digest = "sha256:" + hashlib.sha256(b"My notes.\n").hexdigest()
    other, here = tmp_path / "other", tmp_path / "here"
    _applied(other, "applied", digest)
    _applied(here, "applied", digest)
    assert _personal_copies(here) == {".claude/skills/my-notes/SKILL.md"}
    record = ".git/apm/personal-skills.json"
    shutil.copyfile(other / record, here / record)
    assert _personal_copies(here) == set()
