"""The user-scope reach of legacy skill retirement (#6254): the canonical copy first.

A legacy ``~/.config/opencode/skills/<skill>`` folder may go only after its
canonical ``~/.agents/skills`` copy is written and byte-identical, so a run that
stops between the two steps leaves both copies.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.install.skill_path_migration import MigrationPlan, gate_user_legacy_plans
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]

_LEGACY = ".config/opencode/skills/demo/SKILL.md"
_CANONICAL = ".agents/skills/demo/SKILL.md"
_PLAN = MigrationPlan(src_path=_LEGACY, dst_path=_CANONICAL, dep_name="demo")


@pytest.mark.parametrize(
    ("canonical", "written", "goes"),
    [
        ("# demo\n", True, True),
        (None, True, False),
        ("# edited\n", True, False),
        (None, False, True),
    ],
    ids=["verified", "canonical-not-written", "canonical-differs", "dry-run-render"],
)
def test_a_legacy_copy_goes_only_after_its_canonical_copy_is_verified(
    tmp_path: Path, canonical: str | None, written: bool, goes: bool
) -> None:
    legacy = tmp_path / _LEGACY
    legacy.parent.mkdir(parents=True)
    legacy.write_text("# demo\n", encoding="utf-8")
    if canonical is not None:
        (tmp_path / _CANONICAL).parent.mkdir(parents=True)
        (tmp_path / _CANONICAL).write_text(canonical, encoding="utf-8")
    rendered = {_CANONICAL: compute_file_hash(legacy)}

    allowed, kept = gate_user_legacy_plans([_PLAN], tmp_path, rendered, written=written)

    assert allowed == ([_PLAN] if goes else [])
    assert (kept == {}) is goes
    if not goes:
        assert kept[".config/opencode/skills/demo"].startswith("it is not byte-identical")


def test_the_migration_removes_nothing_when_the_new_copy_is_missing(tmp_path: Path, capsys) -> None:
    """Checked immediately before removal, whatever the plan said (QL PX24 C1)."""
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.skill_path_migration import execute_migration
    from tests.utils.deployment_evidence import receipted_evidence

    legacy = tmp_path / _LEGACY
    legacy.parent.mkdir(parents=True)
    legacy.write_text("# demo\n", encoding="utf-8")

    result = execute_migration(
        [_PLAN],
        LockFile(),
        tmp_path,
        evidence=receipted_evidence(tmp_path),
        verify_canonical=True,
    )

    assert legacy.read_text(encoding="utf-8") == "# demo\n"
    assert result.deleted == [] and result.kept == [_LEGACY]
    said = " ".join(capsys.readouterr().out.split())
    assert f"Kept {legacy}: it is not byte-identical" in said, said


def _verified_legacy(home: Path, *members: str) -> tuple[list[MigrationPlan], dict[str, str]]:
    """Legacy files under the demo folder, each with a verified canonical twin."""
    plans, rendered = [], {}
    for member in members:
        legacy = home / ".config/opencode/skills/demo" / member
        canonical = home / ".agents/skills/demo" / member
        for path in (legacy, canonical):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# demo\n", encoding="utf-8")
        src = legacy.relative_to(home).as_posix()
        dst = canonical.relative_to(home).as_posix()
        plans.append(MigrationPlan(src_path=src, dst_path=dst, dep_name="demo"))
        rendered[dst] = compute_file_hash(canonical)
    return plans, rendered


# Name-surrogate reparse points: they name another path (utils/path_security).
_REPARSE_POINTS = {
    "junction": (0xA0000003, 0x400),  # IO_REPARSE_TAG_MOUNT_POINT
    "windows-symlink": (0xA000000C, 0x400),  # IO_REPARSE_TAG_SYMLINK
}


@pytest.mark.parametrize("kind", sorted(_REPARSE_POINTS))
def test_a_reparse_point_inside_a_legacy_folder_keeps_the_whole_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """os.path.islink misses a junction; is_link_stat names it (QL PX24b), on any host."""
    plans, rendered = _verified_legacy(tmp_path, "SKILL.md", "refs/guide.md")
    junction = tmp_path / ".config/opencode/skills/demo/refs"
    real_lstat = os.lstat
    tag, attributes = _REPARSE_POINTS[kind]

    class _Junction:
        def __init__(self, info: os.stat_result) -> None:
            self.st_mode = info.st_mode
            self.st_reparse_tag = tag
            self.st_file_attributes = attributes

    def lstat(path, *args, **kwargs):
        info = real_lstat(path, *args, **kwargs)
        return _Junction(info) if os.fspath(path) == os.fspath(junction) else info

    monkeypatch.setattr(os, "lstat", lstat)

    allowed, kept = gate_user_legacy_plans(plans, tmp_path, rendered, written=True)

    assert allowed == []
    assert kept[".config/opencode/skills/demo"].startswith(f"{junction} is a link to ")


@pytest.mark.skipif(os.name != "nt", reason="directory junctions exist only on Windows")
def test_a_real_junction_inside_a_legacy_folder_keeps_the_whole_folder(tmp_path: Path) -> None:
    import _winapi  # type: ignore[import-not-found]

    plans, rendered = _verified_legacy(tmp_path, "SKILL.md")
    target = tmp_path / "elsewhere" / "refs"
    target.mkdir(parents=True)
    (target / "guide.md").write_text("# demo\n", encoding="utf-8")
    junction = tmp_path / ".config/opencode/skills/demo/refs"
    _winapi.CreateJunction(str(target), str(junction))

    allowed, kept = gate_user_legacy_plans(plans, tmp_path, rendered, written=True)

    assert allowed == []
    assert " is a link to " in kept[".config/opencode/skills/demo"]
    assert (target / "guide.md").is_file()


def _reads_mode_000(probe: Path) -> bool:
    probe.write_text("x", encoding="utf-8")
    probe.chmod(0)
    try:
        probe.read_bytes()
        return True
    except PermissionError:
        return False
    finally:
        probe.chmod(0o600)
        probe.unlink()


def test_an_unreadable_legacy_file_keeps_and_names_its_folder(tmp_path: Path) -> None:
    """chmod 000: the folder stays, with its reason, and nothing raises into the
    install (QL PX24b: one [!] line per kept folder, the install continues)."""
    if os.name == "nt" or _reads_mode_000(tmp_path / "probe"):
        pytest.skip("this process reads mode-000 files (root or Windows): nothing is unreadable")
    plans, rendered = _verified_legacy(tmp_path, "SKILL.md")
    unreadable = tmp_path / ".config/opencode/skills/demo/SKILL.md"
    unreadable.chmod(0)
    try:
        allowed, kept = gate_user_legacy_plans(plans, tmp_path, rendered, written=True)
    finally:
        unreadable.chmod(0o644)

    assert allowed == []
    assert kept == {".config/opencode/skills/demo": "APM could not read it (Permission denied)"}
    assert unreadable.read_text(encoding="utf-8") == "# demo\n"


def test_a_linked_legacy_folder_is_walked_once_per_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """#6453 cost: the cleanup phase and the migration both ask about one folder; it is
    judged by one lstat walk and named once per command."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install import skill_path_migration

    elsewhere = tmp_path / "dotfiles" / "demo"
    elsewhere.mkdir(parents=True)
    (elsewhere / "SKILL.md").write_text("# demo\n", encoding="utf-8")
    folder = tmp_path / ".config" / "opencode" / "skills" / "demo"
    folder.parent.mkdir(parents=True)
    folder.symlink_to(elsewhere, target_is_directory=True)
    calls: list[str] = []
    real = os.lstat
    monkeypatch.setattr(os, "lstat", lambda p, *a, **k: calls.append(str(p)) or real(p, *a, **k))

    with invocation_scope():
        first = skill_path_migration.linked_user_legacy_folders(tmp_path, [_LEGACY])
        walked = len(calls)
        second = skill_path_migration.linked_user_legacy_folders(tmp_path, [_LEGACY])

    reason = f"it is a link to {elsewhere}"
    assert first == second == {".config/opencode/skills/demo": reason}
    assert 0 < walked <= len(folder.relative_to(tmp_path).parts)
    assert len(calls) == walked, "the second caller walked the folder again"
    said = " ".join(capsys.readouterr().out.split())
    assert said.count(f"Kept {folder}: {reason}.") == 1
    assert (elsewhere / "SKILL.md").read_text(encoding="utf-8") == "# demo\n"


