#!/usr/bin/env python3
"""End-to-end journey benchmarks of the real ``apm`` CLI on the perf fixtures.

Runs the installed CLI as a subprocess (``--apm``, else the shared launcher;
counts and profiles require a Python console script, never a PATH fallback)
through critical user journeys on the seeded fixtures of ``tests/fixtures/perf``
and writes JSON plus
markdown: wall p50/p90, requests, round trips and connects per command, the
1-min load of every sample, the git SHA and the CLI version.

Fixtures: ``tree-10``, ``tree-50``, ``tree-200`` (scaling curve),
``monorepo-4`` (several ``apm.yml`` roots) and ``real`` (curated public
packages on github.com, real network). Enterprise shapes: ``tree-N-multi``
(packages spread over GitHub, GHE Cloud, GitLab and Azure DevOps),
``tree-N-ghe`` / ``tree-N-gitlab`` (every package on one non-github.com host,
so installs take the git path), ``tree-N-mcp`` (a stdio MCP server in every package) and the ``-policy``
suffix on any offline fixture (the project's git remote points at an org
whose blocking policy is served, so discovery and enforcement run). On Windows,
offline fixtures model the default Git for Windows TLS config (schannel, the
mirror CA in the machine Root store, a served CRL); an ``-openssl`` suffix
runs the secondary OpenSSL cell. Offline fixtures are served by a local
mirror whose RTT is injected per round trip (``--rtt 0,30,100``).

Examples::

    python -m tests.benchmarks.journeys run --fixtures tree-10 --runs 1 --rtt 0
    python -m tests.benchmarks.journeys run --fixtures tree-10,tree-50,tree-200 \\
        --rtt 0,30,100 --out build/perf --profile
    python -m tests.benchmarks.journeys verify-real

A sample counts only when the 1-min load average is under ``--max-load``
(default 30); the harness waits for the load to drop before each timed run.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import math
import os
import platform
import pstats
import select
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.fixtures.perf import (  # noqa: E402
    MONOREPO_RECIPES,
    REAL_PACKAGES,
    TREE_RECIPES,
    build_monorepo,
    build_tree,
    counting_tunnel,
    isolated_environment,
    serve_offline,
)
from tests.fixtures.perf.counters import SPAWN_COUNTER_DIR, read_spawn_log  # noqa: E402
from tests.fixtures.perf.generator import consumer_manifest, remove_tree, write_lf  # noqa: E402
from tests.fixtures.perf.offline import POLICY_ORG, carry_system_tls  # noqa: E402
from tests.fixtures.perf.plugins import (  # noqa: E402
    NEW_FILES,
    NEW_SKILLS,
    PluginWorld,
    build_plugin_world,
)
from tests.utils.apm_launcher import (  # noqa: E402
    LauncherError,
    apm_command,
    explicit_console_script,
    guarded_env,
)

LOCAL_JOURNEYS = ("compile", "audit", "audit-ci", "pack", "install-bundle")
NETWORK_JOURNEYS = (
    "install-cold",
    "install-warm",
    "install-noop",
    "install-noop-replay",
    "install-frozen-noop",
    "install-frozen",
    "install-locked-warm",
    "install-frozen-warm",
    "install-global-cold",
    "install-global-warm",
    "install-cold-auth",
    "install-warm-auth",
    "update",
    "uninstall",
    "outdated",
    "prune",
)
BOOT_JOURNEYS = ("boot-version", "boot-help")
# The #5838 world (tests/fixtures/perf/plugins.py): local plugins, no network,
# independent of the fixture, so they run once per run like the boot journeys.
PLUGIN_JOURNEYS = (
    "install-g-14-plugins",
    "install-g-23-plugins-repass",
    "install-g-23-plugins-replay",
    "install-g-23-plugins-replay-claude-churn",
    "install-g-23-plugins-replay-home-churn",
    "install-g-14-plugins-claude",
    "install-g-23-plugins-repass-claude",
    "copy-14-plugins",
)
ALL_JOURNEYS = BOOT_JOURNEYS + NETWORK_JOURNEYS + LOCAL_JOURNEYS + PLUGIN_JOURNEYS
_GLOBAL = ("install-global-cold", "install-global-warm")
_PACKS = ("pack", "install-bundle")
DEFAULT_RTT_JOURNEYS = ("install-cold", "install-warm", "install-frozen", "update")
_COMMAND_TIMEOUT_S = 1800

# The North Star scoreboard: tree-10 at 30 ms RTT, 5 runs, CPU and counts on.
# Mode -> journey: no-op (all installed), warm (lockfile, no apm_modules, warm
# cache), fresh (no lockfile, warm cache), frozen (--frozen, warm cache),
# empty-cache (no lockfile, empty cache: network-bound, reported separately).
SCOREBOARD_MODES = (
    ("no-op", "install-noop"),
    ("warm", "install-locked-warm"),
    ("fresh", "install-warm"),
    ("frozen", "install-frozen-warm"),
    ("empty-cache", "install-cold"),
    ("boot", "boot-version"),
)
SCOREBOARD_PRESET = {
    "fixtures": "tree-10",
    "journeys": ",".join(journey for _, journey in SCOREBOARD_MODES),
    "rtt": [30.0],
    "runs": 5,
}


# -- fixtures ------------------------------------------------------------------


@dataclass
class Fixture:
    """A project template (one or more ``apm.yml`` roots) plus what serves its deps."""

    name: str
    template: Path
    roots: tuple[str, ...]
    trees: tuple = ()
    real: bool = False
    stats: dict = field(default_factory=dict)
    policy: bool = False
    # Windows git TLS for offline fixtures: "system" (default Git for Windows,
    # schannel) or "openssl" (an ``-openssl`` suffix; a secondary cell).
    tls_mode: str = "system"


_POLICY_SUFFIX = "-policy"
_OPENSSL_SUFFIX = "-openssl"


def prepare_fixture(name: str, work: Path) -> Fixture:
    """Fixture *name*; a ``-policy`` suffix puts the project under the served org policy.

    An ``-openssl`` suffix (last) runs Windows git over OpenSSL with the mirror CA
    file instead of the default Git for Windows TLS config.
    """
    if name.endswith(_OPENSSL_SUFFIX) and name != _OPENSSL_SUFFIX:
        fixture = prepare_fixture(name[: -len(_OPENSSL_SUFFIX)], work)
        if fixture.real:
            raise SystemExit(f"{name!r}: the openssl variant needs an offline fixture")
        fixture.name, fixture.tls_mode = name, "openssl"
        return fixture
    if name.endswith(_POLICY_SUFFIX) and name != _POLICY_SUFFIX:
        fixture = _prepare_fixture(name[: -len(_POLICY_SUFFIX)], work)
        if fixture.real:
            raise SystemExit(f"{name!r}: the policy variant needs an offline fixture")
        fixture.name, fixture.policy = name, True
        fixture.stats["policy"] = POLICY_ORG
        return fixture
    return _prepare_fixture(name, work)


def _prepare_fixture(name: str, work: Path) -> Fixture:
    """Generate (or reuse, when the recipe is unchanged) fixture *name* under *work*."""
    directory = work / "fixtures" / name
    if name == "real":
        template = directory / "project"
        remove_tree(directory)
        template.mkdir(parents=True)
        text = consumer_manifest("real-consumer", list(REAL_PACKAGES), ("copilot",))
        write_lf(template / "apm.yml", text)
        return Fixture(name, template, (".",), real=True, stats={"packages": len(REAL_PACKAGES)})
    if name in TREE_RECIPES:
        recipe = TREE_RECIPES[name]
        tree = _rebuild(directory, recipe, lambda root: build_tree(recipe, root))
        stats = {
            "packages": len(tree.packages),
            "depth": tree.depth,
            "diamonds": tree.diamonds,
            "edges": sum(len(c) for c in tree.edges.values()),
            "primitives_per_package": recipe.primitives.per_package(),
            "hosts": ",".join(recipe.hosts),
            "mcp_every": recipe.primitives.mcp_every,
        }
        return Fixture(name, tree.project, (".",), trees=(tree,), stats=stats)
    if name in MONOREPO_RECIPES:
        recipe = MONOREPO_RECIPES[name]
        mono = _rebuild(directory, recipe, lambda root: build_monorepo(recipe, root))
        roots = tuple(
            "." if root == mono.root else root.relative_to(mono.root).as_posix()
            for root in mono.project_roots
        )
        stats = {
            "roots": len(roots),
            "local_packages": len(mono.local_packages),
            "remote_packages": len(mono.remote.packages),
        }
        return Fixture(name, mono.root, roots, trees=(mono.remote,), stats=stats)
    known = ["real", *TREE_RECIPES, *MONOREPO_RECIPES]
    raise SystemExit(f"unknown fixture {name!r}; known: {known}")


def _rebuild(directory: Path, recipe: object, build: Callable[[Path], object]):
    """Regenerate the fixture; generation is seeded, so this is cheap to trust."""
    remove_tree(directory)
    directory.mkdir(parents=True)
    return build(directory / "src")


# -- worlds --------------------------------------------------------------------


class _RealWorld:
    """Real github.com through a counting CONNECT tunnel (no RTT injection)."""

    def __init__(self, isolated, env, tunnel) -> None:
        self.isolated = isolated
        self.tunnel = tunnel
        self.env = tunnel.child_environment(env)
        for name in ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN"):
            if os.environ.get(name):
                self.env[name] = os.environ[name]
        self.rtt_ms = 0.0

    @property
    def cache_dir(self) -> Path:
        return self.isolated.cache_root

    @property
    def apm_home(self) -> Path:
        return self.isolated.config_root

    def traffic(self) -> dict:
        return self.tunnel.traffic().as_dict()

    def reset_traffic(self) -> None:
        self.tunnel.reset_traffic()

    def clear_cache(self) -> None:
        remove_tree(self.cache_dir)
        self.cache_dir.mkdir(parents=True)


def _carry_system_tls(env: dict[str, str]) -> dict[str, str]:
    """Copy Git for Windows' system TLS settings into the isolated global config.

    Git for Windows keeps its TLS backend and CA bundle in the SYSTEM config,
    which the isolated world hides (``GIT_CONFIG_NOSYSTEM``). Copying them back
    preserves the runner's configured trust source (the backend and any CA
    bundle), so a real-network cell measures what a Windows user with that
    configuration gets, whichever fetch path ``cache/inprocess_fetch.py`` then
    picks for it. Returns the copied values, so the record shows which backend
    was modeled.
    """
    if sys.platform != "win32" or not env.get("GIT_CONFIG_GLOBAL"):
        return {}
    return carry_system_tls(env["GIT_CONFIG_GLOBAL"])


@contextlib.contextmanager
def open_world(fixture: Fixture, directory: Path) -> Iterator[object]:
    remove_tree(directory / "env")
    if fixture.real:
        isolated, env = isolated_environment(directory / "env")
        system_tls = _carry_system_tls(env)
        if system_tls:
            fixture.stats["git_system_tls"] = system_tls
        with counting_tunnel() as tunnel:
            yield _RealWorld(isolated, env, tunnel)
        return
    with serve_offline(
        fixture.trees, directory, policy=fixture.policy, tls_mode=fixture.tls_mode
    ) as world:
        if world.tls:
            fixture.stats["git_tls"] = world.tls
        yield world


def _traffic(world) -> dict:
    traffic = world.traffic()
    return traffic if isinstance(traffic, dict) else traffic.as_dict()


def _observations(world) -> tuple:
    """Requests the offline mirror saw (empty for the real-network tunnel)."""
    services = getattr(world, "services", None)
    return services.proxy.observations if services is not None else ()


def _route(observation) -> str:
    """``METHOD host /coarse/path``: owner, repo and ref segments collapsed to ``*``."""
    parts = [p for p in observation.path.split("/") if p]
    if parts[:1] == ["repos"] and len(parts) > 3:
        parts = ["repos", "*", "*", parts[3]] + (["*"] if len(parts) > 4 else [])
    elif parts and parts[-1] in ("refs", "git-upload-pack", "git-receive-pack"):
        parts = ["*", *parts[-2:]] if parts[-1] == "refs" else ["*", parts[-1]]
    return f"{observation.method} {observation.host} /{'/'.join(parts)}"


def _routes(observations) -> dict[str, int]:
    routes: dict[str, int] = {}
    for observation in observations:
        if observation.method != "CONNECT":
            route = _route(observation)
            routes[route] = routes.get(route, 0) + 1
    return dict(sorted(routes.items(), key=lambda kv: -kv[1]))


# -- journeys ------------------------------------------------------------------


def _wait4_with_deadline(proc: subprocess.Popen, timeout_s: float) -> tuple[int, object]:
    """``wait4`` the child (CPU of it and its waited-for descendants), bounded.

    Blocks until the child exits, so a clock read right after the return sees
    the exit within the scheduler's wake-up latency. A ``WNOHANG`` poll with
    sleep steps quantized every wall sample to the step (up to 100 ms). A child
    still running at the deadline is killed before it is reaped (its PID is
    still ours), and the command fails like ``subprocess.run(timeout=...)`` would.
    """
    exited = _wait_exit(proc.pid, timeout_s)
    if not exited:
        os.kill(proc.pid, signal.SIGKILL)
    _, status, usage = os.wait4(proc.pid, 0)
    if not exited:
        proc.returncode = os.waitstatus_to_exitcode(status)
        raise subprocess.TimeoutExpired(proc.args, timeout_s)
    return status, usage


def _wait_exit(pid: int, timeout_s: float) -> bool:
    """Block until child *pid* exits (True) or *timeout_s* passes (False); never reap it.

    An unreaped child keeps its PID, so killing it afterwards cannot hit another process.
    """
    if hasattr(select, "kqueue"):
        return _kqueue_wait_exit(pid, timeout_s)
    return _waitid_wait_exit(pid, timeout_s)


def _kqueue_wait_exit(pid: int, timeout_s: float) -> bool:
    """macOS and BSD (no ``os.waitid`` on macOS before Python 3.13): ``NOTE_EXIT``."""
    queue = select.kqueue()
    try:
        event = select.kevent(
            pid,
            filter=select.KQ_FILTER_PROC,
            flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
            fflags=select.KQ_NOTE_EXIT,
        )
        try:
            return bool(queue.control([event], 1, timeout_s))
        except ProcessLookupError:
            return True  # already a zombie: nothing left to watch
    finally:
        queue.close()


def _waitid_wait_exit(pid: int, timeout_s: float) -> bool:
    """``waitid(WNOWAIT)``; it has no timeout, so a timer kills the child at the deadline.

    The timer kills under the lock before ``exited`` is set, and ``waitid`` never
    reaps, so the kill always lands on our still-unreaped child.
    """
    expired = threading.Event()
    exited = threading.Event()
    lock = threading.Lock()

    def _expire() -> None:
        with lock:
            if not exited.is_set():
                expired.set()
                os.kill(pid, signal.SIGKILL)

    timer = threading.Timer(timeout_s, _expire)
    timer.daemon = True
    timer.start()
    try:
        os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
    finally:
        with lock:
            exited.set()
        timer.cancel()
    return not expired.is_set()


_CREATE_SUSPENDED = 0x00000004
_JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


def _job_popen(argv: list[str], **kwargs) -> tuple[subprocess.Popen, int]:
    """Windows: start *argv* inside a fresh Job Object; return the process and the job.

    The process starts suspended and resumes only once it is in the job, so
    every descendant (the venv launcher's python.exe, git and its helpers)
    lands in the job too. Were it started running, children spawned before
    ``AssignProcessToJobObject`` would be missed. The job kills its processes
    when its last handle closes, so a crashed harness orphans nothing.
    """
    import ctypes
    from ctypes import wintypes

    class _BasicLimits(ctypes.Structure):
        _fields_ = (
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        )

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = (
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    proc = None
    try:
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        proc = subprocess.Popen(argv, creationflags=_CREATE_SUSPENDED, **kwargs)
        # Popen keeps the process handle in the private ``_handle``.
        handle = int(proc._handle)
        if not kernel32.AssignProcessToJobObject(job, handle):
            raise ctypes.WinError(ctypes.get_last_error())
        status = ntdll.NtResumeProcess(handle)
        if status:
            raise OSError(f"NtResumeProcess failed: NTSTATUS {status & 0xFFFFFFFF:#010x}")
    except BaseException:
        if proc is not None:
            kernel32.TerminateJobObject(job, 1)
            proc.kill()
            proc.wait()
        _close_job(job)
        raise
    return proc, job


def _close_job(job: int) -> None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle(job)


def _job_wait_with_deadline(proc: subprocess.Popen, job: int, timeout_s: float) -> float:
    """Windows: wait for *proc*, bounded; return the job's user + kernel CPU seconds.

    ``JobObjectBasicAccountingInformation`` totals the CPU of every process
    ever in the job (the child and all its descendants), in 100 ns units. A
    child still running at the deadline has its whole job terminated, and the
    command fails like ``subprocess.run(timeout=...)`` would.
    """
    import ctypes
    from ctypes import wintypes

    class _Accounting(ctypes.Structure):
        _fields_ = (
            ("TotalUserTime", ctypes.c_int64),
            ("TotalKernelTime", ctypes.c_int64),
            ("ThisPeriodTotalUserTime", ctypes.c_int64),
            ("ThisPeriodTotalKernelTime", ctypes.c_int64),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.QueryInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPDWORD,
    )
    try:
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            kernel32.TerminateJobObject(job, 1)
            proc.wait()
            raise
        info = _Accounting()
        if not kernel32.QueryInformationJobObject(
            job,
            _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
            None,
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return _job_cpu_seconds(info.TotalUserTime, info.TotalKernelTime)
    finally:
        _close_job(job)


def _job_cpu_seconds(user_100ns: int, kernel_100ns: int) -> float:
    """Job Object user + kernel times (100 ns units) as CPU seconds."""
    return (user_100ns + kernel_100ns) / 10_000_000


def _run_measured(
    argv: list[str], timeout_s: float, *, platform: str = sys.platform, **popen_kwargs
) -> tuple[int, float, int]:
    """Run *argv* to completion, bounded; return its exit code, CPU seconds and wall ns.

    CPU is user + sys of the child and its descendants: ``wait4`` on POSIX
    (descendants it waited for), a Job Object on Windows (every process ever
    in the job). Wall is ``perf_counter_ns`` read right before the spawn and
    right after the blocking wait returns.
    """
    if platform == "win32":
        start = time.perf_counter_ns()
        proc, job = _job_popen(argv, **popen_kwargs)
        cpu = _job_wait_with_deadline(proc, job, timeout_s)
        return proc.returncode, cpu, time.perf_counter_ns() - start
    start = time.perf_counter_ns()
    proc = subprocess.Popen(argv, **popen_kwargs)
    status, usage = _wait4_with_deadline(proc, timeout_s)
    wall_ns = time.perf_counter_ns() - start
    proc.returncode = os.waitstatus_to_exitcode(status)
    return proc.returncode, usage.ru_utime + usage.ru_stime, wall_ns


def timer_resolution(reads: int = 2000) -> dict:
    """The wall clock's declared resolution and its smallest measured step."""
    info = time.get_clock_info("perf_counter")
    step = math.inf
    for _ in range(reads):
        first = time.perf_counter_ns()
        second = time.perf_counter_ns()
        while second == first:
            second = time.perf_counter_ns()
        step = min(step, second - first)
    return {
        "clock": "perf_counter_ns",
        "implementation": info.implementation,
        "monotonic": info.monotonic,
        "declared_resolution_ns": info.resolution * 1e9,
        "measured_step_ns": int(step),
    }


def _timer_text(timer: dict | None) -> str:
    if not timer:
        return "unrecorded"
    return (
        f"{timer['clock']} ({timer['implementation']}), declared resolution "
        f"{timer['declared_resolution_ns']:g} ns, measured step {timer['measured_step_ns']} ns"
    )


@dataclass
class Context:
    fixture: Fixture
    world: object
    apm: list[str]
    work: Path

    @property
    def project(self) -> Path:
        return self.work / "project"

    @property
    def elsewhere(self) -> Path:
        return self.work / "elsewhere"

    def roots(self) -> list[Path]:
        return [self.project / root for root in self.fixture.roots]

    spawn_log: Path | None = None
    count_fs: bool = False
    # The resolver's sequential parity path: work counts repeat exactly (S91, #5838).
    serial_resolve: bool = False
    # Setup reuse: the installed state survives a no-op sample, and the
    # committed lockfiles are captured once per fixture (generation is seeded).
    is_installed: bool = False
    # The CLI emitted verified-state record diagnostics during replay setup.
    replay_supported: bool = False
    locks: dict[str, bytes] | None = None
    # Paths that carry the Windows profile's DACL for the plugin journeys (car D).
    home_dacl: tuple[Path, ...] = ()
    # The setup recording run's verified-state outcome, for the next sample.
    recording: str = ""
    # The plugin journeys' world, regenerated by their setup before every sample.
    plugins: PluginWorld | None = None

    def child_env(self) -> dict[str, str]:
        """The env every apm child of this context gets, setup and timed alike: the
        verified-state record binds some of it (APM_RESOLVE_PARALLEL among them)."""
        env = dict(self.world.env)
        if self.serial_resolve:
            env["APM_RESOLVE_PARALLEL"] = "1"
        if self.spawn_log is not None:
            # The counter hook on every child's PYTHONPATH, setup and timed alike: a
            # Python apm's verdict record binds env:PYTHONPATH, so a record an untimed
            # setup run writes must see the timed run's value. Inert without the log.
            env["PYTHONPATH"] = os.pathsep.join(
                filter(None, (str(SPAWN_COUNTER_DIR), env.get("PYTHONPATH")))
            )
        return env

    def run(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*self.apm, *argv],
            cwd=cwd,
            env=guarded_env(self.child_env()),
            capture_output=True,
            text=True,
            timeout=_COMMAND_TIMEOUT_S,
            check=False,
        )

    def timed_run(self, argv: list[str], cwd: Path) -> tuple[int, str, float, int]:
        """Run one command; return its exit code, output tail, CPU seconds and wall ns.

        CPU is user + sys of the child and every descendant it waited for
        (``wait4``; on Windows, every process of its Job Object), so
        server-side ``git http-backend`` work is excluded.
        """
        env = self.child_env()
        if self.spawn_log is not None:
            env["APM_PERF_SPAWN_LOG"] = str(self.spawn_log)
            if self.count_fs:
                env["APM_PERF_COUNT_FS"] = "1"
        full = list(argv) if isinstance(argv, Exec) else [*self.apm, *argv]
        if not isinstance(argv, Exec):
            env = guarded_env(env)
        with (
            tempfile.TemporaryFile() as out,
            tempfile.TemporaryFile() as err,
        ):
            returncode, cpu, wall_ns = _run_measured(
                full, _COMMAND_TIMEOUT_S, cwd=cwd, env=env, stdout=out, stderr=err
            )
            out.seek(0)
            err.seek(0)
            # Redact before slicing: a token cut at the boundary leaves no fragment.
            tail = _redact(out.read().decode(errors="replace"))[-3000:] + "\n"
            tail += _redact(err.read().decode(errors="replace"))[-3000:]
        return returncode, tail, cpu, wall_ns

    def checked(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
        """Run one untimed setup command; a nonzero exit fails the cell (redacted)."""
        result = self.run(argv, cwd)
        if result.returncode != 0:
            raise RuntimeError(
                f"setup `apm {' '.join(argv)}` failed ({result.returncode}) in {cwd}:\n"
                f"{_redact(result.stdout)[-3000:]}\n{_redact(result.stderr)[-3000:]}"
            )
        return result

    # state helpers (untimed)

    def fresh_user_state(self) -> None:
        """Empty the isolated user home (APM home included); keep its git config."""
        home = self.world.isolated.home
        for entry in home.iterdir():
            if entry.name == ".gitconfig":
                continue
            if entry.is_dir() and not entry.is_symlink():
                remove_tree(entry)
            else:
                entry.unlink()
        self.world.apm_home.mkdir(parents=True, exist_ok=True)

    def fresh_project(self) -> None:
        # A fresh checkout gets a fresh user home too: deployment receipts and
        # verified-state records of the previous checkout at this path would
        # otherwise read as "another checkout" (the download cache stays).
        self.fresh_user_state()
        remove_tree(self.project)
        shutil.copytree(self.fixture.template, self.project)
        self.elsewhere.mkdir(parents=True, exist_ok=True)
        self.is_installed = False
        if self.fixture.policy:
            self._govern()

    def _govern(self) -> None:
        """A git checkout whose ``origin`` is in ``POLICY_ORG``: its policy governs."""
        remote = f"https://github.com/{POLICY_ORG}/consumer.git"
        for argv in (
            ["init", "-q", "--initial-branch=main"],
            ["remote", "add", "origin", remote],
        ):
            subprocess.run(
                ["git", "-C", str(self.project), *argv],
                env=self.world.env,
                capture_output=True,
                check=True,
                timeout=60,
            )

    def installed(self) -> None:
        """Every root installed from the current manifests (warm cache as a side effect)."""
        if self.is_installed:
            return
        self.fresh_project()
        for root in self.roots():
            self.checked(["install"], root)
        self.is_installed = True

    def warm_cache(self) -> None:
        if not any(self.world.cache_dir.iterdir()):
            self.installed()

    def fresh_global(self) -> None:
        home = self.world.apm_home
        for name in ("apm_modules", "apm.lock.yaml"):
            path = home / name
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()
        remove_tree(Path(self.world.env["HOME"]) / ".copilot")
        shutil.copyfile(self.fixture.template / "apm.yml", home / "apm.yml")


class Exec(list):
    """A whole argv timed as is: a step that is not an ``apm`` command (a comparator)."""


Step = tuple[list[str], Path]


def _per_root(ctx: Context, argv: list[str]) -> list[Step]:
    return [(argv, root) for root in ctx.roots()]


def _setup_cold(ctx: Context) -> None:
    ctx.world.clear_cache()
    ctx.fresh_project()


def _setup_warm(ctx: Context) -> None:
    ctx.warm_cache()
    ctx.fresh_project()


def _locked_project(ctx: Context, warm: bool = True) -> None:
    """A fresh checkout of an installed project: manifests plus committed lockfiles."""
    if ctx.locks is None:
        ctx.installed()
        ctx.locks = {
            root: (ctx.project / root / "apm.lock.yaml").read_bytes() for root in ctx.fixture.roots
        }
    if warm:
        ctx.warm_cache()
    ctx.fresh_project()
    for root, data in ctx.locks.items():
        (ctx.project / root / "apm.lock.yaml").write_bytes(data)


def _setup_frozen(ctx: Context) -> None:
    """CI replay: committed lockfiles, nothing else, cold cache."""
    _locked_project(ctx, warm=False)
    ctx.world.clear_cache()


def _setup_global_cold(ctx: Context) -> None:
    ctx.world.clear_cache()
    ctx.fresh_project()
    ctx.fresh_global()


def _setup_global_warm(ctx: Context) -> None:
    ctx.warm_cache()
    ctx.fresh_global()


def _setup_install_bundle(ctx: Context) -> None:
    """A plugin bundle packed from the installed project; a fresh consumer installs it."""
    ctx.installed()
    dist = ctx.work / "dist-bundle"
    remove_tree(dist)
    ctx.checked(["pack", "--archive", "-o", str(dist)], ctx.roots()[0])
    consumer = ctx.work / "bundle-consumer"
    remove_tree(consumer)
    consumer.mkdir()
    text = consumer_manifest("bundle-consumer", [], ("copilot",))
    write_lf(consumer / "apm.yml", text)


def _install_bundle_steps(ctx: Context) -> list[Step]:
    (bundle,) = sorted((ctx.work / "dist-bundle").iterdir())
    return [(["install", str(bundle)], ctx.work / "bundle-consumer")]


def _uninstall_steps(ctx: Context) -> list[Step]:
    """Uninstall the first remote direct dependency of the first root."""
    root = ctx.roots()[0]
    manifest = yaml.safe_load((root / "apm.yml").read_text(encoding="utf-8"))
    remote = [d for d in manifest["dependencies"]["apm"] if not d.startswith(".")]
    return [(["uninstall", remote[0].split("#", 1)[0]], root)]


def _setup_prune(ctx: Context) -> None:
    """An installed project whose first remote direct dependency left ``apm.yml``.

    The edit a user makes by hand before ``apm prune``: that package (and any
    subtree only it needed) is now absent from the resolved graph.
    """
    ctx.installed()
    root = ctx.roots()[0]
    manifest = yaml.safe_load((root / "apm.yml").read_text(encoding="utf-8"))
    deps = manifest["dependencies"]["apm"]
    deps.remove(next(d for d in deps if not d.startswith(".")))
    write_lf(root / "apm.yml", yaml.safe_dump(manifest, sort_keys=False))
    ctx.is_installed = False


def _setup_pack(ctx: Context) -> None:
    ctx.installed()
    remove_tree(ctx.work / "dist")


@dataclass(frozen=True)
class Journey:
    name: str
    setup: Callable[[Context], None]
    steps: Callable[[Context], list[Step]]
    # Extra child environment for this journey only (setup, timed steps, profile).
    env: tuple[tuple[str, str], ...] = ()
    # Deployed-output oracle, read untimed after every successful sample: equal
    # digests on base and new prove both sides produced the same result.
    oracle: Callable[[Context], dict] | None = None


def _noop(_ctx: Context) -> None:
    return None


# The verified-state record's own diagnostics ("[i] verdict record: hit|miss (...)",
# stderr); the variable is never part of the verdict key (ENV_NOT_VERDICT).
_REPLAY_TRACE = (("APM_INSTALL_FAST_PATH", "verdict"),)
_REPLAY_LINE = "[i] verdict record: "
# Journeys whose setup keeps the installed project between their own samples.
# install-noop does not: a kept project would replay from sample 2 on.
_KEEP_INSTALLED = ("install-noop-replay",)
# The release budget's fresh cells (#6279): with --trace-fresh they carry the
# verdict-record trace too, so each sample proves the shipped entrypoint ran
# ("attested": a full install that wrote its record). Off by default.
FRESH_TRACE_JOURNEYS = ("install-cold", "install-cold-auth")


def _journey(name: str, args: argparse.Namespace) -> Journey:
    """*name*'s journey, with the verdict-record trace on a fresh cell under --trace-fresh."""
    journey = JOURNEYS[name]
    if getattr(args, "trace_fresh", False) and name in FRESH_TRACE_JOURNEYS:
        return replace(journey, env=(*journey.env, *_REPLAY_TRACE))
    return journey


def _setup_replay(ctx: Context) -> None:
    """A converged repeat-user state: installed, one no-op that records, one that hits.

    ``fresh_project`` starts it from a clean user home (earlier journeys' receipts
    would read as another checkout and the no-op would never converge). On a
    CLI with the record, the last untimed no-op must replay; otherwise the cell
    fails instead of timing a full re-proof.
    """
    if ctx.is_installed:
        # Converged by this journey's first sample: later samples (and a profile
        # rerun) replay the record the setup already proved.
        return
    ctx.installed()
    ctx.replay_supported = False
    for root in ctx.roots():
        first = _replay_outcome(ctx.checked(["install"], root).stderr)
        # The first unchanged re-install must record (a CLI without the record prints nothing).
        if first and "recorded" not in first:
            raise RuntimeError(
                f"first no-op after install did not record in {root}: replay {first}"
            )
        ctx.replay_supported = ctx.replay_supported or bool(first)
        # Up to three more untimed no-ops until one replays: a CLI may need more
        # than one no-op to write its record (the count is in the trace).
        seen = []
        for _ in range(3):
            outcome = _replay_outcome(ctx.checked(["install"], root).stderr)
            seen.append(outcome or "-")
            if outcome == "hit":
                break
            # No trace at all: a CLI without the verified-state record (nothing to
            # converge). Once a run printed record diagnostics, only a hit converges.
            if not outcome and not ctx.replay_supported:
                break
            ctx.replay_supported = ctx.replay_supported or bool(outcome)
        else:
            raise RuntimeError(f"setup no-op did not converge in {root}: replay {seen}")


def _replay_miss(ctx: Context, journey: Journey, sample: Sample) -> str:
    """Why a timed replay sample re-proved instead of replaying; "" when every step hit."""
    if journey.setup is not _setup_replay or not ctx.replay_supported:
        return ""
    outcomes = sample.replay.split("; ") if sample.replay else []
    steps = len(journey.steps(ctx))
    if len(outcomes) == steps and all(outcome == "hit" for outcome in outcomes):
        return ""
    return f"timed no-op did not replay on every step ({steps}): replay {sample.replay or '-'}"


def _replay_outcome(tail: str) -> str:
    """Every verdict-record outcome of a run, in order ("miss (expired), recorded")."""
    return ", ".join(
        line[len(_REPLAY_LINE) :].strip()
        for line in tail.splitlines()
        if line.startswith(_REPLAY_LINE)
    )


_AUTH = (("GITHUB_APM_PAT", "ghp_" + "0" * 36), ("APM_GITHUB_AUTH_FIRST", "1"))
# The CI job's read-only token for real-network authenticated cells. Taken out of
# the environment at import, so no world (and no anonymous cell) inherits it.
_BENCH_REAL_TOKEN = os.environ.pop("APM_BENCH_REAL_TOKEN", "")


# -- the #5838 plugin journeys ---------------------------------------------------

# A user-scope install of local Claude-style plugins for OpenCode; local paths
# need no auth probe (the count-budget journeys run the same command).
_PLUGIN_ENV = (("APM_GITHUB_AUTH_FIRST", "0"),)
_PRE_SKILLS = 27
_SKILLS_AFTER = _PRE_SKILLS + NEW_SKILLS
# The issue's comparator: shutil.copytree of each new plugin dir, in a Python child.
_COPY_PLUGINS = (
    "import os, shutil, sys\n"
    "for src in sys.argv[2:]:\n"
    "    shutil.copytree(src, os.path.join(sys.argv[1], os.path.basename(src)))\n"
)


def _home(ctx: Context) -> Path:
    return ctx.world.isolated.home


def _opencode_root(ctx: Context) -> Path:
    """OpenCode's user root as APM resolves it (#5844): $XDG_CONFIG_HOME/opencode
    when the world sets it (the isolated env does), else ~/.config/opencode."""
    xdg = (getattr(ctx.world, "env", None) or {}).get("XDG_CONFIG_HOME", "")
    base = Path(xdg).expanduser() if xdg.strip() else _home(ctx) / ".config"
    return base / "opencode"


# Prints OpenCode's USER-SCOPE skills mapping (deploy_root, subdir) as the build under
# test resolves it: for_scope applies the scope's overrides (before #5831 a user-scope
# override dropped deploy_root, so skills went under OpenCode's own user root).
_SKILLS_MAPPING_PROBE = (
    "from apm_cli.integration.targets import KNOWN_TARGETS as T; "
    "p = T['opencode'].for_scope(user_scope=True); "
    "m = p.primitives['skills']; print(m.deploy_root or ''); print(m.subdir)"
)
_SKILLS_MAPPINGS: dict[tuple, tuple[str, str]] = {}


def _build_python(apm: list[str]) -> str | None:
    """The interpreter of the apm build *apm* runs: its venv's python, or ``python -m``."""
    if not apm:
        return None
    first = Path(apm[0])
    if len(apm) > 1 and apm[1] == "-m":
        return str(first)
    sibling = first.with_name("python.exe" if first.suffix == ".exe" else "python")
    return str(sibling) if sibling.is_file() else None


def _skills_mapping(ctx: Context) -> tuple[str, str]:
    """OpenCode's skills (deploy_root, subdir) in the build under test, not the harness's.

    A bench compares two builds and the skills folder moved between versions
    (#5831: the shared ~/.agents/skills; before it, OpenCode's own user root), so
    each side is judged by where its OWN code deploys. Asked once per build.
    """
    apm = list(getattr(ctx, "apm", None) or [])
    key = (tuple(apm), os.environ.get("PYTHONPATH", ""))
    if key not in _SKILLS_MAPPINGS:
        python = _build_python(apm)
        if python is None:
            # Never fall back to the harness's own apm_cli: that judges a build by
            # another build's code (the same-engine trap). Fail closed instead.
            raise RuntimeError(
                f"cannot ask the apm build {apm!r} where it deploys OpenCode skills: "
                "pass an apm installed in a venv (its python beside it)"
            )
        out = subprocess.run(
            [python, "-c", _SKILLS_MAPPING_PROBE],
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        ).stdout.splitlines()
        _SKILLS_MAPPINGS[key] = (out[0].strip(), out[1].strip())
        root = "/".join(part for part in _SKILLS_MAPPINGS[key] if part) or "-"
        print(f"[i] skills root of {apm[0]}: {root} (user scope)", file=sys.stderr, flush=True)
    return _SKILLS_MAPPINGS[key]


def _skills_dir(ctx: Context) -> Path:
    """Where this side's ``apm install -g --target opencode`` deploys skills: the oracle
    counts exactly this root, so a build deploying anywhere else fails its samples."""
    deploy_root, subdir = _skills_mapping(ctx)
    if deploy_root:
        return _home(ctx) / deploy_root / subdir  # shared at user scope (#5831)
    return _opencode_root(ctx) / subdir


def _copy_dest(ctx: Context) -> Path:
    return ctx.work / "copy-14-plugins"


def _fresh_plugin_world(ctx: Context) -> PluginWorld:
    """Regenerate the 23 plugins (seeded): every sample reads identical sources."""
    root = ctx.work / "plugins"
    remove_tree(root)
    ctx.plugins = build_plugin_world(root)
    return ctx.plugins


# A real Windows user's home carries the profile's DACL (the user, SYSTEM and
# Administrators); a runner temp directory inherits broader grants, which the
# verified-state record refuses (AUD W1-W5, car D). The plugin journeys mirror
# the runner's own profile DACL onto the isolated HOME (and the APM home when it
# is elsewhere); measure() resets it, so no other journey sees it.
_PROFILE_DACL = (
    "$src = Get-Acl -LiteralPath $env:USERPROFILE; "
    "$dst = Get-Acl -LiteralPath {path}; "
    "$dst.SetSecurityDescriptorSddlForm($src.GetSecurityDescriptorSddlForm('Access'), 'Access'); "
    "$dst.SetAccessRuleProtection($true, $true); "
    "Set-Acl -LiteralPath {path} -AclObject $dst"
)
_ACCESS_RULES = (
    "ConvertTo-Json -Compress -InputObject @((Get-Acl -LiteralPath {path}).Access | "
    "ForEach-Object {{ ,@($_.IdentityReference.Value, [int64]$_.FileSystemRights, "
    "[string]$_.AccessControlType, [string]$_.InheritanceFlags, [string]$_.PropagationFlags) }})"
)


def _powershell(script: str) -> str:
    # Windows PowerShell 5.1 must not inherit a PowerShell 7 PSModulePath (hosted
    # runners set one): it then fails to load Microsoft.PowerShell.Security (Get-Acl).
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )
    if done.returncode != 0:
        raise RuntimeError(f"powershell failed ({done.returncode}): {done.stderr.strip()[:300]}")
    return done.stdout


