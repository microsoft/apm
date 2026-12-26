"""Unit tests for ``apm_cli.install.plan``.

Covers ``build_update_plan``, ``render_plan_text``, and
``lockfile_satisfies_manifest``.  The plan module is pure -- no I/O,
no network -- so all tests use in-memory fixtures.

Issue: https://github.com/microsoft/apm/issues/1203
"""

from __future__ import annotations

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.plan import (
    PlanEntry,
    UpdatePlan,
    build_update_plan,
    lockfile_satisfies_manifest,
    render_plan_text,
)
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.models.dependency.types import GitReferenceType, ResolvedReference

pytestmark = pytest.mark.unit


def _new_lockfile() -> LockFile:
    return LockFile(
        lockfile_version="1",
        generated_at="2025-01-01T00:00:00+00:00",
        apm_version="0.0.0",
    )


def _locked(
    repo_url: str, ref: str, commit: str, files: list[str] | None = None
) -> LockedDependency:
    return LockedDependency(
        repo_url=repo_url,
        resolved_ref=ref,
        resolved_commit=commit,
        depth=1,
        deployed_files=files or [],
    )


def _resolved_dep(repo_url: str, ref: str, commit: str | None) -> DependencyReference:
    """Construct a DependencyReference with resolved_reference populated."""
    dep = DependencyReference(repo_url=repo_url, reference=ref)
    dep.resolved_reference = ResolvedReference(
        original_ref=ref,
        ref_type=GitReferenceType.BRANCH,
        ref_name=ref,
        resolved_commit=commit,
    )
    return dep


# -----------------------------------------------------------------------------
# build_update_plan
# -----------------------------------------------------------------------------


