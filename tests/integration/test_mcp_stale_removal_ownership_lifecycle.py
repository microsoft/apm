"""Removing or deselecting an MCP server never deletes an entry the user edited (#4792).

PROMISE: P-INV-I5 -- each command writes only its declared write set (source:
.agents/skills/apm-lifecycle-tests/SKILL.md). Scope record:
https://github.com/microsoft/apm/issues/4792#issuecomment-7660616902

CELL: OP=install (stale: the server leaves apm.yml | deselect: its ``targets:``
drops the runtime) SRC=self-defined http MCP PRIM=mcp SCOPE=project|user
TGT=every MCP target. An entry the user edited after APM wrote it (a header
added, its type changed) is kept byte for byte: a deselect exits 1 and says
"Preserved MCP connection(s)"; a server no longer declared is named "Kept your
edited MCP server" and released, and the install exits 0 (#4864 M1, QL (1)). An unedited entry is removed and the install exits 0. The baseline
is the lock's existing record; the lock format is unchanged.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import tomlkit
import yaml

from apm_cli.factory import ClientFactory
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I5"),
]

URL = "http://127.0.0.1:8000/company"
NAME = "notes"
# Where each target writes the server, relative to the project (p), HOME (h) or
# the platform config root (c: XDG_CONFIG_HOME, LOCALAPPDATA on Windows).
CONFIGS: dict[str, tuple[str, str]] = {
    "antigravity": ("p:.agents/mcp_config.json", "h:.gemini/config/mcp_config.json"),
    "claude": ("p:.mcp.json", "h:.claude.json"),
    "codex": ("p:.codex/config.toml", "h:.codex/config.toml"),
    "copilot": ("p:.mcp.json", "h:.copilot/mcp-config.json"),
    "cursor": ("p:.cursor/mcp.json", "h:.cursor/mcp.json"),
    "devin": ("p:.devin/mcp_config.json", "h:.config/devin/mcp_config.json"),
    "gemini": ("p:.gemini/settings.json", "h:.gemini/settings.json"),
    "hermes": ("h:.hermes/config.yaml", "h:.hermes/config.yaml"),
    # JetBrains has one config under the platform config root (c:); an IDE
    # target never enters apm.yml.
    "intellij": ("c:github-copilot/intellij/mcp.json", "c:github-copilot/intellij/mcp.json"),
    "kiro": ("p:.kiro/settings/mcp.json", "h:.kiro/settings/mcp.json"),
    "opencode": ("p:opencode.json", "h:.config/opencode/opencode.json"),
    "pi": ("p:.pi/mcp.json", "h:.pi/agent/mcp.json"),
    "windsurf": ("h:.codeium/windsurf/mcp_config.json", "h:.codeium/windsurf/mcp_config.json"),
}


def config_path(isolated: IsolatedApmEnvironment, project: Path, target: str, user: bool) -> Path:
    """Where *target* writes its MCP config at project or user scope."""
    where, relative = CONFIGS[target][user].split(":", 1)
    # The platform config root the harness actually hands the CLI, never a guess at its layout.
    config_root = isolated.subprocess_env()[
        "LOCALAPPDATA" if sys.platform == "win32" else "XDG_CONFIG_HOME"
    ]
    roots = {"p": project, "h": isolated.home, "c": Path(config_root)}
    return roots[where] / relative


@dataclass
class _World:
    isolated: IsolatedApmEnvironment
    project: Path
    root: Path
    user_scope: bool
    runner: ApmLifecycleRunner
    target: str
    anchor: str
    env: dict[str, str]

    def config(self) -> Path:
        return config_path(self.isolated, self.project, self.target, self.user_scope)

    def declare(self, servers: list[dict[str, Any]]) -> None:
        manifest = yaml.safe_load((self.root / "apm.yml").read_text(encoding="utf-8"))
        manifest["dependencies"] = {"mcp": servers}
        (self.root / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")

    def install(self) -> CommandResult:
        environment = self.isolated.subprocess_env(
            overrides={"CLAUDE_CONFIG_DIR": "", "CODEX_HOME": str(self.isolated.home / ".codex")}
        )
        environment.update(self.env)
        argv = ("install", "--target", f"{self.target},{self.anchor}", "--no-policy")
        return self.runner.run(
            (*argv, *(("--global",) if self.user_scope else ())),
            cwd=self.project,
            env=environment,
            scenario_id="mcp-stale-removal-ownership",
        )


def _world(tmp_path: Path, apm_binary_path: Path, target: str, user_scope: bool) -> _World:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    project = isolated.work_root / "consumer"
    project.mkdir()
    root = isolated.config_root if user_scope else project
    root.mkdir(parents=True, exist_ok=True)
    anchor = "claude" if target == "codex" else "codex"
    targets = [t for t in (target, anchor) if t not in IDE_TARGETS]
    (root / "apm.yml").write_text(
        yaml.safe_dump({"name": "consumer", "version": "1.0.0", "targets": targets}),
        encoding="utf-8",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    return _World(isolated, project, root, user_scope, runner, target, anchor, {})


def _server(**extra: Any) -> dict[str, Any]:
    return {"name": NAME, "registry": False, "transport": "http", "url": URL, **extra}


def _load(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".toml":
        return tomlkit.parse(text)
    if path.suffix in (".yaml", ".yml"):
        return yaml.safe_load(text)
    return json.loads(text)


def _dump(path: Path, document: Any) -> None:
    if path.suffix == ".toml":
        text = tomlkit.dumps(document)
    elif path.suffix in (".yaml", ".yml"):
        text = yaml.safe_dump(document, sort_keys=False)
    else:
        text = json.dumps(document, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")


def _entries(node: Any) -> Iterator[dict]:
    """Every mapping stored under the server's key, at any depth of the native document."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == NAME and isinstance(value, dict):
                yield value
            yield from _entries(value)
    elif isinstance(node, list):
        for item in node:
            yield from _entries(item)


