"""User-scope hook commands anchor to home only where the harness shell expands it (#2821) (pure logic cases)."""

from __future__ import annotations

import os
import shlex
from pathlib import Path
from urllib.parse import urlparse

import pytest

from apm_cli.integration import targets as targets_mod
from apm_cli.integration.hook_command_paths import splice_references
from apm_cli.integration.targets import KNOWN_TARGETS, UserHookHomeReference

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-OWN-plugin-root-hook-command-vocabulary",
        "P-OWN-user-root-scoped-instruction-eligibility",
    ),
]

_VERIFIED = {
    "claude": ("command", "bash"),
    "copilot": ("command", "bash", "powershell"),  # #5904
    "gemini": ("command",),
    "kiro": ("command", "bash"),
}
# Shell-executed, no home anchoring: paths stay absolute, one shell word (#7711).
_SHELL_ONLY = {"codex": ("command",), "cursor": ("command",)}
# Registry-derived: user-scope hook targets with no verified shell capability
# (Windsurf carries no hooks since #6694).
_UNVERIFIED_WITH_USER_HOOKS = tuple(
    sorted(
        name
        for name, profile in KNOWN_TARGETS.items()
        if profile.supports_at_user_scope("hooks") and name not in {**_VERIFIED, **_SHELL_ONLY}
    )
)
_SHELL_TARGETS = sorted(
    name for name, profile in KNOWN_TARGETS.items() if profile.user_hook_home_reference
)


