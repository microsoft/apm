"""APMLifecycle: a local bundle creates a selected target's missing user root, as the registry route does (#7295).

PROMISE: P-OWN-harness-user-root-resolution -- ``apm install -g <local bundle>``
creates the missing user-scope root of an explicitly selected target (``targets:``
in ``~/.apm/apm.yml`` or ``--target``; the default folder or a missing
``CODEX_HOME``) through the same owner as the registry route
(``install/phases/targets.target_roots_to_create``), and writes the bundle's
hooks there; ``--dry-run`` lists those writes and writes nothing; a rerun changes
no bytes (source: record
https://github.com/microsoft/apm/issues/7295#issuecomment-7888274764).
CELL: OP=install SRC=local-bundle PRIM=hooks SCOPE=user TGT=each user-scope hook
target whose writer needs an existing root (codex, cursor, gemini, kiro, derived
from KNOWN_TARGETS) x SELECT={apm.yml targets, --target}; codex x CODEX_HOME missing.
Controls: the registry route, an existing root, the targets whose writer creates
its root (claude, copilot), Antigravity (no user-scope hooks) and a target the
user did not select (its root is not created). A target that loads a packed
bundle as a native plugin (D6=B, #7186; ``plugin_harnesses``) keeps each promise
in its native form: the plugin copy carries the hooks and MCP servers, the
settings file declares it, and nothing is written loose.
OWNER: install/phases/targets.py ``target_roots_to_create``.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.integration.hook_root_rule import hook_writer_reaches
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.integration.user_root_paths import USER_ROOT_VARIABLES
from apm_cli.native_plugins.scopes import plugin_harnesses
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, evidence, write
from tests.integration.test_copilot_home_bundle_hooks_lifecycle import _apm, _changed, _state
from tests.integration.test_local_bundle_hooks_lifecycle import _allow, _hooked_package
from tests.integration.test_relocated_hook_roots_lifecycle import _listed

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-harness-user-root-resolution", "P-INV-I2", "P-INV-I7"),
]


def _user_profiles() -> dict[str, object]:
    profiles = {name: profile.for_scope(user_scope=True) for name, profile in KNOWN_TARGETS.items()}
    return {name: profile for name, profile in profiles.items() if profile is not None}


def _needs_existing_root(name: str, profile: object) -> bool:
    missing = Path("/nonexistent-apm-hook-root") / name
    return not hook_writer_reaches(name, missing, auto_create=bool(profile.auto_create))


_HOOKED = {n: p for n, p in _user_profiles().items() if p.supports("hooks")}
_ROOT_NEEDED = sorted(n for n, p in _HOOKED.items() if _needs_existing_root(n, p))
_ROOT_CREATING = sorted(n for n, p in _HOOKED.items() if not _needs_existing_root(n, p))
_NO_USER_HOOKS = sorted(
    n for n, p in KNOWN_TARGETS.items() if "hooks" in p.primitives and n not in _HOOKED
)


# A packed bundle loads natively where a harness loads plugins (D6=B, #7186).
_NATIVE_AT_PROJECT_SCOPE = plugin_harnesses(agent_plugin=False, user_scope=False)
_NATIVE_AT_USER_SCOPE = plugin_harnesses(agent_plugin=False, user_scope=True)


def _native_plugin(lockfile: Path, deploy_root: Path) -> Path:
    """The plugin copy the lock records as natively deployed (``native_plugin.root``)."""
    rows = [row for row in load_yaml(lockfile)["dependencies"] if row.get("native_plugin")]
    assert len(rows) == 1, rows
    return deploy_root / rows[0]["native_plugin"]["root"]


def _enabled(settings: Path) -> list[str]:
    """The plugin keys a harness settings file enables."""
    data = json.loads(settings.read_text(encoding="utf-8")) if settings.is_file() else {}
    return sorted(key for key, on in (data.get("enabledPlugins") or {}).items() if on)


def _servers(config: Path) -> set[str]:
    return set(json.loads(config.read_text(encoding="utf-8")).get("mcpServers") or {})


_SERVER = {
    "name": "root-mcp",
    "registry": False,
    "transport": "stdio",
    "command": "node",
    "args": ["--version"],
}


def _producer(
    world: MarketplacePackWorld, target: str, *, hooks: bool = True, mcp: bool = False
) -> Path:
    producer = _hooked_package(world.isolated.work_root / "hookpkg", "hookpkg", "Bash", "hs")
    # Packed for the one target under test: Cursor refuses hooks it would also import
    # from Claude, so a package declaring both is refused (hook_cursor_preflight.py).
    manifest = (producer / "apm.yml").read_text(encoding="utf-8")
    write(producer / "apm.yml", manifest.replace("[claude, copilot]", f"[{target}]"))
    if mcp:
        data = load_yaml(producer / "apm.yml")
        data.setdefault("dependencies", {})["mcp"] = [dict(_SERVER)]
        dump_yaml(data, producer / "apm.yml")
    if not hooks:
        shutil.rmtree(producer / ".apm" / "hooks")
    return producer


def _world(
    tmp_path: Path, apm_binary_path: Path, target: str, *, manifest_targets: bool = True
) -> tuple[MarketplacePackWorld, Path]:
    """A user scope selecting *target* (in ~/.apm/apm.yml, or later by --target)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world, target)
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / "hookpkg-1.0.0"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    home = world.isolated.home
    selected = f"targets: [{target}]\n" if manifest_targets else ""
    write(home / ".apm" / "apm.yml", f"name: user\nversion: 0.1.0\n{selected}")
    _allow(home / ".apm", key)
    policy = write(
        world.isolated.root / "org-policy.yml",
        'name: org\nversion: "1.0"\nenforcement: block\ncompilation:\n  target:\n'
        f"    allow: [{target}]\n",
    )
    world.env["APM_POLICY_SOURCE"] = str(policy)
    return world, bundle


