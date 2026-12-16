"""Mark deployed files ``linguist-generated`` in the repository's ``.gitattributes`` (#3207).

The one owner of APM's managed block in the repository-root ``.gitattributes``.
The block sits at the top of the file so every user line below it, a deeper
``.gitattributes`` and ``.git/info/attributes`` win by git's own precedence.
It lists exactly the files ``apm.lock.yaml`` records as deployed, one
``/<escaped path> linguist-generated`` line each, and nothing else. Every byte
outside the block is kept. A damaged block, merge-conflict markers or a
malformed opt-out marker refuse the command before it changes anything. The
committed line ``# apm: generated-marking off`` opts the repository out.
APM creates the block only when it creates the project's first lock (a lock
holding only ``init --discover`` pins has had no install), or when the committed
line ``# apm: generated-marking on`` opts the repository in; an existing locked
project is never given one unasked (an upgrade keeps git status clean). An existing block is always maintained.

``linguist-generated`` is presentation (GitHub collapses the diffs); it is not
a trust or integrity signal.
"""

from __future__ import annotations

import bisect
import inspect
import os
import posixpath
import re
import stat
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache, wraps
from pathlib import Path
from typing import Any, TypeVar

import click

GITATTRIBUTES_FILENAME = ".gitattributes"
OPT_OUT_LINE = "# apm: generated-marking off"
OPT_IN_LINE = "# apm: generated-marking on"
BEGIN_PREFIX = "# BEGIN apm generated files"
END_PREFIX = "# END apm generated files"
ATTRIBUTE = "linguist-generated"
# The audit check that reports block drift at WARN level (GA14).
GENERATED_MARKING_CHECK = "generated-marking"
DOCS_URL = (
    "https://microsoft.github.io/apm/consumer/install-packages/#mark-deployed-files-as-generated"
)
OPT_OUT_HINT = (
    f"Marked deployed files as generated in {GITATTRIBUTES_FILENAME}. "
    f"To opt out, add the line '{OPT_OUT_LINE}' to it. See {DOCS_URL}"
)
# The opt-in line drove creation: the opt-out replaces it (both lines would refuse).
OPTED_IN_HINT = (
    f"Marked deployed files as generated in {GITATTRIBUTES_FILENAME}. "
    f"To opt out, replace '{OPT_IN_LINE}' with '{OPT_OUT_LINE}'. See {DOCS_URL}"
)
OPT_IN_HINT = (
    f"To mark deployed files as generated, add the line '{OPT_IN_LINE}' "
    f"to {GITATTRIBUTES_FILENAME}. See {DOCS_URL}"
)

# The project's own manifest and lock are never generated output (#6489).
_PROJECT_FILES = frozenset({"apm.yml", "apm.lock.yaml"})
# APM's own state and the files it edits in place outside any merge owner;
# every file a hook, MCP, LSP or plugin-settings owner merges into is derived
# from that owner's registry instead (merged_surfaces).
_APM_EDITED = frozenset(
    {".codex-native/ownership.json", ".gitignore", GITATTRIBUTES_FILENAME, *_PROJECT_FILES}
)
_BOM = "\ufeff"
_OPT_OUT_LIKE = re.compile(r"^#\s*apm\s*:\s*generated[\s_-]*marking", re.IGNORECASE)
_CONFLICT_PREFIXES = ("<<<<<<<", ">>>>>>>", "|||||||")
_GLOB_CHARS = frozenset("\\*?[")
_T = TypeVar("_T")


class GeneratedMarkingRefused(Exception):
    """The ``.gitattributes`` file is in a state APM will not rewrite."""


@dataclass(frozen=True)
class _Parsed:
    opt_out: bool
    block: tuple[int, int] | None  # [start, end] line indexes of this project's block
    opt_in: bool = False


def find_repository_root(start: Path) -> Path | None:
    """The repository holding *start*, through the one owner of that walk.

    A dotfiles repository at the home directory or above never counts, so a
    project under ``~`` never marks ``~/.gitattributes``.
    """
    from ...utils.paths import repository_root

    return repository_root(start)


def outside_attributes_file(project_root: Path) -> str | None:
    """The repository-root ``.gitattributes`` when it lies above *project_root*."""
    repo = find_repository_root(project_root)
    if repo is None or repo == project_root:
        return None
    return str(repo / GITATTRIBUTES_FILENAME)


def _strip_eol(line: str) -> str:
    return line.rstrip("\r\n")


def _refuse(path: Path, problem: str) -> GeneratedMarkingRefused:
    return GeneratedMarkingRefused(
        f"{path.name} {problem}; APM changed nothing. Fix the file, "
        f"or add the line '{OPT_OUT_LINE}' to it to stop APM managing it."
    )


def _marker_key(line: str, prefix: str, path: Path) -> str:
    rest = line[len(prefix) :]
    if not rest.startswith(": ") or not rest[2:].strip():
        raise _refuse(path, f"has a malformed APM block marker line '{line.strip()}'")
    return rest[2:].strip()


