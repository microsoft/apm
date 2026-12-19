"""Policy inheritance: resolve and merge policy chains.

Supports three-level chains: enterprise hub -> org -> repo.
Each level can tighten but never relax the parent.

extends: values:
- "org"              -> same org's policy repo (.github, .apm, or _apm)
- "<owner>/<repo>"   -> cross-org reference (enterprise policy hub)
- "https://..."      -> direct URL
"""

from __future__ import annotations

from dataclasses import replace

from .schema import (
    ApmPolicy,
    AuditPolicy,
    BinDeployPolicy,
    CompilationPolicy,
    CompilationStrategyPolicy,
    CompilationTargetPolicy,
    DependencyPolicy,
    ExecutablesPolicy,
    IntegrityPolicy,
    ManifestPolicy,
    MarketplacePolicy,
    McpPolicy,
    McpTransportPolicy,
    PolicyCache,
    RegistrySourcePolicy,
    ScannerGovernance,
    SecurityPolicy,
    UnmanagedFilesPolicy,
)

MAX_CHAIN_DEPTH = 5

# Escalation ladders -- index = severity, higher is stricter.
_ENFORCEMENT_LEVELS = {"off": 0, "warn": 1, "block": 2}
_FETCH_FAILURE_LEVELS = {"warn": 0, "block": 1}
_RESOLUTION_LEVELS = {"project-wins": 0, "policy-wins": 1, "block": 2}
_SELF_DEFINED_LEVELS = {"allow": 0, "warn": 1, "deny": 2}
_UNMANAGED_ACTION_LEVELS = {"ignore": 0, "warn": 1, "deny": 2}
_SCRIPTS_LEVELS = {"allow": 0, "deny": 1}
_AUDIT_ON_INSTALL_LEVELS = {"off": 0, "warn": 1, "block": 2}


class PolicyInheritanceError(Exception):
    """Raised when policy inheritance chain is invalid."""

    pass


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def merge_policies(parent: ApmPolicy, child: ApmPolicy) -> ApmPolicy:
    """Merge a child policy with its parent.

    The child can TIGHTEN but never RELAX the parent's constraints.
    """
    return ApmPolicy(
        name=child.name or parent.name,
        version=child.version or parent.version,
        extends=None,  # resolved, no longer needed
        enforcement=_merge_enforcement(parent.enforcement, child.enforcement),
        fetch_failure=_merge_fetch_failure(parent.fetch_failure, child.fetch_failure),
        cache=_merge_cache(parent.cache, child.cache),
        dependencies=_merge_dependencies(parent.dependencies, child.dependencies),
        mcp=_merge_mcp(parent.mcp, child.mcp),
        compilation=_merge_compilation(parent.compilation, child.compilation),
        manifest=_merge_manifest(parent.manifest, child.manifest),
        unmanaged_files=_merge_unmanaged_files(parent.unmanaged_files, child.unmanaged_files),
        registry_source=_merge_registry_source(parent.registry_source, child.registry_source),
        marketplace=MarketplacePolicy(
            allow=_intersect_allow(parent.marketplace.allow, child.marketplace.allow)
        ),
        security=_merge_security(parent.security, child.security),
        bin_deploy=_merge_bin_deploy(parent.bin_deploy, child.bin_deploy),
        executables=_merge_executables(parent.executables, child.executables),
    )


def resolve_policy_chain(policies: list[ApmPolicy], sources: list[str] | None = None) -> ApmPolicy:
    """Merge an ordered policy list [root, ..., leaf] left-to-right.

    *sources* (one per policy) name each layer's unmanaged-files rule, so a
    floor's findings name the policy that flags them (#7091).

    Raises ``PolicyInheritanceError`` if the chain exceeds
    ``MAX_CHAIN_DEPTH``.
    """
    if not policies:
        return ApmPolicy()

    chain_refs = [p.extends or p.name or f"<policy-{i}>" for i, p in enumerate(policies)]
    validate_chain_depth(chain_refs)
    if sources is not None and len(sources) == len(policies):
        from .discovery_support import _redact_policy_ref

        # A layer that is itself a composed chain (it has floors) may owe its action
        # to a deeper layer: it stays unattributed, never named wrongly.
        policies = [
            p
            if p.unmanaged_files.floors
            else replace(p, unmanaged_files=with_origin(p.unmanaged_files, _redact_policy_ref(src)))
            for p, src in zip(policies, sources, strict=True)
        ]

    result = policies[0]
    for child in policies[1:]:
        result = merge_policies(result, child)
    return result


