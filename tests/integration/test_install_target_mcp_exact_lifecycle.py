"""APMLifecycle: an explicit ``--target`` list is exact for MCP configuration (#7278).

PROMISE: install.md "Explicit MCP target lists are exact" -- ``apm install
--target X`` writes MCP configuration only for the listed harnesses the project
declares (``targets:``): every other target's MCP configuration stays
byte-for-byte unchanged, for a declared local bundle's server and a regular
dependency's alike. A listed harness outside ``targets:`` gets none (a personal
harness never gets a server in a shared file, #6608); one [i] line names it with
``apm targets add <name>``, which makes it a team harness the next install
configures. LSP keeps the team projection, as on main: a personal list's LSP
servers land where a plain install puts them.
CELL: OP=install SRC={local-bundle, local package} PRIM=mcp,lsp SCOPE=project
      TGT={each MCP-capable KNOWN_TARGETS harness outside the team, a mixed list,
      a team harness, none}
OWNER: install/overlay_services.py ``mcp_service_decision`` (the MCP write gets the
stated targets that are the team's; LSP keeps ``team_service_decision``).

Red on main bb21d378: ``--target codex`` (or any harness outside ``targets:``)
writes the server into ``.mcp.json`` for Claude Code and Copilot CLI.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from apm_cli.core.target_catalog import get_target_capability
from apm_cli.factory import ClientFactory
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]

_TEAM = ("claude", "copilot")
_SERVER = {"bundle": "nb-hooked-mcp", "package": "pkg-mcp"}
_VAR = "${CLAUDE_PLUGIN_ROOT}"
_USER_MCP = {"mcpServers": {"mine": {"command": "mine-server", "args": ["--x"]}}}
# Every MCP-capable harness the project does not declare, experimental ones aside.
_PERSONAL = tuple(
    name
    for name in sorted(KNOWN_TARGETS)
    if name in ClientFactory.supported_clients()
    and name not in _TEAM
    and not get_target_capability(name).experimental_flag
)
_HINT = re.compile(r"run '(apm targets add [^']+)'")
# Policy on for every cell: a block-mode org policy whose one rule matches nothing here.
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_LSP_SERVER = {
    "name": "root-lsp",
    "command": "apm-lifecycle-inert-server",
    "args": ["--stdio"],
    "extensionToLanguage": {".fixture": "fixture"},
}


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _write(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")
    if mode is not None:
        path.chmod(mode)


class _World:
    """A git project declaring ``targets: [claude, copilot]`` and one local dependency
    that ships an MCP server: a packed hooked bundle or a plain package."""

    def __init__(self, tmp_path: Path, binary: Path, source: str, *, sse: bool = False) -> None:
        self.sse = sse
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.env = self.isolated.subprocess_env()
        self.env["APM_NON_INTERACTIVE"] = "1"
        policy = self.isolated.work_root / "org-policy.yml"
        _write(policy, _POLICY)
        self.env["APM_POLICY_SOURCE"] = str(policy)
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
        self.server = _SERVER[source]
        work = self.isolated.work_root
        dep = self._bundle(work) if source == "bundle" else self._package(work)
        self.project = work / "project"
        _write(
            self.project / "apm.yml",
            yaml.safe_dump(
                {
                    "name": "c",
                    "version": "1.0.0",
                    "targets": list(_TEAM),
                    "dependencies": {"apm": [os.path.relpath(dep, self.project)]},
                }
            ),
        )
        _write(self.project / ".mcp.json", json.dumps(_USER_MCP, indent=2) + "\n")
        _write(self.project / ".claude" / "settings.json", "{}\n")
        _write(self.project / ".github" / "copilot" / "settings.json", "{}\n")
        for args in (("init", "-q"), ("add", "-A")):
            subprocess.run(["git", *args], cwd=self.project, env=self.env, check=True)
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "seed"],
            cwd=self.project,
            env=self.env,
            check=True,
        )

    def _bundle(self, work: Path) -> Path:
        src = work / "nb-hooked"
        _write(src / ".apm/skills/s/SKILL.md", "---\nname: s\ndescription: s\n---\nS.\n")
        _write(src / ".apm/skills/s/server.js", "// server\n")
        _write(src / "scripts/start.sh", "#!/bin/sh\necho hi\n", 0o755)
        hook = {"type": "command", "command": f"{_VAR}/scripts/start.sh"}
        _write(
            src / ".apm/hooks/start.json",
            json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}),
        )
        server = {
            "name": self.server,
            "registry": False,
            "transport": "stdio",
            "command": "node",
            "args": [f"{_VAR}/skills/s/server.js"],
        }
        if self.sse:  # a remote SSE server, which Codex CLI cannot run
            server = {
                "name": self.server,
                "registry": False,
                "transport": "sse",
                "url": "https://mcp.example.invalid/sse",
            }
        _write(
            src / "apm.yml",
            "name: nb-hooked\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
            f"dependencies:\n  apm: []\n  mcp:\n    - {json.dumps(server)}\n",
        )
        packed = self.apm_in(src, "pack", "--format", "claude-plugin", "-o", str(src / "dist"))
        assert packed.returncode == 0, _evidence(packed)
        (bundle,) = sorted((src / "dist").iterdir())
        return bundle

    def _package(self, work: Path) -> Path:
        src = work / "pkg"
        self.package_root = src
        _write(src / ".apm/skills/s/SKILL.md", "---\nname: s\ndescription: s\n---\nS.\n")
        server = {
            "name": self.server,
            "registry": False,
            "transport": "stdio",
            "command": "node",
            "args": ["server.js"],
        }
        _write(
            src / "apm.yml",
            f"name: pkg\nversion: 1.0.0\ndependencies:\n  apm: []\n  mcp:\n"
            f"    - {json.dumps(server)}\n",
        )
        return src

    def apm_in(self, cwd: Path, *args: str) -> CommandResult:
        return self.runner.run(args, cwd=cwd, env=self.env, scenario_id=" ".join(args))

    def apm(self, *args: str) -> CommandResult:
        result = self.apm_in(self.project, *args)
        assert result.returncode == 0, _evidence(result)
        output = result.stdout + result.stderr
        assert output.isascii(), _evidence(result)
        if args[0] == "install":
            assert "enforcement=block" in output, _evidence(result)
        return result

    def declare_lsp(self) -> None:
        """The project declares a trusted root LSP server (no package needs approving)."""
        manifest = self.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["dependencies"]["lsp"] = [_LSP_SERVER]
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    def files(self) -> dict[str, str]:
        """relpath -> sha256 of every file under the project and HOME, stores aside."""
        found: dict[str, str] = {}
        for base, prefix in ((self.project, ""), (self.isolated.home, "~/")):
            for path in sorted(base.rglob("*")):
                rel = path.relative_to(base).as_posix()
                if rel.split("/")[0] in {".git", "apm_modules", ".apm", "Library", ".cache"}:
                    continue
                if path.is_file() and not path.is_symlink():
                    found[prefix + rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        return found

    def naming_server(self) -> list[str]:
        """Files outside APM's stores and the lockfile that name the server."""
        named = []
        for rel in self.files():
            base = self.isolated.home if rel.startswith("~/") else self.project
            path = base / rel.removeprefix("~/")
            if rel != "apm.lock.yaml" and self.server in path.read_text("utf-8", "replace"):
                named.append(rel)
        return named

    def lock(self) -> dict:
        return yaml.safe_load((self.project / "apm.lock.yaml").read_text(encoding="utf-8"))


