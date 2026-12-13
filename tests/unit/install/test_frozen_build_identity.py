"""A frozen binary's build identity binds its bundle's build manifest (#6069, AUD B1-B3).

The identity used to be the executable's stat alone, so a onedir upgrade that
replaced ``_internal/`` but kept the executable kept the old identity, and old
records would still prove the new build. The identity now binds the manifest
the build writes into the contents directory; without one there is no identity:
no record and no hit.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from apm_cli.install import local_plugin_image, verdict_record

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I2")]


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A onedir bundle: the executable next to its contents directory and manifest."""
    executable = tmp_path / "apm"
    executable.write_bytes(b"bootloader")
    contents = tmp_path / "_internal"
    contents.mkdir()
    (contents / verdict_record.FROZEN_MANIFEST).write_text('{"sha":"a"}', encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(sys, "_MEIPASS", str(contents), raising=False)
    verdict_record.reset_build_identity()
    local_plugin_image.reset_build_stamp()
    yield contents / verdict_record.FROZEN_MANIFEST
    verdict_record.reset_build_identity()
    local_plugin_image.reset_build_stamp()


def test_a_replaced_bundle_changes_the_identity_while_the_executable_stays(bundle) -> None:
    before = verdict_record._compute_build_identity()
    bundle.write_text('{"sha":"b"}', encoding="utf-8")  # another build's _internal/

    after = verdict_record._compute_build_identity()

    assert before.startswith(b"frozen|")
    assert after != before


def test_a_bundle_without_its_manifest_has_no_identity(bundle) -> None:
    bundle.unlink()

    with pytest.raises(OSError):
        verdict_record._compute_build_identity()
    first, second = local_plugin_image.stamp_identity(), local_plugin_image.stamp_identity()

    # The image stamp never matches: a local plugin image is rebuilt, never trusted.
    assert first.startswith(b"unidentified|")
    assert first != second


def test_the_frozen_and_the_source_identities_never_meet(bundle, monkeypatch) -> None:
    frozen = verdict_record._compute_build_identity()
    monkeypatch.setattr(sys, "frozen", False)

    source = verdict_record._compute_build_identity()

    assert frozen != source
    assert not source.startswith(b"frozen|")


@pytest.mark.skipif(os.name == "nt", reason="st_ctime is the creation time on Windows")
def test_a_changed_ctime_alone_changes_the_identity(bundle) -> None:
    executable = Path(sys.executable)
    before_stat = executable.stat()
    before = verdict_record._compute_build_identity()
    time.sleep(0.05)  # past a coarse kernel clock tick
    executable.chmod(0o700)
    os.utime(executable, ns=(before_stat.st_atime_ns, before_stat.st_mtime_ns))

    after_stat = executable.stat()
    after = verdict_record._compute_build_identity()

    assert (after_stat.st_size, after_stat.st_mtime_ns) == (
        before_stat.st_size,
        before_stat.st_mtime_ns,
    )
    assert after_stat.st_ctime_ns != before_stat.st_ctime_ns
    assert after != before


def test_a_bundle_with_an_empty_manifest_has_no_identity(bundle) -> None:
    """An empty manifest binds nothing about the bundle, so it is no identity either:
    no record and no hit (QL #6069 Gate B M4)."""
    bundle.write_bytes(b"")

    with pytest.raises(OSError):
        verdict_record._compute_build_identity()
    first, second = local_plugin_image.stamp_identity(), local_plugin_image.stamp_identity()

    assert first.startswith(b"unidentified|")
    assert first != second
