"""apm list laws: properties of the command, not of a harness (#5754; #5745 P1, P2, P4).

PROMISE: P-LAW-list.read_only -- apm list, with any flag combination, changes no
file and never creates the APM home (source: tests/fixtures/lifecycle_bug_ledger/
property_catalog/list.read_only.json).

One world per law, on a target drawn from the registry (``harness_contract.
applicable``), never named. Every oracle compares parsed values (rule S137):
exit codes, ``list_oracle`` views of the JSON document and of the text table,
and the byte-identical durable tree. Absence checks scan exact tokens.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver, harness_contract, list_oracle
from tests.lifecycle.machines._list_observation import _shared_user_skills_root
from tests.lifecycle.scenarios._list_kit import Scene, _installed, _tree
from tests.lifecycle.world import World
from tests.utils.apm_launcher import apm_command, startup_env

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-list.read_only",
        "P-LAW-list.exit_contract",
        "P-LAW-list.audit_is_the_gate",
        "P-LAW-list.json_contract",
        "P-LAW-list.text_json_agree",
        "P-LAW-list.honesty_vocabulary",
        "P-LAW-list.extra_files",
        "P-PERF-list-imports",
    ),
]

BANNED = frozenset(
    [
        "loaded",
        "active",
        "allowed",
        "blocked",
        "enforced",
        "effective",
        "safe",
        "verified",
        "healthy",
        "trusted",
        "wins",
    ]
)


def _target() -> str:
    """The first registry target every list promise applies to at project scope."""
    return harness_contract.applicable("HC-LIST-01", harness_contract.PROJECT)[0][0]


@pytest.fixture
def scene(lifecycle_world: World) -> Scene:
    return _installed(lifecycle_world, _target(), harness_contract.PROJECT)


@pytest.fixture
def team_scene(lifecycle_world: World) -> Scene:
    """The scene with its target declared by the team (#6608): its copy is locked."""
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data["targets"] = [*(data.get("targets") or ()), _target()]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return _installed(lifecycle_world, _target(), harness_contract.PROJECT)


def _skill_file(scene: Scene) -> Path:
    for rel in scene.recorded():
        path = scene.deploy_root / rel
        if path.is_dir():
            return sorted(p for p in path.rglob("*") if p.is_file())[0]
    return scene.deploy_root / scene.recorded()[0]


def _folder(scene: Scene) -> Path | None:
    return next(
        (scene.deploy_root / rel for rel in scene.recorded() if (scene.deploy_root / rel).is_dir()),
        None,
    )


# -- P-LAW-list.read_only --------------------------------------------------------

_VIEWS = [
    (),
    ("-f", "json"),
    ("-v",),
    ("-g",),
    ("-g", "-f", "json"),
    ("no-such-item",),
    ("no-such-item", "-f", "json"),
    ("-t", _target()),
    ("-v", "-t", _target()),
    (".",),
    ("~",),
    ("./no-such-folder",),
    ("~/no-such-folder",),
]


# Where the update check stamps its last run, under HOME (utils/version_checker.py).
_UPDATE_STAMPS = (
    Path(".cache/apm/last_version_check"),
    Path("AppData/Local/apm/cache/last_version_check"),
)


@pytest.mark.parametrize("flags", _VIEWS, ids=lambda f: "-".join(f) or "default")
def test_list_writes_nothing_and_never_creates_the_apm_home(scene: Scene, flags) -> None:
    scene.world.env["APM_HOME"] = str(scene.world.root / "no-apm-home")
    # The install stamped the daily update check; without the stamp a check is due,
    # so a list that ran it would write the stamp again (#6315).
    for stamp in _UPDATE_STAMPS:
        (scene.world.home / stamp).unlink(missing_ok=True)
    before = _tree(scene.snapshot())
    result = scene.apm("list", *flags, expect=None)
    # The scene installs at project scope, so ~ (outside the project) holds no copy.
    missing = any("no-such" in flag or flag == "~" for flag in flags)
    assert result.returncode == (1 if missing else 0), result.stderr
    assert _tree(scene.snapshot()) == before
    assert not (scene.world.root / "no-apm-home").exists()


_WRITE_PROBE = """
import atexit, os, sys
WRITE = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
writes = []
def hook(event, args):
    if event != "open":
        return
    path, mode, flags = args
    if (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
        isinstance(flags, int) and flags & WRITE
    ):
        frame = sys._getframe(1)
        if not (frame and frame.f_code.co_filename.startswith("<frozen importlib")):
            writes.append(str(path))
sys.addaudithook(hook)
@atexit.register
def report_writes():
    os.write(2, ("\\nWRITES=" + repr(writes) + "\\n").encode())
"""


@pytest.mark.parametrize("flags", [(), ("-v",), ("-f", "json"), ("-t", _target()), (".",)])
def test_the_list_process_opens_nothing_for_writing(scene: Scene, flags) -> None:
    """I5 at the open() boundary: apm list itself opens no file for writing.

    The count journey's files_written=1 is the counter harness's own log; this
    probe has no harness, so any write here is apm list's.
    """
    env = startup_env(scene.world.env, _WRITE_PROBE, scene.world.root / "writes")
    child = subprocess.run(
        [*apm_command(instrumented=True), "list", *flags],
        cwd=scene.world.project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert child.returncode == 0, child.stderr
    found = [line for line in child.stderr.splitlines() if line.startswith("WRITES=")]
    assert len(found) == 1, child.stderr[-2000:]
    assert found[0] == "WRITES=[]", found[0]


# -- P-LAW-list.exit_contract / extra_files ----------------------------------------


def test_the_exit_code_never_depends_on_item_state(scene: Scene) -> None:
    file = _skill_file(scene)
    original = file.read_bytes()
    file.write_bytes(original + b"\nedit\n")
    assert scene.apm("list", expect=None).returncode == 0
    file.unlink()
    assert scene.apm("list", expect=None).returncode == 0
    file.write_bytes(original)
    folder = _folder(scene)
    if folder is not None:
        for depth in ("extra.md", "assets/extra.md", "assets/deep/extra.md"):
            extra = folder / depth
            extra.parent.mkdir(parents=True, exist_ok=True)
            extra.write_text("extra\n", encoding="utf-8")
            result = scene.apm("list", "-f", "json")
            states = list_oracle.json_view(result, "@apm_paths")
            assert states[os.path.realpath(folder)] == "modified", depth
            extra.unlink()
    assert scene.apm("list", "--format", "yaml", expect=None).returncode == 2


# -- P-LAW-list.audit_is_the_gate ----------------------------------------------


def test_list_observes_drift_and_audit_gates_it(scene: Scene) -> None:
    file = _skill_file(scene)
    file.write_bytes(file.read_bytes() + b"\ntamper\n")
    listed = scene.apm("list", "-f", "json")
    folder = _folder(scene)
    location = os.path.realpath(folder if folder is not None else file)
    assert list_oracle.json_view(listed, "@apm_paths")[location] == "modified"
    assert scene.apm("audit", "--ci", expect=None).returncode == 1


def _audit_findings(stdout: str) -> set[tuple[str, str]]:
    """``(kind, path)`` per finding: each failing check, and each drift entry by kind.

    Text output, because ``--ci -f json`` skips the drift replay.
    """
    found: set[tuple[str, str]] = set()
    kind = ""
    for line in stdout.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[0] == "[x]":
            found.add(("check", cells[1]))
            continue
        head = line.strip()
        if head.endswith("):") and " (" in head and line.startswith("  ") and "- " not in head:
            kind = head.partition(" (")[0]
        elif kind and head.startswith("- "):
            found.add((kind, head[2:].strip()))
    return found


def test_a_crlf_only_apm_copy_is_locked_and_audit_agrees(team_scene: Scene) -> None:
    """QL agreement cell (i): STATUS judges like install and audit (line endings normalized).

    Baseline-differential: the scene's audit already reports unrelated drift
    (hc-list.instructions.md, hc-list-review.prompt.md); the CRLF edit must add
    nothing to it, and list must still say locked.
    """
    baseline = team_scene.apm("audit", "--ci", expect=None)
    file = _skill_file(team_scene)
    text = file.read_bytes()
    if b"\r\n" in text or b"\n" not in text:
        pytest.skip("the installed file has no LF line endings to convert")
    file.write_bytes(text.replace(b"\n", b"\r\n"))
    folder = _folder(team_scene)
    location = os.path.realpath(folder if folder is not None else file)
    audited = team_scene.apm("audit", "--ci", expect=None)
    # (a) the same verdict; (b) the same set of findings (path + kind).
    assert audited.returncode == baseline.returncode, audited.stdout[-3000:]
    assert _audit_findings(audited.stdout) == _audit_findings(baseline.stdout)
    # (c) the CRLF-edited file appears nowhere in the audit output.
    edited = file.relative_to(team_scene.deploy_root).as_posix()
    assert edited not in baseline.stdout, "the probe file is already a baseline finding"
    assert edited not in audited.stdout
    # (d) list says locked for that copy.
    listed = team_scene.apm("list", "-f", "json")
    assert list_oracle.json_view(listed, "@apm_paths")[location] == "ok"
    statuses = {
        os.path.realpath(location_["path"]): location_["status"]
        for item in list_oracle.document(listed)["items"]
        for location_ in item["locations"]
    }
    assert statuses[location] == "locked"


def test_a_shared_root_personal_copy_is_personal_to_audit(scene: Scene) -> None:
    """#5955 (c), as reachable: a personal write into a root no team harness reads is
    receipted, never locked, kept out of git by APM's exclude block, and audit --ci
    classifies it as personal (under a team-read root a distinct output is withheld
    and an identical one is the team's).
    Negative controls: the same copy edited, or with its exclude line removed (git
    could commit it), is a finding again."""
    from apm_cli.install.overlay_state import exclude_pattern

    assert scene.personal
    file = _skill_file(scene)
    rel = file.relative_to(scene.deploy_root).as_posix()
    lock = (scene.world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert rel not in lock
    exclude = scene.world.project / ".git" / "info" / "exclude"
    line = exclude_pattern(rel)
    assert line in exclude.read_text(encoding="utf-8").splitlines()

    clean = scene.apm("audit", "--ci", expect=None)
    assert not {path for _, path in _audit_findings(clean.stdout)} & {rel}
    # I3: install --frozen shares the receipt-orphan predicate, so it agrees: the
    # proven personal copy is never a leftover it refuses on or removes.
    frozen = scene.apm("install", "--frozen", expect=None)
    assert rel not in frozen.stdout + frozen.stderr
    assert file.is_file(), frozen.stdout + frozen.stderr

    original = file.read_bytes()
    file.write_bytes(original + b"\nmy own edit\n")
    edited = scene.apm("audit", "--ci", expect=None)
    assert rel in {path for _, path in _audit_findings(edited.stdout)}
    file.write_bytes(original)

    kept = [entry for entry in exclude.read_text(encoding="utf-8").splitlines() if entry != line]
    exclude.write_text("\n".join(kept) + "\n", encoding="utf-8")
    exposed = scene.apm("audit", "--ci", expect=None)
    assert rel in {path for _, path in _audit_findings(exposed.stdout)}


_REMOVAL_TRAP = """
import os, shutil
_WATCH = {watch!r}
_LOG = {log!r}

def _watched(path):
    try:
        name = os.path.realpath(os.fspath(path))
    except TypeError:
        return False
    return any(name == watched or name.startswith(watched + os.sep) for watched in _WATCH)

def _trap(module, name):
    real = getattr(module, name)

    def trapped(path, *args, **kwargs):
        if kwargs.get("dir_fd") is None and _watched(path):
            with open(_LOG, "a", encoding="utf-8") as log:
                log.write(name + " " + os.fspath(path) + "\\n")
        return real(path, *args, **kwargs)

    setattr(module, name, trapped)

for _name in ("unlink", "remove", "rmdir", "rename", "replace"):
    _trap(os, _name)
_trap(shutil, "rmtree")
"""


def _personal_state(file: Path, receipt: Path) -> tuple[bytes, int, bytes]:
    return file.read_bytes(), file.stat().st_ino, receipt.read_bytes()


@pytest.mark.parametrize("path", ["frozen-refused", "dry-run", "policy-refused"])
def test_no_personal_copy_is_retired_before_the_install_verdict(
    scene: Scene, tmp_path: Path, path: str
) -> None:
    """#6608 I7 class (QL): personal retire and publish run only after an install's final
    verdict. A refused --frozen install, a dry run and a policy-refused install never
    unlink, rename or prune the clone's proven personal copy (a removal trap watches it
    in the APM process), and its bytes, inode and receipt stay as they were."""
    from tests.lifecycle.scenarios.test_policy_promises import _unmanaged_policy

    file = _skill_file(scene)
    receipt = scene.world.project / ".git" / "apm" / "harness-overlay.json"
    before = _personal_state(file, receipt)
    log = tmp_path / "removals.log"
    watched = [os.path.realpath(file), os.path.realpath(file.parent)]
    argv = {"frozen-refused": ["install", "--frozen"], "dry-run": ["install", "--dry-run"]}
    if path == "policy-refused":
        _unmanaged_policy(scene.world, "personal-verdict", action="deny")
        from apm_cli.integration.targets import KNOWN_TARGETS

        manifest = yaml.safe_load((scene.world.project / "apm.yml").read_text(encoding="utf-8"))
        team_root = KNOWN_TARGETS[manifest["targets"][0]].root_dir  # from the registry
        unmanaged = scene.world.project / team_root / "instructions" / "hand.instructions.md"
        unmanaged.parent.mkdir(parents=True, exist_ok=True)
        unmanaged.write_text('---\napplyTo: "**"\n---\n\nBy hand.\n', encoding="utf-8")

    result = driver.run(
        scene.world,
        argv.get(path, ["install"]),
        scope=scene.scope,
        preload=_REMOVAL_TRAP.format(watch=watched, log=str(log)),
    )

    text = result.stdout + result.stderr
    assert (result.returncode == 0) is (path == "dry-run"), text
    assert path != "policy-refused" or "hand.instructions.md" in text, text
    assert not log.exists(), log.read_text(encoding="utf-8")
    assert _personal_state(file, receipt) == before


def test_an_accepted_install_settles_the_personal_copy_after_its_verdict(scene: Scene) -> None:
    """Control: an accepted install does run the queued personal retire. The team deploy
    now records the same copy, so the copy leaves the receipt and stays on disk, locked."""
    file = _skill_file(scene)
    rel = file.relative_to(scene.deploy_root).as_posix()
    receipt = scene.world.project / ".git" / "apm" / "harness-overlay.json"
    assert rel in receipt.read_text(encoding="utf-8")

    accepted = scene.apm("install", "--no-frozen")

    assert file.is_file(), accepted.stdout
    assert rel not in receipt.read_text(encoding="utf-8")
    assert rel in (scene.world.project / "apm.lock.yaml").read_text(encoding="utf-8")


# -- Step 9: every printed [>] hint is a literal command that works ---------------


def _hints(stdout: str) -> list[list[str]]:
    import shlex

    commands = []
    for line in stdout.splitlines():
        if line.startswith("[>] ") and ": apm " in line:
            command = line.partition(": ")[2].strip()
            commands.append(shlex.split(command))
    return commands


def test_every_printed_hint_runs(scene: Scene) -> None:
    home = scene.world.env.get("HOME") or os.path.expanduser("~")
    seen: set[tuple[str, ...]] = set()
    pending = [(), ("-t", _target()), ("-v",)]
    pending.append((list_oracle.rows(scene.apm("list"))[0][1],))
    while pending:
        flags = pending.pop()
        result = scene.apm("list", *flags, expect=None)
        assert result.returncode == 0, (flags, result.stderr)
        for argv in _hints(result.stdout):
            assert argv[0] == "apm", argv
            # A shell expands ~ to HOME; the world's HOME stands in for it here.
            args = tuple(home + a[1:] if a.startswith("~") else a for a in argv[1:])
            if args in seen:
                continue
            seen.add(args)
            ran = scene.apm(*args, expect=None)
            assert ran.returncode == 0, (args, ran.stdout[-500:], ran.stderr[-500:])
            if args and args[0] == "list":
                pending.append(args[1:])
    assert seen


def test_the_hints_for_a_modified_copy_run(scene: Scene) -> None:
    file = _skill_file(scene)
    file.write_bytes(file.read_bytes() + b"\nedit\n")
    doc = list_oracle.document(scene.apm("list", "-f", "json"))
    modified = [
        item["name"]
        for item in doc["items"]
        if any(location["status"] == "modified" for location in item["locations"])
    ]
    assert modified, "the edited copy is not listed as modified"
    named = scene.apm("list", modified[0], expect=None)
    hints = _hints(named.stdout)
    assert ["apm", "export-patch"] in hints
    for argv in hints:
        ran = scene.apm(*argv[1:], expect=None)
        assert ran.returncode == 0, (argv, ran.stdout[-800:], ran.stderr[-800:])


# -- P-LAW-list.json_contract ----------------------------------------------------


def _summary_holds(doc: dict) -> None:
    summary = doc["summary"]
    assert summary["items"] == len(doc["items"])
    assert summary["locations"] == sum(len(item["locations"]) for item in doc["items"])
    assert summary["items"] == (
        sum(summary["apm"].values()) + summary["not_apm"] + summary["not_checked"]
    )


@pytest.mark.parametrize(
    ("flags", "code"),
    [((), 0), (("-g",), 0), (("no-such-item",), 1), (("--target", "no-such-target"), 2)],
    ids=["success", "user", "no-match", "error"],
)
def test_every_outcome_is_one_schema_valid_document(scene: Scene, flags, code: int) -> None:
    result = scene.apm("list", "-f", "json", *flags, expect=None)
    assert result.returncode == code, result.stderr
    doc = list_oracle.document(result)
    assert (doc["command"], doc["ok"]) == ("list", code != 2)
    if doc["ok"]:
        _summary_holds(doc)


# -- P-LAW-list.text_json_agree --------------------------------------------------


def test_the_text_view_agrees_with_the_json(scene: Scene) -> None:
    # A same-name untracked copy, so collapsing copies by name would change the counts.
    source = _folder(scene)
    if source is not None:
        shutil.copytree(source, scene.world.home / _shared_user_skills_root()[2:] / source.name)
    text = scene.apm("list")
    assert text.stdout.isascii() and text.returncode == 0
    doc = list_oracle.document(scene.apm("list", "-f", "json"))
    assert list_oracle.summary(text) == doc["summary"]["copies"]
    shown = Counter((row[4], row[5]) for row in list_oracle.rows(text))
    expected = Counter(
        (location["status"], location["package"] or "no APM package")
        for item in doc["items"]
        for location in item["locations"]
    )
    assert shown == expected
    assert sum(shown.values()) == doc["summary"]["locations"]


# -- P-LAW-list.honesty_vocabulary -----------------------------------------------


def _words(value: object) -> set[str]:
    if isinstance(value, dict):
        return set().union(*(_words(k) | _words(v) for k, v in value.items())) if value else set()
    if isinstance(value, list):
        return set().union(*map(_words, value)) if value else set()
    if not isinstance(value, str):
        return set()
    cleaned = "".join(ch.lower() if ch.isalnum() else " " for ch in value)
    return set(cleaned.split())


# v25: no reader claims; which copy a harness loads is up to that harness.
_READER_PHRASES = ("read by", "who reads", "its readers", "load order")


def test_no_list_output_uses_a_banned_word(scene: Scene) -> None:
    file = _skill_file(scene)
    # Unvalidated: the oracles below must be the first to see a banned word.
    name = json.loads(scene.apm("list", "-f", "json").stdout)["items"][0]["name"]
    # Every state word shows: locked before the edit, modified after it.
    for edit in (b"", b"\nedit\n"):
        file.write_bytes(file.read_bytes() + edit)
        for flags in ((), ("-v",), ("-g",), ("-t", _target()), (name,), ("~",)):
            result = scene.apm("list", *flags, expect=None)
            for stream in (result.stdout, result.stderr):
                assert _words(stream) & BANNED == set(), flags
                for phrase in _READER_PHRASES:
                    assert phrase not in stream.lower(), (flags, phrase)
    doc = list_oracle.document(scene.apm("list", "-f", "json"))
    # The one negated disclaimer, pinned verbatim (it says what list is NOT).
    assert doc.pop("scope_note") == "local files only; not the effective org-managed policy"
    # Strings read from files are data; APM-written keys and enum values are not.
    for item in doc["items"]:
        item.pop("description", None)
        item["name"] = ""
    assert _words(doc) & BANNED == set()


# -- P-PERF-list-imports ---------------------------------------------------------

_BUDGETS = Path(__file__).resolve().parents[2] / "perf" / "count_budgets.json"
_IMPORTS = """
import os, sys
import click

# Keep the original Click main boundary, excluding launcher and CLI bootstrap imports.
original_main = click.Command.main
def observe_main(self, *args, **kwargs):
    click.Command.main = original_main
    assert self is sys.modules["apm_cli.cli"].cli
    before = set(sys.modules)
    try:
        return original_main(self, *args, **kwargs)
    finally:
        sys.stdout.flush()
        os.write(2, f"\\nIMPORTED={len(set(sys.modules) - before)}\\n".encode())

click.Command.main = observe_main
"""


def _list_imports(
    empty: Path, residue: tuple[str, ...] = ()
) -> tuple[int, subprocess.CompletedProcess[str]]:
    """``apm list`` in an empty project and HOME: modules imported, and its output.

    *residue* names entries left under ``install-snapshots`` (``name/`` a directory).
    """
    (empty / "home").mkdir(parents=True)
    home = str(empty / "home")
    snapshots = empty / "home" / ".apm" / "install-snapshots"
    for name in residue:
        snapshots.mkdir(parents=True, exist_ok=True)
        if name.endswith("/"):
            (snapshots / name).mkdir()
        else:
            (snapshots / name).write_bytes(b"")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "HOME": home,
        "USERPROFILE": home,
        "APM_HOME": f"{home}/.apm",
    }
    child = subprocess.run(
        [*apm_command(instrumented=True), "list", "-f", "json"],
        cwd=empty,
        env=startup_env(env, _IMPORTS, empty / "list-imports"),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    counts = [line for line in child.stderr.splitlines() if line.startswith("IMPORTED=")]
    assert len(counts) == 1, child.stderr[-2000:]
    return int(counts[0].partition("=")[2]), child


def test_list_imports_ignore_owner_files_and_retained_copies(scene: Scene) -> None:
    """A stray owner lock file or retained copies are not a journal (#6383): no extra
    imports, no advice."""
    clean, plain = _list_imports(scene.world.root / "clean")
    residue = ("manifest-0123.json.owner", "deploy-abcd.owner", "retained-abcd/")
    imported, child = _list_imports(scene.world.root / "residue", residue)
    assert imported == clean, child.stderr[-2000:]
    assert child.returncode == plain.returncode, child.stderr[-2000:]
    assert "interrupted" not in (child.stdout + child.stderr).lower(), child.stderr[-2000:]


def test_list_imports_stay_within_their_budget(scene: Scene) -> None:
    """Modules ``apm list`` imports beyond ``apm_cli.cli`` (count_budgets.json imports.list)."""
    row = json.loads(_BUDGETS.read_text(encoding="utf-8"))["imports"]["list"]
    # The budgeted journey: an empty project and an empty HOME (first run).
    empty = scene.world.root / "empty-journey"
    (empty / "home").mkdir(parents=True)
    home = str(empty / "home")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "HOME": home,
        "USERPROFILE": home,
        "APM_HOME": f"{home}/.apm",
    }
    child = subprocess.run(
        [*apm_command(instrumented=True), "list", "-f", "json"],
        cwd=empty,
        env=startup_env(env, _IMPORTS, scene.world.root / "list-imports"),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert child.returncode == 0, child.stderr
    counts = [line for line in child.stderr.splitlines() if line.startswith("IMPORTED=")]
    assert len(counts) == 1, child.stderr[-2000:]
    imported = int(counts[0].partition("=")[2])
    # Module counts are deterministic per platform; each platform's row is exact and
    # shrink-only. A platform with no row yet is held to the budget (the CI maximum).
    platform = sys.platform if sys.platform != "win32" else "windows"
    limit = row["measured_by_platform"].get(platform, row["budget"])
    assert imported <= limit, (
        f"apm list imports {imported} modules over apm_cli.cli on {platform}; "
        f"the row allows {limit}: a regression, or re-measure with reason and pr (#5817)"
    )
    if platform in row["measured_by_platform"]:
        assert imported == limit, (
            f"apm list imports {imported} modules on {platform}, below the row's {limit}: "
            "tighten imports.list measured_by_platform in this PR (shrink-only, #5817)"
        )
