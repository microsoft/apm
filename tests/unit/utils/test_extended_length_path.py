"""Windows copies from the git cache past MAX_PATH (#7056).

``extended_length_path`` is the one transform both the cache-to-staging copy
(``robust_copy_entry``) and the checkout verifier use; a copy that still fails at
a long path names the fix instead of a raw ``shutil.Error`` tuple list.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from apm_cli.utils.file_ops import _longest_path, long_path_copy_message, robust_copy_entry
from apm_cli.utils.paths import extended_length_path

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-package-content-hash")]


@pytest.mark.parametrize(
    ("path", "extended"),
    [
        pytest.param("C:\\a\\b\\..\\c.md", "\\\\?\\C:\\a\\c.md", id="drive"),
        pytest.param("\\\\srv\\share\\x\\y.md", "\\\\?\\UNC\\srv\\share\\x\\y.md", id="unc"),
        pytest.param("\\\\?\\C:\\a\\c.md", "\\\\?\\C:\\a\\c.md", id="already-extended"),
        pytest.param("\\\\.\\pipe\\x", "\\\\.\\pipe\\x", id="device"),
    ],
)
def test_extended_length_path_prefixes_drive_and_unc_paths_once(path: str, extended: str) -> None:
    once = extended_length_path(path, windows=True)

    assert once == extended
    assert extended_length_path(once, windows=True) == once


def test_extended_length_path_leaves_a_posix_path_alone() -> None:
    assert extended_length_path("/tmp/a/b.md", windows=False) == "/tmp/a/b.md"


def test_a_copy_failing_past_max_path_names_the_fix() -> None:
    """The issue's failure: shutil.Error with one (src, dst, why) tuple per file."""
    source = "C:\\apm-repro\\cache-000000000000000000000\\" + "x" * 230 + "\\a.md"
    failure = shutil.Error([(source, "C:\\p\\a.md", "[WinError 3] path not found")])

    longest = _longest_path(failure)
    message = long_path_copy_message(longest)

    assert longest == len(source)
    assert f"a path of {len(source)} characters exceeds the Windows MAX_PATH limit" in message
    assert "LongPathsEnabled" in message and "APM_CACHE_DIR" in message


@pytest.mark.skipif(sys.platform != "win32", reason="Windows MAX_PATH")
def test_a_cache_tree_past_max_path_copies_on_windows(tmp_path: Path) -> None:
    deep = tmp_path / "cache" / ("d" * 120) / ("e" * 120)
    os.makedirs(extended_length_path(deep))
    leaf = Path(extended_length_path(deep / "asset.md"))
    leaf.write_text("body\n", encoding="utf-8")
    target = tmp_path / "staging" / "cache"

    robust_copy_entry(tmp_path / "cache", target)

    copied = Path(extended_length_path(target / ("d" * 120) / ("e" * 120) / "asset.md"))
    assert copied.read_text(encoding="utf-8") == "body\n"


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows MAX_PATH wiring")
def test_a_windows_copy_failing_past_max_path_raises_the_actionable_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wiring (#7056, H1c): robust_copy_entry itself turns the issue's shutil.Error
    at a 270-character path into ENAMETOOLONG naming the fix. The failure is injected
    at the stdlib copy boundary, never in the owner; runs in the long-paths-off job."""
    import errno

    source = tmp_path / "a.md"
    source.write_text("body\n", encoding="utf-8")
    long_source = "C:\\apm-repro\\" + "c" * 256 + "\\a.md"

    def copy2(src, dst, *, follow_symlinks: bool = True):
        raise shutil.Error([(long_source, str(dst), "[WinError 3] path not found")])

    monkeypatch.setenv("APM_NO_REFLINK", "1")
    monkeypatch.setattr("shutil.copy2", copy2)
    with pytest.raises(OSError) as raised:
        robust_copy_entry(source, tmp_path / "copy.md")

    message = str(raised.value)
    assert raised.value.errno == errno.ENAMETOOLONG, message
    assert f"a path of {len(long_source)} characters" in message
    for fix in ("MAX_PATH", "LongPathsEnabled", "APM_CACHE_DIR"):
        assert fix in message, message