def _root(world: MarketplacePackWorld, target: str) -> Path:
    return world.isolated.home / _user_profiles()[target].root_dir


def _hook_files(root: Path) -> set[Path]:
    if not root.is_dir():
        return set()
    return {p for p in root.rglob("*") if p.is_file() and "hook" in p.as_posix()}


def _install(world: MarketplacePackWorld, bundle: Path, select: list[str], *extra: str):
    return _apm(world, "install", "-g", str(bundle), *select, *extra, expect=0)


def _apm_state(world: MarketplacePackWorld) -> tuple[str, ...]:
    """APM's own bookkeeping, which no dry-run list names."""
    home = world.isolated.home.relative_to(world.isolated.root).as_posix()
    return (f"{home}/.apm/", f"{home}/.apm-local/", f"{home}/.cache/")


def _written(world: MarketplacePackWorld, before: dict[str, str]) -> set[Path]:
    """Every file the command changed, outside APM's own bookkeeping."""
    root, keep = world.isolated.root, _apm_state(world)
    return {
        root / c
        for c in _changed(before, _state(world))
        if not f"{c}/".startswith(keep) and (root / c).is_file()
    }


def _plan(world: MarketplacePackWorld, planned) -> set[Path]:
    home = world.isolated.home
    return {p if p.is_absolute() else home / p for p in _listed(planned.stdout)}


def _tree(root: Path) -> dict[str, bytes]:
    if not root.is_dir():
        return {}
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("select", ["manifest", "flag"])
@pytest.mark.parametrize("target", _ROOT_NEEDED)
def test_a_bundle_creates_a_selected_targets_missing_root_and_writes_its_hooks(
    tmp_path: Path, apm_binary_path: Path, target: str, select: str
) -> None:
    world, bundle = _world(tmp_path, apm_binary_path, target, manifest_targets=select == "manifest")
    flag = ["--target", target] if select == "flag" else []
    root = _root(world, target)
    assert not root.exists()
    before = _state(world)

    planned = _install(world, bundle, flag, "--dry-run")

    assert _state(world) == before, evidence(planned)
    installed = _install(world, bundle, flag)

    hooks = _hook_files(root)
    assert root.is_dir() and hooks, evidence(installed)
    # The dry run lists exactly the install's write set, the hook writes included.
    assert _plan(world, planned) == _written(world, before), evidence(planned)
    # A packed path named as skipped is never one the install deploys (#7308).
    written = {w.as_posix() for w in _written(world, before)}
    for skipped in re.findall(r"Skipped packed bundle path '([^']+)'", installed.stdout):
        assert not [w for w in written if w.endswith(f"/{skipped}")], evidence(installed)
    again = _state(world)
    _install(world, bundle, flag)
    assert not {
        c for c in _changed(again, _state(world)) if not f"{c}/".startswith(_apm_state(world))
    }


