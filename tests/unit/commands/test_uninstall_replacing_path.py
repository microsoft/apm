"""The printed path step for a replaced slot selects that slot alone (#7261).

When uninstall refuses a path because another bundle now holds its slot, it
prints the path of the bundle there only while running that step would select
that slot and no other; otherwise the caller prints the installed-name step. A
path that reads as an option is printed as ``./<path>``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.commands.uninstall.local_bundle import (
    _bundle_identity,
    _BundleScope,
    _replacing_path,
)
from apm_cli.install.local_bundle_pending import BundleSource

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]

_SLOT = "nb-inst"


def _bundle(at: Path) -> str:
    at.mkdir(parents=True)
    (at / "plugin.json").write_text(json.dumps({"id": _SLOT, "version": "1.0.0"}))
    return os.path.realpath(at)


@pytest.mark.parametrize(
    ("typed", "holders", "expected"),
    [
        pytest.param("bundle-b", {_SLOT: "key"}, "bundle-b", id="the-slot-alone-holds-it"),
        pytest.param("-b", {_SLOT: "key"}, "./-b", id="an-option-like-path-gets-a-dot-prefix"),
        pytest.param("bundle-b", {_SLOT: "key", "cc": "key"}, None, id="two-slots-hold-it"),
        pytest.param("bundle-b", {_SLOT: "old", "cc": "key"}, None, id="another-slot-holds-it"),
        pytest.param("bundle-b", {_SLOT: "key", "kl": None}, None, id="a-keyless-slot-may-be-it"),
        pytest.param("gone", {_SLOT: "key"}, None, id="the-path-is-gone"),
    ],
)
def test_the_printed_path_selects_the_replacing_slot_alone(
    tmp_path, monkeypatch, typed, holders, expected
):
    monkeypatch.chdir(tmp_path)
    resolved = _bundle(tmp_path / typed) if typed != "gone" else str(tmp_path / typed)
    key = _bundle_identity(Path(resolved))[1] if typed != "gone" else "key"
    identities = {slug: {key if held == "key" else held} for slug, held in holders.items()}
    scope = _BundleScope(
        root=tmp_path, targets=None, lock_dir=tmp_path / "apm_modules", apm_package=None
    )

    printed = _replacing_path(BundleSource(typed, resolved), _SLOT, identities, scope)

    assert printed == expected
