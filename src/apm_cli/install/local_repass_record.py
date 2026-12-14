"""Replay an unchanged local-plugin ``apm install -g`` (#5838, AUD rulings C1-C6, Q1, R4/R11).

``apm install -g [--target T] <local dir>...`` run again over unchanged plugins
re-resolves, re-scans and re-integrates every package to prove that nothing
changed. That verdict is a pure function of what the run read. A run the
engine proves a no-op therefore records its exact output, keyed by the dynamic
read set it performed (install/read_set.py), and the next identical run
replays that output after re-probing the same set. Anything else, or any
doubt, runs the CLI: the full path is the authority and this path never fails
closed or prints diagnostics of its own (C5).

A record is written only when the recording run exited 0, the engine reported
its no-op summary, it printed no warning other than an allowlisted static notice
(install/static_notices.py), no clock-dependent token besides the templated
elapsed seconds, and it wrote, spawned and connected nothing (C2). A hit writes
and deletes nothing.

Integrity (C4): the per-user key (install/verdict_key.py) and the records live
in the APM home, outside every project and the cache, in a directory owned by
the current user and writable by nobody else; a record is ``<mac>\\n<body>``, and
the MAC is checked over the raw body before it is parsed. The body binds the
user, the home, the build, argv, cwd, the environment and the output
presentation; it is valid from its issue time to the earliest of 24 hours, the
policy cache freshness and the update check's due time (R4/R11).

On Windows (car D) the read set runs through the same hook; privacy (C4) is
judged by the key's own Windows owner (install/verdict_key_windows.py: owner SID
and DACL allowlist, no reparse point) and the user identity is the token user.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from apm_cli.install import verdict_core
from apm_cli.install import verdict_record as vr

RECORD_VERSION = 1
_PREFIX = "repass-"
_SUFFIX = ".rec"
_GLOBAL = ("-g", "--global")
_TARGET = ("-t", "--target")
# Shell bookkeeping that never reaches an install verdict.
_VOLATILE_ENV = frozenset({"_", "OLDPWD", "PWD", "SHLVL", "PS1", "TERM_SESSION_ID"})
# command_logger.install_summary: the engine found nothing to install, update or clean.
_NOOP_SUMMARY = "No changes -- install state already up to date in "
_ELAPSED_RE = re.compile(r"(up to date in )\d+\.\d(s\.)")


def parse(argv: list[str]) -> tuple[str | None, list[str]] | None:
    """``(target, local dirs)`` of a served argv, else None."""
    if os.name not in ("posix", "nt") or argv[:1] != ["install"]:
        return None
    target, paths, scoped = None, [], False
    rest = iter(argv[1:])
    for token in rest:
        if token in _GLOBAL and not scoped:
            scoped = True
        elif token in _TARGET and target is None:
            target = next(rest, None)
            if not target or target.startswith("-"):
                return None
        elif token.startswith("--target=") and target is None:
            target = token.split("=", 1)[1]
        elif token.startswith("-") or not os.path.isdir(token):
            return None
        else:
            paths.append(token)
    return (target, paths) if scoped and paths else None


def _private_dir(path: Path, *, admin_owner: bool = False) -> bool:
    """A directory owned by the current user that nobody else can write (C4).

    On Windows, *admin_owner* also accepts a directory an elevated process created
    (owned by BUILTIN\\Administrators) whose DACL grants only the user, SYSTEM and
    Administrators: the APM home, which APM does not re-own.
    """
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if os.name == "nt":
        return stat.S_ISDIR(info.st_mode) and _private_on_windows(
            path, admin_owner=admin_owner, write_only=admin_owner
        )
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and not stat.S_IMODE(info.st_mode) & 0o022
    )


def _private_file(path: Path, info: os.stat_result) -> bool:
    """A record file only the current user can read or write (C4)."""
    if not stat.S_ISREG(info.st_mode):
        return False
    if os.name == "nt":
        return _private_on_windows(path)
    return info.st_uid == os.geteuid() and not info.st_mode & 0o077


def _private_on_windows(path: Path, *, admin_owner: bool = False, write_only: bool = False) -> bool:
    from apm_cli.install import verdict_key_windows

    try:
        return verdict_key_windows.private_to_current_user(
            path, admin_owner=admin_owner, write_only=write_only
        )
    except OSError:
        return False


def _user() -> str:
    """Who the record belongs to: the effective uid, or the Windows user profile."""
    if hasattr(os, "geteuid"):
        return str(os.geteuid())
    return "nt:" + os.path.normcase(os.path.realpath(os.path.expanduser("~")))


def _records() -> Path:
    return vr._apm_home() / vr.RECORDS_DIR


def _record_path(argv: list[str]) -> Path:
    keyed = "\x00".join([_user(), os.path.realpath(os.getcwd()), *argv])
    name = hashlib.sha256(keyed.encode("utf-8", "surrogateescape")).hexdigest()[:40]
    return _records() / f"{_PREFIX}{name}{_SUFFIX}"


def _key(*, create: bool) -> bytes | None:
    home = vr._apm_home()
    if not _private_dir(home, admin_owner=True):
        return None
    cache = vr._cache_root()
    if cache is not None:
        real_home, real_cache = Path(os.path.realpath(home)), Path(os.path.realpath(cache))
        if real_home == real_cache or real_cache in real_home.parents:
            return None  # a restored cache could ship a key (QL D2)
    return vr._key(create=create)


def _binding(argv: list[str], env: dict[str, str], presentation: bytes) -> dict:
    kept = sorted((k, v) for k, v in env.items() if k not in _VOLATILE_ENV)
    env_digest = hashlib.sha256(
        "\x00".join(f"{k}={v}" for k, v in kept).encode("utf-8", "surrogateescape")
    ).hexdigest()
    return {
        "v": RECORD_VERSION,
        "euid": _user(),
        "home": os.path.realpath(os.path.expanduser("~")),
        "apm_home": os.path.realpath(vr._apm_home()),
        "build": hashlib.sha256(verdict_core.build_identity()).hexdigest(),
        "version": str(getattr(sys.modules.get("apm_cli"), "__version__", "")),
        "platform": f"{sys.platform}|{sys.version_info[:2]}",
        "argv": list(argv),
        "cwd": os.path.realpath(os.getcwd()),
        "env": env_digest,
        "presentation": presentation.decode("utf-8", "surrogateescape"),
        "umask": _umask(),
    }


def _umask() -> int:
    """The process umask (it sets the modes of files the full path creates)."""
    from apm_cli.cache.deploy_store import process_umask

    return process_umask()


def _ignored() -> tuple[str, ...]:
    """The record's own files and the lifecycle locks: never verdict inputs."""
    from apm_cli.core.deployment_ledger import LOCAL_STATE_DIR
    from apm_cli.install.locking import _LIFECYCLE_LOCK_NAME

    home = vr._apm_home()
    return (
        str(home / vr.KEY_FILE),
        str(home / _LIFECYCLE_LOCK_NAME),
        str(Path.home() / LOCAL_STATE_DIR / _LIFECYCLE_LOCK_NAME),
    )


