"""The lifecycle lock judges link components below the APM home folder (#7284)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.install.locking import LifecycleBusyError, lifecycle_lock

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-links.scope_policy")]


def _alias(tmp_path: Path, layout: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point APM home at a real folder through *layout*; return the real folder."""
    real = tmp_path / "dotfiles" / "apm"
    real.mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    if layout == "home-link":
        (home / ".apm").symlink_to(real)
        monkeypatch.delenv("APM_HOME", raising=False)
    elif layout == "home-relative-link":
        os.symlink(os.path.join("..", "dotfiles", "apm"), home / ".apm")
        monkeypatch.delenv("APM_HOME", raising=False)
    else:
        (tmp_path / "apm-link").symlink_to(real)
        monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-link"))
    return real


@pytest.mark.parametrize("layout", ["home-link", "home-relative-link", "apm-home-link"])
def test_a_linked_apm_home_folder_takes_the_lock_through_the_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    real = _alias(tmp_path, layout, monkeypatch)

    with lifecycle_lock():
        assert (real / ".apm-lifecycle.lock").is_file()


def test_a_linked_lock_file_below_the_apm_home_folder_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _alias(tmp_path, "apm-home-link", monkeypatch)
    referent = tmp_path / "elsewhere.txt"
    referent.write_bytes(b"not a lock\n")
    (real / ".apm-lifecycle.lock").symlink_to(referent)

    with pytest.raises(LifecycleBusyError, match="Refusing symlinked lifecycle lock path"):
        lifecycle_lock()
    assert referent.read_bytes() == b"not a lock\n"
    assert (real / ".apm-lifecycle.lock").is_symlink()


def test_the_apm_home_manifest_is_not_a_package_a_link_resolves_into(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7284: a -g link into a dotfiles APM home does not name its user manifest a package."""
    from apm_cli.utils.path_security import package_source_reached

    real = _alias(tmp_path, "home-link", monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (real / "apm.yml").write_text("name: user\n", encoding="utf-8")
    package = tmp_path / "home" / "pkg"
    (package / "sub").mkdir(parents=True)
    (package / "apm.yml").write_text("name: pkg\n", encoding="utf-8")

    assert package_source_reached(str(tmp_path / "home" / ".apm")) is None
    assert package_source_reached(str(package / "sub")) == (package / "apm.yml").resolve()
