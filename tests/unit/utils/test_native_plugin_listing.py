"""The materialized manifest copy is found in a plugin listing on every platform (#7186)."""

from __future__ import annotations

from pathlib import PureWindowsPath

import pytest

from apm_cli.utils.content_hash import _materialized_copy_listed

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-claude-native-plugin-registration")]


def test_a_windows_listing_still_finds_the_materialized_manifest_copy() -> None:
    """On Windows the plugin listing holds WindowsPath values, which never equal a
    PurePosixPath; the materialized manifest copy is found by its POSIX spelling."""
    listed = [PureWindowsPath("plugin.json"), PureWindowsPath(".claude-plugin", "plugin.json")]

    assert _materialized_copy_listed(listed)
    assert not _materialized_copy_listed(listed[:1])