def _link(link: Path, target: Path, kind: str) -> None:
    if kind == "symlink":
        link.symlink_to(target, target_is_directory=True)
        return
    if os.name != "nt":
        pytest.skip("junctions exist on Windows only")
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


@pytest.mark.parametrize("kind", ["symlink", "junction"])
@pytest.mark.parametrize("claim", ["posix", "mixed-separators"])
def test_the_cleanup_keeps_every_stale_claim_in_a_linked_legacy_folder(
    tmp_path: Path, capsys, kind: str, claim: str
) -> None:
    """#6453: the -g stale-file cleanup never deletes through a linked legacy folder,
    whatever separator a claim is spelled with (a Windows claim may mix them), and the
    kept claim keeps its lock entry. Negative control: an unlinked folder is not kept."""
    from types import SimpleNamespace

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.phases.cleanup import _keep_linked_user_legacy

    elsewhere = tmp_path / "dotfiles" / "demo"
    elsewhere.mkdir(parents=True)
    (elsewhere / "SKILL.md").write_text("# demo\n", encoding="utf-8")
    folder = tmp_path / ".config" / "opencode" / "skills" / "demo"
    folder.parent.mkdir(parents=True)
    _link(folder, elsewhere, kind)
    plain = tmp_path / ".config" / "opencode" / "skills" / "other"
    plain.mkdir()
    (plain / "SKILL.md").write_text("# other\n", encoding="utf-8")
    linked_claim = _LEGACY if claim == "posix" else _LEGACY.replace("demo/", "demo\\")
    plain_claim = ".config/opencode/skills/other/SKILL.md"
    ctx = SimpleNamespace(project_root=tmp_path, package_cleanup_retained={})
    prev = SimpleNamespace(
        deployed_file_hashes={linked_claim: "sha256:aa", plain_claim: "sha256:bb"}
    )
    deployed: list[str] = []

    with invocation_scope():
        kept = _keep_linked_user_legacy(ctx, {linked_claim, plain_claim}, deployed, prev, "demo")

    assert kept == {linked_claim}
    assert deployed == [linked_claim]
    assert ctx.package_cleanup_retained == {"demo": {linked_claim: "sha256:aa"}}
    said = " ".join(capsys.readouterr().out.split())
    assert said.count(f"Kept {folder}: it is a link to {elsewhere}.") == 1
    assert (elsewhere / "SKILL.md").read_text(encoding="utf-8") == "# demo\n"


def test_the_kept_line_names_a_windows_link_target_without_its_long_path_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows' readlink returns ``\\\\?\\C:\\...`` for a symlink or junction; the kept
    line names the target as the user wrote it (#6453, Windows gate run 49495225674)."""
    from apm_cli.install import skill_path_migration

    folder = tmp_path / ".config" / "opencode" / "skills" / "demo"
    folder.parent.mkdir(parents=True)
    folder.symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setattr(os, "readlink", lambda _path: "\\\\?\\C:\\dotfiles\\demo")

    reason = skill_path_migration._link_reason(tmp_path, folder)

    assert reason == "it is a link to C:\\dotfiles\\demo"
