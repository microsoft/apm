"""APMLifecycle: a bundle install's dry run names every file the install writes (#7272).

PROMISE: P-LAW-outcome.status_matches_state -- ``apm install --dry-run`` of a
local bundle lists exactly the paths the install then writes, the MCP and LSP
configuration its servers are written to included, and the count it prints is
the number of paths it lists (source: tests/fixtures/lifecycle_bug_ledger
property_catalog; src/apm_cli/install/local_bundle_handler.py _list_dry_run).
CELL: OP=install --dry-run,install SRC=local-bundle PRIM=skills,hooks,mcp SCOPE=user
TGT=every target that writes MCP configuration at user scope (from KNOWN_TARGETS).
OWNER: install/bundle_admission.py ``service_config_files`` (the planned server configs).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, evidence, write
from tests.integration.test_copilot_home_bundle_hooks_lifecycle import (
    _apm,
    _changed,
    _rel,
    _state,
    _under,
)
from tests.integration.test_local_bundle_hooks_lifecycle import _hooked_package

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_SERVER = {
    "name": "plan-mcp",
    "registry": False,
    "transport": "stdio",
    "command": "node",
    "args": ["--version"],
}


_LSP = {
    "plan-lsp": {
        "command": "pyright-langserver",
        "args": ["--stdio"],
        "extensionToLanguage": {".py": "python"},
    }
}


def _world(
    tmp_path: Path,
    apm_binary_path: Path,
    target: str,
    *,
    mcp: bool = True,
    args: tuple = (),
    lsp: bool = False,
):
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _hooked_package(world.isolated.work_root / "hookpkg", "hookpkg", "Bash", "hs")
    manifest = load_yaml(producer / "apm.yml")
    manifest["targets"] = ["claude", "copilot", "codex", "hermes", "opencode", "pi"]
    if mcp:
        manifest["dependencies"]["mcp"] = [{**_SERVER, **({"args": list(args)} if args else {})}]
    dump_yaml(manifest, producer / "apm.yml")
    if lsp:
        write(producer / ".lsp.json", json.dumps(_LSP) + "\n")
    home = world.isolated.home
    from apm_cli.integration.targets import KNOWN_TARGETS

    profile = KNOWN_TARGETS[target]
    (home / (profile.user_root_dir or profile.root_dir)).mkdir(parents=True, exist_ok=True)
    write(home / ".apm" / "apm.yml", f"name: user\nversion: 0.1.0\ntargets: [{target}]\n")
    bundle = _pack(world, tmp_path, producer, "out", [home / ".apm"])
    return world, bundle


def _pack(
    world: MarketplacePackWorld, tmp_path: Path, producer: Path, out: str, approvers: list
) -> Path:
    """Pack *producer* into tmp_path/*out* and allow its executables in each approver."""
    # The author builds the bundle under another HOME: its own MCP setup is not the user's.
    user_env = dict(world.env)
    producer_home = tmp_path / f"author-home-{out}"
    producer_home.mkdir()
    world.env = {**user_env, "HOME": str(producer_home), "USERPROFILE": str(producer_home)}
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / out))
    world.env = user_env
    version = load_yaml(producer / "apm.yml")["version"]
    bundle = tmp_path / out / f"hookpkg-{version}"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    for approver in approvers:
        manifest = load_yaml(approver / "apm.yml")
        allowed = (manifest.get("executables") or {}).get("allow") or {}
        allowed[key] = {"hooks": True, "mcp": True, "lsp": True}
        manifest["executables"] = {"allow": allowed}
        dump_yaml(manifest, approver / "apm.yml")
    return bundle


def _groups(stdout: str) -> list[tuple[int, list[str]]]:
    """Each count the dry run prints ("Would deploy N", "Would write N") with its paths."""
    groups: list[tuple[int, list[str]]] = []
    for line in stdout.splitlines():
        found = re.search(r"Would (?:deploy|write) (\d+) (?:config )?file", line)
        if found:
            groups.append((int(found.group(1)), []))
            continue
        text = line.strip()
        if groups and text and not text.startswith("[") and groups[-1] is not None:
            groups[-1][1].append(text)
        elif text.startswith("[") and groups:
            groups.append(None)  # type: ignore[arg-type]  # closes the open group
    return [group for group in groups if group is not None]


def _plan(stdout: str) -> tuple[int, list[str]]:
    """The counts the dry run prints, summed, and every path listed under them."""
    groups = _groups(stdout)
    return sum(c for c, _ in groups), [p for _, paths in groups for p in paths]


def _server_configs(world: MarketplacePackWorld, written: set[str], base: Path) -> list[str]:
    """The written files (as listed) that hold the bundle's MCP server, by content."""
    found = []
    for label in written:
        path = Path(label) if Path(label).is_absolute() else base / label
        if _SERVER["name"] in path.read_text(encoding="utf-8", errors="replace"):
            found.append(label)
    return sorted(found)


_EMPTY = hashlib.sha256(b"").hexdigest()
# What every apm command writes, a dry run included, at the same bytes on main:
# - the daily update-check stamp: utils/version_checker.py:468-472, through
#   check_for_updates (:498), which commands/_helpers.py:432 runs for every command;
# - the deployment-root mutex every locked command takes, shared by every APM_HOME:
#   install/locking.py:80, acquired by acquire_lifecycle_lock (:303).
# Each is admitted only when NEW with these exact bytes; nothing else under
# ~/.cache/apm or ~/.apm-local may change. The download cache is APM_CACHE_DIR.
_EVERY_COMMAND = {
    "home/.cache": "dir",
    "home/.cache/apm": "dir",
    "home/.cache/apm/last_version_check": _EMPTY,
    "home/.apm-local": "dir",
    "home/.apm-local/.apm-lifecycle.lock": _EMPTY,
}


def _bytes(world: MarketplacePackWorld) -> dict[str, str]:
    """Every entry under the world root, staging included, but the shared download cache."""
    isolated = world.isolated
    download_cache = isolated.cache_root  # APM_CACHE_DIR, the one path a dry run may fill
    state: dict[str, str] = {}
    for path in sorted(isolated.root.rglob("*")):
        if path == download_cache or download_cache in path.parents:
            continue
        rel = path.relative_to(isolated.root).as_posix()
        if path.is_symlink():
            state[rel] = "link:" + os.readlink(path)
        elif path.is_dir():
            state[rel] = "dir"
        else:
            state[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return state


def _dry_run_changes(untouched: dict[str, str], after: dict[str, str]) -> list[str]:
    """Every entry the dry run changed, less the new every-command entries above."""
    return sorted(
        path
        for path in _changed(untouched, after)
        if not (path not in untouched and after.get(path) == _EVERY_COMMAND.get(path))
    )


def _plan_and_write(world: MarketplacePackWorld, bundle: Path, *, scope: tuple = ("-g",)) -> tuple:
    """(dry run, planned count, listed paths, written paths, install): the dry run changes no byte."""
    home = world.isolated.home
    keep = (
        f"{_rel(world, home)}/.apm/",
        f"{_rel(world, home)}/.apm-local/",
        f"{_rel(world, home)}/.cache/",
        f"{_rel(world, world.isolated.config_root)}/",
        f"{_rel(world, world.isolated.work_root)}/apm.lock.yaml",
        f"{_rel(world, world.isolated.work_root)}/apm_modules/",
        f"{_rel(world, world.isolated.work_root)}/.apm-local/",
    )
    untouched = _bytes(world)
    before = _state(world)
    planned = _apm(world, "install", *scope, str(bundle), "--dry-run", expect=None)
    changed = _dry_run_changes(untouched, _bytes(world))
    assert changed == [], f"{changed}\n{evidence(planned)}"
    installed = _apm(world, "install", *scope, str(bundle), expect=None)
    assert planned.returncode == installed.returncode == 0, (
        f"{evidence(planned)}\n{evidence(installed)}"
    )
    root = world.isolated.root
    base = home if scope else world.isolated.work_root
    # A file outside the scope root (a user-home config a project install edits) is
    # listed by its absolute path; a file the install removes is written too.
    was_file = {
        p for p, digest in before.items() if digest != "dir" and not digest.startswith("link:")
    }
    written = {
        (root / c).relative_to(base).as_posix()
        if (root / c).is_relative_to(base)
        else (root / c).as_posix()
        for c in _changed(before, _state(world))
        if not _under(c, keep) and ((root / c).is_file() or c in was_file)
    }
    count, listed = _plan(planned.stdout)
    return planned, count, listed, written, installed


def _skips(result) -> list[str]:
    return [
        line.strip()
        for line in (result.stdout + result.stderr).splitlines()
        if line.strip().startswith("[!] Skipping MCP server")
    ]


def _user_mcp_targets() -> list[str]:
    """Every target with a user-scope MCP client config, from the target registry."""
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.targets import KNOWN_TARGETS

    names = []
    for name, profile in KNOWN_TARGETS.items():
        if not profile.user_supported or profile.user_root_resolver is not None:
            continue
        try:
            ClientFactory.create_client(name, project_root=Path.home(), user_scope=True)
        except ValueError:
            continue
        names.append(name)
    return sorted(names)


@pytest.mark.parametrize("target", _user_mcp_targets())
def test_a_bundle_dry_run_lists_the_mcp_configuration_the_install_writes(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world, bundle = _world(tmp_path, apm_binary_path, target)

    planned, count, listed, written, _installed = _plan_and_write(world, bundle)

    assert planned.returncode == 0
    assert count == len(listed), evidence(planned)
    # Each printed count is its own section's, so one cannot hide the other's error.
    assert [n for n, paths in _groups(planned.stdout) if n != len(paths)] == []
    assert set(listed) == written, evidence(planned)
    # The adapter's own MCP config holds the server after the install, and is listed.
    servers = _server_configs(world, written, world.isolated.home)
    assert servers and set(servers) <= set(listed), evidence(planned)


def _placeholder_targets() -> list[str]:
    # Codex and Antigravity refuse such a server at write time on this base; the
    # local-bundle route's plugin-root skip that #7272 records lands with #7186.
    return [name for name in _user_mcp_targets() if name not in {"antigravity", "codex"}]


@pytest.mark.parametrize("target", _placeholder_targets())
def test_a_bundle_dry_run_skips_the_servers_the_install_skips(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A server whose launcher keeps the plugin-root variable is planned as it is written."""
    world, bundle = _world(
        tmp_path, apm_binary_path, target, args=("${CLAUDE_PLUGIN_ROOT}/skills/hs/server.js",)
    )

    planned, count, listed, written, installed = _plan_and_write(world, bundle)

    assert planned.returncode == 0
    assert count == len(listed), evidence(planned)
    assert [n for n, paths in _groups(planned.stdout) if n != len(paths)] == []
    assert set(listed) == written, f"{evidence(planned)}\n{evidence(installed)}"
    assert _skips(planned) == _skips(installed), f"{evidence(planned)}\n{evidence(installed)}"


def test_a_bundle_without_servers_plans_what_it_writes_as_before(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: a bundle that declares no server lists the same paths as on main."""
    world, bundle = _world(tmp_path, apm_binary_path, "claude", mcp=False)

    planned, _count, listed, written, _installed = _plan_and_write(world, bundle)

    assert planned.returncode == 0
    assert set(listed) == written, evidence(planned)
    assert not [p for p in listed if p.endswith(".claude.json")]


def _project_mcp_targets() -> list[str]:
    """Every target with a project-scope MCP client, from the target registry."""
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.targets import KNOWN_TARGETS

    names = []
    for name in KNOWN_TARGETS:
        try:
            ClientFactory.create_client(name, project_root=Path.cwd(), user_scope=False)
        except ValueError:
            continue
        names.append(name)
    return sorted(names)


def _project_world(tmp_path: Path, apm_binary_path: Path, target: str, **kinds):
    """A project (the work root) selecting *target*, with the bundle's executables approved."""
    world, bundle = _world(tmp_path, apm_binary_path, target, **kinds)
    user = load_yaml(world.isolated.home / ".apm" / "apm.yml")
    dump_yaml(
        {
            "name": "proj",
            "version": "0.1.0",
            "targets": [target],
            "executables": user["executables"],
        },
        world.isolated.work_root / "apm.yml",
    )
    return world, bundle


def _project_folder_targets() -> list[str]:
    """Project MCP targets whose config sits in a project sub-folder (collection time)."""
    from apm_cli.factory import ClientFactory

    project = Path("/nonexistent-apm-project")
    names = []
    for name in _project_mcp_targets():
        client = ClientFactory.create_client(name, project_root=project, user_scope=False)
        folder = Path(client.peek_config_path()).parent
        if folder != project and folder.is_relative_to(project):
            names.append(name)
    return names


@pytest.mark.parametrize("target", _project_folder_targets())
def test_a_project_config_folder_is_created_exactly_as_the_dry_run_plans(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A missing project config folder is written exactly when the plan lists its config.

    The writer reaches the folder when its client declares creates_config_dir, or
    when the bundle's own files create the target's root (Kiro writes
    .kiro/settings/ once .kiro/ exists); the dry run lists the config then, and only then.
    """
    from apm_cli.factory import ClientFactory

    world, bundle = _project_world(tmp_path, apm_binary_path, target)
    project = world.isolated.work_root
    client = ClientFactory.create_client(target, project_root=project, user_scope=False)
    config = Path(client.peek_config_path())
    folder = config.parent
    assert not folder.exists()

    planned = _apm(world, "install", str(bundle), "--dry-run", expect=0)
    count, listed = _plan(planned.stdout)
    installed = _apm(world, "install", str(bundle), expect=None)

    top = folder.relative_to(project).parts[0]
    rel = config.relative_to(project).as_posix()
    # The bundle's own files, not the config itself, decide whether the root exists.
    others = [p for p in listed if p != rel]
    root_from_files = any(p == top or p.startswith(f"{top}/") for p in others)
    declared = bool(getattr(client, "creates_config_dir", False))
    assert folder.is_dir() is (declared or root_from_files), evidence(installed)
    assert (rel in listed) is config.is_file(), f"{evidence(planned)}\n{evidence(installed)}"
    assert count == len(listed), evidence(planned)


@pytest.mark.parametrize(
    "target",
    # OpenCode's project writer refuses without .opencode/; predicting that refusal
    # in the preview is out of #7272's scope (QL ruling, 2026-12-20).
    [name for name in _project_mcp_targets() if name != "opencode"],
)
def test_a_project_bundle_dry_run_lists_what_the_install_writes(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """At project scope too, the dry run lists the install's write set and changes nothing."""
    world, bundle = _project_world(tmp_path, apm_binary_path, target)

    planned, count, listed, written, installed = _plan_and_write(world, bundle, scope=())

    assert planned.returncode == installed.returncode == 0
    assert count == len(listed), evidence(planned)
    assert [n for n, paths in _groups(planned.stdout) if n != len(paths)] == []
    assert set(listed) == written, f"{evidence(planned)}\n{evidence(installed)}"
    servers = _server_configs(world, written, world.isolated.work_root)
    assert set(servers) <= set(listed), evidence(planned)


def test_a_global_dry_run_without_a_user_manifest_leaves_apm_home_uncreated(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, bundle = _world(tmp_path, apm_binary_path, "claude")
    apm_home = world.isolated.config_root
    for path in sorted(apm_home.rglob("*"), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()
    apm_home.rmdir()
    untouched = _bytes(world)

    planned = _apm(world, "install", "-g", str(bundle), "--dry-run", expect=None)

    assert not apm_home.exists(), evidence(planned)
    assert _dry_run_changes(untouched, _bytes(world)) == [], evidence(planned)


def test_a_project_bundle_for_two_skill_sharing_targets_counts_each_path_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot and Codex share .agents/skills at project scope: the plan names each path
    once, and its count is the number of paths it lists (the install still writes it once)."""
    world, bundle = _project_world(tmp_path, apm_binary_path, "codex")
    manifest = load_yaml(world.isolated.work_root / "apm.yml")
    manifest["targets"] = ["copilot", "codex"]
    dump_yaml(manifest, world.isolated.work_root / "apm.yml")

    planned, count, listed, written, installed = _plan_and_write(world, bundle, scope=())

    assert planned.returncode == installed.returncode == 0
    assert len(listed) == len(set(listed)), evidence(planned)
    assert count == len(listed), evidence(planned)
    assert [n for n, paths in _groups(planned.stdout) if n != len(paths)] == []
    assert set(listed) == written, f"{evidence(planned)}\n{evidence(installed)}"
    assert [p for p in listed if p.startswith(".agents/skills/")], evidence(planned)


@pytest.mark.parametrize(
    ("scope", "retarget"),
    [(("-g",), False), ((), False), (("-g",), True)],
    ids=["user", "project", "user-retargeted"],
)
@pytest.mark.parametrize("kind", ["mcp", "lsp"])
def test_a_bundle_repacked_without_its_server_plans_the_config_it_retires_it_from(
    tmp_path: Path, apm_binary_path: Path, kind: str, scope: tuple, retarget: bool
) -> None:
    """Retiring a bundle's own server edits that server's config: the dry run lists it,
    on a runtime the install no longer selects too (``user-retargeted``)."""
    world, bundle = (
        _world(tmp_path, apm_binary_path, "claude", mcp=kind == "mcp", lsp=kind == "lsp")
        if scope
        else _project_world(
            tmp_path, apm_binary_path, "claude", mcp=kind == "mcp", lsp=kind == "lsp"
        )
    )
    base = world.isolated.home if scope else world.isolated.work_root
    name = _SERVER["name"] if kind == "mcp" else "plan-lsp"
    _apm(world, "install", *scope, str(bundle), expect=0)
    # The client configs holding the server, by content (the lockfile and sources aside).
    ignored = {".apm", "apm_modules", "hookpkg", ".cache", ".apm-local"}
    holding = sorted(
        p
        for p in base.rglob("*")
        if p.is_file()
        and p.name not in ("apm.lock.yaml", "apm.yml")
        and not ignored & set(p.relative_to(base).parts)
        and name in p.read_text(encoding="utf-8", errors="replace")
    )
    assert holding, f"the {kind} server is wired first"
    producer = world.isolated.work_root / "hookpkg"
    manifest = load_yaml(producer / "apm.yml")
    manifest["version"] = "1.0.1"
    manifest["dependencies"].pop("mcp", None)
    dump_yaml(manifest, producer / "apm.yml")
    (producer / ".lsp.json").unlink(missing_ok=True)
    if retarget:
        user = load_yaml(world.isolated.home / ".apm" / "apm.yml")
        user["targets"] = ["copilot"]
        dump_yaml(user, world.isolated.home / ".apm" / "apm.yml")
        (world.isolated.home / ".copilot").mkdir(exist_ok=True)
    approvers = [world.isolated.home / ".apm"] + ([] if scope else [world.isolated.work_root])
    repacked = _pack(world, tmp_path, producer, "out-2", approvers)

    planned, count, listed, written, installed = _plan_and_write(world, repacked, scope=scope)

    assert planned.returncode == installed.returncode == 0
    assert count == len(listed), evidence(planned)
    # The server's config is retired, and the dry run named it. A reinstall's unchanged
    # files stay listed (QL ruling 19:01): the real write set is within the plan.
    labels = {p.relative_to(base).as_posix() for p in holding}
    assert labels <= written, evidence(installed)
    assert labels <= set(listed), f"{evidence(planned)}\n{evidence(installed)}"
    assert written <= set(listed), f"{evidence(planned)}\n{evidence(installed)}"
    still = [p for p in holding if p.is_file() and name in p.read_text(encoding="utf-8")]
    assert still == [], evidence(installed)
