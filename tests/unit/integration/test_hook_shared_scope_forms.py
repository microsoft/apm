"""Which install scope a merged hook entry belongs to (#5595, #5637).

PROMISE: P-LAW-ownership.preserve_unowned -- in a config a HOME-rooted project
and user scope share, retiring one scope removes only its own rendering of a
package's hook and keeps the other scope's, whatever path separator the
rendering uses (owner: integration/hook_shared_scope.py).
"""

from __future__ import annotations

import pytest

from apm_cli.integration.hook_shared_scope import (
    SharedScopeOwner,
    _covered,
    entry_scope_form,
)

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


def _scan_covered(path: str, claims) -> bool:
    return path in claims or any(c.endswith("/") and path.startswith(c) for c in claims)


def _claim_index(claims):
    return frozenset(claims), frozenset(c for c in claims if c.endswith("/"))


def test_covered_matches_a_full_scan_on_mixed_exact_and_directory_claims():
    claims = [
        ".claude/hooks/pkga/scripts/a.py",
        ".claude/hooks/pkgb/",
        "/home/u/.claude/hooks/pkgc/",
        ".claude/hooks/pkgd",
        "/",
    ]
    paths = [
        ".claude/hooks/pkga/scripts/a.py",
        ".claude/hooks/pkga/scripts/b.py",
        ".claude/hooks/pkgb/x/y.sh",
        ".claude/hooks/pkgb/",
        ".claude/hooks/pkgbb/x.sh",
        "/home/u/.claude/hooks/pkgc/run.sh",
        "/home/u/.claude/hooks/pkgcc/run.sh",
        ".claude/hooks/pkgd/run.sh",
        ".claude/hooks/pkgd",
        "/etc/x",
        "relative.sh",
        "",
    ]
    for drop_root in (False, True):
        kept = [c for c in claims if not (drop_root and c == "/")]
        exact, directories = _claim_index(kept)
        for path in paths:
            assert _covered(path, exact, directories) == _scan_covered(path, kept), path


class _CountingSet(frozenset):
    lookups = 0

    def __contains__(self, item):
        type(self).lookups += 1
        return super().__contains__(item)


def test_covered_costs_depth_lookups_per_path_not_claims():
    # cost budget at S=M=50: a full scan costs S*M = 2500 comparisons.
    depth = 6
    claims = [f"d{i}/" + "/".join(f"s{j}" for j in range(depth)) + "/" for i in range(25)]
    claims += [f"f{i}/a/b.py" for i in range(25)]
    stale = [f"x{i}/" + "/".join(f"s{j}" for j in range(depth)) + "/run.sh" for i in range(50)]
    _CountingSet.lookups = 0
    exact = _CountingSet(claims)
    directories = _CountingSet(c for c in claims if c.endswith("/"))
    assert not any(_covered(path, exact, directories) for path in stale)
    assert _CountingSet.lookups <= len(stale) * (depth + 2)
