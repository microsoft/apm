"""OpenAPM req-mf-016: one local path spelled two ways is one local-path entry (#4731)."""

from __future__ import annotations

import pytest

from apm_cli.deps.local_identity import root_local_dirs, transitive_local_identity
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("req-mf-016")]


@pytest.mark.req("req-mf-016")
def test_consumer_recognises_two_relative_spellings_of_one_local_path(tmp_path):
    """#4731: ``./packages/lib`` (root) and ``../lib`` (sibling) are one local-path entry."""
    root_entry = DependencyReference.parse("./packages/lib")
    sibling_entry = DependencyReference.parse("../lib")
    assert root_entry.is_local and sibling_entry.is_local

    edge = transitive_local_identity(
        sibling_entry,
        declaring_parent="_local/sib",
        anchored=(tmp_path / "packages" / "sib" / "../lib").resolve(),
        root=tmp_path,
        root_local_dirs=root_local_dirs([root_entry], tmp_path),
    )

    assert edge.get_unique_key() == root_entry.get_unique_key()


@pytest.mark.req("req-mf-016")
def test_consumer_recognises_absolute_local_paths_at_project_scope():
    """In the consumer's own apm.yml only, absolute and home-relative entries are
    recognised as local-path entries, and parsing them at project scope does not
    refuse them. Nothing here covers a path a declared dependency names."""
    for entry in ("/abs/pkg", "~/pkg"):
        assert DependencyReference.is_local_path(entry), entry
        dependency = DependencyReference.parse(entry)
        assert dependency.is_local and dependency.local_path == entry


_LOCK = """lockfile_version: '4'
dependencies:
- repo_url: _local/team-kit
  source: local
  local_path: ./packages/team-kit
{root_anchor}- repo_url: _local/shared
{resolved_by}  source: local
  local_path: {local_path}
{child_fields}"""


_RESOLVED_BY = "  depth: 2\n  resolved_by: _local/team-kit\n"


def _anchor_reasons(
    tmp_path,
    *,
    root_anchor="",
    local_path="../shared",
    child_fields="",
    resolved_by=_RESOLVED_BY,
):
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.path_anchoring import frozen_anchor_mismatches

    text = _LOCK.format(
        root_anchor=root_anchor,
        local_path=local_path,
        child_fields=child_fields,
        resolved_by=resolved_by,
    )
    return frozen_anchor_mismatches(LockFile.from_yaml(text), tmp_path)


@pytest.mark.req("req-mf-016")
def test_a_frozen_anchor_recomputes_from_the_declaring_parent_or_the_project_root(tmp_path):
    """req-mf-016 (h), amendment 0.1.93 (#7048): the anchor is recomputed from the
    entry's local_path under its declaring_parent's directory, or under the project
    root when the row has no declaring parent; a mismatch names the entry."""
    declared = "  declaring_parent: ./packages/team-kit\n  anchored_local_path: packages/shared\n"
    root_declared = "  anchored_local_path: packages/team-kit\n"

    matching = _anchor_reasons(tmp_path, child_fields=declared)
    root_row = _anchor_reasons(tmp_path, root_anchor=root_declared)
    from_root = _anchor_reasons(
        tmp_path,
        local_path="./packages/shared",
        child_fields="  anchored_local_path: packages/shared\n",
        resolved_by="",
    )
    moved = _anchor_reasons(
        tmp_path, child_fields=declared.replace("packages/shared", "packages/elsewhere")
    )

    assert matching == [] and root_row == [] and from_root == []
    assert moved == [
        "local:packages/elsewhere: its anchor recomputes to packages/shared, but "
        "apm.lock.yaml records anchored_local_path packages/elsewhere"
    ]


@pytest.mark.req("req-mf-016")
def test_a_frozen_anchor_never_fails_an_entry_that_predates_both_fields(tmp_path):
    """req-mf-016 (h): an entry written before declaring_parent and anchored_local_path
    existed, lacking both, is not refused for their absence; one that records a
    declaring_parent but no anchor cannot be confirmed and is named."""
    predates = _anchor_reasons(tmp_path)
    unconfirmed = _anchor_reasons(
        tmp_path, child_fields="  declaring_parent: ./packages/team-kit\n"
    )

    assert predates == []
    assert unconfirmed == [
        "../shared: apm.lock.yaml records declaring_parent ./packages/team-kit "
        "but no anchored_local_path to confirm"
    ]
