"""Audit and an interrupted install: a half-applied project never passes (#6383).

``apm audit`` keeps its own findings and exit code; the reader gate adds one
line of advice as audit's context closes, and turns a clean exit into 1.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from apm_cli.cli import _audit_reports_unfinished

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def _audit_exiting(code: int | None) -> click.Group:
    @click.group()
    @click.pass_context
    def root(ctx: click.Context) -> None:
        ctx.call_on_close(lambda: _audit_reports_unfinished("ADVICE", _info))

    @root.command()
    def audit() -> None:
        click.echo("REPORT")
        if code is not None:
            sys.exit(code)

    return root


def _info(message: str, symbol: str, *, soft_wrap: bool) -> None:
    click.echo(f"[{symbol}] {message}")


@pytest.mark.parametrize(
    ("audit_exit", "expected"),
    [(None, 1), (0, 1), (1, 1), (2, 2), (3, 3)],
    ids=["returns", "exits-0", "exits-1", "exits-2", "exits-3"],
)
def test_audit_keeps_its_exit_code_but_never_passes_an_unfinished_install(
    audit_exit: int | None, expected: int
) -> None:
    result = CliRunner().invoke(_audit_exiting(audit_exit), ["audit"])
    assert result.exit_code == expected, result.output
    assert result.output.splitlines() == ["REPORT", "[info] ADVICE"]


def _unreadable_record(tmp_path, monkeypatch):
    from apm_cli.install.manifest_journal import manifest_record_path

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    workspace.mkdir()
    record = manifest_record_path(workspace)
    record.parent.mkdir(parents=True)
    record.write_text("{not json", encoding="utf-8")
    return workspace, record


def test_a_dead_owners_record_stops_the_reader(tmp_path, monkeypatch) -> None:
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.unfinished_install import unfinished_install_advice

    workspace, record = _unreadable_record(tmp_path, monkeypatch)

    advice = unfinished_install_advice(InstallScope.PROJECT, workspace, stops=True)

    assert advice is not None and str(record) in advice
    assert record.read_text(encoding="utf-8") == "{not json"


def test_a_record_gone_once_its_owner_is_dead_stops_no_reader(tmp_path, monkeypatch) -> None:
    """#6502: the install finishes between the advice and the owner check; one re-read."""
    import os

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.unfinished_install import unfinished_install_advice

    workspace, record = _unreadable_record(tmp_path, monkeypatch)
    real_open = os.open

    def finishing_open(path, *args, **kwargs):
        if str(path).endswith(".owner"):
            record.unlink(missing_ok=True)  # the install committed and removed its record
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", finishing_open)

    assert unfinished_install_advice(InstallScope.PROJECT, workspace, stops=True) is None
    assert not record.exists()


def test_a_probe_still_refused_after_its_retries_fails_closed(tmp_path, monkeypatch) -> None:
    """#6398 review (Windows): msvcrt has no shared lock, so a probe refused on every
    retry cannot tell an owner from a slow reader: the reader reports the unfinished
    install instead of reading the project as clean."""
    import errno
    import os
    import sys
    import types

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.locking import _PROBE_TRIES
    from apm_cli.install.unfinished_install import unfinished_install_advice

    workspace, record = _unreadable_record(tmp_path, monkeypatch)
    record.with_name(record.name + ".owner").write_bytes(b"")
    real_name, real_open, tries = os.name, os.open, []

    def owner_open(path, *args, **kwargs):
        if str(path).endswith(".owner"):
            os.name = "nt"  # only the owner probe runs as on Windows
        return real_open(path, *args, **kwargs)

    def refused(fd, mode, nbytes):
        tries.append(mode)
        if len(tries) == _PROBE_TRIES:
            os.name = real_name
        raise OSError(errno.EACCES, "locked by another process")

    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(LK_NBLCK=2, locking=refused))
    monkeypatch.setattr(os, "open", owner_open)
    try:
        advice = unfinished_install_advice(InstallScope.PROJECT, workspace, stops=True)
    finally:
        os.name = real_name

    assert len(tries) == _PROBE_TRIES, "the probe was not retried"
    assert advice is not None and str(record) in advice


def _orphaned_store(tmp_path, monkeypatch):
    """A deploy journal whose install died before its lockfile: the store stays, its owner is gone."""
    from apm_cli.install import journal_modes
    from apm_cli.install.transaction import InstallTransaction
    from apm_cli.integration import write_seam

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    agents = project / ".github" / "agents"
    agents.mkdir(parents=True)
    (agents / "a.md").write_bytes(b"v1\n")
    transaction = InstallTransaction(
        manifest_path=project / "apm.yml",
        apm_modules_dir=project / "apm_modules",
        validation=None,
        logger=None,
        acquire_lock=False,
    )
    transaction.journal_deploy_writes()
    write_seam.write_text_lf(agents / "a.md", "v2\n")
    [store] = (tmp_path / "home" / "install-snapshots").glob("deploy-*")
    journal_modes.release_store_owner(store)  # the install died: its owner lock is gone
    write_seam.stop_listening(transaction._record_deploy_write)  # and so did its listener
    return project, store


