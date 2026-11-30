"""A recreated home directory keeps its receipts only when its files prove it (#5611).

PROMISE: P-LAW-transaction.failed_command_preserves_state -- a refused
user-scope command leaves HOME (deployed files, receipts, the user lock and
the installation identity) byte-identical.
PROMISE: P-INV-I8 -- a refusal exits 1 and names the receipt and its remedy.

CELL: SCOPE=user OP=install -g | update -g after HOME is recreated (another
inode, same path, same contents: a container started from a rebuilt image
with HOME persisted) x {untouched, one recorded file edited, the receipt's
record altered, another installation's identity}. The world's HOME is moved
aside and copied back, which gives it a new inode with identical bytes. A
device-only change cannot be induced on a real filesystem here; the pipeline
component cell in tests/unit/install/test_pipeline_ownership_snapshot.py
drives it through the root-stat seam.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state", "P-INV-I8"),
]

# Command scratch state that may legitimately change on any run.
_VOLATILE = (".apm/cache", ".apm/logs", ".cache")


def _install(world, *args: str):
    return driver.run(world, ["install", *args, "--target", "copilot"], scope="user")


def _receipt(world) -> Path:
    receipts = sorted((world.apm_home / "deployment-receipts").glob("*.json"))
    assert len(receipts) == 1, receipts
    return receipts[0]


def _tree(root: Path) -> dict[str, bytes]:
    """Every regular file under *root* and its bytes, without command scratch."""
    files: dict[str, bytes] = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink() or not path.is_file() or relative.startswith(_VOLATILE):
            continue
        files[relative] = path.read_bytes()
    return files


def _recreate_home(world) -> None:
    """Give HOME a new inode with the same path and the same contents."""
    home = world.home
    before = home.stat().st_ino
    aside = home.with_name(home.name + "-before-rebuild")
    home.rename(aside)
    shutil.copytree(aside, home, symlinks=True)
    shutil.rmtree(aside)
    assert home.stat().st_ino != before


def _installed(world) -> tuple[dict, Path]:
    use_policy(world, "allow")
    first = _install(world, world.packages["p-skill"].spec)
    assert first.returncode == 0, first.stdout + first.stderr
    receipt = _receipt(world)
    data = json.loads(receipt.read_text(encoding="utf-8"))
    assert data["records"], "the install must record its deployed files"
    return data, receipt


def _out(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def test_recreated_home_with_untouched_files_keeps_working(lifecycle_world) -> None:
    """Install -g and update -g succeed and rebind the receipt to the new inode."""
    world = lifecycle_world
    data, receipt = _installed(world)
    deployed = {key: Path(path).read_bytes() for key, path in data["destinations"].items()}
    _recreate_home(world)

    again = _install(world)
    assert again.returncode == 0, _out(again)
    rebound = json.loads(receipt.read_text(encoding="utf-8"))
    assert rebound["root_identity"][1] == world.home.stat().st_ino
    assert rebound["records"] == data["records"]
    assert {k: Path(p).read_bytes() for k, p in rebound["destinations"].items()} == deployed

    updated = driver.run(world, ["update", "--target", "copilot"], scope="user")
    assert updated.returncode == 0, _out(updated)
    assert "appears to have been recreated" not in _out(updated)


@pytest.mark.parametrize("change", ["edited-file", "altered-receipt", "other-installation"])
def test_recreated_home_without_proof_is_refused_and_untouched(lifecycle_world, change) -> None:
    """One edited file, an altered receipt or another identity: exit 1, HOME unchanged."""
    world = lifecycle_world
    data, receipt = _installed(world)
    _recreate_home(world)
    if change == "edited-file":
        edited = Path(next(iter(data["destinations"].values())))
        edited.write_bytes(edited.read_bytes() + b"\nlocal edit\n")
    elif change == "altered-receipt":
        altered = json.loads(receipt.read_text(encoding="utf-8"))
        altered["records"][0]["content_hash"] = "sha256:" + "0" * 64
        receipt.write_text(json.dumps(altered, sort_keys=True, indent=2) + "\n", "utf-8")
    else:
        (world.home / ".apm-local/installation").write_text("0" * 32 + "\n", "ascii")
    state = _tree(world.home)

    refused = _install(world)

    assert refused.returncode == 1, _out(refused)
    assert str(receipt) in _out(refused)
    if change == "other-installation":
        assert "installation binding does not match" in _out(refused)
    else:
        assert "appears to have been recreated" in _out(refused)
        assert "run 'apm install -g' to write new receipts for this root" in _out(refused)
    assert _tree(world.home) == state

    if change == "edited-file":
        # The remedy: keep the edit, remove the named receipt, rerun.
        receipt.unlink()
        recovered = _install(world)
        assert recovered.returncode == 0, _out(recovered)
        assert edited.read_bytes().endswith(b"\nlocal edit\n")
