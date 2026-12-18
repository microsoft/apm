"""Concurrent cache fills: two workers that miss one key compute it once (#5838).

Scope record 7682123575 names the install-worker fill sites: the per-command
path-security memo, the per-command memo fills used by parallel resolve
(``memoized_per_invocation``) and the apm.yml parse cache read through
``APMPackage.from_apm_yml``, plus the link verdict's one fill owner. Every
cell here is controlled: the first fill is held until the second worker has
reached the same key (the fill owner reports each joining worker), so no
cell depends on a sleep or on thread scheduling.
"""

from __future__ import annotations

import contextvars
import os
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope, memoized_per_invocation
from apm_cli.models.apm_package import APMPackage, clear_apm_yml_cache
from apm_cli.utils import path_security

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-install-run-memos")]

_BOUND = 10.0  # seconds; only a safety bound on a broken fill, never a schedule


class _Hold:
    """Holds the first fill until a second worker joins it or computes on its own."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.entered = 0
        self.joined = 0
        self.released = False

    def note_join(self, _key: object = None) -> None:
        with self.cond:
            self.joined += 1
            self.cond.notify_all()

    def enter(self) -> int:
        """Count one computation; the first one waits for :meth:`release`."""
        with self.cond:
            self.entered += 1
            ordinal = self.entered
            self.cond.notify_all()
            if ordinal == 1:
                assert self.cond.wait_for(lambda: self.released, _BOUND)
        return ordinal

    def wait_first_entered(self) -> None:
        with self.cond:
            assert self.cond.wait_for(lambda: self.entered >= 1, _BOUND)

    def wait_second_arrived(self) -> None:
        """The second worker is waiting on the held fill, or computed beside it."""
        with self.cond:
            assert self.cond.wait_for(lambda: self.joined >= 1 or self.entered >= 2, _BOUND), (
                "the second worker neither joined the held fill nor computed"
            )

    def release(self) -> None:
        with self.cond:
            self.released = True
            self.cond.notify_all()


@contextmanager
def _observed(hold: _Hold) -> Iterator[None]:
    """Report every worker that joins a fill in flight to *hold*.

    Before the fix there is no fill owner to report a join; the second worker
    then computes beside the held one, which the hold counts instead.
    """
    try:
        from apm_cli.core.single_flight import observe_joins
    except ImportError:
        observe_joins = None
    if observe_joins is None:
        yield
        return
    with observe_joins(hold.note_join):
        yield


def _run(target: Callable[[], object], results: dict, slot: str) -> threading.Thread:
    context = contextvars.copy_context()  # the caller's user-link roots

    def body() -> None:
        try:
            results[slot] = context.run(target)
        except BaseException as exc:  # surfaced by the asserting thread
            results[slot] = exc

    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    return thread


def _held_pair(
    hold: _Hold,
    first: Callable[[], object],
    second: Callable[[], object],
    before_release: Callable[[], None] | None = None,
) -> dict:
    """Run *first* until it holds its fill, then *second* on the same key, then release."""
    results: dict = {}
    with _observed(hold):
        one = _run(first, results, "first")
        hold.wait_first_entered()
        two = _run(second, results, "second")
        hold.wait_second_arrived()
        if before_release is not None:
            before_release()
        hold.release()
        one.join(_BOUND)
        two.join(_BOUND)
    assert not one.is_alive() and not two.is_alive()
    for value in results.values():
        if isinstance(value, BaseException):
            raise value
    return results


# -- the per-command path-security memo -----------------------------------------


def test_path_security_memo_computes_a_held_key_once_for_both_workers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The walk's followed-link verdict: two workers asking about one link judge it once."""
    if not hasattr(os, "getuid"):
        pytest.skip("link ownership is judged by uid")
    root, target = tmp_path / "root", tmp_path / "target"
    root.mkdir()
    target.mkdir()
    link = root / "link"
    link.symlink_to(target)
    hold = _Hold()
    _held_verdict(monkeypatch, "_user_owned_link", hold, link)
    with invocation_scope(), path_security.following_user_links([root]):
        ask = lambda: path_security.followed_user_link(link)  # noqa: E731
        results = _held_pair(hold, ask, ask)
    assert hold.entered == 1
    assert results == {"first": True, "second": True}


# -- the per-command memo fills used by parallel resolve ------------------------


