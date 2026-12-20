"""Installed-CLI contracts for Claude/Codex native connection collisions.

Oracle gap (#6655): matching content alone cannot say which of two native keys APM
wrote. The dual-key world (a registry server turned self-defined, plus a
byte-identical copy at the other key) is pinned by
test_a_pending_row_never_removes_a_separately_added_entry_at_its_other_key.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
import tomlkit

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import (
    NO_POLICY,
    ReplayWorld,
    Shape,
    mcp_package,
    tree_digest,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_mcp_registry import LocalMcpRegistry, LocalMcpRegistryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
]


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
@pytest.mark.parametrize("foreign_target", ["claude", "codex"])
def test_differing_foreign_connection_is_incomplete_with_truthful_ownership(
    tmp_path: Path,
    apm_binary_path: Path,
    user_scope: bool,
    foreign_target: str,
) -> None:
    """Preserve foreign bytes and refuse before writing any target (#4268)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    project = isolated.work_root / "consumer"
    project.mkdir()
    root = isolated.config_root if user_scope else project
    codex_home = isolated.home / ".codex"
    environment = isolated.subprocess_env(
        overrides={"CLAUDE_CONFIG_DIR": "", "CODEX_HOME": str(codex_home)}
    )
    paths = {
        "claude": isolated.home / ".claude.json" if user_scope else project / ".mcp.json",
        "codex": (codex_home if user_scope else project / ".codex") / "config.toml",
    }
    requested_url = "http://127.0.0.1:8000/company"
    personal_url = "http://127.0.0.1:9/personal"
    foreign_path = paths[foreign_target]
    foreign_path.parent.mkdir(parents=True, exist_ok=True)
    if foreign_target == "claude":
        foreign_path.write_text(
            json.dumps(
                {
                    "preferences": {"keep": True},
                    "mcpServers": {"notes": {"type": "http", "url": personal_url}},
                }
            ),
            encoding="utf-8",
        )
    else:
        foreign_path.write_text(
            f'model = "personal-model"\n\n[mcp_servers.notes]\nurl = "{personal_url}"\n',
            encoding="utf-8",
        )
    original = foreign_path.read_bytes()
    dump_yaml(
        {
            "name": "native-collision-consumer",
            "version": "1.0.0",
            "targets": ["claude", "codex"],
            "dependencies": {
                "mcp": [
                    {
                        "name": "notes",
                        "registry": False,
                        "transport": "http",
                        "url": requested_url,
                    }
                ]
            },
        },
        root / "apm.yml",
    )
    tree = sorted(path.relative_to(project).as_posix() for path in project.rglob("*"))
    result = ApmLifecycleRunner((str(apm_binary_path),)).run(
        (
            "install",
            *(("--global",) if user_scope else ()),
            "--target",
            "claude,codex",
            "--no-policy",
        ),
        cwd=project,
        env=environment,
        scenario_id=f"native-collision-{foreign_target}-{'user' if user_scope else 'project'}",
    )
    evidence = f"command={result.command!r}\n{result.stdout}\n{result.stderr}"
    assert foreign_path.read_bytes() == original, evidence
    other_path = paths["codex" if foreign_target == "claude" else "claude"]
    assert not other_path.exists() or "notes" not in other_path.read_text("utf-8"), evidence
    lock = LockFile.read(root / "apm.lock.yaml") if (root / "apm.lock.yaml").exists() else None
    assert lock is None or not lock.mcp_target_servers, evidence
    assert sorted(p.relative_to(project).as_posix() for p in project.rglob("*")) == tree, evidence
    assert result.returncode != 0, evidence
    assert foreign_target in (result.stdout + result.stderr).lower(), evidence


@dataclass
class _Scenario:
    isolated: IsolatedApmEnvironment
    project: Path
    root: Path
    user_scope: bool
    runner: ApmLifecycleRunner
    environment_overrides: dict[str, str] = field(default_factory=dict)

    def path(self, target: str) -> Path:
        """Resolve only the isolated native target configuration."""
        if target == "windsurf":
            return self.isolated.home / ".codeium" / "windsurf" / "mcp_config.json"
        if target == "cursor":
            return (self.isolated.home if self.user_scope else self.project) / ".cursor/mcp.json"
        if target == "claude":
            return (
                self.isolated.home / ".claude.json"
                if self.user_scope
                else self.project / ".mcp.json"
            )
        return (self.isolated.home if self.user_scope else self.project) / ".codex/config.toml"

    def run(self, *args: str) -> CommandResult:
        """Run the installed CLI without host credentials, state, or network."""
        environment = self.isolated.subprocess_env(
            overrides={
                "CLAUDE_CONFIG_DIR": "",
                "CODEX_HOME": str(self.isolated.home / ".codex"),
            }
        )
        environment.update(self.environment_overrides)
        return self.runner.run(
            (*args, *(("--global",) if self.user_scope else ())),
            cwd=self.project,
            env=environment,
            scenario_id="native-mcp-collision-lifecycle",
        )

    def audit(self, *flags: str) -> CommandResult:
        """Run the CI audit at this scope's root (audit has no --global flag)."""
        environment = self.isolated.subprocess_env(
            overrides={"CLAUDE_CONFIG_DIR": "", "CODEX_HOME": str(self.isolated.home / ".codex")}
        )
        environment.update(self.environment_overrides)
        return self.runner.run(
            ("audit", "--ci", "--no-policy", *flags),
            cwd=self.root,
            env=environment,
            scenario_id="native-mcp-collision-lifecycle",
        )

    def install(self, *flags: str, targets: str = "claude,codex") -> CommandResult:
        """Reconcile the requested scope and exact target selection."""
        return self.run("install", "--target", targets, "--no-policy", *flags)

    def declare(self, servers: list[dict[str, Any]]) -> None:
        """Change root intent without manufacturing native deployment state."""
        manifest = load_yaml(self.root / "apm.yml")
        manifest.setdefault("dependencies", {})["mcp"] = servers
        dump_yaml(manifest, self.root / "apm.yml")

    def write(self, target: str, url: str) -> None:
        """Seed a personal connection and unrelated native settings."""
        path = self.path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        if target == "claude":
            path.write_text(
                json.dumps(
                    {
                        "preferences": {"keep": True},
                        "mcpServers": {
                            "notes": {"type": "http", "url": url},
                        },
                    }
                ),
                encoding="utf-8",
            )
        else:
            path.write_text(
                f'# user comment\nmodel = "personal"\n[mcp_servers.notes]\nurl = "{url}"\n',
                encoding="utf-8",
            )

    def servers(self, target: str) -> dict:
        """Read actual native entries; an emptied .mcp.json APM created is gone (#4852)."""
        if target in _JSON_TARGETS and not self.path(target).exists():
            return {}
        text = self.path(target).read_text(encoding="utf-8")
        if target in _JSON_TARGETS:
            return json.loads(text).get("mcpServers", {})
        return dict(tomlkit.parse(text).get("mcp_servers", {}))

    def edit(self, target: str, name: str, entry: dict) -> None:
        """Simulate a user's edit without discarding other native entries."""
        path = self.path(target)
        text = path.read_text(encoding="utf-8")
        if target in _JSON_TARGETS:
            data = json.loads(text)
            data.setdefault("mcpServers", {})[name] = entry
            data["preferences"] = {"keep": True}
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        else:
            data = tomlkit.parse(text)
            data.setdefault("mcp_servers", {})[name] = entry
            data["model"] = "personal-model"
            path.write_text(tomlkit.dumps(data), encoding="utf-8")

    def lock(self) -> LockFile:
        """Read the actual durable per-target ownership state."""
        lock = LockFile.read(self.root / "apm.lock.yaml")
        assert lock is not None
        return lock


_JSON_TARGETS = ("claude", "cursor", "windsurf")


def _http(url: str = "http://127.0.0.1:8000/company") -> dict[str, Any]:
    return {"name": "notes", "registry": False, "transport": "http", "url": url}


def _apm_state(isolated: IsolatedApmEnvironment) -> list[tuple[str, bytes | None]]:
    """Every path (directories included) under APM home and the APM cache."""
    state: list[tuple[str, bytes | None]] = []
    for base in (isolated.config_root, isolated.cache_root):
        for path in sorted(base.rglob("*")) if base.exists() else ():
            data = path.read_bytes() if path.is_file() else None
            state.append((path.relative_to(isolated.root).as_posix(), data))
    return state


def _success(result: CommandResult) -> None:
    assert result.returncode == 0, f"{result.command!r}\n{result.stdout}\n{result.stderr}"


@pytest.fixture(params=[False, True], ids=["project", "user"])
def scenario_factory(
    tmp_path: Path, request: pytest.FixtureRequest
) -> Callable[[ApmLifecycleRunner], _Scenario]:
    """Create isolated state; each test injects its canonical installed CLI."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "native", base_env=dict(os.environ))
    project = isolated.work_root / "consumer"
    project.mkdir()
    root = isolated.config_root if request.param else project
    dump_yaml(
        {
            "name": "native-consumer",
            "version": "1.0.0",
            "targets": ["claude", "codex"],
            "dependencies": {},
        },
        root / "apm.yml",
    )
    return lambda runner: _Scenario(isolated, project, root, request.param, runner)


@pytest.mark.parametrize("foreign_target", ["claude", "codex"])
@pytest.mark.parametrize("identical", [False, True], ids=["differing", "identical"])
def test_direct_collision_repeat_force_frozen_and_prune(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    foreign_target: str,
    identical: bool,
) -> None:
    """Direct adds never adopt foreign matches or overwrite differing connections.

    An identical foreign entry needs no write, so install and --frozen both pass
    without claiming it; a differing one is refused by both.
    """
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    requested = _http()["url"]
    scenario.write(foreign_target, requested if identical else "http://127.0.0.1:9/personal")
    before = scenario.path(foreign_target).read_bytes()
    manifest_before = (scenario.root / "apm.yml").read_bytes()
    added = scenario.install("--mcp", "notes", "--url", requested)
    assert (added.returncode == 0) is identical, added.stdout + added.stderr
    other = "codex" if foreign_target == "claude" else "claude"
    if not identical:
        # A refused direct add writes nothing (#4759). Record the entry on the
        # other target alone, then the repeats below exercise the two-target
        # reconciliation against that recorded claim.
        assert (scenario.root / "apm.yml").read_bytes() == manifest_before
        assert not scenario.path(other).exists()
        assert scenario.path(foreign_target).read_bytes() == before
        scenario.declare([_http()])
        _success(scenario.install(targets=other))
    assert scenario.path(foreign_target).read_bytes() == before
    assert scenario.servers(other)["notes"]["url"] == requested
    assert scenario.lock().mcp_target_servers == {other: ["notes"]}
    lock_bytes = (scenario.root / "apm.lock.yaml").read_bytes()
    other_bytes = scenario.path(other).read_bytes()
    for flags in ((), ("--force",), ("--frozen",)):
        repeated = scenario.install(*flags)
        assert (repeated.returncode == 0) is identical, repeated.stdout + repeated.stderr
        if "--frozen" in flags and not identical:
            assert "ownership is not recorded" in " ".join(repeated.stdout.split())
        assert scenario.path(foreign_target).read_bytes() == before
        assert scenario.path(other).read_bytes() == other_bytes
        assert scenario.servers(other)["notes"]["url"] == requested
        assert scenario.lock().mcp_target_servers == {other: ["notes"]}
        assert (scenario.root / "apm.lock.yaml").read_bytes() == lock_bytes
    scenario.declare([])
    _success(scenario.install())
    assert scenario.path(foreign_target).read_bytes() == before
    assert scenario.servers(other) == {}
    assert scenario.lock().mcp_target_servers == {}


@pytest.mark.parametrize("modified_target", ["claude", "codex"])
def test_managed_connection_user_edits_block_replay_and_removal(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    modified_target: str,
) -> None:
    """An old ownership name cannot authorize overwriting or deleting edited content."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([_http()])
    _success(scenario.install(targets=modified_target))
    scenario.write(modified_target, "http://127.0.0.1:9/personal")
    before = scenario.path(modified_target).read_bytes()
    original_lock = (scenario.root / "apm.lock.yaml").read_bytes()
    for flags in ((), ("--force",), ("--frozen",)):
        result = scenario.install(*flags, targets=modified_target)
        assert result.returncode != 0, result.stdout + result.stderr
        assert scenario.path(modified_target).read_bytes() == before
        assert (scenario.root / "apm.lock.yaml").read_bytes() == original_lock
    scenario.declare([])
    removed = scenario.install(targets=modified_target)
    # The proven edit is released, never deleted: the install converged (#4864 M1, QL (1)).
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert scenario.path(modified_target).read_bytes() == before
    assert scenario.lock().mcp_target_servers == {}
    _success(scenario.install(targets=modified_target))
    assert scenario.path(modified_target).read_bytes() == before


@pytest.mark.parametrize("foreign_target", ["claude", "codex"])
def test_historical_false_claim_preserves_foreign_connection(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    foreign_target: str,
) -> None:
    """Historical ownership of both targets is not trusted over differing native bytes."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    other = "codex" if foreign_target == "claude" else "claude"
    scenario.declare([_http()])
    _success(scenario.install(targets=other))
    scenario.write(foreign_target, "http://127.0.0.1:9/personal")
    lock = scenario.lock()
    DeploymentLedgerCodec.replace_mcp_target_servers(
        lock, {"claude": ["notes"], "codex": ["notes"]}
    )
    lock.write(scenario.root / "apm.lock.yaml")
    before = scenario.path(foreign_target).read_bytes()
    scenario.declare([])
    result = scenario.install()
    assert result.returncode != 0, result.stdout + result.stderr
    assert scenario.path(foreign_target).read_bytes() == before
    assert "baseline" in (result.stdout + result.stderr).lower()
    assert "notes" in scenario.lock().mcp_target_servers[foreign_target]


def test_managed_package_root_override_and_target_narrowing(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario], apm_binary_path: Path
) -> None:
    """A root override updates the unchanged old target and writes the new target."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    package = LocalPackageFactory(scenario.isolated.work_root / "packages").create(
        "notes-package", mcp_dependencies=(_http("http://127.0.0.1:8000/package"),)
    )
    _success(scenario.install(str(package.root), "--trust-transitive-mcp", targets="claude"))
    assert scenario.lock().mcp_target_servers == {"claude": ["notes"]}
    _success(scenario.install("--mcp", "notes", "--url", _http()["url"]))
    for target in ("claude", "codex"):
        assert scenario.servers(target)["notes"]["url"] == _http()["url"]
    assert scenario.lock().mcp_target_servers == {"claude": ["notes"], "codex": ["notes"]}
    before = tuple(scenario.path(target).read_bytes() for target in ("claude", "codex"))
    _success(scenario.install("--trust-transitive-mcp"))
    assert tuple(scenario.path(target).read_bytes() for target in ("claude", "codex")) == before
    # A narrowed --target leaves claude's still-declared entry alone (#4562).
    _success(scenario.install("--trust-transitive-mcp", targets="codex"))
    assert tuple(scenario.path(target).read_bytes() for target in ("claude", "codex")) == before
    assert scenario.lock().mcp_target_servers == {"claude": ["notes"], "codex": ["notes"]}


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_package_uninstall_preserves_user_modified_connection(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    target: str,
) -> None:
    """Package removal cannot delete a user's edited connection under an old claim: it
    keeps the proven edit, names it once and releases the claim, so the removal has
    converged and exits 0 (#4864 R-U, QL ruling (1))."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    package = LocalPackageFactory(scenario.isolated.work_root / "packages").create(
        "notes-package", mcp_dependencies=(_http(),)
    )
    _success(scenario.install(str(package.root), "--trust-transitive-mcp", targets=target))
    scenario.write(target, "http://127.0.0.1:9/personal")
    before = scenario.path(target).read_bytes()
    result = scenario.run("uninstall", str(package.root))
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert "Uninstall incomplete" not in output, output
    assert output.count(f"Kept your edited MCP server 'notes' entry in the {target} config") == 1
    assert scenario.path(target).read_bytes() == before
    assert scenario.lock().mcp_target_servers == {}
    again = scenario.install()
    assert again.returncode == 0, again.stdout + again.stderr
    assert "Kept your edited MCP server" not in again.stdout + again.stderr
    assert scenario.path(target).read_bytes() == before


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_package_uninstall_keeps_refusing_an_unverifiable_edited_connection(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    target: str,
) -> None:
    """QL ruling (1) control: without a recorded native hash nothing proves the edit,
    so the removal refuses (exit 1), keeps the entry and keeps APM's claim."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    package = LocalPackageFactory(scenario.isolated.work_root / "packages").create(
        "notes-package", mcp_dependencies=(_http(),)
    )
    _success(scenario.install(str(package.root), "--trust-transitive-mcp", targets=target))
    lock = scenario.lock()
    DeploymentLedgerCodec.replace_mcp_target_servers(
        lock, lock.mcp_target_servers, native_hashes={}
    )
    lock.write(scenario.root / "apm.lock.yaml")
    scenario.write(target, "http://127.0.0.1:9/personal")
    before = scenario.path(target).read_bytes()
    result = scenario.run("uninstall", str(package.root))
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "Kept your edited MCP server" not in output, output
    assert scenario.path(target).read_bytes() == before
    assert scenario.lock().mcp_target_servers == {target: ["notes"]}


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_scoped_retirement_preserves_distinct_personal_short_name(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    target: str,
) -> None:
    """Verification of a scoped key never authorizes deleting its short alias."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([{**_http(), "name": "@company/notes"}])
    _success(scenario.install(targets=target))
    personal = {"url": "http://127.0.0.1:9/personal"}
    if target == "claude":
        personal["type"] = "http"
    scenario.edit(target, "notes", personal)
    scenario.declare([])
    _success(scenario.install(targets=target))
    assert scenario.servers(target) == {"notes": personal}
    assert scenario.lock().mcp_target_servers == {}


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_matching_foreign_revocation_is_not_target_retirement(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    target: str,
) -> None:
    """An explicitly requested user edit is a successful unowned, byte-stable no-op."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([_http()])
    _success(scenario.install(targets=target))
    personal = {**scenario.servers(target)["notes"], "url": "http://127.0.0.1:9/personal"}
    scenario.edit(target, "notes", personal)
    before = scenario.path(target).read_bytes()
    _success(
        scenario.install("--mcp", "notes", "--url", personal["url"], "--force", targets=target)
    )
    assert scenario.path(target).read_bytes() == before
    assert scenario.lock().mcp_target_servers == {}
    scenario.declare([])
    _success(scenario.install(targets=target))
    assert scenario.path(target).read_bytes() == before


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_partial_install_retains_deferred_names_in_active_target(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    target: str,
) -> None:
    """A user-edited recorded claim refuses before any write (#4741); once its server is
    no longer declared, the proven edit is released to the user and every other stale
    server is still retired, so the next install converges (#4792, #4864 M1).
    """
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([{**_http(), "name": "old"}, _http()])
    _success(scenario.install(targets=target))
    personal = {**scenario.servers(target)["notes"], "url": "http://127.0.0.1:9/personal"}
    scenario.edit(target, "notes", personal)
    config_before = scenario.path(target).read_bytes()
    lock_before = (scenario.root / "apm.lock.yaml").read_bytes()
    scenario.declare([{**_http(), "name": "new"}, _http()])
    result = scenario.install(targets=target)
    assert result.returncode == 1, result.stdout + result.stderr
    assert scenario.path(target).read_bytes() == config_before
    assert (scenario.root / "apm.lock.yaml").read_bytes() == lock_before
    # The refusal kept the edited claim, so retiring it releases the entry.
    scenario.declare([{**_http(), "name": "new"}])
    kept = scenario.install(targets=target)
    assert kept.returncode == 0, kept.stdout + kept.stderr  # converged (QL (1))
    kept_output = " ".join((kept.stdout + kept.stderr).split())
    assert f"Kept your edited MCP server 'notes' entry in the {target} config" in kept_output
    assert set(scenario.servers(target)) == {"new", "notes"}
    assert scenario.servers(target)["notes"] == personal
    # The refused retirement still records the entry it wrote (#4792).
    assert scenario.lock().mcp_target_servers == {target: ["new"]}
    _success(scenario.install(targets=target))
    assert set(scenario.servers(target)) == {"new", "notes"}
    assert scenario.servers(target)["notes"] == personal
    assert scenario.lock().mcp_target_servers == {target: ["new"]}
    scenario.declare([])
    _success(scenario.install(targets=target))
    assert scenario.servers(target) == {"notes": personal}
    assert scenario.lock().mcp_target_servers == {}


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_refused_retirement_records_the_entry_it_wrote(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    target: str,
) -> None:
    """A proven edit stops retirement after a write; the lock records the write (#4792).

    The install writes ``new``, then refuses once to retire the user-edited ``notes``,
    which its recorded hash proves the user changed: the entry is released to the
    user (#4864 M1), so the next install converges with it untouched and a later
    removal retires ``new`` alone.
    """
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([_http()])
    _success(scenario.install(targets=target))
    personal = {**scenario.servers(target)["notes"], "url": "http://127.0.0.1:9/personal"}
    scenario.edit(target, "notes", personal)
    scenario.declare([{**_http(), "name": "new"}])

    refused = scenario.install(targets=target)

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 0, output  # converged: a warning (QL (1))
    assert f"Kept your edited MCP server 'notes' entry in the {target} config" in output, output
    assert set(scenario.servers(target)) == {"new", "notes"}
    assert scenario.servers(target)["notes"] == personal
    assert scenario.lock().mcp_target_servers == {target: ["new"]}

    _success(scenario.install(targets=target))
    assert set(scenario.servers(target)) == {"new", "notes"}
    assert scenario.servers(target)["notes"] == personal
    assert scenario.lock().mcp_target_servers == {target: ["new"]}

    scenario.declare([])
    _success(scenario.install(targets=target))
    assert scenario.servers(target) == {"notes": personal}
    assert scenario.lock().mcp_target_servers == {}


