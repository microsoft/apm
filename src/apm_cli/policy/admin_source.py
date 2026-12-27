"""The administrator's system policy file (#3703 slice 2, amendment 0.1.97).

An administrator places one policy file at a system path that applies to
user-scope and project commands:

- Linux and other POSIX systems: ``/etc/apm/policy.yml``
- macOS: ``/Library/Application Support/apm/policy.yml``
- Windows: ``%ProgramData%\\apm\\policy.yml``

APM refuses the file when it is a link or when someone other than its
administrator owner can write it. ``required: true`` in the file makes a
policy that cannot be loaded fail closed, and refuses ``--no-policy`` and
``APM_POLICY_DISABLE=1``. The admin layer only tightens: every other policy
composes on top of it.

``APM_TEST_ADMIN_POLICY_FILE`` names an extra admin file for installed-binary
tests. It only adds a layer (the system file keeps applying), passes the same
link and writability checks, is labelled ``test seam: <path>`` and never
admin or system, and every command that reads it says so once.
"""

from __future__ import annotations

import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.invocation_memo import memoized_per_invocation

if TYPE_CHECKING:
    from .discovery_support import PolicyFetchResult


SEAM_ENV = "APM_TEST_ADMIN_POLICY_FILE"
_REQUIRED_KEY = "required"


#: The user's own way out when the OS cannot name ProgramData: no apm command fixes it.
PROGRAMDATA_REMEDY = (
    "Restore the SYSTEMDRIVE and ALLUSERSPROFILE environment variables, or run from a "
    "normal Windows session."
)


class AdminPolicyRefused(Exception):
    """The admin policy file cannot be trusted or loaded; *label* names that layer, and
    *remedy* replaces the administrator advice when the user can act."""

    def __init__(self, message: str, label: str | None = None, remedy: str | None = None) -> None:
        super().__init__(message)
        self.label = label
        self.remedy = remedy


@dataclass(frozen=True)
class AdminPolicyFile:
    """One admin layer: where it is, how it is named, and whether it is required."""

    path: Path
    label: str
    required: bool
    system: bool = True
    #: Why the layer was refused (trust, read or parse); it then counts as required.
    refused: str | None = None
    remedy: str | None = None


def system_admin_policy_path() -> Path:
    """The system path an administrator writes, for this operating system."""
    if sys.platform == "win32":
        from .admin_windows import ProgramDataUnknown, program_data_dir

        # The known folder, never the user-controlled PROGRAMDATA variable (#6724),
        # and never a guess: an unresolved folder refuses the layer (#6835).
        try:
            return program_data_dir() / "apm" / "policy.yml"
        except ProgramDataUnknown as exc:
            raise AdminPolicyRefused(
                str(exc), label=ADMIN_FILE_LABEL, remedy=PROGRAMDATA_REMEDY
            ) from exc
    if sys.platform == "darwin":
        return Path("/Library/Application Support/apm/policy.yml")
    return Path("/etc/apm/policy.yml")


def _candidates() -> list[tuple[Path, str, bool]]:
    """``(path, label, system)`` per admin layer; the seam only ever adds one."""
    system = system_admin_policy_path()
    found = [(system, f"admin policy {system}", True)]
    seam = os.environ.get(SEAM_ENV, "").strip()
    if seam:
        found.append((Path(seam), f"test seam: {_printable(seam)}", False))
    return found


def _printable(value: str) -> str:
    """An environment-supplied path as one printable ASCII span (a control byte prints ``?``)."""
    from apm_cli.utils.diagnostics import printable_ascii_text

    return printable_ascii_text(value)


#: Labels an admin layer carries; the refused-file label names no path of its own.
ADMIN_FILE_LABEL = "admin policy file"
_ADMIN_PREFIXES = ("admin policy ", "test seam: ")


def refused_label(label: str) -> str:
    """The label a refused layer prints: only the set test seam names itself."""
    return label if label.startswith("test seam: ") else ADMIN_FILE_LABEL


def is_admin_source(source: str) -> bool:
    """Whether *source* names an admin layer (the system file or the test seam)."""
    return source.startswith(_ADMIN_PREFIXES) or source == ADMIN_FILE_LABEL


def admin_failure_line(source: str, error: str, remedy: str | None = None) -> str:
    """The one line for an admin layer that failed closed: the file and the way out
    (*remedy* when the user can act, else the administrator).

    Both parts print as printable ASCII: a failure's text can repeat a seam path raw.
    """
    way_out = remedy or "Only an administrator can change or remove that file."
    return f"{_printable(source)} could not be loaded ({_printable(error)}). {way_out}"


def refusal_remedy(error: str) -> str | None:
    """The remedy of this invocation's refused admin layer whose text is *error*, if any."""
    return next(
        (
            read.refused.remedy
            for read in _read_layers()
            if read.refused is not None and str(read.refused) == error
        ),
        None,
    )


def seam_notice() -> str | None:
    """The one line a command prints while the test seam is set."""
    seam = os.environ.get(SEAM_ENV, "").strip()
    if not seam:
        return None
    return (
        f"{SEAM_ENV} adds a test-only policy layer from {_printable(seam)}; "
        "never set it outside tests."
    )


class AdminFileAbsent(Exception):
    """The admin file, or a directory above it, does not exist (ENOENT only)."""


_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = (
    os.O_RDONLY
    | _NOFOLLOW
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_BINARY", 0)
)


def _owners(system: bool) -> set[int]:
    return {0} if system else {0, os.geteuid()}


#: Groups an extended ACL may grant on macOS beside the owners: wheel and admin (S1).
_ADMIN_GIDS = frozenset({0, 80})


