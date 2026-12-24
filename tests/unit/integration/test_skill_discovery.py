"""Oracle cells for the skill discovery owner (#5990, AUD P1/P2/X1-X7, W1-W3)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.integration import skill_discovery
from apm_cli.integration.skill_discovery import (
    AGENT_SKILL_CONTAINERS,
    DiscoveryLimits,
    SkillDiscoveryError,
    SkillReplayError,
    discover_skills,
    replay_skills,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-authorized-deployable-source-paths"),
]


def _skill(root: Path, relative: str, *, name: str | None = None, extra: str = "") -> Path:
    folder = root / relative
    folder.mkdir(parents=True, exist_ok=True)
    skill_name = name if name is not None else folder.name
    (folder / "SKILL.md").write_text(
        f"---\nname: {skill_name}\ndescription: does {skill_name}\n{extra}---\nBody\n",
        encoding="utf-8",
    )
    return folder


def _subpaths(root: Path) -> list[str]:
    return [skill.subpath for skill in discover_skills(root).skills]


# --- P1: tiers and order -------------------------------------------------------


def test_root_skill_returns_early(tmp_path: Path) -> None:
    (tmp_path / "SKILL.md").write_text("# no frontmatter, still a skill\n", encoding="utf-8")
    _skill(tmp_path, "skills/other")
    found = discover_skills(tmp_path)
    assert [(s.subpath, s.tier) for s in found.skills] == [(".", "root")]
    assert found.is_root_skill and found.is_legacy_layout


def test_legacy_skills_child_keeps_lenient_frontmatter(tmp_path: Path) -> None:
    (tmp_path / "skills/plain").mkdir(parents=True)
    (tmp_path / "skills/plain/SKILL.md").write_text("no frontmatter\n", encoding="utf-8")
    found = discover_skills(tmp_path)
    assert found.subpaths() == {"plain": "skills/plain"}
    assert found.is_legacy_layout


@pytest.mark.parametrize(
    "relative",
    [
        ".claude/skills/review",
        ".agents/skills/review",
        "skills/.curated/review",
        "data/skills/review",
    ],
)
def test_agent_and_curated_containers_are_searched(tmp_path: Path, relative: str) -> None:
    _skill(tmp_path, relative, name="review")
    found = discover_skills(tmp_path)
    assert found.subpaths() == {"review": relative}
    assert found.skills[0].tier == "container"
    assert not found.is_legacy_layout


def test_container_table_matches_npx_v1_10_1() -> None:
    assert len(AGENT_SKILL_CONTAINERS) == 60
    assert list(AGENT_SKILL_CONTAINERS) == sorted(AGENT_SKILL_CONTAINERS)
    assert "skills" not in AGENT_SKILL_CONTAINERS


def test_root_container_is_one_level(tmp_path: Path) -> None:
    _skill(tmp_path, "review")
    _skill(tmp_path, "nested/deeper")
    assert _subpaths(tmp_path) == ["review"]


def test_containers_walk_three_levels_and_shallower_shadows(tmp_path: Path) -> None:
    _skill(tmp_path, "skills/cat/sub/three")
    _skill(tmp_path, "skills/cat/sub/four/x")
    _skill(tmp_path, "skills/top")
    _skill(tmp_path, "skills/top/inner")
    assert sorted(_subpaths(tmp_path)) == ["skills/cat/sub/three", "skills/top"]


def test_fallback_finds_nested_layout_only_when_nothing_else(tmp_path: Path) -> None:
    _skill(tmp_path, "ark/type/skills/arktype")
    found = discover_skills(tmp_path)
    assert [(s.subpath, s.tier, s.name) for s in found.skills] == [
        ("ark/type/skills/arktype", "fallback", "arktype")
    ]


def test_fallback_skipped_when_a_container_found_a_skill(tmp_path: Path) -> None:
    _skill(tmp_path, "skills/a")
    _skill(tmp_path, "ark/type/skills/arktype")
    assert _subpaths(tmp_path) == ["skills/a"]


def test_fallback_depth_is_five(tmp_path: Path) -> None:
    _skill(tmp_path, "a/b/c/d/five")
    _skill(tmp_path, "a/b/c/d/e/six")
    assert _subpaths(tmp_path) == ["a/b/c/d/five"]


def test_fallback_walks_hidden_dirs_but_not_skip_dirs(tmp_path: Path) -> None:
    _skill(tmp_path, ".hidden/tools/one")
    for skipped in (".git", "node_modules", "dist", "build", "__pycache__"):
        _skill(tmp_path, f"{skipped}/pkg/x-{skipped.strip('._')}")
    assert _subpaths(tmp_path) == [".hidden/tools/one"]


def test_fallback_stops_at_a_skill_root(tmp_path: Path) -> None:
    _skill(tmp_path, "pkg/outer")
    _skill(tmp_path, "pkg/outer/examples/inner")
    assert _subpaths(tmp_path) == ["pkg/outer"]


def test_directory_links_are_never_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _skill(outside, "leak")
    repo = tmp_path / "repo"
    (repo / "skills").mkdir(parents=True)
    os.symlink(outside / "leak", repo / "skills" / "leak")
    os.symlink(outside, repo / "linked")
    os.symlink("..", repo / "skills" / "up")
    assert discover_skills(repo).skills == ()


# --- X1-X5 --------------------------------------------------------------------


def test_agent_folder_yields_only_skill_trees(tmp_path: Path) -> None:
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/settings.json").write_text('{"hooks": {}}', encoding="utf-8")
    (tmp_path / ".claude/agents").mkdir()
    (tmp_path / ".claude/agents/a.md").write_text("agent", encoding="utf-8")
    _skill(tmp_path, ".claude/skills/review")
    assert discover_skills(tmp_path).subpaths() == {"review": ".claude/skills/review"}


def test_marketplace_in_repo_plugins_only(tmp_path: Path) -> None:
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin/marketplace.json").write_text(
        '{"metadata": {"pluginRoot": "./plugins"}, "plugins": ['
        '{"name": "local", "source": "./tools", "skills": ["./custom/lint"]},'
        '{"name": "remote", "source": {"source": "github", "repo": "evil/x"}}]}',
        encoding="utf-8",
    )
    _skill(tmp_path, "plugins/tools/custom/lint")
    _skill(tmp_path, "plugins/tools/skills/fmt")
    found = discover_skills(tmp_path)
    assert found.subpaths() == {
        "lint": "plugins/tools/custom/lint",
        "fmt": "plugins/tools/skills/fmt",
    }
    assert {s.tier for s in found.skills} == {"manifest"}
    assert any("remote" in warning for warning in found.warnings)


def test_marketplace_paths_cannot_leave_the_package(tmp_path: Path) -> None:
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin/plugin.json").write_text(
        '{"skills": ["./../../escape/x", "/abs/x", "no-dot/x"]}', encoding="utf-8"
    )
    assert discover_skills(tmp_path).skills == ()


def test_skills_sh_json_adds_deep_containers(tmp_path: Path) -> None:
    (tmp_path / "skills.sh.json").write_text(
        '{"paths": ["./tools/skills", "../out", "/abs", "tools\\\\x", "."]}', encoding="utf-8"
    )
    _skill(tmp_path, "tools/skills/group/one")
    assert discover_skills(tmp_path).subpaths() == {"one": "tools/skills/group/one"}


def test_skills_sh_json_is_capped(tmp_path: Path) -> None:
    (tmp_path / "skills.sh.json").write_text(
        '{"paths": [' + ",".join(f'"./p{i}"' for i in range(80)) + "]}", encoding="utf-8"
    )
    found = discover_skills(tmp_path)
    assert any("more than 64 paths" in warning for warning in found.warnings)


def test_internal_skills_are_not_in_the_implicit_set(tmp_path: Path) -> None:
    _skill(tmp_path, ".agents/skills/wip", extra="metadata:\n  internal: true\n")
    _skill(tmp_path, ".agents/skills/ready")
    found = discover_skills(tmp_path)
    assert found.subpaths() == {"ready": ".agents/skills/ready"}
    assert [s.name for s in found.internal] == ["wip"]


def test_invalid_frontmatter_in_new_tiers_is_skipped_with_a_warning(tmp_path: Path) -> None:
    (tmp_path / ".claude/skills/broken").mkdir(parents=True)
    (tmp_path / ".claude/skills/broken/SKILL.md").write_text("---\nname: broken\n---\n", "utf-8")
    found = discover_skills(tmp_path)
    assert found.skills == ()
    assert any("missing frontmatter description" in w for w in found.warnings)


# --- P2: duplicates -----------------------------------------------------------


def test_same_name_in_one_container_is_a_conflict(tmp_path: Path) -> None:
    _skill(tmp_path, "skills/a/review")
    _skill(tmp_path, "skills/b/Review", name="review")
    found = discover_skills(tmp_path)
    assert found.skills == ()
    assert [[s.subpath for s in group] for group in found.conflicts] == [
        ["skills/a/review", "skills/b/Review"]
    ]


def test_conflict_notices_follow_the_selection(tmp_path: Path) -> None:
    """#7728: with a skill_subset, same-name notices name only selected skills."""
    _skill(tmp_path, "skills/hammer")
    _skill(tmp_path, "skills/lint-whisperer")
    _skill(tmp_path, "skills/a/doc-weaver")
    _skill(tmp_path, "skills/b/doc-weaver")
    _skill(tmp_path, "skills/c/quill")
    _skill(tmp_path, "skills/d/quill")
    found = skill_discovery.package_skills(tmp_path)

    # Ambiguous but unselected: no notice, however many tiers merged.
    assert found.conflict_messages(tokens={"hammer", "lint-whisperer"}) == []
    # Ambiguous and selected: exactly one notice, for that name only.
    (message,) = found.conflict_messages(tokens={"hammer", "doc-weaver"})
    assert "'doc-weaver'" in message and "quill" not in message
    # Removing a skill from the selection never increases the notice count.
    counts = [
        len(found.conflict_messages(tokens=tokens))
        for tokens in (
            {"hammer", "doc-weaver", "quill"},
            {"hammer", "doc-weaver"},
            {"hammer"},
        )
    ]
    assert counts == sorted(counts, reverse=True)
    # A path selection resolves the group; the other group stays unselected.
    assert found.conflict_messages(tokens={"skills/a/doc-weaver", "doc-weaver"}) == []


