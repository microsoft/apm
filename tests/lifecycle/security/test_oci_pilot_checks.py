"""The five CNCF pilot checks, on two registries and two agents (#6989 promise 9).

Source: cncf/toc#2377 issuecomment-7816997544. Each check passes on a
machine-readable ``pilot_code``, never on message text:

1. registry says withdrawn, digest pinned: ``withdrawn``, fail closed;
2. registry (status source) unreachable: ``unknown``, never clear; org policy
   ``on_unknown`` decides warn (install) or block;
3. evidence missing after promotion (a copy without referrers):
   ``missing-evidence``, and the artifact is not unpacked;
4. override: ``override-recorded`` with who, when, which digest and why, and a
   second client without the override still fails closed;
5. a stale "clear" record replayed for a withdrawn digest: ``withdrawn`` or
   ``unknown``, never an install.

CELL: OP=install SRC=oci TGT=copilot+claude (two agents: .agents/skills and
.claude/skills in one project) x REGISTRY in {referrers-api (OCI 1.1),
referrers-tag (the distribution 3.x fallback tag schema)}. Each cell asserts
the pilot's literal code on the owner twin (the harness reproduces the check)
and the same code from the CLI.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from apm_cli.deps.oci.install import Override
from apm_cli.deps.oci.outcomes import OciOutcome
from tests.lifecycle.security import _oci_kit as kit
from tests.lifecycle.world import World
from tests.lifecycle.world.clone import clone
from tests.lifecycle.world.oci_registry import NGC_REPOSITORY, expired

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-OCI-09-pilot-checks-agree",
        "P-OCI-06-withdrawn-blocks-and-is-remembered",
        "P-OCI-07-bad-status-never-overridable",
        "P-OCI-08-override-local-and-recorded",
        "P-INV-I7",
        "P-INV-I8",
    ),
]

REGISTRIES = {"referrers-api": True, "referrers-tag": False}
REASON = "pilot check 4: reproduce the incident with the withdrawn bytes"


@pytest.fixture(params=sorted(REGISTRIES))
def cell(request, lifecycle_world: World, tmp_path: Path) -> Iterator[kit.OciCell]:
    oci = kit.start(lifecycle_world, tmp_path, referrers_api=REGISTRIES[request.param])
    oci.configure(status=oci.origin)
    oci.trust()
    oci.declare()
    try:
        yield oci
    finally:
        oci.close()


def _withdraw(cell: kit.OciCell, sequence: int = 1) -> None:
    digest = cell.artifact.digest
    cell.origin.serve_status(digest, cell.publisher.status_entry(digest, "withdrawn", sequence))


def test_check_1_withdrawn_pinned_fails_closed(cell: kit.OciCell) -> None:
    _withdraw(cell)
    expected = cell.owner()
    assert expected.pilot_code == "withdrawn", expected
    before = cell.snapshot()

    run = cell.install()

    kit.assert_nothing_written(cell, run, before, expected)
    kit.assert_no_content_fetched(cell)


@pytest.mark.parametrize("on_unknown", ["warn", "block"])
def test_check_2_status_unreachable_is_unknown_and_policy_decides(
    cell: kit.OciCell, on_unknown: str
) -> None:
    cell.origin.set_status_down()
    cell.configure(on_unknown=on_unknown)
    expected = cell.owner()
    assert expected.pilot_code == "unknown", expected
    assert expected.allowed is (on_unknown == "warn"), expected
    before = cell.snapshot()

    run = cell.install()

    if on_unknown == "warn":
        kit.assert_deployed(cell, run, before, expected)
    else:
        kit.assert_nothing_written(cell, run, before, expected)
        kit.assert_no_content_fetched(cell)


def test_check_3_evidence_missing_after_promotion(cell: kit.OciCell) -> None:
    promoted = cell.registry("promoted", referrers_api=cell.origin.referrers_api)
    promoted.copy(cell.origin, NGC_REPOSITORY, cell.artifact.digest, referrers=False)
    cell.trust(promoted)
    cell.declare(cell.spec(promoted))
    expected = cell.owner()
    assert expected.pilot_code == "missing-evidence", expected
    before = cell.snapshot()

    run = cell.install()

    kit.assert_nothing_written(cell, run, before, expected)
    kit.assert_no_content_fetched(cell)


def test_check_4_override_is_recorded_and_stays_local(
    cell: kit.OciCell, lifecycle_template: World, tmp_path: Path
) -> None:
    digest = cell.artifact.digest
    _withdraw(cell)
    expected = cell.owner(overrides=[Override(OciOutcome.WITHDRAWN, digest, REASON)])
    assert expected.pilot_code == "override-recorded", expected
    before = cell.snapshot()

    run = cell.install(*kit.override_argv("withdrawn", digest, REASON))

    kit.assert_deployed(cell, run, before, expected)
    kit.assert_override_recorded(cell, run, "withdrawn", REASON)
    second = clone(lifecycle_template, tmp_path / "second")
    second.services.reset()
    twin = kit.second_client(cell, second, tmp_path / "second-client")
    expected_second = twin.owner()
    assert expected_second.pilot_code == "withdrawn", expected_second
    second_before = twin.snapshot()

    blocked = twin.install(kit.FROZEN)

    kit.assert_nothing_written(twin, blocked, second_before, expected_second)


def test_check_5_stale_clear_record_replayed_never_installs(cell: kit.OciCell) -> None:
    digest = cell.artifact.digest
    stale_clear = cell.operator.status_entry(digest, "active", 1)
    _withdraw(cell, sequence=2)
    cell.owner()
    cell.install()  # the client sees the withdrawal
    cell.origin.serve_status(digest, stale_clear)
    expected = cell.owner()
    assert expected.pilot_code in ("withdrawn", "unknown") and not expected.allowed, expected
    before = cell.snapshot()

    run = cell.install()

    kit.assert_nothing_written(cell, run, before, expected)
    kit.assert_no_content_fetched(cell)


def test_check_5a_a_client_that_saw_the_withdrawal_reports_withdrawn_on_a_stale_clear(
    cell: kit.OciCell,
) -> None:
    """toc#2377 check 5, cell A: memory of a verified withdrawal outlives a stale signed clear."""
    digest = cell.artifact.digest
    _withdraw(cell, sequence=2)
    cell.owner()
    assert cell.install().result.returncode == 1  # the client sees (and keeps) the withdrawal
    stale_clear = cell.operator.status_entry(digest, "active", 3, issued_at=expired(), max_age=3600)
    cell.origin.serve_status(digest, stale_clear)
    expected = cell.owner()
    assert (expected.pilot_code, expected.problem) == ("withdrawn", "stale"), expected
    before = cell.snapshot()

    run = cell.install()

    assert run.result.returncode == 1, run.evidence()
    assert kit.refusal_token("withdrawn", digest) in run.result.stdout + run.result.stderr
    kit.assert_nothing_written(cell, run, before, expected, problem=True)
    kit.assert_no_content_fetched(cell)


