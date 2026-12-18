"""Pi coding agent target: install, update and uninstall at project and user scope (#2908).

PROMISE: P-LAW-routing.authorized_targets_only -- ``apm install`` with the
``pi`` target delivers a package's skill and command to Pi's standard dirs,
and only there: no other target root changes (source: #2908 apm-scope:v1
record; CEO decision 2026-12-02 "Pi harness 0.40").
PROMISE: P-LAW-ownership.preserve_unowned -- APM never writes Pi's own
settings.json or trust.json; the user's settings survive every command.
PROMISE: P-INV-I1 -- the lockfile records the Pi files; uninstall drops the
row and leaves zero residue.
PROMISE: P-INV-I2 -- a converged reinstall changes no bytes.
PROMISE: P-INV-I5 -- a project command writes nothing under HOME and a
user-scope command nothing in the project.
PROMISE: P-INV-I9 -- a project install prints exactly one [i] hint that Pi
loads project resources only after project trust (CTO change 7).

CELL: OP={install,update,uninstall} SRC=local-path PRIM={skill,command}
SCOPE={project,user} TGT=pi (and claude, claude+pi, claude for the control).

Every path expectation lives in ``LAYOUT`` and ``WRITE_SET``. Red-first: on
main ``pi`` is not a target (``Unknown target 'pi'``, exit 2).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest
import yaml

from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.targets import KNOWN_TARGETS, USER_ROOT_VARIABLES
from tests.lifecycle import driver
from tests.lifecycle.oracles import Evidence, check_obligation
from tests.lifecycle.scenarios._kit import approved_window, changed_paths
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I5",
        "P-INV-I9",
        "P-LAW-routing.authorized_targets_only",
        "P-LAW-ownership.preserve_unowned",
    ),
]

PACKAGE = "pi-kit"
SKILL = "pi-kit-skill"
COMMAND = "pi-kit-review"
# The registry key this module exercises; every other path comes from its profile.
TARGET = "pi"


@dataclass(frozen=True)
class PiLayout:
    """Pi's standard paths at one scope, relative to the deploy root (project or HOME)."""

    skill: str
    prompt: str
    settings: str  # Pi's own settings file: APM never writes it
    trust: str  # Pi's saved trust decisions, relative to HOME: APM never writes it
    mcp: str  # "<snapshot root>:<path>"; user scope runs in the PI_CODING_AGENT_DIR sandbox


LAYOUT = {
    "project": PiLayout(
        skill=f".agents/skills/{SKILL}/SKILL.md",
        prompt=f".pi/prompts/{COMMAND}.md",
        settings=".pi/settings.json",
        trust=".pi/agent/trust.json",
        mcp="project:.pi/mcp.json",
    ),
    "user": PiLayout(
        skill=f".pi/agent/skills/{SKILL}/SKILL.md",
        prompt=f".pi/agent/prompts/{COMMAND}.md",
        settings=".pi/agent/settings.json",
        trust=".pi/agent/trust.json",
        mcp="pi-agent:mcp.json",
    ),
}
# Snapshot root of the user-scope PI_CODING_AGENT_DIR sandbox, under the world root.
PI_AGENT_ROOT = "pi-agent"
# Each scope's declared write set, as "<root>:<prefix>" over the snapshot roots:
# Pi's files plus APM's own manifest, lock, modules, receipts and caches (I5).
WRITE_SET = {
    "project": (
        f"project:.agents/skills/{SKILL}",
        "project:.pi/prompts",
        "project:apm.yml",
        "project:apm.lock.yaml",
        "project:apm_modules",
        "project:.gitignore",
        "project:.gitattributes",
        "project:.apm-local",
        "home:.apm/deployment-receipts",
        "home:.apm-local",
        "home:.cache",
        "home:.local",
    ),
    "user": (
        f"home:.pi/agent/skills/{SKILL}",
        "home:.pi/agent/prompts",
        "home:.apm",
        "home:.apm-local",
        "home:.cache",
        "home:.local",
    ),
}
# APM's own bookkeeping, ignored when checking residue after uninstall.
BOOKKEEPING = (
    "project:apm.yml",
    "project:apm.lock.yaml",
    "project:apm_modules",
    "project:.gitignore",
    "project:.gitattributes",
    "project:.apm-local",
    # The local package source the cell edits for the update step.
    "project:vendor",
    "home:.apm",
    "home:.apm-local",
    "home:.cache",
    "home:.local",
    "apm-home:",
)
# The user's own Pi settings, seeded before every cell: bytes must survive.
USER_SETTINGS = '{\n  "theme": "dark",\n  "packages": ["npm:@example/user-owned@1.0.0"]\n}\n'


def status_blocks(output: str) -> list[str]:
    """Status blocks (``[i]``, ``[!]``, ...) with their wrapped lines, left-stripped."""
    return [b.lstrip() for b in re.split(r"(?m)^(?=\s*\[[a-z!*+>]\])", output)]


def trust_hints(output: str) -> list[str]:
    """``[i]`` status blocks (wrapped lines included) that mention trust."""
    return [
        b for b in status_blocks(output) if b.startswith("[i]") and re.search(r"\btrust", b, re.I)
    ]


@dataclass
class PiWorld:
    world: World
    scope: str
    package_root: Path

    @property
    def deploy_root(self) -> Path:
        return self.world.home if self.scope == "user" else self.world.project

    @property
    def manifest_root(self) -> Path:
        return self.world.apm_home if self.scope == "user" else self.world.project

    @property
    def layout(self) -> PiLayout:
        return LAYOUT[self.scope]

    @property
    def settings_path(self) -> Path:
        return self.deploy_root / self.layout.settings

    @property
    def trust_path(self) -> Path:
        return self.world.home / self.layout.trust

    @property
    def spec(self) -> str:
        if self.scope == "user":
            return str(self.package_root)
        return "./" + self.package_root.relative_to(self.world.project).as_posix()

    def apm(self, *args: str):
        result = driver.run(self.world, args, scope=self.scope)
        assert result.returncode == 0, (
            f"apm {' '.join(args)} ({self.scope}) exited {result.returncode}, "
            f"expected 0\n{result.stdout}\n{result.stderr}"
        )
        assert not self.trust_path.exists(), f"apm {' '.join(args)} wrote {self.trust_path}"
        return result

    def set_targets(self, *targets: str) -> None:
        manifest = self.manifest_root / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        data["targets"] = list(targets)
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    def snapshot(self) -> ArtifactSnapshotSet:
        roots = {"project": self.world.project, "home": self.world.home}
        if not self.world.apm_home.resolve().is_relative_to(self.world.home.resolve()):
            roots["apm-home"] = self.world.apm_home
        return ArtifactSnapshotSet.capture(roots)

    def lock_rows(self) -> list:
        lock = LockFile.read(self.manifest_root / "apm.lock.yaml")
        if lock is None:
            return []
        return [
            dep
            for dep in lock.get_package_dependencies()
            if PACKAGE in f"{dep.repo_url} {dep.local_path or ''}"
        ]


def _author(root: Path) -> Path:
    factory = LocalPackageFactory(root)
    package = factory.create(PACKAGE, version="1.0.0")
    factory.add_skill(
        package, SKILL, f"---\nname: {SKILL}\ndescription: Pi kit skill.\n---\n\nUse v1.\n"
    )
    factory.add_command(
        package, COMMAND, "---\ndescription: Pi kit review command.\n---\n\nReview v1.\n"
    )
    return package.root


def _bump(package_root: Path) -> None:
    """Version 1.1.0 with new skill and command bodies (``v1`` -> ``v2``)."""
    sources = [*package_root.rglob("SKILL.md"), *package_root.rglob("*.prompt.md")]
    assert len(sources) == 2, sources
    for source in sources:
        source.write_text(source.read_text(encoding="utf-8").replace("v1.", "v2."), "utf-8")
    manifest = package_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["version"] = "1.1.0"
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _scene(world: World, scope: str) -> PiWorld:
    use_policy(world, "allow")
    base = world.root / "pi-src" if scope == "user" else world.project / "vendor"
    scene = PiWorld(world, scope, _author(base))
    scene.set_targets("pi")
    scene.settings_path.parent.mkdir(parents=True, exist_ok=True)
    scene.settings_path.write_text(USER_SETTINGS, encoding="utf-8")
    return scene


def _under(path: str, prefixes: tuple[str, ...]) -> bool:
    """Whether ``<root>:<path>`` sits at or below one of *prefixes* (``"<root>:"`` = whole root)."""
    return any(
        path.startswith(p) if p.endswith(":") else path == p or path.startswith(p + "/")
        for p in prefixes
    )


