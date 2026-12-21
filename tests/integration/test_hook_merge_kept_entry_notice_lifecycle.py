"""An unrecorded hook entry on install or update: adopted if exact, else named once (#5642).

PROMISE: P-LAW-ownership.preserve_unowned + P-LAW-outcome.status_matches_state --
when ``apm-hooks.json`` is missing or unreadable, a reinstall or update cannot
prove an earlier merged entry is APM's. R135 (amends R94c): an unmarked entry
byte-identical to the one the package renders, running a script the package
claims in the lock, in the same config, is adopted, never duplicated. Anything
weaker is kept, and the config is named once by #5599's R133 file-level line
(``unrecorded_entry_notices``) with a remedy and no package attribution, never
a raw logger WARNING; the exit code is unchanged (R132r). A rerun changes no
bytes (R106-3a I2) and is silent once the record is rewritten (QL). With no
evidence (no record, no claim) the user's entries stay silently (R133 (2)).
CELL: OP={install,update(git, moved commit)} PRIM=hook(merged) SCOPE={project,user} TGT=_MERGE_HOOK_TARGETS
PROV={sidecar-missing,sidecar-corrupt} x {exact twin, near match (args, one byte, unclaimed)}.
Copilot hooks are one file per package, not merged: out of this record (PGM ruling).
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, tree_digest, write
from tests.integration.test_hook_unproven_entry_notice_lifecycle import (
    _USER_TARGETS,
    _claimed_scripts,
    _hook_package,
    _Scoped,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-outcome.status_matches_state",
    ),
]

_PROVS = ("missing", "corrupt")
# `apm update` of a local-path package is a no-op that never re-merges hooks; the
# update cells publish a git package and move its commit instead.
_OPS = ("install",)
# Cursor refuses an unreadable apm-hooks.json before merging, shipped since v0.39.2
# (7c7f7993 hook_cursor_preflight.py:26-37): pinned by its own cell below.
_REFUSED = {("cursor", "corrupt")}
_TARGET_PROVS = [
    (target, prov)
    for target in sorted(_MERGE_HOOK_TARGETS)
    for prov in _PROVS
    if (target, prov) not in _REFUSED
]
_CELLS = [
    *((target, "project", prov, op) for target, prov in _TARGET_PROVS for op in _OPS),
    *(
        (target, "user", "corrupt", "install")
        for target in _USER_TARGETS
        if (target, "corrupt") not in _REFUSED
    ),
]
_REMEDY = "Remove any hook entry you no longer want from it yourself."


def _ship(root: Path, events: dict) -> None:
    write(root / ".apm" / "hooks" / "p.json", json.dumps({"hooks": events}))


def _bash(command: str) -> list:
    return [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]


def _run(cell: _Scoped, op: str):
    return cell.apm("update", "--yes") if op == "update" else cell.apm(op)


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _assert_kept_named_once(result, cell: _Scoped, state: str = "has no record of it") -> str:
    """R133 class 3: exit 0, ONE file-level [!] naming the config, no package, a remedy.

    R151: the line describes the state when the command ends; a merge rewrites
    apm-hooks.json, which then exists and holds no record of the kept entries.
    """
    text = _text(result)
    assert result.returncode == 0, text  # R132r: a housekeeping keep never changes the exit
    assert text.count(f"[!] Kept the hook entries in {cell.shown}: ") == 1, text
    assert (
        f"apm-hooks.json {state}, so APM cannot prove which hook entries APM wrote in "
        f"{cell.shown}; all kept. {_REMEDY}"
    ) in text, text
    assert "p's former" not in text, text  # no per-package attribution
    assert "WARNING" not in text and "Failed to read sidecar" not in text, text
    return text


def _assert_withheld_once(result, cell: _Scoped, prov: str, names: str = "p") -> str:
    """#7320: ONE [!] names the config, why it is unproven, and every package withheld."""
    text = _text(result)
    assert result.returncode == 0, text
    assert text.count(f"[!] Kept the hook entries in {cell.shown}: ") == 1, text
    state = "is unreadable" if prov == "corrupt" else "is missing"
    assert f"apm-hooks.json {state}, so APM cannot prove which hook entries" in text, text
    assert f"the new hooks of {names} were not added beside them" in text, text
    return text


def _root_bytes(cell: _Scoped) -> dict[str, bytes]:
    """Every file under the hook target's root: a withheld merge writes none (I5)."""
    root = cell.config.parent
    return {
        f.relative_to(root).as_posix(): f.read_bytes()
        for f in sorted(root.rglob("*"))
        if f.is_file()
    }


