"""Withdrawal status of an OCI artifact digest (#6989 promises 6 to 8).

A status record says whether a digest is ``active``, ``deprecated`` or
``withdrawn``. The CNCF pilot (cncf/toc#2377) has not defined a record format
yet, so the wire format here is APM's provisional TEST format, not a standard:

* payload (the signed bytes), JSON::

      {"subject": "sha256:<hex>", "status": "active|deprecated|withdrawn",
       "sequence": <int >= 0>, "issued_at": "<RFC 3339 UTC time>",
       "max_age": <seconds > 0>, "authority": "publisher|operator"}

* envelope served by a status endpoint (see :class:`JsonStatusSource`), JSON::

      {"records": [{"payload": "<base64>", "signature": "<base64>",
                    "authority": "publisher|operator"}]}

Rules (thread cncf/toc#2377 issuecomment-7814177255):

* Two authorities share one sequence space per digest. A publisher may only
  assert ``withdrawn``; any install-enabling state (``active``,
  ``deprecated``, or clearing a withdrawal) needs a registry operator record.
* A record below the highest sequence ever seen is a rollback, the same
  sequence with another status is a conflict, an expired newest record is
  stale and a record issued more than five minutes ahead is clock skew. Bad
  records block and are never overridable.
* What was seen is remembered under APM's user state directory (``APM_HOME``),
  keyed by canonical origin and digest, never by mirror endpoint, so a
  withdrawal survives an outage, a missing source and ``--offline``.

Fetching and signature verification are injected: this module needs neither a
crypto library nor an HTTP stack, and it never prints.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import NamedTuple, Protocol

from apm_cli.core.scope import get_apm_home
from apm_cli.deps.oci.outcomes import OciOutcome, pilot_code
from apm_cli.utils.atomic_io import atomic_write_text

MAX_CLOCK_SKEW = timedelta(minutes=5)
STATUS_DIRNAME = "oci-status"
_STORE_VERSION = 1
_WRITE_ATTEMPTS = 5
_DIGEST_RE = re.compile(r"^sha256:[a-f0-9]{64}$")
_PAYLOAD_FIELDS = frozenset({"subject", "status", "sequence", "issued_at", "max_age", "authority"})


class StatusValue(str, Enum):
    """What a status record asserts about a digest."""

    ACTIVE = "active"
    DEPRECATED = "deprecated"
    WITHDRAWN = "withdrawn"


class Authority(str, Enum):
    """Who signed a status record."""

    PUBLISHER = "publisher"
    OPERATOR = "operator"


class StatusResult(str, Enum):
    """The decided status of a digest."""

    ACTIVE = "active"
    DEPRECATED = "deprecated"
    WITHDRAWN = "withdrawn"
    UNKNOWN = "unknown"


class StatusProblem(str, Enum):
    """Why the status could not be taken at face value."""

    UNAVAILABLE = "unavailable"
    OFFLINE = "offline"
    STALE = "stale"
    ROLLBACK = "rollback"
    CONFLICT = "conflict"
    SKEW = "skew"
    BAD_SIGNATURE = "bad-signature"
    MALFORMED = "malformed"
    UNAUTHORIZED_AUTHORITY = "unauthorized-authority"
    POLICY_REJECTED_ENDPOINT = "policy-rejected-endpoint"


# Problems that only mean "no fresh answer"; every other problem is a bad
# record or a refused endpoint and is never overridable.
_SOFT_PROBLEMS = frozenset(
    {
        StatusProblem.UNAVAILABLE,
        StatusProblem.OFFLINE,
        # No CURRENT record is obtainable (spec F14): unknown, never clear; policy decides.
        StatusProblem.STALE,
        StatusProblem.SKEW,
        StatusProblem.MALFORMED,
    }
)
# The only problems that block hard as ``status-invalid``, never overridable (spec F14).
INVALID_PROBLEMS = frozenset(
    {
        StatusProblem.ROLLBACK,
        StatusProblem.CONFLICT,
        StatusProblem.BAD_SIGNATURE,
        StatusProblem.UNAUTHORIZED_AUTHORITY,
    }
)


class StatusFailure(str, Enum):
    """No records were fetched, and no fetch was attempted."""

    NO_SOURCE = "no-source"
    OFFLINE = "offline"


class StatusUnavailable(Exception):
    """The status source could not answer (network, timeout, server error)."""


class StatusEndpointRejected(Exception):
    """Policy refused the status endpoint (for example plain HTTP or a foreign host)."""


class StatusStoreError(Exception):
    """The remembered status for a digest is unreadable; APM refuses to guess."""


class FetchedRecord(NamedTuple):
    """One record as served: signed payload bytes, signature, claimed authority."""

    payload: bytes
    signature: bytes
    authority: str


class StatusSource(Protocol):
    """Where status records come from (a registry, a mirror, a test double)."""

    def fetch(self, origin: str, digest: str) -> list[FetchedRecord]:
        """Return the records for *digest*; raise StatusUnavailable or StatusEndpointRejected."""
        ...


Verifier = Callable[[str, bytes, bytes], bool]
"""``verify(authority, payload_bytes, signature) -> bool`` from the trust module."""

Observation = Sequence[FetchedRecord] | StatusFailure | StatusUnavailable | StatusEndpointRejected
_FAILURES = (StatusFailure, StatusUnavailable, StatusEndpointRejected)


@dataclass(frozen=True)
class StatusRecord:
    """A parsed status record and the exact bytes its signature covers."""

    subject: str
    status: StatusValue
    sequence: int
    issued_at: datetime
    max_age: int
    authority: Authority
    raw: bytes
    signature: bytes

    @property
    def expires_at(self) -> datetime:
        return self.issued_at + timedelta(seconds=self.max_age)


@dataclass(frozen=True)
class StatusPolicy:
    """Org policy for status: does a genuine ``unknown`` warn or block."""

    on_unknown: str = "warn"

    def __post_init__(self) -> None:
        if self.on_unknown not in ("warn", "block"):
            raise ValueError(f"on_unknown must be 'warn' or 'block', not {self.on_unknown!r}")


@dataclass(frozen=True)
class StatusDecision:
    """The status verdict for one digest."""

    result: StatusResult
    problem: StatusProblem | None
    pilot_code: str | None
    hard: bool
    detail: str
    # A status-invalid verdict (INVALID_PROBLEMS): outcome ``status-invalid``.
    invalid: bool = False

    @property
    def overridable(self) -> bool:
        """True only for ``withdrawn`` or a genuine ``unknown``; bad records never."""
        return self.result in (StatusResult.WITHDRAWN, StatusResult.UNKNOWN) and (
            self.problem is None or self.problem in _SOFT_PROBLEMS
        )


@dataclass(frozen=True)
class StatusMemory:
    """What was remembered for one origin and digest."""

    highest_sequence: int | None = None
    status: StatusValue | None = None
    withdrawn_seen: bool = False


class StatusRecordError(ValueError):
    """A payload is not a record in the test format."""


def parse_record(payload: bytes, signature: bytes) -> StatusRecord:
    """Parse *payload* in APM's provisional JSON test format."""
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StatusRecordError("payload is not UTF-8 JSON") from exc
    if not isinstance(data, dict) or set(data) != _PAYLOAD_FIELDS:
        raise StatusRecordError(f"payload fields must be exactly {sorted(_PAYLOAD_FIELDS)}")
    sequence, max_age = data["sequence"], data["max_age"]
    if type(sequence) is not int or sequence < 0:
        raise StatusRecordError("sequence must be a non-negative integer")
    if type(max_age) is not int or max_age <= 0:
        raise StatusRecordError("max_age must be a positive integer")
    try:
        status = StatusValue(data["status"])
        authority = Authority(data["authority"])
    except ValueError as exc:
        raise StatusRecordError(str(exc)) from exc
    if not isinstance(data["subject"], str) or not _DIGEST_RE.match(data["subject"]):
        raise StatusRecordError("subject must be a sha256 digest")
    return StatusRecord(
        subject=data["subject"],
        status=status,
        sequence=sequence,
        issued_at=_parse_time(data["issued_at"]),
        max_age=max_age,
        authority=authority,
        raw=payload,
        signature=signature,
    )


