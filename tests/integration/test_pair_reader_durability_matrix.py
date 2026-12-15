"""Second-axis durability matrix for the #6467 + #6649 pair (#6383), an independent oracle.

PROMISE: P-LAW-transaction.failed_command_preserves_state. Wherever an install
stops, whatever bytes the user's ``apm.yml`` holds and whichever command reads
the project next:

- I1: the user's bytes survive exactly (an edit or a re-pointed link is never
  overwritten, and a CRLF, BOM or non-UTF-8 file keeps every byte);
- I2: ``apm.yml`` and its lockfile are the old or the new declaration, never a mix;
- I3: every reader stops on a half-applied install (exit 1, the advice, nothing
  written), and an install or update entry replays it;
- I4: no command prints a traceback.

Axes: interrupt point x line endings/encoding {LF, CRLF, BOM, non-UTF-8} x
reader entrypoint {install, update, list, audit, compile, compile --root,
marketplace authoring, -g} x apm.yml shape {plain, edited, symlinked,
relinked} x process reuse {fresh, a second invocation in the same process}.

Coverage rule.

- In-process layer (``tests/unit/install/test_pair_process_reuse_matrix.py``, a
  component module, since it patches in-process owners): the full product of interrupt
  point {before-stage, after-stage, after-rename, edit-after-rename,
  after-lock-commit} x encoding {LF, CRLF, BOM} x shape x recovery {replay,
  rollback, update} x process (360 cells). Process reuse lives here because the
  classes it catches are module globals of ``manifest_journal`` and
  ``lockfile_write_authority``. A "reused" cell runs a second invocation on the
  same globals: an unrelated lockfile commit, then an install of the same
  ``apm.yml`` whose lockfile write fails. A "fresh" cell runs the same steps
  after resetting those globals, as a new process starts. Non-UTF-8 is pruned
  from this layer: a non-UTF-8 ``apm.yml`` never reaches the journal, because
  the manifest parse refuses it first (the binary control cell proves the
  refusal is clean).
- Binary layer (``test_..._through_the_binary``): a pairwise orthogonal array
  over reader (8) x encoding (4) x shape (4) x binary interrupt point {lock
  write failed and killed before its rollback, add killed after publish, add
  killed after seal, add killed before the deploy commit mark} (4): 32 cells.
  Every pair of values of any two axes occurs at least once. With reader
  ``r = 4a + b``, row ``(r, e)`` takes shape ``(b + e) % 4`` and point
  ``(b + 3e + a) % 4``. A non-UTF-8 file cannot precede an install (control
  cell), so on that row the user's save after the kill introduces the bytes,
  whatever the shape.

Run the printed remedy (``test_running_the_remedy_...``): for each record a
reader stops on with "Run 'apm install' to continue" -- {a manifest record
APM cannot read, a deploy journal whose header it cannot read, an orphaned
deploy store} x {project, user scope} -- the exact command the reader prints
is run once, and must resolve the record: exit 0, ask for no further step,
and leave the reader reading. An orphaned manifest record of a source that
is gone prints no reader remedy (replay drops it), so it has no row.

Red cells are strict xfails naming their class; the pair's owner removes each
mark in the commit that fixes it.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

import pytest
import yaml

from tests.integration._fault_injection_kit import FaultWorld, build_world, evidence
from tests.integration.test_journal_kill_windows_lifecycle import (
    _DEPLOY,
    _FAILED_LOCK_WRITE,
    _INTERRUPTED,
    _KILLED_EXIT,
    _MANIFEST,
    _install_faulted,
    _install_killed,
    _outside_ci,
    _state,
    _stores,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]

_TRACEBACK = "Traceback (most recent call last)"
_BOM = b"\xef\xbb\xbf"
_USER_LINE = b"# the user's own line\n"
_LATIN1_LINE = b"# caf\xe9 au lait\n"


def _encode(data: bytes, encoding: str) -> bytes:
    """*data* (LF, ASCII) in *encoding*'s bytes."""
    if encoding == "crlf":
        return data.replace(b"\n", b"\r\n")
    if encoding == "bom":
        return _BOM + data
    return data


# ---------------------------------------------------------------------------
# Binary layer: reader x encoding x shape x interrupt point (pairwise)
# ---------------------------------------------------------------------------

