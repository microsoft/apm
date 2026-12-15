"""The replayable static notices are a closed list matched by exact recompute (AUD Q1)."""

from __future__ import annotations

import pytest

from apm_cli.install import static_notices
from tests.integration.test_static_notices import _SAMPLES

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


def test_the_allowlist_is_closed_and_every_entry_has_a_sample() -> None:
    assert set(static_notices.ALLOWED) == set(_SAMPLES)


def test_a_warning_line_replays_only_as_its_exact_recomputed_notice() -> None:
    static_notices.reset()
    text = static_notices.note("unsupported_user_scope", ("opencode",))

    assert static_notices.allowed_line(f"[!] {text}")
    assert not static_notices.allowed_line(f"[!] {text} (edited)")
    assert not static_notices.allowed_line(f"[x] {text}")
    static_notices.reset()
    assert not static_notices.allowed_line(f"[!] {text}")