def _bad_opt_out(path: Path, problem: str) -> GeneratedMarkingRefused:
    return GeneratedMarkingRefused(
        f"{path.name} {problem}; APM changed nothing. "
        f"The opt-out is one line, exactly '{OPT_OUT_LINE}' (or '{OPT_IN_LINE}' to opt in), "
        "outside the APM block."
    )


def _check_opt_out(lines: list[str], path: Path) -> str | None:
    """The well-formed marker present (OPT_OUT_LINE or OPT_IN_LINE), or None;
    refuse a malformed, misplaced, repeated or contradictory one."""
    found: list[str] = []
    in_block = False
    for index, raw in enumerate(lines):
        line = _strip_eol(raw).lstrip(_BOM) if index == 0 else _strip_eol(raw)
        if line.startswith(BEGIN_PREFIX):
            in_block = True
        elif line.startswith(END_PREFIX):
            in_block = False
        elif line in (OPT_OUT_LINE, OPT_IN_LINE) or _OPT_OUT_LIKE.match(line.strip()):
            if line not in (OPT_OUT_LINE, OPT_IN_LINE):
                raise _bad_opt_out(path, f"has a malformed opt-out line '{line.strip()}'")
            if in_block:
                raise _bad_opt_out(path, "has the opt-out line inside the APM block")
            found.append(line)
            if len(found) > 1:
                raise _bad_opt_out(path, "has the opt-out line more than once")
    return found[0] if found else None


def _parse(lines: list[str], key: str, path: Path) -> _Parsed:
    """Validate the file's APM markers; raise on any state APM must not rewrite."""
    marker = _check_opt_out(lines, path)
    if marker == OPT_OUT_LINE:
        return _Parsed(opt_out=True, block=None)
    seen: set[str] = set()
    open_key: str | None = None
    open_at = -1
    ours: tuple[int, int] | None = None
    for index, raw in enumerate(lines):
        line = _strip_eol(raw).lstrip(_BOM) if index == 0 else _strip_eol(raw)
        if line.startswith(_CONFLICT_PREFIXES) or line.rstrip() == "=======":
            raise _refuse(path, "contains merge conflict markers")
        if line.startswith(BEGIN_PREFIX):
            begin = _marker_key(line, BEGIN_PREFIX, path)
            if open_key is not None or begin in seen:
                raise _refuse(path, f"has a nested or duplicate APM block marker for '{begin}'")
            open_key, open_at = begin, index
            seen.add(begin)
        elif line.startswith(END_PREFIX):
            end = _marker_key(line, END_PREFIX, path)
            if open_key != end:
                raise _refuse(path, f"has an APM block end marker for '{end}' with no start")
            if end == key:
                ours = (open_at, index)
            open_key = None
    if open_key is not None:
        raise _refuse(path, f"has an APM block start marker for '{open_key}' with no end")
    return _Parsed(opt_out=False, block=ours, opt_in=marker == OPT_IN_LINE)


def _newline(text: str) -> str:
    """The file's dominant line ending; LF for a new or single-line file."""
    crlf = text.count("\r\n")
    return "\r\n" if crlf > text.count("\n") - crlf else "\n"


def _escape(path: str) -> str:
    return "".join(f"\\{char}" if char in _GLOB_CHARS else char for char in path)


def _representable(path: str) -> bool:
    """A path git and linguist read back as the same exact path (C6)."""
    return all(char.isascii() and char.isprintable() and not char.isspace() for char in path)


def deployed_paths(lockfile: Any, project_root: Path | None = None) -> list[str]:
    """Every file path *lockfile* records as deployed, without directory entries.

    A directory claimed without any of its files (a legacy lock shape) stands
    for the regular files under it in *project_root* (#6489): git attributes on
    a directory never reach its contents.
    """
    return _marked_paths(lockfile, project_root)[0]


