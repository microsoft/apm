"""Real CLI lifecycle coverage for independent Claude user profiles."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_launcher import apm_command
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.empty_lock import is_empty_lock
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.lifecycle_smoke]


def _server(name: str, revision: int = 1) -> dict[str, Any]:
    return {
        "name": name,
        "registry": False,
        "transport": "stdio",
        "command": "python",
        "args": ["-m", "fixture_server", str(revision)],
    }


def _read_servers(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {})


def _scenario(tmp_path: Path) -> tuple[IsolatedApmEnvironment, Path, ApmLifecycleRunner]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "profiles", base_env=dict(os.environ))
    package = LocalPackageFactory(isolated.work_root).create(
        "claude-profile-consumer",
        mcp_dependencies=(_server("profile-server"),),
        targets=("claude",),
    )
    dump_yaml(load_yaml(package.manifest_path), isolated.config_root / "apm.yml")
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    return isolated, package.root, runner


def _install(
    runner: ApmLifecycleRunner,
    isolated: IsolatedApmEnvironment,
    cwd: Path,
    config_dir: str,
    **env: str,
) -> CommandResult:
    return runner.run(
        ("install", "--global", "--target", "claude", "--no-policy"),
        scenario_id="claude-profile-cleanup",
        cwd=cwd,
        env={**isolated.subprocess_env(), "CLAUDE_CONFIG_DIR": config_dir, **env},
    )


@pytest.mark.parametrize("destination", ["custom", "default"])
def test_claude_user_profile_installation_is_independent_and_idempotent(
    tmp_path: Path, destination: str
) -> None:
    isolated, cwd, runner = _scenario(tmp_path)
    profiles = {
        "a": isolated.home if destination == "default" else isolated.root / "claude" / "a",
        "b": isolated.root / "claude" / "b",
    }

    def install(profile: str) -> CommandResult:
        config_dir = "" if destination == "default" and profile == "a" else str(profiles[profile])
        return _install(runner, isolated, cwd, config_dir)

    first_a = install("a")
    assert first_a.returncode == 0, first_a.stdout + first_a.stderr
    assert "profile-server" in _read_servers(profiles["a"] / ".claude.json")

    first_b = install("b")
    assert first_b.returncode == 0, first_b.stdout + first_b.stderr
    assert "profile-server" in _read_servers(profiles["b"] / ".claude.json")

    before_a = (profiles["a"] / ".claude.json").read_bytes()
    before_b = (profiles["b"] / ".claude.json").read_bytes()
    second_a = install("a")
    assert second_a.returncode == 0, second_a.stdout + second_a.stderr
    assert (profiles["a"] / ".claude.json").read_bytes() == before_a
    assert (profiles["b"] / ".claude.json").read_bytes() == before_b

    manifest = load_yaml(isolated.config_root / "apm.yml")
    manifest["dependencies"]["mcp"][0]["args"] = ["-m", "fixture_server", "2"]
    dump_yaml(manifest, isolated.config_root / "apm.yml")
    update_a = install("a")
    assert update_a.returncode == 0, update_a.stdout + update_a.stderr
    assert _read_servers(profiles["a"] / ".claude.json")["profile-server"]["args"][-1] == "2"
    assert (profiles["b"] / ".claude.json").read_bytes() == before_b

    profile_a_path = profiles["a"] / ".claude.json"
    profile_a_config = json.loads(profile_a_path.read_text(encoding="utf-8"))
    profile_a_config["mcpServers"]["external-server"] = {"command": "external"}
    profile_a_config["theme"] = "preserve"
    profile_a_path.write_text(json.dumps(profile_a_config), encoding="utf-8")

    manifest["dependencies"]["mcp"] = []
    dump_yaml(manifest, isolated.config_root / "apm.yml")
    remove_a = install("a")
    assert remove_a.returncode == 0, remove_a.stdout + remove_a.stderr
    assert _read_servers(profile_a_path) == {"external-server": {"command": "external"}}
    assert json.loads(profile_a_path.read_text(encoding="utf-8"))["theme"] == "preserve"
    assert (profiles["b"] / ".claude.json").read_bytes() == before_b


_NO_SYMLINKS = pytest.mark.skipif(os.name == "nt", reason="Symlinks require Windows privileges")


@pytest.mark.parametrize(
    "unsafe_path",
    [
        "relative",
        # R104b: a CLAUDE_CONFIG_DIR alias the user owns is written through; the
        # "symlink-directory" param is rebound to
        # test_claude_profile_install_and_cleanup_write_through_a_linked_config_dir.
        # R76 (QL R104): a link to a regular file is the user's own; its refusal cells
        # below keep every other link kind refused.
        pytest.param("symlink-dangling", marks=_NO_SYMLINKS),
        pytest.param("symlink-to-directory", marks=_NO_SYMLINKS),
        pytest.param("symlink-loop", marks=_NO_SYMLINKS),
        pytest.param("symlink-fifo", marks=_NO_SYMLINKS),
        pytest.param("symlink-device", marks=_NO_SYMLINKS),
    ],
)
def test_claude_profile_cleanup_refuses_unsafe_paths_without_changing_state(
    tmp_path: Path, unsafe_path: str
) -> None:
    isolated, cwd, runner = _scenario(tmp_path)
    profile = isolated.root / "claude" / "a"
    installed = _install(runner, isolated, cwd, str(profile))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    config = profile / ".claude.json"
    lock_path = isolated.config_root / "apm.lock.yaml"
    lock_before = lock_path.read_bytes()
    config_dir = str(profile)
    if unsafe_path == "relative":
        config_dir = "relative-profile"
    else:
        config.unlink()
        target = profile / "config-target"
        if unsafe_path == "symlink-to-directory":
            target.mkdir()
        elif unsafe_path == "symlink-fifo":
            os.mkfifo(target)
        elif unsafe_path == "symlink-device":
            target = Path(os.devnull)
        elif unsafe_path == "symlink-loop":
            target = config
        config.symlink_to(target)
    config_state = (config.is_symlink() and os.readlink(config), os.lstat(config).st_ino)
    unlinked_before = None if config.is_symlink() else config.read_bytes()

    manifest = load_yaml(isolated.config_root / "apm.yml")
    manifest["dependencies"]["mcp"] = []
    dump_yaml(manifest, isolated.config_root / "apm.yml")
    removed = _install(runner, isolated, cwd, config_dir)
    output = " ".join((removed.stdout + removed.stderr).split())
    if unsafe_path == "relative":
        assert removed.returncode != 0, output
        assert "must be an absolute path" in output, output
    else:
        assert removed.returncode == 1, output
        assert ".claude.json" in output, output
    assert (config.is_symlink() and os.readlink(config), os.lstat(config).st_ino) == config_state
    if unlinked_before is not None:
        assert config.read_bytes() == unlinked_before
    assert lock_path.read_bytes() == lock_before


@pytest.mark.skipif(os.name == "nt", reason="Symlinks require Windows privileges")
def test_claude_profile_cleanup_writes_through_a_linked_regular_config(tmp_path: Path) -> None:
    """R104: -g cleanup removes only APM's server through a link to a regular file (R45)."""
    isolated, cwd, runner = _scenario(tmp_path)
    profile = isolated.root / "claude" / "a"
    installed = _install(runner, isolated, cwd, str(profile))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    config = profile / ".claude.json"
    document = json.loads(config.read_text(encoding="utf-8"))
    document["mcpServers"]["external-server"] = {"command": "external"}
    document["theme"] = "preserve"
    target = isolated.root / "dotfiles" / "claude.json"
    target.parent.mkdir()
    target.write_text(json.dumps(document), encoding="utf-8")
    config.unlink()
    config.symlink_to(target)
    pointer = os.readlink(config)

    manifest = load_yaml(isolated.config_root / "apm.yml")
    manifest["dependencies"]["mcp"] = []
    dump_yaml(manifest, isolated.config_root / "apm.yml")
    removed = _install(runner, isolated, cwd, str(profile))

    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert config.is_symlink() and os.readlink(config) == pointer
    after = json.loads(target.read_text(encoding="utf-8"))
    assert after["mcpServers"] == {"external-server": {"command": "external"}}
    assert {k: v for k, v in after.items() if k != "mcpServers"} == {
        k: v for k, v in document.items() if k != "mcpServers"
    }


