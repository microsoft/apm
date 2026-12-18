"""Table test at the owner: which paths are a declared local source (#6553)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.deps.lockfile import LockedDependency, LockFile, get_lockfile_path
from apm_cli.integration.cleanup import remove_stale_deployed_files
from apm_cli.integration.protected_sources import protected_source
from apm_cli.models.apm_package import clear_apm_yml_cache
from apm_cli.models.dependency import DependencyReference
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.diagnostics import DiagnosticCollector
from tests.utils.deployment_evidence import receipted_evidence

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-OWN-file-level-deploy-sync-cleanup"),
]


def _project(tmp_path: Path, *paths: str) -> Path:
    root = tmp_path / "project"
    (root / ".claude" / "skills" / "review").mkdir(parents=True)
    entries = "".join(f"    - path: {path}\n" for path in paths)
    (root / "apm.yml").write_text(
        f"name: c\nversion: 1.0.0\ndependencies:\n  apm:\n{entries}", encoding="utf-8"
    )
    return root


@pytest.mark.parametrize(
    ("rel_path", "expected"),
    [
        (".claude/skills/review", True),
        (".claude/skills/review/SKILL.md", True),
        # One folder on a case-insensitive fs; on a case-sensitive fs a case-distinct
        # sibling also matches, so its claim is released (kept), never deleted.
        (".Claude/Skills/Review/SKILL.md", True),
        (".claude/skills/review-two/SKILL.md", False),
        (".agents/skills/review/SKILL.md", False),
        ("cowork://skills/review", False),
    ],
)
def test_a_declared_harness_local_source(tmp_path: Path, rel_path: str, expected: bool) -> None:
    root = _project(tmp_path, "./.claude/skills/review")
    assert protected_source(root, rel_path) is expected


def test_a_dotdot_reentry_declaration(tmp_path: Path) -> None:
    root = _project(tmp_path, "../project/.claude/skills/review")
    assert protected_source(root, ".claude/skills/review/SKILL.md")


def test_an_absolute_declaration(tmp_path: Path) -> None:
    root = _project(tmp_path, str(tmp_path / "project" / ".claude" / "skills" / "review"))
    assert protected_source(root, ".claude/skills/review/SKILL.md")


def test_a_link_alias_locked_source(tmp_path: Path) -> None:
    """The resolver canonicalizes a locked `./review` link to its real folder."""
    root = _project(tmp_path)
    (root / "review").symlink_to(root / ".claude" / "skills" / "review")
    lock = LockFile()
    lock.add_dependency(
        LockedDependency.from_dependency_ref(
            DependencyReference.parse_from_dict({"path": "./review"}),
            resolved_commit=None,
            depth=1,
            resolved_by=None,
        )
    )
    lock.save(get_lockfile_path(root))
    assert protected_source(root, ".claude/skills/review/SKILL.md")


def test_an_undeclared_project_protects_nothing(tmp_path: Path) -> None:
    root = _project(tmp_path)
    assert not protected_source(root, ".claude/skills/review/SKILL.md")


def test_a_user_scope_home_relative_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """User scope: a ~/ key is expanded with both home variables set to one native path."""
    home = tmp_path / "home"
    (home / ".apm").mkdir(parents=True)
    (home / ".claude" / "skills" / "review").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    (home / ".apm" / "apm.yml").write_text(
        "name: u\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ~/.claude/skills/review\n",
        encoding="utf-8",
    )
    assert protected_source(home, ".claude/skills/review/SKILL.md", True)


def test_an_external_user_root_absolute_stale_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLAUDE_CONFIG_DIR outside HOME records absolute stale paths; they still match."""
    home = tmp_path / "home"
    (home / ".apm").mkdir(parents=True)
    external = tmp_path / "srv" / "claude" / "skills" / "review"
    external.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    (home / ".apm" / "apm.yml").write_text(
        f"name: u\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: {external.as_posix()}\n",
        encoding="utf-8",
    )
    assert protected_source(home, (external / "SKILL.md").as_posix(), True)


