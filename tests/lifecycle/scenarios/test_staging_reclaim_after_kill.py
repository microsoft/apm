"""A killed run's staging backups: one rerun converges and the next install is silent (#6403).

PROMISE: P-LAW-transaction.committed_command_finishes -- after a kill, one rerun
converges: it redeploys what the killed run moved aside and reclaims that run's
obsolete staging (source: install/resolution_staging.py
_remove_abandoned_staging_roots).

G8 H1 by hand: a SIGKILL in ``apm update`` after the package was moved aside
leaves ``apm_modules/.apm-resolution-staging/<id>/backups/<slot>`` and an unheld
``<id>.lock``. The rerun used to delete that lock and keep the backups, so every
later install warned that a "legacy backup" may belong to a running install.
This cell stages exactly that leftover state and runs the real CLI.
"""

from __future__ import annotations

import hashlib
import shutil

import pytest

from tests.lifecycle import driver

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-LAW-transaction.committed_command_finishes"),
]

_DEAD_RUN = "0123456789ab"
_WARNINGS = ("staging cleanup is incomplete", "legacy backup", "prior package backups")


def test_a_rerun_after_a_kill_reclaims_the_dead_runs_backups_and_the_next_install_is_silent(
    lifecycle_world,
) -> None:
    world = lifecycle_world
    first = driver.run(world, ("install", world.packages["p-skill"].spec))
    assert first.returncode == 0, first.stdout + first.stderr
    modules = world.project / "apm_modules"
    installed = sorted(p.parent for p in modules.glob("*/*/apm.yml"))
    assert len(installed) == 1, installed
    live = installed[0]
    # The killed run moved the package aside and died holding nothing.
    staging = modules / ".apm-resolution-staging"
    relative = live.relative_to(modules).as_posix()
    slot = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:16]
    backup = staging / _DEAD_RUN / "backups" / slot
    backup.parent.mkdir(parents=True)
    shutil.move(str(live), str(backup))
    (staging / _DEAD_RUN / "replacements").mkdir()
    (staging / f"{_DEAD_RUN}.lock").write_bytes(b"")

    rerun = driver.run(world, ("install",))
    after = driver.run(world, ("install",))

    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert live.is_dir(), rerun.stdout
    assert not staging.exists(), (sorted(p.name for p in staging.iterdir()), rerun.stdout)
    assert after.returncode == 0, after.stdout + after.stderr
    noise = [line for line in after.stdout.splitlines() if any(w in line for w in _WARNINGS)]
    assert noise == [], after.stdout