def _refuse_untrusted_stat(info: os.stat_result, where: str, owners: set[int]) -> None:
    if info.st_uid not in owners:
        raise AdminPolicyRefused(f"{where} is not owned by an administrator")
    writable = info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    # A root-owned sticky directory (/tmp) lets no one replace another user's entry.
    sticky_root = stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX and info.st_uid == 0
    if writable and not sticky_root:
        raise AdminPolicyRefused(
            f"{where} is writable by users other than its owner; an administrator must fix its mode"
        )


def _refuse_untrusted(
    descriptor: int, where: str, owners: set[int], info: os.stat_result | None = None
) -> None:
    """The owner and mode check on an open descriptor, and on macOS its extended ACL,
    which can grant a user write on a root-owned 0644 entry (#6724 S1)."""
    _refuse_untrusted_stat(info or os.fstat(descriptor), where, owners)
    if sys.platform == "darwin":
        from ._mac_acl import extended_acl_problem

        problem = extended_acl_problem(descriptor, frozenset(owners), _ADMIN_GIDS)
        if problem is not None:
            raise AdminPolicyRefused(f"{where} {problem}")


_MAX_LINK_HOPS = 40


def _is_link_errno(exc: OSError) -> bool:
    import errno

    return exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENOTDIR)


def _open_failure(exc: OSError, where: Path) -> Exception:
    import errno

    if exc.errno == errno.ENOENT:
        return AdminFileAbsent(str(where))
    if exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENOTDIR):
        return AdminPolicyRefused(f"{where} is a link; an admin policy file must be a regular file")
    return AdminPolicyRefused(f"{where} cannot be read ({exc.strerror})")


def _open_anchor(anchor: Path) -> int:
    try:
        return os.open(anchor, _DIR_FLAGS)
    except OSError as exc:
        raise _open_failure(exc, anchor) from exc


def _open_trusted_parent(directory: Path, owners: set[int]) -> tuple[int, Path]:
    """Open *directory* top-down from ``/``, one component at a time, never following a
    link blindly: a directory link is read (readlinkat) from its containing directory,
    which has already passed the trust check, and the walk continues at its target,
    checked the same way. Returns the descriptor and the path it resolved to."""
    current = Path(directory.anchor)
    descriptor = _open_anchor(current)
    pending, hops = list(directory.parts[1:]), 0
    try:
        _refuse_untrusted(descriptor, str(current), owners)
        while pending:
            name = pending.pop(0)
            if name in ("", "."):
                continue
            try:
                child = os.open(name, _DIR_FLAGS | _NOFOLLOW, dir_fd=descriptor)
            except OSError as exc:
                if not _is_link_errno(exc):
                    raise _open_failure(exc, current / name) from exc
                hops += 1
                target = _read_dir_link(descriptor, current / name, hops, owners)
                if target.is_absolute():
                    os.close(descriptor)
                    descriptor = -1  # never closed twice, whatever the next open does
                    current = Path(target.anchor)
                    descriptor = _open_anchor(current)
                    _refuse_untrusted(descriptor, str(current), owners)
                pending[:0] = list(target.parts[1:] if target.is_absolute() else target.parts)
                continue
            os.close(descriptor)
            descriptor = child
            current = current.parent if name == ".." else current / name
            _refuse_untrusted(descriptor, str(current), owners)
        return descriptor, current
    except BaseException:
        if descriptor >= 0:
            os.close(descriptor)
        raise


def _read_dir_link(descriptor: int, where: Path, hops: int, owners: set[int]) -> Path:
    """The target of the directory link *where*, read from its trusted parent. In a
    shared sticky directory (``/tmp``) anyone may create a link, so there the link
    itself must belong to a trusted owner (#6724 R7)."""
    if hops > _MAX_LINK_HOPS:
        raise AdminPolicyRefused(f"{where} has too many levels of links")
    holder = os.fstat(descriptor).st_mode
    if holder & stat.S_ISVTX and holder & (stat.S_IWGRP | stat.S_IWOTH):
        try:
            link_owner = os.stat(where.name, dir_fd=descriptor, follow_symlinks=False).st_uid
        except OSError as exc:
            raise _open_failure(exc, where) from exc
        if link_owner not in owners:
            raise AdminPolicyRefused(f"{where} is a link another user placed in a shared directory")
    try:
        return Path(os.readlink(where.name, dir_fd=descriptor))
    except OSError as exc:
        raise AdminPolicyRefused(f"{where} is not a directory") from exc


def _windows_trusted(descriptor: int, path: Path, *, system: bool) -> None:
    """The Windows owner and ACL check on the open entry (#6724 threads 2 and 3). The
    owner comes first: an entry a non-administrator owns, even a directory, is ignored
    and never fails another user closed (S4); then the type and the ACL."""
    from . import admin_windows

    owner, problem = admin_windows.file_verdict(descriptor, system=system)
    if owner is not None:
        _ignore_user_owned(path, owner)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        raise AdminPolicyRefused(f"{path} is not a regular file")
    if problem is not None:
        raise AdminPolicyRefused(f"{path} {problem}")


#: Untrusted folders and user-owned files already named this process: one [!] each.
_UNTRUSTED_FOLDERS_NAMED: set[str] = set()


