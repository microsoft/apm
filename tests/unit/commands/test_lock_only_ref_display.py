"""A lock-only resolved ref shaped like an access value prints masked (#5950).

``apm view`` ("Ref:") and ``apm deps why --json`` ("version") print the ref
recorded in the lockfile. A ``key=value`` ref whose value is a credential
prints as ``key=********``; the lockfile keeps the exact ref. Branch, tag
and commit refs print as written, and a package version still wins.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-credential-value-rendering")]

_SECRET = "S3CRETVALUE0123"
_COMMIT = "c" * 40


def _project(root: Path, *rows: dict[str, str]) -> None:
    # Written as text, as a lockfile from any earlier install would be.
    (root / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    lines = []
    for row in rows:
        lines.append(f"- repo_url: {row['repo_url']}")
        lines.extend(f"  {key}: '{value}'" for key, value in row.items() if key != "repo_url")
        lines.append("  depth: 1")
    (root / "apm.lock.yaml").write_text(
        "lockfile_version: '2'\ndependencies:\n" + "\n".join(lines) + "\ndeployments: []\n",
        encoding="utf-8",
    )


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    for variable in ("HOME", "USERPROFILE", "APM_HOME"):
        monkeypatch.setenv(variable, str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    root = tmp_path / "proj"
    root.mkdir()
    monkeypatch.chdir(root)
    return root


def _why(package: str):
    return CliRunner().invoke(cli, ["deps", "why", package, "--json"])


def test_view_and_why_mask_a_lock_only_access_shaped_ref(project: Path):
    _project(
        project,
        {"repo_url": "acme/kit", "resolved_commit": _COMMIT, "resolved_ref": f"token={_SECRET}"},
    )
    package = project / "apm_modules" / "acme" / "kit"
    package.mkdir(parents=True)
    (package / "apm.yml").write_text("name: kit\nversion: 1.0.0\n", encoding="utf-8")

    with patch.dict(sys.modules, {"rich.console": None, "rich.panel": None}):
        view = CliRunner().invoke(cli, ["view", "acme/kit"])
    assert view.exit_code == 0, view.output
    assert "Ref: token=********" in view.output
    assert _SECRET not in view.output

    why = _why("acme/kit")
    assert why.exit_code == 0, why.output
    assert json.loads(why.output)["package"]["version"] == "token=********"
    assert f"token={_SECRET}" in (project / "apm.lock.yaml").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("row", "shown"),
    [
        ({"version": "1.2.0", "resolved_ref": f"token={_SECRET}"}, "1.2.0"),
        ({"resolved_commit": _COMMIT}, _COMMIT),
        ({"resolved_commit": _COMMIT, "resolved_ref": "v1.2.0"}, "v1.2.0"),
        ({"resolved_commit": _COMMIT, "resolved_ref": "main"}, "main"),
        ({"resolved_commit": _COMMIT, "resolved_ref": "release=2"}, "release=2"),
    ],
)
def test_why_version_wins_and_ordinary_refs_print_as_written(project: Path, row, shown):
    _project(project, {"repo_url": "acme/kit", **row})
    why = _why("acme/kit")
    assert why.exit_code == 0, why.output
    assert json.loads(why.output)["package"]["version"] == shown
