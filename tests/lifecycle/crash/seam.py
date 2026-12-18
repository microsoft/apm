"""The kill-point seam and one crash cell (#5515 O18).

A cell builds a hermetic world for its kill point's scenario, runs the
scenario's command through the shipped ``apm`` command with a ``sitecustomize``
that SIGKILLs the process right before or right after the first call of the
phase, snapshots durable state, then reruns the command once without faults.
A control world, built the same way, runs the command uninterrupted: its
result is the converged state.

Faults enter only as named phases (``module:Class.method``), never as timers:
``APM_TEST_KILL_PHASE`` (``<phase>:<side>``) kills, ``APM_TEST_FAIL_PHASE``
raises ``OSError`` instead of a call (so a scenario reaches rollback), and
``APM_TEST_DROP_PHASE`` turns a phase into a no-op (the seeded "dropped
journal phase"), and ``APM_TEST_EDIT_PHASE`` (``<phase>:<side>``) writes the
bytes of ``APM_TEST_EDIT_FROM`` to ``APM_TEST_EDIT_PATH`` once, as a user saving
a file while the command runs (or re-points that link to ``APM_TEST_EDIT_LINK``,
or, with ``APM_TEST_EDIT_INPLACE``, rewrites it in place at the same size and
mtime and records the bytes in ``APM_TEST_EDIT_FROM``) (#6664). With ``APM_TEST_EDIT_WRITES`` (JSON ``[path, change]`` pairs) the same seam
is the Law B actor: it appends each text save, or merges each JSON entry, into
user-owned files and logs ``wrote <path>`` per save it made
(:mod:`tests.lifecycle.crash.edit_seam`). Every hit is appended to ``APM_TEST_KILL_LOG``.
"""

from __future__ import annotations

import os
import re
import signal
import stat
import sysconfig
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from tests.lifecycle.crash.kill_points import CommitPoint, KillPoint
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.lifecycle_evidence import expect_output_violation
from tests.utils.skill_selection_world import SkillSelectionWorld

_SIGKILL = getattr(signal, "SIGKILL", 9)
KILLED = (-_SIGKILL, 128 + _SIGKILL)