def _ignore_user_owned(path: Path, owner: str) -> None:
    """A system policy file a non-administrator owns is never an admin policy, wherever it
    is (#6724 review M2): name it and its owner once, and read the layer as absent."""
    if str(path) not in _UNTRUSTED_FOLDERS_NAMED:
        _UNTRUSTED_FOLDERS_NAMED.add(str(path))
        from apm_cli.utils.console import _rich_warning
        from apm_cli.utils.diagnostics import printable_ascii_text

        # One line for every placement; the untrusted bytes are never parsed for it.
        _rich_warning(
            f"Ignored admin policy {printable_ascii_text(str(path))}: owned by "
            f"{printable_ascii_text(owner)}, not an administrator. Any rules it requires "
            "are not enforced; have an administrator take ownership.",
            symbol="warning",
        )
    raise AdminFileAbsent(str(path))


def _windows_folders(path: Path, *, system: bool) -> None:
    """The folders above the system file, checked before the leaf is opened (#6724 S2):
    an open through a folder link could reach another machine. Nothing beneath a folder
    that fails a check is ever opened (Q1): an account that controls it could swap it
    for a junction between this check and the open. A missing folder is an absent layer
    with no security read. A link, or a folder a non-administrator owns (squatted), is
    named once and the layer is absent: no admin policy lives there, and one user never
    fails another closed. An administrator's folder another account may empty or
    re-permission refuses the layer, without opening the file.
    """
    if not system:
        _refuse_linked_folders(path)
        return
    from . import admin_windows

    failure = admin_windows.directory_chain_problem(path)
    if failure is None:
        return
    folder, problem = failure
    if problem == admin_windows.MISSING_PROBLEM:
        raise AdminFileAbsent(str(path))
    if problem == admin_windows.LINK_PROBLEM or admin_windows.not_admin_owned(problem):
        _name_untrusted_folder(folder, problem)
        raise AdminFileAbsent(str(path))
    # An incomplete no-link scan (P1) or an admin folder others control: refuse unopened.
    raise AdminPolicyRefused(f"{path}: folder {folder} {problem}")


def _refuse_linked_folders(path: Path) -> None:
    """A file named on purpose (the seam) must exist, so a folder link above it refuses
    the layer the way absence does, before the leaf opens and with nothing below the link
    opened (#6724 S2, QL's required rule). Cost: one lstat per ancestor."""
    from . import admin_windows

    for folder in [*reversed(path.parents)]:
        try:
            info = os.lstat(folder)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise AdminPolicyRefused(
                f"{folder} cannot be inspected ({exc.strerror or exc})"
            ) from exc
        if admin_windows.is_link(info):
            raise AdminPolicyRefused(f"{path}: folder {folder} {admin_windows.LINK_PROBLEM}")


def _ignore_unopenable(path: Path) -> None:
    """A system file this account cannot open, in a folder where users may create files,
    may be a user's plant with a private access list (#6724 N3): named once, absent,
    never a refusal that fails every other user closed. In an admin-only folder, and
    for a file named on purpose, the denied open still refuses."""
    if str(path) not in _UNTRUSTED_FOLDERS_NAMED:
        _UNTRUSTED_FOLDERS_NAMED.add(str(path))
        from apm_cli.utils.console import _rich_warning
        from apm_cli.utils.diagnostics import printable_ascii_text

        _rich_warning(
            f"Ignored admin policy {printable_ascii_text(str(path))}: it cannot be "
            "opened, and users may create files in its folder; an administrator must "
            "make the folder admin-only.",
            symbol="warning",
        )
    raise AdminFileAbsent(str(path))


def _name_untrusted_folder(folder: Path, problem: str) -> None:
    """One [!] per process for a folder no admin policy can live in."""
    if str(folder) in _UNTRUSTED_FOLDERS_NAMED:
        return
    _UNTRUSTED_FOLDERS_NAMED.add(str(folder))
    from apm_cli.utils.console import _rich_warning
    from apm_cli.utils.diagnostics import printable_ascii_text

    from . import admin_windows

    why = (
        "it is owned by a non-admin account, so the admin policy layer was skipped"
        if admin_windows.not_admin_owned(problem)
        else "so the admin policy layer was skipped"
    )
    _rich_warning(
        f"{printable_ascii_text(str(folder))} is not admin-controlled ({problem}); {why}; "
        "ask an administrator to remove or re-own it",
        symbol="warning",
    )


def read_trusted(path: Path, *, system: bool) -> bytes:
    """:func:`_read_trusted`, with every other OS failure (an EIO from ``fstat`` or
    ``read``) refused, never left to discovery's warn-default route (#6724 T3)."""
    return read_trusted_file(path, system=system)[0]


def read_trusted_file(path: Path, *, system: bool) -> tuple[bytes, tuple[int, int]]:
    """:func:`read_trusted`, with the ``(st_dev, st_ino)`` identity of the file read."""
    try:
        return _read_trusted(path, system=system)
    except (AdminFileAbsent, AdminPolicyRefused):
        raise
    except OSError as exc:
        raise AdminPolicyRefused(f"{path} cannot be read ({exc.strerror or exc})") from exc
    except ValueError as exc:  # an embedded NUL: never a path the OS can open
        raise AdminPolicyRefused(f"{path!r} is not a valid path ({exc})") from exc


