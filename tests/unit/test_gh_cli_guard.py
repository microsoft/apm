"""Unit tests run without GitHub tokens and with an empty gh config (tests/utils/gh_cli_guard.py)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.utils import gh_cli_guard

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-host-credential-resolution"),
]


def test_a_unit_test_runs_without_github_tokens_and_with_an_empty_gh_config() -> None:
    present = [name for name in gh_cli_guard.TOKEN_VARIABLES if name in os.environ]
    config = Path(os.environ["GH_CONFIG_DIR"])

    assert present == []
    assert config.is_dir()
    assert list(config.iterdir()) == []