def _named_once(result: CommandResult, names: str) -> None:
    lines = [
        line
        for line in (result.stdout + result.stderr).splitlines()
        if "MCP servers go only to the project's targets" in line
    ]
    assert len(lines) == 1, _evidence(result)
    assert f"; {names} " in lines[0] and f"apm targets add {names.replace(', ', ' ')}" in lines[0]


@pytest.mark.parametrize("source", ["bundle", "package"])
@pytest.mark.parametrize("target", _PERSONAL)
def test_a_target_outside_the_project_targets_writes_no_mcp_configuration(
    tmp_path: Path, apm_binary_path: Path, target: str, source: str
) -> None:
    world = _World(tmp_path, apm_binary_path, source)
    mcp_before = (world.project / ".mcp.json").read_bytes()

    result = world.apm("install", "--target", target)

    assert (world.project / ".mcp.json").read_bytes() == mcp_before, _evidence(result)
    assert world.naming_server() == [], _evidence(result)
    assert not (world.lock().get("mcp_target_servers") or {}), _evidence(result)
    _named_once(result, target)

    # I5 on a converged project: no file changes or goes (the harness's own personal
    # copies may come back), nothing new names the server, the lockfile is unchanged.
    world.apm("install")
    before, lock = world.files(), (world.project / "apm.lock.yaml").read_bytes()
    named = world.naming_server()
    again = world.apm("install", "--target", target)
    after = world.files()
    assert {rel: after.get(rel) for rel in before} == before, _evidence(again)
    assert world.naming_server() == named, _evidence(again)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock, _evidence(again)
    _named_once(again, target)