def _ps_path(path: Path | str) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def access_rules(path: Path | str) -> list[tuple]:
    """A directory's access rules, inherited or explicit alike, sorted (Windows)."""
    # The unary comma keeps each rule one array through the pipeline.
    rows = json.loads(_powershell(_ACCESS_RULES.format(path=_ps_path(path))) or "[]")
    return sorted(tuple(row) for row in rows)


def _profile_like_home(ctx: Context) -> None:
    """Give the isolated HOME (and an APM home outside it) the profile's DACL."""
    if os.name != "nt" or ctx.home_dacl:
        return
    home, apm_home = _home(ctx), ctx.world.apm_home
    paths = (home,) if apm_home.is_relative_to(home) else (home, apm_home)
    ctx.home_dacl = paths
    profile = access_rules(os.environ["USERPROFILE"])
    for path in paths:
        _powershell(_PROFILE_DACL.format(path=_ps_path(path)))
        if access_rules(path) != profile:
            raise RuntimeError(f"the bench home's DACL does not mirror the profile's: {path}")


def _reset_home_dacl(ctx: Context) -> None:
    for path in ctx.home_dacl:
        subprocess.run(["icacls", str(path), "/reset", "/T", "/C", "/Q"], capture_output=True)
    ctx.home_dacl = ()


