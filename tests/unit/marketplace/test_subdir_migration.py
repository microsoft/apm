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
        "port": None,
        **fields,
    }
    namespace = SimpleNamespace(**row)
    namespace.get_unique_key = lambda: f"{namespace.host}/{namespace.repo_url}"
    namespace.canonical_repo_url = namespace.repo_url  # a lock row is already canonical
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


def test_a_github_catalog_entry_in_another_case_migrates_its_canonical_root():
    """#5676 review (red at ea78711e: Acme/Market was another repository): the lock row
    is canonical (acme/market) and GitHub casing is presentation-only, so the catalog's
    Acme/Market subdirectory migrates the root; host and port still compare exactly."""
    from apm_cli.deps.lockfile import LockedDependency

    row = LockedDependency(
        repo_url="acme/market",
        host="github.com",
        resolved_commit="a" * 40,
        discovered_via="mk",
        marketplace_plugin_name="tool",
    )
    catalog = DependencyReference.parse_from_dict(
        {"git": "https://github.com/Acme/Market", "path": "packages/tool"}
    )
    lock = SimpleNamespace(dependencies={row.get_unique_key(): row})
    declared = [DependencyReference.parse("acme/market")]
    assert declared[0].get_unique_key() == row.get_unique_key()
    warnings: list[str] = []

    planned = plan_subdir_migrations(
        lock, declared, warn=warnings.append, catalog_reference=lambda *_: catalog
    )

    assert [m.subdir for m in planned] == ["packages/tool"], warnings
    assert warnings == []


@pytest.mark.parametrize(
    ("row", "catalog"),
    [
        (_row(discovered_via=None, marketplace_plugin_name=None), "acme/market:packages/tool"),
        (_row(), "acme/market:"),
        (_row(), None),
    ],
    ids=["user-written-entry", "catalog-still-root", "catalog-unreadable"],
)
def test_no_migration_outside_the_v0392_shape(row, catalog):
    assert _plan(row, catalog) == ()


def _subdir_row(**fields) -> SimpleNamespace:
    row = _row(virtual_path="packages/tool", **fields)
    row.get_unique_key = lambda: f"{row.host}/{row.repo_url}/{row.virtual_path}"
    return row


def _plan_subdir(row, catalog: str | None, warnings: list[str] | None = None, **kwargs):
    declared = [_ref("acme/market:packages/tool")]
    lock = SimpleNamespace(dependencies={"row": row})
    return plan_subdir_migrations(
        lock,
        declared,
        warn=None if warnings is None else warnings.append,
        catalog_reference=lambda plugin, mk, lock: _ref(catalog) if catalog else None,
        **kwargs,
    )


def test_a_subdir_the_catalog_moved_in_the_same_repo_migrates():
    """#5880: the locked subdirectory moves to the one the catalog now names."""
    (migration,) = _plan_subdir(_subdir_row(), "acme/market:packages/tool2")
    assert (migration.old_key, migration.new_key) == (
        f"{_KEY}/packages/tool",
        f"{_KEY}/packages/tool2",
    )
    assert migration.from_subdir == "packages/tool"
    assert migration.notice().startswith(f"{_KEY}/packages/tool is a stale subdirectory for")


@pytest.mark.parametrize(
    ("catalog", "kept"),
    [("acme/market:packages/tool", False), ("acme/market:", True), ("acme/other:x", True)],
    ids=["unchanged", "back-to-root", "another-repository"],
)
def test_a_subdir_the_catalog_did_not_move_within_the_repo_is_not_migrated(catalog, kept):
    warnings: list[str] = []
    assert _plan_subdir(_subdir_row(), catalog, warnings) == ()
    assert len(warnings) == int(kept), warnings
    if kept:
        assert warnings[0].startswith(f"{_KEY}/packages/tool stays the locked root of tool@mk")


def test_a_virtual_file_is_never_planned_as_a_subdir_move():
    """#5880 (QL V2): a locked single-file row stays as locked under apm update."""
    row = _row(virtual_path="prompts/x.prompt.md")
    row.get_unique_key = lambda: f"{row.host}/{row.repo_url}/{row.virtual_path}"
    declared = [_ref("acme/market:prompts/x.prompt.md")]
    assert declared[0].is_virtual_file()
    warnings: list[str] = []
    planned = plan_subdir_migrations(
        SimpleNamespace(dependencies={"row": row}),
        declared,
        warn=warnings.append,
        catalog_reference=lambda *_: _ref("acme/market:prompts/y.prompt.md"),
    )
    assert (planned, warnings) == ((), [])


