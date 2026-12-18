"""A restart reuses the copy this run's first fetch staged for the same request.

Copilot local_content:626 (F-6803): the first fetch of a remote recorded no selector,
so every restart pass re-staged every unchanged remote it reached (3 of 3 in the
probe world). The download callback now records the request before it fetches, and
``keeps_local_image`` reuses the staged copy while the selector and pick are unchanged.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.phases.local_content import (
    keeps_local_image,
    record_fetched_selector,
    retire_failed_pass,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-resolution.highest_release_satisfying_every_range"),
]


class _Session:
    def __init__(self) -> None:
        self.reselected: list[Path] = []

    def owns_path(self, _path: Path) -> bool:
        return True  # this run already staged the path

    def reselect(self, path: Path) -> None:
        self.reselected.append(path)


def _dep(reference: str, pick: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        is_local=False,
        local_path=None,
        reference=reference,
        range_pick=pick,
        range_sha=None,
        ref_kind="semver" if pick else "tag",
        get_unique_key=lambda: "lifecycle/g-u",
    )


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(git_semver_resolutions={}, existing_lockfile=None)


def test_a_restart_reuses_the_copy_its_first_fetch_staged(tmp_path: Path) -> None:
    ctx, session, path = _ctx(), _Session(), tmp_path / "g-u"
    record_fetched_selector(ctx, _dep("v1.0.0"), path)  # pass 1: before its fetch

    reused = keeps_local_image(ctx, _dep("v1.0.0"), None, path, session)  # pass 2

    assert reused is True
    assert session.reselected == []  # nothing is staged again


@pytest.mark.parametrize(
    ("first", "again"),
    [(("v1.0.0", None), ("v2.0.0", None)), ((">=1.0.0", "1.0.0"), (">=1.0.0", "2.0.0"))],
    ids=["selector-changed", "pick-changed"],
)
def test_a_changed_request_or_a_failed_fetch_fetches_again(
    tmp_path: Path, first: tuple, again: tuple
) -> None:
    """Negative controls: another selector or pick re-fetches; so does a request whose
    first fetch failed (its record is retired with the pass)."""
    ctx, session, path = _ctx(), _Session(), tmp_path / "g-u"
    record_fetched_selector(ctx, _dep(*first), path)
    assert keeps_local_image(ctx, _dep(*again), None, path, session) is False
    assert session.reselected == [path]

    failed_ctx, failed_session = _ctx(), _Session()
    record_fetched_selector(failed_ctx, _dep(*first), path)
    retire_failed_pass(failed_ctx, [], {"lifecycle/g-u"})
    assert keeps_local_image(failed_ctx, _dep(*first), None, path, failed_session) is False
    assert failed_session.reselected == [path]


def _resolved(version: str) -> SimpleNamespace:
    """The resolution record the download callback writes for the release it fetched."""
    return SimpleNamespace(resolved_version=version, resolved_sha=None, resolved_tag=f"v{version}")


def _repick(tmp_path: Path):
    """Pass 1 fetches pick A (1.0.0); pass 2 re-selects pick B (2.0.0) at the same
    install path, through the reselection branch, and fetches B (PGM suspect: the
    record keeps A because record_fetched_selector uses setdefault)."""
    ctx, path = _ctx(), tmp_path / "g-u"
    first, again = _dep(">=1.0.0", "1.0.0"), _dep(">=1.0.0", "2.0.0")
    record_fetched_selector(ctx, first, path)
    ctx.git_semver_resolutions["lifecycle/g-u"] = _resolved("1.0.0")  # A's bytes landed
    session = _Session()
    assert keeps_local_image(ctx, again, None, path, session) is False  # moved: re-fetch
    record_fetched_selector(ctx, again, path)  # before B's fetch
    ctx.git_semver_resolutions["lifecycle/g-u"] = _resolved("2.0.0")  # B's bytes landed
    return ctx, path, first, again


def test_a_restart_back_on_the_first_pick_never_reuses_the_repicked_bytes(
    tmp_path: Path,
) -> None:
    """The copy at the path holds B: a restart that goes back to A must re-fetch, never
    serve B's bytes as A (the wrong-content half of the suspect)."""
    ctx, path, first, _again = _repick(tmp_path)
    session = _Session()

    assert keeps_local_image(ctx, first, None, path, session) is False
    assert session.reselected == [path]


def test_a_restart_on_the_repick_reuses_the_copy_it_just_fetched(tmp_path: Path) -> None:
    """The copy at the path holds B: a restart that reaches B again reuses it (the
    record names the request its bytes were fetched for)."""
    ctx, path, _first, again = _repick(tmp_path)
    session = _Session()

    assert keeps_local_image(ctx, again, None, path, session) is True
    assert session.reselected == []
