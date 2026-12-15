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
"""

from __future__ import annotations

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
    from apm_cli.integration.cleanup import rebuild_released_record_from_receipts

    rel, user_scope = _ROOT_KINDS[root_kind]
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for variable in ("CLAUDE_CONFIG_DIR", "COPILOT_HOME", "CODEX_HOME"):
        monkeypatch.delenv(variable, raising=False)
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
