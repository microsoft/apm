"""Uninstall keeps a still-needed LOCAL dependency by re-anchoring it (#4889).

PROMISE: P-INV-I3 -- after ``apm uninstall ./vendor/e``, where a surviving
package still declares ``e``, ``e`` stays installed under the identity
``apm install --no-frozen`` records for it (its lock row, ledger owners and
deployment receipts are re-keyed), so ``apm install --frozen`` passes and
later removals keep deletion evidence (source: #4889 scope record).
CELL: OP=uninstall SRC=local PRIM=skill SCOPE=project LOCK=consistent
GRAPH=direct-also-transitive | refusals: forged receipt, offline-unreadable graph

Resolution is the offline reachability walk; a re-anchor never fetches and
an incomplete walk, or a receipt APM cannot prove, refuses before any write.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import (
    NO_POLICY,
    ReplayWorld,
    apm_package,
    lock_bytes,
    tree_digest,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I3", "P-INV-I1", "P-INV-I2"),
]


def write(path: Path, text: str) -> None:
    """UTF-8, so a re-anchored path may be non-ASCII."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _skill_package(root: Path, name: str, deps: tuple[str, ...] = (), body: str = "") -> None:
    manifest = f"name: {name}\nversion: 1.0.0\n"
    if deps:
        manifest += "dependencies:\n  apm:\n" + "".join(f"    - {dep}\n" for dep in deps)
    write(root / "apm.yml", manifest)
    write(
        root / f".apm/skills/{name}-skill/SKILL.md",
        f"---\nname: {name}-skill\ndescription: Skill of {name}\n---\n# {name}{body}\n",
    )


def _manifest(world: ReplayWorld, direct: list, dev: list) -> None:
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": direct},
            "devDependencies": {"apm": dev},
        },
        world.project / "apm.yml",
    )


def _local_world(tmp_path: Path, apm_binary_path: Path, e_dir: str = "e") -> ReplayWorld:
    """Graph local e -> f, dev d -> e, dev a -> f, with e declared direct (#4889)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "f", "f")
    _skill_package(vendor / e_dir, "e", ("../f",))
    _skill_package(vendor / "d", "d", (f"../{e_dir}",))
    _skill_package(vendor / "a", "a", ("../f",))
    _manifest(world, [f"./vendor/{e_dir}"], ["./vendor/d", "./vendor/a"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    return world


def _receipts(world: ReplayWorld) -> dict[str, bytes]:
    directory = world.isolated.home / ".apm" / "deployment-receipts"
    return {path.name: path.read_bytes() for path in sorted(directory.glob("*.json"))}


def _rows(world: ReplayWorld) -> dict[str, dict]:
    lock = load_yaml(world.project / "apm.lock.yaml")
    return {row["repo_url"]: row for row in lock["dependencies"]}


def _assert_reanchored_like_a_full_install(world: ReplayWorld) -> None:
    """Done-when 1: frozen passes; a REAL --no-frozen rewrites neither lock nor receipts."""
    world.apm("install", "--frozen")
    lock, receipts = lock_bytes(world.project), _receipts(world)
    world.apm("install", "--no-frozen")
    assert lock_bytes(world.project) == lock
    assert _receipts(world) == receipts


def _assert_refused_before_any_write(world: ReplayWorld, *expected: str) -> None:
    before, receipts = tree_digest(world.project), _receipts(world)
    refused = world.apm("uninstall", "./vendor/e", expect=1)
    output = " ".join((refused.stdout + refused.stderr).split())
    for text in expected:
        assert text in output, output
    assert "apm.yml and apm.lock.yaml were not changed" in output, output
    assert "Traceback" not in output, output
    assert tree_digest(world.project) == before
    assert _receipts(world) == receipts


def test_uninstall_reanchors_a_still_needed_local_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889 cell 1: e stays under d's declaration; frozen passes, no-frozen rewrites nothing."""
    world = _local_world(tmp_path, apm_binary_path)

    result = world.apm("uninstall", "./vendor/e")

    output = " ".join((result.stdout + result.stderr).split())
    assert "./vendor/e stays installed because" in output, output
    row = _rows(world)["_local/e"]
    assert (row["local_path"], row["declaring_parent"], row["anchored_local_path"]) == (
        "../e",
        "./vendor/d",
        "vendor/e",
    )
    assert row.get("is_dev") is True
    assert (world.project / ".claude/skills/e-skill/SKILL.md").is_file()
    _assert_reanchored_like_a_full_install(world)
    world.audit_clean()


