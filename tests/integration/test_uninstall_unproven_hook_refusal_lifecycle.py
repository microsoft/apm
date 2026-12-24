"""Uninstall refuses, before any change, a hook entry it cannot prove it wrote (R94b, #5593).

PROMISE: P-LAW-transaction.failed_command_preserves_state + P-LAW-ownership.preserve_unowned
-- when a removed package's merged hook entry was edited (S2), its apm-hooks.json
record is missing (S4), or a user's byte-identical twin carries no marker, uninstall
refuses first: exit 1, one named line, and the config, sidecar, apm.yml and
apm.lock.yaml byte-identical; once the user resolves it the same uninstall completes.
CELL: OP=uninstall PRIM=hook(merged) SCOPE={project,user} TGT=_MERGE_HOOK_TARGETS
STATE={edited (S2), record missing (S4), unmarked twin}
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.integration.test_hook_unproven_entry_notice_lifecycle import (
    _CELLS,
    _add_twin,
    _claimed_scripts,
    _hook_package,
    _Scoped,
    _text,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-transaction.failed_command_preserves_state",
        "P-LAW-ownership.preserve_unowned",
        "P-INV-I7",
        "P-INV-I8",
    ),
]


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _uninstall_state(cell: _Scoped) -> tuple:
    """apm.yml, apm.lock.yaml, the sidecar and every deployed file, byte for byte."""
    config_root = cell.world.isolated.config_root if cell.user else cell.world.project
    files = (cell.config, cell.sidecar, config_root / "apm.yml", config_root / "apm.lock.yaml")
    return (
        tuple(path.read_bytes() if path.exists() else None for path in files),
        _tree(cell.config.parent),
        _tree(config_root),
    )


def _uninstall(cell: _Scoped, *extra: str):
    """``apm uninstall`` at the cell's scope, whatever its exit code."""
    if cell.user:
        return cell.world.apm(
            "uninstall", "-g", cell.spec, *extra, cwd=cell.world.isolated.home, expect=None
        )
    return cell.world.apm("uninstall", cell.spec, *extra, expect=None)


def _assert_uninstall_refused(cell: _Scoped, notice: str) -> None:
    before = _uninstall_state(cell)

    preview = _uninstall(cell, "--dry-run")
    assert preview.returncode == 1, _text(preview)
    assert _uninstall_state(cell) == before
    result = _uninstall(cell)

    text = _text(result)
    assert result.returncode == 1, "uninstall did not refuse an unproven entry: " + text
    assert text.count(notice) == 1 and "(command: " in text, text
    assert "APM no longer manages it" not in text, text
    assert "managed hook cleanup is incomplete" in text, text
    # #5602 review: the printed retry keeps the cell's scope, so following it works.
    retry = f"apm uninstall -g {cell.spec}" if cell.user else f"apm uninstall {cell.spec}"
    assert f"then run '{retry}'" in text, text
    assert _uninstall_state(cell) == before
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    doc[_MERGE_HOOK_TARGETS[cell.target].event_container_key] = {}
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    retried = _uninstall(cell)
    assert retried.returncode == 0, _text(retried)