class TestBuildUpdatePlan:
    @pytest.mark.parametrize(
        ("existing", "old_hash", "new_hash", "expected_action"),
        [
            (False, None, "sha256:new", "add"),
            (True, "sha256:old", "sha256:new", "update"),
            (True, None, "sha256:new", "update"),
            (True, "sha256:same", "sha256:same", "unchanged"),
            (True, "sha256:old", None, "unchanged"),
        ],
    )
    def test_resolved_content_hash_controls_action_and_is_preserved(
        self,
        existing: bool,
        old_hash: str | None,
        new_hash: str | None,
        expected_action: str,
    ) -> None:
        """Content can change independently of an unchanged ref and commit."""
        dep = _resolved_dep("owner/package", "main", "a" * 40)
        lock = _new_lockfile()
        if existing:
            locked = _locked(dep.repo_url, "main", "a" * 40)
            locked.content_hash = old_hash
            lock.add_dependency(locked)
        hashes = {"unrelated/package": "sha256:unrelated"}
        if new_hash is not None:
            hashes[dep.get_unique_key()] = new_hash

        plan = build_update_plan(lock, [dep], resolved_content_hashes=hashes)

        assert plan.entries == (
            PlanEntry(
                dep_key=dep.get_unique_key(),
                action=expected_action,
                display_name=dep.repo_url,
                old_resolved_ref="main" if existing else None,
                old_resolved_commit="a" * 40 if existing else None,
                old_content_hash=old_hash,
                new_resolved_ref="main",
                new_resolved_commit="a" * 40,
                new_content_hash=new_hash,
            ),
        )
        assert plan.has_changes is (expected_action != "unchanged")

    def test_entries_preserve_full_state_and_canonical_action_order(self):
        lock = _new_lockfile()
        update = _locked("https://github.com/u/r", "main", "a" * 40, ["update.md"])
        update.content_hash = "sha256:update"
        remove = _locked("https://github.com/r/r", "main", "b" * 40, ["remove.md"])
        remove.content_hash = "sha256:remove"
        unchanged = _locked("https://github.com/z/r", "main", "c" * 40, ["unchanged.md"])
        unchanged.content_hash = "sha256:unchanged"
        for locked in (update, remove, unchanged):
            lock.add_dependency(locked)

        plan = build_update_plan(
            lock,
            [
                _resolved_dep("https://github.com/n/r", "main", "n" * 40),
                _resolved_dep("https://github.com/z/r", "main", "c" * 40),
                _resolved_dep("https://github.com/u/r", "main", "x" * 40),
            ],
        )

        assert plan.entries == (
            PlanEntry(
                dep_key="https://github.com/u/r",
                action="update",
                display_name="https://github.com/u/r",
                old_resolved_ref="main",
                old_resolved_commit="a" * 40,
                old_content_hash="sha256:update",
                new_resolved_ref="main",
                new_resolved_commit="x" * 40,
                deployed_files=("update.md",),
            ),
            PlanEntry(
                dep_key="https://github.com/n/r",
                action="add",
                display_name="https://github.com/n/r",
                new_resolved_ref="main",
                new_resolved_commit="n" * 40,
            ),
            PlanEntry(
                dep_key="https://github.com/r/r",
                action="remove",
                display_name="https://github.com/r/r",
                old_resolved_ref="main",
                old_resolved_commit="b" * 40,
                old_content_hash="sha256:remove",
                deployed_files=("remove.md",),
            ),
            PlanEntry(
                dep_key="https://github.com/z/r",
                action="unchanged",
                display_name="https://github.com/z/r",
                old_resolved_ref="main",
                old_resolved_commit="c" * 40,
                old_content_hash="sha256:unchanged",
                new_resolved_ref="main",
                new_resolved_commit="c" * 40,
                deployed_files=("unchanged.md",),
            ),
        )

    def test_non_default_host_display_names_preserve_action_context(self):
        host = "ghe.example.com"
        lock = _new_lockfile()
        for repo_url, commit in (
            ("owner/update", "a" * 40),
            ("owner/remove", "b" * 40),
            ("owner/unchanged", "c" * 40),
        ):
            lock.add_dependency(
                LockedDependency(
                    repo_url=repo_url,
                    host=host,
                    resolved_ref="main",
                    resolved_commit=commit,
                    depth=1,
                )
            )

        def resolved(repo_url: str, commit: str) -> DependencyReference:
            dep = DependencyReference(repo_url=repo_url, host=host, reference="main")
            dep.resolved_reference = ResolvedReference(
                original_ref="main",
                ref_type=GitReferenceType.BRANCH,
                ref_name="main",
                resolved_commit=commit,
            )
            return dep

        plan = build_update_plan(
            lock,
            [
                resolved("owner/add", "n" * 40),
                resolved("owner/unchanged", "c" * 40),
                resolved("owner/update", "x" * 40),
            ],
        )

        assert [(entry.action, entry.display_name) for entry in plan.entries] == [
            ("update", "owner/update"),
            ("add", "ghe.example.com/owner/add"),
            ("remove", "owner/remove"),
            ("unchanged", "owner/unchanged"),
        ]

    def test_unchanged_dep_when_ref_and_commit_match(self):
        lock = _new_lockfile()
        lock.add_dependency(_locked("https://github.com/o/r", "main", "a" * 40))
        deps = [_resolved_dep("https://github.com/o/r", "main", "a" * 40)]

        plan = build_update_plan(lock, deps)

        assert plan.has_changes is False
        assert len(plan.entries) == 1
        assert plan.entries[0].action == "unchanged"

    def test_update_when_commit_advances(self):
        lock = _new_lockfile()
        lock.add_dependency(
            _locked("https://github.com/o/r", "main", "a" * 40, [".github/skills/x/SKILL.md"])
        )
        deps = [_resolved_dep("https://github.com/o/r", "main", "b" * 40)]

        plan = build_update_plan(lock, deps)

        assert plan.has_changes is True
        entry = plan.entries[0]
        assert entry.action == "update"
        assert entry.old_resolved_commit == "a" * 40
        assert entry.new_resolved_commit == "b" * 40
        assert entry.deployed_files == (".github/skills/x/SKILL.md",)

    def test_add_when_dep_not_in_lockfile(self):
        lock = _new_lockfile()
        deps = [_resolved_dep("https://github.com/new/r", "main", "c" * 40)]

        plan = build_update_plan(lock, deps)

        assert plan.has_changes is True
        assert plan.entries[0].action == "add"
        assert plan.entries[0].new_resolved_commit == "c" * 40

    def test_remove_when_locked_but_not_in_resolved(self):
        lock = _new_lockfile()
        lock.add_dependency(_locked("https://github.com/old/r", "main", "d" * 40))

        plan = build_update_plan(lock, [])

        assert plan.has_changes is True
        assert plan.entries[0].action == "remove"
        assert plan.entries[0].old_resolved_commit == "d" * 40

    def test_selective_update_retains_unselected_complete_graph_deps(self):
        lock = _new_lockfile()
        for repo_url, commit, depth in (
            ("https://github.com/acme/selected", "a" * 40, 1),
            ("https://github.com/acme/unselected-direct", "b" * 40, 1),
            ("https://github.com/acme/unselected-transitive", "c" * 40, 2),
            ("https://github.com/acme/old-selected-transitive", "d" * 40, 2),
        ):
            locked = _locked(repo_url, "main", commit)
            locked.depth = depth
            lock.add_dependency(locked)

        plan = build_update_plan(
            lock,
            [_resolved_dep("https://github.com/acme/selected", "main", "e" * 40)],
            complete_resolved_dep_keys={
                "https://github.com/acme/selected",
                "https://github.com/acme/unselected-direct",
                "https://github.com/acme/unselected-transitive",
            },
        )

        actions_by_key = {entry.dep_key: entry.action for entry in plan.entries}
        assert actions_by_key == {
            "https://github.com/acme/selected": "update",
            "https://github.com/acme/unselected-direct": "unchanged",
            "https://github.com/acme/unselected-transitive": "unchanged",
            "https://github.com/acme/old-selected-transitive": "remove",
        }
        assert plan.summary_counts["remove"] == 1

    def test_selective_update_retained_entry_preserves_full_locked_state(self):
        host = "ghe.example.com"
        lock = _new_lockfile()
        retained = LockedDependency(
            repo_url="owner/retained",
            host=host,
            resolved_ref="v1",
            resolved_commit="r" * 40,
            depth=1,
            deployed_files=[".github/skills/retained/SKILL.md"],
        )
        retained.content_hash = "sha256:retained"
        lock.add_dependency(retained)
        retained_key = retained.get_unique_key()
        assert retained_key != retained.repo_url

        plan = build_update_plan(lock, [], complete_resolved_dep_keys={retained_key})

        assert plan.entries == (
            PlanEntry(
                dep_key=retained_key,
                action="unchanged",
                display_name="owner/retained",
                old_resolved_ref="v1",
                old_resolved_commit="r" * 40,
                old_content_hash="sha256:retained",
                new_resolved_ref="v1",
                new_resolved_commit="r" * 40,
                deployed_files=(".github/skills/retained/SKILL.md",),
            ),
        )

    def test_entries_within_action_sort_by_display_name_not_key(self):
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="a/z",
                host="ghe.example.com",
                resolved_ref="main",
                resolved_commit="a" * 40,
                depth=1,
            )
        )
        lock.add_dependency(_locked("b/a", "main", "b" * 40))
        hosted = DependencyReference(repo_url="a/z", host="ghe.example.com", reference="main")
        hosted.resolved_reference = ResolvedReference(
            original_ref="main",
            ref_type=GitReferenceType.BRANCH,
            ref_name="main",
            resolved_commit="a" * 40,
        )

        plan = build_update_plan(lock, [_resolved_dep("b/a", "main", "b" * 40), hosted])

        assert sorted(entry.dep_key for entry in plan.entries)[0] == "b/a"
        assert [entry.display_name for entry in plan.entries] == ["a/z", "b/a"]

    def test_selective_update_complete_keys_use_canonical_identity_for_all_sources(self):
        lock = _new_lockfile()
        identity_pairs = (
            (
                DependencyReference(repo_url="Acme/Git", host="github.com"),
                LockedDependency(repo_url="Acme/Git", host="github.com"),
            ),
            (
                DependencyReference(repo_url="Team/CaseSensitive", host="git.example.com"),
                LockedDependency(repo_url="Team/CaseSensitive", host="git.example.com"),
            ),
            (
                DependencyReference(
                    repo_url="_local/tool",
                    is_local=True,
                    local_path="../Tool",
                ),
                LockedDependency(
                    repo_url="_local/tool",
                    source="local",
                    local_path="../Tool",
                ),
            ),
            (
                DependencyReference(
                    repo_url="Acme/Mono",
                    is_virtual=True,
                    virtual_path="skills/Review",
                ),
                LockedDependency(
                    repo_url="Acme/Mono",
                    is_virtual=True,
                    virtual_path="skills/Review",
                ),
            ),
            (
                DependencyReference(
                    repo_url="Acme/Registry",
                    source="registry",
                    artifactory_prefix="artifactory/github",
                ),
                LockedDependency(
                    repo_url="Acme/Registry",
                    source="registry",
                    registry_prefix="artifactory/github",
                ),
            ),
        )
        complete_keys = set()
        for resolved, locked in identity_pairs:
            assert resolved.get_unique_key() == locked.get_unique_key()
            complete_keys.add(resolved.get_unique_key())
            lock.add_dependency(locked)

        assert complete_keys == {
            "acme/git",
            "git.example.com/Team/CaseSensitive",
            "../Tool",
            "acme/mono/skills/Review",
            "acme/registry",
        }

        unreachable = LockedDependency(repo_url="acme/unreachable")
        lock.add_dependency(unreachable)
        plan = build_update_plan(
            lock,
            [],
            complete_resolved_dep_keys=complete_keys,
        )

        actions_by_key = {entry.dep_key: entry.action for entry in plan.entries}
        assert {actions_by_key[key] for key in complete_keys} == {"unchanged"}
        assert actions_by_key[unreachable.get_unique_key()] == "remove"

    def test_summary_counts_aggregate_correctly(self):
        lock = _new_lockfile()
        lock.add_dependency(_locked("https://github.com/u/r", "main", "a" * 40))
        lock.add_dependency(_locked("https://github.com/r/r", "main", "b" * 40))
        deps = [
            _resolved_dep("https://github.com/u/r", "main", "z" * 40),  # update
            _resolved_dep("https://github.com/n/r", "main", "n" * 40),  # add
        ]

        plan = build_update_plan(lock, deps)

        counts = plan.summary_counts
        assert counts["update"] == 1
        assert counts["add"] == 1
        assert counts["remove"] == 1

    def test_no_lockfile_returns_all_adds(self):
        deps = [
            _resolved_dep("https://github.com/a/r", "main", "1" * 40),
            _resolved_dep("https://github.com/b/r", "main", "2" * 40),
        ]

        plan = build_update_plan(None, deps)

        assert all(e.action == "add" for e in plan.entries)
        assert plan.has_changes is True

    def test_the_plan_carries_its_verified_sources_and_selected_keys(self):
        """update.py reads both off the plan: the no-change policy pass reads the
        verified sources, the cache restore reads the selected keys."""
        deps = [
            _resolved_dep("https://github.com/a/r", "main", "1" * 40),
            _resolved_dep("https://github.com/b/r", "main", "2" * 40),
        ]
        verified = {("acme-market", "r"): deps[0]}

        plan = build_update_plan(None, deps, verified_sources=verified)

        assert plan.verified_sources == verified
        assert plan.verified_sources is not verified
        assert plan.selected_keys == frozenset(e.dep_key for e in plan.entries)
        assert len(plan.selected_keys) == 2

    def test_self_entry_ignored(self):
        """The lockfile self-entry must not appear as a remove."""
        lock = _new_lockfile()
        lock.local_deployed_files = [".github/instructions/x.md"]

        plan = build_update_plan(lock, [])

        assert plan.entries == ()

    def test_unannotated_registry_dep_is_unchanged_not_range_diff(self):
        """A cached registry dep with no fresh resolution must stay 'unchanged'.

        Regression: on ``apm update``, only direct semver deps get their cache
        purged and re-resolved, so transitive registry deps are NOT re-downloaded
        and never receive a ``resolved_reference`` annotation. The plan must fall
        back to the locked concrete version (``1.0.0``) rather than the manifest
        range (``^1.0.0``), which would otherwise render as a spurious
        ``1.0.0 -> ^1.0.0`` update.
        """
        lock = _new_lockfile()
        locked = LockedDependency(
            repo_url="acme/transitive",
            resolved_ref="1.0.0",
            resolved_commit=None,
            depth=2,
            source="registry",
            version="1.0.0",
        )
        lock.add_dependency(locked)

        # Cached transitive: source=registry, range reference, NO annotation.
        dep = DependencyReference(repo_url="acme/transitive", reference="^1.0.0", source="registry")
        assert getattr(dep, "resolved_reference", None) is None

        plan = build_update_plan(lock, [dep])

        assert plan.has_changes is False
        entry = plan.entries[0]
        assert entry.action == "unchanged"
        assert entry.new_resolved_ref == "1.0.0"

    def test_annotated_registry_dep_still_shows_real_version_change(self):
        """A re-resolved registry dep with a new version must still show as update.

        Guards that the unchanged fallback above does not mask genuine updates:
        when the resolver re-downloads a registry dep it annotates a concrete
        ``resolved_reference``, and a higher version must surface as a change.
        """
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="acme/direct",
                resolved_ref="1.1.0",
                resolved_commit=None,
                depth=1,
                source="registry",
                version="1.1.0",
            )
        )
        dep = DependencyReference(repo_url="acme/direct", reference="^1.0.0", source="registry")
        dep.resolved_reference = ResolvedReference(
            original_ref="^1.0.0",
            ref_type=GitReferenceType.TAG,
            ref_name="1.3.0",
        )

        plan = build_update_plan(lock, [dep])

        assert plan.has_changes is True
        entry = plan.entries[0]
        assert entry.action == "update"
        assert entry.old_resolved_ref == "1.1.0"
        assert entry.new_resolved_ref == "1.3.0"

    def test_source_transition_to_registry_is_not_masked_as_unchanged(self):
        """A git -> registry source change under the same key is a real change.

        The unannotated-registry fallback must not borrow the locked ref when the
        locked entry is git-sourced; otherwise a dependency that transitions
        sources while keeping the same key would be masked as unchanged.
        """
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="acme/moved",
                resolved_ref="v1.0.0",
                resolved_commit="a" * 40,
                depth=1,
                source=None,  # git-sourced lock (None == git)
            )
        )
        # Now resolved as a registry dep, but unannotated (no resolved_reference).
        dep = DependencyReference(repo_url="acme/moved", reference="^1.0.0", source="registry")
        assert getattr(dep, "resolved_reference", None) is None

        plan = build_update_plan(lock, [dep])

        entry = plan.entries[0]
        # The git lock's ref must not be borrowed; this is a real change.
        assert entry.new_resolved_ref != "v1.0.0"
        assert entry.action == "update"

    def test_git_semver_tag_dep_unchanged_when_cached_and_ref_matches(self):
        """A cached git-semver dep already at its locked tag must stay 'unchanged'.

        Regression (git-source parity with #1908's registry fix): on ``apm update``
        the git-semver resolver rewrites ``dep.reference`` to the concrete tag and
        computes its SHA, but that SHA is stashed in ``ctx.git_semver_resolutions``
        and never attached back to ``dep.resolved_reference``. So at plan time the
        dep carries ``reference='eli5--v2.0.0'`` with ``resolved_reference=None``.
        Without the locked-commit fallback, ``build_update_plan`` compares the
        locked SHA against ``None`` and emits a spurious UPDATE on every run -- the
        lockfile then rewrites the identical SHA, so ``apm update`` never converges.

        The locked entry carries the concrete ``resolved_tag`` produced by semver
        resolution, so the matching-ref case is safe to treat as unchanged.
        """
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="srobroek/agentic-packages",
                resolved_ref="eli5--v2.0.0",
                resolved_commit="9" * 40,
                depth=1,
                is_virtual=True,
                virtual_path="packages/eli5",
                constraint=">=2.0.0 <3.0.0",
                resolved_tag="eli5--v2.0.0",
            )
        )
        # Cached git-semver dep: ref rewritten to the concrete tag by the resolver,
        # but resolved_reference never populated (SHA not plumbed to the plan).
        dep = DependencyReference(
            repo_url="srobroek/agentic-packages",
            reference="eli5--v2.0.0",
            is_virtual=True,
            virtual_path="packages/eli5",
        )
        assert getattr(dep, "resolved_reference", None) is None

        plan = build_update_plan(lock, [dep])

        assert plan.has_changes is False
        entry = plan.entries[0]
        assert entry.action == "unchanged"
        assert entry.new_resolved_ref == "eli5--v2.0.0"
        # The locked commit is borrowed so the display shows a real SHA, not '-'.
        assert entry.new_resolved_commit == "9" * 40

    def test_git_branch_dep_tip_advance_still_shows_update(self):
        """A branch dep whose tip advanced must NOT be masked as unchanged.

        Guards the locked-commit fallback: it applies only when no fresh SHA exists
        and the locked entry carries ``resolved_tag``. A branch dep has no
        ``resolved_tag`` and its tip can move under a stable ref name, so a freshly
        resolved commit that differs from the lockfile must still surface as an
        update.
        """
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="https://github.com/o/r",
                resolved_ref="main",
                resolved_commit="a" * 40,
                depth=1,
            )
        )
        # Branch dep, freshly resolved to a new tip SHA (no resolved_tag on lock).
        deps = [_resolved_dep("https://github.com/o/r", "main", "b" * 40)]

        plan = build_update_plan(lock, deps)

        assert plan.has_changes is True
        assert plan.entries[0].action == "update"
        assert plan.entries[0].new_resolved_commit == "b" * 40

    def test_unannotated_branch_without_sha_is_not_masked_as_unchanged(self):
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="https://github.com/o/r",
                resolved_ref="main",
                resolved_commit="a" * 40,
                depth=1,
            )
        )
        dep = DependencyReference(repo_url="https://github.com/o/r", reference="main")

        plan = build_update_plan(lock, [dep])

        assert plan.has_changes is True
        assert plan.entries[0].action == "update"
        assert plan.entries[0].new_resolved_commit is None


