"""Executor of the TS (team-shape) rows: build the team, run the op, check the laws.

A row is one developer's clone (``tests/lifecycle/team_world.py``) whose
apm.yml declares the row's TEAM shape over two local skill packages, with the
member harness installed and its project folder present (so an undeclared team
autodetects it). Every op but ``install`` first installs; ``prune`` then drops
one dependency from apm.yml by hand. The measured command runs through
``tests/lifecycle/driver.py``, with the FAULT preload when the row names one.

The expectations are laws, not per-row exits, so one row holds on every ref
whatever that ref rules about an empty team (main refuses ``targets: []``; the
#6615 amendment accepts it). After the measured command:

- I8 / I9: the exit is 0, 1 or 2 and no traceback is printed; I6 ASCII;
- P-LAW-transaction.failed_command_preserves_state: a failed command leaves
  the checkout byte-identical;
- P-LAW-outcome.status_matches_state (``claims_hold``): a ``Removed <path>``
  line naming a harness output is absent afterwards, and an "apm.yml
  unchanged" line leaves apm.yml's bytes unchanged;
- team.noop_edit_keeps_declaration (``declaration_kept``): an op other than
  targets add/remove never changes the target declaration, and a targets
  edit that changes no team harness (add a member, remove an outsider)
  leaves apm.yml byte-identical;
- ``edit_lands``: a targets edit that exits 0 leaves exactly the requested
  team set in ``targets:``;
- I2: a successful command rerun (``install`` after ``uninstall``) changes
  nothing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver
from tests.lifecycle.generator.team_shape import TARGETS_OPS, TsRow, team_harnesses
from tests.lifecycle.partial_progress import designed_partial_progress, named_remedy, run_remedy
from tests.lifecycle.team_world import Dev, TeamWorld

Snapshot = Mapping[str, str]
PACKAGES = ("review", "lint")
DROPPED = "lint"  # the dependency uninstall and prune remove
TARGET_KEYS = ("target", "targets")
# ENOSPC on the lockfile's atomic rename (deps/lockfile.py -> utils/atomic_io.py).
LOCK_WRITE_FAULT = """
import os as _os

_real_replace = _os.replace


def _replace(src, dst, *args, **kwargs):
    if _os.path.basename(_os.fspath(dst)) == "apm.lock.yaml":
        raise OSError(28, "No space left on device", _os.fspath(dst))
    return _real_replace(src, dst, *args, **kwargs)


_os.replace = _replace
"""
# The personal layer's state folder (.git/apm: receipt, warned-edit record) refuses
# every write, as a read-only folder does for a non-root user (#6938 used chmod 0500).
PERSONAL_SAVE_FAULT = """
import builtins as _builtins
import errno as _errno
import io as _io
import os as _os

_real = (_os.replace, _os.rename, _os.open, _os.mkdir, _builtins.open)
_DIR = _os.sep + _os.path.join(".git", "apm")


def _personal(path):
    try:
        text = _os.fspath(path)
    except TypeError:
        return False
    text = text.decode() if isinstance(text, bytes) else text
    full = _os.path.abspath(text)
    return (_DIR + _os.sep) in full or full.endswith(_DIR)


def _deny(path):
    raise PermissionError(_errno.EACCES, "Permission denied", _os.fspath(path))


def _replace(src, dst, *args, **kwargs):
    if _personal(dst):
        _deny(dst)
    return _real[0](src, dst, *args, **kwargs)


def _rename(src, dst, *args, **kwargs):
    if _personal(dst):
        _deny(dst)
    return _real[1](src, dst, *args, **kwargs)


def _os_open(path, flags, *args, **kwargs):
    if flags & (_os.O_WRONLY | _os.O_RDWR | _os.O_CREAT) and _personal(path):
        _deny(path)
    return _real[2](path, flags, *args, **kwargs)


def _mkdir(path, *args, **kwargs):
    if _personal(path) and not _os.path.isdir(path):
        _deny(path)
    return _real[3](path, *args, **kwargs)


def _open(file, mode="r", *args, **kwargs):
    if isinstance(mode, str) and set(mode) & set("wax+") and _personal(file):
        _deny(file)
    return _real[4](file, mode, *args, **kwargs)