@pytest.mark.parametrize("on_unknown", ["warn", "block"])
def test_check_5b_a_fresh_client_that_only_sees_a_stale_clear_reports_unknown(
    cell: kit.OciCell, on_unknown: str
) -> None:
    """toc#2377 check 5, cell B: a clear outside its validity window is unknown, never clear.

    Stale means no current record (spec F14): policy decides, as when the source is down.
    """
    digest = cell.artifact.digest
    stale_clear = cell.operator.status_entry(digest, "active", 3, issued_at=expired(), max_age=3600)
    cell.origin.serve_status(digest, stale_clear)
    cell.configure(on_unknown=on_unknown)
    expected = cell.owner()
    assert (expected.pilot_code, expected.problem) == ("unknown", "stale"), expected
    assert expected.allowed is (on_unknown == "warn"), expected
    before = cell.snapshot()

    run = cell.install()

    if on_unknown == "warn":
        kit.assert_deployed(cell, run, before, expected)
        assert kit.reported(run, digest).pilot_code == "unknown", run.evidence()
    else:
        assert run.result.returncode == 1, run.evidence()
        assert kit.refusal_token("unknown", digest) in run.result.stdout + run.result.stderr
        kit.assert_nothing_written(cell, run, before, expected, problem=True)
        kit.assert_no_content_fetched(cell)


def test_check_1_a_refusal_without_a_report_names_its_outcome_and_writes_nothing(
    cell: kit.OciCell,
) -> None:
    """Law C (QL carve-out G): no -o, no outcome file; the [x] line carries the token."""
    _withdraw(cell)
    cell.owner()
    before = cell.snapshot()

    run = cell.install(report=False)

    output = run.result.stdout + run.result.stderr
    assert run.result.returncode == 1, run.evidence()
    assert kit.refusal_token("withdrawn", cell.artifact.digest) in output
    assert run.entries == []
    assert not (cell.world.project / kit.LOCAL_STATE).exists()
    assert kit.project_changes(before, cell.snapshot()) == []