class TestCapabilityCatalog:
    def test_only_documented_shell_harnesses_enable_home_reference(self) -> None:
        enabled = {
            name: profile.user_hook_home_reference.shell_selectors
            for name, profile in KNOWN_TARGETS.items()
            if profile.user_hook_home_reference is not None
        }
        assert enabled == {**_VERIFIED, **_SHELL_ONLY}
        for name in _UNVERIFIED_WITH_USER_HOOKS:
            assert KNOWN_TARGETS[name].user_hook_home_reference is None
        assert not KNOWN_TARGETS["windsurf"].supports_at_user_scope("hooks")

    @pytest.mark.parametrize("name", sorted(_VERIFIED))
    def test_enabled_capability_cites_official_docs(self, name: str) -> None:
        reference = KNOWN_TARGETS[name].user_hook_home_reference
        assert reference is not None
        assert reference.reference == "$HOME"
        assert urlparse(reference.evidence).scheme == "https"
        assert KNOWN_TARGETS[name].for_scope(user_scope=True).user_hook_home_reference is reference

    @pytest.mark.parametrize("name", sorted(_SHELL_ONLY))
    def test_shell_only_capability_cites_official_docs_and_anchors_nothing(self, name: str) -> None:
        reference = KNOWN_TARGETS[name].user_hook_home_reference
        assert reference is not None
        assert reference.reference is None
        assert urlparse(reference.evidence).scheme == "https"

    def test_reference_requires_shell_field_quote_and_posix_host(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reference = UserHookHomeReference(shell_selectors=("bash",), evidence="https://x.test")
        monkeypatch.setattr(targets_mod, "_posix_shell_host", lambda: True)
        assert reference.reference_for("bash", quote='"') == "$HOME"
        assert reference.reference_for("bash", quote="") == "$HOME"
        assert reference.reference_for("bash", quote="'") is None
        assert reference.reference_for("powershell", quote="") is None
        assert reference.for_handler({"command": "./run.sh"}) is reference
        assert reference.for_handler({"command": "./run.sh", "args": []}) is None
        monkeypatch.setattr(targets_mod, "_posix_shell_host", lambda: False)
        assert reference.reference_for("bash", quote="") is None
        # #7711: a Windows host keeps every target's absolute path byte for byte.
        home = _home(monkeypatch, tmp_path / "John Doe")
        script = _script(home / ".tool")
        for name in _SHELL_TARGETS:
            assert _capability(name).anchor(script, "command", quote="") == str(script)
            assert _capability(name).earlier_spellings(home / ".tool") == ()


def test_splice_references_rejects_overlapping_edits() -> None:
    assert splice_references("a b c", [(4, 5, "z"), (0, 1, "x")]) == "x b z"
    with pytest.raises(ValueError, match="overlapping"):
        splice_references("abcdef", [(0, 3, "x"), (2, 4, "y")])


# #7711: a user hook command is one POSIX shell word, so it runs from a home folder or
# a moved tool folder whose name has a space; a plain path keeps its bytes.


def _home(monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def _script(root: Path, name: str = "start.sh") -> Path:
    script = root / "hooks" / "p" / "scripts" / name
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("#!/bin/sh\necho ran\n", encoding="ascii")
    script.chmod(0o755)
    return script


def _one_word(command: str, home: Path, script: Path) -> None:
    """A POSIX shell reads *command* as one word naming *script* (the lifecycle
    scenario test_user_hook_one_shell_word.py runs it)."""
    words = shlex.split(command)
    assert len(words) == 1, (command, words)
    assert words[0].replace("$HOME", str(home), 1) == str(script), command


def _capability(name: str) -> UserHookHomeReference:
    capability = KNOWN_TARGETS[name].user_hook_home_reference
    assert capability is not None
    return capability


posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX shell spelling (#7711)")


@posix_only
@pytest.mark.parametrize("name", _SHELL_TARGETS)
def test_a_spaced_home_command_is_one_shell_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    home = _home(monkeypatch, tmp_path / "John Doe")
    script = _script(home / ".tool")
    command = _capability(name).anchor(script, "command", quote="")

    if _capability(name).reference:
        assert command == '"$HOME"/.tool/hooks/p/scripts/start.sh'
    else:
        assert command == str(script).replace(" ", "\\ ")
    _one_word(command, home, script)


@posix_only
@pytest.mark.parametrize("name", _SHELL_TARGETS)
def test_a_spaced_tool_folder_outside_home_is_one_shell_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    home = _home(monkeypatch, tmp_path / "jdoe")
    script = _script(tmp_path / "Tool Home" / name)
    command = _capability(name).anchor(script, "command", quote="")

    assert command == str(script).replace(" ", "\\ ")
    _one_word(command, home, script)


@posix_only
@pytest.mark.parametrize("name", _SHELL_TARGETS)
@pytest.mark.parametrize("layout", ["home", "outside-home"])
def test_a_plain_path_keeps_its_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, layout: str
) -> None:
    home = _home(monkeypatch, tmp_path / "jdoe")
    root = home / ".tool" if layout == "home" else tmp_path / "ToolHome" / name
    script = _script(root)
    command = _capability(name).anchor(script, "command", quote="")

    if layout == "home" and _capability(name).reference:
        assert command == "$HOME/.tool/hooks/p/scripts/start.sh"
    else:
        assert command == str(script)
    _one_word(command, home, script)


@posix_only
@pytest.mark.parametrize(
    ("quote", "home_name", "expected"),
    [
        ('"', "John Doe", "$HOME/.claude/hooks/p/scripts/start.sh"),
        ("'", "O'Brien Doe", None),
    ],
    ids=["double", "single"],
)
def test_an_authored_quote_keeps_one_word_inside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quote: str, home_name: str, expected
) -> None:
    home = _home(monkeypatch, tmp_path / home_name)
    script = _script(home / ".claude")
    command = _capability("claude").anchor(script, "command", quote=quote)

    assert command == (expected or str(script).replace("'", "'\\''"))
    _one_word(f"{quote}{command}{quote}", home, script)


@posix_only
def test_a_control_character_in_the_path_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home(monkeypatch, tmp_path / "John Doe")
    script = home / ".claude" / "hooks" / "p" / "scripts" / "a\nb.sh"

    with pytest.raises(ValueError, match="cannot be written as one shell word"):
        _capability("claude").anchor(script, "command", quote="")


@posix_only
def test_copilot_powershell_keeps_its_earlier_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A backslash is no escape in PowerShell: the field keeps 1.0.1's bytes (a named limit)."""
    home = _home(monkeypatch, tmp_path / "John Doe")
    script = _script(home / ".copilot")

    assert (
        _capability("copilot").anchor(script, "powershell", quote="")
        == "$HOME/.copilot/hooks/p/scripts/start.sh"
    )


@posix_only
def test_earlier_spellings_pair_each_respelled_prefix_with_its_1_0_1_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home(monkeypatch, tmp_path / "John Doe")
    root = (home / ".claude").resolve()
    escaped = str(root).replace(" ", "\\ ")

    assert _capability("claude").earlier_spellings(root) == (
        (escaped, str(root)),
        ('"$HOME"', "$HOME"),
    )
    assert _capability("codex").earlier_spellings(root) == ((escaped, str(root)),)
    plain = _home(monkeypatch, tmp_path / "jdoe")
    assert _capability("claude").earlier_spellings(plain / ".claude") == ()
    # A spaced root inside a plain home: the home-relative pair, longest first.
    inside = (plain / "Tool Home" / "claude").resolve()
    assert _capability("claude").earlier_spellings(inside) == (
        (str(inside).replace(" ", "\\ "), str(inside)),
        ("$HOME/Tool\\ Home/claude", "$HOME/Tool Home/claude"),
    )
