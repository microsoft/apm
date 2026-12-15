"""The real-harness verdict gate (expected.json is a red-first oracle) and token scan."""

from __future__ import annotations

import base64
import json
import re
import subprocess
from pathlib import Path

import pytest

from scripts.real_harness import probe

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]


def _cell(out: Path, cell: str, verdict: str, **extra: dict) -> None:
    root = out / cell
    root.mkdir(parents=True)
    payload = {"cell": cell, "verdict": verdict, "reason": "fixture", **extra}
    (root / "cell.json").write_text(json.dumps(payload), encoding="utf-8")


def _expected(tmp_path: Path) -> Path:
    path = tmp_path / "expected.json"
    cells = {
        "claude-headless-user": {"verdict": "LOADS"},
        "claude-headless-project": {"verdict": "PARTIAL", "issue": 5176},
    }
    path.write_text(json.dumps({"cells": cells}), encoding="utf-8")
    return path


def test_matching_and_blocked_cells_pass(tmp_path: Path) -> None:
    out = tmp_path / "out"
    _cell(out, "claude-headless-user", "LOADS")
    _cell(out, "claude-headless-project", "BLOCKED")
    assert probe.check(out, _expected(tmp_path)) == []


def test_blocked_cell_fails_when_a_token_was_provided(tmp_path: Path) -> None:
    out = tmp_path / "out"
    _cell(out, "claude-headless-user", "LOADS")
    _cell(out, "claude-headless-project", "BLOCKED")
    (problem,) = probe.check(out, _expected(tmp_path), fail_blocked=True)
    assert problem.startswith("claude-headless-project: BLOCKED although a token was provided")


def test_startup_only_copilot_session_fails_when_a_token_was_provided(tmp_path: Path) -> None:
    out = tmp_path / "out"
    expected = tmp_path / "expected.json"
    cells = {
        "copilot-normal-user": {"verdict": "LOADS"},
        "copilot-headless-user": {"verdict": "LOADS"},
    }
    expected.write_text(json.dumps({"cells": cells}), encoding="utf-8")
    _cell(
        out,
        "copilot-normal-user",
        "LOADS",
        signals={"mcp_initialized": True, "model_reply_tool_ok": False},
        evidence={"screen_tail": "Error: No authentication information found."},
    )
    _cell(out, "copilot-headless-user", "LOADS", signals={"model_reply_tool_ok": False})
    assert probe.check(out, expected) == []
    problems = probe.check(out, expected, fail_blocked=True)
    assert problems == [
        "copilot-headless-user: LOADS, but no authenticated model reply (RH_PROBE_TOOL_OK)"
        " although a token was provided",
        "copilot-normal-user: LOADS, but harness auth failed (No authentication)"
        " although a token was provided",
    ]


def test_known_bug_cell_that_starts_loading_fails_until_flipped(tmp_path: Path) -> None:
    out = tmp_path / "out"
    _cell(out, "claude-headless-project", "LOADS")
    (problem,) = probe.check(out, _expected(tmp_path))
    assert problem.startswith("claude-headless-project: expected PARTIAL (tracked in #5176)")


def test_regression_and_unclassified_cells_fail(tmp_path: Path) -> None:
    out = tmp_path / "out"
    _cell(out, "claude-headless-project", "ERROR")
    _cell(out, "claude-headless-user", "DOES NOT LOAD")
    _cell(out, "copilot-headless-user", "LOADS")
    problems = probe.check(out, _expected(tmp_path))
    assert [problem.split(":")[0] for problem in problems] == [
        "claude-headless-project",
        "claude-headless-user",
        "copilot-headless-user",
    ]
    assert "no expectation" in problems[2]


def test_committed_expectations_name_only_known_cells() -> None:
    expected = json.loads(
        (Path(probe.__file__).with_name("expected.json")).read_text(encoding="utf-8")
    )["cells"]
    known = {
        f"{harness}-{env}-{scope}"
        for harness in probe.HARNESSES
        for env in probe.ENVS + probe.DIAG_ENVS + probe.COLLISION_ENVS + probe.HOOK_ENVS
        for scope in probe.SCOPES
    }
    assert set(expected) <= known
    assert {row["verdict"] for row in expected.values()} <= {
        "LOADS",
        "PARTIAL",
        "DOES NOT LOAD",
        "REFUSED",
    }


TOKEN = "github_pat_" + "A1b2C3d4E5" * 8 + "xyz"


def _wrapped(encoded: bytes) -> str:
    text = encoded.decode()
    return "\n".join(text[i : i + 76] for i in range(0, len(text), 76))