def _profile_and_alias(tmp_path: Path) -> tuple[Any, ...]:
    """A profile installed through its canonical path, and a user's link to it."""
    isolated, cwd, runner = _scenario(tmp_path)
    profile = isolated.root / "claude" / "a"
    installed = _install(runner, isolated, cwd, str(profile))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    alias = isolated.root / "selected-profile"
    alias.symlink_to(profile, target_is_directory=True)
    return isolated, cwd, runner, profile, alias


def _drop_servers(isolated: IsolatedApmEnvironment) -> None:
    manifest = load_yaml(isolated.config_root / "apm.yml")
    manifest["dependencies"]["mcp"] = []
    dump_yaml(manifest, isolated.config_root / "apm.yml")


@pytest.mark.promise("P-LAW-links.scope_policy")
@pytest.mark.skipif(os.name == "nt", reason="Symlinks require Windows privileges")
def test_claude_profile_install_and_cleanup_write_through_a_linked_config_dir(
    tmp_path: Path,
) -> None:
    """R104b (was "symlink-directory"): a CLAUDE_CONFIG_DIR alias the user owns is followed
    by install -g and by cleanup alike; the alias stays a link, and no lock or receipt
    key ever names the alias (R111): rows keep the canonical profile path."""
    isolated, cwd, runner, profile, alias = _profile_and_alias(tmp_path)
    config = profile / ".claude.json"
    lock_path = isolated.config_root / "apm.lock.yaml"
    lock_before = lock_path.read_bytes()
    pointer = os.readlink(alias)

    again = _install(runner, isolated, cwd, str(alias))  # (a) install through the alias
    assert again.returncode == 0, again.stdout + again.stderr
    assert alias.is_symlink() and os.readlink(alias) == pointer
    assert "profile-server" in _read_servers(config)
    assert lock_path.read_bytes() == lock_before  # (e) converged: same canonical keys

    _drop_servers(isolated)
    removed = _install(runner, isolated, cwd, str(alias))  # cleanup through the alias

    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert alias.is_symlink() and os.readlink(alias) == pointer
    assert "profile-server" not in _read_servers(config)
    assert str(alias) not in lock_path.read_text(encoding="utf-8")  # (e)
    assert alias.name not in lock_path.read_text(encoding="utf-8")


