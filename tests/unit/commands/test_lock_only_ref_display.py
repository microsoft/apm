"""A lock-only resolved ref shaped like an access value prints masked (#5950).

``apm view`` ("Ref:") and ``apm deps why --json`` ("version") print the ref
recorded in the lockfile. A ``key=value`` ref whose value is a credential
prints as ``key=********``; the lockfile keeps the exact ref. Branch, tag
and commit refs print as written, and a package version still wins.
"""

from __future__ import annotations

import json
from pathlib import Path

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

    view = CliRunner().invoke(cli, ["view", "acme/kit"])
    assert view.exit_code == 0, view.output
    assert "Ref: token=********" in " ".join(view.output.split())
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


def test_outdated_current_column_masks_a_lock_only_access_shaped_ref(project: Path):
    from unittest.mock import patch

    from apm_cli.marketplace.models import MarketplaceManifest, MarketplacePlugin, MarketplaceSource

    _project(
        project,
        {
            "repo_url": "acme/kit",
            "resolved_commit": _COMMIT,
            "resolved_ref": "token=S3CRET9876",
            "discovered_via": "tools",
            "marketplace_plugin_name": "kit",
        },
    )
    plugin = MarketplacePlugin(
        name="kit", source={"type": "github", "repo": "acme/kit", "ref": "v2.0.0"}, version="2.0.0"
    )
    with (
        patch(
            "apm_cli.marketplace.registry.get_marketplace_by_name",
            return_value=MarketplaceSource(name="tools", owner="acme", repo="marketplace"),
        ),
        patch(
            "apm_cli.marketplace.client.fetch_or_cache",
            return_value=MarketplaceManifest(name="tools", plugins=(plugin,)),
        ),
    ):
        result = CliRunner().invoke(cli, ["outdated"])
    assert "S3CRET" not in result.output
    assert "kit@tools" in " ".join(result.output.split())


