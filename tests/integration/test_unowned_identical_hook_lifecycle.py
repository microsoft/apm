"""APMLifecycle: an entry identical to a plain-command hook is never duplicated (#7843).

PROMISE: ownership.preserve_unowned and outcome.printed_remedy_converges. APM never
writes a second copy of a hook entry it cannot prove it owns, never claims it, and
says so; audit counts it, and uninstall leaves it (source: issue #7843).
CELL: OP=install|audit|uninstall SRC=local PRIM=hook(merged) SCOPE=project
PROV=record-missing|clone-without-record|user-written|record-unreadable
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from apm_cli.integration.hook_command_paths import hook_scripts_parent
from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.integration._install_audit_replay_kit import tree_digest
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned", "P-LAW-outcome.printed_remedy_converges"
    ),
]

_TARGETS = sorted(_MERGE_HOOK_TARGETS)
_PLAIN = "echo hi"


@dataclass(frozen=True)
class _World:
    root: Path
    env: dict[str, str]
    runner: ApmLifecycleRunner
    config: str
    record: str

    def run(self, *args: str, code: int = 0) -> str:
        result: CommandResult = self.runner.run(args, cwd=self.root, env=self.env)
        output = result.stdout + result.stderr
        assert result.returncode == code, output
        assert output.isascii()
        return output

    def copies(self, command: str = _PLAIN) -> int:
        path = self.root / self.config
        return path.read_text(encoding="utf-8").count(command) if path.exists() else 0

    def owned(self) -> bool:
        path = self.root / self.record
        return path.exists() and "_apm_source" in path.read_text(encoding="utf-8")

    def kept_lines(self, output: str) -> list[str]:
        joined = " ".join(output.split())
        return [part for part in joined.split("[i] ")[1:] if part.startswith("Kept ")]


def _world(tmp_path: Path, apm_binary_path: Path, target: str, command: str = _PLAIN) -> _World:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    hooks = isolated.work_root / "hookpkg" / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    (hooks.parents[1] / "apm.yml").write_text("name: hookpkg\nversion: 1.0.0\n", encoding="utf-8")
    (hooks / "run.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    (hooks / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8"
    )
    root = isolated.work_root / "consumer"
    root.mkdir()
    (root / "apm.yml").write_text(
        f"name: consumer\nversion: 1.0.0\ntargets: [{target}]\n"
        "dependencies:\n  apm:\n    - ../hookpkg\n",
        encoding="utf-8",
    )
    root_dir = KNOWN_TARGETS[target].root_dir
    return _World(
        root=root,
        env=isolated.subprocess_env(),
        runner=ApmLifecycleRunner((str(apm_binary_path),)),
        config=f"{root_dir}/{_MERGE_HOOK_TARGETS[target].config_filename}",
        record=f"{root_dir}/{_APM_HOOKS_SIDECAR}",
    )


def _clone(world: _World, name: str, *files: str) -> _World:
    """A second checkout beside the first, holding only *files*."""
    root = world.root.parent / name
    for file in files:
        (root / file).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(world.root / file, root / file)
    return replace(world, root=root)


def _assert_kept_unowned(world: _World) -> None:
    before = (world.root / world.config).read_bytes()
    for _ in range(2):
        kept = world.kept_lines(world.run("install"))
        assert len(kept) == 1 and world.config in kept[0]
        assert "PreToolUse" in kept[0] or "BeforeTool" in kept[0] or "preToolUse" in kept[0]
        assert (world.root / world.config).read_bytes() == before
        assert world.copies() == 1
        assert not world.owned()
        world.run("audit", "--ci")


@pytest.mark.parametrize("target", _TARGETS)
def test_a_missing_record_leaves_one_unowned_entry(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = _world(tmp_path, apm_binary_path, target)
    world.run("install")
    (world.root / world.record).unlink()

    _assert_kept_unowned(world)


@pytest.mark.parametrize("target", _TARGETS)
def test_a_clone_without_the_record_leaves_one_unowned_entry(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = _world(tmp_path, apm_binary_path, target)
    world.run("install")

    _assert_kept_unowned(_clone(world, "teammate", "apm.yml", "apm.lock.yaml", world.config))


@pytest.mark.parametrize("target", _TARGETS)
def test_a_user_written_identical_entry_survives_uninstall(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    seed = _world(tmp_path, apm_binary_path, target)
    seed.run("install")
    world = _clone(seed, "user", "apm.yml", seed.config)

    _assert_kept_unowned(world)
    kept = world.kept_lines(world.run("uninstall", "../hookpkg"))

    assert len(kept) == 1 and world.config in kept[0]
    assert world.copies() == 1


@pytest.mark.parametrize("target", _TARGETS)
def test_the_step_the_kept_line_prints_hands_the_entry_to_apm(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = _world(tmp_path, apm_binary_path, target)
    world.run("install")
    (world.root / world.record).unlink()
    kept = world.kept_lines(world.run("install"))
    assert "To let APM manage it, remove the entry, then re-run." in kept[0]

    path = world.root / world.config
    config = json.loads(path.read_text(encoding="utf-8"))
    config[_MERGE_HOOK_TARGETS[target].event_container_key] = {}
    path.write_text(json.dumps(config), encoding="utf-8")

    assert not world.kept_lines(world.run("install"))
    assert path.read_text(encoding="utf-8").count(_PLAIN) == 1
    assert world.owned()
    world.run("audit", "--ci")


@pytest.mark.parametrize("command", [_PLAIN, "./run.sh"])
@pytest.mark.parametrize("target", _TARGETS)
def test_an_unreadable_record_refuses_and_the_printed_step_converges(
    tmp_path: Path, apm_binary_path: Path, target: str, command: str
) -> None:
    world = _world(tmp_path, apm_binary_path, target, command)
    world.run("install")
    before = (world.root / world.config).read_bytes()
    (world.root / world.record).write_text("{bad", encoding="utf-8")
    project = tree_digest(world.root)  # apm.yml, lock, config, record, scripts: every file

    refused = " ".join(world.run("install", code=1).split())

    assert f"Refusing to change {world.record}" in refused
    assert f"Fix or remove {world.record}, then re-run." in refused
    assert tree_digest(world.root) == project
    (world.root / world.record).unlink()
    world.run("install")
    assert (world.root / world.config).read_bytes() == before
    world.run("audit", "--ci")


_NOT_REGULAR = "Refusing to merge hooks into a config that is not a regular file: {record}."
_STEP = re.compile(r"remove it, then run the same '(apm install[^']*)' command again")


def _fifo_safe_tree(root: Path) -> dict[str, object]:
    """Every entry under *root*: a regular file's bytes, any other entry's kind (lstat),
    so a FIFO is compared without ever being opened."""
    tree: dict[str, object] = {}
    for path in sorted(root.rglob("*")):
        mode = os.lstat(path).st_mode
        rel = path.relative_to(root).as_posix()
        tree[rel] = path.read_bytes() if stat.S_ISREG(mode) else stat.S_IFMT(mode)
    return tree


def _printed_step(refused: str) -> list[str]:
    """The owner's step for a record that is not a regular file, as argv after 'apm'."""
    step = _STEP.search(refused)
    assert step, refused
    return shlex.split(step.group(1))[1:]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are unavailable")