@pytest.mark.promise("P-LAW-links.scope_policy")
@pytest.mark.skipif(os.name == "nt", reason="Symlinks require Windows privileges")
def test_claude_profile_refuses_a_linked_config_dir_another_user_owns(tmp_path: Path) -> None:
    """R104b (b) / R117: a CLAUDE_CONFIG_DIR alias whose target another user owns is refused."""
    isolated, cwd, runner, profile, alias = _profile_and_alias(tmp_path)
    config = profile / ".claude.json"
    lock_path = isolated.config_root / "apm.lock.yaml"
    before, lock_before = config.read_bytes(), lock_path.read_bytes()
    foreign = os.pathsep.join({str(profile), str(profile.resolve())})

    _drop_servers(isolated)
    removed = _install(runner, isolated, cwd, str(alias), APM_TEST_FOREIGN_OWNED=foreign)

    output = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 1, output
    assert ".claude.json" in output, output
    assert alias.is_symlink() and config.read_bytes() == before
    assert lock_path.read_bytes() == lock_before


@pytest.mark.promise("P-LAW-links.scope_policy")
@pytest.mark.skipif(os.name == "nt", reason="Symlinks require Windows privileges")
@pytest.mark.parametrize("kind", ["dangling", "directory", "loop", "fifo"])
def test_claude_profile_refuses_an_unusable_config_under_a_linked_config_dir(
    tmp_path: Path, kind: str
) -> None:
    """R104b (c): under a followed alias, a .claude.json APM cannot write through stays refused."""
    isolated, cwd, runner, profile, alias = _profile_and_alias(tmp_path)
    config = profile / ".claude.json"
    lock_path = isolated.config_root / "apm.lock.yaml"
    lock_before = lock_path.read_bytes()
    config.unlink()
    target = profile / "config-target"
    if kind == "directory":
        target.mkdir()
    elif kind == "fifo":
        os.mkfifo(target)
    elif kind == "loop":
        target = config
    config.symlink_to(target)
    state = (os.readlink(config), os.lstat(config).st_ino)

    _drop_servers(isolated)
    removed = _install(runner, isolated, cwd, str(alias))

    output = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 1, output
    assert ".claude.json" in output, output
    assert alias.is_symlink() and (os.readlink(config), os.lstat(config).st_ino) == state
    assert lock_path.read_bytes() == lock_before


