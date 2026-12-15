"""Reject uv.lock registry sources other than PyPI.

A `uv lock` run under a private or mirrored package index records that index
as each package's source and its file URLs as each artifact's URL. Those URLs
mean nothing to other contributors or CI, so every registry package must name
https://pypi.org/simple and every sdist and wheel must come from
files.pythonhosted.org. Git, path and editable sources are not checked.

Run from the repository root (stdlib only)::

    python scripts/check_uv_lock_sources.py [--lock PATH]

Exit status: 0 when every registry source is PyPI, 1 when any is not, 2 when
the lockfile cannot be read.
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlparse

PYPI_REGISTRY = "https://pypi.org/simple"
PYPI_FILES_HOST = "files.pythonhosted.org"


def offences(lock: dict) -> list[str]:
    """One line per package source or artifact URL that is not PyPI."""
    found: list[str] = []
    for package in lock.get("package", []):
        registry = package.get("source", {}).get("registry")
        if registry is None:
            continue
        name = f"{package.get('name')} {package.get('version')}"
        if registry != PYPI_REGISTRY:
            found.append(f"{name}: registry on {urlparse(registry).hostname}")
        artifacts = [package.get("sdist") or {}, *package.get("wheels", [])]
        for artifact in artifacts:
            url = artifact.get("url")
            if url is None:
                continue
            parsed = urlparse(url)
            if parsed.scheme != "https" or parsed.hostname != PYPI_FILES_HOST:
                found.append(f"{name}: file on {parsed.scheme}://{parsed.hostname}")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lock", type=Path, default=Path("uv.lock"))
    args = parser.parse_args(argv)
    try:
        lock = tomllib.loads(args.lock.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        print(f"[x] cannot read {args.lock}: {exc}", file=sys.stderr)
        return 2
    found = offences(lock)
    if not found:
        print(f"[+] {args.lock}: every registry source is PyPI")
        return 0
    print(f"[x] {args.lock} has {len(found)} non-PyPI source(s):", file=sys.stderr)
    for line in found[:20]:
        print(f"    {line}", file=sys.stderr)
    if len(found) > 20:
        print(f"    ... and {len(found) - 20} more", file=sys.stderr)
    print(
        "    Re-lock with PyPI as the only index, for example:\n"
        "    UV_NO_CONFIG=1 UV_INDEX_URL=https://pypi.org/simple uv lock",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
