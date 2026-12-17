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
import shlex
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import skill_md, write
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-list.audit_is_the_gate"),
    pytest.mark.windows_compat,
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


@pytest.mark.parametrize("project", ["alpha", "beta"])
@pytest.mark.parametrize("shared", ["absent", "another-project"])
def test_a_fresh_home_never_reports_entries_this_machine_never_wrote(
    tmp_path: Path, apm_binary_path: Path, shared: str, project: str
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
        cwd=projects.project(project),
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


# Each in-scope runtime: the profile targets apm.yml records, the install flags that
# write its shared user-wide config, that config's server table, and the remedy audit
# prints. IntelliJ is CLI-only (it resolves to the copilot profile), so only
# ``--target intellij`` writes its config and plain ``apm install`` never restores it.
_RUNTIMES = {
    "windsurf": (["windsurf"], (), "mcpServers", "apm install"),
    "hermes": (["hermes"], (), "mcp_servers", "apm install"),
    "intellij": (
        ["copilot"],
        ("--target", "intellij"),
        "servers",
        "apm install --target copilot,intellij",
    ),
}
_WIDE = {"COLUMNS": "250"}


def _shared_config(isolated: IsolatedApmEnvironment, runtime: str) -> Path:
    env = isolated.process_environment
    if runtime == "windsurf":
        return isolated.home / ".codeium" / "windsurf" / "mcp_config.json"
    if runtime == "hermes":
        return isolated.home / ".hermes" / "config.yaml"
    root = env["LOCALAPPDATA"] if sys.platform == "win32" else env["XDG_CONFIG_HOME"]
    return Path(root) / "github-copilot" / "intellij" / "mcp.json"


def _read_servers(config: Path, key: str) -> dict:
    data = load_yaml(config) if config.suffix == ".yaml" else json.loads(config.read_text("utf-8"))
    return data[key]


def _drop_entry(config: Path, key: str, name: str) -> None:
    if config.suffix == ".yaml":
        data = load_yaml(config)
        del data[key][name]
        dump_yaml(data, config)
        return
    data = json.loads(config.read_text("utf-8"))
    del data[key][name]
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _shared_rows(output: str) -> list[str]:
    """The audit table's shared-mcp-entries rows, cell borders and padding dropped."""
    return [
        " ".join(line.replace("|", " ").split())
        for line in output.splitlines()
        if "shared-mcp-entries" in line and line.lstrip().startswith("|")
    ]


def _detail_lines(output: str, runtime: str) -> list[str]:
    return [
        line
        for line in output.splitlines()
        if line.startswith(f"    - MCP server 'notes' ({runtime}): ")
    ]


@pytest.mark.parametrize("runtime", sorted(_RUNTIMES))
def test_each_shared_runtime_warns_once_and_its_printed_remedy_restores_the_entry(
    tmp_path: Path, apm_binary_path: Path, runtime: str
) -> None:
    """An entry this project wrote to the runtime's shared user-wide config is removed:
    audit warns once, naming the key and file, keeps exit 0, writes nothing, and the
    remedy it prints writes the entry back and clears the warning."""
    targets, flags, key, remedy = _RUNTIMES[runtime]
    isolated = IsolatedApmEnvironment.create(tmp_path / runtime, base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    project = isolated.work_root / "alpha"
    project.mkdir()
    dump_yaml(
        {
            "name": "alpha",
            "version": "1.0.0",
            "targets": targets,
            "dependencies": {"mcp": [_SERVER]},
        },
        project / "apm.yml",
    )

    def run(*args: str) -> CommandResult:
        return runner.run(
            args,
            cwd=project,
            env=isolated.subprocess_env(overrides=_WIDE),
            scenario_id=f"shared-mcp-{runtime}",
        )

    installed = run("install", *flags, "--no-policy")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    config = _shared_config(isolated, runtime)
    assert "notes" in _read_servers(config, key)
    baseline = run("audit", "--ci", "--no-policy", "--no-fail-fast")
    assert baseline.returncode == 0, baseline.stdout + baseline.stderr
    assert "shared-mcp-entries" not in baseline.stdout + baseline.stderr
    _drop_entry(config, key, "notes")
    home_before = ArtifactSnapshot.capture(isolated.home)
    project_before = ArtifactSnapshot.capture(project)

    audit = run("audit", "--ci", "--no-policy", "--no-fail-fast")

    output = audit.stdout + audit.stderr
    assert audit.returncode == baseline.returncode == 0, output
    assert _shared_rows(output) == [
        "[!] shared-mcp-entries 1 MCP entr(ies) this project declares are missing from a "
        f"shared user-wide config -- run '{remedy}' to write each missing MCP entry to the "
        "shared user-wide config again"
    ], output
    (detail,) = _detail_lines(output, runtime)
    prefix = (
        f"    - MCP server 'notes' ({runtime}): this project declares it, but it is missing from "
    )
    assert detail.startswith(prefix), output
    assert os.path.samefile(detail[len(prefix) :], config), detail
    assert "[x]" not in output, output
    output.encode("ascii")
    report = run("audit", "--ci", "--no-policy", "--no-fail-fast", "-f", "json")
    assert report.returncode == 0, report.stdout + report.stderr
    shared = [c for c in json.loads(report.stdout)["checks"] if c["name"] == "shared-mcp-entries"]
    assert [(c["passed"], c.get("warned"), len(c["details"])) for c in shared] == [(True, True, 1)]
    assert shared[0]["details"] == [detail[len("    - ") :]]
    assert shared[0]["remediation"]["command"] == remedy
    assert_unchanged(home_before, ArtifactSnapshot.capture(isolated.home))
    assert_unchanged(project_before, ArtifactSnapshot.capture(project))

    restored = run(*shlex.split(shared[0]["remediation"]["command"])[1:], "--no-policy")
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert _read_servers(config, key)["notes"]
    clean = run("audit", "--ci", "--no-policy", "--no-fail-fast")
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "shared-mcp-entries" not in clean.stdout + clean.stderr


@pytest.mark.parametrize("runtime", sorted(_RUNTIMES))
def test_each_shared_runtime_audited_under_a_fresh_home_has_no_shared_entry_row(
    tmp_path: Path, apm_binary_path: Path, runtime: str
) -> None:
    """The committed checkout audited under a HOME where it was never installed (a
    teammate's clone, a cold CI runner) exits 0 with no shared-mcp-entries row, even
    when that HOME holds the runtime's shared config without the entry."""
    targets, flags, key, _ = _RUNTIMES[runtime]
    writer = IsolatedApmEnvironment.create(tmp_path / "writer", base_env=dict(os.environ))
    fresh = IsolatedApmEnvironment.create(tmp_path / "fresh", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    project = writer.work_root / "alpha"
    project.mkdir()
    dump_yaml(
        {
            "name": "alpha",
            "version": "1.0.0",
            "targets": targets,
            "dependencies": {"mcp": [_SERVER]},
        },
        project / "apm.yml",
    )
    installed = runner.run(
        ("install", *flags, "--no-policy"),
        cwd=project,
        env=writer.subprocess_env(),
        scenario_id=f"shared-mcp-fresh-{runtime}",
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    config = _shared_config(fresh, runtime)
    config.parent.mkdir(parents=True, exist_ok=True)
    if config.suffix == ".yaml":
        dump_yaml({key: {"other": {"url": "http://127.0.0.1:9/o"}}}, config)
    else:
        config.write_text(json.dumps({key: {"other": {"url": "http://127.0.0.1:9/o"}}}), "utf-8")
    lock_before = (project / "apm.lock.yaml").read_bytes()
    config_before = config.read_bytes()

    audit = runner.run(
        ("audit", "--ci", "--no-policy", "--no-fail-fast"),
        cwd=project,
        env=fresh.subprocess_env(overrides=_WIDE),
        scenario_id=f"shared-mcp-fresh-{runtime}",
    )

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert "shared-mcp-entries" not in output, output
    assert "[!]" not in output.replace(_NO_POLICY_NOTE, ""), output
    assert (project / "apm.lock.yaml").read_bytes() == lock_before
    assert config.read_bytes() == config_before


_NO_POLICY_NOTE = "[!] Policy enforcement disabled by --no-policy"


def _windsurf_project(tmp_path: Path, apm_binary_path: Path, manifest: dict) -> _Projects:
    isolated = IsolatedApmEnvironment.create(tmp_path / "control", base_env=dict(os.environ))
    found = _Projects(isolated, ApmLifecycleRunner((str(apm_binary_path),)))
    root = isolated.work_root / "alpha"
    root.mkdir()
    dump_yaml(
        {"name": "alpha", "version": "1.0.0", "targets": ["windsurf"], **manifest}, root / "apm.yml"
    )
    return found


def _wide_audit(projects: _Projects) -> CommandResult:
    return projects.runner.run(
        ("audit", "--ci", "--no-policy", "--no-fail-fast"),
        cwd=projects.project("alpha"),
        env=projects.isolated.subprocess_env(overrides=_WIDE),
        scenario_id="shared-user-mcp-audit-control",
    )


def test_a_stale_claim_is_never_a_shared_entry_candidate(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """alpha wrote ``notes``, then apm.yml stops declaring it without a reinstall: the
    lock still claims it, but the current declarations no longer select it, so its
    absence from the shared config is not judged here (config-consistency owns it)."""
    projects = _windsurf_project(tmp_path, apm_binary_path, {"dependencies": {"mcp": [_SERVER]}})
    installed = projects.run("alpha", "install", "--no-policy")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    projects.undeclare("alpha")
    baseline = _wide_audit(projects)
    data = json.loads(projects.shared.read_text(encoding="utf-8"))
    del data["mcpServers"]["notes"]
    projects.shared.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    lock_before = (projects.project("alpha") / "apm.lock.yaml").read_bytes()

    audit = _wide_audit(projects)

    output = audit.stdout + audit.stderr
    assert audit.returncode == baseline.returncode, output
    assert "shared-mcp-entries" not in output, output
    assert (projects.project("alpha") / "apm.lock.yaml").read_bytes() == lock_before


def test_a_withheld_server_is_never_judged_as_missing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A transitive package's server written by a one-off ``--trust-transitive-mcp``
    install is withheld by the current consent, so its absence is not this check's to
    report: audit keeps config-consistency's verdict and adds no shared row."""
    projects = _windsurf_project(tmp_path, apm_binary_path, {"dependencies": {"apm": ["./pkg"]}})
    root = projects.project("alpha")
    (root / "pkg" / "sub").mkdir(parents=True)
    dump_yaml(
        {"name": "pkg", "version": "1.0.0", "dependencies": {"apm": ["./sub"]}},
        root / "pkg" / "apm.yml",
    )
    dump_yaml(
        {"name": "sub", "version": "1.0.0", "dependencies": {"mcp": [_SERVER]}},
        root / "pkg" / "sub" / "apm.yml",
    )
    installed = projects.run("alpha", "install", "--no-policy", "--trust-transitive-mcp")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert "notes" in projects.servers()
    baseline = _wide_audit(projects)
    data = json.loads(projects.shared.read_text(encoding="utf-8"))
    del data["mcpServers"]["notes"]
    projects.shared.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    audit = _wide_audit(projects)

    output = audit.stdout + audit.stderr
    assert audit.returncode == baseline.returncode == 1, output
    assert "notes: admitted in apm.lock.yaml but not approved in apm.yml" in output, output
    assert "shared-mcp-entries" not in output, output


@pytest.mark.parametrize("state", ["edited", "omitted", "workspace"])
def test_a_present_omitted_or_workspace_entry_has_no_shared_entry_row(
    tmp_path: Path, apm_binary_path: Path, state: str
) -> None:
    """Controls that must stay silent: an entry still present but edited by hand, a
    server a plain reinstall parks (recorded as an omission) after a one-off trusted
    write, and a workspace config (Claude's ``.mcp.json``) missing the entry."""
    if state == "workspace":
        projects = _windsurf_project(
            tmp_path, apm_binary_path, {"dependencies": {"mcp": [_SERVER]}}
        )
        manifest = load_yaml(projects.project("alpha") / "apm.yml")
        manifest["targets"] = ["claude"]
        dump_yaml(manifest, projects.project("alpha") / "apm.yml")
    elif state == "omitted":
        projects = _windsurf_project(
            tmp_path, apm_binary_path, {"dependencies": {"apm": ["./pkg"]}}
        )
        root = projects.project("alpha")
        (root / "pkg" / "sub").mkdir(parents=True)
        dump_yaml(
            {"name": "pkg", "version": "1.0.0", "dependencies": {"apm": ["./sub"]}},
            root / "pkg" / "apm.yml",
        )
        dump_yaml(
            {"name": "sub", "version": "1.0.0", "dependencies": {"mcp": [_SERVER]}},
            root / "pkg" / "sub" / "apm.yml",
        )
        trusted = projects.run("alpha", "install", "--no-policy", "--trust-transitive-mcp")
        assert trusted.returncode == 0, trusted.stdout + trusted.stderr
    else:
        projects = _windsurf_project(
            tmp_path, apm_binary_path, {"dependencies": {"mcp": [_SERVER]}}
        )
    installed = projects.run("alpha", "install", "--no-policy")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    root = projects.project("alpha")
    if state == "workspace":
        workspace = root / ".mcp.json"
        data = json.loads(workspace.read_text(encoding="utf-8"))
        del data["mcpServers"]["notes"]
        workspace.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    elif state == "omitted":
        assert "notes" in load_yaml(root / "apm.lock.yaml").get("mcp_omissions", {})
    else:
        data = json.loads(projects.shared.read_text(encoding="utf-8"))
        data["mcpServers"]["notes"]["url"] = _PERSONAL
        projects.shared.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    lock_before = (root / "apm.lock.yaml").read_bytes()

    audit = _wide_audit(projects)

    output = audit.stdout + audit.stderr
    assert "shared-mcp-entries" not in output, output
    assert (root / "apm.lock.yaml").read_bytes() == lock_before
    if state == "omitted":
        assert audit.returncode == 0, output


def test_a_looping_link_shared_config_never_aborts_the_audit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The shared config is a symlink to itself. Resolving it raises on Python 3.12,
    which must never abort the warn-only audit: it is reported as unverifiable, audit
    exits 0 and the link and project are left as they were."""
    projects = _projects(tmp_path, apm_binary_path)
    link = projects.shared
    link.unlink()
    try:
        link.symlink_to(link)
    except OSError:
        pytest.skip("symbolic links are not available")
    root = projects.project("alpha")
    project_before = ArtifactSnapshot.capture(root)

    audit = _wide_audit(projects)

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert _shared_rows(output) == [
        "[!] shared-mcp-entries 1 shared MCP config(s) cannot be read -- fix or remove the "
        "unreadable shared MCP config, then run 'apm install' to write this project's MCP "
        "entries to the shared user-wide config again"
    ], output
    assert "missing from" not in output, output
    assert link.is_symlink() and os.readlink(link).removeprefix("\\\\?\\") == str(link)
    assert_unchanged(project_before, ArtifactSnapshot.capture(root))


def test_a_dangling_link_shared_config_is_unverifiable_not_missing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The shared config replaced by a link to nothing is reported as unverifiable,
    never as missing entries; audit exits 0 and leaves the link as it found it."""
    projects = _projects(tmp_path, apm_binary_path)
    projects.shared.unlink()
    try:
        projects.shared.symlink_to(projects.shared.parent / "gone.json")
    except OSError:
        pytest.skip("symbolic links are not available")

    audit = projects.runner.run(
        ("audit", "--ci", "--no-policy", "--no-fail-fast"),
        cwd=projects.project("alpha"),
        env=projects.isolated.subprocess_env(overrides=_WIDE),
        scenario_id="shared-user-mcp-audit-dangling",
    )

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert _shared_rows(output) == [
        "[!] shared-mcp-entries 1 shared MCP config(s) cannot be read -- fix or remove the "
        "unreadable shared MCP config, then run 'apm install' to write this project's MCP "
        "entries to the shared user-wide config again"
    ], output
    assert "cannot be verified" in output, output
    assert "missing from" not in output, output
    assert projects.shared.is_symlink() and not projects.shared.exists()


@pytest.mark.parametrize("runtime", ["hermes", "intellij"])
def test_a_switched_profile_config_is_never_judged_by_another_profile_s_record(
    tmp_path: Path, apm_binary_path: Path, runtime: str
) -> None:
    """alpha wrote ``notes`` to profile A's shared config; audit then runs with the
    runtime pointed at profile B (``HERMES_HOME`` or ``XDG_CONFIG_HOME`` switched),
    whose config this project never wrote: B is not judged, so no shared row."""
    targets, flags, key, _ = _RUNTIMES[runtime]
    isolated = IsolatedApmEnvironment.create(tmp_path / runtime, base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    project = isolated.work_root / "alpha"
    project.mkdir()
    dump_yaml(
        {
            "name": "alpha",
            "version": "1.0.0",
            "targets": targets,
            "dependencies": {"mcp": [_SERVER]},
        },
        project / "apm.yml",
    )
    # IntelliJ reads %LOCALAPPDATA% on Windows and $XDG_CONFIG_HOME elsewhere (#6474):
    # switch the root its runtime really uses, or the cell would prove nothing there.
    variable = {
        "hermes": "HERMES_HOME",
        "intellij": "LOCALAPPDATA" if sys.platform == "win32" else "XDG_CONFIG_HOME",
    }[runtime]
    profile_a = dict(isolated.subprocess_env(overrides=_WIDE))
    profile_b = dict(profile_a)
    if runtime == "hermes":
        profile_a[variable] = str(isolated.home / ".hermes-a")
        profile_b[variable] = str(isolated.home / ".hermes-b")
        written = isolated.home / ".hermes-a" / "config.yaml"
        other = isolated.home / ".hermes-b" / "config.yaml"
    else:
        profile_b[variable] = str(isolated.home / ".config-b")
        written = _shared_config(isolated, runtime)
        other = isolated.home / ".config-b" / "github-copilot" / "intellij" / "mcp.json"
    installed = runner.run(
        ("install", *flags, "--no-policy"),
        cwd=project,
        env=profile_a,
        scenario_id=f"shared-mcp-profile-{runtime}",
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert "notes" in _read_servers(written, key)
    other.parent.mkdir(parents=True)
    if other.suffix == ".yaml":
        dump_yaml({key: {"other": {"url": "http://127.0.0.1:9/o"}}}, other)
    else:
        other.write_text(json.dumps({key: {"other": {"url": "http://127.0.0.1:9/o"}}}), "utf-8")
    other_before = other.read_bytes()
    written_before = written.read_bytes()
    lock_before = (project / "apm.lock.yaml").read_bytes()

    audit = runner.run(
        ("audit", "--ci", "--no-policy", "--no-fail-fast"),
        cwd=project,
        env=profile_b,
        scenario_id=f"shared-mcp-profile-{runtime}",
    )

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert "shared-mcp-entries" not in output, output
    assert other.read_bytes() == other_before
    assert written.read_bytes() == written_before
    assert (project / "apm.lock.yaml").read_bytes() == lock_before


@pytest.mark.parametrize("reinstalled", [False, True])
def test_a_deselected_root_target_is_never_judged_through_its_old_claim(
    tmp_path: Path, apm_binary_path: Path, reinstalled: bool
) -> None:
    """alpha wrote ``notes`` (no server ``targets:``) for Windsurf, then its root
    targets move to Claude. Windsurf is no longer selected, so an old lock claim or
    write record never makes its shared entry a candidate: removing it adds no shared
    row and no remedy that would reselect Windsurf."""
    projects = _windsurf_project(tmp_path, apm_binary_path, {"dependencies": {"mcp": [_SERVER]}})
    installed = projects.run("alpha", "install", "--no-policy")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    root = projects.project("alpha")
    manifest = load_yaml(root / "apm.yml")
    manifest["targets"] = ["claude"]
    dump_yaml(manifest, root / "apm.yml")
    if reinstalled:
        again = projects.run("alpha", "install", "--no-policy")
        assert again.returncode == 0, again.stdout + again.stderr
    baseline = _wide_audit(projects)
    if "notes" in projects.servers():
        data = json.loads(projects.shared.read_text(encoding="utf-8"))
        del data["mcpServers"]["notes"]
        projects.shared.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    assert "notes" not in projects.servers()
    lock_before = (root / "apm.lock.yaml").read_bytes()

    audit = _wide_audit(projects)

    output = audit.stdout + audit.stderr
    assert audit.returncode == baseline.returncode, output
    assert "shared-mcp-entries" not in output, output
    assert "--target windsurf" not in output, output
    assert (root / "apm.lock.yaml").read_bytes() == lock_before


def test_a_bundle_owned_shared_entry_is_not_judged(tmp_path: Path, apm_binary_path: Path) -> None:
    """A local bundle's server is wired to the shared Windsurf config under a
    ``bundle:<owner>`` provenance. Plain ``apm install`` does not redeploy bundle
    servers, so the audit's remedy could not restore a removed bundle entry: the
    entry is not judged here (a reinstall-the-bundle remedy is a follow-up)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "bundle", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    def run(cwd: Path, *args: str) -> CommandResult:
        return runner.run(
            args,
            cwd=cwd,
            env=isolated.subprocess_env(overrides=_WIDE),
            scenario_id="shared-mcp-bundle-owned",
        )

    producer = isolated.work_root / "mcppkg"
    write(
        producer / "apm.yml",
        "name: mcppkg\nversion: 1.0.0\ndescription: m\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    # Authored root .mcp.json: pack ships it, unlike servers 'apm install' renders.
    write(
        producer / ".mcp.json",
        json.dumps({"mcpServers": {"notes": {"type": "http", "url": _SERVER["url"]}}}),
    )
    write(producer / ".apm" / "skills" / "ms" / "SKILL.md", skill_md("ms"))
    (producer / ".claude").mkdir()
    built = run(producer, "install", "--no-policy")
    assert built.returncode == 0, built.stdout + built.stderr
    packed = run(producer, "pack", "-o", str(tmp_path / "out"))
    assert packed.returncode == 0, packed.stdout + packed.stderr
    consumer = isolated.work_root / "consumer"
    consumer.mkdir()
    dump_yaml(
        {"name": "consumer", "version": "0.1.0", "targets": ["windsurf"]}, consumer / "apm.yml"
    )
    wired = run(consumer, "install", str(tmp_path / "out" / "mcppkg-1.0.0"), "--no-policy")
    assert wired.returncode == 0, wired.stdout + wired.stderr
    assert load_yaml(consumer / "apm.lock.yaml")["mcp_config_provenance"] == {
        "notes": "bundle:mcppkg"
    }
    shared = isolated.home / ".codeium" / "windsurf" / "mcp_config.json"
    data = json.loads(shared.read_text(encoding="utf-8"))
    del data["mcpServers"]["notes"]
    shared.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    lock_before = (consumer / "apm.lock.yaml").read_bytes()

    audit = run(consumer, "audit", "--ci", "--no-policy", "--no-fail-fast")

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert "shared-mcp-entries" not in output, output
    assert (consumer / "apm.lock.yaml").read_bytes() == lock_before


# -- adopted entries (#6408) ----------------------------------------------------------
#
# beta installs after alpha and finds alpha's identical ``notes`` entry in the shared
# file, so beta writes nothing: it adopts the entry. That adoption is recorded on this
# machine only, never as a write, so it gives beta no authority to remove the entry.


def _audit(projects: _Projects, name: str) -> tuple[CommandResult, str]:
    audit = projects.run(name, "audit", "--ci", "--no-policy", "--no-fail-fast")
    return audit, " ".join((audit.stdout + audit.stderr).split())


def _alpha_removes_notes(projects: _Projects) -> None:
    """alpha, which wrote ``notes``, stops declaring it; its install removes the entry."""
    projects.undeclare("alpha")
    removed = projects.run("alpha", "install", "--no-policy")
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert "notes" not in projects.servers()


def _evidence(projects: _Projects, name: str) -> dict:
    """This machine's MCP evidence for project *name* (empty when none is recorded)."""
    root = os.path.realpath(projects.project(name))
    for path in sorted((projects.isolated.config_root / "deployment-receipts").rglob("*.json")):
        if path.parent.name != "mcp":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if os.path.realpath(data.get("root", "")) == root:
            return data
    return {}


def _named(rows: list | None) -> set[str]:
    return {row["name"] for row in rows or ()}


def test_a_project_audit_warns_once_on_its_adopted_entry_removed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """beta adopted alpha's ``notes``; alpha removes it. beta's audit warns once, names
    the server and file but no value, and exits 0. beta's next install writes the entry
    as its own, drops the adoption, and the audit is clean again."""
    projects = _projects(tmp_path, apm_binary_path)
    adopted = _evidence(projects, "beta")
    _alpha_removes_notes(projects)

    audit, output = _audit(projects, "beta")

    assert audit.returncode == 0, output
    assert "[!] | shared-mcp-entries" in output, output
    assert output.count("MCP server 'notes'") == 1, output
    assert "missing from" in output, output
    assert "mcp_config.json" in output, output
    assert _SERVER["url"] not in output, output
    output.encode("ascii")
    # Machine-local evidence only, never a write record.
    assert "notes" in _named(adopted.get("adopted")), adopted
    assert "notes" not in _named(adopted.get("writes")), adopted

    restored = projects.run("beta", "install", "--no-policy")
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert "notes" in projects.servers()
    evidence = _evidence(projects, "beta")
    assert "notes" in _named(evidence.get("writes")), evidence
    assert "notes" not in _named(evidence.get("adopted")), evidence
    clean, output = _audit(projects, "beta")
    assert clean.returncode == 0, output
    assert "missing from" not in output, output


@pytest.mark.parametrize("change", ["unchanged", "edited"])
def test_an_adopted_entry_still_present_is_never_reported(
    tmp_path: Path, apm_binary_path: Path, change: str
) -> None:
    """An adopted entry that is still in the shared file, as written or edited by hand,
    is not missing: beta's audit says nothing about it."""
    projects = _projects(tmp_path, apm_binary_path)
    if change == "edited":
        data = json.loads(projects.shared.read_text(encoding="utf-8"))
        data["mcpServers"]["notes"]["url"] = _PERSONAL
        projects.shared.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    audit, output = _audit(projects, "beta")

    # An edited entry fails native-mcp-ownership on its own; only the shared check is ours.
    assert audit.returncode == (0 if change == "unchanged" else 1), output
    assert "shared-mcp-entries" not in output, output
    assert "missing from" not in output, output


def test_a_project_that_never_declared_the_entry_is_never_reported(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """gamma shares the file but never declared ``notes``: alpha removing it is not
    gamma's concern."""
    projects = _projects(tmp_path, apm_binary_path)
    gamma = projects.project("gamma")
    projects.undeclare("gamma")
    installed = projects.run("gamma", "install", "--no-policy")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    _alpha_removes_notes(projects)

    audit, output = _audit(projects, "gamma")

    assert audit.returncode == 0, output
    assert "missing from" not in output, output
    assert _evidence(projects, "gamma").get("adopted") in (None, []), gamma


def test_a_withheld_declaration_adopts_nothing(tmp_path: Path, apm_binary_path: Path) -> None:
    """delta declares ``notes`` with another URL: install keeps alpha's entry and writes
    nothing for delta, so delta adopted nothing and alpha's removal is not delta's."""
    projects = _projects(tmp_path, apm_binary_path)
    projects.project("delta")
    manifest = load_yaml(projects.project("delta") / "apm.yml")
    manifest["dependencies"]["mcp"] = [{**_SERVER, "url": _PERSONAL}]
    dump_yaml(manifest, projects.project("delta") / "apm.yml")
    installed = projects.run("delta", "install", "--no-policy")
    evidence = _evidence(projects, "delta")
    assert "notes" not in _named(evidence.get("adopted")), installed.stdout + installed.stderr
    _alpha_removes_notes(projects)

    audit = projects.run("delta", "audit", "--ci", "--no-policy", "--no-fail-fast")

    assert "shared-mcp-entries" not in audit.stdout + audit.stderr, audit.stdout
    assert "missing from" not in audit.stdout + audit.stderr, audit.stdout


@pytest.mark.parametrize("lock", ["kept", "deleted"])
def test_an_adopted_entry_is_never_removed_by_the_project_that_adopted_it(
    tmp_path: Path, apm_binary_path: Path, lock: str
) -> None:
    """beta stops declaring ``notes`` (with its lockfile, or without one so install
    retires on write evidence alone): the entry is alpha's, so it stays."""
    projects = _projects(tmp_path, apm_binary_path)
    before = projects.servers()["notes"]
    projects.undeclare("beta")
    if lock == "deleted":
        (projects.project("beta") / "apm.lock.yaml").unlink()

    again = projects.run("beta", "install", "--no-policy")

    assert again.returncode == 0, again.stdout + again.stderr
    assert projects.servers().get("notes") == before


def test_an_adoption_is_machine_local_evidence_only(tmp_path: Path, apm_binary_path: Path) -> None:
    """beta's adoption lives only in this machine's MCP evidence: reinstalling keeps
    the shared file, beta's apm.yml and apm.lock.yaml byte for byte, and the entry is
    never recorded as beta's write."""
    projects = _projects(tmp_path, apm_binary_path)
    beta = projects.project("beta")
    before = [p.read_bytes() for p in (projects.shared, beta / "apm.yml", beta / "apm.lock.yaml")]

    again = projects.run("beta", "install", "--no-policy")

    assert again.returncode == 0, again.stdout + again.stderr
    after = [p.read_bytes() for p in (projects.shared, beta / "apm.yml", beta / "apm.lock.yaml")]
    assert after == before
    evidence = _evidence(projects, "beta")
    assert _named(evidence.get("adopted")) == {"notes"}
    assert "notes" not in _named(evidence.get("writes"))


@pytest.mark.parametrize("runtime", sorted(_RUNTIMES))
def test_each_shared_runtime_warns_once_on_an_adopted_entry_removed(
    tmp_path: Path, apm_binary_path: Path, runtime: str
) -> None:
    """alpha writes ``notes`` to the runtime's shared config and beta, installing the
    same way, adopts it. Once the entry is removed, beta's audit warns once for that
    runtime and keeps exit 0, also for IntelliJ, which no beta lock row claims."""
    targets, flags, key, _ = _RUNTIMES[runtime]
    isolated = IsolatedApmEnvironment.create(tmp_path / runtime, base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    def run(name: str, *args: str) -> CommandResult:
        return runner.run(
            args,
            cwd=isolated.work_root / name,
            env=isolated.subprocess_env(overrides=_WIDE),
            scenario_id=f"shared-mcp-adopted-{runtime}",
        )

    for name in ("alpha", "beta"):
        (isolated.work_root / name).mkdir()
        dump_yaml(
            {
                "name": name,
                "version": "1.0.0",
                "targets": targets,
                "dependencies": {"mcp": [_SERVER]},
            },
            isolated.work_root / name / "apm.yml",
        )
        installed = run(name, "install", *flags, "--no-policy")
        assert installed.returncode == 0, installed.stdout + installed.stderr
    config = _shared_config(isolated, runtime)
    _drop_entry(config, key, "notes")

    audit = run("beta", "audit", "--ci", "--no-policy", "--no-fail-fast")

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert len(_detail_lines(output, runtime)) == 1, output
    assert _SERVER["url"] not in output, output
    # The printed remedy restores the entry even with CI set, where a plain install
    # with a lockfile is frozen and cannot write an entry no lock row claims.
    report = run("beta", "audit", "--ci", "--no-policy", "--no-fail-fast", "-f", "json")
    shared = [c for c in json.loads(report.stdout)["checks"] if c["name"] == "shared-mcp-entries"]
    command = shlex.split(shared[0]["remediation"]["command"])
    assert command[:3] == ["apm", "install", "--no-frozen"], command
    restored = runner.run(
        (*command[1:], "--no-policy"),
        cwd=isolated.work_root / "beta",
        env=isolated.subprocess_env(overrides={**_WIDE, "CI": "true"}),
        scenario_id=f"shared-mcp-adopted-{runtime}-ci",
    )
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert _read_servers(config, key)["notes"]
    clean = run("beta", "audit", "--ci", "--no-policy", "--no-fail-fast")
    assert "shared-mcp-entries" not in clean.stdout + clean.stderr, clean.stdout


def test_an_entry_adopted_after_a_value_change_warns_once_removed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """beta once wrote ``notes`` to IntelliJ's shared config with another URL; it now
    declares the URL alpha wrote there, so its reinstall adopts alpha's identical entry
    instead of keeping the stale write record. Once the entry is removed, beta's audit
    warns once and its remedy names ``--no-frozen``, though no beta lock row claims it."""
    targets, flags, key, _ = _RUNTIMES["intellij"]
    isolated = IsolatedApmEnvironment.create(tmp_path / "intellij", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    def install(name: str, url: str) -> None:
        (isolated.work_root / name).mkdir(exist_ok=True)
        dump_yaml(
            {
                "name": name,
                "version": "1.0.0",
                "targets": targets,
                "dependencies": {"mcp": [{**_SERVER, "url": url}]},
            },
            isolated.work_root / name / "apm.yml",
        )
        done = run(name, "install", *flags, "--no-policy")
        assert done.returncode == 0, done.stdout + done.stderr

    def run(name: str, *args: str) -> CommandResult:
        return runner.run(
            args,
            cwd=isolated.work_root / name,
            env=isolated.subprocess_env(overrides=_WIDE),
            scenario_id="shared-mcp-adopted-value-change",
        )

    config = _shared_config(isolated, "intellij")
    install("beta", "http://127.0.0.1:8000/old")
    _drop_entry(config, key, "notes")
    install("alpha", _SERVER["url"])
    install("beta", _SERVER["url"])
    assert _read_servers(config, key)["notes"]
    _drop_entry(config, key, "notes")

    audit = run("beta", "audit", "--ci", "--no-policy", "--no-fail-fast")

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert len(_detail_lines(output, "intellij")) == 1, output
    report = run("beta", "audit", "--ci", "--no-policy", "--no-fail-fast", "-f", "json")
    shared = [c for c in json.loads(report.stdout)["checks"] if c["name"] == "shared-mcp-entries"]
    assert len(shared) == 1, report.stdout
    command = shlex.split(shared[0]["remediation"]["command"])
    assert command[:3] == ["apm", "install", "--no-frozen"], command


_UNUSABLE_ROW = (
    "[!] shared-mcp-entries 1 shared MCP config(s) cannot be read -- fix or remove the "
    "unreadable shared MCP config, then run 'apm install' to write this project's MCP "
    "entries to the shared user-wide config again"
)


def test_a_looping_shared_config_folder_is_unverifiable_not_absent(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The folder holding the shared config is a symlink to itself (#6472): the config
    cannot be walked, so audit reports it as unverifiable (exit 0), never as absent."""
    projects = _projects(tmp_path, apm_binary_path)
    folder = projects.shared.parent
    shutil.rmtree(folder)
    try:
        folder.symlink_to(folder, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")
    root = projects.project("alpha")
    project_before = ArtifactSnapshot.capture(root)

    audit = _wide_audit(projects)

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert _shared_rows(output) == [_UNUSABLE_ROW], output
    assert "missing from" not in output, output
    assert folder.is_symlink() and os.readlink(folder).removeprefix("\\\\?\\") == str(folder)
    assert_unchanged(project_before, ArtifactSnapshot.capture(root))


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs POSIX permissions that bind the current user",
)
def test_an_unreadable_shared_config_folder_is_unverifiable_not_absent(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The folder holding the shared config cannot be read (#6472): ``lstat`` fails
    with a permission error, which is unverifiable, not absent; audit exits 0."""
    projects = _projects(tmp_path, apm_binary_path)
    data = json.loads(projects.shared.read_text(encoding="utf-8"))
    del data["mcpServers"]["notes"]
    projects.shared.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    folder = projects.shared.parent
    folder.chmod(0)
    try:
        audit = _wide_audit(projects)
    finally:
        folder.chmod(0o755)

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert _shared_rows(output) == [_UNUSABLE_ROW], output
    assert "missing from" not in output, output


def test_the_remedy_keeps_a_claimed_mcp_only_runtime_selected(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """targets [windsurf, copilot], installed with ``--target windsurf,intellij`` so the
    lock claims IntelliJ. Only the Windsurf entry is removed. The printed remedy names
    IntelliJ too (#6481): running it restores Windsurf and keeps IntelliJ's healthy
    entry, where plain ``apm install`` would deselect IntelliJ and remove it."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "mixed", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    project = isolated.work_root / "alpha"
    project.mkdir()
    dump_yaml(
        {
            "name": "alpha",
            "version": "1.0.0",
            "targets": ["windsurf", "copilot"],
            "dependencies": {"mcp": [_SERVER]},
        },
        project / "apm.yml",
    )

    def run(*args: str) -> CommandResult:
        return runner.run(
            args,
            cwd=project,
            env=isolated.subprocess_env(overrides=_WIDE),
            scenario_id="shared-mcp-mixed-remedy",
        )

    installed = run("install", "--target", "windsurf,intellij", "--no-policy")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    windsurf = _shared_config(isolated, "windsurf")
    intellij = _shared_config(isolated, "intellij")
    _drop_entry(windsurf, "mcpServers", "notes")

    report = run("audit", "--ci", "--no-policy", "--no-fail-fast", "-f", "json")

    assert report.returncode == 0, report.stdout + report.stderr
    shared = [c for c in json.loads(report.stdout)["checks"] if c["name"] == "shared-mcp-entries"]
    assert [(c["passed"], c.get("warned"), len(c["details"])) for c in shared] == [(True, True, 1)]
    assert shared[0]["remediation"]["command"] == "apm install --target copilot,intellij,windsurf"
    restored = run(*shlex.split(shared[0]["remediation"]["command"])[1:], "--no-policy")
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert "notes" in _read_servers(windsurf, "mcpServers")
    assert "notes" in _read_servers(intellij, "servers")
    clean = run("audit", "--ci", "--no-policy", "--no-fail-fast")
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "shared-mcp-entries" not in clean.stdout + clean.stderr


def test_an_advisory_shared_warning_is_never_told_it_fails_under_block(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """shared-mcp-entries only ever warns, under any policy (#6473): the footer calls
    it advisory and never says it fails once the policy switches to block."""
    projects = _projects(tmp_path, apm_binary_path)
    _drop_entry(projects.shared, "mcpServers", "notes")

    audit = _wide_audit(projects)

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert [
        line.strip()
        for line in output.splitlines()
        if "check(s) passed" in line or "advisory warning" in line
    ] == [
        "[*] All 17 check(s) passed",
        "1 advisory warning(s); they never fail the audit.",
    ], output
    assert "switches to block" not in output, output
    assert "notes" not in projects.servers()


def test_a_looping_intellij_config_folder_is_unverifiable_not_an_abort(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """IntelliJ's ``github-copilot/intellij`` folder is a symlink to itself (#6472):
    looking its config up is refused by containment, which audit reports as an
    unreadable shared config (exit 0), never an abort."""
    targets, flags, _, _ = _RUNTIMES["intellij"]
    isolated = IsolatedApmEnvironment.create(tmp_path / "ij", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    project = isolated.work_root / "alpha"
    project.mkdir()
    dump_yaml(
        {
            "name": "alpha",
            "version": "1.0.0",
            "targets": targets,
            "dependencies": {"mcp": [_SERVER]},
        },
        project / "apm.yml",
    )

    def run(*args: str) -> CommandResult:
        return runner.run(
            args,
            cwd=project,
            env=isolated.subprocess_env(overrides={"COLUMNS": "400"}),  # one row for --target
            scenario_id="shared-mcp-intellij-loop",
        )

    installed = run("install", *flags, "--no-policy")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    folder = _shared_config(isolated, "intellij").parent
    shutil.rmtree(folder)
    try:
        folder.symlink_to(folder, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")
    lock_before = (project / "apm.lock.yaml").read_bytes()

    audit = run("audit", "--ci", "--no-policy", "--no-fail-fast")

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert _shared_rows(output) == [
        _UNUSABLE_ROW.replace("'apm install'", "'apm install --target copilot,intellij'")
    ], output
    assert "missing from" not in output, output
    assert folder.is_symlink()
    assert (project / "apm.lock.yaml").read_bytes() == lock_before


def test_the_remedy_keeps_the_project_targets_that_configure_lsp(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """targets [windsurf, copilot] with an LSP dependency only Copilot configures, and
    an IntelliJ claim. The Windsurf entry is removed: the printed remedy keeps the
    project's own targets in its --target set (#6481), so the LSP preflight accepts it
    and running it restores Windsurf and keeps IntelliJ."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "lsp", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    project = isolated.work_root / "alpha"
    project.mkdir()
    lsp = {"name": "fx-lsp", "command": "fixture-lsp", "extensionToLanguage": {".fx": "fixture"}}
    dump_yaml(
        {
            "name": "alpha",
            "version": "1.0.0",
            "targets": ["windsurf", "copilot"],
            "dependencies": {"mcp": [_SERVER], "lsp": [lsp]},
        },
        project / "apm.yml",
    )

    def run(*args: str) -> CommandResult:
        return runner.run(
            args,
            cwd=project,
            env=isolated.subprocess_env(overrides=_WIDE),
            scenario_id="shared-mcp-lsp-remedy",
        )

    for args in (
        ("install", "--no-policy"),
        ("install", "--target", "copilot,intellij", "--no-policy"),
    ):
        installed = run(*args)
        assert installed.returncode == 0, installed.stdout + installed.stderr
    windsurf = _shared_config(isolated, "windsurf")
    intellij = _shared_config(isolated, "intellij")
    _drop_entry(windsurf, "mcpServers", "notes")

    report = run("audit", "--ci", "--no-policy", "--no-fail-fast", "-f", "json")

    assert report.returncode == 0, report.stdout + report.stderr
    shared = [c for c in json.loads(report.stdout)["checks"] if c["name"] == "shared-mcp-entries"]
    command = shared[0]["remediation"]["command"]
    assert command == "apm install --target copilot,intellij,windsurf"
    restored = run(*shlex.split(command)[1:], "--no-policy")
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert "notes" in _read_servers(windsurf, "mcpServers")
    assert "notes" in _read_servers(intellij, "servers")
    assert (
        "fx-lsp" in json.loads((project / ".github" / "lsp.json").read_text("utf-8"))["lspServers"]
    )
