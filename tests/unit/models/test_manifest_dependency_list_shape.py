"""The apm.yml read owner refuses a dependency bucket that is not a list (#7081)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.models.manifest_io import DependencyListShapeError, load_manifest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


@pytest.mark.parametrize(
    "bucket",
    ["  apm:\n", "  apm: ~\n", "  apm: []\n", "  mcp:\n    - srv\n", "  lsp: one\n"],
    ids=["empty", "null", "empty-list", "list", "other-bucket"],
)
def test_an_empty_or_list_bucket_loads_as_before(tmp_path: Path, bucket: str) -> None:
    manifest = tmp_path / "apm.yml"
    manifest.write_text(f"name: p\nversion: 1.0.0\ndependencies:\n{bucket}", encoding="utf-8")

    assert load_manifest(manifest)["name"] == "p"


def test_a_mapping_bucket_is_refused_with_its_line(tmp_path: Path) -> None:
    """#7081: a mapping is skipped as a single value is; both name the list fix."""
    manifest = tmp_path / "apm.yml"
    manifest.write_text(
        "name: p\nversion: 1.0.0\ndevDependencies:\n  mcp:\n    name: srv\n", encoding="utf-8"
    )

    with pytest.raises(DependencyListShapeError) as refused:
        load_manifest(manifest)

    assert str(refused.value) == (
        f"{manifest}: 'devDependencies.mcp' on line 4 must be a list, but it is a mapping, so "
        "nothing in it would install. Write it as a list: 'mcp: [...]', then retry."
    )


def test_a_single_value_bucket_never_echoes_its_credential(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    manifest.write_text(
        "name: p\nversion: 1.0.0\ndependencies:\n"
        "  apm: https://user:s3cr3t-token@git.example.test/acme/pkg.git\n",
        encoding="utf-8",
    )

    with pytest.raises(DependencyListShapeError) as refused:
        load_manifest(manifest)

    message = str(refused.value)
    assert "'dependencies.apm' on line 4 must be a list" in message
    assert "s3cr3t-token" not in message
