"""Deletion-authority matrix: no declared or user bytes are ever deleted (#6553, #6571).

Every caller that deletes deployed skill output, crossed with every kind of
deletion authority and every state the bytes under it can be in:

* callers: ``install`` (the skill-path migration, ``execute_migration``),
  ``bundle`` (``apm install <bundle>``, ``migrate_bundle_legacy_skills``),
  ``update`` (stale-file cleanup of a package, ``remove_stale_deployed_files``)
  and ``prune`` (the receipt-orphan sweep: the same owner with no package key);
* authority: a local deployment ``receipt`` (persisted, as the installing machine
  holds it), the ``locked-render`` fallback (the same bytes rendered from the lock),
  or the ``plan`` alone (a lockfile row, which never authorizes a deletion);
* state of the folder ``<legacy root>/bundle`` holding ``inner/``: the whole
  folder ``declared`` as a local source, a source ``held`` below it (``inner``
  declared), ``released`` (``inner`` declared in an earlier command, now
  undeclared), or ``user-edited`` (``inner`` changed after APM wrote it).

Each cell asserts one invariant: the bytes of ``inner/SKILL.md`` (and, when the
whole folder is declared, of the folder) survive. A cell may still delete the
bundle's own unchanged ``SKILL.md``; that is APM's output.

The released-source record has its own rows: its bytes and spelling, every
deployment root it is rebuilt from, an incomplete rebuild (a root it cannot walk,
or a dynamic user root that resolves to nothing), a checkout moved after a release
and a fresh clone of it.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.install.skill_path_migration import (
    MigrationPlan,
    execute_migration,
    migrate_bundle_legacy_skills,
)
from apm_cli.integration.cleanup import DeploymentEvidence, remove_stale_deployed_files
from apm_cli.integration.released_rebuild import rebuild_released_record_from_receipts
from apm_cli.models.apm_package import clear_apm_yml_cache
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.diagnostics import DiagnosticCollector
from tests.utils.deployment_evidence import seed_receipts

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
]

_INNER = b"---\nname: inner\ndescription: the user's source\n---\n"
_BUNDLE = b"---\nname: bundle\ndescription: APM's bundle\n---\n"
_CALLERS = ("install", "bundle", "update", "prune")
_AUTHORITIES = ("receipt", "locked-render", "plan")
_STATES = ("declared", "held", "released", "user-edited")


class _Lock:
    def __init__(self, deployed: list[str]) -> None:
        self.dependencies = {
            "acme/bundle": SimpleNamespace(deployed_files=deployed, deployed_file_hashes={})
        }
        self.local_deployed_files: list[str] = []
        self.local_deployed_file_hashes: dict[str, str] = {}

    def get_dependency(self, key: str):
        return self.dependencies.get(key)

    def rename_local_deployed_path(self, old_value: str, new_value: str) -> None:
        del old_value, new_value


def _base(caller: str) -> str:
    # Migration callers judge a legacy root; stale cleanup judges a deployed harness folder.
    return ".github/skills" if caller in ("install", "bundle") else ".claude/skills"


def _declare(root: Path, path: str | None) -> None:
    deps = f"  apm:\n    - path: ./{path}\n" if path else "  apm: []\n"
    (root / "apm.yml").write_text(f"name: c\nversion: 1.0.0\ndependencies:\n{deps}", "utf-8")
    clear_apm_yml_cache()


def _evidence(root: Path, authority: str, render_root: Path) -> DeploymentEvidence:
    if authority == "receipt":
        return DeploymentEvidence.collect(
            root, user_scope=False, lockfile=None, lockfile_root=root, diagnostics=None, kept=()
        )
    if authority == "locked-render":
        return DeploymentEvidence(
            deploy_root=root, receipts={}, render=lambda _owner: render_root, kept=()
        )
    return DeploymentEvidence.none(root)


def _resolve_dynamic_roots(monkeypatch: pytest.MonkeyPatch, home: Path, *, app: bool) -> None:
    """Point the dynamic user roots (cowork, Copilot App) under *home*; ``app=False``
    leaves the Copilot App database missing, so its root resolves to nothing."""
    database = home / ".copilot" / "data.db"
    if app:
        database.parent.mkdir(parents=True, exist_ok=True)
        database.write_bytes(b"")
    monkeypatch.setenv("APM_COPILOT_APP_DB", str(database))
    monkeypatch.setenv("APM_COPILOT_COWORK_SKILLS_DIR", str(home / "cowork" / "skills"))


def _run(caller: str, root: Path, base: str, evidence: DeploymentEvidence) -> None:
    folder = f"{base}/bundle"
    members = [f"{folder}/SKILL.md", f"{folder}/inner/SKILL.md"]
    with invocation_scope():
        if caller == "install":
            plan = MigrationPlan(folder, ".agents/skills/bundle", "", recorded=False)
            execute_migration([plan], _Lock([]), root, evidence=evidence)
        elif caller == "bundle":
            migrate_bundle_legacy_skills(
                _Lock(members),
                root,
                evidence,
                SimpleNamespace(render_summary=lambda: None),
                None,
                user_scope=False,
            )
        else:
            present = [m for m in members if (root / m).is_file()]
            remove_stale_deployed_files(
                [f"{folder}/", *present],
                root,
                dep_key="acme/bundle" if caller == "update" else "",
                targets=None,
                diagnostics=DiagnosticCollector(verbose=False),
                evidence=evidence,
                recorded_hashes={m: compute_file_hash(root / m) for m in present},
            )


_CELLS = [
    pytest.param(caller, authority, state, id=f"{caller}-{authority}-{state}")
    for caller in _CALLERS
    for authority in _AUTHORITIES
    for state in _STATES
]


@pytest.mark.parametrize(("caller", "authority", "state"), _CELLS)
def test_no_deletion_authority_ever_deletes_declared_or_user_bytes(
    tmp_path: Path, caller: str, authority: str, state: str
) -> None:
    root = tmp_path / "project"
    base = _base(caller)
    bundle = root / base / "bundle"
    (bundle / "inner").mkdir(parents=True)
    (bundle / "SKILL.md").write_bytes(_BUNDLE)
    inner = bundle / "inner" / "SKILL.md"
    inner.write_bytes(_INNER)
    (root / ".agents" / "skills" / "bundle").mkdir(parents=True)
    render_root = tmp_path / "render"
    shutil.copytree(root / base, render_root / base)
    target = "copilot" if base.startswith(".github") else "claude"
    seed_receipts(root, [bundle / "SKILL.md", inner], target=target, owner="acme/bundle")

    if state == "declared":
        _declare(root, f"{base}/bundle")
    elif state in ("held", "released"):
        _declare(root, f"{base}/bundle/inner")
    else:
        _declare(root, None)
    if state == "released":
        _run(caller, root, base, _evidence(root, authority, render_root))  # held, kept
        assert inner.read_bytes() == _INNER
        _declare(root, None)
    if state == "user-edited":
        inner.write_bytes(_INNER + b"user edit\n")
    expected = inner.read_bytes()
    whole = sorted(p.relative_to(bundle).as_posix() for p in bundle.rglob("*"))

    _run(caller, root, base, _evidence(root, authority, render_root))

    assert inner.read_bytes() == expected, f"{caller}/{authority}/{state} deleted inner"
    if state == "declared":
        assert sorted(p.relative_to(bundle).as_posix() for p in bundle.rglob("*")) == whole


_RECORD_STATES = ("ok", "corrupt-utf8", "truncated-json", "case-variant")


@pytest.mark.parametrize("record", _RECORD_STATES)
@pytest.mark.parametrize("caller", _CALLERS)
def test_no_record_state_lets_a_render_delete_a_released_source(
    tmp_path: Path, caller: str, record: str
) -> None:
    """The released-source record's own bytes and spelling: every caller that records a
    release (install, bundle, update, prune) meets an unreadable record (rebuilt first,
    never overwritten) or a case variant of the released path, and a later locked render
    still never deletes the former source (#6553)."""
    from apm_cli.core.released_sources import _record_path, load_released, rewrite_released

    root = tmp_path / "project"
    base = _base(caller)
    bundle = root / base / "bundle"
    (bundle / "inner").mkdir(parents=True)
    (bundle / "SKILL.md").write_bytes(_BUNDLE)
    inner = bundle / "inner" / "SKILL.md"
    inner.write_bytes(_INNER)
    (root / ".agents" / "skills" / "bundle").mkdir(parents=True)
    render_root = tmp_path / "render"
    shutil.copytree(root / base, render_root / base)
    target = "copilot" if base.startswith(".github") else "claude"
    seed_receipts(root, [bundle / "SKILL.md", inner], target=target, owner="acme/bundle")
    path = _record_path(root, False)
    path.parent.mkdir(parents=True, exist_ok=True)
    if record == "corrupt-utf8":
        path.write_bytes(b'{"version": 1, "released": ["\xff"]}')
    elif record == "truncated-json":
        path.write_text('{"version": 1, "released": [', encoding="utf-8")

    _declare(root, f"{base}/bundle/inner")
    _run(caller, root, base, _evidence(root, "locked-render", render_root))  # held, kept
    assert inner.read_bytes() == _INNER
    if record == "case-variant":  # the volume spells the released folder another way
        rewrite_released(root, [bundle / "INNER"], user_scope=False)
    _declare(root, None)

    _run(caller, root, base, _evidence(root, "locked-render", render_root))

    assert inner.read_bytes() == _INNER, f"{caller}/{record} deleted the former source"
    assert load_released(root, user_scope=False) is not None


_ROOT_KINDS = {
    "legacy": (".github/skills/bundle/inner", False),
    "current": (".claude/skills/bundle/inner", False),
    "user-scope": (".claude/skills/bundle/inner", True),
}


@pytest.mark.parametrize("record", ("readable", "unreadable"))
@pytest.mark.parametrize("root_kind", tuple(_ROOT_KINDS))
def test_a_released_source_in_any_deployment_root_survives_a_record_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, root_kind: str, record: str
) -> None:
    """A released, undeclared former source (no receipt, bytes equal to the locked render)
    in a legacy, current or user-scope deployment root: whether the record is readable or
    rebuilt fail-closed from an unreadable one, no locked render authorizes deleting it."""
    from apm_cli.core.released_sources import _record_path, load_released, record_released

    rel, user_scope = _ROOT_KINDS[root_kind]
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for variable in ("CLAUDE_CONFIG_DIR", "COPILOT_HOME", "CODEX_HOME"):
        monkeypatch.delenv(variable, raising=False)
    _resolve_dynamic_roots(monkeypatch, home, app=True)
    root = home if user_scope else tmp_path / "project"
    source = root / rel
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(_INNER)
    render_root = tmp_path / "render"
    (render_root / rel).mkdir(parents=True)
    (render_root / rel / "SKILL.md").write_bytes(_INNER)

    if record == "readable":
        record_released(root, [source], user_scope=user_scope)
    else:
        path = _record_path(root, user_scope)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        with invocation_scope():  # 'apm install' rebuilds it before its cleanup
            assert rebuild_released_record_from_receipts(root, user_scope=user_scope)
    assert load_released(root, user_scope=user_scope) is not None

    evidence = DeploymentEvidence(
        deploy_root=root,
        receipts={},
        render=lambda _owner: render_root,
        user_scope=user_scope,
        kept=(),
    )
    with invocation_scope():
        authorized = evidence.authorizes(rel, source)

    assert authorized is False, f"{root_kind}/{record}: a render proved the former source"
    assert (source / "SKILL.md").read_bytes() == _INNER


