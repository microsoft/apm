"""Where personal skill selections are saved and what a checkout received.

Two stores, both outside the team's files:

- Saved selections: ``<APM_HOME>/profiles/<name>.yml``. Saving changes no
  project; the file names packages only, never a checkout.
- The checkout record: ``<git-dir>/apm/personal-skills.json``. ``<git-dir>``
  is the checkout's own Git directory (``.git`` for the main worktree,
  ``.git/worktrees/<name>`` for a linked one), so each checkout has its own
  record, Git never stages it and no other checkout reads it. The record
  names the project root it was written for; a record copied to another
  checkout does not match and grants nothing.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

PROFILES_DIRNAME = "profiles"
RECORD_DIRNAME = "apm"
RECORD_FILENAME = "personal-skills.json"
RECORD_SCHEMA = "apm-personal-skills/1"
STATE_APPLYING = "applying"
STATE_APPLIED = "applied"
_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_MAX_RECORD_BYTES = 4 << 20


class ProfileError(Exception):
    """A user-facing refusal; the message is printed as is."""


def validate_profile_name(name: str) -> str:
    """Return *name* when it is a valid profile name, else raise :class:`ProfileError`."""
    if not _NAME.match(name or "") or ".." in name:
        raise ProfileError(
            f"Invalid profile name '{name}': use 1-64 lowercase letters, digits, '.', '_' or '-'."
        )
    return name


def profiles_dir() -> Path:
    from ..core.scope import get_apm_home

    return get_apm_home() / PROFILES_DIRNAME


def profile_path(name: str) -> Path:
    return profiles_dir() / f"{validate_profile_name(name)}.yml"


@dataclass(frozen=True)
class SavedProfile:
    name: str
    sources: tuple[str, ...]


def _private_folder(path: Path) -> None:
    """Create *path* through the private-dir owner, then keep it owner-only (0700).

    ``journal_modes.private_dir`` creates it 0700 and drops group/other
    write; personal state also drops read and search, as it names private
    sources. Windows has no POSIX bits: the owner's creation is the whole rule.
    """
    from ..install.journal_modes import private_dir

    private_dir(path)
    if os.name != "nt":
        info = os.stat(path)
        if info.st_mode & 0o077 and info.st_uid == os.geteuid():
            os.chmod(path, 0o700)


def strip_userinfo(source: str) -> str:
    """*source* with URL userinfo REMOVED and every other byte kept (persistence).

    Credentials are never stored; the ref, query and fragment are stored
    exactly as given. The parse is the credential owner's storage parse
    (:func:`~apm_cli.utils.credential_rendering.strip_url_userinfo_for_storage`):
    RFC 3986 userinfo only, so an ``@`` after a valid host is kept. Display
    masking is :func:`display_source`, never this.
    """
    from ..utils.credential_rendering import strip_url_userinfo_for_storage

    return strip_url_userinfo_for_storage(source)


def display_source(source: str) -> str:
    """*source* for rendering only: credentials and credential-shaped values masked."""
    from ..utils.credential_rendering import redact_url_userinfo

    return redact_url_userinfo(strip_userinfo(source))


def save_profile(name: str, sources: tuple[str, ...]) -> Path:
    """Write the saved selection *name*; returns its path."""
    from ..utils.atomic_io import atomic_write_text
    from ..utils.yaml_io import yaml_to_str

    path = profile_path(name)
    _private_folder(path.parent)
    # Credentials are never stored: a URL's userinfo is stripped on write.
    clean = [strip_userinfo(source) for source in sources]
    body = {"name": name, "packages": [{"source": source} for source in clean]}
    atomic_write_text(path, yaml_to_str(body), file_mode=0o600)
    return path


def load_profile(name: str) -> SavedProfile:
    from ..utils.yaml_io import load_yaml

    path = profile_path(name)
    if not path.is_file():
        from ..core.remediation import PROFILE_SAVE_FIRST

        remedy = PROFILE_SAVE_FIRST.bind(name=name).sentence()
        raise ProfileError(f"No saved profile '{name}'. {remedy}")
    try:
        data = load_yaml(path)
    except Exception as exc:
        raise ProfileError(f"Cannot read saved profile '{name}' ({path}): {exc}") from exc
    packages = data.get("packages") if isinstance(data, dict) else None
    if not isinstance(packages, list):
        raise ProfileError(f"Saved profile '{name}' ({path}) has no 'packages' list.")
    sources: list[str] = []
    for entry in packages:
        source = entry.get("source") if isinstance(entry, dict) else None
        if not isinstance(source, str) or not source.strip():
            raise ProfileError(f"Saved profile '{name}' ({path}) has an entry without 'source'.")
        sources.append(source.strip())
    return SavedProfile(name=name, sources=tuple(sources))


def delete_profile(name: str) -> bool:
    path = profile_path(name)
    if not path.is_file():
        return False
    path.unlink()
    return True


# -- checkout --------------------------------------------------------------------


@dataclass(frozen=True)
class Checkout:
    """One working tree: the project root and that checkout's own Git directory."""

    project: Path
    git_dir: Path

    @property
    def record_path(self) -> Path:
        return self.git_dir / RECORD_DIRNAME / RECORD_FILENAME


