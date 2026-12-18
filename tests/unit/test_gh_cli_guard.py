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
    present = gh_cli_guard.credential_variables(os.environ)
    config = Path(os.environ["GH_CONFIG_DIR"])

    assert present == []
    assert config.is_dir()
    assert list(config.iterdir()) == []


def test_a_unit_test_cannot_spawn_the_host_gh_by_default() -> None:
    assert subprocess.Popen._execute_child.__name__ == "refuse_real_gh"


@pytest.mark.host_gh_cli
def test_the_named_marker_opts_a_unit_test_out_of_the_guard() -> None:
    assert subprocess.Popen._execute_child.__name__ == "_execute_child"


def test_a_mid_test_monkeypatch_undo_keeps_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_CONFIG_DIR", "elsewhere")
    monkeypatch.undo()

    assert subprocess.Popen._execute_child.__name__ == "refuse_real_gh"
    assert gh_cli_guard.credential_variables(os.environ) == []
    assert Path(os.environ["GH_CONFIG_DIR"]).name.startswith("apm-test-gh-")


def test_an_inherited_org_scoped_pat_is_absent_inside_a_guarded_test(tmp_path: Path) -> None:
    with pytest.MonkeyPatch.context() as inherited:
        inherited.setenv("GITHUB_APM_PAT_CONTOSO", "inherited")
        inherited.setenv("APM_MARKETPLACE_TOKEN_ACME", "inherited")
        with (
            pytest.MonkeyPatch.context() as patches,
            gh_cli_guard.host_gh_refused(patches, frozenset(), tmp_path),
        ):
            inside = [
                os.environ.get("GITHUB_APM_PAT_CONTOSO"),
                os.environ.get("APM_MARKETPLACE_TOKEN_ACME"),
            ]
        after = os.environ.get("GITHUB_APM_PAT_CONTOSO")

    assert inside == [None, None]
    assert after == "inherited"
