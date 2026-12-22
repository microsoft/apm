"""APMLifecycle: ``apm update -g`` records a narrowed selection as install does (#7507).

PROMISE: update and install reach one state; after ``update -g`` an install changes
no file (only the root update emptied comes back, as on main) and a second one changes
no byte (I2) (source: issue #7507, install/frozen_selection.frozen_selection_changes).
CELL: OP=install-g,update-g-y,install-g-frozen,install-g(x2),install-g-frozen SRC=local PRIM=skill+hook+mcp SCOPE=user
TGT=claude+copilot SELECT=targets:[copilot] added after install (~/.claude emptied | holding
a user file) | none (control) POLICY=enforcing(block)
PROMISE: a user-scope ``install --frozen`` never creates a target root, even for a
moment (#7533, install/phases/targets.py).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import (
    ArtifactDiff,
    ArtifactSnapshotSet,
    assert_snapshot_set_unchanged,
)
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I2", "P-LAW-outcome.status_matches_state"),
]

_SERVER = "echo-srv"
_PRODUCER_MANIFEST = (
    "name: producer\nversion: 1.0.0\ndescription: Producer\n"
    "dependencies:\n  mcp:\n    - name: echo-srv\n      registry: false\n"
    "      transport: stdio\n      command: echo\n      args: [hi]\n"
)
_HOOKS = {
    "hooks": {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/check.sh"}]}
        ]
    }
}


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _assert_output_oracles(result: CommandResult) -> None:
    """I6 ASCII and I9 no duplicate status lines per stream."""
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), _evidence(result)
        lines = [line.strip() for line in stream.splitlines() if line.lstrip().startswith("[")]
        assert len(lines) == len(set(lines)), _evidence(result)


def _write_producer(root: Path) -> None:
    root.mkdir(parents=True)
    (root / "apm.yml").write_text(_PRODUCER_MANIFEST, encoding="utf-8")
    for name in ("s0", "s1"):
        skill = root / ".apm" / "skills" / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: d\n---\nBody\n", encoding="utf-8")
    hooks = root / ".apm" / "hooks" / "pre.json"
    hooks.parent.mkdir(parents=True)
    hooks.write_text(json.dumps(_HOOKS), encoding="utf-8")
    script = root / "scripts" / "check.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)


_POLICY = (
    "name: org-policy\nversion: 1.0.0\nenforcement: block\n"
    "dependencies:\n  deny: ['blocked-org/**']\n"
)
_PARKED = "Parked native plugin"


class _RootWatch:
    """Poll for *root* while a command runs: catches a create-then-remove too."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.seen = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._poll, daemon=True)

    def _poll(self) -> None:
        while not self._stop.is_set():
            if os.path.lexists(self.root):
                self.seen = True
            time.sleep(0.001)

    def __enter__(self) -> _RootWatch:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join()


_CONTROL_LOCK = Path(__file__).parent / "goldens" / "update_selection_control_lock.yaml"


def _masked_lock(home: Path, producer: Path) -> str:
    """The user lockfile with the world's producer path and the APM version masked."""
    text = (home / ".apm" / "apm.lock.yaml").read_text(encoding="utf-8")
    text = text.replace(producer.as_posix(), "<PRODUCER>")
    return re.sub(r"(?m)^apm_version: .*$", "apm_version: <VERSION>", text)