_READERS = (
    "install",
    "update",
    "list",
    "audit",
    "compile",
    "compile-root",
    "marketplace-authoring",
    "user-scope",
)
_SHAPES = ("plain", "edited", "symlinked", "relinked")
_BINARY_ENCODINGS = ("lf", "crlf", "bom", "non-utf8")
_BINARY_POINTS = ("lock-failed", "add-published", "add-sealed", "add-before-mark")
_REPLAYING = frozenset({"install", "update"})


def _binary_cells() -> list:
    cells = []
    for r, reader in enumerate(_READERS):
        a, b = divmod(r, 4)
        for e, encoding in enumerate(_BINARY_ENCODINGS):
            shape = _SHAPES[(b + e) % 4]
            point = _BINARY_POINTS[(b + 3 * e + a) % 4]
            cells.append(
                pytest.param(
                    reader, encoding, shape, point, id=f"{reader}-{encoding}-{shape}-{point}"
                )
            )
    return cells


def _faults(point: str) -> dict[str, str]:
    return {
        "lock-failed": {
            "APM_TEST_FAIL_PHASE": _FAILED_LOCK_WRITE,
            "APM_TEST_KILL_PHASE": f"{_DEPLOY}.restore:before",
        },
        "add-published": {"APM_TEST_KILL_PHASE": f"{_MANIFEST}.publish:after"},
        "add-sealed": {"APM_TEST_KILL_PHASE": f"{_MANIFEST}.seal:after"},
        "add-before-mark": {"APM_TEST_KILL_PHASE": f"{_DEPLOY}.mark_commit:before"},
    }[point]


def _user_manifest_dir(world: FaultWorld) -> Path:
    return world.isolated.home / ".apm"


def _prepare(world: FaultWorld, manifest: Path, encoding: str, shape: str) -> bytes:
    """Write *manifest* in *encoding* (a link for the link shapes); return its bytes."""
    text = manifest.read_bytes() if manifest.exists() else _user_scope_manifest()
    prior = _encode(text, "lf" if encoding == "non-utf8" else encoding)
    if manifest.exists() or manifest.is_symlink():
        manifest.unlink()
    manifest.parent.mkdir(parents=True, exist_ok=True)
    if shape in ("symlinked", "relinked"):
        (manifest.parent / "shared.yml").write_bytes(prior)
        manifest.symlink_to("shared.yml")
    else:
        manifest.write_bytes(prior)
    return prior


def _user_scope_manifest() -> bytes:
    return b"name: user\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n"


def _user_saves(manifest: Path, encoding: str, shape: str) -> bytes | None:
    """The user's save after the kill; returns their bytes, or ``None`` for no save."""
    if encoding == "non-utf8":
        line = _LATIN1_LINE
    elif shape in ("edited", "relinked"):
        line = _encode(_USER_LINE, encoding).removeprefix(_BOM)
    else:
        return None
    users = manifest.read_bytes() + line
    if shape == "relinked":
        (manifest.parent / "other.yml").write_bytes(users)
        manifest.unlink()
        manifest.symlink_to("other.yml")
    else:
        manifest.resolve().write_bytes(users)
    return users


def _files(manifest: Path, lock: Path) -> tuple[bytes | None, ...]:
    """The scope's apm.yml (through any link) and lockfile bytes."""
    return tuple(path.read_bytes() if path.is_file() else None for path in (manifest, lock))


def _declares_delta(manifest: Path) -> bool:
    return b"delta" in manifest.read_bytes()


def _locks_delta(lock: Path) -> bool:
    if not lock.is_file():
        return False
    data = yaml.safe_load(lock.read_bytes()) or {}
    return "delta" in str(data.get("dependencies", ""))


def _reader_command(reader: str, world: FaultWorld, elsewhere: Path) -> tuple[tuple, Path]:
    return {
        "install": (("install", "--no-policy"), world.project),
        "update": (("update", "--yes"), world.project),
        "list": (("list",), world.project),
        "audit": (("audit", "--ci", "--no-policy"), world.project),
        "compile": (("compile",), world.project),
        "compile-root": (("compile", "--root", str(world.project)), elsewhere),
        "marketplace-authoring": (("marketplace", "check"), world.project),
        "user-scope": (("deps", "list", "-g"), world.project),
    }[reader]


