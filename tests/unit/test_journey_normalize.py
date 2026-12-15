"""Golden normalisation rules shared by the lifecycle journeys (N5, N7)."""

import pytest

from tests.lifecycle.journeys import normalize as norm

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I9")]


def test_golden_rules_follow_the_o4_exemptions_and_resolve_order() -> None:
    """N5/N7: allow_repeat lines are not refused; resolve progress compares in any order."""
    text = "$ apm install --frozen\n|     +- wrote: .mcp.json\n|     +- wrote: .mcp.json\n"
    assert norm.golden_problems(text) == ["duplicate line '|     +- wrote: .mcp.json'"]
    assert norm.golden_problems(text, ["|     +- wrote: .mcp.json"]) == []
    # Help prose wraps freely (O4 skips help output); the next command is checked again.
    wrapped = "$ apm audit --help\n  [experimental]\n  [experimental]\n"
    assert norm.golden_problems(wrapped) == []
    assert norm.golden_problems(wrapped + text) == ["duplicate line '|     +- wrote: .mcp.json'"]
    first = ["[>] Resolving b...", "[>] Resolving a...", "[i] Targets: copilot"]
    second = ["[>] Resolving a...", "[>] Resolving b...", "[i] Targets: copilot"]
    assert norm.canonical(first) == norm.canonical(second)
    assert norm.canonical(["[i] x", "[i] y"]) != norm.canonical(["[i] y", "[i] x"])


def test_a_wrap_around_a_masked_path_does_not_depend_on_the_path_length() -> None:
    """N3/N4: the wrap point moves with the temp path's length; the normalized text does not."""
    paths = {"<PROJECT>": "/tmp/pytest-of-u/pytest-7/popen-gw2/w/project"}
    short = "Harness: claude, in /tmp/pytest-of-u/pytest-7/popen-gw2/w/project\n(project scope)\n"
    long = "Harness: claude, in\n/tmp/pytest-of-u/pytest-7/popen-gw2/w/project\n(project scope)\n"
    expected = "Harness: claude, in <PROJECT> (project scope)\n"
    for text in (short, long):
        assert norm.unwrap_at_paths(norm.normalize_text(text, paths), paths) == expected
    kept = "[i] Wrote <PROJECT>/apm.yml\n[+] done\n  |-- <PROJECT>/x\n"
    assert norm.unwrap_at_paths(kept, paths) == kept
    assert norm.normalize_text("(cached, fetched 11s ago)", {}) == "(cached, fetched <AGE> ago)"
