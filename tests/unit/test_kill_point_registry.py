"""The crash grid's known-red set stays bounded, named and dated (#5515 O18, QL ruling)."""

from __future__ import annotations

import datetime
from itertools import pairwise

import pytest

from tests.lifecycle.crash.kill_points import (
    COMMAND_KILL_POINTS,
    COMMAND_KNOWN_RED,
    COMMAND_KNOWN_RED_CEILING,
    KILL_POINTS,
    KNOWN_RED,
    KNOWN_RED_CEILING,
    KNOWN_RED_CEILING_HISTORY,
    SIDES,
)
from tests.lifecycle.crash.seam import differences

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def test_the_known_red_count_equals_the_ceiling_exactly() -> None:
    """Strict xfail fails a cell that turns green; its entry and the ceiling then drop together."""
    assert len(KNOWN_RED) == KNOWN_RED_CEILING, sorted(KNOWN_RED)


def test_each_known_red_cell_names_a_kill_point_its_bug_and_an_unexpired_review() -> None:
    today = datetime.date.today().isoformat()
    for (phase, side), (known, expiry) in KNOWN_RED.items():
        assert phase in KILL_POINTS and side in SIDES, (phase, side)
        assert known.tracking in {"#6383", "#6403"}, known
        assert expiry >= today, (
            f"{phase}:{side} known-red expired on {expiry}: review {known.tracking}"
        )


def test_an_empty_lockfile_differs_from_a_missing_one() -> None:
    """An empty lock loads as None, which must not read as an absent lock."""
    assert differences({"project/apm.lock.yaml": b""}, "/w", {}, "/w") == [
        "missing: project/apm.lock.yaml"
    ]
    assert differences({}, "/w", {"project/apm.lock.yaml": b"null\n"}, "/w") == [
        "extra: project/apm.lock.yaml"
    ]


def test_the_ceiling_history_ends_at_the_ceiling_and_raises_once() -> None:
    """Shrink-only, except the one raise QL ruled (PRRT_kwDOPyZEpc7EK8aG, #6464)."""
    ceilings = [ceiling for ceiling, _ in KNOWN_RED_CEILING_HISTORY]
    assert ceilings[-1] == KNOWN_RED_CEILING
    raises = [
        reason
        for (before, _), (after, reason) in pairwise(KNOWN_RED_CEILING_HISTORY)
        if after > before
    ]
    assert len(raises) <= 1, raises
    assert all(reason.startswith("one-time raise: newly measured") for reason in raises), raises


def test_the_command_known_red_set_is_bounded_and_cites_its_triaged_bugs() -> None:
    """G8: the command cells' known-red set equals its ceiling and cites the trackers
    the QL triage deputy named (#6403 empty dirs, #7007 overlay crash replay, #6998 uninstall replay)."""
    today = datetime.date.today().isoformat()
    assert len(COMMAND_KNOWN_RED) == COMMAND_KNOWN_RED_CEILING, sorted(COMMAND_KNOWN_RED)
    for (key, side), (known, expiry) in COMMAND_KNOWN_RED.items():
        assert key in COMMAND_KILL_POINTS and side in SIDES, (key, side)
        assert known.tracking in {"#6403", "#6998", "#7007"}, known
        assert expiry >= today, f"{key}:{side} known-red expired on {expiry}"


def _overlay(rendered_root: list, stamp: int, receipt: dict) -> bytes:
    import json

    return json.dumps(
        {
            "choice": ["cursor"],
            "served": ["cursor"],
            "version": 1,
            "rendered": [[json.dumps([".", rendered_root]), "fixture-org/pkg", "sha:abc|cursor"]],
            "receipt": {
                "files": {
                    path: {"owner": owner, "sha256": digest, "stamp": [stamp, 1], "root": [stamp]}
                    for path, (owner, digest) in receipt.items()
                },
                "roots": {"/w": [stamp, 2]},
            },
        }
    ).encode()


def test_two_worlds_overlay_records_differ_only_in_meaning_not_identity() -> None:
    """The overlay record is compared semantically (QL triage deputy, G8): device and
    inode stamps of two separate worlds never differ the crash law; a missing receipt
    row (G8 B, #7007), another content key or another choice still does."""
    row = {".cursor/rules/rules.mdc": ("fixture-org/pkg", "sha-1")}
    key = "project/.git/apm/harness-overlay.json"
    mine = {key: _overlay([16777233, [753654887, 1]], 753654887, row)}
    theirs = {key: _overlay([65040, [167726, 2]], 167726, row)}
    assert differences(mine, "/a", theirs, "/b") == []

    unreceipted = {key: _overlay([65040, [167726, 2]], 167726, {})}
    assert differences(mine, "/a", unreceipted, "/b") == [f"differs: {key}"]
    rekeyed = {key: theirs[key].replace(b"sha:abc", b"sha:xyz")}
    assert differences(mine, "/a", rekeyed, "/b") == [f"differs: {key}"]
    rechosen = {key: theirs[key].replace(b'"choice": ["cursor"]', b'"choice": ["claude"]')}
    assert differences(mine, "/a", rechosen, "/b") == [f"differs: {key}"]
