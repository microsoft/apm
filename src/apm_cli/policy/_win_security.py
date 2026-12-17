"""The Windows security API reads behind the admin policy file checks (#6724 review).

Only facts: the ProgramData known folder, and an open file's owner and access
entries. The trust decision lives in :mod:`apm_cli.policy.admin_windows`.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .admin_windows import Ace

# FOLDERID_ProgramData
_PROGRAM_DATA_FOLDER = "{62AB5D82-FDC1-4DC3-A9DD-070D1D495D97}"
_ACCESS_ALLOWED = 0x0
_ACCESS_DENIED = 0x1
_INHERIT_ONLY = 0x08


@functools.cache
def known_program_data() -> str:
    """The ProgramData known folder (FOLDERID_ProgramData); raises when the API fails."""
    import ctypes
    from ctypes import wintypes

    folder = _guid(_PROGRAM_DATA_FOLDER)
    found = ctypes.c_wchar_p()
    shell32 = ctypes.WinDLL("shell32")
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    try:
        status = shell32.SHGetKnownFolderPath(ctypes.byref(folder), 0, None, ctypes.byref(found))
        if status != 0 or not found.value:
            raise OSError(status, "SHGetKnownFolderPath failed")
        return found.value
    finally:
        ole32.CoTaskMemFree(ctypes.cast(found, ctypes.c_void_p))


def _guid(text: str):
    import ctypes
    import uuid

    class GUID(ctypes.Structure):
        _fields_ = [("bytes", ctypes.c_ubyte * 16)]

    value = GUID()
    ctypes.memmove(value.bytes, uuid.UUID(text).bytes_le, 16)
    return value


class ReparseLeaf(OSError):
    """The leaf is a reparse point (a symlink or junction), opened without following it.

    ``owner`` is its owner SID when that could be read, else ``None``: the reader
    ignores a link a non-administrator planted, as it does a user's file (#6724 T2).
    """

    def __init__(self, path, owner: str | None) -> None:
        import errno

        super().__init__(errno.ELOOP, "a reparse point", str(path))
        self.owner = owner


def security_of_fd(fd: int) -> tuple[str, list[Ace] | None]:
    """The owner SID and DACL entries of the open file *fd*; raises ``OSError`` on failure."""
    import msvcrt

    return _security_of_handle(msvcrt.get_osfhandle(fd))


def _security_of_handle(handle) -> tuple[str, list[Ace] | None]:
    """The owner SID and DACL entries of the open Windows *handle*."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    owner = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    advapi32.GetSecurityInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetSecurityInfo.restype = wintypes.DWORD
    # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    status = advapi32.GetSecurityInfo(
        handle,
        1,
        0x1 | 0x4,
        ctypes.byref(owner),
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if status != 0:
        raise OSError(status, "GetSecurityInfo failed")
    try:
        return _sid_text(advapi32, owner.value), _aces(advapi32, dacl.value)
    finally:
        ctypes.WinDLL("kernel32").LocalFree(descriptor)


def _aces(advapi32, dacl: int | None) -> list[Ace] | None:
    import ctypes
    from ctypes import wintypes

    if not dacl:
        return None

    class ACL(ctypes.Structure):
        _fields_ = [
            ("AclRevision", ctypes.c_ubyte),
            ("Sbz1", ctypes.c_ubyte),
            ("AclSize", wintypes.WORD),
            ("AceCount", wintypes.WORD),
            ("Sbz2", wintypes.WORD),
        ]

    class ACE(ctypes.Structure):
        _fields_ = [
            ("AceType", ctypes.c_ubyte),
            ("AceFlags", ctypes.c_ubyte),
            ("AceSize", wintypes.WORD),
            ("Mask", wintypes.DWORD),
            ("SidStart", wintypes.DWORD),
        ]

    advapi32.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.GetAce.restype = wintypes.BOOL
    entries = []
    for index in range(ACL.from_address(dacl).AceCount):
        pointer = ctypes.c_void_p()
        if not advapi32.GetAce(dacl, index, ctypes.byref(pointer)):
            raise OSError(ctypes.get_last_error(), "GetAce failed")
        ace = ACE.from_address(pointer.value)
        inherit_only = bool(ace.AceFlags & _INHERIT_ONLY)
        if ace.AceType not in (_ACCESS_ALLOWED, _ACCESS_DENIED):
            entries.append(_ace("other", ace.Mask, None, inherit_only))
            continue
        sid = _sid_text(advapi32, pointer.value + ACE.SidStart.offset)
        kind = "allow" if ace.AceType == _ACCESS_ALLOWED else "deny"
        entries.append(_ace(kind, ace.Mask, sid, inherit_only))
    return entries


