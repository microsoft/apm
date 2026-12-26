"""Whether the seal registry is loaded, without importing it (#5838).

Only install imports ``utils.sealed_files``, so a command that never loaded it
holds no seals, and read-only commands must not pay its import. A copy another
thread is still importing (its ``__spec__._initializing`` is set) has sealed
nothing yet either: no seal exists before ``seal_image`` runs, and that needs
the finished module. Both answer ``None``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import ModuleType

_NAME = "apm_cli.utils.sealed_files"


def loaded_sealed_files() -> ModuleType | None:
    """The fully imported seal registry, or ``None``."""
    module = sys.modules.get(_NAME)
    if module is None or getattr(getattr(module, "__spec__", None), "_initializing", False):
        return None
    return module


class MemberTooLargeError(ValueError):
    """A sealed member larger than its reader's cap, refused before it is buffered."""

    def __init__(self, path: str | os.PathLike[str], size: int, limit: int) -> None:
        super().__init__(f"{os.fspath(path)} exceeds {limit}-byte cap ({size} bytes)")
        self.size = size


def verified_bytes(path: str | os.PathLike[str], *, max_bytes: int | None = None) -> bytes | None:
    """A sealed member's verified bytes, or ``None`` when *path* is in no seal.

    The one seal lookup every package reader shares: with no registry loaded it
    costs no import and no syscall. A member changed after its seal raises the
    sealed-image refusal. A member over *max_bytes* raises
    :class:`MemberTooLargeError` before its bytes are read (#6825 review).
    """
    registry = loaded_sealed_files()
    return None if registry is None else registry.read_sealed(path, max_bytes=max_bytes)


def is_sealed_member(path: str | os.PathLike[str]) -> bool:
    """Whether a seal answers reads of *path*, judged without reading it (#6825 review).

    ``True`` exactly when :func:`verified_bytes` would not answer ``None``; the
    member's bytes are verified only by the read that consumes them.
    """
    registry = loaded_sealed_files()
    return registry is not None and registry.member_digest(path) is not None


def sealed_absent(path: str | os.PathLike[str]) -> bool:
    """Whether a seal recorded *path* as absent, whatever is on disk now (#6802)."""
    registry = loaded_sealed_files()
    return registry is not None and registry.sealed_absent(path)


def sealed_member_present(path: str | os.PathLike[str]) -> bool:
    """Whether *path*, absent from disk, is still a member of a sealed image.

    Discovery that treats a missing file as "no such file" must ask the seal
    first: a bound member deleted, or left as a dangling link, after its seal
    raises the sealed-image refusal instead of reading as absent. A member the
    seal synthesized answers ``True``; anything else answers ``False``.
    """
    registry = loaded_sealed_files()
    if registry is None or not registry.member_digest(path):
        return False
    return registry.read_sealed(path) is not None


def reraise_integrity(exc: BaseException) -> None:
    """Re-raise *exc* when it is the sealed-image refusal: a broad ``except`` that
    tolerates an unreadable file must never swallow an integrity failure."""
    registry = loaded_sealed_files()
    if registry is not None and isinstance(exc, registry.SealedImageChangedError):
        raise exc


def read_package_text(path: str | os.PathLike[str]) -> str:
    """``Path(path).read_text(encoding="utf-8")``, from a sealed member's verified bytes.

    A member of an image sealed this command (#5838) is decoded from the bytes
    its seal verified, with the universal-newline translation ``read_text``
    applies (CRLF and a bare CR become LF), so text positions match an unsealed
    read. A member changed after its seal raises the sealed-image refusal.
    Any other file is read only if it is a regular file
    (``path_security.read_regular_file``): a FIFO, socket or device raises
    ``NotRegularFileError`` instead of blocking (#6397).
    """
    verified = verified_bytes(path)
    if verified is None:
        from apm_cli.utils.path_security import read_regular_file

        verified = read_regular_file(Path(path), follow_links=True)
    return decode_package_text(verified)


def decode_package_text(data: bytes, *, errors: str = "strict") -> str:
    """Apply the same universal newlines to an already-read package member."""
    return data.decode("utf-8", errors=errors).replace("\r\n", "\n").replace("\r", "\n")


def read_package_bytes(path: str | os.PathLike[str]) -> bytes:
    """``Path(path).read_bytes()``, from a sealed member's verified bytes (#5838)."""
    verified = verified_bytes(path)
    return Path(path).read_bytes() if verified is None else verified
