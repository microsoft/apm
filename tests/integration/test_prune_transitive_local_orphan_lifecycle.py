"""Prune removes a transitive local dependency no survivor declares (#4989).

PROMISE: P-OWN-orphan-package-selection -- ``apm prune`` treats a transitive
local dependency that no surviving package declares any more as an orphan:
its lock row goes, and its deployed files go only where deployment evidence
(receipts or the locked render) proves APM wrote them. An edited or unproven
file is kept and named; a partial graph keeps everything and reports it
(source: #4989 scope record).
CELL: OP=prune SRC=local PRIM=skill SCOPE=project LOCK=consistent
GRAPH=transitive-local-orphan | path variants: symlinked or junctioned dir,
mixed case, NFC and NFD names, and the same directory spelled two ways.

Graph: dev ``d -> ../e``, ``e -> ../f`` and dev ``a -> ../f``. Removing
``./vendor/d`` from apm.yml leaves ``e`` unreachable while ``f`` is still
needed by ``a``.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import unicodedata
from pathlib import Path

import pytest

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.cleanup_verdict import kept_file_line
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, lock_bytes, tree_digest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-orphan-package-selection", "P-INV-I1", "P-INV-I3"),
]

_E_SKILL = ".claude/skills/e-skill"
_F_SKILL = ".claude/skills/f-skill"
_NO_EVIDENCE = "no local deployment receipt or render of the locked package version"
_NFC = unicodedata.normalize("NFC", "\u00e9")
_NFD = unicodedata.normalize("NFD", "\u00e9")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _skill_package(root: Path, name: str, deps: tuple[str, ...] = ()) -> None:
    manifest = f"name: {name}\nversion: 1.0.0\n"
    if deps:
        manifest += "dependencies:\n  apm:\n" + "".join(f"    - {dep}\n" for dep in deps)
    _write(root / "apm.yml", manifest)
    _write(
        root / f".apm/skills/{name}-skill/SKILL.md",
        f"---\nname: {name}-skill\ndescription: Skill of {name}\n---\n# {name}\n",
    )


def _manifest(world: ReplayWorld, dev: list[str]) -> None:
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": []},
            "devDependencies": {"apm": dev},
        },
        world.project / "apm.yml",
    )


def _link_dir(link: Path, target: Path) -> None:
    """A directory symlink, or an NTFS junction where symlinks need privileges."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


def _fs_folds(spelling: str, other: str, tmp_path: Path) -> bool:
    """True when this filesystem opens *other* as the directory *spelling*."""
    probe = tmp_path / "fold-probe"
    (probe / spelling).mkdir(parents=True)
    return (probe / other).is_dir()


def _world(
    tmp_path: Path,
    apm_binary_path: Path,
    *,
    e_dir: str = "e",
    f_dir: str = "f",
    a_spells_f: str | None = None,
) -> ReplayWorld:
    """Install dev d -> e -> f and dev a -> f, then drop ./vendor/d from apm.yml."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / f_dir, "f")
    _skill_package(vendor / e_dir, "e", (f"../{f_dir}",))
    _skill_package(vendor / "d", "d", (f"../{e_dir}",))
    _skill_package(vendor / "a", "a", (f"../{a_spells_f or f_dir}",))
    _manifest(world, ["./vendor/d", "./vendor/a"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    assert _row_named(world, "e")[1]["declaring_parent"] == "./vendor/d"
    _manifest(world, ["./vendor/a"])
    return world


def _rows(world: ReplayWorld) -> dict[str, dict]:
    lock = load_yaml(world.project / "apm.lock.yaml")
    return {row["repo_url"]: row for row in lock["dependencies"]}


def _row_named(world: ReplayWorld, name: str) -> tuple[str, dict]:
    return next((key, row) for key, row in _rows(world).items() if row.get("name") == name)


def _installed(world: ReplayWorld) -> set[str]:
    return {path.name for path in (world.project / "apm_modules" / "_local").iterdir()}


def _output(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _assert_frozen_then_no_frozen_converge(world: ReplayWorld) -> None:
    """Cell 4: frozen passes after prune and a following --no-frozen keeps the lock bytes."""
    pruned = lock_bytes(world.project)
    world.apm("install", "--frozen")
    assert lock_bytes(world.project) == pruned
    world.apm("install", "--no-frozen")
    assert lock_bytes(world.project) == pruned


def _assert_orphan_pruned(world: ReplayWorld) -> None:
    rows = _rows(world)
    assert "_local/e" not in rows, sorted(rows)
    assert {"_local/a", "_local/f"} <= set(rows), sorted(rows)
    assert not (world.project / _E_SKILL).exists()
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    deployed = {path for row in rows.values() for path in row.get("deployed_files") or []}
    assert not any(path.startswith(_E_SKILL) for path in deployed), deployed


def test_prune_removes_transitive_local_orphan_and_keeps_shared_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Cells 1 and 4: e's row and proven files go; f stays; frozen and no-frozen agree."""
    world = _world(tmp_path, apm_binary_path)

    preview = _output(world.apm("prune", "--dry-run"))
    assert "Found 2 orphaned package(s)" in preview, preview
    installed = _installed(world)

    before = tree_digest(world.project)
    pruned = _output(world.apm("prune"))

    assert "Removed _local/d" in pruned, pruned
    assert pruned.count("Removed _local/") == 2, pruned
    assert len(_installed(world)) == len(installed) - 2
    _assert_orphan_pruned(world)
    after = tree_digest(world.project)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    assert changed == {
        "apm.lock.yaml",
        f"{_E_SKILL}/SKILL.md",
        ".claude/skills/d-skill/SKILL.md",
    }, sorted(changed)
    assert "nothing to prune" in _output(world.apm("prune", "--dry-run")).lower()
    _assert_frozen_then_no_frozen_converge(world)
    world.audit_clean()


def test_prune_keeps_an_edited_file_of_the_orphan_and_names_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Cell 2: a user-edited file of e is kept with a diagnostic; e's row still goes.

    R132r G2: keeping an edited orphan file is housekeeping (class 3), so prune
    exits 0 and names the file exactly once, as one [!] line with a remedy.
    """
    world = _world(tmp_path, apm_binary_path)
    edited = world.project / _E_SKILL / "SKILL.md"
    edited.write_text(edited.read_text(encoding="utf-8") + "\nmine\n", encoding="utf-8")
    edited_bytes = edited.read_bytes()

    result = world.apm("prune")
    pruned = _output(result)

    assert result.returncode == 0, pruned
    line = kept_file_line(f"{_E_SKILL}/SKILL.md", "edited")  # the one owner (R143)
    assert len(re.findall(r"\[!\] (?:\[[^\]]*\] )?" + re.escape(line), pruned)) == 1, pruned
    assert pruned.count(f"{_E_SKILL}/SKILL.md") == 1, pruned
    assert edited.read_bytes() == edited_bytes
    assert "_local/e" not in _rows(world)
    assert (world.project / _F_SKILL / "SKILL.md").is_file()


def test_prune_keeps_an_orphan_file_without_deployment_evidence(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Cell 3: a file e's row claims but APM cannot prove it wrote is kept and named."""
    world = _world(tmp_path, apm_binary_path)
    forged = ".claude/skills/e-skill/notes.md"
    user = world.project / forged
    _write(user, "# My own notes\n")
    lock_path = world.project / "apm.lock.yaml"
    lock = LockFile.read(lock_path)
    assert lock is not None
    (row,) = [dep for dep in lock.dependencies.values() if dep.repo_url == "_local/e"]
    row.deployed_files.append(forged)
    row.deployed_file_hashes[forged] = compute_file_hash(user)
    DeploymentLedgerCodec.refresh_from_legacy(lock)
    lock.write(lock_path)

    pruned = _output(world.apm("prune"))

    assert f"Kept {forged}: {_NO_EVIDENCE}" in pruned, pruned
    assert user.read_text(encoding="utf-8") == "# My own notes\n"
    assert not (world.project / _E_SKILL / "SKILL.md").exists()
    assert "_local/e" not in _rows(world)


