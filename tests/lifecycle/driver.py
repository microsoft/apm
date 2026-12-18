"""Run one APM command line against a lifecycle world (#4093).

``APM_LIFECYCLE_DRIVER`` selects the entry point: ``engine`` (default, the
PR-time ``apm`` console script of this environment, a Python child that loads
counters and fault hooks) or ``binary`` (the packaged ``apm`` named by
``APM_BINARY_PATH`` on the nightly; this environment's console script when it
is unset, never one found on ``PATH``). Both start ``apm_cli.entrypoint:main``,
so verdict and local re-pass records replay and record as they do for users
(#6295); ``tests/utils/apm_launcher.py`` resolves them and fails closed.
Engine children run with the entry guard on: a child that reaches the CLI
without the entrypoint exits 86.

Every result goes through ``OUTPUT_HOOKS``; ``tests/lifecycle/conftest.py``
installs the global output oracle there.
"""

from __future__ import annotations

import hashlib
import os
import shlex
import tempfile
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Protocol

from tests.lifecycle import law_a, law_c
from tests.utils.apm_launcher import apm_command, guarded_env, preloaded_env
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult

DRIVER_ENV = "APM_LIFECYCLE_DRIVER"
DRIVERS = ("engine", "binary")
TIMEOUT_SECONDS = 120.0
# The flag that moves a command to user scope; other commands have no user scope.
_USER_SCOPE_FLAGS = {
    "install": "--global",
    "update": "--global",
    "uninstall": "--global",
    "deps": "--global",
    "lock": "--global",
    "compile": "--global",
    "list": "--global",
    "outdated": "--global",
    "approve": "--user",
    "deny": "--user",
}
# Groups whose scope flag belongs to the subcommand (`apm deps list --global`).
_SCOPE_ON_SUBCOMMAND = frozenset({"deps", "lock"})

OutputHook = Callable[[tuple[str, ...], CommandResult, str], None]
OUTPUT_HOOKS: list[OutputHook] = []


class DriverWorld(Protocol):
    project: Path
    apm_home: Path
    env: dict[str, str]


def command_cwd(world: DriverWorld, scope: str) -> Path:
    """Project commands run in the project; user-scope ones outside it (no apm.yml).

    ``apm approve --user`` reads the cwd's apm.yml first (commands/approve.py).
    """
    if scope == "apm-home":
        # A command run from APM_HOME itself (no flag): apm audit reads the user
        # manifest there, kept apart from HOME (#6635).
        return world.apm_home
    user_cwd = getattr(world, "user_cwd", None)
    return user_cwd if scope == "user" and user_cwd is not None else world.project


def selected_driver() -> str:
    driver = os.environ.get(DRIVER_ENV, "engine")
    if driver not in DRIVERS:
        raise ValueError(f"{DRIVER_ENV} must be one of {DRIVERS}, got {driver!r}")
    return driver


def driver_command(driver: str | None = None) -> tuple[str, ...]:
    """The entry point of *driver* (default: the selected one)."""
    driver = driver or selected_driver()
    if driver == "engine":
        return apm_command(instrumented=True)
    return apm_command()


def driver_env(env: Mapping[str, str], driver: str | None = None) -> dict[str, str]:
    """*env* for a child of *driver*: engine children run with the entry guard on."""
    return guarded_env(env) if (driver or selected_driver()) == "engine" else dict(env)


def command_args(argv: str | Sequence[str], *, scope: str = "project") -> tuple[str, ...]:
    """Normalize ``"apm install x"`` or a sequence to CLI args, adding the scope flag."""
    args = shlex.split(argv) if isinstance(argv, str) else list(argv)
    if args and args[0] == "apm":
        args = args[1:]
    if not args:
        raise ValueError("empty APM command line")
    if scope == "user":
        flag = _USER_SCOPE_FLAGS.get(args[0])
        if flag is None:
            raise ValueError(f"apm {args[0]} has no user-scope form")
        if flag not in args and "-g" not in args:
            nested = args[0] in _SCOPE_ON_SUBCOMMAND and len(args) > 1
            args.insert(2 if nested and not args[1].startswith("-") else 1, flag)
    elif scope not in ("project", "apm-home"):
        raise ValueError(f"unknown scope {scope!r}")
    return tuple(args)


_PRELOAD_DIRS: dict[str, Path] = {}