def test_a_replacement_the_manifest_introduces_before_any_lock(tmp_path: Path) -> None:
    """A local replacement declared in this run (no lock row yet) is a source already."""
    root = _project(tmp_path)
    (root / "apm.yml").write_text(
        '$schema: "https://microsoft.github.io/apm/specs/schemas/'
        'manifest-source-replacements-v1.schema.json"\n'
        "name: c\nversion: 1.0.0\ndependencies:\n  apm:\n    - acme/review#v1.0.0\n"
        "replace:\n  - for: {git: https://github.com/acme/review.git}\n"
        "    with: {path: ./.claude/skills/review}\n",
        encoding="utf-8",
    )
    assert protected_source(root, ".claude/skills/review/SKILL.md")


def test_each_invocation_reads_the_current_declarations(tmp_path: Path) -> None:
    """The set lives for one command: the next one sees an added declaration."""
    root = _project(tmp_path)
    with invocation_scope():
        assert not protected_source(root, ".claude/skills/review/SKILL.md")
    clear_apm_yml_cache()  # each CLI command parses apm.yml afresh
    (root / "apm.yml").write_text(
        "name: c\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./.claude/skills/review\n",
        encoding="utf-8",
    )
    with invocation_scope():
        assert protected_source(root, ".claude/skills/review/SKILL.md")


@pytest.mark.parametrize("member", [None, "SKILL.md"], ids=["empty-source", "receipted-member"])
@pytest.mark.parametrize("declared", [True, False], ids=["declared", "control"])
def test_a_stale_parent_skill_directory_keeps_a_nested_declared_source(
    tmp_path: Path, member: str | None, declared: bool
) -> None:
    """A stale parent skill-directory claim never removes a declared source inside it."""
    nested = "./.claude/skills/bundle/inner"
    root = _project(tmp_path, *([nested] if declared else []))
    parent = root / ".claude" / "skills" / "bundle"
    (parent / "inner").mkdir(parents=True)
    (parent / "SKILL.md").write_text("bundle\n", encoding="utf-8")
    members = [".claude/skills/bundle/SKILL.md"]
    if member:
        (parent / "inner" / member).write_text("inner\n", encoding="utf-8")
        members.append(f".claude/skills/bundle/inner/{member}")

    result = remove_stale_deployed_files(
        [".claude/skills/bundle/", *members],
        root,
        dep_key="pkg",
        targets=None,
        diagnostics=DiagnosticCollector(verbose=False),
        evidence=receipted_evidence(root),
        recorded_hashes={rel: compute_file_hash(root / rel) for rel in members},
    )

    assert (parent / "inner").is_dir() is declared, result
    assert not (parent / "SKILL.md").exists(), result


@pytest.mark.parametrize("declared", [True, False], ids=["declared", "control"])
def test_a_user_scope_source_inside_the_cowork_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared: bool
) -> None:
    """A cowork:// claim decodes through the cowork locator: a declared source there stays."""
    home = tmp_path / "home"
    (home / ".apm").mkdir(parents=True)
    cowork = tmp_path / "cowork-skills"
    skill = cowork / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("review\n", encoding="utf-8")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    monkeypatch.setenv("APM_COPILOT_COWORK_SKILLS_DIR", str(cowork))
    entry = f"    - path: {skill.parent.as_posix()}\n" if declared else "    []\n"
    (home / ".apm" / "apm.yml").write_text(
        f"name: u\nversion: 1.0.0\ndependencies:\n  apm:\n{entry}", encoding="utf-8"
    )
    stale = "cowork://skills/review/SKILL.md"

    result = remove_stale_deployed_files(
        [stale],
        home,
        dep_key="pkg",
        targets=None,
        diagnostics=DiagnosticCollector(verbose=False),
        evidence=receipted_evidence(cowork, deploy_root=home),
        user_scope=True,
    )

    assert skill.exists() is declared, result
    assert (stale in result.released) is declared, result


def test_a_manifest_link_alias_resolves_to_its_real_folder(tmp_path: Path) -> None:
    """A manifest-only `./review` link (no lock row yet) names the real folder."""
    root = _project(tmp_path, "./review")
    (root / "review").symlink_to(root / ".claude" / "skills" / "review")
    assert protected_source(root, ".claude/skills/review/SKILL.md")