def validate_chain_depth(chain: list[str]) -> None:
    """Raise ``PolicyInheritanceError`` if *chain* exceeds ``MAX_CHAIN_DEPTH``."""
    if len(chain) > MAX_CHAIN_DEPTH:
        raise PolicyInheritanceError(
            f"Policy chain depth {len(chain)} exceeds maximum of {MAX_CHAIN_DEPTH}"
        )


def detect_cycle(visited: list[str], next_ref: str) -> bool:
    """Return ``True`` if *next_ref* would create a cycle."""
    return next_ref in visited


# ---------------------------------------------------------------------------
# Scalar escalation helpers
# ---------------------------------------------------------------------------


def _escalate(levels: dict[str, int], parent_val: str, child_val: str) -> str:
    """Return the stricter of two values on an escalation ladder.

    Raises ``PolicyInheritanceError`` for unknown values -- validated
    policies should never reach this, but failing loudly is safer than
    silently downgrading enforcement.
    """
    if parent_val not in levels:
        raise PolicyInheritanceError(f"Unknown escalation value: {parent_val!r}")
    if child_val not in levels:
        raise PolicyInheritanceError(f"Unknown escalation value: {child_val!r}")
    p = levels[parent_val]
    c = levels[child_val]
    target = max(p, c)
    for name, rank in levels.items():
        if rank == target:
            return name
    return parent_val  # pragma: no cover -- defensive fallback


# ---------------------------------------------------------------------------
# Section merges
# ---------------------------------------------------------------------------


def _merge_enforcement(parent: str, child: str) -> str:
    return _escalate(_ENFORCEMENT_LEVELS, parent, child)


def _merge_fetch_failure(parent: str, child: str) -> str:
    """Escalate fetch_failure on the warn < block ladder (tighten, never relax)."""
    return _escalate(_FETCH_FAILURE_LEVELS, parent, child)


def _merge_registry_source(
    parent: RegistrySourcePolicy, child: RegistrySourcePolicy
) -> RegistrySourcePolicy:
    """Merge registry-source policy: required registries union, restrict-only.

    ``require`` is union-merged like other require lists -- a child can add
    mandated registries but never drop a parent's. ``allow_non_registry`` is
    AND-merged so once any ancestor blocks non-registry sources (``False``),
    a child cannot relax it back to ``True``.
    """
    return RegistrySourcePolicy(
        require=_union(parent.require, child.require),
        allow_non_registry=parent.allow_non_registry and child.allow_non_registry,
    )


def _merge_bin_deploy(parent: BinDeployPolicy, child: BinDeployPolicy) -> BinDeployPolicy:
    """Merge bin/ deployment policy: restrict-only.

    ``deny_all`` OR-merges so any ancestor's kill-switch (``True``) sticks;
    ``deny`` is union-merged so a child can add packages but never drop a
    parent's denied entries.
    """
    return BinDeployPolicy(
        deny_all=parent.deny_all or child.deny_all,
        deny=_union(parent.deny, child.deny),
    )


def _merge_executables(parent: ExecutablesPolicy, child: ExecutablesPolicy) -> ExecutablesPolicy:
    """Merge the executable-trust policy block: tighten-only ratchet (#1873).

    ``deny_all`` OR-merges so any ancestor's kill-switch (``True``) sticks;
    ``deny``/``require``/``recommend``/``enforce`` union-merge so a child can
    add packages but never drop a parent's. ``recommend`` growing the vetted
    set is safe (it is user-overridable); ``enforce`` is union-merged for v2
    but in v1 the resolver degrades it to ``recommend`` with no force path.
    """
    return ExecutablesPolicy(
        deny_all=parent.deny_all or child.deny_all,
        deny=_union(parent.deny, child.deny),
        require=_union(parent.require, child.require),
        recommend=_union(parent.recommend, child.recommend),
        enforce=_union(parent.enforce, child.enforce),
    )


