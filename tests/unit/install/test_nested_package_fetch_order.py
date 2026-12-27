"""A parallel fetch places a nested package after the package that holds it (#7330)."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.phases import download
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-package-content-hash")]


def _download_ctx(modules: Path, refs: list, downloader: object) -> SimpleNamespace:
    return SimpleNamespace(
        deps_to_install=refs,
        existing_lockfile=None,
        update_refs=False,
        parallel_downloads=4,
        apm_modules_dir=modules,
        downloader=downloader,
        callback_downloaded={},
        callback_failures=set(),
        content_hash_verified_deps=set(),
        tui=None,
    )


def test_a_nested_package_is_fetched_after_the_package_that_holds_it(tmp_path: Path) -> None:
    """The outer fetch replaces its folder; it must never finish after the nested one."""
    modules = tmp_path / "apm_modules"
    parent = DependencyReference.parse("acme/repo")
    child = DependencyReference.parse("acme/repo/plugins/sub")
    child_done = threading.Event()
    finished: list[str] = []

    class Downloader:
        def download_package(self, ref, path: Path, **_progress: object) -> object:
            if ref.is_virtual:
                path.mkdir(parents=True, exist_ok=True)
                (path / "plugin.json").write_text("{}\n", encoding="utf-8")
                child_done.set()
            else:
                # Concurrent with the child, this fetch would finish last.
                child_done.wait(timeout=1.0)
                shutil.rmtree(path, ignore_errors=True)
                path.mkdir(parents=True)
                (path / "apm.yml").write_text("name: repo\nversion: 1.0.0\n", encoding="utf-8")
            finished.append(ref.get_unique_key())
            return SimpleNamespace()

    ctx = _download_ctx(modules, [child, parent], Downloader())
    download.run(ctx)

    assert finished == [parent.get_unique_key(), child.get_unique_key()]
    assert (modules / "acme/repo/plugins/sub/plugin.json").is_file()
    assert ctx.pre_downloaded_keys == set(finished)


def test_a_failed_outer_fetch_leaves_its_nested_package_to_the_ordered_retry(
    tmp_path: Path,
) -> None:
    """After a wave with a failed fetch no later wave starts: the nested package is not
    cached ahead of an outer fetch the sequential loop will run again over it."""
    modules = tmp_path / "apm_modules"
    parent = DependencyReference.parse("acme/repo")
    child = DependencyReference.parse("acme/repo/plugins/sub")
    fetched: list[str] = []

    class Downloader:
        def download_package(self, ref, path: Path, **_progress: object) -> object:
            if not ref.is_virtual:
                raise RuntimeError("transient fetch failure")
            path.mkdir(parents=True, exist_ok=True)
            (path / "plugin.json").write_text("{}\\n", encoding="utf-8")
            fetched.append(ref.get_unique_key())
            return SimpleNamespace()

    ctx = _download_ctx(modules, [child, parent], Downloader())
    download.run(ctx)

    assert fetched == []
    assert ctx.pre_downloaded_keys == set()
    assert not (modules / "acme/repo/plugins/sub/plugin.json").exists()
