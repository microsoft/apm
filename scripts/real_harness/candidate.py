#!/usr/bin/env python3
"""Resolve the real-harness candidate: ``main`` (the APM built from this SHA) or a release tag.

The credentialed lane never runs an arbitrary submitted artifact (#5197, #5752).
The only accepted inputs are ``main`` and a microsoft/apm release tag
``vX.Y.Z``, checked against a strict pattern before any network call. A tag
resolves to that release's Linux binary on github.com/microsoft/apm, verified
against the release's own published ``.sha256`` asset, then extracted.

Usage::

    candidate.py CANDIDATE DEST [RECORD]   # prints the binary path, or nothing for main

With RECORD, the resolved candidate (selector, asset, verified sha256, source)
is written there as JSON for the run's release-proof record (#5752).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

REPOSITORY = "microsoft/apm"
ASSET = "apm-linux-x86_64.tar.gz"
_CANDIDATE = re.compile(r"main|v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


class CandidateError(ValueError):
    """The candidate input is refused or its artifact does not verify."""


def validate(candidate: str) -> str:
    """Return *candidate* if it is ``main`` or a ``vX.Y.Z`` tag; refuse anything else."""
    if not _CANDIDATE.fullmatch(candidate):
        raise CandidateError(
            f"candidate {candidate!r} refused: use 'main' or a {REPOSITORY} release tag vX.Y.Z"
        )
    return candidate


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 -- fixed https host
        return response.read()


def describe(tag: str, digest: str | None) -> dict[str, str | None]:
    """The candidate as a release-proof record names it."""
    if tag == "main":
        return {
            "selector": "main",
            "asset": None,
            "sha256": None,
            "source": f"built from {os.environ.get('GITHUB_SHA', 'this checkout')}",
        }
    return {
        "selector": tag,
        "asset": ASSET,
        "sha256": digest,
        "source": f"https://github.com/{REPOSITORY}/releases/tag/{tag}",
    }


def resolve(candidate: str, dest: Path, record: Path | None = None) -> Path | None:
    """The verified, extracted release binary for a tag; ``None`` for ``main``."""
    tag = validate(candidate)
    if tag == "main":
        if record is not None:
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text(json.dumps(describe(tag, None)) + "\n", encoding="utf-8")
        return None
    base = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{ASSET}"
    payload = _fetch(base)
    published = _fetch(f"{base}.sha256").decode("ascii", "replace").split()
    digest = hashlib.sha256(payload).hexdigest()
    if not published or published[0].lower() != digest:
        raise CandidateError(f"{tag} {ASSET} sha256 {digest} does not match the published .sha256")
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest / ASSET
    archive.write_bytes(payload)
    with tarfile.open(archive) as bundle:
        bundle.extractall(dest, filter="data")
    binary = dest / ASSET.removesuffix(".tar.gz") / "apm"
    if not binary.is_file():
        raise CandidateError(f"{tag} {ASSET} holds no apm binary at {binary.relative_to(dest)}")
    if record is not None:
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps(describe(tag, digest)) + "\n", encoding="utf-8")
    return binary


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print("usage: candidate.py CANDIDATE DEST [RECORD]", file=sys.stderr)
        return 2
    try:
        binary = resolve(argv[0], Path(argv[1]), Path(argv[2]) if len(argv) == 3 else None)
    except CandidateError as exc:
        print(f"[x] {exc}", file=sys.stderr)
        return 1
    if binary is not None:
        print(binary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