def test_cowork_root_discovery_runs_once_per_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cost: one cowork root discovery per command, not one per stale cowork claim."""
    home = tmp_path / "home"
    (home / ".apm").mkdir(parents=True)
    cowork = tmp_path / "cowork-skills"
    names = ("one", "two", "three")
    for name in names:
        (cowork / name).mkdir(parents=True)
        (cowork / name / "SKILL.md").write_text(f"{name}\n", encoding="utf-8")
    for variable in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(variable, str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    entries = "".join(f"    - path: {(cowork / name).as_posix()}\n" for name in names)
    (home / ".apm" / "apm.yml").write_text(
        f"name: u\nversion: 1.0.0\ndependencies:\n  apm:\n{entries}", encoding="utf-8"
    )
    calls = []

    def discover():
        calls.append(1)
        return cowork

    monkeypatch.setattr(
        "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir", discover
    )
    stale = [f"cowork://skills/{name}/SKILL.md" for name in names]

    with invocation_scope():
        result = remove_stale_deployed_files(
            stale,
            home,
            dep_key="pkg",
            targets=None,
            diagnostics=DiagnosticCollector(verbose=False),
            evidence=receipted_evidence(cowork, deploy_root=home),
            user_scope=True,
        )

    assert sorted(result.released) == sorted(stale), result
    assert all((cowork / name / "SKILL.md").is_file() for name in names)
    assert len(calls) == 1, calls


def test_each_command_in_one_process_resolves_the_cowork_root_afresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for the once-per-command cost: a second command in the same process (a
    watcher, an in-process test run) resolves the cowork root again, once."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    resolve_root = KNOWN_TARGETS["copilot-cowork"].user_root_resolver
    calls = []

    def discover():
        calls.append(1)
        return tmp_path / f"cowork-{len(calls)}"

    monkeypatch.setattr(
        "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir", discover
    )

    roots = []
    for _command in range(2):
        with invocation_scope():
            roots.append((resolve_root(), resolve_root()))

    assert len(calls) == 2, calls
    assert roots == [(tmp_path / "cowork-1",) * 2, (tmp_path / "cowork-2",) * 2]


def test_a_source_the_staged_lock_drops_is_released_from_the_run_start_lock(
    tmp_path: Path,
) -> None:
    """Uninstall's seam: the dependency is gone from the manifest and the staged lock, yet
    the run-start (committed) lock still names its in-place source, so the deletion owner
    releases a path under it instead of deleting it."""
    from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_write_scope

    root = _project(tmp_path)
    skill = root / ".claude" / "skills" / "review" / "SKILL.md"
    skill.write_text("review\n", encoding="utf-8")
    lock_path = get_lockfile_path(root)
    committed = LockFile()
    committed.add_dependency(
        LockedDependency.from_dependency_ref(
            DependencyReference.parse_from_dict({"path": "./.claude/skills/review"}),
            resolved_commit=None,
            depth=1,
            resolved_by=None,
        )
    )
    committed.save(lock_path)
    stale = ".claude/skills/review/SKILL.md"

    with invocation_scope(), lockfile_write_scope(LockfileWriter.UNINSTALL):
        LockFile().save(lock_path)  # staged: the dependency is dropped, as uninstall does
        assert not LockFile.read(lock_path).get_package_dependencies()
        result = remove_stale_deployed_files(
            [stale],
            root,
            dep_key="./.claude/skills/review",
            targets=None,
            diagnostics=DiagnosticCollector(verbose=False),
            evidence=receipted_evidence(root),
            recorded_hashes={stale: compute_file_hash(skill)},
        )

    assert result.released == [stale], result
    assert skill.read_text(encoding="utf-8") == "review\n", result


def test_a_directory_only_stale_claim_retires_the_nested_sources_receipts(tmp_path: Path) -> None:
    """#6553 follow-up (1): the stale inventory names only the parent skill directory.
    The nested declared source stays, and its receipts are retired in the same batch,
    so a later prune cannot delete it once it is undeclared."""
    root = _project(tmp_path, "./.claude/skills/bundle/inner")
    parent = root / ".claude" / "skills" / "bundle"
    (parent / "inner").mkdir(parents=True)
    (parent / "SKILL.md").write_text("bundle\n", encoding="utf-8")
    (parent / "inner" / "SKILL.md").write_text("inner\n", encoding="utf-8")
    original = (parent / "inner" / "SKILL.md").read_bytes()
    retirements: list[Path] = []

    result = remove_stale_deployed_files(
        [".claude/skills/bundle/"],
        root,
        dep_key="pkg",
        targets=None,
        diagnostics=DiagnosticCollector(verbose=False),
        evidence=receipted_evidence(root),
        recorded_hashes={},
        receipt_retirements=retirements,
    )

    assert (parent / "inner" / "SKILL.md").read_bytes() == original, result
    retired = {path.resolve() for path in retirements}
    assert (parent / "inner").resolve() in retired, (retirements, result)


def test_the_next_command_sees_a_lock_changed_between_commands(tmp_path: Path) -> None:
    """The run-start lock belongs to one command: after the lock changes between two
    in-process commands, the second one protects the source its own start names."""
    from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_write_scope

    root = _project(tmp_path)
    skill = root / ".claude" / "skills" / "review" / "SKILL.md"
    skill.write_text("review\n", encoding="utf-8")
    lock_path = get_lockfile_path(root)
    LockFile().save(lock_path)
    with invocation_scope():
        LockFile.read(lock_path)  # the first command starts from a lock with no source
    declared = LockFile()
    declared.add_dependency(
        LockedDependency.from_dependency_ref(
            DependencyReference.parse_from_dict({"path": "./.claude/skills/review"}),
            resolved_commit=None,
            depth=1,
            resolved_by=None,
        )
    )
    lock_path.write_text(declared.to_yaml(), encoding="utf-8")  # changed between commands
    stale = ".claude/skills/review/SKILL.md"

    with invocation_scope(), lockfile_write_scope(LockfileWriter.UNINSTALL):
        assert LockFile.read(lock_path).get_package_dependencies()
        LockFile().save(lock_path)  # staged: the dependency is dropped, as uninstall does
        result = remove_stale_deployed_files(
            [stale],
            root,
            dep_key="./.claude/skills/review",
            targets=None,
            diagnostics=DiagnosticCollector(verbose=False),
            evidence=receipted_evidence(root),
            recorded_hashes={stale: compute_file_hash(skill)},
        )

    assert result.released == [stale], result
    assert skill.read_text(encoding="utf-8") == "review\n", result


def test_an_absolute_user_scope_claim_through_a_link_names_its_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A claim under a configured root outside HOME (absolute) resolves through a link."""
    home = tmp_path / "home"
    (home / ".apm").mkdir(parents=True)
    source = home / "src" / "review"
    source.mkdir(parents=True)
    (home / ".apm" / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ~/src/review\n",
        encoding="utf-8",
    )
    config = tmp_path / "claude-config" / "skills"
    config.mkdir(parents=True)
    (config / "review").symlink_to(source, target_is_directory=True)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    clear_apm_yml_cache()

    with invocation_scope():
        assert protected_source(home, (config / "review" / "SKILL.md").as_posix(), True)


