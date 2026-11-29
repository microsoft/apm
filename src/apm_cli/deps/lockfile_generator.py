"""Decide whether this APM may use a lockfile, by its format (#2334, #5549).

``apm.lock.yaml`` records its format in ``lockfile_version`` and the APM that
last wrote it in ``apm_version``. Compatibility is decided by the format, not
by the writer. This module is the single owner of that decision:

* The format rule (:func:`_blocking_reason`): an unsupported
  ``lockfile_version``, or a duplicated ``apm_version`` / ``lockfile_version``
  key, is refused with exit 1. Commands that write, replay or certify the
  lockfile call :func:`require_current_cli` before any mutation;
  :meth:`LockFile.write` calls :func:`assert_writable` as the last-line
  backstop, so APM never overwrites a lockfile in a format it cannot read.
* A lockfile in a supported format that a newer APM wrote only warns, once
  per process (:func:`warn_if_newer`, on stderr); a rewrite keeps the fields
  this APM does not know (:mod:`apm_cli.deps.lockfile_extensions`).
* ``apm audit --ci`` refuses to certify fields a newer APM wrote that this
  APM does not know (:func:`require_certifiable_fields`).

There is deliberately no override and no automatic APM download.
"""

from __future__ import annotations

import threading
from pathlib import Path

from .lockfile import LockfileRefusal

LOCKFILE_UNKNOWN_VERSION = "unknown"

_UPGRADE_HINT = (
    "Upgrade, then retry:\n"
    "  apm self-update                            (installer script)\n"
    "  brew upgrade apm                           (Homebrew)\n"
    "  python3 -m pip install --upgrade apm-cli   (pip)"
)

_FORMAT_KEYS = ("apm_version", "lockfile_version")

# Kinds ("lockfile", "bundle") already warned about in this process.
_warned: set[str] = set()
_warned_lock = threading.Lock()


class LockfileGeneratorError(RuntimeError, LockfileRefusal):
    """The lockfile's format metadata forbids this CLI from using it."""


def running_cli_version() -> str:
    """Return the version this CLI stamps into lockfiles and reports."""
    from .lockfile import installed_apm_version

    return installed_apm_version()


def _precedence(version: object) -> tuple[int, int, int, int, int] | None:
    from ..utils.version_checker import release_precedence

    return release_precedence(version) if isinstance(version, str) else None


_RESTORE_HINT = (
    "Restore the lockfile from version control, or regenerate it with the APM "
    "version your project uses."
)


def _blocking_reason(
    scalars: dict[str, list[str | None]], *, check_version: bool = True
) -> tuple[str, str] | None:
    """Return ``(reason, remedy)`` when the lockfile's format forbids its use.

    *scalars* maps each top-level key to its scalar values in document order.
    *check_version* false leaves an unsupported ``lockfile_version`` to the
    lockfile parser, which reports it with its structured remedy.
    """
    for key in _FORMAT_KEYS:
        if len(scalars.get(key, ())) > 1:
            return (
                f"it declares {key} more than once, so its format cannot be verified",
                _RESTORE_HINT,
            )
    if not check_version:
        return None
    from .lockfile import UnsupportedLockfileVersionError, require_supported_lockfile_version

    declared = scalars.get("lockfile_version")
    version = declared[0] if declared else "1"
    try:
        require_supported_lockfile_version({"lockfile_version": version})
    except UnsupportedLockfileVersionError as exc:
        from ..core.remediation import LOCKFILE_VERSION_UPGRADE_APM

        return str(exc), LOCKFILE_VERSION_UPGRADE_APM.bind(version=repr(version)).sentence()
    return None


_UNPARSEABLE = object()


def _read(path: Path) -> str | object | None:
    """Return *path*'s text, ``None`` without a lockfile, ``_UNPARSEABLE`` when unreadable.

    Every gate check reads the file through one call, so a command's entry
    gate opens the lockfile once (perf budget ``fs.lockfile_reads``).
    """
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        return _UNPARSEABLE


_NOT_READ = object()


def _inspect(path: Path, text: object = _NOT_READ) -> dict[str, list[str | None]] | object | None:
    """Return the top-level scalars of *path*, or ``None`` without a lockfile.

    One composed pass reads ``apm_version`` and ``lockfile_version`` together,
    so flow style, indentation and duplicate keys (which a loader silently
    collapses) are all seen. Text whose format cannot be read is reported as
    ``_UNPARSEABLE``. *text* is the file's content when already read.
    """
    if text is _NOT_READ:
        text = _read(path)
    if not isinstance(text, str):
        return text
    from ..utils.yaml_io import top_level_scalars

    scalars = top_level_scalars(text)
    return _UNPARSEABLE if scalars is None else scalars


