"""#5669: the v0.39.2 root-to-subdir planner and its formatting-preserving writer."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.marketplace.subdir_migration import (
    SubdirMigration,
    SubdirMigrationError,
    plan_subdir_migrations,
    rewrite_manifest_text,
    stage,
)
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-marketplace-source-admission")]

_KEY = "git.example.invalid/acme/market"
_MIGRATION = SubdirMigration(
    old_key=_KEY, subdir="packages/tool", plugin="tool", marketplace="mk", locked_commit="a" * 40
)


def _row(**fields) -> SimpleNamespace:
    row = {
        "repo_url": "acme/market",
        "host": "git.example.invalid",
        "virtual_path": None,
        "discovered_via": "mk",
        "marketplace_plugin_name": "tool",
        "resolved_commit": "a" * 40,
        "is_local_source": False,
        **fields,
    }
    namespace = SimpleNamespace(**row)
    namespace.get_unique_key = lambda: f"{namespace.host}/{namespace.repo_url}"
    return namespace


def _ref(spec: str) -> DependencyReference:
    """``repo:path`` on the world host as the catalog resolves it (git + path)."""
    repo, _, path = spec.partition(":")
    entry = {"git": f"https://git.example.invalid/{repo}"}
    if path:
        entry["path"] = path
    return DependencyReference.parse_from_dict(entry)


def _plan(row, catalog: str | None, warnings: list[str] | None = None):
    declared = [DependencyReference.parse(f"https://{_KEY}")]
    lock = SimpleNamespace(dependencies={"row": row})
    return plan_subdir_migrations(
        lock,
        declared,
        warn=None if warnings is None else warnings.append,
        catalog_reference=lambda plugin, mk, lock: _ref(catalog) if catalog else None,
    )


def test_a_provenance_root_row_whose_catalog_names_a_subdir_of_the_same_repo_migrates():
    (migration,) = _plan(_row(), "acme/market:packages/tool")
    assert (migration.old_key, migration.new_key) == (_KEY, f"{_KEY}/packages/tool")
    assert migration.summary() == (
        f"Migrating tool@mk to the catalog's subdirectory: {_KEY} -> {_KEY}/packages/tool"
    )


@pytest.mark.parametrize(
    ("row", "catalog"),
    [
        (_row(discovered_via=None, marketplace_plugin_name=None), "acme/market:packages/tool"),
        (_row(virtual_path="packages/tool"), "acme/market:packages/other"),
        (_row(), "acme/market:"),
        (_row(), None),
    ],
    ids=["user-written-entry", "already-a-subdir", "catalog-still-root", "catalog-unreadable"],
)
def test_no_migration_outside_the_v0392_shape(row, catalog):
    assert _plan(row, catalog) == ()


def test_another_repository_is_kept_and_named_once_with_the_switch():
    warnings: list[str] = []
    assert _plan(_row(), "acme/other:packages/tool", warnings) == ()
    assert len(warnings) == 1
    assert "Run 'apm uninstall tool@mk', then run 'apm install --refresh tool@mk'" in warnings[0]


def test_a_failed_catalog_read_is_named_once_and_keeps_the_root():
    """I7: a catalog lookup failure is never swallowed silently."""
    warnings: list[str] = []

    def _boom(plugin, marketplace, lockfile):
        raise RuntimeError("catalog offline")

    lock = SimpleNamespace(dependencies={"row": _row()})
    declared = [DependencyReference.parse(f"https://{_KEY}")]
    assert (
        plan_subdir_migrations(lock, declared, warn=warnings.append, catalog_reference=_boom) == ()
    )
    assert len(warnings) == 1 and "catalog offline" in warnings[0] and _KEY in warnings[0]


def test_stage_retargets_only_the_migrated_declaration():
    migrated = DependencyReference.parse(f"https://{_KEY}")
    other = DependencyReference.parse("https://git.example.invalid/acme/other")
    stage([migrated, other], [_MIGRATION])
    assert (migrated.get_unique_key(), other.get_unique_key()) == (
        f"{_KEY}/packages/tool",
        "git.example.invalid/acme/other",
    )


def test_a_git_entry_gains_a_path_line_and_every_other_byte_is_kept():
    text = (
        "name: proj  # mine\n"
        "dependencies:\n"
        "  apm:\n"
        "    - git: https://git.example.invalid/acme/market\n"
        "    - git: https://git.example.invalid/acme/other   # keep\n"
    )
    assert rewrite_manifest_text(text, [_MIGRATION]) == text.replace(
        "acme/market\n", 'acme/market\n      path: "packages/tool"\n'
    )


def test_a_scalar_entry_becomes_git_path_ref_and_keeps_its_comment():
    text = "dependencies:\n  apm:\n    - git.example.invalid/acme/market#v1  # pinned\n"
    assert rewrite_manifest_text(text, [_MIGRATION]) == (
        "dependencies:\n  apm:\n"
        '    - git: "https://git.example.invalid/acme/market"  # pinned\n'
        '      path: "packages/tool"\n'
        '      ref: "v1"\n'
    )


@pytest.mark.parametrize("subdir", ["tools/tool #x", "tools/a: b", "tools/!tag", "tools/&x"])
def test_a_hostile_subdir_is_quoted_and_reparses_exactly(subdir):
    """R3: YAML-significant characters stay data; the re-parsed delta is exactly old -> new."""
    from apm_cli.utils.yaml_io import load_yaml_str

    migration = SubdirMigration(
        old_key=_KEY, subdir=subdir, plugin="tool", marketplace="mk", locked_commit=None
    )
    text = "dependencies:\n  apm:\n    - git: https://git.example.invalid/acme/market\n"
    rewritten = rewrite_manifest_text(text, [migration])
    entry = load_yaml_str(rewritten)["dependencies"]["apm"][0]
    assert entry == {"git": "https://git.example.invalid/acme/market", "path": subdir}


def test_a_failed_update_restores_the_migrated_manifest(tmp_path, monkeypatch):
    """G6: a failure after the consent write puts apm.yml back byte-for-byte."""
    from apm_cli.commands.update import _manifest_restored_on_failure, _write_subdir_migrations

    monkeypatch.chdir(tmp_path)
    original = (
        "name: p\ndependencies:\n  apm:\n    - git: https://git.example.invalid/acme/market\n"
    )
    (tmp_path / "apm.yml").write_text(original, encoding="utf-8")
    backup: list = []
    with pytest.raises(SystemExit), _manifest_restored_on_failure(backup):
        _write_subdir_migrations([_MIGRATION], backup)
        assert "packages/tool" in (tmp_path / "apm.yml").read_text(encoding="utf-8")
        raise SystemExit(1)  # the install pass fails after consent
    assert (tmp_path / "apm.yml").read_text(encoding="utf-8") == original


def test_a_refused_rewrite_writes_nothing(tmp_path, monkeypatch):
    """G6: a rewrite that cannot match exactly once exits 1 before any write."""
    from apm_cli.commands.update import _write_subdir_migrations

    monkeypatch.chdir(tmp_path)
    original = "name: p\ndependencies:\n  apm:\n    - git: https://git.example.invalid/acme/other\n"
    (tmp_path / "apm.yml").write_text(original, encoding="utf-8")
    backup: list = []
    with pytest.raises(SystemExit) as exited:
        _write_subdir_migrations([_MIGRATION], backup)
    assert exited.value.code == 1
    assert (tmp_path / "apm.yml").read_text(encoding="utf-8") == original
    assert backup == []


@pytest.mark.parametrize(
    "text",
    [
        "dependencies:\n  apm:\n    - git: https://git.example.invalid/acme/other\n",
        "dependencies:\n  apm:\n"
        "    - git: https://git.example.invalid/acme/market\n"
        "  dev:\n    - git: https://git.example.invalid/acme/market\n",
    ],
    ids=["no-entry", "two-entries"],
)
def test_the_writer_refuses_unless_the_entry_matches_exactly_once(text):
    with pytest.raises(SubdirMigrationError, match=r"exactly one apm\.yml entry"):
        rewrite_manifest_text(text, [_MIGRATION])
