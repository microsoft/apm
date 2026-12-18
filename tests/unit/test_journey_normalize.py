"""Golden normalisation rules shared by the lifecycle journeys (N5, N7)."""

from pathlib import PurePosixPath, PureWindowsPath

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
    # A --help after `--` belongs to the forwarded MCP server, not to APM.
    forwarded = text.replace("--frozen", "--mcp demo -- server --help")
    assert norm.golden_problems(forwarded) == ["duplicate line '|     +- wrote: .mcp.json'"]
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


def test_the_volatile_masks_keep_a_real_content_change_visible() -> None:
    """N3/N4 mask only the volatile field: a changed word, version table or unit still differs."""
    paths = {"<PROJECT>": "/tmp/p/project", "<TWINS>": "/tmp/t"}

    def golden(text: str) -> str:
        return norm.unwrap_at_paths(norm.normalize_text(text, paths), paths)

    base = "Harness: claude, in\n/tmp/p/project\n(project scope)\n"
    assert golden(base) != golden(base.replace("project scope", "user scope"))
    assert golden("To file:///tmp/t/a.git\n") != golden("To file:///tmp/t/b.git\n")
    assert golden("[i] Current version: 1.2.3\n") == golden("[i] Current version: 9.9.9\n")
    assert golden("[i] Current version: 1.2.3\n") != golden("[i] Latest version: 1.2.3\n")
    assert golden("| Version | 1.0.0 |\n") != golden("| Version | 2.0.0 |\n")
    assert golden("[+] You're already on the latest version: 1.2.3\n") == golden(
        "[+] You're already on the latest version: 9.9.9\n"
    )
    # Only the running APM's version is volatile; a package's version is content.
    assert golden("  version: 1.0.0\n") != golden("  version: 2.0.0\n")
    assert golden("(cached, fetched 6s ago)") == golden("(cached, fetched 40s ago)")
    assert golden("(cached, fetched 6s ago)") != golden("(fresh, fetched 6s ago)")


@pytest.mark.parametrize("length", [10, 40, 70])
def test_a_wrap_several_words_after_a_masked_path_is_canonical(length: int) -> None:
    """N4: the break can land later than beside the path (``... and ~`` / ``(user scope)``)."""
    root = "/t/" + "w" * length
    paths = {"<PROJECT>": root}
    words = f"Agent config for {root} (project scope) and ~ (user scope)".split()
    wrapped, line = [], ""
    for word in words:  # the list renderer's wrap at 80 columns (lens/render.py wrap)
        if line and len(line) + 1 + len(word) > 80:
            wrapped.append(line)
            line = word
        else:
            line = f"{line} {word}" if line else word
    text = "\n".join([*wrapped, line, "Harnesses: claude", "", "  NAME  KIND", ""])

    got = norm.unwrap_at_paths(norm.normalize_text(text, paths), paths)

    assert got.split("\n")[0] == (
        "Agent config for <PROJECT> (project scope) and ~ (user scope) Harnesses: claude"
    )
    assert got.split("\n")[2] == "  NAME  KIND"


def test_a_path_uri_reads_the_same_on_windows_and_posix() -> None:
    """N4: git prints a remote as a file:// URI (file:///C:/a%20b on Windows)."""
    windows = {"<TWINS>": PureWindowsPath("C:/Users/a b/twins")}
    posix = {"<TWINS>": PurePosixPath("/tmp/a b/twins")}
    assert norm.normalize_text("To file:///C:/Users/a%20b/twins/r.git", windows) == (
        "To file://<TWINS>/r.git"
    )
    assert norm.normalize_text("To file:///tmp/a%20b/twins/r.git", posix) == (
        "To file://<TWINS>/r.git"
    )


def test_only_a_commit_the_journey_made_is_masked() -> None:
    """N2: the journey's own commit reads <COMMIT>; another repository's hash stays literal."""
    own = "a0f1fbdd" + "0" * 32
    text = "[main (root-commit) a0f1fbd] Add\n| v1.0.0 | tag | a0f1fbdd |\n| main | 5888c172 |"
    assert norm.mask_commits(text, [own]) == (
        "[main (root-commit) <COMMIT>] Add\n| v1.0.0 | tag | <COMMIT> |\n| main | 5888c172 |"
    )
    # A hash sharing only the first seven digits is another revision, not an abbreviation.
    assert norm.mask_commits("| v1.0.0 | tag | a0f1fbde |", [own]) == "| v1.0.0 | tag | a0f1fbde |"