def _read_trusted(path: Path, *, system: bool) -> tuple[bytes, tuple[int, int]]:
    """The bytes of one admin-chain file, read once from a descriptor that was
    checked: no link at any component, every directory and the file owned by an
    administrator and writable by no one else, a regular file. Raises
    :class:`AdminFileAbsent` only for ENOENT; any other failure refuses.

    A parent link (``/var`` -> ``/private/var`` on macOS) is followed only after the
    directory holding it passed the check, so neither the link nor its target can be
    changed by anyone but an administrator.
    """
    if os.name == "nt":
        path = Path(os.path.abspath(path))  # Win32 resolves '..' lexically, as abspath does
        from . import admin_windows

        _windows_folders(path, system=system)
        try:
            # Never through a reparse point, checked on the handle, not the path (R8).
            descriptor = admin_windows.open_no_reparse(path)
        except OSError as exc:
            import errno

            owner = getattr(exc, "owner", None)
            if (
                system
                and exc.errno == errno.ELOOP
                and owner
                and not admin_windows.is_admin_sid(owner)
            ):
                # T2: a link a non-administrator planted is theirs, like a file (S4).
                _ignore_user_owned(path, owner)
            if system and exc.errno == errno.EACCES:
                creatable = admin_windows.users_may_create_in(path.parent)
                if creatable:
                    _ignore_unopenable(path)
                if creatable is None:
                    # P2: fail closed, naming the folder whose ACL an admin must fix.
                    raise AdminPolicyRefused(
                        f"{path} cannot be opened, and the create rights on its folder "
                        f"{path.parent} could not be resolved (a deny or unreadable entry); "
                        "an administrator must fix that folder's access list"
                    ) from exc
            raise _open_failure(exc, path) from exc
        try:
            _windows_trusted(descriptor, path, system=system)
            info = os.fstat(descriptor)
            with os.fdopen(descriptor, "rb", closefd=False) as handle:
                return handle.read(), (info.st_dev, info.st_ino)
        finally:
            os.close(descriptor)
    # Absolute but never collapsed: the walk resolves each '..' from the real directory
    # it reached, as the OS does, so 'alias/../x' never reads a lexical sibling (#6734).
    path = path if path.is_absolute() else Path(os.getcwd()) / path
    try:
        # POSIX fast path (Windows checks squattable folders first): an absent file
        # costs one lstat and no open (lstat, so a dangling link is never absent). A
        # file created after it is the same as one read a moment earlier.
        os.lstat(path)
    except FileNotFoundError as exc:
        raise AdminFileAbsent(str(path)) from exc
    except OSError:
        pass  # EACCES, ENOTDIR, ELOOP and the rest: the walk names the refusal
    owners = _owners(system)
    try:
        directory, parent = _open_trusted_parent(path.parent, owners)
    except AdminPolicyRefused:
        # Under any chain, a file root does not own is no admin policy: absent, named.
        try:
            info = os.lstat(path)
        except OSError:
            info = None
        if info is not None:
            _ignore_if_user_owned(path, info, system)
        raise
    shown = parent / path.name
    try:
        try:
            descriptor = os.open(path.name, _FILE_FLAGS, dir_fd=directory)
        except OSError as exc:
            raise _open_failure(exc, shown) from exc
    finally:
        os.close(directory)
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise AdminPolicyRefused(f"{shown} is not a regular file")
        _ignore_if_user_owned(shown, info, system)
        _refuse_untrusted(handle.fileno(), str(shown), owners, info)
        return handle.read(), (info.st_dev, info.st_ino)


def _ignore_if_user_owned(path: Path, info: os.stat_result, system: bool) -> None:
    """The owner rule on POSIX: a system admin file root does not own is ignored, named."""
    if system and stat.S_ISREG(info.st_mode) and info.st_uid != 0:
        import pwd

        try:
            owner = pwd.getpwuid(info.st_uid).pw_name
        except KeyError:
            owner = f"uid {info.st_uid}"
        _ignore_user_owned(path, owner)


@dataclass(frozen=True)
class _AdminRead:
    """One admin layer read through :func:`read_trusted`, or why it was refused."""

    layer: AdminPolicyFile | None
    raw: bytes | None
    refused: AdminPolicyRefused | None


def _always(_result: object) -> bool:
    return True


@memoized_per_invocation("admin-layers", keep=_always)
def _read_layers() -> tuple[_AdminRead, ...]:
    """Each admin layer on its own: a refused seam never hides the system file. Read
    once per invocation (#6724 R10): every reader sees the same checked bytes."""
    notice = seam_notice()
    if notice is not None:
        from apm_cli.utils.console import _rich_warning

        # The one [!] per invocation (this read is memoized), on stderr (#6724 T6).
        _rich_warning(notice, symbol="warning", err=True)
    return _layers_snapshot()


def _layers_snapshot() -> tuple[_AdminRead, ...]:
    """The admin layers read now, silently: :func:`_read_layers` without its notice."""
    reads = []
    try:
        candidates = _candidates()
    except AdminPolicyRefused as exc:  # the machine path is unknown: refused, never guessed
        return (_AdminRead(None, None, _labelled(exc, ADMIN_FILE_LABEL)),)
    for path, label, system in candidates:
        try:
            raw = read_trusted(path, system=system)
            import yaml  # only a layer file read pays the parser (#7116)

            document = _parse(path, raw, yaml)
        except AdminFileAbsent:
            if system:
                continue
            # A file named on purpose must exist; the system path is optional.
            from apm_cli.utils.diagnostics import printable_ascii_text

            shown = printable_ascii_text(str(path))
            refused = AdminPolicyRefused(f"{SEAM_ENV} names {shown}, which does not exist")
            reads.append(_AdminRead(None, None, _labelled(refused, label)))
            continue
        except AdminPolicyRefused as exc:
            reads.append(_AdminRead(None, None, _labelled(exc, label)))
            continue
        required = isinstance(document, dict) and document.get(_REQUIRED_KEY) is True
        reads.append(_AdminRead(AdminPolicyFile(path, label, required, system), raw, None))
    return tuple(reads)


