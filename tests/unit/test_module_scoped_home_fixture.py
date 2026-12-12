"""A broader-scoped fixture that moves HOME keeps it for its tests (#5425).

The per-test ``_isolate_apm_home`` autouse fixture sets up after module- and
class-scoped fixtures. The runtime smoke and golden-scenario suites point HOME
at a module-scoped temporary home, run a setup script, then assert on that home;
per-test isolation must not repoint HOME underneath them.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-apm-home-resolution")]


@pytest.fixture(scope="module")
def module_home(tmp_path_factory):
    home = tmp_path_factory.mktemp("module-home")
    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        yield home
    finally:
        if previous is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = previous


# Two runs under one module home: per-test isolation repoints neither.
@pytest.mark.parametrize("run", [1, 2])
def test_a_module_scoped_home_is_the_home_each_test_sees(module_home: Path, run: int) -> None:
    assert os.environ["HOME"] == str(module_home), run
