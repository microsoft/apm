"""``apm install <claude-plugin bundle>`` writes nothing broken (#6823).

A bundle made by ``apm pack --format claude-plugin`` whose MCP server or hook runs
from ``${CLAUDE_PLUGIN_ROOT}`` loads in Claude Code only as a plugin: Claude sets
the variable for a plugin root. ``apm install <bundle>`` takes the local-bundle
route, which registers no plugin; it wrote the server with the variable
unresolved, so it never started. It now skips and names each server or hook
command it cannot resolve, with the one remedy that loads natively today:
declaring the bundle folder in apm.yml (the declared route, the control here).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import zipfile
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
        self.packed = (source, result.stdout + result.stderr)  # the pack's printed output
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
        if (
            "/plugins/" in f"/{rel}"
            or "/bundle-plugins/" in f"/{rel}"  # option B's plugin root (#6823)
            or "apm_modules/" in rel
            or rel.startswith("source/")
        ):
            continue
        if _VARIABLE in path.read_text(encoding="utf-8", errors="replace"):
            hits.append(rel)
    return hits


def _scope_root(world: _World, project: Path | None) -> Path:
    return world.home if project is None else project


def _install(
    world: _World, project: Path | None, bundle: Path, *, declared: bool, loose: bool = False
):
    """Install *bundle* imperatively, or declare it and install (project or user scope);
    *loose* declares it with ``skills: ["*"]``, the declared route's loose opt-out."""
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
            f"dependencies:\n  apm:\n    - {_declared(bundle, project, loose)}\n",
            encoding="utf-8",
        )
        return world.apm(cwd, "install", *scope, "--no-policy")
    return world.apm(cwd, "install", *scope, "--no-policy", "--target", "claude", str(bundle))


def _declared(bundle: Path, project: Path | None, loose: bool) -> str:
    spec = _spec(bundle, project)
    return json.dumps({"path": spec, "skills": ["*"]}) if loose else spec