def test_a_dead_owners_uncommitted_deploy_store_stops_the_reader(tmp_path, monkeypatch) -> None:
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.unfinished_install import unfinished_install_advice

    project, store = _orphaned_store(tmp_path, monkeypatch)

    advice = unfinished_install_advice(InstallScope.PROJECT, project, stops=True)

    assert advice is not None and "An interrupted install left its deploy journal" in advice
    assert store.is_dir()


def test_a_deploy_store_committed_during_the_owner_check_stops_no_reader(
    tmp_path, monkeypatch
) -> None:
    """#6467 review: the install commits and removes its store between the collection
    and the owner check; the evidence is read once more, so a clean project reads as one."""
    import os
    import shutil

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.unfinished_install import unfinished_install_advice

    project, store = _orphaned_store(tmp_path, monkeypatch)
    real_open = os.open

    def committing_open(path, *args, **kwargs):
        if str(path).endswith("journal.owner") and store.exists():
            shutil.rmtree(store)  # the install committed and removed its store
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", committing_open)

    assert unfinished_install_advice(InstallScope.PROJECT, project, stops=True) is None
    assert not store.exists()


_SCOPE_FLAGS = ("global_", "global", "global_scope")


def _registered_commands(group: click.Group, path: list[str]):
    ctx = click.Context(group, resilient_parsing=True)
    for name in group.list_commands(ctx):
        command = group.get_command(ctx, name)
        command = command.resolved() if hasattr(command, "resolved") else command
        if isinstance(command, click.Group):
            if command.invoke_without_command:  # ``lock -g`` runs the group's own callback
                yield [*path, name], command
            yield from _registered_commands(command, [*path, name])
        elif command is not None:
            yield [*path, name], command


def _argv_shapes(command: click.Command):
    """-g, --root, and every option of the command taking "-g"/"--root" as its value."""
    names = {param.name for param in command.params}
    if names & set(_SCOPE_FLAGS):
        yield ["-g"] if any("-g" in p.opts for p in command.params) else ["--global"]
    if "root" in names:
        yield ["--root", "elsewhere"]
    for param in command.params:
        if isinstance(param, click.Option) and not param.is_flag and param.nargs == 1:
            yield [param.opts[0], "-g"]
            yield [param.opts[0], "--root"]


def test_the_gate_reads_scope_and_root_as_each_command_parses_them() -> None:
    """#6467 review: -g/--root come from Click's own parse of the invoked command, for
    every registered command, never from a second parser of argv."""
    from apm_cli.cli import _parse_invocation, cli
    from apm_cli.install.unfinished_install import scope_and_root

    gate = click.Context(cli, info_name="apm", resilient_parsing=True)
    checked = 0
    for path, command in _registered_commands(cli, []):
        for shape in _argv_shapes(command):
            params = command.make_context(path[-1], list(shape), resilient_parsing=True).params
            root = params.get("root")
            expected = (
                any(params.get(flag) for flag in _SCOPE_FLAGS),
                Path(root).resolve() if isinstance(root, str) and root else None,
            )
            invocation = _parse_invocation(gate, [*path, *shape])
            assert invocation is not None and invocation.path == tuple(path), (path, shape)
            scope, given = scope_and_root(invocation.params)
            parsed = (scope, None if given is None else (Path.cwd() / given).resolve())
            assert parsed == expected, (path, shape)
            checked += 1

    assert checked > 50


def test_a_group_flag_never_reaches_the_subcommand_the_gate_checks() -> None:
    """#6342 review (cli.py:802): ``apm lock -g export`` exports the project (the group's
    callback returns for a subcommand and ``export`` reads its own ``-g``), so the gate
    checks the project too: a group's -g/--root never stands in for the leaf's."""
    from apm_cli.cli import _parse_invocation, cli
    from apm_cli.install.unfinished_install import scope_and_root

    gate = click.Context(cli, info_name="apm", resilient_parsing=True)
    checked = 0
    for path, group in _registered_commands(cli, []):
        if not isinstance(group, click.Group):
            continue
        ctx = click.Context(group, resilient_parsing=True)
        for name in group.list_commands(ctx):
            for shape in _argv_shapes(group):
                if shape[0] not in ("-g", "--global", "--root"):
                    continue
                invocation = _parse_invocation(gate, [*path, *shape, name])
                assert invocation is not None and invocation.path == (*path, name), shape
                assert scope_and_root(invocation.params) == (False, None), (path, shape, name)
                checked += 1

    assert checked > 0