def test_invocation_memo_fill_computes_a_held_key_once_for_both_workers() -> None:
    hold = _Hold()

    @memoized_per_invocation("test-held-resolve-fill", keep=lambda _r: True)
    def lookup(name: str) -> list[str]:
        hold.enter()
        return [name]

    with invocation_scope():
        results = _held_pair(hold, lambda: lookup("a"), lambda: lookup("a"))
    assert hold.entered == 1
    assert results["first"] is results["second"] == ["a"]


def test_a_rejected_invocation_memo_result_is_still_retried_by_the_waiter() -> None:
    """Rejected results keep their retry: the waiter recomputes, nothing is kept."""
    hold = _Hold()

    @memoized_per_invocation("test-held-rejected-fill", keep=lambda r: r != "transient")
    def lookup(name: str) -> str:
        return "transient" if hold.enter() == 1 else "settled"

    with invocation_scope():
        results = _held_pair(hold, lambda: lookup("a"), lambda: lookup("a"))
        assert lookup("a") == "settled"
    assert results == {"first": "transient", "second": "settled"}
    assert hold.entered == 2


def test_a_nested_invocation_memo_fill_on_the_same_key_completes() -> None:
    """A fill that asks its own key again from inside the fill does not deadlock, and its
    intermediate answer stays local: a worker arriving while the outer fill is still
    running waits for the leader's answer instead of receiving the nested one."""
    hold = _Hold()
    depth = {"n": 0}

    @memoized_per_invocation("test-nested-fill", keep=lambda _r: True)
    def lookup(name: str) -> str:
        depth["n"] += 1
        if depth["n"] == 1:
            answer = "outer:" + lookup(name)
            hold.enter()  # the outer fill pauses after its nested lookup
            return answer
        return "inner"

    with invocation_scope():
        results = _held_pair(hold, lambda: lookup("a"), lambda: lookup("a"))
    assert results == {"first": "outer:inner", "second": "outer:inner"}
    assert depth["n"] == 2


# -- the apm.yml parse cache (APMPackage.from_apm_yml) --------------------------


def _manifest(root: Path, version: str) -> Path:
    path = root / "apm.yml"
    path.write_text(f"name: held\nversion: {version}\n", encoding="utf-8")
    return path


@pytest.fixture
def held_manifest_reads(monkeypatch: pytest.MonkeyPatch):
    """Hold the first apm.yml read of one fill; later reads pass through."""
    clear_apm_yml_cache()
    hold = _Hold()
    real = Path.read_text
    first = threading.Event()

    def read_text(self, *args, **kwargs):
        data = real(self, *args, **kwargs)  # read before the hold: the held fill has old bytes
        if sys._getframe(1).f_code.co_name != "read_manifest_text" or self.name != "apm.yml":
            return data
        if not first.is_set():
            first.set()
            hold.enter()
        else:
            with hold.cond:
                hold.entered += 1
                hold.cond.notify_all()
        return data

    # The file read is the parse's I/O boundary: one read per computation.
    monkeypatch.setattr(Path, "read_text", read_text)
    yield hold
    clear_apm_yml_cache()


def test_apm_yml_parse_is_computed_once_for_two_workers_on_a_held_key(
    tmp_path: Path, held_manifest_reads: _Hold
) -> None:
    path = _manifest(tmp_path, "1.0.0")
    hold = held_manifest_reads
    results = _held_pair(
        hold, lambda: APMPackage.from_apm_yml(path), lambda: APMPackage.from_apm_yml(path)
    )
    assert hold.entered == 1
    assert results["first"] is results["second"]
    assert APMPackage.from_apm_yml(path) is results["first"]


def test_an_apm_yml_change_after_the_clear_is_read_fresh_while_an_old_fill_is_held(
    tmp_path: Path, held_manifest_reads: _Hold
) -> None:
    """A fill in flight never serves a caller that arrives after the install-entry clear."""
    path = _manifest(tmp_path, "1.0.0")
    hold = held_manifest_reads
    results: dict = {}
    with _observed(hold):
        old = _run(lambda: APMPackage.from_apm_yml(path), results, "old")
        hold.wait_first_entered()
        _manifest(tmp_path, "2.0.0")
        clear_apm_yml_cache()  # the single clear owner at install entry (#5846)
        later = _run(lambda: APMPackage.from_apm_yml(path), results, "later")
        later.join(_BOUND)
        assert not later.is_alive(), "a caller after the clear waited on the older fill"
        hold.release()
        old.join(_BOUND)
    assert results["old"].version == "1.0.0"
    assert results["later"].version == "2.0.0"
    assert hold.joined == 0
    assert APMPackage.from_apm_yml(path).version == "2.0.0"


# -- the link verdict: one fill owner, judged identity confirmed ----------------