_os.replace, _os.rename, _os.open, _os.mkdir = _replace, _rename, _os_open, _mkdir
_builtins.open = _io.open = _open
"""
FAULTS: Mapping[str, str | None] = {
    "none": None,
    "lock-write": LOCK_WRITE_FAULT,
    "personal-init": PERSONAL_SAVE_FAULT,
    "personal-save": PERSONAL_SAVE_FAULT,
}
PERSONAL_FAULTS = ("personal-init", "personal-save")
# Law C's closed list of injected-fault switches names this preload marker.
FAULT_MARKER = "APM_TEST_PRELOAD_FAULT"
_REMOVED = re.compile(r"^\s*(?:\[.\]\s*)?Removed (?P<path>[^\s:]+)", re.MULTILINE)
_UNCHANGED_CLAIM = "apm.yml unchanged"
_COMPLETE = re.compile(r"^\s*\[[*+]\] [^\n]*\bcomplete\b", re.MULTILINE | re.IGNORECASE)


def declaration_text(team: str, member: str) -> str:
    """The apm.yml line(s) that spell *team*."""
    return {
        "explicit": f"targets: [{member}]\n",
        "empty": "targets: []\n",
        "omitted": "",
        "legacy-null": "target: null\n",
    }[team]


def manifest_text(team: str, member: str, packages: Sequence[str] = PACKAGES) -> str:
    deps = "".join(f"    - path: ./packages/{name}\n" for name in packages)
    return (
        f"name: team\nversion: 1.0.0\n{declaration_text(team, member)}dependencies:\n  apm:\n{deps}"
    )


def policy_text(policy: str, member: str) -> str | None:
    """The org policy the row runs under (``APM_POLICY_SOURCE``), blocking."""
    rule = {
        "none": None,
        "allow-list": f"allow:\n      - {member}\n",
        "enforce": f"enforce: {member}\n",
        "enforce-and-allow": f"enforce: {member}\n    allow:\n      - {team_harnesses()[1]}\n",
    }
    if rule[policy] is None:
        return None
    return (
        f'name: ts\nversion: "1.0"\nenforcement: block\ncompilation:\n  target:\n    {rule[policy]}'
    )


def named_harness(row: TsRow) -> str | None:
    member, outsider = team_harnesses()
    return {"none": None, "member": member, "outsider": outsider}[row.cell["NAMED"]]


def measured_argv(row: TsRow) -> tuple[str, ...]:
    op = row.cell["OP"]
    if op in TARGETS_OPS:
        return ("targets", op.removeprefix("targets-"), named_harness(row) or "")
    if op == "uninstall":
        return ("uninstall", f"./packages/{DROPPED}")
    return (op,)


def is_noop_edit(row: TsRow) -> bool:
    """A targets edit that changes no team harness: add a member or remove an outsider."""
    return (row.cell["OP"], row.cell["NAMED"]) in {
        ("targets-add", "member"),
        ("targets-remove", "outsider"),
    }


# --- laws: pure checks, each returns its violation lines -----------------------


EXCLUDE = ".git/info/exclude"


def state(dev: Dev) -> dict[str, str]:
    """The checkout snapshot plus APM's managed block in .git/info/exclude, the one file
    under .git APM writes for the personal layer (Dev.snapshot skips .git)."""
    import hashlib

    files = dev.snapshot()
    exclude = dev.project / EXCLUDE
    if exclude.is_file():
        files[EXCLUDE] = hashlib.sha256(exclude.read_bytes()).hexdigest()
    return files


def changed(before: Snapshot, after: Snapshot) -> list[str]:
    return sorted(path for path in {*before, *after} if before.get(path) != after.get(path))


def failed_command_preserves_state(exit_code: int, before: Snapshot, after: Snapshot) -> list[str]:
    if exit_code == 0:
        return []
    return [f"exit {exit_code} but changed {path}" for path in changed(before, after)]


def dropped_outputs(lock_text: str | None) -> tuple[str, ...]:
    """The deployed files the lockfile records for the dependency uninstall and prune drop."""
    data = yaml.safe_load(lock_text) if lock_text else None
    entries = data.get("dependencies") if isinstance(data, dict) else None
    return tuple(
        str(path)
        for entry in entries or ()
        if isinstance(entry, dict) and entry.get("local_path") == f"./packages/{DROPPED}"
        for path in entry.get("deployed_files") or ()
    )


def own_writes(row: TsRow, lock_text: str | None) -> tuple[str, ...]:
    """What the measured op may write: the manifest, the lockfile and its generated-file
    marking, plus the dropped dependency's recorded outputs for uninstall and prune."""
    owned = ("apm.yml", "apm.lock.yaml", ".gitattributes")
    if row.cell["OP"] in ("uninstall", "prune"):
        owned += dropped_outputs(lock_text)
    return owned