# -----------------------------------------------------------------------------
# render_plan_text
# -----------------------------------------------------------------------------


class TestRenderPlanText:
    def test_empty_plan_returns_empty_string(self):
        assert render_plan_text(UpdatePlan(entries=())) == ""

    def test_unchanged_only_returns_empty_when_not_verbose(self):
        plan = UpdatePlan(
            entries=(
                PlanEntry(
                    dep_key="o/r",
                    action="unchanged",
                    display_name="o/r",
                    old_resolved_ref="main",
                    new_resolved_ref="main",
                    old_resolved_commit="a" * 40,
                    new_resolved_commit="a" * 40,
                ),
            )
        )

        assert render_plan_text(plan) == ""

    def test_update_entry_includes_ref_transition_and_files(self):
        plan = UpdatePlan(
            entries=(
                PlanEntry(
                    dep_key="o/r",
                    action="update",
                    display_name="o/r",
                    old_resolved_ref="main",
                    new_resolved_ref="main",
                    old_resolved_commit="a" * 40,
                    new_resolved_commit="b" * 40,
                    deployed_files=(".github/skills/x/SKILL.md",),
                ),
            )
        )

        text = render_plan_text(plan)

        assert "[~]" in text  # update symbol
        assert "o/r" in text
        assert "aaaaaaa" in text  # short old commit
        assert "bbbbbbb" in text  # short new commit
        assert "SKILL.md" in text
        assert "1 updated" in text  # summary line

    def test_only_ascii_in_rendered_output(self):
        """Encoding rule: printable ASCII only (Windows cp1252 safe)."""
        plan = UpdatePlan(
            entries=(
                PlanEntry(
                    dep_key="o/r",
                    action="add",
                    display_name="o/r",
                    new_resolved_ref="main",
                    new_resolved_commit="c" * 40,
                ),
            )
        )

        text = render_plan_text(plan)

        for ch in text:
            assert ord(ch) <= 0x7E or ch in ("\n", "\r"), f"Non-ASCII char: {ch!r}"

    def test_verbose_includes_unchanged_count(self):
        plan = UpdatePlan(
            entries=(
                PlanEntry(
                    dep_key="o/r",
                    action="unchanged",
                    display_name="o/r",
                    old_resolved_ref="main",
                    new_resolved_ref="main",
                    old_resolved_commit="a" * 40,
                    new_resolved_commit="a" * 40,
                ),
                PlanEntry(
                    dep_key="o/s",
                    action="update",
                    display_name="o/s",
                    old_resolved_commit="b" * 40,
                    new_resolved_commit="c" * 40,
                ),
            )
        )

        text = render_plan_text(plan, verbose=True)

        assert "[=]" in text
        assert "1 unchanged" in text

    def test_registry_update_suppresses_dash_to_dash_when_both_commits_absent(self):
        """Registry deps (no resolved_commit) must not produce a confusing (- -> -) indicator."""
        plan = UpdatePlan(
            entries=(
                PlanEntry(
                    dep_key="o/r",
                    action="update",
                    display_name="o/r",
                    old_resolved_ref="1.0.0",
                    new_resolved_ref="1.1.0",
                    old_resolved_commit=None,
                    new_resolved_commit=None,
                ),
            )
        )

        text = render_plan_text(plan)

        assert "- -> -" not in text
        assert "1.0.0 -> 1.1.0" in text