def test_an_incomplete_rebuild_writes_nothing_and_the_run_deletes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An install meets an unreadable record and a deployment root it cannot walk: the
    rebuild writes nothing (the record bytes stay as they were), every render verdict of
    the run is refused, and a render-provable former source is kept byte-identical."""
    import os

    from apm_cli.core.released_sources import _record_path
    from apm_cli.install.phases.cleanup import rebuild_unreadable_released_record

    root = tmp_path / "project"
    rel = ".claude/skills/bundle/inner/SKILL.md"
    source = root / rel
    source.parent.mkdir(parents=True)
    source.write_bytes(_INNER)
    (root / "apm.yml").write_text("name: c\nversion: 1.0.0\n", encoding="utf-8")
    render_root = tmp_path / "render"
    (render_root / rel).parent.mkdir(parents=True)
    (render_root / rel).write_bytes(_INNER)
    record = _record_path(root, False)
    record.parent.mkdir(parents=True, exist_ok=True)
    unreadable = b'{"version": 1, "released": ['
    record.write_bytes(unreadable)
    evidence = DeploymentEvidence(
        deploy_root=root, receipts={}, render=lambda _owner: render_root, kept=()
    )

    def walk_that_fails(top, onerror=None, **_kwargs):
        if onerror is not None:
            onerror(PermissionError(13, "Permission denied", str(top)))
        return iter(())

    monkeypatch.setattr(os, "walk", walk_that_fails)  # a deployment root it cannot walk
    with invocation_scope():
        rebuild_unreadable_released_record(
            SimpleNamespace(project_root=root, scope=None, deployment_evidence=evidence)
        )
        assert record.read_bytes() == unreadable
        result = remove_stale_deployed_files(
            [rel],
            root,
            dep_key="acme/bundle",
            targets=None,
            diagnostics=DiagnosticCollector(verbose=False),
            evidence=evidence,
            recorded_hashes={rel: compute_file_hash(source)},
        )

    assert source.read_bytes() == _INNER, result
    assert result.deleted_targets == [], result
    assert record.read_bytes() == unreadable
    output = capsys.readouterr().out
    named = [line for line in output.splitlines() if str(record) in line]
    assert len(named) == 1 and "[!]" in named[0], output


def _render_evidence(root: Path, render_root: Path, *, user_scope: bool = False):
    return DeploymentEvidence(
        deploy_root=root,
        receipts={},
        render=lambda _owner: render_root,
        user_scope=user_scope,
        kept=(),
    )


def _checkout_with_source(work_tree: Path, project: Path, render_root: Path, rel: str) -> Path:
    (work_tree / ".git").mkdir(parents=True)
    source = project / rel
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(_INNER)
    (render_root / rel).mkdir(parents=True, exist_ok=True)
    (render_root / rel / "SKILL.md").write_bytes(_INNER)
    return source


@pytest.mark.parametrize("project_in", ("work-tree", "subfolder"))
def test_a_release_survives_moving_the_checkout(tmp_path: Path, project_in: str) -> None:
    """A source is released, then the whole checkout is moved (or renamed): the record
    travels with the checkout's own Git directory, so a locked render at the new path
    still never proves the former source APM's (#6571)."""
    from apm_cli.core.released_sources import _record_path, load_released, record_released

    rel = ".claude/skills/bundle/inner"
    sub = Path("apps/web") if project_in == "subfolder" else Path()
    work_tree = tmp_path / "before" / "checkout"
    render_root = tmp_path / "render"
    source = _checkout_with_source(work_tree, work_tree / sub, render_root, rel)
    record_released(work_tree / sub, [source], user_scope=False)

    moved = tmp_path / "after" / "renamed"
    moved.parent.mkdir()
    work_tree.rename(moved)
    root = moved / sub
    with invocation_scope():
        authorized = _render_evidence(root, render_root).authorizes(rel, root / rel)

    assert authorized is False, f"{project_in}: the move dropped the release"
    assert _record_path(root, False).is_relative_to(moved / ".git")
    assert load_released(root, user_scope=False) == {(root / rel).resolve().as_posix()}
    assert (root / rel / "SKILL.md").read_bytes() == _INNER


