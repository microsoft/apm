"""Fixture contracts for the Stage 2 complexity ratchet (microsoft/apm#1076)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.component

RATCHET_TEST_SCOPE = "fixture"

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "check_complexity_ratchet.py"
BASELINE_RELATIVE = "tests/quality/complexity_baseline.json"
SCOPE = [
    "scripts/architecture_linter",
    "scripts/lint_architecture_boundaries.py",
    "scripts/windows_native_symlink_probe_entry.py",
    "src",
    "tests",
]
LIMITS = {
    "max-args": 12,
    "max-branches": 40,
    "max-complexity": 35,
    "max-returns": 8,
    "max-statements": 120,
}
RULES = ["C901", "PLR0911", "PLR0912", "PLR0913", "PLR0915"]

MANY_ARGS = "a, b, c, d, e, f, g, h, i, j, k, l, m"
CLEAN_MODULE = "def ok(value):\n    return value\n"
VIOLATING_MODULE = (
    "class Service:\n"
    f"    def configure(self, {MANY_ARGS}):\n"
    f"        def nested({MANY_ARGS}):\n"
    "            return a\n"
    "        return nested\n"
)


def _payload(violations: dict[str, dict[str, list[str]]]) -> dict[str, object]:
    return {
        "limits": LIMITS,
        "rules": RULES,
        "schema_version": 1,
        "scope": SCOPE,
        "violations": violations,
    }


def _scaffold(root: Path) -> None:
    for directory in ("scripts/architecture_linter", "src", "tests"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    for name in (
        "scripts/lint_architecture_boundaries.py",
        "scripts/windows_native_symlink_probe_entry.py",
    ):
        (root / name).write_text(CLEAN_MODULE, encoding="utf-8")


def _write_module(root: Path, content: str) -> None:
    (root / "src" / "service.py").write_text(content, encoding="utf-8")


def _write_baseline(root: Path, violations: dict[str, dict[str, list[str]]]) -> Path:
    path = root / BASELINE_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_payload(violations), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path


def _commit_all(root: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    if not (root / ".git").exists():
        git("init", "-q")
        git("config", "user.email", "ratchet@example.invalid")
        git("config", "user.name", "Ratchet Test")
        git("config", "commit.gpgsign", "false")
    git("add", "-A")
    git("commit", "-q", "-m", "snapshot")


def _run(root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *extra],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


GRANDFATHERED = {
    "src/service.py": {
        "Service.configure": ["PLR0913"],
        "Service.configure.<locals>.nested": ["PLR0913"],
    }
}


def test_new_violation_outside_baseline_fails(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path, VIOLATING_MODULE)
    _write_baseline(tmp_path, {})

    result = _run(tmp_path)

    assert result.returncode == 1
    assert "new complexity violation: src/service.py::Service.configure PLR0913" in (result.stderr)
    assert "src/service.py::Service.configure.<locals>.nested PLR0913" in result.stderr


def test_update_refuses_to_add_new_violation(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path, VIOLATING_MODULE)
    baseline = _write_baseline(tmp_path, {})
    before = baseline.read_bytes()

    result = _run(tmp_path, "--update-baseline")

    assert result.returncode == 1
    assert "refusing to update complexity baseline with new violations" in result.stderr
    assert baseline.read_bytes() == before


def test_grandfathered_violations_pass_without_line_numbers(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path, VIOLATING_MODULE)
    _write_baseline(tmp_path, GRANDFATHERED)

    result = _run(tmp_path)

    assert result.returncode == 0, result.stderr
    assert "[+] complexity ratchet clean: 2 grandfathered violation(s)" in result.stdout

    # Moving the grandfathered function to another line keeps the same key.
    _write_module(tmp_path, "\n\n\n" + VIOLATING_MODULE)
    assert _run(tmp_path).returncode == 0


def test_baseline_growth_against_base_ref_fails(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path, CLEAN_MODULE)
    _write_baseline(tmp_path, {})
    _commit_all(tmp_path)

    # The PR adds a violator AND grandfathers it in the same change.
    _write_module(tmp_path, VIOLATING_MODULE)
    _write_baseline(tmp_path, GRANDFATHERED)

    result = _run(tmp_path, "--base-ref", "HEAD")

    assert result.returncode == 1
    assert "complexity baseline grew against HEAD" in result.stderr
    assert "src/service.py::Service.configure PLR0913" in result.stderr


def test_added_rule_on_grandfathered_function_counts_as_growth(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path, VIOLATING_MODULE)
    _write_baseline(tmp_path, GRANDFATHERED)
    _commit_all(tmp_path)

    widened = {
        "src/service.py": {
            **GRANDFATHERED["src/service.py"],
            "Service.configure": ["PLR0911", "PLR0913"],
        }
    }
    _write_baseline(tmp_path, widened)

    result = _run(tmp_path, "--base-ref", "HEAD")

    assert result.returncode == 1
    assert "complexity baseline grew against HEAD" in result.stderr
    assert "src/service.py::Service.configure PLR0911" in result.stderr


def test_shrink_passes_against_base_ref(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path, VIOLATING_MODULE)
    _write_baseline(tmp_path, GRANDFATHERED)
    _commit_all(tmp_path)

    # The PR fixes the violators and removes their baseline entries.
    _write_module(tmp_path, CLEAN_MODULE)
    _write_baseline(tmp_path, {})

    result = _run(tmp_path, "--base-ref", "HEAD")

    assert result.returncode == 0, result.stderr
    assert "[+] complexity ratchet clean: 0 grandfathered violation(s)" in result.stdout


def test_fixed_function_must_leave_baseline(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path, CLEAN_MODULE)
    baseline = _write_baseline(tmp_path, GRANDFATHERED)

    stale = _run(tmp_path)

    assert stale.returncode == 1
    assert "complexity baseline is stale" in stale.stderr
    assert "src/service.py::Service.configure PLR0913" in stale.stderr

    pruned = _run(tmp_path, "--update-baseline")

    assert pruned.returncode == 0, pruned.stderr
    assert "removed 2 resolved violation(s)" in pruned.stdout
    assert json.loads(baseline.read_text(encoding="utf-8")) == _payload({})
    assert _run(tmp_path).returncode == 0


def test_noqa_does_not_bypass_the_ratchet(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(
        tmp_path,
        f"def configure({MANY_ARGS}):  # noqa: PLR0913\n    return a\n",
    )
    _write_baseline(tmp_path, {})

    result = _run(tmp_path)

    assert result.returncode == 1
    assert "src/service.py::configure PLR0913" in result.stderr


def test_bootstrap_without_base_baseline_skips_growth_check(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path, VIOLATING_MODULE)
    _commit_all(tmp_path)
    _write_baseline(tmp_path, GRANDFATHERED)

    result = _run(tmp_path, "--base-ref", "HEAD")

    assert result.returncode == 0, result.stderr
    assert "no complexity baseline at HEAD" in result.stdout


def test_changed_limits_against_base_ref_are_rejected(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path, CLEAN_MODULE)
    baseline = _write_baseline(tmp_path, {})
    base = json.loads(baseline.read_text(encoding="utf-8"))
    base["limits"]["max-args"] = 10
    baseline.write_text(json.dumps(base), encoding="utf-8")
    _commit_all(tmp_path)

    # The PR changes the limits and re-baselines to match its own constants.
    _write_baseline(tmp_path, {})

    result = _run(tmp_path, "--base-ref", "HEAD")

    assert result.returncode == 2
    assert "invalid complexity baseline at HEAD: limits must remain exact" in result.stderr


def test_unreadable_base_baseline_fails_closed(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path, CLEAN_MODULE)
    _write_baseline(tmp_path, {})
    _commit_all(tmp_path)
    blob = subprocess.run(
        ["git", "-C", str(tmp_path), "rev-parse", f"HEAD:{BASELINE_RELATIVE}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    obj = tmp_path / ".git" / "objects" / blob[:2] / blob[2:]
    obj.chmod(0o644)
    obj.unlink()

    result = _run(tmp_path, "--base-ref", "HEAD")

    assert result.returncode == 2
    assert "cannot read complexity baseline at HEAD" in result.stderr
    assert "skipping baseline growth check" not in result.stdout


def _load_ratchet_baseline():
    spec = importlib.util.spec_from_file_location(
        "ratchet_baseline_under_test", REPO_ROOT / "scripts" / "ratchet_baseline.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_load_baseline_at_ref_contract(tmp_path: Path) -> None:
    ratchet_baseline = _load_ratchet_baseline()
    _scaffold(tmp_path)
    _commit_all(tmp_path)
    baseline = tmp_path / BASELINE_RELATIVE

    assert ratchet_baseline.load_baseline_at_ref(tmp_path, baseline, "HEAD", label="t") is None

    _write_baseline(tmp_path, GRANDFATHERED)
    _commit_all(tmp_path)
    loaded = ratchet_baseline.load_baseline_at_ref(tmp_path, baseline, "HEAD", label="t")
    assert loaded == _payload(GRANDFATHERED)

    with pytest.raises(ratchet_baseline.BaselineError, match="unknown git ref"):
        ratchet_baseline.load_baseline_at_ref(tmp_path, baseline, "no-such-ref", label="t")
    with pytest.raises(ratchet_baseline.BaselineError, match="is outside"):
        ratchet_baseline.load_baseline_at_ref(
            tmp_path, tmp_path.parent / "elsewhere.json", "HEAD", label="t"
        )


def test_loosened_limits_are_rejected(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path, CLEAN_MODULE)
    baseline = _write_baseline(tmp_path, {})
    payload = json.loads(baseline.read_text(encoding="utf-8"))
    payload["limits"]["max-args"] = 20
    baseline.write_text(json.dumps(payload), encoding="utf-8")

    result = _run(tmp_path)

    assert result.returncode == 2
    assert "limits must remain exact" in result.stderr


# -- Declared moves: a grandfathered function moved verbatim keeps its entry --------

MOVES_RELATIVE = "tests/quality/complexity_moves.json"
_WIDE_A = f"def wide_a({MANY_ARGS}):\n    return a\n"
_WIDE_B = f"def wide_b({MANY_ARGS}):\n    return b\n"
_BASE_BASELINE = {"src/service.py": {"wide_a": ["PLR0913"], "wide_b": ["PLR0913"]}}


def _write_moves(root: Path, moves: list[tuple[str, str]]) -> None:
    path = root / MOVES_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": 1, "moves": [{"from": old, "to": new} for old, new in moves]}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _moved_world(root: Path, moved: str, moves: list[tuple[str, str]], kept: str = "") -> None:
    """Base: src/service.py holds wide_a and wide_b, both grandfathered. Head: *moved*
    lands in src/moved.py, *kept* stays in src/service.py, and *moves* are declared."""
    _scaffold(root)
    _write_module(root, _WIDE_A + "\n\n" + _WIDE_B)
    _write_baseline(root, _BASE_BASELINE)
    _write_moves(root, [])
    _commit_all(root)
    _write_module(root, kept or CLEAN_MODULE)
    (root / "src" / "moved.py").write_text(moved, encoding="utf-8")
    _write_moves(root, moves)


def _baseline(root: Path) -> dict[str, dict[str, list[str]]]:
    return json.loads((root / BASELINE_RELATIVE).read_text(encoding="utf-8"))["violations"]


_BOTH_MOVED = [
    ("src/service.py::wide_a", "src/moved.py::wide_a"),
    ("src/service.py::wide_b", "src/moved.py::wide_b"),
]


def test_a_declared_pure_move_keeps_its_entry_under_the_new_key(tmp_path: Path) -> None:
    """GREEN: the tool proves each declared move and rewrites only those keys."""
    _moved_world(tmp_path, _WIDE_A + "\n\n" + _WIDE_B, _BOTH_MOVED)

    applied = _run(tmp_path, "--base-ref", "HEAD", "--apply-moves")
    checked = _run(tmp_path, "--base-ref", "HEAD")

    assert applied.returncode == 0, applied.stderr
    assert "[+] applied 2 declared move(s)" in applied.stdout
    assert _baseline(tmp_path) == {"src/moved.py": {"wide_a": ["PLR0913"], "wide_b": ["PLR0913"]}}
    assert checked.returncode == 0, checked.stderr
    assert "[+] complexity ratchet clean: 2 grandfathered violation(s)" in checked.stdout


@pytest.mark.parametrize(
    ("moved", "moves", "reason"),
    [
        pytest.param(
            _WIDE_A.replace("return a", "return c") + "\n\n" + _WIDE_B,
            _BOTH_MOVED,
            "src/service.py::wide_a -> src/moved.py::wide_a: the body differs",
            id="moved-and-edited",
        ),
        pytest.param(
            _WIDE_A.replace("m):", "m, n):") + "\n\n" + _WIDE_B,
            _BOTH_MOVED,
            "src/service.py::wide_a -> src/moved.py::wide_a: the metrics differ",
            id="moved-with-grown-metrics",
        ),
        pytest.param(
            _WIDE_A.replace("return a", "return b")
            + "\n\n"
            + _WIDE_B.replace("return b", "return a"),
            _BOTH_MOVED,
            "src/service.py::wide_a -> src/moved.py::wide_a: the body differs",
            id="two-functions-swapped",
        ),
        pytest.param(
            _WIDE_A.replace("wide_a", "wider").replace("return a", "return c") + "\n\n" + _WIDE_B,
            [("src/service.py::wide_a", "src/moved.py::wider"), *_BOTH_MOVED[1:]],
            "src/service.py::wide_a -> src/moved.py::wider: the body differs",
            id="renamed-and-edited",
        ),
        pytest.param(
            "import functools\n\n\n@functools.cache\n" + _WIDE_A + "\n\n" + _WIDE_B,
            _BOTH_MOVED,
            "src/service.py::wide_a -> src/moved.py::wide_a: the body differs",
            id="decorator-added",
        ),
        pytest.param(
            _WIDE_A.replace("):\n", '):\n    """Edited."""\n', 1) + "\n\n" + _WIDE_B,
            _BOTH_MOVED,
            # A docstring is a statement too, so the metrics change first.
            "src/service.py::wide_a -> src/moved.py::wide_a: the metrics differ",
            id="docstring-added",
        ),
    ],
)
def test_a_declared_move_that_is_not_verbatim_is_rejected(
    tmp_path: Path, moved: str, moves: list[tuple[str, str]], reason: str
) -> None:
    """RED: any difference rejects the move; the baseline is left as it was."""
    _moved_world(tmp_path, moved, moves)

    applied = _run(tmp_path, "--base-ref", "HEAD", "--apply-moves")
    checked = _run(tmp_path, "--base-ref", "HEAD")

    assert applied.returncode == 1
    assert f"declared move rejected: {reason}" in applied.stderr
    assert _baseline(tmp_path) == _BASE_BASELINE
    assert checked.returncode == 1


def test_a_moved_key_without_a_declaration_is_growth(tmp_path: Path) -> None:
    """RED: a hand-moved baseline key with no declaration is a new entry."""
    _moved_world(tmp_path, _WIDE_A + "\n\n" + _WIDE_B, [])
    _write_baseline(tmp_path, {"src/moved.py": {"wide_a": ["PLR0913"], "wide_b": ["PLR0913"]}})

    applied = _run(tmp_path, "--base-ref", "HEAD", "--apply-moves")
    checked = _run(tmp_path, "--base-ref", "HEAD")

    assert "[i] no declared moves in this change" in applied.stdout
    assert checked.returncode == 1
    assert "complexity baseline grew against HEAD" in checked.stderr
    assert "src/moved.py::wide_a PLR0913" in checked.stderr


def test_a_declaration_without_the_move_is_rejected(tmp_path: Path) -> None:
    """RED: the manifest alone never passes; the old function is still in place."""
    _moved_world(tmp_path, CLEAN_MODULE, _BOTH_MOVED[:1], kept=_WIDE_A + "\n\n" + _WIDE_B)

    checked = _run(tmp_path, "--base-ref", "HEAD")

    assert checked.returncode == 1
    assert (
        "declared move rejected: src/service.py::wide_a -> src/moved.py::wide_a: "
        "the old function still exists"
    ) in checked.stderr


def test_a_hand_rewritten_baseline_still_needs_a_proven_move(tmp_path: Path) -> None:
    """RED: a declared, hand-applied move of an edited body is rejected in check mode too."""
    _moved_world(tmp_path, _WIDE_A.replace("return a", "return c") + "\n\n" + _WIDE_B, _BOTH_MOVED)
    _write_baseline(tmp_path, {"src/moved.py": {"wide_a": ["PLR0913"], "wide_b": ["PLR0913"]}})

    checked = _run(tmp_path, "--base-ref", "HEAD")

    assert checked.returncode == 1
    assert (
        "declared move rejected: src/service.py::wide_a -> src/moved.py::wide_a: the body differs"
    ) in checked.stderr
    assert "src/moved.py::wide_a PLR0913" in checked.stderr


def test_a_declaration_of_a_function_that_was_never_grandfathered_is_rejected(
    tmp_path: Path,
) -> None:
    """RED: only a key the base baseline lists can move; a declaration cannot mint one."""
    _moved_world(
        tmp_path,
        _WIDE_A + "\n\n" + _WIDE_B,
        [*_BOTH_MOVED, ("src/service.py::ok", "src/moved.py::ok")],
    )

    applied = _run(tmp_path, "--base-ref", "HEAD", "--apply-moves")

    assert applied.returncode == 1
    assert (
        "declared move rejected: src/service.py::ok -> src/moved.py::ok: "
        "the old key is not grandfathered at HEAD"
    ) in applied.stderr
    assert _baseline(tmp_path) == _BASE_BASELINE


def test_rewriting_an_earlier_declaration_is_rejected(tmp_path: Path) -> None:
    """RED: the manifest is append-only; an entry the base ref holds cannot change."""
    _scaffold(tmp_path)
    _write_module(tmp_path, CLEAN_MODULE)
    _write_baseline(tmp_path, {})
    _write_moves(tmp_path, [("src/old.py::f", "src/new.py::f")])
    _commit_all(tmp_path)
    _write_moves(tmp_path, [("src/old.py::f", "src/other.py::f")])

    checked = _run(tmp_path, "--base-ref", "HEAD")

    assert checked.returncode == 2
    assert "complexity move manifest is append-only" in checked.stderr


def test_a_move_onto_a_grandfathered_key_is_rejected(tmp_path: Path) -> None:
    """RED (collision): a move may not overwrite another function's grandfathered entry."""
    _moved_world(
        tmp_path,
        CLEAN_MODULE,
        [("src/service.py::wide_a", "src/service.py::wide_b")],
        kept=_WIDE_A.replace("wide_a", "wide_b"),
    )

    applied = _run(tmp_path, "--base-ref", "HEAD", "--apply-moves")

    assert applied.returncode == 1
    assert (
        "declared move rejected: src/service.py::wide_a -> src/service.py::wide_b: "
        "the new key is already grandfathered at HEAD"
    ) in applied.stderr
    assert _baseline(tmp_path) == _BASE_BASELINE