def _plugin_install(ctx: Context, paths, target: str = "opencode") -> Step:
    return (["install", "-g", "--target", target, *map(str, paths)], _home(ctx))


def _setup_claude_plugins(ctx: Context, *, repass: bool = False) -> None:
    """The plugin world installed for Claude Code: the native route's count check."""
    ctx.fresh_user_state()
    _profile_like_home(ctx)
    plugins = _fresh_plugin_world(ctx)
    (_home(ctx) / ".claude").mkdir(parents=True, exist_ok=True)
    ctx.checked(*_plugin_install(ctx, plugins.pre, "claude"))
    if repass:
        ctx.checked(*_plugin_install(ctx, plugins.new, "claude"))


def _claude_plugin_oracle(ctx: Context) -> dict:
    """Both sides' Claude deploy and lockfile, compared; no OpenCode skill count."""
    home = _home(ctx)
    roots = [home / ".claude", home / ".agents"]
    side = side_paths(home, ctx.world.apm_home)
    digests = [tree_digest(root, side) if root.is_dir() else ("missing", 0) for root in roots]
    return {
        "deployed": "|".join(d for d, _ in digests),
        "lockfile": lockfile_digest(
            ctx.world.apm_home / "apm.lock.yaml", ctx.work / "plugins", side
        ),
        "skills": 0,
        "files": sum(n for _, n in digests),
    }


