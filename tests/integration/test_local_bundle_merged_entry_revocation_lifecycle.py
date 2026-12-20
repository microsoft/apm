"""APMLifecycle: a withdrawn bundle approval disables its edited merged hook entries (#5667).

PROMISE: P-OWN-local-bundle-hook-trust, P-LAW-ownership.preserve_unowned -- when a
local bundle's hook approval is withdrawn, install, update and prune (project and
user scope) move a merged entry the user edited (its matcher changed in
``.codex/hooks.json``) that resolves to a bundle script out of the active
config. It is kept, byte-identical as JSON, under APM's own ``disabled-hooks``
state and named once with how to restore it; an unedited entry is retired as
before (source: #5667 apm-scope:v1 record v3).
CELL: OP=install <bundle>|install <hookless rebuild>|install|update|prune
SRC=local-bundle PRIM=hooks(merged) TGT=codex SCOPE=project|user CHANGE=edited|unedited
GATE=revoked

D6 = B (#7186): Claude targets take the native route; the merged-entry contract of the
loose route is proven on Codex, whose hooks.json merges entries as Claude's settings did.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    skill_md,
    write,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(os.name == "nt", reason="runs the hook commands with bash"),
    pytest.mark.promise(
        "P-OWN-local-bundle-hook-trust",
        "P-LAW-ownership.preserve_unowned",
    ),
]

_OPS = ("explicit", "explicit-hookless", "plain", "update", "prune")
_CELLS = [
    *((op, "project", change) for op in _OPS for change in ("edited", "unedited")),
    *((op, "user", change) for op in _OPS if op != "prune" for change in ("edited", "unedited")),
]


def _producer(root: Path, *, hooks: bool = True, version: str = "1.0.0") -> None:
    write(
        root / "apm.yml",
        f"name: zprod\nversion: {version}\ndescription: z\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    write(root / ".apm" / "skills" / "zs" / "SKILL.md", skill_md("zs"))
    hooks_dir = root / ".apm" / "hooks"
    if not hooks:
        shutil.rmtree(hooks_dir, ignore_errors=True)
        return
    hook = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}
            ]
        }
    }
    write(hooks_dir / "hooks.json", json.dumps(hook))
    write(hooks_dir / "scripts" / "x.sh", '#!/bin/sh\ntouch "$ZPROD_SENTINEL"\n').chmod(0o755)
    (root / ".claude").mkdir(exist_ok=True)


@dataclass
class _Cell:
    world: MarketplacePackWorld
    user: bool
    project: Path
    producer: Path
    out: Path

    @property
    def manifest_path(self) -> Path:
        return (
            self.world.isolated.config_root / "apm.yml" if self.user else self.project / "apm.yml"
        )

    @property
    def cwd(self) -> Path:
        return self.world.isolated.home if self.user else self.project

    @property
    def base(self) -> Path:
        return self.world.isolated.home if self.user else self.project

    @property
    def settings(self) -> Path:
        return self.base / ".codex" / "hooks.json"

    @property
    def state(self) -> Path:
        return self.world.isolated.config_root if self.user else self.project / ".apm"

    def apm(self, *args: str):
        scoped = (*args[:1], "-g", *args[1:]) if self.user else args
        return self.world.apm(self.cwd, *scoped, expect=None)

    def pack(self, version: str) -> tuple[Path, str]:
        self.world.apm(self.producer, "install", "--no-policy")
        self.world.apm(self.producer, "pack", "-o", str(self.out))
        bundle = self.out / f"zprod-{version}"
        info = detect_local_bundle(bundle)
        key = local_bundle_approval_key(
            info.package_id,
            str(info.plugin_json.get("version") or ""),
            info.source_dir,
            info.lockfile,
        )
        return bundle, key

    def allow(self, *keys: str) -> None:
        manifest = load_yaml(self.manifest_path)
        manifest["executables"] = {"allow": {key: {"hooks": True} for key in keys}}
        dump_yaml(manifest, self.manifest_path)

    def run_active_hooks(self, sentinel: Path) -> None:
        """Execute every command the active settings.json registers (the hook runtime)."""
        doc = (
            json.loads(self.settings.read_text(encoding="utf-8")) if self.settings.is_file() else {}
        )
        env = {
            **self.world.env,
            "HOME": str(self.world.isolated.home),
            "CLAUDE_PROJECT_DIR": str(self.base),
            "ZPROD_SENTINEL": str(sentinel),
        }
        for entries in (doc.get("hooks") or {}).values():
            for entry in entries:
                for handler in entry.get("hooks") or ():
                    if isinstance(handler.get("command"), str):
                        subprocess.run(
                            ["bash", "-c", handler["command"]],
                            cwd=self.base,
                            env=env,
                            capture_output=True,
                            timeout=30,
                            check=False,
                        )


def _approved(tmp_path: Path, apm_binary_path: Path, scope: str) -> tuple[_Cell, Path, str]:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = world.isolated.work_root / "zprod"
    _producer(producer)
    user = scope == "user"
    project = world.consumer("consumer", targets=("codex",))
    cell = _Cell(world, user, project, producer, tmp_path / "out")
    if user:
        cell.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        dump_yaml({"name": "user", "version": "0.1.0", "targets": ["codex"]}, cell.manifest_path)
        (world.isolated.home / ".codex").mkdir(exist_ok=True)
    bundle, key = cell.pack("1.0.0")
    cell.allow(key)
    installed = cell.apm("install", "--no-policy", str(bundle))
    assert installed.returncode == 0, output(installed)
    return cell, bundle, key


def _named(text: str) -> int:
    return len(re.findall(r"\[!\] (?:\[[^\]]+\] )?Moved hook entry PreToolUse/", text))


def _asides(cell: _Cell) -> list[Path]:
    root = cell.state / "disabled-hooks"
    return sorted(root.rglob("*.entries.disabled")) if root.is_dir() else []


@pytest.mark.parametrize(("op", "scope", "change"), _CELLS, ids=["-".join(c) for c in _CELLS])
def test_withdrawn_approval_leaves_no_active_bundle_hook(
    tmp_path: Path, apm_binary_path: Path, op: str, scope: str, change: str
) -> None:
    cell, bundle, _key = _approved(tmp_path, apm_binary_path, scope)
    sentinel = tmp_path / "sentinel"
    cell.run_active_hooks(sentinel)
    assert sentinel.exists(), "setup: the approved hook did not run"  # the oracle bites
    sentinel.unlink()
    doc = json.loads(cell.settings.read_text(encoding="utf-8"))
    if change == "edited":
        doc["hooks"]["PreToolUse"][0]["matcher"] = "Bash|Write"
        cell.settings.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    edited_entry = json.loads(cell.settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]
    cell.allow()  # the approval is withdrawn

    if op == "explicit":
        result = cell.apm("install", "--no-policy", str(bundle))
    elif op == "explicit-hookless":
        _producer(cell.producer, hooks=False, version="1.0.1")
        rebuilt, _key = cell.pack("1.0.1")
        result = cell.apm("install", "--no-policy", str(rebuilt))
    elif op == "plain":
        result = cell.apm("install", "--no-policy")
    elif op == "update":
        result = cell.apm("update", "--yes")
    else:
        result = cell.apm("prune")

    text = " ".join(output(result).split())
    assert result.returncode == 0, text
    cell.run_active_hooks(sentinel)
    assert not sentinel.exists(), "a command in the active config runs the bundle's script"
    active = cell.settings.read_text(encoding="utf-8") if cell.settings.is_file() else ""
    assert "x.sh" not in active, active
    if change == "edited":
        (aside,) = _asides(cell)
        assert json.loads(aside.read_text(encoding="utf-8")) == {"PreToolUse": [edited_entry]}
        assert aside.stat().st_mode & 0o111 == 0, "the moved-aside entries are executable"
        assert _named(text) == 1, text
        assert "Moved hook entry PreToolUse/Bash|Write of local bundle" in text, text
        assert "approve the bundle again" in text, text
    else:
        assert _asides(cell) == [], "an unedited entry was moved aside instead of retired"
        assert _named(text) == 0, text


def _write(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def test_only_entries_resolving_to_the_bundle_script_move(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL R182 (2)+(4): lookalikes stay, a link or a multi-command entry moves whole."""
    cell, _bundle, _key = _approved(tmp_path, apm_binary_path, "project")
    project = cell.project
    doc = json.loads(cell.settings.read_text(encoding="utf-8"))
    bundle_entry = doc["hooks"]["PreToolUse"][0]
    command = bundle_entry["hooks"][0]["command"]
    (script,) = (project / ".codex" / "hooks").rglob("x.sh")
    (project / "linked").symlink_to(script.parent, target_is_directory=True)
    harmless = "#!/bin/sh\necho lookalike\n"
    twin = project / ".codex" / "hooks" / "zprod-twin" / "scripts" / "x.sh"
    for path in (twin, project.parent / "x.sh", cell.world.isolated.home / "x.sh"):
        write(path, harmless).chmod(0o755)

    def entry(matcher: str, *commands: str) -> dict:
        return {"matcher": matcher, "hooks": [{"type": "command", "command": c} for c in commands]}

    parent = entry("Read", "bash ../x.sh")
    home = entry("Edit", "bash ~/x.sh")
    sibling = entry("Glob", 'bash "${CLAUDE_PROJECT_DIR}/.codex/hooks/zprod-twin/scripts/x.sh"')
    linked = entry("Grep", "bash ./linked/x.sh")
    multi = entry("Task", "echo multi", command)
    later = entry("Stop", "echo done")
    doc["hooks"]["PreToolUse"] = [bundle_entry, parent, home, sibling, linked, multi]
    doc["hooks"]["PostToolUse"] = [later]
    doc["permissions"] = {"allow": ["Bash(ls:*)"]}
    _write(cell.settings, doc)
    cell.allow()

    result = cell.apm("install", "--no-policy")
    text = " ".join(output(result).split())
    assert result.returncode == 0, text
    expected = {
        **doc,
        "hooks": {"PreToolUse": [parent, home, sibling], "PostToolUse": [later]},
    }
    assert json.loads(cell.settings.read_text(encoding="utf-8")) == expected
    assert cell.settings.read_text(encoding="utf-8") == json.dumps(expected, indent=2) + "\n"
    (aside,) = _asides(cell)
    assert json.loads(aside.read_text(encoding="utf-8")) == {"PreToolUse": [linked, multi]}
    assert text.count("Moved hook entry PreToolUse/Grep of local bundle") == 1, text
    assert text.count("Moved hook entry PreToolUse/Task of local bundle") == 1, text
    assert _named(text) == 2, text
    sentinel = tmp_path / "sentinel"
    cell.run_active_hooks(sentinel)
    assert not sentinel.exists(), "an active command runs the bundle's script"


