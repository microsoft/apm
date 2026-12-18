"""A v0.39.2 marketplace root lock and the catalog's new subdirectory (#5669, R150b).

PROMISE: P-OWN-marketplace-source-admission -- only ``apm update`` migrates a
locked marketplace root to the subdirectory its catalog entry now names (same
host and repository, provenance rows only). A plain ``apm install`` keeps the
lock and names the stale root once with the ``apm update`` remedy, exit
unchanged; ``--dry-run``, ``--frozen`` and ``audit --ci`` never migrate. A
user-written ``git:`` root is never rewritten, a catalog that moved to another
repository keeps the root with one remedy line, and the migrated subdirectory
is a new package: its executables need a fresh approval (no carry-over).
PROMISE: P-LAW-transaction.failed_command_preserves_state -- a command that
does not migrate leaves apm.yml, the lockfile and the deployed tree as they were.

CELL: SRC=marketplace(qualified github root -> subdir) OP={install, update,
update --dry-run, install --frozen, audit --ci} x {provenance root, user git
root, other repository, hooked subdir}. Source: #5669 record v2
(issuecomment-7297412344).
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import (
    HOST,
    MarketplacePackWorld,
    lock_dep,
    output,
    remote_url,
    skill_md,
    tree_bytes,
    write,
)
from tests.integration.test_marketplace_source_path_validation_lifecycle import (
    _CATALOG,
    _IN_MARKET,
    _PACKED_REPO,
    _SUBDIR,
    _catalog,
    _consumer,
    _market,
    _sealed,
    _skills,
)
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-OWN-marketplace-source-admission",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-LAW-idempotency.byte_stable",
        "P-LAW-source.ref_cache_coherent",
    ),
]

_ROOT_KEY = f"{HOST}/{_IN_MARKET}"
_STALE = f"{_ROOT_KEY} is a stale repository root for tool@mk"
_REMEDY = "Run 'apm update' to migrate it to the catalog's subdirectory."
_SWITCH = (
    "Run 'apm uninstall tool@mk', then run 'apm install --refresh tool@mk' to switch to the "
    "source the catalog now names."
)
_RESTORED_REMEDY = "Run 'apm uninstall tool@mk' to drop it until its catalog entry is fixed."


_STATUS = re.compile(r"(?=\[(?:x|!|i|\+|\*|>)\] )")
# Lock fields a kept root may move on update: its own commit and what derives from
# it, plus the catalog provenance re-verification records (QL R173a).
_ROOT_MOVABLE = frozenset(
    {"resolved_commit", "content_hash", "discovered_via", "marketplace_plugin_name"}
    | {"source_url", "source_digest"}
)
_PROVENANCE = frozenset(
    {"discovered_via", "marketplace_plugin_name", "source_url", "source_digest"}
)


def _one_line(text: str, needle: str) -> str:
    """The single status line carrying *needle* (I9: named exactly once).

    ``output()`` collapses whitespace, so a line is the span from one status
    symbol to the next.
    """
    lines = [line.strip() for line in _STATUS.split(text) if needle in line]
    assert len(lines) == 1, text
    return lines[0]


def _rows(lock: dict) -> dict:
    return {(row["repo_url"], row.get("virtual_path")): row for row in lock["dependencies"]}


def _assert_only_root_provenance_moved(before: dict, after: dict, *, named=()) -> None:
    """R173a/b: the kept root moves only its commit and provenance; every other
    row, except the packages this command names, moves only provenance."""
    old, new = _rows(before), _rows(after)
    assert old.keys() == new.keys(), (sorted(old), sorted(new))
    for key, row in old.items():
        if any(name in key[0] for name in named):
            continue
        movable = _ROOT_MOVABLE if key == (_IN_MARKET, None) else _PROVENANCE
        kept = {field: value for field, value in row.items() if field not in movable}
        now = {field: value for field, value in new[key].items() if field not in movable}
        assert now == kept, key


def _state(project: Path) -> tuple:
    """The whole observable state: snapshot plus apm.yml and lockfile bytes."""
    return (
        LifecycleStateSnapshot.capture(project, targets=("copilot",)),
        (project / "apm.yml").read_bytes(),
        (project / "apm.lock.yaml").read_bytes(),
    )


def _to_subdir(
    world: MarketplacePackWorld,
    repository,
    repo: str = _PACKED_REPO,
    subdir: str | None = _SUBDIR,
    ref: str | None = None,
) -> None:
    entry = {"source": "github", "repo": repo, **({"subdir": subdir} if subdir else {})}
    if ref:
        entry["ref"] = ref
    write(repository.worktree / _CATALOG, _catalog(entry, {}) + "\n")
    world.repos.commit(repository, message="the catalog names a subdirectory")


def _stale_root(world: MarketplacePackWorld, name: str = "stale") -> tuple[Path, object]:
    """A consumer locked at the repository root, as v0.39.2 resolved it, and a
    catalog that now names ``packages/tool`` in the same repository."""
    repository = _market(world, {"source": "github", "repo": _PACKED_REPO})
    project = _consumer(world, name)
    world.apm(project, "install", "tool@mk")
    assert lock_dep(world.lock(project), _IN_MARKET).get("virtual_path") is None
    _to_subdir(world, repository)
    return project, repository


def _assert_migrated(world: MarketplacePackWorld, project: Path) -> None:
    rows = [row for row in world.lock(project)["dependencies"] if row["repo_url"] == _IN_MARKET]
    assert [row.get("virtual_path") for row in rows] == [_SUBDIR], rows
    skills = _skills(project)
    assert any(rel.endswith("/tool-skill/SKILL.md") for rel in skills), skills
    assert not any(rel.endswith("/root-skill/SKILL.md") for rel in skills), skills


def test_plain_install_names_a_stale_root_once(tmp_path: Path, apm_binary_path: Path) -> None:
    """R150b: plain install keeps the root lock, one [!] with the update remedy, exit 0."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, _ = _stale_root(world)
    before = _state(project)

    result = world.apm(project, "install", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    assert text.count(_STALE) == 1, text
    assert f"{_ROOT_KEY}/{_SUBDIR}. {_REMEDY}" in text, text
    assert "Migrating" not in text, text
    assert _state(project) == before

    again = world.apm(project, "install", expect=None)  # I2: same bytes, named again

    assert again.returncode == 0 and output(again).count(_STALE) == 1, output(again)
    assert _state(project) == before


def test_update_migration_is_a_fixed_point(tmp_path: Path, apm_binary_path: Path) -> None:
    """I2: after the migrating update, a second update changes no byte and names nothing."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, _ = _stale_root(world)
    first = world.apm(project, "update", "--yes")
    _assert_migrated(world, project)
    # R173(e): no raw logger line; green once #5689 (#5687) routes the cache discard
    # through the console owner.
    assert "WARNING apm_cli" not in output(first), output(first)
    settled = _state(project)

    again = world.apm(project, "update", "--yes", expect=None)

    assert again.returncode == 0, output(again)
    assert "Migrating" not in output(again) and _STALE not in output(again), output(again)
    assert "Restored marketplace provenance" not in output(again), output(again)
    assert _state(project) == settled


def test_migrated_state_replays_frozen_and_audits_clean(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I3: install --frozen and audit --ci agree with the migrated lock."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, _ = _stale_root(world)
    world.apm(project, "update", "--yes")
    _assert_migrated(world, project)
    settled = _state(project)

    frozen = world.apm(project, "install", "--frozen", expect=None)

    assert frozen.returncode == 0, output(frozen)
    assert _state(project) == settled
    audit = world.apm(project, "audit", "--ci", expect=None)
    assert audit.returncode == 0, output(audit)
    assert _state(project) == settled


def test_update_dry_run_writes_nothing(tmp_path: Path, apm_binary_path: Path) -> None:
    """G5: update --dry-run may plan the migration but writes no byte."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, _ = _stale_root(world)
    before = _state(project)

    result = world.apm(project, "update", "--dry-run", expect=None)

    assert result.returncode == 0, output(result)
    assert output(result).count("Migrating tool@mk") == 1, output(result)  # names the plan
    assert _state(project) == before
    assert lock_dep(world.lock(project), _IN_MARKET).get("virtual_path") is None


def test_frozen_install_on_a_stale_root_never_migrates(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """G5: --frozen replays the root lock; it never reads the catalog or migrates."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, _ = _stale_root(world)
    before = _state(project)

    result = world.apm(project, "install", "--frozen", expect=None)

    assert result.returncode == 0, output(result)
    assert output(result).count(_STALE) == 0, output(result)
    assert output(result).count("Migrating") == 0, output(result)
    assert _state(project) == before
    audit = world.apm(project, "audit", "--ci", expect=None)  # G5: audit never migrates
    assert audit.returncode == 0, output(audit)
    assert output(audit).count("Migrating") == 0, output(audit)
    assert output(audit).count(_STALE) == 0, output(audit)
    assert _state(project) == before


def test_user_written_git_root_is_never_rewritten(tmp_path: Path, apm_binary_path: Path) -> None:
    """G1: a root the user declared by git URL has no marketplace provenance: kept as written."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    repository = _market(world, {"source": "github", "repo": _PACKED_REPO})
    project = _consumer(world, "authored")
    manifest = load_yaml(project / "apm.yml")
    manifest["dependencies"] = {"apm": [{"git": remote_url("market")}]}
    dump_yaml(manifest, project / "apm.yml")
    world.apm(project, "install")
    row = lock_dep(world.lock(project), _IN_MARKET)
    assert not row.get("discovered_via"), row
    _to_subdir(world, repository)
    manifest_bytes = (project / "apm.yml").read_bytes()
    lock_before = world.lock(project)

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    assert "Migrating" not in text and _STALE not in text, text
    assert (project / "apm.yml").read_bytes() == manifest_bytes
    assert lock_dep(world.lock(project), _IN_MARKET).get("virtual_path") is None
    _assert_only_root_provenance_moved(lock_before, world.lock(project))


@pytest.mark.parametrize("subdir", [_SUBDIR, None], ids=["subdir", "root"])
def test_catalog_moved_to_another_repository_keeps_the_root_with_one_remedy(
    tmp_path: Path, apm_binary_path: Path, subdir: str | None
) -> None:
    """G2: only the same host and repository migrate; another repository, at a subdirectory
    or at its root, keeps the locked root and names the switch once (#5676 review)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, repository = _stale_root(world, "moved")
    other = world.isolated.package_root / "other"
    tool = other / _SUBDIR
    write(tool / "apm.yml", "name: tool\nversion: 1.0.0\ndescription: tool\n")
    write(tool / ".apm" / "skills" / "tool-skill" / "SKILL.md", skill_md("tool-skill"))
    write(other / "apm.yml", "name: other\nversion: 1.0.0\ndescription: other root\n")
    world.publish("other", other)
    _sealed(world)
    _to_subdir(world, repository, repo=f"{HOST}/acme/other", subdir=subdir)
    manifest_bytes = (project / "apm.yml").read_bytes()
    lock_before = world.lock(project)

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    assert text.count(f"{_ROOT_KEY} stays the locked root of tool@mk") == 1, text
    assert _SWITCH in text, text
    assert "Migrating" not in text, text
    assert (project / "apm.yml").read_bytes() == manifest_bytes
    assert lock_dep(world.lock(project), _IN_MARKET).get("virtual_path") is None
    _assert_only_root_provenance_moved(lock_before, world.lock(project))


def test_a_catalog_ref_other_than_the_declared_ref_keeps_the_root_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """RT F2 (QL class 3): a subdirectory at another ref is not migrated; the root is
    kept, named once with the switch, apm.yml is byte-identical, and a rerun is stable."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, repository = _stale_root(world, "moved-ref")
    _to_subdir(world, repository, ref="no-such-ref")
    manifest_bytes = (project / "apm.yml").read_bytes()
    lock_before = world.lock(project)
    kept = f"{_ROOT_KEY} stays the locked root of tool@mk"

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    line = _one_line(text, kept)
    assert line.lstrip().startswith("[!]"), text
    assert "at no-such-ref" in line and _SWITCH in line, text
    assert "Migrating" not in text, text
    assert (project / "apm.yml").read_bytes() == manifest_bytes
    assert lock_dep(world.lock(project), _IN_MARKET).get("virtual_path") is None
    _assert_only_root_provenance_moved(lock_before, world.lock(project))
    settled = _state(project)

    again = world.apm(project, "update", "--yes", expect=None)

    assert again.returncode == 0, output(again)
    assert output(again).count(kept) == 1, output(again)
    assert _state(project) == settled


def _hooked(root: Path, name: str) -> None:
    hooks = {
        "PreToolUse": [
            {
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": f"bash ./scripts/{name}.sh"}],
            }
        ]
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))
    write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", f"#!/bin/bash\necho {name}\n")


def _deployed(project: Path, needle: str) -> list[str]:
    files = tree_bytes(project, exclude=(".git", "apm_modules"))
    return sorted(rel for rel, data in files.items() if needle.encode() in data)


def test_migrated_subdir_needs_a_fresh_executable_approval(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """G4: the subdirectory is a new package identity; the root's hook approval never carries."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    repository = _market(world, {"source": "github", "repo": _PACKED_REPO})
    _hooked(repository.worktree, "root-hook")
    _hooked(repository.worktree / _SUBDIR, "tool-hook")
    world.repos.commit(repository, message="both packages ship a hook")
    project = _consumer(world, "hooked")
    world.apm(project, "install", "tool@mk", expect=None)
    manifest = load_yaml(project / "apm.yml")
    manifest["executables"] = {"allow": {_ROOT_KEY: {"hooks": True}}}
    dump_yaml(manifest, project / "apm.yml")
    world.apm(project, "install")
    assert _deployed(project, "root-hook"), "the approved root hook did not deploy"
    _to_subdir(world, repository)

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    _assert_migrated(world, project)
    assert _deployed(project, "tool-hook") == [], text  # withheld: no approval carried over
    approve = f"apm approve {_ROOT_KEY}/{_SUBDIR}"
    assert text.count(f"{approve}' to approve its hooks") == 1, text  # the withheld hook
    assert text.count(approve) == 2, text  # plus the policy summary's next step
    assert load_yaml(project / "apm.yml")["executables"] == {"allow": {_ROOT_KEY: {"hooks": True}}}


def test_a_named_update_migrates_the_named_package(tmp_path: Path, apm_binary_path: Path) -> None:
    """R155: ``apm update market`` migrates that package, with the same one named line."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, _ = _stale_root(world, "named")

    result = world.apm(project, "update", "market", "--yes", expect=None)

    assert result.returncode == 0, output(result)
    assert output(result).count("Migrating tool@mk") == 1, output(result)
    _assert_migrated(world, project)


def test_a_named_update_of_another_package_names_the_stale_root_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R155: updating another package keeps the stale root and names it once."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, _ = _stale_root(world, "other-named")
    other = world.isolated.package_root / "sidecar"
    write(other / "apm.yml", "name: sidecar\nversion: 1.0.0\ndescription: s\n")
    write(other / ".apm" / "skills" / "side-skill" / "SKILL.md", skill_md("side-skill"))
    world.publish("sidecar", other)
    _sealed(world)
    world.apm(project, "install", remote_url("sidecar"))
    manifest_bytes = (project / "apm.yml").read_bytes()
    lock_before = world.lock(project)

    result = world.apm(project, "update", "sidecar", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    assert text.count(_STALE) == 1 and _REMEDY in text, text
    assert "Migrating" not in text, text
    assert (project / "apm.yml").read_bytes() == manifest_bytes
    assert lock_dep(world.lock(project), _IN_MARKET).get("virtual_path") is None
    _assert_only_root_provenance_moved(lock_before, world.lock(project), named=("sidecar",))


def test_an_edited_root_file_is_kept_when_the_update_migrates(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """G7: the migration retires the root's files through the ownership owner; an edit stays."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, _ = _stale_root(world, "edited")
    (edited,) = [rel for rel in _skills(project) if rel.endswith("/root-skill/SKILL.md")]
    (project / edited).write_text("my own notes\n", encoding="utf-8")

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    rows = [row for row in world.lock(project)["dependencies"] if row["repo_url"] == _IN_MARKET]
    assert [row.get("virtual_path") for row in rows].count(_SUBDIR) == 1, (rows, text)
    # The ownership owner keeps a retained file locked under its old owner, with only
    # that file, so a later install can retry (#3502); nothing else of the root stays.
    retained = edited.rsplit("/", 1)[0]
    for row in rows:
        if row.get("virtual_path") is None:
            files = row.get("deployed_files") or []
            assert all(path.startswith(retained) for path in files), (rows, text)
    assert any(rel.endswith("/tool-skill/SKILL.md") for rel in _skills(project)), text
    assert (project / edited).read_text(encoding="utf-8") == "my own notes\n", text
    # The remediation owner names the kept file once, with its remedy. The cleanup
    # owner's two "Skipped removing" detail lines are pre-existing (any orphan cleanup).
    # Owner wording since main e1740e9d (cleanup.py EDITED reason, kept_note).
    kept = _one_line(text, f"Kept {edited}: edited since APM deployed it.")
    assert "delete it if you no longer need it" in kept, text


def test_a_failed_migrating_update_restores_apm_yml_and_the_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """G6: the catalog names a subdirectory absent at its ref; update fails, nothing moves."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    repository = _market(world, {"source": "github", "repo": _PACKED_REPO})
    project = _consumer(world, "failing")
    world.apm(project, "install", "tool@mk")
    entry = {"source": "github", "repo": _PACKED_REPO, "subdir": "packages/missing"}
    write(repository.worktree / _CATALOG, _catalog(entry, {}) + "\n")
    world.repos.commit(repository, message="the catalog names a missing subdirectory")
    before = (project / "apm.yml").read_bytes(), (project / "apm.lock.yaml").read_bytes()

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 1, text
    restored = _one_line(text, f"{_ROOT_KEY} was not migrated to the catalog's subdirectory")
    assert '"packages/missing" for tool@mk' in restored, text
    assert restored.lstrip().startswith("[x]") and _RESTORED_REMEDY in restored, text
    after = (project / "apm.yml").read_bytes(), (project / "apm.lock.yaml").read_bytes()
    assert after == before, text
    assert any(rel.endswith("/root-skill/SKILL.md") for rel in _skills(project))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only: the seam world")
def test_a_failed_migrating_update_keeps_the_apm_yml_save_the_user_made_while_it_ran(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6664: the user saves apm.yml after the migration wrote it, then the update fails
    before it deploys; neither the rollback nor the update's own restore of its
    pre-migration manifest puts the old manifest over the save."""
    from tests.lifecycle.crash.seam import _PREAMBLE, candidate_command
    from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, _ = _stale_root(world, "saved")
    lock_before = (project / "apm.lock.yaml").read_bytes()
    saved = (project / "apm.yml").read_bytes() + b"# my own note, saved while apm ran\n"
    (tmp_path / "user-apm.yml").write_bytes(saved)
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(_PREAMBLE, encoding="utf-8")
    log = tmp_path / "hits.log"
    edit = "apm_cli.commands.update:_write_subdir_migrations:after"
    env = {
        **world.env,
        "PYTHONPATH": os.pathsep.join([str(hook), world.env.get("PYTHONPATH", "")]),
        "APM_TEST_FAIL_PHASE": "apm_cli.install.transaction:InstallTransaction.journal_deploy_writes",
        "APM_TEST_EDIT_PHASE": edit,
        "APM_TEST_EDIT_FROM": str(tmp_path / "user-apm.yml"),
        "APM_TEST_EDIT_PATH": str(project / "apm.yml"),
        "APM_TEST_KILL_LOG": str(log),
    }
    runner = ApmLifecycleRunner(candidate_command(), timeout_seconds=180)

    result = runner.run(("update", "--yes"), scenario_id="mp", cwd=project, env=env)

    text = output(result)
    assert log.is_file() and f"edit {edit}" in log.read_text(encoding="ascii"), text
    assert result.returncode == 1, text
    assert (project / "apm.yml").read_bytes() == saved, text
    assert (project / "apm.lock.yaml").read_bytes() == lock_before, text
    kept = [
        line
        for line in _STATUS.split(text)
        if line.strip().startswith("[!]") and "apm.yml" in line and "changed" in line
    ]
    assert len(kept) == 1 and ("kept" in kept[0] or "not restored" in kept[0]), text
    assert "restored to its previous state" not in text, text
    assert _RESTORED_REMEDY not in text, text


@pytest.mark.parametrize(
    "subdir",
    [
        pytest.param("packages/tool #x", id="hash"),
        pytest.param(
            "packages/a: b",
            id="colon",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="no colon in Windows paths"),
        ),
    ],
)
def test_a_yaml_hostile_subdir_migrates_to_exactly_that_subdir(
    tmp_path: Path, apm_binary_path: Path, subdir: str
) -> None:
    """RT F1 (R3): YAML-significant characters stay data; apm.yml re-parses to exactly
    the catalog's subdirectory, never a truncated or different package."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, repository = _stale_root(world, "hostile")
    hostile = repository.worktree / subdir
    write(hostile / "apm.yml", "name: tool\nversion: 1.0.0\ndescription: tool\n")
    write(hostile / ".apm" / "skills" / "tool-skill" / "SKILL.md", skill_md("tool-skill"))
    _to_subdir(world, repository, subdir=subdir)

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    _one_line(text, "Migrating tool@mk")
    entries = load_yaml(project / "apm.yml")["dependencies"]["apm"]
    assert entries == [{"git": f"https://{_PACKED_REPO}", "path": subdir}], entries
    rows = [row for row in world.lock(project)["dependencies"] if row["repo_url"] == _IN_MARKET]
    assert [row.get("virtual_path") for row in rows] == [subdir], rows


def test_a_url_source_naming_another_repository_keeps_the_root_with_one_remedy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """RT F3: a catalog that moves the plugin to another repository's url source is not
    a migration; the root is kept, named once with the switch, apm.yml unchanged."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, repository = _stale_root(world, "url-moved")
    other = world.isolated.package_root / "other"
    write(other / "apm.yml", "name: other\nversion: 1.0.0\ndescription: other root\n")
    world.publish("other", other)
    _sealed(world)
    entry = {"source": "url", "url": remote_url("other")}
    write(repository.worktree / _CATALOG, _catalog(entry, {}) + "\n")
    world.repos.commit(repository, message="the catalog names another repository")
    manifest_bytes = (project / "apm.yml").read_bytes()
    lock_before = world.lock(project)

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    line = _one_line(text, f"{_ROOT_KEY} stays the locked root of tool@mk")
    assert line.lstrip().startswith("[!]") and _SWITCH in line, text
    assert text.count("Migrating") == 0, text
    assert (project / "apm.yml").read_bytes() == manifest_bytes
    assert lock_dep(world.lock(project), _IN_MARKET).get("virtual_path") is None
    _assert_only_root_provenance_moved(lock_before, world.lock(project))


@pytest.mark.parametrize(
    "subdir",
    [
        "../escape",
        "%2e%2e/x",
        "./packages/tool",
        "packages/tool\x07",
        "packages/tool\nx: y",
    ],
    ids=["traversal", "pct-traversal", "dot-segment", "bel", "newline"],
)
def test_a_refused_catalog_subdir_is_one_x_line_and_writes_nothing(
    tmp_path: Path, apm_binary_path: Path, subdir: str
) -> None:
    """RT F4: a subdirectory the catalog validator refuses fails the update with ONE
    ``[x]`` line naming the entry, the refused value and the remedy; no bare
    ``Error:``; apm.yml and the lock are byte-identical."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, repository = _stale_root(world, "refused")
    _to_subdir(world, repository, subdir=subdir)
    before = (project / "apm.yml").read_bytes(), (project / "apm.lock.yaml").read_bytes()

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 1, text
    line = _one_line(text, f"provenance of {_ROOT_KEY} (tool@mk)")
    assert line.lstrip().startswith("[x]") and _RESTORED_REMEDY in line, text
    assert repr(subdir) in line, text  # the refused value, as the validator quotes it
    assert not any(row.startswith("Error:") for row in text.splitlines()), text
    after = (project / "apm.yml").read_bytes(), (project / "apm.lock.yaml").read_bytes()
    assert after == before, text


@pytest.mark.parametrize(
    "subdir",
    [
        pytest.param(
            "packages/*alias",
            id="glob-named-dir",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="no '*' in Windows paths"),
        ),
    ],
)
def test_a_subdir_that_fails_to_install_is_named_once_and_writes_nothing(
    tmp_path: Path, apm_binary_path: Path, subdir: str
) -> None:
    """RT R173d-bis (QL LC2): a directory named ``packages/*alias`` cannot be installed
    (v0.39.2 and head: the cached copy fails verification), so the update ends with
    exit 1 and ONE ``[x]`` naming tool@mk, the value and the remedy, never only the
    generic failure; apm.yml and the lock are byte-identical.
    A leading ``/`` is repository-relative (v0.39.2), pinned by the ``/etc`` cell."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, repository = _stale_root(world, "uninstallable")
    present = repository.worktree / subdir
    write(present / "apm.yml", "name: tool\nversion: 1.0.0\ndescription: tool\n")
    write(present / ".apm" / "skills" / "tool-skill" / "SKILL.md", skill_md("tool-skill"))
    _to_subdir(world, repository, subdir=subdir)
    before = (project / "apm.yml").read_bytes(), (project / "apm.lock.yaml").read_bytes()

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 1, text
    line = _one_line(text, "for tool@mk: the update failed")
    assert line.lstrip().startswith("[x]") and _RESTORED_REMEDY in line, text
    assert json.dumps(subdir) in line, text
    after = (project / "apm.yml").read_bytes(), (project / "apm.lock.yaml").read_bytes()
    assert after == before, text


def _assert_migrated_to(world: MarketplacePackWorld, project: Path, subdir: str) -> None:
    entries = load_yaml(project / "apm.yml")["dependencies"]["apm"]
    assert entries == [{"git": f"https://{_PACKED_REPO}", "path": subdir}], entries
    rows = [row for row in world.lock(project)["dependencies"] if row["repo_url"] == _IN_MARKET]
    assert [row.get("virtual_path") for row in rows] == [subdir], rows


def test_an_invalid_catalog_entry_fails_a_named_update_of_another_package_by_name(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL ruling (#4228 stays fail-closed): provenance re-verification covers every
    locked marketplace row, so tool's invalid catalog entry fails ``apm update sidecar``
    with ONE ``[x]`` naming tool@mk, the value and the remedy; nothing is written."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, repository = _stale_root(world, "fail-closed")
    other = world.isolated.package_root / "sidecar"
    write(other / "apm.yml", "name: sidecar\nversion: 1.0.0\ndescription: s\n")
    write(other / ".apm" / "skills" / "side-skill" / "SKILL.md", skill_md("side-skill"))
    world.publish("sidecar", other)
    _sealed(world)
    world.apm(project, "install", remote_url("sidecar"))
    _to_subdir(world, repository, subdir="../escape")
    before = (project / "apm.yml").read_bytes(), (project / "apm.lock.yaml").read_bytes()

    result = world.apm(project, "update", "sidecar", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 1, text
    line = _one_line(text, f"provenance of {_ROOT_KEY} (tool@mk)")
    assert line.lstrip().startswith("[x]") and "'../escape'" in line, text
    assert _RESTORED_REMEDY in line, text
    after = (project / "apm.yml").read_bytes(), (project / "apm.lock.yaml").read_bytes()
    assert after == before, text


def test_a_leading_slash_subdir_migrates_to_the_repository_relative_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """AUD (R173d retracted): v0.39.2 strips a leading ``/`` (``path.strip("/")`` at
    7c7f7993), so the catalog's ``/etc`` is the repository's ``etc`` directory. The
    update migrates to exactly ``path: etc``, never ``/etc``, and names it once."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, repository = _stale_root(world, "leading-slash")
    etc = repository.worktree / "etc"
    write(etc / "apm.yml", "name: etc\nversion: 1.0.0\ndescription: etc\n")
    write(etc / ".apm" / "skills" / "etc-skill" / "SKILL.md", skill_md("etc-skill"))
    _to_subdir(world, repository, subdir="/etc")

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    line = _one_line(text, "Migrating tool@mk")
    assert line.endswith(f"{_ROOT_KEY} -> {_ROOT_KEY}/etc"), text
    _assert_migrated_to(world, project, "etc")  # path: "etc", never "/etc"


# #5880: the catalog moves an in-repository plugin from one subdirectory to another.
_MOVED = "packages/tool2"
_SUB_KEY = f"{_ROOT_KEY}/{_SUBDIR}"


def _locked_subdir(world: MarketplacePackWorld, name: str) -> tuple[Path, object]:
    """A consumer locked at ``packages/tool`` and a catalog that now names
    ``packages/tool2`` in the same repository; ``packages/tool`` stays in place."""
    repository = _market(world, {"source": "github", "repo": _PACKED_REPO, "subdir": _SUBDIR})
    project = _consumer(world, name)
    world.apm(project, "install", "tool@mk")
    assert lock_dep(world.lock(project), _IN_MARKET, _SUBDIR)
    moved = repository.worktree / _MOVED
    write(moved / "apm.yml", "name: tool\nversion: 1.0.0\ndescription: tool two\n")
    write(moved / ".apm" / "skills" / "tool2-skill" / "SKILL.md", skill_md("tool2-skill"))
    _to_subdir(world, repository, subdir=_MOVED)
    return project, repository


def test_update_migrates_a_subdir_the_catalog_moved(tmp_path: Path, apm_binary_path: Path) -> None:
    """#5880: update never deploys the old subdirectory at the new commit; it migrates the
    row and the apm.yml ``path:`` to the subdirectory the catalog names, a fixed point."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project, _ = _locked_subdir(world, "subdir-moved")
    manifest = (project / "apm.yml").read_text(encoding="utf-8")
    assert manifest.count(_SUBDIR) == 1, manifest

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    assert text.count(f"{_SUB_KEY} -> {_ROOT_KEY}/{_MOVED}") == 1, text
    rows = [row for row in world.lock(project)["dependencies"] if row["repo_url"] == _IN_MARKET]
    assert [row.get("virtual_path") for row in rows] == [_MOVED], rows
    skills = _skills(project)
    assert any(rel.endswith("/tool2-skill/SKILL.md") for rel in skills), skills
    assert not any(rel.endswith("/tool-skill/SKILL.md") for rel in skills), skills
    # The rewriter changes only the path value; every other byte of apm.yml stays.
    assert (project / "apm.yml").read_text(encoding="utf-8") == manifest.replace(
        _SUBDIR, _MOVED
    ).replace(f"path: {_MOVED}", f'path: "{_MOVED}"')
    settled = _state(project)

    again = world.apm(project, "update", "--yes", expect=None)

    assert again.returncode == 0, output(again)
    assert "Migrating" not in output(again), output(again)
    assert _state(project) == settled


def test_a_subdir_moved_to_another_repository_is_kept_with_one_remedy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5880: a locked subdirectory the catalog moves to another repository is kept and
    named once with the switch; apm.yml stays byte-identical."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    repository = _market(world, {"source": "github", "repo": _PACKED_REPO, "subdir": _SUBDIR})
    project = _consumer(world, "subdir-other-repo")
    world.apm(project, "install", "tool@mk")
    other = world.isolated.package_root / "other"
    write(other / _SUBDIR / "apm.yml", "name: tool\nversion: 1.0.0\ndescription: tool\n")
    write(other / _SUBDIR / ".apm" / "skills" / "tool-skill" / "SKILL.md", skill_md("tool-skill"))
    write(other / "apm.yml", "name: other\nversion: 1.0.0\ndescription: other root\n")
    world.publish("other", other)
    _sealed(world)
    _to_subdir(world, repository, repo=f"{HOST}/acme/other", subdir=_SUBDIR)
    manifest_bytes = (project / "apm.yml").read_bytes()

    result = world.apm(project, "update", "--yes", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    line = _one_line(text, f"{_SUB_KEY} stays the locked root of tool@mk")
    assert line.lstrip().startswith("[!]") and _SWITCH in line, text
    assert "Migrating" not in text, text
    assert (project / "apm.yml").read_bytes() == manifest_bytes
    assert lock_dep(world.lock(project), _IN_MARKET, _SUBDIR)


def test_a_plain_install_never_judges_a_moved_subdir(tmp_path: Path, apm_binary_path: Path) -> None:
    """#5880 (QL V1): only apm update judges subdirectory rows. With a locked marketplace
    root in the project (so the catalog is read), a plain install names nothing for a
    subdirectory the catalog moved and changes no byte."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    other = world.isolated.package_root / "other"
    write(other / "apm.yml", "name: other\nversion: 1.0.0\ndescription: other root\n")
    write(other / ".apm" / "skills" / "other-skill" / "SKILL.md", skill_md("other-skill"))
    world.publish("other", other)
    root_entry = {"source": "github", "repo": f"{HOST}/acme/other"}
    repository = _market(
        world,
        {"source": "github", "repo": _PACKED_REPO, "subdir": _SUBDIR},
        rooted=root_entry,
    )
    project = _consumer(world, "plain-install")
    world.apm(project, "install", "tool@mk")
    world.apm(project, "install", "rooted@mk")
    assert lock_dep(world.lock(project), "acme/other").get("virtual_path") is None
    moved = repository.worktree / _MOVED
    write(moved / "apm.yml", "name: tool\nversion: 1.0.0\ndescription: tool two\n")
    write(moved / ".apm" / "skills" / "tool2-skill" / "SKILL.md", skill_md("tool2-skill"))
    entry = {"source": "github", "repo": _PACKED_REPO, "subdir": _MOVED}
    write(repository.worktree / _CATALOG, _catalog(entry, {"rooted": root_entry}) + "\n")
    world.repos.commit(repository, message="the catalog moves tool")
    before = _state(project)

    result = world.apm(project, "install", expect=None)

    text = output(result)
    assert result.returncode == 0, text
    assert "stale subdirectory" not in text and "Migrating" not in text, text
    assert _state(project) == before
