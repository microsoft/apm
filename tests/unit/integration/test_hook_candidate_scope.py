"""An unmarked hook entry another owner's record claims is never this owner's candidate (R179)."""

from __future__ import annotations

import pytest

from apm_cli.integration.hook_candidate_scope import runs_another_owners_script

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def _entry(command: str, owner: str | None = None) -> dict:
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    if owner:
        entry["_apm_source"] = owner
    return entry


_P = 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/p/scripts/p.sh"'
_K = 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/k/scripts/k.sh"'
_SIDECAR = {"PreToolUse": [_entry(_P, "_local/p"), _entry(_K, "_local/k")]}


@pytest.mark.parametrize(
    ("command", "markers", "expected"),
    [
        pytest.param(_P + " --strict", {"_local/k"}, True, id="edited-p-entry-is-not-ks"),
        pytest.param(_P + " --strict", {"_local/p"}, False, id="own-record-keeps-it-a-candidate"),
        pytest.param("bash ./tools/mine.sh", {"_local/k"}, False, id="unrecorded-stays-s2"),
        pytest.param("echo hi", {"_local/k"}, False, id="no-script-stays-s2"),
    ],
)
def test_runs_another_owners_script(command: str, markers: set[str], expected: bool) -> None:
    assert runs_another_owners_script("PreToolUse", _entry(command), _SIDECAR, markers) is expected


_ENV_P = '/usr/bin/env bash "$CLAUDE_PROJECT_DIR/.claude/hooks/p/scripts/p.sh"'
_ENV_K = '/usr/bin/env bash "$CLAUDE_PROJECT_DIR/.claude/hooks/k/scripts/k.sh"'


@pytest.mark.parametrize(
    ("command", "sidecar"),
    [
        pytest.param(
            _ENV_K + " --strict",
            {"PreToolUse": [_entry(_ENV_P, "_local/p")]},
            id="s4-shared-interpreter",
        ),
        pytest.param(
            "/usr/bin/env bash ./tools/mine.sh",
            {"PreToolUse": [_entry(_ENV_P, "_local/p"), _entry(_ENV_K, "_local/k")]},
            id="only-the-interpreter-is-shared",
        ),
        pytest.param(
            _ENV_K + " --strict",
            {"PreToolUse": [_entry(_ENV_P, "_local/p"), _entry(_ENV_K, "_local/k")]},
            id="runs-the-removed-owners-script",
        ),
        pytest.param(_P.replace("p.sh", "p.sh.bak"), _SIDECAR, id="bak-lookalike"),
        pytest.param(_P.replace("$CLAUDE_PROJECT_DIR/", "../"), _SIDECAR, id="parent-lookalike"),
        pytest.param(_P.replace("p.sh", "p"), _SIDECAR, id="prefix-lookalike"),
        pytest.param(_P + " --strict", {"PreToolUse": [_entry(_P, "_local/p")]}, id="s4-never"),
    ],
)
def test_weak_evidence_never_narrows_the_removed_owners_candidates(command, sidecar) -> None:
    """AUD R179: only a deployed hook script another owner records counts, never in S4."""
    entry = _entry(command)
    assert runs_another_owners_script("PreToolUse", entry, sidecar, {"_local/k"}) is False


@pytest.mark.parametrize("p_entry", ["edited", "deleted"])
def test_a_rewrite_keeps_another_owners_retained_record_only_while_its_entry_stays(p_entry):
    """R179: k's rewrite rebuilds the sidecar from marked entries. p's record whose entry
    the user edited stays (once), so that entry is never k's candidate; a record whose
    entry the user deleted names nothing and goes (S3)."""
    from apm_cli.integration.hook_candidate_scope import rebuilt_sidecar
    from apm_cli.integration.hook_ownership import reinject_apm_source_from_sidecar

    hooks = {
        "PreToolUse": [_entry(_K)] + ([_entry(_P + " --strict")] if p_entry == "edited" else [])
    }
    reinject_apm_source_from_sidecar(hooks, _SIDECAR)

    out = rebuilt_sidecar(hooks, _SIDECAR, frozenset({"_local/k"}))

    p_records = [row for row in out["PreToolUse"] if row["_apm_source"] == "_local/p"]
    assert p_records == ([_entry(_P, "_local/p")] if p_entry == "edited" else [])
    assert [row for row in out["PreToolUse"] if row["_apm_source"] == "_local/k"] == [
        _entry(_K, "_local/k")
    ]


@pytest.mark.parametrize(
    "spelling",
    [
        'bash "/home/me/proj/.claude/hooks/p/scripts/p.sh" --strict',
        'bash "${CLAUDE_PROJECT_DIR}/.claude/hooks/p/scripts/p.sh" --strict',
        'bash "$FOO/.claude/hooks/p/scripts/p.sh" --strict',
    ],
    ids=["absolute", "braced-variable", "unknown-variable"],
)
def test_only_the_recorded_word_verbatim_is_evidence(spelling: str) -> None:
    """QL: words are compared as recorded, never expanded or normalized. An entry whose
    script word differs from p's record only by its expansion is not p's: it stays k's
    candidate (refused / kept), never narrowed away."""
    assert (
        runs_another_owners_script("PreToolUse", _entry(spelling), _SIDECAR, {"_local/k"}) is False
    )