def _marked_paths(
    lockfile: Any, project_root: Path | None, kept: Iterable[str] = ()
) -> tuple[list[str], list[str]]:
    """The paths to mark, and the claimed directories that could not be listed.

    An unlisted claim keeps the lines of *kept* (the current block) under it,
    so a read error never deletes its marking (#6489).
    """
    if lockfile is None:
        return [], []
    from ...core.deployment_ledger import DeploymentLedgerCodec

    recorded = DeploymentLedgerCodec.legacy_deployed_file_claims(lockfile)
    claims = {value: claim for value in recorded if (claim := _claim_path(value)) is not None}
    paths = sorted(set(claims.values()))
    unlisted: list[str] = []
    directories = {claim for value, claim in claims.items() if value.endswith(("/", "\\"))}
    if project_root is None:
        # A recorded directory is listed by its files, never as a blanket.
        leaves = [p for i, p in enumerate(paths) if not _has_children(paths, i)]
    else:
        hashed = {
            claim
            for value in DeploymentLedgerCodec.legacy_deployed_file_hash_paths(lockfile)
            if (claim := _claim_path(value, warn=False)) is not None
        }
        leaves, unlisted = _expand_claims(project_root, paths, hashed, kept, directories)
    from ...utils.paths import SpellingAliasIndex

    root = project_root if project_root is not None else Path.cwd()
    merged, unnamed = _merge_owner_scan(os.fspath(root))
    if unnamed:
        # Fail closed: a runtime that cannot name its MCP config might own any
        # file, so the current block stays exactly as it is (#6489).
        return sorted(set(kept)), [_UNNAMED_OWNERS + ", ".join(unnamed)]
    # Another spelling of a merge target is the same file on a case- or
    # normalization-insensitive volume (.claude/Settings.json, #6489).
    spellings = SpellingAliasIndex(merged)
    marked = sorted(
        {
            p
            for p in leaves
            if p not in directories
            and p not in merged
            and spellings.alias(p, root) is None
            and posixpath.basename(p).lower() != GITATTRIBUTES_FILENAME
            and p.lower() not in _PROJECT_FILES
        }
    )
    return marked, unlisted


def merged_surfaces(project_root: Path) -> frozenset[str]:
    """Every file under *project_root* that a merge owner writes user content into.

    Derived from the owners' registries (hook configs, MCP client adapters, LSP
    configs and native plugin settings), never a hand list, so a new adapter is
    covered the day it registers. These files are never marked generated.
    *project_root* is already resolved; the set is built without a filesystem call.
    """
    return _merge_owner_scan(os.fspath(project_root))[0]


@lru_cache(maxsize=8)
def _merge_owner_scan(inside: str) -> tuple[frozenset[str], tuple[str, ...]]:
    """The merged surfaces, and the MCP runtimes whose adapter could not name its file."""
    from ...factory import ClientFactory
    from ...integration.hook_integrator import project_merged_hook_configs
    from ...integration.lsp_integrator import LSPIntegrator
    from ...integration.targets import KNOWN_TARGETS

    named = ClientFactory.project_config_paths(inside, legacy=False)
    unnamed = tuple(sorted(runtime for runtime, paths in named.items() if paths is None))
    mcp = {
        posixpath.relpath(Path(path).as_posix(), Path(inside).as_posix())
        for paths in named.values()
        for path in (os.path.normpath(raw) for raw in paths or ())  # lexical, as Git names it
        if path.startswith(inside + os.sep)
    }
    plugin_settings = {
        target.native_plugin_settings
        for target in KNOWN_TARGETS.values()
        if getattr(target, "native_plugin_settings", None)
    }
    surfaces = (
        _APM_EDITED
        | project_merged_hook_configs()
        | LSPIntegrator.project_config_files()
        | mcp
        | plugin_settings
    )
    return surfaces, unnamed


def _block_values(text: str, target: Any) -> list[str]:
    """The project-relative paths the current block of *target* marks."""
    begin, end = f"{BEGIN_PREFIX}: {target.key}", f"{END_PREFIX}: {target.key}"
    base = target.prefix.strip("/")
    inside, values = False, []
    for raw in text.splitlines():
        line = raw.lstrip(_BOM).rstrip()
        if line == begin:
            inside = True
        elif line == end:
            break
        elif inside and line.startswith("/") and line.endswith(f" {ATTRIBUTE}"):
            path = re.sub(r"\\(.)", r"\1", line[1 : -len(ATTRIBUTE) - 1])
            if base and not path.startswith(f"{base}/"):
                continue
            values.append(path[len(base) + 1 :] if base else path)
    return values


# An "unlisted" entry with this prefix names MCP runtimes, not a claimed directory.
_UNNAMED_OWNERS = "\x00mcp:"


def _unlisted_reason(entry: str) -> tuple[str, str, str]:
    """(what was kept, why, next step) for one unlisted entry, for audit and the warning."""
    if entry.startswith(_UNNAMED_OWNERS):
        runtimes = entry[len(_UNNAMED_OWNERS) :]
        return (
            "the generated marking",
            f"the MCP config of {runtimes} could not be named",
            "Fix the MCP settings, such as MCP_REGISTRY_URL, then run the command again.",
        )
    return (
        f"the generated marking under '{entry}'",
        "the directory could not be listed",
        "Fix its read permissions, then run the command again.",
    )


def _unlisted_drift(unlisted: list[str]) -> str:
    """The audit line for a marking that could not be fully evaluated."""
    if unlisted[0].startswith(_UNNAMED_OWNERS):
        _, why, _ = _unlisted_reason(unlisted[0])
        return f"{GITATTRIBUTES_FILENAME} not fully evaluated: {why}"
    named = ", ".join(f"'{claim}'" for claim in unlisted)
    return f"{GITATTRIBUTES_FILENAME} not fully evaluated: could not list {named}"