def _recorded(scalars: dict[str, list[str | None]]) -> object:
    """The ``apm_version`` *scalars* record; an explicit ``null`` is ``"null"``."""
    values = scalars.get("apm_version")
    if not values:
        return None
    return "null" if values[0] is None else values[0]


def assert_writable(path: Path, *, action: str = "use", before_mutation: bool = True) -> None:
    """Raise :class:`LockfileGeneratorError` when this CLI must not *action* *path*.

    *before_mutation* is true for command entry gates: they leave an
    unreadable lockfile, or one whose version is unsupported, to the lockfile
    parser's own diagnostics. The ``LockFile.write`` backstop passes false: it
    refuses both, and does not claim the command changed nothing else.
    """
    path = Path(path)
    _checked_scalars(path, _read(path), action=action, before_mutation=before_mutation)


def _checked_scalars(
    path: Path, text: object, *, action: str, before_mutation: bool
) -> dict[str, list[str | None]] | None:
    """Apply the format rule to *path* (its *text*); return its top-level scalars when readable."""
    inspected = _inspect(path, text)
    if inspected is None:
        return None
    if inspected is _UNPARSEABLE:
        if before_mutation:
            return None
        blocked: tuple[str, str] | None = (
            "its format cannot be verified because it is not readable YAML",
            _RESTORE_HINT,
        )
    else:
        blocked = _blocking_reason(inspected, check_version=not before_mutation)
        if blocked is None and not before_mutation:
            blocked = _newer_value(text)
    if blocked is None:
        return inspected
    reason, remedy = blocked
    outcome = (
        "Nothing was changed."
        if before_mutation
        else "The lockfile was not rewritten; review other files this command changed."
    )
    raise LockfileGeneratorError(
        f"Refusing to {action} {_display_name(path)}: {reason}. {outcome}\n{remedy}"
    )


def _newer_value(text: object) -> tuple[str, str] | None:
    """Return ``(reason, remedy)`` when lockfile *text* records a value only a newer APM knows.

    The write backstop's last check (#5549): ``LockFile.write`` must not treat
    a lockfile with an unknown deployment ``kind``, ``exec_status``,
    ``host_type`` or ``exec_allowed_types`` value as missing and overwrite it. The parse is memoized by text.
    """
    from ..core.deployment_state import LocatorKind
    from .lockfile import _normalize_exec_status, _normalize_lockfile_host_type
    from .lockfile_container import parse_lockfile_text

    if not isinstance(text, str):
        return None
    try:
        data = parse_lockfile_text(text)  # memoized: the command's own read reuses it
    except Exception:
        return None  # unreadable text is the format rule's to report
    if not isinstance(data, dict):
        return None
    kinds = {kind.value for kind in LocatorKind}
    for row in data.get("deployments") or ():
        kind = row.get("kind") if isinstance(row, dict) else None
        if isinstance(kind, str) and kind not in kinds:
            return f"its deployment kind {kind!r} is unknown to this APM", _UPGRADE_HINT
    from ..security.executables import ALL_EXEC_TYPES

    for row in data.get("dependencies") or ():
        if not isinstance(row, dict):
            continue
        allowed = row.get("exec_allowed_types")
        for item in allowed if isinstance(allowed, list) else ():
            if isinstance(item, str) and item not in ALL_EXEC_TYPES:
                return f"its exec_allowed_types value {item!r} is unknown to this APM", (
                    _UPGRADE_HINT
                )
        try:
            _normalize_exec_status(row.get("exec_status"))
            _normalize_lockfile_host_type(row.get("host_type"))
        except ValueError as exc:
            if str(exc).startswith("Unsupported lockfile"):  # a value, not a malformed row
                return str(exc).rstrip("."), _UPGRADE_HINT
    return None


def forget_warnings() -> None:
    """Let the next read warn again, as at the start of a new process."""
    with _warned_lock:
        _warned.clear()


def _display_name(path: Path) -> str:
    """Name a project lockfile by file name, any other (user scope) by its path (#3967)."""
    try:
        if path.absolute().parent == Path.cwd().absolute():
            return path.name
    except OSError:
        pass
    return str(path)


