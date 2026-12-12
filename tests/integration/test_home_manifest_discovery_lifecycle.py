"""A folder under $HOME never adopts a stray ~/apm.yml as its project (#5448).

RT-5 found subdirectory discovery (#4576) walking up to a home-directory
apm.yml, editing it and deploying into ~/.claude, a user-scope directory.
Each cell drives the installed CLI with HOME pointed at a temp home.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import load_yaml

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-install-command-scope-selection", "P-INV-I2"),
]

# APM's own per-user state (APM home, deployment lock, deploy cache), not project data.
_APM_STATE = (".apm/", ".apm-local/", ".cache/", "Library/Caches/apm/")
_HOME_MANIFEST = "name: home\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n"


def _home(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    home = tmp_path / "home"
    package = home / "src" / "pkgs" / "a"
    skill = package / ".apm" / "skills" / "a-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    (package / "apm.yml").write_text("name: a\nversion: 1.0.0\n", encoding="utf-8")
    skill.write_text("---\nname: a-skill\ndescription: a\n---\n# a\n", encoding="utf-8")
    (home / "apm.yml").write_text(_HOME_MANIFEST, encoding="utf-8")
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"APM_HOME", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME"}
    }
    env.update({"HOME": str(home), "USERPROFILE": str(home), "NO_COLOR": "1"})
    return home, env


def _tree(root: Path, *, skip: tuple[str, ...] = ()) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.relative_to(root).as_posix().startswith(skip)
    }


def _apm(binary: Path, cwd: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(binary), *args, "--no-policy"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_package_install_in_a_new_folder_stays_in_that_folder(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    home, env = _home(tmp_path)
    project = home / "work" / "newproj"
    (project / ".claude").mkdir(parents=True)
    before = _tree(home, skip=("work/", *_APM_STATE))

    result = _apm(apm_binary_path, project, env, "install", "../../src/pkgs/a")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "../../src/pkgs/a" in str(load_yaml(project / "apm.yml")["dependencies"]["apm"])
    assert (project / ".claude" / "skills" / "a-skill" / "SKILL.md").is_file()
    assert _tree(home, skip=("work/", *_APM_STATE)) == before
    assert not (home / ".claude").exists()


def test_a_bare_install_in_an_empty_folder_writes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    home, env = _home(tmp_path)
    fresh = home / "work" / "fresh"
    fresh.mkdir(parents=True)
    before = _tree(home, skip=_APM_STATE)

    result = _apm(apm_binary_path, fresh, env, "install")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "No apm.yml found" in result.stdout + result.stderr
    assert _tree(home, skip=_APM_STATE) == before
    assert not (home / ".claude").exists()


def test_a_project_install_after_a_user_install_never_writes_the_home_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    home, env = _home(tmp_path)
    package = home / "src" / "pkgs" / "a"
    user = _apm(apm_binary_path, home, env, "install", "-g", str(package))
    assert user.returncode == 0, user.stdout + user.stderr
    project = home / "work" / "proj"
    (project / ".claude").mkdir(parents=True)

    result = _apm(apm_binary_path, project, env, "install", "../../src/pkgs/a")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (home / "apm.lock.yaml").exists()
    assert (home / "apm.yml").read_text(encoding="utf-8") == _HOME_MANIFEST
    assert (project / "apm.lock.yaml").is_file()


# -- #5448 superseding scope: `apm update` and `apm lock` share the home stop --

_STRAY_MANIFEST = (
    "name: stray\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - ./src/pkgs/a\n"
)


def _run(binary: Path, cwd: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(binary), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )


@pytest.mark.parametrize("where", ["home", "above-home"])
@pytest.mark.parametrize(
    "command",
    [
        ("update", "--yes"),
        ("update", "--dry-run"),
        ("lock",),
        ("lock", "export", "--format", "cyclonedx"),
    ],
    ids=" ".join,
)
def test_update_and_lock_in_an_empty_folder_refuse_a_stray_manifest_and_write_nothing(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...], where: str
) -> None:
    """From an empty folder under $HOME, an apm.yml at or above $HOME is never the
    project: rc 1, install's "No apm.yml found", a remedy naming init and -g, no
    self-update forward, and nothing written under $HOME, above it or in the folder."""
    home, env = _home(tmp_path)
    stray_root = home if where == "home" else tmp_path
    stray = stray_root / "apm.yml"
    stray.write_text(_STRAY_MANIFEST, encoding="utf-8")
    if where == "above-home":
        (home / "apm.yml").unlink()
        (tmp_path / "src").symlink_to(home / "src", target_is_directory=True)
    fresh = home / "work" / "fresh"
    fresh.mkdir(parents=True)
    before = _tree(tmp_path, skip=tuple(f"home/{prefix}" for prefix in _APM_STATE))

    result = _run(apm_binary_path, fresh, env, *command)

    out = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, out
    assert (
        "No apm.yml found in this directory or any parent directory below your home directory"
        in out
    ), out
    assert f"Not using {stray}" in out or f"Not using {stray.resolve()}" in out, out
    assert "'apm init --yes'" in out and "'apm install -g <org/repo>'" in out, out
    assert "self-update" not in out and "Downloading" not in out, out
    assert _tree(tmp_path, skip=tuple(f"home/{prefix}" for prefix in _APM_STATE)) == before
    assert list(fresh.iterdir()) == []
    assert not (home / ".claude").exists()


@pytest.mark.parametrize("command", [("update", "--yes"), ("lock",)], ids=" ".join)
def test_update_and_lock_run_from_home_itself_still_use_the_home_manifest(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...]
) -> None:
    """$HOME is a project root when it is the working directory."""
    home, env = _home(tmp_path)
    (home / "apm.yml").write_text(_STRAY_MANIFEST, encoding="utf-8")

    result = _run(apm_binary_path, home, env, *command)

    assert result.returncode == 0, result.stdout + result.stderr
    lock = load_yaml(home / "apm.lock.yaml")
    assert [row.get("local_path") or row.get("repo_url") for row in lock["dependencies"]] == [
        "./src/pkgs/a"
    ]


@pytest.mark.parametrize("command", [("update", "--yes"), ("lock",)], ids=" ".join)
def test_update_and_lock_from_a_project_subfolder_under_home_use_that_project(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...]
) -> None:
    """A project with its own apm.yml under $HOME is found from its subfolder; the
    stray ~/apm.yml and $HOME stay untouched."""
    home, env = _home(tmp_path)
    (home / "apm.yml").write_text(_STRAY_MANIFEST, encoding="utf-8")
    project = home / "work" / "proj"
    (project / "src").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - ../../src/pkgs/a\n",
        encoding="utf-8",
    )
    before = _tree(home, skip=("work/", *_APM_STATE))

    result = _run(apm_binary_path, project / "src", env, *command)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (project / "apm.lock.yaml").is_file()
    assert not (home / "apm.lock.yaml").exists()
    assert _tree(home, skip=("work/", *_APM_STATE)) == before


def test_the_printed_remedies_each_work(tmp_path: Path, apm_binary_path: Path) -> None:
    """Every remedy the refusal prints reaches its outcome: 'apm init --yes' here, then
    lock converges in that folder; 'apm install -g <org/repo>' creates the user
    manifest; the stray ~/apm.yml stays untouched."""
    home, env = _home(tmp_path)
    (home / "apm.yml").write_text(_STRAY_MANIFEST, encoding="utf-8")
    fresh = home / "work" / "fresh"
    fresh.mkdir(parents=True)
    before = _tree(home, skip=("work/", *_APM_STATE))
    refused = _run(apm_binary_path, fresh, env, "lock")
    assert refused.returncode == 1, refused.stdout + refused.stderr

    init = _run(apm_binary_path, fresh, env, "init", "--yes")
    locked = _run(apm_binary_path, fresh, env, "lock")
    lock_bytes = (fresh / "apm.lock.yaml").read_bytes()
    again = _run(apm_binary_path, fresh, env, "lock")

    assert init.returncode == 0, init.stdout + init.stderr
    assert locked.returncode == 0, locked.stdout + locked.stderr
    assert again.returncode == 0, again.stdout + again.stderr
    assert (fresh / "apm.lock.yaml").read_bytes() == lock_bytes
    assert "Not using" not in locked.stdout + locked.stderr
    assert _tree(home, skip=("work/", *_APM_STATE)) == before

    user = _run(apm_binary_path, fresh, env, "install", "-g", str(home / "src" / "pkgs" / "a"))

    assert user.returncode == 0, user.stdout + user.stderr
    assert "a" in str(load_yaml(home / ".apm" / "apm.yml")["dependencies"]["apm"])
    assert not (home / "apm.lock.yaml").exists()
    assert (home / "apm.yml").read_text(encoding="utf-8") == _STRAY_MANIFEST