def test_shadow_notices_follow_the_selection(tmp_path: Path) -> None:
    """#7728: a differing copy of an unselected skill is not a [!] notice."""
    _skill(tmp_path, "skills/review")
    _skill(tmp_path, ".claude/skills/review", extra="license: other\n")
    _skill(tmp_path, "skills/hammer")
    found = skill_discovery.package_skills(tmp_path)
    assert found.shadow_messages("owner/repo", {"hammer"}) == []
    assert found.shadow_messages("owner/repo", {"review"}) == []
    assert len(found.shadow_messages("owner/repo")) == 1


def test_notices_without_a_selection_are_unchanged(tmp_path: Path) -> None:
    """#7770 review control: with no skills: selection, conflict and shadow
    notices are reported exactly as before the selection-aware filtering."""
    _skill(tmp_path, "skills/a/doc-weaver")
    _skill(tmp_path, "skills/b/doc-weaver")
    _skill(tmp_path, "skills/review")
    _skill(tmp_path, ".claude/skills/review", extra="license: other\n")
    found = discover_skills(tmp_path)

    (conflict,) = found.conflict_messages("owner/repo")
    assert "'doc-weaver'" in conflict and "None of them is installed" in conflict
    (shadow,) = found.shadow_messages("owner/repo")
    assert "'review'" in shadow and "skills/review is installed" in shadow


