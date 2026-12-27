"""A clone's personal files are claimed from its overlay receipt only when proven APM's (#6608).

The owner is ``core.deployment_personal.adopt_personal_receipts``: a lock claim
wins, owner and content hash must match, and the bytes must be held. The bytes
are hashed once: ``utils.stat_token`` trusts a token only on a filesystem this
host's clock stamps, and adoption does not ask (#6704), so it never skips a hash. Driven through the real session class and the real overlay
receipt, never patched.
"""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.deployment_ledger import DeploymentMaterializationSession
from apm_cli.core.deployment_personal import adopt_personal_receipts
from apm_cli.core.receipt_history import ReceiptHistory
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.stat_token import stamp_of

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]

_RULE = ".claude/rules/r.md"
_OWNER = "pkg"
_LATER = 10_000_000_000  # a verification taken well after the write: the token aged out


def _session(root: Path, path: Path, record) -> SimpleNamespace:
    """The session state adoption reads, with the real byte check and signature."""
    return SimpleNamespace(
        root=root,
        verify_only=False,
        _records={"k": record},
        _destinations={"k": str(path)},
        _claims={},
        _bindings={},
        _migrated={},
        _dirty=False,
        _holds=DeploymentMaterializationSession._holds,
        _claim_signature=lambda value: f"sig:{value}",
        _history=ReceiptHistory(),
    )


def _world(tmp_path: Path, data: bytes = b"rule\n"):
    root = tmp_path / "project"
    path = root / _RULE
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    digest = compute_file_hash(path)
    record = SimpleNamespace(
        active_owner=_OWNER, content_hash=digest, locator=SimpleNamespace(target="claude")
    )
    return root, path, record, digest


def _claim(path: Path, digest: str, verified_at: int):
    return {_RULE: (_OWNER, digest, stamp_of(os.lstat(path)), verified_at)}


def _counting_hashes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    real = hashlib.sha256

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", counted)
    return calls


def test_an_unchanged_aged_personal_file_is_adopted_after_one_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, record, digest = _world(tmp_path)
    session = _session(root, path, record)
    claims = _claim(path, digest, time.time_ns() + _LATER)
    hashes = _counting_hashes(monkeypatch)

    adopted = adopt_personal_receipts(session, claims, [KNOWN_TARGETS["claude"]])

    assert adopted == frozenset({_RULE})
    # Rule (e), QL: with no host-clock proof the token is never trusted, so one hash.
    assert len(hashes) == 1
    assert session._claims[_RULE] == [record]
    assert session._bindings["k"] == [_OWNER, f"sig:{_RULE}"]


def test_a_token_inside_the_racy_window_hashes_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control of the counter: a just-written file is hashed, then adopted."""
    root, path, record, digest = _world(tmp_path)
    session = _session(root, path, record)
    claims = _claim(path, digest, time.time_ns())
    hashes = _counting_hashes(monkeypatch)

    adopted = adopt_personal_receipts(session, claims, [KNOWN_TARGETS["claude"]])

    assert adopted == frozenset({_RULE})
    assert len(hashes) == 1


def test_a_same_size_edit_with_its_mtime_restored_is_caught_by_ctime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POSIX: the moved ctime breaks the token. Windows (ctime is the creation time, so
    the token may still match): the token is never trusted and the hash catches it."""
    root, path, record, digest = _world(tmp_path)
    before = os.stat(path)
    claims = _claim(path, digest, time.time_ns() + _LATER)
    time.sleep(0.01)
    path.write_bytes(b"RULE\n")  # same size, different bytes
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))  # mtime restored, ctime moves
    session = _session(root, path, record)
    hashes = _counting_hashes(monkeypatch)

    adopted = adopt_personal_receipts(session, claims, [KNOWN_TARGETS["claude"]])

    assert adopted == frozenset()
    assert session._claims == {}
    assert path.read_bytes() == b"RULE\n"
    assert hashes, "the edit was not caught by a hash"


@pytest.mark.parametrize("flow", ["personal", "promoted"])
def test_an_edited_copy_is_never_adopted(tmp_path: Path, flow: str) -> None:
    """A personal copy, or a promoted harness's copy, the developer edited stays theirs."""
    root, path, record, digest = _world(tmp_path)
    claims = {_RULE: (_OWNER, digest, (), 0)}  # no token: the bytes decide
    path.write_bytes(b"my own rule, longer\n")
    session = _session(root, path, record)

    adopted = adopt_personal_receipts(session, claims, [KNOWN_TARGETS["claude"]])

    assert adopted == frozenset(), flow
    assert session._bindings == {}