def test_later_uninstall_and_prune_of_the_reanchored_package_keep_deletion_evidence(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889 cell 2: removing d later deletes e's proven files and keeps an edited one."""
    world = _local_world(tmp_path, apm_binary_path)
    world.apm("uninstall", "./vendor/e")
    edited = world.project / ".claude/skills/e-skill/SKILL.md"
    edited.write_text(edited.read_text(encoding="utf-8") + "\nmine\n", encoding="utf-8")

    before = tree_digest(world.project)

    # The edit is evidence that APM did not write those bytes: the removal
    # refuses, names the file and changes nothing (#3701).
    refused = world.apm("uninstall", "./vendor/d", expect=1)

    output = " ".join((refused.stdout + refused.stderr).split())
    assert ".claude/skills/e-skill/SKILL.md: edited since APM deployed it" in output, output
    assert tree_digest(world.project) == before
    # Once the edit is moved aside, the proven files go with the package.
    edited.unlink()
    world.apm("uninstall", "./vendor/d")
    assert "_local/e" not in _rows(world)
    assert not (world.project / ".claude/skills/d-skill").exists()

    # Prune removes the re-anchored package once nothing declares it, with the
    # files its receipts prove; f stays because a still needs it (#4989).
    other = _local_world(tmp_path / "prune", apm_binary_path)
    other.apm("uninstall", "./vendor/e")
    _manifest(other, [], ["./vendor/a"])
    pruned = other.apm("prune")
    assert "Removed _local/d" in pruned.stdout + pruned.stderr
    assert not (other.project / ".claude/skills/d-skill").exists()
    assert not (other.project / ".claude/skills/e-skill").exists()
    rows = _rows(other)
    assert "_local/e" not in rows
    assert "_local/f" in rows
    assert (other.project / ".claude/skills/f-skill/SKILL.md").is_file()


def test_a_forged_receipt_binding_refuses_the_reanchor(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889 cell 3: a receipt bound to another owner refuses before any write (I7)."""
    world = _local_world(tmp_path, apm_binary_path)
    directory = world.isolated.home / ".apm" / "deployment-receipts"
    (receipt,) = [
        path for path in directory.glob("*.json") if "e-skill" in path.read_text(encoding="utf-8")
    ]
    data = json.loads(receipt.read_text(encoding="utf-8"))
    for key, binding in data["bindings"].items():
        if "e-skill" in key:
            binding[0] = "./vendor/x"
    receipt.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    _assert_refused_before_any_write(world, "APM cannot prove it wrote", "e-skill")


def test_a_reanchor_that_would_need_the_network_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889 cell 4: a survivor's remote dependency missing offline refuses; nothing changes."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    world.publish("r", lambda root, name: _skill_package(root, name))
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / "d", "d", ("../e", "test/r"))
    _manifest(world, ["./vendor/e"], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    shutil.rmtree(world.project / "apm_modules" / "test" / "r")

    _assert_refused_before_any_write(world, "could not all be read offline", "never fetches")


def test_an_edit_made_before_reanchoring_is_still_reported(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889 cell 6: re-keying keeps edit evidence; audit still reports the edited file."""
    world = _local_world(tmp_path, apm_binary_path)
    edited = world.project / ".claude/skills/e-skill/SKILL.md"
    edited.write_text(edited.read_text(encoding="utf-8") + "\nmine\n", encoding="utf-8")

    world.apm("uninstall", "./vendor/e")

    assert edited.read_text(encoding="utf-8").endswith("mine\n")
    audit = world.apm("audit", "--ci", "--no-policy", "--no-fail-fast", expect=None)
    output = " ".join((audit.stdout + audit.stderr).split())
    assert ".claude/skills/e-skill/SKILL.md [local:vendor/e]" in output, output


def test_reanchoring_carries_the_receipt_hash_history(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889 cell 7: the owner rename never forgets a receipt's earlier hashes (#4428)."""
    world = _local_world(tmp_path, apm_binary_path)
    _skill_package(world.project / "vendor" / "e", "e", ("../f",), body=" v2")
    world.apm("install")

    def history() -> dict:
        merged: dict = {}
        for raw in _receipts(world).values():
            merged.update(json.loads(raw).get("history") or {})
        return {key: value for key, value in merged.items() if "e-skill" in key}

    before = history()
    assert before, "the rewrite recorded no receipt history"

    result = world.apm("uninstall", "./vendor/e")

    assert "./vendor/e stays installed because" in result.stdout + result.stderr
    assert _rows(world)["_local/e"]["declaring_parent"] == "./vendor/d"
    assert history() == before


@pytest.mark.parametrize("e_dir", ["my e", "caf\u00e9-e", "E-Pkg", "cafe\u0301-e"])
def test_reanchor_keeps_whitespace_case_and_unicode_local_paths(
    tmp_path: Path, apm_binary_path: Path, e_dir: str
) -> None:
    """#4889 cells 8a/8d: whitespace, non-ASCII, mixed-case and NFD paths keep one identity."""
    world = _local_world(tmp_path, apm_binary_path, e_dir=e_dir)
    world.apm("uninstall", f"./vendor/{e_dir}")
    _assert_reanchored_like_a_full_install(world)


def test_reanchor_refuses_when_the_kept_package_directory_is_gone(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889 cell 8b: a missing local target never falls back to a parent directory."""
    world = _local_world(tmp_path, apm_binary_path)
    shutil.rmtree(world.project / "vendor" / "f")

    _assert_refused_before_any_write(world, "could not all be read offline")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_reanchor_through_a_symlinked_local_directory(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889 cell 8c: a symlinked dependency directory keeps the identity install records."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    outside = world.isolated.work_root / "outside-e"
    _skill_package(outside, "e")
    vendor = world.project / "vendor"
    vendor.mkdir()
    os.symlink(outside, vendor / "e", target_is_directory=True)
    _skill_package(vendor / "d", "d", ("../e",))
    _manifest(world, ["./vendor/e"], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")

    world.apm("uninstall", "./vendor/e")

    _assert_reanchored_like_a_full_install(world)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_reanchor_refuses_a_symlink_loop(tmp_path: Path, apm_binary_path: Path) -> None:
    """#4889 cell 8c: a looping dependency directory refuses cleanly, never hangs or crashes."""
    world = _local_world(tmp_path, apm_binary_path)
    loop = world.project / "vendor" / "f"
    shutil.rmtree(loop)
    os.symlink(loop, loop, target_is_directory=True)

    _assert_refused_before_any_write(world, "could not all be read offline")


def test_reanchor_of_a_dependency_outside_the_project(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889 cell 8e: ``..`` and absolute local paths re-anchor to the identity install records."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    shared = world.isolated.work_root / "shared"
    _skill_package(shared / "e", "e")
    _skill_package(world.project / "vendor" / "d", "d", (str(shared / "e"),))
    _manifest(world, ["../shared/e"], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")

    world.apm("uninstall", "../shared/e")

    _assert_reanchored_like_a_full_install(world)


_REPLACEMENTS_SCHEMA = (
    "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"
)


def test_reanchor_rekeys_replacement_request_parents(tmp_path: Path, apm_binary_path: Path) -> None:
    """#4889 cell 5: e's edge into a replaced package names e's new key (req-rpl-003)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "r", "r")
    _skill_package(vendor / "e", "e", ("test/r",))
    _skill_package(vendor / "d", "d", ("../e",))
    dump_yaml(
        {
            "$schema": _REPLACEMENTS_SCHEMA,
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["./vendor/e"]},
            "devDependencies": {"apm": ["./vendor/d"]},
            "replace": [
                {"for": {"git": "https://github.com/test/r"}, "with": {"path": "./vendor/r"}}
            ],
        },
        world.project / "apm.yml",
    )
    (world.project / ".claude").mkdir()
    world.apm("install")

    world.apm("uninstall", "./vendor/e")

    lock = load_yaml(world.project / "apm.lock.yaml")
    parents = [
        request["parent"]
        for row in lock["dependencies"]
        for request in (row.get("replacement") or {}).get("requests") or []
    ]
    assert parents == ["local:vendor/e"], lock
    _assert_reanchored_like_a_full_install(world)


@pytest.mark.windows_compat
def test_reanchor_with_a_case_variant_parent_spelling(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889 cell 8d: on a case-insensitive filesystem d's ``../e-pkg`` is root's ``E-Pkg``."""
    probe = tmp_path / "Case-Probe"
    probe.mkdir()
    if not (tmp_path / "case-probe").exists():
        pytest.skip("case-sensitive filesystem: the spellings name different directories")
    world = ReplayWorld.create(tmp_path / "w2", apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "E-Pkg", "e")
    _skill_package(vendor / "d", "d", ("../e-pkg",))
    _manifest(world, ["./vendor/E-Pkg"], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")

    world.apm("uninstall", "./vendor/E-Pkg")

    _assert_reanchored_like_a_full_install(world)


@pytest.mark.windows_compat
def test_one_lock_row_for_a_case_variant_parent_spelling_and_a_clean_reanchor(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5424: root ``./vendor/E-Pkg`` and d's ``../e-pkg`` are one directory, so one row.

    Uninstalling the root spelling re-anchors that one row; it never refuses
    because the new identity "already belongs to another entry".
    """
    if not _fs_folds_case(tmp_path):
        pytest.skip("case-sensitive filesystem: the spellings name different directories")
    world = ReplayWorld.create(tmp_path / "w", apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "E-Pkg", "e")
    _skill_package(vendor / "d", "d", ("../e-pkg",))
    _manifest(world, ["./vendor/E-Pkg"], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    assert len(_lock_rows_named(world, "e")) == 1, _lock_rows_named(world, "e")

    result = world.apm("uninstall", "./vendor/E-Pkg", expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert "already belongs to another entry" not in output, output
    assert result.returncode == 0, output
    assert len(_lock_rows_named(world, "e")) == 1, _lock_rows_named(world, "e")
    _assert_reanchored_like_a_full_install(world)


def _fs_folds_case(tmp_path: Path) -> bool:
    probe = tmp_path / "Case-Fold-Probe"
    probe.mkdir()
    return (tmp_path / "case-fold-probe").is_dir()


def _as_pre_fix_lock(world: ReplayWorld) -> None:
    """Rewrite the one-row lock as a pre-#5424 install wrote it: two rows for one directory.

    The transitive spelling ``../e-pkg`` got its own row, deployment-ledger
    owner and hashed ``_local/<slot>/e-pkg`` copy beside the root ``E-Pkg``.
    """
    import hashlib

    lock = load_yaml(world.project / "apm.lock.yaml")
    root = next(row for row in lock["dependencies"] if row["repo_url"] == "_local/E-Pkg")
    twin = {
        "repo_url": "_local/e-pkg",
        "name": "e",
        "version": "1.0.0",
        "depth": 2,
        "resolved_by": "_local/d",
        "package_type": root["package_type"],
        "deployed_files": root.pop("deployed_files"),
        "deployed_file_hashes": root.pop("deployed_file_hashes"),
        "source": "local",
        "local_path": "../e-pkg",
        "declaring_parent": "./vendor/d",
        "anchored_local_path": "vendor/e-pkg",
        "content_hash": root["content_hash"],
        "is_dev": True,
    }
    lock["dependencies"].append(twin)
    for entry in lock.get("deployments", []):
        entry["owners"] = [
            "local:vendor/e-pkg" if owner == "./vendor/E-Pkg" else owner
            for owner in entry.get("owners", [])
        ]
        if entry.get("active_owner") == "./vendor/E-Pkg":
            entry["active_owner"] = "local:vendor/e-pkg"
    dump_yaml(lock, world.project / "apm.lock.yaml")
    modules = world.project / "apm_modules" / "_local"
    slot = hashlib.sha256(b"vendor/e-pkg").hexdigest()[:12]
    shutil.copytree(modules / "E-Pkg", modules / slot / "e-pkg")


@pytest.mark.windows_compat
def test_a_pre_fix_lock_with_two_rows_for_one_folded_directory_upgrades(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5424 upgrade: a lock holding two rows for one folded directory keeps working.

    ``--frozen`` accepts it with the lock bytes unchanged; a plain install
    then records one row, and ``--frozen`` passes on that lock too.
    """
    if not _fs_folds_case(tmp_path):
        pytest.skip("case-sensitive filesystem: the spellings name different directories")
    world = ReplayWorld.create(tmp_path / "w", apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "E-Pkg", "e")
    _skill_package(vendor / "d", "d", ("../e-pkg",))
    _manifest(world, ["./vendor/E-Pkg"], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _as_pre_fix_lock(world)
    pre_fix = lock_bytes(world.project)
    assert _lock_rows_named(world, "e") == ["_local/E-Pkg", "_local/e-pkg"]

    frozen = world.apm("install", "--frozen")
    assert frozen.returncode == 0, frozen.stderr
    assert lock_bytes(world.project) == pre_fix
    world.apm("install")
    assert len(_lock_rows_named(world, "e")) == 1, _lock_rows_named(world, "e")
    collapsed = lock_bytes(world.project)
    refrozen = world.apm("install", "--frozen")
    assert refrozen.returncode == 0, refrozen.stderr
    assert lock_bytes(world.project) == collapsed


def _lock_rows_named(world: ReplayWorld, name: str) -> list[str]:
    """Every lock row (not deduplicated by key) of the package *name*."""
    lock = load_yaml(world.project / "apm.lock.yaml")
    return sorted(row["repo_url"] for row in lock["dependencies"] if row.get("name") == name)


@pytest.mark.windows_compat
def test_a_pre_fix_transitive_row_spelled_another_way_stays_frozen(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5424 upgrade: a pre-fix row keyed by the declared spelling ``vendor/f-pkg``.

    The stored directory is ``F-Pkg``. ``--frozen`` accepts the lock read-only
    with its bytes unchanged; a plain install re-keys it to the stored
    spelling, and ``--frozen`` passes on that lock too.
    """
    import hashlib

    if not _fs_folds_case(tmp_path):
        pytest.skip("case-sensitive filesystem: the spellings name different directories")
    world = ReplayWorld.create(tmp_path / "w", apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "F-Pkg", "f")
    _skill_package(vendor / "d", "d", ("../f-pkg",))
    _manifest(world, [], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    lock = load_yaml(world.project / "apm.lock.yaml")
    row = next(row for row in lock["dependencies"] if row.get("name") == "f")
    assert row["anchored_local_path"] == "vendor/F-Pkg", row
    row["anchored_local_path"] = "vendor/f-pkg"
    for entry in lock.get("deployments", []):
        entry["owners"] = [
            "local:vendor/f-pkg" if owner == "local:vendor/F-Pkg" else owner
            for owner in entry.get("owners", [])
        ]
        if entry.get("active_owner") == "local:vendor/F-Pkg":
            entry["active_owner"] = "local:vendor/f-pkg"
    dump_yaml(lock, world.project / "apm.lock.yaml")
    modules = world.project / "apm_modules" / "_local"
    slot = lambda anchor: hashlib.sha256(anchor.encode()).hexdigest()[:12]  # noqa: E731
    shutil.move(modules / slot("vendor/F-Pkg"), modules / slot("vendor/f-pkg"))
    pre_fix = lock_bytes(world.project)

    frozen = world.apm("install", "--frozen")
    assert frozen.returncode == 0, frozen.stderr
    assert lock_bytes(world.project) == pre_fix
    world.apm("install")
    rekeyed = _row_named_f(world)
    assert rekeyed["anchored_local_path"] == "vendor/F-Pkg", rekeyed
    collapsed = lock_bytes(world.project)
    refrozen = world.apm("install", "--frozen")
    assert refrozen.returncode == 0, refrozen.stderr
    assert lock_bytes(world.project) == collapsed


def _row_named_f(world: ReplayWorld) -> dict:
    lock = load_yaml(world.project / "apm.lock.yaml")
    return next(row for row in lock["dependencies"] if row.get("name") == "f")


@pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs POSIX permissions enforced for a non-root user",
)
def test_a_failed_receipt_rename_rolls_the_uninstall_back(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: one transaction -- receipts that cannot move restore apm.yml and the lock."""
    world = _local_world(tmp_path, apm_binary_path)
    directory = world.isolated.home / ".apm" / "deployment-receipts"
    manifest, lock, receipts = (
        (world.project / "apm.yml").read_bytes(),
        lock_bytes(world.project),
        _receipts(world),
    )
    directory.chmod(0o500)
    try:
        result = world.apm("uninstall", "./vendor/e", expect=1)
    finally:
        directory.chmod(0o700)

    output = " ".join((result.stdout + result.stderr).split())
    assert "apm.yml and apm.lock.yaml were restored" in output, output
    assert (world.project / "apm.yml").read_bytes() == manifest
    assert lock_bytes(world.project) == lock
    assert _receipts(world) == receipts
    world.apm("install", "--frozen")


def _graph(tmp_path: Path, apm_binary_path: Path, packages, dev: list[str]) -> ReplayWorld:
    """Local ``(name, deps)`` packages under vendor/, e direct, *dev* as devDependencies."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    for name, deps in packages:
        _skill_package(world.project / "vendor" / name, name, deps)
    _manifest(world, ["./vendor/e"], dev)
    (world.project / ".claude").mkdir()
    world.apm("install")
    return world


def test_reanchor_records_the_lowest_key_parents_declaring_edge(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889, #5386: z then a both declare ../e; install records a for both fields.

    Before #5386 install kept z's (first) edge while resolved_by named a.
    """
    world = _graph(
        tmp_path,
        apm_binary_path,
        (("e", ()), ("z", ("../e",)), ("a", ("../e",))),
        ["./vendor/z", "./vendor/a"],
    )
    world.apm("uninstall", "./vendor/e")
    row = _rows(world)["_local/e"]
    assert (row["declaring_parent"], row["resolved_by"]) == ("./vendor/a", "_local/a")
    _assert_reanchored_like_a_full_install(world)


def test_reanchor_ranks_an_equal_depth_diamond_by_the_new_keys(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889, #5386: d -> e -> f and b -> a -> f; once e is transitive, a's key ranks first,
    and f records a's edge for declaring_parent too."""
    world = _graph(
        tmp_path,
        apm_binary_path,
        (("f", ()), ("e", ("../f",)), ("a", ("../f",)), ("d", ("../e",)), ("b", ("../a",))),
        ["./vendor/d", "./vendor/b"],
    )
    world.apm("uninstall", "./vendor/e")
    row = _rows(world)["_local/f"]
    # #5386: the declaring edge is a's too, not e's (met first through d).
    assert (row["resolved_by"], row["declaring_parent"]) == ("_local/a", "local:vendor/a")
    _assert_reanchored_like_a_full_install(world)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_reanchor_refuses_an_alias_spelling_that_installs_elsewhere(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: d declares ../e-link (a symlink to e); install would record _local/e-link."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    os.symlink("e", vendor / "e-link", target_is_directory=True)
    _skill_package(vendor / "d", "d", ("../e-link",))
    _manifest(world, ["./vendor/e"], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")

    _assert_refused_before_any_write(world, "declares it as _local/e-link")


def test_a_reanchor_mixed_with_another_removal_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: a re-anchor rolls back only apm.yml and the lock, so it never runs with a deletion."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / "r", "r")
    _skill_package(vendor / "d", "d", ("../e",))
    _manifest(world, ["./vendor/e", "./vendor/r"], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    before, receipts = tree_digest(world.project), _receipts(world)

    refused = world.apm("uninstall", "./vendor/e", "./vendor/r", expect=1)

    output = " ".join((refused.stdout + refused.stderr).split())
    assert "uninstall ./vendor/r in a separate command" in output, output
    assert tree_digest(world.project) == before
    assert _receipts(world) == receipts
    world.apm("uninstall", "./vendor/r")
    world.apm("uninstall", "./vendor/e")
    _assert_reanchored_like_a_full_install(world)


def test_a_local_removal_without_apm_modules_refuses_when_a_local_survivor_could_need_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: with apm_modules/ gone the still-needed split cannot run; refuse before writes."""
    world = _local_world(tmp_path, apm_binary_path)
    shutil.rmtree(world.project / "apm_modules")

    _assert_refused_before_any_write(world, "apm_modules/ is missing")


def test_a_reanchor_whose_survivor_selects_fewer_skills_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: a narrower surviving selection would delete deployed skills; refuse first."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    write(
        vendor / "e/.apm/skills/extra-skill/SKILL.md",
        "---\nname: extra-skill\ndescription: x\n---\n# x\n",
    )
    write(
        vendor / "d/apm.yml",
        "name: d\nversion: 1.0.0\ndependencies:\n  apm:\n"
        "    - path: ../e\n      skills: [e-skill]\n",
    )
    write(
        vendor / "d/.apm/skills/d-skill/SKILL.md", "---\nname: d-skill\ndescription: d\n---\n# d\n"
    )
    _manifest(world, ["./vendor/e"], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    assert (world.project / ".claude/skills/extra-skill/SKILL.md").is_file()

    _assert_refused_before_any_write(world, "select fewer skills or targets of ./vendor/e")


def test_a_reanchor_under_another_alias_refuses(tmp_path: Path, apm_binary_path: Path) -> None:
    """#4889: a surviving declaration with another alias installs elsewhere; refuse first."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    write(
        vendor / "d/apm.yml",
        "name: d\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ../e\n      alias: new-e\n",
    )
    write(
        vendor / "d/.apm/skills/d-skill/SKILL.md", "---\nname: d-skill\ndescription: d\n---\n# d\n"
    )
    _manifest(world, ["./vendor/e"], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")

    _assert_refused_before_any_write(world, "under another name (new-e)")


@pytest.mark.parametrize("receipt", ["forged", "missing"])
def test_a_file_claim_without_a_lock_hash_still_needs_its_receipt(
    tmp_path: Path, apm_binary_path: Path, receipt: str
) -> None:
    """#4889: a null lock hash never exempts a file; a forged or missing receipt refuses."""
    world = _local_world(tmp_path, apm_binary_path)
    claim = ".claude/skills/e-skill/SKILL.md"
    lock_path = world.project / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    for row in lock["dependencies"]:
        (row.get("deployed_file_hashes") or {}).pop(claim, None)
    for record in lock.get("deployments") or []:
        if record["value"] == claim:
            record["content_hash"] = None
    dump_yaml(lock, lock_path)
    directory = world.isolated.home / ".apm" / "deployment-receipts"
    (path,) = [p for p in directory.glob("*.json") if claim in p.read_text(encoding="utf-8")]
    data = json.loads(path.read_text(encoding="utf-8"))
    (key,) = [key for key in data["bindings"] if key.endswith(claim)]
    if receipt == "forged":
        data["bindings"][key][0] = "./vendor/x"
    else:
        for section in ("bindings", "destinations", "history"):
            (data.get(section) or {}).pop(key, None)
        data["records"] = [r for r in data["records"] if r["value"] != claim]
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    _assert_refused_before_any_write(world, "APM cannot prove it wrote", claim)


def test_a_reparented_replacement_request_takes_the_new_dev_status(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: e -> f -> replaced r, dev d -> e; once e is not direct, f's request is dev."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "r", "r")
    _skill_package(vendor / "f", "f", ("test/r",))
    _skill_package(vendor / "e", "e", ("../f",))
    _skill_package(vendor / "d", "d", ("../e",))
    dump_yaml(
        {
            "$schema": _REPLACEMENTS_SCHEMA,
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["./vendor/e"]},
            "devDependencies": {"apm": ["./vendor/d"]},
            "replace": [
                {"for": {"git": "https://github.com/test/r"}, "with": {"path": "./vendor/r"}}
            ],
        },
        world.project / "apm.yml",
    )
    (world.project / ".claude").mkdir()
    world.apm("install")

    world.apm("uninstall", "./vendor/e")

    lock = load_yaml(world.project / "apm.lock.yaml")
    requests = [
        request
        for row in lock["dependencies"]
        for request in (row.get("replacement") or {}).get("requests") or []
    ]
    assert [request["dev"] for request in requests] == [True], lock
    _assert_reanchored_like_a_full_install(world)


def test_a_stale_receipt_outside_the_owner_transition_is_untouched(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: only receipts the validated rename covers move; a stale one keeps its bytes."""
    world = _local_world(tmp_path, apm_binary_path)
    directory = world.isolated.home / ".apm" / "deployment-receipts"
    (path,) = [p for p in directory.glob("*.json") if "f-skill" in p.read_text(encoding="utf-8")]
    data = json.loads(path.read_text(encoding="utf-8"))
    (key,) = [key for key in data["bindings"] if key.endswith(".claude/skills/f-skill/SKILL.md")]
    for record in data["records"]:
        if record["value"] == ".claude/skills/f-skill/SKILL.md":
            record["owners"], record["active_owner"] = ["./vendor/e"], "./vendor/e"
    data["bindings"][key][0] = "./vendor/e"
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    stale = (data["bindings"][key], data["destinations"][key])

    world.apm("uninstall", "./vendor/e")

    after = json.loads(path.read_text(encoding="utf-8"))
    assert (after["bindings"][key], after["destinations"][key]) == stale
    (record,) = [r for r in after["records"] if r["value"] == ".claude/skills/f-skill/SKILL.md"]
    assert record["active_owner"] == "./vendor/e"


def test_without_apm_modules_an_unreached_local_removal_still_runs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: the offline refusal needs a surviving local source that reaches the package."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / "x", "x")
    _manifest(world, ["./vendor/e", "./vendor/x"], [])
    (world.project / ".claude").mkdir()
    world.apm("install")
    shutil.rmtree(world.project / "apm_modules")

    preview = world.apm("uninstall", "./vendor/e", "--dry-run")
    result = world.apm("uninstall", "./vendor/e")

    assert "apm_modules/ is missing" not in preview.stdout + preview.stderr
    assert "_local/e" not in _rows(world)
    assert "Removed ./vendor/e" in result.stdout + result.stderr


def test_without_apm_modules_a_replace_rule_only_in_apm_yml_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5031: a replace rule the lock does not yet record still makes the offline walk unproven.

    The same unreached removal that runs above refuses once apm.yml carries a
    ``replace`` block, as a lockfile-recorded rule already does.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / "x", "x")
    _manifest(world, ["./vendor/e", "./vendor/x"], [])
    (world.project / ".claude").mkdir()
    world.apm("install")
    manifest = load_yaml(world.project / "apm.yml")
    manifest["$schema"] = _REPLACEMENTS_SCHEMA
    manifest["replace"] = [
        {"for": {"git": "https://github.com/test/r"}, "with": {"path": "./vendor/e"}}
    ]
    dump_yaml(manifest, world.project / "apm.yml")
    assert "replacements" not in load_yaml(world.project / "apm.lock.yaml")
    shutil.rmtree(world.project / "apm_modules")

    _assert_refused_before_any_write(world, "apm_modules/ is missing")
    assert "_local/e" in _rows(world)


def test_without_apm_modules_an_unreadable_survivor_source_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: a survivor directory that is not a leaf and has no manifest proves nothing."""
    world = _local_world(tmp_path, apm_binary_path)
    shutil.rmtree(world.project / "apm_modules")
    (world.project / "vendor" / "d" / "apm.yml").unlink()

    _assert_refused_before_any_write(world, "apm_modules/ is missing")


def test_without_apm_modules_a_survivor_replaced_by_a_plain_file_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4989: a survivor directory replaced by a file install rejects proves nothing."""
    world = _local_world(tmp_path, apm_binary_path)
    shutil.rmtree(world.project / "apm_modules")
    survivor = world.project / "vendor" / "d"
    shutil.rmtree(survivor)
    survivor.write_text("not a package\n", encoding="utf-8")

    _assert_refused_before_any_write(world, "apm_modules/ is missing")


@pytest.mark.windows_compat
def test_without_apm_modules_a_case_variant_survivor_edge_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: on a case-insensitive filesystem d's ../E reaches ./vendor/e by identity."""
    probe = tmp_path / "Case-Probe"
    probe.mkdir()
    if not (tmp_path / "case-probe").exists():
        pytest.skip("case-sensitive filesystem: the spellings name different directories")
    world = _local_world(tmp_path / "w2", apm_binary_path)
    _skill_package(world.project / "vendor" / "d", "d", ("../E",))
    shutil.rmtree(world.project / "apm_modules")

    _assert_refused_before_any_write(world, "apm_modules/ is missing")


def test_a_reanchor_refuses_when_a_descendant_selection_shrinks(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: any survivor whose selection shrinks would lose files; the re-anchor refuses."""
    world = _local_world(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    write(
        vendor / "f/.apm/skills/g-skill/SKILL.md", "---\nname: g-skill\ndescription: g\n---\n# g\n"
    )
    world.apm("install")
    assert (world.project / ".claude/skills/g-skill/SKILL.md").is_file()
    write(
        vendor / "e/apm.yml",
        "name: e\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ../f\n      skills: [f-skill]\n",
    )
    write(vendor / "a/apm.yml", "name: a\nversion: 1.0.0\n")

    _assert_refused_before_any_write(world, "select fewer skills or targets of")


def _modules_digest(world: ReplayWorld) -> dict[str, bytes]:
    root = world.project / "apm_modules"
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_a_reanchor_refuses_when_a_local_source_changed_since_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: re-copying an edited source cannot be rolled back; refuse before activation."""
    world = _local_world(tmp_path, apm_binary_path)
    _skill_package(world.project / "vendor" / "e", "e", ("../f",), body=" edited")
    modules = _modules_digest(world)

    _assert_refused_before_any_write(world, "changed since it was installed")
    assert _modules_digest(world) == modules


def test_without_apm_modules_a_missing_survivor_source_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: a surviving local source that is gone proves nothing; it never counts as a leaf."""
    world = _local_world(tmp_path, apm_binary_path)
    shutil.rmtree(world.project / "apm_modules")
    shutil.rmtree(world.project / "vendor" / "d")

    _assert_refused_before_any_write(world, "apm_modules/ is missing")


def _without_modules(world: ReplayWorld) -> None:
    shutil.rmtree(world.project / "apm_modules")


def test_a_dry_run_previews_the_offline_refusal_as_kept(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: same reaching shape -- the preview keeps the package; the real run refuses."""
    world = _local_world(tmp_path, apm_binary_path)
    _without_modules(world)
    before, receipts = tree_digest(world.project), _receipts(world)

    preview = world.apm("uninstall", "./vendor/e", "--dry-run")

    output = " ".join((preview.stdout + preview.stderr).split())
    assert "Dry run: Would keep ./vendor/e: apm_modules/ is missing" in output, output
    assert output.count("Would keep ./vendor/e") == 1, output
    assert "Would remove ./vendor/e" not in output, output
    assert "./vendor/e from apm.yml" not in output, output
    assert tree_digest(world.project) == before
    assert _receipts(world) == receipts
    _assert_refused_before_any_write(world, "apm_modules/ is missing")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_without_apm_modules_a_symlinked_survivor_directory_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: a survivor reached through a symlinked directory still reaches e by identity."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    outside = world.isolated.work_root / "outside-d"
    _skill_package(outside, "d", (str(vendor / "e"),))
    vendor.mkdir(exist_ok=True)
    os.symlink(outside, vendor / "d", target_is_directory=True)
    _manifest(world, ["./vendor/e"], ["./vendor/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _without_modules(world)

    _assert_refused_before_any_write(world, "apm_modules/ is missing")


def test_without_apm_modules_a_survivor_outside_the_project_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: a ``..`` survivor that declares ../proj/vendor/e reaches it."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _skill_package(world.project / "vendor" / "e", "e")
    shared = world.isolated.work_root / "shared"
    _skill_package(shared / "d", "d", (f"../../{world.project.name}/vendor/e",))
    _manifest(world, ["./vendor/e"], ["../shared/d"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _without_modules(world)

    _assert_refused_before_any_write(world, "apm_modules/ is missing")


def test_without_apm_modules_a_plugin_format_survivor_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: a Claude plugin survivor is read as install normalizes it, never as a leaf."""
    world = _local_world(tmp_path, apm_binary_path)
    _without_modules(world)
    survivor = world.project / "vendor" / "d"
    (survivor / "apm.yml").unlink()
    write(
        survivor / ".claude-plugin" / "plugin.json",
        json.dumps({"name": "d", "version": "1.0.0", "dependencies": ["../e"]}),
    )

    _assert_refused_before_any_write(world, "apm_modules/ is missing")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_without_apm_modules_an_unresolvable_removal_target_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: a removal target that cannot be resolved is unverified, never dropped."""
    world = _local_world(tmp_path, apm_binary_path)
    _without_modules(world)
    target = world.project / "vendor" / "e"
    shutil.rmtree(target)
    os.symlink(target, target, target_is_directory=True)

    before = tree_digest(world.project)
    # A later dry-run step reports the loop itself; the preview still keeps e.
    preview = world.apm("uninstall", "./vendor/e", "--dry-run", expect=None)
    text = preview.stdout + preview.stderr
    assert "Would keep ./vendor/e" in text and "Traceback" not in text, text
    assert tree_digest(world.project) == before
    _assert_refused_before_any_write(world, "apm_modules/ is missing")


def test_without_apm_modules_a_replaced_survivor_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: replace rules can make a remote survivor local; offline they cannot be proven."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / "d", "d", ("../e",))
    dump_yaml(
        {
            "$schema": _REPLACEMENTS_SCHEMA,
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["./vendor/e", "test/r"]},
            "replace": [
                {"for": {"git": "https://github.com/test/r"}, "with": {"path": "./vendor/d"}}
            ],
        },
        world.project / "apm.yml",
    )
    (world.project / ".claude").mkdir()
    world.apm("install")
    _without_modules(world)

    _assert_refused_before_any_write(world, "apm_modules/ is missing")


def test_a_hook_bearing_reanchor_refuses_and_keeps_its_hooks(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4889: merged hooks rebuild from the materialization the re-key moves; refuse first."""
    world = _local_world(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    hook = {
        "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "true"}]}]
        }
    }
    write(vendor / "e/.apm/hooks/hooks.json", json.dumps(hook))
    _manifest(world, ["./vendor/e"], ["./vendor/d", "./vendor/a"])
    manifest = load_yaml(world.project / "apm.yml")
    manifest["executables"] = {"allow": {"*": {"hooks": True}}}
    dump_yaml(manifest, world.project / "apm.yml")
    world.apm("install", expect=None)
    settings = world.project / ".claude" / "settings.json"
    hooks_before = settings.read_bytes() if settings.exists() else None

    _assert_refused_before_any_write(world, "ships hooks")
    assert (settings.read_bytes() if settings.exists() else None) == hooks_before


_SHARED_SKILL = ".claude/skills/shared/SKILL.md"


def _shared_skill_world(
    tmp_path: Path,
    apm_binary_path: Path,
    *,
    same: bool,
    e_first: bool = True,
    target: str = "claude",
    install: tuple[str, ...] = (),
    peer: str = "z",
) -> ReplayWorld:
    """e and *peer* both ship skill ``shared``; *peer* declares ``../e`` (#5048).

    Both are direct, so the last installed of the two writes ``shared``. The
    re-anchor pushes e to depth 2, where the shallower *peer* wins it (#5832):
    with the default peer z, installed after e, the writer stays z; with a
    peer that sorts before e (``c``), e writes today and the re-anchor would
    change the writer to the peer.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / peer, peer, ("../e",))
    for name, body in (("e", "E"), (peer, "E" if same else "Z")):
        write(
            vendor / name / ".apm/skills/shared/SKILL.md",
            f"---\nname: shared\ndescription: Shared skill\n---\n# {body}\n",
        )
    if e_first:
        _manifest(world, ["./vendor/e"], [f"./vendor/{peer}"])
    else:
        _manifest(world, [f"./vendor/{peer}", "./vendor/e"], [])
    manifest = load_yaml(world.project / "apm.yml")
    manifest["targets"] = [target]
    dump_yaml(manifest, world.project / "apm.yml")
    (world.project / f".{target}").mkdir()
    world.apm("install", *install)
    return world


def _legacy_plugin_world(tmp_path: Path, apm_binary_path: Path) -> ReplayWorld:
    """Local e, dev d -> e, and a direct local legacy plugin p deployed to Cursor (#5049)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / "d", "d", ("../e",))
    write(
        vendor / "p" / ".claude-plugin" / "plugin.json",
        json.dumps({"name": "p", "version": "1.0.0"}),
    )
    write(
        vendor / "p" / "skills" / "p-skill" / "SKILL.md",
        "---\nname: p-skill\ndescription: Skill of p\n---\n# p\n",
    )
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["cursor"],
            "dependencies": {"apm": ["./vendor/e", "./vendor/p"]},
            "devDependencies": {"apm": ["./vendor/d"]},
        },
        world.project / "apm.yml",
    )
    (world.project / ".cursor").mkdir()
    world.apm("install")
    return world


@pytest.mark.parametrize("e_first", [True, False], ids=["e-installed-first", "z-installed-first"])
def test_a_reanchor_records_the_shared_skill_writer_a_fresh_install_records(
    tmp_path: Path, apm_binary_path: Path, e_first: bool
) -> None:
    """#5048 cell 1: identical shared bytes re-anchor; --no-frozen keeps owner and bytes."""
    world = _shared_skill_world(tmp_path, apm_binary_path, same=True, e_first=e_first)
    deployed = (world.project / _SHARED_SKILL).read_bytes()

    result = world.apm("uninstall", "./vendor/e")

    output = " ".join((result.stdout + result.stderr).split())
    assert "./vendor/e stays installed because" in output, output
    assert (world.project / _SHARED_SKILL).read_bytes() == deployed
    _assert_reanchored_like_a_full_install(world)
    assert (world.project / _SHARED_SKILL).read_bytes() == deployed
    world.audit_clean()


def test_a_reanchor_that_changes_a_shared_skill_writer_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5048 cell 2: the next install would write c's different bytes; refuse first.

    e writes ``shared`` today (installed after c at depth 1); after the re-anchor
    c is the shallower declaration and wins it (#5832).
    """
    world = _shared_skill_world(tmp_path, apm_binary_path, same=False, peer="c")

    _assert_refused_before_any_write(world, ".claude/skills/shared", "would change its writer")


@pytest.mark.parametrize("receipt", [True, False], ids=["receipt-kept", "receipt-dropped"])
def test_a_reanchor_moves_its_own_claim_only_with_a_receipt(
    tmp_path: Path, apm_binary_path: Path, receipt: bool
) -> None:
    """#5048 cell 3: ownership moves only with a receipt APM can verify.

    The re-anchored package's own skill (``e-skill``) moves to its new identity.
    With its receipt the re-anchor succeeds and records the new owner; without
    it the re-anchor refuses before any write. (A shared skill whose receipt
    and lock name different equal-depth writers is #5317's follow-up.)
    """
    world = _shared_skill_world(tmp_path, apm_binary_path, same=True)
    own = ".claude/skills/e-skill/SKILL.md"
    if not receipt:
        (path,) = (world.isolated.home / ".apm" / "deployment-receipts").glob("*.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        data["records"] = [row for row in data["records"] if row["value"] != own]
        for section in ("bindings", "destinations", "history"):
            for key in [key for key in data.get(section) or {} if key.endswith(own)]:
                del data[section][key]
        path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        _assert_refused_before_any_write(world, "cannot prove it wrote", own)
        return

    result = world.apm("uninstall", "./vendor/e")

    output = " ".join((result.stdout + result.stderr).split())
    assert "./vendor/e stays installed because" in output, output
    owners = {
        row["value"]: row["active_owner"]
        for row in load_yaml(world.project / "apm.lock.yaml")["deployments"]
    }
    assert owners[own] == "local:vendor/e", owners


def test_a_reanchor_ranks_shared_skill_writers_as_install_orders_them(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5048: install orders by lock key, which here disagrees with repo_url order.

    After the re-anchor ``local:vendor/e`` and ``local:vendor/a/x`` share depth
    2; by key e installs last and writes ``shared``, by repo_url x would.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / "a" / "x", "x")
    _skill_package(vendor / "z", "z", ("../e", "../a/x"))
    for root in (vendor / "e", vendor / "a" / "x"):
        write(
            root / ".apm/skills/shared/SKILL.md",
            "---\nname: shared\ndescription: Shared skill\n---\n# E\n",
        )
    _manifest(world, ["./vendor/e"], ["./vendor/z"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    deployed = (world.project / _SHARED_SKILL).read_bytes()

    world.apm("uninstall", "./vendor/e")

    assert (world.project / _SHARED_SKILL).read_bytes() == deployed
    _assert_reanchored_like_a_full_install(world)


def test_reanchor_keeps_a_unique_member_from_an_earlier_tied_provider(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Both siblings move one level deeper; x, first in lock order at their depth, keeps it all.

    x and y tie as transitive packages, ranked in lockfile order, so x owns the
    shared directory and its sole asset before and after the re-anchor (#6300).
    """
    from tests.lifecycle import driver, oracles
    from tests.utils.lifecycle_state import LifecycleStateSnapshot

    world = ReplayWorld.create(tmp_path, apm_binary_path)
    if driver.selected_driver() == "engine":
        world.env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e", ("../x", "../y"))
    _skill_package(vendor / "z", "z", ("../e",))
    for name in ("x", "y"):
        _skill_package(vendor / name, name)
        write(
            vendor / name / ".apm/skills/shared/SKILL.md",
            "---\nname: shared\ndescription: Shared\n---\n# Same\n",
        )
    write(vendor / "x/.apm/skills/shared/asset.txt", "only x\n")
    _manifest(world, ["./vendor/e"], ["./vendor/z"])
    (world.project / ".claude").mkdir()
    asset = ".claude/skills/shared/asset.txt"
    for args in (
        ("install",),
        ("uninstall", "./vendor/e"),
        ("install", "--frozen"),
        ("install", "--no-frozen"),
        ("audit", "--ci"),
    ):
        before = LifecycleStateSnapshot.capture(world.project, targets=("claude",))
        receipts = _receipts(world)
        result = driver.run(world, args)
        assert result.returncode == 0, result.stdout + result.stderr
        oracles.check_output(result, oracles.operation_for(args))
        after = LifecycleStateSnapshot.capture(world.project, targets=("claude",))
        assert (world.project / asset).read_bytes() == b"only x\n"
        lock = load_yaml(world.project / "apm.lock.yaml")
        owners = {row["value"]: row["active_owner"] for row in lock["deployments"]}
        assert owners[asset] == "local:vendor/x" and owners[_SHARED_SKILL] == "local:vendor/x"
        if args[0] == "uninstall":
            assert after.lockfile_bytes != before.lockfile_bytes
            assert "local:vendor/e" in owners.values()
        elif len(args) > 1:
            assert after == before and _receipts(world) == receipts


def test_a_reanchor_weighs_every_provider_of_a_shared_skill(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5048 R2: e, z and y ship ``shared``; the prediction weighs every provider.

    e and z are direct (depth 1) and e, declared first, writes ``shared`` (#6300);
    y is transitive and never wins it (#5832). After the re-anchor e and y share
    depth 2, so z becomes the shallowest writer: not the re-anchored package.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / "y", "y")
    _skill_package(vendor / "z", "z", ("../e", "../y"))
    for name in ("e", "y", "z"):
        write(
            vendor / name / ".apm/skills/shared/SKILL.md",
            "---\nname: shared\ndescription: Shared skill\n---\n# E\n",
        )
    _manifest(world, ["./vendor/e"], ["./vendor/z"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    owners = {
        row["value"]: row["active_owner"]
        for row in load_yaml(world.project / "apm.lock.yaml")["deployments"]
    }
    assert owners[_SHARED_SKILL] == "./vendor/e", owners

    world.apm("uninstall", "./vendor/e")

    owners = {
        row["value"]: row["active_owner"]
        for row in load_yaml(world.project / "apm.lock.yaml")["deployments"]
    }
    assert owners[_SHARED_SKILL] == "./vendor/z", owners
    _assert_reanchored_like_a_full_install(world)


def test_a_reanchor_refuses_a_shared_skill_in_a_layout_the_render_cannot_reproduce(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5048 review: a legacy per-client skill layout is not reproduced offline; refuse."""
    world = _shared_skill_world(
        tmp_path, apm_binary_path, same=False, target="cursor", install=("--legacy-skill-paths",)
    )
    assert (world.project / ".cursor/skills/shared/SKILL.md").is_file()

    _assert_refused_before_any_write(world, ".cursor/skills/")


def test_a_reanchor_carries_a_shared_skill_directory_claim_spelled_with_a_slash(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5048 review: ``.claude/skills/shared/`` is the same claim as without the "/".

    z writes ``shared`` and, as the shallower declaration, keeps it after the
    re-anchor (#5832); its slash-spelled directory claim must still be matched,
    not taken for an unclaimed member.
    """
    world = _shared_skill_world(tmp_path, apm_binary_path, same=True)
    directory = ".claude/skills/shared"
    lock = load_yaml(world.project / "apm.lock.yaml")
    for row in lock["deployments"]:
        if row["value"] == directory:
            row["value"] = f"{directory}/"
    for row in lock["dependencies"]:
        files = row.get("deployed_files") or []
        row["deployed_files"] = [f"{path}/" if path == directory else path for path in files]
    dump_yaml(lock, world.project / "apm.lock.yaml")

    result = world.apm("uninstall", "./vendor/e")

    output = " ".join((result.stdout + result.stderr).split())
    assert "./vendor/e stays installed because" in output, output
    owners = {
        row["value"].rstrip("/"): row["active_owner"]
        for row in load_yaml(world.project / "apm.lock.yaml")["deployments"]
    }
    assert owners[directory] == owners[_SHARED_SKILL] == "./vendor/z", owners


def test_a_reanchor_refuses_a_directory_only_shared_skill_claim(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5048 review: a directory claim alone cannot prove its files' bytes; refuse."""
    world = _shared_skill_world(tmp_path, apm_binary_path, same=False, peer="c")
    lock = load_yaml(world.project / "apm.lock.yaml")
    lock["deployments"] = [row for row in lock["deployments"] if row["value"] != _SHARED_SKILL]
    for row in lock["dependencies"]:
        if _SHARED_SKILL in (row.get("deployed_files") or []):
            row["deployed_files"].remove(_SHARED_SKILL)
            (row.get("deployed_file_hashes") or {}).pop(_SHARED_SKILL, None)
    dump_yaml(lock, world.project / "apm.lock.yaml")

    _assert_refused_before_any_write(world, ".claude/skills/shared")


def test_a_reanchor_refuses_an_unclaimed_shared_member_whose_bytes_would_change(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5048 review: under a directory-only claim, a member c would rewrite refuses.

    e, installed after c at depth 1, writes ``shared`` and its ``asset.txt``
    today; after the re-anchor c is the shallowest and would write its own
    ``asset.txt`` over it (#5832).
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / "y", "y")
    _skill_package(vendor / "c", "c", ("../e", "../y"))
    for name in ("e", "y", "c"):
        write(
            vendor / name / ".apm/skills/shared/SKILL.md",
            "---\nname: shared\ndescription: Shared skill\n---\n# S\n",
        )
    write(vendor / "e" / ".apm/skills/shared/asset.txt", "E\n")
    write(vendor / "c" / ".apm/skills/shared/asset.txt", "C\n")
    _manifest(world, ["./vendor/e"], ["./vendor/c"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    members = ".claude/skills/shared/"
    lock = load_yaml(world.project / "apm.lock.yaml")
    lock["deployments"] = [
        row for row in lock["deployments"] if not row["value"].startswith(members)
    ]
    for row in lock["dependencies"]:
        row["deployed_files"] = [
            path for path in row.get("deployed_files") or [] if not path.startswith(members)
        ]
        hashes = row.get("deployed_file_hashes") or {}
        for path in [path for path in hashes if path.startswith(members)]:
            del hashes[path]
    dump_yaml(lock, world.project / "apm.lock.yaml")
    assert (world.project / members / "asset.txt").read_text(encoding="utf-8") == "E\n"

    _assert_refused_before_any_write(
        world, ".claude/skills/shared/asset.txt", "has no claim that proves its writer"
    )


def test_a_reanchor_refuses_a_shared_skill_on_a_root_several_targets_deploy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5048 review: on .agents/skills the new writer's target is not provable; refuse."""
    world = _shared_skill_world(tmp_path, apm_binary_path, same=True, target="copilot", peer="c")
    assert (world.project / ".agents/skills/shared/SKILL.md").is_file()

    _assert_refused_before_any_write(world, ".agents/skills/shared", "would change its writer")


def test_a_reanchor_refuses_a_shared_file_whose_owner_declares_no_rule(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5048 R3: only a rule the primitive's owner declares is trusted; an agent refuses."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "e", "e")
    _skill_package(vendor / "z", "z", ("../e",))
    for name in ("e", "z"):
        write(vendor / name / ".apm/agents/shared.agent.md", "---\ndescription: a\n---\n# A\n")
    _manifest(world, ["./vendor/e"], ["./vendor/z"])
    (world.project / ".claude").mkdir()
    world.apm("install")

    _assert_refused_before_any_write(world, ".claude/agents/shared.md", "would change its writer")


def test_an_unchanged_legacy_plugin_survivor_does_not_block_a_reanchor(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5049: a legacy plugin's copy is normalized at install; its source still matches."""
    world = _legacy_plugin_world(tmp_path, apm_binary_path)
    copy = world.project / "apm_modules" / "_local" / "p"
    assert (copy / "apm.yml").is_file() and not (world.project / "vendor/p/apm.yml").exists()

    result = world.apm("uninstall", "./vendor/e")
    output = " ".join((result.stdout + result.stderr).split())
    assert "./vendor/e stays installed because" in output, output
    assert "Refreshed local package" not in output, output
    rows = _rows(world)
    assert rows["_local/e"]["declaring_parent"] and "_local/p" in rows, sorted(rows)
    _assert_reanchored_like_a_full_install(world)


def test_a_changed_legacy_plugin_survivor_still_refuses_a_reanchor(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5049: a legacy plugin whose source changed after install still refuses first."""
    world = _legacy_plugin_world(tmp_path, apm_binary_path)
    write(
        world.project / "vendor" / "p" / "skills" / "p-skill" / "SKILL.md",
        "---\nname: p-skill\ndescription: Skill of p\n---\n# p, edited\n",
    )

    _assert_refused_before_any_write(world, "changed since it was installed")


def _bytes_below(root: Path) -> dict[str, bytes]:
    """Every file under *root* (``tree_digest`` leaves ``apm_modules`` out)."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _doc_world(tmp_path: Path, apm_binary_path: Path) -> ReplayWorld:
    """Local p and p2 both declare ../c; doc ships one instruction (#7241)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "c", "c")
    _skill_package(vendor / "p", "p", ("../c",))
    _skill_package(vendor / "p2", "p2", ("../c",))
    write(vendor / "doc/apm.yml", "name: doc\nversion: 1.0.0\n")
    write(vendor / "doc/.apm/instructions/doc.instructions.md", "---\napplyTo: '**'\n---\nDoc.\n")
    _manifest(world, ["./vendor/p", "./vendor/p2", "./vendor/doc"], [])
    (world.project / ".claude").mkdir()
    world.apm("install")
    return world


def _strand_the_child_row(world: ReplayWorld, trigger: str) -> None:
    """Leave c's lock row naming a parent the lock no longer holds."""
    if trigger == "recorded-parent-edited":
        lock = world.project / "apm.lock.yaml"
        text = lock.read_text(encoding="utf-8")
        stale = text.replace("resolved_by: _local/p\n", "resolved_by: _local/zz\n")
        stale = stale.replace("resolved_by: _local/p2\n", "resolved_by: _local/zz\n")
        assert stale != text
        lock.write_text(stale, encoding="utf-8")
        return
    # A declared local package whose manifest cannot be read leaves the offline
    # walk incomplete, so the uninstall of p keeps c's row instead of re-anchoring it.
    write(world.project / "vendor/broken/apm.yml", "name: [broken\n")
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"].append("./vendor/broken")
    dump_yaml(manifest, world.project / "apm.yml")
    world.apm("uninstall", "./vendor/p")
    assert _rows(world)["_local/c"]["resolved_by"] == "_local/p", _rows(world)["_local/c"]


@pytest.mark.parametrize("trigger", ["recorded-parent-edited", "unverifiable-declaration"])
def test_an_uninstall_cleanup_cannot_prove_is_refused_before_anything_is_removed(
    tmp_path: Path, apm_binary_path: Path, trigger: str
) -> None:
    """#7241: a refused uninstall leaves every byte as it was (I7).

    A child row whose recorded parent left the lock has no resolvable source
    folder, so cleanup cannot prove the removed package's deployed files lie
    outside it. The uninstall is refused before the package directory or any
    file goes, not after.
    """
    world = _doc_world(tmp_path, apm_binary_path)
    _strand_the_child_row(world, trigger)
    modules = _bytes_below(world.project / "apm_modules")
    assert "_local/doc/apm.yml" in modules, sorted(modules)
    before, receipts = tree_digest(world.project), _receipts(world)

    refused = world.apm("uninstall", "./vendor/doc", expect=1)

    output = " ".join((refused.stdout + refused.stderr).split())
    assert "Lockfile entry ../c has no resolvable source folder" in output, output
    assert "- .claude/rules/doc.md" in output, output
    assert "Nothing was removed; apm.yml and apm.lock.yaml were not changed" in output, output
    assert "Package directories may already have been removed" not in output, output
    assert "Traceback" not in output, output
    assert tree_digest(world.project) == before
    assert _bytes_below(world.project / "apm_modules") == modules
    assert _receipts(world) == receipts


# main 970ee2ed's output for the clean removal, byte for byte (#7241 control).
_CLEAN_DOC_UNINSTALL = (
    "[>] Uninstalling 1 package...\n"
    "[+] ./vendor/doc - found in apm.yml\n"
    "[i] Removed ./vendor/doc from apm_modules/\n"
    "[i] Cleaned 1 stale deployed file for ./vendor/doc:\n"
    "  - .claude/rules/doc.md\n"
    "[i] Removed ./vendor/doc from dependencies.apm in apm.yml\n"
    "[*] Updated apm.yml\n"
    "[*] Uninstall complete: removed 1 package\n",
    "",
)


def test_an_uninstall_cleanup_can_prove_removes_the_package_as_before(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7241 control: with every file provably APM's, the output is main's, byte for byte."""
    world = _doc_world(tmp_path, apm_binary_path)

    removed = world.apm("uninstall", "./vendor/doc")

    assert (removed.stdout, removed.stderr) == _CLEAN_DOC_UNINSTALL, (
        removed.stdout,
        removed.stderr,
    )
    assert not (world.project / "apm_modules/_local/doc").exists()
    assert not (world.project / ".claude/rules/doc.md").exists()
    world.audit_clean()


def _main_output(result) -> tuple[str, str]:
    return result.stdout, result.stderr


# main 970ee2ed's output for an uninstall that keeps files and completes (#7241 controls).
_KEPT_FILE_UNINSTALL = _SHARED_PATH_UNINSTALL = (
    "[>] Uninstalling 1 package...\n"
    "[+] ./vendor/doc - found in apm.yml\n"
    "[i] Removed ./vendor/doc from apm_modules/\n"
    "[i] Removed ./vendor/doc from dependencies.apm in apm.yml\n"
    "[*] Updated apm.yml\n"
    "  [!] Lockfile entry ../c has no resolvable source folder (its parent is missing or "
    "inconsistent), so cleanup keeps any path it cannot prove lies outside a local source. "
    "Run 'apm install' to re-resolve the lockfile's local dependencies.\n"
    "[*] Uninstall complete: removed 1 package\n",
    "",
)


def test_an_edited_deployed_file_the_lockfile_flag_keeps_does_not_refuse_the_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7241 control: the preflight waives what the lockfile flag keeps, as cleanup does.

    With an unlocatable entry, an edited deployed file kept by --trust-lockfile
    does not refuse the uninstall; the output is main's.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _skill_package(vendor / "c", "c")
    _skill_package(vendor / "p", "p", ("../c",))
    _skill_package(vendor / "doc", "doc")
    _manifest(world, ["./vendor/p", "./vendor/doc"], [])
    (world.project / ".claude").mkdir()
    world.apm("install")
    _strand_the_child_row(world, "recorded-parent-edited")
    shutil.rmtree(world.isolated.home / ".apm" / "deployment-receipts")
    write(world.project / ".claude/skills/doc-skill/SKILL.md", "edited\n")

    result = world.apm("uninstall", "./vendor/doc", "--trust-lockfile")

    assert _main_output(result) == _KEPT_FILE_UNINSTALL, _main_output(result)
    assert not (world.project / "apm_modules/_local/doc").exists()
    assert (world.project / ".claude/skills/doc-skill/SKILL.md").read_text() == "edited\n"


def test_a_path_a_local_claim_shares_does_not_refuse_the_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7241 control: a path the lock also records as a project-local claim is kept,
    never refused, with an unlocatable entry present; the output is main's."""
    world = _doc_world(tmp_path, apm_binary_path)
    _strand_the_child_row(world, "recorded-parent-edited")
    lock = load_yaml(world.project / "apm.lock.yaml")
    lock["local_deployed_files"] = [".claude/rules/doc.md"]
    dump_yaml(lock, world.project / "apm.lock.yaml")

    result = world.apm("uninstall", "./vendor/doc")

    assert _main_output(result) == _SHARED_PATH_UNINSTALL, _main_output(result)
    assert (world.project / ".claude/rules/doc.md").is_file()


def test_a_reanchored_child_is_shown_audited_and_removed_truthfully(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Pins the user-visible outcome after a re-anchor (1.1 card on the recorded
    declaring parent): deps tree shows the child under the surviving parent,
    audit is clean, and uninstalling that parent removes the child too."""
    world = _doc_world(tmp_path, apm_binary_path)
    world.apm("uninstall", "./vendor/p")
    assert _rows(world)["_local/c"]["resolved_by"] == "_local/p2"

    tree = world.apm("deps", "tree").stdout
    assert "./vendor/p2@1.0.0" in tree and "../c@1.0.0" in tree, tree
    assert tree.index("../c@1.0.0") > tree.index("./vendor/p2@1.0.0"), tree
    assert "./vendor/p@" not in tree, tree
    world.audit_clean()

    world.apm("uninstall", "./vendor/p2")

    assert "_local/c" not in _rows(world)
    assert not (world.project / "apm_modules/_local/c").exists()
    assert not (world.project / ".claude/skills/c-skill").exists()
    world.audit_clean()


def _declared_bundle_world(
    tmp_path: Path, apm_binary_path: Path, archive: bool, targets: tuple[str, ...] = ("copilot",)
) -> ReplayWorld:
    """p-parent and p-parent2 -> ../p-child, p-doc, and a packed bundle declared by path."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    producer = world.sources / "bundler"
    apm_package(producer, "bundler")
    write(
        producer / "apm.yml",
        "name: bundler\nversion: 1.0.0\ndescription: b\nlicense: MIT\ndependencies:\n  apm: []\n",
    )
    world.apm("install", NO_POLICY, "--target", "claude", cwd=producer)
    out = tmp_path / "out"
    world.apm("pack", "-o", str(out), *(("--archive",) if archive else ()), cwd=producer)
    bundle = out / ("bundler-1.0.0.zip" if archive else "bundler-1.0.0")
    assert bundle.exists()
    vendor = world.project / "vendor"
    _skill_package(vendor / "p-child", "p-child")
    _skill_package(vendor / "p-parent", "p-parent", ("../p-child",))
    _skill_package(vendor / "p-parent2", "p-parent2", ("../p-child",))
    write(vendor / "p-doc/apm.yml", "name: p-doc\nversion: 1.0.0\n")
    write(
        vendor / "p-doc/.apm/instructions/p-doc.instructions.md",
        '---\napplyTo: "**"\n---\np-doc rules.\n',
    )
    direct = ["./vendor/p-parent", "./vendor/p-parent2", "./vendor/p-doc", str(bundle)]
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": list(targets),
            "dependencies": {"apm": direct},
        },
        world.project / "apm.yml",
    )
    world.apm("install")
    assert _rows(world)["_local/p-child"]["resolved_by"] == "_local/p-parent"
    return world


@pytest.mark.parametrize("archive", [True, False], ids=["archive", "folder"])
def test_a_declared_bundle_leaves_the_uninstall_walk_complete(
    tmp_path: Path, apm_binary_path: Path, archive: bool
) -> None:
    """A packed bundle declared in apm.yml is a node the walk reads, so an uninstall
    re-anchors a shared child and the next uninstall removes its package whole."""
    world = _declared_bundle_world(tmp_path, apm_binary_path, archive)
    bundle_key = "_local/bundler-1.0.0" + (".zip" if archive else "")
    bundle_row = _rows(world)[bundle_key]
    assert bundle_row["deployed_files"], bundle_row

    parent = world.apm("uninstall", "--verbose", "./vendor/p-parent")

    output = " ".join((parent.stdout + parent.stderr).split())
    assert "could not be verified" not in output, output
    # An unchanged bundle is neither refreshed nor redeployed by an unrelated uninstall.
    assert "Refreshed local package" not in output, output
    assert _rows(world)[bundle_key] == bundle_row
    for path in bundle_row["deployed_files"]:
        assert (world.project / path).exists(), path
    assert _rows(world)["_local/p-child"]["resolved_by"] == "_local/p-parent2"
    assert (world.project / ".agents/skills/p-child-skill/SKILL.md").is_file()

    doc = world.apm("uninstall", "./vendor/p-doc")

    output = " ".join((doc.stdout + doc.stderr).split())
    assert "no resolvable source folder" not in output, output
    assert not (world.project / "apm_modules/_local/p-doc").exists()
    assert not (world.project / ".github/instructions/p-doc.instructions.md").exists()
    assert "_local/p-doc" not in _rows(world)
    world.apm("install", "--frozen")


_RULES = {"copilot": ".github/instructions/glob.instructions.md", "claude": ".claude/rules/glob.md"}


def _said(result) -> list[str]:
    """The command's error lines, without the elapsed-time line."""
    lines = (result.stdout + result.stderr).splitlines()
    return [ln.strip() for ln in lines if "[x]" in ln and "failed after" not in ln]


def _bundle_state(world: ReplayWorld, key: str, targets: tuple[str, ...]) -> dict:
    """The installed bundle: its source copy, plugin copy, loose rule files and lock row."""
    copies = {
        str(root): {
            p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }
        for root in (world.project / "apm_modules" / key, world.project / ".agents/plugins/bundler")
    }
    rules = {t: (world.project / _RULES[t]).read_bytes() for t in targets}
    return {"copies": copies, "rules": rules, "row": _rows(world)[key]}


@pytest.mark.parametrize("targets", [("claude",), ("claude", "copilot")], ids=["claude", "both"])
@pytest.mark.parametrize("archive", [True, False], ids=["archive", "folder"])
def test_an_unrelated_uninstall_leaves_a_changed_native_bundle_as_installed(
    tmp_path: Path, apm_binary_path: Path, archive: bool, targets: tuple[str, ...]
) -> None:
    """A packed bundle re-packed with a changed instruction, then an unrelated uninstall:
    the bundle stays exactly as installed until the next `apm install`, which converges."""
    world = _declared_bundle_world(tmp_path, apm_binary_path, archive, targets)
    producer = world.sources / "bundler"
    rule = producer / ".apm/instructions/glob.instructions.md"
    rule.write_text(rule.read_text(encoding="utf-8") + "changed.\n", encoding="utf-8")
    out = tmp_path / "out"
    shutil.rmtree(out)
    world.apm("pack", "-o", str(out), *(("--archive",) if archive else ()), cwd=producer)
    key = "_local/bundler-1.0.0" + (".zip" if archive else "")
    before = _bundle_state(world, key, targets)
    frozen = world.apm("install", "--frozen", expect=None)
    audit = world.apm("audit", "--ci", "--no-fail-fast", expect=None)

    world.apm("uninstall", "./vendor/p-parent")

    assert _bundle_state(world, key, targets) == before
    assert _rows(world)["_local/p-child"]["resolved_by"] == "_local/p-parent2"
    again = world.apm("install", "--frozen", expect=None)
    assert (again.returncode, _said(again)) == (frozen.returncode, _said(frozen))
    reaudit = world.apm("audit", "--ci", "--no-fail-fast", expect=None)
    assert (reaudit.returncode, _said(reaudit)) == (audit.returncode, _said(audit))

    world.apm("install")

    for target in targets:
        assert "changed." in (world.project / _RULES[target]).read_text(encoding="utf-8")
        assert _RULES[target] in _rows(world)[key]["deployed_files"]
    world.apm("install", "--frozen")
    world.audit_clean()
