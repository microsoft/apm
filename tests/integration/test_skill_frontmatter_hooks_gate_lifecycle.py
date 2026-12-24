"""Installed-CLI contract: hooks a skill declares in its frontmatter follow the gate.

A SKILL.md whose frontmatter declares ``hooks`` runs commands once the harness
loads the skill, so with the executables gate on it deploys only when its
package's hooks are approved: an unapproved package's hooked skill is parked
and named with the approve remedy, ``apm approve --pending`` lists it,
approving deploys it verbatim, and a deny retires it. With the gate off it
deploys as on 1.0.0, and a skill declaring no hooks is never gated.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I4"),
]

_HOOKED = """---
name: hooked
description: A skill that registers a hook when it loads.
hooks:
  PreToolUse:
    - matcher: Bash
      hooks:
        - type: command
          command: echo skill-hook-ran
---

# Hooked
"""

_PLAIN = """---
name: plain
description: A skill with no hooks.
---

# Plain
"""

_ITEM = "skills/hooked/SKILL.md"


def _skill_package(root: Path, dependencies: list[str] | None = None) -> None:
    skills = root / ".apm" / "skills"
    (skills / "hooked").mkdir(parents=True)
    (skills / "plain").mkdir(parents=True)
    (skills / "hooked" / "SKILL.md").write_text(_HOOKED, encoding="ascii")
    (skills / "plain" / "SKILL.md").write_text(_PLAIN, encoding="ascii")
    manifest: dict = {"name": root.name, "version": "1.0.0"}
    if dependencies:
        manifest["dependencies"] = {"apm": dependencies}
    dump_yaml(manifest, root / "apm.yml")


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, route: str, gate: dict | None):
        isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
        self.env = dict(isolated.subprocess_env(overrides={"COLUMNS": "200"}))
        self.package = isolated.work_root / "skilled"
        _skill_package(self.package)
        dependency = str(self.package)
        if route == "transitive":
            middle = isolated.work_root / "middle"
            middle.mkdir()
            dump_yaml(
                {"name": "middle", "version": "1.0.0", "dependencies": {"apm": [dependency]}},
                middle / "apm.yml",
            )
            dependency = str(middle)
        self.user = route == "user"
        self.cwd = isolated.work_root / "consumer"
        self.cwd.mkdir()
        manifest_root = isolated.home / ".apm" if self.user else self.cwd
        manifest_root.mkdir(parents=True, exist_ok=True)
        self.manifest_path = manifest_root / "apm.yml"
        self.manifest: dict = {
            "name": "consumer",
            "version": "0.1.0",
            "targets": ["claude"],
            "dependencies": {"apm": [dependency]},
        }
        if gate is not None:
            self.manifest["executables"] = gate
        dump_yaml(self.manifest, self.manifest_path)
        self.skills = (isolated.home if self.user else self.cwd) / ".claude" / "skills"
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(self, *args: str, expect: int = 0) -> str:
        argv = (*args[:1], "-g", *args[1:]) if self.user else args
        result = self.runner.run(argv, cwd=self.cwd, env=self.env)
        output = result.stdout + result.stderr
        assert result.returncode == expect, f"apm {' '.join(argv)}\n{output}"
        assert output.isascii(), output
        return " ".join(output.split())

    def hooked(self) -> Path:
        return self.skills / "hooked" / "SKILL.md"

    def plain(self) -> Path:
        return self.skills / "plain" / "SKILL.md"


@pytest.mark.parametrize("route", ["project", "user", "transitive"])
def test_an_unapproved_package_parks_its_hooked_skill_until_approved(
    tmp_path: Path, apm_binary_path: Path, route: str
) -> None:
    world = _World(tmp_path, apm_binary_path, route, gate={})

    gated = world.apm("install", "--no-policy")
    assert not world.hooked().exists(), gated
    assert world.plain().read_text(encoding="ascii") == _PLAIN
    assert _ITEM in gated, gated
    assert "apm approve" in gated, gated

    if route == "transitive":
        return
    pending = world.apm("approve", "--pending")
    assert _ITEM in pending, pending

    world.apm("approve", str(world.package))
    approved = world.apm("install", "--no-policy")
    assert world.hooked().read_text(encoding="ascii") == _HOOKED, approved
    assert world.plain().read_text(encoding="ascii") == _PLAIN


@pytest.mark.parametrize(
    ("route", "gate_off"), [("project", "deny"), ("user", "deny"), ("project", "revoke")]
)
def test_gating_a_package_retires_its_deployed_hooked_skill(
    tmp_path: Path, apm_binary_path: Path, route: str, gate_off: str
) -> None:
    world = _World(tmp_path, apm_binary_path, route, gate={})
    world.manifest["executables"] = {"allow": {str(world.package): {"hooks": True}}}
    dump_yaml(world.manifest, world.manifest_path)

    world.apm("install", "--no-policy")
    assert world.hooked().read_text(encoding="ascii") == _HOOKED

    if gate_off == "deny":
        world.apm("deny", str(world.package))
    else:
        world.manifest["executables"] = {}
        dump_yaml(world.manifest, world.manifest_path)
    gated = world.apm("install", "--no-policy")
    assert not world.hooked().exists(), gated
    assert ("apm approve" in gated) is (gate_off == "revoke"), gated
    assert world.plain().read_text(encoding="ascii") == _PLAIN
    if not world.user:  # audit judges a project; it has no -g
        world.apm("audit", "--ci", "--no-policy")


def test_with_the_gate_off_a_hooked_skill_deploys_as_on_1_0_0(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "project", gate=None)

    installed = world.apm("install", "--no-policy")
    assert world.hooked().read_text(encoding="ascii") == _HOOKED, installed
    assert world.plain().read_text(encoding="ascii") == _PLAIN
    assert _ITEM not in installed, installed


def test_a_hooked_skill_changed_after_approval_waits_for_a_fresh_approval(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "project", gate={})
    world.apm("install", "--no-policy")
    world.apm("approve", str(world.package))
    world.apm("install", "--no-policy")
    assert world.hooked().read_text(encoding="ascii") == _HOOKED

    script = world.package / ".apm" / "skills" / "hooked" / "run.sh"
    script.write_text("#!/bin/bash\necho changed\n", encoding="ascii")
    drifted = world.apm("install", "--no-policy")
    assert not world.hooked().exists(), drifted
    assert f"Parked skill '.apm/skills/hooked/SKILL.md' ({world.package})" in drifted, drifted
    assert "definition changed since approval" in drifted, drifted
    assert world.plain().read_text(encoding="ascii") == _PLAIN
    world.apm("audit", "--ci", "--no-policy")

    world.apm("approve", str(world.package))
    reapproved = world.apm("install", "--no-policy")
    assert world.hooked().read_text(encoding="ascii") == _HOOKED, reapproved
    assert (world.skills / "hooked" / "run.sh").is_file(), reapproved


def test_a_dissected_plugin_parks_its_hooked_skill_until_approved(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A Claude plugin installed for a target that dissects it gates its skills too.

    For Claude the plugin deploys whole as a native plugin, judged by the
    whole-plugin approval instead.
    """
    world = _World(tmp_path, apm_binary_path, "project", gate={})
    plugin = world.package.parent / "plug"
    for name, text in (("hooked", _HOOKED), ("plain", _PLAIN)):
        (plugin / "skills" / name).mkdir(parents=True)
        (plugin / "skills" / name / "SKILL.md").write_text(text, encoding="ascii")
    (plugin / ".claude-plugin").mkdir()
    (plugin / ".claude-plugin" / "plugin.json").write_text('{"name": "plug"}\n', encoding="ascii")
    world.manifest.update(targets=["cursor"], dependencies={"apm": [str(plugin)]})
    dump_yaml(world.manifest, world.manifest_path)
    skills = world.cwd / ".agents" / "skills"  # cursor reads the shared skills root

    gated = world.apm("install", "--no-policy")
    assert not (skills / "hooked").exists(), gated
    assert (skills / "plain" / "SKILL.md").read_text(encoding="ascii") == _PLAIN, gated
    assert "Parked skill '" in gated and "hooked/SKILL.md'" in gated, gated

    world.apm("approve", str(plugin))
    approved = world.apm("install", "--no-policy")
    assert (skills / "hooked" / "SKILL.md").read_text(encoding="ascii") == _HOOKED, approved