@pytest.mark.parametrize("damage", ["malformed", "directory"])
def test_prune_with_a_partial_graph_keeps_the_orphan_and_reports(
    tmp_path: Path, apm_binary_path: Path, damage: str
) -> None:
    """A survivor whose manifest cannot be read keeps every local transitive and says so."""
    world = _world(tmp_path, apm_binary_path)
    manifest = world.project / "vendor" / "a" / "apm.yml"
    if damage == "malformed":
        manifest.write_text("name: [\n", encoding="utf-8")
    else:
        manifest.unlink()
        manifest.mkdir()

    pruned = _output(world.apm("prune"))

    assert "_local/e" in _rows(world)
    assert (world.project / _E_SKILL / "SKILL.md").is_file()
    assert "Retained _local/e: the dependency graph could not be read completely" in pruned, pruned
    assert pruned.count("Retained _local/e:") == 1, pruned


def test_prune_keeps_local_rows_when_an_anchor_cannot_resolve(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A lock row whose declaring parent is gone has an unknown subtree: local rows stay, named."""
    world = _world(tmp_path, apm_binary_path)
    lock_path = world.project / "apm.lock.yaml"
    lock = LockFile.read(lock_path)
    assert lock is not None
    (d_key,) = [key for key, dep in lock.dependencies.items() if dep.repo_url == "_local/d"]
    lock.dependencies.pop(d_key)
    lock.write(lock_path)

    pruned = _output(world.apm("prune"))

    assert "Retained _local/e: the dependency graph could not be read completely" in pruned, pruned
    assert pruned.count("Retained _local/e:") == 1, pruned
    rows = _rows(world)
    assert {"_local/a", "_local/e", "_local/f"} == set(rows), sorted(rows)
    assert (world.project / _E_SKILL / "SKILL.md").is_file()
    assert (world.project / _F_SKILL / "SKILL.md").is_file()


@pytest.mark.windows_compat
@pytest.mark.parametrize(
    ("e_dir", "f_dir"),
    [
        pytest.param("E-Pkg", "F-Pkg", id="mixed-case"),
        pytest.param(f"e{_NFC}", f"f{_NFC}", id="nfc"),
        pytest.param(f"e{_NFD}", f"f{_NFD}", id="nfd"),
    ],
)
def test_prune_matches_exact_lock_keys_for_name_variants(
    tmp_path: Path, apm_binary_path: Path, e_dir: str, f_dir: str
) -> None:
    """Path cells: case and Unicode-normalization spellings keep their exact lock keys."""
    world = _world(tmp_path, apm_binary_path, e_dir=e_dir, f_dir=f_dir)
    e_key, f_key = _row_named(world, "e")[0], _row_named(world, "f")[0]

    world.apm("prune")

    rows = _rows(world)
    assert e_key not in rows, sorted(rows)
    assert f_key in rows, sorted(rows)
    assert not (world.project / _E_SKILL).exists()
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    _assert_frozen_then_no_frozen_converge(world)


@pytest.mark.windows_compat
@pytest.mark.parametrize("linked", ["e", "f"])
def test_prune_through_a_symlinked_or_junctioned_local_dir(
    tmp_path: Path, apm_binary_path: Path, linked: str
) -> None:
    """Path cell: a linked package dir resolves to the same node as its target."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (("f", ()), ("e", ("../f",)), ("d", ("../e",)), ("a", ("../f",))):
        _skill_package(vendor / (f"{name}-real" if name == linked else name), name, deps)
    _link_dir(vendor / linked, vendor / f"{linked}-real")
    _manifest(world, ["./vendor/d", "./vendor/a"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _manifest(world, ["./vendor/a"])

    world.apm("prune")

    _assert_orphan_pruned(world)
    _assert_frozen_then_no_frozen_converge(world)


@pytest.mark.windows_compat
@pytest.mark.parametrize(
    ("e_spells_f", "a_spells_f"),
    [
        pytest.param("f", "f-link", id="symlink-alias"),
        pytest.param("F-Pkg", "f-pkg", id="case-alias"),
        pytest.param(f"f{_NFC}", f"f{_NFD}", id="nfc-alias"),
    ],
)
def test_prune_keeps_a_survivor_spelled_another_way(
    tmp_path: Path, apm_binary_path: Path, e_spells_f: str, a_spells_f: str
) -> None:
    """The shared dependency reached through another spelling of its dir is not an orphan."""
    if a_spells_f == "f-link":
        world = _world(tmp_path, apm_binary_path, f_dir=e_spells_f, a_spells_f=None)
        _link_dir(world.project / "vendor" / a_spells_f, world.project / "vendor" / e_spells_f)
        _skill_package(world.project / "vendor" / "a", "a", (f"../{a_spells_f}",))
    else:
        if not _fs_folds(e_spells_f, a_spells_f, tmp_path):
            pytest.skip("this filesystem keeps both spellings distinct")
        world = _world(tmp_path, apm_binary_path, f_dir=e_spells_f, a_spells_f=a_spells_f)

    world.apm("prune")

    rows = _rows(world)
    assert "_local/e" not in rows, sorted(rows)
    assert any(row.get("name") == "f" for row in rows.values()), sorted(rows)
    assert (world.project / _F_SKILL / "SKILL.md").is_file()


@pytest.mark.windows_compat
@pytest.mark.parametrize(
    ("e_spells_f", "a_spells_f"),
    [
        pytest.param("F-Pkg", "f-pkg", id="case-alias"),
        pytest.param(f"f{_NFC}", f"f{_NFD}", id="nfc-alias"),
    ],
)
def test_install_and_prune_keep_one_row_per_folded_directory(
    tmp_path: Path, apm_binary_path: Path, e_spells_f: str, a_spells_f: str
) -> None:
    """#5424: two spellings of one directory on a folding filesystem are one lock row.

    Install records f once; prune keeps that one row and removes the orphan e.
    """
    if not _fs_folds(e_spells_f, a_spells_f, tmp_path):
        pytest.skip("this filesystem keeps both spellings distinct")
    world = _world(tmp_path, apm_binary_path, f_dir=e_spells_f, a_spells_f=a_spells_f)
    assert len(_lock_rows_named(world, "f")) == 1, sorted(_rows(world))

    pruned = world.apm("prune")

    rows = _rows(world)
    assert pruned.returncode == 0, pruned.stderr
    assert "_local/e" not in rows, sorted(rows)
    assert len(_lock_rows_named(world, "f")) == 1, sorted(rows)
    assert (world.project / _F_SKILL / "SKILL.md").is_file()


@pytest.mark.windows_compat
@pytest.mark.parametrize(
    ("z_spells_f", "a_spells_f"),
    [
        pytest.param("F-Pkg", "f-pkg", id="case-respelling"),
        pytest.param(f"f{_NFC}", f"f{_NFD}", id="nfc-respelling"),
    ],
)
def test_a_respelled_diamond_records_the_ranked_parents_edge(
    tmp_path: Path, apm_binary_path: Path, z_spells_f: str, a_spells_f: str
) -> None:
    """#5457: parents at different directory depths spell the shared dir differently.

    z (listed first) declares ``../../shared/<z spelling>`` and a declares
    ``../shared/<a spelling>``; on a folding volume they are one node, ranked to a.
    Its row takes a's edge, so ``declaring_parent`` names the ``resolved_by``
    parent and ``install --frozen`` accepts the lock as written.
    """
    if not _fs_folds(z_spells_f, a_spells_f, tmp_path):
        pytest.skip("this filesystem keeps both spellings distinct")
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "shared" / z_spells_f, "f")
    _skill_package(vendor / "deep" / "z", "z", (f"../../shared/{z_spells_f}",))
    _skill_package(vendor / "a", "a", (f"../shared/{a_spells_f}",))
    _manifest(world, ["./vendor/deep/z", "./vendor/a"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    installed = lock_bytes(world.project)

    frozen = world.apm("install", "--frozen", expect=None)

    rows = _rows(world)
    [f_row] = [row for row in rows.values() if row.get("name") == "f"]
    parent = rows[f_row["resolved_by"]]
    assert f_row["resolved_by"].endswith("/a"), f_row
    assert f_row["declaring_parent"] == parent["local_path"], (f_row, parent)
    assert f_row["local_path"] == f"../shared/{a_spells_f}", f_row
    assert frozen.returncode == 0, _output(frozen)
    assert lock_bytes(world.project) == installed


def _lock_rows_named(world: ReplayWorld, name: str) -> list[str]:
    """Every lock row (not deduplicated by key) of the package *name*."""
    lock = load_yaml(world.project / "apm.lock.yaml")
    return sorted(row["repo_url"] for row in lock["dependencies"] if row.get("name") == name)


def test_an_exactly_spelled_local_graph_keeps_its_lock_bytes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5424: spellings that match the stored entries keep the identity install always wrote.

    The transitive rows keep the typed spelling, and neither ``--frozen`` nor
    a plain re-install rewrites the lock: no churn for existing lockfiles.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (("F-Pkg", ()), ("e", ("../F-Pkg",)), ("d", ("../e",))):
        _skill_package(vendor / name, name, deps)
    _manifest(world, ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    locked = lock_bytes(world.project)
    anchors = {row.get("anchored_local_path") for row in _rows(world).values()}
    assert {"vendor/F-Pkg", "vendor/e"} <= anchors, sorted(anchors, key=str)

    frozen = world.apm("install", "--frozen")
    assert frozen.returncode == 0, frozen.stderr
    assert lock_bytes(world.project) == locked
    reinstalled = world.apm("install")
    assert reinstalled.returncode == 0, reinstalled.stderr
    assert lock_bytes(world.project) == locked


def test_prune_reparents_a_survivor_whose_recorded_parent_goes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Equal-depth diamond: f was recorded under e; after prune it takes z, as install would."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (
        ("f", ()),
        ("e", ("../f",)),
        ("z", ("../f",)),
        ("d", ("../e",)),
        ("a", ("../z",)),
    ):
        _skill_package(vendor / name, name, deps)
    _manifest(world, ["./vendor/d", "./vendor/a"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    assert _row_named(world, "f")[1]["resolved_by"] == "_local/e"
    _manifest(world, ["./vendor/a"])

    world.apm("prune")

    rows = _rows(world)
    assert "_local/e" not in rows, sorted(rows)
    assert _row_named(world, "f")[1]["resolved_by"] == "_local/z"
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    _assert_frozen_then_no_frozen_converge(world)


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_prune_keeps_a_local_row_whose_source_is_a_symlink_loop(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A source directory that cannot resolve keeps its row and is named, not a crash.

    Its subtree is unknown, so the graph is partial: every other local
    candidate is kept and named too; nothing is deleted.
    """
    world = _world(tmp_path, apm_binary_path)
    source = world.project / "vendor" / "e"
    shutil.rmtree(source)
    os.symlink(source, source, target_is_directory=True)

    pruned = _output(world.apm("prune"))

    assert "Retained _local/e:" in pruned, pruned
    assert "Traceback" not in pruned and "Failed to parse" not in pruned, pruned
    assert "Retained _local/d: the dependency graph could not be read completely" in pruned, pruned
    assert {"_local/d", "_local/e"} <= set(_rows(world))
    assert (world.project / _E_SKILL / "SKILL.md").is_file()
    assert (world.project / ".claude/skills/d-skill/SKILL.md").is_file()


def _assert_prune_converged(world: ReplayWorld, *, no_frozen: bool = True) -> None:
    """#5435: a second prune and install --frozen (and --no-frozen) keep the lock bytes."""
    pruned = lock_bytes(world.project)
    again = world.apm("prune")
    assert "Retained" not in _output(again), _output(again)
    assert lock_bytes(world.project) == pruned
    frozen = world.apm("install", "--frozen", expect=None)
    assert frozen.returncode == 0, _output(frozen)
    assert lock_bytes(world.project) == pruned
    if no_frozen:
        world.apm("install", "--no-frozen")
        assert lock_bytes(world.project) == pruned


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_prune_rekeys_a_survivor_its_remaining_parent_declares_through_an_alias(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5435: f survives only through z -> ../f-link; prune re-keys it as install records it.

    d, e and h (which only e declares) go; f takes the alias identity
    ``_local/f-link`` under z, g follows f, and nothing a survivor declares
    is lost.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (
        ("g", ()),
        ("h", ()),
        ("f", ("../g",)),
        ("e", ("../f", "../g", "../h")),
        ("d", ("../e",)),
        ("z", ("../f-link",)),
        ("a", ("../z",)),
    ):
        _skill_package(vendor / name, name, deps)
    _link_dir(vendor / "f-link", vendor / "f")
    _manifest(world, ["./vendor/d", "./vendor/a"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _manifest(world, ["./vendor/a"])

    pruned = _output(world.apm("prune"))

    assert "Retained" not in pruned, pruned
    rows = _rows(world)
    assert set(rows) == {"_local/a", "_local/z", "_local/f-link", "_local/g"}, sorted(rows)
    assert rows["_local/f-link"]["resolved_by"] == "_local/z", rows["_local/f-link"]
    assert rows["_local/g"]["resolved_by"] == "_local/f-link", rows["_local/g"]
    for name in ("a", "z", "f", "g"):
        assert (world.project / f".claude/skills/{name}-skill/SKILL.md").is_file(), name
    for name in ("d", "e", "h"):
        assert not (world.project / f".claude/skills/{name}-skill").exists(), name
    _assert_prune_converged(world)


def test_prune_promotes_a_survivor_apm_yml_now_declares(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5435: apm.yml now declares f, which was recorded under d -> e; d and e go.

    f becomes the direct row install records for ./vendor/f, so the next
    install --frozen accepts the lock as written.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (("f", ()), ("e", ("../f",)), ("d", ("../e",))):
        _skill_package(vendor / name, name, deps)
    _manifest(world, ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _manifest(world, ["./vendor/f"])

    pruned = _output(world.apm("prune"))

    assert "Retained" not in pruned, pruned
    rows = _rows(world)
    assert set(rows) == {"_local/f"}, sorted(rows)
    assert rows["_local/f"]["local_path"] == "./vendor/f", rows["_local/f"]
    assert rows["_local/f"].get("resolved_by") is None, rows["_local/f"]
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    assert not (world.project / _E_SKILL).exists()
    _assert_prune_converged(world)


def _legacy_world(tmp_path: Path, apm_binary_path: Path) -> ReplayWorld:
    """d -> e -> f and a -> sub/z -> ../../f, locked in the pre-#5418 absolute form.

    With HOME at the source root, install writes transitive identities as
    absolute paths, as releases before #5418 did.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    root = world.project.parent / "src-root"
    app = root / "app"
    packages = root / "packages"
    for name, deps in (
        ("f", ()),
        ("e", ("../f",)),
        ("sub/z", ("../../f",)),
        ("d", ("../e",)),
        ("a", ("../sub/z",)),
    ):
        _skill_package(packages / name, name.rsplit("/", 1)[-1], deps)
    (app / ".claude").mkdir(parents=True)
    world.project = app
    _manifest(world, ["../packages/d", "../packages/a"])
    legacy_env = {**world.env, "HOME": str(root), "USERPROFILE": str(root)}
    installed = world.runner.run(("install",), cwd=app, env=legacy_env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    f_anchor = _row_named(world, "f")[1]["anchored_local_path"]
    assert Path(f_anchor).is_absolute(), f_anchor
    return world


def test_prune_keeps_a_re_parented_legacy_keyed_survivor_convergent(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control (#5435): a legacy-keyed f only re-parented under z keeps converging.

    Dropping d leaves f reachable through a -> sub/z -> ../../f under its own
    spelling; prune removes d and e, keeps f under z, and a second prune and
    install --frozen keep the lock bytes.
    """
    world = _legacy_world(tmp_path, apm_binary_path)
    _manifest(world, ["../packages/a"])

    pruned = _output(world.apm("prune"))

    assert "Retained" not in pruned, pruned
    names = {row.get("name") for row in _rows(world).values()}
    assert names == {"a", "z", "f"}, sorted(names)
    assert _row_named(world, "f")[1]["local_path"] == "../../f"
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    assert not (world.project / _E_SKILL).exists()
    _assert_prune_converged(world, no_frozen=False)


def test_prune_rekeys_a_legacy_keyed_survivor_apm_yml_now_declares(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5435: apm.yml drops d and declares f, whose lock row has a pre-#5418 key.

    a -> sub/z -> ../../f still needs f too. Prune removes d and e and re-keys
    f from its absolute identity to the direct row install records, and the
    lock converges with no row lost.
    """
    world = _legacy_world(tmp_path, apm_binary_path)
    _manifest(world, ["../packages/a", "../packages/f"])

    pruned = _output(world.apm("prune"))

    assert "Retained" not in pruned, pruned
    names = {row.get("name") for row in _rows(world).values()}
    assert names == {"a", "z", "f"}, sorted(names)
    f_row = _row_named(world, "f")[1]
    assert (f_row["local_path"], f_row.get("resolved_by")) == ("../packages/f", None), f_row
    # f's legacy (absolute) identity is re-keyed, not only re-parented: frozen
    # replay alone would accept the old key. A root-declared row carries no
    # anchored_local_path or declaring_parent, as install records it.
    identity = ("repo_url", "local_path", "anchored_local_path", "resolved_by", "declaring_parent")
    assert (f_row.get("anchored_local_path"), f_row.get("declaring_parent")) == (None, None), f_row
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    assert not (world.project / _E_SKILL).exists()
    _assert_prune_converged(world, no_frozen=False)
    # The resolving install records f exactly as prune left it (only z, re-parented
    # under its legacy key, migrates there, per record v3).
    world.apm("install", "--no-frozen")
    installed = _row_named(world, "f")[1]
    assert {k: installed.get(k) for k in identity} == {k: f_row.get(k) for k in identity}


def test_prune_reparents_a_legacy_local_row_with_its_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A lock without declaring_parent: the survivor takes its new parent's path too.

    Locks from before declaring_parent still record anchored_local_path, so
    only declaring_parent is removed; frozen replay passes after prune.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (
        ("f", ()),
        ("e", ("../f",)),
        ("sub/z", ("../../f",)),
        ("d", ("../e",)),
        ("a", ("../sub/z",)),
    ):
        _skill_package(vendor / name, name.rsplit("/", 1)[-1], deps)
    _manifest(world, ["./vendor/d", "./vendor/a"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    lock_path = world.project / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    for row in lock["dependencies"]:
        row.pop("declaring_parent", None)
    dump_yaml(lock, lock_path)
    _manifest(world, ["./vendor/a"])

    world.apm("prune")

    rows = _rows(world)
    assert "_local/e" not in rows, sorted(rows)
    assert _row_named(world, "f")[1]["local_path"] == "../../f"
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    world.apm("install", "--frozen")


_REPLACE_SCHEMA = (
    "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"
)


def test_prune_keeps_a_local_child_of_a_retained_replaced_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """d -> test/r (replaced by local vendor/r) -> ../e: dropping d never loses r or e.

    Prune refuses before any change when d is the replacement's only recorded
    parent (#5140), so e's row and files stay, under --dry-run and for real.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    world.publish("r", lambda root, name: _skill_package(root, name))
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / "r", "r", ("../e",))
    _skill_package(vendor / "d", "d", ("test/r",))
    manifest = {
        "$schema": _REPLACE_SCHEMA,
        "name": "proj",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": []},
        "devDependencies": {"apm": ["./vendor/d"]},
        "replace": [{"for": {"git": "https://github.com/test/r"}, "with": {"path": "./vendor/r"}}],
    }
    dump_yaml(manifest, world.project / "apm.yml")
    (world.project / ".claude").mkdir()
    world.apm("install")
    assert "_local/e" in _rows(world)
    manifest["devDependencies"] = {"apm": []}
    dump_yaml(manifest, world.project / "apm.yml")
    lock = lock_bytes(world.project)

    for args in (("prune", "--dry-run"), ("prune",)):
        refused = _output(world.apm(*args, expect=1))

        assert "Cannot prune ./vendor/d" in refused, refused
        assert "Nothing was changed" in refused, refused
        assert lock_bytes(world.project) == lock
        assert "_local/e" in _rows(world)
        assert (world.project / _E_SKILL / "SKILL.md").is_file()


def test_prune_treats_a_surviving_single_file_dependency_as_a_leaf(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A declared primitive file cannot declare children, so the walk stays complete."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "f", "f")
    _skill_package(vendor / "e", "e", ("../f",))
    _skill_package(vendor / "d", "d", ("../e",))
    _skill_package(vendor / "a", "a", ("../f",))
    _write(
        world.project / "ai" / "xyz.agent.md",
        "---\nname: xyz\ndescription: An agent\n---\n# xyz\n",
    )
    _manifest(world, ["./vendor/d", "./vendor/a", "./ai/xyz.agent.md"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _manifest(world, ["./vendor/a", "./ai/xyz.agent.md"])

    pruned = _output(world.apm("prune"))

    assert "could not be read" not in pruned, pruned
    _assert_orphan_pruned(world)


def test_prune_keeps_everything_when_a_survivor_dir_became_a_plain_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """vendor/a replaced by an unsupported file is unreadable, not a leaf: f stays."""
    world = _world(tmp_path, apm_binary_path)
    survivor = world.project / "vendor" / "a"
    shutil.rmtree(survivor)
    survivor.write_text("not a package\n", encoding="utf-8")

    pruned = _output(world.apm("prune"))

    rows = _rows(world)
    assert "_local/f" in rows, sorted(rows)
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    assert "could not be read" in pruned, pruned


def test_reachability_admits_a_shared_file_against_the_edge_that_declares_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Production a declares ../../ai/rule.instructions.md, also a dev root: the walk completes."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "f", "f")
    _skill_package(vendor / "e", "e", ("../f",))
    _skill_package(vendor / "d", "d", ("../e",))
    _skill_package(vendor / "a", "a", ("../f", "../../ai/rule.instructions.md"))
    _write(
        world.project / "ai" / "rule.instructions.md",
        "---\napplyTo: '**'\ndescription: A rule\n---\n# rule\n",
    )
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["./vendor/a"]},
            "devDependencies": {"apm": ["./vendor/d", "./ai/rule.instructions.md"]},
        },
        world.project / "apm.yml",
    )
    (world.project / ".claude").mkdir()
    world.apm("install")

    # Uninstall walks production roots before dev roots, so a's edge to the
    # file is read before the file's own dev declaration.
    world.apm("uninstall", "./vendor/d")

    _assert_orphan_pruned(world)


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_prune_keeps_the_children_of_a_retained_unreadable_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """e (kept: its source is a symlink loop) also declares h, so h stays."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "h", "h")
    _skill_package(vendor / "e", "e", ("../h",))
    _skill_package(vendor / "d", "d", ("../e", "../h"))
    _skill_package(vendor / "a", "a")
    _manifest(world, ["./vendor/d", "./vendor/a"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    source = vendor / "e"
    shutil.rmtree(source)
    os.symlink(source, source, target_is_directory=True)
    _manifest(world, ["./vendor/a"])

    world.apm("prune")

    rows = _rows(world)
    assert "_local/e" in rows and "_local/h" in rows, sorted(rows)
    assert (world.project / ".claude/skills/h-skill/SKILL.md").is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_prune_with_a_looping_surviving_root_keeps_candidates_and_reports(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A surviving root whose source is a symlink loop makes the graph partial, not a crash."""
    world = _world(tmp_path, apm_binary_path)
    survivor = world.project / "vendor" / "a"
    shutil.rmtree(survivor)
    os.symlink(survivor, survivor, target_is_directory=True)

    result = world.apm("prune", expect=None)

    text = _output(result)
    assert result.returncode == 0, text
    assert "could not be read" in text, text
    assert "_local/e" in _rows(world)
    assert (world.project / _E_SKILL / "SKILL.md").is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="hard links on POSIX only here")
def test_prune_matches_hard_linked_primitive_files_by_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Two hard-linked agent files are distinct dependencies; the dropped one goes."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    agents = world.project / "ai"
    _write(agents / "kept.agent.md", "---\nname: kept\ndescription: An agent\n---\n# agent\n")
    os.link(agents / "kept.agent.md", agents / "dropped.agent.md")
    _manifest(world, ["./ai/kept.agent.md", "./ai/dropped.agent.md"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _manifest(world, ["./ai/kept.agent.md"])

    world.apm("prune")

    rows = _rows(world)
    assert not any("dropped" in key for key in rows), sorted(rows)
    assert any("kept" in key for key in rows), sorted(rows)
    assert (agents / "kept.agent.md").is_file()


def test_prune_keeps_the_parent_chain_when_the_new_parent_is_unlocked(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """a now declares an uninstalled z -> f: f must not be recorded under a row-less z."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (("f", ()), ("e", ("../f",)), ("d", ("../e",)), ("a", ())):
        _skill_package(vendor / name, name, deps)
    _manifest(world, ["./vendor/d", "./vendor/a"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _skill_package(vendor / "z", "z", ("../f",))
    _skill_package(vendor / "a", "a", ("../z",))
    _manifest(world, ["./vendor/a"])

    pruned = _output(world.apm("prune"))

    rows = _rows(world)
    assert "Retained _local/e:" in pruned, pruned
    assert {"_local/d", "_local/e", "_local/f"} <= set(rows), sorted(rows)
    assert "_local/z" not in rows, sorted(rows)
    assert all(row.get("resolved_by") in (None, *rows) for row in rows.values()), rows
    assert _row_named(world, "f")[1]["resolved_by"] == "_local/e"
    assert (world.project / _E_SKILL / "SKILL.md").is_file()
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    lock_bytes = (world.project / "apm.lock.yaml").read_bytes()
    world.apm("prune")
    assert (world.project / "apm.lock.yaml").read_bytes() == lock_bytes


def test_prune_keeps_children_of_an_anchor_chain_below_a_declared_parent(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Two anchor chains: one under removed d, one under still-declared p. q's child k stays."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (
        ("f", ()),
        ("e", ("../f",)),
        ("d", ("../e",)),
        ("a", ()),
        ("h", ()),
        ("k", ()),
        ("r", ("../h",)),
        ("q", ("../r", "../k")),
        ("p", ("../q",)),
    ):
        _skill_package(vendor / name, name, deps)
    _manifest(world, ["./vendor/d", "./vendor/a", "./vendor/p"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _skill_package(vendor / "z", "z", ("../f",))
    _skill_package(vendor / "a", "a", ("../z",))
    _skill_package(vendor / "y", "y", ("../r",))
    _skill_package(vendor / "p", "p", ("../y",))
    _manifest(world, ["./vendor/a", "./vendor/p"])

    pruned = _output(world.apm("prune"))

    rows = _rows(world)
    assert "Retained _local/q:" in pruned, pruned
    assert {"_local/q", "_local/k", "_local/r"} <= set(rows), sorted(rows)
    assert all(row.get("resolved_by") in (None, *rows) for row in rows.values()), rows
    assert (world.project / ".claude/skills/k-skill/SKILL.md").is_file()


def test_prune_rekeys_a_survivor_now_declared_directly_and_drops_its_old_parents(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """d -> e -> f, then apm.yml declares ./vendor/f instead of d (#5435).

    f is re-keyed as a direct dependency, so d and e are neither declared nor
    needed by a retained package: prune removes them (reference/cli/prune.md).
    Before #5435 prune kept e's chain as a fail-closed interim.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (("f", ()), ("e", ("../f",)), ("d", ("../e",))):
        _skill_package(vendor / name, name, deps)
    _manifest(world, ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _manifest(world, ["./vendor/f"])

    pruned = _output(world.apm("prune"))

    rows = _rows(world)
    assert set(rows) == {"_local/f"}, sorted(rows)
    assert rows["_local/f"].get("resolved_by") is None, rows
    assert "Retained _local/e:" not in pruned, pruned
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    for parent in ("d", "e"):
        assert not (world.project / f".claude/skills/{parent}-skill").exists(), pruned
    lock_bytes = (world.project / "apm.lock.yaml").read_bytes()
    world.apm("prune")
    assert (world.project / "apm.lock.yaml").read_bytes() == lock_bytes
    world.apm("install", "--frozen")
    assert (world.project / "apm.lock.yaml").read_bytes() == lock_bytes


def test_prune_keeps_the_parent_chain_when_equally_near_parents_disagree(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """f is reached at one depth from sub/z (../../f) and m (../f): prune keeps e's chain.

    A path from one parent paired with the other would point outside vendor,
    so prune changes no lock bytes. Install then resolves the graph with and
    without --frozen (#5238 item 1, fixed by #5390); that convergence is
    checked in test_prune_multi_parent_survivor_lifecycle.py.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for path, name, deps in (
        ("f", "f", ()),
        ("e", "e", ("../f",)),
        ("d", "d", ("../e",)),
        ("sub/z", "z", ("../../f",)),
        ("a", "a", ("../sub/z",)),
        ("m", "m", ("../f",)),
        ("b", "b", ("../m",)),
    ):
        _skill_package(vendor / path, name, deps)
    _manifest(world, ["./vendor/d", "./vendor/a", "./vendor/b"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _manifest(world, ["./vendor/a", "./vendor/b"])
    before = lock_bytes(world.project)

    pruned = _output(world.apm("prune"))

    rows = _rows(world)
    assert "Retained _local/e:" in pruned, pruned
    assert {"_local/d", "_local/e", "_local/f"} <= set(rows), sorted(rows)
    assert _row_named(world, "f")[1]["resolved_by"] == "_local/e"
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    assert (world.project / _E_SKILL / "SKILL.md").is_file()
    assert lock_bytes(world.project) == before


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
@pytest.mark.skipif(
    sys.platform != "win32" and os.geteuid() == 0,
    reason="root bypasses directory permissions, so the ancestor stays readable",
)
def test_prune_with_an_inaccessible_source_ancestor_keeps_candidates_and_reports(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """chmod 000 vendor while ./vendor/a stays declared: prune reports, nothing is deleted."""
    world = _world(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    vendor.chmod(0)
    try:
        pruned = _output(world.apm("prune"))
    finally:
        vendor.chmod(0o755)

    assert "Retained _local/e:" in pruned, pruned
    assert "Traceback" not in pruned, pruned
    assert {"_local/d", "_local/e", "_local/f"} <= set(_rows(world))
    assert (world.project / _E_SKILL / "SKILL.md").is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("hash_seed", [str(seed) for seed in range(8)])
def test_prune_keeps_a_survivor_whose_directory_another_candidate_shares(
    tmp_path: Path, apm_binary_path: Path, hash_seed: str
) -> None:
    """vendor/e becomes a link to vendor/f: a still reaches f, so f and its files stay.

    Two candidate rows resolve to one directory; the answer must not depend
    on set iteration order, so prune runs under several hash seeds.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (("f", ()), ("e", ()), ("d", ("../f",)), ("a", ("../f",))):
        _skill_package(vendor / name, name, deps)
    _manifest(world, ["./vendor/e", "./vendor/d", "./vendor/a"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _manifest(world, ["./vendor/a"])
    shutil.rmtree(vendor / "e")
    os.symlink("f", vendor / "e", target_is_directory=True)
    world.env["PYTHONHASHSEED"] = hash_seed

    pruned = _output(world.apm("prune"))

    rows = _rows(world)
    assert "local:vendor/f and ./vendor/e resolve to one directory" in pruned, pruned
    assert "Retained _local/f:" in pruned, pruned
    assert {"_local/d", "_local/e", "_local/f"} <= set(rows), sorted(rows)
    assert _row_named(world, "f")[1]["resolved_by"] in rows
    assert (world.project / _F_SKILL / "SKILL.md").is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_prune_rekeys_an_alias_survivor_and_drops_anchors_nothing_needs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """f is reached through a and z's link; d and e anchored its old alias row (#5435).

    apm.yml now declares only a, and d's manifest no longer declares e. Prune
    re-keys f's alias row under the retained chain (a -> z -> f-link), so d, e
    and e's child h are neither declared nor needed by a retained package and
    go (reference/cli/prune.md); what the retained chain needs stays. Before
    #5435 prune kept every pending row as a fail-closed interim.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (
        ("f", ()),
        ("h", ()),
        ("e", ("../f", "../h")),
        ("d", ("../e",)),
        ("z", ("../f-link",)),
        ("a", ("../z",)),
    ):
        _skill_package(vendor / name, name, deps)
    _link_dir(vendor / "f-link", vendor / "f")
    _manifest(world, ["./vendor/d", "./vendor/a"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _manifest(world, ["./vendor/a"])
    _skill_package(vendor / "d", "d")

    pruned = _output(world.apm("prune"))

    rows = _rows(world)
    # Kept: everything the retained chain a -> z -> f-link needs.
    assert set(rows) == {"_local/a", "_local/z", "_local/f-link"}, sorted(rows)
    assert all(row.get("resolved_by") in (None, *rows) for row in rows.values()), rows
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    # Pruned: what nothing declares or needs any more, with its deployed files.
    assert "Retained _local/" not in pruned, pruned
    for gone in ("d", "e", "h"):
        assert not (world.project / f".claude/skills/{gone}-skill").exists(), pruned
    lock_bytes = (world.project / "apm.lock.yaml").read_bytes()
    world.apm("prune")
    assert (world.project / "apm.lock.yaml").read_bytes() == lock_bytes
    world.apm("install", "--frozen")
    assert (world.project / "apm.lock.yaml").read_bytes() == lock_bytes


@pytest.mark.parametrize(
    "declaration",
    [
        pytest.param({"alias": "tools"}, id="promoted-with-alias"),
        pytest.param({"skills": ["f-skill"]}, id="narrower-selection"),
    ],
)
def test_prune_keeps_the_chain_when_install_would_record_the_survivor_differently(
    tmp_path: Path, apm_binary_path: Path, declaration: dict
) -> None:
    """A re-key moves a survivor only to the row install would record (#5435).

    apm.yml now declares f directly but with an alias or a skill selection its
    lock row does not carry (req-mf-025, req-rs-018). Prune cannot record what
    install would, so it keeps the fail-closed path: e's chain stays, named,
    and f's row is unchanged; the next install records the declaration.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (("f", ()), ("e", ("../f",)), ("d", ("../e",))):
        _skill_package(vendor / name, name, deps)
    _manifest(world, ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    before = {key: dict(row) for key, row in _rows(world).items()}
    (f_key,) = [key for key in before if key.endswith("/f")]
    _manifest(world, [{"path": "./vendor/f", **declaration}])

    pruned = _output(world.apm("prune"))

    rows = _rows(world)
    assert "Retained _local/e:" in pruned, pruned
    assert pruned.count("Left ./vendor/f recorded under its parent") == 1, pruned
    assert pruned.count("Run 'apm install --no-frozen'") == 1, pruned
    assert {"_local/e", f_key} <= set(rows), sorted(rows)
    assert rows[f_key] == before[f_key], rows[f_key]
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    lock_bytes = (world.project / "apm.lock.yaml").read_bytes()
    world.apm("prune")
    assert (world.project / "apm.lock.yaml").read_bytes() == lock_bytes


def _promoted_chain(world: ReplayWorld) -> Path:
    """d -> e -> f installed, then apm.yml declares ./vendor/f: f's copy before prune."""
    vendor = world.project / "vendor"
    for name, deps in (("f", ()), ("e", ("../f",)), ("d", ("../e",))):
        _skill_package(vendor / name, name, deps)
    _manifest(world, ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _manifest(world, ["./vendor/f"])
    modules = world.project / "apm_modules"
    (copy,) = [path.parent for path in modules.rglob("apm.yml") if path.parent.name == "f"]
    return copy


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_a_link_planted_at_the_survivors_copy_never_chooses_its_identity(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A link in apm_modules naming another package refuses the re-key before any change."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    copy = _promoted_chain(world)
    (other,) = [
        p.parent for p in (world.project / "apm_modules").rglob("apm.yml") if p.parent.name == "d"
    ]
    shutil.rmtree(copy)
    copy.symlink_to(other, target_is_directory=True)
    lock_bytes = (world.project / "apm.lock.yaml").read_bytes()
    before = tree_digest(world.project / "apm_modules")
    project_before = tree_digest(world.project)

    refused = world.apm("prune", expect=None)

    text = _output(refused)
    assert refused.returncode == 1, text
    assert "Nothing was changed" in text and "_local/f stays" in text, text
    assert (world.project / "apm.lock.yaml").read_bytes() == lock_bytes
    assert tree_digest(world.project / "apm_modules") == before
    assert tree_digest(world.project) == project_before
    assert copy.is_symlink() and other.is_dir()


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions as non-root"
)
def test_a_failed_lock_write_moves_the_rekeyed_copy_back(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The re-key commits with the lock or not at all: a failed write restores the copy (#5435).

    Orphan directories prune already removed stay removed, as prune's partial-
    failure contract says; the re-keyed survivor's copy returns to its path and
    the lockfile is unchanged.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    copy = _promoted_chain(world)
    lock = world.project / "apm.lock.yaml"
    lock_bytes = lock.read_bytes()
    copy_files = {
        p.relative_to(copy).as_posix(): p.read_bytes() for p in copy.rglob("*") if p.is_file()
    }
    lock.chmod(0o444)
    world.project.chmod(0o555)
    try:
        failed = world.apm("prune", expect=None)
    finally:
        world.project.chmod(0o755)
        lock.chmod(0o644)

    text = _output(failed)
    assert failed.returncode != 0, text
    assert "Failed to update apm.lock.yaml" in text, text
    assert lock.read_bytes() == lock_bytes
    assert {
        p.relative_to(copy).as_posix(): p.read_bytes() for p in copy.rglob("*") if p.is_file()
    } == copy_files
    assert not (world.project / "apm_modules" / "_local" / "f").exists()


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions as non-root"
)
def test_a_failed_rekey_move_names_what_prune_already_removed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A re-key move that fails after the orphans went is reported as it is (#5435, I7).

    Prune removes d and e, then cannot move f's copy out of its read-only
    bucket. The move is undone and the lockfile is not written, but d and e
    are gone: the error names them and never claims every file is kept. The
    printed remedy then finishes the prune.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    copy = _promoted_chain(world)
    modules = world.project / "apm_modules"
    lock = world.project / "apm.lock.yaml"
    lock_bytes = lock.read_bytes()
    removed = sorted(
        p.parent.relative_to(modules).as_posix()
        for p in modules.rglob("apm.yml")
        if p.parent.name in ("d", "e")
    )
    copy.parent.chmod(0o555)
    try:
        failed = world.apm("prune", expect=None)
    finally:
        copy.parent.chmod(0o755)

    text = _output(failed)
    assert failed.returncode == 1, text
    assert "every file is kept" not in text, text
    assert "apm.lock.yaml was not changed" in text, text
    assert f"Package directories already removed: {', '.join(removed)}." in text, text
    assert lock.read_bytes() == lock_bytes
    assert (copy / "apm.yml").is_file() and not (modules / "_local" / "f").exists()
    assert not any((modules / path).exists() for path in removed)
    assert "Run 'apm prune' to finish the filesystem cleanup, then run 'apm audit'" in text, text

    finished = _output(world.apm("prune"))
    assert set(_rows(world)) == {"_local/f"}, (finished, sorted(_rows(world)))
    assert (modules / "_local" / "f" / "apm.yml").is_file() and not copy.exists()
    assert (world.project / _F_SKILL / "SKILL.md").is_file()
    audited = world.apm("audit", expect=None)
    assert audited.returncode == 0, _output(audited)


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_a_blocked_rekey_leaves_an_unrelated_promotion_standing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A re-key a child cannot follow blocks only its own chain (#5435 v4, per chain).

    h, s and x are promoted while their parents p, r and y go. c, h's child,
    is also declared at its new depth by x through c-link, so install would
    re-spell it: prune cannot prove that re-key and keeps p (fail closed,
    named). The s and x promotions are unrelated and stand, so r and y go.
    Before, one blocked chain kept every chain.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (
        ("c", ()),
        ("h", ("../c",)),
        ("p", ("../h",)),
        ("x", ("../c-link",)),
        ("y", ("../x",)),
        ("s", ()),
        ("r", ("../s",)),
    ):
        _skill_package(vendor / name, name, deps)
    _link_dir(vendor / "c-link", vendor / "c")
    _manifest(world, ["./vendor/p", "./vendor/y", "./vendor/r"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    before = _rows(world)
    _manifest(world, ["./vendor/h", "./vendor/x", "./vendor/s"])

    pruned = _output(world.apm("prune"))

    rows = _rows(world)
    assert "Retained _local/p: _local/h still resolves through it" in pruned, pruned
    assert "Retained _local/r" not in pruned and "Retained _local/y" not in pruned, pruned
    assert set(rows) == {"_local/p", "_local/h", "_local/c", "_local/s", "_local/x"}, sorted(rows)
    assert rows["_local/h"] == before["_local/h"] and rows["_local/c"] == before["_local/c"]
    assert (
        rows["_local/s"].get("resolved_by") is None and rows["_local/x"].get("resolved_by") is None
    )
    for gone in ("r", "y"):
        assert not (world.project / f".claude/skills/{gone}-skill").exists(), pruned
    for kept in ("p", "h", "c", "s", "x"):
        assert (world.project / f".claude/skills/{kept}-skill/SKILL.md").is_file(), kept
    lock_bytes = (world.project / "apm.lock.yaml").read_bytes()
    world.apm("prune")
    assert (world.project / "apm.lock.yaml").read_bytes() == lock_bytes
    # h's fail-closed chain is visible to --frozen; its printed remedy records h.
    frozen = _output(world.apm("install", "--frozen", expect=1))
    assert "./vendor/h is declared in apm.yml but missing from apm.lock.yaml" in frozen, frozen
    assert "Run 'apm install --no-frozen'" in frozen, frozen
    world.apm("install", "--no-frozen")
    assert _rows(world)["_local/h"].get("resolved_by") is None


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_a_blocked_chains_descendants_never_veto_an_unrelated_promotion(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6875 (Copilot on #6900): x's draw leaves c to h's blocked chain, and with it
    everything only c reaches. c declares d through d-link while a surviving t -> z
    branch records d under z: that spelling is h's chain to settle, never a veto of
    x's promotion. h stays blocked (p kept); x and s are promoted, so y and r go."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (
        ("d", ()),
        ("c", ("../d-link",)),
        ("h", ("../c",)),
        ("p", ("../h",)),
        ("x", ("../c-link",)),
        ("y", ("../x",)),
        ("s", ()),
        ("r", ("../s",)),
        ("z", ("../d",)),
        ("t", ("../z",)),
    ):
        _skill_package(vendor / name, name, deps)
    _link_dir(vendor / "c-link", vendor / "c")
    _link_dir(vendor / "d-link", vendor / "d")
    _manifest(world, ["./vendor/p", "./vendor/y", "./vendor/r", "./vendor/t"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    assert _rows(world)["_local/d"]["resolved_by"] == "_local/z"
    _manifest(world, ["./vendor/h", "./vendor/x", "./vendor/s", "./vendor/t"])

    result = world.apm("prune")
    pruned = _output(result)
    assert result.returncode == 0, pruned

    rows = _rows(world)
    assert "Retained _local/p: _local/h still resolves through it" in pruned, pruned
    assert "Retained _local/y" not in pruned and "Retained _local/r" not in pruned, pruned
    assert "_local/y" not in rows and "_local/r" not in rows, sorted(rows)
    assert rows["_local/x"].get("resolved_by") is None, rows["_local/x"]
    assert rows["_local/s"].get("resolved_by") is None, rows["_local/s"]


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_a_row_an_already_direct_parent_wins_is_drawn_as_install_records_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6875 (Copilot on #6900): only a promotion or a blocked chain owns a row it
    wins. d is recorded under z; prune drops q, apm.yml promotes m (p stays) and a,
    already direct, now declares d too. a is d's nearest parent, as install ranks
    it, so prune records d under a, where install --no-frozen then records it too."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (
        ("d", ()),
        ("m", ("../d",)),
        ("p", ("../m",)),
        ("z", ("../d",)),
        ("a", ()),
        ("q", ()),
    ):
        _skill_package(vendor / name, name, deps)
    _manifest(world, ["./vendor/a", "./vendor/p", "./vendor/z", "./vendor/q"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    assert _rows(world)["_local/d"]["resolved_by"] == "_local/z"
    _skill_package(vendor / "a", "a", ("../d",))
    _manifest(world, ["./vendor/a", "./vendor/p", "./vendor/z", "./vendor/m"])

    result = world.apm("prune")
    pruned = _output(result)
    assert result.returncode == 0, pruned

    rows = _rows(world)
    assert "_local/q" not in rows, (pruned, sorted(rows))
    assert rows["_local/d"]["resolved_by"] == "_local/a", (pruned, rows["_local/d"])
    recorded = (rows["_local/d"]["resolved_by"], rows["_local/d"]["depth"])
    # a's own content changed (it now declares d), so only --no-frozen re-resolves.
    world.apm("install", "--no-frozen")
    after = _rows(world)["_local/d"]
    assert (after["resolved_by"], after["depth"]) == recorded, after


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_a_nested_promotion_is_validated_as_its_own_draw(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6875 (Copilot on #6900): p -> h -> x -> c-link while t -> z -> c records c under
    z. apm.yml replaces p with h and x, so both would be promoted, and x's draw meets c
    through its c-link spelling, which prune cannot re-spell as install would (c-link
    under x, depth 2). x's promotion is validated on its own even though its parent h is
    re-keyed too, so the chain fails closed and is named; prune never records c under z
    beside two promotions."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (
        ("c", ()),
        ("x", ("../c-link",)),
        ("h", ("../x",)),
        ("p", ("../h",)),
        ("z", ("../c",)),
        ("t", ("../z",)),
    ):
        _skill_package(vendor / name, name, deps)
    _link_dir(vendor / "c-link", vendor / "c")
    _manifest(world, ["./vendor/p", "./vendor/t"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    assert _row_named(world, "c")[1]["resolved_by"] == "_local/z", sorted(_rows(world))
    _manifest(world, ["./vendor/h", "./vendor/x", "./vendor/t"])

    before = (world.project / "apm.lock.yaml").read_bytes()

    result = world.apm("prune")
    pruned = _output(result)
    assert result.returncode == 0, pruned

    assert "Retained _local/p: _local/h still resolves through it" in pruned, pruned
    assert (world.project / "apm.lock.yaml").read_bytes() == before, pruned


def _dangling_parents(world: ReplayWorld) -> dict[str, str]:
    """Rows whose declaring_parent is no row's canonical lock key (get_unique_key()).

    An anchored row's only key is ``local:<anchored_local_path>``: its relative
    local_path (e.g. ``../p2-link``) names no row, so it counts as dangling.
    """
    lock = LockFile.read(world.project / "apm.lock.yaml")
    keys = {dep.get_unique_key() for dep in lock.dependencies.values()}
    return {
        dep.name: dep.declaring_parent
        for dep in lock.dependencies.values()
        if dep.declaring_parent and dep.declaring_parent not in keys
    }


def _shared_manifest(world: ReplayWorld, prod: list[str]) -> None:
    """apm.yml with *prod* as dependencies and ./vendor/p0 as the dev dependency."""
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": prod},
            "devDependencies": {"apm": ["./vendor/p0"]},
        },
        world.project / "apm.yml",
    )


def test_prune_records_the_surviving_declarer_of_a_shared_local_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7048 (#7151, req-mf-016 (h) writer): dev p0 and p1 both declare p2, and p1 reaches
    it through an alias, so install records p2 under p1. When ``apm prune`` removes p1,
    the written lock names the surviving declarer ./vendor/p0: every declaring_parent
    names a row of the lock, only p1's row and files change, install --frozen and
    audit --ci accept the pruned lock, and a repeated install changes no byte (I2). Graph of the generated-graph seed 1423614487, on the installed CLI."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for name, deps in (
        ("p3", ()),
        ("p4", ()),
        ("p2", ("../../vendor/p3", "../p4-link")),
        ("p0", ("../../vendor/p4", "../p2")),
        ("p1", ("../../vendor/p3", "../p2-link")),
    ):
        _skill_package(vendor / name, name, deps)
    for name in ("p2", "p4"):
        _link_dir(vendor / f"{name}-link", vendor / name)
    _shared_manifest(world, ["./vendor/p1"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    assert _row_named(world, "p2")[1]["declaring_parent"] == "./vendor/p1", _rows(world)
    _shared_manifest(world, [])
    _skill_package(vendor / "p1", "p1", ("../p2-link",))
    before = tree_digest(world.project)

    pruned = _output(world.apm("prune"))

    assert "Removed _local/p1" in pruned and pruned.count("Removed _local/") == 1, pruned
    rows = _rows(world)
    assert {row["name"] for row in rows.values()} == {"p0", "p2", "p3", "p4"}, sorted(rows)
    assert _dangling_parents(world) == {}, rows
    assert _row_named(world, "p2")[1]["declaring_parent"] == "./vendor/p0", rows
    after = tree_digest(world.project)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    assert (
        changed
        <= {
            "apm.lock.yaml",
            ".claude/skills/p1-skill/SKILL.md",
            ".gitattributes",
        }
        and {"apm.lock.yaml", ".claude/skills/p1-skill/SKILL.md"} <= changed
    ), sorted(changed)
    # A second prune and install --frozen keep the pruned lock; the first unfrozen
    # install re-records p2 by its own spelling (as the seed cell pins), and a repeat
    # of it changes no byte (I2). --no-frozen: under CI an unflagged install with a
    # lock defaults to --frozen and would only replay the pruned lock.
    _assert_prune_converged(world, no_frozen=False)
    world.apm("audit", "--ci")  # policy on
    world.apm("install", "--no-frozen")
    settled = tree_digest(world.project)
    world.apm("install", "--no-frozen")
    assert tree_digest(world.project) == settled
    assert _dangling_parents(world) == {}, _rows(world)
