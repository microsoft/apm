"""macOS extended ACLs on an admin policy file or folder (#6724 S1).

A root-owned ``0644`` file can still let a standard user write, delete or
re-permission it through an extended ACL, which the mode bits never show. The
trusted reader asks this module about every descriptor it checks: an ALLOW
entry refuses (an administrator removes it with ``chmod -N``) unless it names a
principal the walk already trusts (root, or an administrator group); DENY
entries only take rights away. No extended ACL (``ENOENT``) and a volume without ACL
support (``ENOTSUP`` / ``EOPNOTSUPP``) mean none; the entry walk ends only on
Darwin's ``EINVAL``; any other failure refuses.
"""

from __future__ import annotations

import ctypes
import errno

from ._mac_acl_calls import libc as _libc

_ACL_TYPE_EXTENDED = 0x00000100
_ACL_FIRST_ENTRY = 0
_ACL_NEXT_ENTRY = -1
_ACL_EXTENDED_ALLOW = 1
_ID_TYPE_UID, _ID_TYPE_GID = 0, 1
_NO_ACL = {errno.ENOENT, getattr(errno, "ENOTSUP", -1), getattr(errno, "EOPNOTSUPP", -1)}


def extended_acl_problem(fd: int, uids: frozenset[int], gids: frozenset[int]) -> str | None:
    """Why the open file or folder *fd* is not admin-only by its extended ACL, or ``None``.

    An ALLOW entry for a uid in *uids* or a gid in *gids* (the trust set the caller's
    owner check uses) grants nothing beyond what that principal already has.
    Cost: one ``acl_get_fd_np`` per descriptor (the calls are bound once per process);
    with an ACL, a few calls per entry.
    """
    try:
        libc = _libc()
    except (AttributeError, OSError) as exc:
        return f"cannot have its access control list checked ({exc})"
    acl = libc.acl_get_fd_np(fd, _ACL_TYPE_EXTENDED)
    if not acl:
        code = ctypes.get_errno()
        if code in _NO_ACL:
            return None
        return f"cannot have its access control list checked ({_name(code)})"
    try:
        entry = ctypes.c_void_p()
        tag = ctypes.c_int()
        which = _ACL_FIRST_ENTRY
        while True:
            if libc.acl_get_entry(acl, which, ctypes.pointer(entry)) != 0:
                code = ctypes.get_errno()
                if code == errno.EINVAL:  # Darwin's documented end of the entries
                    return None
                return f"cannot have its access control list checked ({_name(code)})"
            which = _ACL_NEXT_ENTRY
            if libc.acl_get_tag_type(entry, ctypes.pointer(tag)) != 0:
                return "has an access control entry that cannot be checked"
            if tag.value != _ACL_EXTENDED_ALLOW:
                continue
            principal = _principal(libc, entry)
            if principal is None:
                return "has an access control entry that cannot be checked"
            kind, ident = principal
            if (kind == _ID_TYPE_UID and ident in uids) or (kind == _ID_TYPE_GID and ident in gids):
                continue
            return (
                "has an extended access control list that grants access to a "
                "non-administrator; an administrator must remove it (chmod -N)"
            )
    finally:
        libc.acl_free(acl)


def _name(code: int) -> str:
    return str(errno.errorcode.get(code, code))


def _principal(libc, entry) -> tuple[int, int] | None:
    """``(id type, uid or gid)`` an entry names, or ``None`` when it cannot be read."""
    qualifier = libc.acl_get_qualifier(entry)
    if not qualifier:
        return None
    try:
        ident, kind = ctypes.c_uint32(), ctypes.c_int()
        if libc.mbr_uuid_to_id(qualifier, ctypes.pointer(ident), ctypes.pointer(kind)) != 0:
            return None
        return kind.value, ident.value
    finally:
        libc.acl_free(qualifier)
