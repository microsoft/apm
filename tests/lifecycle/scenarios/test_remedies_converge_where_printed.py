"""A printed remedy converges where it is printed: under CI and from a worker thread.

#7394: a truthy ``CI`` makes a plain ``apm install`` frozen (req-lk-018), so every
install remedy printed there names ``--no-frozen``. ``apm approve``'s follow-up (one
package or ``--all``) and a frozen refusal's remedies, run as printed, reach a state
the next CI install accepts. Without ``CI`` the printed install is unchanged.

#7400: a ``-g`` remedy rendered inside the resolver's worker threads (a parallel
download) names the ``-g`` command, and run as printed from HOME it converges.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import identity, serve_repository
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.builder import WORLD_COLUMNS
from tests.lifecycle.world.contract import World
from tests.lifecycle.world.packages import MCP_SERVER
from tests.lifecycle.world.scopes import use_ado_pat
from tests.lifecycle.world.services import ADO_HOST, ORG
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.artifact_snapshot import ArtifactSnapshot, ArtifactSnapshotSet
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.printed_remedy_converges", "P-INV-I8"),
]

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_APPROVED = re.compile(r"Run '(apm install[^']*)' to deploy the approved executables")
_QUOTED = re.compile(r"'(apm [^']*)'")
_HOOKY = (
    "---\nname: hooky\ndescription: d\nhooks:\n  PreToolUse:\n    - matcher: Bash\n"
    "      hooks:\n        - type: command\n          command: echo hi\n---\nbody\n"
)
_AGENT_PLUGIN = {
    "plugin.json": (
        '{"$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",'
        ' "name": "hooky", "version": "1.0.0", "description": "d"}'
    ),
    "mcp.json": (
        '{"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",'
        ' "mcpServers": {"s": {"type": "stdio", "command": "printf"}}}'
    ),
}


@pytest.mark.parametrize("flags", [("--yes",), ()], ids=["yes", "no-prompt"])
def test_deps_clean_prints_a_remedy_that_removes_only_the_link(
    lifecycle_world: World, flags: tuple[str, ...]
) -> None:
    """The printed remedy clears a refusal without changing the external directory."""
    world = lifecycle_world
    target = world.root / "caf\u00e9 store"
    target.mkdir()
    (target / "keep.bin").write_bytes(b"keep\x00\xff")
    roots = {"project": world.project, "external": target}
    unlinked = ArtifactSnapshotSet.capture(roots)
    modules = world.project / "apm_modules"
    pointer = os.path.relpath(target, modules.parent)
    try:
        modules.symlink_to(pointer, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("creating a symlink needs privileges on Windows")
    linked = ArtifactSnapshotSet.capture(roots)

    refused = driver.run(world, ("deps", "clean", *flags))

    assert ArtifactSnapshotSet.capture(roots) == linked
    assert refused.returncode == 1, _output(refused)
    assert refused.stderr.isascii() and refused.stdout.isascii()
    # The remedy goes to stderr with its refusal (#7899).
    assert refused.stdout == "", _output(refused)
    refusal, hint = refused.stderr.splitlines()
    assert refusal == f"[x] apm_modules is a link to {pointer!a}."
    match = re.fullmatch(r"\[i\] Run '([^']+)' to remove only the link\.", hint)
    assert match, hint
    command = match[1]
    removed = subprocess.run(
        command if os.name == "nt" else shlex.split(command),
        cwd=world.project,
        env=world.env,
        capture_output=True,
        timeout=10,
        check=True,
    )
    assert removed.stdout.isascii() and removed.stderr.isascii()
    assert ArtifactSnapshotSet.capture(roots) == unlinked

    cleaned = driver.run(world, ("deps", "clean", "--yes"))

    assert cleaned.returncode == 0, _output(cleaned)
    assert cleaned.stdout.isascii() and cleaned.stderr.isascii()
    assert ArtifactSnapshotSet.capture(roots) == unlinked


def test_deps_clean_still_removes_a_real_directory(lifecycle_world: World) -> None:
    """The normal clean removes its package directory and nothing else."""
    project = lifecycle_world.project
    before = ArtifactSnapshot.capture(project)
    package = project / "apm_modules" / "testorg" / "testrepo"
    package.mkdir(parents=True)
    (package / "apm.yml").write_text("name: testrepo\nversion: 1.0.0\n", encoding="ascii")

    cleaned = driver.run(lifecycle_world, ("deps", "clean", "--yes"))

    assert cleaned.returncode == 0, _output(cleaned)
    assert cleaned.stdout.isascii() and cleaned.stderr.isascii()
    assert ArtifactSnapshot.capture(project) == before


def _output(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _root(world: World, scope: str) -> Path:
    return world.apm_home if scope == "user" else world.project


def _declare(world: World, scope: str, *names: str) -> None:
    """Declare git packages *names* in the scope's apm.yml without installing them."""
    manifest = _root(world, scope) / "apm.yml"
    if manifest.is_file():
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    else:
        project = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
        data = {"name": "user", "version": "1.0.0", "targets": project.get("targets")}
        manifest.parent.mkdir(parents=True, exist_ok=True)
    data.setdefault("dependencies", {})["apm"] = [world.packages[n].spec for n in names]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _run_verbatim(world: World, line: str, scope: str):
    """Run a printed command exactly as printed, from the scope's working directory
    (outside the driver, which would add its own scope flag)."""
    args = shlex.split(line)
    assert args[0] == "apm", line
    if scope == "user":
        driver.seed_world_homes(world)
    runner = ApmLifecycleRunner(driver.driver_command(), timeout_seconds=driver.TIMEOUT_SECONDS)
    return runner.run(
        tuple(args[1:]),
        cwd=driver.command_cwd(world, scope),
        env=driver.driver_env(world.env),
        scenario_id="lifecycle-printed-hint",
    )


def _surfaces(world: World, scope: str) -> set[str]:
    """The config files under the scope's root that wire p-exec's MCP server or hook."""
    root = world.home if scope == "user" else world.project
    found = set()
    for path in root.rglob("*"):
        rel = path.relative_to(root).as_posix()
        # APM's own records (manifest grants, lockfile, state) are not wiring.
        if not path.is_file() or rel.endswith(("apm.yml", "apm.lock.yaml")):
            continue
        if "apm_modules" in rel or rel.startswith(".apm/"):
            continue
        if path.suffix not in (".json", ".toml", ".yaml", ".yml"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if MCP_SERVER in text or "echo p-exec" in text:
            found.add(rel)
    return found


def _tree(world: World, scope: str) -> dict[str, bytes]:
    root = world.home if scope == "user" else world.project
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink() and ".git/" not in f"{path}/"
    }


def _parked(world: World, scope: str, *, ci: bool) -> str:
    """Install p-exec at *scope* under org policy: its executables park until approved."""
    use_policy(world, "exec-gate-on")  # a real org policy whose executables gate is on
    if ci:
        world.env["CI"] = "1"
    _declare(world, scope, "p-exec:git")
    installed = driver.run(world, ["install"], scope=scope)
    assert installed.returncode == 0, _output(installed)
    assert (_root(world, scope) / "apm.lock.yaml").is_file(), _output(installed)
    return _output(installed)


