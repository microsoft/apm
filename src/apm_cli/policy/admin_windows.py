"""Where the Windows admin policy file lives, and whether only an administrator can change it.

The machine path comes from the ProgramData known folder, never from the
``PROGRAMDATA`` variable a user controls. A file is trusted when its owner is
SYSTEM, Administrators or TrustedInstaller (or the current user, for the test
seam) and no other account is allowed to write, delete or re-permission it. Any
security query that fails, or any access entry this check cannot read, refuses
the file (#3703 slice 2, #6724 review).
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

_DEFAULT_PROGRAM_DATA = r"C:\ProgramData"
# FOLDERID_ProgramData
_PROGRAM_DATA_FOLDER = "{62AB5D82-FDC1-4DC3-A9DD-070D1D495D97}"

_ADMIN_SIDS = frozenset(
    {
        "S-1-5-18",  # SYSTEM
        "S-1-5-32-544",  # BUILTIN\Administrators
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",  # TrustedInstaller
    }
)
# Write data, append, delete, change permissions, take ownership, generic write/all.
_CHANGE_RIGHTS = 0x2 | 0x4 | 0x10000 | 0x40000 | 0x80000 | 0x40000000 | 0x10000000
_ACCESS_ALLOWED = 0x0
_ACCESS_DENIED = 0x1
_INHERIT_ONLY = 0x08


class Ace(NamedTuple):
    """One access entry: ``allow``, ``deny`` or ``other`` (a type this check cannot read)."""

    kind: str
    mask: int
    sid: str | None
    inherit_only: bool


def program_data_dir() -> Path:
    """The machine ProgramData folder, from the known-folder API; never the variable.

    When the API cannot answer, the fixed Windows default stands in.
    """
    try:
        return Path(_known_program_data())
    except (AttributeError, OSError, ValueError):
        return Path(_DEFAULT_PROGRAM_DATA)


def _known_program_data() -> str:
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


def trust_problem(
    owner: str, aces: list[Ace] | None, *, system: bool, user: str | None
) -> str | None:
    """Why a file with this owner and access list is not admin-managed, or ``None``.

    ``aces=None`` is a missing access list: everyone may change the file.
    """
    trusted = set(_ADMIN_SIDS) if system or user is None else {*_ADMIN_SIDS, user}
    if owner not in trusted:
        return "is not owned by an administrator (owner must be SYSTEM or Administrators)"
    if aces is None:
        return "has no access control list, so anyone can change it"
    for ace in aces:
        if ace.inherit_only or ace.kind == "deny":
            continue
        if ace.kind != "allow" or ace.sid is None:
            return "has an access entry that cannot be checked"
        if ace.mask & _CHANGE_RIGHTS and ace.sid not in trusted:
            return f"is writable by {ace.sid}; an administrator must remove that access"
    return None


def trusted_file_problem(fd: int, *, system: bool) -> str | None:
    """Why the open file *fd* is not admin-managed, or ``None``; a failed query refuses."""
    try:
        owner, aces = _security_of(fd)
        user = None if system else _current_user_sid()
    except OSError as exc:
        return f"cannot have its owner and permissions checked ({exc})"
    return trust_problem(owner, aces, system=system, user=user)


def _security_of(fd: int) -> tuple[str, list[Ace] | None]:
    import ctypes
    import msvcrt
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
    handle = msvcrt.get_osfhandle(fd)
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
            entries.append(Ace("other", ace.Mask, None, inherit_only))
            continue
        sid = _sid_text(advapi32, pointer.value + ACE.SidStart.offset)
        kind = "allow" if ace.AceType == _ACCESS_ALLOWED else "deny"
        entries.append(Ace(kind, ace.Mask, sid, inherit_only))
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


def _current_user_sid() -> str:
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
