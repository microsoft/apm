"""#7891: the --verbose retry printed for a package the host did not serve never
repeats a credential its argument carried; it names ``<your-package>`` instead."""

from __future__ import annotations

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