@pytest.mark.parametrize("columns", [40, 200])
def test_mcp_hints_keep_their_commands_on_one_line(lifecycle_world: World, columns: int) -> None:
    """#7781: every ``apm mcp`` command hint stays copyable at any width."""
    world = lifecycle_world
    # TTY_COMPATIBLE makes Rich treat the captured output as a terminal, so
    # COLUMNS is the width a user in that terminal would get.
    world.env.update(TTY_COMPATIBLE="1", COLUMNS=str(columns))

    listed = driver.run(world, ["mcp", "list"])
    searched = driver.run(world, ["mcp", "search", "github"])
    missing = driver.run(world, ["mcp", "show", "missing-server"])

    assert listed.returncode == 0, _output(listed)
    assert searched.returncode == 0, _output(searched)
    assert missing.returncode == 1, _output(missing)
    for result in (listed, searched, missing):
        assert result.stdout.isascii() and result.stderr.isascii(), _output(result)
    assert (
        " Use apm mcp show <name> for detailed information"
        in _ANSI.sub("", listed.stdout).splitlines()
    )
    assert (
        "   Use apm mcp search <query> to find specific servers"
        in _ANSI.sub("", listed.stdout).splitlines()
    )
    assert (
        " Use apm mcp show <name> for detailed information"
        in _ANSI.sub("", searched.stdout).splitlines()
    )
    assert (
        " Use apm mcp search <query> to find available servers"
        in _ANSI.sub("", missing.stdout).splitlines()
    )

    shown = _run_verbatim(world, "apm mcp show p-registry", "project")
    assert shown.returncode == 0, _output(shown)
    assert "MCP Server Details" in _output(shown), _output(shown)
    found = _run_verbatim(world, "apm mcp search github", "project")
    assert found.returncode == 0, _output(found)
    assert "MCP Registry Search" in _output(found), _output(found)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_approve_without_the_lockfile_prints_steps_that_reach_approval(
    lifecycle_world: World, scope: str
) -> None:
    """With apm.lock.yaml deleted after a parked install, every step APM prints, run as
    printed, leads to the approved and deployed executables, and no approve view says
    everything is approved. Red on main 791e116e: approve names `--pending`, and
    `--pending` says all packages are approved (#7756)."""
    world = lifecycle_world
    output = _parked(world, scope, ci=False)
    approve = f"apm approve {'-g ' if scope == 'user' else ''}{identity(world, 'p-exec:git')}"
    assert approve in output, output
    manifest = _root(world, scope) / "apm.yml"
    before = manifest.read_bytes()
    install = "apm install -g" if scope == "user" else "apm install"
    (_root(world, scope) / "apm.lock.yaml").unlink()

    views = [f"apm approve {view}" for view in ("--pending", "--all")]
    if scope == "user":
        views = [f"{view} {flag}" for view in views for flag in ("-g", "--user")]
    for view in views:
        result = _run_verbatim(world, view, scope)
        shown = _output(result)
        assert result.returncode == (1 if "--all" in view else 0), shown
        assert "approved." not in shown, shown
        assert _QUOTED.findall(shown) == [install], shown
    refused = _run_verbatim(world, approve, scope)
    assert refused.returncode == 1, _output(refused)
    assert _QUOTED.findall(_output(refused)) == [install], _output(refused)
    assert manifest.read_bytes() == before, "a grant was written without the lockfile"

    reinstalled = _run_verbatim(world, install, scope)
    assert reinstalled.returncode == 0, _output(reinstalled)
    assert _surfaces(world, scope) == set(), "parked until approved"
    assert approve in _output(reinstalled), _output(reinstalled)
    approved = _run_verbatim(world, approve, scope)
    assert approved.returncode == 0, _output(approved)
    assert _APPROVED.findall(_output(approved)) == [install], _output(approved)
    deployed = _run_verbatim(world, install, scope)
    assert deployed.returncode == 0, _output(deployed)
    assert _surfaces(world, scope), _output(deployed)


@pytest.mark.parametrize(
    ("package", "files"),
    [
        ("acme/hooky", {"SKILL.md": _HOOKY}),
        ("acme/.apm/skills/hooky", {"skills/hooky/SKILL.md": _HOOKY}),
        ("acme/.claude-plugin", _AGENT_PLUGIN),
        ("acme/tools/skills/hooky", {"skills/hooky/SKILL.md": _HOOKY}),
        (f"{ADO_HOST}/acme/{ORG}/hooky", {"SKILL.md": _HOOKY}),
    ],
    ids=[
        "repo",
        "nested-in-repo-named-dot-apm",
        "repo-named-claude-plugin",
        "nested-in-plain-repo",
        "ado-org-project-repo",
    ],
)
@pytest.mark.parametrize("scope", ["project", "user"])
def test_approve_all_without_the_lockfile_never_grants_the_owner_folder(
    lifecycle_world: World, scope: str, package: str, files: dict[str, str]
) -> None:
    """Without apm.lock.yaml, ``--all`` writes nothing and exits 1 for a package below
    ``apm_modules/acme``, and its printed install followed by ``--all`` grants that
    package, never ``acme``. Red on main 007144dd: ``--all`` grants ``acme`` (#7800)."""
    world = lifecycle_world
    use_policy(world, "exec-gate-on")
    tree = world.root / "authored-hooky"
    for name, text in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text, encoding="ascii")
    repos = LocalGitRepositoryFactory(world.root / "hooky-repos", env=world.env)
    repository = repos.create("hooky", source_tree=tree)
    repos.commit(repository, message="hooky")
    parts = package.split("/")
    ado = parts[0] == ADO_HOST  # dev.azure.com/<org>/<project>/<repo>, served as org/repo
    serve_repository(
        world, f"{parts[1]}/{parts[3]}" if ado else "/".join(parts[:2]), repository.origin
    )
    if ado:
        use_ado_pat(world)
    installed_path = "/".join(parts[1:]) if ado else package
    _declare(world, scope, "p-exec:git")
    manifest = _root(world, scope) / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [package]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    flag = " -g" if scope == "user" else ""
    install, approve_all = f"apm install{flag}", f"apm approve --all{flag}"
    installed = _run_verbatim(world, install, scope)
    assert installed.returncode == 0, _output(installed)
    assert (_root(world, scope) / "apm_modules" / installed_path).is_dir(), _output(installed)
    before = manifest.read_bytes()
    (_root(world, scope) / "apm.lock.yaml").unlink()

    refused = _run_verbatim(world, approve_all, scope)
    assert refused.returncode == 1, _output(refused)
    assert _QUOTED.findall(_output(refused)) == [install], _output(refused)
    assert manifest.read_bytes() == before, _output(refused)

    reinstalled = _run_verbatim(world, install, scope)
    assert reinstalled.returncode == 0, _output(reinstalled)
    approved = _run_verbatim(world, approve_all, scope)
    assert approved.returncode == 0, _output(approved)
    allowed = yaml.safe_load(manifest.read_text(encoding="utf-8"))["executables"]["allow"]
    assert [key.split("#", 1)[0] for key in allowed] == [package], allowed


def _serve_authored(world: World, slug: str, files: dict[str, str]) -> None:
    """Serve a repository holding *files* as ``https://github.com/<slug>``."""
    tree = world.root / f"authored-{slug.replace('/', '-')}"
    for name, text in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text, encoding="ascii")
    repos = LocalGitRepositoryFactory(world.root / "authored-repos", env=world.env)
    repository = repos.create(slug.replace("/", "-"), source_tree=tree)
    repos.commit(repository, message=slug)
    serve_repository(world, slug, repository.origin)


def _declare_entries(world: World, *entries: object) -> Path:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.setdefault("dependencies", {})["apm"] = list(entries)
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return manifest


def test_approve_without_the_lockfile_names_a_package_installed_under_a_dot_alias(
    lifecycle_world: World,
) -> None:
    """A valid ``alias: .hooky`` installs into ``apm_modules/.hooky``. With apm.lock.yaml
    deleted, ``--pending`` lists it as unread and ``--all`` refuses with the install
    step, writing nothing; never "all approved" (review thread 5045124458). Red on
    7086a06f: the dot folder is skipped, so both views report everything approved."""
    world = lifecycle_world
    use_policy(world, "exec-gate-on")
    _serve_authored(world, "acme/hooky", {"SKILL.md": _HOOKY})
    manifest = _declare_entries(world, {"git": "acme/hooky", "alias": ".hooky"})
    installed = _run_verbatim(world, "apm install", "project")
    assert installed.returncode == 0, _output(installed)
    assert (world.project / "apm_modules" / ".hooky").is_dir(), _output(installed)
    before = manifest.read_bytes()
    (world.project / "apm.lock.yaml").unlink()

    pending = _run_verbatim(world, "apm approve --pending", "project")
    refused = _run_verbatim(world, "apm approve --all", "project")

    assert pending.returncode == 0, _output(pending)
    assert refused.returncode == 1, _output(refused)
    for result in (pending, refused):
        shown = _output(result)
        assert ".hooky" in shown and "approved." not in shown, shown
        assert _QUOTED.findall(shown) == ["apm install"], shown
    assert manifest.read_bytes() == before, _output(refused)


