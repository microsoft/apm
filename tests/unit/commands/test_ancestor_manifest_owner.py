"""``apm lock`` never adopts another user's ancestor apm.yml.

The shared ``discover_project_manifest`` walk (git's ``safe.directory`` class) skips an
ancestor manifest the effective user does not own: ``/tmp/work`` must not
lock against another user's planted ``/tmp/apm.yml`` (``apm update`` shares
the same walk).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-install-command-scope-selection"),
]


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX ownership")
def test_lock_never_adopts_an_ancestor_apm_yml_another_user_owns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = tmp_path / "shared"
    work = shared / "work"
    work.mkdir(parents=True)
    planted = shared / "apm.yml"
    planted.write_text("name: planted\nversion: 0.0.1\n", encoding="utf-8")
    owner = planted.stat().st_uid
    monkeypatch.setattr(os, "geteuid", lambda: owner + 1)
    monkeypatch.chdir(work)

    result = CliRunner().invoke(cli, ["lock"])

    output = " ".join(result.output.split())
    assert result.exit_code == 1, output
    assert f"Skipping {planted}: owned by uid {owner}" in output, output
    assert "No apm.yml found" in output, output
    assert sorted(path.name for path in shared.iterdir()) == ["apm.yml", "work"]


# -- restored from #4576's test_project_root_discovery.py (owner cells) --


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX ownership")
def test_an_ancestor_apm_yml_another_user_owns_is_skipped_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """/tmp/work never adopts another user's /tmp/apm.yml (git's safe.directory class)."""
    from apm_cli.commands._helpers import discover_project_manifest

    shared = tmp_path / "shared"
    work = shared / "work" / "src"
    work.mkdir(parents=True)
    planted = shared / "apm.yml"
    planted.write_text("name: planted\nversion: 0.0.1\n", encoding="utf-8")
    monkeypatch.setattr(os, "geteuid", lambda: planted.stat().st_uid + 1)

    assert discover_project_manifest(work)[0] is None
    out = " ".join(capsys.readouterr().out.split())
    assert str(planted) in out, out
    assert f"owned by uid {planted.stat().st_uid}" in out, out


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX ownership")
def test_an_ancestor_apm_yml_the_user_owns_is_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from apm_cli.commands._helpers import discover_project_manifest

    work = tmp_path / "project" / "src"
    work.mkdir(parents=True)
    manifest = tmp_path / "project" / "apm.yml"
    manifest.write_text("name: mine\nversion: 0.0.1\n", encoding="utf-8")

    assert discover_project_manifest(work)[0] == manifest.resolve()
    assert "Skipping" not in capsys.readouterr().out


# -- only a regular file (or a link to one) is a manifest --


@pytest.mark.parametrize("shape", ["directory", "dangling-link"])
def test_an_apm_yml_that_is_not_a_regular_file_is_passed_over(
    tmp_path: Path, shape: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from apm_cli.commands._helpers import discover_project_manifest

    manifest = tmp_path / "apm.yml"
    manifest.write_text("name: mine\nversion: 0.0.1\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    if shape == "directory":
        (work / "apm.yml").mkdir()
    else:
        try:
            (work / "apm.yml").symlink_to(work / "missing.yml")
        except OSError:
            pytest.skip("symlinks unavailable")

    assert discover_project_manifest(work)[0] == manifest.resolve()
    assert "Skipping" not in capsys.readouterr().out


# -- #5448: discovery never adopts $HOME, or anything above it, from below it --


def _home_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home_spelling: str = "real"):
    home = tmp_path / "home"
    work = home / "work" / "fresh"
    work.mkdir(parents=True)
    spelled = home
    if home_spelling == "link":
        spelled = tmp_path / "home-link"
        try:
            spelled.symlink_to(home, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable")
    elif home_spelling == "trailing":
        spelled = Path(f"{home}{os.sep}")
    monkeypatch.setenv("HOME", str(spelled))
    monkeypatch.setenv("USERPROFILE", str(spelled))
    return home, work


@pytest.mark.parametrize("home_spelling", ["real", "link", "trailing"])
@pytest.mark.parametrize("where", ["home", "above-home"])
def test_discovery_stops_at_home_and_names_the_manifest_it_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    where: str,
    home_spelling: str,
) -> None:
    from apm_cli.commands._helpers import discover_project_manifest

    home, work = _home_world(tmp_path, monkeypatch, home_spelling)
    stray = (home if where == "home" else tmp_path) / "apm.yml"
    stray.write_text("name: stray\nversion: 0.0.1\n", encoding="utf-8")

    assert discover_project_manifest(work) == (None, stray.resolve())
    assert discover_project_manifest(work)[0] is None
    out = " ".join(capsys.readouterr().out.split())
    assert f"Not using {stray.resolve()}" in out, out
    assert "work from that directory" in out, out


def test_no_manifest_anywhere_refuses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``(None, None)``: ``apm update`` keeps its self-update forward for this case."""
    from apm_cli.commands._helpers import discover_project_manifest

    above = [d / "apm.yml" for d in tmp_path.resolve().parents if (d / "apm.yml").exists()]
    if above:
        pytest.skip(f"an apm.yml above the test root ({above[0]}) is correctly refused")
    _home, work = _home_world(tmp_path, monkeypatch)

    assert discover_project_manifest(work) == (None, None)
    assert "Not using" not in capsys.readouterr().out