def _has_server(path: Path) -> bool:
    return path.exists() and any(True for _ in _entries(_load(path)))


def _edit(path: Path, edit: str) -> None:
    """The user's change after APM wrote the entry."""
    document = _load(path)
    (entry,) = list(_entries(document))
    if edit == "header":
        entry["headers"] = {"X-Personal-Token": "mine"}
    else:
        entry["type"] = "http" if entry.get("type") == "sse" else "sse"
    _dump(path, document)


def _retire(world: _World, mode: str) -> None:
    if mode == "stale":
        world.declare([])
    else:
        world.declare([_server(targets=[world.anchor])])


IDE_TARGETS = frozenset({"intellij"})
# Every runtime that writes MCP config, from the client catalog. ``vscode`` is a
# deprecated alias that ``--target`` folds into copilot (#3866); its branch is
# covered by unit cells.
TARGETS = sorted(ClientFactory.supported_clients() - {"vscode"})


@pytest.mark.parametrize("edit", ["header", "type", "unedited"])
@pytest.mark.parametrize("mode", ["stale", "deselect"])
@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
@pytest.mark.parametrize("target", TARGETS)
def test_an_edited_entry_is_preserved_and_an_unedited_one_removed(
    tmp_path: Path, apm_binary_path: Path, target: str, user_scope: bool, mode: str, edit: str
) -> None:
    world = _world(tmp_path, apm_binary_path, target, user_scope)
    world.declare([_server()])
    first = world.install()
    assert first.returncode == 0, first.stdout + first.stderr
    config = world.config()
    assert _has_server(config), (config, first.stdout)
    if edit != "unedited":
        _edit(config, edit)
    before = config.read_bytes()

    _retire(world, mode)
    result = world.install()
    output = " ".join((result.stdout + result.stderr).split())

    if edit == "unedited":
        assert result.returncode == 0, output
        assert not _has_server(config), output
    elif mode == "deselect":
        assert result.returncode == 1, output
        assert f"Preserved MCP connection(s) {NAME}" in output, output
        assert config.read_bytes() == before, output
    else:
        # No longer declared: the proven edit is kept, named, released (#4864 M1, QL (1)).
        assert result.returncode == 0, output
        assert f"Kept your edited MCP server '{NAME}' entry in the {target} config" in output
        assert config.read_bytes() == before, output
        converged = world.install()
        assert converged.returncode == 0, converged.stdout + converged.stderr
        assert config.read_bytes() == before


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
def test_an_env_resolved_windsurf_entry_is_removed_without_a_false_conflict(
    tmp_path: Path, apm_binary_path: Path, user_scope: bool
) -> None:
    """Windsurf stores the resolved value; the comparison must not read that as an edit."""
    world = _world(tmp_path, apm_binary_path, "windsurf", user_scope)
    world.env = {"APM_WS_TOKEN": "resolved-secret"}
    world.declare([_server(headers={"Authorization": "Bearer ${env:APM_WS_TOKEN}"})])
    first = world.install()
    assert first.returncode == 0, first.stdout + first.stderr
    config = world.config()
    assert _has_server(config), first.stdout

    world.env = {}
    world.declare([])
    result = world.install()
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert "Preserved MCP connection" not in output, output
    assert not _has_server(config), output