def _try_lock() -> Any:
    """Both lifecycle locks without waiting or printing; a busy lock is a miss (C5)."""
    from apm_cli.install import locking

    deployment, metadata = locking.deployment_root_lock(), locking.lifecycle_lock()
    locking._reject_symlinked_lock(Path.home().absolute(), Path(deployment.lock_file))
    deployment.acquire(timeout=0)
    try:
        locking._validate_lifecycle_lock_path(Path(metadata.lock_file))
        metadata.acquire(timeout=0)
    except BaseException:
        deployment.release()
        raise
    return locking.LifecycleLockHandle(deployment, metadata)


def _candidate(argv: list[str]) -> bool:
    """A re-pass: every requested directory is already in the user lockfile.

    Only a candidate pays for read-set capture; a first install never records.
    """
    _target, paths = parse(argv) or (None, [])
    lock = verdict_core.read_nofollow(vr._apm_home() / "apm.lock.yaml")
    if not lock:
        return False
    text = lock.decode("utf-8", "surrogateescape")
    if os.name != "nt":
        return all(f"local_path: {os.path.abspath(path)}" in text for path in paths)
    locked = {os.path.normcase(os.path.normpath(value)) for value in _local_paths(text)}
    return all(os.path.normcase(os.path.abspath(path)) in locked for path in paths)