def _sid_text(advapi32, sid: int | None) -> str:
    import ctypes
    from ctypes import wintypes

    if not sid:
        raise OSError(0, "no owner")
    text = wintypes.LPWSTR()
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
        raise OSError(ctypes.get_last_error(), "ConvertSidToStringSidW failed")
    try:
        return text.value
    finally:
        ctypes.WinDLL("kernel32").LocalFree(text)


def current_user_sid() -> str:
    """The SID of the user this process runs as."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise OSError(ctypes.get_last_error(), "OpenProcessToken failed")
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
            raise OSError(ctypes.get_last_error(), "GetTokenInformation failed")
        # TOKEN_USER starts with SID_AND_ATTRIBUTES, whose first field is the SID pointer.
        sid = ctypes.c_void_p.from_buffer(buffer).value
        return _sid_text(advapi32, sid)
    finally:
        kernel32.CloseHandle(token)


def _ace(kind: str, mask: int, sid: str | None, inherit_only: bool) -> Ace:
    from .admin_windows import Ace

    return Ace(kind, mask, sid, inherit_only)


def security_of_path(path) -> tuple[str, list[Ace] | None]:
    """The owner SID and DACL entries of the folder *path*; a link or junction raises."""
    import ctypes
    import os
    import stat
    from ctypes import wintypes

    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise OSError(0, "a link or junction")
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    owner = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    status = advapi32.GetNamedSecurityInfoW(
        str(path),
        1,
        0x1 | 0x4,
        ctypes.byref(owner),
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if status != 0:
        raise OSError(status, "GetNamedSecurityInfoW failed")
    try:
        return _sid_text(advapi32, owner.value), _aces(advapi32, dacl.value)
    finally:
        ctypes.WinDLL("kernel32").LocalFree(descriptor)


def open_no_reparse(path) -> int:
    """A read-only descriptor for the file *path*, opened without following a reparse
    point (symlink or junction) and refused when the opened handle is one.

    Raises ``OSError`` with ``ENOENT`` for a missing file and ``ELOOP`` for a reparse point.
    """
    import ctypes
    import errno
    import msvcrt
    import os
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    # GENERIC_READ | READ_CONTROL, share read/write/delete, OPEN_EXISTING,
    # FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS
    handle = kernel32.CreateFileW(
        str(path), 0x80000000 | 0x20000, 0x7, None, 3, 0x200000 | 0x02000000, None
    )
    if handle in (None, wintypes.HANDLE(-1).value):
        code = ctypes.get_last_error()
        missing = code in (2, 3)  # ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND
        # Only ERROR_ACCESS_DENIED is EACCES (#6724 N3 reads it); anything else is EIO.
        kind = errno.ENOENT if missing else errno.EACCES if code == 5 else errno.EIO
        raise OSError(kind, f"CreateFileW failed ({code})")

    class _BasicInfo(ctypes.Structure):
        _fields_ = [
            ("CreationTime", ctypes.c_longlong),
            ("LastAccessTime", ctypes.c_longlong),
            ("LastWriteTime", ctypes.c_longlong),
            ("ChangeTime", ctypes.c_longlong),
            ("FileAttributes", wintypes.DWORD),
        ]

    info = _BasicInfo()
    kernel32.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    try:
        # FileBasicInfo
        if not kernel32.GetFileInformationByHandleEx(
            handle, 0, ctypes.byref(info), ctypes.sizeof(info)
        ):
            # The open succeeded: an inspection failure is EIO and refuses, never the
            # ignorable denied-open EACCES (#6724 S6).
            raise OSError(errno.EIO, "GetFileInformationByHandleEx failed")
        if info.FileAttributes & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
            try:
                owner = _security_of_handle(handle)[0]
            except (AttributeError, OSError, ValueError):
                owner = None  # unreadable: refused as any link is
            raise ReparseLeaf(path, owner)
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except BaseException:
        kernel32.CloseHandle(handle)
        raise