def test_approve_without_the_lockfile_ignores_a_dot_folder_without_executables(
    lifecycle_world: World,
) -> None:
    """Control for 5045124458: a dot folder under apm_modules that holds no executables
    (a cache) is not listed, and ``--all`` exits 0 writing nothing (green before and
    after the fix)."""
    world = lifecycle_world
    use_policy(world, "exec-gate-on")
    _serve_authored(
        world, "acme/plain", {"SKILL.md": "---\nname: plain\ndescription: d\n---\nbody\n"}
    )
    manifest = _declare_entries(world, "acme/plain")
    installed = _run_verbatim(world, "apm install", "project")
    assert installed.returncode == 0, _output(installed)
    cache = world.project / "apm_modules" / ".cache"
    cache.mkdir()
    (cache / "state.json").write_text("{}\n", encoding="ascii")
    before = manifest.read_bytes()
    (world.project / "apm.lock.yaml").unlink()

    pending = _run_verbatim(world, "apm approve --pending", "project")
    approved = _run_verbatim(world, "apm approve --all", "project")

    for result in (pending, approved):
        assert result.returncode == 0, _output(result)
        assert ".cache" not in _output(result), _output(result)
    assert manifest.read_bytes() == before, _output(approved)


_SKILLS_ONLY = {"skills/s/SKILL.md": _HOOKY}
_PLAIN_SKILL = "---\nname: plain\ndescription: d\n---\nbody\n"


def _layout(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="ascii")
    return root


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX folder layouts")
@pytest.mark.parametrize(
    ("where", "files", "listed"),
    [
        ("acme/kit", _SKILLS_ONLY, "acme/kit"),
        ("hooky", {"SKILL.md": _HOOKY}, "hooky"),
        ("flat/inner", _SKILLS_ONLY, "flat/inner"),
    ],
    ids=["skills-only-repo", "top-level-package", "nested-in-known-package"],
)
def test_approve_without_the_lockfile_names_a_folder_the_scan_does_not_read(
    lifecycle_world: World, where: str, files: dict[str, str], listed: str
) -> None:
    """Review thread 5045549785: with apm.lock.yaml deleted, a folder in apm_modules
    the scan does not read as a package is named with "cannot be checked without
    apm.lock.yaml", ``--all`` refuses with the install step and writes nothing; the
    install run as printed then lets ``--all`` finish. Red on 08ea75f2: the folder is
    skipped, so ``--all`` reports nothing pending or grants it unread."""
    world = lifecycle_world
    use_policy(world, "exec-gate-on")
    _serve_authored(world, "acme/plain", {"SKILL.md": _PLAIN_SKILL})
    manifest = _declare_entries(world, "acme/plain")
    installed = _run_verbatim(world, "apm install", "project")
    assert installed.returncode == 0, _output(installed)
    modules = world.project / "apm_modules"
    if where.startswith("flat/"):
        _layout(modules / "flat", {"SKILL.md": _PLAIN_SKILL})
    source = _layout(world.root / f"layout-{where.replace('/', '-')}", files)
    (modules / where).symlink_to(source, target_is_directory=True)
    before = manifest.read_bytes()
    (world.project / "apm.lock.yaml").unlink()

    refused = _run_verbatim(world, "apm approve --all", "project")

    shown = _output(refused)
    assert refused.returncode == 1, shown
    assert f"{listed}: cannot be checked without apm.lock.yaml" in shown, shown
    printed = _QUOTED.findall(shown)
    assert printed == ["apm install"], shown
    assert manifest.read_bytes() == before, shown
    ran = _run_verbatim(world, printed[0], "project")
    assert ran.returncode == 0, _output(ran)
    finished = _run_verbatim(world, "apm approve --all", "project")
    assert finished.returncode == 0, _output(finished)


def test_approve_without_the_lockfile_still_approves_a_known_package(
    lifecycle_world: World,
) -> None:
    """Control for 5045549785: a flat package written in place (nothing for the scan to
    skip) is still read and approved by ``--all`` without the lockfile (green on
    08ea75f2 and after the fix)."""
    world = lifecycle_world
    use_policy(world, "exec-gate-on")
    _serve_authored(world, "acme/plain", {"SKILL.md": _PLAIN_SKILL})
    manifest = _declare_entries(world, "acme/plain")
    installed = _run_verbatim(world, "apm install", "project")
    assert installed.returncode == 0, _output(installed)
    _layout(world.project / "apm_modules" / "flat", {"SKILL.md": _HOOKY})
    (world.project / "apm.lock.yaml").unlink()

    approved = _run_verbatim(world, "apm approve --all", "project")

    assert approved.returncode == 0, _output(approved)
    assert "cannot be checked" not in _output(approved), _output(approved)
    allowed = yaml.safe_load(manifest.read_text(encoding="utf-8"))["executables"]["allow"]
    assert [key.split("#", 1)[0] for key in allowed] == ["flat"], allowed


def test_approve_without_the_lockfile_names_a_package_installed_under_alias_local(
    lifecycle_world: World,
) -> None:
    """Review thread 5046359719: ``alias: _local`` installs a package whose root holds a
    SKILL.md hook into ``apm_modules/_local`` itself. With apm.lock.yaml deleted,
    ``--pending`` and ``--all`` name ``_local`` with "cannot be checked without
    apm.lock.yaml" and ``--all`` refuses with the install step, writing nothing; the
    install run as printed lets ``--all`` finish. Red on 50e0dd1f: both report
    everything approved."""
    world = lifecycle_world
    use_policy(world, "exec-gate-on")
    _serve_authored(world, "acme/hooky", {"SKILL.md": _HOOKY})
    manifest = _declare_entries(world, {"git": "acme/hooky", "alias": "_local"})
    installed = _run_verbatim(world, "apm install", "project")
    assert installed.returncode == 0, _output(installed)
    assert (world.project / "apm_modules" / "_local" / "SKILL.md").is_file(), _output(installed)
    before = manifest.read_bytes()
    (world.project / "apm.lock.yaml").unlink()

    pending = _run_verbatim(world, "apm approve --pending", "project")
    refused = _run_verbatim(world, "apm approve --all", "project")

    assert pending.returncode == 0, _output(pending)
    assert refused.returncode == 1, _output(refused)
    for result in (pending, refused):
        shown = _output(result)
        assert "_local: cannot be checked without apm.lock.yaml" in shown, shown
        assert "approved." not in shown and _QUOTED.findall(shown) == ["apm install"], shown
    assert manifest.read_bytes() == before, _output(refused)
    ran = _run_verbatim(world, "apm install", "project")
    assert ran.returncode == 0, _output(ran)
    assert _run_verbatim(world, "apm approve --all", "project").returncode == 0


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX folder layouts")
def test_approve_without_the_lockfile_names_a_local_folder_the_scan_does_not_read(
    lifecycle_world: World,
) -> None:
    """Review thread 5046359719: an ``apm_modules/_local`` the scan does not read as the
    folder of path dependencies is named with "cannot be checked without apm.lock.yaml"
    and ``--all`` refuses with the install step, writing nothing. Red on 50e0dd1f: its
    packages are granted unread."""
    world = lifecycle_world
    use_policy(world, "exec-gate-on")
    _serve_authored(world, "acme/plain", {"SKILL.md": _PLAIN_SKILL})
    manifest = _declare_entries(world, "acme/plain")
    installed = _run_verbatim(world, "apm install", "project")
    assert installed.returncode == 0, _output(installed)
    source = _layout(world.root / "layout-local", {"hooky/SKILL.md": _HOOKY})
    (world.project / "apm_modules" / "_local").symlink_to(source, target_is_directory=True)
    before = manifest.read_bytes()
    (world.project / "apm.lock.yaml").unlink()

    refused = _run_verbatim(world, "apm approve --all", "project")

    shown = _output(refused)
    assert refused.returncode == 1, shown
    assert "_local: cannot be checked without apm.lock.yaml" in shown, shown
    assert _QUOTED.findall(shown) == ["apm install"], shown
    assert manifest.read_bytes() == before, shown


