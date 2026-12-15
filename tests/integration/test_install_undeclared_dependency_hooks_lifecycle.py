"""Install retires the merged hooks of a dependency apm.yml no longer declares (#5057).

PROMISE: P-OWN-orphan-package-selection -- when ``apm install`` finds that a
dependency is no longer declared, it removes the merged hook entries APM
recorded for that dependency, as ``apm uninstall`` does, and keeps every entry
APM did not write (source: #5057 scope).
CELL: OP=install SRC=local PRIM=hook(merged) SCOPE=project TGT=claude
GRAPH=direct-dependency-removed-from-manifest
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, lock_bytes, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-orphan-package-selection", "P-INV-I1", "P-INV-I2"),
]

_USER_ENTRY = {"matcher": "Mine", "hooks": [{"type": "command", "command": "true"}]}


def _hook_package(root: Path, name: str, matcher: str) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hook = {"matcher": matcher, "hooks": [{"type": "command", "command": f"echo {name}"}]}
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": {"PreToolUse": [hook]}}))


def _script_hook_package(root: Path, name: str) -> None:
    """A hook that runs a packaged script, deployable to every hook target."""
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hook = {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": f"bash ./scripts/{name}.sh"}],
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": {"PreToolUse": [hook]}}))
    write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", "#!/bin/bash\necho guard\n")


def _residue(world: ReplayWorld, root: str, script: str) -> list[str]:
    """Files under *root* that are, or name, the package script."""
    base = world.project / root
    return sorted(
        path.relative_to(world.project).as_posix()
        for path in base.rglob("*")
        if path.is_file() and (path.name == script or script in path.read_text(encoding="utf-8"))
    )


def _manifest(world: ReplayWorld, names: list[str], targets: tuple[str, ...] = ("claude",)) -> None:
    manifest = {
        "name": "proj",
        "version": "1.0.0",
        "dependencies": {"apm": [f"./vendor/{name}" for name in names]},
        "executables": {"allow": {f"./vendor/{name}": {"hooks": True} for name in names}},
    }
    if targets:
        manifest["targets"] = list(targets)
    dump_yaml(manifest, world.project / "apm.yml")


def _entries(world: ReplayWorld) -> dict[str, list[str]]:
    path = world.project / ".claude" / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {
        event: [entry.get("matcher") for entry in entries]
        for event, entries in data.get("hooks", {}).items()
    }


def test_install_retires_the_hooks_of_an_undeclared_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The removed package's entry goes; the user's and a survivor's entries stay."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "h", "h", "Bash")
    _hook_package(world.project / "vendor" / "k", "k", "Write")
    write(
        world.project / ".claude" / "settings.json",
        json.dumps({"hooks": {"Stop": [_USER_ENTRY]}}),
    )
    _manifest(world, ["h", "k"])
    world.apm("install")
    assert _entries(world) == {"Stop": ["Mine"], "PreToolUse": ["Bash", "Write"]}

    _manifest(world, ["k"])
    world.apm("install")

    assert _entries(world) == {"Stop": ["Mine"], "PreToolUse": ["Write"]}
    sidecar = (world.project / ".claude" / "apm-hooks.json").read_text(encoding="utf-8")
    assert "_local/h" not in sidecar, sidecar
    # Converged: a frozen replay and a second install change nothing.
    settled = (world.project / ".claude" / "settings.json").read_bytes(), lock_bytes(world.project)
    world.apm("install", "--frozen")
    world.apm("install")
    assert (
        (world.project / ".claude" / "settings.json").read_bytes(),
        lock_bytes(world.project),
    ) == settled


def _would_remove(stdout: str) -> set[str]:
    """The paths a dry run lists under "Files that would be removed"."""
    listed: set[str] = set()
    lines = iter(stdout.splitlines())
    for line in lines:
        if "Files that would be removed" in line:
            for item in lines:
                if not item.strip().startswith("- "):
                    break
                listed.add(item.strip()[2:])
    return listed


def _locked(world: ReplayWorld, repo_url: str) -> bool:
    """Whether apm.lock.yaml holds a dependency row for *repo_url* (parsed, not grepped)."""
    from apm_cli.deps.lockfile import LockFile

    lock = LockFile.read(world.project / "apm.lock.yaml")
    return lock is not None and any(dep.repo_url == repo_url for dep in lock.dependencies.values())


def _assert_kept_once(text: str, command: str) -> None:
    """Exactly one [!] line naming the kept entry and its current command, with the remedy."""
    from apm_cli.hook_contract import display_hook_command

    command = display_hook_command(command)  # printed in outline, values masked (#5990)
    subject = "Kept a hook entry in .claude/settings.json that matches "
    assert text.count(subject) == 1, text
    start = text.index(subject)
    assert "[!]" in text[max(0, start - 40) : start], text
    assert (
        f"(command: {command}): it differs from what APM deployed, so APM did not remove it. "
        "Remove it yourself if it is no longer wanted, or restore the deployed entry so the "
        "next install retires it."
    ) in text, text


def _assert_refused_once(text: str, shown: str) -> None:
    """Housekeeping refusal (#5596 class 3): ONE [!] line from the refusal owner names the
    unparseable config, and no other line names it (no second 'hook entries in' notice)."""
    line = re.compile(
        r"\[!\] (?:\[[^\]]*\] )?"
        + re.escape(f"Refusing to change {shown}: it is not valid JSON (")
        + r"[^)]*\)\. "
        + re.escape(f"APM left the file unchanged. Fix or remove {shown}, then re-run.")
    )
    assert len(line.findall(text)) == 1, text
    assert shown not in line.sub("", text), text


def test_install_names_a_command_edited_entry_of_an_undeclared_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """An entry the user edited is no longer APM's, so it stays."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "h", "h", "Bash")
    (world.project / ".claude").mkdir()
    _manifest(world, ["h"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = "echo h --strict"
    settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    before = settings.read_bytes()

    _manifest(world, [])
    result = world.apm("install")

    assert _entries(world) == {"PreToolUse": ["Bash"]}
    assert settings.read_bytes() == before
    text = " ".join((result.stdout + result.stderr).split())
    _assert_kept_once(text, "echo h --strict")
    # R134: the edited entry stays claimed, so the next install names it again.
    assert "echo h" in (world.project / ".claude" / "apm-hooks.json").read_text(encoding="utf-8")
    # ... and the orphan keeps its lock row while the claim stands.
    assert _locked(world, "_local/h")


def test_install_keeps_an_edited_entry_of_an_undeclared_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A re-matched entry still runs the recorded command: kept, and named once."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "h", "h", "Bash")
    (world.project / ".claude").mkdir()
    _manifest(world, ["h"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["PreToolUse"][0]["matcher"] = "Edit"
    settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    before = settings.read_bytes()

    _manifest(world, [])
    result = world.apm("install")

    assert _entries(world) == {"PreToolUse": ["Edit"]}
    assert settings.read_bytes() == before
    text = " ".join((result.stdout + result.stderr).split())
    _assert_kept_once(text, "echo h")
    # R134: the edited entry stays claimed, so the next install names it again.
    assert "echo h" in (world.project / ".claude" / "apm-hooks.json").read_text(encoding="utf-8")
    # ... and the orphan keeps its lock row while the claim stands.
    assert _locked(world, "_local/h")


def test_install_retires_the_hooks_in_a_declared_target_it_skips(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A run narrowed by --target still retires the entry in another declared runtime."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _script_hook_package(world.project / "vendor" / "h", "h")
    for root in (".claude", ".gemini"):
        (world.project / root).mkdir()
    _manifest(world, ["h"], ("claude", "gemini"))
    world.apm("install")
    assert _residue(world, ".gemini", "h.sh"), "the hook did not deploy to gemini"

    _manifest(world, [], ("claude", "gemini"))
    world.apm("install", "--target", "claude")

    assert _residue(world, ".gemini", "h.sh") == []
    gemini = world.project / ".gemini" / "settings.json"
    assert not gemini.exists() or "h.sh" not in gemini.read_text(encoding="utf-8")


def test_install_retires_the_hooks_in_a_flag_only_target_it_skips(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Without targets: in apm.yml, a runtime chosen only by --target earlier is still cleaned."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _script_hook_package(world.project / "vendor" / "h", "h")
    for root in (".claude", ".gemini"):
        (world.project / root).mkdir()
    _manifest(world, ["h"], ())
    world.apm("install", "--target", "claude,gemini")
    assert _residue(world, ".gemini", "h.sh"), "the hook did not deploy to gemini"

    _manifest(world, [], ())
    world.apm("install", "--target", "claude")

    assert _residue(world, ".gemini", "h.sh") == []
    gemini = world.project / ".gemini" / "settings.json"
    assert not gemini.exists() or "h.sh" not in gemini.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_install_never_rewrites_a_linked_hook_config(tmp_path: Path, apm_binary_path: Path) -> None:
    """A .claude directory replaced by a symlink is not followed; the row stays for a retry."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "h", "h", "Bash")
    (world.project / ".claude").mkdir()
    _manifest(world, ["h"])
    world.apm("install")
    outside = tmp_path / "outside-claude"
    (world.project / ".claude").rename(outside)
    os.symlink(outside, world.project / ".claude", target_is_directory=True)
    external = (outside / "settings.json").read_bytes()

    _manifest(world, [])
    world.apm("install", expect=None)

    assert (outside / "settings.json").read_bytes() == external
    assert "_local/h" in (outside / "apm-hooks.json").read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_a_linked_hook_config_keeps_the_scripts_its_entries_run(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5685 review (R171b): undeclaring a package whose settings.json is now a link keeps
    its entry in the linked file, so the script that entry runs stays on disk and claimed."""
    from apm_cli.deps.lockfile import LockFile

    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _script_hook_package(world.project / "vendor" / "h", "h")
    (world.project / ".claude").mkdir()
    _manifest(world, ["h"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    outside = tmp_path / "outside-settings.json"
    settings.rename(outside)
    os.symlink(outside, settings)
    external = outside.read_bytes()
    scripts = _residue(world, ".claude/hooks", "h.sh")
    assert scripts, "no deployed script"

    _manifest(world, [])
    preview = world.apm("install", "--dry-run", expect=None)
    before = {p.relative_to(world.project).as_posix() for p in world.project.rglob("*")}
    world.apm("install", expect=None)
    after = {p.relative_to(world.project).as_posix() for p in world.project.rglob("*")}

    # The preview names exactly what the real run removes: the same keep decision.
    assert _would_remove(preview.stdout) == {
        path for path in before - after if path.startswith(".claude/")
    }, preview.stdout
    assert outside.read_bytes() == external
    assert _residue(world, ".claude/hooks", "h.sh") == scripts
    lock = LockFile.read(world.project / "apm.lock.yaml")
    claimed = {p for dep in lock.dependencies.values() for p in dep.deployed_files}
    assert set(scripts) <= claimed, claimed


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs an unwritable directory"
)
@pytest.mark.parametrize("command", [("install",), ("install", "--update")])
def test_install_retries_a_hook_config_it_could_not_rewrite(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...]
) -> None:
    """A failed rewrite keeps the lock row; the next install retires the entry."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "h", "h", "Bash")
    (world.project / ".claude").mkdir()
    _manifest(world, ["h"])
    world.apm("install")
    claude = world.project / ".claude"
    _manifest(world, [])
    claude.chmod(0o555)
    try:
        world.apm(*command, expect=None)
    finally:
        claude.chmod(0o755)
    assert "_local/h" in (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert _entries(world) == {"PreToolUse": ["Bash"]}

    world.apm("install")

    assert _entries(world).get("PreToolUse", []) == []
    assert "_local/h" not in (world.project / "apm.lock.yaml").read_text(encoding="utf-8")


def test_a_failed_target_does_not_drop_another_targets_claim(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R134 per target: a malformed Gemini config fails alone; Claude's edit stays claimed."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "h", "h", "Bash")
    (world.project / ".claude").mkdir()
    (world.project / ".gemini").mkdir()
    _manifest(world, ["h"], targets=("claude", "gemini"))
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = "echo h --strict"
    settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    gemini = world.project / ".gemini" / "settings.json"
    assert "echo h" in gemini.read_text(encoding="utf-8"), "the hook did not deploy to gemini"
    gemini.write_text("{not json", encoding="utf-8")
    claude_before = settings.read_bytes()

    _manifest(world, [], targets=("claude", "gemini"))
    result = world.apm("install", expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert gemini.read_text(encoding="utf-8") == "{not json"
    _assert_refused_once(text, ".gemini/settings.json")  # the failed target is named
    assert settings.read_bytes() == claude_before
    _assert_kept_once(text, "echo h --strict")
    # The Claude claim survives the Gemini failure, and the lock row stays.
    sidecar = (world.project / ".claude" / "apm-hooks.json").read_text(encoding="utf-8")
    assert "echo h" in sidecar, sidecar
    assert _locked(world, "_local/h")


@pytest.mark.parametrize("sidecar", ["missing", "corrupt"])
def test_an_unreadable_hook_config_keeps_the_scripts_and_names_them_once(
    tmp_path: Path, apm_binary_path: Path, sidecar: str
) -> None:
    """#5685 review (I7): a package that stops shipping hooks, under an unreadable
    settings.json with no readable record, keeps its scripts, and install says so once
    with the repair step: never a silent keep."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.project / "vendor" / "h"
    _script_hook_package(package, "h")
    write(package / ".apm" / "instructions" / "h.instructions.md", "---\n---\nKeep me.\n")
    (world.project / ".claude").mkdir()
    _manifest(world, ["h"])
    world.apm("install")
    scripts = [p for p in _residue(world, ".claude/hooks", "h.sh") if p.endswith(".sh")]
    assert scripts, "no deployed script"

    (package / ".apm" / "hooks" / "h.json").unlink()
    (world.project / ".claude" / "settings.json").write_text("{ not json", encoding="utf-8")
    record = world.project / ".claude" / "apm-hooks.json"
    if sidecar == "missing":
        record.unlink()
    else:
        record.write_text("{ not json", encoding="utf-8")
    result = world.apm("install", expect=None)
    out = " ".join((result.stdout + result.stderr).split())  # console wrapping aside

    assert [p for p in _residue(world, ".claude/hooks", "h.sh") if p.endswith(".sh")] == scripts
    assert out.count("hook scripts its entries may run in .claude/settings.json") == 1, out
    assert "Make it a readable, valid regular file" in out, out


def test_an_edited_entry_stays_claimed_when_a_sibling_target_fails(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R134 per target: Codex's config cannot be rewritten, yet Claude's retirement ran,
    so the edited Claude entry keeps its ownership record for the next install."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _script_hook_package(world.project / "vendor" / "h", "h")
    _manifest(world, ["h"], targets=("claude", "codex"))
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    handler = data["hooks"]["PreToolUse"][0]["hooks"][0]
    handler["command"] = handler["command"] + " --strict"
    settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    codex = world.project / ".codex" / "hooks.json"
    codex.write_text("{not json\n", encoding="utf-8")

    _manifest(world, [], targets=("claude", "codex"))
    result = world.apm("install", expect=None)

    output = result.stdout + result.stderr
    # Class 3 housekeeping (#5609): exit 0, the unwritable config named once with [!].
    assert result.returncode == 0, output
    text = " ".join(output.split())
    _assert_refused_once(text, ".codex/hooks.json")
    assert "--strict" in settings.read_text(encoding="utf-8"), output
    sidecar = (world.project / ".claude" / "apm-hooks.json").read_text(encoding="utf-8")
    assert "h.sh" in sidecar, "the edited entry lost its claim"
    assert codex.read_text(encoding="utf-8") == "{not json\n"
    assert "_local/h" in (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