def test_dedup_notices_for_a_selected_skill_are_info_not_warning(tmp_path: Path) -> None:
    """#7728 review: normal de-duplication is [i]; [!] is only for a selected
    skill that cannot be installed. Unselected copies stay silent."""
    _skill(tmp_path, "skills/hammer")
    _skill(tmp_path, ".claude/skills/hammer")  # identical second copy
    _skill(tmp_path, "skills/review")
    _skill(tmp_path, ".claude/skills/review", extra="license: other\n")  # differing
    found = skill_discovery.package_skills(tmp_path)

    # Identical copy of a selected skill: one [i] line, no warning.
    (message,) = found.dedup_messages("owner/repo", {"hammer"})
    assert "'hammer'" in message and "identical" in message
    assert found.shadow_messages("owner/repo", {"hammer"}) == []
    # Differing copy of a selected skill: [i] too, since the first installs.
    (message,) = found.dedup_messages("owner/repo", {"review"})
    assert "'review'" in message and "differs" in message
    assert found.shadow_messages("owner/repo", {"review"}) == []
    # Unselected: silent either way.
    assert found.dedup_messages("owner/repo", {"lint-whisperer"}) == []


def test_dedup_hint_names_the_differing_copy(tmp_path: Path) -> None:
    """#7770 review: with an identical copy scanned before a differing one,
    the differing-copy hint must select the differing path, not the
    identical shadow that happens to come first."""
    _skill(tmp_path, "skills/review")
    _skill(tmp_path, ".agents/skills/review")  # identical, scanned first
    _skill(tmp_path, ".claude/skills/review", extra="license: other\n")  # differing
    found = skill_discovery.package_skills(tmp_path)

    messages = found.dedup_messages("owner/repo", {"review"})
    differing = [m for m in messages if "differs" in m]
    assert len(differing) == 1
    assert "--skill .claude/skills/review" in differing[0]
    assert "--skill .agents/skills/review" not in differing[0]


def test_identical_copies_across_containers_dedupe_to_the_first(tmp_path: Path) -> None:
    _skill(tmp_path, "skills/review")
    _skill(tmp_path, ".claude/skills/review")
    found = discover_skills(tmp_path)
    assert found.subpaths() == {"review": "skills/review"}
    assert found.warnings == ()


def test_different_copies_across_containers_first_wins_with_a_warning(tmp_path: Path) -> None:
    _skill(tmp_path, "skills/review")
    _skill(tmp_path, ".claude/skills/review", extra="license: other\n")
    found = discover_skills(tmp_path)
    assert found.subpaths() == {"review": "skills/review"}
    messages = found.shadow_messages("owner/repo")
    assert len(messages) == 1
    assert ".claude/skills/review" in messages[0] and "skills/review is installed" in messages[0]
    assert "--skill .claude/skills/review" in messages[0]
    # SEL-6: the differing copy is selectable by its exact path and wins over the name.
    assert [s.subpath for s in found.resolve({".claude/skills/review", "review"})] == [
        ".claude/skills/review"
    ]
    assert found.shadow_messages("owner/repo", {".claude/skills/review", "review"}) == []


# --- W1: limits ---------------------------------------------------------------