def test_approve_without_the_lockfile_still_approves_a_local_path_package(
    lifecycle_world: World,
) -> None:
    """Control for 5046359719: a path dependency installs into ``apm_modules/_local/<name>``;
    without the lockfile ``--all`` still reads and approves it (green on 50e0dd1f and
    after the fix)."""
    world = lifecycle_world
    use_policy(world, "exec-gate-on")
    _layout(world.project / "pkgs" / "hooky", {"apm.yml": "name: hooky\nversion: 1.0.0\n"})
    _layout(world.project / "pkgs" / "hooky", {"SKILL.md": _HOOKY})
    manifest = _declare_entries(world, "./pkgs/hooky")
    installed = _run_verbatim(world, "apm install", "project")
    assert installed.returncode == 0, _output(installed)
    assert (world.project / "apm_modules" / "_local" / "hooky").is_dir(), _output(installed)
    (world.project / "apm.lock.yaml").unlink()

    approved = _run_verbatim(world, "apm approve --all", "project")

    assert approved.returncode == 0, _output(approved)
    assert "cannot be checked" not in _output(approved), _output(approved)
    allowed = yaml.safe_load(manifest.read_text(encoding="utf-8"))["executables"]["allow"]
    assert len(allowed) == 1, allowed


_LEGACY_GRANT = "acme/old:\n  hooks: true\n"


def _user_store(world: World) -> tuple[Path, Path]:
    """The personal store's legacy ``approvals.yml`` and its ``config.json``."""
    return world.apm_home / "approvals.yml", world.apm_home / "config.json"


def test_a_refused_deny_user_leaves_the_personal_store_byte_same(lifecycle_world: World) -> None:
    """With apm.lock.yaml deleted, ``apm deny --user`` refuses with the install step and
    leaves the legacy approvals.yml and config.json byte-same: nothing is migrated on a
    refusal (review thread 5045124544). Red on 7086a06f: deny loads the store with
    migration on, so approvals.yml is folded into config.json and deleted first."""
    world = lifecycle_world
    _parked(world, "project", ci=False)
    legacy, config = _user_store(world)
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(_LEGACY_GRANT, encoding="ascii")
    before = {path: path.read_bytes() for path in (legacy, config) if path.exists()}
    (world.project / "apm.lock.yaml").unlink()

    refused = _run_verbatim(world, f"apm deny --user {identity(world, 'p-exec:git')}", "project")

    assert refused.returncode == 1, _output(refused)
    assert _QUOTED.findall(_output(refused)) == ["apm install"], _output(refused)
    after = {path: path.read_bytes() for path in (legacy, config) if path.exists()}
    assert after == before, _output(refused)


def test_a_successful_deny_user_still_retires_the_legacy_store(lifecycle_world: World) -> None:
    """Control for 5045124544: with the lockfile in place ``apm deny --user`` succeeds,
    folds the legacy approvals.yml into config.json beside the new deny, and retires
    the legacy file (green before and after the fix)."""
    world = lifecycle_world
    _parked(world, "project", ci=False)
    legacy, config = _user_store(world)
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(_LEGACY_GRANT, encoding="ascii")
    package = identity(world, "p-exec:git")

    denied = _run_verbatim(world, f"apm deny --user {package}", "project")

    assert denied.returncode == 0, _output(denied)
    assert not legacy.exists(), _output(denied)
    store = json.loads(config.read_text(encoding="utf-8"))["executables"]
    assert store["allow"].get("acme/old") == {"hooks": True}, store
    assert any(key.split("#", 1)[0] == package for key in store["deny"]), store


@pytest.mark.parametrize("ci", [True, False], ids=["ci", "no-ci"])
@pytest.mark.parametrize("which", ["package", "all"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_approve_prints_the_install_that_converges_in_its_environment(
    lifecycle_world: World, scope: str, which: str, ci: bool
) -> None:
    """Under CI approve's follow-up is the scoped `apm install --no-frozen`; run as
    printed it deploys, and the next CI install passes with nothing to do. Without CI
    the follow-up is the plain scoped install, as before. Red on main 6f0a7b47 under
    CI: the follow-up is `apm install`, which CI runs frozen and refuses."""
    world = lifecycle_world
    _parked(world, scope, ci=ci)
    target = ["--all"] if which == "all" else [identity(world, "p-exec:git")]

    approved = driver.run(world, ["approve", *target], scope=scope)

    output = _output(approved)
    assert approved.returncode == 0, output
    assert _surfaces(world, scope) == set(), "parked until the printed install runs"
    install = "apm install -g" if scope == "user" else "apm install"
    expected = f"{install} --no-frozen" if ci else install
    assert _APPROVED.findall(output) == [expected], output
    ran = _run_verbatim(world, expected, scope)
    assert ran.returncode == 0, _output(ran)
    assert _surfaces(world, scope), _output(ran)  # the approved executables are wired
    # The next install (frozen under CI) has nothing to do: no byte changes, no warnings.
    before = _tree(world, scope)
    again = driver.run(world, ["install"], scope=scope)
    rerun = _output(again)
    assert again.returncode == 0, rerun
    # Silent: no error, no remedy to run, and the only warnings are the org policy's own.
    assert "[x]" not in rerun and "run '" not in rerun.lower(), rerun
    warnings = re.findall(r"\[!\] ([^\[]*)", rerun)
    assert all("policy" in warning.lower() for warning in warnings), warnings
    assert "up to date" in rerun or "verified against apm.lock.yaml" in rerun, rerun
    assert _tree(world, scope) == before


@pytest.mark.parametrize(
    ("drifted", "ci"),
    [
        pytest.param(False, False, id="verified"),
        pytest.param(True, False, id="drifted"),
        pytest.param(True, True, id="drifted-ci"),
    ],
)
def test_first_approval_hint_pins_the_other_package(
    lifecycle_world: World, drifted: bool, ci: bool
) -> None:
    """P-LAW-outcome.printed_remedy_converges: the first approval's advice pins p-exec."""
    world = lifecycle_world
    use_policy(world, "explicit-targets")
    package = identity(world, "p-exec:git")
    _declare(world, "project", "p-lsp:git", "p-exec:git")
    manifest_path = world.project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_bytes())
    del manifest["executables"]
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    installed = driver.run(world, "apm install")
    assert installed.returncode == 0, _output(installed)
    assert _surfaces(world, "project")
    hook = world.project / "apm_modules" / package / ".apm" / "hooks" / "session.json"
    original = hook.read_bytes()
    if drifted:
        hook.write_bytes(original.replace(b"echo p-exec", b"echo drifted"))
        assert hook.read_bytes() != original
    if ci:
        world.env["CI"] = "1"

    before = _tree(world, "project")
    first = driver.run(world, ["approve", identity(world, "p-lsp:git")])
    assert first.returncode == 0, _output(first)
    after_first = _tree(world, "project")
    assert after_first == {**before, "apm.yml": manifest_path.read_bytes()}
    (review,) = re.findall(r"^ +Review: (apm approve --pending)", first.stdout, re.MULTILINE)
    pending = driver.run(world, review)
    assert pending.returncode == 0, _output(pending)
    assert _tree(world, "project") == after_first

    (hint,) = re.findall(r"Approve them: (.+)", first.stdout)
    commands = _QUOTED.findall(hint) or [hint]
    for command in commands[:-1]:
        ran = driver.run(world, command)
        assert ran.returncode == 0, (command, _output(ran))
        assert not _surfaces(world, "project"), "refresh must not approve parked executables"
    before_hint_approval = _tree(world, "project")
    ran = driver.run(world, commands[-1])
    assert ran.returncode == 0, (commands[-1], _output(ran))
    assert _tree(world, "project") == {
        **before_hint_approval,
        "apm.yml": manifest_path.read_bytes(),
    }
    install = "apm install --no-frozen" if ci else "apm install"
    approve = f"apm approve {package}"
    assert commands == ([install, approve] if drifted else [approve])
    assert hook.read_bytes() == original
    manifest = yaml.safe_load(manifest_path.read_bytes())
    assert manifest["executables"]["allow"][package]["hooks"][".apm/hooks/session.json"]

    (deploy,) = _APPROVED.findall(_output(ran))
    deployed = driver.run(world, deploy)
    assert deployed.returncode == 0, _output(deployed)
    assert _surfaces(world, "project")
    converged = _tree(world, "project")
    for command in ("apm audit --ci", "apm install --frozen"):
        checked = driver.run(world, command)
        assert checked.returncode == 0, _output(checked)
        assert _tree(world, "project") == converged


def test_first_approval_hint_keeps_a_braced_local_path_as_data(
    lifecycle_world: World, tmp_path: Path
) -> None:
    """P-LAW-outcome.printed_remedy_converges: a parked local package at
    ./pkgs/{profile} beside a drifted p-exec does not break the first approval of
    p-lsp: it is saved and the restore hint names the braced path verbatim. Red on
    21e95868: rendering the hint raised (unbound placeholders) and nothing was saved."""
    world = lifecycle_world
    use_policy(world, "explicit-targets")
    braced = "./pkgs/{profile}"
    factory = LocalPackageFactory(tmp_path / "sources")
    local = factory.create("p-profile", version="1.0.0")
    entry = {"type": "command", "command": "echo p-profile"}
    factory.add_hook(local, "profile", {"hooks": {"SessionStart": [{"hooks": [entry]}]}})
    shutil.copytree(local.root, world.project / braced)
    package = identity(world, "p-exec:git")
    _declare(world, "project", "p-lsp:git", "p-exec:git")
    manifest_path = world.project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_bytes())
    del manifest["executables"]
    manifest["dependencies"]["apm"].append(braced)
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    installed = driver.run(world, "apm install")
    assert installed.returncode == 0, _output(installed)
    hook = world.project / "apm_modules" / package / ".apm" / "hooks" / "session.json"
    original = hook.read_bytes()
    hook.write_bytes(original.replace(b"echo p-exec", b"echo drifted"))

    before = _tree(world, "project")
    first = driver.run(world, ["approve", identity(world, "p-lsp:git")])
    assert first.returncode == 0, _output(first)
    assert _tree(world, "project") == {**before, "apm.yml": manifest_path.read_bytes()}
    allow = yaml.safe_load(manifest_path.read_bytes())["executables"]["allow"]
    assert set(allow) == {identity(world, "p-lsp:git")}
    # Quoted for the platform's shell, wrapped in the quote it does not hold (5047455834).
    windows = os.name == "nt"
    path_word = '"' + braced + '"' if windows else "'" + braced + "'"
    approve = f"apm approve {path_word} {package}"
    wrapped = "'" + approve + "'" if windows else '"' + approve + '"'
    (hint,) = re.findall(r"Approve them: (.+)", first.stdout)
    assert hint == (
        f"Run 'apm install' to restore the installed files from apm.lock.yaml, then run {wrapped}."
    )