def test_a_fresh_clone_inherits_no_release_and_deletes_nothing_it_did_not_deploy(
    tmp_path: Path,
) -> None:
    """Control: a fresh clone of a checkout that released a source has no record of its
    own (no prior tombstone), the original keeps its record, and the clone's cleanup has
    no authority over bytes it never deployed: the former source is kept (#6571)."""
    from apm_cli.core.released_sources import load_released, record_released

    rel = ".claude/skills/bundle/inner"
    render_root = tmp_path / "render"
    original = tmp_path / "original"
    released = _checkout_with_source(original, original, render_root, rel)
    record_released(original, [released], user_scope=False)
    clone = tmp_path / "clone"
    source = _checkout_with_source(clone, clone, render_root, rel)
    _declare(clone, None)
    evidence = DeploymentEvidence.collect(
        clone, user_scope=False, lockfile=None, lockfile_root=clone, diagnostics=None, kept=()
    )

    with invocation_scope():
        result = remove_stale_deployed_files(
            [f"{rel}/", f"{rel}/SKILL.md"],
            clone,
            dep_key="acme/bundle",
            targets=None,
            diagnostics=DiagnosticCollector(verbose=False),
            evidence=evidence,
            recorded_hashes={f"{rel}/SKILL.md": compute_file_hash(source / "SKILL.md")},
        )

    assert load_released(clone, user_scope=False) == frozenset()
    assert load_released(original, user_scope=False) == {released.resolve().as_posix()}
    assert result.deleted_targets == [], result
    assert (source / "SKILL.md").read_bytes() == _INNER


