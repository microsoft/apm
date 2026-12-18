"""Installed-CLI ownership and refusal contracts for global MCP targets."""

from __future__ import annotations

import json
import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
]

_TARGETS = {
    "cursor": (".cursor/mcp.json", "mcpServers"),
    "opencode": (".config/opencode/opencode.json", "mcp"),
}


@dataclass
class _Scenario:
    isolated: IsolatedApmEnvironment
    runner: ApmLifecycleRunner
    cwd: Path
    env: dict[str, str]

    def run(self, *args: str) -> CommandResult:
        """Run the installed entrypoint, retaining command output in pytest logs."""
        result = self.runner.run(args, cwd=self.cwd, env=self.env, scenario_id="global-mcp")
        print(result.command, result.returncode, result.stdout, result.stderr)
        return result

    def config(self, target: str) -> Path:
        """Return the native user config, never the caller's workspace config."""
        return self.isolated.home / _TARGETS[target][0]

    def lock(self) -> LockFile:
        """Read the durable global ownership record."""
        lock = LockFile.read(self.isolated.config_root / "apm.lock.yaml")
        assert lock is not None
        return lock


def _scenario(tmp_path: Path, binary: Path) -> _Scenario:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    cwd = isolated.work_root / "unrelated"
    cwd.mkdir()
    for relative in (".cursor/mcp.json", "opencode.json", "apm.yml"):
        path = cwd / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"workspace": "untouched"}\n', encoding="utf-8")
    return _Scenario(isolated, ApmLifecycleRunner((str(binary),)), cwd, isolated.subprocess_env())


def _server(name: str, *args: str) -> dict:
    return {
        "name": name,
        "registry": False,
        "transport": "stdio",
        "command": "printf",
        "args": list(args or ("hello",)),
    }


def _write_root(scenario: _Scenario, servers: list[dict]) -> None:
    dump_yaml(
        {
            "name": "global-mcp",
            "version": "1.0.0",
            "targets": list(_TARGETS),
            "dependencies": {"mcp": servers},
        },
        scenario.isolated.config_root / "apm.yml",
    )


def _seed(scenario: _Scenario, target: str, servers: dict) -> None:
    path = scenario.config(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"personal": {"theme": "mine"}, _TARGETS[target][1]: servers}), encoding="utf-8"
    )


def _servers(scenario: _Scenario, target: str) -> dict:
    document = json.loads(scenario.config(target).read_text(encoding="utf-8"))
    assert document["personal"] == {"theme": "mine"}
    return document[_TARGETS[target][1]]


def _conflict(result: CommandResult, name: str) -> None:
    """A differing same-name user connection is preserved and reported (#3239, #3681)."""
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert f"MCP server '{name}' conflicts with the existing" in output, output