_PREAMBLE = r"""
import importlib
import os
import signal


def _apm_test_phase(spec):
    module, qualname = spec.rsplit(":", 1)
    owner = importlib.import_module(module)
    *path, name = qualname.split(".")
    for part in path:
        owner = getattr(owner, part)
    return owner, name, getattr(owner, name)


def _apm_test_log(spec):
    with open(os.environ["APM_TEST_KILL_LOG"], "a", encoding="ascii") as log:
        log.write(spec + "\n")


def _apm_test_arm():
    # Drop and raise first, so a kill on the same phase wraps the faulted phase.
    drop = os.environ.get("APM_TEST_DROP_PHASE", "")
    if drop:
        owner, method, _original = _apm_test_phase(drop)

        def dropped(*args, **kwargs):
            _apm_test_log("drop " + drop)

        setattr(owner, method, dropped)
    fail = os.environ.get("APM_TEST_FAIL_PHASE", "")
    if fail:
        owner, method, original = _apm_test_phase(fail)

        def failing(*args, **kwargs):
            _apm_test_log("fail " + fail)
            raise OSError(5, "injected failure instead of " + fail)

        setattr(owner, method, failing)
    edit = os.environ.get("APM_TEST_EDIT_PHASE", "")
    if edit:
        edit_phase, edit_side = edit.rsplit(":", 1)
        owner, method, edit_original = _apm_test_phase(edit_phase)
        edited = [False]

        def _apm_test_edit():
            if edited[0]:
                return
            edited[0] = True
            _apm_test_log("edit " + edit)
            if os.environ.get("APM_TEST_EDIT_WRITES"):  # the Law B actor: many saves
                _apm_test_actor_write()
                return
            path = os.environ["APM_TEST_EDIT_PATH"]
            relink = os.environ.get("APM_TEST_EDIT_LINK", "")
            if os.environ.get("APM_TEST_EDIT_INPLACE"):
                # Same inode, same size, mtime put back: a save inside the mtime
                # granularity that only the bytes tell apart. The bytes saved are
                # written to APM_TEST_EDIT_FROM for the test to compare.
                before = os.stat(path)
                with open(path, "r+b") as target:
                    data = bytearray(target.read())
                    at = data.index(b"name: ") + len(b"name: ")
                    data[at : at + 1] = data[at : at + 1].swapcase()
                    target.seek(0)
                    target.write(data)
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                with open(os.environ["APM_TEST_EDIT_FROM"], "wb") as record:
                    record.write(bytes(data))
                return
            if relink:
                os.unlink(path)
                os.symlink(relink, path)
                return
            with open(os.environ["APM_TEST_EDIT_FROM"], "rb") as source:
                data = source.read()
            with open(path, "wb") as target:
                target.write(data)

        def editing(*args, **kwargs):
            if edit_side == "before":
                _apm_test_edit()
            result = edit_original(*args, **kwargs)
            if edit_side == "after":
                _apm_test_edit()
            return result

        setattr(owner, method, editing)
    kill = os.environ.get("APM_TEST_KILL_PHASE", "")
    if kill:
        phase, side = kill.rsplit(":", 1)
        owner, method, original = _apm_test_phase(phase)
        calls = [0]

        def killing(*args, **kwargs):
            calls[0] += 1
            if calls[0] == 1:
                _apm_test_log(kill)
                if side == "before":
                    os.kill(os.getpid(), signal.SIGKILL)
            result = original(*args, **kwargs)
            if calls[0] == 1 and side == "after":
                os.kill(os.getpid(), signal.SIGKILL)
            return result

        setattr(owner, method, killing)


def _apm_test_actor_write():
    # The actor: a user saving user-owned files mid-command (Law B). Each write
    # appends its bytes, so the oracle can tell the actor's save from APM's write.
    import json

    for path, change in json.loads(os.environ["APM_TEST_EDIT_WRITES"]):
        target = os.path.expanduser(path)
        if isinstance(change, str):  # append the save, so it is findable byte for byte
            if not os.path.isfile(target):
                continue  # a user saves only a file that is still there
            with open(target, "a", encoding="utf-8", newline="") as handle:
                handle.write(change)
            _apm_test_log("wrote " + path)
            continue
        # A structured save (an MCP config entry): merge one top-level section.
        document = {}
        if os.path.isfile(target):
            with open(target, encoding="utf-8") as handle:
                document = json.load(handle)
        for section, entries in change.items():
            document.setdefault(section, {}).update(entries)
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2)
        _apm_test_log("wrote " + path)


_apm_test_arm()


def _apm_test_chain():
    import importlib.machinery
    import importlib.util
    import sys

    here = os.path.dirname(os.path.realpath(__file__))
    rest = [p for p in sys.path if os.path.realpath(p or os.curdir) != here]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is not None and spec.loader is not None:
        spec.loader.exec_module(importlib.util.module_from_spec(spec))


_apm_test_chain()
"""

# APM's own bookkeeping and the journal residue a kill leaves for replay: records,
# not durable project or user state (QL ruling on #5515 O18). Each is anchored
# to its owning root, so a deployed file whose name merely contains a record
# word (``install-snapshots.instructions.md``) is still compared.
_RECORD_DIRS = (
    "home/.apm/deployment-receipts/",
    "home/.apm/install-snapshots/",
    "home/.apm-local/",
    "project/.apm-local/",
)
_RECORD_FILES = frozenset({"home/.apm/.apm-lifecycle.lock", "project/.apm-lifecycle.lock"})
# Caches and clones, by exact location: a deployed folder named like one is state.
_NOISE_DIRS = (
    "project/.git/",
    "project/apm_modules/",
    "home/.apm/apm_modules/",
    "home/.apm/cache/",
    "home/.apm/logs/",
)


# The verified-state record (#4977) is a cache, not durable state (QL ruling on the
# DeployJournal.discard cells): a run that verifies the install writes its key and
# one record per verdict; the next run reads one or recomputes it, so it never
# changes what is deployed (the next-install oracle in law_problems holds that).
# Exact paths: the key file, the records folder and the *.json records directly in
# it, matched on the walked path itself (never with a metadata suffix stripped, so a
# file literally named ``verdict.key@dir`` is compared); the snapshot never keys a
# left-out entry, so its ``@dir``/``@mode`` entries go with it. Any other HOME write,
# a stray file in that folder included, is still compared.
_VERDICT_KEY = "home/.apm/verdict.key"
_VERDICT_RECORDS = "home/.apm/verdicts"