def _norm(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _linked_marker(path: Path) -> bool:
    """Whether *path* exists as a link (any name-surrogate reparse point included)."""
    from ..utils.path_security import is_link_stat

    try:
        return is_link_stat(os.lstat(path))
    except FileNotFoundError:
        return False


def _read_small(path: Path, limit: int = 1 << 16) -> str:
    """Text of a regular file, never blocking on a FIFO or following a link."""
    from ..utils.path_security import open_regular_file

    with open_regular_file(path) as handle:
        return handle.read(limit).decode("utf-8", errors="replace")


def _linked_worktree(candidate: Path, marker: Path) -> Path:
    """The Git directory a ``.git`` file names, proven to point back at *marker*."""
    try:
        text = _read_small(marker)
    except OSError as exc:
        raise ProfileError(f"The checkout marker {marker} cannot be read ({exc}).") from exc
    line = next((ln for ln in text.splitlines() if ln.startswith("gitdir:")), "")
    target = Path(line[len("gitdir:") :].strip()) if line else None
    if target is None or not str(target):
        raise ProfileError(f"The checkout marker {marker} names no Git directory.")
    if not target.is_absolute():
        target = candidate / target
    if _linked_marker(target) or not target.is_dir():
        raise ProfileError(f"The Git directory {target} of this checkout is a link or missing.")
    try:
        back = Path(_read_small(target / "gitdir").strip())
    except OSError:
        back = None
    if back is None or _norm(back) != _norm(marker):
        raise ProfileError(f"The Git directory {target} does not belong to this checkout.")
    return Path(os.path.realpath(target))


def find_checkout(project: Path) -> Checkout | None:
    """The checkout holding *project*, read from ``.git`` without running Git.

    A ``.git`` directory is the main worktree's Git directory; a ``.git`` file
    (``gitdir: <path>``) points a linked worktree at its own one, which must
    point back at it. A ``.git`` that is a link is refused before anything is
    resolved, so no checkout can reach another checkout's record.
    """
    project = Path(os.path.realpath(project))
    for candidate in (project, *project.parents):
        marker = candidate / ".git"
        if _linked_marker(marker):
            raise ProfileError(f"The checkout marker {marker} is a link; it is not followed.")
        if marker.is_dir():
            return Checkout(project=project, git_dir=Path(os.path.realpath(marker)))
        if os.path.lexists(marker):
            return Checkout(project=project, git_dir=_linked_worktree(candidate, marker))
    return None


def claim_key(path: str) -> str:
    """One spelling of a project-relative claim: caseless, ``./`` and trailing ``/`` dropped."""
    import posixpath

    from ..utils.paths import spelling_key

    normalized = posixpath.normpath(path.replace("\\", "/"))
    return "" if normalized in (".", "") else spelling_key(normalized)


def bytes_digest(data: bytes) -> str:
    """The :func:`file_digest` of a file holding exactly *data*."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def read_snapshot(path: Path) -> bytes:
    """All bytes of a regular file, read once; a FIFO, device, folder or final link raises."""
    from ..utils.path_security import open_regular_file

    with open_regular_file(path) as handle:
        return handle.read()


class AuditExclusions(NamedTuple):
    """What audit leaves out, whether the record was unreadable, and what to tell the user."""

    paths: frozenset[str]
    unreadable: bool
    warning: str | None = None


def audit_exclusions(project: Path, team_claims: Iterable[str]) -> AuditExclusions:
    """Exact project-relative paths audit leaves out, and whether the record was unreadable.

    Audit's verdict and output never depend on personal state: it skips exactly
    the files this checkout's personal record claims that the team lock does
    not. Offline, one record read. A record that cannot be trusted, or one
    from another checkout, excludes nothing (fail toward scanning). A Git
    folder that cannot be examined excludes nothing too, with a warning that
    names why personal copies are scanned.
    """
    from ..utils.diagnostics import printable_ascii_text

    team = set(team_claims)
    try:
        checkout = find_checkout(project)
    except ProfileError:
        return AuditExclusions(frozenset(), True)
    except OSError as exc:
        reason = printable_ascii_text(exc.strerror or str(exc))
        return AuditExclusions(
            frozenset(),
            True,
            f"Cannot read this checkout's Git folder ({reason}); personal skill copies "
            "are scanned like any other file.",
        )
    if checkout is None:
        return AuditExclusions(frozenset(), False)
    record = read_record(checkout)
    if record.problem is not None:
        return AuditExclusions(frozenset(), record.problem != "foreign")
    claimed = {rel for applied in record.profiles.values() for rel in applied.paths()}
    return AuditExclusions(frozenset(claimed - team), False)


def presence(path: Path) -> str:
    """``present``, ``absent`` (ENOENT only) or ``unknown`` (any other lstat failure).

    The one reading of whether a personal copy exists: only a missing entry is
    absent; a path that cannot be examined is never reported as gone.
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return "absent"
    except OSError:
        return "unknown"
    return "present"


def file_digest(path: Path) -> str:
    """sha256 of a regular file; a FIFO, device, folder or final link raises OSError."""
    from ..utils.path_security import open_regular_file

    digest = hashlib.sha256()
    with open_regular_file(path) as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


# -- record ----------------------------------------------------------------------


@dataclass
class AppliedSkill:
    source: str
    dirs: dict[str, list[str]]  # project-relative destination folder -> targets


@dataclass
class AppliedProfile:
    """One profile's copies here. While ``applying``, ``previous`` keeps the digests
    of the copy being replaced, so either version of a file counts as unchanged."""

    state: str
    skills: dict[str, AppliedSkill] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)
    previous: dict[str, list[str]] = field(default_factory=dict)

    def unchanged(self, rel: str, digest: str) -> bool:
        return digest == self.files.get(rel) or digest in self.previous.get(rel, ())

    def paths(self) -> list[str]:
        return sorted({*self.files, *self.previous})


