"""Proof that the lifecycle world works on the real CLI (#4094).

Every package installs through ``driver.run`` at project and user scope, every
source variant and service variant is reachable, the egress log records each
request, and a clone costs milliseconds. Cells that fail on main are STRICT
expected failures naming their tracking issue.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import stat
import statistics
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import quote

import pytest
import requests
import yaml

from apm_cli.deps.lockfile import LockFile
from tests.lifecycle import driver
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.world import (
    World,
    apm_home_outside_home,
    clone,
    login_azure,
    registry,
    use_ado_pat,
    use_policy,
    use_registry,
    use_registry_proxy,
)
from tests.lifecycle.world.packages import GIT_PUBLISHED, LSP_SERVER, MCP_SERVER, PACKAGE_NAMES
from tests.lifecycle.world.routes import MIRROR_HOSTS, PROXY_HOST, PROXY_TOKEN
from tests.lifecycle.world.services import (
    ADO_BEARER,
    ADO_HOST,
    ADO_PAT,
    API_HOST,
    GITHUB_HOST,
    HOST_ALIASES,
    ORG,
    POLICY_VARIANTS,
    REGISTRY_HOST,
    REGISTRY_SERVER,
    policy_org,
)
from tests.lifecycle.world.shims import AZ_CALL_LOG, TRAP_EXIT, TRAPPED
from tests.utils.hermetic_git import QUIET_GIT, hermetic_git_env
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I5",
        "P-INV-I7",
        "P-OWN-install-command-scope-selection",
        "P-OWN-apm-home-resolution",
        "P-OWN-executable-trust-context",
        "P-OWN-copilot-cli-mcp-config-paths",
        "P-OWN-lsp-target-contract",
        "P-OWN-post-uninstall-dependency-reachability",
        "P-OWN-claude-native-plugin-registration",
        "P-OWN-codex-native-plugin-lifecycle",
        "P-OWN-git-transport-selection",
        "P-OWN-host-reference-coordinates",
        "P-OWN-marketplace-catalog-origin",
        "P-OWN-local-bundle-hook-trust",
        "P-OWN-unpack-executable-refusal",
        "P-OWN-policy-remote-origin-reader",
        "P-OWN-policy-content-hash",
        "P-OWN-mcp-registry-url-resolution",
        "P-OWN-network-host-loopback-classification",
    ),
]

# A clone must stay well under a second; the median pins the steady cost.
CLONE_BUDGET_SECONDS = 0.25
_GATED = frozenset({"hook", "mcp", "lsp", "bin", "canvas", "native"})
# Native plugins have their own source tests (Claude targets, user-scope bin/).
_APM_GIT_PACKAGES = tuple(name for name in GIT_PUBLISHED if not name.startswith("p-native-"))

# Files each package deploys after an approval, relative to the deploy root
# (the project, or HOME at user scope), with a marker the file must contain.
_SURFACES: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {
    ("p-skill", "project"): ((".agents/skills/p-skill/SKILL.md", "p-skill"),),
    ("p-skill", "user"): ((".agents/skills/p-skill/SKILL.md", "p-skill"),),
    ("p-exec", "project"): (
        (".github/hooks/p-exec-session.json", "echo p-exec"),
        (".mcp.json", MCP_SERVER),
    ),
    ("p-exec", "user"): (
        (".copilot/hooks/p-exec-session.json", "echo p-exec"),
        (".copilot/mcp-config.json", MCP_SERVER),
    ),
    ("p-lsp", "project"): ((".github/lsp.json", LSP_SERVER),),
    ("p-lsp", "user"): ((".copilot/lsp-config.json", LSP_SERVER),),
    ("p-child", "project"): ((".agents/skills/p-child/SKILL.md", "p-child"),),
    ("p-child", "user"): ((".agents/skills/p-child/SKILL.md", "p-child"),),
    ("p-parent", "project"): (
        (".agents/skills/p-parent/SKILL.md", "p-parent"),
        (".agents/skills/p-child/SKILL.md", "p-child"),
    ),
    ("p-parent", "user"): (
        (".agents/skills/p-parent/SKILL.md", "p-parent"),
        (".agents/skills/p-child/SKILL.md", "p-child"),
    ),
    ("p-parent2", "project"): (
        (".agents/skills/p-parent2/SKILL.md", "p-parent2"),
        (".agents/skills/p-child/SKILL.md", "p-child"),
    ),
    ("p-parent2", "user"): (
        (".agents/skills/p-parent2/SKILL.md", "p-parent2"),
        (".agents/skills/p-child/SKILL.md", "p-child"),
    ),
    # A Claude plugin installs whole at project scope too (#3921).
    ("p-native-claude", "project"): (
        (".agents/plugins/p-native-claude/skills/p-native-claude/SKILL.md", "p-native"),
        (".claude/settings.json", "p-native-claude"),
    ),
    ("p-native-claude", "user"): ((".claude/settings.json", "p-native-claude"),),
    ("p-native-codex", "user"): ((".codex/config.toml", "p-native-codex"),),
    # Whole at project scope (#3921) once its bin/ is trusted (the printed step).
    ("p-native-claude-bin", "project"): (
        (".agents/plugins/p-native-claude-bin/.claude-plugin/plugin.json", "p-native-claude-bin"),
        (".claude/settings.json", "p-native-claude-bin"),
    ),
    ("p-canvas", "project"): ((".github/extensions/p-canvas/extension.mjs", "p-canvas"),),
    ("p-canvas", "user"): ((".copilot/extensions/p-canvas/extension.mjs", "p-canvas"),),
}
_TARGETS = {
    "p-native-claude": "claude",
    "p-native-codex": "codex",
    "p-native-claude-bin": "claude",
}
_KNOWN: dict[tuple[str, str], KnownFailure] = {}


def _deploy_root(world: World, scope: str) -> Path:
    return world.project if scope == "project" else world.home


def _manifest_root(world: World, scope: str) -> Path:
    return world.project if scope == "project" else world.apm_home


def _set_targets(world: World, scope: str, target: str) -> None:
    manifest = _manifest_root(world, scope) / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["targets"] = [target]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _ok(world: World, argv, scope: str = "project"):
    result = driver.run(world, argv, scope=scope)
    assert result.returncode == 0, f"{argv} -> {result.returncode}\n{result.stdout}{result.stderr}"
    return result


def _locked(world: World, scope: str) -> set[str]:
    lock = LockFile.read(_manifest_root(world, scope) / "apm.lock.yaml")
    assert lock is not None, "no lockfile written"
    return {dependency.name for dependency in lock.get_package_dependencies()}


def _assert_surfaces(world: World, package: str, scope: str) -> None:
    root = _deploy_root(world, scope)
    for relative, marker in _SURFACES[(package, scope)]:
        path = root / relative
        assert path.is_file(), f"{package} at {scope} scope did not deploy {relative}"
        assert marker in path.read_text(encoding="utf-8"), f"{relative} lacks {marker!r}"


def _identity(key: str, world: World) -> str:
    """What ``apm approve`` names: the install spec, or ``owner/repo`` for remote sources."""
    ref = world.packages[key]
    return f"{ORG}/{ref.name}" if ref.source in ("git", "marketplace") else ref.spec


def _install_and_approve(world: World, key: str, scope: str) -> None:
    ref = world.packages[key]
    _ok(world, ["install", ref.spec], scope)
    if ref.kinds & _GATED:
        _ok(world, ["approve", _identity(key, world)], scope)
        _ok(world, ["install"], scope)


def _hosts(world: World) -> set[str]:
    return {entry["host"] for entry in world.services.egress_log()}


# -- clone -------------------------------------------------------------------


def test_clone_is_fast_private_and_moves_every_path(
    lifecycle_template: World, tmp_path: Path
) -> None:
    durations = []
    for index in range(5):
        started = time.perf_counter()
        world = clone(lifecycle_template, tmp_path / f"clone-{index}")
        durations.append(time.perf_counter() - started)
    assert statistics.median(durations) < CLONE_BUDGET_SECONDS, durations
    template_root = str(lifecycle_template.root)
    for path in (world.project, world.home, world.apm_home, world.user_cwd, world.cache_root):
        assert path is not None and path.is_dir() and path.is_relative_to(world.root), path
    leaked = {key: value for key, value in world.env.items() if template_root + "/" in value}
    assert not leaked, f"clone env still points into the template: {leaked}"
    assert world.env["HOME"] == str(world.home)
    assert world.env["APM_HOME"] == str(world.apm_home)
    assert Path(world.env["REQUESTS_CA_BUNDLE"]).is_file()
    for ref in world.packages.values():
        assert template_root + "/" not in ref.spec, ref
    (world.project / "apm.yml").write_text("edited\n", encoding="utf-8")
    assert (lifecycle_template.project / "apm.yml").read_text(encoding="utf-8") != "edited\n"


def test_world_git_never_starts_auto_maintenance_under_the_snapshot(
    lifecycle_world: World,
) -> None:
    """#6961: a detached auto-maintenance writes .git/objects/maintenance.lock while the
    snapshot walks the project, so every git call in a world has it off, and no
    system git config leaks in. Control: the same repository read without the
    world's git config leaves it on."""
    world = lifecycle_world
    use_policy(world, "allow")
    assert world.env["GIT_CONFIG_NOSYSTEM"] == "1"
    git = ("git", "-C", str(world.project), "config", "--get")
    host_env = {**world.env, "GIT_CONFIG_GLOBAL": os.devnull}
    for key, wanted in (("maintenance.auto", "false"), ("gc.auto", "0")):
        world_read = subprocess.run(
            (*git, key), env=world.env, capture_output=True, text=True, check=False
        )
        assert (world_read.returncode, world_read.stdout.strip()) == (0, wanted), key
        host_read = subprocess.run(
            (*git, key), env=host_env, capture_output=True, text=True, check=False
        )
        assert (host_read.returncode, host_read.stdout) == (1, ""), key