class _UnlistedClaim(OSError):
    """A claimed directory, or a directory below it, could not be listed."""


def _claim_path(value: str, *, warn: bool = True) -> str | None:
    """*value* as a normalized project-relative path, or None when it is never marked.

    An entry that points outside the project on some OS (an absolute, drive or
    UNC anchor in any component, ``~`` or ``..``) could enumerate foreign files;
    the project root itself and any path through a ``.git`` component (any
    spelling a host opens as ``.git``, per ``security.gate``, at any depth)
    would mark every file or a repository's internals. Each is
    refused with one warning naming the entry (#6489).
    """
    from ...security.gate import has_vcs_metadata_part
    from ...utils.path_security import is_anchored_path

    raw = value.replace("\\", "/")
    if (
        raw.startswith("~")
        or is_anchored_path(value)
        or any(part == ".." or is_anchored_path(part) for part in raw.split("/"))
    ):
        reason = "it points outside the project"
    elif (
        not raw.strip("/")
        or (claim := posixpath.normpath(raw)) == "."
        or has_vcs_metadata_part(claim)
    ):
        reason = "it names the project root or git internals"
    else:
        return claim
    if warn and value not in _WARNED_CLAIMS:
        _WARNED_CLAIMS.add(value)
        printable = value.encode("ascii", "backslashreplace").decode("ascii")
        _warn(None, f"Not marking generated files for the lockfile entry '{printable}': {reason}")
    return None


def _files_below(
    project_root: Path, claim: str, *, directory: bool = False
) -> tuple[str, ...] | None:
    """The regular files under directory *claim*, or None when it is no real directory.

    One ``lstat`` decides an ordinary file claim. Only a real directory has its
    ancestors checked, its containment asserted and is walked; no link (a
    symlink or a Windows junction) is ever followed, so every file found lies
    inside *project_root* (#6489). A directory that cannot be listed, or an
    entry below it that cannot be inspected, raises :class:`_UnlistedClaim`;
    a claim whose own type cannot be inspected stays a file claim, unless it was
    recorded as a *directory* (a trailing '/'): then it is unlisted too.
    """
    from ...security.gate import is_vcs_metadata_name
    from ...utils.path_security import PathTraversalError, ensure_path_within, is_link_stat

    def plain(path: str, *, walked: bool = False) -> os.stat_result | None:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError as error:
            if walked:  # an entry that exists but cannot be inspected is not absent
                raise _UnlistedClaim(f"could not inspect '{path}'") from error
            return None
        return None if is_link_stat(info) else info

    full = plain(os.path.join(project_root, *claim.split("/")), walked=directory)
    if full is None or not stat.S_ISDIR(full.st_mode):
        return None
    parts = claim.split("/")
    for depth in range(1, len(parts)):
        if plain(os.path.join(project_root, *parts[:depth])) is None:
            return None
    try:
        ensure_path_within(Path(project_root, *parts), project_root)
    except PathTraversalError:
        return None
    found: list[str] = []
    pending = [(os.path.join(project_root, *parts), claim)]
    while pending:
        folder, rel = pending.pop()
        try:
            with os.scandir(folder) as entries:
                names = sorted(entry.name for entry in entries)
        except OSError as error:
            raise _UnlistedClaim(f"could not list '{rel}'") from error
        for name in names:
            if is_vcs_metadata_name(name):
                continue  # a nested repository's internals are never marked
            info = plain(os.path.join(folder, name), walked=True)
            if info is None:
                continue
            if stat.S_ISDIR(info.st_mode):
                pending.append((os.path.join(folder, name), f"{rel}/{name}"))
            elif stat.S_ISREG(info.st_mode):
                found.append(f"{rel}/{name}")
    return tuple(found)


def _expand_claims(
    project_root: Path,
    paths: list[str],
    hashed: set[str],
    kept: Iterable[str],
    directories: set[str],
) -> tuple[list[str], list[str]]:
    """Each claim's files, and the claimed directories that could not be listed.

    A directory claim stands for its real files unless a FILE claim lies below
    it; then its claims list it. A hashed file claim below a directory is known
    before any walk, so that directory is never listed (the common skill lock).
    A nested directory claim never hides its ancestor's own files, and reuses
    the ancestor's walk instead of listing a folder twice (#6489). A claim
    recorded as a directory is never a file claim: missing, it lists nothing;
    uninspectable, it is unlisted, so it never prunes its ancestor.
    """
    by_hash = sorted(hashed)
    listing: dict[str, tuple[str, ...] | None] = {}
    walked: dict[str, frozenset[str]] = {}
    unlisted: list[str] = []
    for path in paths:  # sorted: an ancestor is listed before its descendants
        parts = path.split("/")
        owner = next(
            (a for a in ("/".join(parts[:d]) for d in range(1, len(parts))) if a in walked), None
        )
        listed_as_file = owner is not None and path in walked[owner] and path not in directories
        if path in hashed or listed_as_file:
            listing[path] = None
            continue
        if _has_below(by_hash, path):
            listing[path] = ()  # listed by its hashed claims, pruned below
            continue
        if owner is not None:
            below = tuple(f for f in listing[owner] or () if f.startswith(f"{path}/"))
            if below:
                listing[path] = below
                continue
        try:
            listing[path] = _files_below(project_root, path, directory=path in directories)
            if listing[path] is None and path in directories:
                listing[path] = ()
        except _UnlistedClaim:
            unlisted.append(path)
            listing[path] = tuple(p for p in kept if p.startswith(f"{path}/"))
            continue
        if listing[path] is not None:
            walked[path] = frozenset(listing[path] or ())
    files = sorted(path for path, below in listing.items() if below is None)
    pruned = {
        path for path, below in listing.items() if below is not None and _has_below(files, path)
    }
    expanded = {
        f
        for path, below in listing.items()
        if path not in pruned
        for f in ((path,) if below is None else below)
    }
    return sorted(expanded), [path for path in unlisted if path not in pruned]


