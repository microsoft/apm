"""An interrupted ``apm install`` ends cleanly and leaves nothing of APM's behind.

Ctrl-C at any point, startup included, ends with click's "Aborted!" (exit 1) and
no Python traceback, and one rerun converges (#7235). A staging file an
interrupted atomic write left at the project root is removed by the next
install, while files with similar names stay (#7223).

Interrupts enter only at named points, never by timer: a ``sitecustomize`` on
``PYTHONPATH`` raises ``KeyboardInterrupt`` (what Ctrl-C raises) right before
the first call of a function, while a module binds ``importlib``, or right after
an atomic write creates its staging file at the project root.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from apm_cli.utils.atomic_io import STAGING_ABANDONED_AFTER
from tests.integration._install_audit_replay_kit import ReplayWorld, apm_package, tree_digest, write
from tests.integration.test_local_bundle_manifest_targets_lifecycle import _packed_bundle
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise(
        "P-INV-I8",
        "P-INV-I9",
        "P-LAW-transaction.failed_command_progress_converges",
        "P-LAW-ownership.preserve_unowned",
    ),
]

_SEAM = r"""
import builtins
import importlib
import os

_SPEC = os.environ.get("APM_TEST_INTERRUPT", "")
_FIRED = [False]


def _fire():
    if _FIRED[0]:
        return
    _FIRED[0] = True
    with open(os.environ["APM_TEST_INTERRUPT_LOG"], "a", encoding="ascii") as log:
        log.write(_SPEC + "\n")
    raise KeyboardInterrupt


def _arm():
    kind, _, rest = _SPEC.partition(":")
    if kind == "import":
        real_import = builtins.__import__

        def importing(name, globals=None, locals=None, fromlist=(), level=0):
            if (globals or {}).get("__name__") == rest and name.startswith("importlib"):
                _fire()
            return real_import(name, globals, locals, fromlist, level)

        builtins.__import__ = importing
    elif kind == "call":
        module, qualname = rest.rsplit(":", 1)
        owner = importlib.import_module(module)
        *path, name = qualname.split(".")
        for part in path:
            owner = getattr(owner, part)
        original = getattr(owner, name)

        def interrupted(*args, **kwargs):
            _fire()
            return original(*args, **kwargs)

        setattr(owner, name, interrupted)
    elif kind == "callback":
        # A real Ctrl+C whose handler runs inside a weakref callback, where Python
        # cannot raise it ("Exception ignored in ..."), right before the call.
        import signal
        import weakref

        module, qualname = rest.rsplit(":", 1)
        owner = importlib.import_module(module)
        *path, name = qualname.split(".")
        for part in path:
            owner = getattr(owner, part)
        original = getattr(owner, name)

        class _Box:
            pass

        def _in_callback(_ref):
            os.kill(os.getpid(), signal.SIGINT)
            for _ in range(100000):
                pass

        def dropped(*args, **kwargs):
            if not _FIRED[0]:
                _FIRED[0] = True
                with open(os.environ["APM_TEST_INTERRUPT_LOG"], "a", encoding="ascii") as log:
                    log.write(_SPEC + "\n")
                box = _Box()
                ref = weakref.ref(box, _in_callback)
                del box
            return original(*args, **kwargs)

        setattr(owner, name, dropped)
    elif kind == "staging":
        # Right after an atomic write creates its staging file in *rest*, before
        # the write's own cleanup is armed: either staging creator.
        import tempfile

        from apm_cli.utils import atomic_io

        folder = os.path.realpath(rest)
        real_mkstemp = tempfile.mkstemp
        real_open_at = atomic_io._open_staging_at

        def staging(*args, **kwargs):
            made = real_mkstemp(*args, **kwargs)
            if os.path.dirname(os.path.realpath(made[1])) == folder:
                _fire()
            return made

        def staging_at(site, *args, **kwargs):
            made = real_open_at(site, *args, **kwargs)
            if os.path.realpath(site.target.parent) == folder:
                _fire()
            return made

        tempfile.mkstemp = staging
        atomic_io._open_staging_at = staging_at


if _SPEC:
    _arm()
