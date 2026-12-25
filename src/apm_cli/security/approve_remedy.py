"""Which keys a printed ``apm approve`` remedy names, and why the others stay out (#7541).

Audit's required-executable check renders through here: each key is judged by
:func:`unliftable_deny`, the one liftability predicate
``apm approve`` and install use, over the trust context of the running command's
scope. A key a deny keeps out is reported with the layer that denies it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .executables import (
    ALL_EXEC_TYPES,
    LAYER_ORG_DENY,
    LAYER_ORG_DENY_ALL,
    LAYER_PROJECT_DENY,
    LAYER_USER_DENY,
    TRUST_DENIED,
    _strip_version,
    canonical_exec_identity,
    resolve_exec_decision,
)

_DENY_CAUSES = {
    LAYER_ORG_DENY: "org policy denies it",
    LAYER_ORG_DENY_ALL: "org policy denies it",
    LAYER_USER_DENY: "your --user executables.deny denies it",
    LAYER_PROJECT_DENY: "the executables.deny in apm.yml denies it",
}


def remedy_user_scope() -> bool:
    """Whether a printed approve remedy takes ``-g``: the running command is bound to
    user scope, or an audit runs in ``$APM_HOME`` (the user installation)."""
    from apm_cli.core.remediation import bound_user_scope
    from apm_cli.core.scope import is_user_workspace

    return bound_user_scope() or is_user_workspace(Path.cwd())


def approve_blockers(
    keys: Iterable[str], policy: Any, *, ctx: Any = None, manifest: Path | None = None
) -> dict[str, str | None]:
    """Each of *keys* mapped to the cause ``apm approve <key>`` exits 1, else ``None``.

    Judged by :func:`approve_blocker` over the packages installed in the running
    command's scope (*manifest*) and its trust context (*ctx*, else built from the
    complete org *policy*, ``bin_deploy`` included); the dependency policy counts
    when *policy* is given.
    """
    from apm_cli.core.scope import scope_manifest_path

    from .executables import exec_trust_context_for_project

    keys = list(keys)
    if not keys:
        return {}
    if manifest is None:
        manifest = scope_manifest_path(Path.cwd(), user_scope=remedy_user_scope())
    if ctx is None:
        ctx = exec_trust_context_for_project(manifest, policy=policy, migrate_user_legacy=False)
    found = _installed_declarations(manifest, keys)
    denied = (
        # Only real declarations reach the policy check (5054966304).
        approval_policy_denials(
            manifest, [d for d in found.values() if not isinstance(d, _Unmatched)], policy
        )
        if policy is not None
        else {}
    )
    return {key: approve_blocker(ctx, key, found.get(key), denied=denied) for key in keys}


def _installed_declarations(manifest: Path, keys: list[str]) -> dict[str, Any]:
    """The installed declaration ``apm approve`` would scan for each of *keys*."""
    from apm_cli.commands.approve import scan_installed_executable_packages

    resolved = _approve_identities(manifest, keys)
    found = match_declarations(scan_installed_executable_packages(manifest), resolved.values())
    return {key: found[name] for key, name in resolved.items() if name in found}


def _approve_identities(manifest: Path, keys: list[str]) -> dict[str, str]:
    """Each of *keys* mapped to the store identity ``apm approve`` resolves it to, as its
    ``_canonical_specs`` does: the dependency selector picks the lock row (a casing or URL
    spelling of an installed package), ``canonical_approval_spec`` names its identity. A
    key approve cannot resolve keeps its spelling (5055371353)."""
    from apm_cli.commands.uninstall.engine import select_installed_lock_key
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.models.dependency.manifest_host import manifest_host_scope_for
    from apm_cli.models.manifest_io import load_manifest

    from .executables import canonical_approval_spec

    resolved = {key: key for key in keys}
    try:
        lockfile = LockFile.read(get_lockfile_path(manifest.parent))
        data = load_manifest(manifest) if manifest.is_file() else None
    except (OSError, ValueError):
        return resolved
    with manifest_host_scope_for(data):
        for key in keys:
            try:
                selection = select_installed_lock_key(key, data, lockfile)
                selected = selection.key if selection is not None else None
                resolved[key] = canonical_approval_spec(key, lockfile, selected_key=selected)
            except ValueError:
                continue
    return resolved


def find_declaration(declarations: Iterable[Any], pkg: str) -> Any:
    """The one installed declaration ``apm approve <pkg>`` selects (5054966324, 5054966356).

    The single selection approve and every printed approve remedy share: lockfile names
    (the approval key, or the locked identity a ``replace:`` rule redirected) first, then
    the package's own name, then a versioned form; a partial or port-less name never
    matches. Rows sharing one approval key are one package. Returns the declaration,
    an :class:`_Unmatched` when *pkg* names more than one package, else ``None``.
    """
    declarations = list(declarations)

    def _original_versioned(decl: Any) -> bool:
        original = decl.original_identity
        return bool(original) and (original.startswith(pkg + "#") or pkg.startswith(original + "#"))

    tiers = (
        lambda d: pkg in (d.package_key, d.original_identity),
        lambda d: pkg == getattr(d, "package_name", None),
        lambda d: d.package_key.startswith(pkg + "#") or _original_versioned(d),
    )
    for matches in tiers:
        found = list({id(d): d for d in declarations if matches(d)}.values())
        keys = sorted({d.package_key for d in found})
        if len(keys) > 1:
            return _Unmatched("more than one installed package matches it; name one", keys)
        if found:
            return found[0]
    return None


def match_declarations(declarations: Iterable[Any], keys: Iterable[str]) -> dict[str, Any]:
    """Each of *keys* mapped to what ``apm approve <key>`` selects (:func:`find_declaration`).

    A key that selects nothing is left out, unless it names an installed package
    without that package's port: approve refuses it, so it maps to an
    :class:`_Unmatched` naming the ported keys (5045313896, 5054966324). Only a port
    tells them apart; any other spelling is resolved first (5055371353).
    """
    declarations = list(declarations)
    found: dict[str, Any] = {}
    for key in keys:
        decl = find_declaration(declarations, key)
        if decl is None:
            wanted = canonical_exec_identity(_strip_version(key))
            ported = sorted(
                {
                    d.package_key
                    for d in declarations
                    for name in (d.package_key, d.original_identity)
                    if name
                    and canonical_exec_identity(_strip_version(name)) == wanted
                    # Guards only a spelling approve cannot resolve: once a key resolves, this
                    # fallback is never reached, so no cell observes it directly (5055371353).
                    and _port(name) != _port(key)
                }
            )
            if ported:
                decl = _Unmatched(
                    "approve takes it only with its port; name it with its port", ported
                )
        if decl is not None:
            found[key] = decl
    return found


def _port(name: str) -> int | None:
    """The port *name* spells, ``None`` for none or a name that does not parse."""
    from apm_cli.models.apm_package import DependencyReference

    try:
        return DependencyReference.parse(_strip_version(name)).port
    except ValueError:
        return None


@dataclass(frozen=True)
class _Unmatched:
    """A key ``apm approve`` refuses to resolve to one package: why, and the candidates."""

    reason: str
    keys: list[str]


def approve_blocker(
    ctx: Any, key: str, decl: Any = None, *, denied: dict | None = None
) -> str | None:
    """The cause ``apm approve <key>`` exits 1, else ``None``: the one predicate (#7566).

    In approve's own order: a package only a personal grant names that is not installed
    here (*decl* ``None``; any other key with no declaration is judged by its denies), one the key cannot single out, installed bytes that differ
    from apm.lock.yaml, definitions approve cannot pin (:func:`pin_refusal`), a blocking
    org dependency policy (*denied*, from :func:`approval_policy_denials`), then a deny
    approving cannot lift (:func:`unliftable_deny`) on a type the package declares.
    Every printed approve remedy with known keys names a key only when this is ``None``.
    """
    if decl is None and _personal_grant_only(ctx, key):
        # A personal grant can name a package this scope never installs (5045313847);
        # a project grant names one this scope's install records, maybe later this run.
        where = "at user scope" if remedy_user_scope() else "in this project"
        return f"not installed {where}"
    if decl is None:
        layer = unliftable_deny(ctx, (key,), ALL_EXEC_TYPES)
        return deny_cause(layer) if layer else None
    if isinstance(decl, _Unmatched):
        return f"{decl.reason} ({', '.join(decl.keys)})"
    if not decl.content_verified:
        from apm_cli.core.remediation import INSTALLED_FILES_DIFFER

        step = INSTALLED_FILES_DIFFER.for_scope(user_scope=remedy_user_scope()).sentence()
        return f"installed files differ from apm.lock.yaml; not approved. {step}"
    refusal = pin_refusal(decl)
    if refusal is not None:
        return refusal
    if (denied or {}).get(_strip_version(decl.package_key)):
        return denied[_strip_version(decl.package_key)]
    layer = unliftable_deny(ctx, (decl.package_key, key), decl.exec_types)
    return deny_cause(layer) if layer else None


def _personal_grant_only(ctx: Any, key: str) -> bool:
    """Whether only the personal store (``--user``) grants *key*'s package, not ``apm.yml``."""
    wanted = canonical_exec_identity(_strip_version(key))

    def grants(store: str) -> bool:
        names = getattr(ctx, store, None) or {}
        return any(canonical_exec_identity(_strip_version(name)) == wanted for name in names)

    return grants("user_allow") and not grants("project_allow")


def pin_refusal(decl: Any, pins: list | None = None) -> str | None:
    """Why ``apm approve`` cannot pin *decl*'s installed definitions, else ``None``.

    The one check approve's recording (``_record_declaration``) and every printed
    approve remedy share (5045313791): a native plugin that runs files under
    ``.apm/`` or ``apm.yml`` (checked first, it is cheap), then an item with no
    fingerprint. *pins* are the package's pins when the caller has read them.
    """
    install_path = getattr(decl, "install_path", None)
    native = bool(getattr(decl, "native_plugin", False))
    if native and install_path:
        from .trust import apm_owned_reference

        reference = apm_owned_reference(Path(install_path))
        if reference is not None:
            return (
                f"{reference}; APM cannot pin files under .apm/ or apm.yml, so this plugin "
                "cannot be approved. Ask the publisher to move them."
            )
    if pins is None:
        from .trust import package_pins

        depth = getattr(decl, "depth", 1) or 1
        pins = (
            package_pins(Path(install_path), transitive=depth > 1, native=native)
            if install_path is not None
            else []
        )
    unpinnable = [pin for pin in pins if pin.fingerprint is None]
    if not unpinnable:
        return None
    return "; ".join(f"cannot pin {p.exec_type} '{p.item}': {p.error}" for p in unpinnable)


def native_pin_refusal(install_path: Path) -> str | None:
    """:func:`pin_refusal` for a native plugin root not read as a declaration yet."""
    from types import SimpleNamespace

    root = SimpleNamespace(native_plugin=True, install_path=str(install_path), depth=1)
    return pin_refusal(root)


def parked_trust_remedy(
    blocked: list[Any], recommend: Iterable[str], *, user_scope: bool, ctx: Any = None
) -> str:
    """The parked install summary's next step: ``Trust one:`` names the first parked
    package approve can pin (:func:`pin_refusal`) and no deny it cannot lift keeps out
    (:func:`unliftable_deny`, under the install's trust context *ctx*), else why none
    can be (#7566, 5054966385)."""
    from .executables_support import trust_remedy

    def blocker(decl: Any) -> str | None:
        refusal = pin_refusal(decl)
        if refusal is not None or ctx is None:
            return refusal
        layer = unliftable_deny(ctx, (decl.package_key,), decl.exec_types)
        return deny_cause(layer) if layer else None

    for decl in blocked:
        if blocker(decl) is None:
            return trust_remedy(decl.package_name, tuple(recommend), user_scope=user_scope)
    return f"{blocked[0].package_name}: {blocker(blocked[0])}"


def item_states(ctx: Any, decl: Any, pins: list) -> dict[tuple[str, str], str]:
    """Per-item approval state for display: approved, changed or not approved."""
    from .trust import TrustSubject, admit, admit_native_plugin, pinned_layer, plugin_pin

    keys = (decl.package_key, _strip_version(decl.package_key))
    states = {}
    if decl.native_plugin and decl.install_path:
        verdict = admit_native_plugin(ctx, keys, Path(decl.install_path))
        if verdict.allowed:
            state = "approved" if plugin_pin(ctx, keys) else "approved, any content"
        else:
            state = {
                "definition-changed": "changed since approval",
                "denied": "denied",
                "apm-owned-reference": f"cannot be approved: {verdict.detail}",
            }.get(str(verdict.reason), "not approved")
        return {(pin.exec_type, pin.item): state for pin in pins}
    for pin in pins:
        subject = TrustSubject(keys, pin.exec_type, pin.item, pin.fingerprint)
        verdict = admit(ctx, subject)
        if verdict.allowed:
            pinned = pinned_layer(ctx, subject) is not None
            states[(pin.exec_type, pin.item)] = "approved" if pinned else "approved, any content"
        elif verdict.reason == "definition-changed":
            states[(pin.exec_type, pin.item)] = "changed since approval"
        elif verdict.reason == "denied":
            states[(pin.exec_type, pin.item)] = "denied"
        else:
            states[(pin.exec_type, pin.item)] = "not approved"
    return states


def deny_cause(layer: str) -> str:
    """The true cause a deny in *layer* keeps a key out of the remedy."""
    return _DENY_CAUSES.get(layer, f"a deny ({layer}) approving cannot lift denies it")


def approvable_split(
    declarations: Iterable[Any], blocked: dict, denied: dict, refuses: Any, identity: Any
) -> tuple[list[Any], list[str], list[str]]:
    """``(approvable, layers, causes)`` for approve's printed commands (#7371).

    The *declarations* no deny holds (*blocked* by layer, *denied* by org dependency
    policy) and approve does not *refuse*; the layers holding the rest, which
    approving cannot lift; and one line per held package naming why (5004059840):
    the policy's reason, which already says so, else the cause of its deny.
    """
    declarations = list(declarations)
    held = set(blocked) | {id(d) for d in declarations if refuses(d)}
    approvable = [d for d in declarations if id(d) not in held and identity(d) not in denied]
    layers = set(blocked.values()) | ({"org policy"} if denied else set())
    causes = [
        f"{identity(d)}: {denied[identity(d)]}"
        if identity(d) in denied
        else f"{identity(d)}: {deny_cause(blocked[id(d)])}; approving cannot lift it."
        for d in declarations
        if identity(d) in denied or id(d) in blocked
    ]
    return approvable, sorted(layers), causes


def unliftable_deny(
    ctx: Any, keys: Iterable[str], exec_types: Iterable[str], *, user_store=False
) -> str | None:
    """The layer of a deny an ``apm approve`` of *keys* cannot lift, else ``None``.

    The one liftability predicate (#7371, #7541): approve's refusal, its printed
    commands, install's pin hint and audit's trust hint read it. Approving clears a
    deny of these keys in the store it writes (``apm.yml``, or ``--user``); a deny
    in any other layer (org, the other store) stays and wins.
    """
    from dataclasses import replace

    from .executables_support import store_denies_for

    keys = list(keys)
    store = "user_deny" if user_store else "project_deny"
    denies = getattr(ctx, store)
    replaced = getattr(ctx, "replaced_names", None) or {}
    lifted = {
        entry
        for key in keys
        for entry in store_denies_for(denies, key, replaced.get(_strip_version(key), ()))
    }
    kept = {key: value for key, value in denies.items() if key not in lifted}
    lifted = replace(ctx, gate_enabled=True, **{store: kept})
    for key in keys:
        for exec_type in exec_types:
            decision = resolve_exec_decision(lifted, key, exec_type)
            if decision.trust_state == TRUST_DENIED:
                return decision.deciding_layer
    return None


def approve_keys_command(keys: Iterable[str], *, user_scope: bool | None = None) -> str | None:
    """The one concrete ``apm approve`` naming *keys*, or ``None`` with none (#7371, #7541).

    Every printed approve remedy whose package keys are known renders through here:
    shell-quoted keys, ``-g`` at user scope (*user_scope*, else the running command's
    bound scope), never a ``<package>`` template. Callers leave out a key approving
    cannot pin (a deny it cannot lift), so the command runs verbatim.
    """
    from apm_cli.core.remediation import scoped_command

    from .trust import _shell_argument, approve_command

    unique = list(dict.fromkeys(keys))
    if not unique:
        return None
    command = approve_command(unique[0]) + "".join(f" {_shell_argument(k)}" for k in unique[1:])
    return scoped_command(command, user_scope=user_scope)


def not_found_message(declarations: Iterable[Any], pkg: str, *, user_scope: bool = False) -> str:
    """Name the ported package a port-less name almost matched (#3967).

    Grants never fall back across ports, so the message points at the exact
    key to use instead of guessing.
    """
    from dataclasses import replace

    from apm_cli.models.dependency.reference import DependencyReference

    try:
        wanted = DependencyReference.parse(pkg).get_unique_key()
    except ValueError:
        return f"{pkg}: not found in installed packages"
    ported = []
    for decl in declarations:
        try:
            ref = DependencyReference.parse(decl.package_key)
        except ValueError:
            continue
        if ref.port is not None and replace(ref, port=None).get_unique_key() == wanted:
            ported.append(decl.package_key)
    if not ported:
        return f"{pkg}: not found in installed packages"
    from .trust import approve_command

    keys = " or ".join(f"'{approve_command(key, user_scope=user_scope)}'" for key in sorted(ported))
    return f"{pkg}: not found in installed packages; it is installed with a port, run {keys}"


def untrusted_remedy(
    untrusted: list[str], exec_policy: Any, *, policy: Any = None
) -> tuple[str, dict[str, str]]:
    """The remedy sentence for required executables left untrusted, and each package's reason.

    The concrete command names the keys ``apm approve`` accepts (:func:`approve_blockers`
    over the complete org *policy*); each other key is reported with its cause (#7541, #7566).
    """
    if not untrusted:
        return "", {}
    if policy is None:
        from types import SimpleNamespace

        policy = SimpleNamespace(executables=exec_policy)
    causes = approve_blockers(untrusted, policy)
    liftable = [pkg for pkg in untrusted if causes.get(pkg) is None]
    command = approve_keys_command(liftable, user_scope=remedy_user_scope())
    remedy = (
        f"Trust them to deploy: `{command}`."
        if command
        else "Approving cannot trust them yet: "
        + "; ".join(f"{pkg}: {causes[pkg]}" for pkg in untrusted)
        + "."
    )
    if any(pkg in set(exec_policy.recommend or ()) for pkg in untrusted):
        remedy += " Org-recommended packages can be bulk-trusted with `apm approve --recommended`."
    reasons = {
        pkg: f"trust it with `{approve_keys_command([pkg], user_scope=remedy_user_scope())}`"
        if pkg in liftable
        else causes[pkg]
        for pkg in untrusted
    }
    return remedy, reasons


def approval_policy_denials(
    manifest: Path,
    declarations: Iterable[Any],
    policy: Any,
    *,
    bundles: Iterable[Any] = (),
) -> dict[str, str]:
    """``{identity: reason}`` for each of *declarations* a blocking org dependency policy denies.

    A dependency the deny list matches, or one outside a configured allow list,
    is named with that check. The same dependency check install, compile and
    audit apply (:func:`~apm_cli.install.exec_gate.policy_denied_dependencies`),
    under the same enforcement: ``block`` denies, ``warn`` and ``off`` admit.
    A no-lockfile scan uses a matching root-manifest reference when available;
    otherwise restrictions fail closed because the source cannot be verified.
    """
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.exec_gate import policy_denied_dependencies

    declarations = list(declarations)
    if getattr(policy, "enforcement", "block") != "block":
        return {}
    dependency_policy = getattr(policy, "dependencies", None)
    allow = getattr(dependency_policy, "allow", None)
    deny = getattr(dependency_policy, "deny", ()) or ()
    if allow is None and not deny:
        return {}

    keyed = [decl for decl in declarations if decl.lock_key]
    lockfile = LockFile.read(get_lockfile_path(manifest.parent)) if keyed else None
    locked = (
        {dep.get_unique_key(): dep for dep in lockfile.get_package_dependencies()}
        if lockfile is not None
        else {}
    )
    subjects = []
    denied = {}
    for declaration in declarations:
        dependency = locked.get(declaration.lock_key) if declaration.lock_key else None
        reference = (
            dependency.to_dependency_ref()
            if dependency is not None
            else _unlocked_dependency_ref(manifest, declaration)
        )
        identity = _strip_version(declaration.package_key)
        if reference is None:
            denied[identity] = "org policy: no authoritative dependency reference is available"
        else:
            subjects.append((identity, reference))
    denied.update(policy_denied_dependencies(subjects, policy))
    from apm_cli.policy.matcher import dependency_policy_subject

    bundle_names = []
    bundle_packages = []
    bundles_without_subjects = []
    bundles_without_packages: list[str] = []
    for bundle in bundles:
        policy_subjects = bundle.policy_subjects
        if policy_subjects is None:
            bundles_without_subjects.append(bundle)
            continue
        bundle_names.extend(
            (dependency_policy_subject(reference), reference) for reference in policy_subjects.names
        )
        bundle_packages.extend(
            (dependency_policy_subject(reference), reference)
            for reference in policy_subjects.packages
        )
        if not policy_subjects.packages and allow is not None:
            bundle_identity = (
                dependency_policy_subject(policy_subjects.names[0])
                if policy_subjects.names
                else bundle.approval_key
            )
            bundles_without_packages.append(bundle_identity)
    denied_names = policy_denied_dependencies(bundle_names, policy)
    denied.update(
        {
            identity: reason
            for identity, reason in denied_names.items()
            if "denied by pattern" in reason
        }
    )
    denied.update(policy_denied_dependencies(bundle_packages, policy))
    for bundle in bundles_without_subjects:
        denied[bundle.approval_key] = (
            "org policy: no authoritative dependency references are available"
        )
    for identity in bundles_without_packages:
        denied[identity] = "org policy: bundle records no packages for dependencies.allow to match"
    reasons = {}
    for identity, reason in denied.items():
        detail = reason.removeprefix("org policy: ")
        check = (
            "dependency-denylist"
            if "denied by pattern" in detail or allow is None
            else "dependency-allowlist"
        )
        remedy = (
            "reinstall the bundle to refresh its policy subjects"
            if "no authoritative dependency references" in detail
            else "ask its owner to change apm-policy.yml"
        )
        reasons[identity] = (
            f"denied by org policy ({check}: {detail}); approving cannot lift it: {remedy}"
        )
    return reasons


def _unlocked_dependency_ref(manifest: Path, declaration: Any) -> Any:
    """Resolve a no-lockfile declaration only from its matching root dependency entry."""
    if declaration.install_path is None:
        return None
    from apm_cli.models.apm_package import APMPackage

    try:
        package = APMPackage.from_apm_yml(manifest, create_config=False)
        installed_path = Path(declaration.install_path).resolve()
        modules_path = manifest.parent / "apm_modules"
        references = {}
        from apm_cli.models.dependency.replacement import project_manifest_dependencies

        for reference in project_manifest_dependencies(package, modules_dir=modules_path):
            try:
                candidate_path = reference.ownership_reference.get_install_path(
                    modules_path
                ).resolve()
            except (OSError, ValueError):
                continue
            if candidate_path == installed_path:
                references[reference.get_unique_key()] = reference
    except (OSError, ValueError):
        return None
    return next(iter(references.values())) if len(references) == 1 else None
