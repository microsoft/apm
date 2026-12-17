"""``yaml_roundtrip_for`` keeps the leading UTF-8 BOM of the file it renders for."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import load_yaml_roundtrip, yaml_roundtrip_for

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

BOM = "\ufeff"


@pytest.mark.parametrize(
    ("on_disk", "expected_prefix"),
    [(BOM.encode() + b"name: proj\n", BOM), (b"name: proj\n", "")],
    ids=["bom", "no-bom"],
)
def test_a_rewrite_re_emits_exactly_the_bom_the_file_carries(
    tmp_path: Path, on_disk: bytes, expected_prefix: str
) -> None:
    manifest = tmp_path / "apm.yml"
    manifest.write_bytes(on_disk)
    data = load_yaml_roundtrip(manifest)
    data["version"] = "1.0.0"

    text = yaml_roundtrip_for(manifest, data)

    assert text == f"{expected_prefix}name: proj\nversion: 1.0.0\n"
    assert manifest.read_bytes() == on_disk


def test_a_new_file_gets_no_bom(tmp_path: Path) -> None:
    missing = tmp_path / "apm.yml"

    assert yaml_roundtrip_for(missing, {"name": "proj"}) == "name: proj\n"
    assert not missing.exists()