def _verdict_cache(path: str) -> bool:
    folder, _sep, name = path.rpartition("/")
    return path in (_VERDICT_KEY, _VERDICT_RECORDS) or (
        folder == _VERDICT_RECORDS and name.endswith(".json")
    )


# The personal overlay record lives in the checkout's git folder: durable state.
_KEPT_IN_NOISE = ("project/.git/apm",)
_OVERLAY_RECORD = "/.git/apm/harness-overlay.json"


def is_record(key: str) -> bool:
    """Whether the snapshot key names APM bookkeeping or a cache, by exact path."""
    path = key.removesuffix(_MODE).removesuffix(_LINK).removesuffix(_DIR)
    if path.startswith(_KEPT_IN_NOISE) or path in ("project/.git", "project/.git/"):
        return path in ("project/.git", "project/.git/")
    return (
        path in _RECORD_FILES or path.startswith(_RECORD_DIRS + _NOISE_DIRS) or _verdict_cache(key)
    )


# The lockfile write fails after every file is deployed and before apm.lock.yaml
# reaches disk, whichever journal marker order the engine uses: the rollback has
# real files to undo that no lock covers.
_FAILURE = "apm_cli.deps.lockfile_write_authority:_commit"
# A package hook: an executable a consent (apm approve) must cover.
_SESSION_HOOK = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "true"}]}]}}
# Variables a real runner may set that would send user-scope writes outside the world.
_PROFILE_SUFFIXES = ("_HOME", "_CONFIG_DIR", "_AGENT_DIR")


def candidate_command() -> tuple[str, ...]:
    """The candidate's shipped ``apm`` console script: a Python child the seam can load into."""
    try:
        from tests.utils import apm_launcher
    except ImportError:  # #6346 (the shipped-entry launcher) not merged yet
        script = Path(sysconfig.get_path("scripts")) / ("apm.exe" if os.name == "nt" else "apm")
        assert script.is_file(), f"no apm console script at {script}; run 'uv sync'"
        return (str(script),)
    return apm_launcher.apm_command(instrumented=True)


_LINK = "@symlink"
_DIR = "@dir"
_MODE = "@mode"


def snapshot(roots: Mapping[str, Path]) -> dict[str, bytes]:
    """Durable entries by ``<root>/<path>``: file bytes, link targets, directories.

    A link is keyed ``<path>@symlink`` with its target and a directory
    ``<path>@dir``, as ArtifactSnapshot captures kind and target, and every file
    and directory also carries ``<path>@mode`` (its permission bits), so an added,
    removed, repointed or dangling link, an orphan or a deleted empty directory,
    a change of kind and a change of permissions are all differences.
    """
    entries: dict[str, bytes] = {}
    for name, root in roots.items():
        for path in sorted(root.rglob("*")):
            key = f"{name}/{path.relative_to(root).as_posix()}"
            if is_record(key) or is_record(key + "/"):
                continue
            if path.is_symlink():
                entries[key + _LINK] = os.fsencode(os.readlink(path))
                continue
            if path.is_dir():
                entries[key + _DIR] = b""
            elif path.is_file():
                entries[key] = path.read_bytes()
            else:
                continue
            # Permission bits are durable state too: a 0600 -> 0644 widening is a change.
            entries[key + _MODE] = oct(stat.S_IMODE(path.lstat().st_mode)).encode()
    return entries


def _identity_stamp(value: object) -> bool:
    """A filesystem identity: inode or device numbers, or a list or JSON text of them."""
    import json

    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, list):
        return all(_identity_stamp(item) or isinstance(item, str) for item in value) and any(
            _identity_stamp(item) for item in value
        )
    if isinstance(value, str) and value[:1] == "[":
        try:
            return _identity_stamp(json.loads(value))
        except ValueError:
            return False
    return False