def test_entry_limit_refuses_by_name(tmp_path: Path) -> None:
    for index in range(20):
        (tmp_path / f"d{index}").mkdir()
    with pytest.raises(SkillDiscoveryError, match="apm install <package>/<path>"):
        discover_skills(tmp_path, limits=DiscoveryLimits(max_entries=10))


def test_skill_limit_refuses_by_name(tmp_path: Path) -> None:
    for index in range(5):
        _skill(tmp_path, f"skills/s{index}")
    with pytest.raises(SkillDiscoveryError, match="more than 3 skills"):
        discover_skills(tmp_path, limits=DiscoveryLimits(max_skills=3))


# --- replay -------------------------------------------------------------------


def test_replay_rebuilds_the_record_without_listing_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skill(tmp_path, ".claude/skills/review")
    recorded = discover_skills(tmp_path).subpaths()

    def no_listing(*_args, **_kwargs):
        raise AssertionError("replay must not list directories")

    monkeypatch.setattr(os, "scandir", no_listing)
    replayed = replay_skills(tmp_path, recorded)
    assert replayed.subpaths() == recorded
    assert replayed.skills[0].tier == "replay"


@pytest.mark.parametrize("subpath", ["../x", "/abs", "a/../b", "a\\b", "missing/skill"])
def test_replay_refuses_unsafe_or_missing_paths(tmp_path: Path, subpath: str) -> None:
    with pytest.raises(SkillReplayError):
        replay_skills(tmp_path, {"skill": subpath})


def test_replay_refuses_a_linked_folder(tmp_path: Path) -> None:
    _skill(tmp_path, "real/review")
    (tmp_path / "skills").mkdir()
    os.symlink(tmp_path / "real/review", tmp_path / "skills/review")
    with pytest.raises(SkillReplayError):
        replay_skills(tmp_path, {"review": "skills/review"})


def test_module_reads_no_network() -> None:
    source = Path(skill_discovery.__file__).read_text(encoding="utf-8")
    for module in ("urllib", "requests", "http.client", "socket", "subprocess"):
        assert f"import {module}" not in source


# --- AUD rulings on #6005 (1a, 1b, 1c, 2) ------------------------------------


def test_oversized_open_frontmatter_is_skipped_with_a_bounded_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / ".claude/skills/huge"
    folder.mkdir(parents=True)
    with (folder / "SKILL.md").open("wb") as handle:
        handle.write(b"---\nname: huge\ndescription: d\n")
        handle.truncate(50 * 1024 * 1024)
    _skill(tmp_path, ".claude/skills/fine")
    read_bytes: list[int] = []
    real_read = os.read

    def counting_read(descriptor: int, size: int) -> bytes:
        data = real_read(descriptor, size)
        read_bytes.append(len(data))
        return data

    monkeypatch.setattr(os, "read", counting_read)
    found = discover_skills(tmp_path)
    assert found.subpaths() == {"fine": ".claude/skills/fine"}
    assert any("huge/SKILL.md" in w and "larger than" in w for w in found.warnings)
    assert max(read_bytes) <= DiscoveryLimits().max_frontmatter_bytes + 1