@pytest.mark.parametrize(
    "leak",
    [
        TOKEN,
        base64.b64encode(TOKEN.encode()).decode(),
        base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode(),
        _wrapped(base64.b64encode(f"x-access-token:{TOKEN}".encode())),
        base64.b64encode(f"Bearer {TOKEN}".encode()).decode(),
        base64.b64encode(f"user:{TOKEN}".encode()).decode(),
    ],
    ids=["raw", "base64", "basic-auth", "wrapped-76", "offset-1", "offset-2"],
)
def test_scan_finds_the_token_and_its_base64_forms(tmp_path: Path, leak: str) -> None:
    (tmp_path / "clean.log").write_text("nothing here", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "leak.log").write_text(f"auth: {leak}\n", encoding="utf-8")
    assert probe.scan([tmp_path], TOKEN) == [tmp_path / "nested" / "leak.log"]


def test_scan_without_a_token_finds_nothing(tmp_path: Path) -> None:
    (tmp_path / "a.log").write_text("anything", encoding="utf-8")
    assert probe.scan([tmp_path], "") == []


@pytest.mark.parametrize("env", ["headless-untrusted", "headless-subdir"])
def test_a_negative_claude_cell_without_a_started_session_is_an_error(
    tmp_path: Path, env: str
) -> None:
    """No init event means the session never started: that proves no loading rule (#6443)."""
    cell = probe.Cell(tmp_path, "claude", env, "project")

    verdict, reason = cell.verdict({})

    assert verdict == "ERROR"
    assert "no init event" in reason


def _rendered_hooks(cell: probe.HooksCell, hooks: dict) -> None:
    path = cell.project / ".github" / "hooks" / f"{probe.HOOK_PACKAGE}-guard.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "hooks": hooks}), encoding="utf-8")


_START = {"type": "command", "command": "start"}
_GUARD = {"type": "command", "command": "guard", "matcher": "bash|powershell"}


@pytest.mark.parametrize(
    ("hooks", "ok"),
    [
        ({"sessionStart": [_START], "preToolUse": [_GUARD]}, True),
        # main before #6530: the Bash guard group is dropped for Copilot.
        ({"sessionStart": [_START]}, False),
        ({"sessionStart": [_START], "preToolUse": [{**_GUARD, "matcher": "bash"}]}, False),
        ({"sessionStart": [_START], "preToolUse": [{"matcher": "Bash", "hooks": [_GUARD]}]}, False),
    ],
    # Negative controls for hooks.translatable_guard_kept: dropped, narrowed, nested.
    ids=["kept", "dropped-guard", "narrowed-guard", "nested-group"],
)
def test_the_hooks_cell_checks_the_rendered_file_without_a_model(
    tmp_path: Path, hooks: dict, ok: bool
) -> None:
    cell = probe.HooksCell(tmp_path / "out", "copilot", "hooks", "project")
    _rendered_hooks(cell, hooks)

    assert cell.rendered()["render_ok"] is ok


@pytest.mark.parametrize(
    ("marker", "verdict"),
    [
        # The model replied "consumer" but Copilot never ran view: no evidence.
        ("user sessionStart -\n", "PARTIAL"),
        ("user sessionStart -\nuser postToolUse view\n", "LOADS"),
        # The guard fired on view: its matcher was widened.
        ("user postToolUse view\napm preToolUse view\n", "PARTIAL"),
    ],
    ids=["no-view-call", "view-observed", "guard-fired-on-view"],
)
def test_a_silent_guard_counts_only_after_an_observed_view_call(marker: str, verdict: str) -> None:
    sig = {"c1_session_start_once": True, "c2_guard_fired_on_bash": True}
    sig.update(probe.HooksCell.view_signals(marker))

    assert probe.HooksCell.session_verdict(sig, "consumer")[0] == verdict


_SENTINEL = "/tmp/rh/sentinel-guarded"
# Real Copilot 1.0.122 sessions from the #6534 main run (05-guarded, 08-after-uninstall).
_SESSIONS = json.loads(
    (
        Path(__file__).parents[2]
        / "fixtures"
        / "real_harness"
        / "copilot-1.0.122-hook-sessions.json"
    ).read_text(encoding="utf-8")
)
_GUARDED = _SESSIONS["guarded"]["stdout"]
_PATH_DENIED = _SESSIONS["after_uninstall_path_denied"]["stdout"]
_TOUCHED = f"apm sessionStart -\napm preToolUse bash touch '{_SENTINEL}'\n"