@pytest.mark.requires_apm_binary
@pytest.mark.skipif(os.name == "nt", reason="POSIX process kill")
@pytest.mark.parametrize(("reader", "encoding", "shape", "point"), _binary_cells())
def test_every_reader_keeps_the_users_bytes_after_an_interrupt_through_the_binary(
    tmp_path: Path,
    apm_binary_path: Path,
    reader: str,
    encoding: str,
    shape: str,
    point: str,
) -> None:
    world = build_world(tmp_path / "w", apm_binary_path, packages=("alpha",), targets=("claude",))
    user_scope = reader == "user-scope"
    manifest = (_user_manifest_dir(world) if user_scope else world.project) / "apm.yml"
    lock = manifest.parent / "apm.lock.yaml"
    prior = _prepare(world, manifest, encoding, shape)
    delta = world.write_package("delta")
    target = str(world.project / delta) if user_scope else delta
    scope = ("-g", "--target", "claude") if user_scope else ()
    killed = _install_faulted(world, *scope, target, **_faults(point))
    assert killed.returncode == _KILLED_EXIT, (point, killed.stdout, killed.stderr)
    assert _TRACEBACK not in killed.stderr

    users = _user_saves(manifest, encoding, shape)
    link = os.readlink(manifest) if manifest.is_symlink() else None
    half = (_state(world), _files(manifest, lock))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    command, cwd = _reader_command(reader, world, elsewhere)
    env = _outside_ci(world.env) if user_scope else world.env

    result = world.runner.run(command, cwd=cwd, env=env)

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert _TRACEBACK not in result.stdout + result.stderr, evidence(result)  # I4
    gated = result.returncode == 1 and _INTERRUPTED in output
    if reader not in _REPLAYING and (_state(world), _files(manifest, lock)) != half:  # I3
        pytest.fail(f"{command} changed the half-applied project: {evidence(result)}")
    if users is not None:  # I1: the user's save survives byte for byte, link and all
        assert manifest.read_bytes() == users, evidence(result)
        assert (os.readlink(manifest) if manifest.is_symlink() else None) == link
    else:  # I2: old (byte for byte, its encoding kept) or new, matching the lockfile
        if not _declares_delta(manifest):
            assert manifest.read_bytes() == prior, evidence(result)
        assert _declares_delta(manifest) == _locks_delta(lock) or gated, evidence(result)
    if shape == "symlinked":
        assert os.readlink(manifest) == "shared.yml"
    if point == "lock-failed" and reader not in _REPLAYING:  # half-applied: every reader stops
        assert gated, evidence(result)