def _remove_entries(cell: _Scoped, *scripts: str) -> None:
    """The printed fix's first half: the user removes the old entries running *scripts*."""
    doc = json.loads(cell.config.read_text(encoding="utf-8"))

    def walk(node) -> None:
        if isinstance(node, list):
            node[:] = [i for i in node if not any(s in json.dumps(i) for s in scripts)]
        for child in node.values() if isinstance(node, dict) else node:
            if isinstance(child, (dict, list)):
                walk(child)

    walk(doc)
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _run_printed(cell: _Scoped, text: str):
    """The printed fix's second half, run exactly as printed (hints-executed rule)."""
    match = re.search(r"run '(apm [^']+)' again", text)
    assert match, text
    argv = shlex.split(match.group(1))
    return cell.world.apm(*argv[1:], cwd=cell.base if cell.user else None)


def _assert_converged(result, cell: _Scoped, *scripts: str) -> str:
    """One live entry per script, at v2, recorded; the lock's scripts are on disk (I1)."""
    assert result.returncode == 0, _text(result)
    rendered = cell.config.read_text(encoding="utf-8")
    for script in scripts:
        assert rendered.count(script) == 1, rendered
    assert rendered.count("--v2") == len(scripts), rendered
    assert "--v2" in cell.sidecar.read_text(encoding="utf-8")  # the record is rewritten
    claimed = _claimed_scripts(cell)
    assert claimed and all((cell.base / path).is_file() for path in claimed), claimed
    return rendered


def _break_record(cell: _Scoped, prov: str) -> None:
    if prov == "missing":
        cell.sidecar.unlink()
    else:
        cell.sidecar.write_text("{not json", encoding="utf-8")


def _drop_claims(lock: Path, prefix: str) -> None:
    """Remove every lock row or path naming *prefix*, keeping each row the codec writes whole."""

    def named(value) -> bool:
        if isinstance(value, str):
            return prefix in value
        return isinstance(value, dict) and any(
            isinstance(v, str) and prefix in v for v in value.values()
        )

    def prune(node):
        if isinstance(node, dict):
            return {
                k: prune(v) for k, v in node.items() if not (isinstance(k, str) and prefix in k)
            }
        if isinstance(node, list):
            return [prune(v) for v in node if not named(v)]
        return node

    before = load_yaml(lock)
    after = prune(before)
    assert after != before, before
    dump_yaml(after, lock)


def _assert_silent_rerun(result, cell: _Scoped, rendered: str) -> None:
    """I2: the first run rewrote the record; the rerun changes no byte and names nothing."""
    assert result.returncode == 0, _text(result)
    assert "Kept " not in _text(result), _text(result)
    assert cell.config.read_text(encoding="utf-8") == rendered


_ADOPT_CELLS = [
    *((target, "project", prov) for target, prov in _TARGET_PROVS),
    *(
        (target, "user", "corrupt")
        for target in _USER_TARGETS
        if (target, "corrupt") not in _REFUSED
    ),
]


