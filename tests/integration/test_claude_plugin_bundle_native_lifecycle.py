"""``apm install [-g] <claude-plugin bundle>`` loads its plugin-root artifacts natively (#6823).

A bundle made by ``apm pack --format claude-plugin`` whose MCP server and hook
run from ``${CLAUDE_PLUGIN_ROOT}`` loads in Claude Code only as a plugin:
Claude sets the variable for a plugin root. Installed imperatively, the
local-bundle trust owner decides every executable artifact by the bundle's
content-bound key (``name#version@sha256``). An approved plugin-root artifact is
registered natively: the plugin is copied to the bundle plugins root and
enabled through ``extraKnownMarketplaces`` and ``enabledPlugins``. An
unapproved one is absent from the copy and named with the approve hint.
Revoking the grant, or uninstalling the bundle, retires both the registration
and the copy.

Step 1 of option B (Refs #6823): these cells are red until the owner lands.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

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


_SCOPES = pytest.mark.parametrize("scope_name", ["project", "user"])


@_SCOPES
def test_an_approved_bundle_registers_its_plugin_root_artifacts_natively(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """The approved hook and MCP server load from a registered plugin root, unrendered."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    scope.grant(key)

    result = scope.install(bundle)

    assert result.returncode == 0, _evidence(result)
    plugin = _registered(scope.settings)
    assert plugin is not None, _evidence(result)
    assert _plugin_servers(plugin)[_SERVER]["args"] == [f"{_VARIABLE}/skills/s/server.js"]
    assert (plugin / "skills" / "s" / "server.js").is_file()
    assert _plugin_hook_commands(plugin) == [f"{_VARIABLE}/scripts/start.sh"]
    assert (plugin / "scripts" / "start.sh").is_file()
    assert _unresolved(scope.root) == []
    assert "CLAUDE_PLUGIN_ROOT is not set" not in _text(result)
    # One route per bundle: the skill loads from the plugin only, listed once.
    assert not (scope.root / ".claude" / "skills" / "s").exists()