def test_a_transitive_source_canonicalizes_at_its_declaring_package(tmp_path: Path) -> None:
    """A transitive ``../review`` edge anchors at its declaring package (the resolver's
    root-relative anchored_local_path), so a link on that path still names the source."""
    from types import SimpleNamespace

    from apm_cli.integration.protected_sources import note_resolved_sources

    root = _project(tmp_path)
    (root / "vendor").symlink_to(root / ".claude" / "skills", target_is_directory=True)
    edge = SimpleNamespace(
        is_local=True, local_path="../review", anchored_local_path="vendor/review"
    )
    ctx = SimpleNamespace(scope=None, project_root=root, deps_to_install=[edge])

    with invocation_scope():
        note_resolved_sources(ctx)
        assert protected_source(root, ".claude/skills/review/SKILL.md")


def test_a_source_the_lock_drops_survives_a_flushed_write_before_cleanup(
    tmp_path: Path,
) -> None:
    """Prune's seam: the command commits the lock without the removed local dependency
    (flush) and only then sweeps receipt orphans (dep_key ""); the source it started
    with is still released, never deleted."""
    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        flush_lockfile_writes,
        lockfile_write_scope,
    )

    root = _project(tmp_path)
    skill = root / ".claude" / "skills" / "review" / "SKILL.md"
    skill.write_text("review\n", encoding="utf-8")
    lock_path = get_lockfile_path(root)
    declared = LockFile()
    declared.add_dependency(
        LockedDependency.from_dependency_ref(
            DependencyReference.parse_from_dict({"path": "./.claude/skills/review"}),
            resolved_commit=None,
            depth=1,
            resolved_by=None,
        )
    )
    declared.save(lock_path)
    stale = ".claude/skills/review/SKILL.md"

    with invocation_scope(), lockfile_write_scope(LockfileWriter.PRUNE):
        assert LockFile.read(lock_path).get_package_dependencies()  # the run starts here
        LockFile().write(lock_path)
        flush_lockfile_writes()  # committed mid-command, as prune does
        assert not LockFile.read(lock_path).get_package_dependencies()
        result = remove_stale_deployed_files(
            [stale],
            root,
            dep_key="",
            targets=None,
            diagnostics=DiagnosticCollector(verbose=False),
            evidence=receipted_evidence(root),
            recorded_hashes={stale: compute_file_hash(skill)},
        )

    assert result.released == [stale], result
    assert skill.read_text(encoding="utf-8") == "review\n", result


