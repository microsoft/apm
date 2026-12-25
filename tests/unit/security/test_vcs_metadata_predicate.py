"""One owner predicate decides what is version-control metadata (#6016).

Every producer (local copy, native copy, archive extraction, local bundle
install, unpack file entries, checkout verification) and the pre-deploy scan
read ``security/gate.is_vcs_metadata_name``; none keeps its own spelling list.
"""

from __future__ import annotations

import io
import re
import tarfile
import zipfile
from pathlib import Path

import pytest

from apm_cli.security.gate import has_vcs_metadata_part, is_vcs_metadata_name
from apm_cli.utils.archive import safe_extract_tar, safe_extract_zip

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]

_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"

VCS_SPELLINGS = [
    ".git",
    ".GIT",
    ".Git",
    ".git.",
    ".git ",
    ".git. .",
    "git~1",
    "GIT~2",
    "git~12",
    ".g\u200cit",
    ".\u200dgit",
    "\ufeff.git",
    ".git::$INDEX_ALLOCATION",
    ".git:stream",
    "GIT~1::$INDEX_ALLOCATION",
]
CONTENT_NAMES = ["git", ".github", ".gitignore", ".gitkeep", "git~", "git~a", "a.git", ".gi"]


@pytest.mark.parametrize("name", VCS_SPELLINGS)
def test_every_host_spelling_of_git_is_vcs_metadata(name: str) -> None:
    assert is_vcs_metadata_name(name)
    assert has_vcs_metadata_part(f"skills/s/{name}/config")
    assert has_vcs_metadata_part(f"skills\\s\\{name}\\config")


@pytest.mark.parametrize("name", CONTENT_NAMES)
def test_content_names_are_not_vcs_metadata(name: str) -> None:
    assert not is_vcs_metadata_name(name)
    assert not has_vcs_metadata_part(f"skills/s/{name}/config")


_MEMBERS = {
    "skills/s/SKILL.md": b"---\nname: s\n---\n",
    "skills/s/.GIT/config": b"[remote]\n",
    "skills/s/git~2/config": b"[remote]\n",
    "skills/s/.g\u200cit/config": b"[remote]\n",
    ".git": b"gitdir: x\n",
    ".git::$INDEX_ALLOCATION/hooks/x": b"#!/bin/sh\n",
}


def test_zip_extraction_writes_no_vcs_metadata(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in _MEMBERS.items():
            archive.writestr(name, data)
    with zipfile.ZipFile(buffer) as archive:
        written = safe_extract_zip(archive, tmp_path / "out")

    assert written == ["skills/s/SKILL.md"]
    assert sorted(
        p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*")
    ) == ["skills", "skills/s", "skills/s/SKILL.md"]


def test_tar_extraction_writes_no_vcs_metadata(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in _MEMBERS.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    buffer.seek(0)
    with tarfile.open(fileobj=buffer, mode="r") as archive:
        written = safe_extract_tar(archive, tmp_path / "out")

    assert written == ["skills/s/SKILL.md"]
    assert not (tmp_path / "out" / ".git").exists()
    assert not any(
        has_vcs_metadata_part(p.relative_to(tmp_path / "out").as_posix())
        for p in (tmp_path / "out").rglob("*")
    )


# The closed world of modules that decide VCS membership: a new producer must
# call the owner predicate and be listed here, never compare names itself.
EXPECTED_CALLERS = {
    "bundle/unpacker.py",
    "cache/checkout_verify.py",
    "install/deployable_source_plan.py",
    "install/diff_apply.py",
    "install/helpers/gitattributes.py",
    "install/helpers/gitattributes_claims.py",
    "install/local_bundle_paths.py",
    "install/phases/local_content.py",
    "personal/plan.py",
    "security/gate.py",
    "security/trust_fingerprint.py",
    "utils/archive.py",
    "utils/content_hash.py",
    "utils/file_ops.py",
}
_CALL = re.compile(r"\b(?:is_vcs_metadata_name|has_vcs_metadata_part)\(")


def test_the_vcs_predicate_callers_are_a_closed_world() -> None:
    callers = {
        path.relative_to(_SRC).as_posix()
        for path in _SRC.rglob("*.py")
        if _CALL.search(path.read_text(encoding="utf-8"))
    }
    assert callers == EXPECTED_CALLERS
