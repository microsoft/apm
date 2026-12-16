"""Install discloses an absolute local anchor once, when its lock entry is written (#2818 G4)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.phases.finalize import _disclose_absolute_anchors
from apm_cli.lens.ci_scope import CI_ENV_VARS
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-output.ci_local_path_nondisclosure")]

ANCHOR = "/abs/packages/lib-b"


@pytest.fixture(autouse=True)
def _outside_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    """These cells read the path as written; CI renders a label instead."""
    for name in CI_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def _ref(anchor: str = ANCHOR) -> DependencyReference:
    return DependencyReference(
        repo_url="_local/lib-b",
        source="local",
        is_local=True,
        local_path="../lib-b",
        anchored_local_path=anchor,
    )


def _locked(anchor: str) -> LockFile:
    lock = LockFile()
    lock.add_dependency(LockedDependency.from_dependency_ref(_ref(anchor), None, 2, "_local/lib-a"))
    return lock


def _lines(existing: LockFile | None, **fields: object) -> list[str]:
    logger = MagicMock()
    fields.setdefault("frozen", False)
    refs = fields.pop("refs", None) or [_ref()]
    ctx = SimpleNamespace(deps_to_install=refs, existing_lockfile=existing, logger=logger, **fields)
    _disclose_absolute_anchors(ctx)
    return [call.args[0] for call in logger.info.call_args_list]


def test_a_newly_written_absolute_anchor_is_disclosed_once() -> None:
    (line,) = _lines(None)
    assert f"'../lib-b' by its absolute path {ANCHOR}:" in line


def test_a_no_op_install_does_not_repeat_the_disclosure() -> None:
    """The lockfile before this run already records the anchor: nothing new is written."""
    assert _lines(_locked(ANCHOR)) == []


def test_a_changed_absolute_anchor_is_disclosed_again() -> None:
    (line,) = _lines(_locked("/abs/elsewhere/lib-b"))
    assert f"by its absolute path {ANCHOR}:" in line


def test_an_anchor_a_row_records_under_another_key_is_not_repeated() -> None:
    """A row keyed under another identity still records the anchor: nothing new is written."""
    lock = LockFile()
    row = LockedDependency.from_dependency_ref(_ref(), None, 1, None)
    row.repo_url = "lifecycle/p-skill"
    lock.dependencies["lifecycle/p-skill"] = row

    assert _lines(lock) == []


def test_a_frozen_replay_discloses_nothing() -> None:
    """--frozen writes no lock entry, so it has nothing new to disclose."""
    assert _lines(None, frozen=True) == []


def test_a_context_without_install_fields_discloses_nothing() -> None:
    """A context that carries no dependencies or prior lockfile prints no line."""
    logger = MagicMock()
    _disclose_absolute_anchors(SimpleNamespace(logger=logger))
    assert logger.info.call_args_list == []


def test_a_replacement_source_is_never_disclosed() -> None:
    """A `with: {path: ./fork}` replacement inside the project: the lock records the original
    identity and the declared path, never the in-memory absolute anchor, so nothing is
    disclosed; the control (a real absolute anchor) is disclosed once."""
    from apm_cli.models.dependency.replacement import ReplacementBinding, parse_replace_block

    block = [{"for": {"git": "https://github.com/acme/tool"}, "with": {"path": "./fork"}}]
    original = DependencyReference(repo_url="acme/tool", host="github.com")
    fork = DependencyReference(
        repo_url="_local/fork",
        source="local",
        is_local=True,
        local_path="./fork",
        anchored_local_path="/abs/project/fork",
    )
    fork.replacement = ReplacementBinding(original, parse_replace_block(block)[0])

    assert _lines(None, refs=[fork]) == []
    (line,) = _lines(None, refs=[fork, _ref()])
    assert f"by its absolute path {ANCHOR}:" in line