@pytest.fixture
def user_links(tmp_path: Path) -> tuple[Path, Path, Path]:
    if not hasattr(os, "getuid"):
        pytest.skip("link ownership is judged by uid")
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    link = tmp_path / "link"
    link.symlink_to(first)
    return link, first, second


def _held_verdict(monkeypatch: pytest.MonkeyPatch, judge: str, hold: _Hold, link: Path) -> None:
    """Hold each judgement *judge* makes of *link* at its one realpath read (the I/O boundary).

    Every link verdict resolves the link once while judging it, so the hold
    counts one entry per computation.
    """
    real = os.path.realpath
    target = os.fspath(link)

    def realpath(path, *args, **kwargs):
        result = real(path, *args, **kwargs)
        if sys._getframe(1).f_code.co_name == judge and os.fspath(path) == target:
            hold.enter()
        return result

    monkeypatch.setattr(os.path, "realpath", realpath)


def _link_memo(name: str) -> dict:
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(name) or {}
    return {k: v for k, v in memo.items() if isinstance(k, tuple) and k and isinstance(k[0], str)}


def test_a_link_verdict_is_computed_once_for_two_workers(
    monkeypatch: pytest.MonkeyPatch, user_links
) -> None:
    link, _, _ = user_links
    hold = _Hold()
    _held_verdict(monkeypatch, "_user_owned_link", hold, link)
    with invocation_scope():
        ask = lambda: path_security.user_owned_link(link)  # noqa: E731
        results = _held_pair(hold, ask, ask)
    assert hold.entered == 1
    assert results == {"first": True, "second": True}


def test_a_link_verdict_is_rechecked_before_reuse_and_every_waiter_gets_the_refusal(
    monkeypatch: pytest.MonkeyPatch, user_links
) -> None:
    link, _, second = user_links
    hold = _Hold()

    def change_link() -> None:
        link.unlink()
        link.symlink_to(second)

    _held_verdict(monkeypatch, "_user_owned_link", hold, link)
    with invocation_scope():
        ask = lambda: path_security.user_owned_link(link)  # noqa: E731
        results = _held_pair(hold, ask, ask, before_release=change_link)
        assert _link_memo("path-security-user-owned-link") == {}
    assert hold.entered == 1
    assert results == {"first": False, "second": False}


def test_a_link_verdict_recheck_answers_refuse_where_true_means_refuse(
    monkeypatch: pytest.MonkeyPatch, user_links
) -> None:
    """``_reaches_apm_or_package_source``: True refuses, so a failed recheck answers True."""
    link, _, second = user_links
    hold = _Hold()

    def change_link() -> None:
        link.unlink()
        link.symlink_to(second)

    _held_verdict(monkeypatch, "_apm_or_package_source", hold, link)
    with invocation_scope():
        ask = lambda: path_security._reaches_apm_or_package_source(str(link))  # noqa: E731
        results = _held_pair(hold, ask, ask, before_release=change_link)
        assert _link_memo("path-security-apm-source") == {}
    assert hold.entered == 1
    assert results == {"first": True, "second": True}


def test_a_nested_link_fill_on_the_same_key_completes_and_other_keys_progress(
    monkeypatch: pytest.MonkeyPatch, user_links, tmp_path: Path
) -> None:
    """The user-owned verdict asked from inside its own fill completes; another link is judged
    while that fill is held."""
    link, first, _ = user_links
    other = tmp_path / "other"
    other.symlink_to(first)
    hold = _Hold()
    real = os.path.realpath
    results: dict = {}
    outer: list[bool] = []
    nesting = threading.Event()

    def realpath(path, *args, **kwargs):
        result = real(path, *args, **kwargs)
        judging = sys._getframe(1).f_code.co_name == "_user_owned_link"
        if judging and os.fspath(path) == os.fspath(link) and not nesting.is_set():
            nesting.set()
            outer.append(path_security.user_owned_link(link))  # same key, same worker
            hold.enter()
        return result

    monkeypatch.setattr(os.path, "realpath", realpath)
    with invocation_scope():
        held = _run(lambda: path_security.user_owned_link(link), results, "held")
        hold.wait_first_entered()
        progressing = _run(lambda: path_security.user_owned_link(other), results, "other")
        progressing.join(_BOUND)
        assert not progressing.is_alive(), "a fill on another key waited on the held one"
        hold.release()
        held.join(_BOUND)
        assert not held.is_alive(), "a nested fill on the same key deadlocked"
    assert results == {"held": True, "other": True}
    assert outer == [True]


