"""Which install scope a merged hook entry belongs to (#5595, #5637).

PROMISE: P-LAW-ownership.preserve_unowned -- in a config a HOME-rooted project
and user scope share, retiring one scope removes only its own rendering of a
package's hook and keeps the other scope's, whatever path separator the
rendering uses (owner: integration/hook_shared_scope.py).
"""

from __future__ import annotations

import pytest

from apm_cli.integration.hook_shared_scope import SharedScopeOwner, entry_scope_form

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def _entry(command: str, marker: str = "pkga") -> dict:
    return {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": command}],
        "_apm_source": marker,
    }


PROJECT = {
    "posix": 'python3 "${CLAUDE_PROJECT_DIR}/.claude/hooks/pkga/scripts/a.py"',
    "windows": "pwsh $env:CLAUDE_PROJECT_DIR\\.claude\\hooks\\pkga\\scripts\\a.ps1",
}
USER = {
    "posix": "python3 $HOME/.claude/hooks/pkga/scripts/a.py",
    "windows": "python3 C:\\Users\\me\\.claude\\hooks\\pkga\\scripts\\a.py",
    "windows-home": "python3 %USERPROFILE%\\.claude\\hooks\\pkga\\scripts\\a.py",
}


@pytest.mark.parametrize("form", sorted(PROJECT))
def test_a_project_rendering_is_project_scoped(form: str) -> None:
    assert entry_scope_form(_entry(PROJECT[form]), ".claude") == "project"


@pytest.mark.parametrize("form", sorted(USER))
def test_a_user_rendering_is_user_scoped(form: str) -> None:
    assert entry_scope_form(_entry(USER[form]), ".claude") == "user"


def test_an_inline_command_is_scope_neutral() -> None:
    assert entry_scope_form(_entry("echo hi"), ".claude") is None


@pytest.mark.parametrize("form", ["posix", "windows"])
@pytest.mark.parametrize("retiring_user", [False, True], ids=["project-retires", "user-retires"])
def test_each_scope_retires_only_its_own_rendering(form: str, retiring_user: bool) -> None:
    """The other scope's rendering of a shared package stays; the retiring one's goes."""
    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}), retiring_user_scope=retiring_user, root_dir=".claude"
    )
    user = USER[form]
    project = PROJECT[form]
    own, other = (user, project) if retiring_user else (project, user)
    assert owner.keeps(_entry(other)) is True
    assert owner.keeps(_entry(own)) is False
    # A package the other scope does not record is never kept.
    assert owner.keeps(_entry(other, marker="pkgz")) is False
    # An inline entry both scopes render alike stays while the other scope owns it.
    assert owner.keeps(_entry("echo hi")) is True