"""

# Startup points run before click takes over; install points run inside it.
_INTERRUPT_POINTS = {
    "startup-version-binding": "import:apm_cli.version",
    "startup-record-replay": "call:apm_cli.install.verdict_record:replay",
    "startup-cli": "call:apm_cli.cli:main",
    "install-transaction": "call:apm_cli.install.transaction:InstallTransaction.__init__",
    "install-commit": "call:apm_cli.install.transaction:InstallTransaction.commit",
}


def _interrupting(world: ReplayWorld, tmp_path: Path, spec: str) -> Path:
    """Arm *spec* for the next command; return the log its hit is written to."""
    hook = tmp_path / "interrupt-hook"
    write(hook / "sitecustomize.py", _SEAM)
    log = tmp_path / "interrupt.log"
    world.env = {
        **world.env,
        "PYTHONPATH": os.pathsep.join([str(hook), world.env.get("PYTHONPATH", "")]),
        "APM_TEST_INTERRUPT": spec,
        "APM_TEST_INTERRUPT_LOG": str(log),
    }
    return log


def _disarm(world: ReplayWorld) -> None:
    world.env = {k: v for k, v in world.env.items() if not k.startswith("APM_TEST_INTERRUPT")}


def _assert_aborted(result, log: Path, spec: str) -> None:
    output = result.stdout + result.stderr
    assert log.read_text(encoding="ascii").split() == [spec], "interrupt point not reached"
    assert result.returncode == 1, output
    assert "Traceback" not in output, output
    assert result.stderr.rstrip().splitlines()[-1] == "Aborted!", output


def _user_state(world: ReplayWorld, base: Path) -> dict[str, bytes]:
    """The user-scope files, with this world's own location written as ``<world>``."""
    home = Path(world.env["HOME"])
    spellings = sorted({str(base), os.path.realpath(base)}, key=len, reverse=True)
    state = {}
    for root in (".apm", ".copilot", ".claude", ".agents"):
        for rel, data in tree_digest(home / root).items():
            if rel.split("/")[0] in ("logs", "cache", "deployment-receipts"):
                continue
            for spelling in spellings:
                data = data.replace(spelling.encode(), b"<world>")
            state[f"{root}/{rel}"] = data
    return state


def _engine_world(tmp_path: Path, engine: tuple[str, ...]) -> ReplayWorld:
    """A replay world that runs the installed Python ``apm``: the interrupt seam is a
    ``sitecustomize``, which a frozen binary never loads."""
    world = ReplayWorld.create(tmp_path, Path(engine[0]))
    world.runner = ApmLifecycleRunner(engine, timeout_seconds=240, scenario_timeout_seconds=1800)
    return world


def _user_world(tmp_path: Path, engine: tuple[str, ...]) -> tuple[ReplayWorld, str]:
    world = _engine_world(tmp_path, engine)
    package = world.sources / "p-user"
    apm_package(package, "p-user")
    return world, str(package)


@pytest.mark.parametrize("point", sorted(_INTERRUPT_POINTS))
def test_an_interrupted_user_install_says_aborted_and_a_rerun_converges(
    tmp_path: Path, apm_engine_command: tuple[str, ...], point: str
) -> None:
    spec = _INTERRUPT_POINTS[point]
    control, package = _user_world(tmp_path / "control", apm_engine_command)
    control.apm("install", "-g", package)
    converged = _user_state(control, tmp_path / "control")

    world, package = _user_world(tmp_path / "interrupted", apm_engine_command)
    log = _interrupting(world, tmp_path, spec)
    interrupted = world.apm("install", "-g", package, expect=None)
    _assert_aborted(interrupted, log, spec)

    _disarm(world)
    world.apm("install", "-g", package)
    assert _user_state(world, tmp_path / "interrupted") == converged


