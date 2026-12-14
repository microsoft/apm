"""``apm update --format json``: planned versus observed outcomes (#2070)."""

from __future__ import annotations

import pytest

from apm_cli.commands._update_report import UpdateObserver, build_update_report
from apm_cli.install.plan import PlanEntry, UpdatePlan

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-DOC-json-output-shapes")]

A, B, C, D = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


class _State:
    def __init__(self, plan, *, proceeded=True):
        self.plan = plan
        self.proceeded = proceeded
        self.cache_rehydration_requested = False


def _plan() -> UpdatePlan:
    return UpdatePlan(
        entries=(
            PlanEntry("acme/one", "update", "acme/one", "main", A, None, "main", B),
            PlanEntry("acme/two", "update", "acme/two", "main", C, None, "main", D),
            PlanEntry("acme/gone", "remove", "acme/gone", "v1", A),
            PlanEntry("acme/same", "unchanged", "acme/same", "v1", A, None, "v1", A),
        )
    )


def _build(after, *, exit_code=0, dry_run=False, proceeded=True):
    before = {"acme/one": ("main", A), "acme/two": ("main", C), "acme/gone": ("v1", A)}
    observer = UpdateObserver(state=_State(_plan(), proceeded=proceeded), lock_before=before)
    return build_update_report(
        observer,
        scope="project",
        selected=(),
        dry_run=dry_run,
        assume_yes=True,
        exit_code=exit_code,
        lock_after=after,
    )


def test_partial_failure_reports_each_observed_outcome_and_keeps_exit() -> None:
    after = {"acme/one": ("main", B), "acme/two": ("main", C), "acme/gone": ("v1", A)}
    doc, code = _build(after, exit_code=1)
    data = doc["data"]
    assert code == 1 and doc["ok"] is False and data["outcome"] == "failed"
    observed = {change["lock_key"]: change["observed"] for change in data["plan"]["changes"]}
    assert observed == {
        "acme/one": "applied",
        "acme/two": "not-applied",
        "acme/gone": "not-applied",
    }
    assert data["observed"] == {"applied": 1, "not-applied": 2, "unknown": 0, "attempted": True}
    assert data["plan"]["unchanged"] == 1
    assert doc["errors"][0]["code"] == "update-failed"


def test_unreadable_lock_after_apply_is_unknown_not_success() -> None:
    doc, _ = _build(None)
    assert {change["observed"] for change in doc["data"]["plan"]["changes"]} == {"unknown"}


def test_removal_applies_when_the_row_is_gone() -> None:
    doc, _ = _build({"acme/one": ("main", B), "acme/two": ("main", D)})
    assert doc["data"]["outcome"] == "applied"
    assert doc["data"]["observed"]["applied"] == 3


def test_preview_never_reports_an_observed_outcome() -> None:
    doc, code = _build({}, dry_run=True, proceeded=False)
    assert code == 0 and doc["data"]["outcome"] == "preview"
    assert all(change["observed"] is None for change in doc["data"]["plan"]["changes"])
    assert doc["data"]["observed"]["attempted"] is False