def test_a_move_from_a_key_an_undeclared_move_minted_is_rejected(tmp_path: Path) -> None:
    """RED (chain launder): a key this change renamed by hand cannot be moved on by declaration."""
    _moved_world(
        tmp_path,
        CLEAN_MODULE,
        [("src/moved.py::wider", "src/other.py::wide_a")],
        kept=_WIDE_B,
    )
    (tmp_path / "src" / "other.py").write_text(_WIDE_A, encoding="utf-8")
    _write_baseline(
        tmp_path,
        {"src/other.py": {"wide_a": ["PLR0913"]}, "src/service.py": {"wide_b": ["PLR0913"]}},
    )

    checked = _run(tmp_path, "--base-ref", "HEAD")

    assert checked.returncode == 1
    assert (
        "declared move rejected: src/moved.py::wider -> src/other.py::wide_a: "
        "the old key is not grandfathered at HEAD"
    ) in checked.stderr
    assert "src/other.py::wide_a PLR0913" in checked.stderr


def test_a_chain_of_declared_moves_in_one_change_is_rejected(tmp_path: Path) -> None:
    """RED: A -> B and B -> C in one change never prove A -> C; each key moves once."""
    _moved_world(
        tmp_path,
        _WIDE_B,
        [
            ("src/service.py::wide_a", "src/moved.py::wide_x"),
            ("src/moved.py::wide_x", "src/other.py::wide_a"),
            _BOTH_MOVED[1],
        ],
    )
    (tmp_path / "src" / "other.py").write_text(_WIDE_A, encoding="utf-8")

    applied = _run(tmp_path, "--base-ref", "HEAD", "--apply-moves")

    assert applied.returncode == 1
    assert "the key is declared by another move in this change" in applied.stderr
    assert _baseline(tmp_path) == _BASE_BASELINE


