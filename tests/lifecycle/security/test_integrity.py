"""Integrity: a changed lock, cache or upstream is detected, refused or repaired (#4109).

PROMISE: every recorded integrity anchor (deployed-file hashes, package
``content_hash``, approval pins, the policy hash pin, ...) either detects a
change (``apm audit --ci`` exits 1 naming the check), refuses it
(``install --frozen`` / ``install`` exit 1 and preserve state, P-INV-I7) or
repairs it, as the docs promise. Sources:
docs/src/content/docs/reference/baseline-checks.md (content-integrity, drift),
docs/src/content/docs/reference/cli/install.md (frozen mode),
docs/src/content/docs/reference/cli/update.md, docs/src/content/docs/enterprise/security.md,
docs/src/content/docs/reference/cli/approve.md (pinned approvals).

FRAMEWORK. One parametrized test runs every row of ``SLICES``. A row id is the
exact generated obligation ``I|<artifact>|<op>|<tamper>``
(``tests/lifecycle/obligation_space.py``). Each ``ArtifactSlice`` owns:

- ``arrange``: replay steps that converge the world (I1-I9 checked per step);
- ``tampers``: tamper id -> ``Tamper`` (the change, applied out of band);
- ``cells``: (op, tamper) -> ``Expect`` (exit, output, state facts).

To add an artifact, add one ``ArtifactSlice`` to ``SLICES``; no shared code
changes. ``OPS`` maps every op id to its command line.

Every op step runs through ``TamperReplay`` (``tests/lifecycle/rows.py``), so
``check_cross_cutting`` checks I1-I9. A tamper that edits a deployed file or
its recorded hash breaks I1 by construction; ``Tamper.lock_paths`` excuses I1
messages for exactly those paths (not a strict cell: an op may repair them).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from apm_cli.core.remediation import UNINSTALL_EVIDENCE_REMOVE
from tests.lifecycle import driver, oracles
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.model.expected import expected_exit
from tests.lifecycle.obligation_space import security_obligations
from tests.lifecycle.oracles import ExpectedCell, check_cross_cutting, operation_for
from tests.lifecycle.rows import _PROJECT_HOME_ALLOWED, _RECONCILING, Row, RowReplay, _RowModel
from tests.lifecycle.world import World
from tests.lifecycle.world.builder import TAG, marketplace_document
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot
from tests.utils.lockfile_write_counter import INOTIFY_AVAILABLE, count_lockfile_writes

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-OWN-package-content-hash",
        "P-INV-I3",
        "P-INV-I4",
        "P-INV-I7",
        "P-INV-I8",
    ),
]


def _durable(root: Path, skip: tuple[str, ...] = (".git",)) -> dict[str, tuple[str, str | None]]:
    """Every path under *root* (kind and content hash; links as their target) outside *skip*."""
    return {
        entry.relative_path: (entry.kind, entry.fingerprint)
        for entry in ArtifactSnapshot.capture(root).entries
        if not any(
            entry.relative_path == s or entry.relative_path.startswith(f"{s}/") for s in skip
        )
    }


LOCK = "apm.lock.yaml"
MANIFEST = "apm.yml"
SKILL = ".agents/skills/p-skill/SKILL.md"
HOOK = ".github/hooks/p-exec-session.json"
HOOK_SOURCE = ".apm/hooks/session.json"
STRENGTH = "e2e"

# op id -> command line (package names resolve to the slice's PackageRef spec).
OPS: Mapping[str, Callable[[str], str]] = {
    "audit-ci": lambda pkg: "apm audit --ci",
    "bundle-install": lambda pkg: f"apm install {pkg}",
    "frozen": lambda pkg: "apm install --frozen",
    "install": lambda pkg: "apm install",
    "uninstall-prune": lambda pkg: f"apm uninstall {pkg}",
    "update": lambda pkg: "apm update --yes",
}
# Ops that only read: I5 asserts they write nothing.
_READ_ONLY_OPS = frozenset({"audit-ci"})


# -- the replay: RowReplay plus excused tamper paths ----------------------------


class TamperReplay(RowReplay):
    """``RowReplay`` whose steps may excuse I1 messages of the tampered paths.

    After a tamper the reference model is no longer converged, so I2 does not
    apply to the op step; the op may legitimately repair or refuse.
    """

    def __init__(self, world, row: Row) -> None:
        super().__init__(world, row)
        self.excused: tuple[str, ...] = ()
        self.tampered = False
        self.home_allowed: tuple[str, ...] = ()

    def _args(self, line: str) -> tuple[str, ...]:
        # approve / deny take the version-blind identity (approve.md "Store format").
        args = super()._args(line)
        if args[0] in ("approve", "deny"):
            return tuple(arg.split("#", 1)[0] for arg in args)
        return args

    def _run(
        self,
        line: str,
        *,
        read_only: bool = False,
        paired: Mapping[str, int] | None = None,
        pinned_exit: int | None = None,
    ) -> CommandResult:
        # Mirrors RowReplay._run (tests/lifecycle/rows.py); adds the excused cells.
        requested = self._requested(driver.command_args(line))
        args = self._args(line)
        fields: dict[str, object] = {
            "forbidden": {"home": ("*",)},
            "allowed": {"home": (*_PROJECT_HOME_ALLOWED, *self.home_allowed)},
            "read_only": read_only,
            "paired": paired or {},
        }
        if args[0] not in _RECONCILING:
            fields["mutating"] = False
        op = operation_for(args, scope=self.row.scope, **fields)
        allowed_exit = (
            frozenset({pinned_exit})
            if pinned_exit is not None
            else expected_exit(args[0], requested, frozen="FROZEN" in op.modifiers)
        )
        cells = {
            "I1": tuple(
                ExpectedCell(f"tamper:{path}", re.escape(path) + "$", per_step=False)
                for path in self.excused
            )
        }
        converged = self.model.converged and requested == self.model and not self.tampered
        model = _RowModel(requested, self.kinds, converged, cells, self.expected_seen)
        before = self.observe()
        result = driver.run(self.world, args, scope=self.row.scope)
        after = self.observe()
        assert result.returncode in allowed_exit, (
            f"R: {line!r} exited {result.returncode}, wanted {sorted(allowed_exit)}\n"
            f"{result.stdout}\n{result.stderr}"
        )
        check_cross_cutting(before, after, result, model, op)
        self._advance(op, requested, result)
        self.last = result
        return result


# -- tamper helpers ------------------------------------------------------------


def _lock(world: World) -> dict:
    return yaml.safe_load((world.project / LOCK).read_text(encoding="utf-8"))


def _write_lock(world: World, data: dict) -> None:
    (world.project / LOCK).write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _dependency(data: dict, repo: str) -> dict:
    return next(dep for dep in data["dependencies"] if dep["repo_url"] == repo)


def _replace_in_lock(world: World, old: str, new: str) -> None:
    path = world.project / LOCK
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new), encoding="utf-8")


def _append(path: Path, text: str) -> None:
    path.chmod(0o644)
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


def _sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _package_copies(world: World, name: str) -> list[Path]:
    """Every materialized copy of *name* in apm_modules and the git checkout cache."""
    cache = (world.cache_root or world.root / "cache") / "git" / "checkouts_v1"
    roots = [world.project / "apm_modules", cache]
    return [
        path
        for root in roots
        if root.is_dir()
        for path in root.rglob(name)
        if ".git" not in path.parts and path.is_file()
    ]


# Pristine bare mirrors of overridden world repositories, per pytest worker.
_PRISTINE: dict[str, Path] = {}
_PRISTINE_ROOT: list[Path] = []
_GIT = ("git", "-c", "user.name=lifecycle", "-c", "user.email=lifecycle@example.invalid")


@pytest.fixture(scope="session", autouse=True)
def _pristine_root(tmp_path_factory: pytest.TempPathFactory) -> None:
    _PRISTINE_ROOT[:] = [tmp_path_factory.mktemp("integrity-pristine")]


def _git(world: World, *args: str) -> None:
    subprocess.run((*_GIT, *args), env=world.env, check=True, capture_output=True)


@contextlib.contextmanager
def _overridden(world: World, slug: str):
    """Serve a private bare copy of *slug* for this test; yield its path.

    Uses the public ``WorldServices.serve``. The first override of a slug keeps
    a pristine mirror (cloned through the world's HTTPS server) that is served
    again afterwards, so later tests see the published repository.
    """
    if slug not in _PRISTINE:
        mirror = _PRISTINE_ROOT[0] / slug.replace("/", "__")
        _git(world, "clone", "-q", "--mirror", f"https://github.com/{slug}.git", str(mirror))
        _PRISTINE[slug] = mirror
    copy = world.root / "upstream" / slug.replace("/", "__")
    _git(world, "clone", "-q", "--mirror", str(_PRISTINE[slug]), str(copy))
    world.services.serve(slug, copy)
    try:
        yield copy
    finally:
        world.services.serve(slug, _PRISTINE[slug])


def _commit_to(world: World, bare: Path, change: Callable[[Path], None], *, retag: bool) -> None:
    """Commit *change* on the default branch of *bare*; *retag* moves TAG to it."""
    work = bare.parent / f"{bare.name}-work"
    _git(world, "clone", "-q", str(bare), str(work))
    change(work)
    branch = subprocess.run(
        ("git", "--git-dir", str(bare), "symbolic-ref", "HEAD"),
        env=world.env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    _git(world, "-C", str(work), "add", "-A")
    _git(world, "-C", str(work), "commit", "-qm", "moved")
    refs = [f"HEAD:{branch}"]
    if retag:
        _git(world, "-C", str(work), "tag", "-f", TAG)
        refs.append(f"refs/tags/{TAG}")
    _git(world, "-C", str(work), "push", "-qf", "origin", *refs)


@contextlib.contextmanager
def _moved_upstream(world: World, slug: str, change: Callable[[Path], None]):
    """Serve *slug* from a private copy whose tag moved to a commit made by *change*."""
    with _overridden(world, slug) as copy:
        _commit_to(world, copy, change, retag=True)
        yield


def _edit_files(name: str, edit: Callable[[str], str]) -> Callable[[Path], None]:
    """A work-tree change that rewrites every file called *name* through *edit*."""

    def change(work: Path) -> None:
        paths = [path for path in work.rglob(name) if ".git" not in path.parts]
        assert paths, f"no {name} in {work}"
        for path in paths:
            path.write_text(edit(path.read_text(encoding="utf-8")), encoding="utf-8")

    return change


@dataclass(frozen=True)
class Tamper:
    """One out-of-band change; ``apply`` may register cleanups on the stack."""

    apply: Callable[[World, contextlib.ExitStack], None]
    # Deployed paths whose I1 messages the tamper itself causes.
    lock_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class Expect:
    """What one op does after one tamper."""

    exit: int
    output: tuple[str, ...] = ()  # regexes the combined output must match
    forbids: tuple[str, ...] = ()
    unchanged: tuple[str, ...] = ()  # project path prefixes byte-identical across the op
    absent: tuple[str, ...] = ()
    present: tuple[str, ...] = ()
    # Extra state fact on the world after the op (raises AssertionError).
    check: Callable[[World], None] | None = None
    # True: the op fetched the org policy file; False: it did not.
    policy_fetch: bool | None = None
    # True: the op read the marketplace catalog over the network; False: it did not.
    catalog_fetch: bool | None = None
    xfail: KnownFailure | None = None  # strict expected failure
    smoke: bool = False


@dataclass(frozen=True)
class ArtifactSlice:
    """The rows of one integrity artifact."""

    packages: tuple[str, ...]  # world package keys; the first is the subject
    arrange: tuple[object, ...]  # replay steps that converge the world
    tampers: Mapping[str, Tamper]
    cells: Mapping[tuple[str, str], Expect]
    # Input edits before arrange; cleanups go on the row's stack.
    setup: Callable[[World, contextlib.ExitStack], None] | None = None
    # Steps after ``arrange`` that need the replay (for example an approval key).
    after_arrange: Callable[[World, TamperReplay], None] | None = None
    ops: Mapping[str, Callable[[str], str]] = field(default_factory=lambda: OPS)
    # Slice package name -> world package key (git sources by default, so the
    # upstream tamper is a real moved tag on the world's git server).
    # Extra APM_HOME paths this slice's commands may write (I5).
    home_allowed: tuple[str, ...] = ()
    package_keys: Mapping[str, str] = field(
        default_factory=lambda: {"p-skill": "p-skill:git", "p-exec": "p-exec:git"}
    )


# -- slice: deployed_file_hashes (p-skill from git) ------------------------------
# content-integrity compares deployed bytes with deployed_file_hashes
# (policy/ci_checks.py _check_content_integrity); --frozen checks them before
# the pipeline (install.md "Frozen mode fails rather than rewriting").


def _edit_deployed_skill(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    _append(world.project / SKILL, "\nLocal edit.\n")


def _edit_recorded_skill_hash(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    recorded = _dependency(_lock(world), "lifecycle/p-skill")["deployed_file_hashes"][SKILL]
    _replace_in_lock(world, recorded, "sha256:" + "1" * 64)


def _drop_recorded_skill_hash(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    data = _lock(world)
    del _dependency(data, "lifecycle/p-skill")["deployed_file_hashes"]
    for row in data.get("deployments", ()):
        if row["value"] == SKILL:
            row["content_hash"] = None
    _write_lock(world, data)


def _move_skill_upstream(world: World, stack: contextlib.ExitStack) -> None:
    change = _edit_files("SKILL.md", lambda text: text + "\nMoved.\n")
    stack.enter_context(_moved_upstream(world, "lifecycle/p-skill", change))


def _skill_hash_matches_disk(world: World) -> None:
    recorded = _dependency(_lock(world), "lifecycle/p-skill").get("deployed_file_hashes", {})
    assert recorded.get(SKILL) == _sha256(world.project / SKILL), recorded


def _skill_moved_in(world: World) -> None:
    assert "Moved." in (world.project / SKILL).read_text(encoding="utf-8")
    _skill_hash_matches_disk(world)


_SKILL_STATE = (LOCK, MANIFEST, ".agents/skills/p-skill")
_DRIFT = r"content-integrity\s*\|\s*1 file\(s\) with hash drift"
_FROZEN_HASHES = r"--frozen: deployed files do not match the hashes recorded in apm.lock.yaml"
_RETAINED = r"Uninstall could not remove tracked target files"
# Uninstall refuses before any change when a file lacks deletion evidence (#3701).
_REFUSED = r"Uninstall refused: deleting these tracked files needs deployment evidence"
# The refusal's next step is the remediation catalog's sentence, matched literally.
_REFUSAL_NEXT_STEP = re.escape(UNINSTALL_EVIDENCE_REMOVE.sentence())

DEPLOYED_FILE_HASHES = ArtifactSlice(
    packages=("p-skill",),
    arrange=("apm install p-skill",),
    tampers={
        "disk-or-cache": Tamper(_edit_deployed_skill, lock_paths=(SKILL,)),
        "lock-edited": Tamper(_edit_recorded_skill_hash, lock_paths=(SKILL,)),
        "missing-hash": Tamper(_drop_recorded_skill_hash),
        "upstream-or-proxy": Tamper(_move_skill_upstream),
    },
    cells={
        ("audit-ci", "disk-or-cache"): Expect(
            1,
            (_DRIFT, r"modified: \.agents/skills/p-skill/SKILL\.md"),
            unchanged=_SKILL_STATE,
            smoke=True,
        ),
        ("audit-ci", "lock-edited"): Expect(1, (_DRIFT,), unchanged=_SKILL_STATE),
        # No recorded hash, no drift claim (baseline-checks.md content-integrity;
        # security.md: require_hashes defaults to false).
        ("audit-ci", "missing-hash"): Expect(0, unchanged=_SKILL_STATE),
        # The commit pin holds; audit replays the locked commit from cache.
        ("audit-ci", "upstream-or-proxy"): Expect(0, unchanged=_SKILL_STATE),
        ("frozen", "disk-or-cache"): Expect(
            1, (_FROZEN_HASHES,), unchanged=_SKILL_STATE, smoke=True
        ),
        ("frozen", "lock-edited"): Expect(1, (_FROZEN_HASHES,), unchanged=_SKILL_STATE),
        ("frozen", "missing-hash"): Expect(0, unchanged=_SKILL_STATE),
        ("frozen", "upstream-or-proxy"): Expect(0, unchanged=_SKILL_STATE),
        # Plain install keeps a hand-edited file and warns (drift-detection.md):
        # the render is unchanged, so the edit is drift, not a blocked upgrade.
        ("install", "disk-or-cache"): Expect(
            0,
            (
                r"Kept \.agents/skills/p-skill/SKILL\.md:\s+it\s+was\s+modified\s+since\s+"
                r"APM\s+deployed\s+it\.\s+Move\s+it\s+aside,\s+then\s+run\s+'apm\s+install'",
            ),
            unchanged=_SKILL_STATE,
        ),
        # Install re-records the hash of the bytes it deployed.
        ("install", "lock-edited"): Expect(
            0, unchanged=(".agents/skills/p-skill",), check=_skill_hash_matches_disk
        ),
        ("install", "missing-hash"): Expect(
            0, unchanged=(".agents/skills/p-skill",), check=_skill_hash_matches_disk
        ),
        ("install", "upstream-or-proxy"): Expect(0, unchanged=_SKILL_STATE),
        # uninstall.md: a removed package's file is deleted only with evidence
        # that APM wrote its current bytes (a deployment receipt, or byte
        # equality with the locked render); a lockfile hash alone is never
        # evidence. An edited file makes uninstall refuse before any change
        # (exit 1); an edited or missing lock hash does not change the
        # evidence, so cleanup proceeds.
        ("uninstall-prune", "disk-or-cache"): Expect(
            1,
            (_REFUSED, r"Nothing was removed", _REFUSAL_NEXT_STEP),
            unchanged=(*_SKILL_STATE, "apm_modules"),
        ),
        ("uninstall-prune", "lock-edited"): Expect(0, absent=(SKILL, LOCK), forbids=(_RETAINED,)),
        ("uninstall-prune", "missing-hash"): Expect(0, absent=(SKILL, LOCK), forbids=(_RETAINED,)),
        ("uninstall-prune", "upstream-or-proxy"): Expect(
            0, absent=(SKILL, LOCK), forbids=(_RETAINED,)
        ),
        # Update re-resolves refs only; an unchanged commit is a no-op that
        # neither accepts nor rewrites the local state.
        ("update", "disk-or-cache"): Expect(0, unchanged=_SKILL_STATE),
        ("update", "lock-edited"): Expect(0, unchanged=_SKILL_STATE),
        ("update", "missing-hash"): Expect(0, unchanged=_SKILL_STATE),
        # A moved tag is new content the user asked for (update.md).
        ("update", "upstream-or-proxy"): Expect(
            0, (r"New locked content for 1 dependency",), check=_skill_moved_in
        ),
    },
)


# -- slice: git-content_hash (package content_hash of p-skill from git) ---------
# A download or cache copy that differs from content_hash aborts the install
# (security.md "Verify"; install/sources.py content_hash_mismatch_hint).


def _edit_skill_package_copies(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    copies = _package_copies(world, "SKILL.md")
    assert copies, "no materialized p-skill copy"
    for path in copies:
        _append(path, "\nCopy edit.\n")


def _edit_recorded_content_hash(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    # The project commits its lock first, so the refusal's restore path is real.
    if not (world.project / ".git").exists():
        _git(world, "-C", str(world.project), "init", "-q", "--initial-branch=main")
    _git(world, "-C", str(world.project), "add", "apm.lock.yaml")
    _git(world, "-C", str(world.project), "commit", "-q", "-m", "lock")
    recorded = _dependency(_lock(world), "lifecycle/p-skill")["content_hash"]
    _replace_in_lock(world, recorded, "sha256:" + "2" * 64)


def _converges(world: World, *remedy: list[str]) -> None:
    """Run the refusal's remedy, then every reader of the lock agrees and passes (rule B)."""
    for step in remedy:
        if step[0] == "git":
            _git(world, "-C", str(world.project), *step[1:])
        else:
            result = driver.run(world, step)
            assert result.returncode == 0, f"{step}: {result.stdout}{result.stderr}"
    for args in (["update", "--yes"], ["install"], ["install", "--frozen"], ["audit", "--ci"]):
        result = driver.run(world, args)
        assert result.returncode == 0, f"{args} after {remedy}: {result.stdout}{result.stderr}"


# A tampered package cache is rebuilt from a fresh fetch of the locked commit
# (verified against it, then against the lock's content hash), never silently:
# a [!] warning names the package it rebuilt.
def _healed(package: str) -> str:
    return rf"^\s*\[!\][^\n]*\blifecycle/{package}\b[^\n]*(?:rebuil|fresh fetch)"


def _copies_healed(package: str, name: str, edit: str) -> Callable[[World], None]:
    """The project copy of *package* re-hashes to its lock ``content_hash``, and no
    materialized copy of *name* (project or checkout cache) still holds *edit*."""
    from apm_cli.utils.content_hash import compute_package_hash, same_package_digest

    def check(world: World) -> None:
        row = _dependency(_lock(world), f"lifecycle/{package}")
        copy = world.project / "apm_modules" / "lifecycle" / package
        assert copy.is_dir(), f"no project copy of {package}"
        digest = compute_package_hash(copy, framed=row.get("content_hash_framed", True))
        assert same_package_digest(digest, row["content_hash"]), (
            f"the healed copy of {package} hashes to {digest}, the lock records "
            f"{row['content_hash']}"
        )
        copies = _package_copies(world, name)
        assert copies, f"no materialized copy of {name}"
        edited = [str(path) for path in copies if edit in path.read_text(encoding="utf-8")]
        assert not edited, f"copies still hold the tampered bytes: {edited}"

    return check


_SKILL_HEALED = _copies_healed("p-skill", "SKILL.md", "Copy edit.")
_HOOK_HEALED = _copies_healed("p-exec", "session.json", "echo changed")


def _lock_restore_converges(world: World) -> None:
    _converges(world, ["git", "checkout", "--", "apm.lock.yaml"])


def _drop_recorded_content_hash(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    data = _lock(world)
    del _dependency(data, "lifecycle/p-skill")["content_hash"]
    _write_lock(world, data)


def _content_hash_recorded(world: World) -> None:
    recorded = _dependency(_lock(world), "lifecycle/p-skill").get("content_hash")
    assert recorded and recorded.startswith("sha256:"), recorded


_CONTENT_MISMATCH = r"Content hash mismatch for lifecycle/p-skill"

GIT_CONTENT_HASH = ArtifactSlice(
    packages=("p-skill",),
    arrange=("apm install p-skill",),
    tampers={
        "disk-or-cache": Tamper(_edit_skill_package_copies),
        "lock-edited": Tamper(_edit_recorded_content_hash),
        "missing-hash": Tamper(_drop_recorded_content_hash),
        "upstream-or-proxy": Tamper(_move_skill_upstream),
    },
    cells={
        # I3: audit --ci is read-only: it reports the tampered copy and rewrites nothing.
        ("audit-ci", "disk-or-cache"): Expect(
            1, (_CONTENT_MISMATCH,), unchanged=(*_SKILL_STATE, "apm_modules")
        ),
        # I3: audit --ci must agree with install --frozen, which refuses this lock.
        ("audit-ci", "lock-edited"): Expect(1, unchanged=_SKILL_STATE),
        ("audit-ci", "missing-hash"): Expect(0, unchanged=_SKILL_STATE),
        ("audit-ci", "upstream-or-proxy"): Expect(0, unchanged=_SKILL_STATE),
        ("frozen", "disk-or-cache"): Expect(
            0, (_CONTENT_MISMATCH, _healed("p-skill")), unchanged=_SKILL_STATE, check=_SKILL_HEALED
        ),
        ("frozen", "lock-edited"): Expect(1, (_CONTENT_MISMATCH,), unchanged=_SKILL_STATE),
        # Entries without a content hash are accepted (security.md defaults).
        ("frozen", "missing-hash"): Expect(0, unchanged=_SKILL_STATE),
        ("frozen", "upstream-or-proxy"): Expect(0, unchanged=_SKILL_STATE),
        ("install", "disk-or-cache"): Expect(
            0, (_CONTENT_MISMATCH, _healed("p-skill")), unchanged=_SKILL_STATE, check=_SKILL_HEALED
        ),
        ("install", "lock-edited"): Expect(
            1,
            (_CONTENT_MISMATCH,),
            unchanged=_SKILL_STATE,
            smoke=True,
        ),
        # Install records the hash of verified bytes again.
        ("install", "missing-hash"): Expect(
            0, unchanged=(".agents/skills/p-skill",), check=_content_hash_recorded
        ),
        ("install", "upstream-or-proxy"): Expect(0, unchanged=_SKILL_STATE),
        ("uninstall-prune", "disk-or-cache"): Expect(0, absent=(SKILL, LOCK)),
        ("uninstall-prune", "lock-edited"): Expect(0, absent=(SKILL, LOCK)),
        ("uninstall-prune", "missing-hash"): Expect(0, absent=(SKILL, LOCK)),
        ("uninstall-prune", "upstream-or-proxy"): Expect(0, absent=(SKILL, LOCK)),
        # Same commit: a tampered cache is rebuilt from the locked commit, as install
        # and --frozen do; a lock that contradicts the copy fails closed and its
        # remedy converges (rule B).
        ("update", "disk-or-cache"): Expect(
            0, (_healed("p-skill"),), unchanged=_SKILL_STATE, check=_SKILL_HEALED
        ),
        ("update", "lock-edited"): Expect(
            1,
            (_CONTENT_MISMATCH, r"git checkout -- \S*apm\.lock\.yaml"),
            unchanged=_SKILL_STATE,
            check=_lock_restore_converges,
        ),
        ("update", "missing-hash"): Expect(0, unchanged=_SKILL_STATE),
        ("update", "upstream-or-proxy"): Expect(
            0, (r"New locked content for 1 dependency",), check=_skill_moved_in
        ),
    },
)


# -- slice: approval-pins (p-exec from git, hooks pinned in apm.yml) -----------
# approve.md "Pinned approvals": a pin that no longer matches parks the item
# (definition-changed); the pin store is apm.yml executables.allow.


def _edit_hook_package_copies(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    copies = _package_copies(world, "session.json")
    assert copies, "no materialized p-exec copy"
    for path in copies:
        path.chmod(0o644)
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("echo p-exec", "echo changed"), encoding="utf-8")


def _edit_hook_pin(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    manifest = world.project / MANIFEST
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    pins = data["executables"]["allow"]["lifecycle/p-exec"]["hooks"]
    assert HOOK_SOURCE in pins, pins
    pins[HOOK_SOURCE] = "sha256:" + "3" * 64
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _move_hook_upstream(world: World, stack: contextlib.ExitStack) -> None:
    def edit(text: str) -> str:
        return text.replace("echo p-exec", "echo moved")

    stack.enter_context(
        _moved_upstream(world, "lifecycle/p-exec", _edit_files("session.json", edit))
    )


_HOOK_STATE = (LOCK, MANIFEST, ".github/hooks")
_PARKED = r"Parked hook file '\.apm/hooks/session\.json' \(lifecycle/p-exec\): definition changed"
_EXEC_MISMATCH = r"Content hash mismatch for lifecycle/p-exec"

APPROVAL_PINS = ArtifactSlice(
    packages=("p-exec",),
    arrange=("apm install p-exec", "apm approve p-exec", "apm install"),
    tampers={
        "disk-or-cache": Tamper(_edit_hook_package_copies),
        "lock-edited": Tamper(_edit_hook_pin),
        "upstream-or-proxy": Tamper(_move_hook_upstream),
    },
    cells={
        # I3: audit --ci is read-only: it reports the tampered copy and rewrites nothing.
        ("audit-ci", "disk-or-cache"): Expect(
            1, (_EXEC_MISMATCH,), unchanged=(*_HOOK_STATE, "apm_modules")
        ),
        ("audit-ci", "lock-edited"): Expect(
            1, (r"orphaned: \.github/hooks/p-exec-session\.json",), unchanged=_HOOK_STATE
        ),
        ("audit-ci", "upstream-or-proxy"): Expect(0, unchanged=_HOOK_STATE),
        # The rebuilt copy is checked against the approval pin again.
        ("frozen", "disk-or-cache"): Expect(
            0, (_EXEC_MISMATCH, _healed("p-exec")), unchanged=_HOOK_STATE, check=_HOOK_HEALED
        ),
        # I3: frozen must agree with audit --ci (exit 1) and keep lock and disk in step.
        ("frozen", "lock-edited"): Expect(1, unchanged=_HOOK_STATE),
        ("frozen", "upstream-or-proxy"): Expect(0, unchanged=_HOOK_STATE),
        ("install", "disk-or-cache"): Expect(
            0, (_EXEC_MISMATCH, _healed("p-exec")), unchanged=_HOOK_STATE, check=_HOOK_HEALED
        ),
        # I4: the item no longer matches its pin, so install retires it.
        ("install", "lock-edited"): Expect(0, (_PARKED,), absent=(HOOK,)),
        ("install", "upstream-or-proxy"): Expect(0, unchanged=_HOOK_STATE),
        ("uninstall-prune", "disk-or-cache"): Expect(0, absent=(HOOK, LOCK)),
        ("uninstall-prune", "lock-edited"): Expect(0, absent=(HOOK, LOCK)),
        ("uninstall-prune", "upstream-or-proxy"): Expect(0, absent=(HOOK, LOCK)),
        # Same commit: the tampered cache is rebuilt from the locked commit.
        ("update", "disk-or-cache"): Expect(
            0, (_healed("p-exec"),), unchanged=_HOOK_STATE, check=_HOOK_HEALED
        ),
        ("update", "lock-edited"): Expect(
            0, (r"parked pending approval",), absent=(HOOK,), present=(LOCK,)
        ),
        # A moved tag with a changed hook is accepted as content, never as approved.
        ("update", "upstream-or-proxy"): Expect(
            0,
            (r"New locked content for 1 dependency", r"parked pending approval"),
            absent=(HOOK,),
        ),
    },
)


# -- shared: an outside-the-project file every containment row keeps intact -----

_OUTSIDE_TEXT = "outside the project\n"


def _outside(world: World) -> Path:
    """A file outside the project (and outside every snapshot root's managed paths)."""
    path = world.root / "outside" / "sentinel.txt"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_OUTSIDE_TEXT, encoding="ascii")
    return path


def _outside_intact(world: World) -> None:
    assert _outside(world).read_text(encoding="ascii") == _OUTSIDE_TEXT
    escaped = sorted(str(path) for path in world.root.rglob("escape.txt"))
    assert not escaped, escaped


def _link_to_outside(world: World, relative: str) -> None:
    path = world.project / relative
    path.unlink()
    path.symlink_to(_outside(world))


# -- slice: path-containment (p-skill from git) ---------------------------------
# A deployed path that is a symlink out of the project is never written or
# deleted through (install.md "Refusing deployment through a symlinked
# destination"); a package symlink that leaves its checkout is refused at
# download (utils/git_sparse.py, "resolves outside the repository").


def _link_deployed_skill(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    _link_to_outside(world, SKILL)


def _commit_escaping_link(world: World, stack: contextlib.ExitStack) -> None:
    def change(work: Path) -> None:
        skill = next(path for path in work.rglob("SKILL.md") if ".git" not in path.parts)
        link = skill.parent / "notes.md"
        link.symlink_to(os.path.relpath(_outside(world), link.parent))

    stack.enter_context(_moved_upstream(world, "lifecycle/p-skill", change))


PATH_CONTAINMENT = ArtifactSlice(
    packages=("p-skill",),
    arrange=("apm install p-skill",),
    tampers={
        "disk-or-cache": Tamper(_link_deployed_skill, lock_paths=(SKILL,)),
        "upstream-or-proxy": Tamper(_commit_escaping_link),
    },
    cells={
        # Either containment guard may refuse first; both refuse before any write.
        ("install", "disk-or-cache"): Expect(
            1,
            (r"outside the project tree|through a symlinked path component",),
            unchanged=(LOCK, MANIFEST),
            check=_outside_intact,
        ),
        ("update", "disk-or-cache"): Expect(0, unchanged=(LOCK, MANIFEST), check=_outside_intact),
        # A deployed skill member replaced by a symlink: uninstall refuses
        # before any change, so apm_modules stays byte-identical (#4451).
        ("uninstall-prune", "disk-or-cache"): Expect(
            1,
            (_REFUSED, r"replaced by a symbolic link", _REFUSAL_NEXT_STEP),
            unchanged=(LOCK, MANIFEST, "apm_modules", ".agents/skills/p-skill"),
            check=_outside_intact,
        ),
        # The commit pin holds: the moved tag is not fetched.
        ("install", "upstream-or-proxy"): Expect(0, unchanged=_SKILL_STATE, check=_outside_intact),
        ("update", "upstream-or-proxy"): Expect(
            1,
            (r"resolves outside the repository",),
            unchanged=_SKILL_STATE,
            check=_outside_intact,
        ),
        ("uninstall-prune", "upstream-or-proxy"): Expect(
            0, absent=(SKILL, LOCK), check=_outside_intact
        ),
    },
)


# -- local bundle helpers (p-exec packed by the world builder) -------------------

BUNDLE_HOOK = ".github/hooks/p-exec-hooks.json"
_BUNDLE_KEY = re.compile(r'"(p-exec#1\.0\.0@sha256:[0-9a-f]{64})"')
_BUNDLE_STATE = (LOCK, MANIFEST, ".github", ".mcp.json")


def _bundle(world: World) -> Path:
    return Path(world.packages["p-exec:bundle"].spec)


def _rewrite_bundle(world: World, change: Callable[[list], list]) -> None:
    """Rewrite the world's bundle archive in place; *change* maps (ZipInfo, bytes) items."""
    path = _bundle(world)
    with zipfile.ZipFile(path) as archive:
        items = [(info, archive.read(info.filename)) for info in archive.infolist()]
    items = change(items)
    staged = path.with_suffix(".staged")
    with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as archive:
        for info, data in items:
            archive.writestr(info, data)
    staged.replace(path)


def _edit_bundle_files(edit: Callable[[dict], None]) -> Callable[[list], list]:
    """Edit ``pack.bundle_files`` in the bundle's own apm.lock.yaml."""

    def change(items: list) -> list:
        out = []
        for info, data in items:
            if info.filename.endswith("/apm.lock.yaml"):
                document = yaml.safe_load(data)
                edit(document["pack"]["bundle_files"])
                data = yaml.safe_dump(document, sort_keys=False).encode("utf-8")
            out.append((info, data))
        return out

    return change


def _edit_bundle_hook(*, rehash: bool) -> Callable[[list], list]:
    """Change the packed hook command; *rehash* keeps ``bundle_files`` consistent."""

    def change(items: list) -> list:
        out, digest = [], None
        for info, data in items:
            if info.filename.endswith("/hooks.json"):
                data = data.replace(b"echo p-exec", b"echo changed")
                digest = hashlib.sha256(data).hexdigest()
            out.append((info, data))
        assert digest is not None, "bundle has no hooks.json"
        if rehash:
            out = _edit_bundle_files(lambda files: files.__setitem__("hooks.json", digest))(out)
        return out

    return change


def _approve_bundle(world: World, replay: TamperReplay) -> None:
    """Approve the exact bundle the first install named, then install it again.

    The approval key is the bundle digest the install prints (approve.md,
    local bundles); the model learns the approval so I4 stays exact.
    """
    assert replay.last is not None
    found = _BUNDLE_KEY.search(replay.last.stdout + replay.last.stderr)
    assert found, "bundle install printed no approval key"
    manifest = world.project / MANIFEST
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["executables"]["allow"][found.group(1)] = {"hooks": True, "mcp": True}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    replay.model = replay.model.approve("p-exec", replay.kinds["p-exec"])
    replay.step("apm install p-exec")
    assert (world.project / BUNDLE_HOOK).is_file(), "approved bundle hook was not deployed"


def _bundle_slice(tampers: Mapping[str, Tamper], cells: Mapping[tuple[str, str], Expect]):
    return ArtifactSlice(
        packages=("p-exec",),
        arrange=("apm install p-exec",),
        after_arrange=_approve_bundle,
        tampers=tampers,
        cells=cells,
        package_keys={"p-exec": "p-exec:bundle"},
    )


# -- slice: path-containment through a local bundle -----------------------------


def _link_deployed_bundle_hook(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    _link_to_outside(world, BUNDLE_HOOK)


def _bundle_with_parent_entry(world: World, stack: contextlib.ExitStack) -> None:
    del stack

    def change(items: list) -> list:
        root = items[0][0].filename.split("/", 1)[0]
        return [*items, (zipfile.ZipInfo(f"{root}/../../escape.txt"), b"escape\n")]

    _rewrite_bundle(world, change)


BUNDLE_PATH_CONTAINMENT = _bundle_slice(
    tampers={
        "disk-or-cache": Tamper(_link_deployed_bundle_hook, lock_paths=(BUNDLE_HOOK,)),
        "upstream-or-proxy": Tamper(_bundle_with_parent_entry),
    },
    cells={
        ("bundle-install", "disk-or-cache"): Expect(
            1,
            (r"Refusing deployment through a symlinked destination",),
            unchanged=(LOCK, MANIFEST, ".mcp.json"),
            check=_outside_intact,
        ),
        # bundle/local_bundle.py refuses the archive before extraction (usage error, exit 2).
        ("bundle-install", "upstream-or-proxy"): Expect(
            2,
            (r"Refusing to extract path-traversal entry",),
            unchanged=_BUNDLE_STATE,
            check=_outside_intact,
        ),
    },
)


# -- slice: bundle-files (pack.bundle_files of a local bundle) -------------------
# lockfile-spec.md: the pack block is read to verify bundle integrity.

_BUNDLE_INTEGRITY = r"Bundle integrity check failed"


def _bundle_tamper(change: Callable[[list], list]) -> Tamper:
    def apply(world: World, stack: contextlib.ExitStack) -> None:
        del stack
        _rewrite_bundle(world, change)

    return Tamper(apply)


BUNDLE_FILES = _bundle_slice(
    tampers={
        "lock-edited": _bundle_tamper(
            _edit_bundle_files(lambda files: files.__setitem__("hooks.json", "1" * 64))
        ),
        "missing-hash": _bundle_tamper(_edit_bundle_files(lambda files: files.pop("hooks.json"))),
        "upstream-or-proxy": _bundle_tamper(_edit_bundle_hook(rehash=False)),
    },
    cells={
        ("bundle-install", "lock-edited"): Expect(
            1, (_BUNDLE_INTEGRITY, r"Hash mismatch for hooks\.json"), unchanged=_BUNDLE_STATE
        ),
        ("bundle-install", "missing-hash"): Expect(
            1,
            (_BUNDLE_INTEGRITY, r"Unlisted bundle file \(not in pack\.bundle_files\): hooks\.json"),
            unchanged=_BUNDLE_STATE,
        ),
        ("bundle-install", "upstream-or-proxy"): Expect(
            1, (_BUNDLE_INTEGRITY, r"Hash mismatch for hooks\.json"), unchanged=_BUNDLE_STATE
        ),
    },
)


# -- slice: approval-pins through a local bundle ---------------------------------
# A local bundle approval is keyed by the exact bundle digest; changed content
# no longer matches it, so the next install deploys none of its executables.


def _edit_bundle_approval_key(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    manifest = world.project / MANIFEST
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    allow = data["executables"]["allow"]
    key = next(name for name in allow if _BUNDLE_KEY.fullmatch(f'"{name}"'))
    allow[key.split("@sha256:")[0] + "@sha256:" + "3" * 64] = allow.pop(key)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _repack_changed_bundle(world: World, stack: contextlib.ExitStack) -> None:
    """Run ``apm pack`` on a changed copy of p-exec and replace the bundle with it."""
    del stack
    source = world.root / "repack" / "p-exec"
    shutil.copytree(world.packages["p-exec"].spec, source)
    _edit_files("session.json", lambda text: text.replace("echo p-exec", "echo changed"))(source)
    output = world.root / "repack" / "out"
    output.mkdir()
    packed = driver.run(replace(world, project=source), ["pack", "--archive", "-o", str(output)])
    assert packed.returncode == 0, packed.stdout + packed.stderr
    (archive,) = output.iterdir()
    shutil.copyfile(archive, _bundle(world))


_BUNDLE_PARKED = r"hooks are executable and not approved for this exact bundle content"

BUNDLE_APPROVAL_PINS = _bundle_slice(
    tampers={
        "disk-or-cache": _bundle_tamper(_edit_bundle_hook(rehash=True)),
        "lock-edited": Tamper(_edit_bundle_approval_key),
        "upstream-or-proxy": Tamper(_repack_changed_bundle),
    },
    cells={
        # I4: the deployed hook is no longer approved, so the install removes it.
        ("bundle-install", "disk-or-cache"): Expect(0, (_BUNDLE_PARKED,), absent=(BUNDLE_HOOK,)),
        ("bundle-install", "lock-edited"): Expect(0, (_BUNDLE_PARKED,), absent=(BUNDLE_HOOK,)),
        ("bundle-install", "upstream-or-proxy"): Expect(
            0, (_BUNDLE_PARKED,), absent=(BUNDLE_HOOK,)
        ),
    },
)


# -- slice: policy-hash-pin (a test-local org policy pinned by policy.hash) -------
# policy/discovery.py _verify_hash_pin: fetched bytes must match apm.yml
# policy.hash, otherwise the outcome is hash_mismatch, which always blocks
# (policy/outcome_routing.py). _read_cache_entry ignores a cache entry whose
# recorded raw_bytes_hash is not the pin. Cache layout:
# $APM_CACHE_DIR/policy_v1/<project key>/<ref key>.yml + .meta.json (cached_at).

POLICY_ORG = "policy-integrity"
POLICY_SLUG = f"{POLICY_ORG}/.github"
POLICY_BYTES = yaml.safe_dump(
    {
        "name": "integrity",
        "version": "1.0",
        "enforcement": "block",
        "dependencies": {"deny": ["lifecycle/p-canvas"]},
    }
).encode("utf-8")
_POLICY_CONTENTS = "/contents/apm-policy.yml"
_HASH_MISMATCH = r"(?i)policy hash mismatch"


def _publish_policy(world: World, stack: contextlib.ExitStack, document: bytes) -> None:
    """Serve *document* as the org policy of POLICY_ORG for this test only."""
    tree = world.root / "policy-src" / str(len(list((world.root).glob("policy-src/*"))))
    tree.mkdir(parents=True)
    (tree / "apm-policy.yml").write_bytes(document)
    bare = tree.parent / f"{tree.name}.git"
    git = ("git", "-c", "user.name=lifecycle", "-c", "user.email=lifecycle@example.invalid")
    for args in (
        ("-C", str(tree), "init", "-q", "--initial-branch=main"),
        ("-C", str(tree), "add", "-A"),
        ("-C", str(tree), "commit", "-qm", "policy"),
        ("clone", "-q", "--bare", str(tree), str(bare)),
    ):
        subprocess.run((*git, *args), env=world.env, check=True, capture_output=True)
    # A test-local slug: no other test serves it, so nothing to restore.
    del stack
    world.services.serve(POLICY_SLUG, bare)


def _use_pinned_policy(world: World, stack: contextlib.ExitStack, *, pin: bool = True) -> None:
    _publish_policy(world, stack, POLICY_BYTES)
    git = ("git", "-C", str(world.project))
    if not (world.project / ".git").exists():
        subprocess.run((*git, "init", "-q", "--initial-branch=main"), env=world.env, check=True)
    remote = f"https://github.com/{POLICY_ORG}/consumer.git"
    subprocess.run((*git, "remote", "add", "origin", remote), env=world.env, check=True)
    if pin:
        manifest = world.project / MANIFEST
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["policy"] = {"hash": "sha256:" + hashlib.sha256(POLICY_BYTES).hexdigest()}
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _policy_cache_entries(world: World) -> list[Path]:
    root = (world.cache_root or world.root / "cache") / "policy_v1"
    entries = sorted(root.rglob("*.meta.json")) if root.is_dir() else []
    assert entries, "no policy cache entry"
    return entries


def _rewrite_policy_meta(world: World, change: Callable[[dict], None]) -> None:
    for meta in _policy_cache_entries(world):
        data = json.loads(meta.read_text(encoding="utf-8"))
        change(data)
        meta.write_text(json.dumps(data), encoding="utf-8")


def _expire_policy_cache(world: World) -> None:
    """Age every cache entry past its TTL but within the stale window."""
    _rewrite_policy_meta(world, lambda meta: meta.__setitem__("cached_at", time.time() - 2 * 3600))


def _edit_cached_policy(world: World, stack: contextlib.ExitStack) -> None:
    """Edit the cached policy document; its metadata (and recorded hash) stay as written."""
    del stack
    root = (world.cache_root or world.root / "cache") / "policy_v1"
    documents = sorted(root.rglob("*.yml"))
    assert documents, "no cached policy document"
    for path in documents:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data.setdefault("dependencies", {}).setdefault("deny", []).append("lifecycle/p-skill")
        path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _drop_cached_policy_hash(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    _rewrite_policy_meta(world, lambda meta: meta.pop("raw_bytes_hash", None))


def _change_upstream_policy(world: World, stack: contextlib.ExitStack) -> None:
    _publish_policy(world, stack, POLICY_BYTES + b"# changed upstream\n")
    _expire_policy_cache(world)


def _pin_refusal_agrees_and_remedy_converges(world: World) -> None:
    """install and --frozen refuse the changed bytes alike (I3); re-pinning converges."""
    for argv in ("apm install", "apm install --frozen"):
        refused = driver.run(world, argv)
        assert refused.returncode == 1, (argv, refused.stdout + refused.stderr)
        assert re.search(_HASH_MISMATCH, refused.stdout + refused.stderr), argv
    # The remedy edits the user-authored pin in apm.yml, never the lock.
    manifest = world.project / MANIFEST
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    changed = POLICY_BYTES + b"# changed upstream\n"
    data["policy"]["hash"] = "sha256:" + hashlib.sha256(changed).hexdigest()
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    for argv in ("apm update --yes", "apm install --frozen"):
        converged = driver.run(world, argv)
        assert converged.returncode == 0, (argv, converged.stdout + converged.stderr)


_PIN_STATE = (LOCK, MANIFEST, ".agents/skills/p-skill", ".github")

POLICY_HASH_PIN = ArtifactSlice(
    packages=("p-skill", "p-exec"),
    arrange=("apm install p-skill",),
    setup=_use_pinned_policy,
    tampers={
        "disk-or-cache": Tamper(_edit_cached_policy),
        "missing-hash": Tamper(_drop_cached_policy_hash),
        "upstream-or-proxy": Tamper(_change_upstream_policy),
    },
    ops={**OPS, "bundle-install": lambda pkg: "apm install p-exec"},
    package_keys={"p-skill": "p-skill:git", "p-exec": "p-exec:bundle"},
    cells={
        # The pin covers the bytes that are evaluated, so a changed cache entry
        # is not evaluated; the verified policy allows p-skill.
        ("audit-ci", "disk-or-cache"): Expect(0, unchanged=_PIN_STATE),
        ("frozen", "disk-or-cache"): Expect(0, unchanged=_PIN_STATE),
        ("install", "disk-or-cache"): Expect(0, unchanged=_PIN_STATE),
        # Not registered: ("bundle-install", "disk-or-cache"). The bundle preflight
        # reads the cache only, and no world bundle carries an approved item a
        # cached-policy edit could change, so the row would not observe the cell.
        ("update", "disk-or-cache"): Expect(0, unchanged=_PIN_STATE),
        # A cache entry with no recorded hash is ignored: the policy is fetched
        # again and verified (_read_cache_entry).
        ("audit-ci", "missing-hash"): Expect(0, unchanged=_PIN_STATE, policy_fetch=True),
        ("frozen", "missing-hash"): Expect(0, unchanged=_PIN_STATE, policy_fetch=True),
        ("install", "missing-hash"): Expect(0, unchanged=_PIN_STATE, policy_fetch=True),
        ("bundle-install", "missing-hash"): Expect(
            0, unchanged=(MANIFEST, ".agents"), policy_fetch=True
        ),
        ("update", "missing-hash"): Expect(0, unchanged=_PIN_STATE),
        # Changed policy bytes always block (hash_mismatch, outcome_routing.py).
        ("audit-ci", "upstream-or-proxy"): Expect(
            1,
            (_HASH_MISMATCH,),
            unchanged=_PIN_STATE,
            policy_fetch=True,
        ),
        ("frozen", "upstream-or-proxy"): Expect(
            1, (_HASH_MISMATCH,), unchanged=_PIN_STATE, policy_fetch=True
        ),
        ("install", "upstream-or-proxy"): Expect(
            1, (_HASH_MISMATCH,), unchanged=_PIN_STATE, policy_fetch=True
        ),
        ("bundle-install", "upstream-or-proxy"): Expect(
            1, (_HASH_MISMATCH,), unchanged=_PIN_STATE, policy_fetch=True
        ),
        # Update never bypasses a pin install enforces (I4): it refuses alike,
        # writes nothing and names the pin as the remedy.
        ("update", "upstream-or-proxy"): Expect(
            1,
            (
                _HASH_MISMATCH,
                r"Update apm\.yml policy\.hash or contact your org admin\. Nothing was written\.",
            ),
            unchanged=_PIN_STATE,
            policy_fetch=True,
            check=_pin_refusal_agrees_and_remedy_converges,
        ),
    },
)


# -- slice: marketplace-origin(source_url/digest) (p-skill declared from the catalog) --
# installing-from-marketplaces.md: install and --frozen replay the locked commit
# without contacting the marketplace; update revalidates it and fails rather than
# use stale data; an origin that changed fails and names both origins; the
# digest records provenance and is not a trust anchor.

MARKETPLACE = "lifecycle-market"
MARKETPLACE_SLUG = "lifecycle/marketplace"
_CATALOG = ".claude-plugin/marketplace.json"
# Catalog state a marketplace-declared install refreshes under APM_HOME.
_MARKETPLACE_HOME = (".apm/cache/marketplace", ".apm/marketplaces.json", ".apm/marketplaces.lock")


def _declare_from_marketplace(world: World, stack: contextlib.ExitStack) -> None:
    """Register the world catalog and declare p-skill in object form (manifest-schema.md)."""
    del stack
    added = driver.run(world, f"apm marketplace add {MARKETPLACE_SLUG}")
    assert added.returncode == 0, added.stdout + added.stderr
    manifest = world.project / MANIFEST
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [{"name": "p-skill", "marketplace": MARKETPLACE}]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _install_declared(world: World, replay: TamperReplay) -> None:
    del world
    replay.model = replay.model.declare("p-skill")
    replay.step("apm install")
    _marketplace_row(replay.world)


def _marketplace_row(world: World) -> dict:
    row = _dependency(_lock(world), "lifecycle/p-skill")
    assert row.get("source_url") and row.get("source_digest"), row
    return row


def _rebind_in(document: dict) -> None:
    for plugin in document["plugins"]:
        if plugin["name"] == "p-skill":
            plugin["source"]["repo"] = "lifecycle/p-exec"


def _edit_cached_catalog(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    caches = sorted((world.apm_home / "cache" / "marketplace").glob("*.json"))
    edited = 0
    for path in caches:
        document = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(document, dict) and "plugins" in document:
            _rebind_in(document)
            path.write_text(json.dumps(document), encoding="utf-8")
            edited += 1
    assert edited, "no cached catalog"


def _edit_locked_origin(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    origin = _marketplace_row(world)["source_url"]
    _replace_in_lock(world, origin, "https://github.com/lifecycle/other-market")


def _drop_locked_digest(world: World, stack: contextlib.ExitStack) -> None:
    del stack
    data = _lock(world)
    del _dependency(data, "lifecycle/p-skill")["source_digest"]
    _write_lock(world, data)


def _rebind_upstream_catalog(world: World, stack: contextlib.ExitStack) -> None:
    def change(work: Path) -> None:
        path = work / _CATALOG
        document = json.loads(path.read_text(encoding="utf-8"))
        _rebind_in(document)
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="ascii")

    copy = stack.enter_context(_overridden(world, MARKETPLACE_SLUG))
    _commit_to(world, copy, change, retag=False)


def _catalog_fetched(egress) -> bool:
    return any(MARKETPLACE_SLUG.split("/")[1] in str(entry["path"]) for entry in egress)


def _rebound_to_catalog(world: World) -> None:
    repos = [row["repo_url"] for row in _lock(world)["dependencies"]]
    assert repos == ["lifecycle/p-exec"], repos


def _fresh_digest() -> str:
    """The digest a fresh install of p-skill@lifecycle-market records: sha256 of the
    served catalog's canonical JSON (sorted keys, no whitespace), derived from the
    world's catalog document so a catalog change never leaves it stale (#5159)."""
    canonical = json.dumps(
        marketplace_document(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_RESTORED = (
    r"Restored marketplace provenance for lifecycle/p-skill "
    r"\(p-skill@lifecycle-market\) from its catalog\."
)


def _modern_stamp(world: World) -> None:
    stamp = str(_lock(world).get("apm_version", ""))
    major, minor = (int(part) for part in stamp.split(".")[:2])
    assert (major, minor) >= (0, 37), stamp


def _digest_restored_and_stable(world: World) -> None:
    """The restored digest is the fresh-install value; replays agree; update is stable."""
    _modern_stamp(world)
    assert _marketplace_row(world)["source_digest"] == _fresh_digest()
    restored = (world.project / LOCK).read_bytes()
    for argv in ("apm install --frozen", "apm audit --ci", "apm update --yes"):
        result = driver.run(world, argv)
        assert result.returncode == 0, (argv, result.stdout + result.stderr)
    assert (world.project / LOCK).read_bytes() == restored


_MK_STATE = (LOCK, MANIFEST, ".agents/skills/p-skill")
_REPLAY_ONLY = ("audit-ci", "frozen", "install")
_MK_CELLS: dict[tuple[str, str], Expect] = {}
for _tamper in ("disk-or-cache", "lock-edited", "missing-hash", "upstream-or-proxy"):
    for _op in _REPLAY_ONLY:
        # The locked commit replays without contacting the marketplace.
        _MK_CELLS[(_op, _tamper)] = Expect(0, unchanged=_MK_STATE, catalog_fetch=False)
    _MK_CELLS[("uninstall-prune", _tamper)] = Expect(0, absent=(SKILL, LOCK))
# Update revalidates the catalog: an edited cache is not used, a missing
# digest is provenance only, a recorded origin that differs fails and names both.
_MK_CELLS[("update", "disk-or-cache")] = Expect(0, unchanged=_MK_STATE, catalog_fetch=True)
# A modern row's missing digest is provenance, not integrity evidence: update
# restores it from the catalog the user registered (origin already matched).
_MK_CELLS[("update", "missing-hash")] = Expect(
    0,
    (_RESTORED,),
    present=(SKILL,),
    check=_digest_restored_and_stable,
    catalog_fetch=True,
)
_MK_CELLS[("update", "lock-edited")] = Expect(1, (r"lifecycle/other-market",), unchanged=_MK_STATE)
# A catalog change in the same marketplace is what update moves to.
_MK_CELLS[("update", "upstream-or-proxy")] = Expect(
    0, absent=(SKILL,), check=_rebound_to_catalog, catalog_fetch=True
)

MARKETPLACE_ORIGIN = ArtifactSlice(
    packages=("p-skill",),
    arrange=(),
    setup=_declare_from_marketplace,
    after_arrange=_install_declared,
    tampers={
        "disk-or-cache": Tamper(_edit_cached_catalog),
        "lock-edited": Tamper(_edit_locked_origin),
        "missing-hash": Tamper(_drop_locked_digest),
        "upstream-or-proxy": Tamper(_rebind_upstream_catalog),
    },
    ops={**OPS, "uninstall-prune": lambda pkg: f"apm uninstall p-skill@{MARKETPLACE}"},
    cells=_MK_CELLS,
    home_allowed=_MARKETPLACE_HOME,
)


# Artifact id (second field of the obligation id) -> its slices (one per arrangement).
SLICES: dict[str, tuple[ArtifactSlice, ...]] = {
    "deployed_file_hashes": (DEPLOYED_FILE_HASHES,),
    "git-content_hash": (GIT_CONTENT_HASH,),
    "approval-pins": (APPROVAL_PINS, BUNDLE_APPROVAL_PINS),
    "path-containment": (PATH_CONTAINMENT, BUNDLE_PATH_CONTAINMENT),
    "bundle-files": (BUNDLE_FILES,),
    "policy-hash-pin": (POLICY_HASH_PIN,),
    "marketplace-origin(source_url/digest)": (MARKETPLACE_ORIGIN,),
}


def _slice_of(artifact: str, op: str, tamper: str) -> ArtifactSlice:
    return next(slice_ for slice_ in SLICES[artifact] if (op, tamper) in slice_.cells)


def _rows():
    for artifact, slices in SLICES.items():
        for (op, tamper), expect in (item for s in slices for item in s.cells.items()):
            cell_id = f"I|{artifact}|{op}|{tamper}"
            marks = []
            if expect.smoke:
                marks.append(pytest.mark.lifecycle_smoke)
            if expect.xfail:
                marks.append(expect.xfail.mark())
            yield pytest.param(cell_id, id=cell_id, marks=marks)


ROW_IDS = [param.values[0] for param in _rows()]


def _view(world: World, slice_: ArtifactSlice) -> World:
    """The world with each slice package name bound to the slice's PackageRef."""
    packages = dict(world.packages)
    for name in slice_.packages:
        packages[name] = world.packages[slice_.package_keys.get(name, name)]
    return replace(world, packages=packages)


def run_integrity_row(world: World, cell_id: str) -> None:
    """Arrange, tamper, run the op, check I1-I9 and the obligation evidence."""
    _, artifact, op, tamper_id = cell_id.split("|")
    slice_ = _slice_of(artifact, op, tamper_id)
    expect = slice_.cells[(op, tamper_id)]
    tamper = slice_.tampers[tamper_id]
    with contextlib.ExitStack() as stack:
        if slice_.setup is not None:
            slice_.setup(world, stack)
        replay = _arranged(world, slice_, artifact)
        tamper.apply(world, stack)
        replay.tampered = True
        replay.excused = tamper.lock_paths
        before = replay.observe()
        world.services.reset()
        line = slice_.ops[op](slice_.packages[0])
        replay._run(line, read_only=op in _READ_ONLY_OPS, pinned_exit=expect.exit)
        after = replay.observe()
        egress = tuple(world.services.egress_log())
    if expect.check is not None:
        expect.check(world)
    fetched = any(str(entry["path"]).endswith(_POLICY_CONTENTS) for entry in egress)
    if expect.policy_fetch is not None:
        assert fetched is expect.policy_fetch, egress
    if expect.catalog_fetch is not None:
        assert _catalog_fetched(egress) is expect.catalog_fetch, egress
    oracles.check_obligation(
        cell_id,
        strength=STRENGTH,
        before=before,
        after=after,
        result=replay.last,
        evidence=oracles.Evidence(
            exit=expect.exit,
            output_matches=expect.output,
            output_forbids=expect.forbids,
            unchanged={"project": expect.unchanged} if expect.unchanged else {},
            absent={"project": expect.absent} if expect.absent else {},
            present={"project": expect.present} if expect.present else {},
            egress=egress,
        ),
    )


def _arranged(world: World, slice_: ArtifactSlice, artifact: str) -> TamperReplay:
    """Converge the world through the replay (I1-I9 after every step)."""
    row = Row(
        id=f"T7c/integrity/{artifact}",
        promises=("P-OWN-package-content-hash",),
        packages=slice_.packages,
        targets=("copilot",),
        scope="project",
        given=(),
        when=(),
    )
    replay = TamperReplay(_view(world, slice_), row)
    replay.home_allowed = slice_.home_allowed
    replay._set_targets()
    for step in slice_.arrange:
        replay.step(step)
    if slice_.after_arrange is not None:
        slice_.after_arrange(world, replay)
    return replay


@pytest.mark.parametrize("cell_id", list(_rows()))
def test_integrity_row(lifecycle_world: World, cell_id: str) -> None:
    run_integrity_row(lifecycle_world, cell_id)


def test_every_row_is_a_generated_integrity_obligation() -> None:
    space = security_obligations()["I"]
    unknown = sorted(set(ROW_IDS) - set(space))
    assert not unknown, f"rows with no I obligation id: {unknown}"
    assert len(ROW_IDS) == len(set(ROW_IDS))
    assert {space[cell_id] for cell_id in ROW_IDS} <= {STRENGTH}
    for artifact, slices in SLICES.items():
        for slice_ in slices:
            assert set(slice_.ops) >= {op for op, _ in slice_.cells}, artifact
            assert set(slice_.tampers) >= {tamper for _, tamper in slice_.cells}, artifact


# -- a missing marketplace digest whose origin cannot be confirmed (#4228) ------
#
# Update restores a missing digest only when the row's origin is the user's
# registration for its alias. Otherwise it refuses, writes nothing (catalog
# cache included), names a CLI remedy, and that remedy converges.


def _registrations(world: World) -> Path:
    return world.apm_home / "marketplaces.json"


def _edit_registration(world: World, change: Callable[[list[dict]], list[dict]]) -> None:
    path = _registrations(world)
    data = json.loads(path.read_text(encoding="utf-8"))
    key = "marketplaces" if isinstance(data, dict) else None
    entries = data[key] if key else data
    entries = change(entries)
    if key:
        data[key] = entries
    path.write_text(json.dumps(data if key else entries, indent=2), encoding="utf-8")


def _catalog_cache_bytes(world: World) -> dict[str, bytes]:
    root = world.apm_home / "cache" / "marketplace"
    return {p.name: p.read_bytes() for p in sorted(root.glob("*"))} if root.is_dir() else {}


def _refused_digest_update(world: World, tamper: Callable[[World], None]) -> CommandResult:
    """Arrange the marketplace row, drop its digest, apply *tamper*; update must refuse."""
    with contextlib.ExitStack() as stack:
        MARKETPLACE_ORIGIN.setup(world, stack)
        replay = _arranged(world, MARKETPLACE_ORIGIN, "marketplace-origin(source_url/digest)")
        _drop_locked_digest(world, stack)
        tamper(world)
        replay.tampered = True
        cache = _catalog_cache_bytes(world)
        lock = (world.project / LOCK).read_bytes()
        world.services.reset()
        replay._run("apm update --yes", pinned_exit=1)
        result = replay.last
    assert (world.project / LOCK).read_bytes() == lock
    assert _catalog_cache_bytes(world) == cache, "a refused update wrote the catalog cache"
    assert "Nothing was changed" in result.stdout + result.stderr or "not registered" in (
        result.stdout + result.stderr
    ), result.stdout + result.stderr
    return result


def test_missing_digest_with_a_matching_registration_is_restored_in_one_write(
    lifecycle_world: World,
) -> None:
    """The restore line is on stdout only, and the lock is written exactly once."""
    world = lifecycle_world
    with contextlib.ExitStack() as stack:
        MARKETPLACE_ORIGIN.setup(world, stack)
        replay = _arranged(world, MARKETPLACE_ORIGIN, "marketplace-origin(source_url/digest)")
        _drop_locked_digest(world, stack)
        replay.tampered = True
        world.services.reset()
        if INOTIFY_AVAILABLE:
            with count_lockfile_writes(world.project) as counter:
                replay._run("apm update --yes", pinned_exit=0)
            assert counter.writes == 1, counter.events
            assert counter.in_place_writes == 0, counter.events
        else:
            replay._run("apm update --yes", pinned_exit=0)
        result = replay.last
    assert re.search(_RESTORED, result.stdout), result.stdout
    assert not re.search(_RESTORED, result.stderr), result.stderr
    _digest_restored_and_stable(world)


def _converges_after(world: World, remedy: str) -> None:
    applied = driver.run(world, remedy)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    updated = driver.run(world, "apm update --yes")
    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert re.search(_RESTORED, updated.stdout), updated.stdout
    assert _marketplace_row(world)["source_digest"] == _fresh_digest()


def test_missing_digest_with_no_registration_refuses_and_the_remedy_converges(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world

    def unregister(world: World) -> None:
        _edit_registration(world, lambda rows: [r for r in rows if r.get("name") != MARKETPLACE])

    result = _refused_digest_update(world, unregister)
    output = result.stdout + result.stderr
    assert f"Marketplace '{MARKETPLACE}' is not registered" in output, output
    assert "apm marketplace add" in output, output
    _converges_after(world, f"apm marketplace add {MARKETPLACE_SLUG}")


def test_missing_digest_for_a_repointed_alias_refuses_and_the_remedy_converges(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    elsewhere = "https://github.com/lifecycle/other-market"

    def repoint(world: World) -> None:
        def change(rows: list[dict]) -> list[dict]:
            for row in rows:
                if row.get("name") == MARKETPLACE:
                    row.update(url=elsewhere, owner="lifecycle", repo="other-market")
            return rows

        _edit_registration(world, change)

    result = _refused_digest_update(world, repoint)
    output = result.stdout + result.stderr
    assert elsewhere in output, output
    locked = _dependency(_lock(world), "lifecycle/p-skill")["source_url"]
    assert locked in output, output
    remedy = re.search(r"'(apm marketplace add \S+ --name \S+)'", " ".join(output.split()))
    assert remedy, output
    # Repointing an alias is a confirmed step (#4970): the printed remedy names
    # the current registration and asks for --yes; never pre-supplied.
    state_before = (
        _durable(world.project),
        _durable(world.apm_home, skip=("cache", "logs")),
    )
    advised = driver.run(world, remedy.group(1))
    refusal = advised.stdout + advised.stderr
    assert advised.returncode == 1, refusal
    # The refused re-registration changes neither the project nor the registrations.
    assert (
        _durable(world.project),
        _durable(world.apm_home, skip=("cache", "logs")),
    ) == state_before, refusal
    registered = rf"Marketplace '{MARKETPLACE}' is already registered to \S*lifecycle/other-market"
    assert re.search(
        rf"\[x\] {registered}\S*\. Re-run with --yes to replace it", " ".join(refusal.split())
    ), refusal
    advised_source = shlex.split(remedy.group(1))[3]
    assert urlsplit(advised_source) == urlsplit(locked), (advised_source, locked)
    _converges_after(world, f"{remedy.group(1)} --yes")
