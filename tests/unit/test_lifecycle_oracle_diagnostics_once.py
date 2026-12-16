"""I9 / outcome.diagnostics_once: a warning prints once per command (#6368).

Before #6373 an install printed the same unset-variable warning once per
target. I9 then flagged only consecutive lines and repeated 'integrated' lines
in one package block, so that per-target repeat passed. These negative
controls keep the widened law red on the #6368 output and silent on distinct
warnings.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.lifecycle import oracles
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I9")]

_WARNING = (
    "[!] Required environment variables have no default value and cannot be "
    "prompted in non-interactive mode: ['API_KEY']."
)


def _i9(stdout: str, stderr: str = "", command: str = "install") -> list[str] | None:
    result = CommandResult(("apm", *command.split()), 0, stdout, stderr, Path("."))
    found = oracles._CHECKS["I9"](None, None, result, None, None)
    return None if found is None else [violation.message for violation in found]


def test_a_warning_repeated_per_target_is_reported_once() -> None:
    """The #6368 shape: one warning per target, other lines in between."""
    stdout = "\n".join(
        ["[*] Configuring MCP for copilot", _WARNING, "[*] Configuring MCP for codex", _WARNING]
    )

    assert _i9(stdout) == [f"repeated warning: {_WARNING!r}"]


def test_one_warning_per_condition_is_silent() -> None:
    stdout = "\n".join(
        [
            "[*] Configuring MCP for copilot",
            _WARNING,
            "[*] Configuring MCP for codex",
            "[!] Another condition",
        ]
    )

    assert _i9(stdout) == []


def test_a_warning_repeated_on_stderr_is_reported() -> None:
    stderr = "\n".join([_WARNING, "[*] Configuring MCP for codex", _WARNING])

    assert _i9("[*] Configuring MCP for copilot", stderr) == [f"repeated warning: {_WARNING!r}"]


def test_a_warning_once_on_each_stream_is_reported() -> None:
    assert _i9(_WARNING, _WARNING) == [f"repeated warning: {_WARNING!r}"]


def test_the_law_maps_to_its_ledger_property() -> None:
    assert oracles.ORACLE_LAWS["I9"].ledger_properties == ("outcome.diagnostics_once",)


_DRIFT = "[!] Drift detected: 2 file(s)"
_CELL = "known cell synthetic-drift-summary-twice (#1) did not fail"


@pytest.fixture
def synthetic_cell(monkeypatch: pytest.MonkeyPatch) -> None:
    """A strict known output cell of the audit drift shape (#6552, now fixed).

    The mechanism is what these examples test, not that defect: the cell owns one
    drift summary per stream and fails once the duplicate is gone.
    """
    from tests.utils import lifecycle_evidence

    cell = lifecycle_evidence.KnownOutputCell(
        id="synthetic-drift-summary-twice",
        law="I9",
        issue="#1",
        applies=lifecycle_evidence._text_report("audit"),
        message=r"repeated warning: '\[!\] Drift detected: \d+ file\(s\)'",
        output=r"^\s*\[!\] Drift detected: \d+ file\(s\)\s*$",
        family_only=True,
        stdout_summary=r"^\s*\[.\] Drift detected: \d+ file\(s\)\s*$",
    )
    monkeypatch.setattr(lifecycle_evidence, "KNOWN_OUTPUT_CELLS", (cell,))


@pytest.mark.usefixtures("synthetic_cell")
def test_an_owned_duplicate_earns_no_pass_receipt() -> None:
    """A known drift repeat is excused, but I9 is withheld, never passed."""
    assert _i9(_DRIFT, _DRIFT, command="audit") is None


@pytest.mark.usefixtures("synthetic_cell")
def test_an_owned_duplicate_never_hides_an_unrelated_one() -> None:
    stdout = "\n".join([_DRIFT, _WARNING, "[*] next", _WARNING])

    assert _i9(stdout, _DRIFT, command="audit") == [f"repeated warning: {_WARNING!r}"]


@pytest.mark.usefixtures("synthetic_cell")
def test_a_known_cell_whose_duplicate_is_gone_fails() -> None:
    (message,) = _i9(_DRIFT, command="audit")

    assert _CELL in message


@pytest.mark.usefixtures("synthetic_cell")
def test_an_owned_duplicate_never_hides_a_traceback() -> None:
    stderr = "\n".join([_DRIFT, "Traceback (most recent call last):", "  boom"])

    assert _i9(_DRIFT, stderr, command="audit") == ["stderr has a Python traceback"]


@pytest.mark.usefixtures("synthetic_cell")
def test_a_fix_that_keeps_only_the_stderr_copy_still_trips_the_cell() -> None:
    (message,) = _i9("", _DRIFT, command="audit")

    assert _CELL in message


@pytest.mark.usefixtures("synthetic_cell")
@pytest.mark.parametrize(
    "command",
    ["audit -f json", "audit -o report.sarif", "audit -oreport.sarif", "audit -fmarkdown"],
)
def test_a_machine_readable_audit_report_is_not_covered_by_the_text_cell(command: str) -> None:
    assert _i9("{}", _DRIFT, command=command) == []


@pytest.mark.usefixtures("synthetic_cell")
def test_an_error_level_stdout_summary_beside_the_stderr_warning_is_not_covered() -> None:
    """audit --ci with drift as an error prints '[x]' on stdout: no [!] repeat to own."""
    assert _i9("[x] Drift detected: 2 file(s)", _DRIFT, command="audit --ci") == []


_OPENING = "[!] Policy off for this invocation because the remote catalog said "


def test_two_warnings_sharing_a_wrapped_opening_line_are_distinct() -> None:
    stdout = "\n".join([_OPENING, "alpha is gone", "[*] next", _OPENING, "beta is gone"])

    assert _i9(stdout) == []