def _overlay_record(raw: bytes) -> object:
    """The overlay record compared semantically: the harness choice, the served set,
    each receipt row (path -> owner and sha256) and each rendered entry's owner and
    content key. Device and inode stamps, root identities and verification times
    differ between two worlds by construction and are never compared."""
    import json

    try:
        data = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(data, dict):
        return raw
    receipt = data.get("receipt") if isinstance(data.get("receipt"), dict) else {}
    files = receipt.get("files") if isinstance(receipt.get("files"), dict) else {}
    kept = {key: value for key, value in data.items() if key not in ("receipt", "rendered")}
    rendered = data.get("rendered") if isinstance(data.get("rendered"), list) else []
    kept["rendered"] = sorted(
        json.dumps(
            [item for item in entry if not _identity_stamp(item)]
            if isinstance(entry, list)
            else entry,
            sort_keys=True,
        )
        for entry in rendered
    )
    kept["receipt"] = {
        path: (entry.get("owner"), entry.get("sha256"))
        for path, entry in files.items()
        if isinstance(entry, dict)
    }
    return kept


def _comparable(state: Mapping[str, bytes], root: str) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, raw in state.items():
        raw = raw.replace(root.encode(), b"<ROOT>")
        if key.endswith("apm.lock.yaml"):
            out[key] = yaml.safe_load(raw)
        elif key.endswith(_OVERLAY_RECORD):
            out[key] = _overlay_record(raw)
        else:
            out[key] = raw
    return out


def differences(
    a: Mapping[str, bytes], a_root: str, b: Mapping[str, bytes], b_root: str
) -> list[str]:
    left, right = _comparable(a, a_root), _comparable(b, b_root)
    # Presence first: an empty lockfile loads as None, the value .get() gives a missing one.
    return sorted(
        f"{'missing' if key not in right else 'extra' if key not in left else 'differs'}: {key}"
        for key in set(left) | set(right)
        if (key in left) != (key in right) or left[key] != right[key]
    )


@dataclass
class World:
    sel: SkillSelectionWorld
    project: Path
    command: tuple[str, ...]
    setup: tuple[tuple[str, ...], ...] = ()
    faults: dict[str, str] = field(default_factory=dict)
    # Runs once after setup, before the command (an upstream change).
    after_setup: Callable[[], None] | None = None

    @property
    def roots(self) -> dict[str, Path]:
        return {"project": self.project, "home": self.sel.isolated.home}

    @property
    def root(self) -> str:
        return str(self.sel.isolated.root)


def build(root: Path, scenario: str) -> World:
    """The world and command that reach every phase registered for *scenario*."""
    sel = SkillSelectionWorld.create(root, ("apm",))
    hooks = {"guard": _GUARD_HOOK} if scenario == "approve" else None
    published = sel.publish("pkg", skills=["alpha", "beta"], instructions=["rules"], hooks=hooks)
    second = sel.publish("pkg2", skills=["gamma"])
    if scenario in _COMMAND_SCENARIOS:
        return _command_world(sel, published, scenario)
    if scenario in ("replayable-install", "install-skills"):
        # Skills only: no deployed rule keeps the fast path off, so a record replays.
        skills = sel.project("skills", dependencies=[second.slug], targets=("claude", "copilot"))
        if scenario == "install-skills":
            return World(sel, skills, ("install",))
        # The second install is the converged no-op that writes the verified-state record.
        return World(sel, skills, ("install",), setup=(("install",), ("install",)))
    dependency: object = published.slug
    if scenario in _COMMAND_SCENARIOS:
        return _command_world(sel, published, scenario)
    if scenario == "update-revision-pin":
        old = published.commit
        sel.repositories.tag(published.repository, "v1.0.0", old, annotated=True)
        new = sel.republish(published, skills=["alpha", "beta"], revision="2")
        sel.repositories.tag(published.repository, "v2.0.0", new, annotated=True)
        dependency = {"git": published.slug, "ref": old.sha}
    project = sel.project("app", dependencies=[dependency], targets=("claude", "copilot"))
    if scenario == "approve":
        hooked = sel.publish("hooked", skills=["delta"], hooks={"session": _SESSION_HOOK})
        project = sel.project("app2", dependencies=[hooked.slug], targets=("claude", "copilot"))
        return World(sel, project, ("approve", "--all"), setup=(("install",),))
    return _project_world(sel, project, scenario, published.slug)


