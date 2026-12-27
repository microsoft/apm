"""The retry advice of an interrupted add is a command the platform shell runs as typed (#5454)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from apm_cli.install.manifest_journal import shell_words
from apm_cli.install.root_redirect import _remedy_root_word

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


@pytest.mark.parametrize(
    ("words", "windows", "rendered"),
    [
        (["--root", "C:\\Users\\me\\deploy", "./x"], True, "--root C:\\Users\\me\\deploy ./x"),
        (["--root", "C:\\a&b\\deploy"], True, '--root "C:\\a&b\\deploy"'),
        (["--root", "C:\\My Docs|x^y"], True, '--root "C:\\My Docs|x^y"'),
        (["--skill", 'say "hi"'], True, '--skill "say ""hi"""'),
        (["--root", "/a&b/deploy"], False, "--root '/a&b/deploy'"),
        # A killed update's advice names its marketplace package (#5676).
        (["--global", "tool@mk"], True, '--global "tool@mk"'),
        (["--global", "tool@mk"], False, "--global tool@mk"),
    ],
    ids=[
        "windows-plain",
        "windows-ampersand",
        "windows-pipe-caret",
        "windows-quote",
        "posix",
        "windows-marketplace-package",
        "posix-marketplace-package",
    ],
)
def test_a_word_the_shell_would_split_or_interpret_is_quoted(
    words: list[str], windows: bool, rendered: str
) -> None:
    assert shell_words(words, windows=windows) == rendered


@pytest.mark.windows_compat
@pytest.mark.parametrize(
    "word",
    [
        "./$HOME/demo",
        "./$1/demo",
        "./${name}/demo",
        "./${/demo",
        "./$(1)/demo",
        "./$(/demo",
        "./$_/demo",
        "./$$/demo",
        "./$?/demo",
        "./$^/demo",
        "./$::/demo",
        "./$env:TEMP/demo",
        "./a`b/demo",
        "./%TEMP%/demo",
        "./%A B%/demo",
        "./%%TEMP%%/demo",
        "./%TEMP:~1%/demo",
        "./%TEMP:a=b%/demo",
        "./%=C:%/demo",
    ],
)
def test_windows_expansion_is_replaced_with_a_quoted_placeholder(word: str) -> None:
    """Both Windows shells get the placeholder as one argument."""
    assert shell_words(["--root", word, "./other"], windows=True) == '--root "<path>" ./other'


@pytest.mark.windows_compat
@pytest.mark.parametrize(
    ("word", "rendered"),
    [
        ("./100%/demo", '"./100%/demo"'),
        ("./a$/demo", '"./a$/demo"'),
        ("./a$-b/demo", '"./a$-b/demo"'),
        ("./a!b/demo", '"./a!b/demo"'),
        ("./my docs/demo", '"./my docs/demo"'),
        ("./%%/demo", '"./%%/demo"'),
        ("./a\x1b\n\x7fb/demo", "./a???b/demo"),
        ("./a$\x1bb/demo", '"<path>"'),
    ],
)
def test_windows_controls_and_literal_characters(word: str, rendered: str) -> None:
    """The renderer preserves literal words and suppresses terminal controls."""
    assert shell_words([word], windows=True) == rendered


@pytest.mark.skipif(sys.platform != "win32", reason="Windows root rendering")
@pytest.mark.windows_compat
@pytest.mark.parametrize("leaf", ["my docs", "$HOME", "%TEMP%", "a`b"])
def test_windows_remedy_root_uses_a_safe_relative_path_or_a_named_placeholder(
    tmp_path: Path, leaf: str
) -> None:
    """The root remedy tries the original cwd before asking for manual substitution."""
    cwd = tmp_path / "$HOME"
    word, before = _remedy_root_word(cwd / leaf, cwd)
    if leaf == "my docs":
        assert (word, before) == ('"my docs"', None)
    else:
        assert word == "<deploy-root>"
        assert before == (
            f"replace <deploy-root> with the path of {cwd / leaf} "
            "(Windows shells can interpret characters in its name)"
        )
