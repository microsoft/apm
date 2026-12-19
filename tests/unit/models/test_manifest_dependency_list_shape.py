"""The apm.yml read owner refuses a dependency bucket that is not a list (#7081)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.models import manifest_io
from apm_cli.models.manifest_io import (
    DependencyListShapeError,
    check_manifest_text,
    load_manifest,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


@pytest.mark.parametrize(
    "bucket",
    [
        "  apm:\n",
        "  apm: ~\n",
        "  apm: []\n",
        "  apm: {}\n",
        "  mcp:\n    - srv\n",
        "  lsp: one\n",
    ],
    ids=["empty", "null", "empty-list", "empty-mapping", "list", "other-bucket"],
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


def _refusal(tmp_path: Path, body: str) -> str:
    manifest = tmp_path / "apm.yml"
    manifest.write_text(f"name: p\nversion: 1.0.0\n{body}", encoding="utf-8")
    with pytest.raises(DependencyListShapeError) as refused:
        load_manifest(manifest)
    return str(refused.value)


@pytest.mark.parametrize(
    ("body", "fix"),
    [
        ("dependencies:\n  mcp: 'true'\n", 'mcp: ["true"]'),
        ("dependencies:\n  apm: './a,b'\n", 'apm: ["./a,b"]'),
        ("dependencies:\n  apm: './caf\u00e9'\n", 'apm: ["./caf\\u00e9"]'),
    ],
    ids=["bool-like", "comma", "non-ascii"],
)
def test_the_printed_fix_keeps_one_quoted_string(tmp_path: Path, body: str, fix: str) -> None:
    """#7185 review: the fix quotes the value, so 'true' stays a string and a comma
    never splits it into two dependencies; non-ASCII is escaped, never echoed raw."""
    message = _refusal(tmp_path, body)

    assert f"Write it as a list: '{fix}', then retry." in message
    assert message.isascii()


@pytest.mark.parametrize(
    "body",
    [
        "dependencies:\n  <<: {apm: ./pkg}\n",
        "<<: {dependencies: {mcp: srv}}\n",
        "devDependencies:\n  <<: [{x-other: 1}, {apm: ./pkg}]\n",
    ],
    ids=["section-merge", "root-merge", "merge-list"],
)
def test_a_bucket_merged_in_with_a_merge_key_is_refused(tmp_path: Path, body: str) -> None:
    """#7185 review: a ``<<`` merge with no alias would hand the loader a single-value
    bucket; the check reads the merged mapping as the loader builds it."""
    assert "must be a list, but it is a single value" in _refusal(tmp_path, body)


def test_an_explicit_list_wins_over_a_merged_single_value(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    manifest.write_text(
        "name: p\nversion: 1.0.0\ndependencies:\n  apm: [./a]\n  <<: {apm: ./pkg}\n",
        encoding="utf-8",
    )

    assert load_manifest(manifest)["dependencies"]["apm"] == ["./a"]


def test_a_non_scalar_key_is_left_to_the_loader(tmp_path: Path) -> None:
    """#7185 review: a sequence key is not a bucket name and never raises TypeError."""
    text = "name: p\nversion: 1.0.0\ndependencies:\n  ? [apm]\n  : ./pkg\n"

    assert check_manifest_text(tmp_path / "apm.yml", text) == text


def test_an_oversized_manifest_root_is_never_retained(tmp_path: Path) -> None:
    """#7185 review: the shared compose keeps no text the other memos would refuse."""
    filler = "x" * (manifest_io._TextMemo.MAX_TEXT_CHARS + 1)
    manifest = tmp_path / "apm.yml"
    text = f"name: big\nversion: 1.0.0\ndescription: {filler}\ndependencies:\n  apm: [./a]\n"
    manifest.write_text(text, encoding="utf-8")

    assert load_manifest(manifest)["dependencies"]["apm"] == ["./a"]
    assert manifest_io._composed_roots.get(text) is manifest_io._TextMemo._MISS
