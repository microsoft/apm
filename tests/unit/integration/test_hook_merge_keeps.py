"""Which deployed hook scripts a kept merged entry keeps claimed (R94d, R171b).

PROMISE: P-LAW-ownership.preserve_unowned -- a script stays deployed while a
kept hook entry still runs it, and only then (owner:
integration/hook_merge_keeps.py kept_script_claims).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.integration.hook_merge_keeps import kept_script_claims
from apm_cli.integration.targets import KNOWN_TARGETS

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def test_a_per_file_hook_target_keeps_nothing(tmp_path: Path) -> None:
    """Copilot hooks are one file per package, not merged: there is no entry to keep."""
    script = ".github/hooks/scripts/p/a.sh"
    (tmp_path / script).parent.mkdir(parents=True)
    (tmp_path / script).write_text("exit 0\n", encoding="utf-8")

    held = kept_script_claims(tmp_path, KNOWN_TARGETS["copilot"], "p", {"p"}, {script})

    assert held.target_paths == []


def test_an_unreadable_merged_config_keeps_every_claimed_script(tmp_path: Path) -> None:
    """R171b: a malformed config may still run any of the package's scripts."""
    target = KNOWN_TARGETS["claude"]
    scripts = [f"{target.root_dir}/hooks/p/scripts/{name}.sh" for name in ("a", "b")]
    for script in scripts:
        (tmp_path / script).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / script).write_text("exit 0\n", encoding="utf-8")
    (tmp_path / target.root_dir / "settings.json").write_text("{not json", encoding="utf-8")

    held = kept_script_claims(tmp_path, target, "p", {"p"}, set(scripts))

    assert sorted(held.target_paths) == sorted(tmp_path / script for script in scripts)