def _local_paths(text: str) -> Iterator[str]:
    """Every ``local_path:`` scalar, unquoted (plain, single or double quoted)."""
    for line in text.splitlines():
        key, sep, value = line.strip().partition("local_path:")
        if key or not sep:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] == "'":
            value = value[1:-1].replace("''", "'")
        elif len(value) >= 2 and value[0] == value[-1] == '"':
            value = value[1:-1].replace("\\\\", "\\")
        yield value


def _trace(message: str) -> None:
    vr._trace(message)


def replay(argv: list[str]) -> bool:
    """Print the recorded no-op and return True, or return False to run the CLI (C5)."""
    started = time.perf_counter()
    if parse(argv) is None or not vr._hits_allowed():
        return False
    try:
        path = _record_path(argv)
        if not os.path.lexists(path):
            return False
    except (OSError, ValueError):
        return False
    lock = None
    try:
        from apm_cli.install import read_set

        lock = _try_lock()
        key = _key(create=False)
        if key is None or not _private_dir(path.parent):
            raise vr._Miss("no private key")
        if not _private_file(path, os.lstat(path)):
            raise vr._Miss("record not private")
        raw = verdict_core.read_nofollow(path) or b""
        mac, _, body = raw.partition(b"\n")
        expected = hmac.new(key, body, hashlib.sha256).hexdigest().encode()
        if not hmac.compare_digest(mac, expected):
            raise vr._Miss("record MAC")  # before parsing (C4)
        record = json.loads(body.decode("utf-8"))
        if record.get("binding") != _binding(argv, dict(os.environ), vr._presentation()):
            raise vr._Miss("inputs changed: binding")
        now = time.time_ns()
        issued, expires = int(record["issued_ns"]), int(record["expires_ns"])
        if not issued <= now <= expires:
            raise vr._Miss("outside the record window")
        changed = read_set.unchanged(record["reads"], issued)
        if changed:
            raise vr._Miss(f"inputs changed: {changed}")
        stdout_text, stderr_text = str(record["stdout"]), str(record["stderr"])
        for stream, text in ((sys.stdout, stdout_text), (sys.stderr, stderr_text)):
            text.encode(getattr(stream, "encoding", None) or "utf-8")
    except Exception as exc:
        if lock is not None:
            lock.release()
        _trace(f"miss ({exc if isinstance(exc, vr._Miss) else type(exc).__name__})")
        return False
    try:
        elapsed = f"{time.perf_counter() - started:.1f}"
        sys.stdout.write(stdout_text.replace(vr._ELAPSED, elapsed))
        sys.stderr.write(stderr_text)
        sys.stdout.flush()
        _trace("hit")
        return True
    finally:
        lock.release()


@contextmanager
def recording(argv: list[str]) -> Iterator[None]:
    """Run the CLI noting its read set; record its output when it proved a no-op."""
    try:
        armed = parse(argv) is not None and vr._hits_allowed() and _candidate(argv)
    except Exception:
        armed = False
    if not armed:
        yield
        return
    from apm_cli.install import read_set, static_notices

    static_notices.reset()
    entry = (dict(os.environ), vr._presentation())
    try:
        import tempfile

        # Scratch a no-op may write through, if it leaves nothing there.
        transient = (str(vr._apm_home() / "install-snapshots"),)
        # #6053 H2: the temp dir is where the run makes its own scratch, never a
        # transient root; sources under it are judged like any other input.
        reads = read_set.start(_ignored(), transient, scratch=(tempfile.gettempdir(),))
    except Exception:  # never in the way of the CLI (C5)
        reads = None
    started = time.time()
    settled: list[tuple] = []
    if reads is not None:
        import atexit

        # Registered first, so it runs after every exit handler the CLI registers
        # (its scratch cleanup): the record judges the state the process leaves.
        atexit.register(lambda: settled and _settle(*settled[0]))
    out, err = verdict_core.Tee(sys.stdout), verdict_core.Tee(sys.stderr)
    sys.stdout, sys.stderr = out, err  # type: ignore[assignment]
    code: object = 1
    try:
        yield
        code = 0
    except SystemExit as exc:
        code = 0 if exc.code is None else exc.code
        raise
    finally:
        sys.stdout, sys.stderr = out.stream, err.stream
        if reads is not None:
            settled.append(
                (argv, entry, reads, started, "".join(out.parts), "".join(err.parts), code)
            )


