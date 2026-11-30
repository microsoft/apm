"""Command regression matrix for lockfile compatibility (#5549, CEO requirement 2).

Every command that reads or writes ``apm.lock.yaml`` runs against four lockfile
states:

(i)   written by this APM: today's behaviour (the expected exit code is the one
      v0.39.1 returns on the same project);
(ii)  written by a newer APM in a supported format: exactly one ``[!]`` line on
      stderr, same exit code, same stdout, same resulting state as (i);
(iii) carrying fields this APM does not know (top level, dependency row,
      deployment row): preserved on rewrite; ``audit --ci`` refuses with exit 1
      naming them, whatever the stamp (CEO ruling D1, security fold 1); plain
      ``audit`` evaluates;
(iv)  unreadable (unsupported ``lockfile_version``, duplicated format key,
      unknown deployment ``kind``, unknown enum value): exit 1, no byte
      written, no advice to move the lockfile aside.

The ``-g`` user-scope lockfile is covered by
``test_lockfile_generator_gate_lifecycle.py::test_user_scope_lockfile_follows_the_format``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.integration._lockfile_compat_kit import (
    DEP_FIELD,
    DEPLOY_FIELD,
    TOP_FIELD,
    UNREADABLE,
    VENDOR_FIELD,
    CompatProject,
    assert_newer_warning_once,
    assert_no_move_aside,
    assert_no_newer_warning,
    changed,
    collapsed,
    dep_row,
    deploy_rows,
    durable_project_files,
    evidence,
    newer_warnings,
    normalized,
)
from tests.utils.artifact_snapshot import ArtifactSnapshot

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-OWN-lockfile-generator-compatibility",
        "P-LAW-lockfile.unknown_fields_preserved",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-COMPAT-audit-ci-refuses-unknown-fields",
        "P-COMPAT-format-decides",
        "P-COMPAT-newer-writer-warns-once",
        "P-COMPAT-stale-derived-fields-dropped",
        "P-COMPAT-unknown-fields-preserved",
        "P-COMPAT-unreadable-refused-unchanged",
        "P-COMPAT-vendor-keys-always-kept",
    ),
]


def _artifact_state(
    root: Path, skip: tuple[str, ...] = (".git",)
) -> dict[str, tuple[str, str | None]]:
    """Every path under *root* (kind and content hash; links as their target) outside *skip*."""
    return {
        entry.relative_path: (entry.kind, entry.fingerprint)
        for entry in ArtifactSnapshot.capture(root).entries
        if not any(
            entry.relative_path == s or entry.relative_path.startswith(f"{s}/") for s in skip
        )
    }


Prepare = Callable[[CompatProject], None] | None


def _bundle(project: CompatProject) -> None:
    result = project.run("pack", "--format", "apm", "-o", str(project.work / "bundle"))
    assert result.returncode == 0, evidence(result)


def _bundle_path(project: CompatProject) -> str:
    return str(next(iter(sorted((project.work / "bundle").iterdir()))))


# id -> (args or args factory, prepare before stamping, v0.39.1 exit code on (i),
#        removes the ``other`` dependency)
_COMMANDS: dict[str, tuple[object, Prepare, int, bool]] = {
    "audit": (("audit",), None, 0, False),
    "audit-ci": (("audit", "--ci"), None, 0, False),
    "uninstall": (("uninstall", "../other"), None, 0, True),
    "prune": (("prune",), lambda p: p.undeclare("other"), 0, True),
    "compile": (("compile",), None, 0, False),
    "pack": (("pack",), None, 0, False),
    "deps-list": (("deps", "list"), None, 0, False),
    "deps-tree": (("deps", "tree"), None, 0, False),
    "deps-why": (("deps", "why", "pkg"), None, 0, False),
    "outdated": (("outdated",), None, 0, False),
    "update": (("update", "--yes"), None, 0, False),
    "deps-update": (("deps", "update"), None, 0, False),
    "lock": (("lock",), None, 0, False),
    "lock-export": (("lock", "export"), None, 0, False),
    "unpack": (lambda p: ("unpack", _bundle_path(p)), _bundle, 0, False),
}


def _args(command: str, project: CompatProject) -> tuple[str, ...]:
    spec = _COMMANDS[command][0]
    return tuple(spec(project)) if callable(spec) else tuple(spec)


# ``apm pack`` refuses local path dependencies, so the bundle commands use git ones.
_GIT = frozenset({"pack", "unpack"})


def _project(tmp_path: Path, apm_binary_path: Path, command: str, label: str) -> CompatProject:
    project = CompatProject(tmp_path / label, apm_binary_path, git=command in _GIT)
    project.seed()
    prepare = _COMMANDS[command][1]
    if prepare is not None:
        prepare(project)
    return project


def _durable(project: CompatProject) -> dict[str, bytes]:
    return durable_project_files(project.tree())


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_newer_writer_changes_only_one_stderr_line(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """(i) vs (ii): one ``[!]`` line on stderr; exit code, stdout and state unchanged."""
    control = _project(tmp_path, apm_binary_path, command, "same")
    aged = _project(tmp_path, apm_binary_path, command, "newer")
    running = aged.stamped()
    newer = aged.newer()
    aged.stamp(newer)

    expected = control.run(*_args(command, control))
    result = aged.run(*_args(command, aged))

    assert expected.returncode == _COMMANDS[command][2], evidence(expected)
    assert_no_newer_warning(expected)
    assert result.returncode == expected.returncode, evidence(result)
    roots = (control.isolated.root, aged.isolated.root)
    assert normalized(result.stdout, roots) == normalized(expected.stdout, roots)
    assert_newer_warning_once(result, newer, running)
    assert _durable(aged) == _durable(control), command


def _unknown_fields_named(output: str) -> bool:
    return all(field in output for field in (TOP_FIELD, DEP_FIELD, DEPLOY_FIELD))


@pytest.mark.parametrize("stamp", ["newer", "same"])
@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_unknown_fields_survive_and_newer_ones_block_audit_ci(
    tmp_path: Path, apm_binary_path: Path, command: str, stamp: str
) -> None:
    """(iii): unknown fields are kept; ``audit --ci`` refuses to certify them."""
    project = _project(tmp_path, apm_binary_path, command, stamp)
    running = project.stamped()
    newer = project.newer()
    project.inject_unknown_fields()
    if stamp == "newer":
        project.stamp(newer)
    before = project.tree()
    state_before = (_artifact_state(project.root), _artifact_state(project.isolated.config_root))

    result = project.run(*_args(command, project))
    output = collapsed(result.stdout + result.stderr)
    if stamp == "newer" and command != "audit-ci":
        assert_newer_warning_once(result, newer, running)
    elif stamp == "newer":
        assert newer_warnings(result) == [(newer, running)], evidence(result)
    else:
        assert_no_newer_warning(result)
    if command == "audit-ci":
        # CEO ruling D1 (security fold 1, whatever the stamp): APM never
        # certifies data it does not understand; ``x-`` keys never count.
        assert result.returncode == 1, evidence(result)
        assert _unknown_fields_named(output), evidence(result)
        assert VENDOR_FIELD not in output, evidence(result)
        assert not changed(before, project.tree())
        assert (
            _artifact_state(project.root),
            _artifact_state(project.isolated.config_root),
        ) == state_before
        return
    assert result.returncode == _COMMANDS[command][2], evidence(result)
    data = project.data()
    assert data[VENDOR_FIELD] == "vendor"
    removes_other = _COMMANDS[command][3]
    # Lead ruling 5549-toplevel-unknowns: graph-derived keys go with a removed row.
    assert (TOP_FIELD in data) is not removes_other, command
    assert dep_row(data, "pkg")[DEP_FIELD] == "dep:pkg"
    for row in deploy_rows(data, "../pkg"):
        assert row[DEPLOY_FIELD] == f"deploy:{row['value']}"
    if not removes_other:
        assert dep_row(data, "other")[DEP_FIELD] == "dep:other"


_READ_AND_WRITE = tuple(sorted(_COMMANDS))
# Display-only readers keep their v0.39.1 exit codes (a patch changes none):
# ``deps list``/``deps tree`` degrade to an empty view; the others fail on a
# lockfile they cannot parse. A duplicated format key parses, so they show it.
_DISPLAY = frozenset({"deps-list", "deps-tree", "deps-why", "lock-export", "outdated"})


def _unreadable_exit(command: str, case: str) -> int:
    if command in {"deps-list", "deps-tree"}:
        return 0
    if command in _DISPLAY and case == "duplicate-lockfile-version":
        return 0
    return 1


@pytest.mark.parametrize(
    "case",
    ["unsupported-version", "duplicate-lockfile-version", "unknown-kind", "unknown-exec-status"],
)
def test_unreadable_lockfile_fails_every_command_unchanged(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    """(iv): writers and certifiers exit 1; nothing is written; no move-aside advice.

    On v0.39.1 an unsupported version advised moving the lockfile aside, and a
    duplicated ``lockfile_version`` was accepted (``pack`` and ``uninstall``
    rewrote files).
    """
    projects = {}
    for git in (False, True):
        project = CompatProject(tmp_path / f"git-{git}", apm_binary_path, git=git)
        project.seed()
        if git:
            _bundle(project)
        project.edit_lock(UNREADABLE[case])
        projects[git] = project

    for command in _READ_AND_WRITE:
        project = projects[command in _GIT]
        before = project.tree()
        result = project.run(*_args(command, project))
        assert result.returncode == _unreadable_exit(command, case), (command, evidence(result))
        assert_no_move_aside(result)
        assert not changed(before, project.tree()), (case, command)