@pytest.mark.parametrize("lock_owner_installed", [True, False])
def test_a_lock_claim_for_another_owner_wins_over_the_overlay(
    tmp_path: Path, lock_owner_installed: bool
) -> None:
    # #5955 (4) (QL, #6846): the lock claims the path for another owner, and the lock
    # wins. An unedited, receipt-proven copy is rebound to the lock's claim under the
    # lock's owner (the deploy then replaces it). A lock owner this lock does not
    # install keeps today's outcome: nothing adopted, nothing bound (OLD cell).
    from apm_cli.core.deployment_state import DeploymentRecord

    root, path, _record, digest = _world(tmp_path)
    record = DeploymentRecord(SimpleNamespace(target="claude"), (_OWNER,), _OWNER, digest)
    session = _session(root, path, record)
    session._valid_owners = frozenset({"team-pkg"} if lock_owner_installed else ())
    lock_record = SimpleNamespace(active_owner="team-pkg", content_hash="sha256:team")
    session._claims[_RULE] = [lock_record]
    claims = _claim(path, digest, time.time_ns() + _LATER)

    adopted = adopt_personal_receipts(session, claims, [KNOWN_TARGETS["claude"]])

    assert session._claims[_RULE] == [lock_record]
    if not lock_owner_installed:
        assert adopted == frozenset()
        assert session._bindings == {}
        return
    assert session._bindings["k"] == ["team-pkg", f"sig:{_RULE}"]
    assert session._records["k"].active_owner == "team-pkg"
    assert session._migrated["k"] == _RULE and session._dirty
    assert _RULE in adopted


@pytest.mark.parametrize("edited", [False, True])
def test_a_pulled_lock_claim_of_the_same_bytes_binds_this_clones_copy(
    tmp_path: Path, edited: bool
) -> None:
    # #6608 P3: a teammate's lock claims the path for the same owner and bytes, and
    # this installation holds only a stale binding. The receipt proves the clone
    # wrote it: bound (an edited copy too, kept by the deploy), never unprovable.
    root, path, record, digest = _world(tmp_path)
    session = _session(root, path, record)
    session._claims[_RULE] = [record]
    session._bindings["k"] = [_OWNER, "[]"]
    claims = _claim(path, digest, time.time_ns() + _LATER)
    if edited:
        path.write_bytes(b"rule\nmy edit\n")
    kept: set[str] = set()

    adopted = adopt_personal_receipts(session, claims, [KNOWN_TARGETS["claude"]], kept)

    assert session._bindings["k"] == [_OWNER, f"sig:{_RULE}"]
    assert session._claims[_RULE] == [record]
    assert (_RULE in adopted) is not edited
    assert kept == ({_RULE} if edited else set())


def _git_project(path: Path) -> Path:
    """A checkout as APM reads it without running git: its own ``.git`` folder."""
    (path / ".git").mkdir(parents=True)
    return path


def test_another_installations_receipt_claims_nothing(tmp_path: Path) -> None:
    """A receipt carried to another clone fails its identity check (folder and git dirs)."""
    from apm_cli.install.overlay_state import ReceiptEntry, personal_claims, save_receipt

    first = _git_project(tmp_path / "first")
    (first / _RULE).parent.mkdir(parents=True)
    (first / _RULE).write_bytes(b"rule\n")
    save_receipt(first, {_RULE: ReceiptEntry("claude", "0" * 64, _OWNER)})
    assert set(personal_claims(first, ["claude"])) == {_RULE}

    second = _git_project(tmp_path / "second")
    state = first / ".git" / "apm" / "harness-overlay.json"
    (second / ".git" / "apm").mkdir(mode=0o700)
    (second / ".git" / "apm" / state.name).write_bytes(state.read_bytes())

    assert personal_claims(second, ["claude"]) == {}


def test_a_harness_promoted_on_an_earlier_run_has_nothing_to_adopt(tmp_path: Path) -> None:
    from apm_cli.install.harness_overlay import promote_personal
    from apm_cli.install.overlay_state import ReceiptEntry, personal_claims, save_receipt

    project = _git_project(tmp_path / "project")
    (project / _RULE).parent.mkdir(parents=True)
    (project / _RULE).write_bytes(b"rule\n")
    save_receipt(project, {_RULE: ReceiptEntry("claude", "0" * 64, _OWNER)})
    assert promote_personal(project, ["claude"]) == ["claude"]

    assert personal_claims(project, ["claude"]) == {}
    session = SimpleNamespace(verify_only=False)
    assert adopt_personal_receipts(session, {}, [KNOWN_TARGETS["claude"]]) == frozenset()


def test_a_deny_mark_never_outlives_its_invocation() -> None:
    # #6608 QL (F-B): the invocation-wide deny mark lives in the invocation memo, so a
    # second command in the same process, without deny, never inherits the refusal.
    from apm_cli.core.deployment_personal import personal_edit_refusal, refuse_personal_edits
    from apm_cli.core.invocation_memo import invocation_scope

    with invocation_scope():
        refuse_personal_edits(None, {_RULE})
        denied = personal_edit_refusal(None, _RULE)
    with invocation_scope():
        allowed = personal_edit_refusal(None, _RULE)

    assert denied is not None and "unmanaged_files: deny" in denied
    assert allowed is None