@pytest.mark.parametrize("case", ["narrowed", "user-file", "control"])
def test_update_records_the_declared_selection_so_install_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    home = isolated.home

    def apm(*args: str) -> CommandResult:
        result = runner.run(args, cwd=home, env=env)
        _assert_output_oracles(result)
        assert result.returncode == 0, _evidence(result)
        return result

    producer = isolated.work_root / "producer"
    _write_producer(producer)
    for harness in (".claude", ".copilot", ".apm"):
        (home / harness).mkdir(parents=True, exist_ok=True)
    user_file = home / ".claude" / "notes.md"
    if case == "user-file":
        user_file.write_text("mine\n", encoding="utf-8")
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(
        "name: org-policy\nversion: 1.0.0\nenforcement: block\n"
        "dependencies:\n  deny: ['blocked-org/**']\n",
        encoding="utf-8",
    )
    apm("config", "set", "policy-source", str(policy))
    manifest = home / ".apm" / "apm.yml"
    manifest.write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        f"dependencies:\n  apm:\n    - path: {producer.as_posix()}\n",
        encoding="utf-8",
    )
    apm("install", "-g")
    narrowed = case != "control"
    if narrowed:
        # GIVEN: the installed dependency is narrowed to Copilot afterwards.
        manifest.write_text(
            manifest.read_text(encoding="utf-8") + "      targets: [copilot]\n",
            encoding="utf-8",
        )

    updated = apm("update", "-g", "-y")

    lock = yaml.safe_load((home / ".apm" / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row,) = lock["dependencies"]
    assert row.get("target_subset") == (["copilot"] if narrowed else None), _evidence(updated)
    if narrowed:
        assert not (home / ".claude" / "skills" / "s0").exists(), _evidence(updated)
    if case == "user-file":
        # A root holding a user file stays, the file untouched, as on main.
        assert user_file.read_text(encoding="utf-8") == "mine\n", _evidence(updated)
    if case == "control":
        assert _masked_lock(home, producer) == _CONTROL_LOCK.read_text(encoding="utf-8")
    after_update = ArtifactSnapshotSet.capture({"home": home})

    # THEN: a frozen install right after update changes nothing and never creates
    # the emptied root, not even for a moment (#7533).
    claude_root = home / ".claude"
    gone = not claude_root.exists()
    with _RootWatch(claude_root) as watch:
        frozen = apm("install", "-g", "--frozen")
    assert not (gone and watch.seen), f"~/.claude was created: {_evidence(frozen)}"
    assert_snapshot_set_unchanged(after_update, ArtifactSnapshotSet.capture({"home": home}))
    # The first plain install re-creates exactly the root update emptied, as main
    # does (an empty ~/.claude is how Claude Code is detected; #7542 tracks it).
    first = apm("install", "-g")
    assert "Cleaned" not in first.stdout, _evidence(first)
    settled = ArtifactSnapshotSet.capture({"home": home})
    assert after_update.snapshot("home").diff(settled.snapshot("home")) == ArtifactDiff(
        added=frozenset({".claude"} if gone else ()),
        removed=frozenset(),
        changed=frozenset(),
    ), _evidence(first)
    # From there, install and a frozen install change no file and no directory.
    for attempt in (("install", "-g"), ("install", "-g", "--frozen")):
        installed = apm(*attempt)
        assert "Cleaned" not in installed.stdout, _evidence(installed)
        assert_snapshot_set_unchanged(settled, ArtifactSnapshotSet.capture({"home": home}))
    if case == "control":
        assert _masked_lock(home, producer) == _CONTROL_LOCK.read_text(encoding="utf-8")
        # A frozen install restores exactly what the lock records under a missing
        # root (the fresh-machine contract, as on main): every file comes back byte
        # equal, only APM's own receipt of the re-merged config is rewritten, and a
        # second frozen run changes nothing.
        before_loss = ArtifactSnapshotSet.capture({"home": home})
        shutil.rmtree(claude_root)
        replayed = apm("install", "-g", "--frozen")
        assert "Deployed files verified against apm.lock.yaml" in replayed.stdout, _evidence(
            replayed
        )
        restored = ArtifactSnapshotSet.capture({"home": home})
        diff = before_loss.snapshot("home").diff(restored.snapshot("home"))
        assert not diff.added and not diff.removed, _evidence(replayed)
        assert all(path.startswith(".apm/deployment-receipts/") for path in diff.changed), (
            diff,
            _evidence(replayed),
        )
        again = apm("install", "-g", "--frozen")
        assert "Deployed files verified against apm.lock.yaml" in again.stdout, _evidence(again)
        assert_snapshot_set_unchanged(restored, ArtifactSnapshotSet.capture({"home": home}))


_NOTES = (
    "dependencies:\n  mcp:\n    - name: notes\n      registry: false\n"
    "      transport: http\n      url: http://127.0.0.1:9/notes\n"
)


def _pinned_user_world(tmp_path: Path, apm_binary_path: Path) -> tuple[Path, Any]:
    """A policy-on user scope declaring ``notes``; only git on PATH, so no host harness
    CLI feeds runtime discovery."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    pinned = isolated.root / "pinned-bin"
    pinned.mkdir()
    git = shutil.which("git")
    assert git is not None
    (pinned / "git").symlink_to(git)
    env = isolated.subprocess_env(
        overrides={"PATH": os.pathsep.join([str(pinned), "/usr/bin", "/bin"])}
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    home = isolated.home

    def apm(*args: str) -> CommandResult:
        result = runner.run(args, cwd=home, env=env)
        _assert_output_oracles(result)
        assert result.returncode == 0, _evidence(result)
        return result

    policy = isolated.work_root / "org-policy.yml"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(_POLICY, encoding="utf-8")
    apm("config", "set", "policy-source", str(policy))
    (home / ".apm").mkdir(parents=True, exist_ok=True)
    (home / ".apm" / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ntargets: [claude, codex]\n{_NOTES}", encoding="utf-8"
    )
    return home, apm


def test_a_root_install_created_keeps_selecting_its_runtime_once_targets_go(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """An install keeps the user-scope root it created, as main does: once ``targets:``
    go, the root still selects its runtime and the runtime's MCP entry stays (#7532 review).
    """
    home, apm = _pinned_user_world(tmp_path, apm_binary_path)
    manifest = home / ".apm" / "apm.yml"
    first = apm("install", "-g")
    claude_config = home / ".claude.json"
    assert "notes" in json.loads(claude_config.read_text(encoding="utf-8"))["mcpServers"], (
        _evidence(first)
    )
    # The root the install created stays, as on main: it is how Claude Code is detected.
    assert (home / ".claude").is_dir(), _evidence(first)

    # WHEN: the targets go; the runtimes on disk select again.
    manifest.write_text(f"name: user\nversion: 1.0.0\n{_NOTES}", encoding="utf-8")
    second = apm("install", "-g")

    assert "Claude Code" in second.stdout, _evidence(second)
    assert ".claude.json" not in second.stdout, _evidence(second)
    servers = json.loads(claude_config.read_text(encoding="utf-8"))["mcpServers"]
    assert servers["notes"]["url"] == "http://127.0.0.1:9/notes", _evidence(second)
    assert (home / ".claude").is_dir(), _evidence(second)


def test_a_frozen_install_restores_a_missing_codex_root_as_main_does(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Frozen restores the Codex MCP entry the lock records under a missing ``~/.codex``,
    byte-equal to what main restores, now that a frozen run creates no root up front;
    a second frozen run changes nothing (#7533 review)."""
    home, apm = _pinned_user_world(tmp_path, apm_binary_path)
    first = apm("install", "-g")
    codex_config = home / ".codex" / "config.toml"
    assert "notes" in codex_config.read_text(encoding="utf-8"), _evidence(first)
    before_loss = ArtifactSnapshotSet.capture({"home": home})

    shutil.rmtree(home / ".codex")
    replayed = apm("install", "-g", "--frozen")

    assert "notes" in codex_config.read_text(encoding="utf-8"), _evidence(replayed)
    restored = ArtifactSnapshotSet.capture({"home": home})
    diff = before_loss.snapshot("home").diff(restored.snapshot("home"))
    assert not diff.added and not diff.removed, (diff, _evidence(replayed))
    assert all(path.startswith(".apm/deployment-receipts/") for path in diff.changed), (
        diff,
        _evidence(replayed),
    )
    again = apm("install", "-g", "--frozen")
    assert again.returncode == 0, _evidence(again)
    assert_snapshot_set_unchanged(restored, ArtifactSnapshotSet.capture({"home": home}))


_PRIMITIVES = {
    "agent": ("add_agent", "---\nname: helper\ndescription: d\n---\nHelp.\n"),
    "command": ("add_command", "---\ndescription: d\n---\nRun it.\n"),
    "instruction": ("add_instruction", "---\napplyTo: '**'\n---\nKeep it short.\n"),
    "prompt": ("add_prompt", "---\ndescription: d\n---\nAsk it.\n"),
}


@pytest.mark.parametrize("primitive", sorted(_PRIMITIVES))
def test_a_frozen_install_restores_a_single_primitive_claude_root(
    tmp_path: Path, apm_binary_path: Path, primitive: str
) -> None:
    """A package of one primitive kind (agents, commands, instructions or prompts) whose
    ``~/.claude`` was deleted: frozen restores what the lock records under it, as main
    does, though those integrators skip a missing root; a second frozen run changes
    nothing (#7533 review)."""
    home, apm = _pinned_user_world(tmp_path, apm_binary_path)
    sources = LocalPackageFactory(home.parent / "sources")
    package = sources.create("solo")
    method, content = _PRIMITIVES[primitive]
    getattr(sources, method)(package, "helper", content)
    (home / ".claude").mkdir(exist_ok=True)
    (home / ".apm" / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude]\n"
        f"dependencies:\n  apm:\n    - path: {package.root.as_posix()}\n",
        encoding="utf-8",
    )
    first = apm("install", "-g")
    deployed = sorted(p for p in (home / ".claude").rglob("*") if p.is_file())
    assert deployed, _evidence(first)
    before_loss = ArtifactSnapshotSet.capture({"home": home})

    shutil.rmtree(home / ".claude")
    replayed = apm("install", "-g", "--frozen")

    assert all(path.is_file() for path in deployed), _evidence(replayed)
    restored = ArtifactSnapshotSet.capture({"home": home})
    diff = before_loss.snapshot("home").diff(restored.snapshot("home"))
    assert not diff.added and not diff.removed, (diff, _evidence(replayed))
    assert all(path.startswith(".apm/deployment-receipts/") for path in diff.changed), (
        diff,
        _evidence(replayed),
    )
    again = apm("install", "-g", "--frozen")
    assert again.returncode == 0, _evidence(again)
    assert_snapshot_set_unchanged(restored, ArtifactSnapshotSet.capture({"home": home}))