@pytest.mark.parametrize("source", ["bundle", "package"])
def test_a_mixed_target_list_writes_mcp_configuration_for_its_team_harnesses_only(
    tmp_path: Path, apm_binary_path: Path, source: str
) -> None:
    world = _World(tmp_path, apm_binary_path, source)

    result = world.apm("install", "--target", "claude,codex")

    assert not (world.project / ".codex" / "config.toml").exists(), _evidence(result)
    servers = world.lock().get("mcp_target_servers") or {}
    assert set(servers) <= {"claude"}, servers
    if source == "package":  # a bundle's server rides its native plugin for claude
        assert servers == {"claude": [world.server]}, servers
        mcp = json.loads((world.project / ".mcp.json").read_text(encoding="utf-8"))
        assert set(mcp["mcpServers"]) == {"mine", world.server}, mcp
    _named_once(result, "codex")


def test_the_printed_hint_makes_the_harness_a_team_one_the_next_install_configures(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "package")
    first = world.apm("install", "--target", "codex")
    (hint,) = _HINT.findall(first.stdout + first.stderr)
    mcp_before = (world.project / ".mcp.json").read_bytes()

    added = world.apm(*hint.split()[1:])  # the hint as printed
    result = world.apm("install", "--target", "codex")

    assert "codex" in yaml.safe_load((world.project / "apm.yml").read_text("utf-8"))["targets"]
    config = (world.project / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert f"[mcp_servers.{world.server}]" in config, _evidence(result)
    assert (world.project / ".mcp.json").read_bytes() == mcp_before, _evidence(added)
    assert world.lock()["mcp_target_servers"] == {"codex": [world.server]}
    assert "MCP servers go only" not in result.stdout + result.stderr


@pytest.mark.parametrize("target", _TEAM)
def test_a_team_target_writes_mcp_configuration_for_itself_only(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = _World(tmp_path, apm_binary_path, "package")

    result = world.apm("install", "--target", target)

    assert world.lock()["mcp_target_servers"] == {target: [world.server]}, _evidence(result)
    assert "MCP servers go only" not in result.stdout + result.stderr


@pytest.mark.parametrize("source", ["bundle", "package"])
def test_without_target_the_team_targets_get_the_server_as_before(
    tmp_path: Path, apm_binary_path: Path, source: str
) -> None:
    """Control: no --target is unchanged (the team's harnesses get the server)."""
    world = _World(tmp_path, apm_binary_path, source)

    result = world.apm("install")

    assert "MCP servers go only" not in result.stdout + result.stderr
    if source == "package":
        assert world.lock()["mcp_target_servers"] == {t: [world.server] for t in _TEAM}
        mcp = json.loads((world.project / ".mcp.json").read_text(encoding="utf-8"))
        assert set(mcp["mcpServers"]) == {"mine", world.server}, mcp
    else:  # the bundle loads natively for both team harnesses, its server with it
        assert not (world.lock().get("mcp_target_servers") or {}), _evidence(result)
        assert (world.project / ".agents/plugins/nb-hooked/.mcp.json").is_file()


def _lsp_state(world: _World) -> dict:
    """The LSP outcome: every LSP config file's bytes and the lockfile's LSP rows."""
    files = {
        rel: digest
        for rel, digest in world.files().items()
        if "lsp" in rel.lower() or rel.endswith("opencode.json")
    }
    lock = world.lock()
    return {"files": files, **{k: lock.get(k) for k in ("lsp_servers", "lsp_target_servers")}}


def test_an_lsp_server_with_a_personal_target_lands_as_a_plain_install_puts_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """LSP control (#7278 is MCP only): with team targets claude and copilot and a
    trusted LSP server, ``--target codex`` writes the LSP config a plain ``apm install``
    writes, byte for byte, with the same lockfile LSP rows, as on main; the [i] line
    names codex for its skipped MCP server."""
    plain = _World(tmp_path / "plain", apm_binary_path, "package")
    plain.declare_lsp()
    plain.apm("install")
    world = _World(tmp_path / "listed", apm_binary_path, "package")
    world.declare_lsp()

    result = world.apm("install", "--target", "codex")

    assert _lsp_state(world) == _lsp_state(plain), _evidence(result)
    assert _lsp_state(world)["files"], _evidence(result)
    assert (world.project / ".github" / "lsp.json").is_file(), _evidence(result)
    _named_once(result, "codex")


def test_codex_skips_a_bundle_server_it_cannot_run_with_one_warning(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Codex as a team target: the bundle ships a remote SSE server, which Codex CLI
    cannot run, so it is skipped with one [!] line and no Codex config names it; Claude
    Code's .mcp.json is not touched."""
    world = _World(tmp_path, apm_binary_path, "bundle", sse=True)
    world.apm("targets", "add", "codex")
    mcp_before = (world.project / ".mcp.json").read_bytes()

    result = world.apm("install", "--target", "codex")

    output = result.stdout + result.stderr
    warnings = [line for line in output.splitlines() if "[!]" in line and world.server in line]
    assert len(warnings) == 1, _evidence(result)
    config = world.project / ".codex" / "config.toml"
    assert not config.exists() or world.server not in config.read_text("utf-8"), _evidence(result)
    assert (world.project / ".mcp.json").read_bytes() == mcp_before, _evidence(result)
    assert "MCP servers go only" not in output, _evidence(result)


def test_list_json_still_flags_the_personal_harness_copies(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6608 control: after a personal ``--target codex`` install, ``apm list --format
    json`` still marks codex's copies personal, as before this fix."""
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    world = _World(tmp_path, apm_binary_path, "package")
    # A developer's clone, never CI (which deploys the team only): no runner marker.
    for name in CI_ENV_VARS:
        world.env.pop(name, None)
    world.apm("install", "--target", "codex")

    listed = world.apm("list", "--format", "json")

    payload = json.loads(listed.stdout)
    mine = [item for item in payload["items"] if "personal" in item]
    assert mine, listed.stdout
    assert all(item["personal"] is True for item in mine), listed.stdout
    assert payload["summary"]["copies"]["personal"] >= 1, payload["summary"]


def test_a_personal_install_after_a_server_edit_keeps_the_lock_at_what_was_deployed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I1/I3 (Copilot thread overlay_services:74): the package's server changes (v1 ->
    v2), then ``--target codex`` writes no MCP config, so the lock's baseline stays at
    the deployed v1 (lock == deployed). audit --ci and --frozen agree: both name the
    unapplied edit and write nothing. The printed remedy, a full install, writes v2 to
    both; then audit and --frozen are clean and a repeat changes no byte."""
    world = _World(tmp_path, apm_binary_path, "package")
    world.apm("install")
    manifest = world.package_root / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("server.js", "server-v2.js"),
        encoding="utf-8",
    )

    world.apm("install", "--target", "codex")

    recorded = json.dumps(world.lock().get("mcp_configs", {}).get(world.server))
    deployed = (world.project / ".mcp.json").read_text(encoding="utf-8")
    assert "server-v2.js" not in recorded and "server.js" in recorded, recorded
    assert "server-v2.js" not in deployed and "server.js" in deployed, deployed
    audit = world.apm_in(world.project, "audit", "--ci")
    before = world.files()
    frozen = world.apm_in(world.project, "install", "--frozen")
    assert audit.returncode == 1, _evidence(audit)
    assert f"{world.server}: config differs from lockfile baseline" in audit.stderr
    assert frozen.returncode == 1, _evidence(frozen)
    assert f"'{world.server}' config differs from apm.lock.yaml" in frozen.stdout + frozen.stderr
    assert world.files() == before, _evidence(frozen)

    world.apm("install")

    recorded = json.dumps(world.lock().get("mcp_configs", {}).get(world.server))
    deployed = (world.project / ".mcp.json").read_text(encoding="utf-8")
    assert "server-v2.js" in recorded and "server-v2.js" in deployed, (recorded, deployed)
    audit = world.apm_in(world.project, "audit", "--ci")
    assert audit.returncode == 0, _evidence(audit)
    before, lock = world.files(), (world.project / "apm.lock.yaml").read_bytes()
    world.apm("install", "--frozen")
    repeat = world.apm("install")
    assert world.files() == before, _evidence(repeat)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock, _evidence(repeat)


def _without_targets(world: _World) -> None:
    """The project declares no ``targets:``; its team is inferred from .claude and .github."""
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    del data["targets"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_a_personal_mcp_entry_replacement_keeps_the_lock_at_what_was_deployed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I1/I3 (Copilot thread mcp/integration.py:601): under an inferred team,
    ``install --mcp s --force --target codex`` replaces a server's command but writes
    no MCP config, so the lock's baseline stays at the deployed v1. audit --ci and
    --frozen agree on the unapplied edit; the printed full install converges."""
    world = _World(tmp_path, apm_binary_path, "package")
    _without_targets(world)
    world.apm("install")
    world.apm("install", "--mcp", "s", "--", "node", "v1.js")
    assert "v1.js" in (world.project / ".mcp.json").read_text(encoding="utf-8")

    world.apm("install", "--mcp", "s", "--force", "--target", "codex", "--", "node", "v2.js")

    recorded = json.dumps(world.lock().get("mcp_configs", {}).get("s"))
    deployed = (world.project / ".mcp.json").read_text(encoding="utf-8")
    assert "v2.js" not in recorded and "v1.js" in recorded, recorded
    assert "v2.js" not in deployed and "v1.js" in deployed, deployed
    assert not [rel for rel in world.files() if rel.startswith("~/.codex/")]
    audit = world.apm_in(world.project, "audit", "--ci")
    before = world.files()
    frozen = world.apm_in(world.project, "install", "--frozen")
    assert audit.returncode == 1, _evidence(audit)
    assert "s: config differs from lockfile baseline" in audit.stderr, _evidence(audit)
    assert frozen.returncode == 1, _evidence(frozen)
    assert "'s' config differs from apm.lock.yaml" in frozen.stdout + frozen.stderr
    assert world.files() == before, _evidence(frozen)

    world.apm("install")

    recorded = json.dumps(world.lock().get("mcp_configs", {}).get("s"))
    deployed = (world.project / ".mcp.json").read_text(encoding="utf-8")
    assert "v2.js" in recorded and "v2.js" in deployed, (recorded, deployed)
    audit = world.apm_in(world.project, "audit", "--ci")
    assert audit.returncode == 0, _evidence(audit)
    before, lock = world.files(), (world.project / "apm.lock.yaml").read_bytes()
    world.apm("install", "--frozen")
    repeat = world.apm("install")
    assert world.files() == before, _evidence(repeat)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock, _evidence(repeat)


def test_a_declared_team_still_refuses_an_mcp_entry_outside_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: with ``targets: [claude, copilot]`` declared, the same replacement with
    ``--target codex`` is refused before any write, as before."""
    world = _World(tmp_path, apm_binary_path, "package")
    world.apm("install", "--mcp", "s", "--", "node", "v1.js")
    before = world.files()

    refused = world.apm_in(
        world.project,
        "install",
        "--mcp",
        "s",
        "--force",
        "--target",
        "codex",
        "--",
        "node",
        "v2.js",
    )

    assert refused.returncode != 0, _evidence(refused)
    assert (refused.stdout + refused.stderr).isascii(), _evidence(refused)
    assert world.files() == before, _evidence(refused)


def test_a_personal_install_keeps_a_legacy_lock_without_mcp_ownership_as_read(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I1 (Copilot thread overlay_services:242): a legacy lock records no
    ``mcp_target_servers``; ``--target codex`` writes no MCP config, so the field stays
    absent (not explicitly empty). Removing the server's declaration then lets the next
    install adopt and remove the native entry, as on main."""
    world = _World(tmp_path, apm_binary_path, "package")
    world.apm("install")
    lock_path = world.project / "apm.lock.yaml"
    legacy = world.lock()
    assert legacy.pop("mcp_target_servers", None), legacy
    lock_path.write_text(yaml.safe_dump(legacy, sort_keys=False), encoding="utf-8")

    world.apm("install", "--target", "codex")

    assert "mcp_target_servers" not in world.lock(), lock_path.read_text(encoding="utf-8")
    assert world.server in (world.project / ".mcp.json").read_text(encoding="utf-8")
    manifest = world.package_root / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").split("  mcp:\n")[0] + "  mcp: []\n",
        encoding="utf-8",
    )

    world.apm("install")

    deployed = json.loads((world.project / ".mcp.json").read_text(encoding="utf-8"))
    assert world.server not in deployed["mcpServers"], deployed
    assert deployed["mcpServers"]["mine"] == _USER_MCP["mcpServers"]["mine"], deployed
    assert world.server not in json.dumps(world.lock().get("mcp_configs", {}))


@pytest.mark.parametrize("services", ["lsp-only", "mcp-and-lsp"])
def test_a_personal_list_keeps_a_transitive_lsp_server_as_a_plain_install(
    tmp_path: Path, apm_binary_path: Path, services: str
) -> None:
    """LSP control (Copilot thread service_integration:324): on a first install, the
    local dependency ships an LSP server the root apm.yml does not declare;
    ``--target codex`` writes the LSP config and lock rows a plain install writes, as
    on main. The [i] line is about MCP: it names codex once when the MCP server is
    skipped, and is absent when the dependency has no MCP server."""

    def world_for(name: str) -> _World:
        world = _World(tmp_path / name, apm_binary_path, "package")
        manifest = world.package_root / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["dependencies"]["lsp"] = [_LSP_SERVER]
        if services == "lsp-only":
            data["dependencies"]["mcp"] = []
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
        return world

    plain = world_for("plain")
    plain.apm("install")
    world = world_for("listed")

    result = world.apm("install", "--target", "codex")

    assert _lsp_state(world) == _lsp_state(plain), _evidence(result)
    assert _lsp_state(world)["files"], _evidence(result)
    if services == "lsp-only":
        assert "MCP servers go only" not in result.stdout + result.stderr, _evidence(result)
    else:
        _named_once(result, "codex")