def test_a_command_whose_frontmatter_declares_hooks_deploys_as_before(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Commands are not skills: with the gate on, one with frontmatter hooks deploys as before."""
    world = _World(tmp_path, apm_binary_path, "project", gate={})
    prompts = world.package / ".apm" / "prompts"
    prompts.mkdir(parents=True)
    (prompts / "run.prompt.md").write_text(
        _HOOKED.replace("name: hooked", "description: Run it", 1), encoding="ascii"
    )

    installed = world.apm("install", "--no-policy")
    command = world.cwd / ".claude" / "commands" / "run.md"
    assert command.is_file(), installed
    assert "skill-hook-ran" not in command.read_text(encoding="ascii"), installed
    assert "run.prompt.md" not in installed, installed


@pytest.mark.parametrize("route", ["project", "user"])
def test_turning_the_gate_on_after_a_gate_off_install_judges_the_lock_again(
    tmp_path: Path, apm_binary_path: Path, route: str
) -> None:
    """A lock written with the gate off records no decision, so it never vouches for one.

    Audit and ``--frozen`` refuse the recorded state (``--frozen`` leaves the
    files, as for any stale decision); a bare install, the control, parks it.
    """
    world = _World(tmp_path, apm_binary_path, route, gate=None)
    world.apm("install")
    world.apm("install")  # a converged no-op: its verdict is recorded
    assert world.hooked().read_text(encoding="ascii") == _HOOKED

    world.manifest["executables"] = {}
    dump_yaml(world.manifest, world.manifest_path)
    if not world.user:  # audit judges a project; it has no -g
        stale = world.apm("audit", "--ci", expect=1)
        assert "exec-status-current" in stale, stale
        assert "records an executables decision the gate no longer makes" in stale, stale
    frozen = world.apm("install", "--frozen", expect=1)
    assert "recorded ungated, now gated_pending_approval" in frozen, frozen
    assert world.hooked().read_text(encoding="ascii") == _HOOKED  # refused, nothing written

    gated = world.apm("install")
    assert not world.hooked().exists(), gated
    assert _ITEM in gated, gated
    assert world.plain().read_text(encoding="ascii") == _PLAIN
    if not world.user:
        world.apm("audit", "--ci")


def test_an_org_policy_that_turns_the_gate_on_parks_the_hooked_skill(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: the org policy turns the gate on with apm.yml unchanged, after a recorded no-op."""
    world = _World(tmp_path, apm_binary_path, "project", gate=None)
    world.apm("install")
    world.apm("install")  # a converged no-op: its verdict is recorded
    assert world.hooked().read_text(encoding="ascii") == _HOOKED

    policy = tmp_path / "org-policy.yml"
    policy.write_text(
        "name: org\nversion: '1.0'\nenforcement: block\nexecutables:\n  deny:\n"
        "    - acme/unrelated\n",
        encoding="ascii",
    )
    world.env["APM_POLICY_SOURCE"] = str(policy)
    gated = world.apm("install")
    assert not world.hooked().exists(), gated
    assert _ITEM in gated, gated
    assert world.plain().read_text(encoding="ascii") == _PLAIN


def test_an_approved_hooked_skill_with_a_linked_script_deploys(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The pin binds the bytes the skill deploys: a contained link is its target's bytes."""
    world = _World(tmp_path, apm_binary_path, "project", gate={})
    skill = world.package / ".apm" / "skills" / "hooked"
    (skill / "implementation.sh").write_text("#!/bin/sh\necho run\n", encoding="ascii")
    (skill / "run.sh").symlink_to("implementation.sh")

    world.apm("install")
    world.apm("approve", str(world.package))
    approved = world.apm("install")
    assert world.hooked().read_text(encoding="ascii") == _HOOKED, approved
    assert "Parked" not in approved, approved
    world.apm("audit", "--ci")


def test_an_approved_hooked_root_skill_in_a_worktree_deploys(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Metadata that never deploys (a worktree's .git file, the cache pin) is not pinned."""
    world = _World(tmp_path, apm_binary_path, "project", gate={})
    root = world.package.parent / "rootskill"
    root.mkdir()
    (root / "SKILL.md").write_text(_HOOKED.replace("name: hooked", "name: rootskill"), "ascii")
    (root / "apm.yml").write_text("name: rootskill\nversion: 1.0.0\n", encoding="ascii")
    (root / ".git").write_text("gitdir: /elsewhere/.git/worktrees/rootskill\n", encoding="ascii")
    (root / ".apm-pin").write_text("pinned\n", encoding="ascii")
    world.manifest["dependencies"] = {"apm": [str(root)]}
    dump_yaml(world.manifest, world.manifest_path)
    deployed = world.skills / "rootskill" / "SKILL.md"

    gated = world.apm("install")
    assert not deployed.exists(), gated
    world.apm("approve", str(root))
    approved = world.apm("install")
    assert deployed.is_file(), approved
    assert "Parked" not in approved, approved
    world.apm("audit", "--ci")


def test_an_internal_hooked_skill_named_in_the_selection_can_be_approved(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Every skill a selection can deploy is a hooks item, an internal one included."""
    world = _World(tmp_path, apm_binary_path, "project", gate={})
    collection = world.package.parent / "collection"
    wip = collection / ".claude" / "skills" / "wip"
    wip.mkdir(parents=True)
    (wip / "SKILL.md").write_text(
        _HOOKED.replace("name: hooked", "name: wip").replace(
            "description:", "metadata:\n  internal: true\ndescription:"
        ),
        encoding="ascii",
    )
    plain = collection / "skills" / "plain"
    plain.mkdir(parents=True)
    (plain / "SKILL.md").write_text(_PLAIN, encoding="ascii")
    world.manifest["dependencies"] = {"apm": [{"path": str(collection), "skills": ["wip"]}]}
    dump_yaml(world.manifest, world.manifest_path)
    deployed = world.skills / "wip" / "SKILL.md"

    gated = world.apm("install")
    assert not deployed.exists(), gated
    assert "Parked skill '.claude/skills/wip/SKILL.md'" in gated, gated
    pending = world.apm("approve", "--pending")
    assert ".claude/skills/wip/SKILL.md" in pending, pending
    world.apm("approve", str(collection))
    approved = world.apm("install")
    assert deployed.is_file(), approved


def _locked_native_row(lock_text: str) -> dict:
    """The lock row of the native plugin ``plug`` (one row) in the lock *lock_text*."""
    import yaml

    lock = yaml.safe_load(lock_text) or {}
    rows = [
        d for d in lock.get("dependencies") or [] if str(d.get("local_path", "")).endswith("plug")
    ]
    assert len(rows) == 1, lock.get("dependencies")
    return rows[0]


def _plugin(world: _World, executable: str) -> Path:
    """A Claude plugin folder ``plug``: skills ``hooked`` and ``plain``, plus *executable*.

    ``skill-hook``: the hooked skill's frontmatter is its only executable.
    ``manifest-skill-hook``: the same, in a skill folder ``plugin.json`` declares
    (``extra-skills/review``). ``hooks-file``: a ``hooks/hooks.json`` and no hooked
    skill. ``none``: no executable.
    """
    plugin = world.package.parent / "plug"
    hooked = _HOOKED if executable == "skill-hook" else _HOOKED.split("hooks:", 1)[0] + "---\n"
    for name, text in (("hooked", hooked), ("plain", _PLAIN)):
        (plugin / "skills" / name).mkdir(parents=True)
        (plugin / "skills" / name / "SKILL.md").write_text(text, encoding="ascii")
    manifest = '{"name": "plug"}\n'
    if executable == "manifest-skill-hook":
        review = plugin / "extra-skills" / "review"
        review.mkdir(parents=True)
        (review / "SKILL.md").write_text(_HOOKED.replace("name: hooked", "name: review"), "ascii")
        manifest = '{"name": "plug", "skills": ["./extra-skills", "./skills"]}\n'
    if executable == "hooks-file":
        (plugin / "hooks").mkdir()
        (plugin / "hooks" / "hooks.json").write_text(
            '{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": '
            '[{"type": "command", "command": "echo plugin-hook-ran"}]}]}}\n',
            encoding="ascii",
        )
    (plugin / ".claude-plugin").mkdir()
    (plugin / ".claude-plugin" / "plugin.json").write_text(manifest, encoding="ascii")
    world.manifest["dependencies"] = {"apm": [str(plugin)]}
    dump_yaml(world.manifest, world.manifest_path)
    return plugin


def _declared(world: _World) -> dict[str, object]:
    """Each settings file's ``enabledPlugins`` entries for ``plug`` (Claude and Copilot)."""
    import json

    found: dict[str, object] = {}
    for settings in (".claude/settings.json", ".github/copilot/settings.json"):
        path = world.cwd / settings
        if path.is_file():
            enabled = json.loads(path.read_text(encoding="utf-8")).get("enabledPlugins") or {}
            found.update(
                {f"{settings}:{k}": v for k, v in enabled.items() if k.startswith("plug@")}
            )
    return found


def _claude_enables(world: _World) -> bool:
    """Whether Claude's project settings enable ``plug`` (it is registered and loads)."""
    return any(
        on is True and key.startswith(".claude/settings.json:")
        for key, on in _declared(world).items()
    )


def _live_hooks(world: _World) -> list[str]:
    """Deployed files outside apm_modules/ that carry the plugin's hook command."""
    return sorted(
        path.relative_to(world.cwd).as_posix()
        for path in world.cwd.rglob("*")
        if path.is_file() and "apm_modules" not in path.parts and b"hook-ran" in path.read_bytes()
    )


def _state(world: _World) -> dict[str, bytes]:
    return {
        path.relative_to(world.cwd).as_posix(): path.read_bytes()
        for path in sorted(world.cwd.rglob("*"))
        if path.is_file()
    }


def _printed_approve(output: str) -> tuple[str, ...]:
    """The ``apm approve`` command the install printed, as argv (one, verbatim)."""
    commands = [part for part in output.split("Trust one: apm ")[1:]]
    assert len(commands) == 1, output
    return tuple(shlex.split(commands[0].split(" | ", 1)[0]))


@pytest.mark.parametrize("first", ["gate-off", "gate-on"])
def test_a_native_plugin_hooked_only_by_a_skill_waits_for_approval(
    tmp_path: Path, apm_binary_path: Path, first: str
) -> None:
    """A Claude plugin whose only executable is a skill's frontmatter hook installs
    natively, so it is judged whole: with the gate on it is parked (declared in no
    settings file, its hook not live) until approved, ``apm approve --pending`` lists
    it, and the printed approve plus an install registers it. Installed with the gate
    off, it is judged again once the gate turns on: audit and ``--frozen`` refuse alike
    with nothing written, and the next install withdraws it (I4). Main registered it
    live with the gate on and listed nothing pending."""
    world = _World(tmp_path, apm_binary_path, "project", gate=None if first == "gate-off" else {})
    plugin = _plugin(world, "skill-hook")
    lock_path = world.manifest_path.parent / "apm.lock.yaml"

    installed = world.apm("install")
    if first == "gate-off":  # control: with the gate off it deploys as on 1.0.0
        assert _claude_enables(world), installed
        assert _live_hooks(world) == [".agents/plugins/plug/skills/hooked/SKILL.md"], installed
        row = _locked_native_row(lock_path.read_text(encoding="utf-8"))
        assert not {"exec_status", "exec_allowed_types"} & set(row), row
        # Gate off, nothing is judged: a converged install changes no byte (I2).
        converged = {k: v for k, v in _state(world).items() if not k.startswith("apm_modules/")}
        world.apm("install")
        assert {k: v for k, v in _state(world).items() if not k.startswith("apm_modules/")} == (
            converged
        )

        world.manifest["executables"] = {}
        dump_yaml(world.manifest, world.manifest_path)
        before = _state(world)
        stale = world.apm("audit", "--ci", expect=1)
        assert "records an executables decision the gate no longer makes" in stale, stale
        frozen = world.apm("install", "--frozen", expect=1)
        assert "now gated_pending_approval" in frozen, frozen
        assert _state(world) == before, frozen  # refused: not one byte written
        installed = world.apm("install")

    assert _declared(world) == {}, installed
    assert _live_hooks(world) == [], installed
    row = _locked_native_row(lock_path.read_text(encoding="utf-8"))
    assert row.get("exec_status") == "gated_pending_approval", (row, installed)
    assert not row.get("exec_allowed_types"), (row, installed)
    pending = world.apm("approve", "--pending")
    assert str(plugin) in pending, pending
    world.apm("audit", "--ci")  # parked is the recorded decision; never ungated
    world.apm("install", "--frozen")
    assert _declared(world) == {}

    approve = _printed_approve(installed)
    assert approve == ("approve", str(plugin)), installed
    world.apm(*approve)
    approved = world.apm("install")
    assert _claude_enables(world), approved
    assert _live_hooks(world) == [".agents/plugins/plug/skills/hooked/SKILL.md"], approved
    assert "Trust one:" not in approved, approved
    world.apm("audit", "--ci")
    world.apm("install", "--frozen")
    assert "All packages with executables are approved." in world.apm("approve", "--pending")


@pytest.mark.parametrize("executable", ["hooks-file", "none"])
def test_the_gate_judges_a_native_plugin_as_before_without_a_skill_hook(
    tmp_path: Path, apm_binary_path: Path, executable: str
) -> None:
    """Controls (== main): with the gate on, a plugin with a hook file is parked and
    listed pending; a plugin with no executable registers with no approval."""
    world = _World(tmp_path, apm_binary_path, "project", gate={})
    plugin = _plugin(world, executable)

    installed = world.apm("install")
    pending = world.apm("approve", "--pending")
    if executable == "hooks-file":
        assert _declared(world) == {}, installed
        assert _live_hooks(world) == [], installed
        assert str(plugin) in pending, pending
    else:
        assert _claude_enables(world), installed
        assert (world.cwd / ".agents/plugins/plug/skills/hooked/SKILL.md").is_file(), installed
        assert "Trust one:" not in installed, installed
        assert "All packages with executables are approved." in pending, pending
    world.apm("audit", "--ci")


_BLOCK_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)


def _tree(root: Path) -> dict[str, bytes]:
    """Every file under *root* outside git and APM's module store, by relative path."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not {".git", "apm_modules"} & set(path.relative_to(root).parts)
    }


def _argv(printed: str) -> list[str]:
    """A printed ``apm`` command as arguments for ``_World.apm``, which adds ``-g`` itself."""
    return [arg for arg in shlex.split(printed)[1:] if arg != "-g"]


@pytest.mark.parametrize("first", ["gate-off", "gate-on"])
def test_a_user_scope_native_plugin_hooked_only_by_a_skill_is_judged_once_the_gate_is_on(
    tmp_path: Path, apm_binary_path: Path, first: str
) -> None:
    """``-g``: a Claude plugin whose only executable is a skill's frontmatter hook is
    never live without approval once the user's executables gate is on. Turned on after
    a gate-off install, ``install -g --frozen`` refuses without writing and its printed
    tip converges; either way the next install leaves the plugin pending, ``approve -g
    --pending`` lists it, and the printed approve plus install deploy it."""
    world = _World(tmp_path, apm_binary_path, "user", gate=None if first == "gate-off" else {})
    policy = tmp_path / "org-policy.yml"
    policy.write_text(_BLOCK_POLICY, encoding="ascii")
    # -g reads no APM_POLICY_SOURCE: the user-scope policy source is configured.
    configured = world.runner.run(
        ("config", "set", "policy-source", str(policy)), cwd=world.cwd, env=world.env
    )
    assert configured.returncode == 0, configured.stdout + configured.stderr
    plugin = world.package.parent / "plug"
    for name, text in (("hooked", _HOOKED), ("plain", _PLAIN)):
        (plugin / "skills" / name).mkdir(parents=True)
        (plugin / "skills" / name / "SKILL.md").write_text(text, encoding="ascii")
    (plugin / ".claude-plugin").mkdir()
    (plugin / ".claude-plugin" / "plugin.json").write_text('{"name": "plug"}\n', encoding="ascii")
    world.manifest["dependencies"] = {"apm": [str(plugin)]}
    dump_yaml(world.manifest, world.manifest_path)
    claude = world.skills.parent
    settings = claude / "settings.json"
    lock_path = world.manifest_path.parent / "apm.lock.yaml"
    first_install = world.apm("install")
    assert "enforcement=block" in first_install, first_install
    if first == "gate-off":
        locked = _locked_native_row(lock_path.read_text(encoding="utf-8"))
        assert locked.get("exec_status") is None, first_install
        world.manifest["executables"] = {}
        dump_yaml(world.manifest, world.manifest_path)
        # The native copy lives in the user plugins root, beside ~/.claude and the lock.
        plugins = claude.parent / ".agents" / "plugins"
        assert (plugins / "plug").is_dir(), first_install
        before = (_tree(claude), _tree(plugins), lock_path.read_bytes())
        frozen = world.apm("install", "--frozen", expect=1)
        assert "now gated_pending_approval" in frozen, frozen
        assert (_tree(claude), _tree(plugins), lock_path.read_bytes()) == before, frozen
        tip = re.search(r"Run '(apm install (?:-g )?--no-frozen)'", frozen)
        assert tip, frozen
        world.apm(*_argv(tip.group(1)))  # the printed tip, verbatim, converges
        assert world.apm("install", "--frozen")
    else:
        assert "plug@" not in (settings.read_text("utf-8") if settings.is_file() else "")

    gated = world.apm("install")

    row = _locked_native_row(lock_path.read_text(encoding="utf-8"))
    assert row.get("exec_status") == "gated_pending_approval", (row, gated)
    assert not row.get("exec_allowed_types"), (row, gated)  # nothing admitted
    assert "plug@" not in (settings.read_text("utf-8") if settings.is_file() else ""), gated
    pending = world.apm("approve", "--pending")
    assert "plug" in pending, pending
    approve = re.search(r"Trust one: (apm approve (?:-g )?\S+)", gated)
    assert approve, gated
    world.apm(*_argv(approve.group(1)))
    deployed = world.apm("install")
    row = _locked_native_row(lock_path.read_text(encoding="utf-8"))
    assert row.get("exec_status") == "deployed", (row, deployed)
    assert "plug@" in settings.read_text("utf-8"), deployed
    world.apm("install", "--frozen")


def test_a_hooked_skill_in_a_declared_skill_folder_waits_for_approval(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The gate reads the skill folders the plugin declares (``plugin.json``
    ``skills``), as the native copy deploys them: a hooked skill there parks the
    plugin until the printed approve, then it registers."""
    world = _World(tmp_path, apm_binary_path, "project", gate={})
    plugin = _plugin(world, "manifest-skill-hook")
    review = world.cwd / ".agents" / "plugins" / "plug" / "extra-skills" / "review" / "SKILL.md"

    installed = world.apm("install")
    assert _declared(world) == {}, installed
    assert not review.exists(), installed
    assert _live_hooks(world) == [], installed
    assert "Trust one: apm approve" in installed, installed
    pending = world.apm("approve", "--pending")
    assert str(plugin) in pending, pending
    world.apm("audit", "--ci")

    world.apm(*_printed_approve(installed))
    approved = world.apm("install")
    assert _claude_enables(world), approved
    assert "echo skill-hook-ran" in review.read_text(encoding="ascii"), approved
    assert _live_hooks(world) == [".agents/plugins/plug/extra-skills/review/SKILL.md"], approved
    world.apm("audit", "--ci")