@pytest.mark.parametrize("scope", ["project", "user"])
def test_every_remedy_of_a_ci_frozen_refusal_converges_as_printed(
    lifecycle_world: World, scope: str
) -> None:
    """Under CI the plain install after an approval is frozen and refused; every
    command the refusal prints, run as printed in order, converges, and the next CI
    install passes. A guard: it holds on main 6f0a7b47 too, and must keep holding now
    that every printed install takes its CI form."""
    world = lifecycle_world
    _parked(world, scope, ci=True)
    approved = driver.run(world, ["approve", identity(world, "p-exec:git")], scope=scope)
    assert approved.returncode == 0, _output(approved)

    refused = driver.run(world, ["install"], scope=scope)

    output = _output(refused)
    assert refused.returncode == 1, output
    advised = list(dict.fromkeys(_QUOTED.findall(output)))
    installs = [line for line in advised if line.startswith("apm install")]
    assert installs and all("--no-frozen" in shlex.split(line) for line in installs), advised
    for line in advised:
        ran = _run_verbatim(world, line, scope)
        assert ran.returncode == 0, (line, _output(ran))
    again = driver.run(world, ["install"], scope=scope)
    assert again.returncode == 0, _output(again)


def test_a_narrow_terminal_prints_the_approve_command_in_one_piece(
    lifecycle_world: World,
) -> None:
    """#7519: a command copied from a narrow terminal runs as printed."""
    world = lifecycle_world
    use_policy(world, "exec-gate-on")
    _declare(world, "project", "p-exec")
    # TTY_COMPATIBLE makes Rich treat the captured output as a terminal.
    world.env.update(TTY_COMPATIBLE="1", COLUMNS=str(WORLD_COLUMNS // 10))

    parked = driver.run(world, ["install"])

    assert parked.returncode == 0, parked.stdout
    assert _surfaces(world, "project") == set(), "parked until approved"
    assert "install completed without deploying them" not in parked.stdout, "prose still wraps"
    copied = re.search(r"Trust one: (apm approve .+?)  \|", parked.stdout)
    assert copied, parked.stdout
    assert f"Run '{copied[1]}' to approve its hooks" in parked.stdout, parked.stdout
    ran = _run_verbatim(world, copied[1], "project")
    assert ran.returncode == 0, _output(ran)
    installed = driver.run(world, ["install"])
    assert installed.returncode == 0, _output(installed)
    assert _surfaces(world, "project"), _output(installed)


# Run inside the CLI: right after p-skill's ref is admitted, its origin is force-pushed
# and the admitted commit pruned, as a rewrite between admission and fetch does (#5138).
_FORCE_PUSH_AFTER_ADMISSION = """
import subprocess
import apm_cli.cache.commit_reachability as admission

_BARE = {bare!r}
_record_tip = admission._record_tip
_done = []


def _git(*args):
    return subprocess.run(
        ("git", "-C", _BARE, *args), check=True, capture_output=True, text=True
    ).stdout.strip()


def _admit_then_force_push(downloader, dep_ref, sha):
    _record_tip(downloader, dep_ref, sha)
    if _done or "p-skill" not in str(getattr(dep_ref, "repo_url", "")):
        return
    _done.append(sha)
    tree = _git("rev-parse", "refs/heads/main^{{tree}}")
    rewritten = _git(
        "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", tree, "-m", "rewritten"
    )
    _git("update-ref", "refs/heads/main", rewritten)
    _git("update-ref", "refs/tags/v1.0.0", rewritten)
    _git("reflog", "expire", "--expire=now", "--all")
    _git("gc", "-q", "--prune=now")


admission._record_tip = _admit_then_force_push
"""


def _run_answering_yes(world: World, line: str, scope: str) -> subprocess.CompletedProcess:
    """Run a printed command as printed on a terminal whose user answers its prompt."""
    import pty

    args = shlex.split(line)
    if scope == "user":
        driver.seed_world_homes(world)
    master, slave = pty.openpty()
    try:
        os.write(master, b"y\n")
        return subprocess.run(
            [*driver.driver_command(), *args[1:]],
            cwd=driver.command_cwd(world, scope),
            env=driver.driver_env(world.env),
            stdin=slave,
            capture_output=True,
            text=True,
            timeout=driver.TIMEOUT_SECONDS,
            check=False,
        )
    finally:
        os.close(slave)
        os.close(master)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(
            "terminal", marks=pytest.mark.skipif(os.name == "nt", reason="needs a POSIX pty")
        ),
        "no-tty",
    ],
)
@pytest.mark.parametrize(
    ("scope", "printed"), [("user", "apm update -g"), ("project", "apm update")]
)
def test_a_parallel_download_failure_names_the_update_of_its_scope(
    lifecycle_world: World, tmp_path: Path, scope: str, printed: str, answer: str
) -> None:
    """Two git dependencies load in the resolver's worker threads; p-skill's origin is
    rewritten between its admission and its fetch, so its admitted commit is gone. The
    failure names the update of the command's scope. Run as printed from that scope's
    folder on a terminal whose user confirms, it admits the current commit; without a
    terminal it refuses and names its --yes route, which run as printed does the same.
    The install then passes. Red on main 6f0a7b47 at user scope: the worker renders
    `apm update`, which fails outside a project. The project twin is the control."""
    world = lifecycle_world
    # A private origin for p-skill: the rewrite never touches the world's shared one.
    private = tmp_path / "p-skill-origin"
    shutil.copytree(world.packages["p-skill"].spec, private)
    bare = world.services.override_repository(f"{ORG}/p-skill", private)
    _declare(world, scope, "p-skill:git", "p-lsp:git")

    failed = driver.run(
        world,
        ["install"],
        scope=scope,
        preload=_FORCE_PUSH_AFTER_ADMISSION.format(bare=str(bare)),
        fault=True,
    )

    output = _output(failed)
    assert failed.returncode != 0, output
    assert "can no longer be fetched from the origin" in output, output
    updates = re.findall(r"'(apm update[^']*)'", output)
    assert updates == [printed], output
    if answer == "terminal":
        ran = _run_answering_yes(world, printed, scope)
    else:
        refused = _run_verbatim(world, printed, scope)
        assert refused.returncode == 1, _output(refused)
        assert "Re-run with --yes to apply" in _output(refused), _output(refused)
        ran = _run_verbatim(world, f"{printed} --yes", scope)
    assert ran.returncode == 0, _output(ran)
    again = driver.run(world, ["install"], scope=scope)
    assert again.returncode == 0, _output(again)