def _setup_plugins(ctx: Context, *, repass: bool = False) -> None:
    """An empty user home with OpenCode, then the 9 plugins (and the 14 for a repass)."""
    ctx.fresh_user_state()
    _profile_like_home(ctx)
    plugins = _fresh_plugin_world(ctx)
    _opencode_root(ctx).mkdir(parents=True, exist_ok=True)
    ctx.checked(*_plugin_install(ctx, plugins.pre))
    if repass:
        ctx.checked(*_plugin_install(ctx, plugins.new))


def _claude_user(ctx: Context) -> None:
    """A Claude user's home: session logs under ~/.claude and ~/.claude.json."""
    home = _home(ctx)
    sessions = home / ".claude" / "projects" / "p"
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / "session.jsonl").write_text('{"turn": 1}\n', encoding="utf-8")
    (home / ".claude.json").write_text('{"numStartups": 1}', encoding="utf-8")


def _claude_churn(ctx: Context) -> None:
    """What Claude writes between two installs: a session line, a settings rewrite."""
    home = _home(ctx)
    with (home / ".claude" / "projects" / "p" / "session.jsonl").open("a", encoding="utf-8") as log:
        log.write('{"turn": 2}\n')
    (home / ".claude.json").write_text('{"numStartups": 2}', encoding="utf-8")