def test_a_wrapped_warning_repeated_whole_is_reported() -> None:
    stdout = "\n".join([_OPENING, "alpha is gone", "[*] next", _OPENING, "alpha is gone"])

    assert _i9(stdout) == [f"repeated warning: {_OPENING + 'alpha is gone'!r}"]


# A warning that fills 80 columns exactly: a wrap at 80, a whole line at the world's 400.
_FULL = "[!] Policy off for this invocation because the catalog said so: ".ljust(79, "k") + "k"


def test_a_full_80_column_warning_is_whole_at_the_world_width() -> None:
    """World commands run at COLUMNS=400: an 80-column line followed by an indented
    one is two lines there, so the repeated warning is reported, never joined away."""
    assert len(_FULL) == 80
    stdout = "\n".join([_FULL, " alpha", "[*] next", _FULL, " beta"])

    assert _i9(stdout) == [f"repeated warning: {_FULL!r}"]


_LIFECYCLE = Path(__file__).resolve().parents[1] / "lifecycle"
# A width set from a literal in code ("COLUMNS": "400", env["COLUMNS"] = "400", COLUMNS=400).
_WIDTH_LITERAL = re.compile(r"""^[^#]*(?<!\w)['"]?COLUMNS['"]?\]?\s*[=:]\s*['"]?\d""", re.M)
_WIDTH_USERS = (
    "world/builder.py",
    "machines/_gate_kit.py",
    "machines/_spine_kit.py",
    "oracles.py",
    "journeys/normalize.py",
)


def test_world_width_has_one_definition_every_user_imports() -> None:
    """The I9 oracle undoes wraps at the width the worlds run at: one constant, no copies."""
    sources = {
        p.relative_to(_LIFECYCLE).as_posix(): p.read_text() for p in _LIFECYCLE.rglob("*.py")
    }
    definitions = [n for n, t in sources.items() if re.search(r"^WORLD_COLUMNS = \d+$", t, re.M)]
    assert definitions == ["world/builder.py"]
    copies = [n for n, t in sources.items() if _WIDTH_LITERAL.search(t)]
    assert copies == [], f"COLUMNS set from a literal, not WORLD_COLUMNS: {copies}"
    for name in _WIDTH_USERS[1:]:
        assert "from tests.lifecycle.world.builder import WORLD_COLUMNS" in sources[name], name
    assert all("WORLD_COLUMNS)" in sources[name] for name in _WIDTH_USERS), "a user ignores it"


@pytest.mark.usefixtures("synthetic_cell")
def test_the_cell_owns_only_one_drift_copy_per_stream() -> None:
    """A stderr-only repeat is not the cell's shape: it is reported, never excused."""
    assert _i9("", _DRIFT + "\n" + _DRIFT, command="audit") == [
        f"repeated warning: {_DRIFT!r}",
        f"{_CELL}; the defect now passes, so remove the cell",
    ]


@pytest.mark.usefixtures("synthetic_cell")
def test_an_upper_case_text_format_is_still_covered() -> None:
    (message,) = _i9(_DRIFT, command="audit --format TEXT")

    assert _CELL in message


@pytest.mark.usefixtures("synthetic_cell")
def test_an_empty_output_value_is_still_a_console_report() -> None:
    (message,) = _i9("", _DRIFT, command="audit --output=")

    assert _CELL in message


@pytest.mark.usefixtures("synthetic_cell")
def test_a_bundled_output_option_is_a_file_report() -> None:
    assert _i9("[*] Audit report written to audit.md", _DRIFT, command="audit -voaudit.md") == []


@pytest.mark.usefixtures("synthetic_cell")
def test_an_extra_drift_summary_beside_the_error_form_is_not_owned() -> None:
    stdout = "\n".join(["[x] Drift detected: 2 file(s)", _DRIFT])

    found = _i9(stdout, _DRIFT, command="audit --ci")

    assert f"repeated warning: {_DRIFT!r}" in found


@pytest.mark.usefixtures("synthetic_cell")
def test_a_policy_value_is_not_read_as_a_format_switch() -> None:
    (message,) = _i9(_DRIFT, command="audit --policy -fmarkdown")

    assert _CELL in message


@pytest.mark.usefixtures("synthetic_cell")
def test_a_text_file_report_is_still_a_text_report() -> None:
    (message,) = _i9(_DRIFT, command="audit --ci -o report.txt")

    assert _CELL in message


def test_a_script_warning_forwarded_by_run_is_not_judged() -> None:
    warning = "[!] No cache configured"

    for command in ("run checks", "--verbose run checks"):
        assert _i9(f"[>] Running script: checks\n{warning}", warning, command=command) is None


def test_forwarded_script_output_is_never_judged_but_a_traceback_is() -> None:
    stdout = "\n".join(["Cache not integrated", "Checking API", "Cache not integrated", "x", "x"])

    assert _i9(stdout, command="run checks") is None
    assert _i9(stdout, "Traceback (most recent call last):", command="run checks") == [
        "stderr has a Python traceback"
    ]


@pytest.mark.usefixtures("synthetic_cell")
@pytest.mark.parametrize(
    "command", ["audit --ci -o report.md", "audit --ci -o apm", "audit --format json --format text"]
)
def test_a_console_text_report_stays_covered(command: str) -> None:
    (message,) = _i9("[>] APM Policy Compliance", _DRIFT, command=command)

    assert _CELL in message


@pytest.mark.usefixtures("synthetic_cell")
def test_a_refused_text_output_is_not_covered() -> None:
    stderr = "\n".join([_DRIFT, "[x] Text format does not support --output."])

    assert _i9("", stderr, command="audit -o report.txt") == []