def _skills(root: Path) -> set[str]:
    """Return the names of skills deployed under one profile root."""
    return {path.parent.name for path in (root / "skills").glob("*/SKILL.md")}


def _lock_skills(lock_path: Path, home: Path, root: Path) -> set[str]:
    """Return the skill names whose lockfile rows lie under one profile root."""
    resolved = root.resolve()
    try:
        prefix = resolved.relative_to(home.resolve()).as_posix()
    except ValueError:
        prefix = resolved.as_posix()
    prefix = f"{prefix}/skills/"
    lock = load_yaml(lock_path) or {}
    rows = {
        row
        for dependency in lock.get("dependencies", [])
        for row in dependency.get("deployed_files", [])
    }
    return {row[len(prefix) :].split("/", 1)[0] for row in rows if row.startswith(prefix)}


@pytest.mark.parametrize("location", ["home", "outside-home"])
@pytest.mark.parametrize(
    ("target", "env_var", "default_dir"),
    [("claude", "CLAUDE_CONFIG_DIR", ".claude"), ("hermes", "HERMES_HOME", ".hermes")],
)
def test_profile_install_keeps_files_deployed_to_other_profiles(
    tmp_path: Path, location: str, target: str, env_var: str, default_dir: str
) -> None:
    """default -> B -> default -> B keeps both profiles' files and lock rows (#3423).

    Stale cleanup stays inside the selected root; without the variable the
    default root behaves as before.
    """
    isolated, cwd, runner = _scenario(tmp_path)
    dump_yaml({"name": "skills-home", "version": "0.1.0"}, isolated.config_root / "apm.yml")
    factory = LocalPackageFactory(isolated.package_root)
    package = factory.create("profile-skills", targets=(target,))
    factory.add_skill(package, "keep", "---\nname: keep\ndescription: Kept.\n---\nKeep.\n")
    renamed = factory.add_skill(
        package, "renamed", "---\nname: renamed\ndescription: Removed.\n---\nRemoved.\n"
    )
    default = isolated.home / default_dir
    profile_b = (isolated.home if location == "home" else isolated.root) / "profiles" / "b"
    lock_path = isolated.config_root / "apm.lock.yaml"
    all_skills = {"keep", "renamed"}

    def install(root: Path) -> None:
        """Install the local package into the profile rooted at *root*."""
        result = runner.run(
            ("install", "--global", str(package.root), "--target", target, "--no-policy"),
            scenario_id=f"{target}-profile-files",
            cwd=cwd,
            env={
                **isolated.subprocess_env(),
                env_var: "" if root == default else str(root),
            },
        )
        assert result.returncode == 0, result.stdout + result.stderr

    def assert_state(default_skills: set[str], profile_b_skills: set[str]) -> None:
        """Assert deployed files and lockfile rows of both profiles."""
        assert _skills(default) == default_skills
        assert _skills(profile_b) == profile_b_skills
        assert _lock_skills(lock_path, isolated.home, default) == default_skills
        assert _lock_skills(lock_path, isolated.home, profile_b) == profile_b_skills

    install(default)
    assert _skills(default) == all_skills
    assert _lock_skills(lock_path, isolated.home, default) == all_skills
    for root in (profile_b, default, profile_b):
        install(root)
        assert_state(all_skills, all_skills)

    lock_before = lock_path.read_bytes()
    install(profile_b)
    assert lock_path.read_bytes() == lock_before
    assert_state(all_skills, all_skills)

    # A skill dropped from the package is removed only from the selected
    # profile; the other profile is cleaned when it is installed into.
    renamed.unlink()
    renamed.parent.rmdir()
    install(profile_b)
    assert_state(all_skills, {"keep"})
    install(default)
    assert_state({"keep"}, {"keep"})


def _declared(manifest_path: Path) -> list[str]:
    """Return the APM dependencies declared in the user manifest."""
    manifest = load_yaml(manifest_path) or {}
    return list((manifest.get("dependencies") or {}).get("apm") or [])