@pytest.mark.parametrize(
    ("unfinished", "dry_run"),
    [(True, False), (False, False), (True, True)],
    ids=["unfinished", "clean", "dry-run-unfinished"],
)
def test_a_watch_recompile_off_the_command_thread_is_gated(
    tmp_path, monkeypatch, unfinished: bool, dry_run: bool
) -> None:
    """#6467 review: ``compile --watch`` recompiles on the observer's thread, which has
    no Click context; each recompile still runs the command's gate under the lock."""
    import threading
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from apm_cli.commands.compile.watcher import APMFileHandler

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    monkeypatch.chdir(tmp_path)
    checks: list[str] = []

    def gate() -> None:
        checks.append(threading.current_thread().name)
        if unfinished:
            raise SystemExit(1)

    logger = SimpleNamespace(
        progress=MagicMock(), success=MagicMock(), error=MagicMock(), warning=MagicMock()
    )
    with click.Context(click.Command("compile")) as ctx:
        ctx.meta["apm.lifecycle_recheck"] = gate
        handler = APMFileHandler("AGENTS.md", None, False, dry_run, logger)
    observer = threading.Thread(target=handler._recompile, args=("apm.yml",), name="observer")
    observer.start()
    observer.join(60)

    assert checks == ["observer"]
    recompiled = any("File changed" in str(c) for c in logger.progress.call_args_list)
    assert recompiled is not unfinished


def test_the_recheck_after_compile_moved_into_its_root_reads_the_same_workspaces(
    tmp_path, monkeypatch
) -> None:
    """#6467 review: ``compile --root deploy`` moves into ``deploy`` before it takes the
    lock; the recheck there still reads S/deploy (and S), never S/deploy/deploy, and the
    user workspace its pre-compile scripts read (#6649 FVmzB)."""
    from apm_cli.cli import _parse_invocation, cli
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.unfinished_install import candidate_workspaces

    source = tmp_path / "S"
    (source / "deploy").mkdir(parents=True)
    gate = click.Context(cli, info_name="apm", resilient_parsing=True)
    argv = ["compile", "--root", "deploy"]

    def workspaces() -> list:
        invocation = _parse_invocation(gate, argv)
        assert invocation is not None
        return candidate_workspaces(invocation.path, invocation.params, source)

    monkeypatch.chdir(source)
    first = workspaces()
    monkeypatch.chdir(source / "deploy")  # compile_root_redirect, before the lock
    again = workspaces()

    assert [w for _, w, _ in first] == [source / "deploy", source, None]
    assert first[-1] == (InstallScope.USER, None, False)
    assert again == first


@pytest.mark.parametrize(
    ("record", "marker", "stops"),
    [(True, True, True), (True, False, False), (False, True, False)],
    ids=["marked-record", "pre-marker-record", "marker-only"],
)
def test_the_gate_reads_apm_home_only_for_a_workspace_an_install_marked(
    tmp_path, monkeypatch, record: bool, marker: bool, stops: bool
) -> None:
    """#6467 (list.ci_isolation): a reader stats the project's marker first.

    A dead install's record with its marker stops the reader. A record an older APM
    left without a marker no longer does (the next install still replays it), and a
    marker alone (a crash before the record, or after it settled) reads as clean.
    """
    from apm_cli.cli import _Invocation, _unfinished_advice
    from apm_cli.install.unfinished_marker import marker_path

    workspace, written = _unreadable_record(tmp_path, monkeypatch)
    if not record:
        written.unlink()
    if marker:
        marker_path(workspace).parent.mkdir(parents=True)
        marker_path(workspace).write_bytes(b"")
    monkeypatch.chdir(workspace)

    advice = _unfinished_advice(_Invocation(("compile",), {}), str(workspace), stops=True)

    assert (advice is not None) is stops, advice
    assert written.exists() is record


def test_the_orphaned_store_leaves_no_listener_at_the_write_seam(tmp_path, monkeypatch) -> None:
    """#6467 review: the simulated dead install stops listening, so a later write in this
    process is never journaled into its store."""
    from apm_cli.integration import write_seam

    project, store = _orphaned_store(tmp_path, monkeypatch)

    def contents() -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in store.rglob("*") if p.is_file()}

    before = contents()
    later = project / ".github" / "agents" / "b.md"

    write_seam.write_text_lf(later, "later\n")

    assert later.read_text(encoding="utf-8") == "later\n"
    assert contents() == before


def test_a_root_through_a_link_names_the_folder_the_command_writes(tmp_path) -> None:
    """#6467 review: ``--root link/..`` with S/link -> T/child names the folder a write
    through that path lands in: T on POSIX (the link is followed), S on Windows (``..``
    is resolved first). The gate checks that folder, observed through a real write."""
    import os

    from apm_cli.install.unfinished_install import candidate_workspaces

    source, target = tmp_path / "S", tmp_path / "T"
    (target / "child").mkdir(parents=True)
    source.mkdir()
    (source / "link").symlink_to(target / "child", target_is_directory=True)
    with open(os.path.join(source, "link", "..", "probe"), "w", encoding="ascii") as handle:
        handle.write("written through --root\n")  # the OS resolves the path as the command

    [(_, workspace, deploys)] = candidate_workspaces(("compile",), {"root": "link/.."}, source)[:1]

    assert deploys
    assert (workspace / "probe").read_text(encoding="ascii") == "written through --root\n"
    assert workspace == Path(os.path.realpath(os.path.join(source, "link", "..")))