def _parse_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise StatusRecordError("issued_at must be an RFC 3339 string")
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise StatusRecordError("issued_at must be an RFC 3339 string") from exc
    if moment.tzinfo is None:
        raise StatusRecordError("issued_at must carry a time zone")
    return moment


class JsonStatusSource:
    """Reference :class:`StatusSource` over an injected *fetcher*.

    ``fetcher(origin, digest)`` returns the envelope bytes, ``None`` when no
    status is published for the digest, or raises StatusUnavailable or
    StatusEndpointRejected. An envelope that does not parse is unavailable.
    """

    def __init__(self, fetcher: Callable[[str, str], bytes | None]):
        self._fetcher = fetcher

    def fetch(self, origin: str, digest: str) -> list[FetchedRecord]:
        body = self._fetcher(origin, digest)
        if body is None:
            return []
        try:
            entries = json.loads(body.decode("utf-8"))["records"]
            return [
                FetchedRecord(
                    payload=base64.b64decode(entry["payload"], validate=True),
                    signature=base64.b64decode(entry["signature"], validate=True),
                    authority=str(entry["authority"]),
                )
                for entry in entries
            ]
        except (UnicodeDecodeError, ValueError, binascii.Error, KeyError, TypeError) as exc:
            raise StatusUnavailable(
                f"status envelope for {origin} is not the APM test format"
            ) from exc


