"""SIGTERM reaches APM commands as an interrupt, like Ctrl+C (#3676)."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.core.termination import request_termination

pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="POSIX signals"),
    pytest.mark.promise("P-LAW-transaction.committed_command_finishes"),
]
pytest_plugins = ["pytester"]

_PROBE = textwrap.dedent(
    """
    import os, signal, sys, time
    import apm_cli.cli as entry

    def fake_cli(obj, **_kwargs):
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)
        except KeyboardInterrupt:
            print("interrupted", signal.getsignal(signal.SIGTERM) == signal.SIG_DFL)
            sys.stdout.flush()
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)
        print("not interrupted")

    entry.cli = fake_cli
    entry.main()
    """
)


def test_sigterm_interrupts_once_then_terminates() -> None:
    probe = subprocess.run(
        (sys.executable, "-c", _PROBE),
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert probe.stdout.strip() == "interrupted True", probe.stdout + probe.stderr
    assert probe.returncode == -signal.SIGTERM


_EXPAND_PROBE = textwrap.dedent(
    """
    import apm_cli.cli as entry

    def recording_cli(**kwargs):
        print(sorted(kwargs.items()))

    entry.cli = recording_cli
    entry.main()
    """
)


def test_main_does_not_glob_expand_arguments_on_windows() -> None:
    """`--skill '*'` must reach APM as `*` on Windows too (#4407)."""
    probe = subprocess.run(
        (sys.executable, "-c", _EXPAND_PROBE),
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert probe.returncode == 0, probe.stdout + probe.stderr
    assert probe.stdout.strip() == "[('obj', {}), ('windows_expand_args', False)]"


def _local_package_project(root: Path) -> None:
    (root / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ntargets:\n  - copilot\n", encoding="utf-8"
    )
    (root / ".github").mkdir()
    instructions = root / "pkg" / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (root / "pkg" / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    (instructions / "x.instructions.md").write_text(
        "---\ndescription: x\napplyTo: '**'\n---\nx\n", encoding="utf-8"
    )


def _sigterm_after_the_lockfile_commits(monkeypatch: pytest.MonkeyPatch, *, dropped: bool) -> list:
    """SIGTERM right after apm.lock.yaml commits, delivered or dropped by a finalizer."""
    import apm_cli.deps.lockfile_write_authority as authority

    replace = os.replace
    closed: list[str] = []

    def signal() -> None:
        click.get_current_context().find_root().call_on_close(lambda: closed.append("closed"))
        with contextlib.suppress(KeyboardInterrupt) if dropped else contextlib.nullcontext():
            request_termination()

    def arm_after_commit(source: str, destination: str) -> None:
        replace(source, destination)
        key = Path(destination)
        if key.name == "apm.lock.yaml" and authority.has_staged_lockfile(key) and not closed:
            closed.append("armed")
            authority.after_lockfile_commit(signal, first=True)

    monkeypatch.setattr(os, "replace", arm_after_commit)
    return closed


@pytest.mark.parametrize("command", ["install", "uninstall"])
def test_a_sigterm_after_the_lockfile_commit_exits_like_a_delivered_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """Delivered or dropped after the lockfile commit, a SIGTERM never rolls back: apm.yml,
    lockfile and deployed files agree, and the exit and stderr match (#6457)."""
    outcomes = []
    for dropped in (False, True):
        root = tmp_path / str(dropped)
        root.mkdir()
        _local_package_project(root)
        monkeypatch.chdir(root)
        monkeypatch.setenv("APM_HOME", str(root / "home"))
        if command == "uninstall":
            assert CliRunner().invoke(cli, ["install", "./pkg"]).exit_code == 0
        with monkeypatch.context() as patch:
            closed = _sigterm_after_the_lockfile_commits(patch, dropped=dropped)
            result = CliRunner().invoke(cli, [command, "./pkg"])
        manifest = "pkg" in (root / "apm.yml").read_text(encoding="utf-8")
        locked = "pkg" in (root / "apm.lock.yaml").read_text(encoding="utf-8")
        deployed = (root / ".github" / "instructions" / "x.instructions.md").exists()
        assert manifest == locked == deployed == (command == "install"), result.output
        assert closed == ["armed", "closed"]  # other close callbacks still run
        outcomes.append((result.exit_code, result.stderr.strip().splitlines()[-1]))
        # The next command in the same process starts clean.
        assert CliRunner().invoke(cli, ["install"]).exit_code == 0

    assert outcomes[0] == outcomes[1]
    assert outcomes[0] == (1, "Aborted!")  # interrupted at the CLI close, after it completed


def test_a_dropped_sigterm_on_a_command_that_writes_nothing_exits_like_a_delivered_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``apm list`` commits no lockfile: a SIGTERM a finalizer dropped still ends it as
    interrupted, with the exit and stderr a delivered one gives (#6457)."""
    _local_package_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    outcomes = []
    for dropped in (False, True):

        def signal_on_entry(_mode: object, dropped: bool = dropped) -> None:
            with contextlib.suppress(KeyboardInterrupt) if dropped else contextlib.nullcontext():
                request_termination()

        with monkeypatch.context() as patch:
            patch.setattr("apm_cli.core.output_mode.configure_output_mode", signal_on_entry)
            result = CliRunner().invoke(cli, ["list"])
        outcomes.append((result.exit_code, result.stderr.strip().splitlines()[-1:]))

    assert outcomes[0] == outcomes[1]
    assert outcomes[0][0] != 0


def test_a_failing_exit_keeps_its_code_over_a_deferred_sigterm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A command already exiting with a failure (a usage error, 2) keeps that code (#6457)."""
    from apm_cli.core.termination import note_durable_commit

    monkeypatch.chdir(tmp_path)

    def defer_on_entry(_mode: object) -> None:
        note_durable_commit()  # as after a lockfile commit
        request_termination()

    monkeypatch.setattr("apm_cli.core.output_mode.configure_output_mode", defer_on_entry)
    result = CliRunner().invoke(cli, ["list", "--no-such-option"])

    assert result.exit_code == 2, result.output
    assert "No such option" in result.stderr


def _apm_main(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, *argv: str):
    """Run apm through ``cli.main``, which routes the signals, and restore them after."""
    import apm_cli.cli as entry

    monkeypatch.setattr(sys, "argv", ["apm", *argv])
    monkeypatch.setattr(sys, "stdout", sys.stdout)  # main() wraps both in the masker
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    saved = {num: signal.getsignal(num) for num in (signal.SIGINT, signal.SIGTERM)}
    try:
        with pytest.raises(SystemExit) as exited:
            entry.main()
    finally:
        for num, handler in saved.items():
            signal.signal(num, handler)
    return exited.value.code, capsys.readouterr().err.strip().splitlines()[-1]


def _ctrl_c_at_the_lockfile_commit(
    monkeypatch: pytest.MonkeyPatch, *, after: bool, twice: bool = False
) -> list[str]:
    """Press Ctrl+C right before apm.lock.yaml is replaced, or right after it committed."""
    import apm_cli.deps.lockfile_write_authority as authority

    replace, seen = os.replace, []

    def ctrl_c() -> None:
        signal.raise_signal(signal.SIGINT)
        seen.append("deferred")
        if twice:
            try:
                signal.raise_signal(signal.SIGINT)
            except KeyboardInterrupt:
                seen.append("stopped")
                raise

    def at_the_commit(source: str, destination: str) -> None:
        key = Path(destination)
        lockfile = key.name == "apm.lock.yaml" and authority.has_staged_lockfile(key) and not seen
        if lockfile and not after:
            seen.append("before")
            signal.raise_signal(signal.SIGINT)
        replace(source, destination)
        if lockfile and after:
            seen.append("committed")
            authority.after_lockfile_commit(ctrl_c, first=True)

    monkeypatch.setattr(os, "replace", at_the_commit)
    return seen


def _installed(root: Path) -> tuple[bool, bool, bool]:
    lock = root / "apm.lock.yaml"
    return (
        "pkg" in (root / "apm.yml").read_text(encoding="utf-8"),
        lock.exists() and "pkg" in lock.read_text(encoding="utf-8"),
        (root / ".github" / "instructions" / "x.instructions.md").exists(),
    )


@pytest.fixture
def _package_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _local_package_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    return tmp_path


def test_ctrl_c_after_the_lockfile_commit_finishes_the_install(
    _package_project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Once apm.lock.yaml is on disk, Ctrl+C no longer rolls apm.yml back: the install
    finishes with manifest, lockfile and deployed files in agreement (#6519)."""
    seen = _ctrl_c_at_the_lockfile_commit(monkeypatch, after=True)

    outcome = _apm_main(monkeypatch, capsys, "install", "./pkg")

    assert _installed(_package_project) == (True, True, True)
    assert seen == ["committed", "deferred"]
    assert outcome == (1, "Aborted!")  # Ctrl+C's exit, as the control below shows


def test_ctrl_c_before_the_lockfile_commit_still_rolls_back(
    _package_project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Control: before the commit Ctrl+C interrupts at once and rolls back, as it always
    did, and exits 1 with "Aborted!" (#6519)."""
    seen = _ctrl_c_at_the_lockfile_commit(monkeypatch, after=False)

    outcome = _apm_main(monkeypatch, capsys, "install", "./pkg")

    assert seen == ["before"]
    assert _installed(_package_project) == (False, False, False)
    assert outcome == (1, "Aborted!")


def test_a_second_ctrl_c_after_the_lockfile_commit_stops_at_once(
    _package_project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """The first Ctrl+C after the commit lets the install finish; a second one interrupts
    immediately, as Ctrl+C always did (#6519)."""
    seen = _ctrl_c_at_the_lockfile_commit(monkeypatch, after=True, twice=True)

    outcome = _apm_main(monkeypatch, capsys, "install", "./pkg")

    assert seen == ["committed", "deferred", "stopped"]
    assert outcome == (1, "Aborted!")


def test_ctrl_c_while_the_termination_owner_is_half_initialised_interrupts_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mid-import of the owner nothing is durable yet: Ctrl+C interrupts at once (#6519)."""
    import types

    from apm_cli.cli import _interrupt_on_sigint

    half = types.ModuleType("apm_cli.core.termination")  # commit_durable not defined yet
    monkeypatch.setitem(sys.modules, "apm_cli.core.termination", half)
    raised: BaseException | None = None
    try:
        _interrupt_on_sigint(signal.SIGINT, None)
    except BaseException as exc:  # an AttributeError here is the bug
        raised = exc

    assert type(raised) is KeyboardInterrupt


def test_signals_while_the_credential_owner_is_half_initialised_still_unwind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#5490: SIGINT or SIGTERM landing mid-import of token_manager (in sys.modules,
    stop_live_credential_children not defined yet) still unwinds: Ctrl+C raises
    KeyboardInterrupt, and SIGTERM still reaches request_termination."""
    import types

    from apm_cli.cli import _interrupt_on_sigint, _interrupt_on_sigterm
    from apm_cli.core import termination

    half = types.ModuleType("apm_cli.core.token_manager")  # the kill helper not defined yet
    monkeypatch.setitem(sys.modules, "apm_cli.core.token_manager", half)
    raised: BaseException | None = None
    try:
        _interrupt_on_sigint(signal.SIGINT, None)
    except BaseException as exc:  # an AttributeError here is the bug
        raised = exc
    assert type(raised) is KeyboardInterrupt

    saved = signal.getsignal(signal.SIGTERM)
    raised = None
    try:
        _interrupt_on_sigterm(signal.SIGTERM, None)
    except BaseException as exc:  # an AttributeError here is the bug
        raised = exc
    finally:
        signal.signal(signal.SIGTERM, saved)
    assert type(raised) is KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):  # request_termination recorded the request
        termination.raise_if_terminated()


def test_a_lockfile_that_cannot_be_restored_is_named_in_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interrupted commit that cannot put the lockfile back says so; the command still
    exits as interrupted (#6457)."""
    _local_package_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    assert CliRunner().invoke(cli, ["install", "./pkg"]).exit_code == 0
    replace, locks = os.replace, []

    def drop_then_block_the_restore(source: str, destination: str) -> None:
        if Path(destination).name == "apm.lock.yaml":
            locks.append(destination)
            if len(locks) == 2:
                raise PermissionError(13, "Permission denied")
        replace(source, destination)
        if len(locks) == 1 and Path(destination).name == "apm.lock.yaml":
            with contextlib.suppress(KeyboardInterrupt):  # what Python does inside a finalizer
                request_termination()

    monkeypatch.setattr(os, "replace", drop_then_block_the_restore)
    result = CliRunner().invoke(cli, ["uninstall", "./pkg"])

    assert "Could not restore apm.lock.yaml: Permission denied" in result.stderr
    assert result.stderr.strip().splitlines()[-1] == "Aborted!"
    assert result.exit_code == 1


def test_a_sigterm_while_its_owner_is_still_importing_interrupts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A SIGTERM landing mid-import of the termination owner still interrupts (#6457)."""
    from apm_cli.cli import _interrupt_on_sigterm

    monkeypatch.setitem(sys.modules, "apm_cli.core.termination", None)  # import fails
    previous = signal.getsignal(signal.SIGTERM)
    raised: BaseException | None = None
    try:
        _interrupt_on_sigterm(signal.SIGTERM, None)
    except BaseException as exc:
        raised = exc
    finally:
        disposition = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, previous)

    assert type(raised) is KeyboardInterrupt
    assert disposition == signal.SIG_DFL  # a second SIGTERM still terminates


def test_a_swallowed_sigterm_while_its_owner_is_importing_stops_before_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dropped mid-import of its owner, a SIGTERM still stops the next commit (#6457)."""
    import importlib

    from apm_cli.cli import _interrupt_on_sigterm
    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        lockfile_write_scope,
        stage_lockfile,
    )

    monkeypatch.setitem(sys.modules, "apm_cli.core.termination", None)  # import in progress
    previous = signal.getsignal(signal.SIGTERM)
    try:
        with contextlib.suppress(KeyboardInterrupt):  # what Python does inside a finalizer
            _interrupt_on_sigterm(signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGTERM, previous)
    monkeypatch.delitem(sys.modules, "apm_cli.core.termination")
    importlib.import_module("apm_cli.core.termination")  # the interrupted import completes

    lock, interrupted = tmp_path / "apm.lock.yaml", False
    try:
        with lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(lock, "lockfile_version: '1'\n")
    except KeyboardInterrupt:
        interrupted = True
    assert interrupted
    assert not lock.exists()


def test_a_swallowed_sigterm_mid_import_under_python_m_stops_before_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under ``python -m apm_cli.cli`` the handler's globals are ``__main__``'s, not
    ``apm_cli.cli``'s: the request it marks must still reach the owner (#6457)."""
    import importlib
    import types

    import apm_cli.cli as entry
    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        lockfile_write_scope,
        stage_lockfile,
    )

    as_main = types.FunctionType(
        entry._interrupt_on_sigterm.__code__, {**vars(entry), "__name__": "__main__"}
    )
    monkeypatch.setitem(sys.modules, "apm_cli.core.termination", None)  # import in progress
    previous = signal.getsignal(signal.SIGTERM)
    try:
        with contextlib.suppress(KeyboardInterrupt):  # what Python does inside a finalizer
            as_main(signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGTERM, previous)
    monkeypatch.delitem(sys.modules, "apm_cli.core.termination")
    importlib.import_module("apm_cli.core.termination")  # the interrupted import completes

    lock, interrupted = tmp_path / "apm.lock.yaml", False
    try:
        with lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(lock, "lockfile_version: '1'\n")
    except KeyboardInterrupt:
        interrupted = True
    assert interrupted
    assert not lock.exists()


def test_a_sigterm_swallowed_while_its_owner_is_half_initialised_stops_before_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A SIGTERM landing after the owner's first lines ran but before request_termination
    exists is still adopted, so the next commit stops (#6457)."""
    import importlib.util
    import types

    from apm_cli.cli import _interrupt_on_sigterm
    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        lockfile_write_scope,
        stage_lockfile,
    )

    spec = importlib.util.find_spec("apm_cli.core.termination")
    source = Path(spec.origin).read_text(encoding="utf-8")
    head, tail = source.split("\ndef request_termination", 1)
    module = types.ModuleType(spec.name)
    module.__file__, module.__spec__ = spec.origin, spec
    monkeypatch.setitem(sys.modules, spec.name, module)
    exec(compile(head, spec.origin, "exec"), module.__dict__)  # noqa: S102 -- half initialised
    previous = signal.getsignal(signal.SIGTERM)
    try:
        with contextlib.suppress(KeyboardInterrupt):  # what Python does inside a finalizer
            _interrupt_on_sigterm(signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGTERM, previous)
    rest = compile("\ndef request_termination" + tail, spec.origin, "exec")
    exec(rest, module.__dict__)  # noqa: S102 -- the interrupted import completes

    lock, interrupted = tmp_path / "apm.lock.yaml", False
    try:
        with lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(lock, "lockfile_version: '1'\n")
    except KeyboardInterrupt:
        interrupted = True
    assert interrupted
    assert not lock.exists()


def test_a_request_after_a_mid_import_cell_is_cleared_from_the_restored_owner(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mid-import cell leaves ``apm_cli.core.termination`` naming its replacement while
    monkeypatch restores ``sys.modules``; the reset fixture must still clear the owner
    the next test's request lands on, or it leaks into every later test (#6457)."""
    import importlib

    import apm_cli.core

    name = "apm_cli.core.termination"
    owner = importlib.import_module(name)
    monkeypatch.setattr(apm_cli.core, "termination", owner)  # undo the inner re-import
    pytester.makeconftest("from tests.conftest import _forget_termination_request\n")
    pytester.makepyfile(
        f"""
        import contextlib, importlib, sys

        def test_a_mid_import_cell(monkeypatch):
            monkeypatch.setitem(sys.modules, {name!r}, None)
            monkeypatch.delitem(sys.modules, {name!r})
            importlib.import_module({name!r})

        def test_a_later_test_records_a_request():
            with contextlib.suppress(KeyboardInterrupt):
                importlib.import_module({name!r}).request_termination()
        """
    )
    result = pytester.runpytest_inprocess("-q", "-o", "addopts=", "-p", "no:cacheprovider")

    result.assert_outcomes(passed=2)
    assert importlib.import_module(name) is owner
    assert not owner._requested


def test_compile_watch_stopped_by_sigterm_exits_as_when_stopped_by_ctrl_c(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``compile --watch`` serves the interrupt as its stop request (#6457)."""
    import time as real_time
    from types import SimpleNamespace

    _local_package_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    assert CliRunner().invoke(cli, ["install", "./pkg"]).exit_code == 0
    exits = []
    for stop in (request_termination, lambda: (_ for _ in ()).throw(KeyboardInterrupt)):

        def sleep(_seconds: float, stop=stop) -> None:
            stop()

        clock = SimpleNamespace(**{**vars(real_time), "sleep": sleep})
        with monkeypatch.context() as patch:
            patch.setattr("apm_cli.commands.compile.watcher.time", clock)
            exits.append(CliRunner().invoke(cli, ["compile", "--watch"]).exit_code)

    assert exits[0] == exits[1] == 0