def check_current_cli(project_root: Path, *, command: str, readable: bool = True) -> Path:
    """Raise :class:`LockfileGeneratorError` before *command* touches *project_root*.

    A lockfile a newer APM wrote in a supported format warns and passes.
    *readable* (the default for every mutating command) also refuses what
    only a newer APM writes, so a command whose first write is not the
    lockfile (``apm install --mcp`` edits apm.yml, ``apm compile`` runs
    scripts) refuses an unsupported version, deployment ``kind`` or enum value
    before any byte changes. Any other read error (invalid YAML, a dangling
    symlink) is left to the command's own handling, as before #5549. The YAML
    parse is memoized by text. Returns *project_root* so callers can bind the
    checked root inline.
    """
    from .lockfile import resolve_lockfile_path_for_read

    # Read-only resolution also finds a legacy ``apm.lock`` without renaming it.
    lockfile = resolve_lockfile_path_for_read(Path(project_root), read_only=True)
    text = _read(lockfile)  # the gate's one read of the file
    action = f"run '{command}' on"
    scalars = _checked_scalars(lockfile, text, action=action, before_mutation=True)
    _warn_for_scalars(lockfile, scalars)
    if readable:
        _refuse_conflicted(lockfile, text)
    if readable and scalars is not None:
        _refuse_newer_format(lockfile, text, scalars, action=action)
    return project_root


def _refuse_conflicted(path: Path, text: object) -> None:
    """Raise :class:`LockfileGeneratorError` when *path*'s *text* holds git conflict markers.

    A structured fail-closed refusal with its own remedy; any other read error
    is left to the command, as before #5549.
    """
    from .lockfile import LockfileConflictError, has_conflict_markers

    if isinstance(text, str) and has_conflict_markers(text):
        error = LockfileConflictError(path)
        raise LockfileGeneratorError(str(error)) from error


def _warn_for_scalars(lockfile: Path, scalars: dict[str, list[str | None]] | None) -> None:
    if scalars is not None:
        declared = scalars.get("lockfile_version")
        version = declared[0] if declared else "1"
        warn_if_newer(lockfile, _recorded(scalars), lockfile_version=version)


def warn_for_project(project_root: Path) -> None:
    """Warn a read-only command about a newer writer even when it never parses the lockfile."""
    from .lockfile import resolve_lockfile_path_for_read

    try:
        lockfile = resolve_lockfile_path_for_read(Path(project_root), read_only=True)
        inspected = _inspect(lockfile)
    except Exception:
        return  # a warning never fails a read-only command
    _warn_for_scalars(lockfile, inspected if isinstance(inspected, dict) else None)


def _refuse_newer_format(
    path: Path, text: object, scalars: dict[str, list[str | None]], *, action: str
) -> None:
    """Raise :class:`LockfileGeneratorError` for a version or value only a newer APM writes."""
    from .lockfile import UnsupportedLockfileVersionError, require_supported_lockfile_version
    from .lockfile_version_remedy import with_version_remedy

    declared = scalars.get("lockfile_version")
    try:
        require_supported_lockfile_version({"lockfile_version": declared[0] if declared else "1"})
    except UnsupportedLockfileVersionError as exc:
        raise LockfileGeneratorError(str(with_version_remedy(exc, path))) from exc
    blocked = _newer_value(text)
    if blocked is not None:
        reason, remedy = blocked
        raise LockfileGeneratorError(
            f"Refusing to {action} {_display_name(path)}: {reason}. Nothing was changed.\n{remedy}"
        )


def _require_parseable(path: Path, *, action: str) -> None:
    """Raise :class:`LockfileGeneratorError` when *path* exists but does not parse.

    Used by the recorded-target fallback, which reads the whole lockfile; the
    entry gate refuses only what a newer APM writes (:func:`_refuse_newer_format`).
    """
    from .lockfile import (
        LockFile,
        LockfileConflictError,
        LockfileFormatError,
        UnsupportedLockfileVersionError,
    )

    try:
        LockFile.read(path)
    except LockfileFormatError as exc:
        message = str(exc)
        if not isinstance(exc, (UnsupportedLockfileVersionError, LockfileConflictError)) and (
            "\n" not in message
        ):
            # A diagnostic without its own next step gets the restore advice.
            message = (
                f"Refusing to {action} {_display_name(path)}: {message}. Nothing was changed.\n"
                f"{_RESTORE_HINT}"
            )
        raise LockfileGeneratorError(message) from exc