@dataclass
class Record:
    """What this checkout received, per profile; empty when none or not this checkout's."""

    profiles: dict[str, AppliedProfile] = field(default_factory=dict)
    problem: str | None = None  # "unreadable", "linked" or "foreign" when the file was ignored

    def owner_of(self, rel: str) -> set[str]:
        return {name for name, applied in self.profiles.items() if rel in applied.paths()}


def _parse_profile(raw: Any) -> AppliedProfile:
    skills = {
        # Records from earlier builds may hold userinfo: never surface it.
        str(name): AppliedSkill(
            source=strip_userinfo(str(entry["source"])),
            dirs={str(d): [str(t) for t in targets] for d, targets in entry["dirs"].items()},
        )
        for name, entry in raw["skills"].items()
    }
    files = {str(path): str(digest) for path, digest in raw["files"].items()}
    previous = {
        str(path): [str(d) for d in digests]
        for path, digests in (raw.get("previous") or {}).items()
    }
    state = str(raw["state"])
    if state not in (STATE_APPLYING, STATE_APPLIED):
        raise ValueError(state)
    for rel in [*files, *previous, *(d for s in skills.values() for d in s.dirs)]:
        if rel.startswith("/") or ".." in rel.split("/") or "\\" in rel:
            raise ValueError(rel)
    return AppliedProfile(state=state, skills=skills, files=files, previous=previous)