@_SCOPES
def test_an_unapproved_bundle_registers_only_its_non_executables(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """Without a grant the plugin ships its skill only; each withheld type names ``apm approve``."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    scope.grant(None)  # the executables gate is on, and grants nothing

    result = scope.install(bundle)

    text = _text(result)
    assert result.returncode == 0, _evidence(result)
    plugin = _registered(scope.settings)
    assert plugin is not None, text
    assert (plugin / "skills" / "s" / "SKILL.md").is_file()
    assert not (plugin / ".mcp.json").exists(), text
    assert not (plugin / "hooks.json").exists()
    assert not (plugin / "scripts" / "start.sh").exists()
    manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert "hooks" not in manifest
    assert "apm approve" in text, text
    assert key in text, text
    assert text.count("Skipped bundle HOOKS") == 1, text
    assert text.count("Skipped bundle MCP") == 1, text
    assert not (scope.root / ".claude" / "skills" / "s").exists()
    assert _unresolved(scope.root) == []


@_SCOPES
def test_revoking_the_grant_retires_the_registration_and_the_copy(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """Approve, install, revoke, install: the plugin root and its settings entries are gone."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    before = json.loads(scope.settings.read_text()) if scope.settings.exists() else {}
    scope.grant(key)
    assert scope.install(bundle).returncode == 0
    plugin = _registered(scope.settings)
    assert plugin is not None

    scope.grant(None)
    result = scope.apm("install", *scope.flags, "--no-policy")

    assert result.returncode == 0, _evidence(result)
    assert _registered(scope.settings) is None, _evidence(result)
    assert not plugin.exists()
    after = json.loads(scope.settings.read_text(encoding="utf-8"))
    for section in ("enabledPlugins", "extraKnownMarketplaces"):
        assert after.get(section, {}) == before.get(section, {}), section


@_SCOPES
def test_installing_another_bundle_after_a_revoke_retires_the_first_registration(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """A native-only scope records no lockfile bundle path. Approve and install bundle A,
    revoke, then install bundle B: the explicit install's re-check still retires A's
    registration and copy (#6823 trio, recheck_scope_bundle_hooks)."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    other, _other_key = scope.world.pack(plugin="other-pack", server_name="other-mcp")
    scope.grant(key)
    assert scope.install(bundle).returncode == 0
    plugin = _registered(scope.settings)
    assert plugin is not None

    scope.grant(None)
    result = scope.install(other)

    assert result.returncode == 0, _evidence(result)
    assert _registered(scope.settings) is None, _evidence(result)
    assert not plugin.exists(), _evidence(result)


def test_audit_ci_fails_while_a_denied_native_registration_is_still_enabled(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A deny alone retires nothing until the next install (#3924), so `apm audit --ci`
    must judge the native receipt: it fails while the denied registration is enabled,
    and passes again once `apm install` retires it (#6823 trio)."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)
    assert scope.install(bundle).returncode == 0
    assert _registered(scope.settings) is not None
    denied = scope.apm("deny", key)
    assert denied.returncode == 0, _evidence(denied)

    audit = scope.apm("audit", "--ci")

    assert _registered(scope.settings) is not None, _evidence(audit)  # still enabled
    assert audit.returncode != 0, _evidence(audit)
    assert "local-bundle-hooks" in _text(audit) and _PLUGIN in _text(audit), _evidence(audit)
    retired = scope.apm("install")
    assert retired.returncode == 0, _evidence(retired)
    assert _registered(scope.settings) is None, _evidence(retired)
    again = scope.apm("audit", "--ci")
    assert again.returncode == 0, _evidence(again)


@_SCOPES
def test_uninstalling_the_bundle_retires_the_registration_and_the_copy(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """Approve, install, uninstall: Claude's settings are back to their pre-install state."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    before = json.loads(scope.settings.read_text()) if scope.settings.exists() else {}
    scope.grant(key)
    assert scope.install(bundle).returncode == 0
    plugin = _registered(scope.settings)
    assert plugin is not None

    result = scope.apm("uninstall", *scope.flags, str(bundle))

    assert result.returncode == 0, _evidence(result)
    assert _registered(scope.settings) is None
    assert not plugin.exists()
    after = json.loads(scope.settings.read_text(encoding="utf-8"))
    for section in ("enabledPlugins", "extraKnownMarketplaces"):
        assert after.get(section, {}) == before.get(section, {}), section


@_SCOPES
def test_a_partial_grant_registers_only_the_approved_type(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """Hooks granted, MCP not: the hook loads natively, the server is absent and named once."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    scope.grant(key, types=("hooks",))

    result = scope.install(bundle)

    text = _text(result)
    assert result.returncode == 0, _evidence(result)
    plugin = _registered(scope.settings)
    assert plugin is not None, text
    assert _plugin_hook_commands(plugin) == [f"{_VARIABLE}/scripts/start.sh"]
    assert not (plugin / ".mcp.json").exists(), text
    assert text.count("Skipped bundle MCP") == 1, text
    assert "Skipped bundle HOOKS" not in text, text


def test_org_policy_judges_the_native_server_before_anything_is_written(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """admit_bundle runs first and judges the plugin-root server: a denied one writes nothing."""
    world = _World(tmp_path / "world", apm_binary_path)
    scope = _Scope(world, "project")
    bundle, key = world.pack()
    scope.grant(key)
    policy = tmp_path / "org-policy.yml"
    policy.write_text(
        "name: org\nversion: '1.0'\nenforcement: block\nmcp:\n  deny: ['pack-*']\n",
        encoding="utf-8",
    )
    world.env["APM_POLICY_SOURCE"] = str(policy)
    before = scope.settings.read_bytes() if scope.settings.exists() else None

    result = scope.apm("install", "--target", "claude", str(bundle))

    assert result.returncode != 0, _evidence(result)
    assert "pack-mcp" in _text(result), _evidence(result)
    assert not (scope.root / ".agents" / "bundle-plugins").exists(), _evidence(result)
    assert (scope.settings.read_bytes() if scope.settings.exists() else None) == before
    assert not scope.receipt().exists()


@_SCOPES
def test_a_declared_plugin_of_the_same_name_wins_and_the_bundle_copy_retires(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """Declaring the bundle folder hands the plugin to the declared route; it is listed once."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    scope.grant(key)
    assert scope.install(bundle).returncode == 0
    bundled = _registered(scope.settings)
    assert bundled is not None
    manifest = load_yaml(scope.manifest)
    spec = str(bundle) if scope.user else os.path.relpath(bundle, scope.root)
    manifest["dependencies"] = {"apm": [spec if spec.startswith(("/", ".")) else f"./{spec}"]}
    manifest.pop("executables")  # the gate off: the declared plugin is admitted, not parked
    dump_yaml(manifest, scope.manifest)

    result = scope.apm("install", *scope.flags, "--no-policy")

    text = _text(result)
    assert result.returncode == 0, _evidence(result)
    assert "the declared install owns it" in text, text
    assert not bundled.exists(), text
    settings = json.loads(scope.settings.read_text(encoding="utf-8"))
    enabled = [
        k for k, v in settings.get("enabledPlugins", {}).items() if k.startswith(f"{_PLUGIN}@")
    ]
    assert len(enabled) == 1, settings
    assert not scope.receipt().exists()


def test_a_tampered_receipt_removes_nothing_on_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A receipt naming another plugin is refused: one [!], settings byte-equal, copy kept."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)
    assert scope.install(bundle).returncode == 0
    plugin = _registered(scope.settings)
    assert plugin is not None
    receipt = json.loads(scope.receipt().read_text(encoding="utf-8"))
    marketplace = receipt["marketplace"]
    receipt["plugins"][_PLUGIN]["name"] = "victim"
    scope.receipt().write_text(json.dumps(receipt), encoding="utf-8")
    settings = json.loads(scope.settings.read_text(encoding="utf-8"))
    settings["enabledPlugins"][f"victim@{marketplace}"] = True
    scope.settings.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    before = scope.settings.read_bytes()

    result = scope.apm("uninstall", str(bundle))

    text = _text(result)
    assert result.returncode != 0, _evidence(result)
    assert text.count("[!]") == 1 and "Kept the native plugin" in text, text
    assert scope.settings.read_bytes() == before
    assert plugin.is_dir()


def test_two_checkouts_never_share_a_receipt(tmp_path: Path, apm_binary_path: Path) -> None:
    """Uninstalling the bundle in one project leaves the other project's registration whole."""
    world = _World(tmp_path / "world", apm_binary_path)
    bundle, key = world.pack()
    first, second = _Scope(world, "project", "first"), _Scope(world, "project", "second")
    for scope in (first, second):
        scope.grant(key)
        assert scope.install(bundle).returncode == 0, scope.root
    kept = _registered(second.settings)
    before = second.settings.read_bytes()
    assert kept is not None and first.receipt() != second.receipt()

    result = first.apm("uninstall", str(bundle))

    assert result.returncode == 0, _evidence(result)
    assert _registered(first.settings) is None
    assert second.settings.read_bytes() == before
    assert _registered(second.settings) == kept and kept.is_dir()


def _copilot_value(scope: _Scope) -> object:
    """Copilot's enable value for rh-pack in the project's Copilot settings, if any."""
    path = scope.root / ".github" / "copilot" / "settings.json"
    if not path.is_file():
        return None
    enabled = json.loads(path.read_text(encoding="utf-8")).get("enabledPlugins", {})
    values = [v for k, v in enabled.items() if k.startswith(f"{_PLUGIN}@")]
    return values[0] if values else None


def test_copilot_never_loads_a_claude_only_bundle_plugin(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot also reads .claude/settings.json: the route switches the plugin off for it, through
    the declared route's suppression owner, and uninstall retires that value too."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)

    assert scope.install(bundle).returncode == 0

    assert _registered(scope.settings) is not None
    assert _copilot_value(scope) is False
    assert scope.apm("uninstall", str(bundle)).returncode == 0
    assert _copilot_value(scope) is None


def test_the_printed_approve_command_grants_the_native_server(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The pending record names the plugin-root server, so 'apm approve <key>' grants it."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(None)
    assert scope.install(bundle).returncode == 0

    approved = scope.apm("approve", key)

    assert approved.returncode == 0, _evidence(approved)
    assert scope.install(bundle).returncode == 0
    plugin = _registered(scope.settings)
    assert plugin is not None and _SERVER in _plugin_servers(plugin)


def test_a_second_alias_of_the_same_plugin_is_refused_before_any_write(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)
    assert scope.install(bundle).returncode == 0
    receipt, settings = scope.receipt().read_bytes(), scope.settings.read_bytes()

    again = scope.apm("install", "--no-policy", "--target", "claude", "--as", "other", str(bundle))

    assert again.returncode != 0, _evidence(again)
    assert "already registered from local bundle 'rh-pack'" in _text(again), _evidence(again)
    assert scope.receipt().read_bytes() == receipt
    assert scope.settings.read_bytes() == settings


def test_an_alias_bound_to_another_native_plugin_is_refused_before_any_write(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Reusing an --as name for a different plugin would replace the first plugin's only
    receipt row, so uninstall and revocation would lose it (#6826)."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    other, other_key = scope.world.pack("other-pack")
    manifest = load_yaml(scope.manifest)
    manifest["executables"] = {"allow": {k: {"hooks": True, "mcp": True} for k in (key, other_key)}}
    dump_yaml(manifest, scope.manifest)
    assert scope.install(bundle).returncode == 0
    lock = scope.root / "apm.lock.yaml"
    pending = scope.root / "apm_modules" / ".local-bundle-pending.json"
    state = (scope.receipt(), scope.settings, lock, pending)
    before = [path.read_bytes() if path.exists() else None for path in state]

    again = scope.apm("install", "--no-policy", "--target", "claude", "--as", _PLUGIN, str(other))

    assert again.returncode != 0, _evidence(again)
    assert f"already registers native plugin '{_PLUGIN}'" in _text(again), _evidence(again)
    assert [path.read_bytes() if path.exists() else None for path in state] == before


def test_a_failed_native_publication_leaves_the_approval_record_as_it_was(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The pending approval record joins only an install that publishes (#6826)."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)
    assert scope.install(bundle).returncode == 0
    pending = scope.root / "apm_modules" / ".local-bundle-pending.json"
    recorded = pending.read_bytes()

    again = scope.apm("install", "--no-policy", "--target", "claude", "--as", "other", str(bundle))

    assert again.returncode != 0, _evidence(again)
    assert "already registered from local bundle 'rh-pack'" in _text(again), _evidence(again)
    assert pending.read_bytes() == recorded
    assert "other" not in json.loads(recorded)["bundles"]


def test_a_gate_off_install_is_retired_once_the_gate_grants_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Installed while the executables gate admitted everything (no key): turning the gate on
    with no grant retires the registration on the next install."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    assert scope.install(bundle).returncode == 0
    plugin = _registered(scope.settings)
    assert plugin is not None

    scope.grant(None)
    result = scope.apm("install", "--no-policy")

    assert result.returncode == 0, _evidence(result)
    assert _registered(scope.settings) is None, _evidence(result)
    assert not plugin.exists()


def test_an_aliased_native_bundle_uninstalls_by_path_and_by_name(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Selection reads native receipts: the --as alias by its bundle path, then by name."""
    world = _World(tmp_path / "world", apm_binary_path)
    bundle, key = world.pack()
    for name, argument in (("by-path", None), ("by-name", "aliased")):
        scope = _Scope(world, "project", name)
        scope.grant(key)
        installed = scope.apm(
            "install", "--no-policy", "--target", "claude", "--as", "aliased", str(bundle)
        )
        assert installed.returncode == 0, _evidence(installed)

        removed = scope.apm("uninstall", argument or str(bundle))

        assert removed.returncode == 0, _evidence(removed)
        assert _registered(scope.settings) is None
        pending = scope.apm("approve", "--pending")
        assert "aliased" not in _text(pending), _evidence(pending)


def test_a_native_install_in_a_fresh_directory_bootstraps_apm_yml(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """No apm.yml before: the native-only install writes the bootstrap one, so uninstall works."""
    world = _World(tmp_path / "world", apm_binary_path)
    bundle, _key = world.pack()
    project = world.work / "fresh"
    (project / ".claude").mkdir(parents=True)

    installed = world.apm(project, "install", "--no-policy", "--target", "claude", str(bundle))

    assert installed.returncode == 0, _evidence(installed)
    assert (project / "apm.yml").is_file()
    removed = world.apm(project, "uninstall", str(bundle))
    assert removed.returncode == 0, _evidence(removed)
    assert _registered(project / ".claude" / "settings.json") is None


def _state(scope: _Scope) -> dict[str, str]:
    """sha256 of every file the registration owns: scope tree (no apm_modules) and receipt."""
    files = {}
    for path in sorted(scope.root.rglob("*")):
        rel = path.relative_to(scope.root).as_posix()
        if path.is_file() and not rel.startswith(("apm_modules/", ".apm/cache", "cache/")):
            files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    receipt = scope.receipt()
    files["<receipt>"] = (
        hashlib.sha256(receipt.read_bytes()).hexdigest() if receipt.is_file() else ""
    )
    return files


@_SCOPES
def test_reinstalling_the_same_bundle_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """QL D4 (5): a second install of the same approved bundle is a no-op: the copy, the
    registration, the receipt and the lockfile keep their bytes, and the plugin stays listed."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    scope.grant(key)
    assert scope.install(bundle).returncode == 0
    before = _state(scope)

    again = scope.install(bundle)

    assert again.returncode == 0, _evidence(again)
    assert _registered(scope.settings) is not None, _evidence(again)
    changed = sorted(
        k for k in set(before) | set(_state(scope)) if before.get(k) != _state(scope).get(k)
    )
    assert changed == [], f"a repeated install churned {changed}: {_evidence(again)}"


@_SCOPES
def test_frozen_and_audit_replay_a_native_registration_without_refusing(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """QL D4 (5): ``install --frozen`` replays the registered bundle and (project scope)
    ``audit --ci`` passes;
    neither refuses the native registration nor changes a byte of it."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    scope.grant(key)
    assert scope.install(bundle).returncode == 0
    before = _state(scope)

    frozen = scope.apm("install", *scope.flags, "--frozen", "--no-policy", "--target", "claude")
    # apm audit has no user scope (no -g): its replay is a project check.
    audit = None if scope.user else scope.apm("audit", "--ci", "--no-policy")

    assert frozen.returncode == 0, _evidence(frozen)
    assert _registered(scope.settings) is not None, _evidence(frozen)
    assert audit is None or audit.returncode == 0, _evidence(audit)
    after = _state(scope)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    assert changed == [], f"a replay churned {changed}: {_evidence(frozen)}"


def _rehash(bundle: Path, *relatives: str) -> None:
    """Re-seal edited bundle files in pack.bundle_files (the edit apm pack would refuse)."""
    lock_path = bundle / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    for relative in relatives:
        digest = hashlib.sha256((bundle / relative).read_bytes()).hexdigest()
        lock["pack"]["bundle_files"][relative] = digest
    dump_yaml(lock, lock_path)


@_SCOPES
def test_withheld_hooks_leave_out_every_hook_config_claude_would_load(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """#6847 Copilot (:651, :292): Claude loads the default hooks/hooks.json beside a
    manifest `hooks` list. Without a hooks grant, neither ships in the native plugin."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    (config,) = [p for p in bundle.rglob("*.json") if "SessionStart" in p.read_text("utf-8")]
    (bundle / "hooks").mkdir(exist_ok=True)
    (bundle / "hooks" / "hooks.json").write_bytes(config.read_bytes())
    (bundle / "extra").mkdir()
    (bundle / "extra" / "start.json").write_bytes(config.read_bytes())
    manifest_path = bundle / ".claude-plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["hooks"] = ["./extra/start.json"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    _rehash(bundle, "hooks/hooks.json", "extra/start.json", ".claude-plugin/plugin.json")
    scope.grant(None)

    result = scope.install(bundle)

    assert result.returncode == 0, _evidence(result)
    plugin = _registered(scope.settings)
    assert plugin is not None, _evidence(result)
    hooked = [p.relative_to(plugin).as_posix() for p in plugin.rglob("*.json")]
    assert not [p for p in hooked if "SessionStart" in (plugin / p).read_text("utf-8")], hooked
    assert "hooks" not in json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())


def test_org_policy_judges_every_same_name_native_server(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6847 Copilot (:249): the root .mcp.json declares an HTTP server and plugin.json
    an inline stdio server of the same name; Claude may start either, while policy judges
    one declaration per name, so an HTTP-only rule would see only HTTP. The install is
    refused, naming the server, and nothing is registered."""
    world = _World(tmp_path / "world", apm_binary_path)
    scope = _Scope(world, "project")
    bundle, _key = world.pack()
    (bundle / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"dup": {"type": "http", "url": "https://mcp.example/x"}}}),
        encoding="utf-8",
    )
    manifest_path = bundle / ".claude-plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["mcpServers"] = {"dup": {"command": f"{_VARIABLE}/scripts/start.sh"}}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    _rehash(bundle, ".mcp.json", ".claude-plugin/plugin.json")
    info = detect_local_bundle(bundle)
    scope.grant(
        local_bundle_approval_key(
            info.package_id,
            str(info.plugin_json.get("version") or ""),
            info.source_dir,
            info.lockfile,
        )
    )
    policy = tmp_path / "org-policy.yml"
    policy.write_text(
        "name: org\nversion: '1.0'\nenforcement: block\nmcp:\n  self_defined: allow\n"
        "  transport:\n    allow: [streamable-http]\n",
        encoding="utf-8",
    )
    world.env["APM_POLICY_SOURCE"] = str(policy)

    result = scope.apm("install", "--target", "claude", str(bundle))

    assert result.returncode != 0, _evidence(result)
    assert "MCP server 'dup' twice" in _text(result), _evidence(result)
    assert not (scope.root / ".agents" / "bundle-plugins").exists(), _evidence(result)
    assert not scope.receipt().exists()


def test_an_unreadable_claude_settings_file_leaves_no_plugin_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6847 Copilot (:547): .claude/settings.json cannot be read (a directory), so the
    install fails; the rollback snapshot is taken before the plugin copy, so no copy,
    catalog or receipt is left behind."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)
    scope.settings.mkdir(parents=True)

    result = scope.install(bundle)

    assert result.returncode != 0, _evidence(result)
    assert not (scope.root / ".agents" / "bundle-plugins").exists(), _evidence(result)
    assert not scope.receipt().exists(), _evidence(result)


@_SCOPES
def test_the_printed_approve_command_grants_a_native_plugin_root_lsp_server(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """#6847 Copilot (handler:216, native:138): the loose guard dropped the plugin-root
    LSP server before the pending record was staged, so 'apm approve <key>' could not
    grant it and every reinstall withheld it. The record names it; approving ships it,
    and a Claude-only install names no loose skip for it."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    manifest_path = bundle / ".claude-plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["lspServers"] = {
        "py": {"command": f"{_VARIABLE}/scripts/start.sh", "extensionToLanguage": {".py": "python"}}
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    _rehash(bundle, ".claude-plugin/plugin.json")
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    scope.grant(None)
    first = scope.install(bundle)
    assert first.returncode == 0, _evidence(first)
    assert "Skipped LSP server" not in _text(first), _evidence(first)

    approved = scope.apm("approve", *scope.flags, key)

    assert approved.returncode == 0, _evidence(approved)
    assert scope.install(bundle).returncode == 0
    plugin = _registered(scope.settings)
    assert plugin is not None
    shipped = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert "py" in shipped.get("lspServers", {}), shipped


def test_the_printed_approve_command_grants_inline_manifest_hooks(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6847 Copilot (native:138): hooks declared inline in plugin.json are withheld
    natively, but the pending record named only hook files and Markdown, so
    'apm approve <key>' could not grant them. The record names them; approving ships them."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    manifest_path = bundle / ".claude-plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hooks_file = bundle / manifest["hooks"].removeprefix("./")
    manifest["hooks"] = json.loads(hooks_file.read_text(encoding="utf-8"))["hooks"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    hooks_file.unlink()
    lock = load_yaml(bundle / "apm.lock.yaml")
    del lock["pack"]["bundle_files"][hooks_file.relative_to(bundle).as_posix()]
    dump_yaml(lock, bundle / "apm.lock.yaml")
    _rehash(bundle, ".claude-plugin/plugin.json")
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    scope.grant(None)
    assert scope.install(bundle).returncode == 0

    approved = scope.apm("approve", key)

    assert approved.returncode == 0, _evidence(approved)
    assert scope.install(bundle).returncode == 0
    plugin = _registered(scope.settings)
    assert plugin is not None
    shipped = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert shipped.get("hooks"), shipped


def _deny_unmanaged(scope: _Scope, tmp_path: Path, directory: str) -> None:
    """An org policy that denies unmanaged files under *directory*, at either scope."""
    policy = tmp_path / "org-policy.yml"
    policy.write_text(
        "name: org\nversion: '1.0'\nenforcement: block\nunmanaged_files:\n"
        f"  action: deny\n  directories: ['{directory}']\n",
        encoding="utf-8",
    )
    if scope.user:  # APM_POLICY_SOURCE does not apply to -g commands
        configured = scope.apm("config", "set", "policy-source", str(policy))
        assert configured.returncode == 0, _evidence(configured)
    else:
        scope.world.env["APM_POLICY_SOURCE"] = str(policy)


@_SCOPES
def test_unmanaged_files_policy_judges_the_native_writes_before_anything_is_written(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """A Claude-only native bundle writes settings, catalog and copy: the deny judges them (#6826)."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    scope.grant(key)
    _deny_unmanaged(scope, tmp_path, ".claude/settings.json")
    before = scope.settings.read_bytes() if scope.settings.exists() else None

    result = scope.apm("install", *scope.flags, "--target", "claude", str(bundle))

    assert result.returncode != 0, _evidence(result)
    assert ".claude/settings.json" in _text(result), _evidence(result)
    assert not (scope.root / ".agents" / "bundle-plugins").exists(), _evidence(result)
    assert (scope.settings.read_bytes() if scope.settings.exists() else None) == before
    assert not scope.receipt().exists()


@_SCOPES
def test_uninstalling_a_native_bundle_retires_its_parked_mcp_record(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """Hooks granted, MCP parked: after uninstall no parked type of the bundle is left (#6826)."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    scope.grant(key, types=("hooks",))
    installed = scope.install(bundle)
    assert installed.returncode == 0, _evidence(installed)
    parked = scope.apm("approve", *scope.flags, "--pending")
    assert key in _text(parked), _evidence(parked)

    removed = scope.apm("uninstall", *scope.flags, str(bundle))

    assert removed.returncode == 0, _evidence(removed)
    assert _registered(scope.settings) is None
    pending = scope.apm("approve", *scope.flags, "--pending")
    assert pending.returncode == 0, _evidence(pending)
    assert key not in _text(pending), _evidence(pending)
    assert f"'{_PLUGIN}'" not in _text(pending), _evidence(pending)


def test_a_redundant_in_root_hook_path_ships_no_hook_without_its_grant(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6826 Copilot (inventory:40, round 2): plugin.json names its hook file as
    ./scripts/../custom.json, which Claude resolves inside the plugin. Without a hooks
    grant the hook config is not shipped and the manifest drops its hooks key."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    manifest_path = bundle / ".claude-plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hooks_file = bundle / manifest["hooks"].removeprefix("./")
    (bundle / "custom.json").write_bytes(hooks_file.read_bytes())
    lock = load_yaml(bundle / "apm.lock.yaml")
    del lock["pack"]["bundle_files"][hooks_file.relative_to(bundle).as_posix()]
    dump_yaml(lock, bundle / "apm.lock.yaml")
    hooks_file.unlink()
    manifest["hooks"] = "./scripts/../custom.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    _rehash(bundle, "custom.json", ".claude-plugin/plugin.json")
    scope.grant(None)

    result = scope.install(bundle)

    assert result.returncode == 0, _evidence(result)
    plugin = _registered(scope.settings)
    assert plugin is not None, _evidence(result)
    assert not (plugin / "custom.json").exists(), _evidence(result)
    assert "hooks" not in json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())


def test_a_same_name_native_server_differing_only_in_args_is_refused(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6826 Copilot (native:342, round 2): plugin.json repeats the bundle's MCP server
    name with the same command and different args. Claude may start either, so the
    install is refused, naming the server, and nothing is registered."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    spec = json.loads((bundle / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"][_SERVER]
    manifest_path = bundle / ".claude-plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["mcpServers"] = {_SERVER: {**spec, "args": [*spec.get("args", []), "--other"]}}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    _rehash(bundle, ".claude-plugin/plugin.json")
    scope.grant(None)

    result = scope.install(bundle)

    assert result.returncode != 0, _evidence(result)
    assert f"MCP server '{_SERVER}' twice" in _text(result), _evidence(result)
    assert not (scope.root / ".agents" / "bundle-plugins").exists(), _evidence(result)


def test_a_malformed_lsp_json_still_registers_the_native_plugin(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6826 Copilot (inventory:70, round 2): `.lsp.json` with `lspServers: null` made
    route detection raise and the install fail; it declares no LSP, so the plugin
    registers."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    (bundle / ".lsp.json").write_text(json.dumps({"lspServers": None}), encoding="utf-8")
    _rehash(bundle, ".lsp.json")
    info = detect_local_bundle(bundle)
    scope.grant(
        local_bundle_approval_key(
            info.package_id,
            str(info.plugin_json.get("version") or ""),
            info.source_dir,
            info.lockfile,
        )
    )

    result = scope.install(bundle)

    assert result.returncode == 0, _evidence(result)
    assert _registered(scope.settings) is not None, _evidence(result)


def test_a_refused_install_keeps_a_pre_existing_bundle_plugins_catalog(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6826 Copilot (native:611, round 2): a user's catalog already at
    .agents/bundle-plugins/.claude-plugin/marketplace.json is refused, never deleted by
    the failed install's rollback."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)
    catalog = scope.root / ".agents" / "bundle-plugins" / ".claude-plugin" / "marketplace.json"
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes(b'{"name": "mine", "plugins": []}\n')

    result = scope.install(bundle)

    assert result.returncode != 0, _evidence(result)
    assert catalog.read_bytes() == b'{"name": "mine", "plugins": []}\n', _evidence(result)
    assert not scope.receipt().exists(), _evidence(result)


@_SCOPES
def test_a_deny_inside_the_plugin_copy_refuses_a_first_native_install(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """The preflight judges each file the copy writes, not the plugin root (#6826 GSPpj)."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, key = scope.world.pack()
    scope.grant(key)
    _deny_unmanaged(scope, tmp_path, f".agents/bundle-plugins/{_PLUGIN}/skills")

    result = scope.apm("install", *scope.flags, "--target", "claude", str(bundle))

    assert result.returncode != 0, _evidence(result)
    assert f".agents/bundle-plugins/{_PLUGIN}/skills/s/SKILL.md" in _text(result), _evidence(result)
    assert not (scope.root / ".agents" / "bundle-plugins").exists(), _evidence(result)
    assert _registered(scope.settings) is None
    assert not scope.receipt().exists()


def test_a_deny_on_a_withheld_file_never_refuses_the_native_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """MCP not granted: .mcp.json is not copied, so a deny on it judges nothing (#6826)."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key, types=("hooks",))
    _deny_unmanaged(scope, tmp_path, f".agents/bundle-plugins/{_PLUGIN}/.mcp.json")

    result = scope.apm("install", "--target", "claude", str(bundle))

    assert result.returncode == 0, _evidence(result)
    plugin = _registered(scope.settings)
    assert plugin is not None, _evidence(result)
    assert not (plugin / ".mcp.json").exists()


# A bundle file changes after the native projection sealed the verified image: the
# projection refuses it (verified bytes only). The bundle lives outside every watched root.
_CHANGED_AFTER_SEAL = """
from pathlib import Path
import apm_cli.utils.sealed_files as _sealed

_seal = _sealed.seal_image


def _seal_then_change(source, *args, **kwargs):
    sealed = _seal(source, *args, **kwargs)
    if str(kwargs.get("key", "")).startswith("native-bundle:"):
        script = Path(source) / "scripts" / "start.sh"
        script.write_bytes(script.read_bytes() + b"# changed after the seal\\n")
    return sealed


_sealed.seal_image = _seal_then_change
"""


def _private_temp(scope: _Scope, tmp_path: Path) -> Path:
    """A temp folder of the scope's own, so a staged projection left behind is visible."""
    temp = tmp_path / "apm-temp"
    temp.mkdir()
    scope.world.env["TMPDIR"] = str(temp)
    return temp


def _refusal_lines(result) -> list[str]:
    return [
        line
        for line in (result.stdout + result.stderr).splitlines()
        if line.startswith("[x] Native plugin")
    ]


class _DriverWorld:
    """The lifecycle driver's view of a project scope: its Law C oracle watches the
    project, HOME and APM_HOME of every command it runs."""

    def __init__(self, scope: _Scope) -> None:
        self.project = scope.root
        self.env = scope.world.env
        self.home = scope.world.home
        self.apm_home = Path(scope.world.env["APM_HOME"])


@pytest.mark.parametrize(
    ("refusal", "named"),
    [
        ("claimed", "is already registered from local bundle"),
        ("unowned", "no local-bundle receipt owns it"),
        ("unverified", "changed after it was verified"),
    ],
)
def test_a_native_refusal_in_a_mixed_target_install_writes_nothing(
    tmp_path: Path, apm_binary_path: Path, refusal: str, named: str
) -> None:
    """#6826 Nu6H (QL ruling A): a refusal the native route raises comes before the loose
    deploy, so a claude+copilot install that refuses leaves every root unchanged (Law C).
    Its --dry-run previews the same refusal, and neither leaves a staged projection."""
    import shutil

    from tests.lifecycle import driver

    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    (scope.root / ".github").mkdir()
    temp = _private_temp(scope, tmp_path)
    bundle, key = scope.world.pack()
    scope.grant(key)
    targets = ("--no-policy", "--target", "claude,copilot")
    alias: tuple[str, ...] = ()
    if refusal == "claimed":  # the plugin is registered from another local bundle
        first = scope.apm("install", *targets, str(bundle))
        assert first.returncode == 0, _evidence(first)
        alias = ("--as", "other")
    elif refusal == "unowned":  # a plugin folder no receipt owns
        foreign = scope.root / ".agents" / "bundle-plugins" / _PLUGIN
        foreign.mkdir(parents=True)
        (foreign / "notes.md").write_text("mine\n", encoding="utf-8")
    # A tamper, not a fault: the change after verification is the refusal's cause.
    preload = _CHANGED_AFTER_SEAL if refusal == "unverified" else None
    # The tamper persists, so the preview runs on a copy of the bundle.
    previewed = shutil.copytree(bundle, tmp_path / "preview" / bundle.name)
    preview = (*alias, "--dry-run", str(previewed if preload else bundle))

    dry = driver.run(_DriverWorld(scope), ("install", *targets, *preview), preload=preload)
    result = driver.run(
        _DriverWorld(scope), ("install", *targets, *alias, str(bundle)), preload=preload
    )

    assert dry.returncode == 1, _evidence(dry)
    assert result.returncode == 1, _evidence(result)
    assert named in " ".join((result.stdout + result.stderr).split()), _evidence(result)
    assert _refusal_lines(dry) == _refusal_lines(result) != [], _evidence(dry)
    assert sorted(temp.glob("apm-bundle-native-*")) == []


@pytest.mark.parametrize("granted", [False, True], ids=["unapproved", "approved"])
def test_a_descriptor_spelled_in_another_case_is_refused_before_any_write(
    tmp_path: Path, apm_binary_path: Path, granted: bool
) -> None:
    """#6826 :607 (trust): the bundle ships its hook file as HOOKS.json while plugin.json
    names ./hooks.json. Every check matches by exact spelling, so the hook was neither
    approved nor withheld, and a case-insensitive volume loads it as hooks.json. The
    case-ambiguous name is refused on every volume, before any write (Law C, driver)."""
    from tests.lifecycle import driver

    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    (bundle / "hooks.json").rename(bundle / "HOOKS.json")
    lock = load_yaml(bundle / "apm.lock.yaml")
    files = lock["pack"]["bundle_files"]
    files["HOOKS.json"] = files.pop("hooks.json")
    dump_yaml(lock, bundle / "apm.lock.yaml")
    if granted:
        scope.grant(key)

    result = driver.run(
        _DriverWorld(scope), ("install", "--no-policy", "--target", "claude", str(bundle))
    )

    assert result.returncode == 1, _evidence(result)
    text = _text(result)
    assert "HOOKS.json differs only in case from hooks.json" in text, _evidence(result)
    assert "nothing was written" in text, _evidence(result)
    assert _registered(scope.settings) is None, _evidence(result)
    assert not scope.receipt().exists(), _evidence(result)


_CATALOG_WRITE_FAILS = """
import apm_cli.native_plugins.layout as _layout


def _full_disk(*_args, **_kwargs):
    raise OSError(28, "No space left on device")


_layout.write_catalog = _full_disk
"""


def test_a_fault_mid_native_publish_converges_on_the_next_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6826 Nu6H (QL ruling B, I7): the disk fills while the native catalog is written,
    after every check passed. The rerun registers the plugin, and the install after it
    changes nothing."""
    from tests.lifecycle import driver, law_c

    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    (scope.root / ".github").mkdir()
    bundle, key = scope.world.pack()
    scope.grant(key)
    world = _DriverWorld(scope)
    install = ("install", "--no-policy", "--target", "claude,copilot", str(bundle))
    failed = driver.run(world, install, preload=_CATALOG_WRITE_FAILS, fault=True)
    assert failed.returncode != 0, _evidence(failed)
    assert "No space left on device" in _text(failed), _evidence(failed)

    rerun = driver.run(world, install)

    assert rerun.returncode == 0, _evidence(rerun)
    plugin = _registered(scope.settings)
    assert plugin is not None, _evidence(rerun)
    assert (plugin / "skills" / "s" / "SKILL.md").is_file()
    roots = law_c.world_roots(world)
    converged = law_c.capture(roots)
    again = driver.run(world, install)
    assert again.returncode == 0, _evidence(again)
    assert law_c.unexempt(converged, law_c.capture(roots), result=again) == []


def test_a_native_dry_run_and_install_leave_no_staged_projection(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The projection is staged before any write: a passing --dry-run (which never
    publishes) and the install that publishes both remove it (#6826, QL condition 2)."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    temp = _private_temp(scope, tmp_path)
    bundle, key = scope.world.pack()
    scope.grant(key)
    args = ("install", "--no-policy", "--target", "claude", str(bundle))

    dry = scope.apm(*args[:-1], "--dry-run", str(bundle))

    assert dry.returncode == 0, _evidence(dry)
    assert _registered(scope.settings) is None
    assert sorted(temp.glob("apm-bundle-native-*")) == []
    installed = scope.apm(*args)
    assert installed.returncode == 0, _evidence(installed)
    assert _registered(scope.settings) is not None
    assert sorted(temp.glob("apm-bundle-native-*")) == []


def _with_bin(bundle: Path) -> str:
    """Add an executable ``bin/tool`` (Claude puts bin/ on PATH); return the new key."""
    (bundle / "bin").mkdir()
    (bundle / "bin" / "tool").write_text("#!/bin/sh\necho tool\n", encoding="utf-8")
    (bundle / "bin" / "tool").chmod(0o755)
    _rehash(bundle, "bin/tool")
    info = detect_local_bundle(bundle)
    return local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )


@_SCOPES
def test_a_native_bundle_ships_bin_only_under_the_binary_grant(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """#6826 GSPrA: bin/ is an executable type like hooks and MCP. Granted hooks and MCP but
    not bin, the plugin registers without bin/ and names the withheld type once."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    key = _with_bin(bundle)
    scope.grant(key, types=("hooks", "mcp"))

    result = scope.install(bundle)

    text = _text(result)
    assert result.returncode == 0, _evidence(result)
    plugin = _registered(scope.settings)
    assert plugin is not None, text
    assert _plugin_hook_commands(plugin) == [f"{_VARIABLE}/scripts/start.sh"]
    assert not (plugin / "bin").exists(), text
    assert text.count("Skipped bundle BIN") == 1, text
    assert key in text, text


@pytest.mark.parametrize(
    "posture",
    [("--trust-bin",), ("--no-trust-bin",), ()],
    ids=["trust-bin", "no-trust-bin", "non-interactive"],
)
def test_a_granted_native_bundle_bin_ships_only_with_this_run_s_consent(
    tmp_path: Path, apm_binary_path: Path, posture: tuple[str, ...]
) -> None:
    """#6826 :171 (req-sc-014): bin granted for this exact bundle still needs this
    invocation's consent, as on the declared route. --trust-bin ships bin/tool,
    executable; --no-trust-bin, and no flag in a run without a terminal (this one),
    withhold it and name the --trust-bin remedy once, never an approve hint."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    key = _with_bin(bundle)
    scope.grant(key, types=("hooks", "mcp", "bin"))

    result = scope.install(bundle, *posture)

    text = _text(result)
    assert result.returncode == 0, _evidence(result)
    plugin = _registered(scope.settings)
    assert plugin is not None, text
    assert _plugin_hook_commands(plugin) == [f"{_VARIABLE}/scripts/start.sh"]
    if posture == ("--trust-bin",):
        assert (plugin / "bin" / "tool").read_text(encoding="utf-8") == "#!/bin/sh\necho tool\n"
        assert os.access(plugin / "bin" / "tool", os.X_OK)
        assert "Skipped bundle BIN" not in text, text
        return
    assert not (plugin / "bin").exists(), text
    assert text.count("Skipped bundle BIN") == 1, text
    assert "not trusted" in text and "apm install --trust-bin <bundle-path>" in text, text
    assert f"apm approve '{key}'" not in text, text


def test_the_printed_approve_command_grants_the_native_bundle_bin(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The withheld-bin line names 'apm approve <key>'; the pending record lists bin, so
    running it and reinstalling ships bin/tool."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    key = _with_bin(bundle)
    scope.grant(None)
    first = scope.install(bundle)
    assert first.returncode == 0, _evidence(first)
    assert f"apm approve '{key}'" in _text(first), _evidence(first)

    approved = scope.apm("approve", key)

    assert approved.returncode == 0, _evidence(approved)
    again = scope.install(bundle, "--trust-bin")  # and this run's consent (req-sc-014)
    assert again.returncode == 0, _evidence(again)
    plugin = _registered(scope.settings)
    assert plugin is not None, _evidence(again)
    assert (plugin / "bin" / "tool").is_file(), _evidence(again)
    assert "Skipped bundle BIN" not in _text(again), _evidence(again)


@pytest.mark.parametrize(
    ("tamper", "named"),
    [
        ("unreadable", "cannot read receipt"),
        ("receipt-fingerprint", "does not match the fingerprint its receipt recorded"),
        ("copy-edit", "does not match the fingerprint its receipt recorded"),
    ],
)
def test_audit_ci_judges_an_unreadable_or_tampered_native_registration(
    tmp_path: Path, apm_binary_path: Path, tamper: str, named: str
) -> None:
    """#6826 (QL): ``apm audit --ci`` never reads an unusable receipt as "no findings",
    and checks each plugin copy against the fingerprint its receipt recorded."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)
    installed = scope.install(bundle)
    assert installed.returncode == 0, _evidence(installed)
    receipt = scope.receipt()
    if tamper == "unreadable":
        receipt.write_text("{not json", encoding="utf-8")
    elif tamper == "receipt-fingerprint":
        data = json.loads(receipt.read_text(encoding="utf-8"))
        for record in data["plugins"].values():
            record["fingerprint"] = "sha256:" + "0" * 64
        receipt.write_text(json.dumps(data), encoding="utf-8")
    else:
        plugin = _registered(scope.settings)
        assert plugin is not None
        (plugin / "skills" / "s" / "SKILL.md").write_text("edited\n", encoding="utf-8")

    audit = scope.apm("audit", "--ci", "--no-policy")

    assert audit.returncode == 1, _evidence(audit)
    assert named in _text(audit), _evidence(audit)


@_SCOPES
def test_a_claude_only_bundle_with_an_ordinary_lsp_server_registers_natively(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """#6826 (handler:296): with no loose target left, an LSP server that does not run
    from the plugin root reached the loose installer, which refused for want of an LSP
    target before the plugin was published. The native plugin now ships it."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    server = {"command": "pyright-langserver", "extensionToLanguage": {".py": "python"}}
    (bundle / ".lsp.json").write_text(json.dumps({"lspServers": {"py": server}}), "utf-8")
    _rehash(bundle, ".lsp.json")
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    scope.grant(key, types=("hooks", "mcp", "lsp"))

    installed = scope.install(bundle)

    assert installed.returncode == 0, _evidence(installed)
    plugin = _registered(scope.settings)
    assert plugin is not None, _evidence(installed)
    shipped = json.loads((plugin / ".lsp.json").read_text(encoding="utf-8"))
    assert "py" in shipped["lspServers"], shipped