def test_a_failed_recheck_inside_a_link_verdict_keeps_the_outer_verdict_out_of_the_memo(
    user_links, tmp_path: Path
) -> None:
    """A link verdict judged from inside another one is re-checked and fails: the outer
    judgement used it, so the outer verdict is refused too and neither is kept."""
    link, first, second = user_links
    inner = tmp_path / "inner"
    inner.symlink_to(first)
    outer_key = path_security._link_identity(str(link))
    inner_key = path_security._link_identity(str(inner))

    def judge_inner() -> bool:
        inner.unlink()
        inner.symlink_to(second)  # the inner link changes before its re-check
        return True

    def judge_outer() -> bool:
        return path_security._link_verdict(
            "test-inner-verdict", str(inner), inner_key, judge_inner, refused=False
        )

    with invocation_scope():
        verdict = path_security._link_verdict(
            "test-outer-verdict", str(link), outer_key, judge_outer, refused=False
        )
        assert _link_memo("test-outer-verdict") == {}
        assert _link_memo("test-inner-verdict") == {}
    assert verdict is False


def test_a_link_seen_changed_and_back_within_one_judgement_is_refused_and_not_kept(
    monkeypatch: pytest.MonkeyPatch, user_links
) -> None:
    """A-B-A on one link, driven at its readlink: the judgement re-checks the link from
    inside (B), then the outer re-check reads A again. The outer verdict used a failed
    re-check, so it is refused and nothing is kept."""
    link, _, second = user_links
    real = os.readlink
    flip = threading.Event()

    def readlink(path, *args, **kwargs):
        if flip.is_set() and os.fspath(path) == str(link):
            flip.clear()  # one read sees B; every later read sees A again
            return str(second)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", readlink)
    key = path_security._link_identity(str(link))

    def judge_inner() -> bool:
        flip.set()  # the next identity read of the link (the inner re-check) sees B
        return True

    def judge_outer() -> bool:
        return path_security._link_verdict(
            "test-aba-inner", str(link), key, judge_inner, refused=False
        )

    with invocation_scope():
        verdict = path_security._link_verdict(
            "test-aba-outer", str(link), key, judge_outer, refused=False
        )
        assert path_security._link_identity(str(link)) == key  # A again
        assert _link_memo("test-aba-outer") == {}
        assert _link_memo("test-aba-inner") == {}
    assert verdict is False
    assert not flip.is_set()