def harness_output_roots() -> frozenset[str]:
    """First path segments a harness deploys under, from ``KNOWN_TARGETS``."""
    roots = set()
    for target in KNOWN_TARGETS.values():
        roots.add(target.root_dir.split("/")[0])
        for primitive in target.primitives.values():
            if primitive.deploy_root:
                roots.add(primitive.deploy_root.split("/")[0])
    return frozenset(root for root in roots if root.startswith(".") and root not in (".", ".."))


def claims_hold(
    output: str, project: Path, yml_before: bytes, yml_after: bytes, exit_code: int = 0
) -> list[str]:
    """Every removal claim about a harness output and every apm.yml-unchanged claim
    holds, and a failed command prints no completion line."""
    roots = harness_output_roots()
    problems = []
    if exit_code != 0:
        problems += [
            f"exit {exit_code} but printed {m[0].strip()!r}" for m in _COMPLETE.finditer(output)
        ]
    for match in _REMOVED.finditer(output):
        path = match["path"].rstrip("/")
        if path.split("/")[0] in roots and (project / path).exists():
            problems.append(f"printed 'Removed {match['path']}' but {path} is still on disk")
    if _UNCHANGED_CLAIM in output and yml_before != yml_after:
        problems.append(f"printed '{_UNCHANGED_CLAIM}' but apm.yml changed")
    return problems


def declaration(text: str) -> dict[str, object]:
    data = yaml.safe_load(text) if text else None
    data = data if isinstance(data, dict) else {}
    return {key: data[key] for key in TARGET_KEYS if key in data}


def declaration_kept(row: TsRow, yml_before: str, yml_after: str) -> list[str]:
    if row.cell["OP"] not in TARGETS_OPS:
        old, new = declaration(yml_before), declaration(yml_after)
        return [] if old == new else [f"{row.cell['OP']} rewrote the declaration {old} -> {new}"]
    if is_noop_edit(row) and yml_before != yml_after:
        old, new = declaration(yml_before), declaration(yml_after)
        return [f"a no-op {' '.join(measured_argv(row))} rewrote apm.yml: {old} -> {new}"]
    return []


def edit_lands(row: TsRow, exit_code: int, yml_before: str, yml_after: str) -> list[str]:
    if exit_code != 0 or row.cell["OP"] not in TARGETS_OPS:
        return []
    old = declaration(yml_before).get("targets") or []
    name = named_harness(row)
    wanted = [n for n in old if n != name]
    if row.cell["OP"] == "targets-add":
        wanted = [*old, *([] if name in old else [name])]
    new = declaration(yml_after)
    if is_noop_edit(row) and not new.get("targets"):
        return []  # nothing declared stays nothing declared (declaration_kept judges bytes)
    if new.get("targets") != wanted or "target" in new:
        return [f"{' '.join(measured_argv(row))} exited 0 and left {new}, not targets: {wanted}"]
    return []


# QL ruling on compilation.target x targets: [] (#6968), per (TEAM, POLICY) on a
# plain install or update: True must refuse, False must succeed.
_POLICY_RULING = {
    ("empty", "enforce"): True,  # a declared [] fails enforce
    ("omitted", "enforce"): False,  # an undeclared selection passes
    ("legacy-null", "enforce"): False,
    ("empty", "allow-list"): False,  # the personal harness is judged by allow only
    # allow is judged under enforce too: the member is selected but not allowed
    **{
        (team, "enforce-and-allow"): True
        for team in ("explicit", "empty", "omitted", "legacy-null")
    },
}


def policy_refuses(row: TsRow) -> bool | None:
    """The ruling for *row*'s measured command: True refuse, False succeed, None no ruling."""
    refuses = _POLICY_RULING.get((row.cell["TEAM"], row.cell["POLICY"]))
    ops = ("install", "update") if refuses else ("install",)
    if refuses is None or row.cell["FAULT"] != "none" or row.cell["OP"] not in ops:
        return None
    return refuses