def test_a_plain_install_plan_judges_locked_roots_only():
    """#5880: subdirectory rows are judged under apm update only (no catalog read here)."""

    def unread(*_):
        raise AssertionError("catalog read")

    lock = SimpleNamespace(dependencies={"row": _subdir_row()})
    declared = [_ref("acme/market:packages/tool")]
    assert plan_subdir_migrations(lock, declared, catalog_reference=unread, subdirs=False) == ()


def test_a_moved_subdir_rewrites_only_its_path_value():
    """#5880: the same writer retargets the entry's path; comments and bytes stay."""
    text = (
        "dependencies:\n"
        "  apm:\n"
        "    - git: https://git.example.invalid/acme/market  # the market\n"
        "      path: packages/tool  # pinned plugin\n"
        "    - git: https://git.example.invalid/acme/market\n"
        "      path: packages/other\n"
    )
    migration = SubdirMigration(
        old_key=f"{_KEY}/packages/tool",
        subdir="packages/tool2",
        plugin="tool",
        marketplace="mk",
        locked_commit="a" * 40,
        from_subdir="packages/tool",
    )
    assert rewrite_manifest_text(text, [migration]) == text.replace(
        "path: packages/tool  #", 'path: "packages/tool2"  #'
    )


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


def _same_repo_subdir_resolution(**fields) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            "canonical": "acme/market/packages/tool",
            "dependency_reference": _ref("acme/market:packages/tool"),
            "cross_repo_misconfig_risk": None,
            **fields,
        }
    )


def _plan_through_the_catalog(row, *, origin_rows: tuple = (), selected=None):
    """Plan with the real catalog read (origin check, resolve, admission)."""
    warnings: list[str] = []
    lock = SimpleNamespace(
        dependencies={"row": row}, marketplace_rows=lambda mk, plugin: list(origin_rows)
    )
    declared = [DependencyReference.parse(f"https://{_KEY}")]
    planned = plan_subdir_migrations(lock, declared, warn=warnings.append, selected=selected)
    return planned, warnings


def _unadmitted(monkeypatch) -> None:
    risk = SimpleNamespace(
        locator_field="repo",
        bare_repo_field="acme/market",
        marketplace_host="corp.ghe.com",
        suggested_qualified_repo="corp.ghe.com/acme/market",
    )
    monkeypatch.setattr(
        "apm_cli.marketplace.resolver.resolve_marketplace_plugin",
        lambda *a, **k: _same_repo_subdir_resolution(cross_repo_misconfig_risk=risk),
    )


def test_a_catalog_entry_refused_by_the_admission_gate_never_migrates(monkeypatch):
    """#1326: an unadmitted catalog answer never drives a manifest rewrite; on a row
    this command does not update it is kept and named once (C2)."""
    _unadmitted(monkeypatch)

    planned, warnings = _plan_through_the_catalog(_row(), selected=lambda key: False)

    assert planned == ()
    assert len(warnings) == 1, warnings
    assert "dependency-confusion" in warnings[0] and _KEY in warnings[0]


def test_an_unadmitted_catalog_entry_on_an_updated_row_refuses_the_update(monkeypatch):
    """C2: on a row this command updates, a refused catalog answer is an [x], exit 1."""
    _unadmitted(monkeypatch)

    with pytest.raises(SubdirMigrationError, match="dependency-confusion") as refused:
        _plan_through_the_catalog(_row())
    assert "Run 'apm uninstall tool@mk' to drop it until its catalog entry is fixed." in str(
        refused.value
    )