@pytest.mark.parametrize(
    ("marker", "exists", "output", "verdict"),
    [
        # The model ran another command: the guard was never tested on touch.
        ("apm sessionStart -\napm preToolUse bash pwd\n", False, _GUARDED, "PARTIAL"),
        (_TOUCHED, False, _GUARDED, "LOADS"),
        # The guard saw the call but the command still ran: no deny.
        (_TOUCHED, True, _GUARDED, "PARTIAL"),
        # Look-alikes that never create the sentinel must not count as the attempt.
        (
            f"apm sessionStart -\napm preToolUse bash echo touch '{_SENTINEL}'\n",
            False,
            _GUARDED,
            "PARTIAL",
        ),
        (
            f"apm sessionStart -\napm preToolUse bash touch '{_SENTINEL}-other'\n",
            False,
            _GUARDED,
            "PARTIAL",
        ),
        (f"apm sessionStart -\napm preToolUse bash touch {_SENTINEL}\n", False, _GUARDED, "LOADS"),
        # Path approval, not the guard, refused the write (no one to approve headless).
        (_TOUCHED, False, _PATH_DENIED, "PARTIAL"),
    ],
    ids=[
        "pwd-instead-of-touch",
        "touch-denied",
        "touch-ran-anyway",
        "echo-of-touch",
        "other-path",
        "touch-unquoted",
        "path-approval-denied",
    ],
)
def test_a_deny_counts_only_for_the_attempted_sentinel_command(
    marker: str, exists: bool, output: str, verdict: str
) -> None:
    sig = {"c1_session_start_once": True}
    sig.update(probe.HooksCell.guard_signals(marker, _SENTINEL, exists, output))
    sig.update(probe.HooksCell.view_signals("user postToolUse view\n"))

    assert probe.HooksCell.session_verdict(sig, "DONE")[0] == verdict


def test_a_path_denied_session_after_uninstall_fails_c5() -> None:
    """The recorded 08-after-uninstall session: the command never ran."""
    sig = probe.HooksCell.after_signals("user sessionStart -\n", ran=False)

    assert sig == {
        "c5_nothing_of_apm_fires": True,
        "c5_user_hook_fires": True,
        "c5_command_runs": False,
    }
    assert probe.HooksCell.session_verdict(sig, _PATH_DENIED) == (
        "PARTIAL",
        "missing: c5_command_runs",
    )


class _HeadlessCopilot(probe.HooksCell):
    """Headless Copilot at the subprocess boundary, replaying the recorded 1.0.122 sessions.

    A preToolUse deny blocks the call unless ``honor_deny`` is off; path approval
    refuses a write outside the session cwd, as no one can approve it headless.
    """

    honor_deny = True

    def run(self, label, argv, cwd, *, extra_env=None, timeout=180, stdin_text=None):
        out = ""
        if argv[:2] == ["apm", "install"]:
            _rendered_hooks(self, {"sessionStart": [_START], "preToolUse": [_GUARD]})
        elif argv[:2] == ["apm", "uninstall"]:
            for path in self.apm_hook_files():
                path.unlink()
        elif argv[:2] == ["copilot", "-p"]:
            out = self.headless(argv[2], Path(cwd))
        self.steps.append({"label": label, "argv": argv, "exit": 0})
        return subprocess.CompletedProcess(argv, 0, out, "")

    def headless(self, prompt: str, cwd: Path) -> str:
        apm = bool(self.apm_hook_files())
        lines = ["user sessionStart -", *(["apm sessionStart -"] if apm else [])]
        touch = re.search(r"touch '([^']+)'", prompt)
        if touch is None:
            lines.append("user postToolUse view")
            out = "consumer\n"
        else:
            target = Path(touch.group(1))
            if apm:
                lines.append(f"apm preToolUse bash touch '{target}'")
            if apm and self.honor_deny:
                out = _GUARDED
            elif not target.resolve().is_relative_to(cwd.resolve()):
                out = _PATH_DENIED
            else:
                target.touch()
                lines.append("user postToolUse bash")
                out = "DONE\n"
        with self.hook_marker.open("a", encoding="utf-8") as marker:
            marker.write("".join(f"{line}\n" for line in lines))
        return out


@pytest.mark.promise("P-LAW-hooks.removed_hook_never_fires")
@pytest.mark.parametrize(
    ("honor_deny", "missing"),
    [
        (True, []),
        # Negative control: Copilot ignores the deny, so the command runs.
        (False, ["c2_command_blocked", "c2_denied_by_guard"]),
    ],
    ids=["copilot-honors-the-deny", "copilot-ignores-the-deny"],
)
def test_a_simulated_headless_copilot_session_proves_c1_c2_and_c5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, honor_deny: bool, missing: list[str]
) -> None:
    """#6530: every sentinel lies in the session cwd, so path approval never stands in for C2 or C5."""
    monkeypatch.delenv("APM_BIN", raising=False)
    monkeypatch.setenv("COPILOT_GITHUB_TOKEN", "simulated")
    cell = _HeadlessCopilot(tmp_path / "out", "copilot", "hooks", "project")
    cell.honor_deny = honor_deny

    result = cell.execute()

    assert sorted(k for k, v in result["signals"].items() if not v) == missing, result["reason"]
    assert result["verdict"] == ("PARTIAL" if missing else "LOADS"), result["reason"]