def _merge_cache(parent: PolicyCache, child: PolicyCache) -> PolicyCache:
    return PolicyCache(ttl=min(parent.ttl, child.ttl))


def _merge_dependencies(parent: DependencyPolicy, child: DependencyPolicy) -> DependencyPolicy:
    return DependencyPolicy(
        deny=_merge_list_field(parent.deny, child.deny),
        allow=_intersect_allow(parent.allow, child.allow),
        require=_merge_list_field(parent.require, child.require),
        require_resolution=_escalate(
            _RESOLUTION_LEVELS, parent.require_resolution, child.require_resolution
        ),
        max_depth=min(parent.max_depth, child.max_depth),
        # Strict-wins: once a parent (org) policy enables the pin
        # requirement, a child cannot relax it. This matches
        # ``allow``/``deny``/``require`` semantics where the child can
        # only narrow, never broaden.
        require_pinned_constraint=parent.require_pinned_constraint
        or child.require_pinned_constraint,
    )


def _merge_mcp(parent: McpPolicy, child: McpPolicy) -> McpPolicy:
    return McpPolicy(
        deny=_union(parent.deny, child.deny),
        allow=_intersect_allow(parent.allow, child.allow),
        transport=McpTransportPolicy(
            allow=_intersect_allow(parent.transport.allow, child.transport.allow),
        ),
        self_defined=_escalate(_SELF_DEFINED_LEVELS, parent.self_defined, child.self_defined),
        trust_transitive=(
            None
            if parent.trust_transitive is None and child.trust_transitive is None
            else bool(parent.trust_transitive) and bool(child.trust_transitive)
        ),
        # Strict-wins, like dependencies.require_pinned_constraint: a child cannot relax it.
        require_pinned_version=parent.require_pinned_version or child.require_pinned_version,
    )


def _merge_compilation(parent: CompilationPolicy, child: CompilationPolicy) -> CompilationPolicy:
    return CompilationPolicy(
        target=CompilationTargetPolicy(
            allow=_intersect_allow(parent.target.allow, child.target.allow),
            enforce=parent.target.enforce or child.target.enforce,
        ),
        strategy=CompilationStrategyPolicy(
            enforce=parent.strategy.enforce or child.strategy.enforce,
        ),
        source_attribution=parent.source_attribution or child.source_attribution,
    )


def _merge_content_types(parent: dict | None, child: dict | None) -> dict | None:
    """Tighten-only merge of ``manifest.content_types``, by kind.

    ``instruction`` and ``instructions`` agree (the parent's spelling is kept);
    an absent allow stays absent (unrestricted), distinct from an explicit [].
    """
    from .content_types_check import content_kind

    if parent is None and child is None:
        return None
    child_allow = _extract_ct_allow(child)
    merged = _extract_ct_allow(parent)
    if merged is None:
        merged = child_allow
    elif child_allow is not None:
        child_kinds = {content_kind(item) for item in child_allow}
        merged = tuple(item for item in merged if content_kind(item) in child_kinds)
    return {"allow": list(merged)} if merged is not None else {}


def _merge_manifest(parent: ManifestPolicy, child: ManifestPolicy) -> ManifestPolicy:
    return ManifestPolicy(
        required_fields=_union(parent.required_fields, child.required_fields),
        scripts=_escalate(_SCRIPTS_LEVELS, parent.scripts, child.scripts),
        content_types=_merge_content_types(parent.content_types, child.content_types),
        require_explicit_includes=parent.require_explicit_includes
        or child.require_explicit_includes,
        require_explicit_targets=parent.require_explicit_targets or child.require_explicit_targets,
    )


def _coerce_unmanaged_action_for_escalate(value: str | None) -> str:
    """Treat ``None`` as the weakest rung when comparing two concrete opinions."""
    return "ignore" if value is None else value


def _coerce_unmanaged_directories_for_union(value: tuple[str, ...] | None) -> tuple[str, ...]:
    return () if value is None else value