# -- Laundering paths from the different-model review --------------------------------


def _custom_world(
    root: Path,
    base: dict[str, str],
    head: dict[str, str | None],
    moves: list[tuple[str, str]],
) -> None:
    """Commit *base* files with wide_a grandfathered in src/service.py, then apply *head*."""
    _scaffold(root)
    for relative, text in base.items():
        (root / relative).write_text(text, encoding="utf-8")
    _write_baseline(root, {"src/service.py": {"wide_a": ["PLR0913"]}})
    _write_moves(root, [])
    _commit_all(root)
    for relative, text in head.items():
        if text is None:
            (root / relative).unlink()
        else:
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text, encoding="utf-8")
    _write_moves(root, moves)


_MOVE_A = [("src/service.py::wide_a", "src/moved.py::wide_a")]


@pytest.mark.parametrize(
    ("base", "head", "moves", "reason"),
    [
        pytest.param(
            {"src/service.py": _WIDE_A},
            {
                "src/service.py": CLEAN_MODULE,
                "src/moved.py": "import sys\n\nif sys.platform == 'win32':\n"
                + "".join(f"    {line}\n" for line in _WIDE_A.splitlines())
                + "else:\n"
                + "".join(
                    f"    {line}\n" for line in _WIDE_A.replace("m):", "m, n):").splitlines()
                ),
            },
            _MOVE_A,
            "the qualname names more than one definition",
            id="ambiguous-qualname",
        ),
        pytest.param(
            {"src/service.py": _WIDE_A, "src/moved.py": "def wide_a(value):\n    return value\n"},
            {"src/service.py": CLEAN_MODULE, "src/moved.py": _WIDE_A},
            _MOVE_A,
            "the new function already existed at HEAD",
            id="destination-existed",
        ),
        pytest.param(
            {"src/service.py": _WIDE_A},
            {"src/service.py": CLEAN_MODULE, "docs/example.txt": _WIDE_A},
            [("src/service.py::wide_a", "docs/example.txt::wide_a")],
            "a key is outside the ratchet's Python scope",
            id="out-of-scope-destination",
        ),
        pytest.param(
            {"src/service.py": _WIDE_A.replace("return a", "x = a  # type: int\n    return x")},
            {
                "src/service.py": CLEAN_MODULE,
                "src/moved.py": _WIDE_A.replace("return a", "x = a  # type: str\n    return x"),
            },
            _MOVE_A,
            "the body differs",
            id="type-comment-edited",
        ),
    ],
)
def test_a_laundering_move_is_rejected(
    tmp_path: Path,
    base: dict[str, str],
    head: dict[str, str | None],
    moves: list[tuple[str, str]],
    reason: str,
) -> None:
    """RED: each laundering path the review found rejects the move; the baseline stays."""
    _custom_world(tmp_path, base, head, moves)

    applied = _run(tmp_path, "--base-ref", "HEAD", "--apply-moves")

    assert applied.returncode == 1
    assert f"declared move rejected: {moves[0][0]} -> {moves[0][1]}: {reason}" in applied.stderr
    assert _baseline(tmp_path) == {"src/service.py": {"wide_a": ["PLR0913"]}}


