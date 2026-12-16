"""macOS extended ACLs on an admin policy file or folder (#6724 S1).

A root-owned ``0644`` file can still let a standard user write, delete or
re-permission it through an extended ACL, which the mode bits never show. The
trusted reader asks this module about every descriptor it checks: an ALLOW
entry refuses (an administrator removes it with ``chmod -N``); DENY entries
only take rights away. No extended ACL (``ENOENT``) and a volume without ACL
support (``ENOTSUP`` / ``EOPNOTSUPP``) mean none; any other failure refuses.
"""

from __future__ import annotations

import ctypes
import errno

_ACL_TYPE_EXTENDED = 0x00000100
_ACL_FIRST_ENTRY = 0
_ACL_NEXT_ENTRY = -1
_ACL_EXTENDED_ALLOW = 1
_NO_ACL = {errno.ENOENT, getattr(errno, "ENOTSUP", -1), getattr(errno, "EOPNOTSUPP", -1)}


def _libc():
    """The C library's ACL calls; a test seam (only the OS calls are replaced)."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
    libc.acl_get_fd_np.restype = ctypes.c_void_p
    libc.acl_get_entry.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
    libc.acl_get_entry.restype = ctypes.c_int
    libc.acl_get_tag_type.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    libc.acl_get_tag_type.restype = ctypes.c_int
    libc.acl_free.argtypes = [ctypes.c_void_p]
    libc.acl_free.restype = ctypes.c_int
    return libc


def extended_acl_problem(fd: int) -> str | None:
    """Why the open file or folder *fd* is not admin-only by its extended ACL, or ``None``.

    Cost: one ``acl_get_fd_np`` per descriptor; with an ACL, one call per entry.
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
        return f"cannot have its access control list checked ({errno.errorcode.get(code, code)})"
    try:
        entry = ctypes.c_void_p()
        tag = ctypes.c_int()
        which = _ACL_FIRST_ENTRY
        while libc.acl_get_entry(acl, which, ctypes.pointer(entry)) == 0:
            which = _ACL_NEXT_ENTRY
            if libc.acl_get_tag_type(entry, ctypes.pointer(tag)) != 0:
                return "has an access control entry that cannot be checked"
            if tag.value == _ACL_EXTENDED_ALLOW:
                return (
                    "has an extended access control list that grants access; "
                    "an administrator must remove it (chmod -N)"
                )
        return None
    finally:
        libc.acl_free(acl)
