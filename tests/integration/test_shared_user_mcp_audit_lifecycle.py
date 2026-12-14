"""Installed-CLI contracts for project audits over a shared user-wide MCP config (#4864).

Windsurf has no workspace MCP config: every project install writes the one
user-wide ``~/.codeium/windsurf/mcp_config.json``. When an entry this project's
install wrote on this machine is removed from it, ``apm audit --ci`` warns about
the missing entry; when that shared file cannot be read, audit warns that it is
unusable, never treating it as a config with no servers. The check is warn-only:
the exit code is unchanged. Without this machine's write records (a fresh
clone, a CI runner) nothing is judged.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-list.audit_is_the_gate"),
]

_SERVER = {
    "name": "notes",
    "registry": False,
    "transport": "http",
    "url": "http://127.0.0.1:8000/company",
}


@dataclass
class _Projects:
    """Two projects of one user, both deploying to the shared Windsurf config."""

    isolated: IsolatedApmEnvironment
    runner: ApmLifecycleRunner

    @property
    def shared(self) -> Path:
        return self.isolated.home / ".codeium" / "windsurf" / "mcp_config.json"

    def project(self, name: str) -> Path:
        root = self.isolated.work_root / name
        if not root.exists():
            root.mkdir()
            dump_yaml(
                {
                    "name": name,
                    "version": "1.0.0",
                    "targets": ["windsurf"],
                    "dependencies": {"mcp": [_SERVER]},
                },
                root / "apm.yml",
            )
        return root

    def run(self, name: str, *args: str) -> CommandResult:
        return self.runner.run(
            args,
            cwd=self.project(name),
            env=self.isolated.subprocess_env(),
            scenario_id="shared-user-mcp-audit-lifecycle",
        )

    def undeclare(self, name: str) -> None:
        manifest = load_yaml(self.project(name) / "apm.yml")
        manifest["dependencies"]["mcp"] = []
        dump_yaml(manifest, self.project(name) / "apm.yml")

    def servers(self) -> dict:
        return json.loads(self.shared.read_text(encoding="utf-8")).get("mcpServers", {})


def _projects(tmp_path: Path, apm_binary_path: Path) -> _Projects:
    """alpha and beta both declare ``notes`` for Windsurf and install it; alpha, first,
    writes the entry and holds this machine's write record."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "shared", base_env=dict(os.environ))
    found = _Projects(isolated, ApmLifecycleRunner((str(apm_binary_path),)))
    for name in ("alpha", "beta"):
        installed = found.run(name, "install", "--no-policy")
        assert installed.returncode == 0, installed.stdout + installed.stderr
    assert "notes" in found.servers()
    return found


def test_a_project_audit_warns_on_its_written_entry_removed_from_the_shared_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Another tool drops ``notes`` from the shared file; alpha wrote it on this
    machine, so alpha's audit warns, naming the missing entry and file, and exits 0."""
    projects = _projects(tmp_path, apm_binary_path)
    data = json.loads(projects.shared.read_text(encoding="utf-8"))
    del data["mcpServers"]["notes"]
    projects.shared.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    audit = projects.run("alpha", "audit", "--ci", "--no-policy", "--no-fail-fast")

    output = " ".join((audit.stdout + audit.stderr).split())
    assert audit.returncode == 0, output
    assert "[!] | shared-mcp-entries" in output, output
    assert "MCP server 'notes' (windsurf): this project declares it" in output, output
    assert "missing from" in output, output
    assert "mcp_config.json" in output, output
    output.encode("ascii")
    restored = projects.run("alpha", "install", "--no-policy")
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert "notes" in projects.servers()
    clean = projects.run("alpha", "audit", "--ci", "--no-policy")
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "missing from" not in clean.stdout + clean.stderr


def test_a_project_audit_reports_an_unusable_shared_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A malformed shared config is warned about as unusable, never as one without
    servers, and the audit exits 0."""
    projects = _projects(tmp_path, apm_binary_path)
    projects.shared.write_text("{ not json", encoding="utf-8")
    before = projects.shared.read_bytes()

    audit = projects.run("alpha", "audit", "--ci", "--no-policy", "--no-fail-fast")

    output = " ".join((audit.stdout + audit.stderr).split())
    assert audit.returncode == 0, output
    assert "[!] | shared-mcp-entries" in output, output
    assert "mcp_config.json" in output, output
    assert "cannot be read" in output, output
    assert "missing from" not in output, output
    assert projects.shared.read_bytes() == before


@pytest.mark.parametrize("shared", ["absent", "another-project"])
def test_a_fresh_home_never_reports_entries_this_machine_never_wrote(
    tmp_path: Path, apm_binary_path: Path, shared: str
) -> None:
    """A teammate's clone or a cold CI runner audits the committed lockfile under a HOME
    where this project was never installed: its shared entries are not missing there."""
    projects = _projects(tmp_path, apm_binary_path)
    fresh = IsolatedApmEnvironment.create(tmp_path / "fresh", base_env=dict(os.environ))
    config = fresh.home / ".codeium" / "windsurf" / "mcp_config.json"
    if shared == "another-project":
        config.parent.mkdir(parents=True)
        config.write_text(
            json.dumps({"mcpServers": {"other": {"serverUrl": "http://127.0.0.1:9/o"}}}),
            encoding="utf-8",
        )

    audit = projects.runner.run(
        ("audit", "--ci", "--no-policy", "--no-fail-fast"),
        cwd=projects.project("alpha"),
        env=fresh.subprocess_env(),
        scenario_id="shared-user-mcp-audit-fresh-home",
    )

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert "missing from" not in output, output
    assert os.path.lexists(config) == (shared == "another-project")


_PERSONAL = "http://127.0.0.1:9/personal"


@pytest.mark.parametrize("state", ["removed", "edited"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_install_gives_main_s_verdict_on_a_removed_or_edited_shared_entry(
    tmp_path: Path, apm_binary_path: Path, scope: str, state: str
) -> None:
    """The install fast path skips the shared-entry audit (its own MCP phase reconciles
    the same state), so it never hides a changed shared entry: a removed entry is written
    back, an edited one is kept as the user wrote it, and the next audit passes, as on
    main, at both scopes."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    root = isolated.home / ".apm" if scope == "user" else isolated.work_root / "beta"
    root.mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "beta",
            "version": "1.0.0",
            "targets": ["windsurf"],
            "dependencies": {"mcp": [_SERVER]},
        },
        root / "apm.yml",
    )
    flags = ("-g",) if scope == "user" else ()
    cwd = isolated.work_root if scope == "user" else root

    def run(*args: str) -> CommandResult:
        return runner.run(
            args, cwd=cwd, env=isolated.subprocess_env(), scenario_id="shared-entry-fast-path"
        )

    first = run("install", *flags, "--no-policy")
    assert first.returncode == 0, first.stdout + first.stderr
    shared = isolated.home / ".codeium" / "windsurf" / "mcp_config.json"
    data = json.loads(shared.read_text(encoding="utf-8"))
    if state == "removed":
        del data["mcpServers"]["notes"]
    else:
        data["mcpServers"]["notes"]["url"] = _PERSONAL
    shared.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    again = run("install", *flags, "--no-policy")

    assert again.returncode == 0, again.stdout + again.stderr
    entry = json.loads(shared.read_text(encoding="utf-8"))["mcpServers"]["notes"]
    assert entry["url"] == (_SERVER["url"] if state == "removed" else _PERSONAL)
    if scope == "project":
        audit = run("audit", "--ci", "--no-policy")
        assert audit.returncode == 0, audit.stdout + audit.stderr