def policy_ruling(row: TsRow, exit_code: int) -> list[str]:
    """compilation.target policy against the team shape (QL ruling, #6968)."""
    refuses = policy_refuses(row)
    if refuses is None:
        return []
    if refuses and exit_code == 0:
        return [f"POLICY={row.cell['POLICY']} with TEAM={row.cell['TEAM']} exited 0, not refused"]
    if refuses is False and exit_code != 0:
        return [f"POLICY={row.cell['POLICY']} with TEAM={row.cell['TEAM']} exited {exit_code}"]
    return []


PERSONAL_EDIT = "my edit\n"


def edit_deployed(project: Path) -> list[str]:
    """Append a user edit to every deployed copy of the kept skill; their paths."""
    edited = []
    for path in sorted(project.rglob(f"skills/{PACKAGES[0]}/SKILL.md")):
        relative = path.relative_to(project).as_posix()
        if relative.split("/")[0] in ("packages", "apm_modules", ".git"):
            continue
        path.write_text(path.read_text(encoding="utf-8") + PERSONAL_EDIT, encoding="utf-8")
        edited.append(relative)
    return edited


def personal_failure_never_aborts_team(row: TsRow, exit_code: int, given_ok: bool) -> list[str]:
    """team.personal_failure_never_aborts_team (#6608 C3i): a personal-layer save that
    fails never fails an install or update the team set allows."""
    op = row.cell["OP"]
    if row.cell["FAULT"] not in PERSONAL_FAULTS or op not in ("install", "update"):
        return []
    first = op == "install" and row.cell["FAULT"] == "personal-init"
    if (not first and not given_ok) or row.cell["POLICY"].startswith("enforce"):
        return []
    if exit_code != 0:
        return [f"a failed personal-layer save aborted the team {op} (exit {exit_code})"]
    return []


def edits_kept(project: Path, edited: Mapping[str, bytes]) -> list[str]:
    """Law A: a file the user edited keeps its bytes."""
    problems = []
    for relative, data in edited.items():
        path = project / relative
        now = path.read_bytes() if path.is_file() else None
        if now != data:
            problems.append(
                f"the user-edited {relative} was {'deleted' if now is None else 'rewritten'}"
            )
    return problems


def output_contract(exit_code: int, stdout: str, stderr: str) -> list[str]:
    problems = [] if exit_code in (0, 1, 2) else [f"exit {exit_code} outside 0/1/2"]
    if "Traceback (most recent call last)" in stdout + stderr:
        problems.append("printed a traceback")
    if not (stdout.isascii() and stderr.isascii()):
        problems.append("printed non-ASCII output")
    return problems


# --- the row --------------------------------------------------------------------