def test_outside_an_invocation_the_session_mark_still_names_deny() -> None:
    # Fail safe: with no invocation scope the memo is gone, and the session mark the
    # deploy holds still renders the deny refusal.
    from apm_cli.core.deployment_personal import personal_edit_refusal, refuse_personal_edits

    session = SimpleNamespace()
    refuse_personal_edits(session, {_RULE})

    refusal = personal_edit_refusal(session, _RULE)
    assert refusal is not None and "unmanaged_files: deny" in refusal


def _unrecorded_session(root: Path) -> SimpleNamespace:
    """A session holding no ledger record (the empty-team migration's handoff), whose
    ``record`` registers evidence as the real one does."""
    from apm_cli.utils.realpath import resolve_path

    session = _session(root, root / _RULE, None)
    session._records, session._destinations, session._physical_keys = {}, {}, {}

    def record(written, targets, owner, *, evidence_only=False):
        for path, content_hash in written.items():
            key = f"claude:{path.name}"
            session._records[key] = SimpleNamespace(
                active_owner=owner,
                content_hash=content_hash,
                locator=SimpleNamespace(target="claude"),
            )
            session._destinations[key] = str(path)
            session._physical_keys[resolve_path(path).as_posix()] = key

    session.record = record
    return session


@pytest.mark.parametrize("edited", [False, True], ids=["unedited", "edited"])
def test_an_unrecorded_personal_file_is_adopted_only_while_unedited(
    tmp_path: Path, edited: bool
) -> None:
    # #6972 (J34 step 23): after the empty-team migration a personal copy has a receipt
    # row but no ledger record. Bytes equal to the receipt prove it APM's own write, so
    # it is adopted and bound (a later bump updates it); an edited one never is.
    root, path, _record, digest = _world(tmp_path)
    claims = _claim(path, digest, _LATER)
    if edited:
        path.write_bytes(b"rule\nmine\n")
    session = _unrecorded_session(root)

    adopted = adopt_personal_receipts(session, claims, [KNOWN_TARGETS["claude"]])

    assert (_RULE in adopted) is not edited
    assert (_RULE in session._claims) is not edited


def test_an_unrecorded_receipt_row_outside_the_project_is_never_adopted(tmp_path: Path) -> None:
    # Defense in depth: the receipt row comes from .git/apm; one naming a path outside
    # the project is never read, recorded or adopted, even when its bytes match.
    root, path, _record, digest = _world(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_bytes(path.read_bytes())
    claims = {"../outside.md": (_OWNER, digest, stamp_of(os.lstat(outside)), _LATER)}
    session = _unrecorded_session(root)

    assert adopt_personal_receipts(session, claims, [KNOWN_TARGETS["claude"]]) == frozenset()
    assert session._claims == {} and session._records == {}


def test_a_promoted_claim_without_a_ledger_record_is_left_to_the_team_install(
    tmp_path: Path,
) -> None:
    # J15 step 6: `apm targets add` promotes a harness whose personal copy has no ledger
    # record; the team install adopts it itself (#6608 F4) and names the adoption, so
    # the unrecorded-receipt path never claims it first.
    root, path, _record, digest = _world(tmp_path)
    session = _unrecorded_session(root)

    adopted = adopt_personal_receipts(
        session,
        _claim(path, digest, _LATER),
        [KNOWN_TARGETS["claude"]],
        promoted=frozenset({_RULE}),
    )

    assert adopted == frozenset() and session._claims == {}


class _UnscannedRecords(dict):
    """Receipt records a lookup may read, but no scan of every receipt."""

    def values(self):
        raise AssertionError("scanned every receipt record")

    def items(self):
        raise AssertionError("scanned every receipt record")

    def __iter__(self):
        raise AssertionError("scanned every receipt record")


def _claims_session(claims: list) -> tuple[SimpleNamespace, SimpleNamespace]:
    receipt = SimpleNamespace(locator=SimpleNamespace(key="k"))
    records = _UnscannedRecords({"k": receipt, **{f"other-{n}": object() for n in range(50)}})
    return SimpleNamespace(_records=records, _claims={"v": [*claims, receipt]}), receipt


@pytest.mark.parametrize("lock_claims", [0, 1], ids=["receipt-only", "lock-claims-too"])
def test_the_team_row_check_reads_each_claim_once_never_every_receipt(lock_claims: int) -> None:
    """#7697 (Copilot 5049280198): a kept member's team-row check looks up each claim
    under its own locator key: a claim this clone's receipt holds is its own; any
    other claim (the lockfile's, even under the same key) is the team's. Red when the
    check scans every receipt record per member."""
    from apm_cli.core.deployment_personal import team_row_under_personal_write, writing_for
    from apm_cli.core.invocation_memo import invocation_memo, invocation_scope

    lock_record = SimpleNamespace(locator=SimpleNamespace(key="k"))
    session, _receipt = _claims_session([lock_record] * lock_claims)
    with invocation_scope():
        invocation_memo("personal-tracked-outputs")["writers"] = {"claude"}
        with writing_for("claude"):
            assert team_row_under_personal_write(session, "v") is bool(lock_claims)
            assert team_row_under_personal_write(session, "unclaimed") is False
