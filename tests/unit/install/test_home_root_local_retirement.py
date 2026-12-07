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


def _context(home: Path, claims: dict[str, list[str]] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        dry_run=False,
        scope=InstallScope.USER,
        project_root=home,
        apm_dir=home / ".apm",
        targets=[KNOWN_TARGETS["claude"].for_scope(user_scope=True)],
        logger=_Logger(),
        package_deployed_files=claims or {},
        local_deployed_files=[],
    )


def _retire(home: Path, ctx: SimpleNamespace | None = None) -> _Logger:
    ctx = ctx or _context(home)
    post_deps_local._retire_user_scope_root_local(ctx)
    return ctx.logger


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


def test_only_a_script_the_command_executes_counts_as_the_earlier_copy(home: Path) -> None:
    """R135 anchoring (#5648 thread): a longer name, a mentioned path or a non-interpreter
    never proves the earlier copy; the executed script, quoted or not, does."""
    executed = f'bash "$HOME/{_EARLIER}"'
    backup = f"bash $HOME/{_EARLIER}.backup"
    echoed = f'echo "$HOME/{_EARLIER}"'
    read = f"cat $HOME/{_EARLIER}"
    _, *kept = _write_entries(home, executed, backup, echoed, read)

    logger = _retire(home)

    assert logger.warnings == []
    assert _remaining(home) == kept


def test_a_path_a_current_dependency_claims_is_never_retired(home: Path) -> None:
    """#5648 thread: on upgrade, a new local dependency named like the HOME project
    deploys to the old root-local row's path; its just-installed entry stays."""
    entries = _write_entries(home, f"bash $HOME/{_EARLIER}")
    ctx = _context(home, {"_local/home": [_EARLIER]})

    logger = _retire(home, ctx)

    assert logger.warnings == []
    assert _remaining(home) == entries


def test_a_failed_retirement_keeps_its_rows_and_the_rerun_retires(home: Path) -> None:
    """#5648 thread (I2): while the config cannot be rewritten the earlier rows stay in
    the lock, so the next user-scope install, after the repair, retires the copy."""
    claude = home / ".claude"
    (claude / "settings.json").mkdir()  # not a regular file: never rewritten
    sidecar = {"PreToolUse": [{"_apm_source": "_local/home", "hooks": []}]}
    (claude / "apm-hooks.json").write_text(json.dumps(sidecar), encoding="utf-8")
    ctx = _context(home)

    _retire(home, ctx)

    assert ctx.local_deployed_files == [_EARLIER]
    (claude / "settings.json").rmdir()  # the repair
    _write_entries(home, f"bash $HOME/{_EARLIER}")
    rerun = _context(home)

    logger = _retire(home, rerun)

    assert logger.warnings == [] and _remaining(home) == []
    assert rerun.local_deployed_files == []


def test_only_a_proven_retirement_judges_the_other_scopes_record_by_its_form(
    home: Path,
) -> None:
    """R188 negative: an exact-recorded entry whose marker only the HOME project's lock
    records stays in a retirement without proof, even in -g's own form running a
    deployed script; only a proven retirement (the upgrade predicate) retires it."""
    from apm_cli.integration.hook_shared_scope import retire_marker_entries

    project = LockFile(lockfile_version="1", generated_at="2026-01-01T00:00:00+00:00")
    project.local_deployed_files = [_EARLIER]  # the HOME project records _local/home
    (home / "apm.lock.yaml").write_text(project.to_yaml(), encoding="utf-8")
    (home / _EARLIER).parent.mkdir(parents=True)
    (home / _EARLIER).write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    entries = _write_entries(home, f"bash $HOME/{_EARLIER}")
    targets = [KNOWN_TARGETS["claude"].for_scope(user_scope=True)]
    markers = frozenset({"_local/home"})

    unproven = retire_marker_entries(home, targets, markers)

    assert unproven["errors"] == 0, unproven
    assert _remaining(home) == entries  # the marker is only the other scope's record

    proven = retire_marker_entries(home, targets, markers, retire=lambda entry: True)

    assert proven["errors"] == 0, proven
    config = home / ".claude" / "settings.json"
    assert not config.exists() or _remaining(home) == []
