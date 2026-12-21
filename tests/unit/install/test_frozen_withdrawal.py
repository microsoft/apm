"""A refused --frozen install withdraws only what this invocation wrote (#4309).

PROMISE: P-INV-I7 -- a failed command preserves durable state. Each case
fails without one tightening of the withdrawal owner: invocation-local
receipts, committed members protected, pre-existing directories kept, and an
accurate kept reason with a runnable next step.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.frozen_withdrawal import (
    WriteJournal,
    kept_lines,
    refusal_tip,
    withdraw_unrecorded_deployments,
)
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]


def _lock(*claims: str) -> LockFile:
    lock = LockFile(lockfile_version="1", apm_version="0.0.0")
    lock.add_dependency(
        LockedDependency(
            repo_url="https://github.com/o/r",
            resolved_ref="main",
            resolved_commit="a" * 40,
            depth=1,
            deployed_files=list(claims),
        )
    )
    return lock


def _write(root: Path, rel: str, text: str = "content\n") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")
    return path


def _receipt(path: Path) -> dict[str, str]:
    return {path.resolve().as_posix(): compute_file_hash(path)}


def _withdraw(root: Path, candidate: LockFile, unclaimed: set[str], **kwargs):
    defaults = {"committed_paths": (), "deploy_root": root, "user_scope": False}
    return withdraw_unrecorded_deployments([candidate], unclaimed, **{**defaults, **kwargs})


def test_a_file_a_previous_install_receipted_is_kept(tmp_path: Path) -> None:
    old = _write(tmp_path, ".claude/skills/old/SKILL.md")
    receipts = _receipt(old)  # written and receipted before this invocation
    journal = WriteJournal(receipts=receipts, directories=frozenset())

    outcome = _withdraw(
        tmp_path,
        _lock(".claude/skills/old/SKILL.md"),
        {".claude/skills/old/SKILL.md"},
        journal=journal,
        receipts_after=receipts,
    )

    assert old.is_file()
    assert outcome.removed == []
    assert outcome.kept == {".claude/skills/old/SKILL.md": "adopted"}


def test_a_committed_member_is_never_removed(tmp_path: Path) -> None:
    member = _write(tmp_path, ".claude/skills/ex/SKILL.md")
    new = _write(tmp_path, ".claude/skills/ex/new.md")
    journal = WriteJournal(receipts={}, directories=frozenset())

    outcome = _withdraw(
        tmp_path,
        _lock(".claude/skills/ex", ".claude/skills/ex/SKILL.md", ".claude/skills/ex/new.md"),
        {".claude/skills/ex", ".claude/skills/ex/new.md"},
        committed_paths=(".claude/skills/ex/SKILL.md",),
        journal=journal,
        receipts_after={**_receipt(member), **_receipt(new)},
    )

    assert member.is_file()
    assert not new.exists()
    assert outcome.removed == [".claude/skills/ex/new.md"]


def test_only_directories_this_invocation_created_are_removed(tmp_path: Path) -> None:
    (tmp_path / ".claude" / "skills").mkdir(parents=True)
    journal = WriteJournal(
        receipts={}, directories=frozenset_of_dirs(tmp_path, (".claude", ".claude/skills"))
    )
    created = _write(tmp_path, ".claude/skills/x/deep/SKILL.md")

    _withdraw(
        tmp_path,
        _lock(".claude/skills/x"),
        {".claude/skills/x"},
        journal=journal,
        receipts_after=_receipt(created),
    )

    assert not (tmp_path / ".claude/skills/x").exists()
    assert (tmp_path / ".claude/skills").is_dir()


def frozenset_of_dirs(root: Path, rels: tuple[str, ...]) -> frozenset[str]:
    return frozenset(
        {root.resolve().as_posix(), *((root / rel).resolve().as_posix() for rel in rels)}
    )


def test_each_kept_reason_is_named_with_a_next_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adopted = _write(tmp_path, ".claude/skills/adopted/SKILL.md")
    edited = _write(tmp_path, ".claude/skills/edited/SKILL.md")
    stuck = _write(tmp_path, ".claude/skills/stuck/SKILL.md")
    claims = {f".claude/skills/{name}/SKILL.md" for name in ("adopted", "edited", "stuck")}
    after = {
        **_receipt(adopted),
        edited.resolve().as_posix(): "sha256:" + "0" * 64,  # written, then edited
        **_receipt(stuck),
    }
    real_unlink = Path.unlink

    def _unlink(path: Path, *args, **kwargs) -> None:
        if path.name == "SKILL.md" and path.parent.name == "stuck":
            raise PermissionError("locked")
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _unlink)

    outcome = _withdraw(
        tmp_path,
        _lock(*sorted(claims)),
        claims,
        journal=WriteJournal(receipts=_receipt(adopted), directories=frozenset()),
        receipts_after=after,
    )

    assert kept_lines(outcome.kept) == [
        "  - Kept .claude/skills/adopted/SKILL.md: already on disk before this install "
        "(not written by it). Delete or move it aside if it is not yours to keep, then "
        "run 'apm install --frozen' to retry the frozen install.",
        "  - Kept .claude/skills/edited/SKILL.md: edited after this install wrote it. "
        "Move it aside, then run 'apm install --frozen' to retry the frozen install.",
        "  - Kept .claude/skills/stuck/SKILL.md: could not be removed. Delete it, then "
        "run 'apm install --frozen' to retry the frozen install.",
    ]
    assert adopted.is_file() and edited.is_file() and stuck.is_file()
    assert refusal_tip(outcome.kept).startswith(
        "Tip: the other unrecorded files were removed again and apm.lock.yaml is unchanged."
    )
    assert refusal_tip({}) == (
        "Tip: the unrecorded files were removed again and apm.lock.yaml is unchanged. "
        "Run 'apm install --no-frozen' to record what this install deployed in apm.lock.yaml "
        "(keeping --root DIR or --global if specified), then commit "
        "the deployed files and apm.lock.yaml."
    )


def test_a_user_scope_refusal_tip_names_the_global_install_it_runs(tmp_path: Path) -> None:
    """Run verbatim at user scope, the printed command must reach the user lock (#7273):
    a user-scope refusal withdraws what it wrote, then names the -g install."""
    new = _write(tmp_path, ".claude/skills/new/SKILL.md")

    outcome = _withdraw(
        tmp_path,
        _lock(".claude/skills/new/SKILL.md"),
        {".claude/skills/new/SKILL.md"},
        user_scope=True,
        journal=WriteJournal(receipts={}, directories=frozenset()),
        receipts_after=_receipt(new),
    )
    tip = refusal_tip(outcome.kept, removed=bool(outcome.removed), user_scope=True)

    assert not new.exists()
    assert "Run 'apm install -g --no-frozen' to record what this install deployed" in tip, tip


@pytest.fixture(autouse=True)
def _path_operation_deletes(monkeypatch):
    """These cells patch Path.unlink/rmdir, as on Windows: no dir_fd, so no pinned deletes."""
    monkeypatch.setattr("os.supports_dir_fd", set())


def test_a_refused_frozen_install_leaves_the_personal_copy_it_would_retire(
    tmp_path: Path,
) -> None:
    """#6608 I7: under --frozen nothing is staged, so the personal retire queued for
    "after the lockfile commits" ran at once, before the frozen refusal, and deleted
    the clone's proven personal copy. Personal retire and publish wait for the frozen
    verdict, so a refused run leaves the copy as it was."""
    from types import SimpleNamespace

    from apm_cli.install.frozen_withdrawal import frozen_capture
    from apm_cli.install.harness_overlay import publish_personal

    copy = tmp_path / ".agents" / "skills" / "s" / "SKILL.md"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(b"the personal copy\n")
    retired: list[Path] = []

    def retire() -> None:
        retired.append(copy)
        copy.unlink()

    ctx = SimpleNamespace(personal_publish=[retire])
    with frozen_capture(tmp_path / "apm.lock.yaml"):
        publish_personal(ctx)

    assert retired == []
    assert copy.read_bytes() == b"the personal copy\n"


def test_an_accepted_frozen_install_runs_the_personal_retire_once(tmp_path: Path) -> None:
    """Control: an accepted frozen install retires as before, once, after its verdict;
    outside a frozen install the retire still runs at the lockfile commit."""
    from types import SimpleNamespace

    from apm_cli.install.frozen_withdrawal import frozen_capture
    from apm_cli.install.harness_overlay import publish_personal

    retired: list[str] = []
    frozen_copy, unfrozen_copy = tmp_path / "frozen.md", tmp_path / "unfrozen.md"
    for copy in (frozen_copy, unfrozen_copy):
        copy.write_text("personal\n", encoding="utf-8")

    def retire(name: str, copy: Path):
        return lambda: (retired.append(name), copy.unlink())

    with frozen_capture(tmp_path / "apm.lock.yaml") as withheld:
        publish_personal(SimpleNamespace(personal_publish=[retire("frozen", frozen_copy)]))
    assert retired == [] and frozen_copy.is_file()
    withheld.accept()
    withheld.accept()
    publish_personal(SimpleNamespace(personal_publish=[retire("unfrozen", unfrozen_copy)]))

    assert retired == ["frozen", "unfrozen"]
    assert not frozen_copy.exists() and not unfrozen_copy.exists()