def test_a_refused_legacy_cleanup_keeps_the_runtime_it_did_not_clean(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """A lock without per-target ownership cleans claude, then codex's edit refuses (#4792).

    Recording ``new`` gives the lock ownership, which ends legacy cleanup; the
    codex edit its recorded hash proves is released to the user (#4864 M1), so
    the next install converges and leaves it untouched.
    """
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("legacy cleanup is project scope only")
    scenario.declare([_http()])
    _success(scenario.install())
    lock_path = scenario.root / "apm.lock.yaml"
    legacy = load_yaml(lock_path)
    legacy.pop("mcp_target_servers", None)
    legacy.pop("deployment_ledger", None)
    dump_yaml(legacy, lock_path)
    written = scenario.servers("codex")["notes"]
    scenario.edit("codex", "notes", {**written, "url": "http://127.0.0.1:9/personal"})
    scenario.declare([{**_http(), "name": "new"}])

    refused = scenario.install()

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 0, output  # converged: a warning (QL (1))
    assert "Kept your edited MCP server 'notes' entry in the codex config" in output, output
    assert "notes" not in scenario.servers("claude")
    assert scenario.lock().mcp_target_servers["codex"] == ["new"]
    kept = scenario.servers("codex")["notes"]

    _success(scenario.install())
    assert set(scenario.servers("codex")) == {"new", "notes"}
    assert scenario.servers("codex")["notes"] == kept
    assert scenario.lock().mcp_target_servers == {"claude": ["new"], "codex": ["new"]}


def test_a_refused_deselection_keeps_the_claim_it_did_not_remove(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """``targets:`` drops claude, but its entry was edited: the claude claim stays (#4792).

    Once the user restores APM's entry, the next install retires it.
    """
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([_http()])
    _success(scenario.install())
    assert scenario.lock().mcp_target_servers == {"claude": ["notes"], "codex": ["notes"]}
    written = scenario.servers("claude")["notes"]
    scenario.edit("claude", "notes", {**written, "url": "http://127.0.0.1:9/personal"})
    scenario.declare([{**_http(), "targets": ["codex"]}])

    refused = scenario.install()

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    assert "Preserved MCP connection(s) notes" in output, output
    assert scenario.lock().mcp_target_servers == {"claude": ["notes"], "codex": ["notes"]}

    scenario.edit("claude", "notes", written)
    _success(scenario.install())
    assert "notes" not in scenario.servers("claude")
    assert "notes" in scenario.servers("codex")
    assert scenario.lock().mcp_target_servers == {"codex": ["notes"]}


def test_a_refused_deselection_keeps_its_baseline_across_a_declaration_change(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """The URL changes and ``targets:`` drops claude while claude holds the new URL (#4792).

    The refusal keeps the recorded baseline for the pending claude retirement,
    so an identical retry refuses again instead of deleting the user's entry.
    """
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([_http()])
    _success(scenario.install())
    updated = "http://127.0.0.1:8000/updated"
    edited = {**scenario.servers("claude")["notes"], "url": updated}
    scenario.edit("claude", "notes", edited)
    scenario.declare([{**_http(updated), "targets": ["codex"]}])

    for _attempt in range(2):
        refused = scenario.install()
        output = " ".join((refused.stdout + refused.stderr).split())
        assert refused.returncode == 1, output
        assert "Preserved MCP connection(s) notes" in output, output
        assert scenario.servers("claude")["notes"] == edited
        assert scenario.lock().mcp_target_servers == {"claude": ["notes"], "codex": ["notes"]}
    assert scenario.servers("codex")["notes"]["url"] == updated


def test_a_refused_deselection_without_a_recorded_declaration_keeps_the_new_one(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """The lock claims ``notes`` on both runtimes but lost its declaration (#4792).

    A missing baseline cannot vouch for the refused claude retirement, so the
    unverifiable claude claim is dropped and the new declaration is recorded:
    codex's entry stays retirable and a later removal retires it.
    """
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([_http()])
    _success(scenario.install())
    lock_path = scenario.root / "apm.lock.yaml"
    document = load_yaml(lock_path)
    document["mcp_configs"].pop("notes")
    dump_yaml(document, lock_path)
    edited = {**scenario.servers("claude")["notes"], "url": "http://127.0.0.1:9/personal"}
    scenario.edit("claude", "notes", edited)
    scenario.declare([{**_http(), "targets": ["codex"]}])

    refused = scenario.install()

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    assert "Preserved MCP connection(s) notes" in output, output
    assert scenario.lock().mcp_target_servers == {"codex": ["notes"]}
    assert "notes" in scenario.lock().mcp_configs

    scenario.declare([])
    _success(scenario.install())
    assert "notes" not in scenario.servers("codex")
    assert scenario.servers("claude")["notes"] == edited
    assert scenario.lock().mcp_target_servers == {}


@pytest.mark.parametrize("targets", ["claude,codex", "codex"])
def test_a_refused_deselection_never_vouches_for_a_newly_targeted_runtime(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    targets: str,
) -> None:
    """The URL changes and the server moves to codex for the first time (#4792).

    APM never wrote the old URL in codex, so the refused claude baseline must
    not vouch for it there: the edited claude entry stays (unowned) and a
    later user edit to codex is still refused, never overwritten. With
    ``--target codex`` claude is not active, and its claim is still dropped.
    """
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([{**_http(), "targets": ["claude"]}])
    _success(scenario.install())
    assert scenario.lock().mcp_target_servers == {"claude": ["notes"]}
    original = scenario.servers("claude")["notes"]
    updated = "http://127.0.0.1:8000/updated"
    edited = {**original, "url": updated}
    scenario.edit("claude", "notes", edited)
    scenario.declare([{**_http(updated), "targets": ["codex"]}])

    refused = scenario.install(targets=targets)

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    assert scenario.servers("claude")["notes"] == edited
    assert scenario.servers("codex")["notes"]["url"] == updated
    assert scenario.lock().mcp_target_servers == {"codex": ["notes"]}

    codex_edit = {**scenario.servers("codex")["notes"], "url": original["url"]}
    scenario.edit("codex", "notes", codex_edit)
    retried = scenario.install(targets=targets)
    assert retried.returncode == 1, retried.stdout + retried.stderr
    assert scenario.servers("codex")["notes"] == codex_edit
    assert scenario.servers("claude")["notes"] == edited


@pytest.mark.parametrize("cwd_mode", ["absent", "declared", "native-only"])
def test_claude_managed_env_removal_repeats_and_retires(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    cwd_mode: str,
) -> None:
    """Omitted managed fields are removed, while runtime-owned OAuth state survives."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    dependency = {
        "name": "notes",
        "registry": False,
        "transport": "stdio",
        "command": "echo",
        "args": ["hello"],
    }
    old_dependency = {**dependency, "env": {"OLD_SETTING": "value"}}
    if cwd_mode == "declared":
        old_dependency["cwd"] = "/fixture-cwd"
    scenario.declare([old_dependency])
    _success(scenario.install(targets="claude"))
    scenario.edit(
        "claude",
        "notes",
        {
            **scenario.servers("claude")["notes"],
            "oauthAccount": {"id": "runtime-owned"},
            **({"cwd": "/fixture-cwd"} if cwd_mode == "native-only" else {}),
        },
    )
    scenario.declare([dependency])
    _success(scenario.install(targets="claude"))
    assert "env" not in scenario.servers("claude")["notes"]
    assert scenario.servers("claude")["notes"]["oauthAccount"] == {"id": "runtime-owned"}
    assert ("cwd" in scenario.servers("claude")["notes"]) is (cwd_mode == "native-only")
    before = scenario.path("claude").read_bytes()
    _success(scenario.install(targets="claude"))
    assert scenario.path("claude").read_bytes() == before
    scenario.declare([])
    retired = scenario.install(targets="claude")
    if cwd_mode == "native-only":
        # The user's own cwd proves an edit: kept, named, released (#4864 M1, QL (1)).
        assert retired.returncode == 0, retired.stdout + retired.stderr
        assert "Kept your edited MCP server 'notes'" in " ".join(retired.stdout.split())
        assert scenario.path("claude").read_bytes() == before
    else:
        _success(retired)
        assert scenario.servers("claude") == {}


def _registry(scenario: _Scenario) -> LocalMcpRegistry:
    """Serve one real registry response, allowing only that loopback port."""
    from urllib.parse import urlparse

    registry = LocalMcpRegistryFactory(scenario.isolated.work_root / "registry").start(
        {
            "name": "io.example/registered",
            "description": "Local lifecycle fixture",
            "version": "1.0.0",
            "remotes": [{"type": "streamable-http", "url": "http://127.0.0.1:8000/registered"}],
        }
    )
    scenario.environment_overrides = {
        "APM_TEST_LOOPBACK_PORTS": str(urlparse(registry.url).port),
        "MCP_REGISTRY_ALLOW_HTTP": "1",
    }
    return registry


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_fresh_registry_write_can_be_retired_without_new_lookup(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    target: str,
) -> None:
    """The actual write, not a later registry response, proves removable native content."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install(targets=target))
        assert registry.request_paths
        receipts = DeploymentLedgerCodec.mcp_native_hashes(scenario.lock())
        assert set(receipts[target]) == {"io.example/registered"}
        assert receipts[target]["io.example/registered"].startswith("sha256:")
        _success(scenario.install(targets=target))
        assert DeploymentLedgerCodec.mcp_native_hashes(scenario.lock()) == receipts
    _success(scenario.install("--only", "apm", targets=target))
    assert DeploymentLedgerCodec.mcp_native_hashes(scenario.lock()) == receipts
    assert scenario.lock().mcp_target_servers == {target: ["io.example/registered"]}
    scenario.declare([])
    _success(scenario.install(targets=target))
    assert scenario.servers(target) == {}
    assert scenario.lock().mcp_target_servers == {}


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_registry_receipt_survives_package_lock_rebuild(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario], apm_binary_path: Path, target: str
) -> None:
    """An actual APM dependency exercises the full lockfile-builder path."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    package = LocalPackageFactory(scenario.isolated.work_root / "packages").create("receipt-owner")
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install(str(package.root), targets=target))
        # A named install leaves root servers to the plain install (#5555).
        _success(scenario.install(targets=target))
        assert scenario.lock().dependencies
        receipts = DeploymentLedgerCodec.mcp_native_hashes(scenario.lock())
        assert receipts[target]["io.example/registered"].startswith("sha256:")
        native_before = scenario.path(target).read_bytes()
        for flags in (("--only", "apm"), ()):
            _success(scenario.install(*flags, targets=target))
            assert DeploymentLedgerCodec.mcp_native_hashes(scenario.lock()) == receipts
            assert scenario.lock().mcp_target_servers == {target: ["io.example/registered"]}
            assert scenario.path(target).read_bytes() == native_before
    scenario.declare([])
    _success(scenario.install(targets=target))
    assert scenario.servers(target) == {}
    assert scenario.lock().dependencies


def test_a_refused_deselection_never_keeps_a_baseline_with_another_native_key(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """A registry server turns self-defined for codex only; claude's edit refuses (#4899).

    The registry baseline keys the entry ``registered`` while codex now writes
    ``io.example/registered``, so the refused claude baseline is not kept: the
    lock records the new declaration and a later removal retires codex's entry.
    """
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install())
    assert set(scenario.servers("codex")) == {"registered"}
    edited = {**scenario.servers("claude")["registered"], "url": "http://127.0.0.1:9/personal"}
    scenario.edit("claude", "registered", edited)
    document = tomlkit.parse(scenario.path("codex").read_text(encoding="utf-8"))
    document["mcp_servers"].pop("registered")
    scenario.path("codex").write_text(tomlkit.dumps(document), encoding="utf-8")
    scenario.declare(
        [
            {
                **_http("http://127.0.0.1:8000/registered"),
                "name": "io.example/registered",
                "targets": ["codex"],
            }
        ]
    )

    refused = scenario.install()

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    assert "Preserved MCP connection(s)" in output, output
    assert set(scenario.servers("codex")) == {"io.example/registered"}
    assert scenario.lock().mcp_target_servers == {"codex": ["io.example/registered"]}
    assert scenario.lock().mcp_configs["io.example/registered"].get("registry") is False

    scenario.declare([])
    _success(scenario.install())
    assert scenario.servers("codex") == {}
    assert scenario.servers("claude")["registered"] == edited
    assert scenario.lock().mcp_target_servers == {}


@pytest.mark.parametrize("restored", [True, False], ids=["restored", "still-edited"])
def test_a_pending_row_keeps_its_original_native_key_across_a_declaration_change(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    restored: bool,
) -> None:
    """#6655 Copilot pending_retirement:164 (FTHr-): the #4899 world. claude's refused
    retirement leaves a pending row for ``io.example/registered`` whose entry on disk is
    the registry key ``registered``; the new self-defined declaration keys it
    ``io.example/registered``. The pending row keeps the original key: restored to
    APM's render, the next install retires claude's ``registered``; still edited, the
    install keeps and reports it and the pending row survives."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install())
    original = scenario.servers("claude")["registered"]
    edited = {**original, "url": "http://127.0.0.1:9/personal"}
    scenario.edit("claude", "registered", edited)
    document = tomlkit.parse(scenario.path("codex").read_text(encoding="utf-8"))
    document["mcp_servers"].pop("registered")
    scenario.path("codex").write_text(tomlkit.dumps(document), encoding="utf-8")
    scenario.declare(
        [
            {
                **_http("http://127.0.0.1:8000/registered"),
                "name": "io.example/registered",
                "targets": ["codex"],
            }
        ]
    )
    refused = scenario.install()
    assert refused.returncode == 1, refused.stdout + refused.stderr
    pending = scenario.lock()._pending_mcp_retirements.get("claude", set())
    assert pending == {"io.example/registered"}, scenario.lock()._pending_mcp_retirements
    if restored:
        scenario.edit("claude", "registered", original)

    result = scenario.install()

    output = " ".join((result.stdout + result.stderr).split())
    if restored:
        _success(result)
        assert "registered" not in scenario.servers("claude"), output
        assert "io.example/registered" not in scenario.lock()._pending_mcp_retirements.get(
            "claude", set()
        )
        return
    assert scenario.servers("claude")["registered"] == edited, output
    assert "Kept MCP server" in output, output
    assert scenario.lock()._pending_mcp_retirements.get("claude", set()) == {
        "io.example/registered"
    }


@pytest.mark.parametrize("first", ["restored", "edited"])
def test_a_pending_row_never_removes_a_separately_added_entry_at_its_other_key(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    first: str,
) -> None:
    """#6655 Copilot pending_retirement:282 and :292: the #4899 world where the user
    also added APM's render under the self-defined key ``io.example/registered``, with
    the original ``registered`` restored or still edited. Two present keys cannot say
    which one APM wrote: audit reports it unproven, and install keeps both entries and
    the pending row. Once the copy is gone, the next install retires a restored entry
    or keeps an edited one."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install())
    original = scenario.servers("claude")["registered"]
    scenario.edit("claude", "registered", {**original, "url": "http://127.0.0.1:9/personal"})
    document = tomlkit.parse(scenario.path("codex").read_text(encoding="utf-8"))
    document["mcp_servers"].pop("registered")
    scenario.path("codex").write_text(tomlkit.dumps(document), encoding="utf-8")
    scenario.declare(
        [
            {
                **_http("http://127.0.0.1:8000/registered"),
                "name": "io.example/registered",
                "targets": ["codex"],
            }
        ]
    )
    refused = scenario.install()
    assert refused.returncode == 1, refused.stdout + refused.stderr
    edited = {**original, "url": "http://127.0.0.1:9/personal"}
    scenario.edit("claude", "registered", original if first == "restored" else edited)
    scenario.edit("claude", "io.example/registered", original)
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)

    audit = scenario.audit("--no-fail-fast")
    result = scenario.install()

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((result.stdout + result.stderr).split())
    assert _REMOVES not in reported and _PENDING_NOTE not in reported, reported
    assert "cannot confirm it is the entry APM wrote" in reported, reported
    assert scenario.servers("claude").get("io.example/registered") == original, output
    kept = original if first == "restored" else edited
    assert scenario.servers("claude").get("registered") == kept, output
    assert "Kept MCP server" in output, output
    assert scenario.lock()._pending_mcp_retirements.get("claude", set()) == {
        "io.example/registered"
    }, output
    # Without the copy only one key proves the fingerprint: the next install converges.
    data = json.loads(scenario.path("claude").read_text(encoding="utf-8"))
    del data["mcpServers"]["io.example/registered"]
    scenario.path("claude").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    settled = scenario.install()

    _success(settled)
    said = settled.stdout + settled.stderr
    if first == "edited":
        assert scenario.servers("claude").get("registered") == edited, said
        return
    assert "registered" not in scenario.servers("claude"), said
    assert not scenario.lock()._pending_mcp_retirements.get("claude")


def test_an_ambiguous_pending_row_is_kept_even_where_a_peer_holds_its_copy(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """#6655 Copilot pending_retirement:110: the #4899 world with ``registered``
    edited and APM's render at ``io.example/registered``, which a declaration now
    deploys to project copilot (the same .mcp.json). Two present keys stay ambiguous
    even where a peer holds one of them: install keeps and reports the row, which
    stays pending (never settled away), and audit reports it unproven."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("copilot shares claude's MCP config file only at project scope")
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install())
    original = scenario.servers("claude")["registered"]
    edited = {**original, "url": "http://127.0.0.1:9/personal"}
    scenario.edit("claude", "registered", edited)
    document = tomlkit.parse(scenario.path("codex").read_text(encoding="utf-8"))
    document["mcp_servers"].pop("registered")
    scenario.path("codex").write_text(tomlkit.dumps(document), encoding="utf-8")
    declaration = {
        **_http("http://127.0.0.1:8000/registered"),
        "name": "io.example/registered",
        "targets": ["codex"],
    }
    scenario.declare([declaration])
    refused = scenario.install()
    assert refused.returncode == 1, refused.stdout + refused.stderr
    scenario.edit("claude", "io.example/registered", original)
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)
    scenario.declare([{**declaration, "targets": ["codex", "copilot"]}])
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["claude", "codex", "copilot"]
    dump_yaml(manifest, scenario.root / "apm.yml")

    audit = scenario.audit("--no-fail-fast")
    result = scenario.run("install", "--no-policy")

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((result.stdout + result.stderr).split())
    assert _REMOVES not in reported and _PENDING_NOTE not in reported, reported
    assert "cannot confirm it is the entry APM wrote" in reported, reported
    assert result.returncode == 0, output
    assert scenario.servers("claude").get("registered") == edited, output
    assert scenario.servers("claude").get("io.example/registered") == original, output
    assert scenario.lock()._pending_mcp_retirements.get("claude", set()) == {
        "io.example/registered"
    }, output


def test_one_edited_entry_two_runtimes_share_is_reported_once(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """#6655 Copilot pending_retirement:119: ``notes`` deployed to project claude and
    copilot (one .mcp.json entry), edited, then moved to codex. The refused move leaves
    a pending row on each runtime for that one entry: every later install keeps it
    with ONE kept-entry warning, and both pending rows stay."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("claude and copilot share one MCP config file only at project scope")
    targets = "claude,codex,copilot"
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = targets.split(",")
    dump_yaml(manifest, scenario.root / "apm.yml")
    scenario.declare([{**_http(), "targets": ["claude", "copilot"]}])
    _success(scenario.install(targets=targets))
    original = scenario.servers("claude")["notes"]
    edited = {**original, "url": _PERSONAL}
    scenario.edit("claude", "notes", edited)
    scenario.declare([{**_http(_UPDATED), "targets": ["codex"]}])
    refused = scenario.install(targets=targets)
    assert refused.returncode == 1, refused.stdout + refused.stderr
    pending = scenario.lock()._pending_mcp_retirements
    assert pending.get("claude") == {"notes"} and pending.get("copilot") == {"notes"}, pending

    result = scenario.install(targets=targets)

    output = result.stdout + result.stderr
    _success(result)
    assert scenario.servers("claude")["notes"] == edited, output
    kept = [line for line in output.splitlines() if "Kept MCP server 'notes'" in line]
    assert len(kept) == 1, output
    pending = scenario.lock()._pending_mcp_retirements
    assert pending.get("claude") == {"notes"} and pending.get("copilot") == {"notes"}, pending


@pytest.mark.parametrize("listed", [True, False], ids=["targets-listed", "targets-none"])
def test_a_pending_row_never_removes_an_entry_a_new_claim_owns_at_its_native_key(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    listed: bool,
) -> None:
    """#6655 (data loss): claude's pending ``io.example/registered`` write sits at the
    registry key ``registered``. A newly declared self-defined ``registered`` server for
    claude, rendering the same entry, claims that native key: the install settles the
    obsolete pending row and keeps the entry the new declaration selects, also when
    neither apm.yml nor the server lists targets and the run resolves them."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install())
    original = scenario.servers("claude")["registered"]
    scenario.edit("claude", "registered", {**original, "url": "http://127.0.0.1:9/personal"})
    document = tomlkit.parse(scenario.path("codex").read_text(encoding="utf-8"))
    document["mcp_servers"].pop("registered")
    scenario.path("codex").write_text(tomlkit.dumps(document), encoding="utf-8")
    moved = {
        **_http("http://127.0.0.1:8000/registered"),
        "name": "io.example/registered",
        "targets": ["codex"],
    }
    scenario.declare([moved])
    assert scenario.install().returncode == 1
    assert scenario.lock()._pending_mcp_retirements.get("claude") == {"io.example/registered"}
    scenario.edit("claude", "registered", original)
    replacement = {**_http(original["url"]), "name": "registered", "targets": ["claude"]}
    if not listed:
        manifest = load_yaml(scenario.root / "apm.yml")
        manifest.pop("targets", None)
        dump_yaml(manifest, scenario.root / "apm.yml")
        del replacement["targets"]
    scenario.declare([moved, replacement])

    result = scenario.install()

    output = " ".join((result.stdout + result.stderr).split())
    _success(result)
    assert scenario.servers("claude").get("registered", {}).get("url") == original["url"], output
    assert "Removed stale MCP server 'registered'" not in output, output
    assert not scenario.lock()._pending_mcp_retirements.get("claude"), output
    _success(scenario.install())
    assert "registered" in scenario.servers("claude")


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions, non-root")
def test_a_pending_removal_that_cannot_write_fails_with_its_own_diagnosis(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """#6655: a pending entry its fingerprint proves, whose config cannot be rewritten
    (HOME is read-only, so ~/.claude.json cannot be replaced), fails the install with
    the write diagnosis; it is never reported as an entry the user edited."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if not scenario.user_scope:
        pytest.skip("the read-only folder must not hold the project lockfile")
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    scenario.edit("claude", "notes", original)
    config = scenario.path("claude")
    before = config.read_bytes()
    home = config.parent
    mode = home.stat().st_mode
    home.chmod(0o555)
    try:
        result = scenario.install()
    finally:
        home.chmod(mode)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0, output
    assert "Kept MCP server" not in output, output
    assert "cannot confirm" not in output, output
    assert config.read_bytes() == before


def test_a_skipped_runtime_baseline_never_masks_a_native_key_change(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """Cursor is skipped but keeps its claim while codex writes a new native key (#4949).

    The skipped runtime keeps the old registry declaration as its drift
    baseline, which must not decide the refused claude retirement: the lock
    records the declaration codex actually wrote, so a later removal retires
    codex's ``io.example/registered`` entry instead of orphaning it.
    """
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("the cursor project destination is the subject")
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["claude", "codex", "cursor"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    (scenario.project / ".cursor").mkdir()
    every = "claude,codex,cursor"
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install(targets=every))
    assert set(scenario.servers("codex")) == {"registered"}
    edited = {**scenario.servers("claude")["registered"], "url": "http://127.0.0.1:9/personal"}
    scenario.edit("claude", "registered", edited)
    document = tomlkit.parse(scenario.path("codex").read_text(encoding="utf-8"))
    document["mcp_servers"].pop("registered")
    scenario.path("codex").write_text(tomlkit.dumps(document), encoding="utf-8")
    scenario.declare(
        [
            {
                **_http("http://127.0.0.1:8000/registered"),
                "name": "io.example/registered",
                "targets": ["codex", "cursor"],
            }
        ]
    )

    refused = scenario.install()

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    assert "Preserved MCP connection(s)" in output, output
    assert set(scenario.servers("codex")) == {"io.example/registered"}
    assert "codex" in scenario.lock().mcp_target_servers
    assert scenario.lock().mcp_configs["io.example/registered"].get("registry") is False
    assert "io.example/registered" not in scenario.lock().mcp_target_servers.get("cursor", [])
    cursor_file = scenario.project / ".cursor" / "mcp.json"
    cursor_before = cursor_file.read_bytes()
    assert "registered" in cursor_before.decode("utf-8")

    scenario.declare([])
    _success(scenario.install(targets=every))
    assert scenario.servers("codex") == {}
    assert scenario.servers("claude")["registered"] == edited
    assert "codex" not in scenario.lock().mcp_target_servers
    assert cursor_file.read_bytes() == cursor_before


def test_a_skipped_runtime_claim_still_guards_a_shared_file_entry_a_peer_retires(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """Copilot is skipped but still claims the .mcp.json entry claude retires (#4949)."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("the shared project .mcp.json is the subject")
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["claude", "codex", "copilot"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    every = "claude,codex,copilot"
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install(targets=every))
    assert set(scenario.servers("claude")) == {"registered"}
    scenario.declare(
        [
            {
                **_http("http://127.0.0.1:8000/registered"),
                "name": "io.example/registered",
                "targets": ["codex", "copilot"],
            }
        ]
    )

    result = scenario.install()

    assert result.returncode == 0, result.stdout + result.stderr
    assert set(scenario.servers("claude")) == {"registered"}
    assert "registered" in scenario.path("claude").read_text(encoding="utf-8")


@pytest.mark.parametrize("foreign_target", ["claude", "codex"])
def test_registry_partial_conflict_does_not_skip_managed_self_defined_update(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    foreign_target: str,
) -> None:
    """A registry collision refuses before any write, so no baseline is published (#4741)."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([_http()])
    _success(scenario.install())
    personal = {"url": "http://127.0.0.1:9/personal"}
    if foreign_target == "claude":
        personal["type"] = "http"
    scenario.edit(foreign_target, "registered", personal)
    updated = _http("http://127.0.0.1:8000/updated")
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}, updated])
        configs_before = {
            target: scenario.path(target).read_bytes() for target in ("claude", "codex")
        }
        lock_before = (scenario.root / "apm.lock.yaml").read_bytes()
        refused = scenario.install()
        assert refused.returncode == 1, refused.stdout + refused.stderr
        for target in ("claude", "codex"):
            assert scenario.path(target).read_bytes() == configs_before[target]
        assert (scenario.root / "apm.lock.yaml").read_bytes() == lock_before
        scenario.edit(
            foreign_target,
            "registered",
            {**personal, "url": "http://127.0.0.1:8000/registered"},
        )
        _success(scenario.install())
        assert scenario.lock().mcp_target_servers[foreign_target] == ["notes"]
        for target in ("claude", "codex"):
            assert urlparse(scenario.servers(target)["notes"]["url"]) == urlparse(updated["url"])


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_metadata_only_replacement_write_retains_registry_receipt(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario], apm_binary_path: Path, target: str
) -> None:
    """Compose replacement-only lock persistence with actual MCP write ownership."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install(targets=target))
    receipts = DeploymentLedgerCodec.mcp_native_hashes(scenario.lock())
    assert receipts[target]["io.example/registered"].startswith("sha256:")
    native_before = scenario.path(target).read_bytes()
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["$schema"] = (
        "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"
    )
    manifest["replace"] = []
    dump_yaml(manifest, scenario.root / "apm.yml")
    _success(scenario.install("--only", "apm", targets=target))
    assert scenario.lock().replacements == []
    assert not scenario.lock().dependencies
    assert DeploymentLedgerCodec.mcp_native_hashes(scenario.lock()) == receipts
    assert scenario.path(target).read_bytes() == native_before
    scenario.declare([])
    _success(scenario.install(targets=target))
    assert scenario.servers(target) == {}


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_self_defined_conflict_is_refused_before_the_registry_write(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    target: str,
) -> None:
    """An unrecorded self-defined collision refuses before any MCP write (#4268)."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.write(target, "http://127.0.0.1:9/personal")
    personal = scenario.servers(target)["notes"]
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}, _http()])
        result = scenario.install(targets=target)
        assert result.returncode == 1, result.stdout + result.stderr
    assert scenario.servers(target) == {"notes": personal}
    lock_path = scenario.root / "apm.lock.yaml"
    assert not lock_path.exists() or not scenario.lock().mcp_target_servers
    scenario.declare([])
    _success(scenario.install(targets=target))
    assert scenario.servers(target) == {"notes": personal}


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_colliding_registry_server_is_refused_before_any_write(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    target: str,
) -> None:
    """A registry server is projected before any write; recorded, it installs again (#4741)."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    personal_url = "http://127.0.0.1:9/personal"
    scenario.write(target, personal_url)
    personal = (
        {"type": "http", "url": personal_url} if target == "claude" else {"url": personal_url}
    )
    scenario.edit(target, "registered", personal)
    before = scenario.path(target).read_bytes()
    other = scenario.path("codex" if target == "claude" else "claude")
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        refused = scenario.install()
        output = " ".join((refused.stdout + refused.stderr).split())
        assert refused.returncode == 1, output
        assert f"conflicts with the existing {target} connection" in output, output
        assert scenario.path(target).read_bytes() == before, output
        assert not other.exists() or "registered" not in other.read_text("utf-8"), output
        lock_path = scenario.root / "apm.lock.yaml"
        assert not lock_path.exists() or not scenario.lock().mcp_target_servers, output

        data = scenario.path(target).read_text(encoding="utf-8")
        if target == "claude":
            document = json.loads(data)
            document["mcpServers"].pop("registered")
            scenario.path(target).write_text(json.dumps(document), encoding="utf-8")
        else:
            document = tomlkit.parse(data)
            document["mcp_servers"].pop("registered")
            scenario.path(target).write_text(tomlkit.dumps(document), encoding="utf-8")
        _success(scenario.install())
        _success(scenario.install())
    assert "registered" in scenario.servers(target)
    assert sorted(scenario.lock().mcp_target_servers) == ["claude", "codex"]


@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("evidence", ["edited", "hashless", "deleted-lock"])
def test_registry_receipt_never_adopts_or_deletes_unverified_native_state(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    target: str,
    evidence: str,
) -> None:
    """Names, registry lookups, and missing locks cannot substitute for an actual-write receipt."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install(targets=target))
        if evidence == "edited":
            scenario.edit(
                target,
                "registered",
                {
                    **scenario.servers(target)["registered"],
                    "url": "http://127.0.0.1:9/personal",
                },
            )
        elif evidence == "hashless":
            lock = scenario.lock()
            DeploymentLedgerCodec.replace_mcp_target_servers(
                lock, lock.mcp_target_servers, native_hashes={}
            )
            lock.write(scenario.root / "apm.lock.yaml")
            scenario.declare([])
            refused = scenario.install(targets=target)
            assert refused.returncode == 1, refused.stdout + refused.stderr
            scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        else:
            (scenario.root / "apm.lock.yaml").unlink()
        before = scenario.path(target).read_bytes()
        repeated = scenario.install(targets=target)
        assert repeated.returncode == (1 if evidence == "edited" else 0)
        assert scenario.path(target).read_bytes() == before
        if evidence != "edited":
            assert DeploymentLedgerCodec.mcp_native_hashes(scenario.lock()) == {}
    scenario.declare([])
    result = scenario.install(targets=target)
    # No longer declared: a proven edit is kept, named and released (#4864 M1, QL (1)).
    assert result.returncode == 0, result.stdout + result.stderr
    if evidence == "edited":
        assert "Kept your edited MCP server 'io.example/registered'" in " ".join(
            result.stdout.split()
        )
    assert scenario.path(target).read_bytes() == before


def test_user_disabled_matching_codex_connection_installs_and_replays_frozen(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """A user's own entry equal to the declaration, only switched off, is no conflict."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    declared = {"name": "notes", "registry": False, "transport": "stdio", "command": "INERT"}
    scenario.declare([declared])
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["executables"] = {"allow": {"notes": {"mcp": True}}}
    dump_yaml(manifest, scenario.root / "apm.yml")
    path = scenario.path("codex")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '# user comment\n[mcp_servers.notes]\ncommand = "INERT"\nenabled = false\n',
        encoding="utf-8",
    )
    before = path.read_bytes()

    # Zero bytes of the user's entry change, and replay and audit agree it is fine.
    _success(scenario.install(targets="codex"))
    assert path.read_bytes() == before
    assert scenario.lock().mcp_target_servers == {}
    lock_before = (scenario.root / "apm.lock.yaml").read_bytes()
    _success(scenario.install("--frozen", targets="codex"))
    _success(scenario.audit())
    assert path.read_bytes() == before
    assert (scenario.root / "apm.lock.yaml").read_bytes() == lock_before

    # A different command stays a conflict on install and on replay.
    scenario.edit("codex", "notes", {"command": "OTHER", "enabled": False})
    edited = path.read_bytes()
    for flags in ((), ("--frozen",)):
        refused = scenario.install(*flags, targets="codex")
        assert refused.returncode == 1, refused.stdout + refused.stderr
        assert path.read_bytes() == edited
    # The CI audit reaches the frozen verdict for the same entry and names it (#4477),
    # and comparing it writes nothing under APM home or the APM cache, even on a
    # CI runner whose APM cache starts empty.
    shutil.rmtree(scenario.isolated.cache_root)
    scenario.isolated.cache_root.mkdir()
    apm_state = _apm_state(scenario.isolated)
    audited = scenario.audit()
    assert audited.returncode == 1, audited.stdout + audited.stderr
    assert "MCP server 'notes' target 'codex'" in audited.stdout + audited.stderr
    assert path.read_bytes() == edited
    assert _apm_state(scenario.isolated) == apm_state


# -- #4864: a refused deselection's leftover retires on this machine's write receipt --

_UPDATED = "http://127.0.0.1:8000/updated"
_PENDING_NOTE = "(claude): pending retirement -- apm.lock.yaml keeps the fingerprint"


def _refuse_deselection(
    scenario: _Scenario, edit: dict[str, Any], *, first: str = "claude", second: str = "codex"
) -> dict:
    """The #4864 repro: ``notes`` deploys to *first*, the user edits it there, then the
    URL changes and ``targets:`` moves it to *second*. The retirement is refused,
    *second* receives it for the first time, and the lock claims ``notes`` for *second*
    only. Returns APM's original render on *first*."""
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = sorted({first, second})
    dump_yaml(manifest, scenario.root / "apm.yml")
    scenario.declare([{**_http(), "targets": [first]}])
    _success(scenario.install(targets=f"{first},{second}"))
    original = scenario.servers(first)["notes"]
    scenario.edit(first, "notes", {**original, **edit})
    scenario.declare([{**_http(_UPDATED), "targets": [second]}])
    refused = scenario.install(targets=f"{first},{second}")
    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    assert "Preserved MCP connection(s) notes" in output, output
    assert scenario.lock().mcp_target_servers == {second: ["notes"]}
    assert scenario.servers(second)["notes"]["url"] == _UPDATED
    return original


def _shape_pending_entry(scenario: _Scenario, shape: str, original: dict) -> None:
    """Put claude's pending entry (or its config) in *shape* after the refusal."""
    config = scenario.path("claude")
    if shape == "unreadable-config":
        config.write_text('{"mcpServers": {"notes": ', encoding="utf-8")
        return
    data = json.loads(config.read_text(encoding="utf-8"))
    servers = data.setdefault("mcpServers", {})
    if shape == "absent":
        del servers["notes"]
    elif shape == "proven":
        servers["notes"] = original
    elif shape == "non-object":
        servers["notes"] = None
    text = json.dumps(data, indent=2) + "\n"
    if shape == "linked-config":
        servers["notes"] = original
        real = config.parent / "real-mcp.json"
        real.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        config.unlink()
        config.symlink_to(real)
        return
    config.write_text(text, encoding="utf-8")


# What audit --ci says about the pending row, and what the next install then does.
_PENDING_SHAPES = {
    "absent": "gone",
    "proven": "retire",
    "edited": "keep",
    "non-object": "keep",
    "unreadable-config": "unreadable",
    "linked-config": "unreadable",
}


@pytest.mark.parametrize(
    ("shape", "declared", "listed"),
    [(shape, True, listed) for listed in (True, False) for shape in sorted(_PENDING_SHAPES)]
    + [("linked-config", False, True), ("unreadable-config", False, True)],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_audit_s_verdict_on_a_pending_row_is_what_install_then_does(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    shape: str,
    declared: bool,
    listed: bool,
) -> None:
    """#6655 class cell: for each shape of a refused deselection's pending claude entry,
    audit --ci's verdict and the next install's outcome agree. A proven entry passes
    audit and is retired; an edited or non-object one fails audit and is kept with a
    warning; an unreadable or linked config fails audit naming it and install stops
    with its own diagnosis, never reading it as absence, also once no MCP server is
    declared at all, and when apm.yml lists no targets (the run resolves them; audit
    and install share mcp_destinations.target_less_selection); an absent one is
    nothing."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if shape == "linked-config" and scenario.user_scope:
        pytest.skip("APM refuses a linked project .mcp.json; ~/.claude.json is the user's")
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    if not listed:
        manifest = load_yaml(scenario.root / "apm.yml")
        manifest.pop("targets", None)
        dump_yaml(manifest, scenario.root / "apm.yml")
        # One harness on disk (codex), so a plain install resolves the targets too;
        # the two-harness world has its own cell.
        shutil.rmtree(scenario.project / ".claude", ignore_errors=True)
    if not declared:
        scenario.declare([])
        scenario.install()
        assert scenario.lock()._pending_mcp_retirements.get("claude") == {"notes"}
    _shape_pending_entry(scenario, shape, original)
    config = scenario.path("claude")
    before = config.read_bytes()
    expected = _PENDING_SHAPES[shape]

    audit = scenario.audit("--no-fail-fast")
    install = scenario.install()

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((install.stdout + install.stderr).split())
    if expected in ("gone", "retire"):
        assert audit.returncode == 0, reported
        assert (_PENDING_NOTE in reported) is (expected == "retire"), reported
        assert install.returncode == 0, output
        assert "notes" not in scenario.servers("claude"), output
    elif expected == "keep":
        assert audit.returncode == 1, reported
        assert "cannot confirm it is the entry APM wrote" in reported, reported
        assert install.returncode == 0, output
        assert "Kept MCP server 'notes'" in output, output
        assert config.read_bytes() == before
    else:
        assert audit.returncode == 1, reported
        assert "cannot read" in reported, reported
        assert install.returncode != 0, output
        assert "Kept MCP server" not in output, output
        assert config.read_bytes() == before


_REMOVES = "the next install removes it"
# What selects the runtimes when the command names none (#6655, QL r5): apm.yml
# targets (listed, empty, or a profile that is not a runtime: intellij), ``apm
# config set target`` (claude,codex or intellij), the harness markers on disk
# (auto-detect), or nothing at all (the ledger and files on disk; at user scope the
# every-runtime default).
_TARGET_SOURCES = (
    "apm-yml",
    "apm-yml-empty",
    "apm-yml-intellij",
    "apm-yml-grok-build",
    "config-target",
    "config-intellij",
    "auto-detect",
    "none",
)
# Sources under which claude is certainly a selected runtime: its held entry stays.
_SELECTS_CLAUDE = frozenset({"apm-yml", "config-target", "auto-detect"})
# auto-detect finds .claude only; with no apm.yml targets the project keeps codex's
# claim on disk out of the run (its config folder is the second harness).


def _select_runtimes_by(scenario: _Scenario, source: str) -> None:
    """Leave *source* as the only thing that selects the runtimes for the run."""
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest.pop("targets", None)
    if source == "apm-yml":
        manifest["targets"] = ["claude", "codex"]
    elif source == "apm-yml-empty":
        manifest["targets"] = []
    elif source == "apm-yml-intellij":
        manifest["targets"] = ["intellij"]
    elif source == "apm-yml-grok-build":
        manifest["targets"] = ["grok-build"]  # a harness that takes no MCP config (#7092)
    dump_yaml(manifest, scenario.root / "apm.yml")
    if source.startswith("config-"):
        value = "intellij" if source == "config-intellij" else "claude,codex"
        configured = scenario.runner.run(
            ("config", "set", "target", value),
            cwd=scenario.project,
            env=scenario.isolated.subprocess_env(overrides={"CLAUDE_CONFIG_DIR": ""}),
            scenario_id="native-mcp-collision-lifecycle",
        )
        assert configured.returncode == 0, configured.stdout + configured.stderr
    base = scenario.isolated.home if scenario.user_scope else scenario.project
    if source == "auto-detect":
        # One harness on disk, the pending runtime's: two would be ambiguous by design.
        (base / ".claude").mkdir(exist_ok=True)
        if not scenario.user_scope:
            shutil.rmtree(scenario.project / ".codex", ignore_errors=True)
    _pin_path(scenario)


def _pin_path(scenario: _Scenario) -> None:
    """Only git on PATH: a host-installed harness CLI never feeds runtime discovery."""
    git = shutil.which("git")
    assert git is not None
    pinned = scenario.isolated.root / "pinned-bin"
    pinned.mkdir(exist_ok=True)
    if not (pinned / "git").exists():
        (pinned / "git").symlink_to(git)
    scenario.environment_overrides["PATH"] = os.pathsep.join([str(pinned), "/usr/bin", "/bin"])


@pytest.mark.parametrize("shape", ["proven", "edited"])
@pytest.mark.parametrize("source", _TARGET_SOURCES)
def test_audit_and_install_agree_on_a_held_entry_whatever_selects_the_runtimes(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    source: str,
    shape: str,
) -> None:
    """#6655 class cell, target-source axis (QL r5): claude's pending ``notes`` row is
    held again by a target-less declaration that renders APM's original entry. Whatever
    selects the runtimes (apm.yml targets listed, empty or intellij, ``apm config
    target``, auto-detect, or nothing: the user-scope every-runtime default; project
    and user scope), with no ``--target`` on the command line: audit --ci says "the
    next install removes it" exactly when the next install removes it, and a declared
    entry identical to its render (proven) is never retired where claude is selected."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    if shape == "proven":
        scenario.edit("claude", "notes", original)
    scenario.declare([_http()])  # notes again, target-less: every selected runtime
    _select_runtimes_by(scenario, source)
    held = scenario.servers("claude")["notes"]

    audit = scenario.audit("--no-fail-fast")
    install = scenario.run("install", "--no-policy")  # the source decides, not a flag

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((install.stdout + install.stderr).split())
    claude = scenario.servers("claude")
    removed = "notes" not in claude
    assert (_REMOVES in reported) is removed, (reported, output)
    if shape == "proven" and (
        source in _SELECTS_CLAUDE or (source == "none" and scenario.user_scope)
    ):
        assert install.returncode == 0, output
        assert not removed, output
        assert claude["notes"] == held, output


@pytest.mark.parametrize("world", ["no-harness", "no-harness-explicit-codex"])
@pytest.mark.parametrize("shape", ["proven", "edited"])
def test_an_undecided_target_world_promises_no_removal_and_install_refuses_unchanged(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    shape: str,
    world: str,
) -> None:
    """#6655 refusal branch (QL): claude's pending ``notes`` row in an MCP-only project
    (.mcp.json committed, no .claude/ or .codex/, apm.yml lists no targets, no
    ``--target``, and the lock's recorded targets drop MCP configs): nothing selects the
    runtimes. audit --ci makes no "the next install removes it" promise, install refuses
    with NoHarnessError, and the config bytes and the pending row are unchanged.
    no-harness-explicit-codex: the current declaration names ``targets: [codex]``; the
    run still selects no runtime, so audit never judges claude's row by that explicit
    list while install refuses before cleanup. (Two harnesses on disk are no longer
    undecided: #5955 T3 deploys to each; see
    test_two_harnesses_without_targets_promise_exactly_the_removal_install_makes.)"""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("an undecided target chain is a project-scope refusal")
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    if shape == "proven":
        scenario.edit("claude", "notes", original)
    explicit = world == "no-harness-explicit-codex"
    scenario.declare([{**_http(), "targets": ["codex"]} if explicit else _http()])
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest.pop("targets", None)
    dump_yaml(manifest, scenario.root / "apm.yml")
    _pin_path(scenario)
    shutil.rmtree(scenario.project / ".codex", ignore_errors=True)
    shutil.rmtree(scenario.project / ".claude", ignore_errors=True)
    before = scenario.path("claude").read_bytes()

    audit = scenario.audit("--no-fail-fast")
    install = scenario.run("install", "--no-policy")

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((install.stdout + install.stderr).split())
    assert _REMOVES not in reported, reported
    assert install.returncode != 0, output
    assert "No harness detected" in output, output
    assert scenario.path("claude").read_bytes() == before, output
    assert not (scenario.project / ".codex").exists(), output
    assert scenario.lock()._pending_mcp_retirements.get("claude") == {"notes"}, output


def test_two_harnesses_without_targets_promise_exactly_the_removal_install_makes(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """#6655 x #5955 T3: claude's proven pending ``notes`` row (its declaration now
    names ``targets: [codex]``) in a project whose apm.yml lists no targets, with
    .claude/ and .codex/ on disk. Install deploys to each harness, so the run selects
    both and the declaration does not select claude: audit --ci promises the removal,
    and install makes exactly that removal and settles the row."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("auto-detected project harnesses are a project-scope world")
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    scenario.edit("claude", "notes", original)
    scenario.declare([{**_http(_UPDATED), "targets": ["codex"]}])  # codex already holds it
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest.pop("targets", None)
    dump_yaml(manifest, scenario.root / "apm.yml")
    (scenario.project / ".claude").mkdir(exist_ok=True)
    _pin_path(scenario)

    audit = scenario.audit("--no-fail-fast")
    install = scenario.run("install", "--no-policy")

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((install.stdout + install.stderr).split())
    assert audit.returncode == 0, reported
    assert _REMOVES in reported, reported
    assert install.returncode == 0, output
    assert "Removed stale MCP server 'notes' from .mcp.json" in output, output
    assert "notes" not in scenario.servers("claude"), output
    assert not scenario.lock()._pending_mcp_retirements.get("claude"), output


def test_a_peer_runtime_retarget_keeps_the_shared_entry_it_declares(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """#6655 (data loss): claude's pending ``notes`` row with APM's render restored in
    the project .mcp.json; the declaration then moves to copilot, whose project MCP
    config is that same .mcp.json. Copilot accepts the identical entry without a new
    write, so the still-declared entry is a held destination: install never deletes
    it (bytes unchanged) and audit --ci never promises its removal."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("copilot shares claude's MCP config file only at project scope")
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    scenario.edit("claude", "notes", original)
    scenario.declare([{**_http(), "targets": ["copilot"]}])
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["claude", "codex", "copilot"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    _pin_path(scenario)
    shared = scenario.path("claude")
    assert scenario.lock()._pending_mcp_retirements.get("claude") == {"notes"}
    entry = json.dumps(scenario.servers("claude")["notes"], sort_keys=True)

    audit = scenario.audit("--no-fail-fast")
    install = scenario.run("install", "--no-policy")

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((install.stdout + install.stderr).split())
    assert _REMOVES not in reported, reported
    assert install.returncode == 0, output
    assert "notes" in scenario.servers("claude"), output
    assert json.dumps(scenario.servers("claude")["notes"], sort_keys=True) == entry, output
    assert shared == scenario.project / ".mcp.json", shared


@pytest.mark.parametrize("write_set", ["scripts-filtered", "undetected", "written"])
def test_a_target_less_entry_is_held_only_where_install_writes_mcp_config(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    write_set: str,
) -> None:
    """#6655 class cell, write-set axis (QL r6): at user scope, with no targets anywhere
    and no ``--target``, a target-less declaration rendering claude's proven pending
    entry holds it only when install writes MCP config to claude. Scripts naming only
    kiro (claude installed but filtered out) or no claude on this machine: install
    removes the entry and audit --ci promises exactly that. Claude installed and
    unfiltered (the negative control): the entry is held, never promised away."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if not scenario.user_scope:
        pytest.skip("the discovered write set is the user scope's default")
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    scenario.edit("claude", "notes", original)
    scenario.declare([_http()])  # notes again, target-less
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest.pop("targets", None)
    if write_set == "scripts-filtered":
        manifest["scripts"] = {"chat": "kiro chat"}  # kiro is always present at user scope
    dump_yaml(manifest, scenario.root / "apm.yml")
    _pin_path(scenario)  # no claude binary: only the home folder says claude is here
    claude_home = scenario.isolated.home / ".claude"
    if write_set == "undetected":
        shutil.rmtree(claude_home, ignore_errors=True)
    else:
        claude_home.mkdir(exist_ok=True)

    audit = scenario.audit("--no-fail-fast")
    install = scenario.run("install", "--no-policy")

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((install.stdout + install.stderr).split())
    assert install.returncode == 0, output
    removed = "notes" not in scenario.servers("claude")
    assert (_REMOVES in reported) is removed, (reported, output)
    assert removed is (write_set != "written"), output


def _bundle_serving(scenario: _Scenario, name: str, entry: dict[str, Any]) -> Path:
    """Pack a local bundle whose authored .mcp.json ships *entry* as *name* (#3955)."""
    producer = scenario.isolated.work_root / "mcp-bundle"
    producer.mkdir(parents=True, exist_ok=True)
    (producer / "apm.yml").write_text(
        "name: mcp-bundle\nversion: 1.0.0\ndescription: m\nlicense: MIT\n"
        "targets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    (producer / ".mcp.json").write_text(json.dumps({"mcpServers": {name: entry}}), "utf-8")
    skill = producer / ".apm" / "skills" / "ms" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("---\nname: ms\ndescription: s\n---\n\nSkill.\n", encoding="utf-8")
    (producer / ".claude").mkdir(exist_ok=True)
    env = scenario.isolated.subprocess_env(overrides={"CLAUDE_CONFIG_DIR": ""})
    for args in (("install", "--no-policy"), ("pack", "-o", str(producer.parent / "out"))):
        done = scenario.runner.run(args, cwd=producer, env=env, scenario_id="mcp-bundle")
        assert done.returncode == 0, done.stdout + done.stderr
    return producer.parent / "out" / "mcp-bundle-1.0.0"


@pytest.mark.parametrize("work", [False, True], ids=["no-op-world", "with-package-work"])
@pytest.mark.parametrize("decoy", [False, True], ids=["no-decoy", "home-apm-yml-decoy"])
def test_a_retained_only_install_holds_a_bundle_entry_only_where_it_writes(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    decoy: bool,
    work: bool,
) -> None:
    """#6655 class cell, retained-only run (QL r8): at user scope ~/.apm/apm.yml
    declares no MCP server (this install integrates none) while a local bundle owns
    ``notes`` (retained) rendering claude's proven pending entry. ~/.apm/apm.yml has
    no targets and its scripts name only kiro, so claude (installed) is filtered out
    of the write set: install removes the pending entry and audit --ci promises it.
    A decoy $HOME/apm.yml selecting claude never changes that decision. The
    with-package twin also declares a new local skill package, so the run has
    package work to do and cannot take the no-op path: it reaches the retained-only
    MCP retirement and pins its held check."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if not scenario.user_scope:
        pytest.skip("the retained-only fallback misreads the user scope's manifest")
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    scenario.edit("claude", "notes", original)
    bundle = _bundle_serving(scenario, "notes", original)
    _success(scenario.install(str(bundle), targets="kiro"))  # the bundle owns notes elsewhere
    scenario.edit("claude", "notes", original)
    scenario.declare([])
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest.pop("targets", None)
    manifest["scripts"] = {"chat": "kiro chat"}
    if work:  # package work for this run: never a no-op; no MCP in it
        package = LocalPackageFactory(scenario.isolated.work_root / "packages").create("work")
        manifest.setdefault("dependencies", {})["apm"] = [str(package.root)]
    dump_yaml(manifest, scenario.root / "apm.yml")
    if decoy:
        dump_yaml(
            {"name": "decoy", "version": "1.0.0", "targets": ["claude"]},
            scenario.isolated.home / "apm.yml",
        )
    _pin_path(scenario)
    (scenario.isolated.home / ".claude").mkdir(exist_ok=True)
    pending = scenario.lock()._pending_mcp_retirements.get("claude")

    audit = scenario.audit("--no-fail-fast")
    install = scenario.run("install", "--no-policy")

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((install.stdout + install.stderr).split())
    assert pending == {"notes"}, (pending, output)
    assert install.returncode == 0, output
    removed = "notes" not in scenario.servers("claude")
    assert (_REMOVES in reported) is removed, (reported, output)
    assert removed, output


_NO_OP = "No changes -- install state already up to date"


@pytest.mark.parametrize("world", ["proven", "held", "edited"])
def test_a_pending_row_settles_then_the_next_install_is_a_no_op(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    world: str,
) -> None:
    """#6655 convergence through the full pipeline (``scenario.install`` passes
    ``--target``, so the fast path never decides here; the fast path's own decision is
    pinned by test_the_install_fast_path_settles_a_pending_row). proven: install #1
    retires claude's entry, install #2 reports no changes. held (a target-less
    declaration renders the same entry): install #1 settles the row and keeps the
    entry, install #2 reports no changes. edited (ownership refused; audit fails
    kept-mcp-entries): both installs keep and name the entry with the row pending,
    and the pipeline's summary is "No changes" beside the Kept line."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    if world != "edited":
        scenario.edit("claude", "notes", original)
    if world == "held":
        scenario.declare([_http(), {**_http(_UPDATED), "targets": ["codex"]}])
        scenario.declare([{**_http(), "targets": ["claude", "codex"]}])

    first = scenario.install()
    second = scenario.install()

    one = " ".join((first.stdout + first.stderr).split())
    two = " ".join((second.stdout + second.stderr).split())
    assert first.returncode == 0 and second.returncode == 0, (one, two)
    pending = scenario.lock()._pending_mcp_retirements.get("claude")
    if world == "edited":
        assert scenario.servers("claude")["notes"] != original, two
        assert pending == {"notes"}, (one, two)
        for run in (one, two):
            assert "Kept MCP server 'notes'" in run, run
            assert _NO_OP in run, run
        return
    assert _NO_OP not in one, one
    assert not pending, (one, two)
    assert ("notes" in scenario.servers("claude")) is (world == "held"), (one, two)
    assert _NO_OP in two, two


@pytest.mark.parametrize("shape", ["proven", "edited"])
def test_a_user_ledger_without_codex_never_retires_a_codex_entry_held_by_a_target_less_server(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    shape: str,
) -> None:
    """#6655 class cell, ledger axis (PGM r5 a): at user scope the ledger holds claude
    and copilot, and codex's pending ``notes`` row is held again by a target-less
    declaration rendering APM's original entry. With no targets anywhere and codex
    installed, the run writes codex's MCP config whatever the ledger records: audit
    --ci says "the next install removes it" exactly when the next install removes it,
    and a proven (identical) held entry is never retired."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if not scenario.user_scope:
        pytest.skip("the every-runtime default and its ledger are the user scope's")
    original = _refuse_deselection(scenario, {"url": _PERSONAL}, first="codex", second="claude")
    _success(scenario.install(targets="claude,copilot"))  # the ledger: claude and copilot
    assert scenario.lock()._pending_mcp_retirements.get("codex") == {"notes"}
    if shape == "proven":
        scenario.edit("codex", "notes", original)
    scenario.declare([_http()])  # notes again, target-less: every selected runtime
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest.pop("targets", None)
    dump_yaml(manifest, scenario.root / "apm.yml")
    _pin_path(scenario)
    # codex is installed on this machine (an APM-managed runtime), so the run writes
    # codex's MCP config (QL r6: held only within install's write set). The
    # not-written twin is test_a_target_less_entry_is_held_only_where_install_writes_
    # mcp_config[user-undetected].
    runtime = scenario.isolated.config_root / "runtimes" / "codex"
    runtime.parent.mkdir(parents=True, exist_ok=True)
    runtime.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    runtime.chmod(0o755)
    held = scenario.servers("codex")["notes"]

    audit = scenario.audit("--no-fail-fast")
    install = scenario.run("install", "--no-policy")

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((install.stdout + install.stderr).split())
    codex = scenario.servers("codex")
    removed = "notes" not in codex
    assert (_REMOVES in reported) is removed, (reported, output)
    if shape == "proven":
        assert install.returncode == 0, output
        assert not removed, output
        assert dict(codex["notes"]) == dict(held), output


_TARGET_LINES = ("Targeting specific runtime", "Targets: ", "Detected runtimes")


def test_audit_says_nothing_about_targets_and_install_says_it_once(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """#6655 r7: audit resolves the MCP write set silently (it judges, never announces),
    and the install that holds a pending row resolves it once, so its target line is
    printed exactly once."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    scenario.edit("claude", "notes", original)

    audit = scenario.audit("--no-fail-fast")
    install = scenario.install()

    reported = audit.stdout + audit.stderr
    output = install.stdout + install.stderr
    assert not [
        line for line in reported.splitlines() if line.lstrip("[i] ").startswith(_TARGET_LINES)
    ], reported
    assert install.returncode == 0, output
    announced = [line for line in output.splitlines() if any(t in line for t in _TARGET_LINES)]
    assert len(announced) == 1, output


@pytest.mark.parametrize("world", ["proven", "edited"])
def test_the_install_fast_path_settles_a_pending_row(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    world: str,
) -> None:
    """#6655 (QL): a bare ``apm install`` (the only argv the fast path takes) never
    decides a pending MCP retirement is a no-op. proven: install #1's fast path
    declines on kept-mcp-entries and retires the entry audit promised; install #2 is
    the fast path's no-op. edited (ownership refused): the row stays pending, so every
    bare install declines to the full run, which keeps and names the entry."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("the fast path takes the bare project argv")
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    if world == "proven":
        scenario.edit("claude", "notes", original)
    scenario.environment_overrides["APM_INSTALL_FAST_PATH"] = "trace"

    first = scenario.run("install")
    second = scenario.run("install")

    said = [r.stdout + r.stderr for r in (first, second)]
    declined = "install fast path: full run (audit: kept-mcp-entries)"
    pending = scenario.lock()._pending_mcp_retirements.get("claude")
    assert first.returncode == 0 and second.returncode == 0, said
    assert declined in said[0], said[0]
    if world == "edited":
        assert declined in said[1], said[1]
        assert pending == {"notes"}, said
        assert scenario.servers("claude")["notes"] != original, said[1]
        assert "Kept MCP server 'notes'" in said[1], said[1]
        return
    assert "notes" not in scenario.servers("claude"), said[0]
    assert not pending, said
    assert "install fast path: no-op" in said[1], said[1]


def test_a_refused_deselection_retires_the_entry_once_apm_s_render_is_restored(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """Restoring APM's previous render (the old URL) lets the next complete install
    retire the unclaimed claude entry; audit notes the pending retirement first (and
    passes), codex is untouched, and the result converges."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    original = _refuse_deselection(scenario, {"url": "http://127.0.0.1:9/personal"})
    scenario.edit("claude", "notes", original)
    codex_before = scenario.path("codex").read_bytes()

    audit = scenario.audit("--no-fail-fast")
    reported = " ".join((audit.stdout + audit.stderr).split())
    # The lockfile's pending row speaks for the entry, on every machine (#4864).
    assert audit.returncode == 0, reported
    assert reported.count(_PENDING_NOTE) == 1, reported
    assert "the next install removes it" in reported, reported

    retired = scenario.install()

    _success(retired)
    assert "notes" not in scenario.servers("claude")
    assert scenario.path("codex").read_bytes() == codex_before
    assert scenario.lock().mcp_target_servers == {"codex": ["notes"]}
    _success(scenario.install())
    assert scenario.path("codex").read_bytes() == codex_before
    _success(scenario.audit())


@pytest.mark.parametrize("receipt", [True, False], ids=["receipt", "no-receipt"])
@pytest.mark.parametrize("package", [True, False], ids=["with-package", "no-package-control"])
def test_a_refused_deselection_retires_through_a_package_lock_rebuild(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    receipt: bool,
    package: bool,
) -> None:
    """#6655 Copilot _deployment_legacy:187 (FTHrq): with an ordinary APM dependency in
    the same install, LockfilePhase rebuilds the lock; the pending claude row and its
    marker must survive that rebuild, so once APM's render is restored the next complete
    install still retires the leftover even without this machine's write receipt."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    original = _refuse_deselection(scenario, {"url": "http://127.0.0.1:9/personal"})
    if package:
        owner = LocalPackageFactory(scenario.isolated.work_root / "packages").create("owner")
        _success(scenario.install(str(owner.root), targets="claude,codex"))
        assert scenario.lock().dependencies
    assert "notes" in scenario.lock()._pending_mcp_retirements.get("claude", set())
    scenario.edit("claude", "notes", original)
    if not receipt:
        for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
            shutil.rmtree(receipts)
    codex_before = scenario.path("codex").read_bytes()

    retired = scenario.install()

    _success(retired)
    assert "notes" not in scenario.servers("claude")
    assert scenario.path("codex").read_bytes() == codex_before
    assert scenario.lock().mcp_target_servers == {"codex": ["notes"]}


@pytest.mark.parametrize(
    "edit",
    [{"url": _UPDATED}, {"url": "http://127.0.0.1:9/personal"}],
    ids=["copy-of-the-codex-render", "user-edit"],
)
def test_a_refused_deselection_keeps_and_reports_an_entry_apm_did_not_write_last(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    edit: dict[str, Any],
) -> None:
    """An entry that is not exactly what APM last wrote to claude (a copy of codex's
    new render, or the user's own edit) is never retired: it is kept, reported by
    install and by audit, and codex is untouched."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    _refuse_deselection(scenario, edit)
    kept = scenario.servers("claude")["notes"]
    codex_before = scenario.path("codex").read_bytes()

    result = scenario.install()

    output = " ".join((result.stdout + result.stderr).split())
    assert scenario.servers("claude")["notes"] == kept
    assert scenario.path("codex").read_bytes() == codex_before
    assert "Kept MCP server 'notes'" in output, output
    assert "confirm no kept MCP entry remains" in output, output
    audit = scenario.audit("--no-fail-fast")
    reported = " ".join((audit.stdout + audit.stderr).split())
    assert audit.returncode != 0, reported
    assert "cannot confirm it is the entry APM wrote" in reported, reported
    assert "(claude)" in reported, reported


@pytest.mark.parametrize(
    "flags",
    [("--runtime", "codex"), ("--frozen",), ("<named-package>",), ("--exclude", "claude")],
    ids=["runtime-narrowed", "frozen", "named-package", "claude-excluded"],
)
def test_a_partial_install_never_retires_a_refused_deselection_s_leftover(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    flags: tuple[str, ...],
) -> None:
    """Only a complete install retires the leftover. Under --runtime the lock's claims
    cover one runtime, --frozen never removes, ``apm install <pkg>`` integrates only
    the named package, and --exclude claude leaves claude's config alone: the claude
    entry stays even though its record proves it, and nothing reports its removal. The
    next complete install retires it."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if flags == ("<named-package>",):
        package = LocalPackageFactory(scenario.isolated.work_root / "packages").create("other-pkg")
        flags = (str(package.root),)
    original = _refuse_deselection(scenario, {"url": "http://127.0.0.1:9/personal"})
    scenario.edit("claude", "notes", original)
    codex_before = scenario.path("codex").read_bytes()

    partial = scenario.install(*flags)

    output = " ".join((partial.stdout + partial.stderr).split())
    assert partial.returncode == 0, output
    assert scenario.servers("claude")["notes"] == original
    assert scenario.path("codex").read_bytes() == codex_before
    assert "Removed 1 stale MCP server" not in output, output
    complete = scenario.install()
    assert complete.returncode == 0, complete.stdout + complete.stderr
    assert "notes" not in scenario.servers("claude")
    assert scenario.path("codex").read_bytes() == codex_before


def test_a_refused_deselection_retires_on_a_machine_without_its_write_receipt(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """#4864: the committed lock alone lets the restored claude entry retire. On a machine
    with no MCP write receipt (a fresh runner or another developer), the lock still
    records claude's pending claim and the baseline APM rendered for it, so once the
    user restores APM's render (the old URL) a complete install removes it. codex keeps
    the new render and the result converges."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    original = _refuse_deselection(scenario, {"url": "http://127.0.0.1:9/personal"})
    scenario.edit("claude", "notes", original)
    codex_before = scenario.path("codex").read_bytes()
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)

    retired = scenario.install()

    _success(retired)
    assert "notes" not in scenario.servers("claude"), scenario.servers("claude")
    assert scenario.path("codex").read_bytes() == codex_before
    assert scenario.lock().mcp_target_servers == {"codex": ["notes"]}
    _success(scenario.install())
    assert scenario.path("codex").read_bytes() == codex_before


@pytest.mark.parametrize("receipt", [True, False], ids=["receipt", "no-receipt"])
@pytest.mark.parametrize("state", ["restored", "edited"])
def test_audit_and_frozen_read_a_pending_retirement_with_or_without_a_write_receipt(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    state: str,
    receipt: bool,
) -> None:
    """#4864: audit reads the lockfile's pending row the same way on every machine. An
    entry that still matches its recorded fingerprint is one informational note and the
    audit passes; an edited entry is the kept-entry finding, and the next install keeps
    it with one warning. install --frozen writes nothing, and the lock row stays
    byte-identical."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    original = _refuse_deselection(scenario, {"url": "http://127.0.0.1:9/personal"})
    if state == "restored":
        scenario.edit("claude", "notes", original)
    if not receipt:
        for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
            shutil.rmtree(receipts)
    lock_path = scenario.root / "apm.lock.yaml"
    lock_before = lock_path.read_bytes()
    claude_before = scenario.path("claude").read_bytes()

    audit = scenario.audit("--no-fail-fast")
    frozen = scenario.install("--frozen")

    reported = " ".join((audit.stdout + audit.stderr).split())
    _success(frozen)
    assert lock_path.read_bytes() == lock_before
    assert scenario.path("claude").read_bytes() == claude_before
    if state == "restored":
        assert audit.returncode == 0, reported
        assert reported.count(_PENDING_NOTE) == 1, reported
        assert "the next install removes it" in reported, reported
        return
    assert audit.returncode == 1, reported
    assert _PENDING_NOTE not in reported, reported
    assert (
        "MCP server 'notes' in .mcp.json (claude): APM no longer deploys it there and "
        "cannot confirm it is the entry APM wrote"
        if not scenario.user_scope
        else "(claude): APM no longer deploys it there and cannot confirm it is the entry"
    ) in reported, reported
    assert reported.count("cannot confirm it is the entry APM wrote") == 1, reported
    kept = scenario.install()
    output = " ".join((kept.stdout + kept.stderr).split())
    _success(kept)
    assert output.count("[!] Kept MCP server 'notes'") == 1, output
    assert scenario.path("claude").read_bytes() == claude_before
    assert lock_path.read_bytes() == lock_before


@pytest.mark.parametrize("stored", [None, "", "garbage"], ids=["absent", "empty", "malformed"])
def test_audit_fails_an_mcp_row_no_claim_or_pending_retirement_covers(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    stored: str | None,
) -> None:
    """Negative control for the pending note: a claude row outside the claims with no
    usable fingerprint (none, empty or malformed; Copilot _deployment_legacy:167) is no
    pending retirement, config-consistency fails on it, and the printed remedy converges
    without touching the claude entry."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    _refuse_deselection(scenario, {"url": "http://127.0.0.1:9/personal"})
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)
    lock_path = scenario.root / "apm.lock.yaml"
    document = load_yaml(lock_path)
    for row in document["deployments"]:
        if row.get("runtime") == "claude":
            row.pop("content_hash")
            if stored is not None:
                row["content_hash"] = stored
    dump_yaml(document, lock_path)

    audit = scenario.audit("--no-fail-fast")

    reported = " ".join((audit.stdout + audit.stderr).split())
    assert audit.returncode == 1, reported
    assert _PENDING_NOTE not in reported, reported
    assert (
        "MCP server 'notes' (claude): apm.lock.yaml records a deployment that no claim "
        "and no pending retirement covers"
    ) in reported, reported
    # The printed remedy converges: install rewrites the lockfile without the row.
    rc, report = _audit_json(scenario)
    assert rc == 1, report
    message = _failed(report)["config-consistency"]["message"]
    command = "apm install -g" if scenario.user_scope else "apm install"
    assert message.endswith(f"run '{command}' to rewrite apm.lock.yaml"), report
    claude_before = scenario.path("claude").read_bytes()
    _success(scenario.install())
    _success(scenario.audit())
    assert scenario.path("claude").read_bytes() == claude_before


def test_a_user_scope_audit_of_an_edited_pending_row_names_the_user_scope_remedy(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """#6655 Copilot kept_mcp_audit:113: a refused deselection's edited entry is a
    kept-mcp-entries finding from the lockfile's pending row alone (no write receipt).
    At user scope the remedy names ``apm install -g`` in the text and in the JSON.
    Followed as printed (remove the kept entry, then run the command verbatim where the
    audit ran, APM_HOME) it installs at user scope, deploys no project MCP config there,
    settles the pending row, and the next audit passes."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if not scenario.user_scope:
        pytest.skip("the project remedy is 'apm install' either way")
    _refuse_deselection(scenario, {"url": "http://127.0.0.1:9/personal"})
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)
    claude_before = scenario.path("claude").read_bytes()

    text = scenario.audit("--no-fail-fast")
    rc, report = _audit_json(scenario)

    reported = " ".join((text.stdout + text.stderr).split())
    # The table wraps the message across cells; read it without the borders.
    unwrapped = " ".join((text.stdout + text.stderr).replace("|", " ").split())
    assert text.returncode == 1, reported
    assert "run 'apm install -g' to forget the record" in unwrapped, reported
    assert "run 'apm install' to" not in unwrapped, reported
    assert rc == 1, report
    kept = _failed(report)["kept-mcp-entries"]
    printed = [item["command"] for item in kept["remediations"]]
    assert printed == ["apm install -g"], kept
    # The remedy as printed: remove the kept entry you no longer use, then run the
    # command verbatim where the audit ran.
    data = json.loads(claude_before)
    del data["mcpServers"]["notes"]
    scenario.path("claude").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    environment = scenario.isolated.subprocess_env(
        overrides={"CLAUDE_CONFIG_DIR": "", "CODEX_HOME": str(scenario.isolated.home / ".codex")}
    )
    remedy = scenario.runner.run(
        tuple(shlex.split(printed[0])[1:]),
        cwd=scenario.root,
        env=environment,
        scenario_id="native-mcp-collision-lifecycle",
    )
    output = " ".join((remedy.stdout + remedy.stderr).split())
    _success(remedy)
    assert "Installing to user scope" in output, output
    assert not (scenario.root / ".mcp.json").exists(), output
    assert not (scenario.root / ".codex").exists(), output
    assert "notes" not in scenario.servers("claude"), output
    assert not scenario.lock()._pending_mcp_retirements.get("claude"), output
    _success(scenario.audit())


def test_the_stray_row_remedy_keeps_its_scope_when_the_audit_replay_fails(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """#6655 review fold: when audit --ci's prepared replay fails (claims is None),
    the stray MCP row's remedy still names the user scope. The locked package's
    source and apm_modules are gone, so the replay cannot materialize it; the
    printed command, run verbatim where the audit ran (APM_HOME), never treats
    APM_HOME as a project or deploys project MCP config there."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if not scenario.user_scope:
        pytest.skip("the project remedy is 'apm install' either way")
    _refuse_deselection(scenario, {"url": "http://127.0.0.1:9/personal"})
    owner = LocalPackageFactory(scenario.isolated.work_root / "packages").create("owner")
    _success(scenario.install(str(owner.root), targets="claude,codex"))
    assert scenario.lock().dependencies
    shutil.rmtree(owner.root)
    shutil.rmtree(scenario.root / "apm_modules", ignore_errors=True)
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)
    lock_path = scenario.root / "apm.lock.yaml"
    document = load_yaml(lock_path)
    for row in document["deployments"]:
        if row.get("runtime") == "claude":
            row.pop("content_hash", None)
    dump_yaml(document, lock_path)
    claude_before = scenario.path("claude").read_bytes()

    rc, report = _audit_json(scenario)

    assert rc == 1, report
    consistency = _failed(report)["config-consistency"]
    # The replay failed, so config-consistency judged without claims.
    assert consistency["message"].startswith("not verified: the install replay failed"), report
    assert "no claim and no pending retirement covers" in " ".join(consistency["details"]), report
    printed = [item["command"] for item in consistency["remediations"]]
    assert printed == ["apm install -g"], consistency
    environment = scenario.isolated.subprocess_env(
        overrides={"CLAUDE_CONFIG_DIR": "", "CODEX_HOME": str(scenario.isolated.home / ".codex")}
    )
    remedy = scenario.runner.run(
        tuple(shlex.split(printed[0])[1:]),
        cwd=scenario.root,
        env=environment,
        scenario_id="native-mcp-collision-lifecycle",
    )
    output = " ".join((remedy.stdout + remedy.stderr).split())
    assert "Installing to user scope" in output, output
    assert not (scenario.root / ".mcp.json").exists(), output
    assert not (scenario.root / ".codex").exists(), output
    assert scenario.path("claude").read_bytes() == claude_before, output


@pytest.mark.parametrize("rebuild", [False, True], ids=["no-package", "with-package"])
def test_a_pending_retirement_survives_removing_the_last_mcp_declaration(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    rebuild: bool,
) -> None:
    """#6655 Copilot _deployment_legacy:160 and :200: after a refused claude
    deselection the user removes the last MCP declaration. That install leaves no
    claim, so the lock has an empty mcp_target_servers map, while claude's pending row
    stays: the edited entry is kept. with-package also declares a local package, so
    install rebuilds the lock from its dependencies and carries only the pending rows
    into it. Either way the written lock still records the map, so a reread keeps the
    row; once APM's render is restored, a complete install on a machine without the
    write receipt still retires it, and a repeat install converges."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    original = _refuse_deselection(scenario, {"url": "http://127.0.0.1:9/personal"})
    scenario.declare([])
    if rebuild:
        package = LocalPackageFactory(scenario.isolated.work_root / "packages").create("work")
        manifest = load_yaml(scenario.root / "apm.yml")
        manifest.setdefault("dependencies", {})["apm"] = [str(package.root)]
        dump_yaml(manifest, scenario.root / "apm.yml")

    removed = scenario.install()

    _success(removed)
    assert scenario.lock().mcp_target_servers == {}
    written = load_yaml(scenario.root / "apm.lock.yaml")
    assert written.get("mcp_target_servers") == {}, written
    assert scenario.lock()._pending_mcp_retirements.get("claude") == {"notes"}, written
    # The fingerprinted claude row stays in the committed lock.
    rows = load_yaml(scenario.root / "apm.lock.yaml").get("deployments", [])
    assert [
        row.get("content_hash") is not None for row in rows if row.get("runtime") == "claude"
    ] == [True], rows
    assert scenario.servers("claude")["notes"] != original
    scenario.edit("claude", "notes", original)
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)

    retired = scenario.install()

    output = " ".join((retired.stdout + retired.stderr).split())
    _success(retired)
    assert "notes" not in scenario.servers("claude"), output
    assert scenario.lock()._pending_mcp_retirements.get("claude", set()) == set()
    claude_after = scenario.path("claude").read_bytes()
    _success(scenario.install())
    assert scenario.path("claude").read_bytes() == claude_after
    _success(scenario.audit())


def test_the_printed_stray_row_remedy_converges_when_run_verbatim(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """#6655 Copilot kept_mcp_audit:171: the config-consistency remedy for a stray MCP
    row names the command for this scope. Run verbatim where the audit ran (the user
    lockfile's root is APM_HOME), it rewrites the lockfile without the row, deploys
    no project MCP config there, leaves the claude entry untouched, and the rerun
    audit passes. A user-scope remedy without -g would treat APM_HOME as a project."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    _refuse_deselection(scenario, {"url": "http://127.0.0.1:9/personal"})
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)
    lock_path = scenario.root / "apm.lock.yaml"
    document = load_yaml(lock_path)
    for row in document["deployments"]:
        if row.get("runtime") == "claude":
            row.pop("content_hash")
    dump_yaml(document, lock_path)
    claude_before = scenario.path("claude").read_bytes()
    codex_before = scenario.path("codex").read_bytes()

    rc, report = _audit_json(scenario)

    assert rc == 1, report
    message = _failed(report)["config-consistency"]["message"]
    printed = re.findall(r"run '(apm [^']+)'", message)
    assert len(printed) == 1, message
    expected = "apm install -g" if scenario.user_scope else "apm install"
    assert printed[0] == expected, message
    environment = scenario.isolated.subprocess_env(
        overrides={"CLAUDE_CONFIG_DIR": "", "CODEX_HOME": str(scenario.isolated.home / ".codex")}
    )
    remedy = scenario.runner.run(
        tuple(shlex.split(printed[0])[1:]),
        cwd=scenario.root,
        env=environment,
        scenario_id="native-mcp-collision-lifecycle",
    )
    _success(remedy)
    if scenario.user_scope:
        # No project-scope MCP config deployed into APM_HOME.
        assert not (scenario.root / ".mcp.json").exists(), remedy.stdout
        assert not (scenario.root / ".codex").exists(), remedy.stdout
    assert scenario.path("claude").read_bytes() == claude_before
    assert scenario.path("codex").read_bytes() == codex_before
    assert "claude" not in {
        row.get("runtime") for row in load_yaml(lock_path).get("deployments", [])
    }
    _success(scenario.audit())


def _switch_harness(scenario: _Scenario, edit: dict[str, Any]) -> dict:
    """A harness switch through apm.yml: ``notes`` (no server-level ``targets:``)
    deploys to claude, the user edits it there to the URL the next declaration
    names, then apm.yml moves to codex with that declaration. The retirement is
    refused and the lock keeps claude's fingerprint as a pending row whose stored
    declaration names no target. Returns APM's original claude render."""
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["claude"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    scenario.declare([_http()])
    _success(scenario.run("install", "--no-policy"))
    original = scenario.servers("claude")["notes"]
    scenario.edit("claude", "notes", {**original, **edit})
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["codex"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    scenario.declare([_http(_UPDATED)])
    refused = scenario.run("install", "--no-policy")
    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    lock = scenario.lock()
    assert "notes" in lock._pending_mcp_retirements.get("claude", set()), lock
    assert "targets" not in lock.mcp_configs["notes"], lock.mcp_configs
    return original


@pytest.mark.parametrize("state", ["hand-edited", "restored"])
def test_a_pending_retirement_without_declared_targets_is_judged_by_its_fingerprint(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    state: str,
) -> None:
    """#4864 (T-B' #6726): after a harness switch the pending claude row's stored
    declaration names no target, and the user's hand edit equals the new
    declaration's render. Only the recorded fingerprint proves the entry: the
    hand-edited entry is kept with one warning on every machine, and the entry
    restored to APM's render is retired."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    original = _switch_harness(scenario, {"url": _UPDATED})
    if state == "restored":
        scenario.edit("claude", "notes", original)
    claude_before = scenario.path("claude").read_bytes()
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)

    audit = scenario.audit("--no-fail-fast")
    result = scenario.run("install", "--no-policy")

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((result.stdout + result.stderr).split())
    _success(result)
    if state == "restored":
        assert reported.count(_PENDING_NOTE) == 1, reported
        assert "notes" not in scenario.servers("claude"), output
        return
    assert audit.returncode == 1, reported
    assert _PENDING_NOTE not in reported, reported
    assert scenario.path("claude").read_bytes() == claude_before, output
    assert output.count("[!] Kept MCP server 'notes'") == 1, output


def test_a_lockless_restart_never_retires_a_refused_deselection_s_leftover(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """With apm.lock.yaml deleted, the next complete install has no lock claims to judge
    the leftover against: the claude entry stays even though its record proves it, and
    nothing reports its removal."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    original = _refuse_deselection(scenario, {"url": "http://127.0.0.1:9/personal"})
    scenario.edit("claude", "notes", original)
    (scenario.root / "apm.lock.yaml").unlink()

    restarted = scenario.install()

    output = " ".join((restarted.stdout + restarted.stderr).split())
    assert restarted.returncode == 0, output
    assert scenario.servers("claude")["notes"] == original
    assert scenario.servers("codex")["notes"]["url"] == _UPDATED
    assert "Removed 1 stale MCP server" not in output, output


# -- #4864 I3 (record v10): frozen install and audit give one verdict on kept MCP claims --

_PERSONAL = "http://127.0.0.1:9/personal"
_KEPT_REMEDY = (
    "1 kept MCP entry APM cannot prove it wrote -- remove each from its file, then run "
    "'apm install' to confirm no kept MCP entry remains"
)
_FOREIGN_INSTALLATION = "0123456789abcdef0123456789abcdef"


def _kept_remedy(scenario: _Scenario) -> str:
    return (
        _KEPT_REMEDY.replace("'apm install'", "'apm install -g'")
        if scenario.user_scope
        else _KEPT_REMEDY
    )


def _kept_state(scenario: _Scenario, kept: str, first: str) -> str:
    """``targets:`` drops *first*, whose entry the user edited: the refusal keeps the lock's
    claim on *first* (#4792). Then this machine's evidence is made *kept*: this
    installation's receipt, none, or another installation's. Returns the other runtime."""
    second = "claude" if first == "codex" else "codex"
    pair = ",".join(sorted({first, second}))
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = sorted({first, second})
    dump_yaml(manifest, scenario.root / "apm.yml")
    scenario.declare([_http()])
    _success(scenario.install(targets=pair))
    scenario.edit(first, "notes", {**scenario.servers(first)["notes"], "url": _PERSONAL})
    scenario.declare([{**_http(), "targets": [second]}])
    refused = scenario.install(targets=pair)
    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    assert "Preserved MCP connection(s) notes" in output, output
    assert scenario.lock().mcp_target_servers == {first: ["notes"], second: ["notes"]}
    if kept == "unreceipted":
        shutil.rmtree(scenario.isolated.config_root / "deployment-receipts" / "mcp")
    elif kept == "other-installation":
        root = scenario.isolated.home if scenario.user_scope else scenario.project
        (root / ".apm-local" / "installation").write_text(_FOREIGN_INSTALLATION, encoding="utf-8")
    return second


def _audit_json(scenario: _Scenario) -> tuple[int, dict]:
    result = scenario.audit("--no-fail-fast", "-f", "json")
    return result.returncode, json.loads(result.stdout)


def _failed(report: dict) -> dict[str, dict]:
    return {check["name"]: check for check in report["checks"] if not check["passed"]}


@pytest.mark.parametrize("first", ["claude", "cursor", "codex"])
@pytest.mark.parametrize("kept", ["edited", "unreceipted", "other-installation"])
def test_frozen_install_and_audit_give_one_verdict_on_a_kept_mcp_entry(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    kept: str,
    first: str,
) -> None:
    """On the same kept claim both commands exit 1 under kept-mcp-entries alone (the
    edited entry would also be native-mcp-drift), with the same remedy and detail,
    naming the entry without its values; frozen refuses before any write."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    pair = sorted({first, _kept_state(scenario, kept, first)})
    before = {target: scenario.path(target).read_bytes() for target in pair}
    lock_before = (scenario.root / "apm.lock.yaml").read_bytes()

    frozen = scenario.install("--frozen", targets=",".join(pair))
    rc, report = _audit_json(scenario)

    output = frozen.stdout + frozen.stderr
    failed = _failed(report)
    assert frozen.returncode == 1, output
    assert rc == 1, report
    assert set(failed) == {"kept-mcp-entries"}, failed
    check = failed["kept-mcp-entries"]
    assert check["message"] == _kept_remedy(scenario), check
    # The machine-readable remedy names the command the message names, -g included.
    command = "apm install -g" if scenario.user_scope else "apm install"
    assert [fix["command"] for fix in check["remediations"]] == [command], check
    (detail,) = check["details"]
    assert detail.startswith("Kept MCP server 'notes' in "), detail
    assert detail.endswith(f" ({first}): APM no longer deploys it there."), detail
    assert "[x] Frozen install refused (kept-mcp-entries): nothing was written." in output
    assert output.count(f"[x] {_kept_remedy(scenario)}") == 1, output
    assert f"    {detail}" in output, output
    assert "All servers up to date" not in output and "No changes" not in output, output
    assert "--no-frozen" not in output and "repeat 'apm install'" not in output, output
    assert _PERSONAL not in output and _PERSONAL not in json.dumps(report)
    assert {target: scenario.path(target).read_bytes() for target in before} == before
    assert (scenario.root / "apm.lock.yaml").read_bytes() == lock_before


@pytest.mark.parametrize("kept", ["edited", "unreceipted", "other-installation"])
def test_the_kept_entry_remedy_converges_with_the_receipt_untouched(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    kept: str,
) -> None:
    """Executing every branch the printed remedy offers (one: remove the entry from its
    file, then install) brings install, frozen install and audit --ci to exit 0 with
    nothing further printed about it. Another installation's evidence stays byte-identical
    (set aside, never deleted); for the edited entry this installation prunes only its own
    row for it (#4864 D2)."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    _kept_state(scenario, kept, "claude")
    printed = scenario.install("--frozen")
    shown = " ".join((printed.stdout + printed.stderr).split())
    assert printed.returncode == 1, shown
    assert f"[x] {_kept_remedy(scenario)}" in shown, shown  # the only branch, run below
    receipts = scenario.isolated.config_root / "deployment-receipts" / "mcp"
    evidence = {path: path.read_bytes() for path in sorted(receipts.rglob("*")) if path.is_file()}
    path = scenario.path("claude")
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["mcpServers"]["notes"]
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    for args in ((), ("--frozen",)):
        result = scenario.install(*args)
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert "kept MCP entr" not in output and "Kept MCP server" not in output, output
    rc, report = _audit_json(scenario)
    assert rc == 0, report
    assert scenario.lock().mcp_target_servers == {"codex": ["notes"]}
    after = {
        path: (path if path.exists() else path.with_name(f"{path.name}.superseded")).read_bytes()
        for path in evidence
    }
    assert all(path.exists() for path in evidence) or kept == "other-installation"
    if kept != "edited":
        assert after == evidence
        return
    for path, raw in evidence.items():
        receipt, now = json.loads(raw), json.loads(after[path])
        rest = [row for row in receipt["writes"] if row["runtime"] != "claude"]
        assert now == {**receipt, "writes": rest}, path


def test_a_kept_entry_is_never_pruned_from_the_receipt_while_it_is_present(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """While the edited kept entry stays in its file, install keeps this installation's
    receipt and the lockfile byte-identical, and names only the approved remedy."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    _kept_state(scenario, "edited", "claude")
    receipts = scenario.isolated.config_root / "deployment-receipts" / "mcp"
    evidence = {path: path.read_bytes() for path in sorted(receipts.rglob("*")) if path.is_file()}
    lock_path = scenario.root / "apm.lock.yaml"
    populated = lock_path.read_bytes()

    result = scenario.install()

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "Preserved MCP connection(s) notes" in output, output
    assert "confirm no kept MCP entry remains" in output, output
    assert "Reconcile these connections manually" not in output, output
    assert "--no-frozen" not in output and "repeat 'apm install'" not in output, output
    assert {path: path.read_bytes() for path in evidence} == evidence
    assert lock_path.read_bytes() == populated


def test_a_stale_kept_claim_is_config_consistency_and_install_converges(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """The user removed the kept entry but never ran install: the config is readable and
    the entry is gone, so the lock is only stale. Audit reports config-consistency with
    "run 'apm install'", never kept-mcp-entries, and running it converges."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    _kept_state(scenario, "edited", "claude")
    path = scenario.path("claude")
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["mcpServers"]["notes"]
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    audit = scenario.audit("--no-fail-fast", "-f", "json")

    failed = _failed(json.loads(audit.stdout))
    assert audit.returncode == 1, audit.stdout
    assert set(failed) == {"config-consistency"}, failed
    assert any("run 'apm install" in line for line in failed["config-consistency"]["details"])
    _success(scenario.install())
    _success(scenario.install("--frozen"))
    assert _audit_json(scenario)[0] == 0


@pytest.mark.parametrize(
    ("runtime", "document"),
    [
        ("claude", '{"mcpServers": {'),
        ("claude", "[]"),
        ("codex", "mcp_servers = []\n"),
        ("codex", "mcp_servers = 7\n"),
        ("claude", None),
    ],
    ids=["truncated", "list-root", "codex-list-table", "codex-scalar-table", "directory"],
)
def test_a_malformed_native_config_gets_its_own_diagnosis_and_no_removal_remedy(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    runtime: str,
    document: str | None,
) -> None:
    """A kept claim whose native config cannot be parsed, whose root or server table is
    not an object, or whose path is a directory (none can hold an entry APM wrote) is
    never kept-mcp-entries nor stale: both commands exit 1 naming the unreadable file,
    with no entry-removal remedy."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    _kept_state(scenario, "edited", runtime)
    config = scenario.path(runtime)
    if document is None:
        config.unlink()
        config.mkdir()
    else:
        config.write_text(document, encoding="utf-8")

    frozen = scenario.install("--frozen")
    rc, report = _audit_json(scenario)

    output = frozen.stdout + frozen.stderr
    reported = json.dumps(report)
    assert frozen.returncode == 1, output
    assert rc == 1, report
    assert "kept-mcp-entries" not in _failed(report), report
    # The shown path ends with the file name (.mcp.json, .codex/config.toml, ...).
    diagnosis = rf"notes \({runtime}\): cannot read \S*{re.escape(config.name)}"
    assert re.search(diagnosis, output), output
    assert re.search(diagnosis, reported), report
    assert "remove each from its file" not in output + reported
    assert "no longer in its config" not in output + reported  # never judged stale


def test_a_shared_mcp_json_handed_from_claude_to_copilot_is_not_kept(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """claude and copilot share the project .mcp.json: moving ``targets:`` from claude to
    copilot leaves the same key claimed by a surviving runtime, so it is never kept.
    The two share a file only at project scope."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("claude and copilot share a native MCP file only at project scope")
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["claude", "copilot"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    scenario.declare([{**_http(), "targets": ["claude"]}])
    _success(scenario.install(targets="claude,copilot"))
    scenario.declare([{**_http(), "targets": ["copilot"]}])

    before_install = _audit_json(scenario)[1]
    results = [
        scenario.install(targets="claude,copilot"),
        scenario.install("--frozen", targets="claude,copilot"),
    ]
    rc, report = _audit_json(scenario)

    assert "kept-mcp-entries" not in _failed(before_install), before_install
    for result in results:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Kept MCP server" not in result.stdout + result.stderr
    assert rc == 0, report
    assert "notes" in scenario.servers("claude")


def test_a_pending_retirement_never_removes_an_entry_a_shared_file_peer_claims(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """After a refused claude deselection, the user removes the leftover and the
    original server deploys through copilot, which writes the same .mcp.json entry.
    Claude's pending row is obsolete: the install that deploys copilot settles it
    and keeps the entry copilot just wrote, and a repeat install converges."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("claude and copilot share a native MCP file only at project scope")
    _refuse_deselection(scenario, {"url": _PERSONAL})
    config = scenario.path("claude")
    data = json.loads(config.read_text(encoding="utf-8"))
    del data["mcpServers"]["notes"]
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["claude", "codex", "copilot"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    scenario.declare([{**_http(), "targets": ["copilot"]}])

    deployed = scenario.install(targets="claude,codex,copilot")

    output = deployed.stdout + deployed.stderr
    assert deployed.returncode == 0, output
    assert "Removed stale MCP server 'notes' from .mcp.json" not in output, output
    assert scenario.servers("claude")["notes"]["url"] == _http()["url"]
    assert scenario.lock().mcp_target_servers.get("copilot") == ["notes"]
    before = config.read_bytes()
    _success(scenario.install(targets="claude,codex,copilot"))
    assert config.read_bytes() == before
    _success(scenario.audit())


def test_a_dropped_claim_is_reported_without_this_machine_s_records(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """The declaration changed as the server moved to a new runtime, so the refusal
    dropped the claim. Without this machine's records (a CI runner) the lockfile's
    pending row reports the edited entry as kept-mcp-entries (#4864); install --frozen
    writes nothing, and the entry stays untouched."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    _refuse_deselection(scenario, {"url": _PERSONAL})
    kept = scenario.servers("claude")["notes"]
    shutil.rmtree(scenario.isolated.config_root / "deployment-receipts" / "mcp")

    frozen = scenario.install("--frozen")
    rc, report = _audit_json(scenario)

    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    assert rc == 1, report
    details = _failed(report)["kept-mcp-entries"]["details"]
    assert len(details) == 1, details
    assert details[0].startswith("MCP server 'notes' in "), details
    assert details[0].endswith(
        "(claude): APM no longer deploys it there and cannot confirm it is the entry APM wrote"
    ), details
    assert scenario.servers("claude")["notes"] == kept


def test_a_ci_runner_without_records_reaches_the_same_kept_verdict(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """CI shape: no write receipts, and at user scope a fresh HOME without the user-wide
    config. The lockfile's claim alone is the finding: both commands exit 1 under
    kept-mcp-entries with the same remedy. Running it where the entry lives (removed,
    then install) drops the claim, and the CI shape then passes."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    user_scope = scenario.user_scope
    _kept_state(scenario, "edited", "claude")
    shutil.rmtree(scenario.isolated.config_root / "deployment-receipts")
    local = scenario.path("claude").read_bytes()
    if user_scope:
        scenario.path("claude").unlink()

    frozen = scenario.install("--frozen")
    rc, report = _audit_json(scenario)

    output = frozen.stdout + frozen.stderr
    assert frozen.returncode == 1, output
    assert rc == 1, report
    assert set(_failed(report)) == {"kept-mcp-entries"}, report
    assert _failed(report)["kept-mcp-entries"]["message"] == _kept_remedy(scenario)
    assert output.count(f"[x] {_kept_remedy(scenario)}") == 1, output
    path = scenario.path("claude")
    data = json.loads(local)
    del data["mcpServers"]["notes"]
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    _success(scenario.install())
    assert scenario.lock().mcp_target_servers == {"codex": ["notes"]}
    if user_scope:
        path.unlink()
    _success(scenario.install("--frozen"))
    assert _audit_json(scenario)[0] == 0


def test_a_declared_collision_stays_under_native_mcp_ownership(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """A differing same-name entry on a runtime the locked declaration targets but the lock
    does not claim is a real collision: native-mcp-ownership alone, exit 1."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["claude", "codex"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    scenario.declare([{**_http(), "targets": ["codex"]}])
    _success(scenario.install())
    scenario.declare([_http()])
    lock_path = scenario.root / "apm.lock.yaml"
    document = load_yaml(lock_path)
    document["mcp_configs"]["notes"].pop("targets", None)
    dump_yaml(document, lock_path)
    scenario.write("claude", _PERSONAL)

    audit = scenario.audit("--no-fail-fast", "-f", "json")

    assert audit.returncode == 1, audit.stdout
    assert set(_failed(json.loads(audit.stdout))) == {"native-mcp-ownership"}, audit.stdout


def test_a_user_s_own_same_named_server_apm_never_claimed_is_left_alone(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """The user's own ``notes`` on claude, which no declaration targets and APM never
    claimed, passes install, frozen install and audit --ci untouched (#4864 I3)."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = ["claude", "codex"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    scenario.write("claude", _PERSONAL)
    personal = scenario.path("claude").read_bytes()
    scenario.declare([{**_http(), "targets": ["codex"]}])

    results = [scenario.install(), scenario.install("--frozen")]
    rc, report = _audit_json(scenario)

    for result in results:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Kept MCP server" not in result.stdout + result.stderr
    assert rc == 0, report
    assert scenario.path("claude").read_bytes() == personal


def test_a_deleted_project_config_makes_the_claim_stale_not_kept(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """A project config is part of the checkout, so its absence means the kept entry is
    gone: config-consistency with "run 'apm install'". A user-wide config absent here (a
    fresh HOME) proves nothing, so the claim stays kept."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    _kept_state(scenario, "edited", "claude")
    scenario.path("claude").unlink()

    audit = scenario.audit("--no-fail-fast", "-f", "json")

    failed = _failed(json.loads(audit.stdout))
    assert audit.returncode == 1, audit.stdout
    expected = "kept-mcp-entries" if scenario.user_scope else "config-consistency"
    assert set(failed) == {expected}, failed


def test_a_kept_claim_never_hides_a_real_config_change_of_the_same_server(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """The kept claude entry is reported as kept, and a changed declaration of the same
    server for codex is still reported by config-consistency: each finding once, and the
    printed remedies converge in one install."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    _kept_state(scenario, "edited", "claude")
    scenario.declare([{**_http(_UPDATED), "targets": ["codex"]}])

    audit = scenario.audit("--no-fail-fast", "-f", "json")

    failed = _failed(json.loads(audit.stdout))
    assert audit.returncode == 1, audit.stdout
    assert set(failed) == {"kept-mcp-entries", "config-consistency"}, failed
    assert failed["config-consistency"]["details"] == [
        "notes: config differs from lockfile baseline"
    ]
    assert len(failed["kept-mcp-entries"]["details"]) == 1, failed
    path = scenario.path("claude")
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["mcpServers"]["notes"]
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    _success(scenario.install())
    _success(scenario.install("--frozen"))
    assert _audit_json(scenario)[0] == 0


_TRUST = "--trust-transitive-mcp"


def _kept_dependency_clone(tmp_path: Path, apm_binary_path: Path) -> tuple[ReplayWorld, Path]:
    """A git dependency's server stops targeting claude while the user's edited claude
    entry is kept; returns the world and a cold clone (no apm_modules, no records)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    slug = world.publish("mc", mcp_package)
    world.manifest(Shape([slug], slug, targets=("claude", "codex")))
    world.apm("install", NO_POLICY, _TRUST)
    mcp_json = world.project / ".mcp.json"
    data = json.loads(mcp_json.read_text(encoding="utf-8"))
    data["mcpServers"]["echo-srv"]["args"] = ["personal"]
    mcp_json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    repository = world.repos["mc"]
    package = load_yaml(repository.worktree / "apm.yml")
    package["dependencies"]["mcp"][0]["targets"] = ["codex"]
    dump_yaml(package, repository.worktree / "apm.yml")
    world.factory.commit(repository, message="codex only")
    refused = world.apm("install", NO_POLICY, _TRUST, "--update", expect=1)
    refusal = " ".join((refused.stdout + refused.stderr).split())
    assert "Preserved MCP connection(s) echo-srv" in refusal, refusal
    # The refusal kept the claude claim; the lock still pins the old commit. Pin the new
    # one exactly as a teammate's install records it (commit and content hash), so the
    # declaration no longer targets claude.
    scratch = world.isolated.work_root / "teammate"
    scratch.mkdir()
    shutil.copy2(world.project / "apm.yml", scratch / "apm.yml")
    world.apm("install", NO_POLICY, _TRUST, cwd=scratch)
    lock_path = world.project / "apm.lock.yaml"
    document = load_yaml(lock_path)
    assert document["mcp_target_servers"]["claude"] == ["echo-srv"], document
    document["dependencies"] = load_yaml(scratch / "apm.lock.yaml")["dependencies"]
    dump_yaml(document, lock_path)
    return world, world.cold_clone()


def test_frozen_judges_a_dependency_s_kept_claim_once_it_is_materialized(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """On a cold clone, frozen install cannot read the dependency's declaration before
    the download; it judges the claim after materializing the package and refuses
    before any deployment write (record v11). Audit agrees."""
    world, clone = _kept_dependency_clone(tmp_path, apm_binary_path)
    before = tree_digest(clone)

    frozen = world.apm("install", "--frozen", NO_POLICY, _TRUST, cwd=clone, expect=1)
    audit = world.apm(
        "audit", "--ci", NO_POLICY, "--no-fail-fast", "-f", "json", cwd=clone, expect=1
    )

    output = frozen.stdout + frozen.stderr
    assert "[x] Frozen install refused (kept-mcp-entries): nothing was written." in output, output
    assert "Kept MCP server 'echo-srv' in .mcp.json (claude)" in output, output
    failed = {check["name"] for check in json.loads(audit.stdout)["checks"] if not check["passed"]}
    assert failed == {"kept-mcp-entries"}, audit.stdout
    after = tree_digest(clone)
    assert {k: v for k, v in after.items() if not k.startswith("apm_modules/")} == {
        k: v for k, v in before.items() if not k.startswith("apm_modules/")
    }


def test_an_unparseable_dependency_manifest_is_its_own_failure_not_a_kept_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A required dependency's manifest that cannot be parsed fails both commands with
    exit 1 naming the package and the reason; its claims are never judged kept, no
    removal remedy is printed, and frozen install writes nothing (record v11)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    mcp_package(world.sources / "lmc", "lmc")
    world.manifest(Shape(["../lmc"], "../lmc", targets=("claude", "codex")))
    world.apm("install", NO_POLICY, _TRUST)
    (world.sources / "lmc" / "apm.yml").write_text("dependencies: [\n", encoding="utf-8")
    before = tree_digest(world.project)

    frozen = world.apm("install", "--frozen", NO_POLICY, _TRUST, expect=1)
    audit = world.apm("audit", "--ci", NO_POLICY, "--no-fail-fast", "-f", "json", expect=1)

    output = frozen.stdout + frozen.stderr
    assert "lmc" in output and "apm.yml" in output, output
    assert "kept-mcp-entries" not in output and "remove each from its file" not in output
    report = json.loads(audit.stdout)
    failed = {check["name"]: check for check in report["checks"] if not check["passed"]}
    assert "kept-mcp-entries" not in failed, failed
    assert "lmc" in json.dumps(failed) and "apm.yml" in json.dumps(failed), failed
    assert "remove each from its file" not in json.dumps(failed)
    assert tree_digest(world.project) == before


def test_a_claim_whose_declarer_cannot_be_materialized_is_never_a_silent_pass(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The dependency's source is gone on a cold clone, so its claim cannot be judged:
    neither command passes; each fails naming the package (record v11, AUD U-1/U-2)."""
    world, clone = _kept_dependency_clone(tmp_path, apm_binary_path)
    shutil.rmtree(world.repos["mc"].origin)
    before = tree_digest(clone)

    frozen = world.apm("install", "--frozen", NO_POLICY, _TRUST, cwd=clone, expect=None)
    audit = world.apm(
        "audit", "--ci", NO_POLICY, "--no-fail-fast", "-f", "json", cwd=clone, expect=None
    )

    output = frozen.stdout + frozen.stderr
    assert frozen.returncode != 0, output
    assert "test/mc" in output, output
    assert audit.returncode != 0, audit.stdout + audit.stderr
    failed = [check for check in json.loads(audit.stdout)["checks"] if not check["passed"]]
    assert failed, audit.stdout
    assert "test/mc" in json.dumps(failed), failed
    after = tree_digest(clone)
    assert {k: v for k, v in after.items() if not k.startswith("apm_modules/")} == {
        k: v for k, v in before.items() if not k.startswith("apm_modules/")
    }


def test_a_removed_server_with_a_leftover_omission_record_is_still_judged(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """The lock claims ``notes`` and still holds an omission record for it; once the server
    is removed from apm.yml, the leftover record does not shield the present entry:
    frozen install and audit --ci both report kept-mcp-entries (record v13)."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([_http()])
    _success(scenario.install())
    lock_path = scenario.root / "apm.lock.yaml"
    document = load_yaml(lock_path)
    document["mcp_omissions"] = {
        "notes": {"declaration": "sha256:" + "0" * 64, "reason": "only-apm"}
    }
    dump_yaml(document, lock_path)
    scenario.declare([])

    frozen = scenario.install("--frozen")
    audit = scenario.audit("--no-fail-fast", "-f", "json")

    output = frozen.stdout + frozen.stderr
    assert frozen.returncode == 1, output
    assert "[x] Frozen install refused (kept-mcp-entries): nothing was written." in output, output
    assert audit.returncode == 1, audit.stdout
    assert "kept-mcp-entries" in _failed(json.loads(audit.stdout)), audit.stdout
    assert "notes" in scenario.servers("claude")


def test_judging_a_vscode_claim_never_creates_the_vscode_directory(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """Gate C (c): audit and a refused frozen install are read-only. Judging a claim on the
    VS Code runtime resolves .vscode/mcp.json without creating .vscode."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if scenario.user_scope:
        pytest.skip("VS Code's MCP file is project-scoped")
    scenario.declare([{**_http(), "targets": ["claude", "codex"]}])
    _success(scenario.install())
    # The claim an earlier install recorded for VS Code, whose project file is gone.
    lock_path = scenario.root / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    lock["mcp_target_servers"]["vscode"] = ["notes"]
    dump_yaml(lock, lock_path)
    vscode = scenario.project / ".vscode"
    assert not vscode.exists()
    before = tree_digest(scenario.project)

    rc, report = _audit_json(scenario)
    after_audit = tree_digest(scenario.project)
    audit_made_vscode = vscode.exists()  # the digest lists files; an empty dir needs this
    frozen = scenario.install("--frozen")

    assert not audit_made_vscode, "audit --ci created .vscode"
    assert after_audit == before, "audit --ci wrote to the checkout"
    assert tree_digest(scenario.project) == before, "a refused frozen install wrote"
    assert not vscode.exists()
    assert rc == 1, report
    assert "config-consistency" in _failed(report), report
    assert frozen.returncode == 1, frozen.stdout + frozen.stderr


def test_removing_the_last_server_names_the_kept_remedy_when_refused(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """Gate C (e): with no MCP dependency left, the retirement of an entry its recorded hash
    proves the user edited is refused once, naming it, never "retry the same command";
    the entry is released to the user, so the next install converges (#4864 M1)."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([_http()])
    _success(scenario.install())
    scenario.edit("claude", "notes", {**scenario.servers("claude")["notes"], "url": _PERSONAL})
    scenario.declare([])

    refused = scenario.install()

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 0, output  # converged: a warning (QL (1))
    assert "Kept your edited MCP server 'notes' entry in the claude config" in output, output
    assert "retry the same command" not in output, output
    assert scenario.servers("claude")["notes"]["url"] == _PERSONAL
    assert scenario.lock().mcp_target_servers == {}
    _success(scenario.install())
    assert scenario.servers("claude")["notes"]["url"] == _PERSONAL


@pytest.mark.parametrize("original", ["copy", "edited-original"])
def test_a_pending_mcp_row_never_removes_the_users_entry_at_the_servers_other_key(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    original: str,
) -> None:
    """Seeds 01/02 (#6655, the #4899 world): a refused deselection leaves a pending
    retirement row for claude; the user restores APM's entry and adds the same entry
    (or keeps an edited original) at the server's other key, and the write records
    are gone. Neither key is provably APM's, so install removes neither (Law A, A6).
    Every command runs under Law A (``law_a.JudgedRunner``), so a removal is its red."""
    from tests.lifecycle import law_a

    runner = ApmLifecycleRunner((str(apm_binary_path),))
    scenario = scenario_factory(runner)
    scenario.runner = law_a.JudgedRunner(runner, scenario.project, scenario.isolated.home)
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        first = scenario.install()
        assert first.returncode == 0, first.stdout + first.stderr
    entry = scenario.servers("claude")["registered"]
    edited = {**entry, "url": "http://127.0.0.1:9/personal"}
    scenario.edit("claude", "registered", edited)
    document = tomlkit.parse(scenario.path("codex").read_text(encoding="utf-8"))
    document["mcp_servers"].pop("registered")
    scenario.path("codex").write_text(tomlkit.dumps(document), encoding="utf-8")
    scenario.declare(
        [
            {
                **_http("http://127.0.0.1:8000/registered"),
                "name": "io.example/registered",
                "targets": ["codex"],
            }
        ]
    )
    refused = scenario.install()
    assert refused.returncode == 1, refused.stdout + refused.stderr
    scenario.edit("claude", "registered", entry if original == "copy" else edited)
    scenario.edit("claude", "io.example/registered", entry)
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)

    result = scenario.install()

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("edited", [False, True], ids=["unedited", "edited"])
def test_an_authored_empty_ownership_map_is_hands_off_for_audit_and_install(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    edited: bool,
) -> None:
    """#6655 re-land (Shard 5, explicit-empty ownership): the user authors
    ``mcp_target_servers: {}`` while the lock still lists the server and keeps its
    fingerprinted row, then drops the declaration. APM owns nothing there: audit --ci
    forecasts no removal and install leaves the entry byte for byte, edited or not.
    Only a refusal whose install dropped the last declaration is a pending row."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([{**_http(), "targets": ["claude"]}])
    _success(scenario.install())
    if edited:
        scenario.edit("claude", "notes", {**scenario.servers("claude")["notes"], "url": _PERSONAL})
    lock_path = scenario.root / "apm.lock.yaml"
    authored = load_yaml(lock_path)
    authored["mcp_target_servers"] = {}
    dump_yaml(authored, lock_path)
    scenario.declare([])
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)
    before = scenario.path("claude").read_bytes()

    audit = scenario.audit("--no-fail-fast")
    install = scenario.install()

    reported = " ".join((audit.stdout + audit.stderr).split())
    assert "the next install removes it" not in reported, reported
    assert install.returncode == 0, install.stdout + install.stderr
    assert scenario.path("claude").read_bytes() == before
    assert "notes" in scenario.servers("claude")


def test_an_empty_map_still_retires_a_fingerprinted_row_the_lock_no_longer_lists(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
) -> None:
    """#6655 re-land, the refinement's other side (QL): under an empty
    ``mcp_target_servers`` map, a fingerprinted row whose server the lock no longer
    lists in ``mcp_servers`` is still a pending retirement. APM's unedited render is
    retired on its fingerprint, on a machine without the write receipt, and a repeat
    install converges. Only a server the lock still lists is hands-off."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    scenario.declare([{**_http(), "targets": ["claude"]}])
    _success(scenario.install())
    lock_path = scenario.root / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    lock["mcp_target_servers"] = {}
    lock.pop("mcp_servers", None)
    lock.pop("mcp_configs", None)
    dump_yaml(lock, lock_path)
    scenario.declare([])
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)

    audit = scenario.audit("--no-fail-fast")
    retired = scenario.install()

    reported = " ".join((audit.stdout + audit.stderr).split())
    assert "the next install removes it" in reported, reported
    _success(retired)
    assert "notes" not in scenario.servers("claude"), retired.stdout + retired.stderr
    _success(scenario.install())
    assert "notes" not in scenario.servers("claude")


@pytest.mark.parametrize("restored", [True, False], ids=["restored", "still-edited"])
def test_a_refusal_under_a_narrowed_target_stays_pending_on_another_machine(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    restored: bool,
) -> None:
    """#7126: the #4899 world installed with ``--target claude`` only. claude's edited
    registry entry refuses its retirement, and no runtime of the run claims the codex-only
    declaration, so the writer leaves the server listed beside an empty ownership map: the
    shape an authored-empty map has. It is still APM's pending retirement. On a machine
    without the write receipt, a complete install retires the restored entry, or keeps
    an edited one with the remedy."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    with _registry(scenario) as registry:
        scenario.declare([{"name": "io.example/registered", "registry": registry.url}])
        _success(scenario.install())
    original = scenario.servers("claude")["registered"]
    edited = {**original, "url": "http://127.0.0.1:9/personal"}
    scenario.edit("claude", "registered", edited)
    document = tomlkit.parse(scenario.path("codex").read_text(encoding="utf-8"))
    document["mcp_servers"].pop("registered")
    scenario.path("codex").write_text(tomlkit.dumps(document), encoding="utf-8")
    scenario.declare(
        [
            {
                **_http("http://127.0.0.1:8000/registered"),
                "name": "io.example/registered",
                "targets": ["codex"],
            }
        ]
    )
    refused = scenario.install(targets="claude")
    assert refused.returncode == 1, refused.stdout + refused.stderr
    assert not any(scenario.lock().mcp_target_servers.values())
    assert "io.example/registered" in scenario.lock().mcp_servers
    if restored:
        scenario.edit("claude", "registered", original)
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)

    result = scenario.install()

    output = " ".join((result.stdout + result.stderr).split())
    if restored:
        _success(result)
        assert "registered" not in scenario.servers("claude"), output
        assert not scenario.lock()._pending_mcp_retirements.get("claude"), output
        return
    assert scenario.servers("claude")["registered"] == edited, output
    assert "Kept MCP server" in output, output
    assert scenario.lock()._pending_mcp_retirements.get("claude") == {"io.example/registered"}


@pytest.mark.parametrize("world", ["declared", "empty-team", "no-mcp-declared"])
def test_audit_forecasts_install_s_refusal_when_no_target_takes_mcp(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    world: str,
) -> None:
    """#7092: claude's pending ``notes`` row restored to APM's render, without this
    machine's receipts, then apm.yml retargeted. ``declared``: targets [grok-build], which
    takes no MCP config, with the MCP declaration kept; install refuses before any cleanup,
    so audit promises no removal and nothing changes. Controls: the empty team
    (``targets: []``) and grok-build with no MCP declaration both remove the entry, and
    audit forecasts it."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    if world == "empty-team" and scenario.user_scope:
        pytest.skip("install refuses 'targets: []' at user scope: a team is a project's")
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    scenario.edit("claude", "notes", original)
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)
    manifest = load_yaml(scenario.root / "apm.yml")
    manifest["targets"] = [] if world == "empty-team" else ["grok-build"]
    if world == "no-mcp-declared":
        manifest["dependencies"]["mcp"] = []
    dump_yaml(manifest, scenario.root / "apm.yml")
    _pin_path(scenario)
    files = (scenario.path("claude"), scenario.path("codex"), scenario.root / "apm.lock.yaml")
    before = [path.read_bytes() for path in files]

    audit = scenario.audit("--no-fail-fast")
    install = scenario.run("install", "--no-policy")

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((install.stdout + install.stderr).split())
    if world == "declared":
        assert _REMOVES not in reported, reported
        assert install.returncode == 1, output
        assert "no effective target can accept their configuration" in output, output
        assert [path.read_bytes() for path in files] == before, output
        return
    claude = scenario.servers("claude")
    assert install.returncode == 0, output
    assert (_REMOVES in reported) is ("notes" not in claude), (reported, output)
    assert "notes" not in claude, output


@pytest.mark.parametrize("world", ["bundle-only-baseline", "omitted-dependency"])
def test_audit_reads_install_s_own_mcp_dependencies_when_no_target_takes_mcp(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],
    apm_binary_path: Path,
    world: str,
) -> None:
    """#7092 review (kept_mcp_audit:52): whether the run declares MCP is read from the
    dependencies install's MCP stage collects, not from audit's config baseline. With
    claude's pending ``notes`` row restored, no receipts and targets [grok-build]:
    ``bundle-only-baseline``: a local bundle owns another server, apm.yml declares no MCP;
    install integrates nothing, does not refuse, and retires the entry, so audit forecasts
    it. ``omitted-dependency``: a package's server was omitted by ``--only apm``; a plain
    install collects it and refuses, so audit promises no removal. Each forecast equals
    what install then does on the same tree."""
    scenario = scenario_factory(ApmLifecycleRunner((str(apm_binary_path),)))
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    manifest = load_yaml(scenario.root / "apm.yml")
    if world == "bundle-only-baseline":
        bundled = {"type": "http", "url": "http://127.0.0.1:8000/bundled"}
        _success(scenario.install(str(_bundle_serving(scenario, "bundled", bundled))))
        assert "bundled" in scenario.lock().mcp_configs
        manifest = load_yaml(scenario.root / "apm.yml")
        manifest["dependencies"]["mcp"] = []
    else:
        package = LocalPackageFactory(scenario.isolated.work_root / "packages").create(
            "omitted",
            mcp_dependencies=(_http("http://127.0.0.1:8000/omitted") | {"name": "pkgsrv"},),
        )
        manifest["dependencies"]["apm"] = [str(package.root)]
        dump_yaml(manifest, scenario.root / "apm.yml")
        _success(scenario.install("--only", "apm"))
        assert "pkgsrv" in scenario.lock().mcp_omissions
        manifest = load_yaml(scenario.root / "apm.yml")
        manifest["dependencies"]["mcp"] = []
    manifest["targets"] = ["grok-build"]
    dump_yaml(manifest, scenario.root / "apm.yml")
    scenario.edit("claude", "notes", original)
    for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)
    _pin_path(scenario)
    assert scenario.lock()._pending_mcp_retirements.get("claude") == {"notes"}

    audit = scenario.audit("--no-fail-fast")
    install = scenario.run("install", "--no-policy")

    reported = " ".join((audit.stdout + audit.stderr).split())
    output = " ".join((install.stdout + install.stderr).split())
    removed = "notes" not in scenario.servers("claude")
    assert (_REMOVES in reported) is removed, (reported, output)
    if world == "bundle-only-baseline":
        # The bundle is a declared dependency now (#7186); its servers are still
        # skipped with the one warning, never refused, as 1.0.0 did (QL 04:07).
        assert install.returncode == 0, output
        assert output.count("No selected target supports MCP") == 1, output
        assert "no effective target can accept their configuration" not in output, output
        assert removed, output
        return
    assert install.returncode == 1, output
    assert "no effective target can accept their configuration" in output, output
    assert not removed, output
