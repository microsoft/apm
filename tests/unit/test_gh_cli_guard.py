"""Unit tests run without GitHub tokens and with an empty gh config (tests/utils/gh_cli_guard.py)."""

from __future__ import annotations

import os
import subprocess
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


def test_a_unit_test_cannot_spawn_the_host_gh_by_default() -> None:
    assert subprocess.Popen._execute_child.__name__ == "refuse_real_gh"


@pytest.mark.host_gh_cli
def test_the_named_marker_opts_a_unit_test_out_of_the_guard() -> None:
    assert subprocess.Popen._execute_child.__name__ == "_execute_child"