def test_a_bundle_creates_a_missing_codex_home(tmp_path: Path, apm_binary_path: Path) -> None:
    world, bundle = _world(tmp_path, apm_binary_path, "codex")
    profile = world.isolated.root / "elsewhere" / "codex-home"  # parent absent too
    world.env[USER_ROOT_VARIABLES["codex"].env_var] = str(profile)
    before = _state(world)

    planned = _install(world, bundle, [], "--dry-run")

    assert _state(world) == before, evidence(planned)
    installed = _install(world, bundle, [])

    assert (profile / "hooks.json").is_file(), evidence(installed)
    assert _plan(world, planned) == _written(world, before), evidence(planned)
    assert not (world.isolated.home / ".codex").exists()
    again = _state(world)
    _install(world, bundle, [])
    assert not {
        c for c in _changed(again, _state(world)) if not f"{c}/".startswith(_apm_state(world))
    }


@pytest.mark.parametrize("target", _ROOT_NEEDED)
def test_the_registry_route_creates_the_same_root(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Parity: a local package (the registry route) and its bundle fill the same root.

    Both write the root's hook configs (compared by name: each names its owner,
    the package or the bundle) and byte-equal hook scripts. The script's folder
    under hooks/ differs by route (the bundle keeps its packed hooks/ folder),
    which is the routes' existing layout (#7316), not the root this cell is about.
    """
    world, _bundle = _world(tmp_path / "registry", apm_binary_path, target)
    producer = world.isolated.work_root / "hookpkg"
    parked = _apm(world, "install", "-g", str(producer), expect=0)
    # The executables gate parks the package's hooks; run the approval it prints.
    (hint,) = re.findall(r"Run '(apm approve -g [^']+)'", parked.stdout + parked.stderr)
    _apm(world, *shlex.split(hint)[1:], expect=0)
    # A deliberate step, not a printed hint: the approval records consent, and this
    # install deploys the now-approved hooks.
    installed = _apm(world, "install", "-g", str(producer), expect=0)
    bundled_world, bundle = _world(tmp_path / "bundle", apm_binary_path, target)
    bundled = _install(bundled_world, bundle, [])

    assert installed.returncode == bundled.returncode == 0
    assert _root(world, target).is_dir() and _root(bundled_world, target).is_dir()
    registry, local = _tree(_root(world, target)), _tree(_root(bundled_world, target))
    assert registry and local, f"{evidence(installed)}\n{evidence(bundled)}"

    def configs(tree: dict[str, bytes]) -> set[str]:
        """Hook config names, wherever the target keeps them; not APM's own index."""
        return {
            Path(rel).name
            for rel in tree
            if rel.endswith(".json") and Path(rel).name != "apm-hooks.json"
        }

    def scripts(tree: dict[str, bytes]) -> dict[str, bytes]:
        return {Path(rel).name: body for rel, body in tree.items() if not rel.endswith(".json")}

    def resolved(tree: dict[str, bytes]) -> list[str]:
        """Each script a hook config's command names, matched to a file this route wrote."""
        named = {
            ref
            for rel, body in tree.items()
            if rel.endswith(".json")
            for ref in re.findall(r"[^\s\"']*x\.sh", body.decode("utf-8"))
        }
        assert named, sorted(tree)
        tails = [ref[ref.index("hooks/") :] if "hooks/" in ref else ref for ref in named]
        return [tail for tail in tails if not any(rel.endswith(tail) for rel in tree)]

    # Each route's hook command runs a script that same route deployed.
    assert resolved(registry) == [] and resolved(local) == [], (sorted(registry), sorted(local))
    assert configs(registry) == configs(local), f"{sorted(registry)}\n{sorted(local)}"
    assert scripts(registry) and scripts(registry) == scripts(local), (
        sorted(registry),
        sorted(local),
    )


@pytest.mark.parametrize("target", _ROOT_NEEDED[:1])
def test_an_existing_root_is_kept(tmp_path: Path, apm_binary_path: Path, target: str) -> None:
    world, bundle = _world(tmp_path, apm_binary_path, target)
    root = _root(world, target)
    root.mkdir(parents=True)
    (root / "mine.txt").write_text("mine\n", encoding="utf-8")

    installed = _install(world, bundle, [])

    assert (root / "mine.txt").read_text(encoding="utf-8") == "mine\n"
    assert _hook_files(root), evidence(installed)


