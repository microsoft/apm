"""-g retirement of an earlier copy of a HOME project's ~/.apm/ hooks (#5646).

PROMISE: P-LAW-ownership.preserve_unowned -- only an entry proven to be -g's
earlier root-local deployment (every script it runs is claimed by the user
lock's own root-local rows) is retired; a marker or command text never
decides. A config the retirement cannot rewrite is kept and named once, with
its reason and next step (R132c), and the command does not fail.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.scope import InstallScope
from apm_cli.deps.lockfile import LockFile
from apm_cli.install.phases import post_deps_local
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.path_security import following_user_links

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX home layout"),
]

_EARLIER = ".claude/hooks/home/scripts/home-only.sh"


class _Logger:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str, symbol: str = "warning") -> None:
        self.warnings.append(message)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "home"
    (root / ".apm").mkdir(parents=True)
    (root / "apm.yml").write_text("name: home\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("APM_HOME", str(root / ".apm"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    lock = LockFile(lockfile_version="1", generated_at="2026-01-01T00:00:00+00:00")
    lock.local_deployed_files = [_EARLIER]  # the earlier -g root-local deployment
    (root / ".apm" / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")
    (root / ".claude").mkdir()
    return root


def _write_entries(home: Path, *commands: str) -> list[dict]:
    entries = [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
        for command in commands
    ]
    config = {"hooks": {"PreToolUse": entries}}
    (home / ".claude" / "settings.json").write_text(json.dumps(config), encoding="utf-8")
    rows = [{**entry, "_apm_source": "_local/home"} for entry in entries]
    sidecar = home / ".claude" / "apm-hooks.json"
    sidecar.write_text(json.dumps({"PreToolUse": rows}), encoding="utf-8")
    return entries


def _retire(home: Path) -> _Logger:
    logger = _Logger()
    ctx = SimpleNamespace(
        dry_run=False,
        scope=InstallScope.USER,
        project_root=home,
        targets=[KNOWN_TARGETS["claude"].for_scope(user_scope=True)],
        logger=logger,
    )
    post_deps_local._retire_user_scope_root_local(ctx)
    return logger


def _remaining(home: Path) -> list[dict]:
    config = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    return config.get("hooks", {}).get("PreToolUse", [])


def test_only_the_earlier_user_scope_copy_is_retired(home: Path) -> None:
    earlier = f"bash $HOME/{_EARLIER}"
    inline = 'echo "$HOME/.claude/state"'  # project-authored text mentioning $HOME
    dependency = "bash $HOME/.claude/hooks/home/scripts/dep.sh"  # a -g dependency's script
    _, kept_inline, kept_dependency = _write_entries(home, earlier, inline, dependency)

    logger = _retire(home)

    assert logger.warnings == []
    assert _remaining(home) == [kept_inline, kept_dependency]


def test_an_unrewritable_config_is_kept_and_named_once(home: Path) -> None:
    claude = home / ".claude"
    (claude / "settings.json").mkdir()  # not a regular file: never rewritten
    sidecar = {"PreToolUse": [{"_apm_source": "_local/home", "hooks": []}]}
    (claude / "apm-hooks.json").write_text(json.dumps(sidecar), encoding="utf-8")

    logger = _retire(home)

    assert logger.warnings == [
        "Kept an earlier -g copy of ~/.apm/ hooks in .claude/settings.json: the file could "
        "not be rewritten safely. Repair the file or its linked parent; the next user-scope "
        "install retries."
    ]
    assert (claude / "settings.json").is_dir()


def test_a_config_linked_to_a_foreign_file_is_kept_and_named_once(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner check refuses the link; the retirement names it instead of failing -g."""
    entries = _write_entries(home, f"bash $HOME/{_EARLIER}")
    config = home / ".claude" / "settings.json"
    foreign = home / "foreign.json"
    os.replace(config, foreign)
    config.symlink_to(foreign)
    before = foreign.read_bytes()
    monkeypatch.setenv("APM_TEST_FOREIGN_OWNED", str(foreign))

    with following_user_links([home / ".claude"]):
        logger = _retire(home)

    assert len(logger.warnings) == 1 and ".claude/settings.json" in logger.warnings[0]
    assert logger.warnings[0].startswith("Kept an earlier -g copy of ~/.apm/ hooks")
    assert config.is_symlink() and foreign.read_bytes() == before
    assert json.loads(before)["hooks"]["PreToolUse"] == entries
