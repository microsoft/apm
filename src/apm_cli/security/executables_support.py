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
        deciding_key: The deny entry's package name when it is not the key
            asked about (a declared name ``replace:`` redirects, or the name
            of a content-bound key), so the reason names what denied it.
    """

    allowed: bool
    deciding_layer: str
    trust_state: str
    shadowed_layers: tuple[str, ...] = ()
    deciding_key: str | None = None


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


def _strip_version(package_key: str) -> str:
    """Return the version-blind canonical name from an approval key."""
    return package_key.split("#", 1)[0]


def _is_content_bound_key(package_key: str) -> bool:
    """Return whether an approval key identifies one exact content digest."""
    return "@sha256:" in package_key


def package_deny_names(ctx: Any, package_key: str) -> tuple[str, ...]:
    """Every name a deny for *package_key*'s package may be written under, the key first.

    A content-bound key (``name#version@sha256:...``) is also its ``name#version``;
    a source a consumer ``replace:`` rule selected is also the name ``apm.yml``
    declares. These names only ever deny: a grant stays bound to the key itself.
    """
    declared = ctx.replaced_names.get(_strip_version(package_key), ())
    return deny_names_of(package_key, sorted(declared))


def deny_names_of(package_key: str, declared: Any = ()) -> tuple[str, ...]:
    """*package_key*, the ``name#version`` of a content-bound key, and the *declared*
    names a ``replace:`` rule redirects to it: the names a deny for the package holds under."""
    names = [package_key]
    if _is_content_bound_key(package_key):
        names.append(package_key.split("@sha256:", 1)[0])
    names.extend(name for name in declared if name)
    return tuple(dict.fromkeys(names))


def replacement_deny_names(project_data: dict[str, Any] | None) -> dict[str, frozenset[str]]:
    """The declared names each ``replace:`` rule of *project_data* redirects, keyed by the
    selected source's version-blind approval key. In memory, from the manifest already read;
    a table the resolver would refuse names nothing here."""
    raw = (project_data or {}).get("replace")
    if not raw:
        return {}
    from ..models.dependency.reference import DependencyReference
    from ..models.dependency.replacement import parse_replace_block, replacement_rule_to_dict
    from .executables import dependency_approval_key

    names: dict[str, set[str]] = {}
    try:
        rules = parse_replace_block(raw)
    except ValueError:
        return {}
    for rule in rules:
        spec = replacement_rule_to_dict(rule)
        try:
            selected = DependencyReference.parse_from_dict(spec["with"])
            declared = DependencyReference.parse_from_dict(spec["for"])
        except ValueError:
            continue
        key = _strip_version(dependency_approval_key(selected))
        names.setdefault(key, set()).add(declared.get_unique_key())
    return {key: frozenset(value) for key, value in names.items()}


def _names_one_package(stored: str, name: str, identity: str | None = None) -> bool:
    """Whether a store entry *stored* names the package that *name* names: the one rule
    the deny rungs (``executables._map_denies``) and ``apm approve``'s lift apply.

    Content keys match exactly; others version-blind or by canonical identity
    (*identity*, *name*'s, when the caller already computed it).
    """
    if _is_content_bound_key(stored) or _is_content_bound_key(name):
        return stored == name
    if _strip_version(stored) == _strip_version(name):
        return True
    from .executables import canonical_exec_identity

    return canonical_exec_identity(stored) == (identity or canonical_exec_identity(name))


def denying_entry(deny_map: Any, package_key: str, exec_type: str) -> str | None:
    """The entry of *deny_map* that denies *exec_type* to *package_key*'s package, as
    written (the key explain cites and approve lifts), or ``None``."""
    if not deny_map:
        return None
    from .executables import canonical_exec_identity

    identity = None if _is_content_bound_key(package_key) else canonical_exec_identity(package_key)
    return next(
        (
            stored
            for stored, entry in deny_map.items()
            if isinstance(entry, dict)
            and entry.get(exec_type, False) is True
            and _names_one_package(stored, package_key, identity)
        ),
        None,
    )


ORG_DENY_REMEDY = "approving cannot lift it: ask its owner to change apm-policy.yml"


def lift_deny_command(layer: str, identity: str, *, user_scope: bool = False) -> str:
    """The ``apm approve`` that lifts a deny decided at *layer*, in the store that holds it:
    the one command explain, approve and a denied bundle print."""
    from .executables import LAYER_PROJECT_DENY, LAYER_USER_DENY
    from .trust import approve_command

    if layer == LAYER_USER_DENY:
        return approve_command(identity, user_scope=user_scope, user_store=True)
    if layer == LAYER_PROJECT_DENY:
        return approve_command(identity, user_scope=user_scope)
    return f"the org policy denies it; {ORG_DENY_REMEDY}"


def store_denies_for(deny: dict, package_key: str, declared: Any = ()) -> list[str]:
    """The entries of a deny store that hold for *package_key*'s package, under any of
    its names (:func:`deny_names_of`): what approving the package must lift."""
    names = deny_names_of(package_key, declared)
    return [key for key in deny if any(_names_one_package(key, name) for name in names)]


def deny_decision(ctx: Any, package_key: str, exec_type: str) -> ExecDecision | None:
    """The deny rungs of ``executables.resolve_exec_decision`` across the package's names."""
    from .executables import (
        LAYER_PROJECT_DENY,
        LAYER_USER_DENY,
        TRUST_DENIED,
        _org_denies,
        _shadowed_grants,
    )

    names = package_deny_names(ctx, package_key)
    shadowed = _shadowed_grants(ctx, _strip_version(package_key), exec_type)
    for key in names:
        denied, layer = _org_denies(ctx, _strip_version(key), exec_type)
        if denied:
            return ExecDecision(False, layer, TRUST_DENIED, shadowed, _other(key, package_key))
    for deny_map, layer in (
        (ctx.user_deny, LAYER_USER_DENY),
        (ctx.project_deny, LAYER_PROJECT_DENY),
    ):
        for key in names:
            entry = denying_entry(deny_map, key, exec_type)
            if entry is not None:  # named as written, so explain cites the entry itself
                cited = None if _own_spelling(entry, package_key) else entry
                return ExecDecision(False, layer, TRUST_DENIED, shadowed, cited)
    return None


def _own_spelling(entry: str, package_key: str) -> bool:
    """Whether a deny *entry* is *package_key* itself, or its version-blind form (a
    content key's bare name is another name of the package, so it is cited)."""
    if entry == package_key:
        return True
    return not _is_content_bound_key(package_key) and entry == _strip_version(package_key)


def _other(key: str, package_key: str) -> str | None:
    return None if key == package_key else _strip_version(key)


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