# #7471: audit --ci prints its lockfile-drift remedies in the form that converges
# under CI; quoted ('apm ...') or parenthesised ((apm ...)) in the check message.
_AUDIT_REMEDY = re.compile(r"'(apm [^']*)'|\((apm install[^)]*)\)")


def _audit_remedies(result) -> list[str]:
    found = (quoted or bare for quoted, bare in _AUDIT_REMEDY.findall(_output(result)))
    return list(dict.fromkeys(found))


def _multi_skill_package(world: World) -> Path:
    root = world.project.parent / "multi"
    for name in ("first", "second"):
        folder = root / ".apm" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {name} skill.\n---\n{name}\n", encoding="ascii"
        )
    (root / "apm.yml").write_text("name: multi\nversion: 1.0.0\n", encoding="ascii")
    return root


def _set_manifest(world: World, scope: str, **updates: object) -> None:
    manifest = _root(world, scope) / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    for key, value in updates.items():
        data.setdefault("dependencies", {})[key] = value
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _audit_world(world: World, scope: str, *, ci: bool) -> tuple[str, str]:
    """Policy on, CI as given; return where audit runs and the install it should name.

    apm audit has no -g: the user installation is audited from APM_HOME, where every
    remedy names its -g form; under CI an install names --no-frozen (#7471).
    """
    use_policy(world, "allow")
    if ci:
        world.env["CI"] = "1"
    else:
        world.env.pop("CI", None)
    install = "apm install -g" if scope == "user" else "apm install"
    return ("apm-home" if scope == "user" else "project"), (
        f"{install} --no-frozen" if ci else install
    )


_SCOPES_AND_CI = (
    pytest.mark.parametrize("ci", [True, False], ids=["ci", "no-ci"]),
    pytest.mark.parametrize("scope", ["project", "user"]),
)


def _cells(test):
    for mark in _SCOPES_AND_CI:
        test = mark(test)
    return test


@_cells
def test_audit_ci_names_the_install_that_locks_a_new_dependency(
    lifecycle_world: World, scope: str, ci: bool
) -> None:
    """A dependency declared after the last install is unlocked: audit --ci's
    ref-consistency remedy is the scoped install (`--no-frozen` under CI, `-g` audited
    from APM_HOME); every printed step run verbatim where audit ran converges and the
    next audit --ci is clean (#7471). Without CI the project text is main's. Red on
    main under CI (`apm install`, which CI runs frozen) and from APM_HOME (no -g)."""
    world = lifecycle_world
    where, command = _audit_world(world, scope, ci=ci)
    _declare(world, scope, "p-skill:git")
    installed = driver.run(world, ["install"], scope=scope)
    assert installed.returncode == 0, _output(installed)
    _declare(world, scope, "p-skill:git", "p-exec:git")

    audited = driver.run(world, ["audit", "--ci"], scope=where)

    assert audited.returncode == 1, _output(audited)
    assert f"run '{command}' to update lockfile" in _output(audited), _output(audited)
    advised = _audit_remedies(audited)
    assert command in advised, advised
    for line in advised:
        ran = _run_verbatim(world, line, where)
        assert ran.returncode == 0, (line, _output(ran))
    clean = driver.run(world, ["audit", "--ci"], scope=where)
    assert clean.returncode == 0, _output(clean)


@_cells
def test_audit_ci_names_the_install_that_regenerates_a_skill_subset(
    lifecycle_world: World, scope: str, ci: bool
) -> None:
    """A local package's declared skills subset grows after the last install: audit
    --ci's skill-subset remedy names the scoped install; run verbatim where audit ran it
    converges and the next audit --ci is clean (#7471). Without CI the project text is
    main's."""
    world = lifecycle_world
    where, command = _audit_world(world, scope, ci=ci)
    package = _multi_skill_package(world)
    _declare(world, scope)
    _set_manifest(world, scope, apm=[{"path": str(package), "skills": ["first"]}])
    installed = driver.run(world, ["install"], scope=scope)
    assert installed.returncode == 0, _output(installed)
    _set_manifest(world, scope, apm=[{"path": str(package), "skills": ["first", "second"]}])

    audited = driver.run(world, ["audit", "--ci"], scope=where)

    assert audited.returncode == 1, _output(audited)
    assert f"regenerate lockfile ({command})" in _output(audited), _output(audited)
    advised = _audit_remedies(audited)
    assert command in advised, advised
    for line in advised:
        ran = _run_verbatim(world, line, where)
        assert ran.returncode == 0, (line, _output(ran))
    clean = driver.run(world, ["audit", "--ci"], scope=where)
    assert clean.returncode == 0, _output(clean)


@_cells
def test_audit_ci_names_the_install_that_reconciles_an_mcp_server(
    lifecycle_world: World, scope: str, ci: bool
) -> None:
    """An MCP server declared after the last install is not in the lockfile: audit
    --ci's config-consistency remedy names the scoped install; run verbatim where audit
    ran it converges and the next audit --ci is clean (#7471). Without CI the project
    text is main's."""
    world = lifecycle_world
    where, command = _audit_world(world, scope, ci=ci)
    _declare(world, scope, "p-skill:git")
    installed = driver.run(world, ["install"], scope=scope)
    assert installed.returncode == 0, _output(installed)
    server = {"name": "late-srv", "registry": False, "transport": "stdio", "command": "echo"}
    _set_manifest(world, scope, mcp=[server])

    audited = driver.run(world, ["audit", "--ci"], scope=where)

    assert audited.returncode == 1, _output(audited)
    expected = f"repeat '{command}' with the intended selection"
    assert expected in _output(audited), _output(audited)
    advised = _audit_remedies(audited)
    assert command in advised, advised
    for line in advised:
        ran = _run_verbatim(world, line, where)
        assert ran.returncode == 0, (line, _output(ran))
    clean = driver.run(world, ["audit", "--ci"], scope=where)
    assert clean.returncode == 0, _output(clean)


def _installed_user_skill(world: World) -> Path:
    """Install p-skill into the user installation; return its deployed SKILL.md."""
    use_policy(world, "allow")
    _declare(world, "user", "p-skill:git")
    installed = driver.run(world, ["install"], scope="user")
    assert installed.returncode == 0, _output(installed)
    deployed = [
        path
        for path in world.home.rglob("SKILL.md")
        if "p-skill" in path.parts
        and not {"apm_modules", ".apm"} & set(path.relative_to(world.home).parts)
    ]
    assert deployed, _output(installed)
    return deployed[0]