def _merge_unmanaged_files(
    parent: UnmanagedFilesPolicy, child: UnmanagedFilesPolicy
) -> UnmanagedFilesPolicy:
    """Merge unmanaged-files policy; omitted child block is transparent (#1198)."""
    if child.action is None and child.directories is None and child.exclude is None:
        return parent

    if child.action is None:
        eff_action_raw = parent.action
    else:
        eff_action_raw = _escalate(
            _UNMANAGED_ACTION_LEVELS,
            _coerce_unmanaged_action_for_escalate(parent.action),
            child.action,
        )

    if child.directories is None:
        eff_dirs = parent.directories
    else:
        eff_dirs = _union(
            _coerce_unmanaged_directories_for_union(parent.directories),
            child.directories,
        )

    if child.exclude is None:
        eff_exclude = parent.exclude
    else:
        eff_exclude = _union(parent.exclude or (), child.exclude)

    eff_action = eff_action_raw if eff_action_raw is not None else "ignore"
    eff_dirs_out: tuple[str, ...] = () if eff_dirs is None else eff_dirs

    # Tighten-only (#7084): the parent stays a floor the checks evaluate on its own.
    floors = parent.floors
    if parent.effective_action in ("warn", "deny"):
        floors = (*floors, with_origin(replace(parent), parent.origin))
    # A child that is itself a resolved chain (an explicit or admin source) keeps its own.
    floors = (*floors, *child.floors)
    merged = UnmanagedFilesPolicy(action=eff_action, directories=eff_dirs_out, exclude=eff_exclude)
    # The layer whose action wins names the rule (#7091); a tie stays with the parent.
    sets_action = child.action is not None and child.action == eff_action_raw != parent.action
    return with_origin(with_floors(merged, floors), child.origin if sets_action else parent.origin)


def with_floors(rule: UnmanagedFilesPolicy, floors: tuple) -> UnmanagedFilesPolicy:
    """A copy of *rule* carrying the ancestor floor chain (#7084); the one writer."""
    copy = replace(rule)
    if floors:
        object.__setattr__(copy, "floors", tuple(floors))
    if rule.origin:
        object.__setattr__(copy, "origin", rule.origin)
    return copy


def with_origin(rule: UnmanagedFilesPolicy, origin: str | None) -> UnmanagedFilesPolicy:
    """A copy of *rule* naming the policy layer that set its action (#7091); the one writer."""
    copy = with_floors(rule, rule.floors)
    if origin:
        object.__setattr__(copy, "origin", origin)
    return copy


def _merge_security(parent: SecurityPolicy, child: SecurityPolicy) -> SecurityPolicy:
    """Merge the security section: audit tightens but never relaxes.

    ``on_install`` escalates on the off < warn < block ladder with
    None-transparency (``None`` means "no opinion"; the other side flows
    through).  ``external`` (required scanners) is union-merged like other
    require lists -- a child can add scanners but not drop a parent's.
    """
    p, c = parent.audit, child.audit
    if p.on_install is None:
        on_install = c.on_install
    elif c.on_install is None:
        on_install = p.on_install
    else:
        on_install = _escalate(_AUDIT_ON_INSTALL_LEVELS, p.on_install, c.on_install)
    return SecurityPolicy(
        audit=AuditPolicy(
            on_install=on_install,
            external=_merge_list_field(p.external, c.external),
            scanners=_merge_scanners(p.scanners, c.scanners),
            # Tighten-not-relax: OR-merge keeps a parent True even when a child
            # is silent (False default), and lets a child tighten an off parent.
            fail_on_drift=p.fail_on_drift or c.fail_on_drift,
        ),
        integrity=IntegrityPolicy(
            require_hashes=parent.integrity.require_hashes or child.integrity.require_hashes,
        ),
    )


def _merge_scanners(
    parent: tuple[tuple[str, ScannerGovernance], ...] | None,
    child: tuple[tuple[str, ScannerGovernance], ...] | None,
) -> tuple[tuple[str, ScannerGovernance], ...] | None:
    """Merge per-scanner governance: union of names; ``allow_args`` AND-merged.

    Restrict-only -- any ancestor forbidding args (``allow_args=False``) wins,
    so a child can tighten but never relax a parent's kill-switch. ``None``
    means "no opinion" and flows through transparently.
    """
    if parent is None and child is None:
        return None
    p_map = dict(parent or ())
    c_map = dict(child or ())
    merged: list[tuple[str, ScannerGovernance]] = []
    seen: set[str] = set()
    for name in list(p_map) + [n for n in c_map if n not in p_map]:
        if name in seen:
            continue
        seen.add(name)
        merged.append((name, _merge_governance(p_map.get(name), c_map.get(name))))
    return tuple(merged)


