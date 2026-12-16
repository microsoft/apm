"""``apm install [-g] <claude-plugin bundle>`` matches the declared route (#6823).

A bundle made by ``apm pack --format claude-plugin`` whose MCP server runs from
``${CLAUDE_PLUGIN_ROOT}`` loads in Claude Code only as a plugin: Claude sets the
variable for a plugin root. Declared in apm.yml, the bundle installs natively
when it is a complete Claude plugin (``.claude-plugin/plugin.json``, written by
the exporter for a hooked bundle); a hookless bundle deploys loose with the
variable rewritten at project scope and parks at user scope. Installed with
``apm install <bundle>`` it took the local-bundle route instead: loose files and
an MCP server with the variable unresolved, so it never started. The
imperative install must produce exactly the declared install's outcome.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_VARIABLE = "${CLAUDE_PLUGIN_ROOT}"
_PLUGIN = "rh-pack"


class _World:
    def __init__(self, root: Path, binary: Path) -> None:
        isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
        self.env = isolated.subprocess_env()
        self.home = isolated.home
        self.work = isolated.work_root
        self.binary = str(binary)

    def apm(self, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.binary, *args],
            cwd=cwd,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
            check=False,
        )

    def pack(
        self,
        *,
        hooked: bool = True,
        script_hook: bool = False,
        root_mcp: bool = False,
        archive: bool = False,
    ) -> Path:
        """A claude-plugin bundle with a skill and an MCP server run from the plugin root.

        *script_hook* runs a shipped ``scripts/start.sh`` from the plugin root, and
        *root_mcp* declares the server only in the source's root ``.mcp.json``
        (J's repro on #6823); *archive* packs a ``.zip``.
        """
        source = self.work / "source"
        (source / ".apm" / "skills" / "s").mkdir(parents=True)
        (source / ".apm" / "skills" / "s" / "SKILL.md").write_text(
            "---\nname: s\ndescription: marker\n---\nReply.\n", encoding="utf-8"
        )
        (source / ".apm" / "skills" / "s" / "server.js").write_text("// server\n", "utf-8")
        if hooked:
            # The real-harness packed cell's shape: a SessionStart hook makes the
            # exporter write .claude-plugin/plugin.json beside the root plugin.json.
            command = "true"
            if script_hook:
                (source / "scripts").mkdir()
                (source / "scripts" / "start.sh").write_text("#!/bin/sh\necho hi\n", "utf-8")
                (source / "scripts" / "start.sh").chmod(0o755)
                command = f"{_VARIABLE}/scripts/start.sh"
            (source / ".apm" / "hooks").mkdir(parents=True)
            (source / ".apm" / "hooks" / "start.json").write_text(
                json.dumps(
                    {
                        "hooks": {
                            "SessionStart": [{"hooks": [{"type": "command", "command": command}]}]
                        }
                    }
                ),
                encoding="utf-8",
            )
        server = {
            "name": "pack-mcp",
            "registry": False,
            "transport": "stdio",
            "command": "node",
            "args": [f"{_VARIABLE}/skills/s/server.js"],
        }
        mcp = "  mcp:\n    - " + json.dumps(server) + "\n"
        if root_mcp:
            mcp = ""
            entry = {"command": server["command"], "args": server["args"]}
            (source / ".mcp.json").write_text(
                json.dumps({"mcpServers": {"pack-mcp": entry}}), encoding="utf-8"
            )
        (source / "apm.yml").write_text(
            f"name: {_PLUGIN}\nversion: 1.0.0\nlicense: MIT\ndescription: d\n"
            f"targets: [claude]\ndependencies:\n  apm: []\n{mcp}",
            encoding="utf-8",
        )
        pack = ("pack", "--format", "claude-plugin", "-o", "dist")
        for args in (("install", "--no-policy"), (*pack, "--archive") if archive else pack):
            result = self.apm(source, *args)
            assert result.returncode == 0, _evidence(result)
        (bundle,) = sorted((source / "dist").glob(f"{_PLUGIN}-*"))
        return bundle

    def project(self, name: str) -> Path:
        project = self.work / name
        (project / ".claude").mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=project, env=self.env, check=True)
        (project / "apm.yml").write_text(
            "name: consumer\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8"
        )
        return project


def _evidence(result: subprocess.CompletedProcess[str]) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"


def _enabled(settings: Path) -> list[str]:
    if not settings.is_file():
        return []
    data = json.loads(settings.read_text(encoding="utf-8"))
    return sorted(key for key in data.get("enabledPlugins") or {} if key.startswith(f"{_PLUGIN}@"))


def _unresolved(root: Path) -> list[str]:
    """Config files under *root* (outside plugin roots) that carry the literal variable."""
    hits = []
    for path in sorted(root.rglob("*.json")):
        rel = path.relative_to(root).as_posix()
        if "/plugins/" in f"/{rel}" or "apm_modules/" in rel or rel.startswith("source/"):
            continue
        if _VARIABLE in path.read_text(encoding="utf-8", errors="replace"):
            hits.append(rel)
    return hits


_BOOKKEEPING = {"apm.yml", "apm.lock.yaml", ".gitignore", ".gitattributes"}
_VERDICTS = {
    "native": "native plugin(s) deployed",
    "parked": "Parked native plugin",
    "unresolved-warning": "CLAUDE_PLUGIN_ROOT",
}


def _scope_root(world: _World, project: Path | None) -> Path:
    return world.home if project is None else project


def _install(world: _World, project: Path | None, bundle: Path, *, declared: bool):
    """Install *bundle* imperatively, or declare it and install (project or user scope)."""
    scope: list[str] = []
    if project is None:
        scope = ["-g"]
        manifest = world.home / ".apm" / "apm.yml"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        cwd = world.work
    else:
        manifest = project / "apm.yml"
        cwd = project
    if declared:
        manifest.write_text(
            "name: consumer\nversion: 1.0.0\ntargets: [claude]\n"
            f"dependencies:\n  apm:\n    - {_spec(bundle, project)}\n",
            encoding="utf-8",
        )
        return world.apm(cwd, "install", *scope, "--no-policy")
    return world.apm(cwd, "install", *scope, "--no-policy", "--target", "claude", str(bundle))


def _spec(bundle: Path, project: Path | None) -> str:
    """The path a user declares: relative to the project, absolute at user scope."""
    if project is None:
        return str(bundle)
    relative = Path(os.path.relpath(bundle, project)).as_posix()
    return relative if relative.startswith("../") else f"./{relative}"


def _bookkeeping(world: _World, project: Path | None) -> dict[str, object]:
    """The bundle's apm.yml entry and lock row, minus the path-derived marketplace hash."""
    apm_dir = world.home / ".apm" if project is None else project
    manifest, lock = (
        yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
        for path in (apm_dir / "apm.yml", apm_dir / "apm.lock.yaml")
    )

    def portable(text: str) -> str:
        for root, label in ((world.work, "<work>"), (world.home, "<home>")):
            text = text.replace(str(root.resolve()), label).replace(str(root), label)
        return text

    rows = portable(json.dumps(lock.get("dependencies") or [], sort_keys=True))
    return {
        "entries": [
            portable(str(entry)) for entry in (manifest.get("dependencies") or {}).get("apm") or []
        ],
        "rows": json.loads(re.sub(r"(apm-[pu])-[0-9a-f]{8}", r"\1-*", rows)),
    }


def _deployed(root: Path) -> list[str]:
    """Deployed files under *root*, apart from the manifest and lockfile bookkeeping."""
    tops = (".claude", ".agents", ".apm/apm_modules", ".mcp.json", "apm_modules")
    return sorted(
        rel
        for path in root.rglob("*")
        if path.is_file()
        and (rel := path.relative_to(root).as_posix()).startswith(tops)
        and path.name not in _BOOKKEEPING
    )


def _plugins(settings: Path) -> list[str]:
    """Enabled plugin names with their marketplace suffix, minus the path-derived hash."""
    return [key.rsplit("-", 1)[0] for key in _enabled(settings)]


def _outcome(world: _World, project: Path | None, result) -> dict[str, object]:
    root = _scope_root(world, project)
    said = result.stdout + result.stderr
    return {
        "exit": result.returncode,
        "deployed": _deployed(root),
        "plugins": _plugins(root / ".claude" / "settings.json"),
        "verdicts": sorted(name for name, marker in _VERDICTS.items() if marker in said),
        "unresolved": _unresolved(root),
        # Each world packs its own bundle, so only its digests differ.
        **json.loads(
            re.sub(r"sha256:[0-9a-f]{64}", "sha256:*", json.dumps(_bookkeeping(world, project)))
        ),
    }


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("hooked", [True, False], ids=["hooked", "hookless"])
def test_an_imperative_bundle_install_matches_the_declared_install(
    tmp_path: Path, apm_binary_path: Path, scope: str, hooked: bool
) -> None:
    """`apm install [-g] <bundle>` produces exactly what declaring the bundle produces."""
    outcomes = {}
    for route in ("declared", "imperative"):
        world = _World(tmp_path / route, apm_binary_path)
        bundle = world.pack(hooked=hooked)
        project = None if scope == "user" else world.project("consumer")
        result = _install(world, project, bundle, declared=route == "declared")
        assert result.returncode == 0, _evidence(result)
        outcomes[route] = _outcome(world, project, result)

    assert outcomes["imperative"] == outcomes["declared"], json.dumps(outcomes, indent=2)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_hooked_bundle_installs_as_a_listed_native_plugin_and_uninstalls(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """The real-harness packed cell's bundle: native, listed, no literal variable, removable."""
    world = _World(tmp_path / "world", apm_binary_path)
    bundle = world.pack(hooked=True)
    project = None if scope == "user" else world.project("consumer")
    root = _scope_root(world, project)
    settings = root / ".claude" / "settings.json"
    flags = ["-g"] if project is None else []
    cwd = world.work if project is None else project

    result = world.apm(cwd, "install", *flags, "--no-policy", "--target", "claude", str(bundle))

    assert result.returncode == 0, _evidence(result)
    assert "CLAUDE_PLUGIN_ROOT" not in result.stdout + result.stderr, _evidence(result)
    assert _enabled(settings), _evidence(result)
    assert (root / ".agents" / "plugins" / _PLUGIN).is_dir(), _evidence(result)
    assert _unresolved(root) == [], _evidence(result)

    listed = world.apm(cwd, "list", *flags)
    assert listed.returncode == 0, _evidence(listed)
    assert _PLUGIN in listed.stdout, _evidence(listed)

    removed = world.apm(cwd, "uninstall", *flags, str(bundle))

    assert removed.returncode == 0, _evidence(removed)
    assert _enabled(settings) == [], _evidence(removed)
    assert not (root / ".agents" / "plugins" / _PLUGIN).exists(), _evidence(removed)


def test_a_target_that_registers_no_plugin_refuses_the_plugin_root_server(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Guard: no target but a registered plugin sets the variable, so none gets it written."""
    world = _World(tmp_path / "world", apm_binary_path)
    bundle = world.pack(hooked=True)
    project = world.project("consumer")
    (project / ".cursor").mkdir()

    result = world.apm(project, "install", "--no-policy", "--target", "cursor", str(bundle))

    assert result.returncode == 0, _evidence(result)
    said = result.stdout + result.stderr
    assert "Skipped MCP server 'pack-mcp'" in said, _evidence(result)
    assert f"it runs from {_VARIABLE}, which only a registered Claude plugin sets" in said, (
        _evidence(result)
    )
    assert _unresolved(project) == [], _evidence(result)
    assert (project / ".agents" / "skills" / "s" / "SKILL.md").is_file(), _evidence(result)


def test_a_bundle_inside_the_project_records_the_declared_entry_and_lock_row(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The manifest entry and lock row equal the declared route's; uninstall removes both."""
    world = _World(tmp_path / "world", apm_binary_path)
    packed = world.pack(hooked=True)
    recorded = {}
    for route in ("declared", "imperative"):
        project = world.project(route)
        shutil.copytree(packed, project / "dist" / packed.name)
        bundle = project / "dist" / packed.name
        result = _install(world, project, bundle, declared=route == "declared")
        assert result.returncode == 0, _evidence(result)
        recorded[route] = _bookkeeping(world, project)

    assert recorded["imperative"] == recorded["declared"], json.dumps(recorded, indent=2)
    assert recorded["imperative"]["entries"] == [f"./dist/{packed.name}"]

    project = world.work / "imperative"
    removed = world.apm(project, "uninstall", f"./dist/{packed.name}")

    assert removed.returncode == 0, _evidence(removed)
    assert _bookkeeping(world, project) == {"entries": [], "rows": []}, _evidence(removed)
    assert _enabled(project / ".claude" / "settings.json") == [], _evidence(removed)


def test_a_bundle_outside_the_project_records_a_relative_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A committed apm.yml never carries an absolute home path for the bundle."""
    world = _World(tmp_path / "world", apm_binary_path)
    bundle = world.pack(hooked=True)
    project = world.project("consumer")

    result = world.apm(project, "install", "--no-policy", "--target", "claude", str(bundle))

    assert result.returncode == 0, _evidence(result)
    manifest = (project / "apm.yml").read_text(encoding="utf-8")
    assert f"- ../source/dist/{bundle.name}\n" in manifest, manifest
    assert str(world.work) not in manifest and str(world.home) not in manifest, manifest
    assert f"as ../source/dist/{bundle.name} in apm.yml" in result.stdout, _evidence(result)


def test_an_install_with_root_registers_the_plugin_in_that_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """--root deploys into the root; apm.yml stays in the source root, relative to it."""
    world = _World(tmp_path / "world", apm_binary_path)
    bundle = world.pack(hooked=True)
    project = world.project("consumer")
    deploy = world.work / "deploy"

    result = world.apm(
        project, "install", "--root", str(deploy), "--no-policy", "--target", "claude", str(bundle)
    )

    assert result.returncode == 0, _evidence(result)
    assert _enabled(deploy / ".claude" / "settings.json"), _evidence(result)
    assert (deploy / ".agents" / "plugins" / _PLUGIN).is_dir(), _evidence(result)
    manifest = (project / "apm.yml").read_text(encoding="utf-8")
    assert f"- ../source/dist/{bundle.name}\n" in manifest, manifest


_SKIPPED = re.compile(r"Skipped packed bundle path '([^']+)'")


@pytest.mark.parametrize("scope", ["project", "user"])
def test_an_archive_bundle_writes_nothing_broken_and_names_the_folder_route(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """J's zip repro: the plugin-root server is skipped with the fix, the hook works."""
    world = _World(tmp_path / "world", apm_binary_path)
    archive = world.pack(hooked=True, script_hook=True, archive=True)
    project = None if scope == "user" else world.project("consumer")
    root = _scope_root(world, project)
    flags = ["-g"] if project is None else []
    cwd = world.work if project is None else project

    result = world.apm(cwd, "install", *flags, "--no-policy", "--target", "claude", str(archive))

    assert result.returncode == 0, _evidence(result)
    said = result.stdout + result.stderr
    assert "Skipped MCP server 'pack-mcp'" in said, _evidence(result)
    assert f"apm unpack {archive}" in said, _evidence(result)
    assert "not currently set" not in said, _evidence(result)
    assert _unresolved(root) == [], _evidence(result)
    configs = [
        path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*.json"))
        if "apm_modules" not in path.as_posix()
    ]
    assert not any("apm-local-bundle-" in text for text in configs), _evidence(result)
    settings = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))
    commands = [
        hook["command"]
        for entries in settings["hooks"].values()
        for entry in entries
        for hook in entry["hooks"]
    ]
    assert commands, _evidence(result)
    for command in commands:
        script = command.strip('"').replace("${CLAUDE_PROJECT_DIR}", str(root))
        script = script.replace("$HOME", str(world.home)).replace("~", str(world.home), 1)
        assert Path(script).is_file(), f"{command} -> {script}\n{_evidence(result)}"
        assert Path(script).resolve().is_relative_to(root.resolve()), command
    for skipped in _SKIPPED.findall(said):
        landed = [
            path.relative_to(root).as_posix()
            for path in root.rglob(Path(skipped).name)
            if path.as_posix().endswith(f"/{skipped}") and "apm_modules" not in path.as_posix()
        ]
        assert landed == [], f"'{skipped}' reported skipped but deployed: {landed}"


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_server_only_in_the_root_mcp_json_matches_the_declared_install(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """E1: the bundle's server declared only in the source's root .mcp.json."""
    outcomes = {}
    for route in ("declared", "imperative"):
        world = _World(tmp_path / route, apm_binary_path)
        bundle = world.pack(hooked=True, root_mcp=True)
        project = None if scope == "user" else world.project("consumer")
        result = _install(world, project, bundle, declared=route == "declared")
        assert result.returncode == 0, _evidence(result)
        outcomes[route] = _outcome(world, project, result)

    assert outcomes["imperative"] == outcomes["declared"], json.dumps(outcomes, indent=2)


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("hooked", [True, False], ids=["hooked", "hookless"])
def test_the_declared_route_writes_or_names_a_root_mcp_json_server(
    tmp_path: Path, apm_binary_path: Path, scope: str, hooked: bool
) -> None:
    """Control for E1: parity alone could hide both routes dropping the server silently."""
    world = _World(tmp_path / "world", apm_binary_path)
    bundle = world.pack(hooked=hooked, root_mcp=True)
    project = None if scope == "user" else world.project("consumer")
    root = _scope_root(world, project)

    result = _install(world, project, bundle, declared=True)

    assert result.returncode == 0, _evidence(result)
    said = result.stdout + result.stderr
    if hooked:  # native: Claude reads the server from the plugin root
        plugin_mcp = root / ".agents" / "plugins" / _PLUGIN / ".mcp.json"
        assert "pack-mcp" in json.loads(plugin_mcp.read_text(encoding="utf-8"))["mcpServers"]
    elif project is not None:  # loose: written to the project config, variable rewritten
        servers = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
        assert "pack-mcp" in servers, _evidence(result)
        assert _VARIABLE not in json.dumps(servers["pack-mcp"]), servers
    else:  # parked: one named line says why nothing was written
        assert f"Parked native plugin {bundle}" in said, _evidence(result)
        assert "has no .claude-plugin/plugin.json" in said, _evidence(result)