def _preload_dir(preload: str) -> Path:
    """One scratch directory per preload text, outside every world's roots."""
    key = hashlib.sha256(preload.encode("utf-8")).hexdigest()[:16]
    if key not in _PRELOAD_DIRS:
        _PRELOAD_DIRS[key] = Path(tempfile.mkdtemp(prefix=f"apm-preload-{key}-"))
    return _PRELOAD_DIRS[key]


def seed_world_homes(world: DriverWorld) -> None:
    """A user-scope command runs for a developer who has the world's harnesses: the one
    owner, called by the driver and by a user-scope Scenario before its first snapshot."""
    from tests.lifecycle.world.builder import seed_home_harnesses_once
    from tests.lifecycle.world.contract import World

    if isinstance(world, World):
        seed_home_harnesses_once(world.home)


def run(
    world: DriverWorld,
    argv: str | Sequence[str],
    *,
    scope: str = "project",
    entry_point: Sequence[str] | None = None,
    preload: str | None = None,
    terminal_stdin: bool = False,
    actor_paths: Collection[str] = (),
    fault: bool = False,
) -> CommandResult:
    """Run *argv* in *world* and pass the result to every output hook.

    *preload* is Python run in the engine child before APM starts (an earlier
    release's rule, a fault); it always runs the engine, never the binary.
    *actor_paths* are the ``root:path`` an in-process test actor (a *preload* tamper)
    writes during the run: Law C judges APM's writes, not the test's.
    *fault* declares that *preload* injects a product failure (QL ruling A): the run is
    a failure judged by I7 and partial progress, not a refusal judged by Law C.
    *terminal_stdin* gives the command a pseudo-terminal nobody types into (POSIX),
    so a prompt blocks until the timeout instead of reading end-of-file.
    """
    args = command_args(argv, scope=scope)
    if scope == "user":
        seed_world_homes(world)
    if preload is not None:
        if entry_point is not None:
            raise ValueError("pass entry_point or preload, not both")
        entry_point = driver_command("engine")
        env = preloaded_env(driver_env(world.env, "engine"), preload, _preload_dir(preload))
        if fault:
            env["APM_TEST_PRELOAD_FAULT"] = "1"
    elif fault:
        raise ValueError("fault marks an injected preload; pass preload")
    else:
        env = world.env if entry_point is not None else driver_env(world.env)
    runner = ApmLifecycleRunner(entry_point or driver_command(), timeout_seconds=TIMEOUT_SECONDS)
    # The off switch is read only by law_c.judged, so the driver and the oracles agree.
    roots = law_c.world_roots(world)
    before = law_c.capture(roots) if roots else None
    cover = law_c.exclude_text(roots)
    oci_state = law_c.oci_state_text(roots)
    owned = law_a.observe(world, scope=scope) if law_a.enabled() else None
    result = runner.run(
        args,
        cwd=command_cwd(world, scope),
        env=env,
        scenario_id=f"lifecycle-{args[0]}",
        terminal_stdin=terminal_stdin,
    )
    for hook in tuple(OUTPUT_HOOKS):
        hook(args, result, scope)
    if before is not None and law_c.judges(result, env):
        repair = (roots, cover, law_c.exclude_text(roots))
        strict = (oci_state, law_c.oci_state_text(roots))
        _judge_law_c(args, result, before, law_c.capture(roots), actor_paths, repair, strict)
    if owned is not None and (later := law_a.observe(world, since=owned, scope=scope)) is not None:
        if found := law_a.judge(owned, later, tuple(args)):
            raise law_a.LawAViolation(law_a.message(" ".join(args), found))
    return result


def _judge_law_c(
    args: Sequence[str],
    result: CommandResult,
    before,
    after,
    actor: Collection[str] = (),
    repair: tuple = ({}, None, None),
    strict: tuple = (None, None),
) -> None:
    """Law C on every lifecycle command: a refusal writes nothing (tests/lifecycle/law_c.py)."""
    from tests.lifecycle import oracles

    op = oracles.Operation(name=args[0], command=args[0])
    kept = oracles._i7_x2_kept_writes(op, result)
    report = oracles._requested_report(result.command)
    found = law_c.unexempt(before, after, report, kept, result, actor)
    found = law_c.without_cover_repair(found, *repair)
    found = law_c.without_strictening(found, *strict)  # QL carve-out G (#6989)
    if found:
        raise law_c.LawCViolation("Law C: " + law_c.message(args[0], result, found))