def test_compile_into_another_root_stops_on_its_source_projects_unfinished_deploy(
    tmp_path, monkeypatch
) -> None:
    """#6649 review: ``compile --root D`` reads its source project's installed packages, so
    a dead install's deploy store there stops it; install's source stays manifest-only."""
    from apm_cli.cli import _Invocation, _unfinished_advice

    project, store = _orphaned_store(tmp_path, monkeypatch)
    clean = tmp_path / "D"
    clean.mkdir()
    monkeypatch.chdir(project)

    advice = _unfinished_advice(
        _Invocation(("compile",), {"root": str(clean)}), str(project), stops=True
    )

    assert advice is not None and "An interrupted install left its deploy journal" in advice
    assert store.is_dir()


def test_a_reader_stopped_by_an_unfinished_install_prints_an_error_line(
    tmp_path, monkeypatch
) -> None:
    """#6668 remedy inventory (finding (a)): the stop is an error and reads as one, with
    the [x] status symbol every other CLI error carries."""
    from apm_cli.cli import cli
    from apm_cli.install.unfinished_marker import marker_path

    workspace, _record = _unreadable_record(tmp_path, monkeypatch)
    marker = marker_path(workspace)
    marker.parent.mkdir(parents=True)
    marker.touch()
    (workspace / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(workspace)

    result = CliRunner().invoke(cli, ["list"])

    assert result.exit_code == 1, result.output
    stop = next(line for line in result.output.splitlines() if "An interrupted" in line)
    assert stop.startswith("[x] "), result.output


@pytest.mark.parametrize(("user", "remedy"), [(False, "'apm install'"), (True, "'apm install -g'")])
def test_the_remedy_for_an_unreadable_record_runs_in_its_scope(
    tmp_path, monkeypatch, user: bool, remedy: str
) -> None:
    """#6649 (b): one catalog entry, in the scope that replays the record: a user-scope
    record's remedy is `apm install -g`, which reads the user workspace."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.unfinished_install import unfinished_install_advice

    workspace, _record = _unreadable_record(tmp_path, monkeypatch)
    scope = InstallScope.USER if user else InstallScope.PROJECT

    advice = unfinished_install_advice(scope, workspace, stops=True)

    assert advice is not None and f"Run {remedy} to continue." in advice, advice


def test_apm_doctor_stops_on_an_unfinished_install(tmp_path, monkeypatch) -> None:
    """#6649 review (cli.py:617): `apm doctor` reads the project's manifest and installed
    packages, so it is a reader the gate stops like the others."""
    from apm_cli.cli import cli
    from apm_cli.install.unfinished_marker import marker_path

    workspace, _record = _unreadable_record(tmp_path, monkeypatch)
    marker = marker_path(workspace)
    marker.parent.mkdir(parents=True)
    marker.touch()
    (workspace / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(workspace)

    result = CliRunner().invoke(cli, ["doctor"])

    assert result.exit_code == 1, result.output
    assert "An interrupted" in result.output, result.output


@pytest.mark.parametrize(
    "argv",
    [
        ["find", ".github/prompts/p.prompt.md"],
        ["profile", "apply", "mine"],
        ["profile", "apply", "mine", "--dry-run"],
        ["profile", "reset"],
    ],
)
def test_find_and_profile_checkout_commands_stop_on_an_unfinished_install(
    tmp_path, monkeypatch, argv
) -> None:
    """#6649 review (cli.py:617): `find` and `profile apply`/`reset` read the checkout's
    lockfile and installed packages, so the gate stops them like every other reader."""
    from apm_cli.cli import cli
    from apm_cli.install.unfinished_marker import marker_path

    workspace, _record = _unreadable_record(tmp_path, monkeypatch)
    marker = marker_path(workspace)
    marker.parent.mkdir(parents=True)
    marker.touch()
    (workspace / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(workspace)

    result = CliRunner().invoke(cli, argv)

    assert result.exit_code == 1, result.output
    assert "An interrupted" in result.output, result.output


def test_profile_save_reads_no_checkout_and_is_not_stopped(tmp_path, monkeypatch) -> None:
    """#6649 review (cli.py:617) control: `profile save` changes no project, so an
    unfinished install in the checkout never stops it."""
    from apm_cli.cli import cli
    from apm_cli.install.unfinished_marker import marker_path

    workspace, _record = _unreadable_record(tmp_path, monkeypatch)
    marker = marker_path(workspace)
    marker.parent.mkdir(parents=True)
    marker.touch()
    (workspace / "skills").mkdir()
    monkeypatch.chdir(workspace)

    result = CliRunner().invoke(cli, ["profile", "save", "mine", str(workspace / "skills")])

    assert "An interrupted" not in result.output, result.output


@pytest.mark.skipif(
    sys.platform == "win32" or getattr(__import__("os"), "geteuid", lambda: 0)() == 0,
    reason="POSIX permissions, as a non-root user",
)
def test_an_unsearchable_apm_modules_still_stops_the_reader(tmp_path, monkeypatch) -> None:
    """#6649 review (unfinished_marker.py:37): only a missing marker is clean. When
    apm_modules cannot be searched, the marker probe fails closed and the gate stops
    the reader on the unfinished install it cannot rule out."""
    from apm_cli.cli import cli
    from apm_cli.install.unfinished_marker import marker_path

    workspace, _record = _unreadable_record(tmp_path, monkeypatch)
    marker = marker_path(workspace)
    marker.parent.mkdir(parents=True)
    marker.touch()
    (workspace / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(workspace)
    marker.parent.chmod(0)
    try:
        result = CliRunner().invoke(cli, ["list"])
    finally:
        marker.parent.chmod(0o755)

    assert result.exit_code == 1, result.output
    assert "An interrupted" in result.output, result.output


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_the_gate_pre_check_finds_every_marked_workspace_an_invocation_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 (QL I/C): before parsing or importing anything, the gate stats the folders an
    invocation may read: an unmarked run is cleared, and the current folder's marker, a
    --root folder's, a linked apm_modules and the user workspace's each send it on."""
    from apm_cli.cli import _may_read_marked
    from apm_cli.core.scope import UNFINISHED_MARKER

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    project, deploy, store = tmp_path / "project", tmp_path / "deploy", tmp_path / "store"
    for folder in (project, deploy, store):
        folder.mkdir()
    user = tmp_path / "home" / "apm_modules"

    assert not _may_read_marked("list", [], str(project))
    (deploy / "apm_modules").mkdir()
    (deploy / "apm_modules" / UNFINISHED_MARKER).write_text("", encoding="utf-8")
    assert _may_read_marked("compile", ["--root", str(deploy)], str(project))
    assert _may_read_marked("compile", [f"--root={deploy}"], str(project))
    assert not _may_read_marked("compile", [], str(project))
    assert _may_read_marked("lock", [], str(project))
    (project / "apm_modules").symlink_to(store, target_is_directory=True)
    assert _may_read_marked("list", [], str(project))
    (project / "apm_modules").unlink()
    user.mkdir(parents=True)
    (user / UNFINISHED_MARKER).write_text("", encoding="utf-8")
    assert _may_read_marked("deps", ["list", "-g"], str(project))


def test_the_gate_pre_check_probes_apm_home_only_for_a_command_that_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (cli.py:693; red at 457eeb48: every command stat'd APM home's
    apm_modules): with only the user workspace marked, a project-only command is cleared
    without probing APM home, and each command that reads the user workspace is sent on."""
    from apm_cli.cli import _may_read_marked
    from apm_cli.core.scope import UNFINISHED_MARKER

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CI", "true")  # in CI, apm list reads the project only
    project = tmp_path / "project"
    project.mkdir()
    user = tmp_path / "home" / "apm_modules"
    user.mkdir(parents=True)
    (user / UNFINISHED_MARKER).write_text("", encoding="utf-8")

    for verb, args in (
        ("list", []),
        ("audit", ["--ci"]),
        ("deps", ["list"]),
        # #6342 review (scope.py:499): a "-g" after "--" is an argument, never the flag,
        # so it authorizes no user-scope probe in CI.
        ("list", ["--", "-g"]),
        ("deps", ["list", "--", "-g"]),
    ):
        assert not _may_read_marked(verb, args, str(project)), (verb, args)
    for verb, args in (
        ("compile", []),  # its pre-compile scripts read the user apm.yml (#6649 review)
        ("deps", ["list", "-g"]),
        ("deps", ["list", "-gf", "json"]),
        ("deps", ["list", "--all"]),
        ("compile", ["--global"]),
        ("approve", ["delta"]),
        ("deny", ["--user", "delta"]),
        ("lifecycle", ["validate"]),
        ("view", ["--file", "--", "-g"]),  # "--" is the --file value (#6649 review)
    ):
        assert _may_read_marked(verb, args, str(project)), (verb, args)
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    for name in CI_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    assert _may_read_marked("list", [], str(project)), "outside CI, apm list reads both scopes"


@pytest.mark.parametrize("marked", [True, False], ids=["user-marked", "nothing-marked"])
def test_plain_compile_stops_on_an_unfinished_user_install_before_its_scripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marked: bool
) -> None:
    """#6649 review (scope.py:490): plain ``apm compile`` fires pre-compile scripts,
    which read ``$APM_HOME/apm.yml``. With only an install in the user workspace
    unfinished, it stops before any script runs; with nothing marked it is not stopped."""
    from apm_cli.cli import cli
    from apm_cli.install.manifest_journal import manifest_record_path
    from apm_cli.install.unfinished_marker import marker_path

    home, project = tmp_path / "home", tmp_path / "project"
    for folder in (home, project):
        folder.mkdir()
    monkeypatch.setenv("APM_HOME", str(home))
    monkeypatch.setenv("CI", "true")
    ran = tmp_path / "user-script-ran"
    (home / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\n"
        "lifecycle:\n  pre-compile:\n    - type: command\n"
        f'      run: "touch {ran.as_posix()}"\n',
        encoding="utf-8",
    )
    (project / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    if marked:
        record = manifest_record_path(home)
        record.parent.mkdir(parents=True)
        record.write_text("{not json", encoding="utf-8")
        marker_path(home).parent.mkdir(parents=True)
        marker_path(home).touch()
    monkeypatch.chdir(project)

    result = CliRunner().invoke(cli, ["compile"])

    assert ("An interrupted" in result.output) is marked, result.output
    if marked:
        assert result.exit_code == 1, result.output
        assert not ran.exists(), result.output


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_root_through_a_link_is_checked_where_the_command_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (cli.py:698; red at 457eeb48: the pre-check probed S, not T):
    S/link -> T/child, so ``apm compile --root link/..`` writes into T. With only T's
    install unfinished, compile stops and writes nothing there."""
    from apm_cli.cli import cli
    from apm_cli.install.manifest_journal import manifest_record_path
    from apm_cli.install.unfinished_marker import marker_path

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    source, target = tmp_path / "S", tmp_path / "T"
    (target / "child").mkdir(parents=True)
    source.mkdir()
    (source / "link").symlink_to(target / "child", target_is_directory=True)
    (source / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    record = manifest_record_path(target)
    record.parent.mkdir(parents=True)
    record.write_text("{not json", encoding="utf-8")
    marker = marker_path(target)
    marker.parent.mkdir(parents=True)
    marker.touch()
    before = sorted(p.name for p in target.iterdir())
    monkeypatch.chdir(source)

    result = CliRunner().invoke(cli, ["compile", "--root", "link/.."])

    assert result.exit_code == 1, result.output
    assert "An interrupted" in result.output, result.output
    assert sorted(p.name for p in target.iterdir()) == before


def test_the_gate_leaves_the_home_manifest_warning_to_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (cli.py:803; red at 77a4d239: the gate's discovery printed it too):
    ``apm lock`` from a folder below a home holding a stray apm.yml says "Not using"
    exactly once, from the command, however often the gate looks for the project."""
    from apm_cli.cli import cli

    home = tmp_path / "home"
    fresh = home / "work" / "fresh"
    fresh.mkdir(parents=True)
    (home / "apm.yml").write_text("name: stray\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    monkeypatch.chdir(fresh)

    result = CliRunner().invoke(cli, ["lock"])

    assert " ".join(result.output.split()).count("Not using") == 1, result.output


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_reader_through_a_linked_apm_yml_stops_on_the_install_its_folder_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (cli.py:696; red at df50c2a6: S was checked, T never): S/apm.yml links
    to T/apm.yml and an install killed in T marked only T. ``apm compile`` from S reads
    that apm.yml, so both the pre-check and the full check stop on T's install."""
    from apm_cli.cli import _may_read_marked, cli
    from apm_cli.install.manifest_journal import manifest_record_path
    from apm_cli.install.unfinished_marker import marker_path

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CI", "true")
    source, target = tmp_path / "S", tmp_path / "T"
    source.mkdir()
    target.mkdir()
    (target / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    (source / "apm.yml").symlink_to(target / "apm.yml")
    record = manifest_record_path(target)
    record.parent.mkdir(parents=True)
    record.write_text("{not json", encoding="utf-8")
    marker_path(target).parent.mkdir(parents=True)
    marker_path(target).touch()
    monkeypatch.chdir(source)

    assert _may_read_marked("compile", [], str(source))
    result = CliRunner().invoke(cli, ["compile"])

    assert result.exit_code == 1, result.output
    assert "An interrupted" in result.output, result.output
    assert not (source / "AGENTS.md").exists() and not (target / "AGENTS.md").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_user_scope_reader_through_a_linked_user_apm_yml_stops_on_its_folders_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (cli.py:713; red at 46f373e5: APM home was checked, T never):
    $APM_HOME/apm.yml links to T/apm.yml and an add killed in T marked only T.
    ``apm compile -g`` from an unrelated folder reads that apm.yml, so both the
    pre-check and the full check stop on T's install."""
    from apm_cli.cli import _may_read_marked, cli
    from apm_cli.install.manifest_journal import manifest_record_path
    from apm_cli.install.unfinished_marker import marker_path

    home, target, clean = tmp_path / "home", tmp_path / "T", tmp_path / "clean"
    for folder in (home, target, clean):
        folder.mkdir()
    monkeypatch.setenv("APM_HOME", str(home))
    (target / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    (home / "apm.yml").symlink_to(target / "apm.yml")
    record = manifest_record_path(target)
    record.parent.mkdir(parents=True)
    record.write_text("{not json", encoding="utf-8")
    marker_path(target).parent.mkdir(parents=True)
    marker_path(target).touch()
    monkeypatch.chdir(clean)

    assert _may_read_marked("compile", ["-g"], str(clean))
    result = CliRunner().invoke(cli, ["compile", "-g"])

    assert result.exit_code == 1, result.output
    assert "An interrupted" in result.output, result.output
    assert not any(clean.iterdir()) and not (target / "AGENTS.md").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_reader_sharing_a_linked_apm_yml_not_named_apm_yml_stops_on_the_other_projects_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (unfinished_install.py:73): P1/apm.yml and P2/apm.yml both link to
    T/shared.yml. An install in P1 published through the link and died, which marked T,
    not P2. ``apm compile`` from P2 reads that shared file, so it stops on P1's install:
    T's marker lists the record, whatever name the shared file has."""
    from apm_cli.cli import cli
    from apm_cli.install.locking import release_record_owner
    from apm_cli.install.manifest_journal import (
        ManifestJournal,
        forget_invocation_state,
        publish_staged_manifest,
    )

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CI", "true")
    first, second, target = tmp_path / "P1", tmp_path / "P2", tmp_path / "T"
    for folder in (first, second, target):
        folder.mkdir()
    prior = b"name: proj\nversion: 1.0.0\n"
    (target / "shared.yml").write_bytes(prior)
    (first / "apm.yml").symlink_to(target / "shared.yml")
    (second / "apm.yml").symlink_to(target / "shared.yml")
    killed = ManifestJournal(first / "apm.yml", first, prior, ["./x"])
    killed.publish(prior.decode() + "dependencies:\n  apm: [./x]\n")
    publish_staged_manifest(killed)  # the shared file changed; the lock never did
    forget_invocation_state()
    release_record_owner(killed.path)  # its process is dead
    monkeypatch.chdir(second)

    result = CliRunner().invoke(cli, ["compile"])

    assert result.exit_code == 1, result.output
    assert "An interrupted" in result.output, result.output
    assert not (second / "AGENTS.md").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_the_printed_install_clears_a_torn_record_the_shared_link_target_lists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (manifest_journal.py:741): P1/apm.yml and P2/apm.yml both link to
    T/shared.yml, and P1's install died and tore its record, which T's marker lists. A
    reader in P2 prints ``apm install``; that install sets T's torn record aside too, so
    the next reader passes instead of stopping again."""
    from apm_cli.cli import cli
    from apm_cli.install.locking import release_record_owner
    from apm_cli.install.manifest_journal import (
        ManifestJournal,
        forget_invocation_state,
        publish_staged_manifest,
    )

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CI", "true")
    first, second, target = tmp_path / "P1", tmp_path / "P2", tmp_path / "T"
    for folder in (first, second, target):
        folder.mkdir()
    prior = b"name: proj\nversion: 1.0.0\n"
    (target / "shared.yml").write_bytes(prior)
    (first / "apm.yml").symlink_to(target / "shared.yml")
    (second / "apm.yml").symlink_to(target / "shared.yml")
    killed = ManifestJournal(first / "apm.yml", first, prior, ["./x"])
    killed.publish(prior.decode() + "description: changed\n")
    publish_staged_manifest(killed)  # the shared file changed; the lock never did
    killed.path.write_bytes(b"{not json\n")  # the kill tore the record
    forget_invocation_state()
    release_record_owner(killed.path)  # its process is dead
    monkeypatch.chdir(second)

    stopped = CliRunner().invoke(cli, ["compile"])
    assert stopped.exit_code == 1 and "apm install" in stopped.output, stopped.output
    remedy = CliRunner().invoke(cli, ["install"])
    forget_invocation_state()
    again = CliRunner().invoke(cli, ["compile"])

    assert "An interrupted" not in again.output, (remedy.output, again.output)
    assert not killed.path.exists(), "the torn record was never set aside"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_install_reads_and_writes_nothing_through_a_link_targets_linked_apm_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (manifest_journal.py:741, QL containment): P2/apm.yml links to
    T/shared.yml and T's apm_modules is a link. Its marker is never read through the
    link, so install sets nothing aside, renames nothing and writes nothing there."""
    from apm_cli.cli import cli
    from apm_cli.install.manifest_journal import manifest_record_path
    from apm_cli.install.unfinished_marker import marker_path

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CI", "true")
    second, target, elsewhere = tmp_path / "P2", tmp_path / "T", tmp_path / "elsewhere"
    for folder in (second, target, elsewhere):
        folder.mkdir()
    (target / "shared.yml").write_bytes(b"name: proj\nversion: 1.0.0\n")
    (second / "apm.yml").symlink_to(target / "shared.yml")
    (target / "apm_modules").symlink_to(elsewhere, target_is_directory=True)
    torn = manifest_record_path(tmp_path / "P1")
    torn.parent.mkdir(parents=True)
    torn.write_bytes(b"{not json\n")
    marker = marker_path(target)  # behind the link: elsewhere/<marker>
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(f"\n{torn}\n", encoding="utf-8")
    before = {
        p.relative_to(elsewhere).as_posix(): p.read_bytes()
        for p in elsewhere.rglob("*")
        if p.is_file()
    }
    monkeypatch.chdir(second)

    result = CliRunner().invoke(cli, ["install"])

    after = {
        p.relative_to(elsewhere).as_posix(): p.read_bytes()
        for p in elsewhere.rglob("*")
        if p.is_file()
    }
    assert after == before, result.output
    assert torn.read_bytes() == b"{not json\n", result.output
    assert not list(torn.parent.glob(f"{torn.name}.unreadable*")), result.output


def _unpack_into_an_unfinished_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, Path]:
    """``(destination, its lockfile, a bundle elsewhere)``: an install died in the
    destination; the bundle is never read, since the gate stops first."""
    from apm_cli.install.unfinished_marker import marker_path

    destination, _record = _unreadable_record(tmp_path, monkeypatch)
    monkeypatch.setenv("CI", "true")
    (destination / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    lock = destination / "apm.lock.yaml"
    lock.write_bytes(b"lockfile_version: '1'\ndependencies: []\n")
    marker_path(destination).parent.mkdir(parents=True)
    marker_path(destination).touch()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    bundle = elsewhere / "bundle.tar.gz"
    bundle.write_bytes(b"not read: the gate stops first")
    return destination, lock, bundle


@pytest.mark.parametrize(
    "spelling",
    [
        lambda d: ["--output", d],
        lambda d: [f"--output={d}"],
        lambda d: ["-o", d],
        lambda d: [f"-o{d}"],
        None,
    ],
    ids=["long-space", "long-equals", "short-space", "short-attached", "default-cwd"],
)
def test_unpack_stops_on_an_unfinished_install_in_its_output_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling
) -> None:
    """#6649 review (cli.py:638, :695): ``apm unpack B --output D`` reads D's state and
    writes D's lockfile, so an install that died in D stops it before any read, whatever
    folder it runs from and however Click is given D, and D's lockfile keeps its bytes.
    With no --output, D is the current folder."""
    from apm_cli.cli import cli

    destination, lock, bundle = _unpack_into_an_unfinished_install(tmp_path, monkeypatch)
    monkeypatch.chdir(destination if spelling is None else bundle.parent)
    output = [] if spelling is None else spelling(str(destination))

    result = CliRunner().invoke(cli, ["unpack", str(bundle), *output])

    assert result.exit_code == 1, result.output
    assert "An interrupted" in result.output, result.output
    assert lock.read_bytes() == b"lockfile_version: '1'\ndependencies: []\n"


@pytest.mark.parametrize("through_link", [True, False], ids=["link-dotdot", "plain-path"])
def test_unpack_stops_on_the_folder_its_output_resolves_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, through_link: bool
) -> None:
    """#6649 review (unfinished_install.py, _named_destination): with ``S/link`` pointing
    at ``T/child``, ``--output S/link/..`` writes into T, since the OS resolves ``..``
    after the link. The gate checks that folder (realpath, as ``--root``), not the S a
    lexical normalization names; a plain path is gated as before."""
    from apm_cli.cli import cli

    destination, lock, bundle = _unpack_into_an_unfinished_install(tmp_path, monkeypatch)
    output = str(destination)
    if through_link:
        if sys.platform == "win32":
            pytest.skip("symlinks need privileges on Windows runners")
        (destination / "child").mkdir()
        side = tmp_path / "S"
        side.mkdir()
        (side / "link").symlink_to(destination / "child", target_is_directory=True)
        output = os.path.join(str(side), "link", "..")
    monkeypatch.chdir(bundle.parent)

    result = CliRunner().invoke(cli, ["unpack", str(bundle), "--output", output])

    assert result.exit_code == 1, result.output
    assert "An interrupted" in result.output, result.output
    assert lock.read_bytes() == b"lockfile_version: '1'\ndependencies: []\n"


@pytest.mark.parametrize(
    ("argv", "stops"),
    [(["config"], True), (["config", "list"], False)],
    ids=["bare-config-reads-apm-yml", "config-list-reads-global-settings"],
)
def test_bare_config_stops_on_an_unfinished_install_and_its_subcommands_do_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str], stops: bool
) -> None:
    """#6649 review (cli.py:617): bare ``apm config`` prints the project's apm.yml, so it
    stops on an install that died there. ``apm config list`` and the other subcommands
    read APM's global settings, never the project, so they run."""
    from apm_cli.cli import cli
    from apm_cli.install.unfinished_marker import marker_path

    workspace, _record = _unreadable_record(tmp_path, monkeypatch)
    monkeypatch.setenv("CI", "true")
    (workspace / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    marker_path(workspace).parent.mkdir(parents=True)
    marker_path(workspace).touch()
    monkeypatch.chdir(workspace)

    result = CliRunner().invoke(cli, argv)

    assert ("An interrupted" in result.output) is stops, result.output
    assert (result.exit_code == 1) is stops, result.output