def test_export_patch_names_and_headers_mask_a_lock_only_access_shaped_ref(
    project: Path, tmp_path: Path, monkeypatch
):
    deployed = ".github/instructions/std.instructions.md"
    source_rel = ".apm/instructions/std.instructions.md"
    (project / "apm.yml").write_text("name: proj\nversion: 1.0.0\ntarget: copilot\n")
    (project / "apm.lock.yaml").write_text(
        "lockfile_version: '2'\ndependencies:\n- repo_url: acme/kit\n"
        f"  resolved_commit: '{_COMMIT}'\n  resolved_ref: 'token={_SECRET}'\n"
        f"  deployed_files:\n  - {deployed}\ndeployments: []\n",
        encoding="utf-8",
    )
    original, edited = b"# Std\n\nrule one\n", b"# Std\n\nrule one\nrule two\n"
    scratch, source = tmp_path / "scratch", tmp_path / "pkg-src"
    for root, rel, content in (
        (scratch, deployed, original),
        (source, source_rel, original),
        (project, deployed, edited),
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(content)
    monkeypatch.setattr("apm_cli.install.drift.run_replay", lambda *a, **k: scratch)
    monkeypatch.setattr("apm_cli.install.drift._materialize_install_path", lambda *a, **k: source)

    result = CliRunner().invoke(cli, ["export-patch", "-o", "patches"])

    assert result.exit_code == 0, result.output
    assert _SECRET not in result.output
    patches = sorted((project / "patches").iterdir())
    assert [path.name for path in patches] == ["acme__kit@token.patch"]
    body = patches[0].read_text(encoding="utf-8")
    assert _SECRET not in body
    assert f"# base: commit {_COMMIT} (token=********)" in body


def test_outdated_git_current_column_masks_a_lock_only_access_shaped_ref(project: Path):
    from unittest.mock import patch

    _project(
        project,
        {"repo_url": "acme/kit", "resolved_commit": _COMMIT, "resolved_ref": f"token={_SECRET}"},
    )
    downloader = "apm_cli.deps.github_downloader.GitHubPackageDownloader"
    with (
        patch(f"{downloader}.list_remote_refs", side_effect=RuntimeError("offline")),
        patch(f"{downloader}.list_remote_tag_refs", side_effect=RuntimeError("offline")),
    ):
        result = CliRunner().invoke(cli, ["outdated"])
    assert _SECRET[:6] not in result.output
    assert "acme/kit" in result.output


def test_find_source_masks_a_lock_only_access_shaped_ref(project: Path):
    deployed = ".github/instructions/std.instructions.md"
    (project / "apm.yml").write_text("name: proj\nversion: 1.0.0\n", encoding="utf-8")
    (project / "apm.lock.yaml").write_text(
        "lockfile_version: '2'\ndependencies:\n- repo_url: acme/kit\n"
        f"  resolved_commit: '{_COMMIT}'\n  resolved_ref: 'token={_SECRET}'\n  depth: 1\n"
        f"  deployed_files:\n  - {deployed}\ndeployments: []\n",
        encoding="utf-8",
    )
    (project / deployed).parent.mkdir(parents=True)
    (project / deployed).write_text("# Std\n", encoding="utf-8")

    result = CliRunner().invoke(cli, ["find", deployed, "--source"])

    assert result.exit_code == 0, result.output
    assert _SECRET not in result.output
    assert "acme/kit@token=********" in result.output


@pytest.mark.parametrize("argv", [["deps", "tree"], ["deps", "why", "acme/kit"]])
def test_version_less_dependency_labels_mask_a_lock_only_access_shaped_ref(project: Path, argv):
    _project(project, {"repo_url": "acme/kit", "resolved_ref": f"token={_SECRET}"})

    result = CliRunner().invoke(cli, argv)

    assert _SECRET not in result.output
    assert "token=********" in result.output


def test_deps_update_list_masks_a_lock_only_access_shaped_ref(project: Path, monkeypatch):
    from types import SimpleNamespace

    (project / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ndependencies:\n  apm:\n  - acme/kit\n", encoding="utf-8"
    )
    _project(project, {"repo_url": "acme/kit", "resolved_commit": "a" * 40})
    (project / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ndependencies:\n  apm:\n  - acme/kit\n", encoding="utf-8"
    )

    def _update(*args, **kwargs):
        _project(
            project,
            {
                "repo_url": "acme/kit",
                "resolved_commit": "b" * 40,
                "resolved_ref": f"token={_SECRET}",
            },
        )
        (project / "apm.yml").write_text(
            "name: proj\nversion: 1.0.0\ndependencies:\n  apm:\n  - acme/kit\n", encoding="utf-8"
        )
        return SimpleNamespace(diagnostics=None)

    monkeypatch.setattr("apm_cli.commands.install._install_apm_dependencies", _update)

    result = CliRunner().invoke(cli, ["deps", "update"])

    assert _SECRET not in result.output
    assert "acme/kit (token=********): aaaaaaaa -> bbbbbbbb" in result.output


def test_install_dry_run_verbose_masks_a_lock_only_access_shaped_ref(project: Path):
    _project(project, {"repo_url": "acme/kit", "resolved_ref": f"token={_SECRET}"})
    (project / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ndependencies:\n  apm:\n  - acme/kit\n", encoding="utf-8"
    )

    result = CliRunner().invoke(cli, ["install", "--dry-run", "--verbose"])

    assert _SECRET not in result.output
    assert "pinned to token=********" in result.output


def test_install_progress_line_masks_an_access_shaped_ref(capsys):
    """The per-package line every install prints (A2: core/command_logger.py:683)."""
    from apm_cli.core.command_logger import InstallLogger

    InstallLogger().download_complete("o/r", ref=f"token={_SECRET}", sha="71b9c40e")
    InstallLogger().download_complete("o/r", ref="main", sha="71b9c40e")

    out = capsys.readouterr().out
    assert _SECRET not in out
    assert "o/r #token=******** @71b9c40e" in " ".join(out.split())
    assert "o/r #main @71b9c40e" in " ".join(out.split())