def test_a_symlinked_baseline_is_refused(tmp_path: Path) -> None:
    """RED: a symlinked baseline would be looked up at the base ref under another path."""
    _scaffold(tmp_path)
    _write_module(tmp_path, _WIDE_A)
    _write_baseline(tmp_path, {"src/service.py": {"wide_a": ["PLR0913"]}})
    _commit_all(tmp_path)
    real = tmp_path / "tests" / "quality" / "elsewhere.json"
    (tmp_path / BASELINE_RELATIVE).rename(real)
    (tmp_path / BASELINE_RELATIVE).symlink_to(real.name)

    checked = _run(tmp_path, "--base-ref", "HEAD")

    assert checked.returncode == 2
    assert "complexity baseline may not be a symlink" in checked.stderr


def test_a_baseline_under_a_symlinked_directory_is_refused(tmp_path: Path) -> None:
    """RED: a symlinked ancestor would also redirect the base-ref lookup."""
    _scaffold(tmp_path)
    _write_module(tmp_path, _WIDE_A)
    _write_baseline(tmp_path, {"src/service.py": {"wide_a": ["PLR0913"]}})
    _commit_all(tmp_path)
    quality = tmp_path / "tests" / "quality"
    quality.rename(tmp_path / "tests" / "elsewhere")
    quality.symlink_to("elsewhere", target_is_directory=True)

    checked = _run(tmp_path, "--base-ref", "HEAD")

    assert checked.returncode == 2
    assert "complexity baseline may not be a symlink or sit under one" in checked.stderr


