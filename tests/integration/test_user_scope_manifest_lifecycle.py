"""User-scope (-g) config and policy inputs come only from the user manifest (#4087).

PROMISE: outcome.status_matches_state -- -g exit status reflects the user-scope
config, and -g is not governed by a git remote (source:
docs/src/content/docs/enterprise/apm-policy.mdx).
CELL: OP=install|update|install-frozen|policy-status SCOPE=user GATE=policy NET=local-fixture

Hermetic chains against the installed CLI, run from a directory outside
HOME with ``APM_HOME`` pointing elsewhere. At user scope the deploy root
(HOME) is not the manifest directory (``$APM_HOME``), so:

* a ``policy:`` block in ``$HOME/apm.yml`` is not the user-scope config; the
  ``policy.fetch_failure_default`` knob is read from ``$APM_HOME/apm.yml``;
* user scope has no git remote: an org policy reachable from a git checkout at
  HOME does not apply to ``install -g``, ``update -g`` or ``install -g --frozen``
  (one cell each), and ``apm policy status -g`` states the source "none".
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._policy_scope_kit import (
    ORG,
    POLICY_CACHE_DIR,
    POLICY_REPO,
    PolicyScopeWorld,
    lock_repo_urls,
    output,
    run_step,
    skill_package_tree,
    tree_snapshot,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.local_github_https_fixture import (
    local_github_https_fixture,
    openssl_executable,
)

pytestmark = [
    pytest.mark.promise("P-LAW-outcome.status_matches_state", "P-OWN-apm-home-resolution"),
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available"),
]

_DENY_PKG = {
    "name": "contoso-policy",
    "version": "1.0.0",
    "enforcement": "block",
    "dependencies": {"deny": [f"{ORG}/pkg-user"]},
}


def _user_world(tmp_path: Path, apm_binary_path: Path):
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    pkg = world.publish_package("pkg-user")
    home = world.isolated.home
    apm_home = tmp_path / "elsewhere" / "apm-home"
    apm_home.mkdir(parents=True)
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    runner = ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=900)
    return world, pkg, home, apm_home, runner


def _manifest(root: Path, **extra: object) -> None:
    dump_yaml(
        {"name": "user", "version": "0.1.0", "targets": ["claude"], **extra}, root / "apm.yml"
    )


def _step(runner, args, *, cwd, env, step, expected=0):
    """Run one step and apply the I6 (ASCII) and I9 (no duplicate status lines) oracles."""
    result = run_step(runner, args, cwd=cwd, env=env, step=step, expected=expected)
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), output(result)
        lines = [line.strip() for line in stream.splitlines() if line.lstrip().startswith("[")]
        assert len(lines) == len(set(lines)), output(result)
    return result


def _skill_deployed(home: Path) -> bool:
    return (home / ".claude" / "skills" / "pkg-user-skill" / "SKILL.md").is_file()


def test_global_fetch_failure_default_comes_from_user_manifest(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, pkg, home, apm_home, runner = _user_world(tmp_path, apm_binary_path)
    # $HOME/apm.yml is not the user-scope manifest when APM_HOME is set.
    _manifest(home, policy={"fetch_failure_default": "block"})
    _manifest(apm_home)
    cwd = world.isolated.work_root

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = {**fx.child_environment(world.git_env()), "APM_HOME": str(apm_home)}
        env.pop("CLAUDE_CONFIG_DIR", None)
        result = _step(
            runner,
            ("install", "-g", f"{pkg.slug}#v1.0.0"),
            cwd=cwd,
            env=env,
            step="home-decoy-ignored",
        )
        assert _skill_deployed(home), output(result)
        assert lock_repo_urls(apm_home) == {pkg.slug}

        # Control: the same knob in the user manifest is honoured.
        _manifest(
            apm_home,
            policy={"fetch_failure_default": "block"},
            dependencies={"apm": [f"{pkg.slug}#v1.0.0"]},
        )
        before = (tree_snapshot(apm_home), tree_snapshot(home / ".claude"))
        result = _step(
            runner,
            ("install", "-g"),
            cwd=cwd,
            env=env,
            step="user-manifest-block",
            expected=1,
        )
        assert "fetch_failure_default=block" in result.stdout + result.stderr, output(result)
        # I7: the blocked command preserves user-scope state.
        assert (tree_snapshot(apm_home), tree_snapshot(home / ".claude")) == before


def _policy_requests(fx) -> list[str]:
    return [
        f"{o.host} {o.method} {o.path}"
        for o in fx.observations
        if o.method != "CONNECT" and (f"/{POLICY_REPO}" in o.path or "apm-policy" in o.path)
    ]


def _home_checkout(world: PolicyScopeWorld, home: Path) -> None:
    """Make HOME a git checkout whose remote names the policy org."""
    env = world.isolated.subprocess_env()
    subprocess.run(["git", "init", "-q"], cwd=home, env=env, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", f"https://github.com/{ORG}/dotfiles.git"],
        cwd=home,
        env=env,
        check=True,
    )


_USER_SCOPE_COMMANDS = {
    "install": ("install", "-g", "{slug}#v1.0.0"),
    "update": ("update", "-g", "--yes"),
    "install-frozen": ("install", "-g", "--frozen"),
}


@pytest.mark.parametrize("command", sorted(_USER_SCOPE_COMMANDS))
def test_user_scope_command_is_not_governed_by_home_remote_policy(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """User scope has no git remote: an org policy reachable from HOME does not apply.

    HOME is a checkout whose remote names an org whose policy denies the
    package. The user-scope command succeeds, sends no policy request, writes
    no policy cache, leaves HOME's checkout untouched and prints nothing
    about policy. Control: a project-scope install of the same package from
    that checkout is blocked by the policy.
    """
    world, pkg, home, apm_home, runner = _user_world(tmp_path, apm_binary_path)
    world.publish_policy(_DENY_PKG)
    _manifest(apm_home)
    cwd = world.isolated.work_root
    policy_cache = world.isolated.cache_root / POLICY_CACHE_DIR
    args = tuple(part.format(slug=pkg.slug) for part in _USER_SCOPE_COMMANDS[command])

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = {**fx.child_environment(world.git_env()), "APM_HOME": str(apm_home)}
        env.pop("CLAUDE_CONFIG_DIR", None)
        if command != "install":
            # Seed the user lockfile before HOME becomes a checkout. update
            # tracks the default branch, which then moves, so it re-resolves
            # and runs the full install pipeline instead of short-circuiting.
            seed = pkg.slug if command == "update" else f"{pkg.slug}#v1.0.0"
            _step(runner, ("install", "-g", seed), cwd=cwd, env=env, step="seed-install")
            if command == "update":
                skill_package_tree(pkg.repository.worktree, pkg.name, revision="v2")
                world.repositories.commit(pkg.repository, message="v2")
            world.clear_policy_cache()
            fx.clear()
        _home_checkout(world, home)
        git_before = tree_snapshot(home / ".git", exclude=())

        result = _step(runner, args, cwd=cwd, env=env, step=f"{command}-g")

        assert _skill_deployed(home), output(result)
        if command == "update":
            # The update applied the moved revision, past the policy gate.
            skill = home / ".claude" / "skills" / "pkg-user-skill" / "SKILL.md"
            assert skill.read_text(encoding="utf-8").endswith(" v2\n"), output(result)
        assert "policy" not in output(result).lower(), output(result)
        assert _policy_requests(fx) == [], _policy_requests(fx)
        assert not policy_cache.exists(), sorted(policy_cache.rglob("*"))
        assert tree_snapshot(home / ".git", exclude=()) == git_before

        # Positive control: at project scope the same HOME checkout is governed,
        # and the published policy blocks the same package.
        _manifest(home, dependencies={"apm": [f"{pkg.slug}#v1.0.0"]})
        blocked = _step(runner, ("install",), cwd=home, env=env, step="project-control", expected=1)
        assert "Install blocked by org policy" in output(blocked), output(blocked)
        assert f"github.com/{pkg.slug}" in output(blocked), output(blocked)
        assert _policy_requests(fx), "the project-scope control made no policy request"


def test_user_scope_policy_status_reports_no_source(tmp_path: Path, apm_binary_path: Path) -> None:
    """`apm policy status -g` states the user-scope source as "none".

    Control: the same checkout at project scope resolves the org policy, so
    the fixture would serve it to any command that asked.
    """
    world, _pkg, home, apm_home, runner = _user_world(tmp_path, apm_binary_path)
    world.publish_policy(_DENY_PKG)
    _manifest(apm_home)
    _home_checkout(world, home)
    cwd = world.isolated.work_root

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = {**fx.child_environment(world.git_env()), "APM_HOME": str(apm_home)}
        result = _step(
            runner, ("policy", "status", "-g", "--json"), cwd=cwd, env=env, step="status-g"
        )
        report = json.loads(result.stdout)
        assert (report["scope"], report["outcome"], report["source"]) == (
            "user",
            "no_git_remote",
            "none",
        ), report
        assert _policy_requests(fx) == [], _policy_requests(fx)

        result = _step(
            runner, ("policy", "status", "--json"), cwd=home, env=env, step="status-project"
        )
        assert json.loads(result.stdout)["outcome"] == "found", result.stdout
        assert _policy_requests(fx), "the fixture never served the org policy"


def test_user_scope_lifecycle_scripts_run_once(tmp_path: Path, apm_binary_path: Path) -> None:
    """The user manifest's lifecycle scripts load once, as the user tier (#4365).

    At user scope ``$APM_HOME/apm.yml`` is both the command manifest and the
    user tier; it is not also a project tier, so its ``pre-install`` script
    runs once and no project script is reported as skipped.
    """
    world, _pkg, _home, apm_home, runner = _user_world(tmp_path, apm_binary_path)
    marker = tmp_path / "pre-install.log"
    hook = {"type": "command", "bash": f"echo ran >> '{marker.as_posix()}'"}
    _manifest(apm_home, lifecycle={"pre-install": [hook]})
    local = tmp_path / "local-pkg"
    skill_package_tree(local, "local-pkg")
    # A wide terminal keeps long temp paths on one line for the I9 oracle.
    env = {**world.isolated.subprocess_env(), "APM_HOME": str(apm_home), "COLUMNS": "400"}
    env.pop("CLAUDE_CONFIG_DIR", None)

    result = _step(
        runner,
        ("install", "-g", str(local)),
        cwd=world.isolated.work_root,
        env=env,
        step="user-lifecycle-once",
    )

    assert marker.read_text(encoding="utf-8") == "ran\n", output(result)
    assert "untrusted project script" not in output(result), output(result)


@pytest.mark.parametrize("duplicated", [False, True], ids=["once", "spelled-twice"])
def test_update_refuses_duplicate_local_spellings_before_pre_install(
    tmp_path: Path, apm_binary_path: Path, duplicated: bool
) -> None:
    """#5455: `apm update -g` refuses one local directory spelled twice before scripts run.

    The control names the directory once, so the user tier's ``pre-install``
    script runs; spelled twice, the command is refused and the script never runs.
    """
    world, _pkg, _home, apm_home, runner = _user_world(tmp_path, apm_binary_path)
    marker = tmp_path / "pre-install.log"
    update_marker = tmp_path / "pre-update.log"
    hook = {"type": "command", "bash": f"echo ran >> '{marker.as_posix()}'"}
    update_hook = {"type": "command", "bash": f"echo ran >> '{update_marker.as_posix()}'"}
    local = tmp_path / "local-pkg"
    skill_package_tree(local, "local-pkg")
    spellings = [local.as_posix(), f"{local.as_posix()}/"] if duplicated else [local.as_posix()]
    _manifest(
        apm_home,
        lifecycle={"pre-install": [hook], "pre-update": [update_hook]},
        dependencies={"apm": spellings},
    )
    manifest_before = (apm_home / "apm.yml").read_bytes()
    env = {**world.isolated.subprocess_env(), "APM_HOME": str(apm_home), "COLUMNS": "400"}
    env.pop("CLAUDE_CONFIG_DIR", None)

    result = _step(
        runner,
        ("update", "-g", "--yes"),
        cwd=world.isolated.work_root,
        env=env,
        step="update-duplicate-local",
        expected=1 if duplicated else 0,
    )

    if not duplicated:
        assert marker.read_text(encoding="utf-8") == "ran\n", output(result)
        assert update_marker.read_text(encoding="utf-8") == "ran\n", output(result)
        return
    expected = (
        "[x] apm.yml declares the same local dependency "
        f"directory twice: '{spellings[0]}' and '{spellings[1]}'. Remove the duplicate entry "
        "and re-run."
    )
    assert expected in result.stderr.replace("\r\n", "\n").splitlines(), output(result)
    assert not marker.exists(), output(result)
    assert not update_marker.exists(), output(result)
    assert (apm_home / "apm.yml").read_bytes() == manifest_before
    assert not (apm_home / "apm.lock.yaml").exists()


@pytest.mark.parametrize("shape", ["two-strings", "dev-section", "dict-entry"])
def test_install_g_refuses_duplicate_local_spellings_before_marketplace_reconcile(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """#5455: a refused `apm install -g` leaves the user marketplace registry byte-unchanged.

    The manifest drops a marketplace it registered, which a completed install
    would unregister; the duplicate local spelling is refused first.
    """
    world, _pkg, _home, apm_home, runner = _user_world(tmp_path, apm_binary_path)
    market = tmp_path / "acme"
    market.mkdir()
    (market / "marketplace.json").write_text(
        '{"name": "acme", "plugins": [{"name": "a", "description": "d", "source": "./p"}]}',
        encoding="utf-8",
    )
    env = {**world.isolated.subprocess_env(), "APM_HOME": str(apm_home), "COLUMNS": "400"}
    env.pop("CLAUDE_CONFIG_DIR", None)
    cwd = world.isolated.work_root
    _manifest(apm_home, marketplaces=[{"name": "acme", "source": market.as_posix()}])
    _step(runner, ("install", "-g"), cwd=cwd, env=env, step="register")
    registry = apm_home / "marketplaces.json"
    registered = registry.read_bytes()
    assert b'"acme"' in registered
    local = tmp_path / "local-pkg"
    skill_package_tree(local, "local-pkg")
    spellings = [local.as_posix(), f"{local.as_posix()}/"]
    if shape == "two-strings":
        _manifest(apm_home, dependencies={"apm": spellings})
    elif shape == "dev-section":
        _manifest(
            apm_home, dependencies={"apm": [spellings[0]]}, devDependencies={"apm": [spellings[1]]}
        )
    else:
        _manifest(apm_home, dependencies={"apm": [{"path": spellings[0]}, spellings[1]]})

    result = _step(runner, ("install", "-g"), cwd=cwd, env=env, step="refused", expected=1)

    expected = (
        "[x] apm.yml declares the same local dependency "
        f"directory twice: '{spellings[0]}' and '{spellings[1]}'. Remove the duplicate entry "
        "and re-run."
    )
    assert expected in result.stderr.replace("\r\n", "\n").splitlines(), output(result)
    assert registry.read_bytes() == registered
    assert not (apm_home / "apm.lock.yaml").exists()


@pytest.mark.parametrize(
    "args",
    [("install", "-g", "--dry-run"), ("update", "-g", "--dry-run")],
    ids=["install", "update"],
)
def test_user_scope_dry_runs_refuse_duplicate_local_spellings(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...]
) -> None:
    """#5455: a user-scope dry run refuses one local directory spelled twice, rc 1.

    The refusal comes before the user tier's pre-install and pre-update scripts.
    """
    world, _pkg, _home, apm_home, runner = _user_world(tmp_path, apm_binary_path)
    markers = [tmp_path / "pre-install.log", tmp_path / "pre-update.log"]
    hooks = [{"type": "command", "bash": f"echo ran >> '{m.as_posix()}'"} for m in markers]
    local = tmp_path / "local-pkg"
    skill_package_tree(local, "local-pkg")
    spellings = [local.as_posix(), f"{local.as_posix()}/"]
    _manifest(
        apm_home,
        lifecycle={"pre-install": [hooks[0]], "pre-update": [hooks[1]]},
        dependencies={"apm": spellings},
    )
    manifest_before = (apm_home / "apm.yml").read_bytes()
    env = {**world.isolated.subprocess_env(), "APM_HOME": str(apm_home), "COLUMNS": "400"}
    env.pop("CLAUDE_CONFIG_DIR", None)

    result = _step(runner, args, cwd=world.isolated.work_root, env=env, step="dry-run", expected=1)

    expected = (
        "[x] apm.yml declares the same local dependency "
        f"directory twice: '{spellings[0]}' and '{spellings[1]}'. Remove the duplicate entry "
        "and re-run."
    )
    assert expected in result.stderr.replace("\r\n", "\n").splitlines(), output(result)
    assert [m.name for m in markers if m.exists()] == [], output(result)
    assert (apm_home / "apm.yml").read_bytes() == manifest_before
    assert not (apm_home / "apm.lock.yaml").exists()


def _user_tree(root: Path) -> dict[str, bytes]:
    """Every user-home file and its bytes; the lifecycle lock is infrastructure, not a write."""
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
        and "cache" not in p.relative_to(root).parts
        and p.relative_to(root).as_posix() != ".apm-lifecycle.lock"
    }


@pytest.mark.parametrize("duplicated", [False, True], ids=["once", "spelled-twice"])
@pytest.mark.parametrize(
    "args", [("lock", "-g"), ("deps", "update", "-g")], ids=["lock", "deps-update"]
)
def test_lock_and_deps_update_refuse_duplicate_local_spellings_before_pre_install(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...], duplicated: bool
) -> None:
    """#5455: `apm lock -g` and `apm deps update -g` refuse before the pre-install script.

    The control names the directory once, so the user tier's ``pre-install``
    script runs; spelled twice, the command exits 1, the script never runs and
    the user home is unchanged.
    """
    world, _pkg, _home, apm_home, runner = _user_world(tmp_path, apm_binary_path)
    marker = tmp_path / "pre-install.log"
    hook = {"type": "command", "bash": f"echo ran >> '{marker.as_posix()}'"}
    local = tmp_path / "local-pkg"
    skill_package_tree(local, "local-pkg")
    spellings = [local.as_posix(), f"{local.as_posix()}/"] if duplicated else [local.as_posix()]
    _manifest(apm_home, lifecycle={"pre-install": [hook]}, dependencies={"apm": spellings})
    env = {**world.isolated.subprocess_env(), "APM_HOME": str(apm_home), "COLUMNS": "400"}
    env.pop("CLAUDE_CONFIG_DIR", None)
    before = _user_tree(apm_home)

    result = _step(
        runner,
        args,
        cwd=world.isolated.work_root,
        env=env,
        step="duplicate-local",
        expected=1 if duplicated else 0,
    )

    if not duplicated:
        assert marker.read_text(encoding="utf-8") == "ran\n", output(result)
        return
    expected = (
        "apm.yml declares the same local dependency "
        f"directory twice: '{spellings[0]}' and '{spellings[1]}'. Remove the duplicate entry "
        "and re-run."
    )
    assert expected in result.stderr.replace("\r\n", "\n"), output(result)
    assert not marker.exists(), output(result)
    assert _user_tree(apm_home) == before


# Not install state: the CLI's update-check stamp (and, by name, the empty
# per-command mutex every command takes).
_NOT_STATE = frozenset({".cache/apm/last_version_check"})


def _bytes_under(root: Path) -> dict[str, bytes]:
    found = {
        p.relative_to(root).as_posix(): p
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }
    return {
        rel: p.read_bytes()
        for rel, p in found.items()
        if rel not in _NOT_STATE and p.name != ".apm-lifecycle.lock"
    }


@pytest.mark.parametrize("command", ["install", "update"])
def test_an_empty_user_target_list_refuses_before_pre_install(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """FSjWe, req-mf-030 (g): `targets: []` in the user manifest is refused before any
    lifecycle script runs; the script's marker is never written and nothing changes."""
    world, _pkg, home, apm_home, runner = _user_world(tmp_path, apm_binary_path)
    marker = tmp_path / "pre-script.log"
    hook = {"type": "command", "bash": f"echo ran >> '{marker.as_posix()}'"}
    local = tmp_path / "local-pkg"
    skill_package_tree(local, "local-pkg")
    _manifest(
        apm_home,
        targets=[],
        lifecycle={"pre-install": [hook], "pre-update": [hook]},
        dependencies={"apm": [local.as_posix()]},
    )
    before = (_bytes_under(apm_home), _bytes_under(home))
    env = {**world.isolated.subprocess_env(), "APM_HOME": str(apm_home), "COLUMNS": "400"}
    env.pop("CLAUDE_CONFIG_DIR", None)
    args = ("install", "-g") if command == "install" else ("update", "-g", "--yes")

    result = _step(
        runner,
        args,
        cwd=world.isolated.work_root,
        env=env,
        step=f"{command}-empty-user",
        expected=(1, 2),
    )

    assert result.returncode != 0, output(result)
    assert "'targets: []' in the user manifest" in output(result), output(result)
    assert not marker.exists(), output(result)
    assert (_bytes_under(apm_home), _bytes_under(home)) == before, output(result)