class _ProfileSkills:
    """Two Claude profiles (default and B) sharing one user manifest and lockfile."""

    def __init__(self, tmp_path: Path, location: str) -> None:
        self.isolated, self.cwd, self.runner = _scenario(tmp_path)
        config_root = self.isolated.config_root
        dump_yaml({"name": "skills-home", "version": "0.1.0"}, config_root / "apm.yml")
        self.manifest_path = config_root / "apm.yml"
        self.lock_path = config_root / "apm.lock.yaml"
        self.factory = LocalPackageFactory(self.isolated.package_root)
        self.default = self.isolated.home / ".claude"
        base = self.isolated.home if location == "home" else self.isolated.root
        self.profile_b = base / "profiles" / "b"

    def package(self, name: str, skill: str) -> Path:
        """Create a local package with one skill and return its root."""
        package = self.factory.create(name, targets=("claude",))
        self.factory.add_skill(
            package, skill, f"---\nname: {skill}\ndescription: Demo.\n---\nDemo.\n"
        )
        return package.root

    def run(
        self,
        command: str,
        root: Path,
        *packages: Path,
        extra: dict[str, str] | None = None,
        expect: int = 0,
    ) -> CommandResult:
        """Run a global install or uninstall with *root* as the selected profile."""
        args = [command, "--global", *(str(package) for package in packages)]
        if command == "install":
            args += ["--target", "claude", "--no-policy"]
        result = self.runner.run(
            tuple(args),
            scenario_id=f"claude-profile-{command}",
            cwd=self.cwd,
            env={
                **self.isolated.subprocess_env(),
                "CLAUDE_CONFIG_DIR": "" if root == self.default else str(root),
                **(extra or {}),
            },
        )
        assert result.returncode == expect, result.stdout + result.stderr
        return result

    def state(self, root: Path) -> tuple[set[str], set[str]]:
        """Return the skills on disk and in lockfile rows under one profile."""
        rows = (
            _lock_skills(self.lock_path, self.isolated.home, root)
            if self.lock_path.exists()
            else set()
        )
        return _skills(root), rows


@pytest.mark.parametrize("location", ["home", "outside-home"])
@pytest.mark.parametrize("first", ["profile-b", "default"])
def test_profile_uninstall_removes_only_the_selected_profile(
    tmp_path: Path, location: str, first: str
) -> None:
    """Uninstall removes the selected profile's files and rows only (#3425).

    The shared manifest entry goes only when no profile has rows left, so a
    second uninstall from the other profile completes the removal.
    """
    env = _ProfileSkills(tmp_path, location)
    package = env.package("profile-skills", "demo")
    env.run("install", env.default, package)
    env.run("install", env.profile_b, package)
    assert env.state(env.default) == ({"demo"}, {"demo"})
    assert env.state(env.profile_b) == ({"demo"}, {"demo"})

    selected, other = (
        (env.profile_b, env.default) if first == "profile-b" else (env.default, env.profile_b)
    )
    env.run("uninstall", selected, package)
    assert env.state(selected) == (set(), set())
    assert env.state(other) == ({"demo"}, {"demo"})
    assert len(_declared(env.manifest_path)) == 1

    env.run("uninstall", other, package)
    assert env.state(selected) == (set(), set())
    assert env.state(other) == (set(), set())
    assert _declared(env.manifest_path) == []


def test_a_profile_uninstall_whose_lock_save_fails_is_incomplete(tmp_path: Path) -> None:
    """Position 6 (#6970 x #6985): a selected-profile uninstall whose lock save fails
    exits 1 with "Uninstall incomplete", claims no completion, and leaves the shared
    user manifest and lockfile byte for byte; the other profile keeps its skill."""
    env = _ProfileSkills(tmp_path, "home")
    package = env.package("profile-skills", "demo")
    env.run("install", env.default, package)
    env.run("install", env.profile_b, package)
    manifest = env.manifest_path.read_bytes()
    lock = env.lock_path.read_bytes()

    result = env.run(
        "uninstall", env.profile_b, package, extra={"APM_TEST_FAIL_LOCK_REPLACE": "1"}, expect=1
    )

    output = " ".join((result.stdout + result.stderr).split())
    assert "Uninstall incomplete: apm.lock.yaml was not updated" in output, output
    assert "Uninstall complete" not in output, output
    assert "personal file" not in output, output
    assert env.manifest_path.read_bytes() == manifest, output
    assert env.lock_path.read_bytes() == lock, output
    assert env.state(env.default) == ({"demo"}, {"demo"})


