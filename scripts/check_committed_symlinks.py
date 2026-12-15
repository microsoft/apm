"""Reject committed symbolic links whose target is absolute or leaves the repository (#5696).

A committed link (index mode ``120000``) stores its target as a blob. A target
that is an absolute host path, or that resolves outside the repository root,
is meaningless on other machines and can record a developer's local path.
Each offender is named once with the command that removes it.

Run from the repository root (stdlib only)::

    python scripts/check_committed_symlinks.py [--root PATH]

Exit status: 0 when every committed link stays inside the repository, 1 when
any does not, 2 when Git cannot list the index.
"""

from __future__ import annotations

import argparse
import ntpath
import posixpath
import re
import shlex
import subprocess
import sys
from pathlib import Path

_LINK_MODE = "120000"
# A Windows drive path ("C:/x", "C:\\x", "C:x") or a UNC/rooted path ("\\\\host").
_WINDOWS_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:|[\\/])")
# Characters git reads as pathspec wildcards or magic in a "git rm" argument.
_PATHSPEC_MAGIC = re.compile(r"[*?\[\\]|^:")


def _git(root: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(  # noqa: S603 - fixed git argv, no shell
        ["git", "-C", str(root), *args],  # noqa: S607 - git from PATH, as CI runs it
        input=stdin,
        capture_output=True,
        check=True,
    ).stdout


def committed_links(root: Path) -> list[tuple[str, str]]:
    """Return ``(path, blob sha)`` for every index entry with mode ``120000``.

    Every merge stage of a conflicted path is listed (each may hold another
    target); :func:`check` names such a path once.
    """
    links = []
    for record in _git(root, "ls-files", "-s", "-z").split(b"\0"):
        if not record:
            continue
        meta, _tab, path = record.partition(b"\t")
        mode, sha, _stage = meta.decode("ascii").split(" ")
        if mode == _LINK_MODE:
            links.append((path.decode("utf-8", "surrogateescape"), sha))
    return links


def _targets(root: Path, links: list[tuple[str, str]]) -> list[str]:
    """Read every link's target in one ``git cat-file --batch`` call."""
    if not links:
        return []
    out = _git(root, "cat-file", "--batch", stdin="".join(f"{sha}\n" for _p, sha in links).encode())
    targets = []
    offset = 0
    for _path, _sha in links:
        header_end = out.index(b"\n", offset)
        header = out[offset:header_end].split(b" ")
        if len(header) != 3:
            raise ValueError(f"unreadable link target object: {header!r}")
        size = int(header[2])
        start = header_end + 1
        targets.append(out[start : start + size].decode("utf-8", "surrogateescape"))
        offset = start + size + 1
    return targets


def offence(path: str, target: str) -> str | None:
    """Why the link at *path* (repo-relative, ``/``-separated) to *target* is refused, or None."""
    if posixpath.isabs(target) or _WINDOWS_ABSOLUTE.match(target):
        return "absolute target"
    # Judged under both separator rules: on Windows "\\" separates too, so
    # "..\\outside" escapes there even though POSIX reads it as one name.
    for flavour in (posixpath, ntpath):
        resolved = flavour.normpath(flavour.join(flavour.dirname(path), target))
        if resolved.replace("\\", "/").split("/")[0] == "..":
            return "target resolves outside the repository"
    return None


def _shown(text: str) -> str:
    return text.encode("ascii", "backslashreplace").decode("ascii")


def _shell_word(path: str) -> str:
    """*path* as one POSIX shell word naming exactly its bytes, in printable ASCII.

    A printable-ASCII name is quoted as is. Any other name (non-ASCII, control
    characters) is written in ANSI-C quoting (``$'...'``) with each such byte
    as ``\\xHH``, so the command still names the very file git listed; the
    display escape in :func:`_shown` would name a different one.
    """
    raw = path.encode("utf-8", "surrogateescape")
    if all(0x20 <= byte <= 0x7E for byte in raw):
        return shlex.quote(path)
    escaped = []
    for byte in raw:
        char = chr(byte)
        if char in "\\'":
            escaped.append("\\" + char)
        elif 0x20 <= byte <= 0x7E:
            escaped.append(char)
        else:
            escaped.append(f"\\x{byte:02x}")
    return "$'" + "".join(escaped) + "'"


def removal_command(path: str) -> str:
    """A ``git rm`` that removes exactly *path*: shell-quoted, never a pathspec glob."""
    literal = " --literal-pathspecs" if _PATHSPEC_MAGIC.search(path) else ""
    return f"git{literal} rm -- {_shell_word(path)}"


def check(root: Path) -> list[str]:
    """Return one line per refused committed link (a conflicted path once)."""
    links = committed_links(root)
    lines = []
    named: set[str] = set()
    for (path, _sha), target in zip(links, _targets(root, links), strict=True):
        reason = offence(path, target)
        if reason is not None and path not in named:
            named.add(path)
            lines.append(
                f"[x] {_shown(path)} -> {_shown(target)}: {reason}. "
                f"Remove it with: {removal_command(path)}"
            )
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        offenders = check(args.root)
    except (subprocess.CalledProcessError, OSError, ValueError) as error:
        print(f"[x] could not list committed symbolic links: {error}", file=sys.stderr)
        return 2
    if offenders:
        print(
            f"[x] {len(offenders)} committed symbolic link(s) with an absolute "
            "or out-of-repository target:"
        )
        print("\n".join(offenders))
        return 1
    print("[+] no committed symbolic link has an absolute or out-of-repository target")
    return 0


if __name__ == "__main__":
    sys.exit(main())