CONFIGS_OBSOLETE = "github-copilot/intellij/mcp.json"


def _jetbrains_obsolete_config(world: _World) -> Path:
    """The data-root file older APM releases wrote JetBrains servers to."""
    environment = world.isolated.subprocess_env()
    if sys.platform == "darwin":
        return Path(environment["HOME"]) / "Library" / "Application Support" / CONFIGS_OBSOLETE
    return Path(environment["XDG_DATA_HOME"]) / CONFIGS_OBSOLETE


def _seed_edited_legacy_copy(world: _World) -> Path:
    if world.target == "intellij":
        legacy = _jetbrains_obsolete_config(world)
        legacy.parent.mkdir(parents=True, exist_ok=True)
        document = _load(world.config())
        (entry,) = list(_entries(document))
        entry["headers"] = {"X-Personal-Token": "mine"}
        _dump(legacy, document)
        return legacy
    # OpenCode: the file moved to the v2 layout around APM's v1 `mcp.notes` entry.
    config = world.config()
    document = _load(config)
    document["mcp"][NAME]["headers"] = {"X-Personal-Token": "mine"}
    document["mcp"]["servers"] = {}
    _dump(config, document)
    return config


def _drop_by_hand(path: Path) -> None:
    document = _load(path)
    servers = document["servers"] if "servers" in document else document["mcp"]
    servers.pop(NAME)
    _dump(path, document)