def test_a_cached_first_read_still_anchors_the_run_start_view(tmp_path: Path) -> None:
    """A second in-process command whose first lockfile read is a cache hit (an earlier
    command read the same bytes) still starts from that lock: after a flushed removal,
    its receipt-orphan sweep keeps the source."""
    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        flush_lockfile_writes,
        lockfile_write_scope,
    )

    root = _project(tmp_path)
    skill = root / ".claude" / "skills" / "review" / "SKILL.md"
    skill.write_text("review\n", encoding="utf-8")
    lock_path = get_lockfile_path(root)
    declared = LockFile()
    declared.add_dependency(
        LockedDependency.from_dependency_ref(
            DependencyReference.parse_from_dict({"path": "./.claude/skills/review"}),
            resolved_commit=None,
            depth=1,
            resolved_by=None,
        )
    )
    declared.save(lock_path)
    with invocation_scope():
        LockFile.read(lock_path)  # an earlier command caches these bytes
    stale = ".claude/skills/review/SKILL.md"

    with invocation_scope(), lockfile_write_scope(LockfileWriter.PRUNE):
        assert LockFile.read(lock_path).get_package_dependencies()  # a cache hit
        LockFile().write(lock_path)
        flush_lockfile_writes()
        result = remove_stale_deployed_files(
            [stale],
            root,
            dep_key="",
            targets=None,
            diagnostics=DiagnosticCollector(verbose=False),
            evidence=receipted_evidence(root),
            recorded_hashes={stale: compute_file_hash(skill)},
        )

    assert result.released == [stale], result
    assert skill.read_text(encoding="utf-8") == "review\n", result


def test_an_unresolvable_lock_entry_keeps_every_other_source_protected(tmp_path: Path) -> None:
    """One locked local dependency whose parent is missing protects what it can and
    never drops the others: uninstalling a valid in-place source keeps it, and one
    warning names the entry that does not resolve."""
    from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_write_scope

    def row(path: str, parent: str | None):
        return LockedDependency.from_dependency_ref(
            DependencyReference.parse_from_dict({"path": path}),
            resolved_commit=None,
            depth=2 if parent else 1,
            resolved_by=parent,
        )

    root = _project(tmp_path)
    skill = root / ".claude" / "skills" / "review" / "SKILL.md"
    skill.write_text("review\n", encoding="utf-8")
    lock_path = get_lockfile_path(root)
    orphan = row("../orphan", "acme/missing-parent")
    committed = LockFile()
    committed.add_dependency(row("./.claude/skills/review", None))
    committed.add_dependency(orphan)
    committed.save(lock_path)
    other = root / ".agents" / "skills" / "other" / "SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("other\n", encoding="utf-8")
    diagnostics = DiagnosticCollector(verbose=False)
    stale = ".claude/skills/review/SKILL.md"
    unproven = ".agents/skills/other/SKILL.md"

    with invocation_scope(), lockfile_write_scope(LockfileWriter.UNINSTALL):
        LockFile.read(lock_path)
        remaining = LockFile()
        remaining.add_dependency(orphan)
        remaining.save(lock_path)  # staged: uninstall drops the valid dependency
        result = remove_stale_deployed_files(
            [stale, unproven],
            root,
            dep_key="./.claude/skills/review",
            targets=None,
            diagnostics=diagnostics,
            evidence=receipted_evidence(root),
            recorded_hashes={path: compute_file_hash(root / path) for path in (stale, unproven)},
        )

    # The valid source is released; the unprovable path fails closed and is retained.
    assert result.released == [stale], result
    assert unproven in result.retained, result
    assert skill.read_text(encoding="utf-8") == "review\n", result
    assert other.read_text(encoding="utf-8") == "other\n", result
    warnings = [d.message for d in diagnostics._diagnostics if "../orphan" in d.message]
    assert len(warnings) == 1, [d.message for d in diagnostics._diagnostics]