def _has_below(ordered: list[str], directory: str) -> bool:
    """Whether sorted *ordered* holds a path below *directory*."""
    at = bisect.bisect_left(ordered, f"{directory}/")
    return at < len(ordered) and ordered[at].startswith(f"{directory}/")


def _has_children(paths: list[str], index: int) -> bool:
    """Whether sorted *paths* holds an entry below ``paths[index]`` (scans its prefix run)."""
    parent = paths[index]
    for position in range(index + 1, len(paths)):
        candidate = paths[position]
        if not candidate.startswith(parent):
            return False
        if candidate[len(parent)] == "/":
            return True
    return False


def _render(key: str, lines: Iterable[str], nl: str) -> str:
    body = "".join(f"{line}{nl}" for line in lines)
    return f"{BEGIN_PREFIX}: {key}{nl}{body}{END_PREFIX}: {key}{nl}"


@dataclass
class _Outcome:
    text: str | None  # new file text, None to delete the file
    created_block: bool
    skipped: list[str]
    withheld: bool = False  # a block APM may not create unasked (an existing project)
    opted_in: bool = False  # the opt-in line is present


def plan(
    text: str,
    *,
    key: str,
    prefix: str,
    paths: list[str],
    path: Path,
    create: bool = True,
) -> _Outcome | None:
    """The new ``.gitattributes`` text for *paths*, or None when APM leaves it alone.

    *create*: whether a missing block may be created (the run created the project's
    first lock); the opt-in line allows it too. An existing block is always kept fresh.
    """
    lines = text.splitlines(keepends=True)
    parsed = _parse(lines, key, path)
    if parsed.opt_out:
        return None
    if parsed.block is None and not (create or parsed.opt_in):
        return _Outcome(text=text, created_block=False, skipped=[], withheld=True)
    entries, skipped = [], []
    for value in paths:
        anchored = f"{prefix}/{value}"
        if _representable(anchored):
            entries.append(f"/{_escape(anchored.lstrip('/'))} {ATTRIBUTE}")
        else:
            skipped.append(value)
    nl = _newline(text)
    block = _render(key, sorted(entries), nl) if entries else ""
    if parsed.block is not None:
        start, end = parsed.block
        bom = _BOM if start == 0 and text.startswith(_BOM) else ""
        new_text = bom + "".join(lines[:start]) + block + "".join(lines[end + 1 :])
        created = False
    elif block:
        bom = _BOM if text.startswith(_BOM) else ""
        new_text = bom + block + text[len(bom) :]
        created = True
    else:
        # Nothing to mark: still report paths left unmarked, never silently.
        return _Outcome(text=text, created_block=False, skipped=skipped) if skipped else None
    return _Outcome(
        text=new_text or None, created_block=created, skipped=skipped, opted_in=parsed.opt_in
    )


def _warn(logger: Any, message: str) -> None:
    from ...utils.console import _rich_warning

    if logger is not None:
        logger.warning(message)
    else:
        _rich_warning(message, symbol="warning")


def _info(logger: Any, message: str) -> None:
    from ...utils.console import _rich_info

    if logger is not None and hasattr(logger, "progress"):
        logger.progress(message)
    else:
        _rich_info(message, symbol="info")


class _Target:
    """The repository-root ``.gitattributes`` one project's block lives in."""

    def __init__(self, project_root: Path):
        self.project_root = project_root.resolve()
        repo = find_repository_root(self.project_root)
        self.repo = repo
        self.path = repo / GITATTRIBUTES_FILENAME if repo is not None else None
        rel = "" if repo is None else self.project_root.relative_to(repo).as_posix()
        self.prefix = "" if rel in ("", ".") else f"/{rel}"
        self.key = self.prefix or "/"

    def read(self) -> str | None:
        """The file's text ('' when absent); None when APM must not touch it."""
        path = self.path
        if path is None:
            return None
        if path.is_symlink() or (path.exists() and not path.is_file()):
            return None
        if not path.exists():
            return ""
        try:
            with open(path, encoding="utf-8", newline="") as handle:
                return handle.read()
        except (OSError, UnicodeDecodeError):
            return None

    def preflight(self) -> None:
        text = self.read()
        if text is not None and self.path is not None:
            plan(text, key=self.key, prefix=self.prefix, paths=[], path=self.path)


