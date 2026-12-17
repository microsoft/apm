"""Where the Windows admin policy file lives, and whether only an administrator can change it.

The machine path comes from the ProgramData known folder, never from the
``PROGRAMDATA`` variable a user controls. A file is trusted when its owner is
SYSTEM, Administrators or TrustedInstaller (or the current user, for the test
seam) and no other account is allowed to write, delete or re-permission it. Any
security query that fails, or any access entry this check cannot read, refuses
the file (#3703 slice 2, #6724 review).
"""

from __future__ import annotations

import stat
from pathlib import Path
from typing import NamedTuple

from ._win_security import (
    current_user_sid,
    known_program_data,
    open_no_reparse,  # noqa: F401  -- the OS leaf open admin_source reads through
    security_of_fd,
    security_of_path,
)

_ADMIN_SIDS = frozenset(
    {
        "S-1-5-18",  # SYSTEM
        "S-1-5-32-544",  # BUILTIN\Administrators
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",  # TrustedInstaller
    }
)
# Write data, append, delete, change permissions, take ownership, generic write/all.
_CHANGE_RIGHTS = 0x2 | 0x4 | 0x10000 | 0x40000 | 0x80000 | 0x40000000 | 0x10000000
# On a folder: delete it, delete what is in it, change permissions, take ownership.
_EMPTY_RIGHTS = 0x10000 | 0x40 | 0x40000 | 0x80000 | 0x10000000


def is_admin_sid(sid: str | None) -> bool:
    """The one administrator test (#6724 Q2): SYSTEM, Administrators, TrustedInstaller,
    or a machine's or domain's built-in Administrator account (``S-1-5-21-*-500``),
    which owns what it creates when admin approval mode is off (a CI runner)."""
    if sid is None:
        return False
    if sid in _ADMIN_SIDS:
        return True
    parts = sid.split("-")
    return (
        len(parts) == 8
        and parts[:4] == ["S", "1", "5", "21"]
        and all(part.isdigit() for part in parts[4:])
        and parts[7] == "500"
    )


_OWNER_RIGHTS = "S-1-3-4"
_CREATOR_PLACEHOLDERS = frozenset({"S-1-3-0", "S-1-3-1"})  # CREATOR OWNER, CREATOR GROUP


def ace_principal(sid: str, owner: str | None) -> str | None:
    """The account an allow entry for *sid* grants on the object itself, or ``None``.

    OWNER RIGHTS (``S-1-3-4``) is no principal: it grants whoever owns the object, so
    it is judged as *owner*. CREATOR OWNER and CREATOR GROUP are placeholders that only
    apply, replaced by the real owner, to what is created beneath; on the object itself
    they grant nothing (``None``). Every other SID is itself (#6724 QL ruling).
    """
    if sid == _OWNER_RIGHTS:
        return owner
    if sid in _CREATOR_PLACEHOLDERS:
        return None
    return sid


#: A file or folder whose owner is not an administrator: one it controls (#6724 Q1).
NOT_ADMIN_OWNED = "is not owned by an administrator"


def not_admin_owned(problem: str) -> bool:
    return problem.startswith(NOT_ADMIN_OWNED)


class Ace(NamedTuple):
    """One access entry: ``allow``, ``deny`` or ``other`` (a type this check cannot read)."""

    kind: str
    mask: int
    sid: str | None
    inherit_only: bool


class ProgramDataUnknown(OSError):
    """The ProgramData known folder cannot be resolved; no guessed path stands in."""


def program_data_dir() -> Path:
    """The machine ProgramData folder, from the known-folder API; never the variable.

    When the API cannot answer, the location is unknown: a guessed default could miss
    a policy that lives elsewhere, so the caller refuses the machine layer (#6835).
    """
    try:
        return Path(known_program_data())
    except (AttributeError, OSError, ValueError) as exc:
        raise ProgramDataUnknown(
            f"the ProgramData known folder cannot be resolved ({exc})"
        ) from exc


def trust_problem(
    owner: str,
    aces: list[Ace] | None,
    *,
    system: bool,
    user: str | None,
    directory: bool = False,
) -> str | None:
    """Why a file (or a *directory* above it) is not admin-managed, or ``None``.

    ``aces=None`` is a missing access list: everyone may change the file. A
    directory is judged by the rights that let another account remove the file.
    """
    rights = _EMPTY_RIGHTS if directory else _CHANGE_RIGHTS
    seam_user = None if system else user

    def trusted(sid: str | None) -> bool:
        return is_admin_sid(sid) or (seam_user is not None and sid == seam_user)

    if not trusted(owner):
        return f"{NOT_ADMIN_OWNED} (owner must be SYSTEM or Administrators)"
    if aces is None:
        return "has no access control list, so anyone can change it"
    for ace in aces:
        if ace.inherit_only or ace.kind == "deny":
            continue
        if ace.kind != "allow" or ace.sid is None:
            return "has an access entry that cannot be checked"
        principal = ace_principal(ace.sid, owner)
        if principal is None:
            continue
        if ace.mask & rights and not trusted(principal):
            return f"is writable by {ace.sid}; an administrator must remove that access"
    return None