def test_host_injected_git_config_never_turns_world_maintenance_back_on(
    tmp_path: Path,
) -> None:
    """#6961: a cloud host injects git config through GIT_CONFIG_COUNT/KEY/VALUE,
    which a private GIT_CONFIG_GLOBAL does not override; the world env drops it,
    so the world's git still reports auto-maintenance off.
    Control: the injected variables put back make git report it on."""
    injected = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "maintenance.auto",
        "GIT_CONFIG_VALUE_0": "true",
        "GIT_CONFIG_PARAMETERS": "'gc.auto'='1'",
    }
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env={**os.environ, **injected})
    env = isolated.subprocess_env()
    repo = isolated.work_root / "repo"
    subprocess.run(("git", "init", "-q", str(repo)), env=env, check=True)
    git = ("git", "-C", str(repo), "config", "--get")
    for key, wanted in (("maintenance.auto", "false"), ("gc.auto", "0")):
        scrubbed = subprocess.run((*git, key), env=env, capture_output=True, text=True, check=False)
        assert (scrubbed.returncode, scrubbed.stdout.strip()) == (0, wanted), key
    for key, leaked in (("maintenance.auto", "true"), ("gc.auto", "1")):
        unscrubbed = subprocess.run(
            (*git, key), env={**env, **injected}, capture_output=True, text=True, check=False
        )
        assert (unscrubbed.returncode, unscrubbed.stdout.strip()) == (0, leaked), key


_SIGNING_HOST = {
    "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "commit.gpgsign",
    "GIT_CONFIG_VALUE_0": "true",
    "GIT_CONFIG_KEY_1": "gpg.program",
    "GIT_CONFIG_VALUE_1": "apm-no-such-signer",
}


def _fixture_commit(
    repo: Path, env: dict[str, str], *quiet: str
) -> subprocess.CompletedProcess[str]:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    return subprocess.run(
        ["git", *identity, *quiet, "commit", "--allow-empty", "-qm", "c"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_host_that_injects_commit_signing_never_reaches_fixture_git(tmp_path: Path) -> None:
    """Fixture git outside a world (tests/utils/hermetic_git) drops host-injected
    config too. Control: a private GIT_CONFIG_GLOBAL alone keeps the signing on."""
    host = {**os.environ, **_SIGNING_HOST}
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], env=hermetic_git_env(host), check=True)

    control = _fixture_commit(repo, {**host, "GIT_CONFIG_GLOBAL": os.devnull}, *QUIET_GIT[:4])
    assert control.returncode != 0, control.stderr

    done = _fixture_commit(repo, hermetic_git_env(host))
    assert done.returncode == 0, done.stderr


def test_each_world_starts_with_an_empty_egress_log(lifecycle_world: World) -> None:
    assert lifecycle_world.services.egress_log() == []
    assert set(lifecycle_world.packages) >= set(PACKAGE_NAMES)
    # Nothing is installed yet: no lockfile and no materialized dependencies.
    assert not (lifecycle_world.project / "apm.lock.yaml").exists()
    assert not (lifecycle_world.project / "apm_modules").exists()


_HARNESS_HOMES = ("home:.claude", "home:.codex", "home:.copilot")
_CREATE_CLAUDE_HOME = (
    "import os\nos.makedirs(os.path.join(os.path.expanduser('~'), '.claude'), exist_ok=True)\n"
)