def marking_drift(project_root: Path) -> str | None:
    """Why the block does not match the recorded lock, or None (audit, GA14)."""
    from ...deps.lockfile import LockFile, get_lockfile_path

    target = _Target(project_root)
    text = target.read()
    if target.path is None or text is None:
        return None
    try:
        parsed = _parse(text.splitlines(keepends=True), target.key, target.path)
    except GeneratedMarkingRefused as error:
        return str(error)
    if parsed.opt_out or (parsed.block is None and not parsed.opt_in):
        return None  # opted out, or a locked project APM never marks unasked
    try:
        lockfile = LockFile.read(get_lockfile_path(target.project_root))
    except Exception as error:
        # Fail safe: the lockfile checks own this diagnosis; the report still renders.
        return f"not evaluated: apm.lock.yaml could not be read ({type(error).__name__})"
    paths, unlisted = _marked_paths(lockfile, target.project_root, _block_values(text, target))
    if unlisted:
        return _unlisted_drift(unlisted)
    try:
        outcome = plan(
            text, key=target.key, prefix=target.prefix, paths=paths, path=target.path, create=False
        )
    except GeneratedMarkingRefused as error:
        return str(error)
    if outcome is None or outcome.text == text:
        return None
    from ...core.remediation import RESYNC_DEPLOYED

    state = "has no APM block" if outcome.created_block else "has a stale APM block"
    return (
        f"{GITATTRIBUTES_FILENAME} {state} for the files apm.lock.yaml records as deployed; "
        f"{RESYNC_DEPLOYED.clause()}"
    )


def block_would_change(project_root: Path) -> bool:
    """Whether an install that changes no lock would still rewrite (or refuse) the block.

    The install fast-path diagnostic asks this before it reports a no-op (#6415): a
    no-op run syncs the block from the unchanged lock, exactly as audit judges it.
    """
    return marking_drift(project_root) is not None


def decided_noop(project_root: Path, noop: str) -> str:
    """The fast path's decide-seam no-op, unless the block would change (#6415).

    A frozen run (explicit or CI-implied; ``note_frozen_run`` has already heard the
    disposition) never writes the block, so for it a stale block is still a no-op.
    """
    if not _FROZEN_RUN and block_would_change(project_root):
        return "a change (the .gitattributes block would change)"
    return noop


def sync_generated_marking(project_root: Path, *, logger: Any = None) -> None:
    """Bring the managed block in line with the recorded ``apm.lock.yaml``."""
    _sync(_Target(project_root), logger=logger)


def _records_files(lockfile: Any) -> bool:
    """Whether *lockfile* records any deployed file (read without walking a claim)."""
    if lockfile is None:
        return False
    from ...core.deployment_ledger import DeploymentLedgerCodec

    return bool(DeploymentLedgerCodec.legacy_deployed_file_claims(lockfile))


def _sync(
    target: _Target, *, logger: Any = None, create: bool = True, lock_changed: bool = True
) -> None:
    from ...deps.lockfile import LockFile, get_lockfile_path
    from ...integration import write_seam

    text = target.read()
    if target.path is None:
        return
    if text is None:
        _warn(
            logger,
            f"Not marking generated files: {GITATTRIBUTES_FILENAME} is not a regular UTF-8 file",
        )
        return
    parsed = _parse(text.splitlines(keepends=True), target.key, target.path)
    if parsed.opt_out:
        return  # GA15: an opted-out repository is never walked, warned about or written
    lockfile = LockFile.read(get_lockfile_path(target.project_root))
    if parsed.block is None and not (create or parsed.opt_in):
        # A locked project APM never marks unasked, decided before any claim is
        # walked or warned about; the opt-in is named once, on a run that changed
        # a lock recording files, so a no-op stays silent.
        if lock_changed and _records_files(lockfile) and not _WITHHELD_HINTED:
            _WITHHELD_HINTED.append(True)
            _info(logger, OPT_IN_HINT)
        return
    paths, unlisted = _marked_paths(lockfile, target.project_root, _block_values(text, target))
    # An authorized project hears why a claim kept its marking, even when nothing
    # else changes (an opted-in project whose every claim is unlisted).
    for claim in unlisted:
        if f"unlisted:{claim}" not in _WARNED_SKIPS:
            _WARNED_SKIPS.add(f"unlisted:{claim}")
            from ...core.remediation import kept_note

            _warn(
                logger,
                kept_note(*_unlisted_reason(claim)),
            )
    outcome = plan(
        text, key=target.key, prefix=target.prefix, paths=paths, path=target.path, create=create
    )
    if outcome is None:
        return
    for value in outcome.skipped:
        if value in _WARNED_SKIPS:
            continue
        _WARNED_SKIPS.add(value)
        printable = value.encode("ascii", "backslashreplace").decode("ascii")
        _warn(logger, f"Not marked generated in {GITATTRIBUTES_FILENAME}: '{printable}'")
    if outcome.text == text:
        return
    from .. import verdict_record

    # A run that writes the block is never a replayable no-op (GA16).
    verdict_record.unknown("gitattributes generated-marking write")
    if outcome.text is None:
        write_seam.unlink(target.path, missing_ok=True)
        _info(
            logger, f"Removed {GITATTRIBUTES_FILENAME}: it held only APM's generated-file marking"
        )
        return
    write_seam.atomic_write_text(target.path, outcome.text, normalize_line_endings=False)
    if outcome.created_block:
        _info(logger, OPTED_IN_HINT if outcome.opted_in else OPT_OUT_HINT)
    else:
        _info(logger, f"Updated generated-file marking in {GITATTRIBUTES_FILENAME}")