def _workspace(scenario: _Scenario) -> dict[str, bytes]:
    return {
        path.relative_to(scenario.cwd).as_posix(): path.read_bytes()
        for path in scenario.cwd.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize("target", list(_TARGETS))
def test_installed_global_prune_preserves_skipped_foreign_name(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Removing an unowned declaration must not remove the user's same-name entry."""
    scenario = _scenario(tmp_path, apm_binary_path)
    before = _workspace(scenario)
    foreign = {"command": ["mine"], "enabled": False}
    _seed(scenario, target, {"foreign": foreign})
    install = ("install", "-g", "--target", target, "--no-policy")
    _write_root(scenario, [_server("managed")])
    assert scenario.run(*install).returncode == 0
    # An unrecorded colliding server is refused before any write (#4268).
    _write_root(scenario, [_server("foreign"), _server("managed")])
    _conflict(scenario.run(*install), "foreign")
    assert scenario.lock().mcp_target_servers == {target: ["managed"]}
    _write_root(scenario, [_server("foreign", "new-source-value"), _server("managed")])
    _conflict(scenario.run(*install), "foreign")
    assert "foreign" in _servers(scenario, target)
    assert _servers(scenario, target)["foreign"] == foreign
    assert scenario.lock().mcp_target_servers == {target: ["managed"]}
    _write_root(scenario, [_server("managed")])
    assert scenario.run(*install).returncode == 0
    assert "foreign" in _servers(scenario, target)
    assert _servers(scenario, target)["foreign"] == foreign
    assert scenario.lock().mcp_target_servers == {target: ["managed"]}
    _write_root(scenario, [])
    assert scenario.run(*install).returncode == 0
    assert _servers(scenario, target) == {"foreign": foreign}
    assert scenario.lock().mcp_target_servers == {}
    assert _workspace(scenario) == before


def test_installed_global_prune_intersects_each_targets_ownership(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The same server name can be owned in one target and foreign in another."""
    scenario = _scenario(tmp_path, apm_binary_path)
    foreign = {"command": ["mine"]}
    _seed(scenario, "cursor", {})
    _seed(scenario, "opencode", {"obsolete": foreign})
    _write_root(scenario, [_server("obsolete"), _server("keep")])
    # Owned on cursor first; the opencode collision then refuses before any
    # write (#4741), so the lock keeps only the cursor claims.
    first = scenario.run("install", "-g", "--target", "cursor", "--no-policy")
    assert first.returncode == 0, first.stdout + first.stderr
    install = ("install", "-g", "--target", "cursor,opencode", "--no-policy")
    _conflict(scenario.run(*install), "obsolete")
    assert scenario.lock().mcp_target_servers == {"cursor": ["keep", "obsolete"]}
    _write_root(scenario, [_server("keep")])
    assert scenario.run(*install).returncode == 0
    assert "obsolete" not in _servers(scenario, "cursor")
    assert _servers(scenario, "opencode")["obsolete"] == foreign


@pytest.mark.parametrize("target", list(_TARGETS))
def test_installed_direct_global_mcp_bootstrap_retarget_and_prune(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Direct install bootstraps user state and retires the old target before ownership."""
    scenario = _scenario(tmp_path, apm_binary_path)
    before = _workspace(scenario)
    for runtime in _TARGETS:
        _seed(scenario, runtime, {"personal-server": {"command": ["mine"]}})
    command = (
        "install",
        "-g",
        "--mcp",
        "probe",
        "--target",
        target,
        "--transport",
        "stdio",
        "--no-policy",
        "--",
        "printf",
        "hello",
    )
    assert scenario.run(*command).returncode == 0
    assert scenario.lock().mcp_target_servers == {target: ["probe"]}
    assert scenario.lock().mcp_config_provenance == {}
    assert (
        load_yaml(scenario.isolated.config_root / "apm.yml")["dependencies"]["mcp"][0]["name"]
        == "probe"
    )
    first = scenario.config(target).read_bytes()
    assert scenario.run(*command).returncode == 0
    assert scenario.config(target).read_bytes() == first
    if os.name != "nt":
        assert stat.S_IMODE(scenario.config(target).stat().st_mode) == 0o600
    other = next(runtime for runtime in _TARGETS if runtime != target)
    switched = tuple(other if argument == target else argument for argument in command)
    assert scenario.run(*switched).returncode == 0
    assert "probe" not in _servers(scenario, target)
    assert "probe" in _servers(scenario, other)
    assert scenario.lock().mcp_target_servers == {other: ["probe"]}
    _write_root(scenario, [])
    assert scenario.run("install", "-g", "--target", other, "--no-policy").returncode == 0
    for runtime in _TARGETS:
        assert _servers(scenario, runtime) == {"personal-server": {"command": ["mine"]}}
    assert _workspace(scenario) == before


def _link_config(config: Path, *, directory: bool) -> tuple[Path, Path]:
    """Move the config (or its directory) aside and link it back; return (link, real config)."""
    if directory:
        parent = config.parent
        destination = parent.with_name(parent.name + "-personal")
        parent.rename(destination)
        parent.symlink_to(destination, target_is_directory=True)
        return parent, destination / config.name
    observed = config.with_name("personal.json")
    config.rename(observed)
    config.symlink_to(observed)
    return config, observed


@pytest.mark.parametrize("target", list(_TARGETS))
@pytest.mark.parametrize("kind", ["file", "directory"])
@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_installed_global_mcp_writes_through_a_link_the_user_owns(
    tmp_path: Path, apm_binary_path: Path, target: str, kind: str
) -> None:
    """R104b (#5578): at -g a config the user links to their own file is updated in
    place; the link stays a link and the server lands in the real file."""
    scenario = _scenario(tmp_path, apm_binary_path)
    _seed(scenario, target, {})
    _write_root(scenario, [_server("probe")])
    command = ("install", "-g", "--target", target, "--no-policy")
    assert scenario.run(*command).returncode == 0
    config = scenario.config(target)
    link, observed = _link_config(config, directory=kind == "directory")
    pointer = os.readlink(link)
    _write_root(scenario, [_server("probe"), _server("second")])

    result = scenario.run(*command)

    assert result.returncode == 0, result.stdout + result.stderr
    assert link.is_symlink() and os.readlink(link) == pointer
    assert "second" in observed.read_text(encoding="utf-8")


@pytest.mark.parametrize("target", list(_TARGETS))
@pytest.mark.parametrize(
    "unsafe",
    ["jsonc", "file-symlink-foreign", "directory-symlink-foreign", "unreadable", "invalid-map"],
)
@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink and permission refusal contract")
def test_installed_global_mcp_refusal_preserves_owned_state(
    tmp_path: Path, apm_binary_path: Path, target: str, unsafe: str
) -> None:
    """Unsafe input fails even when the declared name was already configured."""
    scenario = _scenario(tmp_path, apm_binary_path)
    _seed(scenario, target, {})
    _write_root(scenario, [_server("probe")])
    command = ("install", "-g", "--target", target, "--no-policy")
    assert scenario.run(*command).returncode == 0
    lock_path = scenario.isolated.config_root / "apm.lock.yaml"
    lock_before = lock_path.read_bytes()
    workspace_before = _workspace(scenario)
    config = scenario.config(target)
    original = config.read_bytes()
    observed = config
    if unsafe == "jsonc":
        config.write_bytes(b"// personal comment\n" + original)
    elif unsafe == "invalid-map":
        config.write_text(json.dumps({_TARGETS[target][1]: ["personal"]}), encoding="utf-8")
    elif unsafe.endswith("-symlink-foreign"):
        # R104b (#5578): -g writes through a link only when the user owns it end to
        # end; a link another user owns (the test seam) keeps the refusal.
        link, observed = _link_config(config, directory=unsafe.startswith("directory"))
        scenario.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(
            str(path) for path in (link, observed.parent if link != config else observed)
        )
    before = observed.read_bytes()
    if unsafe == "unreadable":
        config.chmod(0)
    try:
        failed = scenario.run(*command)
    finally:
        if unsafe == "unreadable":
            config.chmod(0o600)
    assert failed.returncode != 0, failed.stdout + failed.stderr
    output = (failed.stdout + failed.stderr).lower()
    assert target in output
    assert "failed" in output
    # The runtime failure summary is an error line: stderr (RA-004).
    assert "original install command" in failed.stderr
    guidance = {
        "unreadable": "fix the file's permissions or encoding, or add this server manually",
        "invalid-map": "fix the file or add this server manually",
    }
    if unsafe in guidance:
        assert guidance[unsafe] in " ".join(failed.stdout.split())
    assert observed.read_bytes() == before
    assert lock_path.read_bytes() == lock_before
    assert _workspace(scenario) == workspace_before


def _rendered(scenario: _Scenario, target: str, server: dict, monkeypatch) -> dict:
    """Render *server* exactly as the native user config would store it."""
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.mcp_integrator import MCPIntegrator
    from apm_cli.models.dependency.mcp import MCPDependency

    monkeypatch.setenv("HOME", str(scenario.isolated.home))
    client = ClientFactory.create_client(target, user_scope=True)
    info = MCPIntegrator._build_self_defined_info(MCPDependency.from_dict(server))
    return client.render_server_config(info)


@pytest.mark.parametrize("target", list(_TARGETS))
def test_installed_global_package_update_prune_and_uninstall(
    tmp_path: Path, apm_binary_path: Path, target: str, monkeypatch
) -> None:
    """Local source revisions drive global native state and package provenance."""
    scenario = _scenario(tmp_path, apm_binary_path)
    before = _workspace(scenario)
    factory = LocalPackageFactory(scenario.isolated.work_root / "sources")
    native = "${env:GLOBAL_MCP_TOKEN}" if target == "cursor" else "{env:GLOBAL_MCP_TOKEN}"
    managed = {
        **_server("managed", "./relative/server.js"),
        "env": {"TOKEN": native, "STATIC": "../config"},
    }
    package = factory.create(
        "global-mcp-package", mcp_dependencies=[managed, _server("obsolete"), _server("foreign")]
    )
    # An identical user entry under a declared name stays foreign: never
    # claimed, updated or retired (a differing one is a conflict, #3681).
    foreign = _rendered(scenario, target, _server("foreign"), monkeypatch)
    _seed(scenario, target, {"foreign": foreign})
    install = ("install", "-g", "--target", target, "--no-policy", "--trust-transitive-mcp")
    assert scenario.run(*install, str(package.root)).returncode == 0
    lock = scenario.lock()
    assert lock.mcp_config_provenance == {
        name: "global-mcp-package" for name in ("managed", "obsolete", "foreign")
    }
    assert lock.mcp_target_servers == {target: ["managed", "obsolete"]}
    entry = _servers(scenario, target)["managed"]
    assert entry["env" if target == "cursor" else "environment"] == managed["env"]
    assert entry["args" if target == "cursor" else "command"][-1] == "./relative/server.js"
    stable = scenario.config(target).read_bytes()
    lock_before = (scenario.isolated.config_root / "apm.lock.yaml").read_bytes()
    assert scenario.run(*install).returncode == 0
    assert scenario.config(target).read_bytes() == stable
    assert (scenario.isolated.config_root / "apm.lock.yaml").read_bytes() == lock_before
    manifest = load_yaml(package.manifest_path)
    managed["args"] = ["./relative/revision-two.js"]
    manifest["dependencies"]["mcp"] = [managed]
    dump_yaml(manifest, package.manifest_path)
    assert scenario.run("update", "-g", "--yes", "--target", target).returncode == 0
    servers = _servers(scenario, target)
    assert "foreign" in servers
    assert servers["foreign"] == foreign
    assert "obsolete" not in servers
    assert (
        servers["managed"]["args" if target == "cursor" else "command"][-1]
        == "./relative/revision-two.js"
    )
    assert scenario.lock().mcp_config_provenance == {"managed": "global-mcp-package"}
    assert scenario.lock().mcp_configs["managed"]["args"] == ["./relative/revision-two.js"]
    assert scenario.run("uninstall", "-g", str(package.root)).returncode == 0
    assert _servers(scenario, target) == {"foreign": foreign}
    assert _workspace(scenario) == before


@pytest.mark.parametrize("target", list(_TARGETS))
def test_direct_retarget_failure_retains_old_ownership(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Failure cleaning a retired target must retain its durable ownership."""
    scenario = _scenario(tmp_path, apm_binary_path)
    for runtime in _TARGETS:
        _seed(scenario, runtime, {})
    command = (
        "install",
        "-g",
        "--mcp",
        "probe",
        "--target",
        target,
        "--transport",
        "stdio",
        "--no-policy",
        "--",
        "printf",
        "hello",
    )
    assert scenario.run(*command).returncode == 0
    old_lock = (scenario.isolated.config_root / "apm.lock.yaml").read_bytes()
    config = scenario.config(target)
    unsafe = b"// keep this comment\n" + config.read_bytes()
    config.write_bytes(unsafe)
    other = next(runtime for runtime in _TARGETS if runtime != target)
    result = scenario.run(*(other if arg == target else arg for arg in command))
    assert result.returncode != 0, result.stdout + result.stderr
    assert config.read_bytes() == unsafe
    assert (scenario.isolated.config_root / "apm.lock.yaml").read_bytes() == old_lock
    assert scenario.lock().mcp_target_servers == {target: ["probe"]}
    assert _servers(scenario, other) == {}
    config.write_bytes(unsafe.split(b"\n", 1)[1])
    assert scenario.run(*(other if arg == target else arg for arg in command)).returncode == 0
    assert scenario.lock().mcp_target_servers == {other: ["probe"]}
    assert "probe" not in _servers(scenario, target)


@pytest.mark.parametrize("enabled", [True, 1])
def test_legacy_global_opencode_adoption_preserves_json_types(
    tmp_path: Path, apm_binary_path: Path, enabled: bool | int
) -> None:
    """A legacy install adopts only a JSON-exact native baseline before cleanup."""
    scenario = _scenario(tmp_path, apm_binary_path)
    _seed(scenario, "opencode", {})
    _write_root(scenario, [_server("probe")])
    command = ("install", "-g", "--target", "opencode", "--no-policy")
    assert scenario.run(*command).returncode == 0
    lock_path = scenario.isolated.config_root / "apm.lock.yaml"
    legacy = load_yaml(lock_path)
    legacy.pop("mcp_target_servers", None)
    legacy.pop("deployment_ledger", None)
    dump_yaml(legacy, lock_path)
    native = _servers(scenario, "opencode")["probe"]
    native["enabled"] = enabled
    _seed(scenario, "opencode", {"probe": native})
    adopted = scenario.run(*command)
    if enabled is True:
        assert adopted.returncode == 0, adopted.stdout
    else:
        _conflict(adopted, "probe")
    expected = {"opencode": ["probe"]} if enabled is True else {}
    assert scenario.lock().mcp_target_servers == expected
    _write_root(scenario, [])
    assert scenario.run(*command).returncode == 0
    assert _servers(scenario, "opencode") == ({} if enabled is True else {"probe": native})


@pytest.mark.parametrize("target", list(_TARGETS))
@pytest.mark.skipif(os.name == "nt", reason="POSIX home-alias contract")
def test_global_mcp_accepts_home_alias(tmp_path: Path, apm_binary_path: Path, target: str) -> None:
    """The trusted home alias is not an unsafe descendant symlink."""
    scenario = _scenario(tmp_path, apm_binary_path)
    alias = scenario.isolated.root / "home-alias"
    alias.symlink_to(scenario.isolated.home, target_is_directory=True)
    scenario.env["HOME"] = str(alias)
    _seed(scenario, target, {})
    _write_root(scenario, [_server("probe")])
    assert scenario.run("install", "-g", "--target", target, "--no-policy").returncode == 0
    assert "probe" in _servers(scenario, target)


@pytest.mark.parametrize("target", list(_TARGETS))
@pytest.mark.skipif(os.name == "nt", reason="POSIX cleanup write-failure contract")
def test_direct_retarget_cleanup_write_failure_can_be_repaired(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A late cleanup failure keeps both actual deployments owned through retry."""
    scenario = _scenario(tmp_path, apm_binary_path)
    foreign = {"command": ["mine"]}
    for runtime in _TARGETS:
        _seed(scenario, runtime, {"foreign": foreign})
    command = (
        "install",
        "-g",
        "--mcp",
        "probe",
        "--target",
        target,
        "--transport",
        "stdio",
        "--no-policy",
        "--",
        "printf",
        "hello",
    )
    assert scenario.run(*command).returncode == 0
    other = next(runtime for runtime in _TARGETS if runtime != target)
    switched = tuple(other if argument == target else argument for argument in command)
    parent = scenario.config(target).parent
    old_mode = stat.S_IMODE(parent.stat().st_mode)
    old_config = scenario.config(target).read_bytes()
    parent.chmod(0o500)
    try:
        failed = scenario.run(*switched)
    finally:
        parent.chmod(old_mode)
    assert failed.returncode != 0, failed.stdout + failed.stderr
    assert scenario.config(target).read_bytes() == old_config
    assert "probe" in _servers(scenario, other)
    assert scenario.lock().mcp_target_servers == {target: ["probe"], other: ["probe"]}
    assert scenario.run(*switched).returncode == 0
    assert scenario.lock().mcp_target_servers == {other: ["probe"]}
    assert "probe" not in _servers(scenario, target)
    _write_root(scenario, [])
    assert scenario.run("install", "-g", "--target", other, "--no-policy").returncode == 0
    for runtime in _TARGETS:
        assert _servers(scenario, runtime) == {"foreign": foreign}


def _foreign_config_link(
    scenario: _Scenario, parent: str = ".config"
) -> tuple[Path, Path, dict[str, bytes]]:
    """~/<parent> as a link to a directory another user owns (the test seam); return its state."""
    config = scenario.isolated.home / parent
    destination = scenario.isolated.work_root / f"someone-elses{parent}"
    if config.exists():
        config.rename(destination)
    else:
        destination.mkdir()
    (destination / "git").mkdir(exist_ok=True)
    (destination / "git" / "config").write_text("[user]\n\tname = other\n", encoding="utf-8")
    config.symlink_to(destination, target_is_directory=True)
    scenario.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(
        dict.fromkeys(str(p) for p in (config, destination, destination.resolve()))
    )
    return config, destination, _tree_state(destination)


def _tree_state(root: Path) -> dict[str, bytes]:
    """Every entry under *root*: files by bytes, directories as present."""
    return {
        path.relative_to(root).as_posix(): (path.read_bytes() if path.is_file() else b"<dir>")
        for path in sorted(root.rglob("*"))
    }


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_install_g_refuses_an_opencode_root_behind_a_foreign_config_link(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """AUD G1 (#5578): ~/.config is a link another user owns and ~/.config/opencode is
    missing. install -g --target opencode fails before creating anything there: exit 1,
    the link named once, the foreign directory byte- and entry-unchanged."""
    scenario = _scenario(tmp_path, apm_binary_path)
    _write_root(scenario, [_server("probe")])
    link, destination, before = _foreign_config_link(scenario)

    result = scenario.run("install", "-g", "--target", "opencode", "--no-policy")

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    refusals = output.count("Refusing to write through the link") + output.count(
        "opencode.json: APM does not write MCP config through symlinks"
    )
    assert refusals == 1, output
    assert link.is_symlink() and os.readlink(link) == str(destination)
    assert _tree_state(destination) == before, output


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_compile_g_refuses_an_opencode_root_behind_a_foreign_config_link(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """AUD G2 (#5578): compile -g writes ~/.config/opencode/AGENTS.md. Once ~/.config is a
    link another user owns, compile -g fails before creating the output directory or
    file there: exit 1, the link named once, the foreign directory unchanged."""
    from tests.utils.local_package import LocalPackageFactory

    scenario = _scenario(tmp_path, apm_binary_path)
    factory = LocalPackageFactory(scenario.isolated.package_root)
    package = factory.create("oc-rules", targets=("opencode",))
    factory.add_instruction(package, "style", "---\ndescription: Style\n---\n# Style\nOC-STYLE\n")
    installed = scenario.run(
        "install", "-g", str(package.root), "--target", "opencode", "--no-policy"
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    opencode = scenario.isolated.home / ".config" / "opencode"
    if opencode.exists():
        for path in sorted(opencode.rglob("AGENTS.md")):
            path.unlink()
    link, destination, before = _foreign_config_link(scenario)

    result = scenario.run("compile", "-g")

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert output.count("Refusing to write through the link") == 1, output
    assert link.is_symlink() and os.readlink(link) == str(destination)
    assert _tree_state(destination) == before, output


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
@pytest.mark.parametrize(
    ("target", "parent"),
    [("opencode", ".config"), ("antigravity", ".gemini"), ("windsurf", ".codeium")],
)
def test_install_g_refuses_a_nested_root_behind_a_foreign_parent_link(
    tmp_path: Path, apm_binary_path: Path, target: str, parent: str
) -> None:
    """R104b (#5578): a nested -g root (~/.config/opencode, ~/.gemini/config,
    ~/.codeium/windsurf) is missing and its PARENT is a link another user owns. With no
    MCP in play, so no MCP refusal masks it, installing a skill fails before any byte:
    exit 1, the link named once, the foreign directory byte- and entry-unchanged."""
    scenario = _scenario(tmp_path, apm_binary_path)
    _write_root(scenario, [])
    factory = LocalPackageFactory(scenario.isolated.package_root)
    package = factory.create(f"{target}-skill", targets=(target,))
    factory.add_skill(package, "demo", "---\nname: demo\ndescription: Demo\n---\n# Demo\n")
    link, destination, before = _foreign_config_link(scenario, parent)

    result = scenario.run("install", "-g", str(package.root), "--target", target, "--no-policy")

    output = " ".join((result.stdout + result.stderr).split())
    assert _tree_state(destination) == before, output  # nothing written behind the link
    assert result.returncode == 1, output
    refusals = output.count("Refusing to write through the link") + output.count(
        f"symlinked path component: {parent} -> {destination}."
    )
    assert refusals == 1, output
    assert link.is_symlink() and os.readlink(link) == str(destination)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_uninstall_g_names_a_foreign_parent_link_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5598 (RT-HK): a command installed under ~/.config/opencode, then ~/.config becomes a
    link another user owns. uninstall -g fails before any change and names the link once
    with the link remedy, never as an unmanaged lockfile path (I9)."""
    scenario = _scenario(tmp_path, apm_binary_path)
    _write_root(scenario, [])
    factory = LocalPackageFactory(scenario.isolated.package_root)
    package = factory.create("opencode-skill", targets=("opencode",))
    factory.add_skill(package, "demo", "---\nname: demo\ndescription: Demo\n---\n# Demo\n")
    # OpenCode user skills go to ~/.agents/skills (#5831); a command keeps a
    # recorded file under ~/.config/opencode.
    factory.add_command(package, "demo", "---\ndescription: Demo\n---\nRun the demo.\n")
    installed = scenario.run(
        "install", "-g", str(package.root), "--target", "opencode", "--no-policy"
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    link, destination, before = _foreign_config_link(scenario)
    manifest = (scenario.isolated.config_root / "apm.yml").read_bytes()

    result = scenario.run("uninstall", "-g", str(package.root))

    output = " ".join((result.stdout + result.stderr).split())
    assert _tree_state(destination) == before, output
    assert (scenario.isolated.config_root / "apm.yml").read_bytes() == manifest, output
    assert result.returncode == 1, output
    assert "records paths APM does not manage" not in output, output
    refusals = output.count("Refusing to write through the link") + output.count(
        f"symlinked path component: .config -> {destination}."
    )
    assert refusals == 1, output
    assert link.is_symlink() and os.readlink(link) == str(destination)


# The parent link and the file APM writes below it, per nested -g root.
_NESTED_SKILL_DIRS = {
    # OpenCode user skills go to ~/.agents/skills (#5831); its command stays here.
    "opencode": (".config", ".config/opencode/commands/demo.md"),
    "antigravity": (".gemini", ".gemini/config/skills/demo/SKILL.md"),
    "windsurf": (".codeium", ".codeium/windsurf/workflows/demo.md"),
}


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
@pytest.mark.parametrize("target", sorted(_NESTED_SKILL_DIRS))
def test_install_and_uninstall_g_write_through_a_parent_link_the_user_owns(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """R193 (#5578): a dotfiles-managed parent of a nested -g root (~/.config,
    ~/.gemini, ~/.codeium) is a link the user owns. install -g delivers the skill once
    into the link's target and keeps the link; uninstall -g removes only APM's skill
    and leaves the user's own file. No raw containment error is shown."""
    parent, written_rel = _NESTED_SKILL_DIRS[target]
    scenario = _scenario(tmp_path, apm_binary_path)
    _write_root(scenario, [])
    factory = LocalPackageFactory(scenario.isolated.package_root)
    package = factory.create(f"{target}-skill", targets=(target,))
    factory.add_skill(package, "demo", "---\nname: demo\ndescription: Demo\n---\n# Demo\n")
    factory.add_command(package, "demo", "---\ndescription: Demo\n---\nRun the demo.\n")
    home = scenario.isolated.home
    destination = scenario.isolated.work_root / f"dotfiles{parent}"
    (destination / "mine").mkdir(parents=True)
    (destination / "mine" / "keep.txt").write_text("mine\n", encoding="utf-8")
    link = home / parent
    if link.exists():
        shutil.rmtree(link)
    link.symlink_to(destination, target_is_directory=True)
    written = destination / Path(written_rel).relative_to(parent)

    installed = scenario.run("install", "-g", str(package.root), "--target", target, "--no-policy")

    output = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, output
    assert "Cannot verify containment" not in output, output
    assert "symlinked path component" not in output, output
    assert link.is_symlink() and os.readlink(link) == str(destination)
    assert written.is_file(), output  # delivered into the link's target

    removed = scenario.run("uninstall", "-g", str(package.root))

    output = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0, output
    assert not written.exists(), output
    assert (destination / "mine" / "keep.txt").read_text(encoding="utf-8") == "mine\n"
    assert link.is_symlink() and os.readlink(link) == str(destination)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_compile_g_writes_through_a_config_link_the_user_owns(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R193 (#5578): with ~/.config a link the user owns, compile -g writes
    ~/.config/opencode/AGENTS.md into the link's target, once, and keeps the link."""
    scenario = _scenario(tmp_path, apm_binary_path)
    _write_root(scenario, [])
    home = scenario.isolated.home
    destination = scenario.isolated.work_root / "dotfiles.config"
    destination.mkdir()
    link = home / ".config"
    if link.exists():
        shutil.rmtree(link)
    link.symlink_to(destination, target_is_directory=True)
    factory = LocalPackageFactory(scenario.isolated.package_root)
    package = factory.create("oc-rules", targets=("opencode",))
    factory.add_instruction(package, "style", "---\ndescription: Style\n---\n# Style\nOC-STYLE\n")
    installed = scenario.run(
        "install", "-g", str(package.root), "--target", "opencode", "--no-policy"
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr

    result = scenario.run("compile", "-g")

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    agents = destination / "opencode" / "AGENTS.md"
    assert agents.is_file(), output
    assert agents.read_text(encoding="utf-8").count("OC-STYLE") == 1, output
    assert link.is_symlink() and os.readlink(link) == str(destination)