def _outside_write_set(scope: str, changed: frozenset[str]) -> list[str]:
    """Durable changes outside the scope's declared write set (I5).

    A created parent directory of a declared path (``.agents`` for
    ``.agents/skills/<n>``) is part of that write.
    """
    allowed = (*WRITE_SET[scope], "apm-home:")
    return sorted(
        path
        for path in changed
        if not _under(path, allowed) and not any(p.startswith(path + "/") for p in allowed)
    )


def _assert_installed(scene: PiWorld, body: str) -> None:
    skill = scene.deploy_root / scene.layout.skill
    prompt = scene.deploy_root / scene.layout.prompt
    assert skill.is_file(), f"skill not at {scene.layout.skill}"
    assert prompt.is_file(), f"prompt template not at {scene.layout.prompt}"
    assert f"Use {body}." in skill.read_text(encoding="utf-8"), skill
    assert f"Review {body}." in prompt.read_text(encoding="utf-8"), prompt
    assert scene.settings_path.read_text(encoding="utf-8") == USER_SETTINGS, (
        "Pi settings.json changed"
    )
    rows = scene.lock_rows()
    assert len(rows) == 1, [dep.repo_url for dep in rows]
    deployed = set(rows[0].deployed_files or [])
    for rel in (scene.layout.skill, scene.layout.prompt):
        assert any(rel == f or rel.startswith(f.rstrip("/") + "/") for f in deployed), (
            f"I1: {rel} is deployed but not recorded in the lock row: {sorted(deployed)}"
        )


def _receipt(promise: str, scope: str, before, after, result, evidence: Evidence) -> None:
    """Credit harness contract cell ``<promise>|<TARGET>|<scope>`` once *evidence* holds."""
    check_obligation(
        f"{promise}|{TARGET}|{scope}",
        strength="e2e-evidence",
        before=before,
        after=after,
        result=result,
        evidence=evidence,
        scope=scope,
    )


def _deploy_root_id(scope: str) -> str:
    """Snapshot root id of the scope's deploy root (see ``PiWorld.snapshot``)."""
    return "home" if scope == "user" else "project"


def _foreign_roots(scope: str) -> tuple[str, ...]:
    """Every other registered target's root at *scope*, minus roots Pi deploys into."""
    own = (LAYOUT[scope].skill, LAYOUT[scope].prompt)
    roots = set()
    for name, profile in KNOWN_TARGETS.items():
        if name == TARGET:
            continue
        if scope == "project":
            root = profile.root_dir
        elif name in USER_ROOT_VARIABLES:
            root = USER_ROOT_VARIABLES[name].default_dir
        else:
            root = profile.user_root_dir or profile.root_dir
        root = (root or "").rstrip("/")
        if root and not any(path == root or path.startswith(root + "/") for path in own):
            roots.add(root)
    return tuple(sorted(roots))


FOREIGN_SENTINEL = "apm-foreign-sentinel.md"


def _seed_foreign_roots(scene: PiWorld) -> tuple[str, ...]:
    """Write one user file into every other target's root so an edit or delete shows."""
    roots = _foreign_roots(scene.scope)
    for root in roots:
        sentinel = scene.deploy_root / root / FOREIGN_SENTINEL
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_text(f"user file in {root}\n", encoding="utf-8")
    return roots


def _files(snapshots: ArtifactSnapshotSet, root_id: str) -> set[str]:
    return {e.relative_path for e in snapshots.snapshot(root_id).entries if e.kind == "file"}


def _recorded_files(snapshots: ArtifactSnapshotSet, root_id: str, deployed: list[str]) -> set[str]:
    """Files under the lock row's ``deployed_files`` entries (an entry may be a directory)."""
    prefixes = [f.rstrip("/") for f in deployed]
    return {
        path
        for path in _files(snapshots, root_id)
        if any(path == p or path.startswith(p + "/") for p in prefixes)
    }