def test_a_move_cannot_add_the_destination_rules(tmp_path: Path) -> None:
    """RED: a working baseline listing rules at both keys cannot widen the moved entry."""
    _moved_world(tmp_path, _WIDE_A + "\n\n" + _WIDE_B, _BOTH_MOVED)
    _write_baseline(
        tmp_path,
        {
            "src/moved.py": {"wide_a": ["PLR0911"]},
            "src/service.py": {"wide_a": ["PLR0913"], "wide_b": ["PLR0913"]},
        },
    )

    applied = _run(tmp_path, "--base-ref", "HEAD", "--apply-moves")

    assert applied.returncode == 1
    assert (
        "declared move rejected: src/service.py::wide_a -> src/moved.py::wide_a: "
        "the rules differ from HEAD"
    ) in applied.stderr


def test_an_unparseable_source_fails_the_proof_closed(tmp_path: Path) -> None:
    """RED: a file the proof cannot parse never reads as 'the old function is gone'."""
    _custom_world(
        tmp_path,
        {"src/service.py": _WIDE_A},
        {"src/service.py": "# type: int\n" + _WIDE_A, "src/moved.py": _WIDE_A},
        _MOVE_A,
    )

    applied = _run(tmp_path, "--base-ref", "HEAD", "--apply-moves")

    assert applied.returncode == 1
    assert "a source does not parse" in applied.stderr
    assert _baseline(tmp_path) == {"src/service.py": {"wide_a": ["PLR0913"]}}