def _merge_governance(
    parent: ScannerGovernance | None,
    child: ScannerGovernance | None,
) -> ScannerGovernance:
    """AND-merge two governance blocks (``allow_args=False`` always wins).

    ``None`` is "no opinion" and flows through transparently; ``False``
    (forbid args) beats ``True`` so an org floor can never be relaxed.
    """
    p_allow = parent.allow_args if parent is not None else None
    c_allow = child.allow_args if child is not None else None
    if p_allow is False or c_allow is False:
        allow_args: bool | None = False
    elif p_allow is None and c_allow is None:
        allow_args = None
    else:
        allow_args = True
    return ScannerGovernance(allow_args=allow_args)


# ---------------------------------------------------------------------------
# List helpers
# ---------------------------------------------------------------------------


def _merge_list_field(
    parent: tuple[str, ...] | None,
    child: tuple[str, ...] | None,
) -> tuple[str, ...] | None:
    """Merge a deny/require list field with None-transparency and union.

    * ``child is None``  -- no opinion; parent flows through (transparent).
    * ``child`` is empty -- adds no entries; parent restrictions remain.
    * both truthy        -- union; child entries are added to parent entries
      (deduped, parent order preserved).

    Always returns a ``tuple`` or ``None``; never a bare list.
    """
    if child is None:
        # Transparent: parent flows through.  Normalise to tuple if non-None
        # so callers always receive a uniform type regardless of how parent
        # was constructed in tests (list vs tuple).
        return _union((), parent) if parent is not None else None
    if not child:
        return _union((), parent) if parent is not None else ()
    if parent is None or not parent:
        return _union((), child)  # parent has nothing; child wins
    return _union(parent, child)  # both have values: union


def _union(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[str, ...]:
    """Deduplicated union preserving first-seen order."""
    seen: set[str] = set()
    result: list[str] = []
    for item in (*a, *b):
        if item not in seen:
            seen.add(item)
            result.append(item)
    return tuple(result)


def _intersect_allow(
    parent: tuple[str, ...] | None,
    child: tuple[str, ...] | None,
) -> tuple[str, ...] | None:
    """Intersect two allow-lists (tighten-only).

    * ``None`` means "no opinion" (transparent in merge).
    * ``()`` means "explicitly allow nothing".
    * ``(...)`` means "allow only matching patterns".

    Rules:
    * Parent ``None`` -> child decides.
    * Child ``None`` -> parent decides.
    * Both non-None -> intersection (order follows parent).
    """
    if parent is None:
        return child
    if child is None:
        return parent
    child_set = set(child)
    return tuple(item for item in parent if item in child_set)


def _extract_ct_allow(content_types: dict | None) -> tuple[str, ...] | None:
    """Extract allow list from a content_types dict, preserving None semantics."""
    if content_types is None:
        return None
    allow_val = content_types.get("allow")
    if allow_val is None:
        return None
    if isinstance(allow_val, (list, tuple)):
        return tuple(allow_val)
    return None


def floors_to_cache(policy: ApmPolicy) -> list[dict]:
    """The unmanaged-files floor chain (#7084) as the cache sidecar records it."""
    return [
        {
            "action": f.action,
            "directories": list(f.directories or ()),
            "exclude": f.exclude,
            **({"source": f.origin} if f.origin else {}),
        }
        for f in policy.unmanaged_files.floors
    ]


def with_cached_floors(policy: ApmPolicy, raw: object) -> ApmPolicy:
    """Restore the floor chain a cached merged policy was written with (#7084)."""
    if not isinstance(raw, list) or not raw:
        return policy
    floors = tuple(
        with_origin(
            UnmanagedFilesPolicy(
                action=entry.get("action"),
                directories=tuple(entry.get("directories") or ()),
                exclude=None if entry.get("exclude") is None else tuple(entry["exclude"]),
            ),
            entry.get("source") if isinstance(entry.get("source"), str) else None,
        )
        for entry in raw
        if isinstance(entry, dict)
    )
    return replace(policy, unmanaged_files=with_floors(policy.unmanaged_files, floors))