def _fetch_result(**fields: Any) -> PolicyFetchResult:
    """A discovery result; its module (YAML, the policy schema) loads only when a layer
    needs one, so a run with no admin file never imports it (#7116)."""
    from .discovery_support import PolicyFetchResult

    return PolicyFetchResult(**fields)


def _labelled(exc: AdminPolicyRefused, label: str) -> AdminPolicyRefused:
    return AdminPolicyRefused(str(exc), label=refused_label(label), remedy=exc.remedy)


def _parse(path: Path, raw: bytes, yaml) -> object:
    from apm_cli.utils.yaml_io import load_yaml_str

    try:
        document = load_yaml_str(raw.decode("utf-8")) or {}
    except (ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        raise AdminPolicyRefused(f"{path} cannot be parsed ({exc})") from exc
    if isinstance(document, dict) and not isinstance(document.get(_REQUIRED_KEY, False), bool):
        # "true", 1 or "yes" is a malformed admin setting, never an optional file (T4).
        raise AdminPolicyRefused(f"{path}: {_REQUIRED_KEY} must be true or false")
    _refuse_host_qualified_extends(path, document)
    return document


def admin_policy_files() -> list[AdminPolicyFile]:
    """Every admin layer that applies; raises :class:`AdminPolicyRefused` for an untrusted one."""
    reads = _read_layers()
    refused = next((read.refused for read in reads if read.refused is not None), None)
    if refused is not None:
        raise refused
    return [read.layer for read in reads if read.layer is not None]


def _local_extends_path(ref: str) -> bool:
    """A plain local file path: absolute, or ``./`` / ``../`` relative to the admin file.

    Never ``~`` (another account's home), a UNC share, a ``\\\\?\\`` or ``\\\\.\\``
    device path, a drive-relative ``C:x`` path or shorthand (#6724 review L2).
    """
    # Either separator spells a UNC root: ``/\\server`` and ``\\/server`` too (R1).
    spelled = ref.replace("\\", "/")
    if spelled.startswith(("./", "../")):
        return True
    if spelled.startswith(("~", "//")) or (
        len(ref) > 1 and ref[1] == ":" and ref[2:3] not in ("\\", "/")
    ):
        return False
    return Path(ref).is_absolute()


def _refuse_host_qualified_extends(path: Path, document: object) -> None:
    """The admin file is a local leaf (req-pl-004): any ``extends:`` that is not a local
    file path (a URL, a host-qualified ref, ``owner/repo`` or ``org`` shorthand) is
    refused at parse, before any fetch; administrators distribute the full policy."""
    extends = document.get("extends") if isinstance(document, dict) else None
    if not isinstance(extends, str):
        return
    from apm_cli.utils.diagnostics import printable_ascii_text

    from .discovery import _validate_extends_host
    from .inheritance import PolicyInheritanceError

    if _local_extends_path(extends):
        return  # ./defaults/base.yml is a path, never a host '.' (T5)
    try:
        _validate_extends_host(None, extends)
    except PolicyInheritanceError as exc:
        raise AdminPolicyRefused(f"{path}: {exc}") from exc
    raise AdminPolicyRefused(
        f"{path}: Policy extends: cross-host reference rejected "
        f"(leaf: local admin file, extends: {printable_ascii_text(extends)}); "
        "an admin policy file may extend only a local file"
    )


def admin_layer_applies() -> bool:
    """Whether any admin layer loaded or was refused this invocation (#6724 T3): a
    command whose own policy gate does not run (no dependencies) must still route it."""
    return any(read.layer is not None or read.refused is not None for read in _read_layers())


def required_admin_file() -> AdminPolicyFile | None:
    """The first admin layer that sets ``required: true``. A refused layer counts as
    required (it cannot be shown not to be), and a refused seam never hides a
    required system file, which comes first."""
    for read in _read_layers():
        if read.refused is not None:
            label = read.refused.label or ADMIN_FILE_LABEL
            refused, remedy = str(read.refused), read.refused.remedy
            return AdminPolicyFile(Path(), label, True, False, refused=refused, remedy=remedy)
        if read.layer is not None and read.layer.required:
            return read.layer
    return None


def bypass_refusal(*, no_policy: bool, disabled_by_env: bool) -> str | None:
    """The one refusal line when a policy bypass meets a required admin file."""
    if not (no_policy or disabled_by_env):
        return None
    layer = required_admin_file()
    if layer is None:
        return None
    bypass = "--no-policy" if no_policy else "APM_POLICY_DISABLE=1"
    if layer.refused is not None:  # it cannot be shown optional: name the real failure
        return (
            f"{bypass} is refused: {admin_failure_line(layer.label, layer.refused, layer.remedy)}"
        )
    return (
        f"{bypass} is refused: {layer.label} sets required: true. "
        "Only an administrator can change or remove that file."
    )


def refuse_disabled_under_required_admin(*, no_policy: bool) -> str | None:
    """The one refusal line when ``--no-policy`` or ``APM_POLICY_DISABLE=1`` meets an
    admin policy file that sets ``required: true`` (#3703 slice 2), or ``None``.

    The only caller of the admin layer's refusal: every command and the install
    policy gate ask here, so no bypass route skips it (#6724 review, QL ruling 4).
    """
    from .discovery import policy_disabled_by_env

    requested = policy_disabled_by_env(requested=True)
    if not (no_policy or requested):
        return None
    return bypass_refusal(no_policy=no_policy, disabled_by_env=requested)


def admin_layer_for(
    project_root: Path, *, no_cache: bool, cache_only: bool, rows: list | None = None
) -> tuple[PolicyFetchResult | None, PolicyFetchResult | None]:
    """The admin layer for discovery, or the always-blocking failure that names a
    refused ``APM_POLICY_DISABLE=1`` (a refused switch never resolves silently)."""
    refusal = refuse_disabled_under_required_admin(no_policy=False)
    if refusal is not None:
        from .selected_source import selected_source_failure

        refused = _fetch_result(error=refusal, outcome="cache_miss_fetch_fail")
        return None, selected_source_failure(refused, "", label=ADMIN_FILE_LABEL)
    return discover_admin_layer(project_root, no_cache=no_cache, cache_only=cache_only, rows=rows)


def with_admin_layer(discover):
    """Discovery's chain entry, composed beneath the admin layer (#3703 slice 2): a
    refused ``APM_POLICY_DISABLE=1`` or an admin failure blocks first; every policy
    *discover* resolves then only tightens the admin layer."""
    import functools

    @functools.wraps(discover)
    def composed(project_root: Path, *, user_scope: bool = False, **options) -> PolicyFetchResult:
        from .discovery import policy_disabled_by_env

        if policy_disabled_by_env():
            return discover(project_root, **options)
        flags = {key: bool(options.get(key)) for key in ("no_cache", "cache_only")}
        rows: list[dict[str, str]] = []
        admin, failure = admin_layer_for(project_root, **flags, rows=rows)
        if failure is not None:
            return _with_layers(failure, rows)
        if admin is None:
            below = discover(project_root, **options)
            return _with_layers(below, _below_row(rows, below, options, user_scope))
        from .outcome_routing import POLICY_DISCOVERY_ERRORS, discovery_failure_result

        try:
            below = discover(project_root, **options)
        except POLICY_DISCOVERY_ERRORS as exc:
            # A failing lower layer never discards a loaded admin layer (#6724 review):
            # it routes, and the admin restrictions still apply or the command blocks.
            below = discovery_failure_result(exc)
        override = options.get("policy_override")
        if below.policy is None and override and _override_is_required(override, project_root):
            from .discovery_support import _redact_policy_ref
            from .selected_source import selected_source_failure

            # An explicit --policy that cannot load stays a blocking component: the
            # admin layer never stands in for the source the caller named (#6724 S3).
            # ``org`` is discovery, not a named source, unless it replaces a selection
            # (the owner's rule, N4): there the admin layer still stands.
            return _with_layers(
                # Named as the flag it is, never as an APM_POLICY_SOURCE selection (#7586).
                selected_source_failure(
                    below, override, label=f"--policy {_redact_policy_ref(override)}"
                ),
                _below_row(rows, below, options, user_scope),
            )
        return _with_layers(
            compose_admin_layer(project_root, admin, below),
            _below_row(rows, below, options, user_scope),
        )

    return composed


def _below_row(
    rows: list[dict[str, str]], below: PolicyFetchResult, options: dict, user_scope: bool
) -> list[dict[str, str]]:
    """*rows* plus the layer beneath the admin file, named as ``apm policy status`` shows it."""
    override = options.get("policy_override")
    if override:
        rows.append(layer_row(below.source or override, below, "--policy"))
    elif not user_scope:
        rows.append(layer_row(below.source or "none", below, "project discovery"))
    elif below.outcome != "absent" or below.explicit:
        # A configured key that fails to load is still the layer, shown with its failure.
        rows.append(layer_row(below.source or "none", below, "user key"))
    return rows


def layer_row(source: str, result: PolicyFetchResult, name: str | None = None) -> dict[str, str]:
    """One ``apm policy status`` layer: its name, its source, and whether it loaded (slice 3).

    An admin file is the ``admin`` layer; the seam file is ``test seam``, never admin.
    """
    from .outcome_routing import layer_state

    if name is None:
        name = "test seam" if source.startswith("test seam:") else "admin"
    return {"layer": name, "source": source, "state": layer_state(result)}


def _with_layers(result: PolicyFetchResult, rows: list[dict[str, str]]) -> PolicyFetchResult:
    """*result* carrying *rows*; a duck-typed result without the field is returned as is."""
    import contextlib

    with contextlib.suppress(AttributeError):
        result.layers = tuple(rows)
    return result


def _override_is_required(override: str, project_root: Path) -> bool:
    from .explicit_source import audit_policy_is_required

    return audit_policy_is_required(override, Path(project_root))


def discover_admin_layer(
    project_root: Path, *, no_cache: bool, cache_only: bool, rows: list | None = None
) -> tuple[PolicyFetchResult | None, PolicyFetchResult | None]:
    """The admin layer (#3703 slice 2): ``(policy, None)``, ``(None, failure)`` or ``(None, None)``.

    An untrusted, unparsable, schema-invalid or incompletely chained admin file
    fails closed, required or not. The chain is parsed as text from the bytes
    :func:`read_trusted` returned, never re-read and never taken as a path.
    *rows* collects one ``apm policy status`` row per admin file (slice 3).
    """
    from .selected_source import is_usable, selected_source_failure

    rows = [] if rows is None else rows

    del project_root, no_cache, cache_only  # a local leaf: no discovery, no cache
    _ENFORCED.append(admin_identity())  # the same snapshot the layer is built from
    composed: PolicyFetchResult | None = None
    for read in _read_layers():
        if read.refused is not None:
            failed = _fetch_result(error=str(read.refused), outcome="cache_miss_fetch_fail")
            label = read.refused.label or ADMIN_FILE_LABEL
            rows.append(layer_row(label, failed))
            return None, selected_source_failure(failed, "", label=label)
        layer = read.layer
        try:
            result = _admin_chain(layer, read.raw)
        except AdminPolicyRefused as exc:
            failed = _fetch_result(error=str(exc), outcome="cache_miss_fetch_fail")
            rows.append(layer_row(layer.label, failed))
            return None, selected_source_failure(failed, "", label=refused_label(layer.label))
        rows.append(layer_row(layer.label, result))
        if not is_usable(result) or result.policy is None:
            # Schema-invalid or an incomplete chain refuses like a YAML error,
            # required or not: an admin file is never silently dropped (#6724 M1).
            return None, selected_source_failure(result, "", label=layer.label)
        composed = result if composed is None else _merge_admin(composed, result)
    return composed, None


def _resolve_local_extends(referrer: Path, ref: str) -> Path:
    """A local ``extends:`` resolves against the referring file's folder, never the CWD."""
    target = Path(ref).expanduser()
    return target if target.is_absolute() else referrer.parent / target


class _ChainStop(Exception):
    """The chain cannot be completed; *result* is the unusable outcome to route."""

    def __init__(self, result: PolicyFetchResult) -> None:
        super().__init__(result.error)
        self.result = result


def _walk_chain(layer: AdminPolicyFile, raw: bytes):
    """Yield ``(path, raw, policy, warnings)`` from the admin leaf to its root: each
    file read through :func:`read_trusted`, each ``extends:`` refused at any depth
    when it is not a local file. Raises :class:`_ChainStop` or
    :class:`AdminPolicyRefused`."""
    import yaml

    from .inheritance import MAX_CHAIN_DEPTH
    from .parser import PolicyValidationError, load_policy_text

    # Keyed on the identity of each file the trusted walk read, never on a lexical
    # path: 'alias/../x' is the file the OS opens (#6734). A loop back to the leaf is
    # caught one hop later, when the file after it repeats.
    path, visited = layer.path, set()
    while True:
        try:
            policy, warnings = load_policy_text(raw.decode("utf-8"))
        except (UnicodeDecodeError, PolicyValidationError) as exc:
            error = f"Invalid policy file {path}: {exc}"
            raise _ChainStop(_fetch_result(error=error, outcome="malformed")) from exc
        yield path, raw, policy, warnings
        if not policy.extends:
            return
        _parse(path, raw, yaml)  # the local-only rule, at every depth
        target = _resolve_local_extends(path, policy.extends)
        loop = f"Policy chain from {layer.path} loops or exceeds {MAX_CHAIN_DEPTH} levels"
        if len(visited) + 1 >= MAX_CHAIN_DEPTH:
            raise _ChainStop(_fetch_result(error=loop, outcome="incomplete_chain"))
        try:
            raw, identity = read_trusted_file(target, system=layer.system)
        except AdminFileAbsent as exc:
            error = f"Policy chain incomplete: {target} does not exist"
            raise _ChainStop(_fetch_result(error=error, outcome="incomplete_chain")) from exc
        if identity in visited:
            raise _ChainStop(_fetch_result(error=loop, outcome="incomplete_chain"))
        visited.add(identity)
        path = target


@dataclass(frozen=True)
class _Chain:
    """One admin layer's chain, walked once: its files (leaf first), or why it stopped."""

    files: tuple
    stop: PolicyFetchResult | None = None
    refused: AdminPolicyRefused | None = None


@memoized_per_invocation("admin-chain", keep=_always)
def _chain_of(layer: AdminPolicyFile, raw: bytes) -> _Chain:
    """The chain snapshot both the policy and :func:`admin_identity` derive from, so
    the identity names exactly the bytes the policy was built from (#6724 L1)."""
    files = []
    try:
        for path, content, policy, warnings in _walk_chain(layer, raw):
            files.append((path, content, policy, tuple(warnings)))
    except _ChainStop as stop:
        return _Chain(tuple(files), stop=stop.result)
    except AdminPolicyRefused as exc:
        return _Chain(tuple(files), refused=exc)
    return _Chain(tuple(files))


def _admin_chain(layer: AdminPolicyFile, raw: bytes) -> PolicyFetchResult:
    """The admin leaf and its local ancestors, merged root first (tighten-only)."""
    from .discovery_support import merged_outcome
    from .inheritance import resolve_policy_chain

    chain = _chain_of(layer, raw)
    if chain.refused is not None:
        raise chain.refused
    if chain.stop is not None:
        return chain.stop
    policies = [policy for _path, _raw, policy, _found in chain.files]
    warnings = [line for *_rest, found in chain.files for line in found]
    merged = resolve_policy_chain(list(reversed(policies)))
    return _fetch_result(
        policy=merged,
        source=layer.label,
        outcome=merged_outcome(merged, ()),
        warnings=warnings,
    )


#: The identity each admin-layer discovery of this run enforced (#6724 T1): the
#: verdict writer, which runs after the invocation scope closes, records only
#: against these bytes. Cleared by the verdict recorder at each run's entry.
_ENFORCED: list[tuple[str, ...]] = []


def enforced_admin_identity() -> tuple[str, ...] | None:
    """The admin identity this run's discovery enforced, or ``None`` if it read none."""
    return _ENFORCED[-1] if _ENFORCED else None


def forget_enforced_admin_identity() -> None:
    _ENFORCED.clear()


def admin_governed_directories() -> tuple[str, ...]:
    """Every ``unmanaged_files.directories`` entry of the admin layers' chains (T2)."""
    return _governed_of(_read_layers(), _chain_of)


def _governed_of(reads, chain_of) -> tuple[str, ...]:
    found: list[str] = []
    for read in reads:
        if read.layer is None:
            continue
        for _path, _raw, policy, _warnings in chain_of(read.layer, read.raw).files:
            found.extend(str(d) for d in (policy.unmanaged_files.directories or ()))
    return tuple(found)


def admin_record_inputs() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(admin_identity(), admin_governed_directories())`` for the verdict recorder,
    from ONE silent snapshot (#6724 U2): replay and settlement run outside the
    invocation scope, where nothing is memoized, so reading through the public pair
    re-read each chain and printed the seam notice per call. The command's own read
    prints the one notice. Cost: one read of each layer and chain file per call."""
    chains: dict[int, _Chain] = {}

    def chain_of(layer: AdminPolicyFile, raw: bytes) -> _Chain:
        # Membership first: a setdefault default is built even on a hit (FLikj).
        if id(layer) not in chains:
            chains[id(layer)] = _chain_of.__wrapped__(layer, raw)
        return chains[id(layer)]

    reads = _layers_snapshot()
    return _identity_of(reads, chain_of), _governed_of(reads, chain_of)


def admin_identity() -> tuple[str, ...]:
    """What the admin layers are made of: each chain file's path and the sha256 of the
    bytes read through :func:`read_trusted`, or a refused layer's refusal. Any edit an
    administrator makes to any file in a chain changes it (#6724 thread 10)."""
    return _identity_of(_read_layers(), _chain_of)


def _identity_of(reads, chain_of) -> tuple[str, ...]:
    import hashlib

    identity = []
    for read in reads:
        if read.refused is not None:
            identity.append(f"refused {read.refused.label}: {read.refused}")
            continue
        chain = chain_of(read.layer, read.raw)
        for path, raw, _policy, _warnings in chain.files:
            identity.append(f"{path} {hashlib.sha256(raw).hexdigest()}")
        unusable = chain.refused or (chain.stop.error if chain.stop is not None else None)
        if unusable is not None:
            identity.append(f"unusable {read.layer.label}: {unusable}")
    return tuple(identity)


def _admin_unmanaged_floor(admin, lower, merged):
    """Composing with the admin layer never relaxes an ``unmanaged_files`` rule (#6734).

    The generic merge unions ``exclude`` and lets one layer's ``directories``
    replace another's "every default root", which both relax a rule. Most
    restrictive wins in both directions: every layer that governs unmanaged files
    (``warn`` or ``deny``) keeps its coverage. A merged exclusion survives only
    when each governing layer excludes it (an omitted ``exclude`` excludes
    nothing), and a governing layer with no directories keeps every default root,
    with the other layer's directories added on top.
    """
    from dataclasses import replace

    governing = [
        rule
        for rule in (
            getattr(admin, "unmanaged_files", None),
            getattr(lower, "unmanaged_files", None),
        )
        if rule is not None and rule.action in ("warn", "deny")
    ]
    if merged is None or not governing:
        return merged
    floor = merged.unmanaged_files
    if floor.exclude:
        kept = [g for g in floor.exclude if all(g in (rule.exclude or ()) for rule in governing)]
        floor = replace(floor, exclude=tuple(kept))
    if floor.directories and any(not rule.directories for rule in governing):
        from apm_cli.integration.targets import default_governance_dirs

        roots = dict.fromkeys([*default_governance_dirs(), *floor.directories])
        floor = replace(floor, directories=tuple(roots))
    from .attribution import with_floors

    return replace(merged, unmanaged_files=with_floors(floor, merged.unmanaged_files.floors))


def _merge_admin(parent: PolicyFetchResult, child: PolicyFetchResult) -> PolicyFetchResult:
    from dataclasses import replace

    from .discovery_support import merged_outcome
    from .inheritance import merge_policies

    merged = _admin_unmanaged_floor(
        parent.policy, child.policy, merge_policies(parent.policy, child.policy)
    )
    # Both layers' sources, in merge order; the child's attribution evidence does not
    # cover the admin rules, so it is cleared, as explicit composition does (#6724 M3).
    chain = [
        *(parent.chain_sources or [parent.source]),
        *(child.chain_sources or ([child.source] if child.source else [])),
    ]
    return replace(
        child,
        policy=merged,
        warnings=[*parent.warnings, *child.warnings],
        source=f"{parent.source} + {child.source}",
        outcome=merged_outcome(merged, (parent.outcome, child.outcome)),
        chain_sources=chain,
        rule_origins=None,
        unavailable_sources=[*parent.unavailable_sources, *child.unavailable_sources],
    )


def compose_admin_layer(
    project_root: Path, admin: PolicyFetchResult | None, result: PolicyFetchResult
) -> PolicyFetchResult:
    """Every other policy composes on top of the admin layer: it only tightens it."""
    if admin is None:
        return result
    if result.policy is None:
        from .outcome_routing import classify_project_policy

        # A blocking lower layer still blocks; a missing one leaves the admin layer.
        if classify_project_policy(project_root, fetch_result=result).blocks:
            return result
        from dataclasses import replace

        from .explicit_source import _as_unavailable
        from .outcome_routing import POLICY_NOT_PUBLISHED_OUTCOMES

        if result.outcome in POLICY_NOT_PUBLISHED_OUTCOMES or not (result.outcome or result.error):
            return admin
        # A lower source that failed without blocking is kept, so the command still
        # warns that its restrictions were not loaded (#6724 M2), as explicit does.
        failed = _as_unavailable(result, "org policy discovery")
        return replace(
            admin,
            warnings=[*admin.warnings, *result.warnings],
            unavailable_sources=[*admin.unavailable_sources, *result.unavailable_sources, failed],
        )
    return _merge_admin(admin, result)
