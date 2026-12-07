"""Git LFS files in installed packages (#5828).

APM's caches hold no Git LFS objects, and every checkout runs with
``git_lfs_pin_args``, so an LFS-tracked file lands as its committed pointer:
the exact blob bytes ``cache/checkout_verify`` proves. This module is the one
owner that turns those pointers into content and never lets one ship silently:

- A pointer is hydrated only from the dependency's own HTTPS origin, with the
  LFS endpoint pinned in command scope (a repository's ``.lfsconfig`` cannot
  move it), native credential helpers fenced (only APM's own credential,
  scoped to the endpoint, authenticates; a repository that only a native
  helper can open keeps its pointers), objects fetched into a private
  temporary store, and each object
  checked against the pointer's ``sha256`` oid and size before it replaces the
  pointer through the atomic write seam. The chain commit -> verified pointer
  blob -> oid -> content is complete, and it runs before validation, scanning
  and hashing, so LFS bytes are package bytes like any other.
- Everything else (no git-lfs, an SSH or plain HTTP origin, an over-limit
  object, a failed fetch, a mismatching object) keeps the pointer and warns
  once per file.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from apm_cli.cache.inprocess_fetch import _MAX_INFLATED, _MAX_OBJECT
from apm_cli.utils.content_hash import canonical_lfs_pointer
from apm_cli.utils.git_lfs import LFS_POINTER_MAX_BYTES as _POINTER_MAX_BYTES
from apm_cli.utils.paths import portable_relpath

_POINTER_RE = re.compile(
    rb"\Aversion https://git-lfs\.github\.com/spec/v1\n"
    rb"(?:ext-[^\n]*\n)*"
    rb"oid sha256:(?P<oid>[0-9a-f]{64})\n"
    rb"size (?P<size>0|[1-9][0-9]{0,18})\n\Z"
)
# A --include path is one comma-separated pattern list: never a glob or a list.
_UNSAFE_INCLUDE = re.compile(r"[,*?\[\]{}\\\x00-\x1f]|^[!#]")
_FETCH_TIMEOUT_SECONDS = 600
_reported: set[tuple[str, str]] = set()
_reported_lock = threading.Lock()


@dataclass(frozen=True)
class LfsPointer:
    """One LFS pointer file found in a package (package-relative POSIX path)."""

    path: str
    oid: str
    size: int

    def canonical(self) -> bytes:
        """The pointer git-lfs writes for this object: the only form APM hydrates."""
        return canonical_lfs_pointer(self.oid, self.size)


def parse_lfs_pointer(data: bytes) -> tuple[str, int] | None:
    """Return ``(oid, size)`` when *data* is a git-lfs v1 pointer, else ``None``."""
    if len(data) > _POINTER_MAX_BYTES:
        return None
    match = _POINTER_RE.match(data)
    if match is None:
        return None
    return match.group("oid").decode("ascii"), int(match.group("size"))


def find_lfs_pointers(package_dir: Path) -> tuple[LfsPointer, ...]:
    """Every regular file in *package_dir* that holds an LFS pointer, sorted.

    The verification that just accepted *package_dir* names the files shaped
    like a pointer, so only those are read; a directory no verification
    recorded is walked.
    """
    from apm_cli.cache.checkout_verify import verified_lfs_candidates

    named = verified_lfs_candidates(package_dir)
    if named is None:
        named = (portable_relpath(path, package_dir) for path in package_dir.rglob("*"))
    found: list[LfsPointer] = []
    for relative in named:
        parsed = _read_pointer(package_dir / relative, relative)
        if parsed is not None:
            found.append(LfsPointer(relative, *parsed))
    return tuple(sorted(found, key=lambda pointer: pointer.path))


def _read_pointer(path: Path, relative: str) -> tuple[str, int] | None:
    if ".git" in relative.split("/") or path.is_symlink() or not path.is_file():
        return None
    try:
        if path.stat().st_size > _POINTER_MAX_BYTES:
            return None
        return parse_lfs_pointer(path.read_bytes())
    except OSError:
        return None


def hydrate_lfs_pointers(
    package_dir: Path,
    dep_ref: Any,
    downloader: Any,
    source_repo: Path,
    subdir: str = "",
) -> tuple[LfsPointer, ...]:
    """Replace verified LFS pointers in *package_dir* with their content.

    *source_repo* is the verified checkout the package was copied from and
    *subdir* the package's path inside it. Returns the hydrated pointers; every
    pointer left in place is reported once.
    """
    _drop_committed_record(package_dir, dep_ref, downloader)
    pointers = find_lfs_pointers(package_dir)
    if not pointers:
        return ()
    hydrated: list[LfsPointer] = []
    reasons: dict[str, str] = {}
    candidates = _hydration_candidates(package_dir, pointers, subdir, reasons)
    origin, refusal = _https_origin(dep_ref, downloader)
    if candidates and refusal is None and not _git_lfs_available(downloader):
        refusal = "git-lfs is not installed"
    if candidates and refusal is None:
        storage = Path(tempfile.mkdtemp(prefix="apm-lfs-"))
        try:
            fetched = _fetch_objects(
                downloader, dep_ref, source_repo, origin, storage, candidates, subdir
            )
            for pointer in candidates:
                if not fetched:
                    reasons[pointer.path] = "its LFS object could not be fetched from the origin"
                elif _replace_pointer(package_dir, storage, pointer):
                    hydrated.append(pointer)
                else:
                    reasons[pointer.path] = "the fetched LFS object does not match its pointer"
        finally:
            shutil.rmtree(storage, ignore_errors=True)
    elif refusal is not None:
        reasons.update(dict.fromkeys((p.path for p in candidates), refusal))
    if hydrated:
        _record_hydrated(package_dir, hydrated)
    _report(dep_ref, downloader, [p for p in pointers if p not in hydrated], reasons)
    return tuple(hydrated)


def _record_hydrated(package_dir: Path, hydrated: list[LfsPointer]) -> None:
    """Name the hydrated paths so every hash sees them in pointer form (C2)."""
    from apm_cli.utils.atomic_io import atomic_write_text
    from apm_cli.utils.content_hash import LFS_SIDECAR, note_lfs_hydrated

    objects = {p.path: {"oid": p.oid, "size": p.size} for p in hydrated}
    atomic_write_text(
        package_dir / LFS_SIDECAR, json.dumps({"objects": objects}, indent=2, sort_keys=True) + "\n"
    )
    note_lfs_hydrated()


def _drop_committed_record(package_dir: Path, dep_ref: Any, downloader: Any) -> None:
    """Remove a package's own ``.apm-lfs.json``: APM reserves that name for its record.

    Hydration runs right after the copy is verified against its commit, so an
    entry here is committed content, never APM's record. Removed, it can
    never make a hash read a file in pointer form (#5828).
    """
    from apm_cli.utils.content_hash import LFS_SIDECAR
    from apm_cli.utils.file_ops import robust_rmtree

    record = package_dir / LFS_SIDECAR
    if not os.path.lexists(record):
        return
    if record.is_dir() and not record.is_symlink():
        robust_rmtree(record, ignore_errors=True)
    else:
        record.unlink(missing_ok=True)
    _warn(dep_ref, downloader, f"{LFS_SIDECAR} is reserved for APM's Git LFS record; skipped")


def _hydration_candidates(
    package_dir: Path, pointers: tuple[LfsPointer, ...], subdir: str, reasons: dict[str, str]
) -> list[LfsPointer]:
    """Pointers that are canonical, safe to name to git-lfs and within the size caps."""
    candidates: list[LfsPointer] = []
    total = 0
    for pointer in pointers:
        repo_path = f"{subdir.strip('/')}/{pointer.path}" if subdir.strip("/") else pointer.path
        if (package_dir / pointer.path).read_bytes() != pointer.canonical():
            reasons[pointer.path] = "its pointer is not in canonical git-lfs form"
        elif _UNSAFE_INCLUDE.search(repo_path):
            reasons[pointer.path] = "its path cannot be named to git-lfs safely"
        elif pointer.size > _MAX_OBJECT or total + pointer.size > _MAX_INFLATED:
            reasons[pointer.path] = "its LFS object exceeds APM's download size limit"
        else:
            total += pointer.size
            candidates.append(pointer)
    return candidates


def _https_origin(dep_ref: Any, downloader: Any) -> tuple[str, str | None]:
    """The dependency's credential-free HTTPS origin, or a refusal reason."""
    try:
        origin = downloader._build_repo_url(dep_ref.repo_url, use_ssh=False, dep_ref=dep_ref)
    except (AttributeError, ValueError):
        return "", "its origin is not an HTTPS Git URL"
    parts = urlsplit(origin)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return "", "LFS content is fetched only from an HTTPS origin"
    return origin, None


def _git_lfs_available(downloader: Any) -> bool:
    from apm_cli.utils.git_env import get_git_executable, git_subprocess_env

    try:
        result = subprocess.run(
            (get_git_executable(), "lfs", "version"),
            capture_output=True,
            timeout=30,
            env=git_subprocess_env(downloader._git_env_dict()),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _lfs_endpoint(origin: str) -> str:
    base = origin.rstrip("/")
    return f"{base if base.endswith('.git') else base + '.git'}/info/lfs"


def _lfs_fetch_argv(
    source_repo: Path, origin: str, storage: Path, include: str, helpers: list[str]
) -> list[str]:
    """``git lfs fetch`` for *origin*: endpoint pinned, helpers re-admitted for the origin only.

    The one place that decides which native helpers git-lfs may ask. Every
    unscoped helper is fenced first (one would answer any host git-lfs is
    redirected or sent to); *helpers*, the user's helpers Git would run for the
    origin, come back only as ``credential.<scheme>://<host[:port]>.helper``,
    so no other host can ever get a credential from them.
    """
    from apm_cli.utils.git_env import _NO_REDIRECTS, get_git_executable, git_no_hooks_args

    parts = urlsplit(origin)
    host = f"[{parts.hostname}]" if ":" in (parts.hostname or "") else parts.hostname
    scope = f"{parts.scheme}://{host}{f':{parts.port}' if parts.port else ''}"
    pins = [
        ("credential.helper", ""),
        *((f"credential.{scope}.helper", helper) for helper in helpers),
        _NO_REDIRECTS,
        ("lfs.url", _lfs_endpoint(origin)),
        ("lfs.storage", str(storage)),
        ("lfs.standalonetransferagent", ""),
        ("lfs.fetchrecentalways", "false"),
        ("lfs.fetchrecentrefsdays", "0"),
        ("lfs.fetchrecentcommitsdays", "0"),
    ]
    argv = [get_git_executable(), *git_no_hooks_args(), "-C", str(source_repo)]
    for key, value in pins:
        argv += ["-c", f"{key}={value}"]
    return [*argv, "lfs", "fetch", f"--include={include}", "--exclude=", "--", origin, "HEAD"]


def _fetch_objects(
    downloader: Any,
    dep_ref: Any,
    source_repo: Path,
    origin: str,
    storage: Path,
    candidates: list[LfsPointer],
    subdir: str,
) -> bool:
    """Fetch the candidates' objects from *origin* into *storage*; True on success."""
    from apm_cli.models.dependency.host_virtual import dependency_repository_owner
    from apm_cli.utils.git_credential_origin import run_moved_once
    from apm_cli.utils.git_env import git_network_env
    from apm_cli.utils.git_env_support import origin_credential_helpers

    prefix = f"{subdir.strip('/')}/" if subdir.strip("/") else ""
    include = ",".join(f"{prefix}{pointer.path}" for pointer in candidates)

    host = dep_ref.host or urlsplit(origin).hostname or ""
    resolver = downloader.auth_resolver
    anonymous_first = resolver.uses_public_github_anonymous_first(
        host, port=dep_ref.port, host_type=dep_ref.host_type
    )
    # Only the user-helper policy the clone used may re-admit native helpers:
    # never an anonymous-first (throttle) attempt, a token, or Azure DevOps.
    user_helper_policy = not anonymous_first and not dep_ref.is_azure_devops()

    def attempt(token: str | None, env: dict[str, str]) -> None:
        from .git_auth_env import GitAuthEnvBuilder

        attempt_env = GitAuthEnvBuilder.subprocess_env_dict(env)
        if token:
            attempt_env = downloader.auth_resolver.build_public_github_authenticated_git_env(
                token, base_env=attempt_env
            )

        def child_env(url: str) -> dict[str, str]:
            return git_network_env(_lfs_endpoint(url), attempt_env)

        def run(url: str) -> subprocess.CompletedProcess[bytes]:
            prepared = child_env(url)
            allowed = user_helper_policy and not token
            helpers = origin_credential_helpers(prepared, url) if allowed else []
            return subprocess.run(
                _lfs_fetch_argv(source_repo, url, storage, include, helpers),
                env=prepared,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=_FETCH_TIMEOUT_SECONDS,
                check=True,
            )

        run_moved_once(run, origin, child_env, timeout=_FETCH_TIMEOUT_SECONDS)

    try:
        if anonymous_first:
            resolver.try_with_fallback(
                host,
                attempt,
                org=dependency_repository_owner(dep_ref),
                port=dep_ref.port,
                path=dep_ref.repo_url,
                host_type=dep_ref.host_type,
                unauth_first=True,
                base_env=downloader.git_env,
            )
        else:
            attempt(None, downloader._cache_git_env(dep_ref))
    except Exception:  # every fetch failure keeps the pointer and warns
        return False
    return True


def _replace_pointer(package_dir: Path, storage: Path, pointer: LfsPointer) -> bool:
    """Verify one fetched object against its pointer, then write it in place."""
    from apm_cli.utils.atomic_io import atomic_copy

    obj = storage / "objects" / pointer.oid[:2] / pointer.oid[2:4] / pointer.oid
    try:
        if obj.is_symlink() or not obj.is_file() or obj.stat().st_size != pointer.size:
            return False
        content = obj.read_bytes()
    except OSError:
        return False
    if len(content) != pointer.size or hashlib.sha256(content).hexdigest() != pointer.oid:
        return False
    atomic_copy(obj, package_dir / pointer.path, metadata=False, data=content)
    return True


def _report(
    dep_ref: Any, downloader: Any, pointers: list[LfsPointer], reasons: dict[str, str]
) -> None:
    """Warn once per LFS pointer left in a package, with the reason and the fix."""
    from apm_cli.core.remediation import LFS_POINTER_NOT_FETCHED

    package = dep_ref.get_unique_key()
    for pointer in pointers:
        with _reported_lock:
            if (package, pointer.path) in _reported:
                continue
            _reported.add((package, pointer.path))
        reason = reasons.get(pointer.path)
        message = f"{pointer.path} is a Git LFS pointer, not the file content"
        message += f" ({reason})" if reason else ""
        _warn(dep_ref, downloader, f"{message}. {LFS_POINTER_NOT_FETCHED.sentence()}")


def _warn(dep_ref: Any, downloader: Any, message: str) -> None:
    package = dep_ref.get_unique_key()
    install_logger = getattr(downloader, "install_logger", None)
    if install_logger is not None:
        install_logger.diagnostics.warn(message, package=package)
    else:
        from apm_cli.utils.console import _rich_warning

        _rich_warning(f"{package}: {message}", symbol="warning")


def lfs_install_roots(deploy_root: Path, dependencies) -> list[tuple[Any, Any, Path]]:
    """``(key, locked row, install root)`` of each locked dependency.

    *dependencies* holds lock rows (``LockedDependency`` or their dicts), or
    maps keys to them; the key is ``None`` for a plain iterable.
    """
    modules = next(
        (
            m
            for m in (deploy_root / "apm_modules", deploy_root / ".apm" / "apm_modules")
            if m.is_dir()
        ),
        None,
    )
    if modules is None:
        return []
    items = dependencies.items() if isinstance(dependencies, Mapping) else _keyless(dependencies)
    roots = (_install_root(modules, key, dependency) for key, dependency in items)
    return [root for root in roots if root is not None]


def _keyless(dependencies) -> Iterator[tuple[None, Any]]:
    return ((None, dependency) for dependency in dependencies)


def _install_root(modules: Path, key: Any, dependency: Any) -> tuple[Any, Any, Path] | None:
    from .lockfile import LockedDependency

    try:
        locked = (
            LockedDependency.from_dict(dependency) if isinstance(dependency, dict) else dependency
        )
        return key, locked, locked.to_dependency_ref().get_install_path(modules)
    except (AttributeError, KeyError, TypeError, ValueError):  # no sidecar to read
        return None