def _bundle_world(tmp_path: Path, engine: tuple[str, ...]) -> tuple[ReplayWorld, Path]:
    world = _engine_world(tmp_path, engine)
    artifact = _packed_bundle(world, tmp_path, archive=False)
    write(world.project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [copilot]\n")
    return world, artifact


def _bundle_project(tmp_path: Path, engine: tuple[str, ...]) -> tuple[ReplayWorld, Path]:
    world, artifact = _bundle_world(tmp_path, engine)
    world.apm("install", str(artifact))
    return world, artifact


def _project_state(project: Path, base: Path) -> dict[str, bytes]:
    spellings = sorted({str(base), os.path.realpath(base)}, key=len, reverse=True)
    state = {}
    for rel, data in tree_digest(project).items():
        if rel.startswith(".apm-local/"):
            continue  # this clone's own installation id
        for spelling in spellings:
            data = data.replace(spelling.encode(), b"<world>")
        state[rel] = data
    return state


def _staging_files(project: Path) -> list[str]:
    return sorted(p.name for p in project.iterdir() if p.name.startswith("apm-atomic-"))


def _outlive_in_flight_writes() -> None:
    """Wait until a staging file made now no longer counts as a write in flight."""
    time.sleep(STAGING_ABANDONED_AFTER + 0.5)


def test_the_next_install_removes_a_staging_file_an_interrupted_write_left(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    world, artifact = _bundle_project(tmp_path, apm_engine_command)
    project = world.project
    write(project / "notes.txt", "the user's notes\n")
    write(project / "shared.txt", "shared\n")
    converged = tree_digest(project)
    # What an atomic write killed between creating and publishing its staging file
    # leaves: an owner-only file (mkstemp creates it 0600).
    write(project / "apm-atomic-r4prfgdz", "name: proj\n").chmod(0o600)
    # The user's own entries with similar names: not staging names, or not regular files.
    users = {
        "apm-atomic-notes.md": "notes\n",
        "apm-atomic-USERFILE": "upper case\n",
        "apm-atomic-r4prfgdz1": "nine characters\n",
        "my-apm-atomic-r4prfgdz": "prefixed\n",
        "apm-atomic-dirabcde/keep.txt": "a folder with a staging name\n",
        # A staging-shaped name, but the user's permissions (the umask's, not 0600).
        "apm-atomic-settings": "the user's settings\n",
    }
    for name, text in users.items():
        write(project / name, text)
    (project / "apm-atomic-linkabcd").symlink_to("notes.txt")
    # A staging-shaped, owner-only name with a second link: never APM's staging file.
    write(project / "shared.txt", "shared\n").chmod(0o600)
    os.link(project / "shared.txt", project / "apm-atomic-hardlnk1")
    _outlive_in_flight_writes()
    # A write still in flight (a concurrent `apm compile` holds no install lock).
    write(project / "apm-atomic-inflight", "being written\n")

    world.apm("install", str(artifact))

    assert not (project / "apm-atomic-r4prfgdz").exists()
    assert (project / "apm-atomic-inflight").read_text(encoding="utf-8") == "being written\n"
    assert os.readlink(project / "apm-atomic-linkabcd") == "notes.txt"
    assert (project / "apm-atomic-hardlnk1").read_text(encoding="utf-8") == "shared\n"
    assert (project / "shared.txt").stat().st_nlink == 2
    for name, text in users.items():
        assert (project / name).read_text(encoding="utf-8") == text, name
    after = tree_digest(project)
    for name in (*users, "apm-atomic-linkabcd", "apm-atomic-inflight", "apm-atomic-hardlnk1"):
        after.pop(name, None)
    assert after == converged
    world.audit_clean()


def test_an_install_interrupted_after_staging_a_write_leaves_nothing_after_the_next(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    control, artifact = _bundle_project(tmp_path / "control", apm_engine_command)
    converged = _project_state(control.project, tmp_path / "control")

    world, artifact = _bundle_world(tmp_path / "interrupted", apm_engine_command)
    project = world.project
    spec = f"staging:{project}"
    log = _interrupting(world, tmp_path, spec)
    interrupted = world.apm("install", str(artifact), expect=None)

    _assert_aborted(interrupted, log, spec)
    _disarm(world)
    _outlive_in_flight_writes()
    world.apm("install", str(artifact))
    assert _staging_files(project) == []
    assert _project_state(project, tmp_path / "interrupted") == converged
    world.audit_clean()


def test_a_no_op_install_also_removes_a_staging_file_an_interrupted_write_left(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """A converged project's next install takes the no-op path (the verified-state
    record or the fast path), which clears a leftover too."""
    world = _engine_world(tmp_path, apm_engine_command)
    project = world.project
    package = world.publish("pkg", apm_package)
    write(
        project / "apm.yml",
        f"name: proj\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n    - {package}\n",
    )
    world.apm("install")
    world.apm("install")
    converged = tree_digest(project)
    write(project / "apm-atomic-k2j9x0aa", "pending\n").chmod(0o600)
    _outlive_in_flight_writes()
    world.env = {**world.env, "APM_INSTALL_FAST_PATH": "trace"}

    noop = world.apm("install")

    assert "install fast path: no-op" in noop.stderr, noop.stderr
    assert not (project / "apm-atomic-k2j9x0aa").exists()
    assert tree_digest(project) == converged


# Where the dropped interrupt lands: before the install's safe points (raised again at
# the next one), or after the last one (raised again only as the CLI closes).
_DROPPED_AT = {
    # Before the CLI routes Ctrl+C: the entrypoint's early handler records it (#7274).
    "during-startup": "callback:apm_cli.install.verdict_record:replay",
    "before-safe-points": "callback:apm_cli.install.transaction:InstallTransaction.__init__",
    "after-the-last-safe-point": "callback:apm_cli.cli:_raise_deferred_termination",
}


@pytest.mark.parametrize("point", sorted(_DROPPED_AT))
def test_an_interrupt_python_drops_inside_a_callback_still_aborts_the_install(
    tmp_path: Path, apm_engine_command: tuple[str, ...], point: str
) -> None:
    """#7235: Ctrl+C whose handler runs inside a weakref callback is not lost: the
    install ends "Aborted!" with a non-zero exit, at its next safe point or, with none
    left, as the CLI closes; a rerun converges."""
    manifest = "name: proj\nversion: 1.0.0\ntargets: [copilot]\n"
    control, package = _user_world(tmp_path / "control", apm_engine_command)
    write(control.project / "apm.yml", manifest)
    control.apm("install", package)
    converged = _project_state(control.project, tmp_path / "control")
    world, package = _user_world(tmp_path / "interrupted", apm_engine_command)
    write(world.project / "apm.yml", manifest)
    spec = _DROPPED_AT[point]
    base = tmp_path / "interrupted"
    before = _project_state(world.project, base)
    log = _interrupting(world, tmp_path, spec)

    interrupted = world.apm("install", package, expect=None)

    _assert_aborted(interrupted, log, spec)
    assert "Exception ignored" not in interrupted.stderr, interrupted.stderr
    # The state the exit reports: rolled back before the commit; after it, the
    # completed install a Ctrl+C after the commit leaves (as on main).
    expected = converged if point == "after-the-last-safe-point" else before
    assert _project_state(world.project, base) == expected
    _disarm(world)
    world.apm("install", package)
    assert _project_state(world.project, tmp_path / "interrupted") == converged


def test_an_ignored_ctrl_c_stays_ignored_from_the_first_statement(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """#7274 control: a Ctrl+C the parent ignores (SIG_IGN, a background job) stays
    ignored, as on main: the same startup interrupt neither aborts nor prints anything."""
    world, package = _user_world(tmp_path, apm_engine_command)
    write(world.project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [copilot]\n")
    ignoring = ("/bin/sh", "-c", 'trap "" INT; exec "$0" "$@"', *apm_engine_command)
    world.runner = ApmLifecycleRunner(ignoring, timeout_seconds=240, scenario_timeout_seconds=1800)
    spec = _DROPPED_AT["during-startup"]
    log = _interrupting(world, tmp_path, spec)

    result = world.apm("install", package)

    assert log.read_text(encoding="ascii").split() == [spec], "interrupt point not reached"
    output = result.stdout + result.stderr
    assert "Aborted!" not in output and "Exception ignored" not in output, output
    assert (world.project / "apm.lock.yaml").is_file()


@pytest.mark.parametrize("apm_home", ["default", "linked-home", "relative"])
def test_a_user_scope_install_clears_apm_homes_staging_leftovers(
    tmp_path: Path, apm_engine_command: tuple[str, ...], apm_home: str
) -> None:
    """#7223 at user scope: a later `apm install -g` removes APM home's abandoned staging
    file before any verified-state record reads it, however APM home is spelled; a
    user-permission lookalike and a fresh staging file stay, and so does anything in the
    directory it runs from."""
    world, package = _user_world(tmp_path, apm_engine_command)
    cwd = world.sources / "elsewhere"
    cwd.mkdir(parents=True)
    home_apm = Path(world.env["HOME"]) / ".apm"
    if apm_home == "linked-home":
        link = tmp_path / "home-link"
        link.symlink_to(world.env["HOME"])
        world.env = {**world.env, "HOME": str(link)}
    elif apm_home == "relative":
        world.env = {**world.env, "APM_HOME": "rel-apm-home"}
        home_apm = cwd / "rel-apm-home"
    stray = write(home_apm / "apm-atomic-h0me0001", "pending\n")
    stray.chmod(0o600)
    kept = [
        write(home_apm / "apm-atomic-settings", "the user's settings\n"),
        write(cwd / "apm-atomic-cwd00001", "pending\n"),
    ]
    kept[1].chmod(0o600)
    _outlive_in_flight_writes()
    fresh = write(home_apm / "apm-atomic-inflight", "being written\n")
    fresh.chmod(0o600)
    kept.append(fresh)
    before = [path.read_text(encoding="ascii") for path in kept]

    world.apm("install", "-g", package, cwd=cwd)

    assert not stray.exists()
    assert [path.read_text(encoding="ascii") for path in kept] == before