# -----------------------------------------------------------------------------
# lockfile_satisfies_manifest
# -----------------------------------------------------------------------------


class TestLockfileSatisfiesManifest:
    def test_satisfied_when_all_manifest_deps_locked(self):
        lock = _new_lockfile()
        lock.add_dependency(_locked("https://github.com/o/r", "main", "a" * 40))
        manifest = [_resolved_dep("https://github.com/o/r", "main", None)]

        ok, reasons = lockfile_satisfies_manifest(lock, manifest)

        assert ok is True
        assert reasons == []

    def test_satisfied_when_private_git_dep_lock_key_is_host_qualified(self):
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="org/private-skills",
                host="git.example.com",
                resolved_ref="main",
                resolved_commit="a" * 40,
                depth=1,
            )
        )
        manifest = [DependencyReference.parse("git@git.example.com:org/private-skills.git#main")]

        ok, reasons = lockfile_satisfies_manifest(lock, manifest)

        assert ok is True
        assert reasons == []

    def test_non_default_hosts_keep_distinct_lockfile_keys(self):
        lock = _new_lockfile()
        for host, commit in (("git-a.example.com", "a"), ("git-b.example.com", "b")):
            lock.add_dependency(
                LockedDependency(
                    repo_url="org/shared-skills",
                    host=host,
                    resolved_ref="main",
                    resolved_commit=commit * 40,
                    depth=1,
                )
            )

        assert sorted(lock.dependencies) == [
            "git-a.example.com/org/shared-skills",
            "git-b.example.com/org/shared-skills",
        ]

    def test_satisfied_when_github_git_dep_uses_default_host_key(self):
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="org/public-skills",
                host="github.com",
                resolved_ref="main",
                resolved_commit="b" * 40,
                depth=1,
            )
        )
        manifest = [DependencyReference.parse("git@github.com:org/public-skills.git#main")]

        ok, reasons = lockfile_satisfies_manifest(lock, manifest)

        assert ok is True
        assert reasons == []

    def test_unsatisfied_when_manifest_dep_missing_from_lock(self):
        lock = _new_lockfile()
        manifest = [_resolved_dep("https://github.com/missing/r", "main", None)]

        ok, reasons = lockfile_satisfies_manifest(lock, manifest)

        assert ok is False
        assert len(reasons) == 1
        assert "missing" in reasons[0]

    @pytest.mark.parametrize(
        ("manifest_ref", "locked_ref", "commit", "satisfied"),
        [
            (None, None, "a" * 40, True),
            ("main", "main", "a" * 40, True),
            ("release", "main", "a" * 40, False),
            (None, "main", "a" * 40, False),
            ("main", None, "a" * 40, False),
            ("a" * 40, "a" * 40, "a" * 40, True),
            ("A" * 40, "A" * 40, "a" * 40, True),
            ("a" * 40, "a" * 40, "b" * 40, False),
        ],
    )
    def test_frozen_compares_declared_identity_without_resolving_upstream(
        self, manifest_ref: str | None, locked_ref: str | None, commit: str, satisfied: bool
    ) -> None:
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="owner/package", resolved_ref=locked_ref, resolved_commit=commit
            )
        )
        manifest = [DependencyReference(repo_url="owner/package", reference=manifest_ref)]
        before = lock.to_yaml()
        ok, reasons = lockfile_satisfies_manifest(lock, manifest)
        assert ok is satisfied
        assert bool(reasons) is not satisfied
        assert lock.to_yaml() == before

    def test_frozen_rejects_custom_host_backend_change(self):
        """The same host/ref cannot reuse a lock from a different backend."""
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="owner/package",
                host="code.example.com",
                resolved_ref="main",
                resolved_commit="a" * 40,
            )
        )
        manifest = [
            DependencyReference(
                repo_url="owner/package",
                host="code.example.com",
                host_type="gitlab",
                reference="main",
            )
        ]
        before = lock.to_yaml()
        assert lockfile_satisfies_manifest(lock, manifest) == (
            False,
            [
                "  - code.example.com/owner/package: declared source, ref, host provider, "
                "or transport differs from apm.lock.yaml"
            ],
        )
        assert lock.to_yaml() == before

    @pytest.mark.parametrize("reference", ["1.0.0", "^1.0.0", "2.0.0"])
    @pytest.mark.parametrize(
        ("declared", "locked", "split"),
        [
            (("a/b/c", None), ("a/b", "c"), "id 'a/b/c' is recorded as 'a/b' + path 'c'"),
            (("a/b", "c"), ("a/b/c", None), "id 'a/b' + path 'c' is recorded as 'a/b/c'"),
            (("a/b", "c"), ("a/b", "c"), None),
        ],
        ids=["whole-to-split", "split-to-whole", "alike"],
    )
    def test_frozen_names_a_registry_id_split_only_when_the_version_matches(
        self,
        declared: tuple[str, str | None],
        locked: tuple[str, str | None],
        split: str | None,
        reference: str,
    ) -> None:
        """A split alone is named; a changed version keeps the general reason (#7881)."""
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url=locked[0],
                virtual_path=locked[1],
                is_virtual=locked[1] is not None,
                source="registry",
                version="1.0.0",
                resolved_ref="1.0.0",
            )
        )
        manifest = DependencyReference(
            repo_url=declared[0],
            virtual_path=declared[1],
            is_virtual=declared[1] is not None,
            source="registry",
            reference=reference,
        )
        reason = (
            "declared source, ref, host provider, or transport differs from apm.lock.yaml"
            if reference == "2.0.0"
            else split
        )
        assert lockfile_satisfies_manifest(lock, [manifest]) == (
            reason is None,
            [f"  - a/b/c: {reason}"] if reason else [],
        )

    @pytest.mark.parametrize("locked_insecure", [False, True])
    def test_frozen_git_semver_refuses_transport_change_and_recovers(
        self, locked_insecure: bool
    ) -> None:
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="owner/package",
                resolved_ref="v1.2.3",
                constraint="^1.2.0",
                resolved_commit="a" * 40,
                is_insecure=locked_insecure,
            )
        )
        manifest = DependencyReference(
            repo_url="owner/package", reference="^1.2.0", is_insecure=not locked_insecure
        )
        before = lock.to_yaml()
        assert lockfile_satisfies_manifest(lock, [manifest]) == (
            False,
            [
                "  - owner/package: declared source, ref, host provider, "
                "or transport differs from apm.lock.yaml"
            ],
        )
        assert lock.to_yaml() == before
        manifest.is_insecure = locked_insecure
        assert lockfile_satisfies_manifest(lock, [manifest]) == (True, [])
        assert lock.to_yaml() == before

    @pytest.mark.parametrize(
        ("manifest_host_type", "locked_host_type"), [(None, "gitlab"), ("gitlab", None)]
    )
    def test_frozen_accepts_explicit_and_inferred_equivalent_provider_forms(
        self, manifest_host_type: str | None, locked_host_type: str | None
    ) -> None:
        lock = _new_lockfile()
        lock.add_dependency(
            LockedDependency(
                repo_url="owner/package",
                host="gitlab.com",
                host_type=locked_host_type,
                resolved_ref="main",
                resolved_commit="a" * 40,
            )
        )
        manifest = [
            DependencyReference(
                repo_url="owner/package",
                host="gitlab.com",
                host_type=manifest_host_type,
                reference="main",
            )
        ]
        assert lockfile_satisfies_manifest(lock, manifest) == (True, [])

    def test_local_deps_require_locked_evidence(self):
        """Local dependencies require a recorded baseline even without a ref."""
        lock = _new_lockfile()
        local = DependencyReference(repo_url="local", local_path="./vendor/pkg")
        local.is_local = True

        ok, reasons = lockfile_satisfies_manifest(lock, [local])

        assert ok is False
        assert reasons == ["  - ./vendor/pkg is declared in apm.yml but missing from apm.lock.yaml"]

    def test_orphan_lockfile_entries_do_not_fail_check(self):
        """Lock has extra entries not in manifest -- structural check passes."""
        lock = _new_lockfile()
        lock.add_dependency(_locked("https://github.com/o/r", "main", "a" * 40))
        lock.add_dependency(_locked("https://github.com/orphan/r", "main", "b" * 40))
        manifest = [_resolved_dep("https://github.com/o/r", "main", None)]

        ok, reasons = lockfile_satisfies_manifest(lock, manifest)

        assert ok is True
        assert reasons == []


@pytest.mark.parametrize(
    ("dependencies", "required"),
    [
        ({}, False),
        ({"apm": []}, False),
        ({"apm": ["owner/repo"]}, True),
        ({"mcp": [{"name": "srv", "registry": False, "transport": "stdio", "command": "x"}]}, True),
        ({"lsp": [{"name": "lsp", "command": "x", "extensionToLanguage": {".f": "f"}}]}, True),
    ],
)
def test_manifest_requires_lockfile_only_when_something_is_declared(
    tmp_path, dependencies: dict, required: bool
) -> None:
    """One owner answers whether a missing lockfile is converged (#4050)."""
    from apm_cli.install.plan import manifest_requires_lockfile
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.utils.yaml_io import dump_yaml

    manifest = tmp_path / "apm.yml"
    dump_yaml({"name": "p", "version": "1.0.0", "dependencies": dependencies}, manifest)

    assert manifest_requires_lockfile(APMPackage.from_apm_yml(manifest)) is required
