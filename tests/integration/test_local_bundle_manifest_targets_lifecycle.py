"""``apm install <bundle>`` honours the consumer's ``apm.yml`` targets (#3649).

The manifest's declared targets restrict where a local bundle's files land, exactly
like a declarative install (with a Claude target the bundle loads as a native plugin
and ``apm.yml`` declares it, #7186):
``--target`` > ``apm.yml`` targets > ``apm config target`` > auto-detect.
The chain then proves the bundle deployment is stable for ``audit --ci``,
re-install, ``install --frozen`` and a cold clone.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.integration._install_audit_replay_kit import (
    NO_POLICY,
    ReplayWorld,
    apm_package,
    lock_bytes,
    tree_digest,
    write,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_apm_binary, pytest.mark.e2e]

_DECLARED = (
    ".claude/rules/glob.md",
    ".cursor/rules/glob.mdc",
    ".agents/plugins/bundler/skills/helper/SKILL.md",
)
_UNDECLARED_ROOTS = (".github", ".codex", ".opencode", ".gemini")


def _packed_bundle(
    world: ReplayWorld, tmp_path: Path, *, archive: bool, hooked: bool = False
) -> Path:
    producer = world.sources / "bundler"
    apm_package(producer, "bundler")
    if hooked:
        write(producer / "scripts/start.sh", "#!/bin/sh\necho hi\n")
        hook = {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"}
        write(
            producer / ".apm/hooks/start.json",
            json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}),
        )
    write(
        producer / "apm.yml",
        "name: bundler\nversion: 1.0.0\ndescription: b\nlicense: MIT\ndependencies:\n  apm: []\n",
    )
    world.apm("install", NO_POLICY, "--target", "claude", cwd=producer)
    out = tmp_path / "out"
    world.apm("pack", "-o", str(out), *(("--archive",) if archive else ()), cwd=producer)
    artifact = out / ("bundler-1.0.0.zip" if archive else "bundler-1.0.0")
    assert artifact.exists()
    return artifact


@pytest.mark.parametrize("archive", [False, True], ids=["directory", "archive"])
def test_bundle_install_lands_only_in_manifest_targets(
    tmp_path: Path, apm_binary_path: Path, archive: bool
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    artifact = _packed_bundle(world, tmp_path, archive=archive)
    project = world.project
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude, cursor]\n")
    write(project / ".gitignore", "apm_modules/\n")
    manifest = (project / "apm.yml").read_bytes()

    world.apm("install", str(artifact), NO_POLICY)
    for path in _DECLARED:
        assert (project / path).is_file(), path
    for root in _UNDECLARED_ROOTS[1:]:
        assert not (project / root).exists(), root
    # Copilot also reads .claude/settings.json: its own settings keep the plugin off.
    copilot = project / ".github" / "copilot" / "settings.json"
    assert sorted(p.relative_to(project).as_posix() for p in (project / ".github").rglob("*")) == [
        ".github/copilot",
        ".github/copilot/settings.json",
    ]
    assert set(json.loads(copilot.read_text(encoding="utf-8"))["enabledPlugins"].values()) == {
        False
    }
    assert not (project / ".claude" / "skills").exists()
    claude = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))
    enabled = [k for k, on in (claude.get("enabledPlugins") or {}).items() if on is True]
    assert [k.split("@")[0] for k in enabled] == ["bundler"], claude
    declared = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
    assert declared["targets"] == ["claude", "cursor"], declared
    assert declared["dependencies"]["apm"] == [str(artifact)], declared
    assert (project / "apm.yml").read_bytes().startswith(manifest)
    world.audit_clean()

    lock = lock_bytes(project)
    tree = tree_digest(project)
    world.apm("install", str(artifact), NO_POLICY)
    world.apm("install", "--frozen", NO_POLICY)
    assert lock_bytes(project) == lock
    assert tree_digest(project) == tree
    world.audit_clean()

    clone = world.cold_clone()
    world.audit_clean(cwd=clone)
    world.apm("install", "--frozen", NO_POLICY, cwd=clone)
    assert world.git(clone, "status", "--porcelain") == ""
    world.audit_clean(cwd=clone)


def test_bundle_install_explicit_target_still_wins(tmp_path: Path, apm_binary_path: Path) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    artifact = _packed_bundle(world, tmp_path, archive=False)
    project = world.project
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude, cursor]\n")

    world.apm("install", str(artifact), "--target", "copilot", NO_POLICY)
    assert (project / ".github/agents/rev.agent.md").is_file()
    assert not (project / ".claude").exists()
    assert not (project / ".cursor").exists()
    # An explicit --target over an unchanged apm.yml is precedence: audit and
    # --frozen agree it is not a dropped target (#4517).
    world.audit_clean()
    lock = lock_bytes(project)
    tree = tree_digest(project)
    world.apm("install", "--frozen", NO_POLICY)
    assert lock_bytes(project) == lock
    assert tree_digest(project) == tree


def test_dropping_a_declared_target_after_an_explicit_target_install_is_refused(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Precedence never hides a real drop: apm.yml stops declaring a target it declared."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    artifact = _packed_bundle(world, tmp_path, archive=False)
    project = world.project
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude, cursor]\n")
    world.apm("install", str(artifact), NO_POLICY)
    world.apm("install", str(artifact), "--target", "copilot", NO_POLICY)
    assert (project / ".claude/rules/glob.md").is_file()
    assert (project / ".github/agents/rev.agent.md").is_file()

    manifest = project / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("[claude, cursor]", "[cursor]"),
        encoding="utf-8",
    )
    lock = lock_bytes(project)
    tree = tree_digest(project)

    audit = world.apm("audit", "--ci", NO_POLICY, expect=1)
    text = " ".join((audit.stdout + audit.stderr).split())
    assert "lockfile-targets-current" in text and "claude" in text, text
    frozen = world.apm("install", "--frozen", NO_POLICY, expect=1)
    text = " ".join((frozen.stdout + frozen.stderr).split())
    assert "apm.yml no longer declares target(s) claude" in text, text
    assert "copilot" not in text.split("apm.yml no longer declares target(s)")[1][:40], text
    # A refused frozen install writes nothing.
    assert lock_bytes(project) == lock
    assert tree_digest(project) == tree


def _rules(project: Path) -> dict[str, bytes]:
    """Every instruction rendering on disk: Claude's rules and Copilot's instructions."""
    found = {}
    for folder, pattern in ((".claude/rules", "*.md"), (".github/instructions", "*.md")):
        for path in sorted((project / folder).glob(pattern)):
            found[f"{folder}/{path.name}"] = path.read_bytes()
    return found


@pytest.mark.parametrize(
    "targets",
    ["claude", "claude, cursor", "claude, copilot"],
    ids=["claude", "claude-cursor", "claude-copilot"],
)
def test_a_native_bundle_still_lands_its_instructions_in_claude_rules(
    tmp_path: Path, apm_binary_path: Path, targets: str
) -> None:
    """D6 = B (#7186): no plugin format carries instructions to Claude or Copilot, so a
    bundle that loads natively still lands them as .claude/rules and Copilot's
    instructions, byte for byte as the loose route does, recorded for the bundle and
    removed with it."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    artifact = _packed_bundle(world, tmp_path, archive=False)
    twin = world.project.parent / "twin"
    write(twin / "apm.yml", f"name: twin\nversion: 1.0.0\ntargets: [{targets}]\n")
    world.apm("install", str(artifact), "--as", "loose-twin", NO_POLICY, cwd=twin)
    loose = _rules(twin)
    assert ".claude/rules/glob.md" in loose, sorted(loose)
    copilot = "copilot" in targets
    assert (".github/instructions/glob.instructions.md" in loose) == copilot, sorted(loose)
    project = world.project
    write(project / "apm.yml", f"name: proj\nversion: 1.0.0\ntargets: [{targets}]\n")
    write(project / ".gitignore", "apm_modules/\n")

    world.apm("install", str(artifact), NO_POLICY)

    plugin = project / ".agents" / "plugins" / "bundler"
    assert (plugin / ".claude-plugin" / "plugin.json").is_file(), sorted(project.rglob("*"))
    assert _rules(project) == loose
    assert not [p for p in plugin.rglob("*") if p.parent.name == "rules"], sorted(plugin.rglob("*"))
    lock = (project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert ".claude/rules/glob.md" in lock, lock
    world.audit_clean()
    world.apm("uninstall", str(artifact))
    assert _rules(project) == {}


def _installed(project: Path) -> dict:
    """The installed project: every file's bytes, the lock and apm.yml read apart."""
    files = {
        p.relative_to(project).as_posix(): p.read_bytes()
        for p in sorted(project.rglob("*"))
        if p.is_file()
        and p.name not in ("apm.lock.yaml", "apm.yml")
        and p.parent.name != ".apm-local"  # this machine's installation id
    }
    lock = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    lock.pop("generated_at", None)
    return {
        "files": files,
        "lock": lock,
        "manifest": yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8")),
    }


@pytest.mark.parametrize("targets", ["claude", "claude, copilot"], ids=["claude", "both"])
def test_a_named_bundle_installs_as_its_declared_path_does(
    tmp_path: Path, apm_binary_path: Path, targets: str
) -> None:
    """In a project that targets Claude, `apm install <bundle>` and a declared bundle
    path install the same native plugin (D6 = B)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    artifact = _packed_bundle(world, tmp_path, archive=False)
    project = world.project
    write(project / "apm.yml", f"name: proj\nversion: 1.0.0\ntargets: [{targets}]\n")
    world.apm("install", str(artifact), NO_POLICY)
    named = _installed(project)
    shutil.rmtree(project)
    write(
        project / "apm.yml",
        f"name: proj\nversion: 1.0.0\ntargets: [{targets}]\n"
        f"dependencies:\n  apm:\n    - {artifact}\n",
    )

    world.apm("install", NO_POLICY)

    assert _installed(project) == named
    assert (project / ".agents" / "plugins" / "bundler" / "plugin.json").is_file()


@pytest.mark.parametrize("hooked", [False, True], ids=["plain", "hooked"])
@pytest.mark.parametrize("home", ["no-claude", "personal-claude"])
@pytest.mark.parametrize("route", ["explicit", "declared"])
def test_a_bundle_lands_its_instructions_only_for_the_project_targets(
    tmp_path: Path, apm_binary_path: Path, route: str, home: str, hooked: bool
) -> None:
    """D6 = B (#7186): the instructions a bundle lands beside its plugin follow the
    project's targets. A [copilot]-only project gets Copilot's instructions, as the
    loose route lands them, and nothing under .claude; a developer's personal Claude
    gets no rules from the bundle either, on the native or the loose route."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    artifact = _packed_bundle(world, tmp_path, archive=False, hooked=hooked)
    twin = world.project.parent / "twin"
    write(twin / "apm.yml", "name: twin\nversion: 1.0.0\ntargets: [copilot]\n")
    world.apm("install", str(artifact), "--as", "loose-twin", NO_POLICY, cwd=twin)
    loose = _rules(twin)
    assert ".github/instructions/glob.instructions.md" in loose, sorted(loose)
    project = world.project
    manifest = "name: proj\nversion: 1.0.0\ntargets: [copilot]\n"
    if route == "declared":
        manifest += f"dependencies:\n  apm:\n    - {artifact}\n"
    write(project / "apm.yml", manifest)
    write(project / ".gitignore", "apm_modules/\n")
    # The user's own Claude settings: a folder the project does not target.
    write(project / ".claude/settings.json", "{}\n")
    if home == "personal-claude":
        user_home = Path(world.env["HOME"])
        (user_home / ".claude").mkdir(parents=True, exist_ok=True)
        trusted = {"projects": {str(project): {"hasTrustDialogAccepted": True}}}
        write(user_home / ".claude.json", json.dumps(trusted) + "\n")
        _commit(project, world.env)

    world.apm("install", *((str(artifact),) if route == "explicit" else ()), NO_POLICY)

    claude = sorted(p.relative_to(project).as_posix() for p in (project / ".claude").rglob("*"))
    assert not (project / ".claude/rules").exists(), claude
    if home == "no-claude":
        assert claude == [".claude/settings.json"], claude
    assert _rules(project) == loose
    world.audit_clean()


def _commit(project: Path, env: dict[str, str]) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@local", "-c", "commit.gpgsign=false"]
    for argv in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "seed"]):
        subprocess.run([*git, *argv], cwd=project, env=env, check=True)


def _gated_bundle(world: ReplayWorld, tmp_path: Path) -> Path:
    """A packed bundle without hooks whose one executable is an MCP server."""
    producer = world.sources / "gated"
    apm_package(producer, "gated")
    server = "  mcp:\n    - name: gated-mcp\n      registry: false\n      transport: stdio\n"
    write(
        producer / "apm.yml",
        "name: gated\nversion: 1.0.0\ndescription: g\nlicense: MIT\ndependencies:\n"
        f"  apm: []\n{server}      command: gated-server\n",
    )
    world.apm("install", NO_POLICY, "--target", "claude", cwd=producer)
    out = tmp_path / "gated-out"
    world.apm("pack", "-o", str(out), cwd=producer)
    bundle = out / "gated-1.0.0"
    assert (bundle / "plugin.json").is_file() and not (bundle / ".claude-plugin").exists()
    return bundle


def test_a_declared_bundle_not_yet_approved_installs_as_on_1_0_0_then_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Executables gate on, nothing approved: a bundle that is a Claude plugin only through
    its sealed root plugin.json installs loose as 1.0.0 did (its files, not its server),
    declares no plugin, and approving it then converges it to the native plugin."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    bundle = _gated_bundle(world, tmp_path)
    project = world.project
    write(
        project / "apm.yml",
        "name: proj\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        f"dependencies:\n  apm:\n    - {bundle.as_posix()}\nexecutables:\n  allow: {{}}\n",
    )
    manifest = (project / "apm.yml").read_bytes()

    world.apm("install")

    assert (project / ".claude/rules/glob.md").is_file()
    assert (project / ".claude/skills/helper/SKILL.md").is_file()
    assert not (project / ".agents/plugins").exists()
    assert (
        "gated-mcp" not in (project / ".mcp.json").read_text(encoding="utf-8")
        if (project / ".mcp.json").exists()
        else True
    )
    assert (project / "apm.yml").read_bytes() == manifest
    world.apm("audit", "--ci")

    world.apm("approve", "--all")
    world.apm("install")

    assert (project / ".agents/plugins/gated/plugin.json").is_file()
    assert not (project / ".claude/skills/helper").exists()
    assert (project / ".claude/rules/glob.md").is_file()
    world.audit_clean()


@pytest.mark.parametrize("targets", ["claude", "claude, copilot"], ids=["claude", "claude-copilot"])
def test_a_native_bundle_rebuilt_without_instructions_retires_the_ones_it_landed(
    tmp_path: Path, apm_binary_path: Path, targets: str
) -> None:
    """A bundle that loads natively lands its instructions beside the plugin; rebuilt
    without them, the next install removes the ones it landed and their lock rows, and
    changes nothing else but the bundle's own copies (I1, I4)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    artifact = _packed_bundle(world, tmp_path, archive=False)
    project = world.project
    write(project / "apm.yml", f"name: proj\nversion: 1.0.0\ntargets: [{targets}]\n")
    write(project / ".gitignore", "apm_modules/\n")
    world.apm("install", str(artifact), NO_POLICY)
    landed = _rules(project)
    assert ".claude/rules/glob.md" in landed, sorted(landed)
    before = _installed(project)
    producer = world.sources / "bundler"
    shutil.rmtree(producer / ".apm" / "instructions")
    shutil.rmtree(tmp_path / "out")
    world.apm("install", NO_POLICY, "--target", "claude", cwd=producer)
    world.apm("pack", "-o", str(tmp_path / "out"), cwd=producer)

    world.apm("install", str(artifact), NO_POLICY)

    assert _rules(project) == {}
    lock = (project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert not [path for path in landed if path in lock], lock
    after = _installed(project)
    changed = {
        path
        for path in before["files"].keys() | after["files"].keys()
        if before["files"].get(path) != after["files"].get(path)
    }
    assert changed - set(landed) == {
        path for path in changed if path.startswith((".agents/plugins/", "apm_modules/"))
    }, sorted(changed)
    world.audit_clean()
