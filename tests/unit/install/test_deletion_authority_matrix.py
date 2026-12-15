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
# The receipt-state tombstone (#6571 step 2) is what keeps a released source from
# the locked-render fallback across commands; until it lands these cells are red.
_PENDING_TOMBSTONE = {
    (caller, "locked-render", "released") for caller in ("install", "bundle", "update", "prune")
}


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
    pytest.param(
        caller,
        authority,
        state,
        id=f"{caller}-{authority}-{state}",
        marks=pytest.mark.xfail(
            strict=True,
            reason="released source vs locked render: receipt-state tombstone, #6571 step 2",
        )
        if (caller, authority, state) in _PENDING_TOMBSTONE
        else (),
    )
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