def _project_world(sel: SkillSelectionWorld, project: Path, scenario: str, slug: str) -> World:
    """The app project's command for *scenario*: (command, setup)."""
    installed = (("install",),)
    commands: dict[str, tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]] = {
        "install": (("install",), ()),
        "install-package": (("install", "fixture-org/pkg2"), installed),
        "update-revision-pin": (("update", "--yes"), installed),
        "install-fails-after-deploy": (("install",), ()),
        "uninstall": (("uninstall", slug), installed),
        # Empties the team: the migration and its commit.
        "targets-remove": (("targets", "remove", "claude", "copilot"), installed),
    }
    if scenario not in commands:
        raise ValueError(f"unknown kill-point scenario {scenario!r}")
    command, setup = commands[scenario]
    faults = {"APM_TEST_FAIL_PHASE": _FAILURE} if scenario == "install-fails-after-deploy" else {}
    return World(sel, project, command, setup=setup, faults=faults)


_OVERLAY = ("targets", "add", "--local", "cursor")
# G8: scenario -> (team targets, setup, command); a personal overlay needs a checkout.
# ``approve`` reuses the shared "approve" world above (approve --all of a hooked package).
_COMMAND_SCENARIOS: dict[str, tuple[tuple[str, ...], tuple, tuple[str, ...]]] = {
    "targets-remove-last": (("claude",), (("install",),), ("targets", "remove", "claude")),
    "uninstall-with-overlay": (
        ("claude", "copilot"),
        (("install",), _OVERLAY),
        ("uninstall", "fixture-org/pkg"),
    ),
    "update-with-overlay": (("claude", "copilot"), (("install",), _OVERLAY), ("update", "--yes")),
    "targets-add-local": (("claude", "copilot"), (("install",),), _OVERLAY),
}


def _command_world(sel: SkillSelectionWorld, published, scenario: str) -> World:
    """A G8 world: a git checkout, the team targets, and (update) a newer upstream."""
    import subprocess

    targets, setup, command = _COMMAND_SCENARIOS[scenario]
    dependency: object = published.slug
    project = sel.project("app", dependencies=[dependency], targets=targets)
    subprocess.run(("git", "init", "-q"), cwd=project, check=True)
    upstream = None
    if scenario == "update-with-overlay":  # upstream moves after the install: update deploys it

        def upstream() -> None:
            sel.republish(published, skills=["alpha", "beta"], revision="2")

    return World(sel, project, command, setup=setup, after_setup=upstream)


_GUARD_HOOK = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo g"}]}]}}
_OVERLAY = ("targets", "add", "--local", "cursor")
# G8: scenario -> (team targets, setup, command); a personal overlay needs a checkout.
_COMMAND_SCENARIOS: dict[str, tuple[tuple[str, ...], tuple, tuple[str, ...]]] = {
    "targets-remove-last": (("claude",), (("install",),), ("targets", "remove", "claude")),
    "uninstall-with-overlay": (
        ("claude", "copilot"),
        (("install",), _OVERLAY),
        ("uninstall", "fixture-org/pkg"),
    ),
    "update-with-overlay": (("claude", "copilot"), (("install",), _OVERLAY), ("update", "--yes")),
    "approve": (("claude", "copilot"), (("install",),), ("approve", "fixture-org/pkg")),
    # #7007 review: apm.yml drops its last dependency; update plans and commits the removal.
    "update-dropping-last-with-overlay": (
        ("claude", "copilot"),
        (("install",), _OVERLAY),
        ("update", "--yes"),
    ),
    "targets-add-local": (("claude", "copilot"), (("install",),), _OVERLAY),
}