def _record_linked(checkout: Checkout) -> bool:
    """Whether a link (any name-surrogate reparse point included) sits on the record path."""
    from ..utils.path_security import has_symlink_component

    return has_symlink_component(checkout.git_dir, checkout.record_path)


def read_record(checkout: Checkout) -> Record:
    path = checkout.record_path
    if _record_linked(checkout):
        return Record(problem="linked")
    if not os.path.lexists(path):
        return Record()
    try:
        if path.stat().st_size > _MAX_RECORD_BYTES:
            raise ValueError("too large")
        data = json.loads(_read_small(path, _MAX_RECORD_BYTES + 1))
        if data.get("schema") != RECORD_SCHEMA:
            raise ValueError("schema")
        if data.get("project") != _norm(checkout.project) or data.get("git_dir") != _norm(
            checkout.git_dir
        ):
            return Record(problem="foreign")
        profiles = {
            str(name): _parse_profile(raw) for name, raw in (data.get("profiles") or {}).items()
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return Record(problem="unreadable")
    return Record(profiles=profiles)


def write_record(checkout: Checkout, record: Record) -> None:
    from ..utils.atomic_io import atomic_write_text

    path = checkout.record_path
    if _record_linked(checkout):
        raise ProfileError(f"A link sits on the personal record path {path}; nothing was written.")
    if not record.profiles:
        if path.exists():
            path.unlink()
        with contextlib.suppress(OSError):
            path.parent.rmdir()
        return
    body = {
        "schema": RECORD_SCHEMA,
        "project": _norm(checkout.project),
        "git_dir": _norm(checkout.git_dir),
        "profiles": {
            name: {
                "state": applied.state,
                "skills": {
                    skill: {"source": entry.source, "dirs": dict(sorted(entry.dirs.items()))}
                    for skill, entry in sorted(applied.skills.items())
                },
                "files": dict(sorted(applied.files.items())),
                **(
                    {"previous": dict(sorted(applied.previous.items()))} if applied.previous else {}
                ),
            }
            for name, applied in sorted(record.profiles.items())
        },
    }
    text = json.dumps(body, indent=2, sort_keys=False) + "\n"
    if len(text.encode("utf-8")) > _MAX_RECORD_BYTES:
        raise ProfileError(
            f"The personal record would exceed {_MAX_RECORD_BYTES >> 20} MiB "
            "(too many files); nothing was written."
        )

    _private_folder(path.parent)
    atomic_write_text(path, text, file_mode=0o600)


__all__ = [
    "STATE_APPLIED",
    "STATE_APPLYING",
    "AppliedProfile",
    "AppliedSkill",
    "Checkout",
    "ProfileError",
    "Record",
    "SavedProfile",
    "claim_key",
    "delete_profile",
    "display_source",
    "file_digest",
    "find_checkout",
    "load_profile",
    "profile_path",
    "profiles_dir",
    "read_record",
    "save_profile",
    "strip_userinfo",
    "validate_profile_name",
    "write_record",
]