@pytest.mark.parametrize("op", _OPS)
@pytest.mark.parametrize(("target", "scope", "prov"), _ADOPT_CELLS)
def test_same_version_reinstall_adopts_its_exact_twin(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str, prov: str, op: str
) -> None:
    """R135: the exact entry, its script claimed in the lock, is adopted: one entry, no notice."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    _break_record(cell, prov)  # missing: the lock still claims p's script

    result = _run(cell, op)

    assert result.returncode == 0, _text(result)
    assert "Kept " not in _text(result), _text(result)
    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("p.sh") == 1, rendered  # adopted, not duplicated
    record = cell.sidecar.read_text(encoding="utf-8")
    assert record.count("p.sh") == 1, record  # re-recorded once
    _assert_silent_rerun(_run(cell, op), cell, rendered)
    assert cell.sidecar.read_text(encoding="utf-8") == record


def test_one_byte_off_twin_is_not_adopted(tmp_path: Path, apm_binary_path: Path) -> None:
    """R135 near match: one byte off (an edited arg) is never adopted. Beside the unproven
    record it is kept byte for byte and named once, and the package's entry is not added
    beside it, so two copies never run (#7320, record 7890629604); the fix converges."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    cell.edit_entry()
    cell.sidecar.write_text("{not json", encoding="utf-8")
    edited = cell.config.read_bytes()
    before = _root_bytes(cell)

    text = _assert_withheld_once(cell.apm("install"), cell, "corrupt")

    assert cell.config.read_bytes() == edited, text  # kept, not adopted, not rewritten
    assert _root_bytes(cell) == before, text
    _remove_entries(cell, "p.sh")
    fixed = _run_printed(cell, text)
    assert fixed.returncode == 0, _text(fixed)
    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("p.sh") == 1 and " strict" not in rendered, rendered
    _assert_silent_rerun(cell.apm("install"), cell, rendered)


@pytest.mark.parametrize(("target", "scope", "prov", "op"), _CELLS)
def test_kept_entry_without_proof_is_named_once(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str, prov: str, op: str
) -> None:
    """A near match (new args) beside an unproven record: the earlier entry is kept and
    named once, and the new one is not added beside it, so two copies never run (#7320,
    record 7890629604). Removing the old entry and running the printed fix converges."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    _break_record(cell, prov)
    _ship(cell.package, {"PreToolUse": _bash("bash ./scripts/p.sh --v2")})
    before = _root_bytes(cell)

    text = _assert_withheld_once(_run(cell, op), cell, prov)

    assert _root_bytes(cell) == before, text  # no v2 entry, script or record (I5)
    _remove_entries(cell, "p.sh")
    rendered = _assert_converged(_run_printed(cell, text), cell, "p.sh")
    _assert_silent_rerun(_run(cell, op), cell, rendered)


@pytest.mark.parametrize("op", _OPS)
@pytest.mark.parametrize(("target", "prov"), _TARGET_PROVS)
def test_unattributed_entries_are_named_once_per_config(
    tmp_path: Path, apm_binary_path: Path, target: str, prov: str, op: str
) -> None:
    """R133 (1): with evidence APM wrote entries here but none per entry, one file-level line."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, "project")
    _ship(cell.package, {"PreToolUse": _bash("echo p-v1")})
    assert cell.apm("install").returncode == 0
    _break_record(cell, prov)  # missing: this machine recorded APM writing the config
    _ship(cell.package, {"PreToolUse": _bash("echo p-v2")})

    _assert_kept_named_once(_run(cell, op), cell)

    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("echo p-v1") == 1 and rendered.count("echo p-v2") == 1, rendered
    record = cell.sidecar.read_text(encoding="utf-8")
    assert "echo p-v2" in record and "echo p-v1" not in record, record  # no claim gained

    _assert_silent_rerun(_run(cell, op), cell, rendered)


@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_recorded_reinstall_names_nothing(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Control: with a readable record the old entry is proven, replaced, and nothing is kept."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, "project")
    _ship(cell.package, {"PreToolUse": _bash("bash ./scripts/p.sh --v2")})

    result = cell.apm("install")

    assert result.returncode == 0, _text(result)
    assert "Kept " not in _text(result), _text(result)
    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("p.sh") == 1 and "--v2" in rendered, rendered


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_first_install_over_user_entries_names_nothing(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """R133 (2): no record and no claim; the user's same-slot entries (matcherless too) stay silently."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.project / "vendor" / "p"
    cell = _Scoped(world, target, False, package, "./vendor/p")
    _hook_package(package)
    _ship(
        package,
        {
            "PreToolUse": _bash("bash ./scripts/p.sh"),
            "Stop": [{"hooks": [{"type": "command", "command": "bash ./scripts/p.sh stop"}]}],
        },
    )
    mine = {
        "PreToolUse": _bash("echo mine"),
        "Stop": [{"hooks": [{"type": "command", "command": "echo stop-mine"}]}],
    }
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.config.write_text(json.dumps({"hooks": mine}, indent=2) + "\n", encoding="utf-8")
    cell.manifest([cell.spec])

    result = cell.apm("install")

    text = _text(result)
    assert result.returncode == 0, text
    assert "Kept " not in text and "WARNING" not in text, text
    rendered = cell.config.read_text(encoding="utf-8")
    assert "echo mine" in rendered and "echo stop-mine" in rendered, rendered
    rerun = cell.apm("install")
    assert rerun.returncode == 0 and "Kept " not in _text(rerun), _text(rerun)
    assert cell.config.read_text(encoding="utf-8") == rendered


def test_two_packages_kept_in_one_config_share_one_line(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I9 + I7: two packages withheld in one config give ONE [!] naming both (#7320,
    record 7890629604): each keeps its earlier entry byte for byte, neither is silent."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    sibling = cell.world.project / "vendor" / "q"
    _hook_package(sibling, "q")
    cell.manifest([cell.spec, "./vendor/q"])
    assert cell.apm("install").returncode == 0
    cell.sidecar.write_text("{not json", encoding="utf-8")
    _ship(cell.package, {"PreToolUse": _bash("bash ./scripts/p.sh --v2")})
    write(
        sibling / ".apm" / "hooks" / "q.json",
        json.dumps({"hooks": {"PreToolUse": _bash("bash ./scripts/q.sh --v2")}}),
    )

    before = _root_bytes(cell)

    text = _assert_withheld_once(cell.apm("install"), cell, "corrupt", "p, q")

    assert _root_bytes(cell) == before, text  # both kept byte for byte, nothing recorded
    _remove_entries(cell, "p.sh", "q.sh")
    rendered = _assert_converged(_run_printed(cell, text), cell, "p.sh", "q.sh")
    _assert_silent_rerun(cell.apm("install"), cell, rendered)


@pytest.mark.parametrize(("target", "prov"), _TARGET_PROVS)
def test_update_to_a_new_commit_names_the_kept_entry_once(
    tmp_path: Path, apm_binary_path: Path, target: str, prov: str
) -> None:
    """A real update (the package's commit moves) beside an unproven record keeps the
    earlier entry, names it once and adds no copy beside it (#7320, record 7890629604);
    after the printed fix, the update reaches v2 with one live entry."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    spec = world.publish("p", lambda root, _name: _hook_package(root))
    repository = world.repos["p"]
    cell = _Scoped(world, target, False, repository.worktree, spec)
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.manifest([spec])
    cell.apm("install")
    assert "p.sh" in cell.config.read_text(encoding="utf-8"), "the hook did not deploy"
    lock = world.project / "apm.lock.yaml"
    before = lock.read_text(encoding="utf-8")
    _break_record(cell, prov)
    _ship(repository.worktree, {"PreToolUse": _bash("bash ./scripts/p.sh --v2")})
    head = world.factory.commit(repository, message="v2").sha

    kept = _root_bytes(cell)
    result = cell.apm("update", "--yes")

    after = lock.read_text(encoding="utf-8")
    assert head in after and head not in before, after  # the update moved the commit
    text = _assert_withheld_once(result, cell, prov)
    assert _root_bytes(cell) == kept, text  # no v2 entry, script or record (I5)
    _remove_entries(cell, "p.sh")
    fixed = _run_printed(cell, text)
    assert fixed.returncode == 0, _text(fixed)
    rendered = _assert_converged(cell.apm("update", "--yes"), cell, "p.sh")
    _assert_silent_rerun(cell.apm("update", "--yes"), cell, rendered)


def test_cursor_refuses_an_unreadable_record(tmp_path: Path, apm_binary_path: Path) -> None:
    """Shipped since v0.39.2: cursor refuses an unreadable apm-hooks.json; nothing changes."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "cursor", "project")
    cell.sidecar.write_text("{not json", encoding="utf-8")
    _ship(cell.package, {"PreToolUse": _bash("bash ./scripts/p.sh --v2")})
    before = tree_digest(cell.world.project)  # apm.yml, lock, config, record, every file

    result = cell.world.apm("install", expect=1)

    text = _text(result)
    assert result.returncode == 1, text  # the shipped refusal (v0.39.2)
    # The record is read by the strict config reader (B2 #5609): one named refusal (R126).
    shown = ".cursor/apm-hooks.json"
    assert text.count(f"Refusing to change {shown}: it is not valid JSON") == 1, text
    assert text.count(f"Fix or remove {shown}, then re-run.") == 1, text
    assert ".cursor/hooks.json" not in text, text
    assert tree_digest(cell.world.project) == before


@pytest.mark.parametrize("prov", _PROVS)
def test_adopted_twin_beside_a_user_entry_names_the_config_once(
    tmp_path: Path, apm_binary_path: Path, prov: str
) -> None:
    """R133 (QL ruling a): the twin is adopted, but an unattributable leftover entry still
    gets ONE file-level [!] (exit 0); the rerun is silent because run 1 rewrote the record."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    doc["hooks"].setdefault("PostToolUse", []).append(_bash("echo mine")[0])
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    _break_record(cell, prov)  # missing: the lock still claims p's script

    _assert_kept_named_once(cell.apm("install"), cell)

    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("p.sh") == 1 and "echo mine" in rendered, rendered  # twin adopted
    _assert_silent_rerun(cell.apm("install"), cell, rendered)


def test_twin_claimed_by_this_runs_deploy_is_adopted_in_run_one(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R135: a claim this run writes counts, so run 1 adopts and run 2 is a fixed point (I2)."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    lock = cell.world.project / "apm.lock.yaml"
    _drop_claims(lock, ".claude/hooks/p/")  # the prior lock no longer claims p's script
    cell.sidecar.write_text("{not json", encoding="utf-8")

    first = cell.apm("install")

    assert "[!] Kept" not in _text(first), _text(first)  # the approval [!] is unrelated
    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("p.sh") == 1, rendered  # adopted in run 1, the hook runs once
    assert ".claude/hooks/p/" in lock.read_text(encoding="utf-8")  # the claim is back
    state = (rendered, cell.sidecar.read_bytes(), lock.read_bytes())

    second = cell.apm("install")

    assert "[!] Kept" not in _text(second), _text(second)  # the approval [!] is unrelated
    after = (cell.config.read_text(encoding="utf-8"), cell.sidecar.read_bytes(), lock.read_bytes())
    assert after == state


def test_exact_twin_without_a_claimed_script_is_not_adopted(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R135 near match: a byte-identical twin that runs no claimed script stays, named once."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    _ship(cell.package, {"PreToolUse": _bash("echo p-hook")})
    cell.apm("install")
    cell.sidecar.write_text("{not json", encoding="utf-8")

    _assert_kept_named_once(cell.apm("install"), cell)

    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("echo p-hook") == 2, rendered  # not adopted: no script to claim
    _assert_silent_rerun(cell.apm("install"), cell, rendered)


def test_other_scopes_rendering_is_not_adopted(tmp_path: Path, apm_binary_path: Path) -> None:
    """R135 (3): an entry claimed only by the -g lock, pasted into the project config, stays."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    home = cell.world.isolated.package_root / "p"
    _hook_package(home)
    user = _Scoped(cell.world, "claude", True, home, str(home))
    user.config.parent.mkdir(parents=True, exist_ok=True)
    user.manifest([user.spec])
    user.apm("install")  # the -g lock claims .claude/hooks/p/ under $HOME
    entry = json.loads(user.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    doc["hooks"]["PreToolUse"].append(entry)
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    cell.sidecar.write_text("{not json", encoding="utf-8")

    _assert_kept_named_once(cell.apm("install"), cell)

    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("p.sh") == 2, rendered  # the project's own adopted, the -g one kept
    assert entry in json.loads(rendered)["hooks"]["PreToolUse"], rendered  # unchanged by run 1
    _assert_silent_rerun(cell.apm("install"), cell, rendered)


def test_twin_whose_own_script_is_unclaimed_is_not_adopted(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R135: the claim must cover the exact script the twin runs, not a sibling script."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    write(cell.package / ".apm" / "hooks" / "scripts" / "other.sh", "#!/bin/bash\nexit 0\n")
    cell.apm("install")  # other.sh is now claimed beside p.sh
    script = ".claude/hooks/p/scripts/p.sh"
    _drop_claims(cell.world.project / "apm.lock.yaml", script)  # p.sh alone loses its claim
    (cell.world.project / script).write_text("#!/bin/bash\necho mine\n", encoding="utf-8")
    cell.sidecar.write_text("{not json", encoding="utf-8")

    _assert_kept_named_once(cell.apm("install"), cell)

    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("p.sh") == 2, rendered  # not adopted: its own script is unclaimed


# Look-alikes whose script leaves the package root: #5565 drops them for every
# target with one [!] line, so they never reach the R135 adoption check.
_ESCAPING_TWINS = frozenset(
    {"bash ../.claude/hooks/p/scripts/p.sh", "bash ~/.claude/hooks/p/scripts/p.sh"}
)
_ESCAPE_LINE = "Hook path escapes package 'p'"


@pytest.mark.parametrize(
    "command",
    [
        "bash ../.claude/hooks/p/scripts/p.sh",  # (a) a ../ escape
        "bash .claude/hooks/p/scripts/p.sh.bak",  # (b) a longer name
        "bash x.claude/hooks/p/scripts/p.sh",  # (c) a prefixed segment
        "bash evil/.claude/hooks/p/scripts/p.sh",  # (d) a foreign parent
        "bash $TMPDIR/.claude/hooks/p/scripts/p.sh",  # (e) another variable's root
        "bash ~/.claude/hooks/p/scripts/p.sh",  # (e) the home root at project scope
    ],
)
def test_twin_running_a_lookalike_path_is_not_adopted(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """R135: only the claimed script as APM renders it adopts; a look-alike path never does."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    _ship(  # p.sh stays claimed through the real entry; the look-alike runs beside it
        cell.package,
        {"PreToolUse": _bash("bash ./scripts/p.sh"), "PostToolUse": _bash(command)},
    )
    first = cell.apm("install")
    cell.sidecar.write_text("{not json", encoding="utf-8")

    result = cell.apm("install")

    rendered = cell.config.read_text(encoding="utf-8")
    path = command.split(" ", 1)[1]
    if command in _ESCAPING_TWINS:
        # R126 (QL, regent R188): #5565 refuses the escaping twin before the kept-entry
        # pin; both outcomes refuse it. One escape line per run, and it is never
        # deployed, recorded or adopted, so no look-alike is left to keep or name.
        for run in (first, result):
            assert _text(run).count(_ESCAPE_LINE) == 1, _text(run)
        assert "Kept " not in _text(result), _text(result)
        assert path not in rendered, rendered
        assert path not in cell.sidecar.read_text(encoding="utf-8")
    else:
        _assert_kept_named_once(result, cell)
        assert rendered.count(path) == 2, rendered  # kept beside the fresh one
    _assert_silent_rerun(cell.apm("install"), cell, rendered)


def _drop_records_of(node, script: str):
    """*node* (a sidecar document) without any record naming *script*: a partial record."""
    if isinstance(node, list):
        return [_drop_records_of(i, script) for i in node if script not in json.dumps(i)]
    if isinstance(node, dict):
        return {k: _drop_records_of(v, script) for k, v in node.items()}
    return node


def test_a_twin_notice_then_a_withheld_package_share_one_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7324 review: in one install, p's unrecorded twin is named (a partial record holds
    only p's v1) and then q, with no record, is withheld in the same config. The install
    exits 0 and names q's withheld hooks (at 08e5c2a3: TypeError from the shared memo)."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    sibling = cell.world.project / "vendor" / "q"
    _hook_package(sibling, "q")
    cell.manifest([cell.spec, "./vendor/q"])
    assert cell.apm("install").returncode == 0
    v1_record = json.loads(cell.sidecar.read_text(encoding="utf-8"))
    _ship(cell.package, {"PreToolUse": _bash("bash ./scripts/p.sh --v2")})
    assert cell.apm("install").returncode == 0  # p's v2 entry is live
    # The record now proves only p's v1: p's live v2 entry is an unrecorded twin of its
    # fresh one, and q has no record at all.
    partial = _drop_records_of(v1_record, "q.sh")
    cell.sidecar.write_text(json.dumps(partial, indent=2) + "\n", encoding="utf-8")
    write(
        sibling / ".apm" / "hooks" / "q.json",
        json.dumps({"hooks": {"PreToolUse": _bash("bash ./scripts/q.sh --v2")}}),
    )

    result = cell.apm("install")

    text = _text(result)
    assert result.returncode == 0, text
    assert "Traceback" not in text and "TypeError" not in text, text
    assert "the new hooks of q were not added beside them" in text, text
    assert text.isascii(), text


def test_a_twin_notice_then_a_withheld_package_name_the_config_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7324 round 3 (I9): the twin notice, then a package withheld in the same config,
    give exactly ONE warning for the config: the later line restates the earlier one
    (at 56e2d484 the restated end state lost its kept entries and a second warning was
    added)."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    sibling = cell.world.project / "vendor" / "q"
    _hook_package(sibling, "q")
    cell.manifest([cell.spec, "./vendor/q"])
    assert cell.apm("install").returncode == 0
    v1_record = json.loads(cell.sidecar.read_text(encoding="utf-8"))
    _ship(cell.package, {"PreToolUse": _bash("bash ./scripts/p.sh --v2")})
    assert cell.apm("install").returncode == 0
    partial = _drop_records_of(v1_record, "q.sh")
    cell.sidecar.write_text(json.dumps(partial, indent=2) + "\n", encoding="utf-8")
    write(
        sibling / ".apm" / "hooks" / "q.json",
        json.dumps({"hooks": {"PreToolUse": _bash("bash ./scripts/q.sh --v2")}}),
    )

    result = cell.apm("install")

    text = _text(result)
    assert result.returncode == 0, text
    assert text.count(f"[!] Kept the hook entries in {cell.shown}: ") == 1, text
