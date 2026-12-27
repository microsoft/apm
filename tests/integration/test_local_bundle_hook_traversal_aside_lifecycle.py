"""APMLifecycle: a lockfile hook row containing '..' cannot escape .apm/disabled-hooks (#7886).

PROMISE: P-OWN-local-bundle-hook-trust, P-LAW-ownership.preserve_unowned -- when a
withdrawn local bundle's lockfile or sidecar hook row contains '..' so a set-aside
path would escape ``.apm/disabled-hooks``, ``apm install`` refuses to move or delete
the target, names the path in its warning output, leaves files unchanged on disk,
and writes nothing outside ``.apm/disabled-hooks`` (source: #7886).
CELL: OP=install SRC=local-bundle PRIM=hooks(per-file) SCOPE=project
TGT=copilot LOCK=traversal-row GATE=revoked
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    skill_md,
    write,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-OWN-local-bundle-hook-trust",
        "P-LAW-ownership.preserve_unowned",
        "P-INV-I1",
        "P-INV-I4",
        "P-INV-I7",
    ),
]


def _build_hook_bundle(world: MarketplacePackWorld, tmp_path: Path) -> tuple[Path, str]:
    root = world.isolated.work_root / "hookpkg"
    write(
        root / "apm.yml",
        "name: hookpkg\nversion: 1.0.0\ndescription: h\nlicense: MIT\ntargets: [copilot]\n"
        "dependencies:\n  apm: []\n",
    )
    write(root / ".apm" / "skills" / "hs" / "SKILL.md", skill_md("hs"))
    hook = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}
            ]
        }
    }
    write(root / ".apm" / "hooks" / "hooks.json", json.dumps(hook))
    write(root / ".apm" / "hooks" / "scripts" / "x.sh", "#!/bin/sh\necho h\n").chmod(0o755)
    world.apm(root, "install", "--no-policy")
    world.apm(root, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / "hookpkg-1.0.0"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    return bundle, key


def test_traversal_lockfile_hook_row_is_named_and_leaves_no_escape_on_revocation(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Hand-editing a deployed hook row in the lockfile and sidecar to contain '..'
    cannot write outside .apm/disabled-hooks when approval is revoked (#7886)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _build_hook_bundle(world, tmp_path)
    consumer = world.consumer("traversal", targets=("copilot",))

    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle))

    (config,) = (consumer / ".github" / "hooks").glob("*.json")
    rel = config.relative_to(consumer).as_posix()
    config.write_bytes(config.read_bytes() + b"\n")
    edited_bytes = config.read_bytes()

    outside = consumer.parent / "outside.json"
    outside.write_text('{"sentinel": true}\n', encoding="utf-8")
    outside_bytes = outside.read_bytes()
    bad_row = "../outside.json"

    lock_path = consumer / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    lock["local_deployed_files"] = [
        bad_row if entry == rel else entry for entry in lock.get("local_deployed_files") or []
    ]
    hashes = lock.get("local_deployed_file_hashes") or {}
    if rel in hashes:
        hashes[bad_row] = hashes.pop(rel)
    for row in lock.get("deployments") or []:
        if row.get("value") == rel:
            row["value"] = bad_row
    dump_yaml(lock, lock_path)

    sidecar_path = consumer / ".github" / "apm-hooks.json"
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    sidecar_text = json.dumps(sidecar).replace(rel, bad_row)
    sidecar_path.write_text(sidecar_text, encoding="utf-8")

    # Revoke approval so the next install triggers hook retirement / set-aside.
    revoked = load_yaml(consumer / "apm.yml")
    revoked["executables"] = {}
    dump_yaml(revoked, consumer / "apm.yml")

    before_outside_files = sorted(
        p.relative_to(consumer.parent).as_posix()
        for p in consumer.parent.rglob("*")
        if p.is_file() and not p.is_relative_to(consumer)
    )

    result = world.apm(consumer, "install", expect=None)
    text = " ".join(output(result).split())

    assert result.returncode == 1, text
    assert bad_row in text, text
    assert f"Could not retire local bundle hooks (hookpkg: {bad_row})" in text, text
    assert result.stdout.isascii() and result.stderr.isascii(), text
    assert config.read_bytes() == edited_bytes
    assert outside.read_bytes() == outside_bytes
    assert not (consumer.parent / "outside.json.disabled").exists()
    after_outside_files = sorted(
        p.relative_to(consumer.parent).as_posix()
        for p in consumer.parent.rglob("*")
        if p.is_file() and not p.is_relative_to(consumer)
    )
    assert after_outside_files == before_outside_files
    disabled_root = consumer / ".apm" / "disabled-hooks"
    if disabled_root.exists():
        for created in disabled_root.rglob("*"):
            assert created.resolve().is_relative_to(disabled_root.resolve())