def _command_world(sel: SkillSelectionWorld, published, scenario: str) -> World:
    """A G8 world: a git checkout, the team targets, and (update) a newer upstream."""
    import subprocess

    targets, setup, command = _COMMAND_SCENARIOS[scenario]
    dependency: object = published.slug
    project = sel.project("app", dependencies=[dependency], targets=targets)
    if scenario == "approve":
        data = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
        data["executables"] = {"allow": {}}
        (project / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    subprocess.run(("git", "init", "-q"), cwd=project, check=True)
    upstream = None
    if scenario == "update-with-overlay":  # upstream moves after the install: update deploys it

        def upstream() -> None:
            sel.republish(published, skills=["alpha", "beta"], revision="2")

    if scenario == "update-dropping-last-with-overlay":

        def upstream() -> None:
            import yaml

            manifest = project / "apm.yml"
            data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            data["dependencies"]["apm"] = []
            manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    return World(sel, project, command, setup=setup, after_setup=upstream)


@dataclass
class Cell:
    point: KillPoint | CommitPoint
    side: str
    pre: dict[str, bytes]
    killed: CommandResult
    after: dict[str, bytes]
    reached: bool
    rerun: CommandResult
    converged_after_rerun: dict[str, bytes]
    control: CommandResult
    converged: dict[str, bytes]
    roots: tuple[str, str]
    # One more `apm install` in each world: what the cache excluded above must not change.
    next_install: CommandResult | None = None
    next_state: dict[str, bytes] | None = None
    control_next: CommandResult | None = None
    control_next_state: dict[str, bytes] | None = None


def _env(world: World, env: Mapping[str, str]) -> dict[str, str]:
    """The world's child env, as on a user's machine: a CI runner's variables that the
    owner reads to turn the verified-state record off (``verdict_record._NO_HIT_ENV``:
    CI, GITHUB_ACTIONS, ...) never reach a command, so setup, the killed run, the rerun
    and the control record and replay on a runner as they do on a laptop."""
    from apm_cli.install.verdict_record import _NO_HIT_ENV

    root = Path(world.root).resolve()
    kept = {}
    for name, value in env.items():
        if name in _NO_HIT_ENV:
            continue
        upper = name.upper()
        if upper.endswith(_PROFILE_SUFFIXES) and upper != "HOME":
            if not value or not Path(value).resolve().is_relative_to(root):
                continue
        kept[name] = value
    return kept


def _run(command: tuple[str, ...], world: World, args, env, *, why: str | None = None):
    runner = ApmLifecycleRunner(command, timeout_seconds=180, scenario_timeout_seconds=900)
    if why is None:
        return runner.run(args, cwd=world.project, env=env, scenario_id="kill-point")
    with expect_output_violation("I8", reason=why):
        return runner.run(args, cwd=world.project, env=env, scenario_id="kill-point")


# The fast-path trace contract's decision line for a verified-state record hit.
HIT = "install fast path: no-op (verified-state record)"
# Both lines replay the HMAC-checked record in <HOME>/.apm/verdicts: a verified no-op's
# record, or the record a full install attested (verdict_attest), as the rerun after
# a kill writes.
REPLAYS = (HIT, "install fast path: no-op (attested record)")


def replayed(result: CommandResult) -> bool:
    """Whether *result* (run under the trace contract) replayed a verdict record."""
    return any(line in result.stderr for line in REPLAYS)


def run_next_install(command: tuple[str, ...], world: World, env, extra: Mapping[str, str] | None):
    """The cache oracle's install: the first plain install after the world converged,
    under the fast-path trace contract, so a verified-state hit prints :data:`HIT`
    (:func:`replay_witness` proves the seam's env lets it happen)."""
    return _run(
        command, world, ("install",), {**env, "APM_INSTALL_FAST_PATH": "trace", **(extra or {})}
    )


def replay_witness(tmp: Path, extra: Mapping[str, str] | None = None) -> CommandResult:
    """:func:`run_next_install` in this seam's env where the fast path applies (a
    skills-only project; every kill-point world deploys a rule, which the fast path
    legitimately declines): the control-side next install the oracle runs."""
    command = candidate_command()
    world = build(tmp / "witness", "replayable-install")
    with world.sel.serve() as served:
        env = _env(world, served)
        require_setup(world.setup, [_run(command, world, args, env) for args in world.setup])
        return run_next_install(command, world, env, extra)


def require_setup(steps, results) -> None:
    """Every preparatory command must succeed: a cell never runs on a broken world."""
    for args, result in zip(steps, results, strict=True):
        if result.returncode != 0:
            raise AssertionError(
                f"setup '{' '.join(args)}' exit {result.returncode}: {result.stderr[-600:]}"
            )


def run_kill_cell(
    tmp: Path,
    point: KillPoint | CommitPoint,
    side: str,
    *,
    extra_faults: Mapping[str, str] | None = None,
    next_env: Mapping[str, str] | None = None,
    before_next: Callable[[Path], None] | None = None,
    rerun_command: tuple[str, ...] | None = None,
    second_kill: str | None = None,
) -> Cell:
    """Kill *point* on *side*, snapshot, rerun once (*rerun_command*, default the killed
    command: another next command must converge too, #7007); and the uninterrupted
    control."""
    command = candidate_command()
    hook = tmp / "hook"
    hook.mkdir(parents=True)
    (hook / "sitecustomize.py").write_text(_PREAMBLE, encoding="utf-8")
    log = tmp / "hits.log"
    world = build(tmp / "killed", point.scenario)
    with world.sel.serve() as served:
        env = _env(world, served)
        setup = [_run(command, world, args, env) for args in world.setup]
        require_setup(world.setup, setup)
        if world.after_setup is not None:
            world.after_setup()
        pre = snapshot(world.roots)
        faulted = {
            **env,
            **world.faults,
            **(extra_faults or {}),
            "PYTHONPATH": os.pathsep.join([str(hook), env.get("PYTHONPATH", "")]),
            "APM_TEST_KILL_PHASE": f"{point.phase}:{side}",
            "APM_TEST_KILL_LOG": str(log),
        }
        why = "the kill-point seam SIGKILLs the process by design; the cell asserts the kill"
        killed = _run(command, world, world.command, faulted, why=why)
        after = snapshot(world.roots)
        if second_kill is not None:  # the recovery run is killed too (#7007 double fault)
            phase = {**faulted, "APM_TEST_KILL_PHASE": second_kill}
            _run(command, world, world.command, phase, why=why)
            if second_kill not in log.read_text(encoding="ascii"):
                raise AssertionError(f"second kill point {second_kill} not reached")
        rerun = _run(command, world, rerun_command or world.command, env)
        converged_after_rerun = snapshot(world.roots)
        if before_next is not None:  # e.g. damage the record the rerun wrote (HOME)
            before_next(world.sel.isolated.home)
        next_install = run_next_install(command, world, env, next_env)
        next_state = snapshot(world.roots)
    reached = log.is_file() and f"{point.phase}:{side}" in log.read_text(encoding="ascii")
    control = build(tmp / "control", point.scenario)
    with control.sel.serve() as served:
        env = _env(control, served)
        control_setup = [_run(command, control, args, env) for args in control.setup]
        require_setup(control.setup, control_setup)
        if control.after_setup is not None:
            control.after_setup()
        finished = _run(command, control, control.command, env)
        converged = snapshot(control.roots)
        control_next = run_next_install(command, control, env, next_env)
        control_next_state = snapshot(control.roots)
    return Cell(
        point,
        side,
        pre,
        killed,
        after,
        reached,
        rerun,
        converged_after_rerun,
        finished,
        converged,
        (world.root, control.root),
        next_install,
        next_state,
        control_next,
        control_next_state,
    )


# QL ruling (R9 crash promise): the rerun of a command meets that command's RULED
# exit contract. Rerunning ``uninstall <pkg>`` after a kill that already removed the
# package from apm.yml refuses (UNINSTALL-ABSENT-NOOP): exit 1, this line, no false
# advice, and the state already converged.
RULED_RERUN_REFUSALS: dict[str, tuple[int, str]] = {
    "uninstall": (1, "was not found in apm.yml"),
}


def _key(difference: str) -> str:
    return difference.split(": ", 1)[1]


def _kill_problems(cell: Cell) -> list[str]:
    """(a) At the kill, no user-owned or non-owned byte is lost or changed: every
    entry that differs from the pre-state lies in the command's own write set (what
    the uninterrupted control changes). APM-owned files missing or half-written at
    the kill are allowed; a directory APM created is not a byte."""
    own, control = cell.roots
    to_pre = differences(cell.pre, own, cell.after, own)
    write_set = {_key(d) for d in differences(cell.pre, own, cell.converged, control)}
    added = set(to_pre)
    outside = [
        d
        for d in to_pre
        if _key(d) not in write_set
        and not (
            d.startswith("extra: ")
            and (d.endswith(_DIR) or (d.endswith(_MODE) and d.removesuffix(_MODE) + _DIR in added))
        )
    ]
    if not outside:
        return []
    return [
        "the kill changed bytes outside the command's write set "
        f"({len(outside)} entries): {outside[:6]}"
    ]


def _ruled_refusal(cell: Cell) -> tuple[int, str] | None:
    args = tuple(getattr(cell.rerun, "command", ()) or ())
    for command, contract in RULED_RERUN_REFUSALS.items():
        if command in args:
            return contract
    return None


def _rerun_problems(cell: Cell) -> list[str]:
    """(b) The rerun meets its ruled exit contract and converges to the control."""
    own, control = cell.roots
    problems: list[str] = []
    output = f"{cell.rerun.stdout}\n{cell.rerun.stderr}"
    ruled = _ruled_refusal(cell)
    if cell.rerun.returncode != 0:
        if ruled is None or cell.rerun.returncode != ruled[0] or ruled[1] not in output:
            problems.append(f"the rerun exits {cell.rerun.returncode}: {cell.rerun.stderr[-600:]}")
        else:
            problems += _false_advice(cell, output)
    after_rerun = differences(cell.converged, control, cell.converged_after_rerun, own)
    if after_rerun:
        problems.append(f"one rerun does not converge: {after_rerun[:6]}")
    return problems


def _false_advice(cell: Cell, output: str) -> list[str]:
    """A ruled refusal advises nothing false: it never asks to rerun the refused
    command, and its "no changes were made" holds on disk."""
    own = cell.roots[0]
    problems = []
    refused = " ".join(str(arg) for arg in tuple(getattr(cell.rerun, "command", ()))[-2:])
    if f"Run 'apm {refused}" in output or f"run 'apm {refused}" in output:
        problems.append(f"the refused rerun advises running itself again: {refused!r}")
    if "no changes were made" in output and differences(
        cell.after, own, cell.converged_after_rerun, own
    ):
        problems.append("the refused rerun says no changes were made, but it changed the state")
    return problems


def law_problems(cell: Cell) -> list[str]:
    """The R9 crash promise (QL ruling): (a) at the kill no user-owned or non-owned
    byte is lost or changed; (b) the rerun meets its ruled exit contract and
    converges; the next install then matches the control's. Kill-instant atomicity
    (pre-or-converged at the kill) is not required."""
    problems: list[str] = []
    if not cell.reached or cell.killed.returncode not in KILLED:
        problems.append(
            f"kill point not reached (exit {cell.killed.returncode}): {cell.killed.stderr[-600:]}"
        )
    problems += _kill_problems(cell)
    problems += _rerun_problems(cell)
    problems += _next_install_problems(cell)
    return problems


_SECONDS = re.compile(rb"\b\d+(?:\.\d+)?s\b")


def _shown(stream: str, root: str) -> bytes:
    """One output stream with the world root and timings neutral."""
    text = stream.encode("utf-8", "surrogateescape").replace(root.encode(), b"<ROOT>")
    return _SECONDS.sub(b"<T>s", text)


def _untraced(stream: str) -> str:
    """*stream* without the fast-path trace contract's decision line, which the oracle
    itself turns on (APM_INSTALL_FAST_PATH=trace) and which names the path taken (a
    replayed record, a computed no-op, a full run), not the outcome."""
    return "".join(
        line for line in stream.splitlines(keepends=True) if not line.startswith(_TRACE_LINE)
    )


_TRACE_LINE = "[i] install fast path: "


def _next_install_problems(cell: Cell) -> list[str]:
    """The cache oracle: one more install in the killed world and in the control gives
    the same exit code, the same output and the same deployed bytes."""
    if cell.next_install is None or cell.control_next is None:
        return []
    own, control = cell.roots
    problems = []
    if cell.next_install.returncode != cell.control_next.returncode:
        problems.append(
            f"the next install exits {cell.next_install.returncode}, "
            f"the control's {cell.control_next.returncode}"
        )
    for name in ("stdout", "stderr"):  # a warning goes to stderr (console._get_stderr_console)
        mine, theirs = getattr(cell.next_install, name), getattr(cell.control_next, name)
        if _shown(_untraced(mine), own) != _shown(_untraced(theirs), control):
            problems.append(
                f"the next install's {name} differs from the control's: "
                f"{mine[-600:]!r} vs {theirs[-600:]!r}"
            )
    drift = differences(cell.control_next_state or {}, control, cell.next_state or {}, own)
    if drift:
        problems.append(f"the next install leaves other bytes than the control's: {drift[:6]}")
    return problems
