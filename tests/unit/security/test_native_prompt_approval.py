"""A prompted native plugin is approved only by its whole-plugin pin (#6802, #6825 review).

PROMISE: a "yes" to a native plugin that declares ``bin`` or LSP records an approval
only when its whole-plugin fingerprint was shown; with no usable pin the stored
approval is left unchanged, so no content-blind grant is ever written.
owner: security/executables.py _record_prompt_approval
"""

from __future__ import annotations

import pytest

from apm_cli.security.executables import (
    PLUGIN_GRANT_KEY,
    ExecutableDeclaration,
    _record_prompt_approval,
)
from apm_cli.security.trust import PinnedItem

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-executable-item-admission")]


def _native(tmp_path) -> ExecutableDeclaration:
    return ExecutableDeclaration(
        package_key="acme/plugin#1.0.0",
        package_name="acme/plugin",
        bin_count=1,
        install_path=str(tmp_path),
        native_plugin=True,
    )


def test_a_native_plugin_with_no_whole_plugin_pin_records_no_approval(tmp_path) -> None:
    """FY0Ie: the whole-plugin fingerprint could not be computed, so the prompt showed
    no usable pin; the approval map stays as it was instead of gaining ``bin: true``."""
    unpinned = PinnedItem(PLUGIN_GRANT_KEY, "acme/plugin", None, "", error="unreadable")
    result: dict = {"other/pkg": {"hooks": True}}

    _record_prompt_approval(result, _native(tmp_path), listed=[unpinned])

    assert result == {"other/pkg": {"hooks": True}}


def test_a_native_plugin_with_its_whole_plugin_pin_is_recorded_by_it(tmp_path) -> None:
    """FaJQD: a "yes" to the whole-plugin pin records that pin and nothing broader: no
    content-blind ``bin`` (or LSP, canvas) grant the loose route could reuse."""
    pinned = PinnedItem(PLUGIN_GRANT_KEY, "acme/plugin", "sha256:" + "a" * 64, "")
    result: dict = {}

    _record_prompt_approval(result, _native(tmp_path), listed=[pinned])

    assert result == {"acme/plugin": {PLUGIN_GRANT_KEY: "sha256:" + "a" * 64}}