@pytest.mark.skipif(sys.platform == "win32", reason="JetBrains has no obsolete config on Windows")
@pytest.mark.parametrize("target", ["intellij", "opencode"])
def test_an_edited_legacy_copy_the_owner_view_hides_is_preserved(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A JetBrains obsolete-file entry or an OpenCode v1 entry in a v2 file is proven on
    its own bytes by the same owner as the canonical entry (#4792 threads T1/T2). Its
    server is no longer declared, so the proven edit is kept, named with its file, and
    released; the next command converges with it untouched (#4864 M1)."""
    world = _world(tmp_path, apm_binary_path, target, False)
    world.declare([_server()])
    assert world.install().returncode == 0
    legacy = _seed_edited_legacy_copy(world)
    edited = legacy.read_bytes()

    world.declare([])
    result = world.install()
    output = result.stdout + result.stderr

    assert result.returncode == 0, output  # converged: a warning (QL (1))
    lines = [line for line in output.splitlines() if "Kept your edited MCP server" in line]
    (line,) = lines
    assert f"{NAME}' entry in the {target} config ({legacy})" in " ".join(output.split()), output
    assert output.isascii() and "mine" not in output, output
    assert legacy.read_bytes() == edited, line
    if world.config() != legacy:
        assert not _has_server(world.config()), output

    environment = world.isolated.subprocess_env(
        overrides={"CLAUDE_CONFIG_DIR": "", "CODEX_HOME": str(world.isolated.home / ".codex")}
    )
    for argv in (
        ("install", "--frozen", "--target", f"{target},{world.anchor}", "--no-policy"),
        ("audit", "--ci"),
    ):
        check = world.runner.run(argv, cwd=world.project, env=environment, scenario_id="x")
        assert check.returncode == 0, check.stdout + check.stderr  # I3: both agree
    assert legacy.read_bytes() == edited
    converged = world.install()
    assert converged.returncode == 0, converged.stdout + converged.stderr
    assert legacy.read_bytes() == edited
    again = world.install()
    assert again.returncode == 0, again.stdout + again.stderr
    assert legacy.read_bytes() == edited


OTHER_URL = "http://127.0.0.1:8000/other"


def _points_at(path: Path, url: str) -> bool:
    return any(url in json.dumps(entry) for entry in _entries(_load(path)))


@pytest.mark.parametrize("edit", ["header", "type", "unedited"])
@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
@pytest.mark.parametrize("target", TARGETS)
def test_a_redeclare_keeps_an_edited_entry_and_updates_an_unedited_one(
    tmp_path: Path, apm_binary_path: Path, target: str, user_scope: bool, edit: str
) -> None:
    """Re-declaring a server compares the entry with APM's last write first (#4792 v3)."""
    world = _world(tmp_path, apm_binary_path, target, user_scope)
    world.declare([_server()])
    first = world.install()
    assert first.returncode == 0, first.stdout + first.stderr
    config = world.config()
    if edit != "unedited":
        _edit(config, edit)
    before = config.read_bytes()

    world.declare([_server(url=OTHER_URL)])
    result = world.install()
    output = " ".join((result.stdout + result.stderr).split())

    if edit == "unedited":
        assert result.returncode == 0, output
        assert _points_at(config, OTHER_URL), output
    else:
        assert result.returncode == 1, output
        assert "Preserved" in output and NAME in output, output
        assert config.read_bytes() == before, output
        assert output.isascii() and "mine" not in output, output


@pytest.mark.parametrize("target", ["intellij", "cursor"])
def test_the_printed_redeclare_remedy_converges(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """The refusal says to reconcile the entry and retry the same command; doing so
    writes APM's new entry, and a repeat changes no bytes (I2, Step 9)."""
    world = _world(tmp_path, apm_binary_path, target, False)
    world.declare([_server()])
    assert world.install().returncode == 0
    config = world.config()
    _edit(config, "header")
    world.declare([_server(url=OTHER_URL)])
    refused = world.install()
    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    assert "retry the same install command" in output, output

    document = _load(config)
    servers = document.get("servers") if "servers" in document else document["mcpServers"]
    servers.pop(NAME)
    _dump(config, document)
    fixed = world.install()

    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    assert _points_at(config, OTHER_URL), fixed.stdout
    settled = config.read_bytes()
    again = world.install()
    assert again.returncode == 0, again.stdout + again.stderr
    assert config.read_bytes() == settled


def test_an_ide_reformat_of_the_jetbrains_config_is_not_an_edit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """JetBrains may rewrite mcp.json (indentation, key order) without changing a
    value APM wrote; a re-declare then updates the entry instead of refusing."""
    world = _world(tmp_path, apm_binary_path, "intellij", False)
    world.declare([_server()])
    assert world.install().returncode == 0
    config = world.config()
    document = json.loads(config.read_text(encoding="utf-8"))
    reordered = {
        key: dict(reversed(list(value.items()))) if isinstance(value, dict) else value
        for key, value in reversed(list(document.items()))
    }
    reordered["servers"] = {
        name: dict(reversed(list(entry.items()))) for name, entry in document["servers"].items()
    }
    config.write_text(json.dumps(reordered, indent=4) + "\n", encoding="utf-8")

    world.declare([_server(url=OTHER_URL)])
    result = world.install()

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert "Preserved" not in output, output
    assert _points_at(config, OTHER_URL), output


@pytest.mark.parametrize("path", ["stale", "deselect", "update-global", "uninstall"])
def test_an_unusable_jetbrains_config_blocks_every_removal_path(
    tmp_path: Path, apm_binary_path: Path, path: str
) -> None:
    """The read-only JetBrains view reads an unusable config as no entries, but no
    removal path takes that as "entries absent": each refuses by name, and the config
    and the lockfile (its claims) keep their bytes (#4792, I7)."""
    world = _world(tmp_path, apm_binary_path, "intellij", path == "update-global")
    environment = world.isolated.subprocess_env(
        overrides={"CLAUDE_CONFIG_DIR": "", "CODEX_HOME": str(world.isolated.home / ".codex")}
    )
    if path == "uninstall":
        package = world.isolated.package_root / "intellij-pkg"
        package.mkdir(parents=True)
        (package / "apm.yml").write_text(
            yaml.safe_dump(
                {"name": "intellij-pkg", "version": "1.0.0", "dependencies": {"mcp": [_server()]}}
            ),
            encoding="utf-8",
        )
        manifest = yaml.safe_load((world.root / "apm.yml").read_text(encoding="utf-8"))
        manifest["dependencies"] = {"apm": [str(package)]}
        (world.root / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
        argv = ("install", "--target", f"intellij,{world.anchor}", "--no-policy")
        first = world.runner.run(
            (*argv, "--trust-transitive-mcp"), cwd=world.project, env=environment, scenario_id="x"
        )
    else:
        world.declare([_server()])
        first = world.install()
    assert first.returncode == 0, first.stdout + first.stderr
    config = world.config()
    config.write_bytes(b'{"servers": {"notes": {"type": "http"},}\n')
    lock = world.root / "apm.lock.yaml"
    before = (config.read_bytes(), lock.read_bytes())

    if path == "uninstall":
        result = world.runner.run(
            ("uninstall", str(package)), cwd=world.project, env=environment, scenario_id="x"
        )
    elif path == "update-global":
        world.declare([])
        result = world.runner.run(
            ("update", "--yes", "--global"), cwd=world.project, env=environment, scenario_id="x"
        )
    else:
        world.declare([] if path == "stale" else [_server(targets=[world.anchor])])
        result = world.install()

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert (config.read_bytes(), lock.read_bytes()) == before, output
    assert len([line for line in output.splitlines() if str(config) in line]) == 1, output
    assert output.isascii(), output
