"""One bare-name rule selects a local bundle by name, for uninstall and its steps (#7277).

``apm uninstall <name>`` selects installed local bundle *name* unless a bundle-shaped
path of that name is here (selected as a path first). The refusal for a replaced
bundle path prints a name step only where this same rule selects the slot.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.commands.uninstall.local_bundle import _BundleScope, _name_selects

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]

_SLOT = "nb-inst"


@pytest.mark.parametrize(
    ("name", "here", "installed", "expected"),
    [
        pytest.param(_SLOT, None, {_SLOT}, True, id="installed-bare-name"),
        pytest.param(_SLOT, None, {"cc"}, False, id="not-installed"),
        pytest.param(_SLOT, "bundle", {_SLOT}, False, id="a-bundle-folder-of-that-name"),
        pytest.param(_SLOT, "file", {_SLOT}, True, id="a-plain-file-of-that-name"),
        pytest.param("_local/nb-inst", None, {"_local/nb-inst"}, False, id="a-key-form"),
        pytest.param("nb-inst@m", None, {"nb-inst@m"}, False, id="a-marketplace-form"),
    ],
)
def test_the_one_bare_name_rule(tmp_path, monkeypatch, name, here, installed, expected) -> None:
    monkeypatch.chdir(tmp_path)
    if here == "bundle":
        (tmp_path / name).mkdir()
        (tmp_path / name / "plugin.json").write_text(json.dumps({"id": name, "version": "1"}))
    elif here == "file":
        (tmp_path / name).write_text("not a bundle\n")
    scope = _BundleScope(
        root=Path(tmp_path), targets=None, lock_dir=tmp_path / "apm_modules", apm_package=None
    )

    assert _name_selects(name, scope, installed) is expected