def _spec(bundle: Path, project: Path | None) -> str:
    """The path a user declares: relative to the project, absolute at user scope."""
    if project is None:
        return str(bundle)
    relative = Path(os.path.relpath(bundle, project)).as_posix()
    return relative if relative.startswith("../") else f"./{relative}"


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


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("root_mcp", [False, True], ids=["apm-yml-mcp", "root-mcp-json"])
def test_a_folder_install_for_claude_writes_nothing_broken_and_its_remedy_loads_natively(
    tmp_path: Path, apm_binary_path: Path, scope: str, root_mcp: bool
) -> None:
    """#6823: `apm install [-g] --target claude <folder>` installs the bundle as a declared
    dependency, a native plugin listed once, so its plugin-root MCP server loads and is never
    written with the variable unresolved."""
    world = _World(tmp_path / "world", apm_binary_path)
    # root_mcp: the server only in the source's root .mcp.json, with no transport key.
    bundle = world.pack(hooked=True, root_mcp=root_mcp)
    project = None if scope == "user" else world.project("consumer")
    root = _scope_root(world, project)
    flags = ["-g"] if project is None else []
    cwd = world.work if project is None else project

    result = world.apm(cwd, "install", *flags, "--no-policy", "--target", "claude", str(bundle))

    assert result.returncode == 0, _evidence(result)
    said = result.stdout + result.stderr
    assert "Skipped MCP server 'pack-mcp'" not in said, _evidence(result)
    assert "not currently set" not in said, _evidence(result)
    assert _unresolved(root) == [], _evidence(result)
    assert len(_enabled(root / ".claude" / "settings.json")) == 1, _evidence(result)
    plugin = root / ".agents" / "plugins" / _PLUGIN
    assert (plugin / "skills" / "s" / "SKILL.md").is_file(), _evidence(result)
    assert (plugin / "hooks.json").is_file(), _evidence(result)
    servers = json.loads((plugin / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers["pack-mcp"]["args"] == [f"{_VARIABLE}/skills/s/server.js"], servers
    assert (plugin / "skills" / "s" / "server.js").is_file(), _evidence(result)
    listed = world.apm(cwd, "list", *flags)
    assert listed.returncode == 0, _evidence(listed)
    assert _PLUGIN in listed.stdout, _evidence(listed)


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
    # D6 = B: a project bundle with a root plugin.json loads natively on the declared
    # route; its loose leg is the same bundle declared with skills: ["*"].
    loose = not (hooked or project is None)

    result = _install(world, project, bundle, declared=True, loose=loose)

    assert result.returncode == 0, _evidence(result)
    said = result.stdout + result.stderr
    if not loose:  # native: Claude reads the server from the plugin root
        # #7152: at user scope the hook-less bundle's sealed root plugin.json admits it.
        plugin_mcp = root / ".agents" / "plugins" / _PLUGIN / ".mcp.json"
        assert "pack-mcp" in json.loads(plugin_mcp.read_text(encoding="utf-8"))["mcpServers"]
        assert "Parked native plugin" not in said, _evidence(result)
    else:  # loose: written to the project config, variable rewritten
        # The skills: ["*"] spec took the loose route: nothing registered or copied.
        assert _enabled(root / ".claude" / "settings.json") == [], _evidence(result)
        assert not (root / ".agents" / "plugins").exists(), _evidence(result)
        servers = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
        assert "pack-mcp" in servers, _evidence(result)
        assert _VARIABLE not in json.dumps(servers["pack-mcp"]), servers


_SKIPPED_SECRET = "s3cr3t-VALUE-0123456789"


def _archive_with_hook(world: _World, skipped: str) -> Path:
    """A packed archive whose hooks.json also runs *skipped* (apm pack refuses it)."""
    import hashlib

    packed = world.pack(hooked=True, script_hook=True, archive=True)
    staged = world.work / "edited"
    with zipfile.ZipFile(packed) as bundled:
        bundled.extractall(staged)
    (hooks_file,) = staged.rglob("hooks.json")
    hooks = json.loads(hooks_file.read_text(encoding="utf-8"))
    entry = next(iter(hooks["hooks"].values()))[0]
    entry["hooks"].append({"type": "command", "command": skipped})
    hooks_file.write_text(json.dumps(hooks), encoding="utf-8")
    bundle = hooks_file.parent
    lock = yaml.safe_load((bundle / "apm.lock.yaml").read_text(encoding="utf-8"))
    digest = hashlib.sha256(hooks_file.read_bytes()).hexdigest()
    lock["pack"]["bundle_files"]["hooks.json"] = digest
    (bundle / "apm.lock.yaml").write_text(yaml.safe_dump(lock), encoding="utf-8")
    archive = world.work / "edited.zip"
    with zipfile.ZipFile(archive, "w") as out:
        for path in sorted(staged.rglob("*")):
            if path.is_file():
                out.write(path, path.relative_to(staged).as_posix())
    return archive


@pytest.mark.parametrize(
    ("skipped", "token_env"),
    [
        (f"{_VARIABLE}/bin/absent.sh", False),
        (f"{_VARIABLE}/bin/absent.sh --token {_SKIPPED_SECRET}", False),
        # The token from an env var: as a reference the run expands, and as the
        # expanded value written into the command (#6868 FYebK, QL).
        (f"{_VARIABLE}/bin/absent.sh --token ${{GITHUB_APM_PAT}}", True),
        (f"{_VARIABLE}/bin/absent.sh {_SKIPPED_SECRET}", True),
    ],
    ids=["identity", "literal-credential", "env-reference", "env-value"],
)
def test_an_archive_hook_the_route_cannot_rewrite_is_skipped_and_named(
    tmp_path: Path, apm_binary_path: Path, skipped: str, token_env: bool
) -> None:
    """A hook command whose plugin-root script the bundle does not ship cannot be rewritten
    loose; the plugin installs declared and loads natively, as the author wrote it, and nothing
    loose carries ${CLAUDE_PLUGIN_ROOT}. apm pack refuses such a hook, so the archive is edited.
    Whatever names the hook, its command never prints a credential, so none reaches the
    terminal or a CI log (#6868 FYebK): asserted by value."""
    world = _World(tmp_path / "world", apm_binary_path)
    archive = _archive_with_hook(world, skipped)
    project = world.project("consumer")
    if token_env:
        world.env["GITHUB_APM_PAT"] = _SKIPPED_SECRET

    result = world.apm(project, "install", "--no-policy", "--target", "claude", str(archive))

    assert result.returncode == 0, _evidence(result)
    said = result.stdout + result.stderr
    assert len(_enabled(project / ".claude" / "settings.json")) == 1, _evidence(result)
    assert _SKIPPED_SECRET not in said, _evidence(result)
    settings = (project / ".claude" / "settings.json").read_text(encoding="utf-8")
    assert _VARIABLE not in settings, settings
    plugin_hooks = (project / ".agents" / "plugins" / _PLUGIN / "hooks.json").read_text()
    assert f"{_VARIABLE}/scripts/start.sh" in plugin_hooks, plugin_hooks
    assert f"{_VARIABLE}/bin/absent.sh" in plugin_hooks, plugin_hooks


@pytest.mark.parametrize(
    ("skipped", "token_env"),
    [
        (f"{_VARIABLE}/bin/absent.sh --token {_SKIPPED_SECRET}", False),
        (f"{_VARIABLE}/bin/absent.sh {_SKIPPED_SECRET}", True),
    ],
    ids=["literal-credential", "env-value"],
)
def test_a_target_without_the_native_route_names_the_skipped_hook_without_its_credential(
    tmp_path: Path, apm_binary_path: Path, skipped: str, token_env: bool
) -> None:
    """#6872 (trio composition): --target claude now loads the plugin natively, so
    the skip line prints only for a target without that route. There, the hook is
    skipped and named by event and config, and its command prints through the hook
    display owner: the credential never reaches the terminal (asserted by value)."""
    world = _World(tmp_path / "world", apm_binary_path)
    archive = _archive_with_hook(world, skipped)
    project = world.project("consumer")
    (project / ".cursor").mkdir()
    if token_env:
        world.env["GITHUB_APM_PAT"] = _SKIPPED_SECRET

    result = world.apm(project, "install", "--no-policy", "--target", "cursor", str(archive))

    assert result.returncode == 0, _evidence(result)
    said = result.stdout + result.stderr
    named = [line for line in said.splitlines() if "Skipped hook command" in line]
    assert len(named) == 1 and "in hooks.json)" in named[0], _evidence(result)
    assert _SKIPPED_SECRET not in said, _evidence(result)
    assert _unresolved(project) == [], _evidence(result)


def _ship(bundle: Path, relative: str, text: str) -> None:
    """Write *relative* into the packed folder *bundle* as a verified file: its digest goes
    into ``pack.bundle_files``, so the bundle's own integrity check admits it."""
    lock_path = bundle / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    files = lock["pack"]["bundle_files"]
    probe = next(iter(files))
    assert files[probe] == hashlib.sha256((bundle / probe).read_bytes()).hexdigest(), probe
    path = bundle / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    files[relative] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")


def _tree(*roots: Path) -> dict[str, bytes | None]:
    """Every path under *roots*, with file bytes: the byte-identical oracle."""
    found: dict[str, bytes | None] = {}
    for root in roots:
        for path in sorted(root.rglob("*")) if root.exists() else ():
            found[str(path)] = path.read_bytes() if path.is_file() else None
    return found


@pytest.mark.parametrize("shape", ["monitors-root", "escaping-agents-path"])
def test_a_bundle_admission_refuses_is_refused_and_writes_nothing(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """#6826 :646/:108/:668: a bundle registered natively passes the declared route's
    admission verdict. A monitors/ root (auto-run commands) or a component path outside
    the plugin refuses the install before any write, naming why."""
    world = _World(tmp_path / "world", apm_binary_path)
    bundle = world.pack(hooked=True)
    if shape == "monitors-root":
        _ship(bundle, "monitors/watch.sh", "#!/bin/sh\necho watching\n")
        why = "monitors"
    else:
        manifest = json.loads((bundle / ".claude-plugin" / "plugin.json").read_text("utf-8"))
        _ship(bundle, ".claude-plugin/plugin.json", json.dumps({**manifest, "agents": "../x"}))
        why = "points outside the plugin"
    project = world.project("consumer")
    before = _tree(project, world.home / ".claude", world.home / ".agents")

    result = world.apm(project, "install", "--no-policy", "--target", "claude", str(bundle))

    said = result.stdout + result.stderr
    assert result.returncode != 0, _evidence(result)
    assert why in said and "nothing was written" in said, _evidence(result)
    # QL 18:33: the remedy is actionable on the route taken; a bundle has no dependency.
    assert "reinstall with --target listing your harnesses without claude" in said, said
    assert "this dependency's targets" not in said, _evidence(result)
    assert "Registered native plugin" not in said, _evidence(result)
    assert _tree(project, world.home / ".claude", world.home / ".agents") == before


def test_a_bundle_canvas_extension_is_withheld_without_the_canvas_grant(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6826 :665: with the executables gate on, nothing executable in a native bundle ships
    unapproved, canvas extension included. Held at its first install, the bundle takes
    1.0.0's local-bundle route (#7186) and prints its exact-content key; that key, once
    approved, loads the plugin whole on the next bundle install."""
    world = _World(tmp_path / "world", apm_binary_path)
    bundle = world.pack(hooked=True)
    _ship(bundle, "extensions/panel/extension.mjs", "export default {}\n")
    project = world.project("consumer")
    (project / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\nexecutables:\n  allow: {}\n",
        encoding="utf-8",
    )

    result = world.apm(project, "install", "--no-policy", "--target", "claude", str(bundle))

    said = result.stdout + result.stderr
    assert result.returncode == 0, _evidence(result)
    # Held at its first install (#7186 rule (e)): 1.0.0's local-bundle route, which
    # prints the exact-content key; nothing native is parked or registered.
    (key,) = re.findall(r"apm approve '([^']+)'", said)
    assert key.startswith(f"{_PLUGIN}#1.0.0@sha256:"), _evidence(result)
    assert not (project / ".agents" / "plugins" / _PLUGIN).exists(), _evidence(result)
    # Only the package image under apm_modules holds it; nothing is deployed from it.
    deployed = [p for p in project.rglob("extension.mjs") if "apm_modules" not in p.parts]
    assert deployed == [], _evidence(result)

    # The printed key names the canvas extension with the bundle's other executables;
    # approved, the next bundle install loads the plugin whole, extension included.
    pending = world.apm(project, "approve", "--pending")
    assert "canvas" in " ".join(pending.stdout.split()), _evidence(pending)
    assert world.apm(project, "approve", key).returncode == 0
    loaded = world.apm(project, "install", "--no-policy", "--target", "claude", str(bundle))
    assert loaded.returncode == 0, _evidence(loaded)
    deployed = [p for p in project.rglob("extension.mjs") if "apm_modules" not in p.parts]
    assert deployed == [
        project / ".agents" / "plugins" / _PLUGIN / "extensions/panel/extension.mjs"
    ]