@pytest.mark.requires_apm_binary
def test_a_non_utf8_apm_yml_is_refused_cleanly_and_kept(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control for the pruned cells: a non-UTF-8 apm.yml never reaches the journal."""
    world = build_world(
        tmp_path / "w", apm_binary_path, packages=("alpha",), targets=("claude",), installed=False
    )
    manifest = world.project / "apm.yml"
    users = manifest.read_bytes() + _LATIN1_LINE
    manifest.write_bytes(users)
    delta = world.write_package("delta")

    result = world.install(delta)

    assert result.returncode != 0, evidence(result)
    assert _TRACEBACK not in result.stdout + result.stderr, evidence(result)
    assert manifest.read_bytes() == users
    assert not (world.project / "apm.lock.yaml").exists()
    stores = world.isolated.config_root / "install-snapshots"
    assert not list(stores.glob("manifest-*")) if stores.is_dir() else True


# ---------------------------------------------------------------------------
# Run the printed remedy: unreadable and orphaned record rows
# ---------------------------------------------------------------------------

_REMEDY = re.compile(r"Run '(apm [^']*)'")
_RECORDS = ("unreadable-manifest-record", "unreadable-deploy-header", "orphaned-deploy-store")
_SCOPES = ("project", "user")


def _leave_record(world: FaultWorld, record: str, user_scope: bool) -> None:
    """Kill an install so that *record* is what it leaves for a reader to find."""
    package = world.write_package("delta")
    scope = ("-g", "--target", "claude", str(world.project / package)) if user_scope else (package,)
    if record == "unreadable-manifest-record":
        if not user_scope:
            (world.project / "apm.yml").unlink()
            scope = ("--target", "claude", package)  # a bootstrap: apm.yml written at once
        _install_killed(world, *scope, APM_TEST_KILL_PHASE=f"{_MANIFEST}.publish:after")
        stores = _stores(world, "manifest-")
        assert stores, "the kill left no manifest record"
        for store in stores:
            store.write_bytes(b"{not json\n")
    elif record == "unreadable-deploy-header":
        _install_killed(world, *scope, APM_TEST_KILL_PHASE=f"{_DEPLOY}.mark_commit:before")
        stores = _stores(world)
        assert stores, "the kill left no deploy journal"
        for store in stores:
            journal = store / "journal.jsonl"
            journal.write_bytes(b"{not json\n" + journal.read_bytes().split(b"\n", 1)[1])
    else:
        _install_killed(
            world,
            *scope,
            APM_TEST_FAIL_PHASE=_FAILED_LOCK_WRITE,
            APM_TEST_KILL_PHASE=f"{_DEPLOY}.restore:before",
        )


_REMEDY_LOOPS = (
    "printed remedy loops into a refusal: the reader says 'Run apm install to continue' for "
    "a record APM cannot read, and apm install then refuses and asks to delete that record"
)
_REMEDY_SCOPE = (
    "printed remedy omits the scope: a user-scope (-g) record names a bare 'apm install', "
    "which never reads the user workspace, so the -g reader keeps stopping"
)
_REMEDY_REDS = {
    ("unreadable-manifest-record", "project"): _REMEDY_LOOPS,
    ("unreadable-manifest-record", "user"): _REMEDY_SCOPE,
    ("unreadable-deploy-header", "project"): _REMEDY_LOOPS,
    ("unreadable-deploy-header", "user"): _REMEDY_LOOPS,
}


def _remedy_cells() -> list:
    return [
        pytest.param(
            record,
            scope,
            id=f"{record}-{scope}",
            marks=[pytest.mark.xfail(strict=True, reason=_REMEDY_REDS[(record, scope)])]
            if (record, scope) in _REMEDY_REDS
            else [],
        )
        for record in _RECORDS
        for scope in _SCOPES
    ]


@pytest.mark.requires_apm_binary
@pytest.mark.skipif(os.name == "nt", reason="POSIX process kill")
@pytest.mark.parametrize(("record", "scope"), _remedy_cells())
def test_running_the_remedy_a_reader_prints_resolves_the_record(
    tmp_path: Path, apm_binary_path: Path, record: str, scope: str
) -> None:
    """A reader that stops on an unreadable or orphaned record prints one remedy. Running
    exactly that command resolves the record: it exits 0, never loops into a refusal, and
    the reader then reads."""
    world = build_world(tmp_path / "w", apm_binary_path, packages=("alpha",), targets=("claude",))
    user_scope = scope == "user"
    _leave_record(world, record, user_scope)
    reader = ("deps", "list", "-g") if user_scope else ("list",)
    env = _outside_ci(world.env)

    stopped = world.runner.run(reader, cwd=world.project, env=env)
    output = " ".join(f"{stopped.stdout} {stopped.stderr}".split())
    assert stopped.returncode == 1 and "An interrupted" in output, evidence(stopped)
    remedies = _REMEDY.findall(output)
    assert remedies, f"the reader printed no remedy: {evidence(stopped)}"

    remedy = world.runner.run(tuple(shlex.split(remedies[0])[1:]), cwd=world.project, env=env)

    remedied = " ".join(f"{remedy.stdout} {remedy.stderr}".split())
    assert _TRACEBACK not in remedy.stdout + remedy.stderr, evidence(remedy)
    assert remedy.returncode == 0, f"'{remedies[0]}' refused: {evidence(remedy)}"
    assert "delete " not in remedied, f"'{remedies[0]}' asked for another step: {remedied}"
    after = world.runner.run(reader, cwd=world.project, env=env)
    assert "An interrupted" not in after.stdout + after.stderr, evidence(after)
    assert after.returncode == 0, evidence(after)