def _lock_stamp(project_root: Path) -> tuple[int, int, int] | None:
    """The lockfile's identity by stat, so the check opens no file (perf budgets).

    A project still on the legacy ``apm.lock`` has a lock too (the lock-path owner
    names it), so install migrating it never counts as creating the first lock;
    the rename keeps the stamp. Only a missing ``apm.lock.yaml`` asks the owner.
    """
    from ...deps.lockfile import get_lockfile_path, resolve_lockfile_path_for_read

    path = get_lockfile_path(project_root)
    try:
        status = path.stat()
    except FileNotFoundError:
        legacy = resolve_lockfile_path_for_read(project_root, read_only=True)
        if legacy == path:
            return None
        try:
            status = legacy.stat()
        except OSError:
            return None
    except OSError:
        return None
    return (status.st_mtime_ns, status.st_size, status.st_ino)


def _exit_refused(error: GeneratedMarkingRefused) -> None:
    from ...utils.console import _rich_error

    _rich_error(str(error), symbol="error")
    sys.exit(1)


# Set by verdict_record.note_frozen, which the frozen disposition's single reader
# (InstallService.frozen_disposition) calls.
_FROZEN_RUN: list[bool] = []
# Set when the user declines the command's change (#6485): mark nothing.
_CANCELLED: list[bool] = []
# A damaged-file refusal held until the frozen disposition is known (CI may imply it).
_PENDING_REFUSAL: list[GeneratedMarkingRefused] = []
# Unmarked paths already reported in this process (nested wrappers sync twice).
_WARNED_SKIPS: set[str] = set()
# Damaged-file warnings already printed for a frozen run (nested wrappers).
_WARNED_REFUSALS: set[str] = set()
# The opt-in hint is printed at most once per process (nested wrappers).
_WITHHELD_HINTED: list[bool] = []
# Refused lockfile entries already reported in this process.
_WARNED_CLAIMS: set[str] = set()


def note_cancelled() -> None:
    """The user declined the change (``apm update`` at its prompt): the command
    changed nothing, so the block is left exactly as it was (#6485)."""
    _CANCELLED.append(True)


def note_frozen_run(replay: bool) -> None:
    """A frozen replay (explicit or CI-implied --frozen) reproduces the lock: it
    never writes ``.gitattributes``, so a CI checkout or a bot branch stays clean,
    and a damaged file never fails it (GA14). A normal run refuses one here,
    at the frozen decision, before it deploys anything (GA10)."""
    _FROZEN_RUN[:] = [True] if replay else []  # this run's disposition, never a past one
    if replay:
        if _PENDING_REFUSAL:
            _warn_refusal(_PENDING_REFUSAL.pop())
    elif _PENDING_REFUSAL:
        _exit_refused(_PENDING_REFUSAL.pop())


_SKIP_ARGUMENTS = ("dry_run", "global_", "check_only")