class StatusStore:
    """Remembered status per canonical origin and digest, under ``APM_HOME``.

    It keeps the highest sequence seen, the status at that sequence and
    whether a withdrawal was ever seen. Updates only move forward and are
    written atomically with a compare-and-swap against concurrent writers.

    Law C (QL carve-out G): a verified withdrawal is written at once, so even a
    refused install remembers it (G1, a strictening only). Every other record is
    held by :meth:`remember_later` until the install commits (:meth:`commit`).
    """

    def __init__(self, root: Path | None = None):
        self._root = root
        self._pending: list[tuple[str, str, int, StatusValue]] = []

    @property
    def root(self) -> Path:
        return self._root if self._root is not None else get_apm_home() / STATUS_DIRNAME

    def path_for(self, origin: str, digest: str) -> Path:
        _check_key(origin, digest)
        key = hashlib.sha256(f"{origin}@{digest}".encode()).hexdigest()
        return self.root / f"{key}.json"

    def load(self, origin: str, digest: str) -> StatusMemory:
        path = self.path_for(origin, digest)
        return _memory_from_text(_read_text(path), origin, digest, path)

    def remember(
        self, origin: str, digest: str, sequence: int, status: StatusValue
    ) -> StatusMemory:
        """Merge one authentic record into memory and persist it."""
        path = self.path_for(origin, digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(_WRITE_ATTEMPTS):
            before = _read_text(path)
            merged = _merge(_memory_from_text(before, origin, digest, path), sequence, status)
            text = _memory_to_text(merged, origin, digest)
            if before == text:
                return merged
            if atomic_write_text(
                path,
                text,
                new_file_mode=0o600,
                before_publish=lambda before=before: _read_text(path) == before,
            ):
                return merged
        raise StatusStoreError(f"could not update {path}: concurrent writers kept racing")

    def remember_later(self, origin: str, digest: str, sequence: int, status: StatusValue) -> None:
        """Hold one authentic, install-enabling record until :meth:`commit`."""
        _check_key(origin, digest)
        self._pending.append((origin, digest, sequence, status))

    def commit(self) -> int:
        """Persist the records held for a committed install; return how many were merged."""
        pending, self._pending = self._pending, []
        for item in pending:
            self.remember(*item)
        return len(pending)

    def discard_pending(self) -> None:
        self._pending = []


def _check_key(origin: str, digest: str) -> None:
    if "://" in origin or "@" in origin or "/" not in origin:
        raise ValueError(f"status origin must be canonical registry/repository, not {origin!r}")
    if not _DIGEST_RE.match(digest):
        raise ValueError(f"status subject must be a sha256 digest, not {digest!r}")


def _merge(memory: StatusMemory, sequence: int, status: StatusValue) -> StatusMemory:
    seen = memory.withdrawn_seen or status is StatusValue.WITHDRAWN
    if memory.highest_sequence is None or sequence > memory.highest_sequence:
        return StatusMemory(sequence, status, seen)
    return StatusMemory(memory.highest_sequence, memory.status, seen)


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StatusStoreError(f"cannot read {path}: {exc.strerror}") from exc


def _memory_from_text(text: str | None, origin: str, digest: str, path: Path) -> StatusMemory:
    if text is None:
        return StatusMemory()
    try:
        data = json.loads(text)
        if (data["version"], data["origin"], data["digest"]) != (_STORE_VERSION, origin, digest):
            raise ValueError("entry belongs to another origin, digest or version")
        sequence = data["highest_sequence"]
        status = None if data["status"] is None else StatusValue(data["status"])
        if not (sequence is None or (type(sequence) is int and sequence >= 0)):
            raise ValueError("highest_sequence is invalid")
        if (sequence is None) != (status is None) or type(data["withdrawn_seen"]) is not bool:
            raise ValueError("entry fields disagree")
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        # Law C condition 3: a corrupt or partial entry reads as absent, never as good; the
        # result is then decided by fresh records alone (no record: unknown, never clear).
        return StatusMemory()
    return StatusMemory(sequence, status, data["withdrawn_seen"])


def _memory_to_text(memory: StatusMemory, origin: str, digest: str) -> str:
    data = {
        "version": _STORE_VERSION,
        "origin": origin,
        "digest": digest,
        "highest_sequence": memory.highest_sequence,
        "status": None if memory.status is None else memory.status.value,
        "withdrawn_seen": memory.withdrawn_seen,
    }
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


class _Checked(NamedTuple):
    record: StatusRecord | None
    problem: StatusProblem | None
    detail: str

    @property
    def authentic_withdrawal(self) -> bool:
        """Signed by an authority that may withdraw, for this digest, saying withdrawn."""
        return (
            self.record is not None
            and self.record.status is StatusValue.WITHDRAWN
            and self.problem in (None, StatusProblem.SKEW)
        )


def _check_record(fetched: FetchedRecord, digest: str, now: datetime, verify: Verifier) -> _Checked:
    """Verify one record on its own; the first problem found wins."""
    claimed = fetched.authority
    if claimed not in (Authority.PUBLISHER.value, Authority.OPERATOR.value):
        return _Checked(None, StatusProblem.UNAUTHORIZED_AUTHORITY, f"authority {claimed!r}")
    try:
        verified = verify(claimed, fetched.payload, fetched.signature) is True
    except Exception as exc:
        verified = False
        claimed = f"{claimed} ({type(exc).__name__})"
    if not verified:
        return _Checked(None, StatusProblem.BAD_SIGNATURE, f"signature by {claimed} fails")
    try:
        record = parse_record(fetched.payload, fetched.signature)
    except StatusRecordError as exc:
        return _Checked(None, StatusProblem.MALFORMED, str(exc))
    if record.authority.value != claimed:
        detail = f"payload names {record.authority.value}, signed by {claimed}"
        return _Checked(None, StatusProblem.UNAUTHORIZED_AUTHORITY, detail)
    if record.subject != digest:
        return _Checked(None, StatusProblem.MALFORMED, "record is for another digest")
    if record.authority is Authority.PUBLISHER and record.status is not StatusValue.WITHDRAWN:
        detail = f"a publisher may only withdraw, not assert {record.status.value}"
        return _Checked(record, StatusProblem.UNAUTHORIZED_AUTHORITY, detail)
    if record.issued_at > now + MAX_CLOCK_SKEW:
        return _Checked(record, StatusProblem.SKEW, f"sequence {record.sequence} is future-dated")
    return _Checked(record, None, "")


def _history_problem(
    records: list[StatusRecord], memory: StatusMemory, now: datetime
) -> tuple[StatusProblem | None, str, StatusRecord]:
    """Judge the newest record against the others and against memory."""
    by_sequence: dict[int, StatusValue] = {}
    for record in records:
        if by_sequence.setdefault(record.sequence, record.status) is not record.status:
            return StatusProblem.CONFLICT, f"two statuses at sequence {record.sequence}", record
    newest = max(records, key=lambda record: (record.sequence, record.issued_at))
    highest = memory.highest_sequence
    if highest is not None and newest.sequence < highest:
        detail = f"newest sequence {newest.sequence} is below remembered {highest}"
        return StatusProblem.ROLLBACK, detail, newest
    if newest.sequence == highest and newest.status is not memory.status:
        detail = f"sequence {highest} was {memory.status.value}, now {newest.status.value}"
        return StatusProblem.CONFLICT, detail, newest
    if newest.expires_at < now:
        return StatusProblem.STALE, f"sequence {newest.sequence} expired", newest
    return None, "", newest


def _decision(
    result: StatusResult, problem: StatusProblem | None, hard: bool, detail: str
) -> StatusDecision:
    outcome = {
        StatusResult.WITHDRAWN: OciOutcome.WITHDRAWN,
        StatusResult.UNKNOWN: OciOutcome.UNKNOWN,
    }.get(result, OciOutcome.OK)
    return StatusDecision(result, problem, pilot_code(outcome), hard, detail)


def _bad(problem: StatusProblem, withdrawn_seen: bool, detail: str) -> StatusDecision:
    result = StatusResult.WITHDRAWN if withdrawn_seen else StatusResult.UNKNOWN
    decided = _decision(result, problem, True, detail)
    return replace(decided, invalid=problem in INVALID_PROBLEMS)


def _judged(
    problem: StatusProblem, memory: StatusMemory, policy: StatusPolicy, detail: str
) -> StatusDecision:
    """A record problem: status-invalid (hard) for INVALID_PROBLEMS; otherwise no current
    record is obtainable, so a remembered withdrawal stands, else unknown (never clear)."""
    if problem in INVALID_PROBLEMS:
        return _bad(problem, memory.withdrawn_seen, detail)
    if memory.status is StatusValue.WITHDRAWN:
        return _decision(StatusResult.WITHDRAWN, problem, True, f"remembered withdrawal; {detail}")
    return _decision(StatusResult.UNKNOWN, problem, policy.on_unknown == "block", detail)


def _without_records(
    failure: StatusFailure | StatusUnavailable | StatusEndpointRejected | None,
    memory: StatusMemory,
    policy: StatusPolicy,
    origin: str,
) -> StatusDecision:
    if isinstance(failure, StatusEndpointRejected):
        detail = f"status endpoint for {origin} rejected by policy: {failure}"
        return _bad(StatusProblem.POLICY_REJECTED_ENDPOINT, memory.withdrawn_seen, detail)
    if failure is StatusFailure.OFFLINE:
        problem, detail = StatusProblem.OFFLINE, "offline: status not fetched"
    elif failure is StatusFailure.NO_SOURCE:
        problem, detail = StatusProblem.UNAVAILABLE, f"no status source configured for {origin}"
    elif failure is None:
        problem, detail = StatusProblem.UNAVAILABLE, f"no status record published for {origin}"
    else:
        problem, detail = StatusProblem.UNAVAILABLE, f"status source for {origin}: {failure}"
    if memory.status is StatusValue.WITHDRAWN:
        return _decision(StatusResult.WITHDRAWN, problem, True, f"remembered withdrawal; {detail}")
    return _decision(StatusResult.UNKNOWN, problem, policy.on_unknown == "block", detail)


def evaluate(
    records_or_failure: Observation,
    store: StatusStore,
    now: datetime,
    policy: StatusPolicy,
    *,
    origin: str,
    digest: str,
    verify: Verifier,
) -> StatusDecision:
    """Decide the status of *digest* at canonical *origin* and update memory.

    Authentic withdrawals are remembered even when the response is otherwise
    bad; an install-enabling record is remembered only when nothing is wrong.
    """
    if now.tzinfo is None:
        raise ValueError("now must carry a time zone")
    memory = store.load(origin, digest)
    if isinstance(records_or_failure, _FAILURES):
        return _without_records(records_or_failure, memory, policy, origin)
    if not records_or_failure:
        return _without_records(None, memory, policy, origin)
    checked = [_check_record(fetched, digest, now, verify) for fetched in records_or_failure]
    learned = memory
    for item in checked:
        if item.authentic_withdrawal:
            learned = store.remember(origin, digest, item.record.sequence, StatusValue.WITHDRAWN)
    for item in checked:
        if item.problem is not None:
            return _judged(item.problem, learned, policy, item.detail)
    records = [item.record for item in checked]
    problem, detail, newest = _history_problem(records, memory, now)
    if problem is not None:
        return _judged(problem, learned, policy, detail)
    if newest.status is StatusValue.WITHDRAWN:
        store.remember(origin, digest, newest.sequence, newest.status)  # G1: a strictening
    else:
        store.remember_later(origin, digest, newest.sequence, newest.status)  # on commit only
    detail = f"{newest.authority.value} record sequence {newest.sequence}"
    result = StatusResult(newest.status.value)
    return _decision(result, None, result is StatusResult.WITHDRAWN, detail)


def check_status(
    source: StatusSource | None,
    origin: str,
    digest: str,
    *,
    store: StatusStore,
    now: datetime,
    policy: StatusPolicy,
    verify: Verifier,
    offline: bool = False,
    memory_origin: str | None = None,
) -> StatusDecision:
    """Fetch (unless *offline* or no *source*) and :func:`evaluate`.

    *origin* picks the status source; *memory_origin* (default *origin*) keys what
    is remembered, so a payload digest can be remembered across repositories.
    """
    observation: Observation
    if offline:
        observation = StatusFailure.OFFLINE
    elif source is None:
        observation = StatusFailure.NO_SOURCE
    else:
        try:
            observation = list(source.fetch(origin, digest))
        except (StatusUnavailable, StatusEndpointRejected) as exc:
            observation = exc
    remembered = memory_origin or origin
    return evaluate(
        observation, store, now, policy, origin=remembered, digest=digest, verify=verify
    )
