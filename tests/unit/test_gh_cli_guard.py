"""Unit tests never run the host's gh CLI or see GitHub tokens (tests/utils/gh_cli_guard.py)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.utils import gh_cli_guard

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-host-credential-resolution"),
]

posix_only = pytest.mark.skipif(os.name == "nt", reason="the stand-in gh is a shell script")


def _stand_in_gh(directory: Path, marker: Path) -> Path:
    directory.mkdir()
    gh = directory / "gh"
    gh.write_text(f"#!/bin/sh\ntouch '{marker}'\necho stand-in-token\n", encoding="utf-8")
    gh.chmod(0o755)
    return gh


def test_a_unit_test_runs_without_github_tokens_and_with_an_empty_gh_config() -> None:
    present = [name for name in gh_cli_guard.TOKEN_VARIABLES if name in os.environ]
    config = Path(os.environ["GH_CONFIG_DIR"])

    assert present == []
    assert config.is_dir()
    assert list(config.iterdir()) == []


@posix_only
def test_a_host_gh_is_refused_by_path_and_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "ran"
    gh = _stand_in_gh(tmp_path / "bin", marker)
    real = gh_cli_guard.real_gh_executables(str(gh.parent))

    with gh_cli_guard.host_gh_refused(monkeypatch, real, tmp_path / "config") as attempts:
        with pytest.raises(FileNotFoundError):
            subprocess.run([str(gh), "auth", "token"], capture_output=True, check=False)
        with pytest.raises(FileNotFoundError):
            subprocess.run(
                ["gh", "auth", "token"],
                capture_output=True,
                check=False,
                env={"PATH": str(gh.parent)},
            )

    assert len(attempts) == 2
    assert not marker.exists()


@posix_only
def test_a_stand_in_gh_the_test_owns_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "ran"
    gh = _stand_in_gh(tmp_path / "bin", marker)

    with gh_cli_guard.host_gh_refused(monkeypatch, frozenset(), tmp_path / "config") as attempts:
        result = subprocess.run([str(gh), "auth", "token"], capture_output=True, text=True)
        other = subprocess.run(
            [sys.executable, "-c", "print('ok')"], capture_output=True, text=True
        )

    assert result.returncode == 0 and result.stdout.strip() == "stand-in-token"
    assert other.stdout.strip() == "ok"
    assert attempts == []
    assert marker.exists()