@dataclass
class TsOutcome:
    row: TsRow
    argv: tuple[str, ...] = ()
    exit_code: int | None = None
    given: list[tuple[tuple[str, ...], int]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    asserted: list[str] = field(default_factory=list)
    evidence: str = ""
    edited: dict[str, bytes] = field(default_factory=dict)


def build_team(world: TeamWorld, tmp_path: Path, row: TsRow) -> Dev:
    member, outsider = team_harnesses()
    # A personal fault needs a personal layer: the outsider, installed in ana's home only.
    personal = row.cell["FAULT"] in PERSONAL_FAULTS
    ana = world.dev("ana", harness=(member, outsider) if personal else member)
    (ana.project / KNOWN_TARGETS[member].root_dir).mkdir(parents=True, exist_ok=True)
    ana.write(".gitignore", "apm_modules/\n")
    for name in PACKAGES:
        ana.write(f"packages/{name}/SKILL.md", f"---\nname: {name}\ndescription: {name}\n---\n")
    ana.write("apm.yml", manifest_text(row.cell["TEAM"], member))
    policy = policy_text(row.cell["POLICY"], member)
    if policy is not None:
        source = tmp_path / "org-policy.yml"
        source.write_text(policy, encoding="utf-8")
        ana.env["APM_POLICY_SOURCE"] = str(source)
    return ana


def _given(ana: Dev, row: TsRow, outcome: TsOutcome) -> None:
    # A first install measures install, except under personal-save, which needs a
    # deployed file to edit and an existing state folder.
    if row.cell["OP"] == "install" and row.cell["FAULT"] != "personal-save":
        return
    result = ana.apm("install")
    outcome.given.append((("install",), result.returncode))
    refused = _POLICY_RULING.get(("explicit", row.cell["POLICY"]))
    if row.cell["TEAM"] == "explicit" and not refused:  # a team set installs on every ref
        assert result.returncode == 0, (row.key, result.stdout[-800:], result.stderr[-800:])
    if row.cell["OP"] == "prune":
        kept = [name for name in PACKAGES if name != DROPPED]
        ana.write("apm.yml", manifest_text(row.cell["TEAM"], team_harnesses()[0], kept))
    if row.cell["FAULT"] == "personal-save":  # the edit makes install record a warned edit
        outcome.edited = {p: (ana.project / p).read_bytes() for p in edit_deployed(ana.project)}


def _failed_state(ana, row, exit_code, states, output, lock_before, outcome) -> list[str]:
    """A failed command keeps state, or (QL ruling on #6966) made designed partial
    progress: owned writes only, a named remedy, and that remedy converges in one run."""
    held = failed_command_preserves_state(exit_code, *states)
    if not held:
        return []
    remedy = named_remedy(output)
    rerun = run_remedy(remedy, run=lambda argv: ana.apm(*argv), snapshot=lambda: state(ana))
    if rerun is not None:
        outcome.asserted.append(f"named remedy apm {' '.join(rerun.argv)} converges")
    progress = designed_partial_progress(
        *states,
        own_writes=own_writes(row, lock_before),
        edited=(),
        failure_output=output,
        remedy=rerun,
    )
    return [*held, *progress] if progress else []


def execute(world: TeamWorld, tmp_path: Path, row: TsRow) -> TsOutcome:
    """Run *row* as one developer of *world* (the CLI runs through the lifecycle driver)."""
    outcome = TsOutcome(row)
    ana = build_team(world, tmp_path, row)
    _given(ana, row, outcome)
    manifest, lockfile = ana.project / "apm.yml", ana.project / "apm.lock.yaml"
    before, yml_before = state(ana), manifest.read_bytes()
    lock_before = lockfile.read_text(encoding="utf-8") if lockfile.is_file() else None
    outcome.argv = measured_argv(row)
    fault = FAULTS[row.cell["FAULT"]]
    if fault is not None:  # an injected fault is I7's to judge, not a refusal (Law C)
        ana.env[FAULT_MARKER] = "1"
    try:
        result = driver.run(ana, outcome.argv, preload=fault)
    finally:
        ana.env.pop(FAULT_MARKER, None)
    after, yml_after = state(ana), manifest.read_bytes()
    outcome.exit_code = result.returncode
    output = result.stdout + result.stderr
    outcome.evidence = f"argv={outcome.argv} exit={result.returncode}\n{output[-1500:]}"
    old_text, new_text = yml_before.decode("utf-8"), yml_after.decode("utf-8")
    checks = {
        "I8+I9+I6 exit contract, no traceback, ASCII": output_contract(
            result.returncode, result.stdout, result.stderr
        ),
        "P-LAW-transaction.failed_command_preserves_state": _failed_state(
            ana, row, result.returncode, (before, after), output, lock_before, outcome
        ),
        "P-LAW-outcome.status_matches_state": claims_hold(
            output, ana.project, yml_before, yml_after, result.returncode
        ),
        "team.noop_edit_keeps_declaration": declaration_kept(row, old_text, new_text),
        "targets edit lands": edit_lands(row, result.returncode, old_text, new_text),
        "compilation.target policy ruling (#6968)": policy_ruling(row, result.returncode),
        "team.personal_failure_never_aborts_team": personal_failure_never_aborts_team(
            row, result.returncode, outcome.given == [(("install",), 0)]
        ),
        "Law A: user edits kept": edits_kept(ana.project, outcome.edited),
    }
    for name, problems in checks.items():
        outcome.asserted.append(name)
        outcome.problems.extend(f"{name}: {line}" for line in problems)
    # uninstall converges through install, which only a ref that installs this team runs.
    rerun_ok = row.cell["OP"] != "uninstall" or outcome.given == [(("install",), 0)]
    if result.returncode == 0 and rerun_ok:
        rerun = ("install",) if row.cell["OP"] == "uninstall" else outcome.argv
        settled = state(ana)
        again = ana.apm(*rerun)
        outcome.asserted.append("I2 rerun no-op")
        drift = changed(settled, state(ana))
        if again.returncode != 0 or drift:
            outcome.problems.append(
                f"I2: rerun {rerun} exited {again.returncode} and changed {drift[:10]}"
            )
    return outcome
