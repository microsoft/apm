"""The C library's macOS ACL calls (#6724 S1): the OS boundary :mod:`_mac_acl` reads."""

from __future__ import annotations

import ctypes
import functools


@functools.cache
def libc():
    """The C library's ACL and membership calls, bound once per process (#6724 L1
    advisory); a test seam (only the OS calls are replaced)."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
    libc.acl_get_fd_np.restype = ctypes.c_void_p
    libc.acl_get_entry.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
    libc.acl_get_entry.restype = ctypes.c_int
    libc.acl_get_tag_type.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    libc.acl_get_tag_type.restype = ctypes.c_int
    libc.acl_get_qualifier.argtypes = [ctypes.c_void_p]
    libc.acl_get_qualifier.restype = ctypes.c_void_p
    # membership.h: the uuid an entry names, as a uid (type 0) or a gid (type 1).
    libc.mbr_uuid_to_id.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_int),
    ]
    libc.mbr_uuid_to_id.restype = ctypes.c_int
    libc.acl_free.argtypes = [ctypes.c_void_p]
    libc.acl_free.restype = ctypes.c_int
    return libc