def _skills_package(root: Path, name: str, skills: tuple[str, ...], deps: str = "") -> Path:
    package = root / name
    (package / ".apm").mkdir(parents=True)
    (package / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n{deps}", encoding="utf-8")
    for skill in skills:
        path = package / ".apm" / "skills" / skill / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"---\nname: {skill}\ndescription: d\n---\nBody\n", encoding="utf-8")
    return package


def test_an_unchanged_update_with_a_merged_selection_is_main_s_no_op(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The root selects ``[alpha]`` of a shared package and a parent selects ``[gamma]``;
    the lock records the merged selection. An unchanged update compares the resolved
    selection, so it is main's no-op: one line, no pipeline pass, no byte (#7532 review).
    """
    home, apm = _pinned_user_world(tmp_path, apm_binary_path)
    sources = home.parent / "sources"
    shared = _skills_package(sources, "shared", ("alpha", "beta", "gamma"))
    parent = _skills_package(
        sources,
        "parent",
        (),
        f"dependencies:\n  apm:\n    - path: {shared.as_posix()}\n      skills: [gamma]\n",
    )
    (home / ".claude").mkdir(exist_ok=True)
    (home / ".apm" / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        f"    - path: {shared.as_posix()}\n      skills: [alpha]\n"
        f"    - path: {parent.as_posix()}\n",
        encoding="utf-8",
    )
    first = apm("install", "-g")
    assert (home / ".claude" / "skills" / "gamma" / "SKILL.md").is_file(), _evidence(first)
    installed = ArtifactSnapshotSet.capture({"home": home})

    updated = apm("update", "-g", "-y")

    assert "All dependencies already at their latest matching refs." in updated.stdout, _evidence(
        updated
    )
    assert "(files unchanged)" not in updated.stdout, _evidence(updated)
    assert "No dependency changes were applied." not in updated.stdout, _evidence(updated)
    assert_snapshot_set_unchanged(installed, ArtifactSnapshotSet.capture({"home": home}))


def test_update_records_a_dev_dependency_narrowing_so_install_changes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A devDependencies entry narrowed to ``targets: [copilot]``: update records it as
    install does, so the next install changes no byte (#7532 review)."""
    home, apm = _pinned_user_world(tmp_path, apm_binary_path)
    producer = home.parent / "producer"
    _write_producer(producer)
    for harness in (".claude", ".copilot"):
        (home / harness).mkdir(exist_ok=True)
    manifest = home / ".apm" / "apm.yml"
    manifest.write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        f"devDependencies:\n  apm:\n    - path: {producer.as_posix()}\n",
        encoding="utf-8",
    )
    first = apm("install", "-g")
    assert (home / ".claude" / "skills" / "s0" / "SKILL.md").is_file(), _evidence(first)
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + "      targets: [copilot]\n", encoding="utf-8"
    )

    updated = apm("update", "-g", "-y")

    lock = yaml.safe_load((home / ".apm" / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row,) = lock["dependencies"]
    assert row.get("target_subset") == ["copilot"], _evidence(updated)
    assert not (home / ".claude" / "skills" / "s0").exists(), _evidence(updated)
    after_update = ArtifactSnapshotSet.capture({"home": home})
    # The next install cleans nothing; it re-creates only the root update emptied,
    # as main does (#7542), and a second install changes nothing.
    installed = apm("install", "-g")
    assert "Cleaned" not in installed.stdout, _evidence(installed)
    settled = ArtifactSnapshotSet.capture({"home": home})
    assert after_update.snapshot("home").diff(settled.snapshot("home")) == ArtifactDiff(
        added=frozenset({".claude"}), removed=frozenset(), changed=frozenset()
    ), _evidence(installed)
    again = apm("install", "-g")
    assert "Cleaned" not in again.stdout, _evidence(again)
    assert_snapshot_set_unchanged(settled, ArtifactSnapshotSet.capture({"home": home}))


def test_a_frozen_install_never_creates_a_shared_claude_copilot_folder(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``CLAUDE_CONFIG_DIR`` and ``COPILOT_HOME`` name one folder; a skills dependency
    narrowed to ``[copilot]`` empties it and the install removes it. A frozen install then
    never creates it, not even for a moment, and a repeat changes nothing (#7533)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    home = isolated.home
    shared = home / "shared"
    env = isolated.subprocess_env(
        overrides={"CLAUDE_CONFIG_DIR": str(shared), "COPILOT_HOME": str(shared)}
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    def apm(*args: str) -> CommandResult:
        result = runner.run(args, cwd=home, env=env)
        _assert_output_oracles(result)
        assert result.returncode == 0, _evidence(result)
        return result

    producer = _skills_package(isolated.work_root, "producer", ("s0",))
    (home / ".apm").mkdir(parents=True, exist_ok=True)
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="utf-8")
    apm("config", "set", "policy-source", str(policy))
    manifest = home / ".apm" / "apm.yml"
    manifest.write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        f"dependencies:\n  apm:\n    - path: {producer.as_posix()}\n",
        encoding="utf-8",
    )
    first = apm("install", "-g")
    assert (shared / "skills" / "s0" / "SKILL.md").is_file(), _evidence(first)
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + "      targets: [copilot]\n", encoding="utf-8"
    )
    narrowed = apm("install", "-g")
    assert not shared.exists(), _evidence(narrowed)
    settled = ArtifactSnapshotSet.capture({"home": home})

    for _ in range(2):
        with _RootWatch(shared) as watch:
            frozen = apm("install", "-g", "--frozen")
        assert not watch.seen, f"the shared folder was created: {_evidence(frozen)}"
        assert_snapshot_set_unchanged(settled, ArtifactSnapshotSet.capture({"home": home}))