@pytest.mark.parametrize(("target", "scope"), _CELLS)
def test_uninstall_refuses_an_edited_entry(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """S2: refused before any change, named; rerun after the fix completes."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    cell.edit_entry()
    _assert_uninstall_refused(cell, f"Cannot remove a hook entry in {cell.shown} that matches ")


@pytest.mark.parametrize(("target", "scope"), _CELLS)
def test_uninstall_refuses_an_entry_whose_ownership_record_is_deleted(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """S4: refused before any change, named; rerun after the fix completes."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    cell.sidecar.unlink()
    _assert_uninstall_refused(
        cell, f"Cannot remove a hook entry in {cell.shown} that runs p's former"
    )


def test_a_users_twin_survives_uninstall(tmp_path: Path, apm_binary_path: Path) -> None:
    """R189 (v0.39.2 contract): the user's unmarked byte-identical twin is no refusal.

    Uninstall completes (exit 0): only APM's proven copy goes, the twin stays
    (R135, named once by rule F), and apm.yml and the lock lose p.
    """
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    twin = _add_twin(cell)

    result = _uninstall(cell)

    text = _text(result)
    assert result.returncode == 0, text
    assert "Cannot remove" not in text and "Uninstall stopped" not in text, text
    assert (
        text.count(
            f"PreToolUse/Bash hook entry in {cell.shown} that runs a script of the removed package"
        )
        == 1
    ), text  # named once (rule F, R189c owner)
    remaining = json.loads(cell.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert remaining == [twin], text
    manifest = load_yaml(cell.world.project / "apm.yml")
    assert cell.spec not in ((manifest.get("dependencies") or {}).get("apm") or []), text
    # #5694 (R126, an intended change from v0.39.2): p's own approval goes with it.
    assert cell.spec not in ((manifest.get("executables") or {}).get("allow") or {}), manifest
    assert text.count(f"Removed approval for {cell.spec} from executables.allow") == 1, text


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_users_twin_of_a_former_version_never_refuses_uninstall(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """R189c: S2 refuses only an entry a LIVE record claims and APM cannot prove.

    The user copies p's v1 entry; p v1.1 is reinstalled, so the sidecar records
    only v1.1's entry, which proves its own copy on disk. The v1 twin is then
    claimed by no record: uninstall completes (exit 0), names the twin once
    (rule F) and leaves it byte-identical.
    """
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", scope)
    twin = _add_twin(cell)
    hook_file = cell.package / ".apm" / "hooks" / "p.json"
    hook_file.write_text(
        hook_file.read_text(encoding="utf-8").replace("p.sh", "p.sh v1.1"), encoding="utf-8"
    )
    cell.apm("install")
    entries = json.loads(cell.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert entries.count(twin) == 1 and len(entries) == 2, entries
    assert "v1.1" in cell.sidecar.read_text(encoding="utf-8")
    assert json.dumps(twin["hooks"]) not in cell.sidecar.read_text(encoding="utf-8")  # no stale

    result = _uninstall(cell)

    text = _text(result)
    assert result.returncode == 0, text
    assert "Cannot remove" not in text and "Uninstall stopped" not in text, text
    assert (
        text.count(
            f"PreToolUse/Bash hook entry in {cell.shown} that runs a script of the removed package"
        )
        == 1
    ), text  # named once (rule F, R189c owner)
    remaining = json.loads(cell.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert remaining == [twin], text
    config_root = cell.world.isolated.config_root if cell.user else cell.world.project
    manifest = load_yaml(config_root / "apm.yml")
    assert cell.spec not in ((manifest.get("dependencies") or {}).get("apm") or []), text


def test_a_users_entry_running_nothing_of_p_beside_its_proven_entry_is_kept_and_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """S27 (QL, R126 rebind of the R189c negative): an unmarked entry in p's slot that runs
    none of p's paths is the user's (one provenance owner with audit): uninstall removes
    p's proven entry, keeps the user's byte-identical and names it once. The refusing
    sibling (an entry still running p's script) is test_hook_unproven_entry_notice_
    lifecycle::test_a_users_own_entry_in_a_deleted_entrys_slot_never_blocks_uninstall
    [edited-copy]."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "bash ./tools/mine.sh"}]}
    doc["hooks"]["PreToolUse"].append(mine)
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    result = _uninstall(cell)

    text = _text(result)
    assert result.returncode == 0, text
    assert text.count(f"Kept a hook entry in {cell.shown} in _local/p's former") == 1, text
    assert json.loads(cell.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"] == [mine]


def test_a_trust_lockfile_refusal_prints_a_retry_that_keeps_the_flag(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5677 review (R94b): an `uninstall --trust-lockfile` refused over p's edited entry,
    with no receipt, source or checkout left, prints a retry that keeps the flag; run
    unchanged after the fix, it completes (without the flag the evidence checks refuse)."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    cell.edit_entry()
    for receipts in cell.world.isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)
    shutil.rmtree(cell.package)
    shutil.rmtree(cell.world.project / "apm_modules", ignore_errors=True)
    before = _uninstall_state(cell)

    refused = _uninstall(cell, "--trust-lockfile")

    text = _text(refused)
    assert refused.returncode == 1, text
    printed = re.findall(r"then run '([^']+)'", text)
    assert printed == [f"apm uninstall {cell.spec} --trust-lockfile"], text
    assert _uninstall_state(cell) == before
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    doc[_MERGE_HOOK_TARGETS[cell.target].event_container_key] = {}  # the named fix
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    retried = cell.world.apm(*shlex.split(printed[0])[1:], expect=None)

    assert retried.returncode == 0, _text(retried)
    manifest = load_yaml(cell.world.project / "apm.yml")
    assert cell.spec not in ((manifest.get("dependencies") or {}).get("apm") or []), manifest


def test_uninstall_refuses_a_survivors_linked_hook_config_first(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5602 review: uninstalling an instruction-only package while the surviving hook
    package's .claude/settings.json is a link refuses before any change, because the hook
    sync reads every config a record names: exit 1, named once, nothing changed."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    other = cell.world.project / "vendor" / "a"
    (other / ".apm" / "instructions").mkdir(parents=True)
    (other / "apm.yml").write_text("name: a\nversion: 1.0.0\n", encoding="utf-8")
    (other / ".apm" / "instructions" / "a.instructions.md").write_text("---\n---\nA.\n")
    cell.manifest([cell.spec, "./vendor/a"])
    cell.apm("install")
    real = cell.world.isolated.work_root / "settings-real.json"
    os.replace(cell.config, real)
    os.symlink(real, cell.config)
    before, real_before = _uninstall_state(cell), real.read_bytes()

    result = cell.world.apm("uninstall", "./vendor/a", expect=None)

    text = _text(result)
    assert result.returncode == 1, text
    assert text.count("Preserved managed hook path: .claude/settings.json") == 1, text
    assert _uninstall_state(cell) == before and real.read_bytes() == real_before, text


def _legacy_leaf_markers(cell: _Scoped) -> None:
    """Rewrite p's sidecar and config markers to the leaf name older installs wrote."""
    for path in (cell.sidecar, cell.config):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace('"_local/p"', '"p"'), encoding="utf-8")
    assert '"p"' in cell.sidecar.read_text(encoding="utf-8"), "no marker was rewritten"


@pytest.mark.parametrize("kind", ["script", "inline"])
def test_uninstall_refuses_an_edited_entry_under_a_legacy_leaf_marker(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """#5602 AUD: an edited entry recorded under p's leaf marker is still p's, so removing p
    refuses and names it as edited. An inline entry has no script fallback, so without the
    leaf marker its uninstall would not refuse at all (class 1)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    cell = _Scoped(world, "claude", False, world.project / "vendor" / "p", "./vendor/p")
    _hook_package(cell.package)
    if kind == "inline":
        hook = cell.package / ".apm" / "hooks" / "p.json"
        hook.write_text(
            hook.read_text(encoding="utf-8").replace("bash ./scripts/p.sh", "echo p-inline"),
            encoding="utf-8",
        )
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.manifest([cell.spec])
    cell.apm("install")
    _legacy_leaf_markers(cell)
    needle = "p.sh" if kind == "script" else "p-inline"
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    hooks = [hook for entry in doc["hooks"]["PreToolUse"] for hook in entry["hooks"]]
    (edited,) = [hook for hook in hooks if needle in hook["command"]]
    edited["command"] += " strict"
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    _assert_uninstall_refused(cell, f"Cannot remove a hook entry in {cell.shown} that matches ")


def _user_script_spelled(cell: _Scoped, spelling: str) -> str:
    """p's deployed script as a -g command spells it, re-spelled with *spelling* for HOME."""
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    command = doc["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    script = next(word for word in shlex.split(command) if word.endswith("/p.sh"))
    home = str(cell.world.isolated.home)
    for prefix in ("${HOME}", "$HOME", "~", home):
        if script.startswith(prefix + "/"):
            return {"tilde": "~", "home-var": "$HOME"}[spelling] + script[len(prefix) :]
    raise AssertionError(f"p's -g script is not below HOME: {command}")


@pytest.mark.parametrize("spelling", ["tilde", "home-var"])
def test_a_user_scope_edit_running_p_script_refuses_however_home_is_spelled(
    tmp_path: Path, apm_binary_path: Path, spelling: str
) -> None:
    """N1 at -g (#5717 RT 46640251949): an edited -g entry that still runs p's deployed
    script, spelled with ~ or $HOME under another interpreter path, is p's edited entry
    (one provenance owner, resolved like R135): uninstall -g refuses before any change,
    names it once, and the retry after the fix completes."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "user")
    script = _user_script_spelled(cell, spelling)
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    entry = doc["hooks"]["PreToolUse"][0]
    entry["hooks"][0]["command"] = f"/bin/bash {script} --edited"
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    _assert_uninstall_refused(cell, f"Cannot remove a hook entry in {cell.shown} that matches ")


def test_a_user_scope_users_own_script_beside_p_is_kept_and_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """N1 at -g negative: the user's own '/bin/bash ~/my-hook.sh' in p's slot shares only
    the interpreter path: uninstall -g exits 0, removes p's proven entry, keeps the user's
    byte-identical and names it once."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "user")
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/bin/bash ~/my-hook.sh"}]}
    doc["hooks"]["PreToolUse"].append(mine)
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    result = _uninstall(cell)

    text = _text(result)
    assert result.returncode == 0, text
    assert "Cannot remove" not in text and "Uninstall stopped" not in text, text
    assert text.count(f"Kept a hook entry in {cell.shown}") == 1, text
    assert json.loads(cell.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"] == [mine]


_HOME_LOCKS = {
    "none": None,
    "minimal": 'lockfile_version: "1"\ndependencies: []\n',
    "header": (
        "lockfile_version: '4'\ngenerated_at: '2026-12-01T00:00:00+00:00'\n"
        "apm_version: 0.39.3\ndependencies: []\n"
    ),
    "targets": "lockfile_version: '4'\ntargets: [claude, cursor]\ndependencies: []\n",
    "flow": "flow",  # a HOME project installs a dependency, then uninstalls it (no lock left)
}


def _flow_empty_home_lock(cell: _Scoped) -> None:
    """A HOME project lock made empty by the CLI itself: install a dep, uninstall it."""
    home = cell.world.isolated.home
    other = cell.world.isolated.package_root / "o"
    write(other / "apm.yml", "name: o\nversion: 1.0.0\n")
    write(other / ".apm" / "instructions" / "o.instructions.md", "---\n---\nKeep.\n")
    dump_yaml(
        {"name": "home", "version": "1.0.0", "targets": [cell.target],
         "dependencies": {"apm": [str(other)]}},
        home / "apm.yml",
    )  # fmt: skip
    cell.world.apm("install", cwd=home)
    cell.world.apm("uninstall", str(other), cwd=home)


@pytest.mark.parametrize("home_lock", sorted(_HOME_LOCKS))
@pytest.mark.parametrize("target", ["claude", "cursor"])
def test_a_user_scope_edit_refuses_beside_an_empty_home_lock(
    tmp_path: Path, apm_binary_path: Path, target: str, home_lock: str
) -> None:
    """N2 follow-up (QL R-N2-severity, RT-HK 46646584861): a HOME project lock that records
    no dependency or root-local file deploys nothing into ~/.<target> hooks, so an edited -g
    p entry is still p's: uninstall -g refuses before any change (rc 1, named once), the
    edit keeps provenance (never the S27 user-entry path), the config, sidecar, -g apm.yml
    and lock, the HOME lock and p's script stay byte-identical, HOME's digest is unchanged
    and the -g lock keeps claiming the script (A11). 'none' is the control."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, "user")
    home = cell.world.isolated.home
    if home_lock == "flow":
        _flow_empty_home_lock(cell)  # uninstalling the last dependency deletes the lock
        # The CLI never leaves an empty lock behind: this flow lands in the 'none' state.
    elif _HOME_LOCKS[home_lock] is not None:
        (home / "apm.lock.yaml").write_text(_HOME_LOCKS[home_lock], encoding="utf-8")
    cell.edit_entry()
    config_root = cell.world.isolated.config_root
    watched = [cell.config, cell.sidecar, config_root / "apm.yml", config_root / "apm.lock.yaml"]
    watched.append(home / "apm.lock.yaml")
    scripts = _claimed_scripts(cell)
    assert scripts, "p deployed no script to keep claimed"
    rows = _script_rows(config_root / "apm.lock.yaml", scripts)
    before = {path: path.read_bytes() if path.exists() else None for path in watched}
    script_bytes = {rel: (home / rel).read_bytes() for rel in scripts}
    digest = _tree(home)

    result = _uninstall(cell)

    text = _text(result)
    assert result.returncode == 1, text
    assert text.count("Cannot remove a hook entry") == 1, text
    assert "APM cannot prove it wrote it" in text, text
    assert "APM has no record of writing this entry" not in text, (
        text
    )  # never the S27 user-entry notice
    assert {path: path.read_bytes() if path.exists() else None for path in watched} == before
    assert {rel: (home / rel).read_bytes() for rel in scripts} == script_bytes
    assert _script_rows(config_root / "apm.lock.yaml", scripts) == rows  # A11
    assert _tree(home) == digest


def _script_rows(lock_path: Path, scripts: list[str]) -> dict:
    """Every -g lock row naming p's scripts: deployed list, hash and ledger value."""
    text = lock_path.read_text(encoding="utf-8")
    rows = {rel: [line.strip() for line in text.splitlines() if rel in line] for rel in scripts}
    assert all(rows.values()), rows
    return rows