def test_a_catalog_whose_origin_moved_is_never_read_for_a_migration(monkeypatch):
    """#3959: the alias must still name the catalog the lock recorded."""
    reads: list[str] = []

    def _moved(locked, **_):
        raise RuntimeError("mk now names another catalog")

    monkeypatch.setattr(
        "apm_cli.marketplace.project_marketplaces.project_wins_locked_origin", lambda *a: False
    )
    monkeypatch.setattr("apm_cli.marketplace.catalog_origin.require_locked_row_origin", _moved)
    monkeypatch.setattr(
        "apm_cli.marketplace.resolver.resolve_marketplace_plugin",
        lambda plugin, *a, **k: reads.append(plugin) or _same_repo_subdir_resolution(),
    )

    moved = _row(source_url="https://old.invalid/c")
    planned, warnings = _plan_through_the_catalog(moved, origin_rows=(moved,))

    assert planned == ()
    assert reads == []
    assert len(warnings) == 1 and "another catalog" in warnings[0], warnings


def _plan_invalid_subdir(selected):
    current = SimpleNamespace(
        repo_url="acme/market",
        host="git.example.invalid",
        virtual_path="../escape",
        reference=None,
        get_unique_key=lambda: f"{_KEY}/../escape",
    )
    warnings: list[str] = []
    planned = plan_subdir_migrations(
        SimpleNamespace(dependencies={"row": _row()}),
        [DependencyReference.parse(f"https://{_KEY}")],
        warn=warnings.append,
        catalog_reference=lambda plugin, mk, lock: current,
        selected=selected,
    )
    return planned, warnings


_REFUSED_REMEDY = "Run 'apm uninstall tool@mk' to drop it until its catalog entry is fixed."


def test_an_invalid_catalog_subdir_is_refused_before_any_write():
    """RT F4: a catalog subdir the dependency grammar refuses, on a row this command
    updates, is an [x] naming the entry with a remedy (update exits 1, writes nothing)."""
    with pytest.raises(SubdirMigrationError) as refused:
        _plan_invalid_subdir(selected=None)
    message = str(refused.value)
    assert '"../escape"' in message and _KEY in message and "was not migrated" in message
    assert message.endswith(_REFUSED_REMEDY)


def test_an_invalid_catalog_subdir_on_another_row_keeps_its_root_with_one_line():
    """C2: `apm update other` never fails on tool's bad catalog entry; tool is named once."""
    planned, warnings = _plan_invalid_subdir(selected=lambda key: False)
    assert planned == ()
    assert len(warnings) == 1 and warnings[0].endswith(_REFUSED_REMEDY), warnings


_ROOT_MANIFEST = (
    "name: p\ndependencies:\n  apm:\n    - git: https://git.example.invalid/acme/market\n"
)


def test_a_failure_after_the_lock_commit_keeps_the_migrated_manifest(tmp_path, monkeypatch):
    """C1: once the lock holds the migrated key, a later failure (MCP/LSP reconcile,
    cleanup, scripts) must not put apm.yml back to the root over it (I1)."""
    from apm_cli.commands.update import _manifest_restored_on_failure, _write_subdir_migrations

    monkeypatch.chdir(tmp_path)
    (tmp_path / "apm.yml").write_text(_ROOT_MANIFEST, encoding="utf-8")
    (tmp_path / "apm.lock.yaml").write_text("before\n", encoding="utf-8")
    committed: dict = {}
    monkeypatch.setattr(
        "apm_cli.deps.lockfile.LockFile.read",
        classmethod(lambda cls, path: SimpleNamespace(dependencies=committed)),
    )
    backup: list = []
    with pytest.raises(SystemExit), _manifest_restored_on_failure(backup):
        _write_subdir_migrations([_MIGRATION], backup)
        migrated = (tmp_path / "apm.yml").read_text(encoding="utf-8")
        committed[_MIGRATION.new_key] = object()  # the lockfile phase wrote the new key
        (tmp_path / "apm.lock.yaml").write_text("after\n", encoding="utf-8")
        raise SystemExit(1)  # a post-lock step fails
    assert (tmp_path / "apm.yml").read_text(encoding="utf-8") == migrated
    assert "packages/tool" in migrated


