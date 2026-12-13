"""The Windows plugin bench home carries the runner profile's DACL (car D, AUD W1-W5).

A runner temp directory inherits broad grants that a real user's home never has,
and the verified-state record refuses a home others may write. The plugin
journeys mirror %USERPROFILE%'s access rules onto the isolated HOME, then reset
it, so no other journey in the world sees the change.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from tests.benchmarks import journeys

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-PERF-count-budgets"),
    pytest.mark.skipif(os.name != "nt", reason="a Windows DACL"),
]


def test_the_plugin_home_mirrors_the_profile_dacl_and_resets_after(tmp_path) -> None:
    home, fresh = tmp_path / "home", tmp_path / "fresh"
    (home / ".apm").mkdir(parents=True)
    fresh.mkdir()
    world = SimpleNamespace(isolated=SimpleNamespace(home=home), apm_home=home / ".apm")
    ctx = SimpleNamespace(home_dacl=(), world=world)

    journeys._profile_like_home(ctx)
    mirrored = journeys.access_rules(home)
    journeys._reset_home_dacl(ctx)

    assert mirrored == journeys.access_rules(os.environ["USERPROFILE"])
    assert journeys.access_rules(home) == journeys.access_rules(fresh)
    assert ctx.home_dacl == ()
