"""The user-scope link allowance of the shared link walk (#5578).

PROMISE: P-LAW-links.scope_policy -- only a user-scope command enters the
allowance; inside it, a healthy link the user owns at or below a harness root
is followed, while a dangling or looping link, or a link outside every root,
stays refused.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    first_symlink_component,
    following_user_links,
    user_link_logical_path,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-links.scope_policy"),
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    root = tmp_path / "home"
    (tmp_path / "dotfiles" / "claude").mkdir(parents=True)
    root.mkdir()
    (root / ".claude").symlink_to(tmp_path / "dotfiles" / "claude", target_is_directory=True)
    return root


def test_a_link_is_refused_outside_a_user_scope_command(home: Path) -> None:
    assert first_symlink_component(home, home / ".claude" / "settings.json") == home / ".claude"
    assert user_link_logical_path(home / ".claude" / "settings.json") is None


def test_a_healthy_link_under_a_harness_root_is_followed(home: Path, tmp_path: Path) -> None:
    deployed = home / ".claude" / "hooks" / "p.sh"
    with following_user_links([home / ".claude"]):
        assert first_symlink_component(home, deployed) is None
        assert (
            ensure_path_within(deployed, home)
            == (tmp_path / "dotfiles" / "claude" / "hooks" / "p.sh").resolve()
        )
        logical = user_link_logical_path(deployed)
    assert logical == home.resolve() / ".claude" / "hooks" / "p.sh"


@pytest.mark.parametrize("kind", ["dangling", "loop", "outside-roots"])
def test_other_links_stay_refused(home: Path, tmp_path: Path, kind: str) -> None:
    if kind == "dangling":
        link = home / ".cursor"
        link.symlink_to(tmp_path / "missing", target_is_directory=True)
    elif kind == "loop":
        link = home / ".cursor"
        link.symlink_to(link)
    else:
        link = home / "elsewhere"
        link.symlink_to(tmp_path / "dotfiles", target_is_directory=True)
    with following_user_links([home / ".claude", home / ".cursor"]):
        assert first_symlink_component(home, link / "x") == link
        with pytest.raises((PathTraversalError, OSError, RuntimeError)):
            ensure_path_within(link / "x", home)


def test_a_home_harness_root_follows_only_its_deployment_destinations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.integration.targets import user_scope_link_policy

    home = tmp_path / "home"
    (tmp_path / "out").mkdir()
    (home / ".apm" / "apm_modules").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    skills = home / "skills"
    skills.symlink_to(tmp_path / "out", target_is_directory=True)
    source = home / ".apm" / "apm_modules" / "pkg"
    source.symlink_to(tmp_path / "out", target_is_directory=True)

    with user_scope_link_policy(True):
        assert first_symlink_component(home, skills / "demo" / "SKILL.md") is None
        assert first_symlink_component(home, source / "SKILL.md") == source


def test_a_tree_removal_never_goes_through_a_user_link(home: Path) -> None:
    """Writing through a -g user link is allowed; deleting through one never is (S113)."""
    from apm_cli.utils.user_link_policy import strict_user_links

    probe = home / ".claude" / "skills"
    with following_user_links([home / ".claude"]):
        assert first_symlink_component(home, probe) is None
        strict = strict_user_links(lambda: first_symlink_component(home, probe))
        assert strict() == home / ".claude"
        assert first_symlink_component(home, probe) is None


@pytest.mark.parametrize("foreign", ["link", "target", "target-dir"])
def test_a_link_is_followed_only_when_the_user_owns_link_target_and_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, foreign: str
) -> None:
    from apm_cli.utils.path_security import followed_user_link, user_owned_link

    dotfiles = tmp_path / "dotfiles" / "claude"
    (dotfiles / "settings.json").write_text("{}\n", encoding="utf-8")
    link = home / ".claude"
    config = link / "settings.json"
    assert user_owned_link(config) and user_owned_link(link)
    owned = {
        "link": home / ".claude",
        "target": dotfiles / "settings.json",
        "target-dir": dotfiles,
    }[foreign]
    monkeypatch.setenv(
        "APM_TEST_FOREIGN_OWNED", os.pathsep.join({str(owned), str(owned.resolve())})
    )
    with following_user_links([home / ".claude"]):
        assert not followed_user_link(link) or foreign == "target"
        assert not user_owned_link(config)


def test_a_package_reference_never_escapes_into_a_linked_harness_root(
    home: Path, tmp_path: Path
) -> None:
    package = home / ".apm" / "apm_modules" / "p"
    package.mkdir(parents=True)
    escape = package / ".." / ".." / ".." / ".claude" / "x.sh"
    with following_user_links([home / ".claude"]):
        with pytest.raises(PathTraversalError):
            ensure_path_within(escape, package)
        assert ensure_path_within(home / ".claude" / "x.sh", home)


def test_a_foreign_intermediate_link_in_a_link_target_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """settings.json -> bridge/settings.json with bridge -> an owned dir: bridge is checked too."""
    from apm_cli.utils import path_security

    owned = tmp_path / "owned"
    owned.mkdir()
    (owned / "settings.json").write_text("{}\n", encoding="utf-8")
    bridge = tmp_path / "bridge"
    bridge.symlink_to(owned, target_is_directory=True)
    link = tmp_path / "settings.json"
    link.symlink_to(bridge / "settings.json")
    assert path_security.user_owned_link(link)
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        # The I/O boundary: only the bridge link itself reads as another user's.
        info = real_lstat(path, *args, **kwargs)
        if os.fspath(path) != str(bridge):
            return info
        fields = list(info[:10])
        fields[4] = 65534  # st_uid
        return os.stat_result(fields)

    monkeypatch.setattr(os, "lstat", lstat)
    assert not path_security.user_owned_link(link)


def _foreign(monkeypatch: pytest.MonkeyPatch, *paths: Path) -> None:
    monkeypatch.setenv(
        "APM_TEST_FOREIGN_OWNED",
        os.pathsep.join(dict.fromkeys(str(p) for q in paths for p in (q, q.resolve()))),
    )


@pytest.mark.parametrize("nested", [".config/opencode", ".gemini/config", ".codeium/windsurf"])
def test_a_g_write_refuses_a_foreign_link_above_a_nested_root(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nested: str
) -> None:
    """R104b (#5578): the link walk runs from HOME, not from the harness root, so a
    foreign ``~/.config`` above a missing ``~/.config/opencode`` is refused by name."""
    from apm_cli.integration import write_seam

    monkeypatch.setenv("HOME", str(home))
    parent, _, _leaf = nested.partition("/")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (home / parent).symlink_to(foreign, target_is_directory=True)
    _foreign(monkeypatch, foreign)
    root = home / nested
    with following_user_links([root]), pytest.raises(PathTraversalError, match=parent):
        write_seam.record_before_mkdir(root)
    assert sorted(foreign.iterdir()) == []


def test_a_g_write_refuses_a_directory_flipped_into_a_foreign_link_after_planning(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R104b TOCTOU (#5578): the walk runs at write time, so a rules directory replaced
    by a link to a foreign target after the first write is refused by name and the
    second write never lands there."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration import write_seam

    monkeypatch.setenv("HOME", str(home))
    rules = home / ".claude" / "rules"
    rules.mkdir(parents=True)
    foreign = tmp_path / "foreign-rules"
    foreign.mkdir()
    _foreign(monkeypatch, foreign)
    with invocation_scope(), following_user_links([home / ".claude"]):
        write_seam.record_before_write(rules / "a.md")
        (rules / "a.md").write_text("a\n", encoding="utf-8")
        shutil.rmtree(rules)
        rules.symlink_to(foreign, target_is_directory=True)
        with pytest.raises(PathTraversalError, match="rules"):
            write_seam.record_before_write(rules / "b.md")
    assert sorted(foreign.iterdir()) == []


def test_a_containment_failure_through_a_home_link_names_the_link(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5598 (RT-HK): at -g a path that leaves its base through a link under HOME is
    refused by name, never with the raw containment error."""
    monkeypatch.setenv("HOME", str(home))
    outside = tmp_path / "elsewhere"
    (outside / "windsurf").mkdir(parents=True)
    (home / ".codeium").symlink_to(outside, target_is_directory=True)
    _foreign(monkeypatch, outside)  # a link the user owns is followed (R193)
    root = home / ".codeium" / "windsurf"
    with following_user_links([root]), pytest.raises(PathTraversalError) as refused:
        ensure_path_within(root / "skills" / "x.md", home)
    message = str(refused.value)
    assert "Cannot verify containment" not in message
    assert "outside the allowed base directory" not in message
    assert ".codeium" in message


def test_a_nested_dotfiles_chain_is_followed_from_its_outer_link(
    home: Path, tmp_path: Path
) -> None:
    """~/.claude -> dotfiles/claude with dotfiles/claude/skills -> dotfiles/skills (#5598)."""
    (tmp_path / "dotfiles" / "skills" / "s").mkdir(parents=True)
    (tmp_path / "dotfiles" / "claude" / "skills").symlink_to(
        tmp_path / "dotfiles" / "skills", target_is_directory=True
    )
    deployed = home / ".claude" / "skills" / "s" / "SKILL.md"
    with following_user_links([home / ".claude"]):
        assert (
            ensure_path_within(deployed, home)
            == (tmp_path / "dotfiles" / "skills" / "s" / "SKILL.md").resolve()
        )
        package = home / ".apm" / "apm_modules" / "p"
        package.mkdir(parents=True)
        with pytest.raises(PathTraversalError):
            ensure_path_within(package / ".." / ".." / ".." / ".claude" / "skills" / "x", package)


def test_a_link_is_never_followed_when_the_apm_cache_cannot_be_located(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5648: the package/APM-tree guard fails closed when the cache root errors."""
    from apm_cli.utils.path_security import followed_user_link

    with following_user_links([home / ".claude"]):
        assert followed_user_link(home / ".claude")

    def unavailable(**_kwargs):
        raise ValueError("cache root unavailable")

    monkeypatch.setattr("apm_cli.cache.paths.get_cache_root", unavailable)
    with following_user_links([home / ".claude"]):
        assert not followed_user_link(home / ".claude")


def test_the_foreign_owner_seam_never_grants_ownership(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The test-only seam reports an impossible owner, so even a process running as
    nobody (65534) never sees a seamed path as its own."""
    from apm_cli.utils.path_security import user_owned_link

    link = home / ".claude"
    monkeypatch.setenv("APM_TEST_FOREIGN_OWNED", os.pathsep.join({str(link), str(link.resolve())}))
    monkeypatch.setattr(os, "getuid", lambda: 65534)
    assert not user_owned_link(link)


def test_each_link_is_judged_once_per_command(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cost (#5648 AUD): a -g install writing many files under one followed link walks
    that link's chain once per command, not once per file. The real owner decides; a
    later seam flip on the same, unmoved link is not re-walked within the command
    (ownership changes need root), while the next command walks it again."""
    from apm_cli.core.invocation_memo import invocation_scope

    link = home / ".claude"
    with invocation_scope(), following_user_links([link]):
        assert first_symlink_component(home, link / "f0.md") is None
        monkeypatch.setenv("APM_TEST_FOREIGN_OWNED", str(link))
        for index in range(1, 50):
            assert first_symlink_component(home, link / f"f{index}.md") is None
    with invocation_scope(), following_user_links([link]):
        assert first_symlink_component(home, link / "f0.md") == link


def test_a_link_repointed_mid_command_is_judged_afresh(home: Path, tmp_path: Path) -> None:
    """R117 / #5648 AUD (TOCTOU): the verdict is keyed by where the link points now, so a
    link re-pointed into a package mid-command is refused, not served a stale verdict."""
    from apm_cli.core.invocation_memo import invocation_scope

    package = tmp_path / "pkg"
    (package / "claude").mkdir(parents=True)
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    link = home / ".claude"
    with invocation_scope(), following_user_links([link]):
        assert first_symlink_component(home, link / "a.md") is None
        link.unlink()
        link.symlink_to(package / "claude", target_is_directory=True)
        assert first_symlink_component(home, link / "b.md") == link


def _count_link_syscalls(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    calls = {"stat": 0, "lstat": 0, "scandir": 0}
    for name in calls:
        real = getattr(os, name)

        def counted(*args, _real=real, _name=name, **kwargs):
            calls[_name] += 1
            return _real(*args, **kwargs)

        monkeypatch.setattr(os, name, counted)
    return calls


def test_no_link_anywhere_means_no_logical_walk_below_the_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cost (R198): with no link under a root, naming 50 deployed files stats nothing and
    lists each directory once per command, not one stat per component per file."""
    from apm_cli.core.invocation_memo import invocation_scope

    root = tmp_path / "home" / ".claude"
    files = [root / "skills" / f"s{index}" / "SKILL.md" for index in range(50)]
    for path in files:
        path.parent.mkdir(parents=True)
        path.write_text("x", encoding="utf-8")
    with invocation_scope(), following_user_links([root]):
        calls = _count_link_syscalls(monkeypatch)
        for _ in range(3):
            assert [user_link_logical_path(path) for path in files] == [None] * 50
    # HOME is never listed, its named entry is probed once (#5838); then one listing per
    # directory at or below the root: .claude, skills and each of the 50 skills.
    assert calls == {"stat": 0, "lstat": 1, "scandir": 2 + 50}


def test_a_link_inside_a_root_names_every_file_below_it(home: Path, tmp_path: Path) -> None:
    """The per-directory memo keeps #5578's spelling: files below a followed link inside
    a root keep the link's name; a sibling directory without a link names nothing."""
    from apm_cli.core.invocation_memo import invocation_scope

    (tmp_path / "dotfiles" / "skills").mkdir()
    real = tmp_path / "plain" / ".cursor"
    (real / "rules").mkdir(parents=True)
    (real / "skills").symlink_to(tmp_path / "dotfiles" / "skills", target_is_directory=True)
    with invocation_scope(), following_user_links([real]):
        for index in range(3):
            named = user_link_logical_path(real / "skills" / f"s{index}" / "SKILL.md")
            assert named == real.resolve() / "skills" / f"s{index}" / "SKILL.md"
            assert user_link_logical_path(real / "rules" / f"r{index}.md") is None


def test_a_g_hook_config_linked_into_a_package_is_never_resolved(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5648 review: ~/.claude/settings.json linked into a package's tree (a directory
    holding apm.yml) is a link -g does not follow, so hook merge and cleanup refuse it by
    name instead of rewriting the package's file."""
    from apm_cli.integration.hook_ownership import merge_config_target, user_link_target

    monkeypatch.setenv("HOME", str(home))
    package = home / "work" / "pkg"
    package.mkdir(parents=True)
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    target = package / "settings.json"
    target.write_text("{}\n", encoding="utf-8")
    claude = tmp_path / "dotfiles" / "claude"
    config = claude / "settings.json"
    config.symlink_to(target)
    root = home / ".claude"
    with following_user_links([root]):
        with pytest.raises(PathTraversalError, match=r"settings\.json"):
            user_link_target(root / "settings.json", root, user_scope=True)
        with pytest.raises(PathTraversalError, match=r"settings\.json"):
            merge_config_target(root / "settings.json", user_scope=True)
    assert target.read_text(encoding="utf-8") == "{}\n"


def _skills(root: Path, *names: str) -> Path:
    skills = root / "skills"
    for name in names:
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"{name}\n", encoding="utf-8")
    return skills


def _tree(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


@pytest.mark.parametrize("pinned", [True, False], ids=["posix-dirfd", "per-delete-walk"])
def test_a_g_batch_deletes_relative_to_one_verified_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    """R-198u: a batch deletes relative to the directory it verified once (posix
    dir_fd), or walks each delete (no dir_fd); either way only that directory changes."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration import write_seam

    if not pinned:
        monkeypatch.setattr(os, "supports_dir_fd", set())
    monkeypatch.setenv("HOME", str(home))
    skills = _skills(home / ".claude", "s1", "s2")
    other = tmp_path / "other"
    _skills(other, "s2")
    before = _tree(other)
    _foreign(monkeypatch, other / "skills")
    with invocation_scope(), following_user_links([home / ".claude"]):
        with write_seam.pinned_deletes():
            write_seam.unlink(skills / "s1" / "SKILL.md")
            skills.rename(skills.with_name("skills.verified"))
            skills.symlink_to(other / "skills", target_is_directory=True)
            if pinned:
                write_seam.unlink(skills / "s2" / "SKILL.md")
            else:
                with pytest.raises(PathTraversalError, match="skills"):
                    write_seam.unlink(skills / "s2" / "SKILL.md")
    assert _tree(other) == before
    verified = home / ".claude" / "skills.verified"
    assert not (verified / "s1" / "SKILL.md").exists()
    assert (verified / "s2" / "SKILL.md").exists() is not pinned


@pytest.mark.parametrize("pinned", [True, False], ids=["posix-dirfd", "per-delete-walk"])
def test_a_g_batch_judges_each_parent_link_as_the_walk_does(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    """R-198u: the batch's descent gives the walk's verdict on a link it meets."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration import write_seam

    if not pinned:
        monkeypatch.setattr(os, "supports_dir_fd", set())
    monkeypatch.setenv("HOME", str(home))
    other = tmp_path / "other"
    _skills(other, "s1")
    before = _tree(other)
    (home / ".claude" / "skills").symlink_to(other / "skills", target_is_directory=True)
    _foreign(monkeypatch, other / "skills")
    with invocation_scope(), following_user_links([home / ".claude"]):
        with write_seam.pinned_deletes(), pytest.raises(PathTraversalError, match="skills"):
            write_seam.rmdir(home / ".claude" / "skills" / "s1")
    assert _tree(other) == before


@pytest.mark.parametrize("pinned", [True, False], ids=["posix-dirfd", "per-delete-walk"])
def test_a_g_batch_judges_the_final_component_as_the_walk_does(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    """R-198u: the final component gets the walk's verdict at delete time."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration import write_seam

    if not pinned:
        monkeypatch.setattr(os, "supports_dir_fd", set())
    monkeypatch.setenv("HOME", str(home))
    skills = _skills(home / ".claude", "s1")
    target = tmp_path / "other.md"
    target.write_text("keep\n", encoding="utf-8")
    (skills / "s1" / "SKILL.md").unlink()
    (skills / "s1" / "SKILL.md").symlink_to(target)
    _foreign(monkeypatch, skills / "s1" / "SKILL.md")
    with invocation_scope(), following_user_links([home / ".claude"]):
        with write_seam.pinned_deletes(), pytest.raises(PathTraversalError, match=r"SKILL\.md"):
            write_seam.unlink(skills / "s1" / "SKILL.md")
    assert (skills / "s1" / "SKILL.md").is_symlink()
    assert target.read_text(encoding="utf-8") == "keep\n"


def test_a_g_batch_follows_a_linked_claude_and_closes_every_descriptor(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-198u: the dotfiles ~/.claude (#5598) is followed, and every held descriptor
    closes when the batch ends, here on an exception."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration import write_seam

    monkeypatch.setenv("HOME", str(home))
    skills = _skills(home / ".claude", "s1", "s2")
    open_before = len(os.listdir("/dev/fd"))
    with invocation_scope(), following_user_links([home / ".claude"]):
        with pytest.raises(RuntimeError), write_seam.pinned_deletes():
            write_seam.unlink(skills / "s1" / "SKILL.md")
            write_seam.rmdir(skills / "s1")
            assert len(os.listdir("/dev/fd")) > open_before
            raise RuntimeError("stop")
    assert len(os.listdir("/dev/fd")) == open_before
    assert not (tmp_path / "dotfiles" / "claude" / "skills" / "s1").exists()
    assert (tmp_path / "dotfiles" / "claude" / "skills" / "s2" / "SKILL.md").exists()


@pytest.mark.parametrize(
    "below", ["skills/pkg", "hooks/pkg", "skills/pkg/sub"], ids=["skill", "hook", "nested"]
)
def test_a_g_delete_goes_only_through_a_harness_root_link_never_one_below_it(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, below: str
) -> None:
    """R-198u (S113): a later -g delete batch meets a directory below the harness root
    that is now a link the user owns: it is refused by name and nothing it names changes."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration import write_seam

    monkeypatch.setenv("HOME", str(home))
    claude = home / ".claude"
    target = claude / below
    target.mkdir(parents=True)
    (target / "a.md").write_text("a\n", encoding="utf-8")
    (target / "b.md").write_text("b\n", encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    (other / "b.md").write_text("theirs\n", encoding="utf-8")
    (other / "user.txt").write_text("mine\n", encoding="utf-8")
    before = _tree(other)
    with invocation_scope(), following_user_links([claude]):
        with write_seam.pinned_deletes():
            write_seam.unlink(target / "a.md")
        target.rename(target.with_name(target.name + ".moved"))
        target.symlink_to(other, target_is_directory=True)
        with write_seam.pinned_deletes(), pytest.raises(PathTraversalError, match=below):
            write_seam.unlink(target / "b.md")
    assert _tree(other) == before


def test_a_g_batch_opens_a_root_link_only_as_the_identity_its_verdict_judged(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-198u: ~/.claude names another tree, then the dotfiles tree while it is judged,
    then the other tree again when it is opened: the open must be the judged directory,
    so the delete is refused by name and nothing changes in either tree."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration import write_seam

    monkeypatch.setenv("HOME", str(home))
    claude = home / ".claude"
    dotfiles = tmp_path / "dotfiles" / "claude"
    _skills(dotfiles, "s1")
    other = tmp_path / "other"
    _skills(other, "s1")
    claude.unlink()
    claude.symlink_to(other, target_is_directory=True)
    _foreign(monkeypatch, other)
    before = (_tree(other), _tree(dotfiles))

    def point(target: Path) -> None:
        claude.unlink()
        claude.symlink_to(target, target_is_directory=True)

    real_stat, real_open = os.stat, os.open
    state = {"judged": False, "opened": False}

    def stat(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if not state["judged"] and os.fspath(path) == str(claude) and not args and not kwargs:
            state["judged"] = True  # the identity read saw the other tree; judge the dotfiles
            point(dotfiles)
        return result

    def open_(path, flags, *args, **kwargs):
        if (
            state["judged"]
            and not state["opened"]
            and os.fspath(path) == ".claude"
            and not flags & os.O_NOFOLLOW
        ):
            state["opened"] = True
            point(other)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(os, "open", open_)
    with invocation_scope(), following_user_links([claude]):
        with write_seam.pinned_deletes(), pytest.raises(PathTraversalError, match="claude"):
            write_seam.unlink(claude / "skills" / "s1" / "SKILL.md")
    assert state["judged"]
    assert (_tree(other), _tree(dotfiles)) == before


@pytest.mark.parametrize("read_first", [False, True], ids=["judged-first", "read-before"])
def test_a_g_link_verdict_is_about_the_exact_chain_it_judged(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_first: bool
) -> None:
    """R-198u: ~/.claude reaches the dotfiles through a second link; that hop is
    replaced (same target, new link) while the chain is judged, so the verdict is
    not about the chain now there: the delete is refused by name and not memoized.
    *read_first* lstats the hop once more before the delete judges it, as another
    reader may (the order a single-shot swap depended on)."""
    from apm_cli.core.invocation_memo import invocation_memo, invocation_scope
    from apm_cli.integration import write_seam

    monkeypatch.setenv("HOME", str(home))
    claude = home / ".claude"
    dotfiles = tmp_path / "dotfiles" / "claude"
    _skills(dotfiles, "s1")
    hop = tmp_path / "hop"
    hop.symlink_to(dotfiles, target_is_directory=True)
    claude.unlink()
    claude.symlink_to(hop, target_is_directory=True)
    before = _tree(dotfiles)
    real_lstat = os.lstat
    inodes = [real_lstat(hop).st_ino]
    deleting = []

    def replace_hop() -> None:
        # The old link moves aside, never unlinked, so no later link can be handed a
        # judged inode back (Linux reuses a freed inode at once): the new link at the
        # hop is a chain the verdict has never seen, whatever the clock tick.
        os.rename(hop, tmp_path / f"judged-hop-{len(inodes)}")
        hop.symlink_to(dotfiles, target_is_directory=True)
        inodes.append(real_lstat(hop).st_ino)

    def lstat(path, *args, **kwargs):
        # While the delete runs, every read of the hop is followed by a new link to the
        # same target: no two reads see the same link, whatever reads it first.
        result = real_lstat(path, *args, **kwargs)
        if deleting and os.fspath(path) == str(hop):
            replace_hop()
        return result

    monkeypatch.setattr(os, "lstat", lstat)
    with invocation_scope(), following_user_links([claude]):
        with write_seam.pinned_deletes(), pytest.raises(PathTraversalError, match="claude"):
            deleting.append(True)
            replace_hop()  # after the scope judged it: the delete never reads that link
            if read_first:
                os.lstat(hop)
            write_seam.unlink(claude / "skills" / "s1" / "SKILL.md")
        deleting.clear()
        memo = invocation_memo("path-security-followed-user-link") or {}
        assert not [key for key in memo if key[0] == str(claude)]
    assert len(inodes) > 2 and len(set(inodes)) == len(inodes), inodes
    assert _tree(dotfiles) == before


@pytest.mark.parametrize("swap", ["other-directory", "respelled"])
def test_a_g_hop_repointed_while_judged_is_refused_on_a_reused_inode(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap: str
) -> None:
    """R-198u: while the delete judges the chain, the hop is re-pointed by unlink plus
    symlink (the path that may reuse its inode). *other-directory* points it at another
    dotfiles tree; *respelled* at the same tree by another spelling, with the hop's lstat
    still answering the judged link's stat, as a reused inode within one clock tick does:
    only the hop's readlink bytes tell the chains apart. Refused by name, nothing
    memoized, both trees unchanged."""
    from apm_cli.core.invocation_memo import invocation_memo, invocation_scope
    from apm_cli.integration import write_seam

    monkeypatch.setenv("HOME", str(home))
    claude = home / ".claude"
    dotfiles = tmp_path / "dotfiles" / "claude"
    other = tmp_path / "other" / "claude"
    _skills(dotfiles, "s1")
    _skills(other, "s1")
    hop = tmp_path / "hop"
    hop.symlink_to(dotfiles, target_is_directory=True)
    claude.unlink()
    claude.symlink_to(hop, target_is_directory=True)
    targets = {
        "other-directory": [str(other), str(dotfiles)],
        "respelled": [os.path.join("dotfiles", "..", "dotfiles", "claude"), str(dotfiles)],
    }[swap]
    before = (_tree(dotfiles), _tree(other))
    real_lstat = os.lstat
    judged = []
    deleting = []

    def lstat(path, *args, **kwargs):
        if not (deleting and os.fspath(path) == str(hop)):
            return real_lstat(path, *args, **kwargs)
        # Every read of the hop re-points it (unlink, then symlink: no os.replace).
        judged.append(real_lstat(path, *args, **kwargs))
        hop.unlink()
        hop.symlink_to(targets[len(judged) % 2], target_is_directory=True)
        return judged[0] if swap == "respelled" else judged[-1]

    monkeypatch.setattr(os, "lstat", lstat)
    with invocation_scope(), following_user_links([claude]):
        with write_seam.pinned_deletes(), pytest.raises(PathTraversalError, match="claude"):
            deleting.append(True)
            write_seam.unlink(claude / "skills" / "s1" / "SKILL.md")
        deleting.clear()
        memo = invocation_memo("path-security-followed-user-link") or {}
        assert not [key for key in memo if key[0] == str(claude)]
    assert judged
    assert (_tree(dotfiles), _tree(other)) == before


def test_a_g_delete_opens_only_the_directory_its_memoized_verdict_judged(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-198u: the verdict on ~/.claude's chain is memoized, then, after it is judged and
    before the delete opens the link, the hop is re-pointed at ANOTHER dotfiles tree.
    The open binds to the judged directory (the fstat check against the verdict's key,
    or the preflight's pinned descriptor): the delete is refused, or lands only in the
    judged tree, and the other tree's bytes never change."""
    from apm_cli.core.invocation_memo import invocation_memo, invocation_scope
    from apm_cli.integration import write_seam

    monkeypatch.setenv("HOME", str(home))
    claude = home / ".claude"
    dotfiles = tmp_path / "dotfiles" / "claude"
    other = tmp_path / "other" / "claude"
    _skills(dotfiles, "s1")
    _skills(other, "s1")
    hop = tmp_path / "hop"
    hop.symlink_to(dotfiles, target_is_directory=True)
    claude.unlink()
    claude.symlink_to(hop, target_is_directory=True)
    other_before = _tree(other)
    real_open = os.open
    swapped = []
    deleting = []

    def open_(path, flags, *args, **kwargs):
        name = os.fspath(path)
        follows = not flags & os.O_NOFOLLOW
        if deleting and not swapped and follows and name in (claude.name, str(claude)):
            # Judged, not yet opened: the hop now names the other tree (the old link
            # moves aside, so its inode is never handed back).
            os.rename(hop, tmp_path / "judged-hop")
            hop.symlink_to(other, target_is_directory=True)
            swapped.append(name)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_)
    with invocation_scope(), following_user_links([claude]):
        with write_seam.pinned_deletes():
            deleting.append(True)
            try:
                write_seam.unlink(claude / "skills" / "s1" / "SKILL.md")
                refused = False
            except PathTraversalError:
                refused = True
        memo = invocation_memo("path-security-followed-user-link") or {}

    assert swapped, "the delete never opened the judged link"
    assert any(key[0] == str(claude) for key in memo) or refused, memo
    assert _tree(other) == other_before
    assert refused or not (dotfiles / "skills" / "s1" / "SKILL.md").exists()


def test_a_g_batch_never_opens_a_judged_link_whose_identity_cannot_be_read(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-198u: under HOME a link the batch would follow is opened only with a readable
    identity; when it cannot be read the delete is refused by name (fail closed)."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration import write_seam

    monkeypatch.setenv("HOME", str(home))
    claude = home / ".claude"
    _skills(claude, "s1")
    before = _tree(tmp_path / "dotfiles")
    real_stat = os.stat
    failed = []

    def stat(path, *args, **kwargs):
        if not failed and os.fspath(path) == str(claude) and not args and not kwargs:
            failed.append(True)
            raise PermissionError("identity unreadable")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    with invocation_scope(), following_user_links([claude]):
        with write_seam.pinned_deletes(), pytest.raises(PathTraversalError, match="claude"):
            write_seam.unlink(claude / "skills" / "s1" / "SKILL.md")
    assert failed
    assert _tree(tmp_path / "dotfiles") == before


def test_home_is_recognized_even_when_resolving_it_fails(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6054: the user scope's source root is compared lexically first, so a resolve
    error never re-admits HOME."""
    import os as _os

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.core.scope import InstallScope, get_source_root, is_user_scope_source_root

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    real = _os.path.realpath

    def failing(path, *args, **kwargs):
        if _os.fspath(path).startswith(str(home)):
            raise OSError("resolve failed")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(_os.path, "realpath", failing)

    with invocation_scope():
        assert is_user_scope_source_root(home) is False  # project scope never asked
        get_source_root(InstallScope.USER)
        assert is_user_scope_source_root(home) is True
        assert is_user_scope_source_root(home / ".apm") is False


def _listed_dirs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    listed: list[str] = []
    real = os.scandir

    def recording(path=".", *args, **kwargs):
        listed.append(os.path.abspath(os.fspath(path)))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", recording)
    return listed


@pytest.mark.parametrize("unrelated", [False, True], ids=["home-as-is", "new-home-entry"])
def test_home_is_never_listed_so_its_unrelated_entries_never_enter_the_reads(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unrelated: bool
) -> None:
    """#5838 D0a: a new top-level HOME entry leaves the link checks' reads unchanged."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils.path_security import (
        close_preflight_link_pins,
        pin_user_links_before_changes,
    )

    monkeypatch.setenv("HOME", str(home))
    deployed = home / ".claude" / "skills" / "s0" / "SKILL.md"
    deployed.parent.mkdir(parents=True)
    deployed.write_text("x", encoding="utf-8")
    if unrelated:
        (home / "Downloads").mkdir()
        (home / "notes.txt").write_text("mine\n", encoding="utf-8")
    with invocation_scope(), following_user_links([home / ".claude"]):
        listed = _listed_dirs(monkeypatch)
        refusal = pin_user_links_before_changes([deployed])
        logical = user_link_logical_path(deployed)
        close_preflight_link_pins()

    assert refusal is None
    assert logical == home / ".claude" / "skills" / "s0" / "SKILL.md"
    assert str(home) not in listed


def test_apm_creating_a_named_component_is_probed_again(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD D0a: a named probe never outlives APM's own create of that component (or
    of a missing parent): the write seam drops it, so the next answer is fresh."""
    from apm_cli.core.invocation_memo import invocation_memo, invocation_scope
    from apm_cli.integration import write_seam
    from apm_cli.utils import path_security

    monkeypatch.setenv("HOME", str(home))
    config = home / ".config"
    opencode = config / "opencode"
    with invocation_scope(), following_user_links([opencode]):
        assert path_security._named_link(str(config)) is None  # missing
        write_seam.mkdir(opencode, parents=True)
        memo = dict(invocation_memo("path-security-named-links") or {})
        answer = path_security._named_link(str(config))

    assert str(config) not in memo
    assert answer is False
    assert opencode.is_dir()


@pytest.mark.skipif(sys.platform != "darwin", reason="case-insensitive default APFS")
def test_an_alias_spelling_of_a_linked_home_entry_is_still_a_link(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD D0a: ~/.CONFIG reaches ~/.config on a case-insensitive volume; the named
    probe lstats that spelling, so a linked ~/.config is still judged a link."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import path_security

    dotfiles = tmp_path / "dotfiles"
    (dotfiles / "opencode").mkdir(parents=True)
    (home / ".config").symlink_to(dotfiles, target_is_directory=True)
    if not (home / ".CONFIG").exists():
        pytest.skip("case-sensitive volume")
    monkeypatch.setenv("HOME", str(home))
    with invocation_scope(), following_user_links([home / ".config" / "opencode"]):
        alias = path_security._named_link(str(home / ".CONFIG"))
        exact = path_security._named_link(str(home / ".config"))

    assert (alias, exact) == (True, True)
    assert (home / ".CONFIG" / "opencode").is_dir()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_a_link_apm_creates_at_a_probed_name_is_then_judged_a_link(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD D0a-1: a cached "absent" never outlives a link APM itself creates at that
    name in the same command (release_held drops the probe before every link)."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import path_security
    from apm_cli.utils.file_ops import robust_copy_entry

    linked = tmp_path / "linked-copilot"
    linked.mkdir()
    source_link = tmp_path / "staged-link"
    source_link.symlink_to(linked, target_is_directory=True)
    copilot = home / ".copilot"
    monkeypatch.setenv("HOME", str(home))
    with invocation_scope(), following_user_links([copilot]):
        before = path_security._named_link(str(copilot))
        robust_copy_entry(source_link, copilot)
        after = path_security._names_link(str(copilot))

    assert before is None
    assert after is True
    assert copilot.is_symlink()


def test_a_write_keeps_an_existing_ancestor_probe_and_drops_the_rest(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD D0a-3: forget_named drops the written path, its descendants and only the
    ancestors probed as absent; a change below an existing entry cannot make it a link."""
    from apm_cli.core.invocation_memo import invocation_memo, invocation_scope
    from apm_cli.utils import path_security

    monkeypatch.setenv("HOME", str(home))
    config = home / ".config"
    config.mkdir()
    tool, deep = config / "tool", config / "tool" / "sub"
    with invocation_scope(), following_user_links([config / "tool"]):
        for probed in (config, tool, deep):
            path_security._named_link(str(probed))  # present, absent, absent
        path_security.forget_named(tool)
        kept = dict(invocation_memo("path-security-named-links") or {})

    assert kept == {str(config): False}
    assert config.is_dir() and not tool.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_a_named_probe_has_the_listing_memos_in_command_window_and_no_more(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD D0a-3 (TOCTOU): a link another process swaps in after the probe is seen by
    neither the named probe nor the directory-listing memo until user code clears the
    command's memos; the named probe adds no window the listing memo did not have."""
    from apm_cli.core.invocation_memo import forget_invocation_memos, invocation_scope
    from apm_cli.utils import path_security

    monkeypatch.setenv("HOME", str(home))
    config = home / ".config"
    (config / "tool").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    named, listed = str(config), str(home / ".claude" / "x")
    (home / ".claude" / "x").mkdir()
    with invocation_scope(), following_user_links([config / "tool", home / ".claude"]):
        before = (path_security._named_link(named), path_security._names_link(listed))
        for path in (config, home / ".claude" / "x"):
            shutil.rmtree(path)
            path.symlink_to(elsewhere, target_is_directory=True)  # another process
        stale = (path_security._named_link(named), path_security._names_link(listed))
        forget_invocation_memos()
        fresh = (path_security._named_link(named), path_security._names_link(listed))

    assert before == stale == (False, False)
    assert fresh == (True, True)
    assert config.is_symlink()


@pytest.mark.parametrize(
    ("kind", "said"),
    [
        ("loop", "it resolves nowhere (it is a symlink loop)"),
        ("dangling", "it resolves nowhere (its target does not exist)"),
        ("unsearchable", "it cannot be followed (EACCES: Permission denied)"),
    ],
)
def test_the_g_preflight_names_why_a_hooks_link_cannot_be_followed(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, said: str
) -> None:
    """#7279: the -g delete preflight refuses a hooks link it cannot follow, naming the
    link by its absolute path and the cause: a loop or a missing target resolves nowhere;
    a folder without search permission is named as itself, never read as absent."""
    from apm_cli.utils.path_security import (
        close_preflight_link_pins,
        following_user_links,
        pin_user_links_before_changes,
    )

    if kind == "unsearchable" and os.geteuid() == 0:
        pytest.skip("chmod 000 is not enforced for root")
    monkeypatch.setenv("HOME", str(home))
    root = home / ".copilot"
    root.mkdir()
    link = root / "hooks"
    target = tmp_path / "dotfiles-hooks"
    target.mkdir()
    os.symlink(
        "hooks" if kind == "loop" else target if kind == "unsearchable" else tmp_path / "gone", link
    )
    deployed = link / "nb" / "scripts" / "check.sh"
    if kind == "unsearchable":
        root.chmod(0)
    try:
        with following_user_links([root]):
            refusal = pin_user_links_before_changes([deployed])
            close_preflight_link_pins()
    finally:
        root.chmod(0o755)

    assert refusal is not None
    assert refusal.startswith(f"Refusing to remove through the link {link}"), refusal
    assert said in refusal, refusal
    if kind == "unsearchable":
        assert "resolves nowhere" not in refusal, refusal
        assert refusal.endswith("Make its target reachable, then retry."), refusal
    else:
        assert "Point it at the directory it named" in refusal, refusal


def test_a_link_that_resolves_is_not_refused(home: Path, tmp_path: Path) -> None:
    from apm_cli.utils.user_link_policy import unresolved_link_refusal

    target = tmp_path / "dotfiles-hooks"
    target.mkdir()
    link = home / ".copilot" / "hooks"
    link.parent.mkdir(parents=True)
    os.symlink(target, link)

    assert unresolved_link_refusal(link) is None


def test_logical_home_path_handles_symlinked_home_and_root_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.utils.path_security import _home_spellings, logical_home_path

    real_home = tmp_path / "real-home"
    real_home.mkdir()
    sym_home = tmp_path / "sym-home"
    sym_home.symlink_to(real_home)
    resolved_real = real_home.resolve()

    # HOME set to symlink: roots strictly below real HOME rebase; HOME itself
    # rebases only when allow_home=True; unrelated paths stay None.
    monkeypatch.setenv("HOME", str(sym_home))
    with following_user_links([sym_home / ".claude"]):
        assert logical_home_path(resolved_real / ".claude" / "skills") == (
            sym_home / ".claude" / "skills"
        )
        assert logical_home_path(resolved_real) is None
        assert logical_home_path(resolved_real, allow_home=True) == sym_home
        assert logical_home_path(tmp_path / "elsewhere") is None
        # Unrelated link under the resolved home remains refused.
        other = real_home / "elsewhere"
        other.symlink_to(tmp_path, target_is_directory=True)
        assert first_symlink_component(resolved_real, other / "file") == other

    # HOME=/ from a non-root working directory never rebases against cwd.
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("HOME", "/")
    assert _home_spellings() == ("", "")
    with following_user_links([cwd / ".claude"]):
        assert logical_home_path(cwd / ".claude" / "skills") is None
        assert logical_home_path(cwd, allow_home=True) is None


def test_a_symlinked_home_rebase_still_refuses_a_link_the_user_does_not_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7488: rebasing a resolved-HOME root to the configured HOME admits only the
    user's own link. A foreign link under the real HOME that redirects inside HOME
    (so containment alone would pass) stays refused, even when it is one of the
    links being followed: ownership alone decides."""
    from apm_cli.integration.base_integrator import BaseIntegrator

    real_home = tmp_path / "real-home"
    (real_home / ".ssh").mkdir(parents=True)
    sym_home = tmp_path / "sym-home"
    sym_home.symlink_to(real_home)
    dotfiles = tmp_path / "dotfiles" / "claude"
    dotfiles.mkdir(parents=True)
    (real_home / ".claude").symlink_to(dotfiles, target_is_directory=True)
    (real_home / ".github").symlink_to(real_home / ".ssh", target_is_directory=True)
    monkeypatch.setenv("HOME", str(sym_home))
    resolved_home = real_home.resolve()
    prefixes = (".claude/", ".github/")
    followed = [sym_home / ".claude", sym_home / ".github"]

    # Control: while the user owns it, the followed .github link is admitted.
    with following_user_links(followed):
        assert BaseIntegrator.validate_deploy_path(
            ".github/skills/demo/SKILL.md", resolved_home, prefixes
        )

    _foreign(monkeypatch, real_home / ".github")
    with following_user_links(followed):
        assert BaseIntegrator.validate_deploy_path(
            ".claude/skills/demo/SKILL.md", resolved_home, prefixes
        )
        assert not BaseIntegrator.validate_deploy_path(
            ".github/skills/demo/SKILL.md", resolved_home, prefixes
        )