def test_a_dynamic_user_root_that_resolves_to_nothing_leaves_the_record_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: an unreadable user-scope record with no roots list beside it (written before
    the list, or planted) meets a dynamic user root (Copilot App) that resolves to nothing: the root may still hold released sources, so the rebuild writes nothing, the
    record bytes stay as they were and no render proves a former source (#6571)."""
    from apm_cli.core.released_sources import _record_path, load_released

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for variable in ("CLAUDE_CONFIG_DIR", "COPILOT_HOME", "CODEX_HOME"):
        monkeypatch.delenv(variable, raising=False)
    _resolve_dynamic_roots(monkeypatch, home, app=False)
    rel = ".claude/skills/bundle/inner"
    render_root = tmp_path / "render"
    _checkout_with_source(tmp_path / "unused", home, render_root, rel)
    record = _record_path(home, True)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_bytes(b"{not json")

    with invocation_scope():
        rebuilt = rebuild_released_record_from_receipts(home, user_scope=True)
        authorized = _render_evidence(home, render_root, user_scope=True).authorizes(
            rel, home / rel
        )

    assert rebuilt is False
    assert record.read_bytes() == b"{not json"
    assert load_released(home, user_scope=True) is None
    assert authorized is False
    assert (home / rel / "SKILL.md").read_bytes() == _INNER


def test_a_checkout_marker_that_is_a_link_fails_closed(tmp_path: Path) -> None:
    """A ``.git`` that is a link is never followed to find the record: it reads as
    unreadable, nothing is written and no render proves a former source (#6571)."""
    from apm_cli.core.released_sources import load_released, rewrite_released

    rel = ".claude/skills/bundle/inner"
    render_root = tmp_path / "render"
    root = tmp_path / "project"
    _checkout_with_source(tmp_path / "elsewhere", root, render_root, rel)
    (root / ".git").symlink_to(tmp_path / "elsewhere" / ".git")

    with invocation_scope():
        authorized = _render_evidence(root, render_root).authorizes(rel, root / rel)

    assert load_released(root, user_scope=False) is None
    assert rewrite_released(root, [root / rel], user_scope=False) is False
    assert not (tmp_path / "elsewhere" / ".git" / "apm").exists()
    assert authorized is False


def test_a_release_recorded_mid_command_is_seen_by_the_same_evidence(tmp_path: Path) -> None:
    """One install shares one evidence across phases: a render verdict reads the record,
    a later phase releases a source, and the next verdict on that same evidence sees the
    new release, so the source is never render-proven in the same command (#6571)."""
    from apm_cli.core.released_sources import record_released

    rel = ".claude/skills/bundle/inner"
    render_root = tmp_path / "render"
    root = tmp_path / "project"
    other = _checkout_with_source(root, root, render_root, ".claude/skills/other")
    source = root / rel
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(_INNER)
    (render_root / rel).mkdir(parents=True)
    (render_root / rel / "SKILL.md").write_bytes(_INNER)
    evidence = _render_evidence(root, render_root)

    with invocation_scope():
        before = evidence.authorizes(".claude/skills/other", other)  # reads the record
        record_released(root, [source], user_scope=False)
        after = evidence.authorizes(rel, source)

    assert before is True  # nothing released yet: the render proves the other folder
    assert after is False, "the same evidence kept its snapshot from before the release"
    assert (source / "SKILL.md").read_bytes() == _INNER


def test_a_rebuild_after_a_config_dir_switch_keeps_a_release_under_the_old_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source released under one CLAUDE_CONFIG_DIR, then the variable points elsewhere and
    the record turns unreadable: the rebuild walks the roots the record was written under
    too, so the old root's former source stays recorded and is never render-proven, and
    its bytes are untouched (#6571)."""
    from apm_cli.core.released_sources import _record_path, is_released, load_released

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for variable in ("COPILOT_HOME", "CODEX_HOME"):
        monkeypatch.delenv(variable, raising=False)
    _resolve_dynamic_roots(monkeypatch, home, app=True)
    old, new = tmp_path / "claude-old", tmp_path / "claude-new"
    source = old / "skills" / "review"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(_INNER)
    new.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(old))
    from apm_cli.core.released_sources import record_released

    record_released(home, [source], user_scope=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(new))
    record = _record_path(home, True)
    record.write_text("{not json", encoding="utf-8")

    with invocation_scope():
        rebuilt = rebuild_released_record_from_receipts(home, user_scope=True)
    released = load_released(home, user_scope=True)

    assert rebuilt is True
    assert is_released(released, source / "SKILL.md"), released
    assert (source / "SKILL.md").read_bytes() == _INNER


def test_a_dynamic_root_unavailable_later_is_walked_from_the_recorded_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source released under the cowork root while it resolved; later the cowork root
    resolves to nothing and the record turns unreadable. The roots it was written under
    name the cowork root, so 'apm install -g' rebuilds the record and the former source
    stays recorded (the None-resolver refusal covers only a record with no roots list)."""
    from apm_cli.core.released_sources import (
        _record_path,
        is_released,
        load_released,
        record_released,
    )

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for variable in ("CLAUDE_CONFIG_DIR", "COPILOT_HOME", "CODEX_HOME"):
        monkeypatch.delenv(variable, raising=False)
    _resolve_dynamic_roots(monkeypatch, home, app=False)
    source = home / "cowork" / "skills" / "review"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(_INNER)
    record_released(home, [source], user_scope=True)
    monkeypatch.setattr(
        "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
        lambda: None,
    )
    _record_path(home, True).write_text("{not json", encoding="utf-8")

    with invocation_scope():
        rebuilt = rebuild_released_record_from_receipts(home, user_scope=True)
    released = load_released(home, user_scope=True)

    assert rebuilt is True
    assert is_released(released, source / "SKILL.md"), released
    assert (source / "SKILL.md").read_bytes() == _INNER


def test_a_corrupted_roots_list_fails_closed(tmp_path: Path) -> None:
    """The roots list beside an unreadable record is corrupted too: the rebuild cannot name
    every root a release happened under, so it writes nothing, both files keep their bytes
    and no render proves a former source (#6571)."""
    from apm_cli.core.released_sources import (
        _record_path,
        _roots_path,
        load_released,
        record_released,
    )

    rel = ".claude/skills/bundle/inner"
    render_root = tmp_path / "render"
    root = tmp_path / "project"
    source = _checkout_with_source(root, root, render_root, rel)
    record_released(root, [source], user_scope=False)
    record = _record_path(root, False)
    roots = _roots_path(record)
    assert roots.is_file()
    record.write_bytes(b"{not json")
    roots.write_bytes(b'{"version": 1, "roots": [')

    with invocation_scope():
        rebuilt = rebuild_released_record_from_receipts(root, user_scope=False)
        authorized = _render_evidence(root, render_root).authorizes(rel, source)

    assert rebuilt is False
    assert record.read_bytes() == b"{not json"
    assert roots.read_bytes() == b'{"version": 1, "roots": ['
    assert load_released(root, user_scope=False) is None
    assert authorized is False
    assert (source / "SKILL.md").read_bytes() == _INNER


@pytest.mark.parametrize("released", [True, False], ids=["released", "control"])
def test_git_init_after_a_release_keeps_the_tombstone(tmp_path: Path, released: bool) -> None:
    """A project releases a source while it is not a Git checkout (the record sits beside
    the receipt state), then 'git init' makes it one: the next command still reads that
    record, so a render never proves the former source; a later release carries it into
    the checkout's own record. Control: with nothing released, the render still proves the
    same bytes, so the earlier record invents no tombstone (#6571)."""
    from apm_cli.core.released_sources import load_released, record_released

    rel = ".claude/skills/bundle/inner"
    render_root = tmp_path / "render"
    root = tmp_path / "project"
    source = _checkout_with_source(tmp_path / "unused", root, render_root, rel)
    other = root / ".claude" / "skills" / "other"
    if released:
        record_released(root, [source], user_scope=False)
    (root / ".git").mkdir()  # 'git init'

    with invocation_scope():
        authorized = _render_evidence(root, render_root).authorizes(rel, source)

    assert authorized is (not released)
    assert (source / "SKILL.md").read_bytes() == _INNER
    if released:
        other.mkdir(parents=True)
        record_released(root, [other], user_scope=False)  # written into the checkout
        kept = load_released(root, user_scope=False)
        assert kept == {source.resolve().as_posix(), other.resolve().as_posix()}, kept


@pytest.mark.parametrize("listed_root", ["missing", "present"], ids=["missing", "control"])
def test_a_listed_root_missing_at_rebuild_writes_nothing(tmp_path: Path, listed_root: str):
    """A root the record was written under is missing when an unreadable record is rebuilt
    (an unmounted volume): its releases may return with it, so nothing is written, the
    record bytes stay as they were and, once the root is back, no render proves the former
    source and cleanup deletes nothing. Control: with the root present the rebuild runs and
    keeps the source recorded (#6571)."""
    from apm_cli.core.released_sources import _record_path, is_released, load_released

    rel = ".claude/skills/bundle/inner"
    render_root = tmp_path / "render"
    root = tmp_path / "project"
    source = _checkout_with_source(root, root, render_root, rel)
    from apm_cli.core.released_sources import record_released

    record_released(root, [source], user_scope=False)
    record = _record_path(root, False)
    record.write_bytes(b"{not json")
    claude, away = root / ".claude", tmp_path / "unmounted"
    if listed_root == "missing":
        claude.rename(away)

    with invocation_scope():
        rebuilt = rebuild_released_record_from_receipts(root, user_scope=False)
    if listed_root == "missing":
        away.rename(claude)  # the volume returns
    with invocation_scope():
        result = remove_stale_deployed_files(
            [f"{rel}/SKILL.md"],
            root,
            dep_key="acme/bundle",
            targets=None,
            diagnostics=DiagnosticCollector(verbose=False),
            evidence=_render_evidence(root, render_root),
            recorded_hashes={f"{rel}/SKILL.md": compute_file_hash(source / "SKILL.md")},
        )

    assert rebuilt is (listed_root == "present")
    if listed_root == "missing":
        assert record.read_bytes() == b"{not json"
        assert load_released(root, user_scope=False) is None
    else:
        assert is_released(load_released(root, user_scope=False), source / "SKILL.md")
    assert result.deleted_targets == [], result
    assert (source / "SKILL.md").read_bytes() == _INNER


def test_a_record_that_cannot_be_rebuilt_names_the_way_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A recorded root is gone for good, so no install rebuilds the unreadable record: the
    refusal names the record, the missing root and the way out (restore the root, or remove
    the record), once per command, and never claims that an install rebuilds it (#6571)."""
    from apm_cli.core.released_sources import _record_path, record_released
    from apm_cli.install.phases.cleanup import rebuild_unreadable_released_record

    rel = ".claude/skills/bundle/inner"
    render_root = tmp_path / "render"
    root = tmp_path / "project"
    source = _checkout_with_source(root, root, render_root, rel)
    record_released(root, [source], user_scope=False)
    record = _record_path(root, False)
    record.write_bytes(b"{not json")
    gone = root / ".claude"
    shutil.move(str(gone), str(tmp_path / "deleted"))
    evidence = DeploymentEvidence(
        deploy_root=root, receipts={}, render=lambda _owner: render_root, kept=()
    )

    with invocation_scope():
        rebuild_unreadable_released_record(
            SimpleNamespace(project_root=root, scope=None, deployment_evidence=evidence)
        )
        evidence.authorizes(rel, root / rel)  # a later render verdict in the same command

    output = " ".join(capsys.readouterr().out.split())
    assert output.count(f"{record} could not be read") == 1, output
    assert (
        f"it cannot be rebuilt while {gone.resolve()}, a deployment root it was written under, "
        f"is missing. Restore {gone.resolve()}, or remove {record} to drop the releases it holds."
    ) in output, output
    assert "rebuilds it" not in output, output
    assert record.read_bytes() == b"{not json"


def test_a_link_on_the_records_state_path_fails_closed_and_names_itself(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The checkout's per-clone state folder (<git-dir>/apm) is a link: the store refuses
    the path, so the record reads as unreadable, nothing is written through the link, no
    render proves a former source, and the refusal names the link and why nothing is
    deleted -- never an install that would not rebuild it (#6571)."""
    from apm_cli.core.released_sources import load_released, rewrite_released

    rel = ".claude/skills/bundle/inner"
    render_root = tmp_path / "render"
    root = tmp_path / "project"
    source = _checkout_with_source(root, root, render_root, rel)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (root / ".git" / "apm").symlink_to(elsewhere, target_is_directory=True)

    with invocation_scope():
        authorized = _render_evidence(root, render_root).authorizes(rel, source)

    output = " ".join(capsys.readouterr().out.split())
    assert authorized is False
    assert load_released(root, user_scope=False) is None
    assert rewrite_released(root, [source], user_scope=False) is False
    assert list(elsewhere.iterdir()) == []
    assert "A link sits on the per-clone state path" in output, output
    assert "no locked render deletes anything until that path is a regular folder" in output
    assert "rebuilds it" not in output, output
    assert (source / "SKILL.md").read_bytes() == _INNER


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_the_checkout_record_folder_is_made_private_by_the_store(tmp_path: Path) -> None:
    """The released-sources folder in <git-dir>/apm is created through the store's
    private-folder owner: owner-only (0700), like the rest of the per-clone state."""
    from apm_cli.core.released_sources import _record_path, record_released

    rel = ".claude/skills/bundle/inner"
    root = tmp_path / "project"
    source = _checkout_with_source(root, root, tmp_path / "render", rel)

    record_released(root, [source], user_scope=False)

    folder = _record_path(root, False).parent
    assert folder == root / ".git" / "apm" / "released-sources"
    assert folder.stat().st_mode & 0o077 == 0, oct(folder.stat().st_mode)