def file_verdict(fd: int, *, system: bool) -> tuple[str | None, str | None]:
    """``(owner, None)`` when a non-administrator owns the open system file *fd* (it is
    not an admin policy), else ``(None, why it is untrusted or None)``; one security read."""
    try:
        owner, aces = security_of_fd(fd)
        user = None if system else current_user_sid()
    except (AttributeError, OSError, ValueError) as exc:
        return None, f"cannot have its owner and permissions checked ({exc})"
    if system and not is_admin_sid(owner):
        return owner, None
    return None, trust_problem(owner, aces, system=system, user=user)


def trusted_file_problem(fd: int, *, system: bool) -> str | None:
    """Why the open file *fd* is not admin-managed, or ``None``; a failed query refuses."""
    try:
        owner, aces = security_of_fd(fd)
        user = None if system else current_user_sid()
    except (AttributeError, OSError, ValueError) as exc:
        return f"cannot have its owner and permissions checked ({exc})"
    return trust_problem(owner, aces, system=system, user=user)


#: Why a link (symlink or junction) in the folder chain is never followed (#6724 S2).
LINK_PROBLEM = "is a link or junction, which an admin policy folder never is"


def is_link(info) -> bool:
    """A symlink, or a Windows reparse point (a junction)."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


#: A folder on the way down does not exist: the layer is absent (#6724 N2).
MISSING_PROBLEM = "does not exist"
#: The lstat-only scan could not finish: nothing below that folder was checked for a
#: link, so the leaf is never opened (#6724 P1).
UNINSPECTED = "cannot be inspected"


def scan_incomplete(problem: str) -> bool:
    """Whether *problem* stopped the no-link scan before it reached the file's folder."""
    return problem.startswith(UNINSPECTED)


def _chain(path: Path) -> list[Path]:
    root = program_data_dir()
    folder = Path(path).parent
    try:
        below = folder.relative_to(root).parts
        return [root, *(root.joinpath(*below[: depth + 1]) for depth in range(len(below)))]
    except ValueError:
        return [*reversed(folder.parents), folder]


def directory_chain_problem(path: Path) -> tuple[Path, str] | None:
    """The first folder from the ProgramData known folder down to *path*'s folder that is
    not admin-only, with why, or ``None``.

    Top-down, each folder is decided before anything beneath it is looked up (#6724 R2):
    its ``lstat`` (missing is :data:`MISSING_PROBLEM`, a link even dangling is
    :data:`LINK_PROBLEM`, any other failure is :data:`UNINSPECTED`), then its owner and
    rights. A folder another account controls could be swapped for a junction, so no
    lookup ever goes through one. The first folder's own child is the one lookup made
    before the first folder's security read: that folder is the known folder or, for a
    file outside ProgramData, a drive root, and no non-administrator can replace either
    (a root is never a junction). So a machine without ``apm`` costs no security read
    (L4). A file outside ProgramData has each of its ancestors checked instead.
    """
    import os

    unread: list[Path] = []
    for index, directory in enumerate(_chain(path)):
        try:
            info = os.lstat(directory)
        except FileNotFoundError:
            return directory, MISSING_PROBLEM
        except OSError as exc:
            return directory, f"{UNINSPECTED} ({exc.strerror or exc})"
        if is_link(info):
            return directory, LINK_PROBLEM
        unread.append(directory)
        if index == 0:
            continue  # the known folder is read with its child, which must exist (L4)
        for folder in unread:
            problem = _folder_problem(folder)
            if problem is not None:
                return folder, problem
        unread.clear()
    for folder in unread:
        problem = _folder_problem(folder)
        if problem is not None:
            return folder, problem
    return None


def _folder_problem(directory: Path) -> str | None:
    try:
        owner, aces = security_of_path(directory)
    except (AttributeError, OSError, ValueError) as exc:
        return f"cannot have its owner and permissions checked ({exc})"
    return trust_problem(owner, aces, system=True, user=None, directory=True)


# FILE_ADD_FILE, generic write, generic all, and WRITE_DAC / WRITE_OWNER (an account
# that may rewrite or take the folder's access list can grant itself the rest).
_CREATE_RIGHTS = 0x2 | 0x40000000 | 0x10000000 | 0x40000 | 0x80000


def users_may_create_in(folder: Path) -> bool | None:
    """Whether an account other than an administrator may create a file in *folder*
    (#6724 N3); ``None`` when that cannot be resolved (a deny or an unreadable entry
    with creation rights: P2), and the caller refuses, naming the folder. A folder whose
    access list cannot be read counts as admin-only. Cost: one folder security read,
    only on a denied open."""
    try:
        owner, aces = security_of_path(folder)
    except (AttributeError, OSError, ValueError):
        return False
    if aces is None:
        return True
    # An inherit-only entry applies to the folder's children, never to the folder.
    applied = [ace for ace in aces if not ace.inherit_only and ace.mask & _CREATE_RIGHTS]
    if any(ace.kind != "allow" for ace in applied):
        # A deny (or an entry this check cannot read) makes a grant uncertain: unresolved,
        # so a denied open refuses, never reads absent (#6724 P2).
        return None
    for ace in applied:
        if ace.sid is None:
            return True
        principal = ace_principal(ace.sid, owner)
        if principal is not None and not is_admin_sid(principal):
            return True
    return False