def _overlay_receipt(world: World) -> dict:
    """``receipt.files`` of the clone's overlay state (``<git-dir>/apm/harness-overlay.json``)."""
    git_dir = subprocess.run(
        ["git", "-C", str(world.project), "rev-parse", "--absolute-git-dir"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    path = Path(git_dir) / "apm" / "harness-overlay.json"
    data = json.loads(path.read_text(encoding="utf-8")) if git_dir and path.is_file() else {}
    return (data.get("receipt") or {}).get("files") or {}


def _personal_or_parent(path: str, personal: tuple[str, ...]) -> bool:
    """``<root>:<path>`` is a personal file, a folder holding one, or git's own state."""
    return _under(path, personal) or any(p.startswith(path + "/") for p in personal)


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_install_update_uninstall_in_standard_dirs(lifecycle_world: World, scope: str) -> None:
    """#6608 (rule (e)): use_policy makes the project a git checkout, so the seeded
    untracked harness roots get the package as personal files: only in the clone's
    overlay receipt, never in the lock, and uninstall removes them. Pi's own team
    outputs and lock rows hold exactly as before."""
    scene = _pi_standard_dirs(lifecycle_world, scope, personal=scope == "project")

    assert scene.settings_path.read_text(encoding="utf-8") == USER_SETTINGS


def test_pi_install_update_uninstall_outside_git(lifecycle_world: World) -> None:
    """Control (#6608 rule (e)): outside git a project is legacy, so the old project row
    holds verbatim (no personal state)."""
    scene = _pi_standard_dirs(lifecycle_world, "project", personal=False, outside_git=True)

    assert not (lifecycle_world.project / ".git").exists()
    assert scene.settings_path.read_text(encoding="utf-8") == USER_SETTINGS


def _pi_standard_dirs(
    lifecycle_world: World, scope: str, *, personal: bool, outside_git: bool = False
) -> PiWorld:
    scene = _scene(lifecycle_world, scope)
    if outside_git:
        shutil.rmtree(lifecycle_world.project / ".git")
    foreign = _seed_foreign_roots(scene)
    rid = _deploy_root_id(scope)
    deployed = (scene.layout.skill, scene.layout.prompt)
    seeded = scene.snapshot()

    install = scene.apm("install", scene.spec)
    installed = scene.snapshot()
    _assert_installed(scene, "v1")
    mine = tuple(sorted(_overlay_receipt(lifecycle_world))) if personal else ()
    skip = (*(f"{rid}:{path}" for path in mine), f"{rid}:.git") if personal else ()
    lock_text = (scene.manifest_root / "apm.lock.yaml").read_text(encoding="utf-8")
    assert not [p for p in mine if p in lock_text], f"I1: a personal file is locked: {mine}"
    assert all(p.split("/")[0] in foreign for p in mine), f"personal outside seeded roots: {mine}"
    kept = tuple(f"{root}/{FOREIGN_SENTINEL}" for root in foreign) if personal else foreign
    changed = frozenset(
        p for p in changed_paths(seeded, installed) if not _personal_or_parent(p, skip)
    )
    outside = _outside_write_set(scope, changed)
    assert not outside, f"I5: writes outside the declared write set: {outside}"
    _receipt(
        "HC-DEPLOY-01.skills",
        scope,
        seeded,
        installed,
        install,
        Evidence(exit=0, present={rid: (scene.layout.skill,)}),
    )
    _receipt(
        "HC-ISOLATE-01",
        scope,
        seeded,
        installed,
        install,
        Evidence(exit=0, present={rid: deployed}, unchanged={rid: kept}),
    )
    if scope == "project":
        hints = trust_hints(f"{install.stdout}\n{install.stderr}")
        assert len(hints) == 1, f"expected one [i] Pi trust hint, got {hints}\n{install.stdout}"
        _receipt(
            "HC-TRUST-01",
            scope,
            seeded,
            installed,
            install,
            Evidence(
                exit=0,
                present={rid: deployed},
                unchanged={rid: (scene.layout.settings,)},
                expected=1,
                observed=len(hints),
            ),
        )

    again = scene.apm("install")
    converged = scene.snapshot()
    assert not changed_paths(installed, converged), "I2: a converged reinstall wrote bytes"
    _receipt(
        "HC-DEPLOY-02",
        scope,
        installed,
        converged,
        again,
        Evidence(exit=0, unchanged={rid: tuple(sorted({p.split("/")[0] for p in deployed}))}),
    )

    _bump(scene.package_root)
    lock_path = scene.manifest_root / "apm.lock.yaml"
    lock_before = lock_path.read_bytes()
    bumped = scene.snapshot()
    update = scene.apm("update", "-y")
    updated = scene.snapshot()
    _assert_installed(scene, "v2")
    rewritten = {f"{rid}:{path}" for path in deployed}
    _receipt(
        "HC-UPDATE-01",
        scope,
        bumped,
        updated,
        update,
        Evidence(
            exit=0,
            present={rid: deployed},
            expected={"rewritten": rewritten, "lock_rewritten": True},
            observed={
                "rewritten": rewritten & changed_paths(bumped, updated),
                "lock_rewritten": lock_path.read_bytes() != lock_before,
            },
        ),
    )

    recorded = _recorded_files(updated, rid, scene.lock_rows()[0].deployed_files or [])
    assert set(deployed) <= recorded, f"I1: the lock row does not record {deployed}: {recorded}"
    uninstall = scene.apm("uninstall", scene.spec)
    removed_all = scene.snapshot()
    assert not scene.lock_rows(), "I1: uninstall kept the lock row"
    removed = {
        path
        for path in _files(updated, rid) - _files(removed_all, rid)
        if not _under(f"{rid}:{path}", BOOKKEEPING) and path not in mine
    }
    _receipt(
        "HC-UNINSTALL-01",
        scope,
        updated,
        removed_all,
        uninstall,
        Evidence(
            exit=0,
            absent={rid: tuple(sorted(recorded))},
            unchanged={rid: (*kept, scene.layout.settings)},
            expected=sorted(recorded),
            observed=sorted(removed),
        ),
    )
    git_state = (f"{rid}:.git",) if personal else ()
    residue = sorted(
        p for p in changed_paths(seeded, removed_all) if not _under(p, (*BOOKKEEPING, *git_state))
    )
    assert not residue, f"residue after uninstall (personal files included): {residue}"
    return scene


def _other_target_roots() -> set[str]:
    roots = set()
    for name, profile in KNOWN_TARGETS.items():
        if name != "pi" and profile.root_dir:
            roots.add(PurePosixPath(profile.root_dir).parts[0])
    return roots - {".agents"}  # Pi reads .agents/skills too: shared, not another root


def test_pi_leaves_a_non_pi_target_untouched(lifecycle_world: World) -> None:
    """Negative control: adding then dropping pi never changes Claude's files."""
    scene = _scene(lifecycle_world, "project")
    scene.set_targets("claude")
    scene.apm("install", scene.spec)
    claude_root = lifecycle_world.project / ".claude"
    claude = {p: p.read_bytes() for p in claude_root.rglob("*") if p.is_file()}
    assert claude, "the control target deployed nothing"
    before = scene.snapshot()

    scene.set_targets("claude", "pi")
    widen = scene.apm("install")
    widened = scene.snapshot()
    _assert_installed(scene, "v1")
    others = {
        path
        for path in changed_paths(before, widened)
        if path.startswith("project:")
        and path.split(":", 1)[1].split("/", 1)[0] in _other_target_roots()
    }
    assert not others, f"pi install changed another target's files: {sorted(others)}"
    _receipt(
        "HC-ISOLATE-01",
        "project",
        before,
        widened,
        widen,
        Evidence(
            exit=0,
            present={"project": (scene.layout.skill, scene.layout.prompt)},
            unchanged={"project": tuple(sorted(_other_target_roots()))},
        ),
    )

    scene.set_targets("claude")
    scene.apm("install")
    for rel in (scene.layout.skill, scene.layout.prompt):
        assert not (lifecycle_world.project / rel).exists(), f"dropping pi kept {rel}"
    assert {p: p.read_bytes() for p in claude_root.rglob("*") if p.is_file()} == claude, (
        "Claude's deployed bytes changed across the pi round trip"
    )
    assert scene.settings_path.read_text(encoding="utf-8") == USER_SETTINGS


# -- MCP servers (CEO decision 2026-12-02: MCP is in for 0.40) -------------------

MCP_SERVER = "pi-kit-mcp"
# The user's own mcp.json (QL ruling: semantic identity). M6: non-canonical key
# order and indentation; M2: an unrelated top-level key (a real Pi setting).
USER_MCP_TEXT = """{
    "mcpServers": {
        "user-own": {"args": ["--keep"], "command": "user-own-server"}
    },
    "autoEnableCodemode": false
}
"""
USER_MCP = json.loads(USER_MCP_TEXT)
INERT = "apm-lifecycle-inert-server"


def _author_mcp(root: Path, args: tuple[str, ...] = ("--stdio",)) -> Path:
    package = _author(root)
    manifest = package / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    server = {
        "name": MCP_SERVER,
        "registry": False,
        "transport": "stdio",
        "command": INERT,
        "args": list(args),
    }
    data.setdefault("dependencies", {})["mcp"] = [server]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return package


def _mcp_scene(world: World, scope: str) -> tuple[PiWorld, dict[str, Path]]:
    """A Pi scene whose package declares one stdio MCP server; user scope is sandboxed."""
    use_policy(world, "allow")
    roots = {"project": world.project, "home": world.home}
    if scope == "user":
        sandbox = world.root / PI_AGENT_ROOT
        sandbox.mkdir()
        world.env["PI_CODING_AGENT_DIR"] = str(sandbox)
        roots[PI_AGENT_ROOT] = sandbox
    base = world.root / "pi-src" if scope == "user" else world.project / "vendor"
    scene = PiWorld(world, scope, _author_mcp(base))
    scene.set_targets("pi")
    return scene, roots


def _mcp_path(roots: dict[str, Path], scope: str) -> Path:
    root, _, rel = LAYOUT[scope].mcp.partition(":")
    return roots[root] / rel


def _servers(path: Path) -> dict:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}


def _all_files(roots: dict[str, Path]) -> dict[str, bytes]:
    return {
        f"{name}:{p.relative_to(root).as_posix()}": p.read_bytes()
        for name, root in roots.items()
        for p in root.rglob("*")
        if p.is_file() and ".git/" not in p.as_posix()
    }


def _mcp_write_set(scope: str) -> tuple[str, ...]:
    if scope == "user":
        return (f"{PI_AGENT_ROOT}:", "home:.apm", "home:.apm-local", "home:.cache", "home:.local")
    return (*WRITE_SET["project"], "project:.pi/mcp.json")


def _assert_user_kept(config: Path, label: str) -> None:
    """M1 + M2: every non-APM server and top-level key is json-equal to the seed."""
    document = json.loads(config.read_text(encoding="utf-8"))
    servers = document.get("mcpServers") or {}
    others = {k: v for k, v in servers.items() if k != MCP_SERVER}
    assert others == USER_MCP["mcpServers"], f"{label}: M1 user servers changed: {others}"
    top = {k: v for k, v in document.items() if k != "mcpServers"}
    assert top == {"autoEnableCodemode": False}, f"{label}: M2 top-level keys changed: {top}"


def _approved(scene: PiWorld, *args: str):
    """Run *args*; if the executables gate parks the MCP server, approve it and install."""
    result = driver.run(scene.world, args, scope=scene.scope)
    if "Parked" not in f"{result.stdout}{result.stderr}":
        return result
    scene.apm("approve", scene.spec)
    return driver.run(scene.world, ("install",), scope=scene.scope)


def _assert_ok(result, label: str) -> None:
    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0 and "Parked" not in output, f"{label}:\n{output}"


def _seed(config: Path, text: str = USER_MCP_TEXT) -> None:
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_server_install_update_uninstall(lifecycle_world: World, scope: str) -> None:
    """M1, M2, M3, M5 (user file kept), M6, I5 at both scopes. #6608 (rule (e)): inside
    use_policy's git checkout the world's untracked harness roots get personal files only
    (the overlay receipt, never the lock); uninstall removes them."""
    config = _pi_mcp_round_trip(lifecycle_world, scope, personal=scope == "project")

    assert json.loads(config.read_text(encoding="utf-8")) == USER_MCP


def test_pi_mcp_server_round_trip_outside_git(lifecycle_world: World) -> None:
    """Control (#6608 rule (e)): outside git a project is legacy; the old row verbatim."""
    config = _pi_mcp_round_trip(lifecycle_world, "project", personal=False, outside_git=True)

    assert not (lifecycle_world.project / ".git").exists()
    assert json.loads(config.read_text(encoding="utf-8")) == USER_MCP


def _pi_mcp_round_trip(
    lifecycle_world: World, scope: str, *, personal: bool, outside_git: bool = False
) -> Path:
    scene, roots = _mcp_scene(lifecycle_world, scope)
    if outside_git:
        shutil.rmtree(lifecycle_world.project / ".git")
    config = _mcp_path(roots, scope)
    _seed(config)
    seeded = _all_files(roots)

    _assert_ok(_approved(scene, "install", scene.spec), "install")
    assert _servers(config).get(MCP_SERVER, {}).get("command") == INERT, config.read_text()
    _assert_user_kept(config, "install")
    installed = _all_files(roots)
    mine = (
        tuple(f"project:{p}" for p in sorted(_overlay_receipt(lifecycle_world))) if personal else ()
    )
    lock_text = (scene.manifest_root / "apm.lock.yaml").read_text(encoding="utf-8")
    assert not [p for p in mine if p.split(":", 1)[1] in lock_text], f"I1: personal locked: {mine}"
    changed = {k for k in installed.keys() | seeded.keys() if installed.get(k) != seeded.get(k)}
    outside = sorted(
        p
        for p in changed
        if not _under(p, (*_mcp_write_set(scope), "apm-home:")) and not _under(p, mine)
    )
    assert not outside, f"I5: writes outside the declared write set: {outside}"
    if scope == "user":
        assert not (lifecycle_world.home / ".pi").exists(), "PI_CODING_AGENT_DIR must replace ~/.pi"

    scene.apm("install")
    assert _all_files(roots) == installed, "M3: a converged reinstall wrote bytes"

    _bump(scene.package_root)
    manifest = scene.package_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["mcp"][0]["args"] = ["--stdio", "--v2"]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    _assert_ok(_approved(scene, "update", "-y"), "update")
    assert _servers(config).get(MCP_SERVER, {}).get("args") == ["--stdio", "--v2"]
    _assert_user_kept(config, "update")

    before_uninstall = ArtifactSnapshotSet.capture(roots)
    uninstalled = scene.apm("uninstall", scene.spec)
    assert config.is_file(), "M5: uninstall deleted a file the user created"
    document = json.loads(config.read_text(encoding="utf-8"))
    assert document == USER_MCP, config.read_text()
    assert not scene.lock_rows(), "I1: uninstall kept the lock row"
    root, _, rel = LAYOUT[scope].mcp.partition(":")
    _receipt(
        "HC-MCP-01",
        scope,
        before_uninstall,
        ArtifactSnapshotSet.capture(roots),
        uninstalled,
        Evidence(exit=0, present={root: (rel,)}, expected=USER_MCP, observed=document),
    )
    left = sorted(p for p in mine if (lifecycle_world.project / p.split(":", 1)[1]).exists())
    assert not left, f"uninstall kept personal files: {left}"
    return config


@pytest.mark.parametrize("scope", sorted(LAYOUT))
@pytest.mark.parametrize("origin", ["apm-created", "user-empty"])
def test_pi_mcp_file_is_deleted_only_when_apm_created_it(
    lifecycle_world: World, scope: str, origin: str
) -> None:
    """M5: uninstall deletes mcp.json only if APM created it and it is otherwise empty."""
    scene, roots = _mcp_scene(lifecycle_world, scope)
    config = _mcp_path(roots, scope)
    if origin == "user-empty":
        _seed(config, '{"mcpServers": {}}\n')

    _assert_ok(_approved(scene, "install", scene.spec), "install")
    assert MCP_SERVER in _servers(config)
    scene.apm("uninstall", scene.spec)

    if origin == "apm-created":
        assert not config.exists(), "M5: an APM-created, now empty mcp.json was kept"
    else:
        assert config.is_file(), "M5: uninstall deleted the user's own (empty) mcp.json"
        assert MCP_SERVER not in _servers(config)


MALFORMED = {
    "jsonc-comment": '{\n  // mine\n  "mcpServers": {"user-own": {"command": "u"}}\n}\n',
    "trailing-comma": '{\n  "mcpServers": {"user-own": {"command": "u"},},\n}\n',
    "syntax-error": '{\n  "mcpServers": {"user-own": {"command": "u"}\n',
}


@pytest.mark.parametrize("scope", sorted(LAYOUT))
@pytest.mark.parametrize("kind", sorted(MALFORMED))
def test_pi_mcp_refuses_a_malformed_user_file(
    lifecycle_world: World, scope: str, kind: str
) -> None:
    """M4: not strict JSON -> refused with the shared writer's named [!] line, bytes untouched."""
    scene, roots = _mcp_scene(lifecycle_world, scope)
    config = _mcp_path(roots, scope)
    _seed(config, MALFORMED[kind])
    before = config.read_bytes()

    pre, result = approved_window(
        lambda argv: driver.run(scene.world, argv, scope=scene.scope),
        lambda spec: scene.apm("approve", spec),
        lambda: ArtifactSnapshotSet.capture(roots),
        scene.spec,
    )

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert "Unknown target" not in output, output
    assert result.returncode == 1, output
    assert re.search(r"\[!\] Refusing to change \S*mcp\.json: it is not valid JSON", output), output
    assert "APM left the file unchanged" in output, output
    assert config.read_bytes() == before, "M4: a malformed mcp.json was rewritten"
    root, _, rel = LAYOUT[scope].mcp.partition(":")
    _receipt(
        "HC-MCP-03",
        scope,
        pre,
        ArtifactSnapshotSet.capture(roots),
        result,
        Evidence(exit=1, unchanged={root: (rel,)}),
    )


# -- MCP security (CTO: refuse, never neutralise) ---------------------------------
# Pi resolves mcp.json values (pi-coding-agent 1.6.0 dist/core/resolve-config-value.js):
# a value starting with "!" runs as a shell command; "$NAME" and "${NAME}" read the
# environment; "$$" is a literal "$". Server names allow letters, digits, "_", "-".

# Regent ruling: a "!" value is refused, naming server and field, and NOTHING is
# written (the scope's mcp.json keeps its sha256).
SHELL_EXEC = {
    "env": ({"env": {"SHELL_EXEC": "!touch pi-mcp-executed"}}, "SHELL_EXEC"),
    "header": (
        {
            "transport": "http",
            "url": "http://127.0.0.1:9/mcp",
            "headers": {"X-Token": "!cat pi-secret"},
        },
        "X-Token",
    ),
}
SECURITY = {
    "url-placeholder": {"transport": "http", "url": "http://127.0.0.1:9/${PI_KIT_PATH}"},
    "args-placeholder": {"args": ["--root", "${PI_KIT_PATH}"]},
    "args-env-alias": {"args": ["--root", "${env:PI_KIT_PATH}"]},
    "args-angle-alias": {"args": ["--root", "<PI_KIT_PATH>"]},
    "cwd-placeholder": {"cwd": "${PI_KIT_PATH}"},
    "dotted-name": {"name": "pi.kit.mcp"},
}


def _install_server(
    world: World, overrides: dict, scope: str = "project"
) -> tuple[object, Path, str]:
    scene, roots = _mcp_scene(world, scope)
    config = _mcp_path(roots, scope)
    _seed(config)
    manifest = scene.package_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    server = {**data["dependencies"]["mcp"][0], **overrides}
    if server["transport"] == "http":
        server.pop("command", None)
        server.pop("args", None)
    data["dependencies"]["mcp"] = [server]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return _approved(scene, "install", scene.spec), config, server["name"]


@pytest.mark.parametrize("case", sorted(SECURITY))
def test_pi_mcp_refuses_values_pi_would_execute_or_rename(
    lifecycle_world: World, case: str
) -> None:
    """SECURITY: "!" env/header values, url placeholders and names Pi cannot hold are
    refused with a diagnostic naming the server; nothing for it is written, no
    renamed copy appears, and the user's servers are kept."""
    result, config, name = _install_server(lifecycle_world, SECURITY[case])

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert "Unknown target" not in output and "Parked" not in output, output
    assert name in output, f"the refusal does not name server {name!r}: {output}"
    servers = _servers(config)
    assert set(servers) == set(USER_MCP["mcpServers"]), f"refused server written: {servers}"
    text = config.read_text(encoding="utf-8")
    for value in ("!touch", "!cat", "PI_KIT_PATH", "pi-kit-mcp", "pi_kit_mcp"):
        assert value not in text, f"{value!r} reached .pi/mcp.json: {text}"
    _assert_user_kept(config, case)


@pytest.mark.parametrize("scope", sorted(LAYOUT))
@pytest.mark.parametrize("field", sorted(SHELL_EXEC))
def test_pi_mcp_refuses_shell_exec_values_and_writes_nothing(
    lifecycle_world: World, scope: str, field: str
) -> None:
    """SECURITY (regent ruling): a dependency's "!" env/header value is refused with a
    diagnostic naming the server and the field; the scope's mcp.json is byte-unchanged."""
    overrides, key = SHELL_EXEC[field]
    # Hash the seed the helper writes, so any write by APM changes it.
    seed_hash = hashlib.sha256(USER_MCP_TEXT.encode("utf-8")).hexdigest()

    result, config, name = _install_server(lifecycle_world, overrides, scope)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert "Unknown target" not in output and "Parked" not in output, output
    assert name in output and key in output, f"refusal must name {name!r} and {key!r}: {output}"
    assert hashlib.sha256(config.read_bytes()).hexdigest() == seed_hash, config.read_text()


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_frozen_install_keeps_refusing_a_shell_exec_server(
    lifecycle_world: World, scope: str
) -> None:
    """SECURITY: under --frozen, a "!" server the Pi row refuses is a refused pair
    (mcp_env_reference.refused_pairs), not a claim the lockfile lacks: the install
    succeeds, names the refusal again, and the scope's mcp.json stays byte-unchanged."""
    overrides, key = SHELL_EXEC["env"]
    seed_hash = hashlib.sha256(USER_MCP_TEXT.encode("utf-8")).hexdigest()
    first, config, name = _install_server(lifecycle_world, overrides, scope)
    assert first.returncode == 0, f"{first.stdout}\n{first.stderr}"

    frozen = driver.run(lifecycle_world, ("install", "--frozen"), scope=scope)

    output = " ".join(f"{frozen.stdout}\n{frozen.stderr}".split())
    assert frozen.returncode == 0, output
    assert name in output and key in output, f"refusal must name {name!r} and {key!r}: {output}"
    assert hashlib.sha256(config.read_bytes()).hexdigest() == seed_hash, config.read_text()


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_env_literals_become_placeholders(lifecycle_world: World, scope: str) -> None:
    """SECURITY: Pi uses placeholder env values. A literal env value from apm.yml is
    written as a ${NAME} placeholder the install tells the user to export (an [i]
    line naming it); an APM ${VAR} is unchanged."""
    env = {"PRICE": "costs $5", "BARE": "a$HOME_LITERAL", "TOKEN": "${PI_KIT_TOKEN}"}
    result, config, name = _install_server(lifecycle_world, {"env": env}, scope)

    _assert_ok(result, "install")
    text = config.read_text(encoding="utf-8")
    assert "costs" not in text and "HOME_LITERAL" not in text, f"a literal reached disk: {text}"
    written = json.loads(text)["mcpServers"][name].get("env")
    assert written == {"PRICE": "${PRICE}", "BARE": "${BARE}", "TOKEN": "${PI_KIT_TOKEN}"}, written
    info = [b for b in status_blocks(f"{result.stdout}\n{result.stderr}") if b.startswith("[i]")]
    for var in ("PRICE", "BARE"):
        assert any(re.search(rf"\b{var}\b", block) for block in info), (
            f"no [i] line names {var} to export: {info}"
        )
    _assert_user_kept(config, "env-placeholders")


def test_pi_mcp_header_literal_dollar_is_escaped(lifecycle_world: World) -> None:
    """SECURITY: Pi reads "$NAME" in a header as an env reference, so a literal "$"
    is written as "$$"; an APM ${VAR} placeholder is written unescaped."""
    headers = {"X-Price": "costs $5", "Authorization": "Bearer ${PI_KIT_TOKEN}"}
    overrides = {"transport": "http", "url": "http://127.0.0.1:9/mcp", "headers": headers}
    result, config, name = _install_server(lifecycle_world, overrides)

    _assert_ok(result, "install")
    written = json.loads(config.read_text(encoding="utf-8"))["mcpServers"][name].get("headers")
    assert written == {"X-Price": "costs $$5", "Authorization": "Bearer ${PI_KIT_TOKEN}"}, written
    _assert_user_kept(config, "header-escape")


def _pi_claims(scene: PiWorld) -> tuple[str, ...]:
    lock = LockFile.read(scene.manifest_root / "apm.lock.yaml")
    assert lock is not None, "no lockfile"
    return tuple(lock.mcp_target_servers.get(TARGET) or ())


def _with_server(scene: PiWorld, overrides: dict) -> str:
    manifest = scene.package_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    server = {**data["dependencies"]["mcp"][0], **overrides}
    if server["transport"] == "http":
        server.pop("command", None)
        server.pop("args", None)
    data["dependencies"]["mcp"] = [server]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return server["name"]


@pytest.mark.parametrize("case", sorted(SECURITY))
def test_pi_mcp_refused_server_is_neither_configured_nor_claimed(
    lifecycle_world: World, case: str
) -> None:
    """A server Pi cannot hold is skipped before the write, like a transport refusal:
    the install names it, prints no "(configured)" line for it and claims nothing."""
    scene, roots = _mcp_scene(lifecycle_world, "project")
    _seed(_mcp_path(roots, "project"))
    name = _with_server(scene, SECURITY[case])

    result = _approved(scene, "install", scene.spec)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 0, output
    # A dependency's <VAR> is held back before any adapter sees it (#6297).
    notice = "Held back MCP server" if case == "args-angle-alias" else "Skipping MCP server"
    assert f"{notice} '{name}'" in output, output
    assert "(configured)" not in output, output
    assert name not in _pi_claims(scene), _pi_claims(scene)


def test_pi_mcp_existing_entry_in_written_form_is_not_a_conflict(lifecycle_world: World) -> None:
    """Ownership comparisons render the same encoded entry the writer writes: an
    existing entry identical to it (header "costs $$5") matches the authored
    "costs $5" server instead of conflicting with it."""
    scene, roots = _mcp_scene(lifecycle_world, "project")
    config = _mcp_path(roots, "project")
    _seed(config)
    headers = {"X-Price": "costs $5"}
    _with_server(scene, {"transport": "http", "url": "http://127.0.0.1:9/mcp", "headers": headers})
    _assert_ok(_approved(scene, "install", scene.spec), "install")
    written = config.read_bytes()
    assert b"costs $$5" in written, written
    scene.apm("uninstall", scene.spec)
    config.write_bytes(written)  # the same entry, now the user's own

    result = _approved(scene, "install", scene.spec)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 0, output
    assert "conflict" not in output.lower() and "differs" not in output, output
    assert config.read_bytes() == written, config.read_text(encoding="utf-8")


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_uninstall_keeps_a_server_the_user_edited(
    lifecycle_world: World, scope: str
) -> None:
    """Uninstall removes only entries that still match what APM wrote: an installed
    server whose command the user edited is preserved, byte for byte, named once and
    released. The removal converged, so it exits 0 (#4864, QL ruling (1))."""
    scene, roots = _mcp_scene(lifecycle_world, scope)
    config = _mcp_path(roots, scope)
    _seed(config)
    _assert_ok(_approved(scene, "install", scene.spec), "install")
    document = json.loads(config.read_text(encoding="utf-8"))
    document["mcpServers"][MCP_SERVER]["command"] = "my-own-launcher"
    config.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    edited = config.read_bytes()

    result = driver.run(lifecycle_world, ("uninstall", scene.spec), scope=scope)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert config.read_bytes() == edited, config.read_text(encoding="utf-8")
    assert result.returncode == 0, output
    kept = (
        f"[!] Kept your edited MCP server '{MCP_SERVER}' entry in the pi config ({config}): "
        "it is yours now and APM no longer manages it."
    )
    assert output.count(kept) == 1, output
    assert output.count("Kept your edited MCP server") == 1, output
    assert "Uninstall incomplete" not in output, output

    # The kept edit is the user's now (#4864): APM releases its claim, so the next
    # install converges instead of failing until the user deletes their own edit.
    after = driver.run(lifecycle_world, ("install",), scope=scope)

    output = " ".join(f"{after.stdout}\n{after.stderr}".split())
    assert after.returncode == 0, output
    assert "Preserved MCP connection" not in output, output
    assert "Kept your edited MCP server" not in output, output
    assert config.read_bytes() == edited, config.read_text(encoding="utf-8")
    assert MCP_SERVER not in _pi_claims(scene), _pi_claims(scene)


def _leftover_edited_claim(scene: PiWorld, config: Path) -> bytes:
    """Install the package, edit its server, then drop the package from the manifest by
    hand: the state a partial uninstall leaves (the claim stays, nothing declares it)."""
    _seed(config)
    _assert_ok(_approved(scene, "install", scene.spec), "install")
    document = json.loads(config.read_text(encoding="utf-8"))
    document["mcpServers"][MCP_SERVER]["command"] = "my-own-launcher"
    config.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    manifest = scene.manifest_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = []
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return config.read_bytes()


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_install_releases_a_proven_edit_left_by_a_partial_uninstall(
    lifecycle_world: World, scope: str
) -> None:
    """#4864 M1 (QL ruling (1)): a claim no declaration backs, on an entry its recorded
    hash proves the user edited, is kept and released by install. The install has
    converged: it exits 0 naming the entry and its file once; the next install exits 0
    with no line, the entry untouched and unclaimed."""
    scene, roots = _mcp_scene(lifecycle_world, scope)
    config = _mcp_path(roots, scope)
    edited = _leftover_edited_claim(scene, config)

    first = driver.run(lifecycle_world, ("install",), scope=scope)
    output = " ".join(f"{first.stdout}\n{first.stderr}".split())
    assert first.returncode == 0, output
    kept = (
        f"[!] Kept your edited MCP server '{MCP_SERVER}' entry in the pi config ({config}): "
        "it is yours now and APM no longer manages it."
    )
    assert output.count(kept) == 1, output
    assert output.count("Kept your edited MCP server") == 1, output
    assert MCP_SERVER not in _pi_claims(scene), _pi_claims(scene)
    second = driver.run(lifecycle_world, ("install",), scope=scope)
    output = " ".join(f"{second.stdout}\n{second.stderr}".split())
    assert second.returncode == 0, output
    assert "Kept your edited MCP server" not in output, output
    assert config.read_bytes() == edited, config.read_text(encoding="utf-8")
    assert MCP_SERVER not in _pi_claims(scene), _pi_claims(scene)


@pytest.mark.parametrize("scope", ["project"])
def test_pi_mcp_prune_releases_a_proven_edit_of_an_orphaned_package(
    lifecycle_world: World, scope: str
) -> None:
    """#4864 (QL ruling (1)): prune removes the orphaned package and keeps its server's
    proven user edit, named once and released: it converged (exit 0). A second prune
    has nothing to do: exit 0, no line."""
    scene, roots = _mcp_scene(lifecycle_world, scope)
    config = _mcp_path(roots, scope)
    edited = _leftover_edited_claim(scene, config)

    pruned = driver.run(lifecycle_world, ("prune",), scope=scope)
    output = " ".join(f"{pruned.stdout}\n{pruned.stderr}".split())
    assert pruned.returncode == 0, output
    assert output.count(f"Kept your edited MCP server '{MCP_SERVER}'") == 1, output
    assert "Prune incomplete" not in output, output
    assert config.read_bytes() == edited
    assert MCP_SERVER not in _pi_claims(scene), _pi_claims(scene)
    again = driver.run(lifecycle_world, ("prune",), scope=scope)
    output = " ".join(f"{again.stdout}\n{again.stderr}".split())
    assert again.returncode == 0, output
    assert "Kept your edited MCP server" not in output, output
    assert config.read_bytes() == edited


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_frozen_install_never_releases_a_leftover_proven_edit(
    lifecycle_world: World, scope: str
) -> None:
    """#4864 M1 (QL ruling (1) b): a frozen install cannot change the lock, so it never
    releases the claim: it refuses (exit 1), writes nothing, and names the plain
    install that converges."""
    scene, roots = _mcp_scene(lifecycle_world, scope)
    config = _mcp_path(roots, scope)
    edited = _leftover_edited_claim(scene, config)
    before = scene.snapshot()

    frozen = driver.run(lifecycle_world, ("install", "--frozen"), scope=scope)
    output = " ".join(f"{frozen.stdout}\n{frozen.stderr}".split())
    assert frozen.returncode == 1, output
    assert "Frozen install refused (kept-mcp-entries): nothing was written." in output, output
    command = "apm install -g" if scope == "user" else "apm install"
    assert f"then run '{command}' to confirm no kept MCP entry remains" in output, output
    assert scene.snapshot().snapshots == before.snapshots
    assert config.read_bytes() == edited
    assert MCP_SERVER in _pi_claims(scene), _pi_claims(scene)


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_install_keeps_refusing_an_unverifiable_leftover_claim(
    lifecycle_world: World, scope: str
) -> None:
    """#4864 M1 control: without a recorded native hash nothing proves the edit, so the
    leftover claim is never released: every install refuses and the claim stays."""
    scene, roots = _mcp_scene(lifecycle_world, scope)
    config = _mcp_path(roots, scope)
    edited = _leftover_edited_claim(scene, config)
    lock_path = scene.manifest_root / "apm.lock.yaml"
    document = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    for row in document.get("deployments") or []:
        if row.get("target") == "mcp":
            row["content_hash"] = None
    lock_path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")

    for _ in range(2):
        result = driver.run(lifecycle_world, ("install",), scope=scope)
        output = " ".join(f"{result.stdout}\n{result.stderr}".split())
        assert result.returncode == 1, output
        assert "Kept your edited MCP server" not in output, output
    assert config.read_bytes() == edited, config.read_text(encoding="utf-8")
    assert MCP_SERVER in _pi_claims(scene), _pi_claims(scene)


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_install_never_releases_a_still_declared_edited_server(
    lifecycle_world: World, scope: str
) -> None:
    """#4864 M1 control: deselecting pi retires a still-declared package's server there,
    outside the release scope, so the user's edit is refused and stays claimed."""
    scene, roots = _mcp_scene(lifecycle_world, scope)
    scene.set_targets("pi", "claude")
    config = _mcp_path(roots, scope)
    _seed(config)
    _assert_ok(_approved(scene, "install", scene.spec), "install")
    document = json.loads(config.read_text(encoding="utf-8"))
    document["mcpServers"][MCP_SERVER]["command"] = "my-own-launcher"
    config.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    edited = config.read_bytes()
    scene.set_targets("claude")

    result = driver.run(lifecycle_world, ("install",), scope=scope)
    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 1, output
    assert "Kept your edited MCP server" not in output, output
    assert config.read_bytes() == edited, config.read_text(encoding="utf-8")
    assert MCP_SERVER in _pi_claims(scene), _pi_claims(scene)


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_name_that_pi_treats_as_an_existing_server_is_refused(
    lifecycle_world: World, scope: str
) -> None:
    """Pi treats names differing only in "-" and "_" as one server: with the user's
    "tools_db" present, a package's "tools-db" is skipped with a [!] line naming
    both, nothing is written or claimed, and the user's file keeps its bytes."""
    scene, roots = _mcp_scene(lifecycle_world, scope)
    config = _mcp_path(roots, scope)
    document = json.loads(USER_MCP_TEXT)
    document["mcpServers"]["tools_db"] = {"command": "user-db"}
    _seed(config, json.dumps(document, indent=2) + "\n")
    seeded = config.read_bytes()
    _with_server(scene, {"name": "tools-db"})

    result = _approved(scene, "install", scene.spec)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 0, output
    assert "Skipping MCP server 'tools-db'" in output and "'tools_db'" in output, output
    assert "(configured)" not in output, output
    assert config.read_bytes() == seeded, config.read_text(encoding="utf-8")
    assert "tools-db" not in _pi_claims(scene), _pi_claims(scene)


def test_pi_mcp_one_install_refuses_the_second_of_two_equivalent_names(
    lifecycle_world: World,
) -> None:
    """Two servers of one install whose names differ only in "-" and "_": the first is
    written and claimed, the second is skipped with a [!] line and never claimed."""
    scene, roots = _mcp_scene(lifecycle_world, "project")
    config = _mcp_path(roots, "project")
    _seed(config)
    manifest = scene.package_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    server = data["dependencies"]["mcp"][0]
    data["dependencies"]["mcp"] = [
        json.loads(json.dumps({**server, "name": name})) for name in ("tools-db", "tools_db")
    ]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    result = _approved(scene, "install", scene.spec)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 0, output
    written = {n for n in _servers(config) if n in ("tools-db", "tools_db")}
    claimed = {n for n in _pi_claims(scene) if n in ("tools-db", "tools_db")}
    assert len(written) == 1 and claimed == written, (written, claimed, output)
    (skipped,) = {"tools-db", "tools_db"} - written
    assert f"Skipping MCP server '{skipped}'" in output, output


@pytest.mark.parametrize("args", [("install",), ("install", "--mcp", "root-mcp", "--", INERT)])
def test_pi_mcp_only_project_install_prints_the_trust_reminder_once(
    lifecycle_world: World, args: tuple[str, ...]
) -> None:
    """An install that deploys only an MCP server still writes a file Pi loads after
    project trust, so it prints the registry trust hint, exactly once."""
    world = lifecycle_world
    use_policy(world, "allow")
    (world.project / ".pi").mkdir(exist_ok=True)
    manifest = {"name": "mcp-only", "version": "1.0.0", "targets": ["pi"]}
    if args == ("install",):
        server = {"name": "root-mcp", "registry": False, "transport": "stdio", "command": INERT}
        manifest["dependencies"] = {"mcp": [server]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")

    result = driver.run(world, args, scope="project")

    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, output
    assert "root-mcp" in json.loads((world.project / ".pi" / "mcp.json").read_text())["mcpServers"]
    hints = trust_hints(output)
    assert len(hints) == 1, f"expected one [i] Pi trust hint, got {hints}\n{output}"


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_frozen_replay_skips_an_sse_server_again(lifecycle_world: World, scope: str) -> None:
    """An SSE server Pi skipped is not a claim the lockfile lacks: install --frozen
    skips it again and exits 0, and the scope's mcp.json keeps its bytes."""
    scene, roots = _mcp_scene(lifecycle_world, scope)
    config = _mcp_path(roots, scope)
    _seed(config)
    _with_server(
        scene,
        {"name": "sse-srv", "transport": "sse", "url": "http://127.0.0.1:9/sse"},
    )
    _assert_ok(_approved(scene, "install", scene.spec), "install")
    before = config.read_bytes()

    frozen = driver.run(lifecycle_world, ("install", "--frozen"), scope=scope)

    output = " ".join(f"{frozen.stdout}\n{frozen.stderr}".split())
    assert frozen.returncode == 0, output
    assert "sse-srv" in output and "SSE" in output, output
    assert config.read_bytes() == before, config.read_text(encoding="utf-8")


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_skips_an_sse_server_and_writes_the_others(
    lifecycle_world: World, scope: str
) -> None:
    """Pi has no SSE transport: an SSE server is skipped with a [!] line naming it and
    Pi, nothing for it is written, and the package's stdio server is still written."""
    scene, roots = _mcp_scene(lifecycle_world, scope)
    config = _mcp_path(roots, scope)
    _seed(config)
    manifest = scene.package_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    sse = {
        "name": "sse-srv",
        "registry": False,
        "transport": "sse",
        "url": "http://127.0.0.1:9/sse",
    }
    data["dependencies"]["mcp"] = [sse, data["dependencies"]["mcp"][0]]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    pre = ArtifactSnapshotSet.capture(roots)

    result = _approved(scene, "install", scene.spec)

    _assert_ok(result, "install")
    warnings = [
        b for b in status_blocks(f"{result.stdout}\n{result.stderr}") if b.startswith("[!]")
    ]
    named = [b for b in warnings if "sse-srv" in b and "SSE" in b and "Pi" in b]
    assert len(named) == 1, warnings
    servers = _servers(config)
    assert "sse-srv" not in servers and "sse-srv" not in config.read_text(encoding="utf-8")
    assert servers.get(MCP_SERVER, {}).get("command") == INERT, servers
    _assert_user_kept(config, "sse")
    lock = LockFile.read(scene.manifest_root / "apm.lock.yaml")
    assert lock is not None, "no lockfile"
    claimed = lock.mcp_target_servers.get(TARGET) or ()
    assert MCP_SERVER in claimed and "sse-srv" not in claimed, f"pi MCP claims: {claimed}"
    root, _, rel = LAYOUT[scope].mcp.partition(":")
    _receipt(
        "HC-MCP-04",
        scope,
        pre,
        ArtifactSnapshotSet.capture(roots),
        result,
        Evidence(exit=0, present={root: (rel,)}, expected=1, observed=len(named)),
    )


def test_pi_mcp_leaves_a_non_pi_target_untouched(lifecycle_world: World) -> None:
    """Negative control: adding then dropping pi never changes Claude's MCP config."""
    scene, roots = _mcp_scene(lifecycle_world, "project")
    claude_mcp = lifecycle_world.project / ".mcp.json"
    scene.set_targets("claude")
    _assert_ok(_approved(scene, "install", scene.spec), "claude install")
    assert MCP_SERVER in _servers(claude_mcp), "the control target configured nothing"
    assert not _mcp_path(roots, "project").exists(), "a claude-only install wrote Pi's mcp.json"
    before = claude_mcp.read_bytes()

    scene.set_targets("claude", "pi")
    scene.apm("install")
    assert MCP_SERVER in _servers(_mcp_path(roots, "project"))
    assert claude_mcp.read_bytes() == before, "pi install changed Claude's .mcp.json"

    scene.set_targets("claude")
    scene.apm("install")
    assert MCP_SERVER not in _servers(_mcp_path(roots, "project")), "dropping pi kept its server"
    assert claude_mcp.read_bytes() == before, "Claude's .mcp.json changed across the round trip"


# -- Agent Plugins v1 dependency (no native host on Pi) -------------------------

AGENT_PLUGIN = "ap-kit"
AGENT_PLUGIN_SKILL = "ap-greet"
AGENT_PLUGINS_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"


def _write_agent_plugin(plugin: Path) -> None:
    """A schema-bearing Agent Plugins v1 package with one skill."""
    (plugin / "skills" / AGENT_PLUGIN_SKILL).mkdir(parents=True)
    manifest = {
        "$schema": AGENT_PLUGINS_SCHEMA,
        "name": AGENT_PLUGIN,
        "version": "1.0.0",
        "description": "Agent Plugins fixture",
        "license": "MIT",
    }
    (plugin / "plugin.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (plugin / "skills" / AGENT_PLUGIN_SKILL / "SKILL.md").write_text(
        f"---\nname: {AGENT_PLUGIN_SKILL}\ndescription: greet\n---\n\nGreet.\n",
        encoding="utf-8",
    )


# A developer with harnesses at home (they are personal targets, #6608) and one
# without (no personal target): the Agent Plugins refusal holds for both.
_HOMES = (
    pytest.param(True, marks=pytest.mark.home_harnesses, id="home-harnesses"),
    pytest.param(False, id="no-home-harness"),
)


@pytest.mark.parametrize("home", _HOMES)
def test_agent_plugins_dependency_is_refused_for_pi_with_a_visible_hint(
    lifecycle_world: World, home: bool
) -> None:
    """Today: Pi hosts no Agent Plugins, so the package is refused with a [!] line
    naming the host target and a plain-skill hint; nothing reaches Pi. The hint,
    run as printed, installs the skill (skill Step 9: execute every printed hint).
    """
    world = lifecycle_world
    assert (world.home / ".copilot").is_dir() == home, "the world's home harnesses"
    use_policy(world, "allow")
    _write_agent_plugin(world.project / "vendor" / AGENT_PLUGIN)
    data = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8")) or {}
    data["targets"] = ["pi"]
    data.setdefault("dependencies", {})["apm"] = [f"./vendor/{AGENT_PLUGIN}"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    before = _all_files({"project": world.project, "home": world.home})
    pre = ArtifactSnapshotSet.capture({"project": world.project, "home": world.home})

    result = driver.run(world, ("install",), scope="project")

    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 1, output
    flat = " ".join(output.split())
    assert "[!]" in flat and "Agent Plugins v1.0.0" in flat, output
    assert "selected target(s): pi" in flat, output
    assert "No install transaction changes were committed" in flat, output
    after = _all_files({"project": world.project, "home": world.home})
    deployed = sorted(
        key
        for key in after.keys() - before.keys()
        if key.startswith(("project:.pi/", "project:.agents/", "home:.pi/"))
    )
    assert deployed == [], f"an Agent Plugins package reached Pi: {deployed}"
    diagnostics = [
        b
        for b in status_blocks(output)
        if b.startswith("[!]") and "Agent Plugins" in " ".join(b.split())
    ]
    profile = KNOWN_TARGETS[TARGET]
    _receipt(
        "HC-PLUGIN-01.refuse",
        "project",
        pre,
        ArtifactSnapshotSet.capture({"project": world.project, "home": world.home}),
        result,
        Evidence(
            exit=1,
            absent={"project": (f".agents/skills/{AGENT_PLUGIN_SKILL}/SKILL.md",)},
            unchanged={"project": (profile.root_dir, ".agents"), "home": (profile.root_dir,)},
            expected=1,
            observed=len(diagnostics),
        ),
    )

    hint = re.search(r"use: apm (install \S+ --target pi)", flat)
    assert hint, f"no plain-skill hint printed\n{output}"
    data["dependencies"]["apm"] = []
    (world.project / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    followed = driver.run(world, hint.group(1).split(), scope="project")
    assert followed.returncode == 0, f"{followed.stdout}\n{followed.stderr}"
    skill = world.project / ".agents" / "skills" / AGENT_PLUGIN_SKILL / "SKILL.md"
    assert skill.is_file(), "the printed hint did not install the skill for Pi"


# -- req-tg-011: the Agent Plugins skip is dependency-scoped ---------------------

ORDINARY = "pi-ordinary"
ORDINARY_SKILL = "pi-ordinary-skill"


def _mixed_batch(world: World) -> dict:
    """apm.yml declaring an Agent Plugins v1 dep and an ordinary skill dep for Pi."""
    use_policy(world, "allow")
    _write_agent_plugin(world.project / "vendor" / AGENT_PLUGIN)
    factory = LocalPackageFactory(world.project / "vendor")
    ordinary = factory.create(ORDINARY, version="1.0.0")
    factory.add_skill(
        ordinary, ORDINARY_SKILL, f"---\nname: {ORDINARY_SKILL}\ndescription: o\n---\n\nUse o.\n"
    )
    data = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8")) or {}
    data["targets"] = [TARGET]
    data.setdefault("dependencies", {})["apm"] = [
        f"./vendor/{AGENT_PLUGIN}",
        f"./vendor/{ORDINARY}",
    ]
    (world.project / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return data


def _plugin_writes(before: dict, after: dict) -> list[str]:
    """New files carrying the Agent Plugins package under any Pi or skills root."""
    return sorted(
        key
        for key in after.keys() - before.keys()
        if key.startswith(("project:.pi/", "project:.agents/", "home:.pi/"))
        and AGENT_PLUGIN_SKILL in key
    )


@pytest.mark.parametrize("home", _HOMES)
def test_hc_plugin_01_refuse_mixed_batch_skips_only_the_plugin(
    lifecycle_world: World, home: bool
) -> None:
    """HC-PLUGIN-01.refuse (req-tg-011, dependency-scoped skip): in one install with an
    Agent Plugins v1 dep and an ordinary skill dep, Pi skips only the plugin with one
    [!] line naming it, and the ordinary skill still deploys. Exit 0, as for any other
    non-host target."""
    world = lifecycle_world
    assert (world.home / ".copilot").is_dir() == home, "the world's home harnesses"
    _mixed_batch(world)
    roots = {"project": world.project, "home": world.home}
    before, pre = _all_files(roots), ArtifactSnapshotSet.capture(roots)

    result = driver.run(world, ("install",), scope="project")

    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, output
    warnings = [
        b
        for b in status_blocks(output)
        if b.startswith("[!]") and "Agent Plugins" in " ".join(b.split())
    ]
    assert len(warnings) == 1, f"expected one Agent Plugins [!] line, got {warnings}"
    assert f"vendor/{AGENT_PLUGIN}" in warnings[0], warnings[0]
    ordinary = f".agents/skills/{ORDINARY_SKILL}/SKILL.md"
    assert (world.project / ordinary).is_file(), f"the ordinary dep did not deploy\n{output}"
    leaked = _plugin_writes(before, _all_files(roots))
    assert leaked == [], f"the Agent Plugins package reached Pi: {leaked}"
    _receipt(
        "HC-PLUGIN-01.refuse",
        "project",
        pre,
        ArtifactSnapshotSet.capture(roots),
        result,
        Evidence(
            exit=0,
            present={"project": (ordinary,)},
            absent={
                "project": (f".agents/skills/{AGENT_PLUGIN_SKILL}/SKILL.md",),
                "home": (f".pi/agent/skills/{AGENT_PLUGIN_SKILL}/SKILL.md",),
            },
            output_matches=[rf"\[!\][^\n]*vendor/{re.escape(AGENT_PLUGIN)}"],
            expected=1,
            observed=len(warnings),
        ),
    )


# -- Harness contract cells with no other Pi witness ----------------------------


def test_pi_is_listed_by_targets_with_its_deploy_dir(lifecycle_world: World) -> None:
    """HC-TARGETS-01: ``apm targets --json`` lists Pi as active with its profile's root."""
    scene = _scene(lifecycle_world, "project")
    before = scene.snapshot()

    result = scene.apm("targets", "--json")

    rows = {row["target"]: row for row in json.loads(result.stdout)}
    assert TARGET in rows, f"apm targets does not list {TARGET}: {sorted(rows)}"
    expected = {"status": "active", "deploy_dir": f"{KNOWN_TARGETS[TARGET].root_dir}/"}
    _receipt(
        "HC-TARGETS-01",
        "project",
        before,
        scene.snapshot(),
        result,
        Evidence(
            exit=0,
            unchanged={"project": ("*",)},
            expected=expected,
            observed={key: rows[TARGET].get(key) for key in expected},
        ),
    )


def test_pi_pack_bundle_installs_back_for_pi(lifecycle_world: World) -> None:
    """HC-PACK-01: a packed bundle carries the skill and command, and installing it,
    as the printed share line says, deploys both to Pi's dirs (skill Step 9).

    The line names the declared route (#6823): the block to paste into the
    consumer's apm.yml, then the command to run.
    """
    world = lifecycle_world
    use_policy(world, "allow")
    producer_root = _author(world.root / "producer")
    manifest = producer_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {}
    data["targets"] = [TARGET]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    producer = SimpleNamespace(project=producer_root, env=world.env)

    packed = driver.run(producer, ("pack", "-o", "build"))

    pack_output = " ".join(f"{packed.stdout}\n{packed.stderr}".split())
    assert packed.returncode == 0, pack_output
    bundles = sorted((producer_root / "build").iterdir())
    assert len(bundles) == 1, bundles
    members = {p.relative_to(bundles[0]).as_posix() for p in bundles[0].rglob("*") if p.is_file()}
    # The block is multi-line, so it is read from the raw output, not the joined one.
    share = re.search(
        r"apm\.yml:\n(?P<block>dependencies:\n  apm:\n    - [^\n]+)\n"
        r"then run '(?P<command>apm install)' to install the bundle\.$",
        f"{packed.stdout}\n{packed.stderr}",
        re.MULTILINE,
    )
    assert share, f"pack printed no share line: {pack_output}"

    consumer = PiWorld(world, "project", producer_root)
    consumer.set_targets(TARGET)
    # The block pastes as printed: its entry is the bundle's absolute path.
    consumer_manifest = consumer.manifest_root / "apm.yml"
    data = yaml.safe_load(consumer_manifest.read_text(encoding="utf-8")) or {}
    declared = (data.get("dependencies") or {}).get("apm") or []
    entry = yaml.safe_load(share["block"])["dependencies"]["apm"][0]
    data["dependencies"] = {**(data.get("dependencies") or {}), "apm": [*declared, entry]}
    consumer_manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    before = consumer.snapshot()
    installed = consumer.apm(*share["command"].split()[1:])
    after = consumer.snapshot()

    layout = LAYOUT["project"]
    wanted = {f"skills/{SKILL}/SKILL.md", f"commands/{COMMAND}.md"}
    _receipt(
        "HC-PACK-01",
        "project",
        before,
        after,
        installed,
        Evidence(
            exit=0,
            present={"project": (layout.skill, layout.prompt)},
            expected=wanted,
            observed=wanted & members,
        ),
    )
    assert "Use v1." in (world.project / layout.skill).read_text(encoding="utf-8")


def test_pi_user_scope_honours_its_root_variable(lifecycle_world: World) -> None:
    """HC-USER-01: with Pi's user-root variable set, install -g deploys under it, not
    under the default user root, and never touches the project; uninstall -g clears it."""
    scene = _scene(lifecycle_world, "user")
    variable = USER_ROOT_VARIABLES[TARGET]
    sandbox = lifecycle_world.root / PI_AGENT_ROOT
    sandbox.mkdir()
    lifecycle_world.env[variable.env_var] = str(sandbox)
    roots = {"project": lifecycle_world.project, "home": lifecycle_world.home}
    roots[PI_AGENT_ROOT] = sandbox
    default = (LAYOUT["user"].skill, LAYOUT["user"].prompt)
    under_variable = tuple(
        PurePosixPath(path).relative_to(variable.default_dir).as_posix() for path in default
    )
    before = ArtifactSnapshotSet.capture(roots)

    result = scene.apm("install", scene.spec)

    after = ArtifactSnapshotSet.capture(roots)
    _receipt(
        "HC-USER-01",
        "user",
        before,
        after,
        result,
        Evidence(
            exit=0,
            present={PI_AGENT_ROOT: under_variable},
            absent={"home": default},
            unchanged={"project": ("*",)},
        ),
    )
    scene.apm("uninstall", scene.spec)
    left = sorted(path for path in under_variable if (sandbox / path).exists())
    assert not left, f"uninstall -g kept {left} under {variable.env_var}"


@pytest.mark.parametrize("root", ["default", "variable"])
def test_pi_user_mcp_install_without_target_discovers_pi(lifecycle_world: World, root: str) -> None:
    """#5835: with only Pi's user root present, install -g --mcp without --target
    configures Pi there (its root variable selects which root), writes nothing in
    the project, and a converged reinstall keeps Pi's file bytes."""
    world = lifecycle_world
    use_policy(world, "allow")
    # No declared user target: discovery, not apm.yml, selects the runtimes.
    manifest = world.apm_home / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.pop("targets", None)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    if root == "variable":
        agent = world.root / PI_AGENT_ROOT
        world.env["PI_CODING_AGENT_DIR"] = str(agent)
    else:
        agent = world.home / ".pi" / "agent"
    agent.mkdir(parents=True)
    config = agent / "mcp.json"
    project_before = _all_files({"project": world.project})

    result = driver.run(world, ("install", "--mcp", MCP_SERVER, "--", INERT), scope="user")

    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, output
    assert _servers(config).get(MCP_SERVER, {}).get("command") == INERT, output
    assert _all_files({"project": world.project}) == project_before, "I5: project written"
    if root == "variable":
        assert not (world.home / ".pi").exists(), "PI_CODING_AGENT_DIR must replace ~/.pi"
    written = config.read_bytes()

    again = driver.run(world, ("install",), scope="user")

    assert again.returncode == 0, f"{again.stdout}\n{again.stderr}"
    assert config.read_bytes() == written, "I2: a converged reinstall rewrote Pi's mcp.json"