def _home_churn(ctx: Context) -> None:
    """A new top-level home entry between two installs (a shell or app dotfile)."""
    (_home(ctx) / ".lesshst").write_text("x\n", encoding="utf-8")


# The verified-state record keys a file written within its racy grain (2 s) of the
# record by its bytes and re-hashes it on every hit; how many fall in that window
# depends on runner timing. The setup waits past it, so the hit path is settled.
_RACY_SETTLE_S = 2.5


def _setup_plugins_replay_churned(ctx: Context, churn: Callable[[Context], None]) -> None:
    """A Claude user's third re-pass, with what changed in the home since the second."""
    _setup_plugins(ctx, repass=True)
    _claude_user(ctx)
    time.sleep(_RACY_SETTLE_S)
    _record_re_pass(ctx)
    _claude_churn(ctx)
    churn(ctx)


def _setup_plugins_replay(ctx: Context) -> None:
    """The re-pass state after one untimed identical re-pass: the user's third run."""
    _setup_plugins(ctx, repass=True)
    time.sleep(_RACY_SETTLE_S)
    _record_re_pass(ctx)


def _record_re_pass(ctx: Context) -> None:
    plugins = ctx.plugins
    # The timed run's own environment (spawn counter included): a user re-runs
    # the same command in the same shell.
    argv, cwd = _plugin_install(ctx, (*plugins.pre, *plugins.new))
    code, tail, _cpu, _wall_ns = ctx.timed_run(argv, cwd)
    if code != 0:
        raise RuntimeError(f"setup `apm {' '.join(argv)}` failed ({code}):\n{tail}")
    # Why a replay later hits or misses starts here: "recorded" or "no record (...)".
    ctx.recording = _replay_outcome(tail) or "untraced"


def _setup_copy(ctx: Context) -> None:
    _fresh_plugin_world(ctx)
    remove_tree(_copy_dest(ctx))
    _copy_dest(ctx).mkdir(parents=True)


def _copy_steps(ctx: Context) -> list[Step]:
    argv = [sys.executable, "-c", _COPY_PLUGINS, str(_copy_dest(ctx)), *map(str, ctx.plugins.new)]
    return [(Exec(argv), ctx.work)]


def _path_forms(path: Path) -> set[str]:
    """The spellings of *path* a file can hold: native, POSIX, JSON-escaped, resolved."""
    forms = set()
    for p in {path, path.resolve()}:
        forms |= {str(p), p.as_posix(), str(p).replace("\\", "\\\\")}
    return forms


def side_paths(home: Path, apm_home: Path) -> tuple[tuple[bytes, bytes], ...]:
    """What a Claude deploy names that depends only on where the side's world is.

    The home path, and the user marketplace name ``apm-u-<8 hex>``, which is the
    sha256 of the resolved APM home path (req-na-007): base and new run from
    different work dirs, so these differ by path alone. Exactly that token and
    those paths become placeholders; any other byte still changes the digest.
    """
    token = hashlib.sha256(str(Path(apm_home).resolve()).encode("utf-8")).hexdigest()[:8]
    pairs = [(f"apm-u-{token}", "apm-u-<apm-home>")]
    pairs += [(form, "<home>") for form in _path_forms(home)]
    pairs.sort(key=lambda pair: len(pair[0]), reverse=True)
    return tuple((old.encode("utf-8"), new.encode("utf-8")) for old, new in pairs)


def _neutral(data: bytes, side: tuple[tuple[bytes, bytes], ...]) -> bytes:
    for old, new in side:
        data = data.replace(old, new)
    return data


def tree_digest(root: Path, side: tuple[tuple[bytes, bytes], ...] = ()) -> tuple[str, int]:
    """sha256 (16 hex) over the relative POSIX path and bytes of every file, plus the count.

    *side* (see :func:`side_paths`) maps per-side path bytes to placeholders first.
    """
    digest = hashlib.sha256()
    files = sorted((p.relative_to(root).as_posix(), p) for p in root.rglob("*") if p.is_file())
    for rel, path in files:
        data = _neutral(path.read_bytes(), side)
        digest.update(f"{rel}\0{len(data)}\0".encode())
        digest.update(data)
    return digest.hexdigest()[:16], len(files)


def lockfile_digest(
    path: Path, plugins_root: Path, side: tuple[tuple[bytes, bytes], ...] = ()
) -> str:
    """sha256 (16 hex) of the lockfile, independent of where the side's work dir is.

    The plugin sources' absolute path becomes ``<plugins>`` and the version
    stamps (``apm_version``, ``generated_at``) are dropped: base and new run
    from different work dirs and, in an A/B, are different versions.
    """
    if not path.is_file():
        return "missing"
    text = _neutral(path.read_bytes(), side).decode("utf-8")
    forms = {str(plugins_root), plugins_root.as_posix(), str(plugins_root).replace("\\", "\\\\")}
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, "<plugins>")
    kept = [
        line for line in text.splitlines() if not line.startswith(("apm_version:", "generated_at:"))
    ]
    return hashlib.sha256("\n".join(kept).encode()).hexdigest()[:16]


def _plugin_oracle(ctx: Context) -> dict:
    skills = _skills_dir(ctx)
    deployed, files = tree_digest(skills) if skills.is_dir() else ("missing", 0)
    count = len(list(skills.glob("*/SKILL.md")))
    oracle = {
        "deployed": deployed,
        "lockfile": lockfile_digest(ctx.world.apm_home / "apm.lock.yaml", ctx.work / "plugins"),
        "skills": count,
        "files": files,
    }
    if count != _SKILLS_AFTER:
        oracle["mismatch"] = f"deployed {count} skills, expected {_SKILLS_AFTER}"
    return oracle


def _copy_oracle(ctx: Context) -> dict:
    copied, files = tree_digest(_copy_dest(ctx))
    oracle = {"deployed": copied, "lockfile": "-", "skills": 0, "files": files}
    if files != NEW_FILES:
        oracle["mismatch"] = f"copied {files} files, expected {NEW_FILES}"
    return oracle


def _plugin_journeys() -> tuple[Journey, ...]:
    return (
        Journey(
            "install-g-14-plugins",
            _setup_plugins,
            lambda c: [_plugin_install(c, c.plugins.new)],
            _PLUGIN_ENV,
            _plugin_oracle,
        ),
        Journey(
            "install-g-23-plugins-repass",
            lambda c: _setup_plugins(c, repass=True),
            lambda c: [_plugin_install(c, (*c.plugins.pre, *c.plugins.new))],
            _PLUGIN_ENV,
            _plugin_oracle,
        ),
        Journey(
            "install-g-23-plugins-replay",
            _setup_plugins_replay,
            lambda c: [_plugin_install(c, (*c.plugins.pre, *c.plugins.new))],
            (*_PLUGIN_ENV, *_REPLAY_TRACE),
            _plugin_oracle,
        ),
        Journey(
            "install-g-23-plugins-replay-claude-churn",
            lambda c: _setup_plugins_replay_churned(c, lambda _c: None),
            lambda c: [_plugin_install(c, (*c.plugins.pre, *c.plugins.new))],
            (*_PLUGIN_ENV, *_REPLAY_TRACE),
            _plugin_oracle,
        ),
        Journey(
            "install-g-23-plugins-replay-home-churn",
            lambda c: _setup_plugins_replay_churned(c, _home_churn),
            lambda c: [_plugin_install(c, (*c.plugins.pre, *c.plugins.new))],
            (*_PLUGIN_ENV, *_REPLAY_TRACE),
            _plugin_oracle,
        ),
        Journey(
            "install-g-14-plugins-claude",
            _setup_claude_plugins,
            lambda c: [_plugin_install(c, c.plugins.new, "claude")],
            _PLUGIN_ENV,
            _claude_plugin_oracle,
        ),
        Journey(
            "install-g-23-plugins-repass-claude",
            lambda c: _setup_claude_plugins(c, repass=True),
            lambda c: [_plugin_install(c, (*c.plugins.pre, *c.plugins.new), "claude")],
            _PLUGIN_ENV,
            _claude_plugin_oracle,
        ),
        Journey("copy-14-plugins", _setup_copy, _copy_steps, oracle=_copy_oracle),
    )


JOURNEYS: dict[str, Journey] = {
    j.name: j
    for j in (
        Journey("boot-version", _noop, lambda c: [(["--version"], c.elsewhere)]),
        Journey("boot-help", _noop, lambda c: [(["--help"], c.elsewhere)]),
        Journey("install-cold", _setup_cold, lambda c: _per_root(c, ["install"])),
        Journey("install-warm", _setup_warm, lambda c: _per_root(c, ["install"])),
        # Authenticated users (private repos, GHE, ADO, GitLab, or a token to
        # avoid the anonymous rate limit) take the token-first git CLI path: a
        # fixed placeholder token the offline mirror accepts, auth first.
        Journey("install-cold-auth", _setup_cold, lambda c: _per_root(c, ["install"]), _AUTH),
        Journey("install-warm-auth", _setup_warm, lambda c: _per_root(c, ["install"]), _AUTH),
        # install-noop is a user's first unchanged re-install (install #2): the
        # engine proves the no-op and writes the verified-state record.
        # install-noop-replay is every later one (#3+): it replays that record.
        Journey(
            "install-noop", Context.installed, lambda c: _per_root(c, ["install"]), _REPLAY_TRACE
        ),
        # install-frozen-noop is a CI's --frozen re-install of an installed,
        # unchanged project (#4770): the lockfile is never rewritten.
        Journey(
            "install-frozen-noop",
            Context.installed,
            lambda c: _per_root(c, ["install", "--frozen"]),
            _REPLAY_TRACE,
        ),
        Journey(
            "install-noop-replay",
            _setup_replay,
            lambda c: _per_root(c, ["install"]),
            _REPLAY_TRACE,
        ),
        Journey("install-frozen", _setup_frozen, lambda c: _per_root(c, ["install", "--frozen"])),
        Journey("install-locked-warm", _locked_project, lambda c: _per_root(c, ["install"])),
        Journey(
            "install-frozen-warm",
            _locked_project,
            lambda c: _per_root(c, ["install", "--frozen"]),
        ),
        Journey(
            "install-global-cold", _setup_global_cold, lambda c: [(["install", "-g"], c.elsewhere)]
        ),
        Journey(
            "install-global-warm", _setup_global_warm, lambda c: [(["install", "-g"], c.elsewhere)]
        ),
        Journey("update", Context.installed, lambda c: _per_root(c, ["update", "-y"])),
        Journey("uninstall", Context.installed, _uninstall_steps),
        Journey("compile", Context.installed, lambda c: _per_root(c, ["compile"])),
        Journey("audit", Context.installed, lambda c: _per_root(c, ["audit"])),
        Journey("audit-ci", Context.installed, lambda c: _per_root(c, ["audit", "--ci"])),
        Journey("outdated", Context.installed, lambda c: _per_root(c, ["outdated"])),
        Journey("prune", _setup_prune, lambda c: [(["prune"], c.roots()[0])]),
        Journey(
            "pack",
            _setup_pack,
            lambda c: [(["pack", "--archive", "-o", str(c.work / "dist")], c.roots()[0])],
        ),
        Journey("install-bundle", _setup_install_bundle, _install_bundle_steps),
        *_plugin_journeys(),
    )
}