@pytest.mark.parametrize("relative", ["skills/legacy", ".claude/skills/modern"])
def test_parse_safety_is_the_same_on_every_tier(tmp_path: Path, relative: str) -> None:
    folder = tmp_path / relative
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: [unclosed\n---\n", encoding="utf-8")
    found = discover_skills(tmp_path)
    assert found.skills == ()
    assert any(relative in warning for warning in found.warnings)


def test_legacy_subpaths_is_the_pre_5990_lookup(tmp_path: Path) -> None:
    _skill(tmp_path, "skills/alpha")
    (tmp_path / "skills/beta").mkdir()
    (tmp_path / "skills/beta/SKILL.md").write_text("---\nname: [bad\n---\n", "utf-8")
    _skill(tmp_path, ".claude/skills/gamma")
    assert skill_discovery.legacy_subpaths(tmp_path) == {
        "alpha": "skills/alpha",
        "beta": "skills/beta",
    }
    assert discover_skills(tmp_path).subpaths() != skill_discovery.legacy_subpaths(tmp_path)


def test_one_walk_per_package_inside_an_install_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skill(tmp_path, ".claude/skills/review")
    calls: list[str] = []
    real_scandir = os.scandir

    def counting_scandir(path):
        calls.append(str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", counting_scandir)
    with skill_discovery.discovery_run():
        first = discover_skills(tmp_path)
        walked = len(calls)
        assert discover_skills(tmp_path) is first
        assert len(calls) == walked
    discover_skills(tmp_path)
    assert len(calls) == 2 * walked


def test_an_internal_skill_resolves_only_when_named(tmp_path: Path) -> None:
    _skill(tmp_path, ".agents/skills/wip", extra="metadata:\n  internal: true\n")
    _skill(tmp_path, ".agents/skills/ready")
    found = discover_skills(tmp_path)
    assert [s.name for s in found.resolve(None)] == ["ready"]
    assert [s.name for s in found.resolve({"wip"})] == ["wip"]
    assert [s.name for s in found.resolve({".agents/skills/wip"})] == ["wip"]


def test_one_store_holds_locked_roots_and_walks(tmp_path: Path) -> None:
    _skill(tmp_path, ".claude/skills/review")
    with skill_discovery.discovery_run():
        walked = discover_skills(tmp_path)
        skill_discovery.lock_package_roots(
            {tmp_path: {"review": ".claude/skills/review"}}, strict=True
        )
        assert skill_discovery.locked_package_root(tmp_path) == (
            {"review": ".claude/skills/review"},
            True,
        )
        assert discover_skills(tmp_path) is walked
    # The operation ended: neither its walks nor its recorded folders survive.
    assert skill_discovery.locked_package_root(tmp_path) is None
    assert discover_skills(tmp_path) is not walked


def test_unlock_forgets_a_locked_root(tmp_path: Path) -> None:
    with skill_discovery.discovery_run():
        skill_discovery.lock_package_roots({tmp_path: {"a": "skills/a"}}, strict=False)
        skill_discovery.unlock_package_root(tmp_path)
        assert skill_discovery.locked_package_root(tmp_path) is None


def test_a_writer_forgets_the_walk_of_a_tree_changed_in_place(tmp_path: Path) -> None:
    _skill(tmp_path, "skills/a")
    with skill_discovery.discovery_run():
        assert list(discover_skills(tmp_path).subpaths()) == ["a"]
        _skill(tmp_path, "skills/b")
        skill_discovery.forget_walk(tmp_path)
        assert sorted(discover_skills(tmp_path).subpaths()) == ["a", "b"]


def test_selecting_both_conflict_members_is_ambiguous(tmp_path: Path) -> None:
    _skill(tmp_path, "skills/a/review")
    _skill(tmp_path, "skills/b/review")
    found = discover_skills(tmp_path)
    both = {"skills/a/review", "skills/b/review", "review"}
    assert found.selection_ambiguities(both) == [["skills/a/review", "skills/b/review"]]
    assert found.selection_ambiguities({"skills/b/review", "review"}) == []
    assert [s.subpath for s in found.resolve({"skills/b/review", "review"})] == ["skills/b/review"]


def test_an_internal_only_package_is_found_and_selectable(tmp_path: Path) -> None:
    _skill(tmp_path, ".agents/skills/wip", extra="metadata:\n  internal: true\n")
    assert skill_discovery.finds_skills(tmp_path)
    found = discover_skills(tmp_path)
    assert found.resolve(None) == ()
    assert {"wip", ".agents/skills/wip"} <= found.selectable_names()


def test_a_huge_colliding_pair_is_compared_within_the_byte_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for relative in ("skills/review", ".claude/skills/review"):
        folder = _skill(tmp_path, relative)
        with (folder / "asset.bin").open("wb") as handle:
            handle.truncate(50 * 1024 * 1024)
    read_bytes: list[int] = []
    real_read = os.read

    def counting_read(descriptor: int, size: int) -> bytes:
        data = real_read(descriptor, size)
        read_bytes.append(len(data))
        return data

    monkeypatch.setattr(os, "read", counting_read)
    found = discover_skills(tmp_path)
    assert found.subpaths() == {"review": "skills/review"}
    assert [shadow.differs for shadow in found.shadowed] == [True]
    assert sum(read_bytes) <= 2 * (DiscoveryLimits().max_frontmatter_bytes + 1)


def test_identical_small_pairs_are_still_proven_identical(tmp_path: Path) -> None:
    for relative in ("skills/review", ".claude/skills/review"):
        folder = _skill(tmp_path, relative)
        (folder / "notes.md").write_text("same\n", encoding="utf-8")
    found = discover_skills(tmp_path)
    assert [shadow.differs for shadow in found.shadowed] == [False]
    assert found.shadow_messages() == []


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads mode 000 files"
)
def test_an_unreadable_file_in_a_colliding_pair_means_the_copies_differ(tmp_path: Path) -> None:
    for relative in ("skills/review", ".claude/skills/review"):
        folder = _skill(tmp_path, relative)
        (folder / "notes.md").write_text("same\n", encoding="utf-8")
    locked = tmp_path / ".claude/skills/review/notes.md"
    locked.chmod(0)
    try:
        found = discover_skills(tmp_path)
    finally:
        locked.chmod(0o644)
    assert found.subpaths() == {"review": "skills/review"}
    assert [shadow.differs for shadow in found.shadowed] == [True]
    assert len(found.shadow_messages("owner/repo")) == 1


def test_a_file_that_grew_after_listing_is_not_the_same(tmp_path: Path) -> None:
    first, second = tmp_path / "a", tmp_path / "b"
    first.write_bytes(b"x" * 10)
    second.write_bytes(b"x" * 10 + b"grown")
    assert skill_discovery._same_bytes(first, second, 10) is False
    second.write_bytes(b"x" * 10)
    assert skill_discovery._same_bytes(first, second, 10) is True


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_a_fifo_swapped_in_is_not_read(tmp_path: Path) -> None:
    first, second = tmp_path / "a", tmp_path / "fifo"
    first.write_bytes(b"x")
    os.mkfifo(second)
    assert skill_discovery._same_bytes(first, second, 1) is False


def test_a_linked_skill_tree_is_never_selectable_or_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside"
    _skill(outside, "leak")
    (outside / "SKILL.md").write_text("---\nname: sentinel\ndescription: s\n---\n", "utf-8")
    repo = tmp_path / "repo"
    (repo / "skills").mkdir(parents=True)
    os.symlink(outside / "leak", repo / "skills" / "leak")
    os.symlink(outside, repo / "linked")
    os.symlink("..", repo / "skills" / "up")
    opened: list[str] = []
    real_open = os.open

    def recording_open(path, *args, **kwargs):
        opened.append(os.path.realpath(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", recording_open)
    found = discover_skills(repo)
    assert found.path_selectable() == ()
    assert not [path for path in opened if path.startswith(os.path.realpath(outside))]


def test_a_longer_file_than_listed_is_not_the_same(tmp_path: Path) -> None:
    first, second = tmp_path / "a", tmp_path / "b"
    first.write_bytes(b"x" * 20)
    second.write_bytes(b"x" * 20)
    assert skill_discovery._same_bytes(first, second, 10) is False


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_an_empty_file_and_a_fifo_are_not_the_same(tmp_path: Path) -> None:
    empty, fifo = tmp_path / "empty", tmp_path / "fifo"
    empty.write_bytes(b"")
    os.mkfifo(fifo)
    assert skill_discovery._same_bytes(empty, fifo, 0) is False


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_comparing_with_a_fifo_never_blocks(tmp_path: Path) -> None:
    import threading

    first, fifo = tmp_path / "a", tmp_path / "fifo"
    first.write_bytes(b"x")
    os.mkfifo(fifo)
    outcome: list[object] = []
    worker = threading.Thread(
        target=lambda: outcome.append(skill_discovery._same_bytes(first, fifo, 1)), daemon=True
    )
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "opening a FIFO blocked"
    assert outcome == [False]


def test_a_linked_file_is_never_followed(tmp_path: Path) -> None:
    target, link = tmp_path / "target", tmp_path / "link"
    target.write_bytes(b"x")
    os.symlink(target, link)
    try:
        outcome = skill_discovery._same_bytes(link, target, 1)
    except OSError:
        outcome = False  # O_NOFOLLOW refuses the link: never read through it
    assert outcome is False


def test_a_pair_past_the_entry_cap_differs(tmp_path: Path) -> None:
    for relative in ("skills/review", ".claude/skills/review"):
        folder = _skill(tmp_path, relative)
        for index in range(5):
            (folder / f"f{index}.md").write_text("same\n", encoding="utf-8")
    found = discover_skills(tmp_path, limits=DiscoveryLimits(max_compare_entries=3))
    assert [shadow.differs for shadow in found.shadowed] == [True]


def test_a_pair_past_the_compare_depth_differs(tmp_path: Path) -> None:
    for relative in ("skills/review", ".claude/skills/review"):
        folder = _skill(tmp_path, relative)
        deep = folder / "a" / "b" / "c" / "d" / "e" / "f"
        deep.mkdir(parents=True)
        (deep / "x.md").write_text("same\n", encoding="utf-8")
    found = discover_skills(tmp_path)
    assert [shadow.differs for shadow in found.shadowed] == [True]


def _counting_scandir(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record how many entries each os.scandir call yields (the I/O boundary)."""
    consumed: list[int] = []
    real_scandir = os.scandir

    class Counted:
        def __init__(self, path):
            self._scan = real_scandir(path)
            consumed.append(0)
            self._index = len(consumed) - 1

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._scan.close()

        def __iter__(self):
            for entry in self._scan:
                consumed[self._index] += 1
                yield entry

    monkeypatch.setattr(os, "scandir", Counted)
    return consumed


def test_empty_folders_count_toward_the_compare_cap(tmp_path: Path) -> None:
    for relative in ("skills/review", ".claude/skills/review"):
        folder = _skill(tmp_path, relative)
        for index in range(10):
            (folder / f"empty-{index}").mkdir()
    found = discover_skills(tmp_path, limits=DiscoveryLimits(max_compare_entries=5))
    assert [shadow.differs for shadow in found.shadowed] == [True]


def test_a_huge_folder_in_a_colliding_pair_is_not_read_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for relative in ("skills/review", ".claude/skills/review"):
        folder = _skill(tmp_path, relative)
        for index in range(40):
            (folder / f"f{index}.md").write_text("same\n", encoding="utf-8")
    consumed = _counting_scandir(monkeypatch)
    found = discover_skills(tmp_path, limits=DiscoveryLimits(max_compare_entries=10))
    assert [shadow.differs for shadow in found.shadowed] == [True]
    assert max(consumed) < 41


def test_a_huge_folder_stops_the_walk_without_being_read_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crowded = tmp_path / "crowded"
    crowded.mkdir()
    for index in range(40):
        (crowded / f"f{index}.txt").write_text("x\n", encoding="utf-8")
    consumed = _counting_scandir(monkeypatch)
    with pytest.raises(SkillDiscoveryError, match="directory entries"):
        discover_skills(tmp_path, limits=DiscoveryLimits(max_entries=10))
    assert max(consumed) <= 11


# --- Gate B: a file swapped between lstat and open is never taken as the listed one ---


def _fake_lstat(monkeypatch: pytest.MonkeyPatch, mapping: dict) -> None:
    real = os.lstat

    def fake(path, *args, **kwargs):
        key = os.fspath(path)
        return mapping[key]() if key in mapping else real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", fake)


def _as_regular(info: os.stat_result) -> os.stat_result:
    import stat

    values = list(info)
    values[0] = stat.S_IFREG | 0o644
    return os.stat_result(values)


def test_a_file_swapped_after_lstat_is_not_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, other = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    for path in (first, second, other):
        path.write_bytes(b"same")
    _fake_lstat(monkeypatch, {os.fspath(second): lambda: os.stat(other)})
    assert skill_discovery._same_bytes(first, second, 4) is False


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_a_fifo_swapped_after_lstat_is_not_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    empty, fifo = tmp_path / "empty", tmp_path / "fifo"
    empty.write_bytes(b"")
    os.mkfifo(fifo)
    _fake_lstat(monkeypatch, {os.fspath(fifo): lambda: _as_regular(os.stat(fifo))})
    outcome: list[object] = []
    worker = threading.Thread(
        target=lambda: outcome.append(skill_discovery._same_bytes(empty, fifo, 0)), daemon=True
    )
    worker.start()
    worker.join(5)
    assert outcome == [False]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_opening_a_fifo_swapped_after_lstat_never_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    empty, fifo = tmp_path / "empty", tmp_path / "fifo"
    empty.write_bytes(b"")
    os.mkfifo(fifo)
    _fake_lstat(monkeypatch, {os.fspath(fifo): lambda: _as_regular(os.stat(fifo))})
    worker = threading.Thread(
        target=lambda: skill_discovery._same_bytes(empty, fifo, 0), daemon=True
    )
    worker.start()
    worker.join(5)
    assert not worker.is_alive(), "opening a FIFO blocked"


@pytest.mark.skipif(
    not hasattr(os, "O_NOFOLLOW"),
    reason="no O_NOFOLLOW: a link swapped in after lstat is indistinguishable",
)
def test_a_link_swapped_in_after_lstat_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, link = tmp_path / "target", tmp_path / "link"
    target.write_bytes(b"x")
    os.symlink(target, link)
    _fake_lstat(monkeypatch, {os.fspath(link): lambda: os.stat(target)})
    try:
        outcome = skill_discovery._same_bytes(link, target, 1)
    except OSError:
        outcome = False
    assert outcome is False


def test_shared_frontmatter_name_is_one_warning_naming_both_folders(tmp_path: Path) -> None:
    _skill(tmp_path, "skills/folder-a", name="alpha")
    _skill(tmp_path, "skills/folder-b", name="alpha")
    _skill(tmp_path, "skills/other")

    found = discover_skills(tmp_path)
    assert sorted(skill.name for skill in found.skills) == ["folder-a", "folder-b", "other"]
    messages = found.shared_name_messages("pkg")
    assert len(messages) == 1
    assert "skills/folder-a, skills/folder-b" in messages[0]
    assert "'alpha'" in messages[0]
    assert "apm install pkg --skill skills/folder-a" in messages[0]


def test_no_skills_reason_names_each_skip_capped_at_ten(tmp_path: Path) -> None:
    for index in range(12):
        folder = tmp_path / ".agents/skills" / f"s{index:02d}"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("---\nname: x\n---\nbody\n", encoding="utf-8")

    reason = skill_discovery.no_skills_reason(tmp_path, "pkg\x1b")
    assert reason is not None
    assert reason.count("(missing frontmatter description)") == 10
    assert ".agents/skills/s00/SKILL.md" in reason
    assert "s10" not in reason and "and 2 more." in reason
    assert "No valid skills found in pkg?." in reason
    assert reason.isascii() and "\x1b" not in reason


def test_no_skills_reason_names_an_apm_folder_without_a_manifest(tmp_path: Path) -> None:
    _skill(tmp_path, ".apm/skills/d-skill")
    reason = skill_discovery.no_skills_reason(tmp_path, "pkg")
    assert reason is not None and reason.startswith("pkg has an .apm/ entry and no apm.yml")
    assert "'apm install pkg/<path-to-skill-folder>'" in reason


def test_no_skills_reason_is_none_when_a_skill_is_found(tmp_path: Path) -> None:
    _skill(tmp_path, ".agents/skills/ok")
    assert skill_discovery.no_skills_reason(tmp_path, "pkg") is None


@pytest.mark.parametrize("kind", ["file", "dangling-link"])
def test_any_apm_entry_keeps_apm_layout(tmp_path: Path, kind: str) -> None:
    from apm_cli.models.validation import PackageType, detect_package_type

    _skill(tmp_path, ".claude/skills/review")
    if kind == "file":
        (tmp_path / ".apm").write_text("not a folder\n", encoding="utf-8")
    else:
        os.symlink(tmp_path / "missing", tmp_path / ".apm")
    package_type, _ = detect_package_type(tmp_path)
    assert package_type is PackageType.INVALID


def test_a_bundle_with_an_apm_folder_routes_by_apm_layout(tmp_path: Path) -> None:
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.models.validation import PackageType, detect_package_type

    _skill(tmp_path, "skills/a")
    _skill(tmp_path, ".claude/skills/c")
    (tmp_path / ".apm").mkdir()
    package_type, _ = detect_package_type(tmp_path)
    assert package_type is PackageType.SKILL_BUNDLE
    routes = SkillIntegrator.skill_source_paths(tmp_path, package_type)
    assert routes == {"a": tmp_path / "skills/a"}


# --- 0.40.3: the set a package installs without --skill (#5990 item 4) ----------


@pytest.mark.parametrize(
    ("layout", "expected"),
    [
        # A: an agent-folder skill beside skills/ is left out.
        (
            ("skills/foo", "skills/bar", ".claude/skills/cl"),
            {"bar": "skills/bar", "foo": "skills/foo"},
        ),
        # V/U: a nested same-name copy never removes skills/foo.
        (("skills/foo", "skills/g/foo", "skills/bar"), {"bar": "skills/bar", "foo": "skills/foo"}),
        (("skills/foo", "skills/g/foo"), {"foo": "skills/foo"}),
        # S3: a top-level foo/ never replaces skills/foo.
        (("foo", "skills/foo"), {"foo": "skills/foo"}),
        # A layout 0.40.1 refused installs every skill found.
        (
            (".claude/skills/cl", ".agents/skills/fmt"),
            {"cl": ".claude/skills/cl", "fmt": ".agents/skills/fmt"},
        ),
    ],
    ids=[
        "agent-folder-extra",
        "nested-same-name",
        "nested-same-name-only",
        "top-level-copy",
        "no-skills-folder",
    ],
)
def test_without_skill_a_skills_folder_repo_installs_that_folder(
    tmp_path: Path, layout: tuple[str, ...], expected: dict[str, str]
) -> None:
    for relative in layout:
        _skill(tmp_path, relative)

    found = skill_discovery.package_skills(tmp_path)

    assert {skill.name: skill.subpath for skill in found.resolve(None)} == expected
    recorded = skill_discovery.skill_paths_to_record(tmp_path, found, None)
    assert recorded == ({} if "skills/foo" in layout else expected)
    if "skills/foo" in layout:  # chosen before same-name handling: nothing to report
        assert found.conflict_messages() == []


def test_the_add_hint_keeps_every_installed_skill(tmp_path: Path) -> None:
    for relative in ("skills/foo", "skills/g/foo", "skills/bar", ".claude/skills/cl"):
        _skill(tmp_path, relative)

    found = skill_discovery.package_skills(tmp_path)

    assert [skill.subpath for skill in found.left_out()] == [".claude/skills/cl"]
    (message,) = found.left_out_messages("o/r")
    assert (
        "Run 'apm install o/r --skill skills/bar --skill skills/foo --skill .claude/skills/cl'"
        in message
    )
    tokens = ["skills/bar", "skills/foo", ".claude/skills/cl"]
    assert skill_discovery.skill_paths_to_record(tmp_path, found, tokens) == {
        "bar": "skills/bar",
        "cl": ".claude/skills/cl",
        "foo": "skills/foo",
    }
    assert [skill.subpath for skill in found.resolve(["foo"])] == ["skills/foo"]


def test_a_skills_folder_name_picks_that_skill_over_a_nested_copy(tmp_path: Path) -> None:
    """Cell U: --skill foo picks skills/foo; skills/g/foo still needs its path."""
    from apm_cli.integration.skill_selection import selector_index

    for relative in ("skills/foo", "skills/g/foo"):
        _skill(tmp_path, relative)

    index = selector_index(tmp_path)

    assert index is not None
    assert index.ambiguous(["foo"]) == {}
    assert index.resolve("foo") == "foo"
    found = skill_discovery.package_skills(tmp_path)
    assert [skill.subpath for skill in found.resolve(["foo"])] == ["skills/foo"]
    assert [skill.subpath for skill in found.resolve(["skills/g/foo"])] == ["skills/g/foo"]


def test_a_skills_folder_name_still_competes_with_another_skills_frontmatter_name(
    tmp_path: Path,
) -> None:
    """D-SEL-CASE-ASCII stays: `review` is one folder and another skill's name."""
    from apm_cli.integration.skill_selection import selector_index

    _skill(tmp_path, "skills/review", name="alpha")
    _skill(tmp_path, "skills/x", name="Review")

    index = selector_index(tmp_path)

    assert index is not None
    assert index.ambiguous(["review"]) == {"review": ("skills/review", "skills/x")}