def test_profile_uninstall_does_not_redeploy_retained_package(tmp_path: Path) -> None:
    """A mixed request removes a B-only package and keeps a shared one out of B."""
    env = _ProfileSkills(tmp_path, "home")
    shared = env.package("shared-skills", "shared")
    only_b = env.package("b-only-skills", "only")
    env.run("install", env.default, shared)
    env.run("install", env.profile_b, shared)
    env.run("install", env.profile_b, only_b)

    env.run("uninstall", env.profile_b, shared, only_b)
    assert env.state(env.profile_b) == (set(), set())
    assert env.state(env.default) == ({"shared"}, {"shared"})
    assert len(_declared(env.manifest_path)) == 1


def test_relative_codex_home_does_not_block_claude_global_lifecycle(tmp_path: Path) -> None:
    """A relative CODEX_HOME fails Codex writes only, not Claude-only global commands (#3483)."""
    env = _ProfileSkills(tmp_path, "home")
    package = env.package("codex-home-isolation", "demo")
    subprocess_env = {**env.isolated.subprocess_env(), "CODEX_HOME": "relative/codex"}

    def run(*args: str) -> CommandResult:
        return env.runner.run(
            args, scenario_id="relative-codex-home", cwd=env.cwd, env=subprocess_env
        )

    installed = run("install", "--global", str(package), "--target", "claude", "--no-policy")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert env.state(env.default) == ({"demo"}, {"demo"})

    codex = run("install", "--global", str(package), "--target", "codex", "--no-policy")
    assert codex.returncode != 0
    output = " ".join((codex.stdout + codex.stderr).split())
    assert "CODEX_HOME is set to a non-absolute path" in output
    assert not (env.cwd / "relative").exists()
    assert not (env.isolated.home / ".codex").exists()

    removed = run("uninstall", "--global", str(package))
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert env.state(env.default) == (set(), set())
    assert _declared(env.manifest_path) == []


def _deployment_rows(lock_path: Path) -> list[dict[str, Any]]:
    """Return the canonical deployment rows of a lockfile."""
    return list((load_yaml(lock_path) or {}).get("deployments") or [])


def _row_forms(lock_path: Path) -> set[tuple[str, str, str, str]]:
    """Return ``(kind, scope, target, value)`` for each deployment row."""
    return {
        (row["kind"], row["scope"], row["target"], row["value"])
        for row in _deployment_rows(lock_path)
    }


def _files(root: Path) -> set[str]:
    """Return every file under *root*, relative to it."""
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("location", ["home", "outside-home"])
def test_user_lockfile_rows_record_user_scope(tmp_path: Path, location: str) -> None:
    """User-lockfile rows record scope user and values relative to their kind (#4248).

    A profile root inside HOME records project-relative values from the user
    deploy root; a root outside HOME records target-relative values under that
    root. A lock still carrying project-scope rows with absolute values reads
    without drift, its next write records this form, and uninstall then
    removes exactly the deployed files.
    """
    env = _ProfileSkills(tmp_path, location)
    demo = env.package("profile-skills", "demo")
    extra = env.package("extra-skills", "extra")
    env.run("install", env.profile_b, demo)

    def expected(*skills: str) -> set[tuple[str, str, str, str]]:
        """Return the row forms of *skills* deployed to profile B."""
        prefix, kind = ("profiles/b/", "project-relative")
        if location != "home":
            prefix, kind = ("", "target-relative")
        return {
            (kind, "user", "claude", f"{prefix}skills/{skill}{leaf}")
            for skill in skills
            for leaf in ("", "/SKILL.md")
        }

    assert _row_forms(env.lock_path) == expected("demo")
    assert _files(env.profile_b) == {"skills/demo/SKILL.md"}

    lock = load_yaml(env.lock_path)
    root = env.profile_b.resolve()
    for row in lock["deployments"]:
        if row["kind"] == "target-relative":
            row["kind"] = "project-relative"
            row["value"] = f"{root.as_posix()}/{row['value']}"
        row["scope"] = "project"
    dump_yaml(lock, env.lock_path)
    earlier = env.lock_path.read_bytes()

    env.run("install", env.profile_b, demo)
    assert env.lock_path.read_bytes() == earlier
    assert _files(env.profile_b) == {"skills/demo/SKILL.md"}

    env.run("install", env.profile_b, extra)
    assert _row_forms(env.lock_path) == expected("demo", "extra")
    assert _files(env.profile_b) == {"skills/demo/SKILL.md", "skills/extra/SKILL.md"}

    env.run("uninstall", env.profile_b, demo, extra)
    assert _files(env.profile_b) == set()
    assert is_empty_lock(env.lock_path)
    assert _declared(env.manifest_path) == []