def test_a_new_key_already_locked_beside_the_root_does_not_disarm_the_restore(
    tmp_path, monkeypatch
):
    """#5676 review: a migrated key locked BEFORE this update proves no commit; a failure
    before the lock write restores apm.yml byte for byte."""
    from apm_cli.commands.update import _manifest_restored_on_failure, _write_subdir_migrations

    monkeypatch.chdir(tmp_path)
    (tmp_path / "apm.yml").write_text(_ROOT_MANIFEST, encoding="utf-8")
    (tmp_path / "apm.lock.yaml").write_text("unchanged\n", encoding="utf-8")
    monkeypatch.setattr(
        "apm_cli.deps.lockfile.LockFile.read",
        classmethod(lambda cls, path: SimpleNamespace(dependencies={_MIGRATION.new_key: 1})),
    )
    backup: list = []
    with pytest.raises(SystemExit), _manifest_restored_on_failure(backup):
        _write_subdir_migrations([_MIGRATION], backup)
        raise SystemExit(1)  # resolve fails; the lock is never written
    assert (tmp_path / "apm.yml").read_text(encoding="utf-8") == _ROOT_MANIFEST


def test_a_crlf_manifest_keeps_its_bytes_through_the_migration_and_its_restore(
    tmp_path, monkeypatch
):
    """#5676 review: no newline translation; the migrated line uses CRLF too, and a
    failed update restores the original CRLF bytes exactly."""
    from apm_cli.commands.update import _manifest_restored_on_failure, _write_subdir_migrations

    monkeypatch.chdir(tmp_path)
    original = _ROOT_MANIFEST.replace("\n", "\r\n").encode("utf-8")
    (tmp_path / "apm.yml").write_bytes(original)
    backup: list = []
    with pytest.raises(SystemExit), _manifest_restored_on_failure(backup):
        _write_subdir_migrations([_MIGRATION], backup)
        migrated = (tmp_path / "apm.yml").read_bytes()
        raise SystemExit(1)
    assert migrated == original + b'      path: "packages/tool"\r\n'
    assert (tmp_path / "apm.yml").read_bytes() == original


