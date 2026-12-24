"""Upgrade from 1.0.1: a home's stale hook entries in a shared hooks file (#7606).

1.0.1's config-file receipt does not record which hook entries its home wrote.
After the upgrade, a home whose lockfile stops recording one of its own packages
still names that package's stale entry: on the first run through the fallback (it
names every unrecorded entry, as 1.0.1 does, never silently), and, once one 1.0.2
install has recorded the home's own entries, only its own, on every run.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.integration.test_apm_home_shared_harness_hooks_lifecycle import (
    _STALE_A_TWO,
    _groups,
    _Homes,
    _kept,
    a_goes_stale_and_drops_codex,
    two_homes_share_codex_hooks,
)
from tests.lifecycle.upgrade.lane import candidate_engine, producer_engine
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted", "P-INV-I7"),
    pytest.mark.skipif(os.name == "nt", reason="one POSIX HOME holds both APM_HOMEs"),
]

PREVIOUS = "1.0.1"


def _use(homes: _Homes, engine) -> None:
    homes.world.runner = ApmLifecycleRunner(engine.command, timeout_seconds=300)


@pytest.mark.parametrize("settle", [False, True], ids=["first-run-narrows", "installed-once"])
def test_a_home_upgraded_from_1_0_1_still_names_its_stale_hook_entry(
    tmp_path: Path, settle: bool
) -> None:
    candidate = candidate_engine()
    homes = _Homes(tmp_path, Path(candidate.command[0]))
    _use(homes, producer_engine(PREVIOUS))
    assert PREVIOUS in homes.a("--version").stdout
    hooks = two_homes_share_codex_hooks(homes, tmp_path)
    receipts = homes.home / ".apm/deployment-receipts/config-files"
    assert all("hook_markers" not in p.read_text(encoding="utf-8") for p in receipts.iterdir())
    b_groups = _groups(hooks, "echo b-guard")

    _use(homes, candidate)
    if settle:
        homes.a("install", "-g")
    a_goes_stale_and_drops_codex(homes, tmp_path)
    narrowed = homes.a("install", "-g")
    said = narrowed.stdout + narrowed.stderr
    if settle:
        assert _kept(narrowed) == [_STALE_A_TWO], said
        again = homes.a("install", "-g")
        assert _kept(again) == [_STALE_A_TWO], again.stdout + again.stderr
    else:
        assert _kept(narrowed) == [
            _STALE_A_TWO.replace("_local/a-two in", "_local/a-two, _local/b-pkg in")
        ], said
    assert not _groups(hooks, "echo a-one") and _groups(hooks, "echo a-two"), said
    assert _groups(hooks, "echo b-guard") == b_groups, said
