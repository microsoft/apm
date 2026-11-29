"""Installed-CLI proofs for the lockfile write authority (#4086).

Every command that persists ``apm.lock.yaml`` is a named writer and commits
the lockfile once, through one owner that refuses an unwritable lockfile
before the command mutates anything else.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._lockfile_compat_kit import assert_newer_warning_once
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_package import LocalPackage, LocalPackageFactory
from tests.utils.lockfile_write_counter import INOTIFY_AVAILABLE, count_lockfile_writes

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-INV-I1", "P-LAW-idempotency.byte_stable"),
]

_needs_inotify = pytest.mark.skipif(
    not INOTIFY_AVAILABLE, reason="counting lockfile writes requires Linux inotify"
)
_INSTALL = ("install", "--trust-transitive-mcp", "--parallel-downloads", "0")
_LOCKFILE = "apm.lock.yaml"
_SERVER = {
    "name": "write-authority-server",
    "registry": False,
    "transport": "stdio",
    "command": "python",
    "args": ["-m", "write_authority_server"],
}
_SKILL = "---\nname: authority-skill\ndescription: Write authority fixture\n---\n# Skill\n"
_INSTRUCTION = "---\napplyTo: '**'\ndescription: Project rule\n---\nKeep it tidy.\n"
_LSP = {
    "name": "authority-language",
    "command": "inert-language-server",
    "extensionToLanguage": {".fixture": "fixture"},
}


@dataclass(frozen=True)
class _Scenario:
    project: LocalPackage
    packages: LocalPackageFactory
    runner: ApmLifecycleRunner
    environment: dict[str, str]


def _new_scenario(
    root: Path, apm_binary_path: Path, targets: tuple[str, ...], *, lsp: bool = False
) -> _Scenario:
    """A project with local content and a local dependency carrying a skill and MCP."""
    isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
    packages = LocalPackageFactory(isolated.work_root)
    project = packages.create(
        "write-authority-consumer", targets=targets, lsp_dependencies=(_LSP,) if lsp else ()
    )
    packages.add_instruction(project, "project-rule", _INSTRUCTION)
    dependencies = LocalPackageFactory(project.root / "packages")
    dependency = dependencies.create("authority-dep", mcp_dependencies=(_SERVER,))
    dependencies.add_skill(dependency, "authority-skill", _SKILL)
    packages.replace_apm_dependencies(
        project, ({"path": "./packages/authority-dep", "alias": dependency.name},)
    )
    return _Scenario(
        project=project,
        packages=packages,
        runner=ApmLifecycleRunner(
            (str(apm_binary_path),), timeout_seconds=120, scenario_timeout_seconds=480
        ),
        environment=isolated.subprocess_env(),
    )


def _run(scenario: _Scenario, args: tuple[str, ...], scenario_id: str) -> CommandResult:
    return scenario.runner.run(
        args,
        scenario_id=scenario_id,
        cwd=scenario.project.root,
        env=scenario.environment,
    )


def _evidence(result: CommandResult) -> str:
    return f"command={result.command!r}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _claude_files(snapshot: LifecycleStateSnapshot) -> list[str]:
    return [
        state.relative_path
        for state in snapshot.files
        if state.relative_path.startswith(".claude/") and state.kind != "missing"
    ]


def _snapshot(scenario: _Scenario) -> LifecycleStateSnapshot:
    return LifecycleStateSnapshot.capture(scenario.project.root, targets=("copilot", "claude"))


@_needs_inotify
def test_install_commits_the_lockfile_once(tmp_path: Path, apm_binary_path: Path) -> None:
    """Dependencies, MCP servers and local content land in one lockfile commit."""
    scenario = _new_scenario(tmp_path / "install-once", apm_binary_path, ("copilot",))

    with count_lockfile_writes(scenario.project.root) as counter:
        result = _run(scenario, _INSTALL, "install-once")

    assert result.returncode == 0, _evidence(result)
    lock = load_yaml(scenario.project.root / _LOCKFILE)
    assert any("authority-dep" in key for key in _dependency_keys(lock)), lock
    assert lock.get("mcp_servers"), lock
    assert lock.get("local_deployed_files"), lock
    assert counter.writes == 1, (counter.events, _evidence(result))

    with count_lockfile_writes(scenario.project.root) as counter:
        result = _run(scenario, _INSTALL, "install-noop")
    assert result.returncode == 0, _evidence(result)
    assert counter.writes == 0, (counter.events, _evidence(result))


def _dependency_keys(lock: dict[str, object]) -> list[str]:
    dependencies = lock.get("dependencies") or []
    return [str(entry.get("repo_url") or entry.get("local_path")) for entry in dependencies]


@_needs_inotify
def test_compile_commits_the_lockfile_through_the_authority(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Compile is a named writer: one commit on contraction, on a newer-stamped lock too."""
    scenario = _new_scenario(tmp_path / "compile", apm_binary_path, ("copilot", "claude"))
    root = scenario.project.root
    installed = _run(scenario, _INSTALL, "compile-install")
    assert installed.returncode == 0, _evidence(installed)
    scenario.packages.set_targets(scenario.project, ("copilot",))

    # A lockfile a newer APM generated in a format this APM reads (#5549):
    # compile warns once, then contracts and commits like any writer, stamping
    # the running APM.
    lock_path = root / _LOCKFILE
    lock = load_yaml(lock_path)
    current_version = lock["apm_version"]
    lock["apm_version"] = "99.0.0"
    dump_yaml(lock, lock_path)
    before = _snapshot(scenario)
    assert _claude_files(before), before.files

    with count_lockfile_writes(root) as counter:
        compiled = _run(scenario, ("compile",), "compile-contract")

    assert compiled.returncode == 0, _evidence(compiled)
    assert_newer_warning_once(compiled, "99.0.0", current_version)
    assert counter.writes == 1, (counter.events, _evidence(compiled))
    contracted = _snapshot(scenario)
    assert not _claude_files(contracted), contracted.files
    assert load_yaml(lock_path)["apm_version"] == current_version


