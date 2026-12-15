"""Every producer x every .git spelling: no VCS metadata deploys (#6016).

PROMISE: P-INV-I5 -- each command writes only its declared write set. A local
bundle install, a registry archive install (policy on, then audit --ci and
--frozen) and apm unpack file entries never write a ``.git`` spelling (any
case, trailing dot, ``git~N``, HFS+ ignorable, gitlink file, NTFS stream) or
the credential it carries, to the deployed tree, apm_modules, the lock or the
output. The oracle is the owner predicate, ``security/gate.is_vcs_metadata_name``.
Gate C's real-CLI matrix: 27 RED at 11fecf30.
"""

from __future__ import annotations

import io
import json
import stat
import zipfile
from pathlib import Path

import pytest

from apm_cli.security.gate import is_vcs_metadata_name
from tests.integration._containment_kit import build_containment_kit, output
from tests.integration.test_registry_only_chain_lifecycle import _RegistryOnlyChain
from tests.integration.test_registry_only_enumeration_contract import _recording_proxy
from tests.integration.test_vcs_metadata_never_deploys_lifecycle import (
    CONFIG,
    GITLINK,
    SKILL,
    _deployed,
    _locked,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I5"),
]

ZWNJ = "\u200c"
# One spelling per parent folder: an archive with two case-colliding names is refused.
SPELLINGS = {
    "dotgit": ".git/config",
    "upper": ".GIT/config",
    "mixed": ".Git/config",
    "short1": "git~1/config",
    "SHORT1": "GIT~1/config",
    "short2": "git~2/config",
    "zwnj": f".g{ZWNJ}it/config",
    "trail": ".git./config",
    "gitfile": ".git",
    "ads_data": ".git::$DATA",
    "ads_stream": ".git:stream",
    "ads_index": ".git::$INDEX_ALLOCATION/config",
}
REFUSABLE = {"trail", "ads_data", "ads_stream", "ads_index"}  # refused whole; never leaks


def _vcs(paths) -> list[str]:
    return sorted(p for p in paths if any(is_vcs_metadata_name(x) for x in Path(p).parts))


def _tree_marker(root: Path) -> list[str]:
    hits = []
    if not root.exists():
        return hits
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink():
            if "MARK-SECRET" in p.read_text("utf-8", errors="replace") or is_vcs_metadata_name(
                p.name
            ):
                hits.append(p.relative_to(root).as_posix())
        elif is_vcs_metadata_name(p.name):
            hits.append(p.relative_to(root).as_posix())
    return sorted(hits)


def _assert_clean(project: Path, text: str) -> None:
    deployed = _deployed(project)
    assert _vcs(deployed) == [], deployed
    assert _vcs(_locked(project)) == [], _locked(project)
    assert "MARK-SECRET" not in text
    lock = project / "apm.lock.yaml"
    if lock.exists():
        assert "MARK-SECRET" not in lock.read_text("utf-8", "replace")
    for root in (".claude", ".agents", ".github", "apm_modules"):
        assert _tree_marker(project / root) == [], (root, _tree_marker(project / root))


def _state(project: Path) -> tuple[list[str], bytes | None]:
    lock = project / "apm.lock.yaml"
    return _deployed(project), lock.read_bytes() if lock.exists() else None


def _assert_refused(
    project: Path, before: tuple[list[str], bytes | None], rc: int, text: str, key: str
) -> None:
    """A refusal is exit 1 naming the unsafe segment, with nothing deployed, locked or fetched."""
    assert rc == 1, text
    assert SPELLINGS[key].split("/")[0] in text, text
    assert _state(project) == before, text
    modules = project / "apm_modules"
    assert not modules.exists() or not any(p.is_file() for p in modules.rglob("*")), text
    _assert_clean(project, text)


def _body(key: str) -> str:
    return GITLINK if key == "gitfile" else CONFIG


def _add_link(zf: zipfile.ZipFile, name: str, target: str) -> None:
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    zf.writestr(info, target)


@pytest.mark.parametrize("key", sorted(SPELLINGS))
def test_bundle_install_every_spelling(tmp_path: Path, apm_binary_path: Path, key: str) -> None:
    kit = build_containment_kit(tmp_path, apm_binary_path)
    (kit.project / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets:\n- claude\n- copilot\n", encoding="utf-8"
    )
    archive = kit.project.parent / "plug.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("plug/plugin.json", json.dumps({"name": "plug", "version": "1.0.0"}))
        zf.writestr("plug/skills/check/SKILL.md", SKILL)
        zf.writestr(f"plug/skills/check/{SPELLINGS[key]}", _body(key))
        zf.writestr(f"plug/{SPELLINGS[key]}", _body(key))
    before = _state(kit.project)
    result = kit.run("install", "--no-frozen", "../plug.zip")
    if key in REFUSABLE and result.returncode != 0:
        _assert_refused(kit.project, before, result.returncode, output(result), key)
        return
    assert result.returncode == 0, output(result)
    assert any(r.endswith("check/SKILL.md") for r in _deployed(kit.project))
    _assert_clean(kit.project, output(result))


