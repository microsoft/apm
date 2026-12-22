"""Leaf helpers for executable approvals: decisions, approval keys and allow-list writes.

Moved verbatim from ``executables.py`` for file-length headroom; ``executables``
re-exports every name, so callers keep importing from there.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ExecDecision:
    """The resolved trust decision for one (package, exec_type) pair.

    Attributes:
        allowed: Whether the executable may run / be materialised.
        deciding_layer: Which precedence rung decided (one of the
            ``LAYER_*`` constants) -- surfaced by ``apm policy explain``.
        trust_state: One of ``TRUST_*`` for the lockfile ``exec_status``.
        shadowed_layers: Lower-authority layers that held a contrary
            opinion but were overridden (for ``apm policy explain`` honesty).
    """

    allowed: bool
    deciding_layer: str
    trust_state: str
    shadowed_layers: tuple[str, ...] = ()


def _deny_glob_match(name: str, patterns: Any) -> bool:
    """Return True if *name* matches any DENY *pattern* (exact, glob, or parent).

    A pattern also covers sub-packages below it (``owner/repo`` covers
    ``owner/repo/skills/x``). Deny is the org ceiling, so in v1 it supports ``fnmatch`` globs such as
    ``evil/*`` to block a whole publisher fleet-wide. Allow / recommend /
    require remain exact-match only -- widening the GRANT side with a glob is
    a larger blast radius (a typo over-trusts), whereas broad denial is
    safety-positive (#1873).
    """
    if name in patterns:
        return True
    return any(
        fnmatch.fnmatchcase(name, p) or name.startswith(f"{str(p).rstrip('/')}/")
        for p in patterns
        if str(p).rstrip("/")
    )


def build_approval_key(package_name: str, version: str) -> str:
    """Build the ``allowExecutables`` key for a resolved package.

    Uses the format ``<name>#<version>`` which works for all package
    sources (marketplace, git, registry).  The caller is responsible for
    providing the canonical *package_name* (e.g. ``owner/repo`` for git,
    ``name@marketplace`` for marketplace packages).
    """
    if not version:
        return package_name
    return f"{package_name}#{version}"


@dataclass(frozen=True)
class LockedApproval:
    """The trust principal a locked dependency is granted under.

    Attributes:
        identity: Approval name the install gate checks.
        version: Version bound into the grant key; empty for a replaced row,
            whose identity already carries the selected ``with:`` ref.
        original_identity: Locked identity a ``replace:`` rule redirected,
            or None for a row that was not replaced.
    """

    identity: str
    version: str
    original_identity: str | None = None

    @property
    def key(self) -> str:
        """Return the full approval key (``identity#version``)."""
        return build_approval_key(self.identity, self.version)


def local_bundle_approval_hint(approval_key: str, exec_type: str, *, user_scope: bool) -> str:
    """Name the ``apm approve`` command that grants *approval_key*, then its manifest entry.

    Grants live in the scope's manifest: the project ``apm.yml``, or the user
    manifest (``$APM_HOME/apm.yml``) that ``apm install -g`` reads. The command
    and its next step come from the remediation catalog (#4436); the entry is
    the same grant written by hand.
    """
    from apm_cli.core.remediation import LOCAL_BUNDLE_EXECUTABLES_UNAPPROVED
    from apm_cli.core.scope import InstallScope, get_manifest_path
    from apm_cli.security.trust import approve_command

    target = (
        f"the user manifest {get_manifest_path(InstallScope.USER)}" if user_scope else "apm.yml"
    )
    install = "apm install -g <bundle-path>" if user_scope else "apm install <bundle-path>"
    remedy = LOCAL_BUNDLE_EXECUTABLES_UNAPPROVED.bind(
        key=approval_key, exec_type=exec_type, install=install
    ).with_command(approve_command(approval_key, user_scope=user_scope))
    return (
        f"To {remedy.fixes_promise}, run:\n"
        f"    {remedy.command}\n"
        f"then {remedy.then}. The same grant as this entry in {target}:\n"
        "executables:\n"
        "  allow:\n"
        f'    "{approval_key}":\n'
        f"      {exec_type}: true"
    )


def trust_remedy(package: str, recommend: Collection[str] = (), *, user_scope: bool = False) -> str:
    """One remediation line for parked executables.

    Offers ``apm approve --recommended`` only when the org policy declares an
    ``executables.recommend`` set; otherwise that command finds nothing. A
    user-scope install names the ``-g`` commands (#4154).
    """
    from apm_cli.security.trust import approve_command, explain_command

    bulk = (
        f"Trust the org-vetted set: {approve_command('--recommended', user_scope=user_scope)}  |  "
        if recommend
        else ""
    )
    return (
        f"{bulk}Trust one: {approve_command(package, user_scope=user_scope)}  |  "
        f"Inspect: {explain_command(package, user_scope=user_scope)}"
    )


def write_allow_executables(
    manifest_path: Path,
    allow_executables: dict[str, dict[str, bool]],
) -> None:
    """Persist *allow_executables* back to the project's ``apm.yml``.

    Reads the existing YAML through the manifest owner, updates the
    ``allowExecutables`` key, and writes it back round-trip so comments,
    key order and anchors survive.

    Note: this writes only the project gate opt-in signal
    (``allowExecutables: {}``) and the CI/automated-context approvals that are
    intentionally committed.  Personal, machine-local consent lives in
    ``~/.apm/config.json`` under ``executables: {allow, deny}`` (see
    :func:`save_user_executables`); there is no standalone approvals file.
    """
    from ..models.manifest_io import load_manifest_roundtrip
    from ..utils.yaml_io import dump_yaml_roundtrip

    data = load_manifest_roundtrip(manifest_path)
    if not isinstance(data, dict):
        return

    if allow_executables:
        data["allowExecutables"] = allow_executables
    elif "allowExecutables" in data:
        del data["allowExecutables"]

    dump_yaml_roundtrip(data, manifest_path)


def _readable_lockfile(root: Path) -> Any:
    """The scope's lockfile for store-key migration, or None when unreadable.

    The lockfile's own reader reports a malformed or conflicted file to the
    command that needs it; migration simply does not apply then.
    """
    from apm_cli.deps.lockfile import LockFile, LockfileFormatError, get_lockfile_path

    try:
        return LockFile.read(get_lockfile_path(root))
    except (LockfileFormatError, OSError):
        return None
