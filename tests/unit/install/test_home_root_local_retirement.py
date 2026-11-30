"""-g retirement of an earlier copy of a HOME project's ~/.apm/ hooks (#5646).

PROMISE: P-LAW-ownership.preserve_unowned -- when the retirement cannot rewrite
the shared config, the file is kept and named once, with its reason and next
step (R132c), and the command does not fail.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.scope import InstallScope
from apm_cli.install.phases import post_deps_local
from apm_cli.integration.targets import KNOWN_TARGETS

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


class _Logger:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str, symbol: str = "warning") -> None:
        self.warnings.append(message)


def test_an_unrewritable_config_is_kept_and_named_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".apm").mkdir(parents=True)
    (home / "apm.yml").write_text("name: home\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    claude = home / ".claude"
    (claude / "settings.json").mkdir(parents=True)  # not a regular file: never rewritten
    sidecar = {"PreToolUse": [{"_apm_source": "_local/home", "hooks": []}]}
    (claude / "apm-hooks.json").write_text(json.dumps(sidecar), encoding="utf-8")
    logger = _Logger()
    ctx = SimpleNamespace(
        dry_run=False,
        scope=InstallScope.USER,
        project_root=home,
        targets=[KNOWN_TARGETS["claude"].for_scope(user_scope=True)],
        logger=logger,
    )

    post_deps_local._retire_user_scope_root_local(ctx)

    assert logger.warnings == [
        "Kept an earlier -g copy of ~/.apm/ hooks in .claude/settings.json: the file could "
        "not be rewritten safely. Repair the file or its linked parent; the next user-scope "
        "install retries."
    ]
    assert (claude / "settings.json").is_dir()
    assert json.loads((claude / "apm-hooks.json").read_text(encoding="utf-8")) == sidecar
