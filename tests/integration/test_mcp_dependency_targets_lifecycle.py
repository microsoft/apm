"""Per-dependency ``targets:`` scopes MCP servers and per-target pruning (#2606).

``targets`` on a ``dependencies.mcp`` entry selects which targets receive the
server. It is never written into a native MCP config, and a target-scoped
install keeps servers that are still declared for the targets it skips: an
install narrowed by ``--target`` changes only the targets it names (#4562).
A named ``apm install <pkg>`` configures only the servers the named packages
add: root-manifest servers wait for a plain install (#5555).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.deps.lockfile import LockFile
from tests.integration._mcp_chain_kit import Chain, stdio_server
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.promise(
        "P-LAW-routing.authorized_targets_only",
        "P-LAW-filesystem.open_world_observation",
        "P-OWN-mcp-declaration-scope",
        "P-INV-I2",
    ),
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
]


def _scoped(name: str, *targets: str) -> dict:
    return {**stdio_server(name, name), "targets": list(targets)}


def test_project_dependency_targets_scope_servers_per_target(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    chain = Chain(tmp_path / "project", apm_binary_path, dirs=(".claude", ".cursor"))
    chain.write_manifest(
        [_scoped("srv-claude-only", "claude"), _scoped("srv-cursor-only", "cursor")],
        targets=["claude", "cursor"],
    )
    result = chain.ok("install", "--no-policy")
    assert "preserved in extra" not in result.stdout + result.stderr

    assert set(chain.servers("claude")) == {"srv-claude-only"}
    assert set(chain.servers("cursor")) == {"srv-cursor-only"}
    for target in ("claude", "cursor"):
        for entry in chain.servers(target).values():
            assert "targets" not in entry, target
    assert chain.lock()["mcp_target_servers"] == {
        "claude": ["srv-claude-only"],
        "cursor": ["srv-cursor-only"],
    }

    # Retargeting a server prunes it only from the target it no longer selects.
    chain.write_manifest(
        [_scoped("srv-claude-only", "cursor"), _scoped("srv-cursor-only", "cursor")],
        targets=["claude", "cursor"],
    )
    chain.ok("install", "--no-policy")
    assert chain.servers("claude") == {}
    assert set(chain.servers("cursor")) == {"srv-claude-only", "srv-cursor-only"}
    chain.ok("install", "--no-policy", "--frozen")

    # An entry whose targets miss every active target is skipped, with a warning.
    chain.write_manifest(
        [_scoped("srv-claude-only", "cursor"), _scoped("srv-codex-only", "codex")],
        targets=["claude", "cursor"],
    )
    result = chain.ok("install", "--no-policy")
    output = " ".join((result.stdout + result.stderr).split())
    assert "srv-codex-only: MCP server targets [codex] do not overlap" in output
    assert "srv-codex-only" not in chain.servers("claude")
    assert "srv-codex-only" not in chain.servers("cursor")
    assert chain.lock()["mcp_target_servers"] == {"cursor": ["srv-claude-only"]}

    # A target the manifest itself drops leaves every entry's reach.
    chain.write_manifest(
        [_scoped("srv-claude-only", "cursor"), _scoped("srv-cursor-only", "cursor")],
        targets=["claude"],
    )
    chain.ok("install", "--no-policy")
    assert chain.servers("cursor") == {}
    assert chain.lock().get("mcp_target_servers", {}) == {}


def test_global_target_scoped_install_keeps_servers_declared_for_other_targets(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    chain = Chain(tmp_path / "global", apm_binary_path)
    home = chain.isolated.home
    for directory in (".claude", ".codex"):
        (home / directory).mkdir(parents=True, exist_ok=True)
    apm_home = Path(chain.env["APM_HOME"])
    apm_home.mkdir(parents=True, exist_ok=True)

    def write_global(mcp: list[dict]) -> None:
        manifest = {"name": "global", "version": "1.0.0", "dependencies": {"mcp": mcp}}
        (apm_home / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")

    def claude_servers() -> dict:
        path = home / ".claude.json"
        return json.loads(path.read_text("utf-8")).get("mcpServers", {}) if path.exists() else {}

    write_global([stdio_server("srv-a", "a"), stdio_server("srv-c", "c")])
    chain.ok("install", "-g", "--no-policy", "--only", "mcp", "--target", "claude")
    assert set(claude_servers()) == {"srv-a", "srv-c"}
    lock_path = apm_home / "apm.lock.yaml"
    receipt = DeploymentLedgerCodec.mcp_native_hashes(LockFile.read(lock_path))["claude"]["srv-a"]

    # A narrowed --target leaves claude's still-declared servers alone (#4562).
    write_global(
        [_scoped("srv-a", "claude"), _scoped("srv-b", "codex"), stdio_server("srv-c", "c")]
    )
    result = chain.ok("install", "-g", "--no-policy", "--only", "mcp", "--target", "codex")
    assert "Removed stale MCP server" not in result.stdout
    assert set(claude_servers()) == {"srv-a", "srv-c"}

    codex_text = (home / ".codex" / "config.toml").read_text("utf-8")
    codex_names = {
        name
        for name in re.findall(r"^\[mcp_servers\.([^\].]+)\]$", codex_text, re.M)
        if not name.endswith(".env")
    }
    assert codex_names == {"srv-b", "srv-c"}
    assert not re.search(r"^targets\s*=", codex_text, re.M)
    lock = yaml.safe_load(lock_path.read_text("utf-8"))
    assert lock["mcp_target_servers"] == {
        "claude": ["srv-a", "srv-c"],
        "codex": ["srv-b", "srv-c"],
    }
    kept = DeploymentLedgerCodec.mcp_native_hashes(LockFile.read(lock_path))["claude"]
    assert kept["srv-a"] == receipt

    # Undeclaring a server still retires it from the target outside this run.
    write_global([_scoped("srv-b", "codex"), stdio_server("srv-c", "c")])
    chain.ok("install", "-g", "--no-policy", "--only", "mcp", "--target", "codex")
    assert set(claude_servers()) == {"srv-c"}


@pytest.mark.parametrize("scope", ["user", "project"])
def test_a_narrowed_target_keeps_still_declared_servers_on_other_targets(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#4562: ``--target codex`` after a codex,cursor install leaves cursor untouched."""
    chain = Chain(tmp_path / scope, apm_binary_path, dirs=(".cursor",))
    home = chain.isolated.home
    user = scope == "user"
    root = Path(chain.env["APM_HOME"]) if user else chain.project
    deploy = home if user else chain.project
    for directory in (".cursor", ".codex"):
        (deploy / directory).mkdir(parents=True, exist_ok=True)
    root.mkdir(parents=True, exist_ok=True)
    manifest = {"name": scope, "version": "1.0.0"}
    manifest["dependencies"] = {"mcp": [stdio_server("example-stdio", "example")]}
    (root / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    flags = ("-g",) if user else ()
    cursor = deploy / ".cursor" / "mcp.json"

    chain.ok("install", *flags, "--no-policy", "--target", "codex,cursor")
    configured = cursor.read_bytes()
    assert "example-stdio" in json.loads(configured)["mcpServers"]

    narrowed = chain.ok("install", *flags, "--no-policy", "--only", "mcp", "--target", "codex")
    assert "Removed stale MCP server" not in narrowed.stdout + narrowed.stderr
    assert cursor.read_bytes() == configured
    lock = yaml.safe_load((root / "apm.lock.yaml").read_text("utf-8"))
    assert lock["mcp_target_servers"] == {"codex": ["example-stdio"], "cursor": ["example-stdio"]}

    # The next install that targets cursor finds its entry current.
    later = chain.ok("install", *flags, "--no-policy", "--only", "mcp", "--target", "cursor")
    assert "All servers up to date" in later.stdout, later.stdout
    assert "Removed stale MCP server" not in later.stdout + later.stderr
    assert cursor.read_bytes() == configured


def test_project_retained_claims_survive_exclude_retarget_and_pending_updates(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Exclusion keeps claims, skipped targets get later updates, shared-file retarget keeps."""
    chain = Chain(tmp_path / "retained", apm_binary_path, dirs=(".claude", ".cursor"))
    manifest_targets = ["claude", "cursor", "copilot"]
    chain.write_manifest(
        [_scoped("srv-cursor", "cursor"), _scoped("srv-shared", "claude")],
        targets=manifest_targets,
    )
    chain.ok("install", "--no-policy")
    assert chain.servers("cursor")["srv-cursor"]["args"] == ["srv-cursor"]

    # --exclude skips a target the manifest still lists: its claims stay.
    excluded = chain.ok("install", "--no-policy", "--exclude", "cursor")
    assert "Removed stale MCP server" not in excluded.stdout + excluded.stderr
    assert "srv-cursor" in chain.servers("cursor")
    assert chain.lock()["mcp_target_servers"]["cursor"] == ["srv-cursor"]

    # A declaration change made while cursor is skipped lands on its next install.
    updated = {**_scoped("srv-cursor", "cursor"), "args": ["srv-cursor", "--v2"]}
    chain.write_manifest([updated, _scoped("srv-shared", "claude")], targets=manifest_targets)
    chain.ok("install", "--no-policy", "--exclude", "cursor")
    assert chain.servers("cursor")["srv-cursor"]["args"] == ["srv-cursor"]
    chain.ok("install", "--no-policy")
    assert chain.servers("cursor")["srv-cursor"]["args"] == ["srv-cursor", "--v2"]

    # Retargeting between claude and copilot keeps the one shared .mcp.json entry.
    chain.write_manifest([updated, _scoped("srv-shared", "copilot")], targets=manifest_targets)
    chain.ok("install", "--no-policy")
    assert "srv-shared" in chain.servers("copilot")
    assert chain.lock()["mcp_target_servers"].get("claude", []) == []
    assert chain.lock()["mcp_target_servers"]["copilot"] == ["srv-shared"]


@pytest.mark.parametrize(
    ("spelling", "alias"),
    (("copilot", False), ("Copilot", False), ("vscode", True), ("VSCode", True)),
)
def test_project_exclude_reads_like_target(
    tmp_path: Path, apm_binary_path: Path, spelling: str, alias: bool
) -> None:
    """Project ``--exclude`` folds case and honours aliases like ``--target`` (C4, #3967)."""
    chain = Chain(tmp_path / "exclude", apm_binary_path, dirs=(".cursor",))
    chain.write_manifest([stdio_server("srv", "srv")], targets=["copilot", "cursor"])
    result = chain.ok("install", "--no-policy", "--exclude", spelling)
    output = " ".join((result.stdout + result.stderr).split())
    assert output.count("is deprecated and will") == (1 if alias else 0)
    assert chain.servers("copilot") == {}
    assert set(chain.servers("cursor")) == {"srv"}
    assert set(chain.lock()["mcp_target_servers"]) == {"cursor"}


def test_project_exclude_unknown_value_warns_and_alias_keeps_exit_code(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """An unknown ``--exclude`` warns; alias case spellings share one exit code (C4)."""
    chain = Chain(tmp_path / "unknown", apm_binary_path)
    chain.write_manifest([stdio_server("srv", "srv")], targets=["copilot"])
    result = chain.ok("install", "--no-policy", "--exclude", "bogus")
    output = " ".join((result.stdout + result.stderr).split())
    assert output.count("names no target or MCP runtime") == 1
    assert set(chain.servers("copilot")) == {"srv"}

    codes = {
        chain.run("install", "--no-policy", "--exclude", v).returncode for v in ("vscode", "VSCode")
    }
    assert len(codes) == 1, codes


def test_removing_the_last_mcp_server_is_reported_as_a_change(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The install summary counts an MCP removal; it never says nothing changed (#3989)."""
    chain = Chain(tmp_path / "project", apm_binary_path, dirs=(".claude",))
    chain.write_manifest([stdio_server("fetch", "fetch")], targets=["claude"])
    chain.ok("install", "--no-policy")
    assert set(chain.servers("claude")) == {"fetch"}

    chain.write_manifest([], targets=["claude"])
    result = chain.ok("install", "--no-policy")
    text = result.stdout + result.stderr
    assert chain.servers("claude") == {}
    assert "Removed 1 stale MCP server" in text, text
    assert "No changes" not in text, text


def _skill_package(root: Path, name: str, mcp: list[dict] | None = None) -> Path:
    manifest: dict = {"name": name, "version": "1.0.0"}
    if mcp:
        manifest["dependencies"] = {"mcp": mcp}
    skill = root / ".apm" / "skills" / name / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    skill.write_text(f"---\nname: {name}\ndescription: {name} skill\n---\n\nTest.\n", "utf-8")
    return root


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink()
    }


def _changed(before: dict[str, bytes], after: dict[str, bytes]) -> set[str]:
    return {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}


def _checked(chain: Chain, *args: str, exit_code: int = 0) -> CommandResult:
    """Run with an exact exit code (I8), ASCII output (I6) and no duplicate status line (I9)."""
    result = chain.run(*args)
    assert result.returncode == exit_code, (args, result.stdout, result.stderr)
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), (args, stream)
        status = [line.strip() for line in stream.splitlines() if line.lstrip().startswith("[")]
        assert len(status) == len(set(status)), (args, stream)
    return result


@pytest.mark.parametrize("scope", ["user", "project"])
def test_a_named_install_configures_only_the_named_package_servers(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#5555: ``apm install <pkg>`` leaves unlocked root MCP servers to a plain install."""
    chain = Chain(tmp_path / scope, apm_binary_path)
    user = scope == "user"
    home = chain.isolated.home
    root = Path(chain.env["APM_HOME"]) if user else chain.project
    deploy = home if user else chain.project
    root.mkdir(parents=True, exist_ok=True)
    codex = deploy / ".codex" / "config.toml"
    codex.parent.mkdir(parents=True, exist_ok=True)
    codex.write_text('[mcp_servers.codex-fixture]\ncommand = "/usr/bin/true"\n', "utf-8")
    lock_path = root / "apm.lock.yaml"
    flags = ("-g", "--target", "codex") if user else ("--target", "codex")
    pkgs = chain.isolated.work_root / "pkgs"
    plain = _skill_package(pkgs / "plain", "plain")
    owned = _skill_package(pkgs / "owned", "owned", [stdio_server("pkg-srv", "pkg")])

    def write_root(*args: str) -> None:
        path = root / "apm.yml"
        manifest = yaml.safe_load(path.read_text("utf-8")) if path.exists() else {}
        manifest = manifest or {"name": scope, "version": "1.0.0"}
        manifest.setdefault("dependencies", {})["mcp"] = [stdio_server("root-srv", *args)]
        path.write_text(yaml.safe_dump(manifest), encoding="utf-8")

    def lock() -> dict:
        return (yaml.safe_load(lock_path.read_text("utf-8")) or {}) if lock_path.exists() else {}

    def ok(*args: str) -> CommandResult:
        return _checked(chain, *args)

    def codex_names() -> set[str]:
        return set(re.findall(r"^\[mcp_servers\.([^\].]+)\]$", codex.read_text("utf-8"), re.M))

    write_root("root")
    seeded = codex.read_bytes()
    before = _tree(chain.isolated.root)

    # A package with no MCP server adds none and leaves root-srv unconfigured.
    result = ok("install", str(plain), *flags)
    output = result.stdout + result.stderr
    assert codex.read_bytes() == seeded
    assert "mcp_servers" not in lock()
    assert "root-srv" not in output
    assert "Configured" not in output
    written = _changed(before, _tree(chain.isolated.root))
    assert not {path for path in written if ".codex" in path or "mcp" in path}, written
    assert any(path.endswith("skills/plain/SKILL.md") for path in written), written

    # A named package that brings its own server gets exactly that server.
    result = ok("install", str(owned), *flags, "--trust-transitive-mcp")
    assert "Configured 1 server" in result.stdout
    assert codex_names() == {"codex-fixture", "pkg-srv"}
    assert lock()["mcp_servers"] == ["pkg-srv"]

    # The plain install converges the root manifest, then is byte-stable (I2).
    ok("install", *flags, "--trust-transitive-mcp")
    assert codex_names() == {"codex-fixture", "pkg-srv", "root-srv"}
    recorded = lock()
    assert sorted(recorded["mcp_servers"]) == ["pkg-srv", "root-srv"]
    converged = (codex.read_bytes(), lock_path.read_bytes())
    ok("install", *flags, "--trust-transitive-mcp")
    assert (codex.read_bytes(), lock_path.read_bytes()) == converged
    if not user:
        # I3: the audit verdict and a frozen install agree on the converged state.
        ok("audit", "--ci")
        ok("install", "--frozen", *flags)
        assert (codex.read_bytes(), lock_path.read_bytes()) == converged

    # A recorded root server is kept as recorded: a manifest edit waits too.
    write_root("edited")
    ok("install", str(plain), *flags)
    assert codex.read_bytes() == converged[0]
    kept = lock()
    for field in ("mcp_servers", "mcp_configs", "mcp_target_servers"):
        assert kept[field] == recorded[field], field

    # Without a lockfile, receipt cleanup still counts the deferred root-srv as declared.
    lock_path.unlink()
    ok("install", str(plain), *flags)
    assert "root-srv" in codex_names()


def test_a_named_install_leaves_a_foreign_entry_named_like_a_root_server(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5555: the commit gate judges only the servers the named install writes."""
    chain = Chain(tmp_path / "foreign", apm_binary_path, dirs=(".codex",))
    codex = chain.project / ".codex" / "config.toml"
    codex.write_text('[mcp_servers.root-srv]\ncommand = "/usr/bin/true"\n', "utf-8")
    seeded = codex.read_bytes()
    chain.write_manifest([stdio_server("root-srv", "root")])
    plain = _skill_package(chain.isolated.work_root / "pkgs" / "plain", "plain")

    _checked(chain, "install", str(plain), "--target", "codex")
    assert codex.read_bytes() == seeded
    assert (chain.project / ".agents" / "skills" / "plain" / "SKILL.md").is_file()
    assert "mcp_servers" not in chain.lock()

    # The plain install that would write root-srv still refuses the foreign entry.
    _checked(chain, "install", "--target", "codex", exit_code=1)
    assert codex.read_bytes() == seeded


def test_a_named_update_refuses_a_root_collision_before_any_write(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5555: ``apm update PKG`` reconciles every root server, so its preflight judges them all."""
    chain = Chain(tmp_path / "update", apm_binary_path, dirs=(".codex",))
    codex = chain.project / ".codex" / "config.toml"
    codex.write_text('[mcp_servers.root-srv]\ncommand = "/usr/bin/true"\n', "utf-8")
    chain.write_manifest([stdio_server("root-srv", "root")])
    plain = _skill_package(chain.isolated.work_root / "pkgs" / "plain", "plain")
    _checked(chain, "install", str(plain), "--target", "codex")
    source = plain / ".apm" / "skills" / "plain" / "SKILL.md"
    source.write_text(source.read_text("utf-8").replace("Test.", "Edited."), "utf-8")
    before = _tree(chain.project)

    _checked(chain, "update", str(plain), "--target", "codex", "--yes", exit_code=1)
    assert _changed(before, _tree(chain.project)) == set()


def _legacy_copilot_world(tmp_path: Path, apm_binary_path: Path) -> tuple[Chain, Path, Path]:
    """A 0.36 project: root ``echo`` claimed for copilot in .github/mcp.json, plus a package."""
    chain = Chain(tmp_path / "legacy", apm_binary_path, dirs=(".codex",))
    echo = {"name": "echo", "registry": False, "transport": "stdio", "command": "echo"}
    chain.write_manifest([echo])
    legacy = chain.project / ".github" / "mcp.json"
    legacy.parent.mkdir(parents=True)
    entry = {"type": "local", "tools": ["*"], "id": "", "command": "echo", "args": []}
    legacy.write_text(json.dumps({"mcpServers": {"echo": entry}}, indent=2) + "\n", "utf-8")
    lock = {
        "lockfile_version": "1",
        "apm_version": "0.36.1",
        "dependencies": [],
        "mcp_servers": ["echo"],
        "mcp_configs": {"echo": echo},
        "mcp_target_servers": {"copilot": ["echo"]},
    }
    (chain.project / "apm.lock.yaml").write_text(yaml.safe_dump(lock), encoding="utf-8")
    owned = _skill_package(
        chain.isolated.work_root / "pkgs" / "owned", "owned", [stdio_server("pkg-srv", "pkg")]
    )
    return chain, legacy, owned


def test_a_named_install_keeps_a_retained_root_server_in_a_legacy_destination(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5555: a 0.36 lock's root server keeps its .github/mcp.json entry on a codex named install."""
    chain, legacy, owned = _legacy_copilot_world(tmp_path, apm_binary_path)
    seeded = legacy.read_bytes()

    _checked(chain, "install", str(owned), "--target", "codex", "--trust-transitive-mcp")
    assert "pkg-srv" in chain.codex_servers()
    assert legacy.read_bytes() == seeded
    assert chain.lock()["mcp_target_servers"].get("copilot") == ["echo"]


def test_a_named_dry_run_never_previews_removing_a_retained_legacy_root_server(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5555: the legacy-destination preview keeps what the named install keeps."""
    chain, legacy, owned = _legacy_copilot_world(tmp_path, apm_binary_path)
    seeded = legacy.read_bytes()
    args = ("install", str(owned), "--target", "codex", "--trust-transitive-mcp")

    preview = _checked(chain, *args, "--dry-run").stdout
    assert "would be removed from .github/mcp.json" not in preview, preview
    assert "would move from .github/mcp.json" not in preview, preview
    assert legacy.read_bytes() == seeded

    _checked(chain, *args)
    assert legacy.read_bytes() == seeded


def test_a_named_dry_run_previews_exactly_what_the_named_install_configures(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5555: ``apm install <pkg> --dry-run`` lists and judges only the named package's servers."""
    chain = Chain(tmp_path / "dry-run", apm_binary_path, dirs=(".codex",))
    chain.write_manifest([stdio_server("root-srv", "root")])
    owned = _skill_package(
        chain.isolated.work_root / "pkgs" / "owned", "owned", [stdio_server("pkg-srv", "pkg")]
    )
    args = ("install", str(owned), "--target", "codex", "--trust-transitive-mcp")

    preview = _checked(chain, *args, "--dry-run").stdout
    listed = preview.split("MCP dependencies (", 1)[1].split("\n\n", 1)[0]
    assert listed.startswith("1):"), preview
    assert "pkg-srv" in listed and "root-srv" not in preview, preview
    assert chain.codex_servers() == []

    _checked(chain, *args)
    assert chain.codex_servers() == ["pkg-srv"]


_INFERRED_TEAM_LINE = "Team harnesses inferred from apm.lock.yaml (team): codex."


def _session(chain: Chain, session: str) -> Chain:
    """Run as a developer's clone (``dev``) or a CI runner (``ci``) on every runner.

    Only the once-per-clone team notice differs: CI prints none and claims no clone
    state (#7008; test_team_inferred.py::test_ci_frozen_of_an_inferred_team_prints_no_team_notice).
    """
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    for name in CI_ENV_VARS:
        chain.env.pop(name, None)
    if session == "ci":
        chain.env["CI"] = "true"
    return chain


def _team_notice(session: str, refused) -> set[str]:
    """Assert a refused run's team notice; return the clone state it claims: none.

    A developer's clone still names the inferred team, CI names nothing, and a refused
    install claims no notice and creates no .git/apm (Law C, #6980 94db0d5c), so the
    next run names it again.
    """
    if session == "ci":
        assert _INFERRED_TEAM_LINE not in refused.stdout + refused.stderr, refused.stdout
    else:
        assert _INFERRED_TEAM_LINE in refused.stdout, refused.stdout
    return set()


_SESSIONS = pytest.mark.parametrize("session", ["dev", "ci"])


_DENY_ROOT_POLICY = (
    "name: acme\nversion: 1.0.0\nenforcement: block\n"
    "mcp:\n  deny: ['root-*']\n  transport:\n    allow: [stdio]\n  self_defined: allow\n"
)


@_SESSIONS
def test_a_named_install_judges_only_the_named_servers_against_org_policy(
    tmp_path: Path, apm_binary_path: Path, session: str
) -> None:
    """#5555 (QL T1): a policy-denied unlocked root server never blocks ``apm install <pkg>``.

    The early policy gate and the ``--dry-run`` preview judge the named set,
    like the commit gate: a plain install and a named package that brings a
    denied server are still refused (I4).
    """
    chain = _session(Chain(tmp_path / "policy", apm_binary_path, dirs=(".codex",)), session)
    chain.seed_org_policy(_DENY_ROOT_POLICY)
    chain.write_manifest([stdio_server("root-srv", "root")])
    pkgs = chain.isolated.work_root / "pkgs"
    plain = _skill_package(pkgs / "plain", "plain")
    denied = _skill_package(pkgs / "denied", "denied", [stdio_server("root-pkg", "pkg")])
    codex = chain.project / ".codex" / "config.toml"
    args = ("install", str(plain), "--target", "codex")
    before = _tree(chain.project)

    # The preview reaches the install's verdict and writes nothing.
    preview = _checked(chain, *args, "--dry-run")
    assert "root-srv" not in preview.stdout + preview.stderr, preview.stdout
    assert "blocked" not in (preview.stdout + preview.stderr).lower(), preview.stdout
    assert _changed(before, _tree(chain.project)) == set()

    result = _checked(chain, *args)
    assert "root-srv" not in result.stdout + result.stderr, result.stdout
    written = _changed(before, _tree(chain.project))
    assert ".agents/skills/plain/SKILL.md" in written, written
    allowed = {
        ".agents/skills/plain/SKILL.md",
        ".gitattributes",
        ".gitignore",
        "apm.lock.yaml",
        "apm.yml",
    }
    stray = {
        path for path in written - allowed if not path.startswith(("apm_modules/", ".apm-local/"))
    }
    assert not stray, stray
    assert not codex.exists()
    assert "mcp_servers" not in chain.lock()
    assert len(chain.lock()["dependencies"]) == 1, chain.lock()
    installed = _tree(chain.project)

    # I4: the plain install that would write root-srv still refuses it, unchanged.
    # It is refused before the targets phase, so the team line is not shown and
    # not claimed: the clone's notice is claimed iff it was shown (QL, #6616).
    refused = chain.run("install", "--target", "codex")
    assert refused.returncode == 1, (refused.stdout, refused.stderr)
    assert "root-srv" in refused.stdout + refused.stderr, refused.stdout
    assert _INFERRED_TEAM_LINE not in refused.stdout + refused.stderr, refused.stdout
    assert _changed(installed, _tree(chain.project)) == set()

    # I4: a named package that brings a denied server is refused; no project byte
    # changes. The lock now records codex and apm.yml declares no targets, so the
    # run infers the team and names it, claiming nothing (Law C).
    refused = chain.run("install", str(denied), "--target", "codex", "--trust-transitive-mcp")
    assert refused.returncode == 1, (refused.stdout, refused.stderr)
    assert "root-pkg" in refused.stdout + refused.stderr, refused.stdout
    claimed = _team_notice(session, refused)
    assert _changed(installed, _tree(chain.project)) == claimed


@_SESSIONS
def test_a_named_install_is_refused_naming_an_unnamed_dependency_with_a_denied_server(
    tmp_path: Path, apm_binary_path: Path, session: str
) -> None:
    """#5555 (regent ruling, I4): the policy gate stays project-wide and fail-closed.

    An installed dependency the named install does not name still blocks it when
    it brings a server the org policy now denies; the refusal names that
    dependency and the remedy, and nothing changes.
    """
    chain = _session(Chain(tmp_path / "unnamed", apm_binary_path, dirs=(".codex",)), session)
    pkgs = chain.isolated.work_root / "pkgs"
    other = _skill_package(pkgs / "other", "other", [stdio_server("bad-srv", "pkg")])
    plain = _skill_package(pkgs / "plain", "plain")
    chain.write_manifest([])
    _checked(chain, "install", str(other), "--target", "codex", "--trust-transitive-mcp")
    assert chain.codex_servers() == ["bad-srv"]
    chain.seed_org_policy(_DENY_ROOT_POLICY.replace("root-*", "bad-*"))
    args = ("install", str(plain), "--target", "codex", "--trust-transitive-mcp")
    before = _tree(chain.project)

    preview = _checked(chain, *args, "--dry-run")
    assert "Would be blocked by policy: bad-srv" in preview.stdout, preview.stdout
    assert _changed(before, _tree(chain.project)) == set()

    refused = chain.run(*args)
    text = refused.stdout + refused.stderr
    assert refused.returncode == 1, (refused.stdout, refused.stderr)
    assert text.isascii(), text
    flat = "".join(text.split())
    assert "Policyviolation:bad-srv" in flat, text
    assert f"Remove`{other}`(itbringsin`bad-srv`)fromapm.yml" in flat, text
    assert "contactyourpolicyadmin" in flat, text
    # No project byte changes; the inferred team (codex, from the lock) is named but
    # not claimed: a refused install writes no clone state either (Law C).
    claimed = _team_notice(session, refused)
    assert _changed(before, _tree(chain.project)) == claimed


def test_a_root_redeclaration_of_a_parked_depth_two_server_blocks_a_named_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5555 (R118, req-sc-016, I4): a root re-declaration is direct, judged on every install.

    The named package's depth-2 dependency also declares ``root-srv`` (parked:
    untrusted, no --trust-transitive-mcp). The root's declaration is not
    root-only, so a deny rule still refuses the named install, naming the
    apm.yml declaration and the remedy; ``--dry-run`` reaches the same verdict.
    """
    chain = Chain(tmp_path / "twin", apm_binary_path, dirs=(".codex",))
    chain.seed_org_policy(_DENY_ROOT_POLICY)
    chain.write_manifest([stdio_server("root-srv", "root")])
    pkgs = chain.isolated.work_root / "pkgs"
    _skill_package(pkgs / "child", "child", [stdio_server("root-srv", "pkg")])
    parent = _skill_package(pkgs / "parent", "parent")
    manifest = {"name": "parent", "version": "1.0.0", "dependencies": {"apm": ["../child"]}}
    (parent / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    args = ("install", str(parent), "--target", "codex")
    before = _tree(chain.project)

    preview = _checked(chain, *args, "--dry-run")
    assert "Would be blocked by policy: root-srv" in preview.stdout, preview.stdout
    assert _changed(before, _tree(chain.project)) == set()

    refused = chain.run(*args)
    text = refused.stdout + refused.stderr
    assert refused.returncode == 1, (refused.stdout, refused.stderr)
    assert text.isascii(), text
    flat = "".join(text.split())
    assert "Policyviolation:root-srv" in flat, text
    assert "Remove`root-srv`fromapm.yml" in flat, text
    assert "contactyourpolicyadmin" in flat, text
    assert _changed(before, _tree(chain.project)) == set()
    assert not (chain.project / ".codex" / "config.toml").exists()