def keeps_generated_marking(
    run: Callable[..., _T] | None = None,
    *,
    locked: bool = False,
    project_root: Callable[[], Path | None] | None = None,
    defer_to_frozen: bool = False,
) -> Any:
    """Wrap a project-scope lifecycle command so the block follows its lockfile.

    Before the command: refuse a damaged file, changing nothing. After it: write
    the block from the recorded lock (a failed command only when it changed the
    lock, so the block reflects partial work and never intended work).
    *locked*: the command does not hold the lifecycle lock around its callback
    (the fast install entry), so the preflight and the sync each take it.
    *project_root*: the command's own project discovery (``apm update`` walks up
    from a subdirectory); the working directory or ``--root`` otherwise.
    *defer_to_frozen*: an install entry, whose frozen disposition decides whether a
    damaged file refuses the run or only warns (``note_frozen_run``).
    """
    if run is None:
        return lambda inner: keeps_generated_marking(
            inner, locked=locked, project_root=project_root, defer_to_frozen=defer_to_frozen
        )
    signature = inspect.signature(run)

    @wraps(run)
    def wrapped(*args: Any, **kwargs: Any) -> _T:
        arguments = signature.bind_partial(*args, **kwargs).arguments
        if any(arguments.get(name) for name in _SKIP_ARGUMENTS):
            return run(*args, **kwargs)
        root = arguments.get("root")
        found = Path(root) if root else project_root() if project_root else Path.cwd()
        if found is None:  # no project (``apm update`` forwards to self-update)
            return run(*args, **kwargs)
        target = _Target(found)
        if target.path is None:  # not in a git work tree: nothing to mark
            return run(*args, **kwargs)
        defer = defer_to_frozen and _may_be_frozen(arguments)
        return _run_marked(run, args, kwargs, target, locked=locked, defer=defer)

    return wrapped


# Install arguments that ask to resolve: such a run adds or moves dependencies.
_RESOLVE_ARGUMENTS = ("packages", "update", "refresh", "mcp_name")


def _may_be_frozen(arguments: dict[str, Any]) -> bool:
    """Whether a damaged-file refusal may wait for the frozen disposition.

    Only a plain install can be a frozen replay. One that adds packages or a
    local bundle, or resolves, refuses before any write (GA10), so it never
    touches apm.yml, the lock or a deployed file; the frozen disposition stays
    the only reader of the frozen flag.
    """
    return not any(arguments.get(name) for name in _RESOLVE_ARGUMENTS)


def _serialized(locked: bool) -> Any:
    from contextlib import nullcontext

    from ..locking import lifecycle_operation

    return lifecycle_operation() if locked else nullcontext()


def _run_marked(
    run: Callable[..., _T],
    args: Any,
    kwargs: Any,
    target: _Target,
    *,
    locked: bool,
    defer: bool,
) -> _T:
    _FROZEN_RUN.clear()
    _PENDING_REFUSAL.clear()
    _CANCELLED.clear()
    with _serialized(locked):
        _preflight(target, defer=defer)
    lock_before = _lock_stamp(target.project_root)
    succeeded = False
    try:
        result = run(*args, **kwargs)
        succeeded = True
        return result
    except SystemExit as exit_:
        succeeded = exit_.code in (0, None)
        raise
    except click.exceptions.Exit as exit_:
        succeeded = exit_.exit_code == 0
        raise
    finally:
        _finish(target, lock_before, succeeded=succeeded, locked=locked)


def _preflight(target: _Target, *, defer: bool) -> None:
    """Refuse a damaged file before the command changes anything.

    An install defers to its frozen disposition, decided before it deploys: a
    frozen install (explicit or CI-implied) never touches the file, so it only
    warns (#3207 amendment 3); a normal one refuses (``note_frozen_run``).
    """
    try:
        target.preflight()
    except GeneratedMarkingRefused as error:
        if not defer:
            _exit_refused(error)
        _PENDING_REFUSAL[:] = [error]


def _warn_refusal(error: GeneratedMarkingRefused) -> None:
    message = str(error)
    if message not in _WARNED_REFUSALS:
        _WARNED_REFUSALS.add(message)
        _warn(None, message)


def _finish(target: _Target, lock_before: Any, *, succeeded: bool, locked: bool) -> None:
    if _FROZEN_RUN or _CANCELLED:
        return
    if _PENDING_REFUSAL:  # no frozen decision was taken: refuse now, write nothing
        if succeeded:
            _exit_refused(_PENDING_REFUSAL.pop())
        return
    lock_after = _lock_stamp(target.project_root)
    if succeeded or lock_after != lock_before:
        with _serialized(locked):
            # Only a run that created the project's first lock may add a block.
            create = lock_before is None or _held_only_pins(target.project_root)
            _sync_after(
                target, strict=succeeded, create=create, lock_changed=lock_after != lock_before
            )


def _held_only_pins(project_root: Path) -> bool:
    """Whether the lock this command started with held only init pins (#6550).

    Such a lock has had no install, so its first install may create the block. It is
    the command's first lockfile read (lockfile_read_memo): no filesystem call.
    """
    from ...deps.lockfile import get_lockfile_path
    from ...deps.lockfile_pins import holds_only_pins
    from ...deps.lockfile_read_memo import run_start_read

    lock = run_start_read(get_lockfile_path(project_root))
    return lock is not None and holds_only_pins(lock)


def _sync_after(target: _Target, *, strict: bool, create: bool, lock_changed: bool) -> None:
    try:
        _sync(target, create=create, lock_changed=lock_changed)
    except GeneratedMarkingRefused as error:
        if strict:
            _exit_refused(error)
        _warn(None, str(error))
    except Exception as error:
        _warn(None, f"Could not update {GITATTRIBUTES_FILENAME}: {error}")
