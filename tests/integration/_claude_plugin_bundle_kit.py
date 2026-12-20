"""A world that packs one Claude plugin bundle and installs it at project or user scope.

The bundle (``rh-pack``) runs an MCP server (``pack-mcp``) and a hook from
``${CLAUDE_PLUGIN_ROOT}``: Claude sets that variable only for a plugin root
(#6823). Shared by the packed-bundle install cells.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

_VARIABLE = "${CLAUDE_PLUGIN_ROOT}"
_PLUGIN = "rh-pack"
_SERVER = "pack-mcp"


class _World:
    """One isolated HOME with a packed claude-plugin bundle and a consumer."""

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

    def pack(self, plugin: str = _PLUGIN, server_name: str = _SERVER) -> tuple[Path, str]:
        """A hooked claude-plugin bundle: a skill, a plugin-root hook and MCP server."""
        source = self.work / ("source" if plugin == _PLUGIN else plugin)
        (source / ".apm" / "skills" / "s").mkdir(parents=True)
        (source / ".apm" / "skills" / "s" / "SKILL.md").write_text(
            "---\nname: s\ndescription: marker\n---\nReply.\n", encoding="utf-8"
        )
        (source / ".apm" / "skills" / "s" / "server.js").write_text("// server\n", "utf-8")
        (source / "scripts").mkdir()
        (source / "scripts" / "start.sh").write_text("#!/bin/sh\necho hi\n", "utf-8")
        (source / "scripts" / "start.sh").chmod(0o755)
        (source / ".apm" / "hooks").mkdir(parents=True)
        hook = {"type": "command", "command": f"{_VARIABLE}/scripts/start.sh"}
        (source / ".apm" / "hooks" / "start.json").write_text(
            json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}), encoding="utf-8"
        )
        server = {
            "name": server_name,
            "registry": False,
            "transport": "stdio",
            "command": "node",
            "args": [f"{_VARIABLE}/skills/s/server.js"],
        }
        (source / "apm.yml").write_text(
            f"name: {plugin}\nversion: 1.0.0\nlicense: MIT\ndescription: d\n"
            "targets: [claude]\ndependencies:\n  apm: []\n  mcp:\n"
            f"    - {json.dumps(server)}\n",
            encoding="utf-8",
        )
        for args in (
            ("install", "--no-policy"),
            ("pack", "--format", "claude-plugin", "-o", "dist"),
        ):
            result = self.apm(source, *args)
            assert result.returncode == 0, _evidence(result)
        (bundle,) = sorted((source / "dist").glob(f"{plugin}-*"))
        info = detect_local_bundle(bundle)
        key = local_bundle_approval_key(
            info.package_id,
            str(info.plugin_json.get("version") or ""),
            info.source_dir,
            info.lockfile,
        )
        return bundle, key

    def project(self, name: str = "consumer") -> Path:
        project = self.work / name
        (project / ".claude").mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=project, env=self.env, check=True)
        (project / "apm.yml").write_text(
            "name: consumer\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8"
        )
        return project


class _Scope:
    """Project scope (a consumer) or user scope (``-g``) of one world."""

    def __init__(self, world: _World, scope: str, name: str = "consumer") -> None:
        self.world = world
        self.user = scope == "user"
        if self.user:
            self.root = world.home
            self.cwd = world.work
            self.manifest = world.home / ".apm" / "apm.yml"
            self.manifest.parent.mkdir(parents=True, exist_ok=True)
            self.manifest.write_text(
                "name: user\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8"
            )
            (world.home / ".claude").mkdir(exist_ok=True)
        else:
            self.root = self.cwd = world.project(name)
            self.manifest = self.root / "apm.yml"
        self.flags = ("-g",) if self.user else ()

    @property
    def settings(self) -> Path:
        return self.root / ".claude" / "settings.json"

    def apm(self, *args: str) -> subprocess.CompletedProcess[str]:
        return self.world.apm(self.cwd, *args)

    def install(self, bundle: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return self.apm(
            "install", *self.flags, "--no-policy", "--target", "claude", *extra, str(bundle)
        )

    def grant(self, key: str | None, *, types: tuple[str, ...] = ("hooks", "mcp")) -> None:
        """Approve *key*'s *types* in the scope manifest; None revokes (the gate stays on)."""
        manifest = load_yaml(self.manifest)
        manifest["executables"] = {"allow": {} if key is None else {key: {t: True for t in types}}}
        dump_yaml(manifest, self.manifest)

    def receipt(self) -> Path:
        scope = "user" if self.user else "project"
        identity = f"{scope}:{self.root.resolve()}"
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
        return Path(self.world.env["APM_HOME"]) / "bundle-native" / f"{digest}.json"


def _evidence(result: subprocess.CompletedProcess[str]) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"


def _text(result: subprocess.CompletedProcess[str]) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _registered(settings: Path) -> Path | None:
    """The plugin root Claude loads for ``rh-pack``, resolved only through *settings*.

    Follows the observable contract: an ``enabledPlugins`` key ``rh-pack@<m>``
    that is true, ``extraKnownMarketplaces[<m>]`` naming a directory source, and
    that directory's catalog listing the plugin's root.
    """
    if not settings.is_file():
        return None
    data = json.loads(settings.read_text(encoding="utf-8"))
    enabled = [
        key.split("@", 1)[1]
        for key, value in (data.get("enabledPlugins") or {}).items()
        if key.startswith(f"{_PLUGIN}@") and value is True
    ]
    if len(enabled) != 1:
        return None
    source = (data.get("extraKnownMarketplaces") or {}).get(enabled[0], {}).get("source", {})
    if source.get("source") != "directory":
        return None
    marketplace = Path(source["path"])
    if not marketplace.is_absolute():
        marketplace = settings.parent.parent / marketplace
    catalog = json.loads(
        (marketplace / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
    )
    (entry,) = [plugin for plugin in catalog["plugins"] if plugin["name"] == _PLUGIN]
    return (marketplace / entry["source"]).resolve()


def _plugin_servers(plugin: Path) -> dict:
    return json.loads((plugin / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]


def _plugin_hook_commands(plugin: Path) -> list[str]:
    hooks = json.loads((plugin / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    return [hook["command"] for entry in hooks["SessionStart"] for hook in entry["hooks"]]


def _unresolved(root: Path) -> list[str]:
    """Config files under *root*, outside plugin roots, that carry the literal variable."""
    hits = []
    for path in sorted(root.rglob("*.json")):
        rel = path.relative_to(root).as_posix()
        if "plugins/" in rel or "apm_modules/" in rel or "source/" in rel:
            continue
        if _VARIABLE in path.read_text(encoding="utf-8", errors="replace"):
            hits.append(rel)
    return hits


def _rehash(bundle: Path, *relatives: str) -> None:
    """Re-seal edited bundle files in pack.bundle_files (the edit apm pack would refuse)."""
    lock_path = bundle / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    for relative in relatives:
        digest = hashlib.sha256((bundle / relative).read_bytes()).hexdigest()
        lock["pack"]["bundle_files"][relative] = digest
    dump_yaml(lock, lock_path)