def _drop_deployed_records(world: World, name: str) -> None:
    """Remove every lockfile record of a deployed path naming *name*."""
    lock_path = world.apm_home / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    for dependency in lock.get("dependencies") or []:
        files = dependency.get("deployed_files") or []
        dependency["deployed_files"] = [path for path in files if name not in path]
        hashes = dependency.get("deployed_file_hashes") or {}
        dependency["deployed_file_hashes"] = {
            path: digest for path, digest in hashes.items() if name not in path
        }
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")


@pytest.mark.parametrize("drift", ["deployed-file-missing", "deployed-file-unrecorded"])
def test_audit_of_the_user_installation_prints_drift_remedies_with_g(
    lifecycle_world: World, drift: str
) -> None:
    """#7555 drift lines, audited from APM_HOME: the re-sync remedy (a deployed file
    removed) and the record remedy (a deployed file the lockfile does not record) name
    `apm install -g`; each printed install run verbatim from APM_HOME converges and the
    next audit --ci is clean (#7471 binds the audit's remedy scope). Red on main: they
    print `apm install`, a project install in APM_HOME."""
    world = lifecycle_world
    skill = _installed_user_skill(world)
    if drift == "deployed-file-missing":
        skill.unlink()
        promise = "to re-sync deployed files with the lockfile"
    else:
        _drop_deployed_records(world, "p-skill")
        promise = "to record the deployed files in apm.lock.yaml"

    audited = driver.run(world, ["audit", "--ci"], scope="apm-home")

    output = _output(audited)
    assert audited.returncode == 1, output
    assert f"'apm install -g' {promise}" in output, output
    advised = [line for line in _audit_remedies(audited) if line.startswith("apm install")]
    # The user-scope form is -g, or --global where a catalog entry spells it so.
    assert advised and all({"-g", "--global"} & set(shlex.split(line)) for line in advised), advised
    for line in advised:
        ran = _run_verbatim(world, line, "apm-home")
        assert ran.returncode == 0, (line, _output(ran))
    clean = driver.run(world, ["audit", "--ci"], scope="apm-home")
    assert clean.returncode == 0, _output(clean)


# -- a differing skill copy's printed step converges with a pinned selection (#7802) --

_COPIES = {
    "shadow": ("skills/doc-weaver", ".claude/skills/doc-weaver"),
    "conflict": ("skills/a/doc-weaver", "skills/b/doc-weaver"),
}
_PINS = {"unpinned": None, "name-pin": "doc-weaver", "path-pin": "first"}
_STEP = re.compile(r"Run '(apm install [^']*--skill [^']+)'")


def _toolbox(world: World, layout: str) -> Path:
    """A package with no apm.yml shipping two differing copies of one skill."""
    root = world.project.parent / "toolbox"
    for index, relative in enumerate(_COPIES[layout]):
        folder = root / relative
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: doc-weaver\ndescription: d.\n---\ncopy-{index}\n", encoding="ascii"
        )
    return root


def _pin(world: World, scope: str, spec: str, skills: list[str] | None) -> None:
    project = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    entry: dict[str, object] = {"path": spec}
    if skills is not None:
        entry["skills"] = skills
    data = {"name": scope, "version": "1.0.0", "targets": project.get("targets")}
    data["dependencies"] = {"apm": [entry]}
    manifest = _root(world, scope) / "apm.yml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _deployed_copies(world: World, scope: str) -> set[str]:
    root = world.home if scope == "user" else world.project
    return {
        path.read_text(encoding="ascii").rsplit("\n", 2)[-2]
        for path in root.rglob("doc-weaver/SKILL.md")
        if not {"apm_modules", ".apm"} & set(path.relative_to(root).parts)
    }


@pytest.mark.promise("P-OWN-remediation-advice")
@pytest.mark.parametrize("pin", sorted(_PINS))
@pytest.mark.parametrize("layout", sorted(_COPIES))
@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_differing_copy_step_converges_with_a_pinned_selection(
    lifecycle_world: World, scope: str, layout: str, pin: str
) -> None:
    """#7802: apm.yml pins the package's skills (none, by name, or by the first copy's
    path); every `--skill` step `apm install` prints for the differing copy, run as
    printed, exits 0 with that copy on disk, apm.yml and apm.lock.yaml agreeing, and a
    second install writing nothing. An unpinned install must print one."""
    world = lifecycle_world
    use_policy(world, "allow")
    package = _toolbox(world, layout)
    spec = str(package) if scope == "user" else "../toolbox"
    first = _COPIES[layout][0]
    _pin(world, scope, spec, None if _PINS[pin] is None else [_PINS[pin].replace("first", first)])

    installed = driver.run(world, ["install"], scope=scope)
    steps = list(dict.fromkeys(_STEP.findall(_output(installed))))
    if pin != "unpinned" and not steps:  # the pin already covers the kept copy
        assert installed.returncode == 0, _output(installed)
        assert _deployed_copies(world, scope) == {"copy-0"}, _output(installed)
        return
    assert len(steps) == 1, _output(installed)
    chosen = shlex.split(steps[0])[-1]
    ran = _run_verbatim(world, steps[0], scope)
    assert ran.returncode == 0, (steps[0], _output(ran))
    assert _deployed_copies(world, scope) == {f"copy-{_COPIES[layout].index(chosen)}"}

    manifest = yaml.safe_load((_root(world, scope) / "apm.yml").read_text(encoding="utf-8"))
    assert chosen in manifest["dependencies"]["apm"][0]["skills"], manifest
    lock = yaml.safe_load((_root(world, scope) / "apm.lock.yaml").read_text(encoding="utf-8"))
    paths = [dep.get("skill_paths") for dep in lock["dependencies"]]
    assert {"doc-weaver": chosen} in paths, paths
    before = _tree(world, scope)
    again = driver.run(world, ["install"], scope=scope)
    assert again.returncode == 0, _output(again)
    assert _tree(world, scope) == before, _output(again)


_PACKED_SKILL = "---\nname: hello\ndescription: d\n---\npacked\n"


def _demo_bundle(root: Path, skill: str) -> None:
    """A packed local bundle holding *skill*; its pack recorded :data:`_PACKED_SKILL`."""
    (root / "skills" / "hello").mkdir(parents=True, exist_ok=True)
    (root / "plugin.json").write_text('{"name": "demo", "version": "1.0.0"}', encoding="ascii")
    # Bytes, not text: Windows text mode writes CRLF; the digest is of LF (5048093538).
    (root / "skills" / "hello" / "SKILL.md").write_bytes(skill.encode("ascii"))
    digest = hashlib.sha256(_PACKED_SKILL.encode("ascii")).hexdigest()
    lock = {"lockfile_version": "1", "pack": {"bundle_files": {"skills/hello/SKILL.md": digest}}}
    (root / "apm.lock.yaml").write_text(yaml.safe_dump(lock), encoding="ascii")


def _outer_with_a_changed_bundle(world: World) -> str:
    """A local package that declares a changed local bundle; its install argument."""
    outer = world.root / "outer"
    outer.mkdir(parents=True, exist_ok=True)
    (outer / "apm.yml").write_text(
        "name: outer\nversion: 1.0.0\ndependencies:\n  apm:\n    - ./demo\n", encoding="ascii"
    )
    _demo_bundle(outer / "demo", _PACKED_SKILL.replace("packed", "edited"))
    return os.path.relpath(outer, world.project).replace(os.sep, "/")


def test_a_changed_bundle_step_reinstalls_the_package_that_declares_it(
    lifecycle_world: World,
) -> None:
    """#7874 (S174): ``apm install ../outer`` fails because outer declares a changed local
    bundle, and the printed step repeats that install. After a fresh copy of the bundle,
    the step run exactly as printed installs outer. Red on e843f17f: the step is a bare
    ``apm install``, which never installs outer."""
    world = lifecycle_world
    argument = _outer_with_a_changed_bundle(world)

    failed = _run_verbatim(world, f"apm install {argument}", "project")

    said = _output(failed)
    assert failed.returncode != 0, said
    step = re.search(r"then run (['\"])(apm install .+?)\1 to install", said)
    assert step and step.group(2) == f"apm install {argument}", said
    _demo_bundle(world.root / "outer" / "demo", _PACKED_SKILL)  # the fresh copy
    ran = _run_verbatim(world, step.group(2), "project")
    assert ran.returncode == 0, _output(ran)
    assert (world.project / "apm_modules" / "_local" / "outer").is_dir(), _output(ran)
    declared = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    assert argument in str(declared["dependencies"]["apm"]), declared