# -- measurement ---------------------------------------------------------------


def load1() -> float:
    """The 1-min load average; 0.0 on Windows, which has none."""
    if not hasattr(os, "getloadavg"):
        return 0.0
    return round(os.getloadavg()[0], 2)


def wait_for_load(max_load: float, max_wait_s: float) -> float:
    deadline = time.monotonic() + max_wait_s
    load = load1()
    while load >= max_load and time.monotonic() < deadline:
        print(f"[i] 1-min load {load} >= {max_load}; waiting", flush=True)
        time.sleep(30)
        load = load1()
    return load


def percentile(values: list[float], fraction: float) -> float:
    """Nearest-rank percentile (p90 of 5 samples is the maximum)."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


@dataclass
class Sample:
    wall_s: float
    load1: float
    load_ok: bool
    traffic: dict
    returncode: int
    cpu_s: float = 0.0
    # None when the run had no counter hook (no --counts, a frozen binary): N/A, not 0.
    spawns: dict | None = field(default_factory=dict)
    modules: int | None = 0
    routes: dict = field(default_factory=dict)
    git_verbs: dict | None = field(default_factory=dict)
    fs: dict = field(default_factory=dict)
    # Verified-state record outcome per step (noop journeys): "hit", "miss (...)".
    replay: str = ""
    # Journey.oracle after a successful sample (deployed-tree and lockfile digests).
    oracle: dict = field(default_factory=dict)
    # The setup recording run's outcome (replay journeys): "recorded", "no record (...)".
    recording: str = ""


def _read_spawn_log(path: Path | None) -> tuple[dict, int]:
    """Spawns by executable summed over every Python process, plus the max module count."""
    counters = read_spawn_log(path)
    return counters["spawns"], counters["modules"]


def _timed(ctx: Context, journey: Journey) -> tuple[Sample, str]:
    ctx.world.reset_traffic()
    seen = len(_observations(ctx.world))
    if ctx.spawn_log is not None:
        ctx.spawn_log.unlink(missing_ok=True)
    output = ""
    returncode = 0
    cpu = 0.0
    replays: list[str] = []
    # Wall is the sum of each child's spawn-to-reap time, never the harness between them.
    wall_ns = 0
    for argv, cwd in journey.steps(ctx):
        code, tail, step_cpu, step_wall_ns = ctx.timed_run(argv, cwd)
        cpu += step_cpu
        wall_ns += step_wall_ns
        replays.append(_replay_outcome(tail))
        if code != 0:
            returncode = code
            output = f"$ apm {' '.join(argv)}\n{tail}"
            break
    oracle = journey.oracle(ctx) if journey.oracle and returncode == 0 else {}
    counters = read_spawn_log(ctx.spawn_log)
    spawns, modules = counters["spawns"], counters["modules"]
    sample = Sample(round(wall_ns / 1e9, 6), 0.0, True, _traffic(ctx.world), returncode)
    sample.cpu_s, sample.spawns, sample.modules = round(cpu, 4), spawns, modules
    sample.git_verbs, sample.fs = counters["git_verbs"], counters["fs"]
    if ctx.spawn_log is None:
        sample.spawns = sample.modules = sample.git_verbs = None
    sample.routes = _routes(_observations(ctx.world)[seen:])
    # Keep an untraced step as an empty outcome: dropping it would hide a step
    # that bypassed the entrypoint behind its traced neighbours (#6279).
    sample.replay = "; ".join(replays) if any(replays) else ""
    sample.oracle = oracle
    return sample, output


def _profile(ctx: Context, journey: Journey, out: Path) -> str | None:
    """One extra run under cProfile; only for a Python console-script ``apm``."""
    apm = Path(ctx.apm[-1])
    first = apm.read_bytes()[:200].split(b"\n", 1)[0]
    if not first.startswith(b"#!") or b"python" not in first:
        return None
    python = first[2:].decode().strip()
    journey.setup(ctx)
    steps = journey.steps(ctx)
    # A non-apm step (a comparator) has no apm to profile.
    if any(isinstance(argv, Exec) for argv, _cwd in steps):
        return None
    prof = out / "profiles" / f"{ctx.fixture.name}-{journey.name}-rtt{int(ctx.world.rtt_ms)}.prof"
    prof.parent.mkdir(parents=True, exist_ok=True)
    for index, (argv, cwd) in enumerate(steps):
        target = prof if index == 0 else prof.with_suffix(f".{index}.prof")
        result = subprocess.run(
            [python, "-m", "cProfile", "-o", str(target), str(apm), *argv],
            cwd=cwd,
            env=guarded_env(ctx.world.env),
            capture_output=True,
            timeout=_COMMAND_TIMEOUT_S,
            check=False,
        )
        if result.returncode != 0 or not target.is_file():
            stderr = _redact(result.stderr.decode(errors="replace"))[-500:]
            print(f"[!] cProfile run failed for {journey.name}: {stderr}")
            return None
    if prof.exists():
        with prof.with_suffix(".txt").open("w", encoding="utf-8") as handle:
            stats = pstats.Stats(str(prof), stream=handle)
            stats.sort_stats("cumulative").print_stats(60)
            stats.sort_stats("tottime").print_stats(40)
    return str(prof)


@contextlib.contextmanager
def _journey_env(ctx: Context, journey: Journey):
    """Overlay *journey*'s extra environment on the world's child env, then restore it."""
    env = ctx.world.env
    saved = {key: env.get(key) for key, _value in journey.env}
    env.update(journey.env)
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value


def _refuse_real_auth(_ctx: Context) -> None:
    raise RuntimeError(
        "authenticated journeys on the real fixture need the caller's GITHUB_APM_PAT"
    )


def _for_world(ctx: Context, journey: Journey) -> Journey:
    """*journey* as run against this world.

    The placeholder token only works against the offline mirror. On real
    github.com the authenticated journeys use ``APM_BENCH_REAL_TOKEN`` (the CI
    job's read-only ``GITHUB_TOKEN``) or the caller's own ``GITHUB_APM_PAT``
    (copied by ``_RealWorld``); without one the journey fails instead of
    measuring a rejected token. The anonymous journeys never get the bench token.
    """
    if not ctx.fixture.real or all(key != "GITHUB_APM_PAT" for key, _ in journey.env):
        return journey
    token = _real_token(ctx)
    if not token:
        return replace(journey, setup=_refuse_real_auth)
    env = tuple((key, token if key == "GITHUB_APM_PAT" else value) for key, value in journey.env)
    return replace(journey, env=env)


def _real_token(ctx: Context) -> str:
    return _BENCH_REAL_TOKEN or ctx.world.env.get("GITHUB_APM_PAT", "")


def _redact(text: str) -> str:
    """*text* without the bench token (error tails land in uploaded artifacts).

    Covers the raw token and the Basic credential git sends for it
    (``x-access-token:<token>``, plain and base64).
    """
    if not _BENCH_REAL_TOKEN or not text:
        return text
    basic = f"x-access-token:{_BENCH_REAL_TOKEN}"
    for secret in (base64.b64encode(basic.encode()).decode(), basic, _BENCH_REAL_TOKEN):
        text = text.replace(secret, "***")
    return text


def measure(ctx: Context, journey: Journey, args: argparse.Namespace) -> dict:
    journey = _for_world(ctx, journey)
    try:
        with _journey_env(ctx, journey):
            return _measure(ctx, journey, args)
    finally:
        # Installed state kept between one journey's samples never leaks into the next.
        ctx.is_installed = False
        ctx.replay_supported = False
        ctx.recording = ""
        _reset_home_dacl(ctx)


def _oracle_mismatch(sample: Sample, earlier: list[Sample]) -> str:
    """Why *sample*'s deployed output is wrong or differs from an earlier sample's; ""."""
    if not sample.oracle:
        return ""
    if sample.oracle.get("mismatch"):
        return f"oracle: {sample.oracle['mismatch']}"
    for other in earlier:
        if other.oracle and other.oracle != sample.oracle:
            return f"oracle differs between samples: {other.oracle} vs {sample.oracle}"
    return ""


def _measure(ctx: Context, journey: Journey, args: argparse.Namespace) -> dict:
    samples: list[Sample] = []
    error = ""
    for _ in range(args.runs):
        try:
            journey.setup(ctx)
        except RuntimeError as exc:
            error = _redact(str(exc))
            break
        load = wait_for_load(args.max_load, args.load_wait_min * 60)
        sample, output = _timed(ctx, journey)
        sample.recording, ctx.recording = ctx.recording, ""
        if journey.name not in _KEEP_INSTALLED:
            ctx.is_installed = False
        # A replay cell never times a full re-proof: the bench fails instead.
        if sample.returncode == 0 and (miss := _replay_miss(ctx, journey, sample)):
            error = miss
            break
        if mismatch := _oracle_mismatch(sample, samples):
            error = mismatch
            break
        sample.load1 = load
        sample.load_ok = load < args.max_load
        samples.append(sample)
        if sample.returncode != 0:
            error = _redact(output)
            break
    valid = [s for s in samples if s.load_ok and s.returncode == 0]
    if not valid and not error:
        error = (
            f"no valid sample: 1-min load stayed >= --max-load {args.max_load} "
            f"in all {len(samples)} run(s)"
        )
    walls = [s.wall_s for s in valid]
    # CPU and counts do not depend on load, so every successful sample counts.
    ok = [s for s in samples if s.returncode == 0]
    cpus = [s.cpu_s for s in ok]
    record = {
        "fixture": ctx.fixture.name,
        "journey": journey.name,
        "rtt_ms": ctx.world.rtt_ms,
        "runs": len(samples),
        "valid_runs": len(valid),
        "p50_s": round(statistics.median(walls), 4) if walls else None,
        "p90_s": round(percentile(walls, 0.9), 4) if walls else None,
        "cpu_p50_s": round(statistics.median(cpus), 4) if cpus else None,
        "traffic": samples[-1].traffic if samples else {},
        "spawns": ok[-1].spawns if ok else {},
        "modules": ok[-1].modules if ok else 0,
        "routes": ok[-1].routes if ok else {},
        "git_verbs": ok[-1].git_verbs if ok else {},
        "fs": ok[-1].fs if ok else {},
        "replay": ok[-1].replay if ok else "",
        **({"oracle": ok[-1].oracle if ok else {}} if journey.oracle else {}),
        # The run asked for the verified-state record's trace: an empty outcome is
        # "untraced" (the record did not engage), never "nothing to report".
        **({"traced": True} if _REPLAY_TRACE[0] in journey.env else {}),
        "samples": [asdict(s) for s in samples],
        "error": error,
    }
    if args.profile and not error:
        record["profile"] = _profile(ctx, journey, Path(args.out).resolve())
    return record


# -- orchestration -------------------------------------------------------------


def _git_sha() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )
    return result.stdout.strip() or "unknown"


def resolve_apm(explicit: str | None, *, instrumented: bool = False) -> list[str]:
    """The shipped apm the bench runs: ``--apm`` when given, else the shared launcher.

    A named executable that is missing fails closed; nothing falls back to another
    build, to ``PATH`` or to ``python -m apm_cli.cli`` (#6295).
    """
    # Only None means omitted: an explicit empty --apm "" is an error, never a fallback.
    if explicit is not None and not explicit.strip():
        raise SystemExit(f"--apm {explicit!r}: empty path (no fallback to another apm)")
    try:
        if explicit is not None:
            if instrumented:
                return [str(explicit_console_script(explicit))]
            return list(apm_command(env={"APM_BINARY_PATH": explicit}))
        return list(apm_command(instrumented=instrumented))
    except LauncherError as exc:
        if explicit is not None:
            if instrumented and Path(explicit).is_file() and os.access(explicit, os.X_OK):
                raise SystemExit(
                    f"--apm {explicit!r} needs an installed console script for instrumentation; no fallback: {exc}"
                ) from exc
            raise SystemExit(
                f"--apm {explicit!r} is not an executable file; pass an installed apm "
                "(a venv's bin/apm or Scripts/apm.exe, or a packaged binary); no fallback"
            ) from exc
        raise SystemExit(f"no shipped apm to bench: {exc}") from exc


def _journeys_for(
    fixture: Fixture, rtt: float, first: bool, wanted: list[str], rtt_journeys: list[str]
) -> list[str]:
    """Boot and plugin journeys run once (first fixture, first RTT); other non-RTT
    journeys only at RTT 0."""
    names = []
    for name in wanted:
        if name in BOOT_JOURNEYS or name in PLUGIN_JOURNEYS:
            if first:
                names.append(name)
            continue
        if rtt != 0 and name not in rtt_journeys:
            continue
        # A monorepo has several roots and local-path deps, which pack refuses by design
        # and the verified-state record never records, so it has nothing to replay.
        if name in (*_GLOBAL, *_PACKS, *_KEEP_INSTALLED) and len(fixture.roots) > 1:
            continue
        # The served policy governs the project checkout only: global installs
        # and the bundle consumer have no governed remote, so they would not
        # exercise it.
        if name in (*_GLOBAL, "install-bundle") and fixture.policy:
            continue
        names.append(name)
    return names


def run(args: argparse.Namespace) -> dict:
    apm = resolve_apm(args.apm, instrumented=args.counts or args.profile)
    work = Path(args.work).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    version = subprocess.run(
        [*apm, "--version"],
        env=guarded_env(os.environ),
        capture_output=True,
        text=True,
        check=False,
    )
    report: dict = {
        "meta": {
            "sha": _git_sha(),
            "apm": apm[0],
            "apm_version": version.stdout.strip(),
            "python": platform.python_version(),
            "git": subprocess.run(
                ["git", "--version"], capture_output=True, text=True, check=False
            ).stdout.strip(),
            "platform": platform.platform(),
            "cpus": os.cpu_count(),
            # Runner CPU class sets absolute CPU seconds; report absolutes per class.
            "cpu_model": cpu_model(),
            "yardstick_cpu_s": yardstick_cpu_s(),
            "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "runs": args.runs,
            "rtt_ms": args.rtt,
            "rtt_journeys": args.rtt_journeys,
            "max_load": args.max_load,
            "uptime_start": _uptime(),
            "timer": timer_resolution(),
        },
        "fixtures": {},
        "results": [],
    }
    print(f"[i] wall clock: {_timer_text(report['meta']['timer'])}", flush=True)
    wanted = args.journeys.split(",") if args.journeys else list(ALL_JOURNEYS)
    for index, name in enumerate(args.fixtures.split(",")):
        fixture = prepare_fixture(name, work)
        report["fixtures"][name] = fixture.stats
        rtts = [0.0] if fixture.real else args.rtt
        with open_world(fixture, work / "worlds" / name) as world:
            ctx = Context(fixture, world, apm, work / "runs" / name)
            ctx.work.mkdir(parents=True, exist_ok=True)
            if args.counts:
                ctx.spawn_log = ctx.work / "spawns.jsonl"
                ctx.count_fs = args.count_fs
            ctx.serial_resolve = args.serial_resolve
            ctx.fresh_project()
            for rtt_index, rtt in enumerate(rtts):
                world.rtt_ms = rtt
                first = index == 0 and rtt_index == 0
                names = _journeys_for(fixture, rtt, first, wanted, args.rtt_journeys)
                for journey in names:
                    record = measure(ctx, _journey(journey, args), args)
                    report["results"].append(record)
                    _progress(record)
                    _write(report, out)
    report["meta"]["uptime_end"] = _uptime()
    _write(report, out)
    return report


def cpu_model() -> str:
    """The runner's CPU model name ("" when unknown)."""
    try:
        if sys.platform.startswith("linux"):
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("model name"):
                    return line.partition(":")[2].strip()
        elif sys.platform == "darwin":
            return subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
        elif sys.platform == "win32":
            import winreg

            key = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
                return str(winreg.QueryValueEx(handle, "ProcessorNameString")[0]).strip()
    except OSError:
        pass
    return platform.processor()


def yardstick_cpu_s() -> float:
    """CPU seconds of a fixed single-thread workload: the runner's speed, not the CLI's.

    Pure-Python arithmetic plus SHA-256 over fixed bytes; same work on every
    runner, so the value tells CPU classes apart. Best of three; each pass runs
    about half a second, well above Windows' 15.6 ms process-time tick.
    """
    data = b"apm-perf-yardstick" * 65536
    best = math.inf
    for _ in range(3):
        start = time.process_time()
        total = 0
        for i in range(6_000_000):
            total += i * i % 7
        for _ in range(48):
            hashlib.sha256(data).digest()
        best = min(best, time.process_time() - start)
    return round(best, 4)


def _uptime() -> str:
    try:
        result = subprocess.run(["uptime"], capture_output=True, text=True, check=False)
    except OSError:  # no ``uptime`` (Windows)
        return "-"
    return result.stdout.strip()


def _progress(record: dict) -> None:
    status = "[x]" if record["error"] else "[+]"
    print(
        f"{status} {record['fixture']} rtt={record['rtt_ms']:g} {record['journey']}: "
        f"p50={record['p50_s']} p90={record['p90_s']} valid={record['valid_runs']}/"
        f"{record['runs']} traffic={record['traffic']}",
        flush=True,
    )
    if record["error"]:
        print(record["error"][-1500:], flush=True)


def _cli_sha(report: dict) -> str:
    """The measured CLI's commit as ``apm --version`` prints it, or ``unknown``.

    A wheel-installed CLI prints no commit; the harness SHA is recorded separately
    and never stands in for it.
    """
    version = report["meta"]["apm_version"]
    if version.endswith(")") and "(" in version:
        sha = version.rsplit("(", 1)[1][:-1].strip()
        if sha and all(c in "0123456789abcdef" for c in sha.lower()):
            return sha
    return "unknown"


def _write(report: dict, out: Path) -> None:
    cli = _cli_sha(report)
    stem = (
        f"journeys-{cli}"
        if cli != "unknown"
        else f"journeys-cli-unknown-{report['meta']['sha'][:12]}"
    )
    (out / f"{stem}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out / f"{stem}.md").write_text(render_markdown(report), encoding="utf-8")


def _cell(value) -> str:
    return "-" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value)


def _spawn_cell(spawns: dict | None) -> str:
    """Total spawns plus the per-executable split, e.g. ``42 (git 40, uv 2)``."""
    if not spawns:
        return "0" if spawns == {} else "N/A"
    split = ", ".join(f"{name} {count}" for name, count in spawns.items())
    return f"{sum(spawns.values())} ({split})"


_NORTH_STAR = ("no-op", "warm", "fresh", "frozen")
SCOREBOARD_HEADER = (
    "| main SHA | measured | "
    + " | ".join(f"{mode} wall / CPU s" for mode, _ in SCOREBOARD_MODES)
    + " | requests (no-op/warm/fresh/frozen/empty) | spawns (no-op/warm/fresh/frozen/empty) "
    "| modules no-op | load1 | worst gap to 1 s (wall / CPU) "
    "| CPU vs previous row (no-op/warm/fresh/frozen) |"
)


def _previous_cpu(text: str) -> tuple[str, dict[str, float]]:
    """The SHA and per-mode CPU p50 of the last scoreboard row in *text*."""
    rows = [
        line
        for line in text.splitlines()
        if line.startswith("| ") and " / " in line and line != SCOREBOARD_HEADER
    ]
    if not rows:
        return "", {}
    cells = [cell.strip() for cell in rows[-1].strip("|").split("|")]
    cpu = {}
    for (mode, _), cell in zip(SCOREBOARD_MODES, cells[2:], strict=False):
        value = cell.rsplit("/", 1)[-1].strip()
        if value not in ("-", ""):
            cpu[mode] = float(value)
    return cells[0], cpu


def _delta(before: float | None, after: float | None) -> str:
    """Speedup factor and change of the whole journey, e.g. ``2.00x -50%``."""
    if not before or after is None:
        return "-"
    return f"{before / after:.2f}x {100 * (after - before) / before:+.0f}%"


def scoreboard_row(report: dict, previous: tuple[str, dict[str, float]] = ("", {})) -> str:
    """One markdown row for the North Star scoreboard (wall and CPU p50 per mode)."""
    by_journey = {r["journey"]: r for r in report["results"] if r["fixture"] == "tree-10"}
    cells, requests, spawns, loads = [], [], [], []
    wall_gaps, cpu_gaps, deltas = [], [], []
    for mode, journey in SCOREBOARD_MODES:
        r = by_journey.get(journey)
        if r is None:
            cells.append("-")
            continue
        loads += [s["load1"] for s in r["samples"]]
        cpu = r.get("cpu_p50_s")
        cells.append(f"{_cell(r['p50_s'])} / {_cell(cpu)}")
        if mode != "boot":
            requests.append(str(r["traffic"].get("requests", "-")))
            hooked = r.get("spawns")
            spawns.append("N/A" if hooked is None else str(sum(hooked.values())))
        if mode in _NORTH_STAR:
            if r["p50_s"] is not None:
                wall_gaps.append(r["p50_s"] - 1.0)
            if cpu is not None:
                cpu_gaps.append(cpu - 1.0)
            deltas.append(_delta(previous[1].get(mode), cpu))
    noop = by_journey.get("install-noop") or {}
    load = f"{min(loads)}-{max(loads)}" if loads else "-"
    wall_gap = f"{max(wall_gaps):+.2f}" if wall_gaps else "-"
    cpu_gap = f"{max(cpu_gaps):+.2f}" if cpu_gaps else "-"
    vs = f"vs {previous[0]}: " + " / ".join(deltas) if previous[0] else "first row"
    return (
        f"| {_cli_sha(report)} | {report['meta']['started']} | "
        + " | ".join(cells)
        + f" | {'/'.join(requests)} | {'/'.join(spawns)} | {noop.get('modules') or '-'} "
        f"| {load} | {wall_gap} / {cpu_gap} s | {vs} |"
    )


def append_scoreboard(report: dict, path: Path) -> None:
    """Append this run's row to *path*, writing the header on first use."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    previous = (
        _previous_cpu(text[text.find(SCOREBOARD_HEADER) :])
        if SCOREBOARD_HEADER in text
        else ("", {})
    )
    if SCOREBOARD_HEADER not in text:
        separator = "|" + "---|" * SCOREBOARD_HEADER.count(" | ") + "---|"
        text += f"\n{SCOREBOARD_HEADER}\n{separator}\n"
    path.write_text(text + scoreboard_row(report, previous) + "\n", encoding="utf-8")


def render_markdown(report: dict) -> str:
    meta = report["meta"]
    lines = [
        f"# APM journey benchmarks: CLI @ {_cli_sha(report)} (harness @ {meta['sha'][:12]})",
        "",
        f"- CLI: `{meta['apm_version']}` ({meta['apm']})",
        f"- Host: {meta['platform']}, {meta['cpus']} CPUs, Python {meta['python']}",
        f"- Wall clock: {_timer_text(meta.get('timer'))}",
        f"- Started: {meta['started']}; runs per cell: {meta['runs']}; "
        f"samples count only at 1-min load < {meta['max_load']}",
        f"- uptime at start: `{meta['uptime_start']}`",
        f"- uptime at end: `{meta.get('uptime_end', 'running')}`",
        "",
        "## Fixtures",
        "",
    ]
    for name, stats in report["fixtures"].items():
        lines.append(f"- `{name}`: " + ", ".join(f"{k}={v}" for k, v in stats.items()))
    lines += [
        "",
        "## Results",
        "",
        "| fixture | rtt ms | journey | p50 s | p90 s | CPU p50 s | valid/runs | requests "
        "| round trips | connects | spawns | modules | load1 range | error |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in report["results"]:
        loads = [s["load1"] for s in r["samples"]]
        load_range = f"{min(loads)}-{max(loads)}" if loads else "-"
        t = r["traffic"]
        lines.append(
            f"| {r['fixture']} | {r['rtt_ms']:g} | {r['journey']} | {_cell(r['p50_s'])} "
            f"| {_cell(r['p90_s'])} | {_cell(r.get('cpu_p50_s'))} | {r['valid_runs']}/{r['runs']} "
            f"| {t.get('requests', '-')} | {t.get('round_trips', '-')} | {t.get('connects', '-')} "
            f"| {_spawn_cell(r.get('spawns'))} | {r.get('modules') or '-'} | {load_range} "
            f"| {'yes' if r['error'] else ''} |"
        )
    routed = [r for r in report["results"] if r.get("routes")]
    if routed:
        lines += ["", "## Requests by route (last valid sample)", ""]
        lines += ["| fixture | rtt ms | journey | route | count |", "|---|---|---|---|---|"]
        for r in routed:
            for route, count in r["routes"].items():
                lines.append(
                    f"| {r['fixture']} | {r['rtt_ms']:g} | {r['journey']} | `{route}` | {count} |"
                )
    lines += _scaling(report)
    return "\n".join(lines) + "\n"


def _scaling(report: dict) -> list[str]:
    trees = [name for name in TREE_RECIPES if name in report["fixtures"]]
    if len(trees) < 2:
        return []
    cells: dict[tuple[str, float], dict[str, str]] = {}
    for r in report["results"]:
        if r["fixture"] in trees and r["journey"] not in BOOT_JOURNEYS:
            cells.setdefault((r["journey"], r["rtt_ms"]), {})[r["fixture"]] = _cell(r["p50_s"])
    lines = ["", "## Scaling (p50 s by tree size)", ""]
    lines.append("| journey | rtt ms | " + " | ".join(trees) + " |")
    lines.append("|---|---|" + "---|" * len(trees))
    for (journey, rtt), row in sorted(cells.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        lines.append(
            f"| {journey} | {rtt:g} | " + " | ".join(row.get(t, "-") for t in trees) + " |"
        )
    return lines


def verify_real(args: argparse.Namespace) -> int:
    """Install each REAL_PACKAGES entry alone; exit 1 when any fails to resolve."""
    apm = resolve_apm(args.apm)
    work = Path(args.work).resolve() / "verify-real"
    remove_tree(work)
    failures = 0
    isolated, env = isolated_environment(work / "env")
    with counting_tunnel() as tunnel:
        world = _RealWorld(isolated, env, tunnel)
        for index, spec in enumerate(REAL_PACKAGES):
            project = work / f"p{index}"
            project.mkdir(parents=True)
            text = consumer_manifest("verify", [spec], ("copilot",))
            write_lf(project / "apm.yml", text)
            result = subprocess.run(
                [*apm, "install"],
                cwd=project,
                env=guarded_env(world.env),
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
            ok = result.returncode == 0
            failures += 0 if ok else 1
            print(f"{'[+]' if ok else '[x]'} {spec}", flush=True)
            if not ok:
                print((result.stdout + result.stderr)[-1500:], flush=True)
    return 1 if failures else 0


def _explicit_options(argv: list[str]) -> set[str]:
    """Destination names of the ``--options`` the caller actually passed."""
    return {arg[2:].split("=", 1)[0].replace("-", "_") for arg in argv if arg.startswith("--")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.benchmarks.journeys")
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("run", help="run journeys and write JSON + markdown")
    run_parser.add_argument("--fixtures", default="tree-10,tree-50,tree-200,monorepo-4")
    run_parser.add_argument(
        "--journeys", default="", help=f"comma list; default all: {ALL_JOURNEYS}"
    )
    run_parser.add_argument(
        "--rtt", default="0,30,100", type=lambda v: [float(x) for x in v.split(",")]
    )
    run_parser.add_argument(
        "--rtt-journeys",
        default=",".join(DEFAULT_RTT_JOURNEYS),
        type=lambda v: v.split(","),
        help="journeys also measured at non-zero RTT (all journeys run at RTT 0)",
    )
    run_parser.add_argument("--runs", type=int, default=5)
    run_parser.add_argument("--max-load", type=float, default=30.0)
    run_parser.add_argument("--load-wait-min", type=float, default=30.0)
    run_parser.add_argument(
        "--profile", action="store_true", help="one extra cProfile run per cell"
    )
    run_parser.add_argument(
        "--counts",
        action="store_true",
        help="count subprocess spawns and imported modules of each apm child",
    )
    run_parser.add_argument(
        "--count-fs",
        action="store_true",
        help="with --counts, also count files written, lockfile reads, realpath/stat "
        "calls and hashing (adds CPU: counts only, never compare its timings)",
    )
    run_parser.add_argument(
        "--serial-resolve",
        action="store_true",
        help="resolve sequentially (APM_RESOLVE_PARALLEL=1) so work counts repeat exactly; "
        "the parallel resolve moves them by a few calls (#5838). Never for timed claims",
    )
    run_parser.add_argument(
        "--trace-fresh",
        action="store_true",
        help="release budget (#6279): the fresh install journeys also carry the "
        "verdict-record trace, so every sample proves the shipped entrypoint ran",
    )
    run_parser.add_argument(
        "--preset",
        choices=("scoreboard",),
        default=None,
        help="scoreboard: tree-10, rtt 30, 5 runs, the North Star modes + boot, counts on",
    )
    run_parser.add_argument(
        "--scoreboard", default=None, help="append the North Star row to this markdown file"
    )
    for p in (run_parser, sub.add_parser("verify-real", help="check REAL_PACKAGES resolve")):
        p.add_argument("--apm", default=None)
        p.add_argument("--work", default=str(REPO_ROOT / "build" / "perf-work"))
    run_parser.add_argument("--out", default=str(REPO_ROOT / "build" / "perf"))
    board = sub.add_parser("scoreboard", help="append a North Star row from a journeys JSON")
    board.add_argument("file", help="scoreboard markdown file to append to")
    board.add_argument(
        "json", nargs="+", help="journeys-<sha>.json files of one CLI SHA (chunks are merged)"
    )
    args = parser.parse_args(argv)
    if args.command == "scoreboard":
        reports = [json.loads(Path(j).read_text(encoding="utf-8")) for j in args.json]
        report = reports[0]
        for extra in reports[1:]:
            report["results"] += extra["results"]
        append_scoreboard(report, Path(args.file))
        return 0
    if args.command == "verify-real":
        return verify_real(args)
    if args.preset == "scoreboard":
        # The preset replaces defaults only; explicit flags (e.g. --runs 1) still win.
        given = _explicit_options(argv if argv is not None else sys.argv[1:])
        for key, value in SCOREBOARD_PRESET.items():
            if key not in given:
                setattr(args, key, value)
        if "rtt_journeys" not in given:
            args.rtt_journeys = args.journeys.split(",")
        args.counts = True
    report = run(args)
    if args.scoreboard:
        append_scoreboard(report, Path(args.scoreboard))
    return 1 if any(r["error"] for r in report["results"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
