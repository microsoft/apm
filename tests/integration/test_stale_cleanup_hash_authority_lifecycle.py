"""Stale cleanup deletes only files whose recorded hash matches (#3663).

A lockfile row without a recorded content hash proves nothing about who
wrote a file. On a fresh clone without receipts, a lockfile that claims a
user's own skill and instruction must not make install or uninstall delete
them; both commands route through the same cleanup gate. A matching
lockfile hash is no authority either: deletion needs a local receipt or the
locked render (#3701). Once the locked render runs without them and no receipt
names them, install drops those claims and keeps the files (#5865), so uninstall
finishes without touching them.
"""

from __future__ import annotations

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._lockfile_chain_kit import (
    build_kit,
    fresh_clone,
    git,
    output,
    write,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
]

_USER_SKILL = ".claude/skills/mine/SKILL.md"
_USER_INSTRUCTION = ".github/instructions/mine.instructions.md"
_SKILL_BYTES = b"---\nname: mine\ndescription: mine\n---\nMine.\n"
_INSTRUCTION_BYTES = b"---\napplyTo: '**'\n---\nMine.\n"


def _claim_user_files_without_hashes(project) -> None:
    lock = load_yaml(project / "apm.lock.yaml")
    entry = next(dep for dep in lock["dependencies"] if dep["repo_url"] == "test/kit")
    entry["deployed_files"].extend([".claude/skills/mine", _USER_SKILL, _USER_INSTRUCTION])
    dump_yaml(lock, project / "apm.lock.yaml")


def _assert_user_files_kept(project) -> None:
    assert (project / _USER_SKILL).read_bytes() == _SKILL_BYTES
    assert (project / _USER_INSTRUCTION).read_bytes() == _INSTRUCTION_BYTES


def test_unhashed_lock_claims_never_delete_user_files(tmp_path, apm_binary_path) -> None:
    kit = build_kit(tmp_path, apm_binary_path, targets=("copilot", "claude"))
    clone = fresh_clone(kit, "clone")
    write(clone / _USER_SKILL, _SKILL_BYTES.decode("ascii"))
    write(clone / _USER_INSTRUCTION, _INSTRUCTION_BYTES.decode("ascii"))
    _claim_user_files_without_hashes(clone)
    git(clone, kit.env, "add", "--all")
    git(clone, kit.env, "commit", "-m", "user files claimed by a hand-edited lock")

    installed = kit.run("install", "--no-policy", cwd=clone)
    text = output(installed)
    assert installed.returncode == 0, text
    _assert_user_files_kept(clone)
    lock = (clone / "apm.lock.yaml").read_text(encoding="utf-8")
    for path in (_USER_SKILL, _USER_INSTRUCTION):
        assert (
            text.count(
                f"Dropped lock claim for {path}: APM did not write it; the file is kept. Delete it if you no longer need it."
            )
            == 1
        ), text
        assert path not in lock, lock

    removed = kit.run("uninstall", "test/kit", cwd=clone)
    assert removed.returncode == 0, output(removed)
    _assert_user_files_kept(clone)
    assert "test/kit" not in (clone / "apm.yml").read_text(encoding="utf-8")