def require_current_cli(project_root: Path, *, command: str, readable: bool = True) -> Path:
    """Fail a writing or certifying *command* before it touches *project_root*.

    Raises :class:`click.ClickException` so the command exits 1 with the
    message as its only output. A read-only command passes ``readable=False``
    to keep the lockfile parser's own structured diagnostics.
    """
    try:
        return check_current_cli(project_root, command=command, readable=readable)
    except LockfileGeneratorError as exc:
        raise refusal_exit(exc) from exc


def refusal_exit(exc: LockfileGeneratorError) -> Exception:
    """Return the exit-1 exception every command renders a refusal with.

    One renderer keeps the ``[x]`` prefix ``apm install`` prints, on stderr
    where click reports errors, so no command says ``Error: Refusing`` (#3967).
    """
    import click

    class _LockfileRefusalExit(click.ClickException):
        def show(self, file=None) -> None:
            from ..utils.console import _rich_echo

            _rich_echo(self.message, color="red", symbol="error", err=True)

    return _LockfileRefusalExit(str(exc))


def _writer_note(recorded: object) -> tuple[bool, str] | None:
    """Return ``(newer, phrase)`` when *recorded* is newer than, or not comparable with, this APM."""
    running = running_cli_version()
    if recorded is None or recorded in (LOCKFILE_UNKNOWN_VERSION, running):
        return None
    if _precedence(recorded) is None:
        return False, f"its apm_version {recorded!r} is not a valid APM version"
    # A build that cannot name its own version is treated as older (#5549).
    if _precedence(running) is None or _precedence(running) < _precedence(recorded):
        return True, f"was written by APM {recorded}, newer than this APM {running}"
    return None


def warn_if_newer(
    path: Path, recorded: object, *, lockfile_version: object = None, bundle: bool = False
) -> None:
    """Warn once per process when a newer (or unverifiable) APM wrote a usable lockfile.

    *bundle* marks a local bundle's embedded lockfile, which no command
    rewrites (#3963). The warning goes to stderr; nothing is refused.
    """
    note = _writer_note(recorded)
    if note is None:
        return
    kind = "bundle" if bundle else "lockfile"
    with _warned_lock:
        if kind in _warned:
            return
        _warned.add(kind)
    from ..utils.console import _rich_warning

    newer, phrase = note
    version = f" (lockfile_version {lockfile_version})" if lockfile_version is not None else ""
    if bundle:
        subject, keeps = f"Bundle {Path(path).name}", ""
    else:
        subject, keeps = _display_name(Path(path)), " and keeps fields it does not know"
    message = f"{subject}{' ' if newer else ': '}{phrase}. Its format{version} is supported, "
    message += f"so APM continues{keeps}."
    if newer:
        message += " Upgrade when convenient: apm self-update"
    _rich_warning(message, symbol="warning", err=True)


def require_certifiable_fields(project_root: Path, *, command: str) -> None:
    """Exit 1 when :func:`certification_refusal` refuses *project_root*."""
    refused = certification_refusal(project_root, command=command)
    if refused is not None:
        raise refusal_exit(refused[0]) from refused[0]


def certification_refusal(
    project_root: Path, *, command: str
) -> tuple[LockfileGeneratorError, list[str]] | None:
    """Return the refusal and the unknown fields when *command* cannot certify the lockfile.

    Plain ``apm audit`` evaluates what it knows; ``apm audit --ci`` cannot
    vouch for what it does not, so it exits 1 naming those fields, whatever
    the stamp: a rewrite by this APM keeps them under its own stamp (#5549,
    ruling D1). ``x-`` vendor keys are exempt (req-lk-014). An unreadable
    lockfile is left to the audit's own checks.
    """
    from .lockfile import LockFile, resolve_lockfile_path_for_read
    from .lockfile_fields import unknown_lockfile_fields

    path = resolve_lockfile_path_for_read(Path(project_root), read_only=True)
    try:
        lock = LockFile.read(path)
    except Exception:
        return None
    unknown = unknown_lockfile_fields(lock) if lock is not None else []
    if not unknown:
        return None
    note = _writer_note("null" if lock._apm_version_null else lock.apm_version)
    if note is None:
        writer = "it"
    else:
        newer, phrase = note
        writer = f"it {phrase}, and" if newer else f"{phrase}, and it"
    error = LockfileGeneratorError(
        f"'{command}' cannot certify {_display_name(path)}: {writer} records fields this "
        f"APM does not know: {', '.join(unknown)}. Nothing was changed.\n{_UPGRADE_HINT}"
    )
    return error, unknown
