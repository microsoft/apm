"""The lock projection keeps only what JSON carries unchanged (#6338)."""

from __future__ import annotations

import pytest

from apm_cli.install import lock_projection

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I2")]


@pytest.mark.parametrize(
    "lock",
    [
        {"dependencies": [{"repo_url": "o/p", "deployed_file_hashes": {1: "sha256:x"}}]},
        {"dependencies": "not a list"},
        {"dependencies": ["not a row"]},
        "not a mapping",
    ],
)
def test_a_lock_json_cannot_carry_unchanged_gets_no_projection(lock: object) -> None:
    assert lock_projection.project(lock) is None