@pytest.mark.parametrize("target", [".git", ".git/config"])
def test_bundle_install_symlink_to_git(tmp_path: Path, apm_binary_path: Path, target: str) -> None:
    kit = build_containment_kit(tmp_path, apm_binary_path)
    (kit.project / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets:\n- claude\n", encoding="utf-8"
    )
    archive = kit.project.parent / "plug.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("plug/plugin.json", json.dumps({"name": "plug", "version": "1.0.0"}))
        zf.writestr("plug/skills/check/SKILL.md", SKILL)
        zf.writestr("plug/.git/config", CONFIG)
        _add_link(zf, "plug/skills/check/cfg", f"../../{target}")
    result = kit.run("install", "--no-frozen", "../plug.zip")
    assert "MARK-SECRET" not in output(result)
    cfg = kit.project / ".claude" / "skills" / "check" / "cfg"
    assert not cfg.is_symlink(), "a dangling link to the filtered .git was deployed"
    assert not cfg.exists()
    _assert_clean(kit.project, output(result))


def _registry_archive(key: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("pkg-1.0.0/", "")
        archive.writestr(
            "pkg-1.0.0/.claude-plugin/plugin.json", json.dumps({"name": "pkg", "version": "1.0.0"})
        )
        archive.writestr("pkg-1.0.0/skills/check/SKILL.md", SKILL)
        archive.writestr(f"pkg-1.0.0/{SPELLINGS[key]}", _body(key))
        archive.writestr(f"pkg-1.0.0/skills/check/{SPELLINGS[key]}", _body(key))
    return buffer.getvalue()


@pytest.mark.parametrize("key", sorted(SPELLINGS))
def test_registry_every_spelling_policy_on(tmp_path: Path, apm_binary_path: Path, key: str) -> None:
    chain = _RegistryOnlyChain(tmp_path, apm_binary_path)
    with _recording_proxy() as proxy:
        proxy.archive = _registry_archive(key)
        env = chain.env(proxy)
        before = _state(chain.project)
        rc, text = chain.run(env, "install", "--target", "claude,copilot", step="1")
        if key in REFUSABLE and rc != 0:
            _assert_refused(chain.project, before, rc, text, key)
            return
        assert rc == 0, text
        assert any(r.endswith("check/SKILL.md") for r in _deployed(chain.project))
        _assert_clean(chain.project, text)
        rc, text = chain.run(env, "audit", "--ci", step="2")
        assert rc == 0, text
        rc, text = chain.run(env, "install", "--frozen", step="3")
        assert rc == 0, text


@pytest.mark.parametrize("key", sorted(SPELLINGS))
def test_unpack_every_spelling(tmp_path: Path, apm_binary_path: Path, key: str) -> None:
    kit = build_containment_kit(tmp_path, apm_binary_path)
    files = {
        ".claude/skills/check/SKILL.md": SKILL,
        f".claude/skills/check/{SPELLINGS[key]}": _body(key),
    }
    lock = "lockfile_version: '1'\ndependencies:\n- repo_url: o/r\n  deployed_files:\n" + "".join(
        f"  - {rel}\n" for rel in files
    )
    archive = kit.project.parent / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("bundle/apm.lock.yaml", lock)
        for rel, body in files.items():
            zf.writestr(f"bundle/{rel}", body)
    before = _state(kit.project)
    result = kit.run("unpack", str(archive))
    if key in REFUSABLE and result.returncode != 0:
        _assert_refused(kit.project, before, result.returncode, output(result), key)
        return
    assert result.returncode == 0, output(result)
    assert (kit.project / ".claude/skills/check/SKILL.md").exists()
    _assert_clean(kit.project, output(result))


def test_unpack_normal_bundle_into_a_git_repo_is_not_refused(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    kit = build_containment_kit(tmp_path, apm_binary_path)
    (kit.project / ".git").mkdir(exist_ok=True)
    (kit.project / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    before = (kit.project / ".git" / "config").read_bytes()
    files = {".claude/skills/check/SKILL.md": SKILL}
    lock = "lockfile_version: '1'\ndependencies:\n- repo_url: o/r\n  deployed_files:\n" + "".join(
        f"  - {rel}\n" for rel in files
    )
    archive = kit.project.parent / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("bundle/apm.lock.yaml", lock)
        for rel, body in files.items():
            zf.writestr(f"bundle/{rel}", body)
    result = kit.run("unpack", str(archive))
    assert result.returncode == 0, output(result)
    assert (kit.project / ".claude/skills/check/SKILL.md").exists()
    assert (kit.project / ".git" / "config").read_bytes() == before


def test_unpack_bundle_listing_project_git_config_never_writes_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    kit = build_containment_kit(tmp_path, apm_binary_path)
    (kit.project / ".git").mkdir(exist_ok=True)
    (kit.project / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    before = (kit.project / ".git" / "config").read_bytes()
    files = {".claude/skills/check/SKILL.md": SKILL, ".git/config": CONFIG}
    lock = "lockfile_version: '1'\ndependencies:\n- repo_url: o/r\n  deployed_files:\n" + "".join(
        f"  - {rel}\n" for rel in files
    )
    archive = kit.project.parent / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("bundle/apm.lock.yaml", lock)
        for rel, body in files.items():
            zf.writestr(f"bundle/{rel}", body)
    result = kit.run("unpack", str(archive))
    assert (kit.project / ".git" / "config").read_bytes() == before
    assert "MARK-SECRET" not in output(result)
    assert result.returncode == 1, output(result)
    assert (
        output(result).count("Refusing to unpack path outside managed integration directories") == 1
    )
    assert not (kit.project / ".claude/skills/check/SKILL.md").exists()