def test_a_user_scope_scenario_has_the_harness_homes_before_its_first_snapshot(
    lifecycle_world: World,
) -> None:
    """A user-scope cell starts with the developer's harness homes (0d4ccda4 seeded
    them at the first command, after the step's before-snapshot), so its first step's
    changed set holds the command's own writes only."""
    from tests.lifecycle.scenarios._kit import Scenario

    world = lifecycle_world
    assert not (world.home / ".claude").exists(), "an unmarked cell starts without them"
    scenario = Scenario(world, scope="user")
    assert all((world.home / name.split(":", 1)[1]).is_dir() for name in _HARNESS_HOMES)
    step = scenario.run("list", read_only=True, exit=0)
    assert not set(step.changed) & set(_HARNESS_HOMES), sorted(step.changed)


@pytest.mark.bare_home
def test_a_harness_home_the_product_creates_in_a_bare_home_is_a_change(
    lifecycle_world: World,
) -> None:
    """Negative control: seeding at user scope never hides a home the product writes.
    A bare_home cell gets no seeded harness home, so one the command creates (here a
    preload in the APM process standing in for the product) is in the changed set."""
    from tests.lifecycle.scenarios._kit import Scenario, Step, assert_changes

    world = lifecycle_world
    scenario = Scenario(world, scope="user")
    assert not any((world.home / name.split(":", 1)[1]).exists() for name in _HARNESS_HOMES)
    before = scenario.observe()
    result = driver.run(world, "list", scope="user", preload=_CREATE_CLAUDE_HOME)
    step = Step("list", result, before, scenario.observe())
    assert (world.home / ".claude").is_dir()
    assert "home:.claude" in step.changed, sorted(step.changed)
    assert not {"home:.codex", "home:.copilot"} & set(step.changed), sorted(step.changed)
    with pytest.raises(AssertionError, match=r"unexpected: .*home:\.claude"):
        assert_changes(step.changed, (), label="bare home")


# -- packages at project and user scope --------------------------------------


# The Codex native plugin's post-approval install at user scope runs the real
# Codex CLI. The world traps codex (exit 91), so this one cell puts the host's
# QUALIFIED codex ahead of the trap. Without one the cell is skipped with the
# named reason, except under APM_REQUIRE_CODEX: the one CI job that provisions
# Codex sets it, so that job fails loudly instead of losing the cell (#4154).
_CODEX_CELL = ("p-native-codex", "user")


