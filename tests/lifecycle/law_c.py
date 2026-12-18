"""Law C: a refusal writes nothing, at any exit code (1.0 tag hold, rock R9).

A refusal is a non-zero exit (QL: an ``[x]`` line at exit 0 is an output matter,
not a refusal: a command that exits 0 succeeded). After one, every
observed root is byte-identical: the project (its ``.git/apm`` overlay record
and ``.git/info/exclude`` included), HOME and APM_HOME. There is no failure
bookkeeping exemption (receipts, logs and ``.apm-local`` count). Only
per-process files, git's own internals and a requested ``-o`` report are
exempt; ``tests/lifecycle/oracles.py`` adds the I7-X1/I7-X2 contract writes.

Carve-out G (QL, #6989) is content-aware, never a path exemption: a refused
install may persist OCI evidence under APM_HOME only when EVERY delta is a
strictening from a closed list, judged on the files' before and after bytes
(:func:`strictenings`): G1, a status memory entry gaining a withdrawal (added,
or its sequence raised to a withdrawal, never lowered or removed); G2, a
crypto-result cache entry added or changed to ``revoked``. Anything else there
(a good or clear record, a refreshed or extended entry, an unrelated entry
rewritten, a removal) stays a Law C write.

Two callers judge it: ``oracles`` (law ``C`` in ``check_cross_cutting`` and
``check_obligation``) and ``driver.run``, which guards every command any
lifecycle world runs (team worlds included). This module has no other
lifecycle dependency, so a seed replay can lay it over a pre-fix tree.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path, PurePosixPath

import yaml

from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot, world_bytes

ENV = "APM_LIFECYCLE_LAW_C"
# Every lifecycle law's off switch shares this prefix; CI never runs with one off.
LAW_ENV_PREFIX = "APM_LIFECYCLE_LAW_"
# Per-process files any command may touch: the operation lock, the version check,
# the device id; never user or APM state.
PER_PROCESS_NAMES = frozenset({".apm-lifecycle.lock", "last_version_check", "device-id"})
# The entrypoint verdict store (#6295) is judged, not exempt (QL): a refusal may remove
# or invalidate an entry (fail-safe), never add or change one a later run could replay.
_VERDICT_STORE = ("verdicts", "verdict.key")
# APM's own state under .git; everything else there is git's.
_GIT_APM_STATE = (".git/apm", ".git/info/exclude")
# APM's home and cache roots in HOME (QL A1): a run may create them, and their skeleton
# of folders, with ZERO files; one file under any of them is a write. ``.cache`` counts
# only as the parent of ``.cache/apm``. The world's APM cache root (``cache``) likewise.
_APM_HOME_DIRS = (".apm", ".apm-local")
# APM's cache root per OS (src/apm_cli/cache/paths.py), relative to HOME; the folders
# above one count only as its parents.
_CACHE_ROOTS = (".cache/apm", "Library/Caches/apm", "AppData/Local/apm/Cache")
# Content-addressed caches (QL A2): an allowed source fetched before an unrelated refusal
# may leave entries; never when the refusal is a policy or egress denial. ``oci_v1`` holds
# only blobs of artifacts that fully verified (src/apm_cli/cache/oci_blob_store.py, #6989).
_CONTENT_CACHES = ("git", "http_v1", "oci_v1")
# A marketplace's index (QL A2): keyed on its OWN source, the marketplace. Re-derivable,
# never executed; judged only when a denial names that marketplace itself.
_MARKETPLACE_INDEX = ".apm/cache/marketplace"
_SIGNALLED = 128
# The product's own fault-injection switches (QL F): a command run with one armed fails
# because the test made it fail; I7 judges what it leaves, Law C does not. Closed list.
FAULT_SWITCHES = (
    "APM_TEST_FAIL_LOCK_REPLACE",
    "APM_TEST_LOCK_COMMIT",
    "APM_TEST_PERSONAL_APPLY",
    # A driver preload that injects a fault declares itself with this marker (TS FAULT
    # axis); a preload that tampers to provoke a refusal does not, and stays judged.
    "APM_TEST_PRELOAD_FAULT",
)
# Resolution staging a failed run leaves (QL F): owned partial progress the next install
# reclaims silently, proven by #7004's convergence witness
# tests/lifecycle/scenarios/test_staging_reclaim_after_kill.py::
# test_a_rerun_after_a_kill_reclaims_the_dead_runs_backups_and_the_next_install_is_silent.
# Nothing else under apm_modules is exempt.
_RECLAIMED_STAGING = "apm_modules/.apm-resolution-staging"
# A local package's image (QL D clause): judged against what the lock records for it; an
# image whose dependency the lock records no content digest for cannot desync from it.
_LOCAL_IMAGES = "apm_modules/_local"
_DENIAL = re.compile(r"^\s*\[x\].*\b(polic(y|ies)|denied|blocked|egress)\b", re.I | re.M)
# The I7-X2 contract (QL B): an install that kept a user edit records what it wrote in
# the lockfile and in a deployment receipt.
_KEPT_RECEIPTS = ".apm/deployment-receipts"

Capture = Mapping[str, ArtifactSnapshot]


class LawCViolation(AssertionError):
    """A refusing command wrote durable state."""


def enabled() -> bool:
    return os.environ.get(ENV, "1") != "0"


def disabled_in_ci(environ: Mapping[str, str]) -> list[str]:
    """Every lifecycle law switched off in CI: a silent law-off is false credit."""
    if not environ.get("CI"):
        return []
    return sorted(k for k, v in environ.items() if k.startswith(LAW_ENV_PREFIX) and v == "0")


def injected_fault(env: Mapping[str, str]) -> bool:
    """The command runs with a product fault-injection switch armed."""
    return any(env.get(name) for name in FAULT_SWITCHES)


def judges(result: CommandResult | None, env: Mapping[str, str]) -> bool:
    """Law C judges this run: it refused, and the test did not inject the failure."""
    return judged(result, injected_fault(env))


def judged(result: CommandResult | None, injected: bool) -> bool:
    """The one Law C predicate (QL ruling A), for the driver and the oracles alike: an
    injected fault makes exit 1 a failure that I7 judges, never a refusal. Switching
    the law off (APM_LIFECYCLE_LAW_C=0, never in CI) stops both paths alike."""
    return enabled() and refused(result) and not injected


def refused(result: CommandResult | None) -> bool:
    if result is None:
        return False
    code = result.returncode
    # A signal death (negative, or 128 + signal) is a kill, not a refusal: I7 and the
    # crash-recovery oracles judge what a killed command leaves behind.
    return code != 0 and 0 < code < _SIGNALLED


def within(path: str, prefix: str) -> bool:
    """*path* is *prefix* or lies under it."""
    return path == prefix or path.startswith(prefix + "/")


_within = within


def _verdict_store(root_id: str, path: str) -> bool:
    if root_id in ("home", "user"):
        return any(_within(path, f".apm/{store}") for store in _VERDICT_STORE)
    return root_id == "apm_home" and any(_within(path, store) for store in _VERDICT_STORE)


def exempt(root_id: str, path: str, report: str | None = None, change: str = "changed") -> bool:
    """A per-process file, git's own internals, the report the command was asked for, or
    a verdict-store removal (*change* is ``added``, ``removed`` or ``changed``)."""
    if path.rsplit("/", 1)[-1] in PER_PROCESS_NAMES:
        return True
    if root_id == "project" and _within(path, _RECLAIMED_STAGING):
        return True
    if _verdict_store(root_id, path):
        return change == "removed"
    if root_id == "git-info" and path != "exclude":  # git's own files beside APM's block
        return True
    if (path == ".git" or path.startswith(".git/")) and not any(
        _within(path, keep) or _within(keep, path) for keep in _GIT_APM_STATE
    ):
        return True
    return report is not None and root_id == "project" and path == report


def _per_process(path: str) -> bool:
    return path.rsplit("/", 1)[-1] in PER_PROCESS_NAMES


def _skeleton(entries: Mapping[str, str], folder: str) -> set[str]:
    """*folder* and every folder under it, when the tree holds zero files; else nothing."""
    if entries.get(folder) != "directory":
        return set()
    below = {path: kind for path, kind in entries.items() if path.startswith(folder + "/")}
    # A per-process file (device id, version check, operation lock) is exempt on its own;
    # it does not make the folder that holds it a write.
    if any(kind != "directory" and not _per_process(path) for path, kind in below.items()):
        return set()
    return {folder, *below}


def _chain(root: str) -> list[str]:
    """*root* and each folder above it, outermost first."""
    parts = root.split("/")
    return ["/".join(parts[: n + 1]) for n in range(len(parts))]


def _parents_hold_only(entries: Mapping[str, str], root: str, allowed: set[str]) -> bool:
    """Every entry under *root*'s outermost folder (bar per-process files) is the root's
    chain or in *allowed*."""
    chain = _chain(root)
    top = chain[0]
    under = {path for path in entries if path.startswith(top + "/") and not _per_process(path)}
    return entries.get(top) == "directory" and under <= allowed | set(chain)


def empty_apm_dirs(after: Capture) -> frozenset[str]:
    """``root:<dir>`` for each folder of an APM home or cache root whose tree has no file."""
    found: set[str] = set()
    home = after.get("home")
    if home is not None:
        entries = {entry.relative_path: entry.kind for entry in home.entries}
        skeleton = set().union(*(_skeleton(entries, folder) for folder in _APM_HOME_DIRS))
        for root in _CACHE_ROOTS:
            tree = _skeleton(entries, root)
            if tree and _parents_hold_only(entries, root, tree):
                skeleton |= tree | set(_chain(root))
        found |= {f"home:{path}" for path in skeleton}
    cache = after.get("cache")
    if cache is not None:
        entries = {entry.relative_path: entry.kind for entry in cache.entries}
        tops = {path for path in entries if "/" not in path}
        found |= {f"cache:{path}" for top in tops for path in _skeleton(entries, top)}
    return frozenset(found)


def denial(result: CommandResult) -> bool:
    """The refusal is a policy or egress denial (an [x] line naming one)."""
    return bool(_DENIAL.search(result.stdout + result.stderr))


def content_cache(after: Capture) -> frozenset[str]:
    """``root:path`` of every content-addressed cache entry (QL A2), plus the cache root
    and its parents when everything under them is such an entry or empty skeleton."""
    found: set[str] = set()
    home = after.get("home")
    if home is not None:
        entries = {entry.relative_path: entry.kind for entry in home.entries}
        for root in _CACHE_ROOTS:
            cached = {
                path
                for path in entries
                if any(within(path, f"{root}/{cache}") for cache in _CONTENT_CACHES)
            }
            if not cached:
                continue
            allowed = cached | _skeleton_below(entries, root)
            if _parents_hold_only(entries, root, allowed):
                cached |= set(_chain(root))
            found |= {f"home:{path}" for path in cached}
    cache = after.get("cache")
    if cache is not None:
        found |= {
            f"cache:{entry.relative_path}"
            for entry in cache.entries
            if any(within(entry.relative_path, name) for name in _CONTENT_CACHES)
        }
    return frozenset(found)


def _skeleton_below(entries: Mapping[str, str], root: str) -> set[str]:
    """Folders under *root* that hold no file (bar per-process files)."""
    return {
        path
        for path, kind in entries.items()
        if kind == "directory" and path.startswith(root + "/") and _skeleton(entries, path)
    }


def unlocked_local_images(after: Capture) -> frozenset[str]:
    """``project:apm_modules/_local/<name>`` for each image whose dependency the project
    lock records no ``content_hash`` for (a read of the local source, #4198)."""
    project = after.get("project")
    if project is None or not project.root_existed:
        return frozenset()
    names = {
        entry.relative_path.split("/")[2]
        for entry in project.entries
        if entry.kind == "directory"
        and entry.relative_path.count("/") == 2
        and entry.relative_path.startswith(_LOCAL_IMAGES + "/")
    }
    lock_path = project.root / "apm.lock.yaml"
    if not names or not lock_path.is_file():  # no lock: nothing to judge an image against
        return frozenset()
    try:
        lock = yaml.safe_load(world_bytes(lock_path).decode("utf-8"))
    except (OSError, yaml.YAMLError):
        return frozenset()
    dependencies = (lock or {}).get("dependencies") or []
    hashed = {
        dep.get("name") for dep in dependencies if isinstance(dep, dict) and dep.get("content_hash")
    }
    return frozenset(f"project:{_LOCAL_IMAGES}/{name}" for name in names - hashed)


def _denial_lines(result: CommandResult) -> list[str]:
    return [m.group(0) for m in _DENIAL.finditer(result.stdout + result.stderr)]


def marketplace_index(after: Capture, result: CommandResult | None) -> frozenset[str]:
    """``home:`` index files (and their folders) of marketplaces no denial line names."""
    home = after.get("home")
    if home is None or result is None:
        return frozenset()
    denied = _denial_lines(result)
    entries = {entry.relative_path: entry.kind for entry in home.entries}
    index = {
        path
        for path, kind in entries.items()
        if kind != "directory" and path.startswith(_MARKETPLACE_INDEX + "/")
    }
    allowed = {
        path
        for path in index
        if not any(
            path.rsplit("/", 1)[-1].removesuffix(".meta.json").removesuffix(".json") in line
            for line in denied
        )
    }
    parents = {".apm/cache", _MARKETPLACE_INDEX}
    under = {path for path in entries if path.startswith(".apm/cache/") and not _per_process(path)}
    if allowed and under <= allowed | parents:
        allowed |= parents & set(entries)
    return frozenset(f"home:{path}" for path in allowed)


def kept_contract(kept: frozenset[str] | None) -> frozenset[str]:
    """The I7-X2 contract writes as ``root:path``: none without a Kept line (None),
    else the files the install wrote (possibly none) and the lockfile recording them."""
    if kept is None:
        return frozenset()
    return frozenset({f"project:{path}" for path in kept} | {"project:apm.lock.yaml"})


def kept_receipt(root_id: str, path: str) -> bool:
    """The deployment receipt of a kept install's writes (part of its I7-X2 contract)."""
    if root_id == "home":
        return _within(path, _KEPT_RECEIPTS) or path == ".apm"
    return root_id == "apm_home" and _within(path, "deployment-receipts")


def writes(before: Capture, after: Capture) -> list[tuple[str, str, str]]:
    """Every raw entry change, ``(root id, path, added|removed|changed)``."""
    changed: list[tuple[str, str, str]] = []
    for root_id, earlier in before.items():
        later = after.get(root_id)
        if later is None:
            continue
        diff = earlier.diff(later)
        for kind, paths in (
            ("added", diff.added),
            ("removed", diff.removed),
            ("changed", diff.changed),
        ):
            changed.extend((root_id, path, kind) for path in sorted(paths))
    return changed


def unexempt(
    before: Capture,
    after: Capture,
    report: str | None = None,
    kept: frozenset[str] | None = None,
    result: CommandResult | None = None,
    actor: Collection[str] = (),
) -> list[str]:
    """Law C's findings: ``root:path`` for every write no exemption covers. *actor* names
    the ``root:path`` an in-process test actor wrote during the run (QL D, Law B's
    actor_writes): each covers itself and everything under it, and a folder above one
    is no write while every change under it is the actor's."""
    allowed = kept_contract(kept) | empty_apm_dirs(after) | marketplace_index(after, result)
    images = tuple(unlocked_local_images(after))
    if result is not None and not denial(result):
        allowed |= content_cache(after)
    found = [
        f"{root_id}:{path}"
        for root_id, path, change in writes(before, after)
        if not exempt(root_id, path, report, change)
        and f"{root_id}:{path}" not in allowed
        and not (kept is not None and kept_receipt(root_id, path))
        and not any(_within(f"{root_id}:{path}", image) for image in images)
    ]
    return without_actor(found, actor)


def without_actor(found: list[str], actor: Collection[str]) -> list[str]:
    """*found* less what a test actor wrote: each actor path covers itself and everything
    under it; a folder above one is the actor's only while no other change lies under it."""
    own = [path for path in found if not any(_within(path, written) for written in actor)]
    above = {str(parent) for path in actor for parent in PurePosixPath(path).parents}
    real = [path for path in own if path not in above]
    return [path for path in own if path not in above or any(_within(w, path) for w in real)]


def _inside(path: Path, other: Path) -> bool:
    try:
        path.resolve().relative_to(other.resolve())
    except ValueError:
        return False
    return True


def world_roots(world) -> dict[str, Path]:
    """The roots Law C watches for a driver world: project, HOME, APM_HOME, and for a
    project below its git worktree root, that worktree's .git/apm and .git/info (APM's
    state there; the rest of .git stays git's)."""
    roots: dict[str, Path] = {}
    project = getattr(world, "project", None)
    if project is not None:
        roots["project"] = Path(project)
        roots.update(_worktree_state_roots(Path(project)))
    env = getattr(world, "env", {}) or {}
    home = getattr(world, "home", None) or env.get("HOME")
    if home and not any(_inside(Path(home), root) for root in roots.values()):
        roots["home"] = Path(home)
    apm_home = getattr(world, "apm_home", None) or env.get("APM_HOME")
    if apm_home and not any(_inside(Path(apm_home), root) for root in roots.values()):
        roots["apm_home"] = Path(apm_home)
    return roots


def _worktree_state_roots(project: Path) -> dict[str, Path]:
    """``git-apm`` and ``git-info`` when *project* is a subfolder of a git worktree: its
    own snapshot never sees that worktree's .git (#7032's subproject refusals)."""
    if (project / ".git").exists():
        return {}
    for parent in project.parents:
        marker = parent / ".git"
        if marker.is_dir():
            return {"git-apm": marker / "apm", "git-info": marker / "info"}
        if marker.is_file():
            text = world_bytes(marker).decode("utf-8", "replace").strip()
            if text.startswith("gitdir:"):
                git_dir = (parent / text[len("gitdir:") :].strip()).resolve()
                return {"git-apm": git_dir / "apm", "git-info": git_dir / "info"}
            return {}
    return {}


_EXCLUDE_BLOCK = (
    "# >>> APM-managed personal harness files",
    "# <<< APM-managed personal harness files",
)


def exclude_text(roots: Mapping[str, Path]) -> str | None:
    """The worktree's .git/info/exclude when Law C watches it (a subproject), else None."""
    info = roots.get("git-info")
    try:
        return None if info is None else world_bytes(info / "exclude").decode("utf-8", "replace")
    except OSError:
        return None


def _exclude_split(text: str) -> tuple[list[str], list[str]]:
    """``(lines outside APM's blocks, markers included; lines inside them)``."""
    outside: list[str] = []
    inside: list[str] = []
    within = False
    for line in text.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        if bare.startswith(_EXCLUDE_BLOCK[0]) or bare.startswith(_EXCLUDE_BLOCK[1]):
            within = bare.startswith(_EXCLUDE_BLOCK[0])
            outside.append(line)
        else:
            (inside if within else outside).append(line)
    return outside, inside


def _recorded_personal_names(git_apm: Path | None) -> set[str]:
    """File names of every personal file APM's overlay record tracks (its personal
    instruction files and receipt rows): only those may be re-covered."""
    import json

    try:
        state = json.loads(world_bytes(git_apm / "harness-overlay.json").decode("utf-8"))
    except (OSError, TypeError, ValueError):
        return set()
    names: set[str] = set()
    for section in ("instructions", "receipt"):
        files = (state.get(section) or {}).get("files") if isinstance(state, dict) else None
        names |= {str(key).rsplit("/", 1)[-1] for key in files or {}}
    return names


def without_cover_repair(
    found: list[str], roots: Mapping[str, Path], before: str | None, after: str | None
) -> list[str]:
    """*found* less a sanctioned exclude repair (QL, #7040): after a subproject moved, its
    personal file is already exposed to git; a refusal may re-cover it. Only lines added
    inside APM's own block, each an anchored path to an existing file whose name the
    overlay record tracks as personal; every other byte of the exclude file identical.
    Anything else stays a Law C write."""
    info = roots.get("git-info")
    if "git-info:exclude" not in found or info is None or info.parent.name != ".git":
        return found
    if before is None or after is None:
        return found
    was_out, was_in = _exclude_split(before)
    now_out, now_in = _exclude_split(after)
    added = [line.rstrip("\r\n") for line in now_in if line not in was_in]
    kept = was_out == now_out and all(line in now_in for line in was_in)
    worktree = info.parent.parent
    personal = _recorded_personal_names(roots.get("git-apm"))
    covers = all(
        p.startswith("/") and p.rsplit("/", 1)[-1] in personal and (worktree / p[1:]).is_file()
        for p in added
    )
    if not (kept and added and covers):
        return found
    return [path for path in found if path != "git-info:exclude"]


# --------------------------------------------------------------------------- carve-out G

# Under APM_HOME (src/apm_cli/deps/oci/status.py STATUS_DIRNAME, trust.py CryptoResultCache).
_OCI_STATUS_DIR = "oci-status"
_OCI_TRUST_CACHE = "oci-trust-cache/oci-trust-cache.json"
_STATUS_VALUES = frozenset({"active", "deprecated", "withdrawn"})


def _apm_home_bases(roots: Mapping[str, Path]) -> list[tuple[str, Path]]:
    """``(root:prefix, folder)`` of the APM_HOME each watched root holds."""
    bases: list[tuple[str, Path]] = []
    if "apm_home" in roots:
        bases.append(("apm_home:", Path(roots["apm_home"])))
    if "home" in roots:
        bases.append(("home:.apm/", Path(roots["home"]) / ".apm"))
    return bases


def oci_state_text(roots: Mapping[str, Path]) -> dict[str, bytes]:
    """``root:path`` -> bytes of every file carve-out G judges (status memory, trust cache)."""
    found: dict[str, bytes] = {}
    for prefix, base in _apm_home_bases(roots):
        status = base / _OCI_STATUS_DIR
        files = sorted(status.iterdir()) if status.is_dir() and not status.is_symlink() else []
        for path in [*files, base / _OCI_TRUST_CACHE]:
            if path.is_file() and not path.is_symlink():
                try:
                    found[f"{prefix}{path.relative_to(base).as_posix()}"] = world_bytes(path)
                except OSError:
                    continue
    return found


def _json(raw: bytes | None) -> object:
    import json

    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None  # a corrupt or partial file reads as absent, never as good


def _status_entry(raw: bytes | None) -> dict | None:
    data = _json(raw)
    if not isinstance(data, dict):
        return None
    sequence, status, seen = (
        data.get("highest_sequence"),
        data.get("status"),
        data.get("withdrawn_seen"),
    )
    if type(sequence) is not int or sequence < 0 or status not in _STATUS_VALUES:
        return None
    return data if type(seen) is bool else None


def _g1_withdrawal(old: bytes | None, new: bytes | None) -> bool:
    """G1: the entry gained a withdrawal; nothing else about it changed or went backwards."""
    after, before = _status_entry(new), _status_entry(old)
    if after is None or after["withdrawn_seen"] is not True:
        return False
    if before is None:  # added (or replacing an unreadable entry)
        return after["status"] == "withdrawn"
    if any(before.get(k) != after.get(k) for k in ("version", "origin", "digest")):
        return False
    if set(after) != set(before):
        return False
    if after["highest_sequence"] > before["highest_sequence"]:
        return after["status"] == "withdrawn"
    return (
        after["highest_sequence"] == before["highest_sequence"]
        and after["status"] == before["status"]
        and before["withdrawn_seen"] is False
    )


def _g2_revocation(old: bytes | None, new: bytes | None) -> bool:
    """G2: entries only added or changed to ``revoked``; every other entry byte-identical."""
    after = _json(new)
    before = _json(old)
    before = before if isinstance(before, dict) else {}
    if not isinstance(after, dict) or not set(before) <= set(after):
        return False
    changed = [key for key in after if after[key] != before.get(key)]
    return bool(changed) and all(
        isinstance(after[key], dict) and after[key].get("status") == "revoked" for key in changed
    )


def strictenings(before: Mapping[str, bytes], after: Mapping[str, bytes]) -> frozenset[str]:
    """``root:path`` of every carve-out G file whose change is a G1 or G2 strictening."""
    accepted: set[str] = set()
    for key in sorted(set(before) | set(after)):
        old, new = before.get(key), after.get(key)
        if old == new or new is None:
            continue
        if key.endswith(_OCI_TRUST_CACHE):
            ok = _g2_revocation(old, new)
        else:
            name = key.rsplit("/", 1)[-1]
            ok = f"/{_OCI_STATUS_DIR}/" in f"/{key.split(':', 1)[1]}" and name.endswith(".json")
            ok = ok and not name.startswith(".") and _g1_withdrawal(old, new)
        if ok:
            accepted.add(key)
    return frozenset(accepted)


def without_strictening(
    found: list[str], before: Mapping[str, bytes] | None, after: Mapping[str, bytes] | None
) -> list[str]:
    """*found* less carve-out G writes (and their new folders, when nothing else changed)."""
    if before is None or after is None:
        return found
    return without_actor(found, strictenings(before, after))


def capture(roots: Mapping[str, Path]) -> dict[str, ArtifactSnapshot]:
    return {root_id: ArtifactSnapshot.capture(path) for root_id, path in roots.items()}


def message(op: str, result: CommandResult, found: Iterable[str]) -> str:
    """The violation text. *op* is the command name only: never its arguments, which
    may carry credentials the output tests must never see (QL A1)."""
    listed = list(found)
    more = f" (+{len(listed) - 12} more)" if len(listed) > 12 else ""
    return f"refused {op} (exit {result.returncode}) wrote {listed[:12]}{more}"
