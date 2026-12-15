"""Version-control metadata never deploys from any producer (#6016).

A ``.git`` folder or file holds repository state such as remote URLs with
credentials, never package content. Every spelling a filesystem opens as
``.git`` counts: any case (``.GIT``, ``.Git``), trailing dots or spaces, and
the 8.3 short name ``git~1``. These cells drive the real CLI through three
producers that copy package files: a local plugin bundle, a registry proxy
archive and ``apm unpack``. Each carries a marker credential; nothing of the
metadata may land in an agent folder or the lock, and the marker never prints.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.security.gate import is_vcs_metadata_name
from tests.integration._containment_kit import build_containment_kit, output
from tests.integration.test_registry_only_chain_lifecycle import _RegistryOnlyChain
from tests.integration.test_registry_only_enumeration_contract import (
    _PACKAGE,
    _recording_proxy,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I5"),
]

SECRET = "u:MARK-SECRET-6016"
CONFIG = f'[remote "origin"]\n\turl = https://{SECRET}@x.example/y\n'
GITLINK = "gitdir: ../../.git/modules/sub\n"
SKILL = "---\nname: check\ndescription: Fixture skill\n---\nCheck body.\n"
_AGENT_ROOTS = (".claude", ".agents", ".github")


def _vcs_paths(paths) -> list[str]:
    # The oracle is the owner predicate itself, so it covers every spelling it covers.
    return sorted(p for p in paths if any(is_vcs_metadata_name(part) for part in Path(p).parts))


def _deployed(project: Path) -> list[str]:
    return sorted(
        path.relative_to(project).as_posix()
        for root in _AGENT_ROOTS
        for path in (project / root).rglob("*")
        if (project / root).exists() and path.is_file()
    )


def _locked(project: Path) -> list[str]:
    lock_path = project / "apm.lock.yaml"
    lock = LockFile.read(lock_path) if lock_path.exists() else None
    if lock is None:
        return []
    paths = list(getattr(lock, "local_deployed_files", None) or ())
    for dep in lock.get_all_dependencies():
        paths += list(dep.deployed_files or ())
    return paths


def _assert_no_metadata(project: Path, text: str) -> None:
    deployed = _deployed(project)
    assert _vcs_paths(deployed) == [], deployed
    for rel in deployed:
        assert "MARK-SECRET" not in (project / rel).read_text("utf-8", errors="replace"), rel
    assert _vcs_paths(_locked(project)) == [], _locked(project)
    assert "MARK-SECRET" not in text


# -- Local plugin bundle -------------------------------------------------------


# Two shapes: an archive holding both .GIT and .git is refused as a case collision.
_METADATA = {
    "variants": {
        "skills/check/.GIT/config": CONFIG,
        "skills/check/git~1/config": CONFIG,
        "skills/check/sub/.git": GITLINK,
        ".Git/config": CONFIG,
    },
    "plain": {"skills/check/.git/config": CONFIG},
}


@pytest.mark.parametrize("shape", sorted(_METADATA))
def test_a_local_plugin_bundle_deploys_no_vcs_metadata(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    kit = build_containment_kit(tmp_path, apm_binary_path)
    (kit.project / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets:\n- claude\n- copilot\n", encoding="utf-8"
    )
    archive = kit.project.parent / "plug.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("plug/plugin.json", json.dumps({"name": "plug", "version": "1.0.0"}))
        zf.writestr("plug/skills/check/SKILL.md", SKILL)
        for rel, body in _METADATA[shape].items():
            zf.writestr(f"plug/{rel}", body)

    result = kit.run("install", "--no-frozen", "../plug.zip")

    assert result.returncode == 0, output(result)
    assert any(rel.endswith("check/SKILL.md") for rel in _deployed(kit.project))
    _assert_no_metadata(kit.project, output(result))


# -- Registry proxy archive ----------------------------------------------------


def _plugin_archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("pkg-1.0.0/", "")
        archive.writestr(
            "pkg-1.0.0/.claude-plugin/plugin.json", json.dumps({"name": "pkg", "version": "1.0.0"})
        )
        archive.writestr("pkg-1.0.0/skills/check/SKILL.md", SKILL)
        archive.writestr("pkg-1.0.0/.GIT/config", CONFIG)
        archive.writestr("pkg-1.0.0/skills/check/git~1/config", CONFIG)
        archive.writestr("pkg-1.0.0/skills/check/sub/.git", GITLINK)
    return buffer.getvalue()


def test_a_registry_archive_deploys_no_vcs_metadata(tmp_path: Path, apm_binary_path: Path) -> None:
    chain = _RegistryOnlyChain(tmp_path, apm_binary_path)
    with _recording_proxy() as proxy:
        proxy.archive = _plugin_archive()
        env = chain.env(proxy)
        rc, text = chain.run(env, "install", "--target", "claude,copilot", "--no-policy", step="1")
        assert rc == 0, text
        assert any(rel.endswith("check/SKILL.md") for rel in _deployed(chain.project))
        _assert_no_metadata(chain.project, text)
        assert LockFile.read(chain.project / "apm.lock.yaml").get_dependency(_PACKAGE)

        # The scan covers exactly what deployed: the CI audit passes on it.
        rc, text = chain.run(env, "audit", "--ci", step="2")
        assert rc == 0, text
        assert "MARK-SECRET" not in text


# -- apm unpack ----------------------------------------------------------------


_UNPACK_FILES = {
    "variants": {
        ".claude/skills/check/SKILL.md": SKILL,
        ".claude/skills/check/.GIT/config": CONFIG,
        ".claude/skills/check/git~1/config": CONFIG,
    },
    "plain": {
        ".claude/skills/check/SKILL.md": SKILL,
        ".claude/skills/check/.git/config": CONFIG,
    },
}


@pytest.mark.parametrize("shape", sorted(_UNPACK_FILES))
def test_apm_unpack_writes_no_vcs_metadata(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    kit = build_containment_kit(tmp_path, apm_binary_path)
    files = _UNPACK_FILES[shape]
    lock = "lockfile_version: '1'\ndependencies:\n- repo_url: o/r\n  deployed_files:\n" + "".join(
        f"  - {rel}\n" for rel in files
    )
    archive = kit.project.parent / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("bundle/apm.lock.yaml", lock)
        for rel, body in files.items():
            zf.writestr(f"bundle/{rel}", body)

    result = kit.run("unpack", str(archive))

    # Refusing the bundle or dropping the metadata are both safe; leaking it is not.
    if result.returncode == 0:
        assert (kit.project / ".claude/skills/check/SKILL.md").exists(), output(result)
    _assert_no_metadata(kit.project, output(result))
