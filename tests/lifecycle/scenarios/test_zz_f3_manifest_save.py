from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle.scenarios.test_team_empty import _evidence, _hooked_team
from tests.lifecycle.team_world import TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5", "P-INV-I7")]

_USER_SAVES_THEN_LOCK_FAILS = """
import os as _os

_real_replace = _os.replace


def _replace(src, dst, *args, **kwargs):
    if _os.path.basename(_os.fspath(dst)) == "apm.lock.yaml":
        with open("apm.yml", "a", encoding="utf-8") as handle:
            handle.write("# my concurrent save\\n")
        raise OSError(28, "No space left on device", _os.fspath(dst))
    return _real_replace(src, dst, *args, **kwargs)


_os.replace = _replace
"""


def test_a_failed_migration_keeps_a_manifest_the_user_saved_meanwhile(tmp_path: Path) -> None:
    """#6901 Copilot on core/team_targets.py:149: the user saves apm.yml while
    `targets remove` runs; the lockfile commit then fails. The restore must not
    overwrite the user's save with the pre-command bytes."""
    from tests.lifecycle import driver

    ana = _hooked_team(TeamWorld(tmp_path), "[claude]")
    before = (ana.project / "apm.yml").read_text(encoding="utf-8")

    failed = driver.run(ana, ("targets", "remove", "claude"), preload=_USER_SAVES_THEN_LOCK_FAILS)

    args = _evidence("ana", failed)
    after = (ana.project / "apm.yml").read_text(encoding="utf-8")
    print("RC", failed.returncode, "STDERR", failed.stderr[-600:])
    print("BEFORE==AFTER", after == before, "SAVE-KEPT", "# my concurrent save" in after)
    print("AFTER", after)
    assert failed.returncode == 1, args
    assert "# my concurrent save" in after, f"the user's apm.yml save was overwritten: {args}"