def qualified_codex(path: str | None) -> tuple[str | None, str]:
    """The host codex that production qualification admits, or why there is none."""
    from apm_cli.codex_plugins.client import MINIMUM_CODEX_VERSION, is_qualified_codex_version

    need = f"needs the Codex CLI (codex) >= {MINIMUM_CODEX_VERSION} on PATH"
    codex = shutil.which("codex", path=path)
    if codex is None:
        return None, f"{need}; none found"
    try:
        probe = subprocess.run(
            [codex, "--version"], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"{need}; {codex} --version failed: {exc}"
    if probe.returncode != 0:
        return None, f"{need}; {codex} --version exited {probe.returncode}"
    if not is_qualified_codex_version(probe.stdout):
        return None, f"{need}; {codex} reports {probe.stdout.strip()!r}"
    return codex, ""


def _use_qualified_codex(world: World) -> None:
    """Put the host's qualified codex ahead of the world trap for this cell only."""
    codex, reason = qualified_codex(os.environ.get("PATH"))
    if codex is None:
        if os.environ.get("APM_REQUIRE_CODEX"):
            pytest.fail(reason)
        pytest.skip(reason)
    qualified = world.root / "qualified-codex"
    qualified.mkdir(exist_ok=True)
    if os.name == "nt":
        (qualified / "codex.cmd").write_text(f'@"{codex}" %*\r\n', encoding="ascii")
    else:
        (qualified / "codex").symlink_to(codex)
    world.env["PATH"] = os.pathsep.join([str(qualified), world.env["PATH"]])


def _cell_marks(package: str, scope: str) -> list[pytest.MarkDecorator]:
    if (package, scope) not in _KNOWN:
        return []
    return [_KNOWN[(package, scope)].mark()]


_TRUST_BIN_CELL = ("p-native-claude-bin", "project")
_CELLS = [
    pytest.param(
        package,
        scope,
        marks=_cell_marks(package, scope),
        id=f"{package}-{scope}",
    )
    for package in PACKAGE_NAMES
    for scope in ("project", "user")
    if (package, scope) in _SURFACES
]


@pytest.mark.parametrize(("package", "scope"), _CELLS)
def test_each_package_installs_through_the_real_cli(
    lifecycle_world: World, package: str, scope: str
) -> None:
    world = lifecycle_world
    if (package, scope) == _CODEX_CELL:
        _use_qualified_codex(world)
    if package in _TARGETS:
        _set_targets(world, scope, _TARGETS[package])
    _install_and_approve(world, package, scope)
    if (package, scope) == _TRUST_BIN_CELL:
        # An approved native plugin's bin/ waits for trust in a non-interactive
        # run; run the step the parked warning prints.
        _ok(world, ["install", "--trust-bin"], scope)
    assert package in _locked(world, scope)
    _assert_surfaces(world, package, scope)
    assert world.services.egress_log() == [], "a local-path install reached the network"


@pytest.mark.parametrize("source", ["marketplace", "git"])
def test_claude_plugin_bin_deploys_at_user_scope_after_trust(
    lifecycle_world: World, source: str
) -> None:
    world = lifecycle_world
    _set_targets(world, "user", "claude")
    if source == "marketplace":
        _ok(world, ["marketplace", "add", world.services.marketplace_url])
    _ok(world, ["install", world.packages[f"p-native-claude-bin:{source}"].spec], "user")
    _ok(world, ["approve", f"{ORG}/p-native-claude-bin"], "user")
    _ok(world, ["install", "--trust-bin"], "user")
    plugin = world.home / ".agents" / "plugins" / "p-native-claude-bin"
    binary = plugin / "bin" / "p-native-claude-bin"
    assert binary.is_file() and binary.stat().st_mode & 0o100, binary
    assert (plugin / ".claude-plugin" / "plugin.json").is_file()
    assert "p-native-claude-bin" in _locked(world, "user")


def test_codex_plugin_is_refused_at_project_scope(lifecycle_world: World) -> None:
    world = lifecycle_world
    _set_targets(world, "project", "codex")
    before = (world.project / "apm.yml").read_bytes()
    result = driver.run(world, ["install", world.packages["p-native-codex"].spec])
    assert result.returncode == 1
    assert "only at user scope" in " ".join((result.stdout + result.stderr).split())
    assert (world.project / "apm.yml").read_bytes() == before


def test_user_scope_with_apm_home_outside_home(lifecycle_world: World) -> None:
    world = apm_home_outside_home(lifecycle_world)
    assert not world.apm_home.is_relative_to(world.home)
    _install_and_approve(world, "p-exec", "user")
    assert "p-exec" in _locked(world, "user")
    _assert_surfaces(world, "p-exec", "user")
    assert not (world.home / ".apm").exists(), "APM_HOME outside HOME still wrote HOME/.apm"


# -- sources -----------------------------------------------------------------


# p-lsp declares only LSP servers; it is served from git like every other
# package and installs through the same acceptance rule (#4257).
_REMOTE_CELLS = [
    pytest.param(package, scope, id=f"{package}-{scope}")
    for package in _APM_GIT_PACKAGES
    for scope in ("project", "user")
]


@pytest.mark.parametrize(("package", "scope"), _REMOTE_CELLS)
def test_git_source_installs_through_the_local_https_server(
    lifecycle_world: World, package: str, scope: str
) -> None:
    world = lifecycle_world
    _install_and_approve(world, f"{package}:git", scope)
    assert package in _locked(world, scope)
    _assert_surfaces(world, package, scope)
    requests = world.services.egress_log()
    # git's clone and the in-process pinned fetch both POST the upload-pack service.
    assert {(GITHUB_HOST, f"/lifecycle/{package}/git-upload-pack")} <= {
        (entry["host"], entry["path"]) for entry in requests
    }, requests
    assert all(entry["status"] == 200 for entry in requests), requests


@pytest.mark.parametrize(("package", "scope"), _REMOTE_CELLS)
def test_marketplace_source_installs(lifecycle_world: World, package: str, scope: str) -> None:
    world = lifecycle_world
    _ok(world, ["marketplace", "add", world.services.marketplace_url])
    assert any(
        entry["host"] == API_HOST and entry["path"].startswith("/repos/lifecycle/marketplace/")
        for entry in world.services.egress_log()
    )
    _install_and_approve(world, f"{package}:marketplace", scope)
    assert package in _locked(world, scope)
    _assert_surfaces(world, package, scope)


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_marketplace_update_dry_run_writes_nothing_under_apm_home(lifecycle_world: World) -> None:
    """#4484: update --dry-run re-verifies marketplace provenance read-only (I5)."""
    world = lifecycle_world
    _ok(world, ["marketplace", "add", world.services.marketplace_url])
    _install_and_approve(world, "p-skill:marketplace", "project")
    home = _tree_bytes(world.apm_home)
    project = _tree_bytes(world.project)

    _ok(world, ["update", "--dry-run"])

    assert _tree_bytes(world.apm_home) == home
    assert _tree_bytes(world.project) == project


def test_local_bundle_installs_offline(lifecycle_world: World) -> None:
    world = lifecycle_world
    bundle = world.packages["p-exec:bundle"]
    assert Path(bundle.spec).is_file() and bundle.source == "local-bundle"
    result = _ok(world, ["install", bundle.spec])
    output = " ".join((result.stdout + result.stderr).split())
    assert "Installing local bundle" in output
    # Bundle executables stay parked until this exact bundle is approved.
    assert "Skipped 1 bundle hook file(s) from p-exec" in output
    assert not (world.project / ".github" / "hooks" / "p-exec-session.json").exists()
    assert world.services.egress_log() == []


def test_lsp_plugin_bundle_installs_offline(lifecycle_world: World) -> None:
    world = lifecycle_world
    bundle = world.packages["p-lsp:bundle"]
    assert Path(bundle.spec).is_file() and bundle.source == "local-bundle"
    result = _ok(world, ["install", bundle.spec])
    assert "Installing local bundle" in " ".join((result.stdout + result.stderr).split())
    assert world.services.egress_log() == []


@pytest.mark.parametrize("source", ["marketplace", "git"])
def test_native_claude_plugin_installs_from_the_world_sources(
    lifecycle_world: World, source: str
) -> None:
    world = lifecycle_world
    if source == "marketplace":
        _ok(world, ["marketplace", "add", world.services.marketplace_url])
    _set_targets(world, "project", "claude")
    _install_and_approve(world, f"p-native-claude:{source}", "project")
    assert "p-native-claude" in _locked(world, "project")
    _assert_surfaces(world, "p-native-claude", "project")


def test_apm_format_bundle_carries_the_hook_and_unpack_refuses_it(
    lifecycle_world: World, tmp_path: Path
) -> None:
    world = lifecycle_world
    bundle = world.packages["p-exec:apm-bundle"]
    assert Path(bundle.spec).is_file() and bundle.spec != world.packages["p-exec:bundle"].spec
    dest = tmp_path / "unpacked"
    result = driver.run(world, ["unpack", bundle.spec, "-o", str(dest)])
    output = " ".join((result.stdout + result.stderr).split())
    # unpack cannot apply the executables gate, so it refuses the bundled hook.
    assert result.returncode == 1, output
    assert "Refusing to unpack 1 executable file(s)" in output, output
    assert ".github/hooks/p-exec-session.json (hook resource)" in output, output
    assert not dest.exists(), "a refused unpack wrote files"
    assert world.services.egress_log() == []


# -- services ----------------------------------------------------------------


@pytest.mark.parametrize("shape", sorted(HOST_ALIASES))
def test_host_alias_serves_the_world_repository(lifecycle_world: World, shape: str) -> None:
    world = lifecycle_world
    _ok(world, ["install", f"{world.services.host_alias(shape)}/p-skill"])
    _assert_surfaces(world, "p-skill", "project")
    host = HOST_ALIASES[shape][0]
    assert _hosts(world) == {host}, world.services.egress_log()
    assert any(entry["path"].endswith("/git-upload-pack") for entry in world.services.egress_log())


# -- OS-aware shims ------------------------------------------------------------


def _shim(world: World, name: str) -> str:
    found = shutil.which(name, path=world.env["PATH"])
    assert found is not None, f"{name} is not on the world PATH"
    assert Path(found).is_relative_to(world.root), f"{name} resolves outside the world: {found}"
    return found


def _run_shim(world: World, name: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        (_shim(world, name), *args),
        env=world.env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("name", TRAPPED)
def test_trap_binary_records_and_fails_on_this_os(lifecycle_world: World, name: str) -> None:
    world = lifecycle_world
    result = _run_shim(world, name, "--version")
    assert result.returncode == TRAP_EXIT, result
    assert (world.root / f"{name}-was-run").read_text(encoding="utf-8") == "--version\n"


def test_azure_cli_is_the_hermetic_world_stub(lifecycle_world: World) -> None:
    """The runner's real az must never run: it phones home through the proxy."""
    world = lifecycle_world
    config = Path(world.env["AZURE_CONFIG_DIR"])
    assert config.is_relative_to(world.root)
    assert world.env["AZURE_CORE_COLLECT_TELEMETRY"] == "no"
    result = _run_shim(world, "az", "account", "get-access-token", "-o", "json")
    assert result.returncode == 1 and "az login" in result.stderr, result
    calls = (config / AZ_CALL_LOG).read_text(encoding="utf-8").splitlines()
    assert json.loads(calls[-1])[:2] == ["account", "get-access-token"]
    assert world.services.egress_log() == []


# -- package registry ----------------------------------------------------------


def _locked_entry(world: World, scope: str, name: str) -> dict:
    lock = yaml.safe_load((_manifest_root(world, scope) / "apm.lock.yaml").read_text("utf-8"))
    entries = [d for d in lock["dependencies"] if str(d.get("repo_url", "")).endswith(name)]
    assert len(entries) == 1, lock["dependencies"]
    return entries[0]


@pytest.mark.parametrize("scope", ["project", "user"])
def test_registry_source_installs_and_locks_the_archive_hash(
    lifecycle_world: World, scope: str
) -> None:
    world = lifecycle_world
    use_registry(world, scope)
    _ok(world, ["install", world.packages["p-skill:registry"].spec], scope)
    _assert_surfaces(world, "p-skill", scope)
    archive = world.services.package_registry.archives[f"{ORG}/p-skill"]["1.0.0"]
    assert _locked_entry(world, scope, "p-skill")["resolved_hash"] == registry.digest(archive)
    assert _hosts(world) == {registry.HOST}, world.services.egress_log()
    assert world.services.proxy.hosts_receiving(registry.TOKEN) == {registry.HOST}


def test_registry_serves_a_newer_version(lifecycle_world: World) -> None:
    world = lifecycle_world
    use_registry(world)
    _ok(world, ["install", f"{ORG}/p-skill#1.1.0"])
    skill = world.project / ".agents/skills/p-skill/SKILL.md"
    assert "Registry release 1.1.0." in skill.read_text(encoding="utf-8")
    archive = world.services.package_registry.archives[f"{ORG}/p-skill"]["1.1.0"]
    assert _locked_entry(world, "project", "p-skill")["resolved_hash"] == registry.digest(archive)


def test_registry_refuses_a_request_without_its_token(lifecycle_world: World) -> None:
    world = lifecycle_world
    use_registry(world)
    env = {k: v for k, v in world.env.items() if k != registry.TOKEN_ENV}
    result = driver.run(
        replace(world, env=env), ["install", world.packages["p-skill:registry"].spec]
    )
    assert result.returncode != 0, result.stdout
    statuses = {e["status"] for e in world.services.egress_log() if e["host"] == registry.HOST}
    assert statuses == {401}, world.services.egress_log()
    assert not (world.project / ".agents/skills/p-skill").exists()


# -- Azure DevOps auth and Items API --------------------------------------------


def _ado_statuses(world: World) -> set[int]:
    return {e["status"] for e in world.services.egress_log() if e["host"] == ADO_HOST}


def test_ado_auth_required_refuses_an_anonymous_install(lifecycle_world: World) -> None:
    world = lifecycle_world
    world.services.require_ado_auth()
    result = driver.run(world, ["install", f"{world.services.host_alias('ado')}/p-skill"])
    assert result.returncode != 0, result.stdout
    assert 401 in _ado_statuses(world), world.services.egress_log()
    assert not (world.project / ".agents/skills/p-skill").exists()


@pytest.mark.parametrize("credential", ["pat", "az"])
def test_ado_auth_required_accepts_the_world_credential(
    lifecycle_world: World, credential: str
) -> None:
    world = lifecycle_world
    world.services.require_ado_auth()
    if credential == "pat":
        use_ado_pat(world)
    else:
        login_azure(world)
    _ok(world, ["install", f"{world.services.host_alias('ado')}/p-skill"])
    _assert_surfaces(world, "p-skill", "project")
    assert _hosts(world) == {ADO_HOST}, world.services.egress_log()
    presented = world.services.proxy.hosts_receiving
    if credential == "pat":
        assert presented(base64.b64encode(f":{ADO_PAT}".encode()).decode()) | presented(
            base64.b64encode(f"x:{ADO_PAT}".encode()).decode()
        ) == {ADO_HOST}
    else:
        assert presented(ADO_BEARER) == {ADO_HOST}
        calls = (Path(world.env["AZURE_CONFIG_DIR"]) / AZ_CALL_LOG).read_text("utf-8")
        assert '"get-access-token"' in calls


def test_ado_auth_mode_is_reset_for_the_next_world(
    lifecycle_template: World, tmp_path: Path
) -> None:
    lifecycle_template.services.require_ado_auth()
    world = clone(lifecycle_template, tmp_path / "next")
    items, _commit = _repo_api_urls("ado")
    refused = _get(world, items)
    assert refused.status_code == 401, refused.text
    world.services.reset()
    assert world.services.ado_auth_required is False
    served = _get(world, items)
    assert served.status_code == 200 and "name: p-skill" in served.text, served.text


def test_ado_policy_is_read_through_the_items_api(lifecycle_world: World) -> None:
    world = lifecycle_world
    world.services.require_ado_auth()
    use_ado_pat(world)
    use_policy(world, "deny-pkg", host="ado")
    result = driver.run(world, ["install", world.packages["p-exec"].spec])
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "denied by pattern" in output, output
    items = [
        e
        for e in world.services.egress_log()
        if e["host"] == ADO_HOST and "/_apis/git/repositories/apm-policy/items" in e["path"]
    ]
    assert items and items[0]["status"] == 200, world.services.egress_log()


# -- GHE Cloud API subdomain ---------------------------------------------------


def _get(world: World, url: str, accept: str = "application/vnd.github+json"):
    return requests.get(
        url,
        headers={"Accept": accept},
        proxies={"https": world.services.proxy_url},
        verify=str(world.services.ca_path),
        timeout=30,
    )


def test_ghe_cloud_serves_contents_and_commits_on_the_api_subdomain(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    assert (
        _get(
            world, f"https://{HOST_ALIASES['ghe'][0]}/api/v3/repos/{ORG}/p-skill/commits/v1.0.0"
        ).status_code
        != 200
    ), "GHE Cloud has no <host>/api/v3 API (#5575)"
    base = f"https://api.{HOST_ALIASES['ghe'][0]}/repos/{ORG}/p-skill"
    contents = _get(world, f"{base}/contents/apm.yml?ref=v1.0.0")
    assert contents.status_code == 200, contents.text
    assert b"p-skill" in base64.b64decode(contents.json()["content"])
    commit = _get(world, f"{base}/commits/v1.0.0")
    assert commit.status_code == 200 and len(commit.json()["sha"]) == 40, commit.text
    sha = _get(world, f"{base}/commits/v1.0.0", accept="application/vnd.github.sha")
    assert sha.text == commit.json()["sha"]
    assert _get(world, f"{base}/contents/missing.md").status_code == 404


def _repo_api_urls(shape: str) -> tuple[str, str]:
    """(apm.yml contents URL, commit-of-v1.0.0 URL) of world repo p-skill on *shape*."""
    host = HOST_ALIASES[shape][0]
    if shape == "gitlab":
        project = quote(f"{HOST_ALIASES[shape][1]}/p-skill", safe="")
        base = f"https://{host}/api/v4/projects/{project}/repository"
        return f"{base}/files/apm.yml/raw?ref=v1.0.0", f"{base}/commits/v1.0.0"
    if shape == "ado":
        base = f"https://{host}/{ORG}/{ORG}/_apis/git/repositories/p-skill"
        items = f"{base}/items?path=apm.yml&versionDescriptor.version=v1.0.0&api-version=7.0"
        return items, f"{base}/commits?searchCriteria.itemVersion.version=v1.0.0"
    if shape == "ghe":
        base = f"https://api.{host}/repos/{ORG}/p-skill"
        return f"{base}/contents/apm.yml?ref=v1.0.0", f"{base}/commits/v1.0.0"
    prefix = "/api/v1" if shape == "generic" else "/api/v3"
    base = f"https://{host}{prefix}/repos/{ORG}/p-skill"
    return f"{base}/contents/apm.yml?ref=v1.0.0", f"{base}/commits/v1.0.0"


def _commit_sha(response: requests.Response) -> str:
    payload = response.json()
    if "value" in payload:
        return payload["value"][0]["commitId"]
    return payload.get("sha") or payload["id"]


@pytest.mark.parametrize("shape", sorted(HOST_ALIASES))
def test_every_git_host_serves_repository_contents_and_commits(
    lifecycle_world: World, shape: str
) -> None:
    world = lifecycle_world
    expected = _get(world, f"https://{API_HOST}/repos/{ORG}/p-skill/commits/v1.0.0").json()["sha"]
    contents_url, commit_url = _repo_api_urls(shape)
    contents = _get(world, contents_url)
    assert contents.status_code == 200, contents.text
    text = contents.text
    if contents.headers.get("Content-Type", "").startswith("application/json"):
        text = base64.b64decode(contents.json()["content"]).decode("utf-8")
    assert "name: p-skill" in text
    commit = _get(world, commit_url)
    assert commit.status_code == 200 and _commit_sha(commit) == expected, commit.text
    missing = _get(world, contents_url.replace("apm.yml", "missing.md"))
    assert missing.status_code == 404


def test_ghe_cloud_policy_is_read_through_the_api_subdomain(lifecycle_world: World) -> None:
    """GHE.com policy is read from ``api.<subdomain>.ghe.com``, never ``<host>/api/v3`` (#5575)."""
    world = lifecycle_world
    use_policy(world, "deny-pkg", host="ghe")
    result = driver.run(world, ["install", world.packages["p-exec"].spec])
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "denied by pattern" in output, output
    served = f"/repos/{policy_org('deny-pkg')}/.github/contents/apm-policy.yml"
    api_host = f"api.{HOST_ALIASES['ghe'][0]}"
    statuses = [
        e["status"]
        for e in world.services.egress_log()
        if e["host"] == api_host and e["path"] == served
    ]
    assert 200 in statuses, world.services.egress_log()
    assert not [
        e
        for e in world.services.egress_log()
        if e["host"] == HOST_ALIASES["ghe"][0] and e["path"].startswith("/api/v3/")
    ], world.services.egress_log()


# -- unserve / restore ---------------------------------------------------------


def test_unserved_repository_is_gone_until_restored(lifecycle_world: World) -> None:
    world = lifecycle_world
    slug = f"{ORG}/p-skill"
    spec = world.packages["p-skill:git"].spec
    world.services.unserve(slug)
    result = driver.run(world, ["install", spec])
    assert result.returncode != 0, result.stdout
    assert not (world.project / ".agents/skills/p-skill").exists()
    refused = {e["status"] for e in world.services.egress_log() if "p-skill" in e["path"]}
    assert refused == {404}, world.services.egress_log()
    world.services.restore(slug)
    _ok(world, ["install", spec])
    _assert_surfaces(world, "p-skill", "project")


def test_reset_restores_every_unserved_repository(
    lifecycle_template: World, tmp_path: Path
) -> None:
    lifecycle_template.services.unserve(f"{ORG}/p-exec")
    world = clone(lifecycle_template, tmp_path / "next")
    world.services.reset()
    _ok(world, ["install", world.packages["p-exec:git"].spec])
    with pytest.raises(KeyError):
        world.services.restore(f"{ORG}/p-exec")
    with pytest.raises(KeyError):
        world.services.unserve(f"{ORG}/never-served")


# -- scripted routes, registry proxy, proxy-only ---------------------------------


def test_scripted_redirect_answers_with_a_3xx_to_another_host(lifecycle_world: World) -> None:
    world = lifecycle_world
    mirror = MIRROR_HOSTS[0]
    world.services.redirect(API_HOST, f"/repos/{ORG}/p-skill", f"https://{mirror}/moved")
    world.services.script(mirror, "/moved", 200, {"Content-Type": "text/plain"}, b"mirrored")
    first = requests.get(
        f"https://{API_HOST}/repos/{ORG}/p-skill",
        proxies={"https": world.services.proxy_url},
        verify=str(world.services.ca_path),
        allow_redirects=False,
        timeout=30,
    )
    assert first.status_code == 307 and first.headers["Location"] == f"https://{mirror}/moved"
    assert _get(world, f"https://{API_HOST}/repos/{ORG}/p-skill").text == "mirrored"
    assert {e["host"] for e in world.services.egress_log()} == {API_HOST, mirror}


def test_cross_origin_registry_redirect_is_refused(lifecycle_world: World) -> None:
    """A 3xx off the configured registry origin: no request, no token, reaches the mirror."""
    world = lifecycle_world
    use_registry(world)
    mirror = MIRROR_HOSTS[1]
    world.services.redirect(registry.HOST, registry.BASE, f"https://{mirror}{registry.BASE}")
    result = driver.run(world, ["install", world.packages["p-skill:registry"].spec])
    assert result.returncode != 0, result.stdout
    assert mirror not in _hosts(world), world.services.egress_log()
    assert not (world.project / ".agents/skills/p-skill").exists()


def test_proxy_only_install_never_goes_direct(lifecycle_world: World) -> None:
    world = lifecycle_world
    use_registry_proxy(world)
    world.services.forbid_direct()
    _ok(world, ["install", world.packages["p-skill:git"].spec])
    _assert_surfaces(world, "p-skill", "project")
    assert _hosts(world) == {PROXY_HOST}, world.services.egress_log()
    assert world.services.proxy.hosts_receiving(PROXY_TOKEN) == {PROXY_HOST}


def test_forbid_direct_refuses_and_records_direct_content(lifecycle_world: World) -> None:
    world = lifecycle_world
    world.services.forbid_direct()
    result = driver.run(world, ["install", world.packages["p-skill:git"].spec])
    assert result.returncode != 0, result.stdout
    statuses = {e["status"] for e in world.services.egress_log() if e["host"] != PROXY_HOST}
    assert statuses == {403}, world.services.egress_log()
    # Operator-configured registries are sanctioned routes under PROXY_REGISTRY_ONLY.
    assert _get(world, f"https://{REGISTRY_HOST}/v0.1/servers").status_code == 200
    registry_versions = f"{registry.URL}/v1/packages/{ORG}/p-skill/versions"
    sanctioned = requests.get(
        registry_versions,
        headers={"Authorization": f"Bearer {registry.TOKEN}"},
        proxies={"https": world.services.proxy_url},
        verify=str(world.services.ca_path),
        timeout=30,
    )
    assert sanctioned.status_code == 200, sanctioned.text
    world.services.reset()
    assert world.services.routes.direct_forbidden is False
    assert world.services.routes.scripted == []


# -- new git revisions ---------------------------------------------------------


def _tag_sha(world: World, tag: str) -> int | str:
    response = _get(world, f"https://{API_HOST}/repos/{ORG}/p-skill/commits/{tag}")
    return response.json()["sha"] if response.status_code == 200 else response.status_code


def test_published_revision_changes_content_under_a_ref_until_reset(
    lifecycle_template: World, tmp_path: Path
) -> None:
    services = lifecycle_template.services
    world = clone(lifecycle_template, tmp_path / "first")
    services.reset()
    original = _tag_sha(world, "v1.0.0")
    skill = "skills/p-skill/SKILL.md"
    changed = "---\nname: p-skill\ndescription: changed upstream.\n---\n\nRevision 2.\n"
    sha = services.publish_revision(f"{ORG}/p-skill", {skill: changed}, tag="v1.0.0")
    services.publish_revision(f"{ORG}/p-skill", {skill: changed}, tag="v2.0.0")
    assert _tag_sha(world, "v1.0.0") == sha != original
    _ok(world, ["install", f"{ORG}/p-skill#v1.0.0"])
    deployed = world.project / ".agents/skills/p-skill/SKILL.md"
    assert "Revision 2." in deployed.read_text(encoding="utf-8")
    services.reset()
    assert _tag_sha(world, "v1.0.0") == original
    assert _tag_sha(world, "v2.0.0") == 404
    with pytest.raises(KeyError):
        services.publish_revision(f"{ORG}/never-served", {"x": "y"})


# -- publish / override_repository -------------------------------------------------


def _skill_tree(world: World, dest: Path, body: str) -> Path:
    shutil.copytree(world.packages["p-skill"].spec, dest)
    skill = dest / "skills/p-skill/SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + f"\n{body}\n", encoding="utf-8")
    return dest


def test_publish_serves_a_test_authored_repository_until_reset(
    lifecycle_world: World, tmp_path: Path
) -> None:
    world = lifecycle_world
    tree = _skill_tree(world, tmp_path / "tree", "Published by the test.")
    world.services.publish(f"{ORG}/p-published", tree)
    _ok(world, ["install", f"{ORG}/p-published#v1.0.0"])
    deployed = world.project / ".agents/skills/p-skill/SKILL.md"
    assert "Published by the test." in deployed.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        world.services.publish(f"{ORG}/p-skill", tree)
    world.services.reset()
    assert _get(world, f"https://{API_HOST}/repos/{ORG}/p-published").status_code == 404


def test_override_repository_replaces_a_world_repository_until_reset(
    lifecycle_world: World, tmp_path: Path
) -> None:
    world = lifecycle_world
    original = _get(world, f"https://{API_HOST}/repos/{ORG}/p-skill/commits/v1.0.0").json()["sha"]
    tree = _skill_tree(world, tmp_path / "tree", "Overridden upstream.")
    world.services.override_repository(f"{ORG}/p-skill", tree)
    _ok(world, ["install", world.packages["p-skill:git"].spec])
    deployed = world.project / ".agents/skills/p-skill/SKILL.md"
    assert "Overridden upstream." in deployed.read_text(encoding="utf-8")
    world.services.reset()
    restored = _get(world, f"https://{API_HOST}/repos/{ORG}/p-skill/commits/v1.0.0").json()["sha"]
    assert restored == original
    with pytest.raises(KeyError):
        world.services.override_repository(f"{ORG}/never-served", tree)


_POLICY_EXIT = {
    "allow": 0,
    "deny-pkg": 1,
    "exec-deny-all": 0,
    "explicit-targets": 0,
    "mcp-deny": 0,
    "mcp-deny-all": 0,
    "unreachable": 0,
    "hash-mismatch": 1,
    "chain-cycle": 1,
    "deny-lsp": 0,
    "deny-native": 0,
    "exec-gate-on": 0,
    "malformed": 0,
    "garbage_response": 0,
    "cached_stale": 1,
    "deny-all-deps": 1,
    "deny-range-tags": 0,  # denies only lifecycle/g-tags: p-exec installs
    "deny-p-skill-tree": 0,  # p-exec is not p-skill
    "allow-list": 1,
    "scripts-deny": 0,
    "unmanaged-deny": 0,
    "unmanaged-deny-dirs": 0,
    "unmanaged-deny-kiro": 0,
    "unmanaged-deny-lsp": 0,
    "unmanaged-warn-lsp": 0,
    "unmanaged-deny-lsp-excluded": 0,
    "unmanaged-deny-mcp-excluded": 0,
    "fields-warn": 0,
    "max-depth-1": 0,
    "max-depth-2": 0,
    "deny-marketplaces": 0,  # p-exec installs directly, from no marketplace
    "deny-team-exact": 0,  # denies only acme/team
    "deny-team-tree": 0,
    "deny-team-namespace": 0,
}
_POLICY_ANNOUNCE = {
    "deny-pkg": "denied by pattern",
    "unreachable": "HTTP 503",
    "hash-mismatch": "Policy hash mismatch",
    "chain-cycle": "Cycle detected in policy extends chain",
    "malformed": "is not valid YAML",
    "garbage_response": "is not a YAML mapping",
    "cached_stale": "Using stale cached policy",
    "deny-all-deps": "denied by pattern",
    "allow-list": "not in allowed sources",
}


@pytest.mark.parametrize("variant", POLICY_VARIANTS)
def test_policy_variant_is_served_and_recorded(lifecycle_world: World, variant: str) -> None:
    world = lifecycle_world
    use_policy(world, variant)
    assert world.services.policy_url(variant).endswith(f"/{policy_org(variant)}/.github")
    result = driver.run(world, ["install", world.packages["p-exec"].spec])
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == _POLICY_EXIT[variant], output
    if variant in _POLICY_ANNOUNCE:
        assert _POLICY_ANNOUNCE[variant] in output, output
    fetched = {
        entry["path"].split("/")[2]
        for entry in world.services.egress_log()
        if entry["host"] == API_HOST and entry["path"].endswith("/contents/apm-policy.yml")
    }
    assert policy_org(variant) in fetched, world.services.egress_log()


@pytest.mark.parametrize(
    ("variant", "package"),
    [
        ("deny-pkg", "p-exec"),
        ("deny-lsp", "p-lsp"),
        ("deny-native", "p-native-claude"),
        ("deny-native", "p-native-codex"),
        ("deny-native", "p-native-claude-bin"),
    ],
)
def test_dependency_deny_variant_blocks_its_package(
    lifecycle_world: World, variant: str, package: str
) -> None:
    world = lifecycle_world
    use_policy(world, variant)
    before = (world.project / "apm.yml").read_bytes()
    result = driver.run(world, ["install", world.packages[package].spec])
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert f"denied by pattern: **/{package}" in output, output
    assert (world.project / "apm.yml").read_bytes() == before


def test_exec_gate_on_variant_gates_a_project_without_an_executables_block(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    del data["executables"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    use_policy(world, "exec-gate-on")
    result = _ok(world, ["install", world.packages["p-exec"].spec])
    assert "hooks skipped (not approved" in " ".join((result.stdout + result.stderr).split())
    assert not (world.project / ".github" / "hooks" / "p-exec-session.json").exists()


@pytest.mark.parametrize(
    ("variant", "absent"),
    [
        ("exec-deny-all", ".github/hooks/p-exec-session.json"),
        ("mcp-deny", ".mcp.json"),
    ],
)
def test_org_policy_denies_approved_executables(
    lifecycle_world: World, variant: str, absent: str
) -> None:
    world = lifecycle_world
    use_policy(world, variant)
    driver.run(world, ["install", world.packages["p-exec"].spec])
    driver.run(world, ["approve", world.packages["p-exec"].spec])
    driver.run(world, ["install"])
    path = world.project / absent
    assert not path.exists() or MCP_SERVER not in path.read_text(encoding="utf-8"), absent


def test_registry_resolves_an_mcp_server(lifecycle_world: World) -> None:
    world = lifecycle_world
    _ok(world, ["install", "--mcp", REGISTRY_SERVER])
    paths = {e["path"] for e in world.services.egress_log() if e["host"] == REGISTRY_HOST}
    assert "/v0.1/servers" in paths, paths
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    assert REGISTRY_SERVER in json.dumps(manifest["dependencies"]["mcp"])


def test_proxy_refuses_and_records_unknown_hosts(lifecycle_world: World) -> None:
    world = lifecycle_world
    result = driver.run(world, ["install", "https://unknown.lifecycle.invalid/acme/pkg"])
    assert result.returncode == 1
    refused = [entry for entry in world.services.egress_log() if entry["method"] == "CONNECT"]
    assert refused and all(entry["status"] == 502 for entry in refused), refused


def _fake_codex(tmp_path: Path, script: str) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    codex = bindir / "codex"
    codex.write_text(f"#!/bin/sh\n{script}\n", encoding="ascii")
    codex.chmod(0o755)
    return str(bindir)


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell fake codex")
@pytest.mark.parametrize(
    ("script", "qualified"),
    [
        ('echo "codex-cli 0.163.0"', True),
        ('echo "codex-cli 0.170.0"', True),
        ('echo "codex-cli 0.163.0-alpha.1"', False),
        ('echo "codex-cli 0.162.9"', False),
        ('echo "codex-cli 0.170.0"; exit 3', False),
    ],
    ids=["floor", "later", "floor-prerelease", "older", "failed-probe"],
)
def test_qualified_codex_matches_production_qualification(
    tmp_path: Path, script: str, qualified: bool
) -> None:
    """The guard admits exactly what native registration admits; a failed probe is absent."""
    codex, reason = qualified_codex(_fake_codex(tmp_path, script))
    assert (codex is not None) is qualified, reason
    if qualified:
        assert codex is not None and Path(codex).is_file() and reason == ""
    else:
        # The reason is the skip or failure message the cell prints.
        assert "reports 'codex-cli" in reason or "exited 3" in reason, reason


def test_missing_codex_fails_the_cell_only_when_required(tmp_path: Path, monkeypatch) -> None:
    """APM_REQUIRE_CODEX fails a runner without a qualified codex; elsewhere it skips."""
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("APM_REQUIRE_CODEX", "1")
    world = MagicMock(root=tmp_path, env={"PATH": str(tmp_path)})
    with pytest.raises(pytest.fail.Exception, match=r"none found"):
        _use_qualified_codex(world)
    monkeypatch.delenv("APM_REQUIRE_CODEX")
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.skip.Exception, match=r"none found"):
        _use_qualified_codex(world)


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX file permissions")
def test_world_permissions_are_independent_of_umask(tmp_path: Path) -> None:
    """World directories retain their intended modes under umask 002 (#7424)."""
    root = tmp_path / "world"

    # Build in a child process so the pytest worker's umask stays unchanged.
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys\n"
                "from pathlib import Path\n"
                "from tests.lifecycle.world.builder import build_template\n"
                "world = build_template(Path(sys.argv[1]))\n"
                "world.services.close()\n"
            ),
            str(root),
        ],
        umask=0o002,
        check=True,
        timeout=300,
    )

    for directory in (root, root / "home", root / "home" / ".apm"):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o755, directory