@pytest.mark.parametrize("target", [*_ROOT_CREATING, *_NO_USER_HOOKS])
def test_targets_that_need_no_existing_root_behave_as_before(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Controls, as on main: a root-creating writer deploys its hooks, others write none."""
    world, bundle = _world(tmp_path, apm_binary_path, target)
    before = _state(world)

    planned = _install(world, bundle, [], "--dry-run")
    assert _state(world) == before, evidence(planned)
    installed = _install(world, bundle, [])

    assert planned.returncode == installed.returncode == 0, evidence(installed)
    if target in _NATIVE_AT_USER_SCOPE:
        _assert_native_user_install(world, bundle, target, planned, installed, before)
        return
    assert _plan(world, planned) == _written(world, before), evidence(planned)
    hooks = _hook_files(_root(world, target)) if target in _user_profiles() else set()
    assert bool(hooks) is (target in _ROOT_CREATING), evidence(installed)


def _assert_native_user_install(world, bundle, target, planned, installed, before) -> None:
    """D6=B (#7186): the root-creating writer is the native route. The plugin copy carries
    the bundle's hooks, the target's settings declare it, and the install writes exactly
    the plugin copy, its marketplace index and that settings file; nothing loose."""
    home = world.isolated.home
    # The dry run names the bundle it installs and wrote nothing (asserted above); the
    # listing of every file the native route writes is #7287's.
    named = [line for line in planned.stdout.splitlines() if bundle.name in line]
    assert any(line.rstrip().endswith("-> install") for line in named), evidence(planned)
    plugin = _native_plugin(home / ".apm" / "apm.lock.yaml", home)
    settings = home / _user_profiles()[target].native_plugin_settings
    assert [key.split("@")[0] for key in _enabled(settings)] == [plugin.name], evidence(installed)
    assert (plugin / "hooks.json").is_file(), evidence(installed)
    assert any(p.name == "x.sh" for p in plugin.rglob("*")), evidence(installed)
    assert _hook_files(_root(world, target)) == set(), evidence(installed)  # never loose
    written = _written(world, before)
    index = plugin.parent / ".claude-plugin" / "marketplace.json"
    assert {w for w in written if plugin not in w.parents} == {index, settings}, sorted(written)
    again = _state(world)
    _install(world, bundle, [])
    assert not {
        c for c in _changed(again, _state(world)) if not f"{c}/".startswith(_apm_state(world))
    }


@pytest.mark.parametrize("target", _ROOT_NEEDED[:1])
def test_an_auto_detected_target_plans_what_it_installs(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """No targets: and no --target: an existing root is detected, and the plan (which
    treats a selected target as explicit) lists exactly what the install writes."""
    world, bundle = _world(tmp_path, apm_binary_path, target, manifest_targets=False)
    root = _root(world, target)
    root.mkdir(parents=True)
    before = _state(world)

    planned = _install(world, bundle, [], "--dry-run")
    assert _state(world) == before, evidence(planned)
    installed = _install(world, bundle, [])

    assert installed.returncode == planned.returncode == 0
    assert root.is_dir() and _hook_files(root), evidence(installed)
    assert _plan(world, planned) == _written(world, before), evidence(planned)


@pytest.mark.parametrize("target", _ROOT_NEEDED[:1])
def test_a_target_the_user_did_not_select_gets_no_root(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    other = next(n for n in _ROOT_NEEDED if n != target)
    world, bundle = _world(tmp_path, apm_binary_path, target)

    _install(world, bundle, [])

    assert not _root(world, other).exists()


def _project_mcp_root_targets() -> list[str]:
    """Targets whose project MCP config sits in their own root folder, or at the project
    root for a target whose root the install must create (OpenCode writes only once
    .opencode/ exists, #7319)."""
    from apm_cli.factory import ClientFactory

    names = []
    project = Path("/nonexistent-apm-project")
    for name, profile in KNOWN_TARGETS.items():
        try:
            client = ClientFactory.create_client(name, project_root=project, user_scope=False)
            folder = Path(client.peek_config_path()).parent
        except (ValueError, OSError, TypeError):
            continue
        in_root = folder == project / profile.root_dir and profile.root_dir != ".agents"
        if in_root or (folder == project and not profile.auto_create):
            names.append(name)
    return sorted(names)


@pytest.mark.parametrize("root_state", ["missing", "present"])
@pytest.mark.parametrize("target", _project_mcp_root_targets())
def test_a_project_bundle_writes_its_mcp_config_into_a_missing_root_as_the_registry_route(
    tmp_path: Path, apm_binary_path: Path, target: str, root_state: str
) -> None:
    """Missing or pre-created root, both routes write the MCP config the install reports."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world, target, mcp=True)
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / "hookpkg-1.0.0"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    configs = {}
    for route in ("bundle", "registry"):
        project = world.isolated.work_root / f"proj-{route}"
        write(project / "apm.yml", f"name: proj\nversion: 0.1.0\ntargets: [{target}]\n")
        manifest = load_yaml(project / "apm.yml")
        manifest["executables"] = {"allow": {key: {"hooks": True, "mcp": True}}}
        dump_yaml(manifest, project / "apm.yml")
        source = str(bundle if route == "bundle" else producer)
        root = project / KNOWN_TARGETS[target].root_dir
        if root_state == "present":
            root.mkdir(parents=True)  # the control: as on main, the folder already exists
        assert root.exists() is (root_state == "present")
        first = world.apm(project, "install", source, "--target", target, expect=None)
        # Every printed "Run '...'" hint is executed; the bundle route prints none.
        hints = re.findall(r"Run '(apm [^']+)'", first.stdout + first.stderr)
        if route == "bundle":
            assert hints == [], evidence(first)
        for hint in hints:
            world.apm(project, *shlex.split(hint)[1:], expect=0)
        if hints:
            # A deliberate step, not a printed hint: once approved, the install deploys.
            first = world.apm(project, "install", source, "--target", target, expect=0)
        assert first.returncode == 0, evidence(first)
        from apm_cli.factory import ClientFactory

        client = ClientFactory.create_client(target, project_root=project, user_scope=False)
        config = Path(client.peek_config_path())
        if route == "bundle" and target in _NATIVE_AT_PROJECT_SCOPE:
            configs[route] = _native_bundle_mcp(world, project, source, target, config, first)
            continue
        assert config.is_file(), evidence(first)  # the reported write is real
        # Guard: every "wrote:" line names a file the install left behind.
        reported = re.findall(r"wrote: (\S+)", first.stdout + first.stderr)
        assert reported, evidence(first)
        assert [p for p in reported if not (project / Path(p).expanduser()).is_file()] == []
        assert _SERVER["name"] in config.read_text(encoding="utf-8"), evidence(first)
        # Rerunning the same install, as the failure's printed remedy says, converges.
        written = config.read_bytes()
        again = world.apm(project, "install", source, "--target", target, expect=None)
        assert again.returncode == 0, evidence(again)
        assert config.read_bytes() == written
        configs[route] = config.relative_to(project).as_posix()
        loose = config
    if target in _NATIVE_AT_PROJECT_SCOPE:
        # Both routes give the harness the same servers: the registry route loose, the
        # bundle in its native plugin copy (D6=B, #7186).
        assert _servers(Path(configs["bundle"])) == _servers(loose) == {_SERVER["name"]}
        return
    assert configs["bundle"] == configs["registry"]


def _native_bundle_mcp(world, project: Path, source: str, target: str, config: Path, first):
    """D6=B (#7186): the bundle's MCP server is carried in its native plugin copy, the
    target's settings declare the plugin, and no loose MCP config is written (a loose
    .mcp.json beside the native plugin is the negative control). A rerun converges."""
    plugin = _native_plugin(project / "apm.lock.yaml", project)
    carried = plugin / ".mcp.json"
    assert _SERVER["name"] in _servers(carried), evidence(first)
    settings = project / KNOWN_TARGETS[target].native_plugin_settings
    assert [key.split("@")[0] for key in _enabled(settings)] == [plugin.name], evidence(first)
    assert not config.exists(), evidence(first)  # never also loose
    said = " ".join((first.stdout + first.stderr).split())
    assert "native plugin(s) deployed" in said and settings.name in said, said
    # Guard: every "wrote:" line names a file the install left behind.
    reported = re.findall(r"wrote: (\S+)", first.stdout + first.stderr)
    assert [p for p in reported if not (project / Path(p).expanduser()).is_file()] == []
    written = carried.read_bytes()
    again = world.apm(project, "install", source, "--target", target, expect=None)
    assert again.returncode == 0, evidence(again)
    assert carried.read_bytes() == written and not config.exists(), evidence(again)
    return str(carried)
