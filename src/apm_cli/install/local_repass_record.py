"""RESEARCH (#5838 L3, never shipped): replay an unchanged local-plugin ``install -g``.

``apm install -g [--target T] <local dir>...`` re-run over unchanged plugins
re-resolves, re-scans and re-integrates every package to prove nothing changed.
That verdict is a pure function of what the run reads, so, like the verified-state
record of a project no-op (#4977, ``verdict_record``), the run that proved it
records an HMAC over every input plus its exact output, and the next identical
run replays that output after re-reading every input. Anything else runs the CLI.

Proof of a no-op: the full run's keyed state is digested at entry and again at
exit with the entry environment; a record is written only when both digests are
equal (the run changed nothing it reads), it exited 0, and it printed no warning,
error or clock-dependent line. A hit writes nothing.

Keyed inputs (read live on every hit):
  - the APM build identity, version, platform, argv, cwd and output presentation;
  - the whole entry environment except shell bookkeeping variables;
  - every file under the APM home (manifest, lockfile, config, package images),
    except the verdict records, the cache, the key and the lifecycle lock;
  - every requested source tree: listing, file bytes and link targets;
  - every user target root (listing, bytes and link targets of every file), and
    the kind of each, so a new target root or a foreign file misses;
  - the user MCP and TLS surfaces, the policy cache, the lifecycle scripts, the
    git identity and config, and the update-notice schedule (as the project record).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from apm_cli.install import verdict_record as vr

RECORD_VERSION = 1
_PREFIX = "repass-"
_GLOBAL = ("-g", "--global")
_TARGET = ("-t", "--target")
# Every user target root (integration/targets.py user_root_dir, plus the roots
# whose profile resolves one), relative to the home.
_USER_ROOTS = (
    ".agents",
    ".claude",
    ".codeium/windsurf",
    ".codex",
    ".config/opencode",
    ".copilot",
    ".cursor",
    ".gemini",
    ".grok",
    ".hermes",
    ".kiro",
    ".openclaw",
    ".pi/agent",
    "agent-data",
)
# Shell bookkeeping that never reaches an install verdict.
_VOLATILE_ENV = frozenset({"_", "OLDPWD", "PWD", "SHLVL", "PS1", "TERM_SESSION_ID"})
# core/scope.warn_unsupported_user_scope: a pure function of the selected target
# names (argv, or detection over the keyed roots, config and env) and the build's
# KNOWN_TARGETS (build identity), so a replay prints it byte-identical.
_STATIC_NOTICE = re.compile(r"^\s*\[!\] User scope does not deploy these primitives: ")
# command_logger.install_summary: the engine found nothing to install, update or clean.
_NOOP_SUMMARY = "No changes -- install state already up to date in "
_ELAPSED_RE = re.compile(r"((?:APM dependenc(?:y|ies)|up to date) in )\d+\.\d(s\.)")


def parse(argv: list[str]) -> tuple[str | None, list[str]] | None:
    """``(target, local dirs)`` of a served argv, else None."""
    if argv[:1] != ["install"]:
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


def _record_path(argv: list[str]) -> Path:
    keyed = "\x00".join([os.path.realpath(Path.cwd()), *argv]).encode("utf-8", "surrogateescape")
    name = _PREFIX + hashlib.sha256(keyed).hexdigest()[:40] + ".json"
    return vr._apm_home() / vr.RECORDS_DIR / name


def _trusted() -> bool:
    """The key and records live outside the cache root. At user scope the APM home
    is under the cwd (the home) by design, so only the cache condition applies."""
    home, cache = Path(os.path.realpath(vr._apm_home())), vr._cache_root()
    if cache is None:
        return True
    cache = Path(os.path.realpath(cache))
    return home != cache and cache not in home.parents


def _env() -> dict[str, str]:
    return vr._ENTRY_ENV if vr._ENTRY_ENV is not None else dict(os.environ)


def _walk(digest: vr._Digest, tag: str, base: str) -> None:
    """Kind, listing, bytes and link targets of everything under *base*."""
    from apm_cli.install.verdict_inputs import _kind

    digest.put(f"{tag}:kind", _kind(base))
    for rel, files, dirs in vr._tree(base):
        listing = [entry.name for entry in files] + ["/", *dirs]
        digest.put(f"{tag}:listing:{rel}", "\x00".join(listing).encode("utf-8", "surrogateescape"))
        for entry in files:
            name = f"{tag}:{rel}/{entry.name}" if rel else f"{tag}:{entry.name}"
            if entry.is_symlink():
                digest.put(
                    f"link-{name}", os.readlink(entry.path).encode("utf-8", "surrogateescape")
                )
            else:
                digest.file(name, entry.path)


def _inputs(digest: vr._Digest, argv: list[str], record: dict) -> None:
    _core(digest, argv)
    _extended(digest, record)


def _extended(digest: vr._Digest, record: dict) -> None:
    """Inputs named by probing owners (MCP and TLS surfaces, git, the notice schedule)."""
    from apm_cli.install import verdict_git, verdict_inputs

    root = Path.cwd()
    if verdict_git._git_env_include():
        raise ValueError("git config include")
    git_system = str(record.get("git_system", ""))
    digest.put("git-binary", verdict_git._git_identity().encode("utf-8", "surrogateescape"))
    digest.put("git-system", git_system.encode("utf-8", "surrogateescape"))
    verdict_git._git_config_bytes(digest, root, git_system)
    surfaces = list(record.get("surfaces") or [])
    digest.put("surfaces", "\x00".join(surfaces).encode("utf-8", "surrogateescape"))
    for surface in surfaces:
        if not surface.startswith("\x00"):
            digest.file(f"surface:{surface}", Path(surface))
    verdict_inputs.key_startup(digest, root, str(record.get("notice", "")), surfaces)


def _core(digest: vr._Digest, argv: list[str]) -> None:
    """Inputs at fixed locations: the entry state a recording run compares at exit."""
    from apm_cli.install.locking import _LIFECYCLE_LOCK_NAME

    root = Path.cwd()
    _target, paths = parse(argv) or (None, [])
    digest.put("version", f"repass-{RECORD_VERSION}".encode())
    digest.put("build", str(getattr(sys.modules.get("apm_cli"), "__version__", "")).encode())
    digest.put("build-id", vr._build_identity())
    digest.put("argv", "\x00".join(argv).encode("utf-8", "surrogateescape"))
    digest.put("cwd", os.path.realpath(root).encode("utf-8", "surrogateescape"))
    digest.put("platform", f"{sys.platform}|{os.sep}|{sys.version_info[:2]}".encode())
    digest.put("presentation", vr._ENTRY_PRESENTATION or vr._presentation())
    env = sorted((k, v) for k, v in _env().items() if k not in _VOLATILE_ENV)
    digest.put("env", "\x00".join(f"{k}={v}" for k, v in env).encode("utf-8", "surrogateescape"))
    home = Path(os.path.expanduser("~"))
    for rel in vr._USER_SURFACES:
        digest.file(f"user:{rel}", home / rel)
    unkeyed = (vr.KEY_FILE, _LIFECYCLE_LOCK_NAME)
    for rel, files, _dirs in vr._tree(str(vr._apm_home()), skip=(vr.RECORDS_DIR, "cache")):
        for entry in files:
            if entry.name in unkeyed:
                continue
            if entry.is_symlink():
                raise ValueError("linked APM home entry")
            digest.file(f"home:{rel}/{entry.name}" if rel else f"home:{entry.name}", entry.path)
    cache = vr._cache_root()
    if cache is not None:
        for rel, files, _dirs in vr._tree(str(cache / "policy_v1")):
            for entry in files:
                name = f"{rel}/{entry.name}" if rel else entry.name
                digest.put(f"policy-mtime:{name}", b"%d" % entry.stat().st_mtime_ns)
                digest.file(f"policy:{name}", entry.path)
    for rel in _USER_ROOTS:
        _walk(digest, f"root:{rel}", str(home / rel))
    for index, path in enumerate(paths):
        real = os.path.realpath(path)
        digest.put(f"source-path:{index}", real.encode("utf-8", "surrogateescape"))
        _walk(digest, f"source:{index}", real)


def _mac(key: bytes, argv: list[str], record: dict) -> vr._Digest:
    digest = vr._Digest(key)
    _inputs(digest, argv, record)
    vr._body(digest, record)
    return digest


def _trace(message: str) -> None:
    vr._trace(message)


def replay(argv: list[str]) -> bool:
    """Print the recorded no-op and return True, or return False to run the CLI."""
    started = time.perf_counter()
    if parse(argv) is None or not vr._hits_allowed():
        return False
    try:
        path = _record_path(argv)
        if not os.path.lexists(path) or not _trusted():
            return False
    except (OSError, ValueError):
        return False
    lock = None
    try:
        from apm_cli.install.locking import acquire_lifecycle_lock

        lock = acquire_lifecycle_lock()
        key = vr._key(create=False)
        raw = vr._read_nofollow(path)
        if key is None or raw is None:
            raise vr._Miss("no record")
        record = json.loads(raw.decode("utf-8"))
        if record.get("v") != RECORD_VERSION or int(record.get("exit", 1)) != 0:
            raise vr._Miss("record version")
        now = time.time()
        if (
            now > float(record.get("expires_at", 0))
            or now < float(record.get("issued_at", 0)) - 300
        ):
            raise vr._Miss("expired")
        digest = _mac(key, argv, record)
        import hmac

        if not hmac.compare_digest(digest.hexdigest(), str(record.get("mac", ""))):
            old = dict(record.get("tags") or [])
            changed = sorted(t for t, h in digest.tags if old.get(t) != h)
            raise vr._Miss(f"inputs changed: {', '.join(changed[:6])}")
        stdout_text, stderr_text = str(record["stdout"]), str(record.get("stderr", ""))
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
    """Run the CLI; record its output when it changed none of its keyed inputs."""
    if parse(argv) is None or not vr._hits_allowed():
        yield
        return
    entry = (vr._env_snapshot(), vr._presentation())
    started = time.time()
    before = None
    try:
        key = vr._key(create=True) if _trusted() else None
        vr._ENTRY_ENV, vr._ENTRY_PRESENTATION = entry
        if key is not None:
            digest = vr._Digest(key)
            _core(digest, argv)
            before = digest.hexdigest()
    except (OSError, ValueError, TypeError) as exc:
        _trace(f"no record ({type(exc).__name__})")
    finally:
        vr._ENTRY_ENV, vr._ENTRY_PRESENTATION = None, None
    out, err = vr._Tee(sys.stdout), vr._Tee(sys.stderr)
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
        if before is not None:
            _settle(argv, entry, key, started, before, "".join(out.parts), "".join(err.parts), code)


def _settle(
    argv: list[str],
    entry: Any,
    key: bytes,
    started: float,
    before: str,
    stdout_text: str,
    stderr_text: str,
    code: object,
) -> None:
    if code != 0:
        _trace("no record (exit)")
        return
    text = stdout_text + stderr_text
    warned = [
        line
        for line in text.splitlines()
        if vr._WARNING_LINE.match(line) and not _STATIC_NOTICE.match(line)
    ]
    if warned:
        _trace(f"no record (a warning or error line: {warned[0].strip()[:80]})")  # lesson 7
        return
    stdout_text, stamps = _ELAPSED_RE.subn(rf"\g<1>{vr._ELAPSED}\g<2>", stdout_text)
    if stamps != 1 or vr._CLOCK_RE.search(stdout_text) or vr._CLOCK_RE.search(stderr_text):
        _trace("no record (clock-dependent output)")
        return
    if _NOOP_SUMMARY not in stdout_text:
        _trace("no record (the engine did not report a no-op)")
        return
    vr._ENTRY_ENV, vr._ENTRY_PRESENTATION = entry
    try:
        digest = vr._Digest(key)
        _core(digest, argv)
        if digest.hexdigest() != before:
            _trace("no record (the run changed its inputs)")
            return
        from apm_cli.install import verdict_git, verdict_inputs, verdict_policy

        notice, due = verdict_inputs.notice_schedule(started)
        issued = time.time()
        record = {
            "v": RECORD_VERSION,
            "stdout": stdout_text,
            "stderr": "".join(
                line
                for line in stderr_text.splitlines(keepends=True)
                if "verdict record:" not in line
            ),
            "exit": 0,
            "issued_at": issued,
            "expires_at": min(verdict_policy._expiry(issued), due or float("inf")),
            "surfaces": sorted(
                {*vr._owner_surfaces(Path.cwd()), *verdict_inputs.tls_surfaces(entry[0])}
            ),
            "git_system": verdict_git._git_system(),
            "notice": notice,
        }
        _extended(digest, record)  # continues the core digest compared above
        vr._body(digest, record)
        record["mac"], record["tags"] = digest.hexdigest(), digest.tags
        _write(_record_path(argv), record)
        _trace("recorded")
    except (OSError, ValueError, TypeError) as exc:
        _trace(f"no record ({type(exc).__name__})")
    finally:
        vr._ENTRY_ENV, vr._ENTRY_PRESENTATION = None, None


def _write(path: Path, record: dict) -> None:
    import tempfile

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".record-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