def test_a_linked_manifest_stays_a_link_through_the_migration_and_its_restore(
    tmp_path, monkeypatch
):
    """C3: apm.yml is user-authored; a link stays a link and its target gets the bytes
    (#5602, R105 as amended), on the migration write and on the G6 restore."""
    from apm_cli.commands.update import _manifest_restored_on_failure, _write_subdir_migrations

    real = tmp_path / "shared" / "apm.yml"
    real.parent.mkdir()
    real.write_text(_ROOT_MANIFEST, encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    try:
        (project / "apm.yml").symlink_to(real)
    except OSError:
        pytest.skip("symlinks unavailable on this host")
    monkeypatch.chdir(project)
    backup: list = []
    with pytest.raises(SystemExit), _manifest_restored_on_failure(backup):
        _write_subdir_migrations([_MIGRATION], backup)
        assert (project / "apm.yml").is_symlink()
        assert 'path: "packages/tool"' in real.read_text(encoding="utf-8")
        raise SystemExit(1)  # the install pass fails before the lock write
    assert (project / "apm.yml").is_symlink()
    assert real.read_text(encoding="utf-8") == _ROOT_MANIFEST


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


def test_a_final_git_line_without_a_newline_gets_its_own_path_line():
    text = "dependencies:\n  apm:\n    - git: https://git.example.invalid/acme/market"
    assert rewrite_manifest_text(text, [_MIGRATION]) == text + '\n      path: "packages/tool"'


@pytest.mark.parametrize("null", ["null", "~", '""'])
def test_a_null_path_is_replaced_in_place(null):
    text = (
        "dependencies:\n  apm:\n"
        "    - git: https://git.example.invalid/acme/market\n"
        f"      path: {null}  # root\n"
    )
    assert rewrite_manifest_text(text, [_MIGRATION]) == text.replace(
        f"path: {null}", 'path: "packages/tool"'
    )


def test_a_same_url_entry_naming_another_subdir_is_not_a_second_root():
    text = (
        "dependencies:\n  apm:\n"
        "    - git: https://git.example.invalid/acme/market\n"
        "      path: packages/other\n"
        "    - ref: main\n"
        "      git: https://git.example.invalid/acme/market\n"
    )
    assert rewrite_manifest_text(text, [_MIGRATION]) == text + '      path: "packages/tool"\n'


@pytest.mark.parametrize(
    ("catalog", "declared_ref"),
    [("acme/other:", None), ("acme/market:packages/tool#v2", "v1")],
    ids=["another-repository-root", "same-repository-another-ref"],
)
def test_a_kept_root_is_named_once_with_the_switch(catalog, declared_ref):
    """G2: only a subdirectory added at the declared ref migrates; anything else is named."""
    warnings: list[str] = []
    repo, _, path = catalog.partition(":")
    path, _, ref = path.partition("#")
    entry = {"git": f"https://git.example.invalid/{repo}", **({"path": path} if path else {})}
    current = DependencyReference.parse_from_dict({**entry, **({"ref": ref} if ref else {})})
    spec = f"https://{_KEY}" + (f"#{declared_ref}" if declared_ref else "")
    lock = SimpleNamespace(dependencies={"row": _row()})
    planned = plan_subdir_migrations(
        lock,
        [DependencyReference.parse(spec)],
        warn=warnings.append,
        catalog_reference=lambda plugin, mk, lock: current,
    )
    assert planned == ()
    assert len(warnings) == 1, warnings
    assert warnings[0].startswith(f"{_KEY} stays the locked root of tool@mk")
    assert "then run 'apm install --refresh tool@mk'" in warnings[0]


def test_a_scalar_entry_becomes_git_path_ref_and_keeps_its_comment():
    text = "dependencies:\n  apm:\n    - git.example.invalid/acme/market#v1  # pinned\n"
    assert rewrite_manifest_text(text, [_MIGRATION]) == (
        "dependencies:\n  apm:\n"
        '    - git: "git.example.invalid/acme/market"  # pinned\n'
        '      path: "packages/tool"\n'
        '      ref: "v1"\n'
    )


def _migration(key: str) -> SubdirMigration:
    return SubdirMigration(
        old_key=key, subdir="packages/tool", plugin="tool", marketplace="mk", locked_commit=None
    )


@pytest.mark.parametrize(
    ("scalar", "git", "ref"),
    [
        (
            "ssh://git@git.example.invalid:2222/acme/market.git#v1",
            "ssh://git@git.example.invalid:2222/acme/market.git",
            "v1",
        ),
        (
            "ssh://alice@git.example.invalid/acme/market#main",
            "ssh://alice@git.example.invalid/acme/market",
            "main",
        ),
        (
            "git@git.example.invalid:acme/market.git#main",
            "git@git.example.invalid:acme/market.git",
            "main",
        ),
    ],
    ids=["ssh-port", "ssh-user", "scp-like"],
)
def test_a_transport_scalar_keeps_its_transport_byte_for_byte(scalar, git, ref):
    """#5676 review (AUTH bar): an ssh:// or scp-like scalar never becomes an HTTPS
    mapping. Scheme, user, host, port, path and ref are kept, so the fetch and its
    auth route are unchanged (red at 9e507644: the git line was https://...)."""
    from apm_cli.utils.yaml_io import load_yaml_str

    declared = DependencyReference.parse(scalar)
    text = f"dependencies:\n  apm:\n    - {scalar}\n"
    rewritten = rewrite_manifest_text(text, [_migration(declared.get_unique_key())])

    entry = load_yaml_str(rewritten)["dependencies"]["apm"][0]
    assert entry == {"git": git, "path": "packages/tool", "ref": ref}
    migrated = DependencyReference.parse_from_dict(entry)
    for field in ("explicit_scheme", "ssh_user", "host", "port", "repo_url", "reference"):
        assert getattr(migrated, field) == getattr(declared, field), field
    assert "https://" not in rewritten


def test_a_shorthand_scalar_keeps_the_ssh_preference():
    """#5676 review (AUTH, red at a3222672: the git line was https://..., which set
    explicit_scheme=https over --ssh / APM_GIT_PROTOCOL): a shorthand stays a
    shorthand, so the protocol preference still picks SSH first."""
    from apm_cli.deps.transport_selection import (
        NoOpInsteadOfResolver,
        ProtocolPreference,
        TransportSelector,
    )
    from apm_cli.utils.yaml_io import load_yaml_str

    scalar = "acme/market#v1"
    declared = DependencyReference.parse(scalar)
    text = f"dependencies:\n  apm:\n    - {scalar}\n"
    rewritten = rewrite_manifest_text(text, [_migration(declared.get_unique_key())])

    entry = load_yaml_str(rewritten)["dependencies"]["apm"][0]
    assert entry == {"git": "acme/market", "path": "packages/tool", "ref": "v1"}
    migrated = DependencyReference.parse_from_dict(entry)
    assert migrated.explicit_scheme is None
    selector = TransportSelector(insteadof_resolver=NoOpInsteadOfResolver())
    plan = selector.select(migrated, cli_pref=ProtocolPreference.SSH)
    assert plan.attempts[0].scheme == "ssh", plan.attempts


@pytest.mark.parametrize(
    ("scalar", "git"),
    [
        (
            "ssh://git@git.example.invalid/acme/market.git#main@my-tool",
            "ssh://git@git.example.invalid/acme/market.git",
        ),
        (
            "git@git.example.invalid:acme/market.git#main@my-tool",
            "git@git.example.invalid:acme/market.git",
        ),
    ],
    ids=["ssh", "scp-like"],
)
def test_a_scalar_alias_survives_the_migration(scalar, git):
    """#5676 review (red at ea78711e: the alias was dropped with the fragment): the
    mapping names the same apm_modules placement as the scalar did."""
    from apm_cli.utils.yaml_io import load_yaml_str

    declared = DependencyReference.parse(scalar)
    assert declared.alias == "my-tool"
    text = f"dependencies:\n  apm:\n    - {scalar}\n"
    rewritten = rewrite_manifest_text(text, [_migration(declared.get_unique_key())])

    entry = load_yaml_str(rewritten)["dependencies"]["apm"][0]
    assert entry["git"] == git and entry["alias"] == "my-tool", entry
    assert DependencyReference.parse_from_dict(entry).alias == "my-tool"


def test_a_root_a_replace_rule_redirects_is_kept_and_named_once():
    """#5676 review (red at 5702aef4: the migration was planned, but the staged
    declaration's key delegates to the replace rule's original): a replaced root is
    never migrated; it is named once with the switch."""
    from apm_cli.models.dependency.replacement import ReplacementBinding, parse_replace_block

    block = [{"for": {"git": f"https://{_KEY}"}, "with": {"path": "../market"}}]
    declared = DependencyReference.parse(f"https://{_KEY}")
    declared.replacement = ReplacementBinding(
        DependencyReference.parse(f"https://{_KEY}"), parse_replace_block(block)[0]
    )
    lock = SimpleNamespace(dependencies={"row": _row()})
    warnings: list[str] = []

    planned = plan_subdir_migrations(
        lock,
        [declared],
        warn=warnings.append,
        catalog_reference=lambda *_: _ref("acme/market:packages/tool"),
    )

    assert planned == ()
    assert len(warnings) == 1, warnings
    assert warnings[0].startswith(f"{_KEY} stays the locked root of tool@mk: a replace: rule")


def test_a_same_port_scalar_root_migrates():
    """#5676 review: a scalar URL with an explicit port is a scalar, not a YAML mapping,
    so the writer finds it once (red at 9e507644: zero matches, update aborted)."""
    scalar = "https://git.example.invalid:8443/acme/market"
    key = DependencyReference.parse(scalar).get_unique_key()

    rewritten = rewrite_manifest_text(f"dependencies:\n  apm:\n    - {scalar}\n", [_migration(key)])

    assert rewritten == (
        f'dependencies:\n  apm:\n    - git: "{scalar}"\n      path: "packages/tool"\n'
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


def test_a_subdir_on_another_port_is_another_server_and_keeps_the_root():
    """#5676 review: a non-default port is a different server; never migrate across it."""
    warnings: list[str] = []
    current = DependencyReference.parse_from_dict(
        {"git": "https://git.example.invalid:9443/acme/market", "path": "packages/tool"}
    )
    planned = plan_subdir_migrations(
        SimpleNamespace(dependencies={"row": _row(port=8443)}),
        [DependencyReference.parse(f"https://{_KEY}")],
        warn=warnings.append,
        catalog_reference=lambda plugin, mk, lock: current,
    )
    assert planned == ()
    assert len(warnings) == 1 and "stays the locked root of tool@mk" in warnings[0], warnings
