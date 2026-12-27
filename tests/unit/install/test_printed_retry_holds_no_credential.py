"""#7891: the --verbose retry printed for a package the host did not serve never
repeats a credential its argument carried; it names ``<your-package>`` instead."""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
]

_SECRET = "FAKE0secret"
_WORD = f"https://x-access-token:{_SECRET}@github.com/o/r"


@pytest.mark.parametrize(
    ("windows", "word"),
    [(True, '"<your-package>"'), (False, "'<your-package>'")],
    ids=["windows-shell", "posix-shell"],
)
def test_the_verbose_retry_of_an_unserved_package_names_the_placeholder(
    monkeypatch: pytest.MonkeyPatch, windows: bool, word: str
) -> None:
    """5049167979: the retry quotes for the shell that runs it; cmd.exe keeps single
    quotes literally. Red at a7dc66cf: shlex.quote on every platform."""
    from types import SimpleNamespace

    from apm_cli.install.repository_access import inaccessible_package_reason
    from apm_cli.models.dependency.reference import DependencyReference

    platform = SimpleNamespace(name="nt" if windows else "posix")
    monkeypatch.setattr("apm_cli.utils.credential_rendering.os", platform)

    reason = inaccessible_package_reason(DependencyReference.parse(_WORD), _WORD, None, False)

    assert _SECRET not in reason
    assert f"apm install --verbose {word}" in reason


def test_the_hook_cleanup_retry_says_what_to_type_for_the_placeholder() -> None:
    """5049858627: the hook-cleanup retry names <your-package> and what to type there."""
    import os

    from apm_cli.commands.uninstall.recorded_targets import scoped_uninstall_remedy
    from apm_cli.core.remediation import UNINSTALL_HOOK_CONFIG_REFUSED

    placeholder = '"<your-package>"' if os.name == "nt" else "'<your-package>'"

    step = scoped_uninstall_remedy(UNINSTALL_HOOK_CONFIG_REFUSED, placeholder, user_scope=True)

    assert f"apm uninstall -g {placeholder}" in step, step
    assert "Type the package you gave in place of <your-package>" in step, step


def test_an_ado_package_cmd_would_expand_prints_as_a_package_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5049858570 (QL): on Windows, cmd.exe expands text between two percent signs even
    inside double quotes, so an Azure DevOps package whose project name holds two "%20"
    escapes prints as <your-package> with what to type there, and none of its text
    reaches the shell. Red at b9cad7a5: it printed the word double-quoted."""
    from types import SimpleNamespace

    from apm_cli.install.repository_access import inaccessible_package_reason
    from apm_cli.models.dependency.reference import DependencyReference

    monkeypatch.setattr("apm_cli.utils.credential_rendering.os", SimpleNamespace(name="nt"))
    package = "dev.azure.com/org/My%20Big%20Project/_git/repo"

    reason = inaccessible_package_reason(
        DependencyReference.parse("acme/pkg"), package, None, False
    )

    assert 'apm install --verbose "<your-package>"' in reason, reason
    assert "Type the package you gave in place of <your-package>." in reason, reason
    assert "%20" not in reason, reason


def test_a_root_a_windows_shell_would_expand_prints_its_relative_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5050152709: on Windows a --root whose absolute path a shell would expand inside
    double quotes prints the relative spelling that runs from the cwd. Red at b375226b:
    it printed the absolute path as "<path>"."""
    import os

    from apm_cli.install.root_redirect import _remedy_root_word

    cwd = tmp_path / "a$HOME"
    monkeypatch.setattr(os, "name", "nt")

    assert _remedy_root_word(cwd / "deploy", cwd) == ("deploy", None)


def test_a_root_no_spelling_keeps_literal_prints_the_placeholder_and_its_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5050152709: when every spelling of the root would expand on Windows, the remedy
    prints <deploy-root> and the step before it says what to type there."""
    import os

    from apm_cli.install.root_redirect import _remedy_root_word

    monkeypatch.setattr(os, "name", "nt")

    word, step = _remedy_root_word(tmp_path / "$HOME" / "deploy", tmp_path)

    assert word == "<deploy-root>"
    assert step is not None and step.startswith("replace <deploy-root> with the path of ")
    assert "Windows shells can interpret characters in its name" in step


def test_the_vcs_metadata_remedy_under_root_repeats_the_bound_root_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5050152709: frozen_retirement's remedy under --root uses the redirect's bound root
    word (relative spelling first, else <deploy-root> with its step). Red at b375226b: it
    printed the absolute cwd."""
    from apm_cli.core.remediation import bound_remedy_root
    from apm_cli.core.scope import set_source_root_override
    from apm_cli.install.frozen_retirement import vcs_metadata_remedy

    monkeypatch.chdir(tmp_path)
    set_source_root_override(tmp_path.parent)
    try:
        with bound_remedy_root("deploy"):
            sentence = vcs_metadata_remedy(user_scope=False).sentence()
    finally:
        set_source_root_override(None)

    assert "apm install --root deploy --no-frozen" in sentence, sentence
    assert str(tmp_path) not in sentence, sentence