def test_the_step_that_hides_a_credential_is_refused_cleanly_as_typed(
    lifecycle_world: World,
) -> None:
    """#7874: a package argument holding a credential prints as <your-package>; that step,
    run exactly as typed, is refused with nothing installed and apm.yml byte-equal."""
    from apm_cli.install.manifest_journal import shell_words

    world = lifecycle_world
    manifest = world.project / "apm.yml"
    before = manifest.read_bytes()

    refused = _run_verbatim(world, f"apm install {shell_words(['<your-package>'])}", "project")

    assert refused.returncode != 0, _output(refused)
    assert "Traceback" not in _output(refused), _output(refused)
    assert manifest.read_bytes() == before, _output(refused)
    assert not (world.project / "apm_modules").exists(), _output(refused)


@pytest.mark.parametrize(
    ("word", "secret"),
    [
        ("https://x-access-token:FAKE0secret@github.com/o/r", "FAKE0secret"),
        ("owner/repo/password=/Q9", "password=/Q9"),  # #8020: a slash-first keyword value
        ("%20https://user:FAKE0/x@github.com/o/r", "FAKE0/x"),  # #8020: encoded whitespace
        ("//user:FAK/x@github.com/o/r", "FAK/x"),  # #8020: scheme-relative, a slash
        # #8024: a long user with a "/" before a dotless host, in both spellings
        ("//AbCdEfGhIjKlMnOpQrSt/uv@host/o/r", "AbCdEfGhIjKlMnOpQrSt"),
        ("https://AbCdEfGhIjKlMnOpQrSt/uv@host/o/r", "AbCdEfGhIjKlMnOpQrSt"),
    ],
    ids=[
        "userinfo",
        "slash-value",
        "encoded-space",
        "scheme-relative",
        "long-user-dotless-host-scheme-relative",
        "long-user-dotless-host-https",
    ],
)
def test_an_interrupted_install_s_advice_never_repeats_a_credential_and_refuses_as_printed(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch, word: str, secret: str
) -> None:
    """#7891, #8020: an install killed after it wrote apm.yml left its record. The next
    install restores apm.yml and prints the retry; neither it nor the record holds the
    credential the package argument carried, and the retry run as printed refuses before
    any write, naming what to type."""
    from apm_cli.install.locking import release_record_owner
    from apm_cli.install.manifest_journal import ManifestJournal

    world = lifecycle_world
    manifest = world.project / "apm.yml"
    before = manifest.read_bytes()
    monkeypatch.setenv("APM_HOME", world.env["APM_HOME"])
    journal = ManifestJournal(manifest, world.project, before, [word])
    journal.expect(before.decode() + "# added\n")
    manifest.write_bytes(before + b"# added\n")  # the kill lands here
    release_record_owner(journal.path)  # its install died (5055498303)

    resumed = _run_verbatim(world, "apm install", "project")

    said = _output(resumed)
    store = Path(world.env["APM_HOME"]) / "install-snapshots"
    kept = b"".join(p.read_bytes() for p in store.rglob("*") if p.is_file())
    assert secret not in said and secret.encode() not in kept, said
    assert manifest.read_bytes() == before, said
    step = re.search(r"Run (['\"])(apm install .+?)\1 to add it again", said)
    assert step and "<your-package>" in step.group(2), said
    assert "Type the package you gave in place of <your-package>" in said, said
    retried = _run_verbatim(world, step.group(2), "project")
    assert retried.returncode != 0, _output(retried)
    assert "placeholder, not a package: nothing was installed" in _output(retried)
    assert "Traceback" not in _output(retried), _output(retried)
    assert manifest.read_bytes() == before, _output(retried)


@pytest.mark.parametrize(
    ("word", "refusal"),
    [
        ("//intranet/owner/repo@v1", "Protocol-relative URLs are not supported"),
        ("https://intranet/owner/repo@v1", "Invalid Git host: 'intranet'"),
        ("//corporategitserver/owner/repo@v1", "Protocol-relative URLs are not supported"),
        ("https://corporategitserver/owner/repo@v1", "Invalid Git host: 'corporategitserver'"),
        ("//corporategitserver/owner/repo@main", "Protocol-relative URLs are not supported"),
    ],
    ids=[
        "scheme-relative",
        "https",
        "long-host-scheme-relative",
        "long-host-https",
        "long-host-branch-scheme-relative",
    ],
)
def test_an_interrupted_install_s_retry_keeps_a_word_without_a_credential_and_runs_as_printed(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch, word: str, refusal: str
) -> None:
    """5055803632, 5056298921: "//intranet/owner/repo@v1" holds no credential; its "@v1" is
    path, in either spelling and after a long host name too. The record and the printed
    retry keep it as typed, and the retry run as printed installs the other package of
    that command and skips only the word APM refuses."""
    from apm_cli.install.locking import release_record_owner
    from apm_cli.install.manifest_journal import ManifestJournal

    world = lifecycle_world
    manifest = world.project / "apm.yml"
    before = manifest.read_bytes()
    good = str(world.packages["p-skill"].spec)
    monkeypatch.setenv("APM_HOME", world.env["APM_HOME"])
    journal = ManifestJournal(manifest, world.project, before, [good, word])
    journal.expect(before.decode() + "# added\n")
    manifest.write_bytes(before + b"# added\n")  # the kill lands here
    release_record_owner(journal.path)  # its install died

    resumed = _run_verbatim(world, "apm install", "project")

    said = _output(resumed)
    assert manifest.read_bytes() == before, said
    step = re.search(r"Run (['\"])(apm install .+?)\1 to add it again", said)
    assert step and word in step.group(2), said
    assert "<your-package>" not in said, said
    retried = _run_verbatim(world, step.group(2), "project")
    assert retried.returncode == 0, _output(retried)
    assert refusal in _output(retried), _output(retried)
    assert "Traceback" not in _output(retried), _output(retried)
    declared = (yaml.safe_load(manifest.read_bytes()).get("dependencies") or {}).get("apm") or []
    assert any("p-skill" in str(entry) for entry in declared), _output(retried)
    assert word not in manifest.read_text(encoding="utf-8"), _output(retried)


def test_audit_reads_an_old_install_record_without_changing_it(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5049167851: an install record an earlier version left keeps a package argument as
    typed. `apm audit` only reads it: its advice names <your-package>, never the
    credential, and the record stays byte for byte (only the next install's locked
    replay cleans it)."""
    import json

    from apm_cli.install.locking import release_record_owner
    from apm_cli.install.manifest_journal import ManifestJournal

    world = lifecycle_world
    manifest = world.project / "apm.yml"
    before = manifest.read_bytes()
    secret = "FAKE0secret"
    monkeypatch.setenv("APM_HOME", world.env["APM_HOME"])
    journal = ManifestJournal(manifest, world.project, before, ["./x"])
    journal.expect(before.decode() + "# added\n")
    manifest.write_bytes(before + b"# added\n")  # the kill lands here
    record = json.loads(journal.path.read_text(encoding="utf-8"))
    record["packages"] = [f"https://x-access-token:{secret}@github.com/o/r"]
    journal.path.write_text(json.dumps(record), encoding="utf-8")  # as v1.0.1 kept it
    release_record_owner(journal.path)  # its install died
    kept = journal.path.read_bytes()

    audited = _run_verbatim(world, "apm audit", "project")

    said = _output(audited)
    assert audited.returncode != 0, said
    assert "<your-package>" in said, said
    assert secret not in said, said
    assert journal.path.read_bytes() == kept, said