def _output_refusal(stdout_text: str, stderr_text: str) -> str:
    from apm_cli.install import static_notices
    from apm_cli.install.verdict_write import unsettled_line

    # The one owner of the warning-line check: styling stripped, other escapes refused.
    unsettled = unsettled_line(stdout_text + stderr_text, allowed=static_notices.allowed_line)
    if unsettled is not None:
        return f"a warning or error line: {unsettled[:80]}"
    if _NOOP_SUMMARY not in stdout_text:
        return "the engine did not report a no-op"
    if vr._CLOCK_RE.search(stdout_text) or vr._CLOCK_RE.search(stderr_text):
        return "clock-dependent output"
    return ""


def _settle(
    argv: list[str],
    entry: tuple[dict[str, str], bytes],
    reads: Any,
    started: float,
    stdout_text: str,
    stderr_text: str,
    code: object,
) -> None:
    from apm_cli.install import read_set

    read_set.stop(reads)
    settling = time.perf_counter()
    try:
        if code != 0:
            raise ValueError("exit")
        refusal = _output_refusal(stdout_text, stderr_text)
        if refusal:
            raise ValueError(refusal)
        stdout_text, stamps = _ELAPSED_RE.subn(rf"\g<1>{vr._ELAPSED}\g<2>", stdout_text)
        if stamps != 1:
            raise ValueError("elapsed")
        issued = time.time_ns()
        _target, sources = parse(argv) or (None, [])
        # C2/C3: raises on a write, spawn, link or special file.
        from apm_cli.install import listing_capability

        # The record's own directories are judged before anything is created inside them.
        if not _private_dir(vr._apm_home()):
            raise ValueError("APM home not private")
        _records().mkdir(mode=0o700, exist_ok=True)  # never inside an unproven home
        if not _private_dir(_records()):
            raise ValueError("records directory not private")
        device = listing_capability.probe_device(_records() / ".listing-probe")
        devices = frozenset() if device is None else frozenset({device})
        shot = read_set.snapshot(
            reads, issued, (*sources, str(vr._apm_home())), devices, reads.started_ns
        )
        _require_declared_inputs(shot, sources)
        key = _key(create=True)
        if key is None:
            home_ok = _private_dir(vr._apm_home(), admin_owner=True)
            raise ValueError("no private key" + ("" if home_ok else " (APM home not private)"))
        from apm_cli.install import verdict_inputs, verdict_policy

        notice, due = verdict_inputs.notice_schedule(started)
        expires = min(verdict_policy._expiry(issued / 1e9), due or float("inf"))
        record = {
            "binding": _binding(argv, *entry),
            "issued_ns": issued,
            "expires_ns": int(expires * 1e9),
            "reads": shot,
            "stdout": stdout_text,
            "stderr": "".join(
                line
                for line in stderr_text.splitlines(keepends=True)
                if "verdict record:" not in line
            ),
            "notice": notice,
        }
        # The MAC binds the raw bytes, so key order is irrelevant: compact and unsorted.
        body = json.dumps(record, separators=(",", ":")).encode("utf-8")
        _write(_record_path(argv), hmac.new(key, body, hashlib.sha256).hexdigest().encode(), body)
        spent = time.perf_counter() - settling
        _trace(f"recorded ({len(shot['paths'])} paths, {len(body)} bytes, {spent:.3f}s)")
    except Exception as exc:  # no record; the run's own result stands (C5)
        _trace(f"no record ({exc if isinstance(exc, ValueError) else type(exc).__name__})")


def _require_declared_inputs(shot: dict, sources: list[str]) -> None:
    """Fail closed: a read set that misses the run's own declared inputs proves nothing.

    Every recording run reads the user lockfile and probes each requested source
    directory; a capture that saw neither (an empty or broken read set) would key
    a record that replays over any change.
    """
    keyed = shot.get("paths") or {}
    declared = [str(vr._apm_home() / "apm.lock.yaml"), *(os.path.abspath(p) for p in sources)]
    missing = [path for path in declared if path not in keyed]
    if missing:
        raise ValueError(f"read set misses a declared input: {missing[0]}")


def _write(path: Path, mac: bytes, body: bytes) -> None:
    import tempfile

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "nt" and not _private_dir(path.parent):
        from apm_cli.install import verdict_key_windows

        verdict_key_windows.restrict_to_current_user(path.parent)
    if not _private_dir(path.parent):
        raise ValueError("records directory not private")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".record-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(mac + b"\n" + body)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
