"""The upgrade lane runs where its workflow opts in (``APM_UPGRADE_LANE=1``).

It installs pinned PyPI wheels into a hermetic cache, so the hermetic smoke
shards never collect it; ``.github/workflows/upgrade-lane.yml`` does, and there
a missing producer fails the cell instead of skipping it.
"""

from __future__ import annotations

import os

import pytest

LANE_ENV = "APM_UPGRADE_LANE"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get(LANE_ENV) == "1":
        return
    skip = pytest.mark.skip(reason=f"{LANE_ENV}=1 not set (upgrade-lane.yml sets it)")
    for item in items:
        if "upgrade_cell" in item.keywords:
            item.add_marker(skip)