@pytest.mark.skipif(os.name == "nt", reason="-g follows no user link on Windows (#5578)")
@pytest.mark.parametrize("owner", ["user", "foreign"])
def test_install_g_writes_a_skill_through_a_skills_link_only_the_user_owns(
    tmp_path: Path, owner: str
) -> None:
    """R193 / R104b (#5578): ~/.claude/skills linked to another directory.

    A skill copy is a seam write like a rule: through a link the user owns it lands
    in the destination (the link stays); behind a link another user owns the
    install fails BEFORE any byte, so the destination stays byte-identical.
    """
    import os

    env = _ProfileSkills(tmp_path, "home")
    package = env.package("linked-skills", "demo")
    env.default.mkdir(parents=True, exist_ok=True)
    destination = env.isolated.root / "dotfiles-skills"
    destination.mkdir()
    (destination / "mine").mkdir()
    (destination / "mine" / "SKILL.md").write_text("mine\n", encoding="utf-8")
    link = env.default / "skills"
    link.symlink_to(destination, target_is_directory=True)
    extra = {}
    if owner == "foreign":
        extra["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(
            dict.fromkeys(str(p) for p in (link, destination, destination.resolve()))
        )
    before = {
        p.relative_to(destination).as_posix(): p.read_bytes()
        for p in destination.rglob("*")
        if p.is_file()
    }

    result = env.runner.run(
        ("install", "--global", str(package), "--target", "claude", "--no-policy"),
        scenario_id="claude-skills-link",
        cwd=env.cwd,
        env={**env.isolated.subprocess_env(), "CLAUDE_CONFIG_DIR": "", **extra},
    )

    after = {
        p.relative_to(destination).as_posix(): p.read_bytes()
        for p in destination.rglob("*")
        if p.is_file()
    }
    assert link.is_symlink() and os.readlink(link) == str(destination)
    if owner == "foreign":
        assert result.returncode != 0, result.stdout + result.stderr
        assert after == before
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert any(name.startswith("demo/") for name in after), sorted(after)
        assert after["mine/SKILL.md"] == b"mine\n"


def test_profile_uninstall_never_refuses_over_a_preserved_profiles_edited_script(
    tmp_path: Path,
) -> None:
    """#5602 review: an edited hook script the selected-profile uninstall KEEPS is no refusal.

    The R94b preflight judges only files this uninstall removes; the default
    profile's edited script stays as the user left it.
    """
    env = _ProfileSkills(tmp_path, "home")
    package = env.factory.create("profile-hooks", targets=("claude",))
    hooks = package.root / ".apm" / "hooks"
    (hooks / "scripts").mkdir(parents=True)
    command = {"type": "command", "command": "bash ./scripts/x.sh"}
    (hooks / "gate.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [command]}]}}),
        encoding="utf-8",
    )
    (hooks / "scripts" / "x.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    manifest = load_yaml(env.manifest_path)
    manifest["executables"] = {"allow": {str(package.root): {"hooks": True}}}
    dump_yaml(manifest, env.manifest_path)
    env.run("install", env.default, package.root)
    env.run("install", env.profile_b, package.root)
    deployed = sorted(env.default.rglob("x.sh"))
    assert len(deployed) == 1, sorted(
        p.relative_to(env.default).as_posix() for p in env.default.rglob("*")
    )
    (kept,) = deployed
    edited = kept.read_bytes() + b"echo mine\n"
    kept.write_bytes(edited)

    env.run("uninstall", env.profile_b, package.root)

    assert kept.read_bytes() == edited
    assert not list(env.profile_b.rglob("x.sh"))
