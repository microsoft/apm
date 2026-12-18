#!/usr/bin/env python3
"""Build the pilot-hello skill as an APS v1 artifact (config + payload layer).

Byte-for-byte reproducible: the tar entries are sorted, owned by 0:0, dated
1970-01-01, and the gzip header carries no name or time. So the manifest
digest is the same on every machine that uses the same oras version.

Usage: build_aps_skill.py <skill dir> <out dir>
Writes <out>/payload.tar.gz and <out>/config.json.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path

SPEC = "https://agentskills.io/specification"


def _info(name: str, size: int = 0, directory: bool = False) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mtime = 0
    if directory:
        info.type = tarfile.DIRTYPE
        info.mode = 0o755
    else:
        info.size = size
        info.mode = 0o644
    return info


def build(skill: Path, out: Path) -> None:
    files = sorted(p for p in skill.rglob("*") if p.is_file())
    dirs = sorted({p.parent for p in files if p.parent != skill})
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        tar.addfile(_info("payload/", directory=True))
        for d in dirs:
            tar.addfile(_info(f"payload/{d.relative_to(skill).as_posix()}/", directory=True))
        for f in files:
            data = f.read_bytes()
            tar.addfile(_info(f"payload/{f.relative_to(skill).as_posix()}", len(data)), io.BytesIO(data))
    layer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=layer, mtime=0) as gz:
        gz.write(raw.getvalue())
    config = {
        "schemaVersion": "agent.package/v1",
        "payload": {
            "id": skill.name,
            "kind": "agent-skill",
            "spec": SPEC,
            "specVersion": "1.0",
            "root": "payload",
        },
        "files": [
            {
                "path": f"payload/{f.relative_to(skill).as_posix()}",
                "digest": "sha256:" + hashlib.sha256(f.read_bytes()).hexdigest(),
                "executable": False,
            }
            for f in files
        ],
        "annotations": {},
        "extensions": {},
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "payload.tar.gz").write_bytes(layer.getvalue())
    (out / "config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="ascii")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    build(Path(sys.argv[1]), Path(sys.argv[2]))