def test_home_is_the_project_when_it_is_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from apm_cli.commands._helpers import discover_project_manifest

    home, _work = _home_world(tmp_path, monkeypatch)
    manifest = home / "apm.yml"
    manifest.write_text("name: home\nversion: 0.0.1\n", encoding="utf-8")

    assert discover_project_manifest(home) == (manifest.resolve(), None)
    assert "Not using" not in capsys.readouterr().out


def test_a_project_below_home_is_found_before_the_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from apm_cli.commands._helpers import discover_project_manifest

    home, work = _home_world(tmp_path, monkeypatch)
    (home / "apm.yml").write_text("name: stray\nversion: 0.0.1\n", encoding="utf-8")
    manifest = work.parent / "apm.yml"
    manifest.write_text("name: proj\nversion: 0.0.1\n", encoding="utf-8")

    assert discover_project_manifest(work) == (manifest.resolve(), None)
    assert "Not using" not in capsys.readouterr().out


def _without_inodes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every directory reports inode 0, as on SMB, FAT and some FUSE mounts."""
    real = Path.stat

    def stat(self, *args, **kwargs):
        info = real(self, *args, **kwargs)
        return os.stat_result((info.st_mode, 0, *tuple(info)[2:]))

    monkeypatch.setattr(Path, "stat", stat)


def test_without_inodes_the_stop_matches_home_by_real_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from apm_cli.commands._helpers import discover_project_manifest

    home, work = _home_world(tmp_path, monkeypatch)
    stray = home / "apm.yml"
    stray.write_text("name: stray\nversion: 0.0.1\n", encoding="utf-8")
    _without_inodes(monkeypatch)

    assert discover_project_manifest(work) == (None, stray.resolve())
    assert f"Not using {stray.resolve()}" in " ".join(capsys.readouterr().out.split())


def test_without_inodes_a_project_below_home_is_not_mistaken_for_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from apm_cli.commands._helpers import discover_project_manifest

    home, work = _home_world(tmp_path, monkeypatch)
    (home / "apm.yml").write_text("name: stray\nversion: 0.0.1\n", encoding="utf-8")
    manifest = work.parent / "apm.yml"
    manifest.write_text("name: proj\nversion: 0.0.1\n", encoding="utf-8")
    (work / "src").mkdir()
    _without_inodes(monkeypatch)

    assert discover_project_manifest(work / "src") == (manifest.resolve(), None)
    assert "Not using" not in capsys.readouterr().out


def test_a_home_spelled_in_another_case_still_stops_the_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """On a case-folding volume $HOME spelled in another case is the same directory:
    the stop matches it by identity, not by spelling."""
    from apm_cli.commands._helpers import discover_project_manifest

    home, work = _home_world(tmp_path, monkeypatch)
    respelled = home.with_name(home.name.upper())
    if not respelled.exists():
        pytest.skip("the test volume is case-sensitive")
    monkeypatch.setenv("HOME", str(respelled))
    monkeypatch.setenv("USERPROFILE", str(respelled))
    stray = home / "apm.yml"
    stray.write_text("name: stray\nversion: 0.0.1\n", encoding="utf-8")

    assert discover_project_manifest(work) == (None, stray.resolve())
    assert "Not using" in capsys.readouterr().out


def test_without_a_home_directory_a_nested_project_is_still_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No determinable home directory means no stop (v0.40.2), and discovery still works."""
    from apm_cli.commands._helpers import discover_project_manifest

    _home, work = _home_world(tmp_path, monkeypatch)
    manifest = work.parent / "apm.yml"
    manifest.write_text("name: proj\nversion: 0.0.1\n", encoding="utf-8")

    def no_home(*_args, **_kwargs):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", classmethod(no_home))

    assert discover_project_manifest(work) == (manifest.resolve(), None)
    assert "Not using" not in capsys.readouterr().out
