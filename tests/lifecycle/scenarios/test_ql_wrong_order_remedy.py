"""QL probe only (never merged): #5616 remedy in the WRONG order must not lose the user's edit."""

from __future__ import annotations

from pathlib import Path

from tests.lifecycle.scenarios.test_recreated_home_receipts import (
    _install,
    _installed,
    _out,
    _recreate_home,
)

import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.requires_apm_binary]


@pytest.mark.parametrize("rerun", ["install", "update"])
def test_removing_the_receipt_without_moving_the_edit_keeps_the_edit(lifecycle_world, rerun) -> None:
    world = lifecycle_world
    data, receipt = _installed(world)
    _recreate_home(world)
    edited = Path(next(iter(data["destinations"].values())))
    edited_bytes = edited.read_bytes() + b"\nlocal edit\n"
    edited.write_bytes(edited_bytes)

    refused = _install(world)
    print(f"EVIDENCE step=first exit={refused.returncode}")
    assert refused.returncode == 1, _out(refused)

    receipt.unlink()  # wrong order: the edit is NOT moved aside
    if rerun == "install":
        again = _install(world)
    else:
        from tests.lifecycle import driver

        again = driver.run(world, ["update", "--target", "copilot"], scope="user")
    out = _out(again)
    survived = edited.is_file() and edited.read_bytes() == edited_bytes
    print(f"EVIDENCE step=wrong-order-{rerun} exit={again.returncode} edit_survived={survived} "
          f"receipt_back={receipt.exists()} out={' '.join(out.split())[:1500]}")
    assert survived, f"DATA LOSS: the edited file was overwritten ({rerun}); {out}"
    assert again.returncode == 1, out
    assert str(edited.name) in out or str(edited) in out, out
