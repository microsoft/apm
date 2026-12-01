"""Hook cleanup takes its scope from the scoped target, never from HOME (#5587).

PROMISE: P-LAW-links.scope_policy -- at a project root equal to HOME, cleanup
for a project target refuses a linked config as merge does, and cleanup for
the same root resolved at user scope (``-g``) writes through the user's link
and keeps it a link (source: #5587 apm-scope:v1 record).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import HookIntegrator
from apm_cli.integration.hook_ownership import project_hook_config, target_user_scope
from apm_cli.integration.targets import KNOWN_TARGETS

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-links.scope_policy")]

_ENTRY = {"matcher": "p", "hooks": [{"type": "command", "command": "true"}], "_apm_source": "p"}
_MINE = {"matcher": "Mine", "hooks": [{"type": "command", "command": "true"}]}


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("user_scope", [False, True], ids=["project-at-home", "user-scope"])
def test_cleanup_scope_comes_from_the_target_not_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user_scope: bool
) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    real = tmp_path / "dotfiles-settings.json"
    real.write_text(json.dumps({"hooks": {"Stop": [_MINE, _ENTRY]}}), encoding="utf-8")
    link = home / ".claude" / "settings.json"
    link.symlink_to(real)
    before = real.read_bytes()
    target = KNOWN_TARGETS["claude"].for_scope(user_scope=user_scope)

    assert target_user_scope(target) is user_scope
    assert project_hook_config(home, link, user_scope=user_scope) is not user_scope
    stats = HookIntegrator()._retire_source_markers(home, [target], frozenset({"p"}))

    assert link.is_symlink() and os.path.samefile(link, real)
    if user_scope:
        assert stats["errors"] == 0
        assert json.loads(real.read_text(encoding="utf-8")) == {"hooks": {"Stop": [_MINE]}}
    else:
        assert stats["errors"] == 1 and stats["failed_targets"] == ["claude"]
        assert real.read_bytes() == before