def test_an_unchanged_link_verdict_is_judged_once_and_then_read_from_the_memo(
    monkeypatch: pytest.MonkeyPatch, user_links
) -> None:
    """Negative control: with nothing changing, the re-checks pass, the verdict is kept,
    and later asks are memo hits (one judgement, counted at its realpath read)."""
    link, _, _ = user_links
    real = os.path.realpath
    judged = []

    def realpath(path, *args, **kwargs):
        if sys._getframe(1).f_code.co_name == "_user_owned_link":
            judged.append(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", realpath)
    with invocation_scope(), path_security.following_user_links([link.parent]):
        answers = [path_security.followed_user_link(link) for _ in range(3)]
        assert len(_link_memo("path-security-followed-user-link")) == 1
        assert len(_link_memo("path-security-user-owned-link")) == 1
    assert answers == [True, True, True]
    assert len(judged) == 1


def _readlink_seen_from(monkeypatch: pytest.MonkeyPatch, link: Path, other: Path, frames) -> None:
    """Under any function named in *frames*, *link* reads as a link to *other*: its
    ``os.readlink`` answers *other* and ``os.stat`` follows to *other* (the I/O boundary).
    Every other read of the link sees its real target."""
    real_readlink, real_stat = os.readlink, os.stat

    def seen_from_frames() -> bool:
        frame = sys._getframe(2)
        while frame is not None:
            if frame.f_code.co_name in frames:
                return True
            frame = frame.f_back
        return False

    def readlink(path, *args, **kwargs):
        if os.fspath(path) == str(link) and seen_from_frames():
            return str(other)
        return real_readlink(path, *args, **kwargs)

    def stat(path, *args, **kwargs):
        if os.fspath(path) == str(link) and seen_from_frames():
            return real_stat(other, *args, **kwargs)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", readlink)
    monkeypatch.setattr(os, "stat", stat)


@pytest.mark.parametrize("ask", ["user_owned_link", "followed_user_link"])
def test_a_link_seen_changed_only_inside_its_judgement_is_refused_and_not_kept(
    monkeypatch: pytest.MonkeyPatch, user_links, ask: str
) -> None:
    """Both identity reads see the judged link (A, a directory another user owns) while the
    judgement's own reads see another target (B, the user's): the verdict is about A, so
    it is refused and nothing is kept."""
    link, foreign, owned = user_links
    monkeypatch.setenv("APM_TEST_FOREIGN_OWNED", str(foreign))
    _readlink_seen_from(monkeypatch, link, owned, {"_user_owned_link"})
    with invocation_scope(), path_security.following_user_links([link]):
        answers = [getattr(path_security, ask)(link) for _ in range(2)]
        kept = {
            name: _link_memo(name)
            for name in ("path-security-user-owned-link", "path-security-followed-user-link")
        }
    assert answers == [False, False]
    assert kept == {"path-security-user-owned-link": {}, "path-security-followed-user-link": {}}


def test_a_link_seen_changed_only_by_the_nested_checks_is_refused_and_not_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#5648: the link reaches APM's cache (A). Only the nested owner and source checks
    see a safe target (B); the outer key is passed down, so they judge A's identity and
    the follow is refused, with nothing kept."""
    if not hasattr(os, "getuid"):
        pytest.skip("link ownership is judged by uid")
    cache = tmp_path / "apm-cache"
    cached = cache / "pkg"
    safe = tmp_path / "safe"
    cached.mkdir(parents=True)
    safe.mkdir()
    link = tmp_path / "link"
    link.symlink_to(cached)
    monkeypatch.setenv("APM_CACHE_DIR", str(cache))
    nested = {
        "user_owned_link",
        "_user_owned_link_keyed",
        "_user_owned_link",
        "_reaches_apm_or_package_source",
        "_apm_or_package_source",
    }
    _readlink_seen_from(monkeypatch, link, safe, nested)
    with invocation_scope(), path_security.following_user_links([link]):
        answers = [path_security.followed_user_link(link) for _ in range(2)]
        assert _link_memo("path-security-followed-user-link") == {}
    assert answers == [False, False]


class _OwnedBy:
    """A stat result that answers another owner, every other field unchanged."""

    def __init__(self, info: os.stat_result, uid: int) -> None:
        self._info, self.st_uid = info, uid

    def __getattr__(self, name: str):
        return getattr(self._info, name)


def test_a_final_target_with_the_same_inode_but_another_owner_is_judged_afresh(
    monkeypatch: pytest.MonkeyPatch, user_links
) -> None:
    """The final target's owner is part of a link verdict's key: the same device, inode
    and mode under another uid (a reused inode) misses the memo and is judged again."""
    link, target, _ = user_links
    real_stat, real_realpath = os.stat, os.path.realpath
    judged = []
    reused = threading.Event()

    def stat(path, *args, **kwargs):
        info = real_stat(path, *args, **kwargs)
        if reused.is_set() and os.fspath(path) in (str(link), str(target)):
            return _OwnedBy(info, info.st_uid + 1)
        return info

    def realpath(path, *args, **kwargs):
        if sys._getframe(1).f_code.co_name == "_user_owned_link":
            judged.append(path)
        return real_realpath(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(os.path, "realpath", realpath)
    with invocation_scope():
        first = path_security.user_owned_link(link)
        reused.set()  # same dev, ino and mode; another owner
        second = path_security.user_owned_link(link)
    assert (first, second) == (True, False)
    assert len(judged) == 2


def test_a_nested_apm_yml_parse_of_the_same_key_is_never_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parse of the same apm.yml asked from inside its own fill (here, at the file read)
    returns its own result to the leader but never writes the parse cache; only the
    leader's answer is stored."""
    from apm_cli.models import apm_package as package_module

    clear_apm_yml_cache()
    path = _manifest(tmp_path, "1.0.0")
    real = Path.read_text
    seen: dict = {}

    def read_text(self, *args, **kwargs):
        data = real(self, *args, **kwargs)
        nested_read = sys._getframe(1).f_code.co_name == "read_manifest_text"
        if nested_read and self == path and "asked" not in seen:
            seen["asked"] = True
            seen["nested"] = APMPackage.from_apm_yml(path)  # same key, same worker
            seen["stored"] = list(package_module._apm_yml_cache.values())
        return data

    monkeypatch.setattr(Path, "read_text", read_text)
    try:
        outer = APMPackage.from_apm_yml(path)
        assert seen["stored"] == [], "a nested parse was stored while its fill was open"
        assert seen["nested"] is not outer
        assert APMPackage.from_apm_yml(path) is outer
    finally:
        clear_apm_yml_cache()