def test_a_user_scope_source_behind_a_junction_names_its_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``~/.agents/skills`` as a Windows junction to ``~/.claude/skills``: os.path.islink
    misses a junction (a name-surrogate reparse point), the lstat attributes do not.
    The junction is faked at the I/O boundary (its lstat), on any OS."""
    import os
    from types import SimpleNamespace

    home = tmp_path / "home"
    (home / ".apm").mkdir(parents=True)
    source = home / ".claude" / "skills" / "review"
    source.mkdir(parents=True)
    (home / ".apm" / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ~/.claude/skills/review\n",
        encoding="utf-8",
    )
    junction = home / ".agents" / "skills"
    junction.mkdir(parents=True)  # a plain directory standing in for the junction
    real_lstat, real_realpath = os.lstat, os.path.realpath

    def lstat(path, *args, **kwargs):
        if os.fspath(path) == str(junction):
            return SimpleNamespace(
                st_mode=real_lstat(path).st_mode,
                st_file_attributes=0x400,  # FILE_ATTRIBUTE_REPARSE_POINT
                st_reparse_tag=0xA0000003,  # IO_REPARSE_TAG_MOUNT_POINT, a name surrogate
            )
        return real_lstat(path, *args, **kwargs)

    def realpath(path, **kwargs):
        return (
            str(source.parent)
            if os.fspath(path) == str(junction)
            else real_realpath(path, **kwargs)
        )

    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(os.path, "realpath", realpath)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    clear_apm_yml_cache()

    with invocation_scope():
        assert protected_source(home, ".agents/skills/review/SKILL.md", True)


def test_a_source_declared_in_another_unicode_normalization(tmp_path: Path) -> None:
    """NFD and NFC spellings name one folder on a normalization-insensitive volume, so a
    stale claim in either spelling is a declared source (released, never deleted)."""
    nfd, nfc = "./.claude/skills/cafe\u0301", ".claude/skills/caf\u00e9/SKILL.md"
    root = _project(tmp_path, nfd)
    assert protected_source(root, nfc)


def test_an_absolute_alias_with_a_missing_parent_fails_closed(tmp_path: Path) -> None:
    """A locked entry spelled as an absolute link alias whose resolved_by parent is
    missing cannot be canonicalized: its lexical alias does not name the physical
    folder, so cleanup fails closed instead of deleting the source behind the link."""
    root = _project(tmp_path)
    skill = root / ".claude" / "skills" / "review" / "SKILL.md"
    skill.write_text("review\n", encoding="utf-8")
    alias = tmp_path / "alias"
    alias.symlink_to(root / ".claude" / "skills" / "review")
    lock = LockFile()
    lock.add_dependency(
        LockedDependency.from_dependency_ref(
            DependencyReference.parse_from_dict({"path": alias.as_posix()}),
            resolved_commit=None,
            depth=2,
            resolved_by="acme/missing-parent",
        )
    )
    lock.save(get_lockfile_path(root))
    stale = ".claude/skills/review/SKILL.md"

    with invocation_scope():
        result = remove_stale_deployed_files(
            [stale],
            root,
            dep_key="",
            targets=None,
            diagnostics=DiagnosticCollector(verbose=False),
            evidence=receipted_evidence(root),
            recorded_hashes={stale: compute_file_hash(skill)},
        )

    assert stale in result.retained, result  # fails closed: the claim stays for retry
    assert skill.read_text(encoding="utf-8") == "review\n", result


def test_an_unproven_claim_is_retained_so_the_next_command_still_keeps_it(
    tmp_path: Path,
) -> None:
    """An orphaned locked entry that cannot be located fails closed by RETAINING its
    claims (the caller keeps its lock row), never releasing them: the next command
    still sees the entry and still keeps the files."""
    root = _project(tmp_path)
    kept = root / ".agents" / "skills" / "orphan" / "SKILL.md"
    kept.parent.mkdir(parents=True)
    kept.write_text("orphan\n", encoding="utf-8")
    lock_path = get_lockfile_path(root)
    orphan = LockedDependency.from_dependency_ref(
        DependencyReference.parse_from_dict({"path": "../orphan"}),
        resolved_commit=None,
        depth=2,
        resolved_by="acme/missing-parent",
    )
    stale = ".agents/skills/orphan/SKILL.md"

    for command in ("install", "prune"):
        lock = LockFile()
        lock.add_dependency(orphan)
        lock.save(lock_path)
        with invocation_scope():
            result = remove_stale_deployed_files(
                [stale],
                root,
                dep_key="../orphan",
                targets=None,
                diagnostics=DiagnosticCollector(verbose=False),
                evidence=receipted_evidence(root),
                recorded_hashes={stale: compute_file_hash(kept)},
                failed_path_retained=False,
            )
        assert stale in result.retained, (command, result)
        assert stale not in result.released, (command, result)
        # Retained, so the caller keeps the orphan's lock row for the next command.
        assert kept.read_text(encoding="utf-8") == "orphan\n", (command, result)


def test_a_direct_service_install_keeps_its_resolved_sources(tmp_path: Path) -> None:
    """A direct InstallService.run() opens no invocation scope: the resolved graph's local
    sources still count for the cleanup, and only for it."""
    from types import SimpleNamespace

    from apm_cli.integration.protected_sources import (
        forget_resolved_sources,
        note_resolved_sources,
    )

    root = _project(tmp_path)
    (root / "vendor").symlink_to(root / ".claude" / "skills", target_is_directory=True)
    edge = SimpleNamespace(
        is_local=True, local_path="../review", anchored_local_path="vendor/review"
    )
    ctx = SimpleNamespace(scope=None, project_root=root, deps_to_install=[edge])

    token = note_resolved_sources(ctx)
    try:
        assert protected_source(root, ".claude/skills/review/SKILL.md")
    finally:
        forget_resolved_sources(token)
    assert not protected_source(root, ".claude/skills/review/SKILL.md")


def test_a_source_link_re_pointed_after_cleanup_is_judged_afresh_in_the_same_command(
    tmp_path: Path,
) -> None:
    """The receipt-orphan pass runs after the cleanup phase in one install, after writes
    (post_deps_local, services, plugins) that may re-point a link on a source's path.
    Its query resolves the source again, never from the cleanup's memo."""
    from types import SimpleNamespace

    from apm_cli.integration.protected_sources import (
        forget_resolved_sources,
        note_resolved_sources,
    )

    root = _project(tmp_path, "./review")
    (root / ".agents" / "skills" / "review").mkdir(parents=True)
    (root / "review").symlink_to(root / ".claude" / "skills" / "review")
    ctx = SimpleNamespace(scope=None, project_root=root, deps_to_install=[])

    with invocation_scope():
        token = note_resolved_sources(ctx)  # the cleanup phase
        assert protected_source(root, ".claude/skills/review/SKILL.md")
        assert not protected_source(root, ".agents/skills/review/SKILL.md")
        forget_resolved_sources(token)
        (root / "review").unlink()  # a later write in the same command re-points it
        (root / "review").symlink_to(root / ".agents" / "skills" / "review")
        user_file = root / ".agents" / "skills" / "review" / "SKILL.md"
        user_file.write_bytes(b"the user's own skill\n")
        claim = ".agents/skills/review/SKILL.md"
        # the receipt-orphan pass: the same deletion owner, a later query
        result = remove_stale_deployed_files(
            [claim],
            root,
            dep_key="",
            targets=None,
            diagnostics=DiagnosticCollector(verbose=False),
            evidence=receipted_evidence(root),
            recorded_hashes={claim: compute_file_hash(user_file)},
        )

    assert user_file.read_bytes() == b"the user's own skill\n", result
    assert claim in result.released, result
