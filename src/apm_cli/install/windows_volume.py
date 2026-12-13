"""Windows facts the local re-pass record trusts (#5838 car D, AUD W3' and W-C1..W-C3).

On Windows ``os.stat``'s ``st_ctime`` is the creation time, not the change time,
so a same-size rewrite that restores mtime moves nothing ``os.stat`` reports. The
record keys and settle-checks the NTFS ChangeTime instead (W-C1), read through an
attribute-only handle that never follows a link. File times are trusted only on
a local NTFS or ReFS volume of a fixed drive, judged on the volume of the FINAL
path (a folder mount or a link into a share is judged by where it lands, W-C2).
Any failure answers "not trusted" (no record).
"""

from __future__ import annotations

import os
from typing import Any

# The local file systems whose times come from this machine's clock (AUD W3').
LOCAL_FILESYSTEMS = frozenset({"NTFS", "ReFS"})

# File attributes of cloud-backed or offline files whose content and times come
# from another machine (OneDrive files-on-demand and HSM; AUD W-C3).
REMOTE_CONTENT_ATTRIBUTES = (
    0x1000  # FILE_ATTRIBUTE_OFFLINE
    | 0x40000  # FILE_ATTRIBUTE_RECALL_ON_OPEN
    | 0x80000  # FILE_ATTRIBUTE_PINNED
    | 0x100000  # FILE_ATTRIBUTE_UNPINNED
    | 0x400000  # FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)

_DRIVE_FIXED = 3
_FILE_READ_ATTRIBUTES = 0x80
_FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_BASIC_INFO = 0
_INVALID_HANDLE = -1
# 100 ns ticks between 1601-01-01 and 1970-01-01.
_EPOCH_DELTA_TICKS = 116_444_736_000_000_000


def remote_content(info: os.stat_result) -> bool:
    """Whether *info* is a cloud-backed or offline file (AUD W-C3); free: no syscall."""
    return bool(getattr(info, "st_file_attributes", 0) & REMOTE_CONTENT_ATTRIBUTES)


def _kernel32() -> Any:  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetVolumePathNameW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
    kernel.GetVolumePathNameW.restype = wintypes.BOOL
    kernel.GetVolumeInformationW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,
        wintypes.DWORD,
    )
    kernel.GetVolumeInformationW.restype = wintypes.BOOL
    kernel.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    kernel.GetDriveTypeW.restype = wintypes.UINT
    kernel.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetFileInformationByHandleEx.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


def local_fs_type(path: str, kernel: Any = None) -> str | None:
    """The file-system name of *path*'s FINAL volume when it is a fixed local drive
    (W-C2), else None. One realpath and three Win32 calls; callers cache by device.
    *kernel* stands in for kernel32 (the cells pass a double)."""
    import ctypes

    try:
        final = os.path.realpath(path)
        unc = final.startswith("\\\\?\\UNC\\") or (
            final.startswith(("\\\\", "//")) and not final.startswith("\\\\?\\")
        )
        if unc:
            return None  # a UNC final path: a share, never local
        kernel = kernel or _kernel32()
        volume = ctypes.create_unicode_buffer(1024)
        if not kernel.GetVolumePathNameW(final, volume, len(volume)):
            return None
        if volume.value.startswith("\\\\") and not volume.value.startswith("\\\\?\\Volume"):
            return None
        if kernel.GetDriveTypeW(volume.value) != _DRIVE_FIXED:
            return None
        name = ctypes.create_unicode_buffer(64)
        if not kernel.GetVolumeInformationW(
            volume.value, None, 0, None, None, None, name, len(name)
        ):
            return None
        return name.value or None
    except (OSError, ValueError, AttributeError):
        return None


def change_time_ns(path: str) -> int | None:  # pragma: no cover - Windows only
    """*path*'s NTFS ChangeTime in ns since the epoch, read through an attribute-only
    handle that never follows a link (W-C1); None when it cannot be read."""
    import ctypes

    class _BasicInfo(ctypes.Structure):
        _fields_ = (
            ("CreationTime", ctypes.c_longlong),
            ("LastAccessTime", ctypes.c_longlong),
            ("LastWriteTime", ctypes.c_longlong),
            ("ChangeTime", ctypes.c_longlong),
            ("FileAttributes", ctypes.c_ulong),
        )

    try:
        kernel = _kernel32()
        handle = kernel.CreateFileW(
            path,
            _FILE_READ_ATTRIBUTES,
            _FILE_SHARE_ALL,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        if handle is None or handle == ctypes.c_void_p(_INVALID_HANDLE).value:
            return None
        try:
            info = _BasicInfo()
            if not kernel.GetFileInformationByHandleEx(
                handle, _FILE_BASIC_INFO, ctypes.byref(info), ctypes.sizeof(info)
            ):
                return None
            return (info.ChangeTime - _EPOCH_DELTA_TICKS) * 100
        finally:
            kernel.CloseHandle(handle)
    except (OSError, ValueError, AttributeError):
        return None