def test_a_record_that_is_no_regular_file_is_refused_without_blocking(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7843 regression: a FIFO ownership record refuses through the one hook-config
    owner (never blocking on the pipe) with its step; removing the record and running
    that step exactly as printed converges, and audit --ci passes."""
    world = _world(tmp_path, apm_binary_path, "claude")
    world.run("install")
    before = (world.root / world.config).read_bytes()
    (world.root / world.record).unlink()
    os.mkfifo(world.root / world.record)
    tree = _fifo_safe_tree(world.root)

    refused = " ".join(world.run("install", code=1).split())

    assert _NOT_REGULAR.format(record=world.record) in refused, refused
    assert _fifo_safe_tree(world.root) == tree  # every file byte-identical, the FIFO kept
    assert (world.root / world.config).read_bytes() == before
    (world.root / world.record).unlink()  # the step's first half: remove it
    world.run(*_printed_step(refused))
    assert (world.root / world.config).read_bytes() == before
    world.run("audit", "--ci")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are unavailable")
def test_a_user_record_that_is_no_regular_file_names_the_g_step_that_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The same refusal under -g: the step keeps -g, so run as printed it repairs the
    user installation, not a project."""
    world = _world(tmp_path, apm_binary_path, "claude")
    home = Path(world.env["HOME"])
    package = str(world.root.parent / "hookpkg")
    user = replace(world, root=home)
    user.run("install", "-g", package, "--target", "claude")
    record = home / ".claude" / _APM_HOOKS_SIDECAR
    config = home / ".claude" / _MERGE_HOOK_TARGETS["claude"].config_filename
    before = config.read_bytes()
    record.unlink()
    os.mkfifo(record)
    tree = _fifo_safe_tree(home)  # ~/.claude and ~/.apm (lock, records) alike

    refused = " ".join(user.run("install", "-g", code=1).split())

    assert _NOT_REGULAR.format(record=f"~/.claude/{_APM_HOOKS_SIDECAR}") in refused, refused
    assert _fifo_safe_tree(home) == tree
    step = _printed_step(refused)
    assert "-g" in step, refused
    record.unlink()
    user.run(*step)
    assert config.read_bytes() == before


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are unavailable")
def test_a_first_install_meeting_a_record_that_is_no_regular_file_is_refused_by_its_owner(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A FIFO .claude/apm-hooks.json met by the FIRST `apm install ../hookpkg`: the one
    owner refuses it and names its step, the same command; nothing is installed. Run as
    printed once the record is removed, it installs the package (#8001)."""
    world = _world(tmp_path, apm_binary_path, "claude")
    (world.root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8"
    )
    manifest = (world.root / "apm.yml").read_bytes()
    (world.root / world.record).parent.mkdir(parents=True)
    os.mkfifo(world.root / world.record)
    tree = _fifo_safe_tree(world.root)

    command = ("install", "../hookpkg", "--target", "claude")
    refused = " ".join(world.run(*command, code=1).split())

    assert _NOT_REGULAR.format(record=world.record) in refused, refused
    assert _printed_step(refused) == ["install"], refused
    assert _fifo_safe_tree(world.root) == tree
    assert (world.root / "apm.yml").read_bytes() == manifest
    assert not (world.root / world.config).exists()
    (world.root / world.record).unlink()  # the step: remove it, then the same command
    world.run(*command)
    assert world.copies() == 1 and world.owned()
    assert "../hookpkg" in (world.root / "apm.yml").read_text(encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need a privilege on Windows")
@pytest.mark.parametrize("target", _TARGETS)
def test_a_record_that_is_a_dead_link_refuses_and_the_printed_step_converges(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Keeping the entry past the dead link would exit 0 and leave audit failing for good."""
    world = _world(tmp_path, apm_binary_path, target)
    world.run("install")
    record = world.root / world.record
    before = (world.root / world.config).read_bytes()
    record.unlink()
    record.symlink_to("nowhere.json")
    project = tree_digest(world.root)

    refused = " ".join(world.run("install", code=1).split())

    named = f"Fix or remove {world.record}, then re-run."
    if target == "cursor":  # its preflight refuses any linked file, in its own words
        named = f"{world.record} -> nowhere.json. Replace it with a regular file or remove it"
    assert named in refused
    assert tree_digest(world.root) == project
    assert record.is_symlink()
    record.unlink()
    world.run("install")
    assert (world.root / world.config).read_bytes() == before
    world.run("audit", "--ci")


@pytest.mark.parametrize("target", _TARGETS)
def test_a_packaged_script_entry_is_adopted_again(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = _world(tmp_path, apm_binary_path, target, "./run.sh")
    world.run("install")
    before = (world.root / world.config).read_bytes()
    (world.root / world.record).unlink()

    assert not world.kept_lines(world.run("install"))

    assert (world.root / world.config).read_bytes() == before
    assert world.owned()
    world.run("audit", "--ci")


def _add_package(world: _World, name: str, event: str, command: str) -> None:
    hooks = world.root.parent / name / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    (hooks.parents[1] / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="utf-8")
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    (hooks / "hooks.json").write_text(json.dumps({"hooks": {event: [entry]}}), encoding="utf-8")
    manifest = world.root / "apm.yml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + f"    - ../{name}\n", "utf-8")


@pytest.mark.parametrize("target", _TARGETS)
def test_a_hook_running_another_packages_script_is_kept_and_passes_audit(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Audit asks what install asks: only a package's own script makes its entry APM's."""
    world = _world(tmp_path, apm_binary_path, target, "./run.sh")
    root_dir = KNOWN_TARGETS[target].root_dir
    script = f"{hook_scripts_parent(target, root_dir)}hookpkg/run.sh"
    _add_package(world, "other", "PostToolUse", f"bash {script}")
    world.run("install")
    path = world.root / world.config
    before = path.read_bytes()
    assert f"bash {script}".encode() in before
    (world.root / world.record).unlink()

    kept = world.kept_lines(world.run("install"))

    assert len(kept) == 1 and "other's hook" in kept[0]  # hookpkg's own entry is adopted
    assert path.read_bytes() == before
    world.run("audit", "--ci")


@pytest.mark.parametrize("target", _TARGETS)
def test_a_hook_running_a_companion_script_is_adopted_again(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A file copied beside the package's script is the package's too, so its hook is APM's."""
    world = _world(tmp_path, apm_binary_path, target, "./bin/run.sh")
    hooks = world.root.parent / "hookpkg" / ".apm" / "hooks"
    (hooks / "bin").mkdir()
    for name in ("run.sh", "helper.sh"):
        (hooks / "bin" / name).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    world.run("install")
    (helper,) = (world.root / KNOWN_TARGETS[target].root_dir).rglob("helper.sh")
    command = f"bash {helper.relative_to(world.root).as_posix()}"
    source = json.loads((hooks / "hooks.json").read_text(encoding="utf-8"))
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    source["hooks"]["PostToolUse"] = [entry]
    (hooks / "hooks.json").write_text(json.dumps(source), encoding="utf-8")
    world.run("install")
    path, record = world.root / world.config, world.root / world.record
    config, rows = path.read_bytes(), json.loads(record.read_text(encoding="utf-8"))
    assert command.encode() in config
    record.unlink()

    assert not world.kept_lines(world.run("install"))

    assert path.read_bytes() == config
    assert json.loads(record.read_text(encoding="utf-8")) == rows
    world.run("audit", "--ci")


@pytest.mark.parametrize(
    ("target", "variable"), [("claude", "CLAUDE_CONFIG_DIR"), ("codex", "CODEX_HOME")]
)
def test_a_script_hook_under_a_relocated_root_is_kept_and_passes_audit(
    tmp_path: Path, apm_binary_path: Path, target: str, variable: str
) -> None:
    """Install adopts no script hook under a relocated root, so audit asks for no record."""
    world = _world(tmp_path, apm_binary_path, target, "./run.sh")
    relocated = tmp_path / "relocated"
    relocated.mkdir()
    world.env[variable] = str(relocated)
    world.run("install", "-g", str(world.root.parent / "hookpkg"), "--target", target)
    config = relocated / _MERGE_HOOK_TARGETS[target].config_filename
    before = config.read_bytes()
    assert before.count(b"run.sh") == 1
    (relocated / _APM_HOOKS_SIDECAR).unlink()

    kept = world.kept_lines(world.run("install", "-g"))

    assert len(kept) == 1 and "it is identical to hookpkg's hook" in kept[0]
    assert config.read_bytes() == before
    replace(world, root=Path(world.env["HOME"]) / ".apm").run("audit", "--ci")


@pytest.mark.parametrize("target", _TARGETS)
def test_a_script_hook_missing_from_a_readable_record_is_not_duplicated(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """The record proves the package's other entry, so this one is not adopted, nor repeated."""
    world = _world(tmp_path, apm_binary_path, target, "./run.sh")
    source = world.root.parent / "hookpkg" / ".apm" / "hooks" / "hooks.json"
    both = json.loads(source.read_text(encoding="utf-8"))
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": _PLAIN}]}
    both["hooks"]["PostToolUse"] = [entry]
    source.write_text(json.dumps(both), encoding="utf-8")
    world.run("install")
    path, record = world.root / world.config, world.root / world.record
    before = json.loads(path.read_text(encoding="utf-8"))
    rows = json.loads(record.read_text(encoding="utf-8"))
    lost = [event for event, entries in rows.items() if "run.sh" in json.dumps(entries)]
    assert len(lost) == 1 and len(rows) == 2
    del rows[lost[0]]
    record.write_text(json.dumps(rows), encoding="utf-8")

    kept = world.kept_lines(world.run("install"))

    assert len(kept) == 1 and "run.sh" in kept[0]
    assert json.loads(path.read_text(encoding="utf-8")) == before
    world.run("audit", "--ci")


def test_a_script_hook_with_reordered_keys_is_kept_and_passes_audit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Adoption is byte-exact; the same content in another key order is kept, not repeated."""
    world = _world(tmp_path, apm_binary_path, "claude", "./run.sh")
    world.run("install")
    path = world.root / world.config
    config = json.loads(path.read_text(encoding="utf-8"))
    (entry,) = config["hooks"]["PreToolUse"]
    config["hooks"]["PreToolUse"] = [dict(reversed(entry.items()))]
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    before = path.read_bytes()
    (world.root / world.record).unlink()

    assert len(world.kept_lines(world.run("install"))) == 1

    assert path.read_bytes() == before
    assert not world.owned()
    world.run("audit", "--ci")


@pytest.mark.parametrize("target", ["claude", "cursor"])
def test_a_near_match_does_not_satisfy_the_hook(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Only identical content counts: an edited entry still fails audit."""
    world = _world(tmp_path, apm_binary_path, target)
    world.run("install")
    (world.root / world.record).unlink()
    path = world.root / world.config
    path.write_text(path.read_text(encoding="utf-8").replace("echo hi", "echo hi there"), "utf-8")
    edited = path.read_bytes()

    output = " ".join(world.run("audit", "--ci", code=1).split())

    assert f"modified: {world.config}" in output
    assert path.read_bytes() == edited