def test_restore_remedy_restores_the_entry_and_a_later_aside_keeps_the_first(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL R182 (3): the aside is 0600, the remedy restores it, a second aside is new."""
    cell, bundle, key = _approved(tmp_path, apm_binary_path, "project")
    doc = json.loads(cell.settings.read_text(encoding="utf-8"))
    doc["hooks"]["PreToolUse"][0]["matcher"] = "Bash|Write"
    _write(cell.settings, doc)
    cell.allow()
    first = cell.apm("install", "--no-policy")
    assert first.returncode == 0, output(first)
    (aside,) = _asides(cell)
    kept = aside.read_bytes()
    assert aside.stat().st_mode & 0o777 == 0o600
    assert "copy your edits back from" in " ".join(output(first).split())

    # The remedy: approve the bundle again, reinstall it, copy the edits back.
    cell.allow(key)
    redeployed = cell.apm("install", "--no-policy", str(bundle))
    assert redeployed.returncode == 0, output(redeployed)
    restored = json.loads(cell.settings.read_text(encoding="utf-8"))
    restored["hooks"]["PreToolUse"] = json.loads(kept)["PreToolUse"]
    _write(cell.settings, restored)
    sentinel = tmp_path / "sentinel"
    cell.run_active_hooks(sentinel)
    assert sentinel.exists(), "the restored entry does not run"
    sentinel.unlink()

    cell.allow()
    second = cell.apm("install", "--no-policy")
    assert second.returncode == 0, output(second)
    asides = _asides(cell)
    assert len(asides) == 2 and aside in asides, asides
    assert aside.read_bytes() == kept, "a later aside overwrote the first"
    (later,) = [path for path in asides if path != aside]
    assert later.stat().st_mode & 0o777 == 0o600
    cell.run_active_hooks(sentinel)
    assert not sentinel.exists(), "an active command runs the bundle's script"


_LINK_CELLS = [
    *((op, scope) for op in ("explicit", "plain", "update") for scope in ("project", "user")),
    ("prune", "project"),
]


@pytest.mark.parametrize(("op", "scope"), _LINK_CELLS, ids=["-".join(c) for c in _LINK_CELLS])
def test_a_user_link_replacing_the_hook_script_is_named_once(
    tmp_path: Path, apm_binary_path: Path, op: str, scope: str
) -> None:
    """A user link replaced the bundle's hook script: a withdrawal leaves the link and
    its target, keeps the claim, and fails once naming the link (R186a: exit 1 at
    both scopes, as shipped)."""
    cell, bundle, _key = _approved(tmp_path, apm_binary_path, scope)
    (script,) = (cell.base / ".codex" / "hooks").rglob("x.sh")
    rel = script.relative_to(cell.base).as_posix()
    outside = write(tmp_path / "outside" / "mine.sh", "#!/bin/sh\necho mine\n")
    kept = outside.read_bytes()
    script.unlink()
    script.symlink_to(outside)
    cell.allow()

    command = {
        "explicit": ("install", "--no-policy", str(bundle)),
        "plain": ("install", "--no-policy"),
        "update": ("update", "--yes"),
        "prune": ("prune",),
    }[op]
    result = cell.apm(*command)

    text = " ".join(output(result).split())
    assert result.returncode == 1, text
    assert "[x]" in text, text
    line = (
        f"{rel} of local bundle 'zprod': a user link replaced the hook script, so APM left "
        "the link and its target in place. Remove the link, or reinstall the bundle to "
        "restore its script."
    )
    assert text.count(line) == 1, text
    assert text.count("Kept hook script ") == 1, text
    assert "fix the file permissions" not in text, text
    assert "Markdown file(s) with frontmatter hooks" not in text, text
    assert script.is_symlink() and outside.read_bytes() == kept
    sentinel = tmp_path / "sentinel"
    cell.run_active_hooks(sentinel)
    assert not sentinel.exists(), "an active command runs the bundle's script"


_SCRIPT_FORMS = {
    "plain": "bash {script}",
    "eval": 'eval "{script}"',
    "exec": "exec {script}",
    "newline": "echo ready\nsh {script}",
    "sh-option": "sh -o errexit {script}",
    "none": None,
}


@pytest.mark.parametrize("form", sorted(_SCRIPT_FORMS))
def test_an_edited_bundle_script_moves_aside_when_the_approval_is_withdrawn(
    tmp_path: Path, apm_binary_path: Path, form: str
) -> None:
    """An edited bundle script is still the bundle's file: a withdrawal moves it aside,
    named once, so no remaining entry runs it in any form; the user's own files stay."""
    cell, _bundle, _key = _approved(tmp_path, apm_binary_path, "project")
    (script,) = (cell.base / ".codex" / "hooks").rglob("x.sh")
    rel = script.relative_to(cell.base).as_posix()
    script.write_bytes(script.read_bytes() + b"# tuned\n")
    edited = script.read_bytes()
    notes = write(cell.base / ".codex" / "notes.txt", "mine\n")
    sentinel = tmp_path / "sentinel"
    if _SCRIPT_FORMS[form] is not None:
        doc = json.loads(cell.settings.read_text(encoding="utf-8"))
        command = _SCRIPT_FORMS[form].format(script=script)
        doc["hooks"]["PostToolUse"] = [
            {"matcher": "Edit", "hooks": [{"type": "command", "command": command}]}
        ]
        _write(cell.settings, doc)
        cell.run_active_hooks(sentinel)
        assert sentinel.exists(), "setup: the user entry does not run the script"
        sentinel.unlink()
    cell.allow()

    result = cell.apm("install", "--no-policy")

    text = " ".join(output(result).split())
    assert result.returncode == 0, text
    assert text.count(f"Moved hook script {rel} of local bundle 'zprod' aside to ") == 1, text
    assert not script.exists(), "the edited bundle script is still in place"
    (aside,) = sorted((cell.state / "disabled-hooks").rglob("x.sh.disabled"))
    assert aside.read_bytes() == edited
    assert aside.stat().st_mode & 0o777 == 0o600
    cell.run_active_hooks(sentinel)
    assert not sentinel.exists(), "a remaining entry runs the bundle's script"
    assert notes.read_text(encoding="utf-8") == "mine\n"


def test_a_hook_script_reached_through_a_linked_directory_is_never_moved(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A bundle script whose directory a user linked outside the project is neither moved
    nor deleted through the link: named once, exit 1 (R186a), the outside tree unchanged."""
    cell, _bundle, _key = _approved(tmp_path, apm_binary_path, "project")
    (script,) = (cell.base / ".codex" / "hooks").rglob("x.sh")
    rel = script.relative_to(cell.base).as_posix()
    outside = tmp_path / "outside-scripts"
    outside.mkdir()
    (outside / "x.sh").write_bytes(script.read_bytes() + b"# tuned\n")
    before = {p.name: p.read_bytes() for p in outside.iterdir()}
    folder = script.parent
    for child in folder.iterdir():
        child.unlink()
    folder.rmdir()
    folder.symlink_to(outside, target_is_directory=True)
    cell.allow()

    result = cell.apm("install", "--no-policy")

    text = " ".join(output(result).split())
    assert result.returncode == 1, text
    assert text.count(f"Kept hook script {rel} of local bundle 'zprod'") == 1, text
    assert "Moved hook script" not in text, text
    assert folder.is_symlink()
    assert {p.name: p.read_bytes() for p in outside.iterdir()} == before
    disabled = cell.state / "disabled-hooks"
    assert not disabled.is_dir() or not list(disabled.rglob("x.sh.disabled"))


_COMMAND_FORMS = (
    "bash {script}",
    'eval "{script}"',
    "exec {script}",
    "echo ready\nsh {script}",
    "sh -o errexit {script}",
    "bash -c '{script}'",
    "echo $({script})",
)


def _runs_any(cell: _Cell, commands: list[str], sentinel: Path) -> list[str]:
    """Each command that, run alone as the hook runtime would, reaches the sentinel."""
    ran = []
    for command in commands:
        doc = json.loads(cell.settings.read_text(encoding="utf-8"))
        doc["hooks"] = {"PostToolUse": [{"hooks": [{"type": "command", "command": command}]}]}
        _write(cell.settings, doc)
        cell.run_active_hooks(sentinel)
        if sentinel.exists():
            ran.append(command)
            sentinel.unlink()
    return ran


def test_an_unusable_aside_directory_disables_the_hook_script_in_place(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """When APM's aside directory is a link, the withdrawal is refused (exit 1, named once),
    nothing is written through the link, and the edited bundle script is renamed in place
    to ``.disabled`` so no command form runs it; following the remedy runs it again."""
    cell, bundle, key = _approved(tmp_path, apm_binary_path, "project")
    (script,) = (cell.base / ".codex" / "hooks").rglob("x.sh")
    rel = script.relative_to(cell.base).as_posix()
    script.write_bytes(script.read_bytes() + b"# tuned\n")
    edited = script.read_bytes()
    commands = [form.format(script=script) for form in _COMMAND_FORMS]
    sentinel = tmp_path / "sentinel"
    original = cell.settings.read_text(encoding="utf-8")
    assert _runs_any(cell, commands, sentinel) == commands, "setup: a form does not run"
    doc = json.loads(original)
    doc["hooks"]["PostToolUse"] = [
        {"hooks": [{"type": "command", "command": command}]} for command in commands
    ]
    _write(cell.settings, doc)
    outside = tmp_path / "outside-aside"
    outside.mkdir()
    (outside / "keep.txt").write_text("theirs\n", encoding="utf-8")
    link = cell.state / "disabled-hooks"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside, target_is_directory=True)
    cell.allow()

    result = cell.apm("install", "--no-policy")

    text = " ".join(output(result).split())
    assert result.returncode == 1, text
    assert text.count("Refusing deployment through a symlinked path component: ") == 1, text
    assert text.count(f"{rel}.disabled") == 1, text
    assert "Cannot move hook entries" not in text, text
    assert sorted(p.name for p in outside.iterdir()) == ["keep.txt"]
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "theirs\n"
    assert not script.exists(), "the edited bundle script is still in place"
    disabled = script.with_name("x.sh.disabled")
    assert disabled.read_bytes() == edited
    cell.run_active_hooks(sentinel)
    assert not sentinel.exists(), "an active command runs the bundle's script"
    assert _runs_any(cell, commands, sentinel) == [], "a command form runs the script"

    # The remedy: remove the link, rename the script back, approve again, reinstall.
    link.unlink()
    disabled.rename(script)
    cell.allow(key)
    restored = cell.apm("install", "--no-policy", str(bundle))
    assert restored.returncode == 0, output(restored)
    assert script.is_file()
    assert _runs_any(cell, commands, sentinel) == commands, "the remedy does not restore it"