@_needs_inotify
def test_install_with_mcp_and_lsp_commits_once_and_is_byte_stable(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """MCP and LSP phases share the install's single lockfile commit."""
    scenario = _new_scenario(
        tmp_path / "services", apm_binary_path, ("copilot", "claude"), lsp=True
    )
    lock_path = scenario.project.root / _LOCKFILE

    with count_lockfile_writes(scenario.project.root) as counter:
        result = _run(scenario, _INSTALL, "services-install")
    assert result.returncode == 0, _evidence(result)
    lock = load_yaml(lock_path)
    assert lock.get("mcp_servers") and lock.get("lsp_servers"), lock
    assert counter.writes == 1, (counter.events, _evidence(result))

    committed = lock_path.read_bytes()
    with count_lockfile_writes(scenario.project.root) as counter:
        rerun = _run(scenario, _INSTALL, "services-rerun")
    assert rerun.returncode == 0, _evidence(rerun)
    assert counter.writes == 0, (counter.events, _evidence(rerun))
    assert lock_path.read_bytes() == committed


@_needs_inotify
def test_install_mcp_entry_commits_once_and_converges_with_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``install --mcp`` commits one lockfile that a following install leaves untouched.

    The direct entry records the new server beside the package's transitive
    MCP server and the LSP rows, through the install's MCP service stage.
    """
    scenario = _new_scenario(
        tmp_path / "mcp-entry", apm_binary_path, ("copilot", "claude"), lsp=True
    )
    installed = _run(scenario, _INSTALL, "mcp-entry-baseline")
    assert installed.returncode == 0, _evidence(installed)
    lock_path = scenario.project.root / _LOCKFILE
    before = load_yaml(lock_path)

    with count_lockfile_writes(scenario.project.root) as counter:
        added = _run(scenario, ("install", "--mcp", "entry-server", "--", "npx", "entry"), "add")
    assert added.returncode == 0, _evidence(added)
    assert counter.writes == 1, (counter.events, _evidence(added))
    lock = load_yaml(lock_path)
    assert lock["mcp_servers"] == sorted([*before["mcp_servers"], "entry-server"]), lock
    assert lock.get("lsp_servers") == before.get("lsp_servers"), lock
    assert lock["dependencies"] == before["dependencies"], lock

    committed = lock_path.read_bytes()
    with count_lockfile_writes(scenario.project.root) as counter:
        rerun = _run(scenario, _INSTALL, "mcp-entry-rerun")
    assert rerun.returncode == 0, _evidence(rerun)
    assert counter.writes == 0, (counter.events, _evidence(rerun))
    assert lock_path.read_bytes() == committed


@_needs_inotify
def test_frozen_install_never_flushes_the_lockfile(tmp_path: Path, apm_binary_path: Path) -> None:
    """--frozen withholds every lockfile write, so the committed bytes stay put."""
    scenario = _new_scenario(tmp_path / "frozen", apm_binary_path, ("copilot",))
    installed = _run(scenario, _INSTALL, "frozen-install")
    assert installed.returncode == 0, _evidence(installed)
    lock_path = scenario.project.root / _LOCKFILE
    committed = lock_path.read_bytes()

    with count_lockfile_writes(scenario.project.root) as counter:
        frozen = _run(scenario, (*_INSTALL, "--frozen"), "frozen-replay")

    assert frozen.returncode == 0, _evidence(frozen)
    assert counter.writes == 0, counter.events
    assert lock_path.read_bytes() == committed


@_needs_inotify
def test_a_failed_mcp_write_restores_the_deploys_and_writes_no_lockfile(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A failed MCP write after deployment restores the deploys; the lockfile is never written (#4594)."""
    scenario = _new_scenario(tmp_path / "failed", apm_binary_path, ("copilot",))
    installed = _run(scenario, _INSTALL, "failed-baseline")
    assert installed.returncode == 0, _evidence(installed)
    root = scenario.project.root
    late = LocalPackageFactory(root / "packages")
    extra = late.create("late-mcp", mcp_dependencies=({**_SERVER, "name": "late-server"},))
    late.add_instruction(extra, "late-rule", _INSTRUCTION)
    scenario.packages.replace_apm_dependencies(
        scenario.project,
        (
            {"path": "./packages/authority-dep", "alias": "authority-dep"},
            {"path": "./packages/late-mcp", "alias": extra.name},
        ),
    )
    # The MCP phase runs after late-mcp's files were deployed; make it fail.
    (root / ".mcp.json").unlink()
    (root / ".mcp.json").mkdir()

    lock_before = (root / _LOCKFILE).read_bytes()

    with count_lockfile_writes(root) as counter:
        failed = _run(scenario, _INSTALL, "failed-install")

    assert failed.returncode != 0, _evidence(failed)
    assert "late-server" in failed.stdout + failed.stderr, _evidence(failed)
    assert "Deployed files restored to their previous state." in failed.stdout + failed.stderr
    assert counter.writes == 0, counter.events
    assert (root / _LOCKFILE).read_bytes() == lock_before
    lock = load_yaml(root / _LOCKFILE)
    assert not any("late-mcp" in key for key in _dependency_keys(lock)), lock


_HTTP_MCP = ("--transport", "http", "--url", "https://mcp.example.invalid/mcp")


@_needs_inotify
def test_every_lockfile_writer_warns_and_runs_on_a_newer_generator(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Each writer in the closed set runs on a newer-stamped lock (#5549).

    It warns once, commits the lockfile at most once, stamps the running APM
    when it writes and never carries bundle-only keys into the project lock.
    """
    scenario = _new_scenario(tmp_path / "newer", apm_binary_path, ("copilot", "claude"))
    root = scenario.project.root
    leaf = scenario.packages.create(
        "refusal-leaf", targets=("copilot",), mcp_dependencies=({**_SERVER, "name": "leaf-server"},)
    )
    # Its own skill name: a bundle skill sharing authority-dep's directory would
    # make the later uninstall refuse on any stamp (v0.39.1 too), not test #5549.
    scenario.packages.add_skill(leaf, "leaf-skill", _SKILL.replace("authority-skill", "leaf-skill"))
    for args, cwd in ((_INSTALL, root), (_INSTALL, leaf.root), (("pack", "-o", "dist"), leaf.root)):
        prepared = scenario.runner.run(
            args, scenario_id="refusal-prepare", cwd=cwd, env=scenario.environment
        )
        assert prepared.returncode == 0, _evidence(prepared)
    (bundle,) = (leaf.root / "dist").iterdir()
    scenario.packages.set_targets(scenario.project, ("copilot",))
    lock_path = root / _LOCKFILE
    running = load_yaml(lock_path)["apm_version"]
    writers = (
        ("install", *_INSTALL[1:]),
        ("install", "--mcp", "newer-api", *_HTTP_MCP),
        ("mcp", "install", "newer-alias", *_HTTP_MCP),
        ("install", str(bundle)),
        ("lock",),
        ("deps", "update"),
        ("update", "--yes"),
        ("uninstall", "./packages/authority-dep"),
        ("prune",),
        ("compile",),
    )
    for args in writers:
        # A write stamps the running APM, so each writer meets a fresh newer stamp.
        lock = load_yaml(lock_path)
        lock["apm_version"] = "99.0.0"
        dump_yaml(lock, lock_path)
        stamped = lock_path.read_bytes()
        with count_lockfile_writes(root) as counter:
            ran = _run(scenario, args, "newer-" + args[0])
        assert ran.returncode == 0, _evidence(ran)
        assert_newer_warning_once(ran, "99.0.0", running)
        written = lock_path.read_bytes() != stamped
        assert counter.writes == int(written), (args, counter.events)
        after = load_yaml(lock_path)
        assert after["apm_version"] == ("99.0.0" if not written else running), args
        assert "pack" not in after, (args, sorted(after))
        # The command did its job: the MCP entries are declared, the dependency is gone.
        if "--mcp" in args or args[0] == "mcp":
            assert args[2] in scenario.project.manifest_path.read_text(encoding="utf-8"), args
        if args[0] == "uninstall":
            assert not any("authority-dep" in key for key in _dependency_keys(after)), after
    # The narrowed targets reconciled: no Claude file is left.
    assert not _claude_files(_snapshot(scenario)), _snapshot(scenario).files


@pytest.mark.skipif(not INOTIFY_AVAILABLE, reason="requires Linux inotify")
def test_write_counter_counts_publications_and_refuses_in_place_writes(tmp_path: Path) -> None:
    """The oracle counts each atomic publication and fails on any in-place write."""
    import os

    published = tmp_path / "published"
    published.mkdir()
    with count_lockfile_writes(published) as counter:
        for index in range(3):
            staged = published / f".staged-{index}"
            staged.write_text(str(index), encoding="ascii")
            os.replace(staged, published / "apm.lock.yaml")
    assert counter.writes == 3

    in_place = tmp_path / "in-place"
    in_place.mkdir()
    with pytest.raises(AssertionError, match="written in place"):
        with count_lockfile_writes(in_place):
            for index in range(3):
                (in_place / "apm.lock.yaml").write_text(str(index), encoding="ascii")
