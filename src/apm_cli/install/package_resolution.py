"""Helpers for install-time package reference resolution (structured apm.yml entries).

Extracted from ``apm_cli.commands.install`` to keep the command module smaller.
Call sites pass ``dependency_reference_cls`` and GitLab resolver callables so
tests that patch ``apm_cli.commands.install.DependencyReference`` and
``_try_resolve_gitlab_direct_shorthand`` keep working.
"""

from __future__ import annotations

import builtins
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any, NamedTuple

from apm_cli.install import registry_wiring
from apm_cli.install.gitlab_resolver import _GITLAB_DIRECT_SHORTHAND_UNRESOLVED
from apm_cli.models.dependency.reference_support import (
    WebSourceUrl,
    parse_web_source_url,
    source_preview,
    split_tree_tail,
)
from apm_cli.models.dependency.subsets import (
    SKILL_SELECT_ALL,
    SKILL_SELECT_NONE,
    SkillTargetSelection,
    skill_subset_selects_all,
    union_selection_names,
)
from apm_cli.utils.credential_rendering import redact_source_echo
from apm_cli.utils.github_host import build_ssh_url

GIT_PARENT_USER_SCOPE_ERROR = (
    "git: parent dependencies are not supported at user scope. "
    "Use project scope or specify explicit git URL."
)


def dependency_reference_to_yaml_entry(dep_ref: Any) -> dict:
    """Serialize a structured dependency reference for ``apm.yml`` storage.

    A registry-sourced reference (a catalog entry routed to a registry) keeps
    its registry form; it is never rewritten as a ``git:`` entry (#4009).
    """
    if getattr(dep_ref, "source", None) == "registry":
        return dep_ref.to_apm_yml_entry()
    git_url = dep_ref.to_github_url()
    if dep_ref.explicit_scheme == "ssh":
        git_url = build_ssh_url(
            dep_ref.host,
            dep_ref.repo_url,
            port=dep_ref.port,
            user=dep_ref.ssh_user or "git",
        )
    entry = {"git": git_url}
    if dep_ref.virtual_path:
        entry["path"] = dep_ref.virtual_path
    if dep_ref.reference:
        entry["ref"] = dep_ref.reference
    if dep_ref.alias:
        entry["alias"] = dep_ref.alias
    if getattr(dep_ref, "skill_exclude", None) is not None:
        entry["skills"] = {"exclude": sorted(dep_ref.skill_exclude)}
    elif getattr(dep_ref, "skill_subset", None):
        entry["skills"] = sorted(dep_ref.skill_subset)
    if getattr(dep_ref, "target_subset", None):
        entry["targets"] = sorted(dep_ref.target_subset)
    if getattr(dep_ref, "is_insecure", False):
        entry["allow_insecure"] = bool(getattr(dep_ref, "allow_insecure", False))
    return entry


def resolve_parsed_dependency_reference(
    package: str,
    marketplace_dep_ref: Any | None,
    *,
    dependency_reference_cls: Any,
    try_resolve_gitlab_direct_shorthand: Callable[..., Any],
    auth_resolver: Any,
    verbose: bool,
    resolve_artifactory_boundary: Callable[..., Any] | None = None,
    logger: Any = None,
    allow_insecure: bool = False,
) -> tuple[Any, bool]:
    """Parse or probe *package* into a ``DependencyReference``.

    Returns ``(dep_ref, direct_virtual_resolved)`` where the second flag is
    True when the dep should be persisted as a structured ``git:`` + ``path:``
    entry in ``apm.yml`` (the canonical shorthand cannot round-trip the probed
    boundary).  The two probe paths gate this flag differently:

    * **GitLab shorthand** -- True only when the resolved ref is a virtual
      package (``is_virtual and virtual_path``); a probe that lands on a bare
      repo with no virtual path stays in canonical shorthand form.
    * **Artifactory boundary** -- True whenever the probe rebuilt the ref
      (parse-time guess differed from the proxy-verified split); a probe that
      merely confirms the parse-time boundary keeps the original ref so
      apm.yml stays in its existing shape.

    For Artifactory deps the optional ``resolve_artifactory_boundary`` is
    authoritative: it returns the proxy-verified boundary or raises -- there
    is no silent fallback to the parse-time guess.

    Raises:
        ValueError: When GitLab or Artifactory probing fails to resolve.
    """
    web_source = parse_web_source_url(package) if marketplace_dep_ref is None else None
    if web_source is not None:
        # A forge web URL (tree page, Azure Repos query) is always persisted
        # as a structured git + path + ref entry: a GitLab subgroup boundary
        # cannot round-trip through the canonical shorthand.
        if web_source.tree_tail:
            web_source = resolve_tree_url_split(
                web_source,
                dependency_reference_cls=dependency_reference_cls,
                auth_resolver=auth_resolver,
                allow_insecure=allow_insecure,
            )
        return dependency_reference_cls.from_web_source(web_source), True
    dep_ref = (
        marketplace_dep_ref
        if marketplace_dep_ref is not None
        else dependency_reference_cls.parse(package)
    )
    if (
        marketplace_dep_ref is None
        and dependency_reference_cls.needs_gitlab_direct_shorthand_probing(package, dep_ref)
    ):
        resolved = try_resolve_gitlab_direct_shorthand(
            package,
            auth_resolver,
            verbose=verbose,
        )
        if resolved is None:
            raise ValueError(_GITLAB_DIRECT_SHORTHAND_UNRESOLVED)
        dep_ref = resolved
        direct_virtual_resolved = bool(dep_ref.is_virtual and dep_ref.virtual_path)
        return dep_ref, direct_virtual_resolved
    if marketplace_dep_ref is None and resolve_artifactory_boundary is not None:
        # The resolver decides its own applicability -- it short-circuits for
        # deps that don't route through the Artifactory proxy.  When it rebuilds
        # the dep_ref, the canonical shorthand can't round-trip the verified
        # boundary, so persist as a structured ``git:`` + ``path:`` entry.
        resolved = resolve_artifactory_boundary(
            package,
            auth_resolver,
            verbose=verbose,
            dep_ref=dep_ref,
            logger=logger,
        )
        if resolved is not dep_ref:
            return resolved, True
    return dep_ref, False


POLICY_DENIED = "policy-denied"


def origin_contact_refusal(dep_ref: Any, *, allow_insecure: bool) -> str | None:
    """Why APM may not contact *dep_ref*'s git origin yet, or ``None``.

    The pre-network refusals of a plain ``apm install <source>``, in its order:
    plain HTTP without ``--allow-insecure``, a policy-denied identity, and
    registry-only mode (no direct git egress). A caller that must contact the
    origin before that path runs (the tree-URL ref split) asks here first.
    """
    from apm_cli.deps.egress_route import EgressSurface, is_refused
    from apm_cli.install.insecure_policy import (
        _format_insecure_dependency_requirements,
        _get_insecure_dependency_url,
    )
    from apm_cli.policy.install_preflight import identity_policy_refuses

    if dep_ref.is_insecure and not allow_insecure:
        return _format_insecure_dependency_requirements(_get_insecure_dependency_url(dep_ref))
    if identity_policy_refuses(dep_ref):
        return POLICY_DENIED
    if is_refused(EgressSurface.SOURCE_ENUMERATION):
        return (
            "registry-only mode (PROXY_REGISTRY_ONLY) allows no direct git listing to read "
            "where the ref ends; use the object form 'git:' + 'ref:' + 'path:'"
        )
    return None


def resolve_tree_url_split(
    source: WebSourceUrl,
    *,
    dependency_reference_cls: Any,
    auth_resolver: Any,
    allow_insecure: bool = False,
) -> WebSourceUrl:
    """Split ``tree/<ref>/<path>`` at the longest ref one remote listing advertises.

    Every pre-network refusal (``origin_contact_refusal``) runs first, so a
    refused source is never contacted. The listing goes to the URL's own host
    with that host's credentials, through the run's listing memo, so resolving
    the chosen ref later in the same run lists nothing again. A policy-denied
    source keeps the first-segment split unlisted; the install policy gate then
    refuses it by identity. A failed listing is reported, never guessed.
    """
    from apm_cli.deps.github_downloader import GitHubPackageDownloader

    tail = source.tree_tail
    repo_ref = dependency_reference_cls.parse(source.repo_url)
    repo_ref.allow_insecure = allow_insecure
    refusal = origin_contact_refusal(repo_ref, allow_insecure=allow_insecure)
    if refusal == POLICY_DENIED:
        return source.with_split(tail[0], "/".join(tail[1:]))
    if refusal is not None:
        raise ValueError(refusal)
    downloader = GitHubPackageDownloader(auth_resolver=auth_resolver)
    try:
        remote_refs = downloader.memoized_remote_refs(repo_ref)
    except Exception as exc:
        raise ValueError(
            f"Could not list the branches and tags of the repository to read where the "
            f"ref ends in '{source_preview(source.raw)}': "
            f"{redact_source_echo(str(exc), source.raw)}"
        ) from exc
    # A URL that names the ref kind (GitLab ``ref_type``) splits on that kind only.
    kind = {"refs/heads/": "branch", "refs/tags/": "tag"}.get(source.ref_namespace or "")
    names = {ref.name for ref in remote_refs if kind is None or ref.ref_type.value == kind}
    return split_tree_tail(source, names)


def user_scope_rejection_reason(dep_ref: Any, scope: Any) -> str | None:
    """Return a validation-fail reason if *dep_ref* is invalid at user scope.

    Per #937, only relative local paths are rejected at user scope -- absolute
    local paths are unambiguous and flow through the same _copy_local_package
    code path as project scope.
    """
    if scope is None:
        return None
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.path_anchoring import USER_SCOPE_RELATIVE_PATH_ERROR, local_dep_base_dir

    # A CLI argument is root-declared: the anchor owner decides (#4153).
    if (
        dep_ref.is_local
        and scope is InstallScope.USER
        and local_dep_base_dir(
            dep_ref.local_path or "", declaring_dir=None, source_root=None, user_scope=True
        )
        is None
    ):
        return USER_SCOPE_RELATIVE_PATH_ERROR
    if dep_ref.is_parent_repo_inheritance and scope is InstallScope.USER:
        return GIT_PARENT_USER_SCOPE_ERROR
    return None


def parsed_dependency_entries(
    current_deps: builtins.list, dependency_reference_cls: Any
) -> Iterator[Any]:
    """Yield each parseable apm.yml entry as a dependency reference."""
    for dep_entry in current_deps:
        try:
            if isinstance(dep_entry, builtins.str):
                yield dependency_reference_cls.parse(dep_entry)
            elif isinstance(dep_entry, builtins.dict):
                yield dependency_reference_cls.parse_from_dict(dep_entry)
        except (ValueError, TypeError, AttributeError, KeyError):
            continue


def get_existing_dep_ref_for_identity(
    current_deps: builtins.list,
    identity: str,
    *,
    dependency_reference_cls: Any,
) -> Any | None:
    """Return the parsed existing manifest entry matching *identity*, or None."""
    for existing_ref in parsed_dependency_entries(current_deps, dependency_reference_cls):
        if existing_ref.get_identity() == identity:
            return existing_ref
    return None


def propagate_existing_registry_source(
    dep_ref: Any,
    current_deps: builtins.list,
    identity: str,
    *,
    dependency_reference_cls: Any,
    logger: Any | None = None,
) -> bool:
    """Carry an existing registry-sourced entry's source and id onto a fresh dep_ref.

    A bare CLI positional (e.g. ``owner/repo#1.0.0``) always parses with
    ``source=None``/``"git"`` -- the string parser has no registry
    awareness. When *identity* is already declared as a registry
    dependency in apm.yml, propagate that onto *dep_ref* in place so
    downstream serialization (``to_apm_yml_entry``) doesn't silently
    convert it to a git dependency.

    Returns True when the existing entry was registry-sourced, so the
    caller can also short-circuit its probe-skip decision the same way.
    """
    existing_ref = get_existing_dep_ref_for_identity(
        current_deps, identity, dependency_reference_cls=dependency_reference_cls
    )
    is_registry = existing_ref is not None and getattr(existing_ref, "source", None) == "registry"
    if is_registry:
        from apm_cli.install.skill_pin_identity import adopt_declared_id

        adopt_declared_id(dep_ref, existing_ref)
        if logger:
            logger.verbose_detail(
                f"[i] {identity}: registry source propagated from existing manifest entry"
            )
    return is_registry


def get_existing_skill_subset(
    current_deps: builtins.list,
    identity: str,
    *,
    dependency_reference_cls: Any,
) -> builtins.list[str] | None:
    """Return the persisted ``skills:`` list for *identity*, or None."""
    existing_ref = get_existing_dep_ref_for_identity(
        current_deps, identity, dependency_reference_cls=dependency_reference_cls
    )
    if existing_ref is None:
        return None
    subset = getattr(existing_ref, "skill_subset", None)
    return list(subset) if subset else None


def normalize_and_merge_skill_subset(
    cli_subset: builtins.tuple[str, ...],
    current_deps: builtins.list,
    identity: str,
    *,
    dependency_reference_cls: Any,
) -> builtins.list[str]:
    """Normalize CLI ``--skill`` names and merge with existing manifest skills.

    Strips whitespace, drops empty strings, deduplicates, then unions with
    the persisted ``skills:`` list from ``apm.yml`` so that repeated
    ``--skill`` invocations are additive (issue #1771).

    Returns a sorted, deduplicated list ready for ``dep_ref.skill_subset``.
    """
    seen: builtins.set[str] = builtins.set()
    for s in cli_subset:
        s = s.strip()
        if s:
            seen.add(s)
    existing = get_existing_skill_subset(
        current_deps, identity, dependency_reference_cls=dependency_reference_cls
    )
    if existing:
        seen.update(existing)
    if skill_subset_selects_all(seen):
        return [SKILL_SELECT_ALL]  # "*" absorbs named skills (req-rs-018)
    return sorted(seen)


def effective_deploy_skill_subset(
    *,
    skill_subset_from_cli: bool,
    cli_subset: builtins.tuple[str, ...] | builtins.list[str] | None,
    persisted_subset: builtins.tuple[str, ...] | builtins.list[str] | None,
) -> builtins.tuple[str, ...] | None:
    """Resolve the skill subset to *deploy* for a SKILL_BUNDLE.

    ``--skill`` is additive (issue #1786): a targeted ``--skill B`` install must
    land on top of skills already pinned for the bundle instead of erasing them.
    The deployment therefore uses the union of the persisted manifest subset and
    the current CLI ``--skill`` values -- not the raw CLI subset alone.

    ``--skill '*'`` (signalled by ``skill_subset_from_cli`` True with an empty
    ``cli_subset``) resets the bundle to its full set, so this returns ``None``
    meaning "deploy all skills".

    Returns a sorted, deduplicated tuple, or ``None`` for "deploy all".
    """
    if skill_subset_from_cli and not cli_subset:
        return None  # --skill '*' -> full bundle
    return union_selection_names(persisted_subset, cli_subset)


class EffectiveDependencySelection(NamedTuple):
    """Skill and target selection one package deployment must honor.

    ``skill_pairing`` narrows ``skill_subset`` per target when the flat
    ``skill_subset x target_subset`` product would over-select (req-rs-018);
    ``None`` means every selected target receives every selected skill.
    """

    skill_subset: builtins.tuple[str, ...] | None
    target_subset: builtins.list[str] | None
    skill_pairing: SkillTargetSelection | None = None


def is_implicit_local(dep_ref: Any, ctx: Any | None) -> bool:
    """Return True for a local dep a partial install adds only for lock coverage."""
    implicit = getattr(ctx, "implicit_local_keys", None)
    if not implicit:
        return False
    try:
        return dep_ref.get_unique_key() in implicit
    except (AttributeError, TypeError):
        return False


def receives_cli_skill_overlay(dep_ref: Any, ctx: Any | None) -> bool:
    """Return True when the CLI ``--skill`` overlay applies to *dep_ref*.

    The overlay narrows only the packages named on the command line (#5961):
    their transitive dependencies keep the selection their parents declared,
    and the implicit locals a partial install adds never take it (#4198).
    """
    if ctx is None or is_implicit_local(dep_ref, ctx):
        return False
    named = getattr(ctx, "only_packages", None)
    if not named:
        return True
    keys = getattr(ctx, "cli_skill_overlay_keys", None)
    if keys is None:
        from apm_cli.install.package_selection import selected_dependency_keys

        keys = frozenset(selected_dependency_keys(named, getattr(ctx, "all_apm_deps", ())))
        ctx.cli_skill_overlay_keys = keys
    try:
        return dep_ref.get_unique_key() in keys
    except (AttributeError, TypeError):
        return False


def _unrecorded(ctx: Any, key: Any, tokens: Any) -> bool:
    """Whether any selector is neither a path nor a folder the lock row records."""
    lock = getattr(ctx, "existing_lockfile", None)
    row = lock.get_dependency(key) if lock is not None and key is not None else None
    recorded = set(getattr(row, "skill_subset", None) or ()) | set(
        getattr(row, "skill_paths", None) or ()
    )
    return any("/" not in str(t) and str(t) not in recorded for t in tokens)


def _folder_selectors(dep_ref: Any, ctx: Any, package_root: Any, tokens: Any) -> Any:
    """Map frontmatter-name selectors to folders (#5990): once per run, never on replay.

    A fresh resolution passes *package_root*; its map is memoized on *ctx*
    per dependency, so later calls (the lockfile, a second plan) reuse it.
    Without a root and a memo, tokens pass through: a replay never walks.
    """
    if not tokens:
        return tokens
    memo = getattr(ctx, "skill_selector_folders", None)
    try:
        key = dep_ref.get_unique_key()
    except (AttributeError, TypeError):
        key = None
    mapping = memo.get(key) if memo is not None and key is not None else None
    if mapping is None and package_root is not None and _unrecorded(ctx, key, tokens):
        from apm_cli.integration.skill_selection import selector_folders

        mapping = selector_folders(package_root)
        if memo is not None and key is not None:
            memo[key] = mapping
    if not mapping:
        return tokens
    _translate_root_edges(dep_ref, mapping)
    return builtins.tuple(dict.fromkeys(mapping.get(str(t), str(t)) for t in tokens))


def cli_skill_edge(dep_ref: Any, ctx: Any) -> Any:
    """The CLI ``--skill`` overlay as one pairing edge, by folder (#5990)."""
    return _folder_selectors(dep_ref, ctx, None, getattr(ctx, "skill_subset", None))


def _translate_root_edges(dep_ref: Any, mapping: dict[str, str]) -> None:
    """Record the project's own edges by folder too: per-edge checks and pairings (#5990)."""
    from dataclasses import replace

    from apm_cli.models.dependency.subsets import merge_edge_selections

    edges = builtins.tuple(getattr(dep_ref, "selection_contributors", ()) or ())
    fixed = builtins.tuple(
        replace(edge, skill_subset=_folders(edge.skill_subset, mapping))
        if not edge.parent_chain and edge.skill_subset
        else edge
        for edge in edges
    )
    if fixed == edges:
        return
    node = merge_edge_selections(fixed)
    dep_ref.selection_contributors = node.contributors
    dep_ref.subset_pairings = node.subset_pairings


def _folders(names: Any, mapping: dict[str, str]) -> builtins.tuple[str, ...]:
    return builtins.tuple(sorted(dict.fromkeys(mapping.get(str(n), str(n)) for n in names)))


class SkillExclusionError(ValueError):
    """``skills: {exclude: [...]}`` cannot be resolved against the package's skills."""


def resolve_skill_exclusion(dep_ref: Any, package_info: Any) -> None:
    """Resolve *dep_ref*'s ``skills: {exclude}`` to its positive ``skill_subset`` (#3203).

    The one place an exclusion meets the package's real skills. Afterwards every
    consumer (preflight, deployment, lock, cleanup, audit, pack) reads the same
    positive selection; ``skill_exclude`` stays on *dep_ref* as the recorded intent.
    Excluding every skill resolves to the explicit-zero selection.
    """
    exclude = getattr(dep_ref, "skill_exclude", None)
    if exclude is None or getattr(dep_ref, "skill_exclusion_resolved", False):
        return
    from apm_cli.integration.skill_integrator import SkillIntegrator

    folders = SkillIntegrator.exclusion_candidates(package_info)
    if folders is None:
        raise SkillExclusionError(
            f"{dep_ref.get_unique_key()}: skills: {{exclude: {sorted(exclude)}}} cannot apply to a "
            "package that is a single skill or an intact native plugin; remove 'exclude' "
            "to install it whole."
        )
    unknown = sorted(name for name in exclude if not any(name in keys for keys in folders.values()))
    if unknown:
        available = ", ".join(sorted(folders)) or "(none)"
        raise SkillExclusionError(
            f"{dep_ref.get_unique_key()}: skills: exclude names {unknown} match no skill of the "
            f"package. Available: {available}. Fix or remove the name in apm.yml."
        )
    kept = sorted(f for f, keys in folders.items() if not set(exclude) & keys)
    dep_ref.skill_subset = kept or [SKILL_SELECT_NONE]
    dep_ref.skill_exclusion_resolved = True


def effective_dependency_selection(
    dep_ref: Any | None,
    ctx: Any | None = None,
    *,
    package_root: Any | None = None,
    package_info: Any | None = None,
) -> EffectiveDependencySelection:
    """Return the effective deploy selection for one dependency (#3760).

    This is the single owner every ``prepare_package_deployment`` and
    ``integrate_package_primitives`` caller routes through: install
    preflight and deploy, audit replay and uninstall survivor
    re-integration. ``None`` in either field means "no restriction".

    *dep_ref* ``None`` is first-party project content, which has no
    selection. *ctx* carries the install invocation's CLI ``--skill``
    overlay; lifecycle paths without an install context (uninstall,
    audit replay) pass ``None`` and deploy exactly the persisted selection.
    """
    if dep_ref is None:
        return EffectiveDependencySelection(None, None)
    if not receives_cli_skill_overlay(dep_ref, ctx):
        ctx = None  # the CLI --skill overlay targets the named packages only
    if package_info is not None:
        resolve_skill_exclusion(dep_ref, package_info)
    skill_subset = effective_deploy_skill_subset(
        skill_subset_from_cli=bool(getattr(ctx, "skill_subset_from_cli", False)),
        cli_subset=getattr(ctx, "skill_subset", None),
        persisted_subset=getattr(dep_ref, "skill_subset", None),
    )
    skill_subset = _folder_selectors(dep_ref, ctx, package_root, skill_subset)
    target_subset = getattr(dep_ref, "target_subset", None)
    pairing = getattr(dep_ref, "subset_pairings", None)
    if not isinstance(pairing, SkillTargetSelection):
        pairing = None  # raw lock records are decoded via LockedDependency.selection()
    cli_subset = cli_skill_edge(dep_ref, ctx)
    if pairing is not None and getattr(ctx, "skill_subset_from_cli", False) and not cli_subset:
        pairing = None  # --skill '*': every skill on every selected target
    elif pairing is not None and cli_subset:
        # The CLI overlay acts as one more edge over the dependency's targets.
        pairing = pairing.with_edge(cli_subset, target_subset)
        pairing = None if pairing.is_product else pairing
    return EffectiveDependencySelection(
        skill_subset,
        builtins.list(target_subset) if target_subset else None,
        pairing,
    )


def cli_skill_subset(
    skill_names: builtins.tuple[str, ...],
) -> builtins.tuple[str, ...] | None:
    """Resolve raw CLI ``--skill`` names to a subset, or None for absent / ``'*'``.

    ``--skill '*'`` means "all skills" (same as absent); the resolver still
    learns the flag was present via a separate CLI-origin flag, so this
    collapses both the absent and ``'*'`` cases to None.
    """
    if skill_names and not any(s == "*" for s in skill_names):
        return builtins.tuple(skill_names)
    return None


def reject_cli_skill_over_exclusion(
    current_deps: builtins.list, identity: str, *, dependency_reference_cls: Any
) -> None:
    """``--skill`` never silently clears or widens a manifest ``skills: {exclude}`` (#3203)."""
    existing = get_existing_dep_ref_for_identity(
        current_deps, identity, dependency_reference_cls=dependency_reference_cls
    )
    if existing is not None and getattr(existing, "skill_exclude", None) is not None:
        raise ValueError(
            f"{identity} declares skills: {{exclude: {sorted(existing.skill_exclude)}}} in "
            "apm.yml; --skill would change it to a positive selection. Change the mode "
            "explicitly in apm.yml (skills: [name, ...] or edit the exclude list) and retry."
        )


def apply_cli_skill_pin(
    dep_ref: Any,
    cli_subset: builtins.tuple[str, ...] | None,
    skill_subset_from_cli: bool,
    current_deps: builtins.list,
    apm_yml_entries: dict,
    *,
    dependency_reference_cls: Any,
    cross_section: CrossSectionDeclarations | None = None,
    default_registry: str | None = None,
    logger: Any | None = None,
) -> bool | None:
    """Merge named skills (#1771) or reset to the full bundle with --skill '*' (#1786)."""
    from apm_cli.core.remediation import scoped_command
    from apm_cli.install import skill_pin_identity as pins

    identity = dep_ref.get_identity()
    if cli_subset or skill_subset_from_cli:
        reject_cli_skill_over_exclusion(
            current_deps, identity, dependency_reference_cls=dependency_reference_cls
        )
    if cli_subset:
        registry_wiring.route_skill_pin_to_default_registry(
            dep_ref,
            pins.declared_pin_ref(current_deps, dep_ref, dependency_reference_cls),
            default_registry,
        )
        dep_ref.skill_subset = normalize_and_merge_skill_subset(
            cli_subset,
            current_deps,
            identity,
            dependency_reference_cls=dependency_reference_cls,
        )
        return pins.keep_declared_fields(
            current_deps, dep_ref, dependency_reference_cls, apm_yml_entries
        )
    if skill_subset_from_cli:
        if default_registry and dep_ref.reference:
            pins.check_reset_spelling(
                dep_ref, current_deps, cross_section, dependency_reference_cls
            )
        dep_ref.skill_subset = None

        explicit_git = (  # v1.0.0 without a default registry: the shorthand
            pins.explicit_git_entry(current_deps, dep_ref, dependency_reference_cls)
            if default_registry
            else None
        )
        if explicit_git is not None:
            # An explicit ``git:`` entry stays on Git (#7645); '*' resets its bundle.
            dep_ref.source = "git"
            apm_yml_entries[dep_ref.to_canonical()] = pins.reset_git_entry(
                explicit_git, dep_ref.reference
            )
        else:
            apm_yml_entries[dep_ref.to_canonical()] = dep_ref.to_apm_yml_entry()
        if logger:
            logger.verbose_detail(
                f"    [i] {identity}: skill pin reset to full bundle "
                f"(--skill '*'); a later bare '{scoped_command('apm install')}' deploys all skills"
            )


def manifest_has_different_entry_for_identity(
    current_deps: builtins.list,
    identity: str,
    canonical: str,
    *,
    dependency_reference_cls: Any,
) -> bool:
    """Return True when apm.yml already has *identity* but not *canonical*."""
    for dep_entry in current_deps:
        try:
            if isinstance(dep_entry, builtins.str):
                existing_ref = dependency_reference_cls.parse(dep_entry)
            elif isinstance(dep_entry, builtins.dict):
                existing_ref = dependency_reference_cls.parse_from_dict(dep_entry)
            else:
                continue
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
        if existing_ref.get_identity() == identity:
            return existing_ref.to_canonical() != canonical
    return False


def update_existing_dependency_entry_if_needed(
    current_deps: builtins.list,
    *,
    already_in_deps: bool,
    apm_yml_entries: dict,
    canonical: str,
    dep_ref: Any,
    identity: str,
    dependency_reference_cls: Any,
    default_registry: str | None = None,
    logger: Any = None,
    ref_only: bool = False,
) -> bool:
    """Apply explicit reference, selection or HTTPS-upgrade intent."""
    requested_entry = apm_yml_entries.get(canonical, dep_ref.to_apm_yml_entry())
    https_upgrade = False
    if already_in_deps and getattr(dep_ref, "explicit_scheme", None) == "https":
        existing_ref = get_existing_dep_ref_for_identity(
            current_deps, identity, dependency_reference_cls=dependency_reference_cls
        )
        if existing_ref is not None and getattr(existing_ref, "is_insecure", False) is True:
            https_upgrade = True
            if canonical not in apm_yml_entries:
                requested_entry = existing_ref.to_apm_yml_entry()
                requested_entry.update(dependency_reference_to_yaml_entry(existing_ref))
                if dep_ref.reference:
                    requested_entry["ref"] = dep_ref.reference
            elif isinstance(requested_entry, str):
                requested_entry = dependency_reference_to_yaml_entry(dep_ref)
            else:
                requested_entry = dict(requested_entry)
            requested_entry["git"] = dep_ref.to_github_url()
            requested_entry.pop("allow_insecure", None)

    should_update = already_in_deps and (
        https_upgrade
        or canonical in apm_yml_entries
        or (
            dep_ref.reference
            and manifest_has_different_entry_for_identity(
                current_deps,
                identity,
                canonical,
                dependency_reference_cls=dependency_reference_cls,
            )
        )
    )
    if should_update:
        return merge_structured_entry_into_current_deps(
            current_deps,
            requested_entry,
            identity,
            canonical,
            dependency_reference_cls=dependency_reference_cls,
            default_registry=default_registry,
            logger=logger,
            ref_only=ref_only and not https_upgrade,
        )
    return False


def try_update_existing_dependency_entry(
    current_deps: builtins.list,
    *,
    already_in_deps: bool,
    apm_yml_entries: dict,
    canonical: str,
    dep_ref: Any,
    identity: str,
    dependency_reference_cls: Any,
    default_registry: str | None = None,
    logger: Any = None,
    ref_only: bool = False,
) -> tuple[bool, str | None]:
    """Like update_existing_dependency_entry_if_needed, but returns
    (updated, error) instead of raising, so callers can report a refused
    registry-to-git conversion as an ordinary invalid-package outcome."""
    try:
        updated = update_existing_dependency_entry_if_needed(
            current_deps,
            already_in_deps=already_in_deps,
            apm_yml_entries=apm_yml_entries,
            canonical=canonical,
            dep_ref=dep_ref,
            identity=identity,
            dependency_reference_cls=dependency_reference_cls,
            default_registry=default_registry,
            logger=logger,
            ref_only=ref_only,
        )
    except ValueError as e:
        return False, str(e)
    return updated, None


def _ref_only_update(existing: Any, existing_ref: Any, requested_ref: Any) -> dict | None:
    """The existing object entry with only its ref changed (#5154, #7644).

    ``install <pkg>#<ref>`` with no other selection intent carries identity
    and ref only, so the object's other fields (skills, targets, alias, path)
    stay: a ``git:`` entry changes its ``ref`` (which overrides an inline
    ``git: ...#ref``), an ``id:`` entry its ``version``. ``None`` when
    *existing* is neither.
    """
    if not isinstance(existing, dict):
        return None
    kinds = (("git", "ref"), ("id", "version"))
    field = next((f for key, f in kinds if isinstance(existing.get(key), str)), None)
    if field is None:
        return None
    if existing_ref.reference == requested_ref.reference:
        return existing
    return {**existing, field: requested_ref.reference}


def merge_structured_entry_into_current_deps(
    current_deps: builtins.list,
    structured_entry: str | dict,
    identity: str,
    canonical: str,
    *,
    dependency_reference_cls: Any,
    default_registry: str | None = None,
    logger: Any = None,
    ref_only: bool = False,
) -> bool:
    """Replace by identity only when effective manifest intent changes.

    *ref_only* marks ``install <pkg>#<ref>`` with no other selection intent:
    an existing ``git:`` or ``id:`` object entry then changes only its ref or
    version (#5154, #7644).
    """
    for idx, dep_entry in enumerate(current_deps):
        try:
            if isinstance(dep_entry, builtins.str):
                existing_ref = dependency_reference_cls.parse(dep_entry)
            elif isinstance(dep_entry, builtins.dict):
                existing_ref = dependency_reference_cls.parse_from_dict(dep_entry)
            else:
                continue
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
        if existing_ref.get_identity() == identity:
            if getattr(existing_ref, "source", None) == "registry" and not (
                isinstance(structured_entry, dict)
                and ("id" in structured_entry or "registry" in structured_entry)
            ):
                raise ValueError(
                    f"'{identity}' is already declared as a registry dependency; "
                    f"refusing to silently convert it to a git dependency. Use the "
                    f"object form ('- id: ...' / '- registry: ...') to change its "
                    f"version, or an explicit '- git:' entry to intentionally "
                    f"switch resolvers."
                )
            requested_ref = (
                dependency_reference_cls.parse(structured_entry)
                if isinstance(structured_entry, str)
                else dependency_reference_cls.parse_from_dict(structured_entry)
            )
            requires_explicit_path = (
                isinstance(structured_entry, dict)
                and "git" in structured_entry
                and "path" in structured_entry
            )
            has_explicit_path = (
                isinstance(dep_entry, dict) and "git" in dep_entry and "path" in dep_entry
            )
            # Flattened references cannot preserve a probed repository boundary.
            if (
                existing_ref.to_apm_yml_entry() == requested_ref.to_apm_yml_entry()
                and existing_ref.repo_url == requested_ref.repo_url
                and existing_ref.virtual_path == requested_ref.virtual_path
                and existing_ref.alias == requested_ref.alias
                and registry_wiring.should_skip_github_probe_for_dep(existing_ref, default_registry)
                == registry_wiring.should_skip_github_probe_for_dep(requested_ref, default_registry)
                and (not requires_explicit_path or has_explicit_path)
            ):
                return False
            if ref_only and (update := _ref_only_update(dep_entry, existing_ref, requested_ref)):
                if requested_ref.is_insecure and not update.get("allow_insecure"):
                    update = {**update, "allow_insecure": True}
                if update is dep_entry:
                    return False
                structured_entry = update
            current_deps[idx] = structured_entry
            if logger:
                logger.verbose_detail(
                    f"Updated existing dependency entry to structured form: {canonical}"
                )
            return True
    current_deps.append(structured_entry)
    return True


def persist_dependency_list_if_changed(
    *,
    dependencies_changed: bool,
    data: dict,
    dep_section: str,
    current_deps: builtins.list,
    apm_yml_path: Any,
    apm_yml_filename: str,
    logger: Any = None,
    rich_error: Callable[[str], None],
    sys_exit: Callable[[int], None],
) -> None:
    """Write *apm.yml* when *current_deps* was updated without new packages."""
    if not dependencies_changed:
        return
    data[dep_section]["apm"] = current_deps
    try:
        from apm_cli.install.manifest_journal import publish_journaled_manifest
        from apm_cli.utils.yaml_io import dump_yaml_roundtrip

        # An install journaling this apm.yml publishes it atomically (#5454).
        if not publish_journaled_manifest(apm_yml_path, data):
            dump_yaml_roundtrip(data, apm_yml_path)
        if logger:
            logger.success(f"Updated {apm_yml_filename} dependency entries")
    except Exception as e:
        if logger:
            logger.error(f"Failed to write {apm_yml_filename}: {e}")
        else:
            rich_error(f"Failed to write {apm_yml_filename}: {e}")
        sys_exit(1)


def dependency_sections(data: Any, *, dev: bool) -> tuple[str, builtins.list, builtins.list]:
    """Return the install target section, its APM list and the other section's list.

    The target section is created when missing; the other section is only read.
    An empty or null target list is returned detached: the persist helpers
    reattach it with ``data[target]["apm"] = current_deps`` before writing.
    """
    target, other = (
        ("devDependencies", "dependencies") if dev else ("dependencies", "devDependencies")
    )
    data.setdefault(target, {})
    data[target].setdefault("apm", [])
    other_section = data.get(other)
    other_deps = other_section.get("apm") if isinstance(other_section, dict) else None
    return target, data[target]["apm"] or [], other_deps or []


@dataclass(frozen=True)
class CrossSectionDeclarations:
    """Requested packages already declared in the other dependency section."""

    dev: bool
    moved: tuple[str, ...] = ()
    borrowed: tuple[tuple[int, int, str], ...] = ()
    other_deps: tuple[Any, ...] = ()


def borrow_cross_section_declarations(
    packages: Iterable[str],
    current_deps: builtins.list,
    other_deps: builtins.list,
    *,
    dev: bool,
) -> CrossSectionDeclarations:
    """Expose a requested package's existing declaration to validation (#3693).

    Validation then applies its explicit-change rules to that declaration, so
    omitted CLI options keep its ref, source, registry and selection fields.
    npm semantics: ``install --dev X`` moves X's ``dependencies`` declaration
    into ``devDependencies`` (one declaration per package); a plain
    ``install X`` validates X's ``devDependencies`` declaration in place --
    it is lent to *current_deps* and returned by
    :func:`settle_cross_section_declarations`.
    """
    from apm_cli.models.dependency.selection import (
        manifest_declarations_of,
        parse_dependency_entry,
    )

    other_entries = tuple(other_deps)
    moved: builtins.list[str] = []
    borrowed: builtins.list[tuple[int, int, str]] = []
    for package in packages:
        declared = manifest_declarations_of(other_deps, [package])
        if not declared:
            continue
        identity = parse_dependency_entry(declared[0]).get_identity()
        already_declared = manifest_declarations_of(current_deps, declared[:1])
        if dev:
            for declaration in declared:
                other_deps.remove(declaration)
            if not already_declared:
                current_deps.append(declared[0])
            moved.append(identity)
        elif not already_declared:
            index = next(i for i, entry in enumerate(other_deps) if entry is declared[0])
            borrowed.append((index, len(current_deps), identity))
            current_deps.append(declared[0])
    return CrossSectionDeclarations(dev, tuple(moved), tuple(borrowed), other_entries)


def settle_cross_section_declarations(
    declarations: CrossSectionDeclarations,
    current_deps: builtins.list,
    other_deps: builtins.list,
    *,
    dry_run: bool = False,
    logger: Any = None,
) -> bool:
    """Return lent declarations to their section and report moves.

    A lent declaration that validation updated replaces the original at its
    position. Returns whether apm.yml must be written for these sections.
    """
    changed = bool(declarations.moved)
    # Validation replaces entries in place, so a lent entry keeps its position even
    # when routing changed its identity. Last first: a pop shifts only later ones.
    for index, position, identity in reversed(declarations.borrowed):
        declaration = current_deps.pop(position)
        if declaration != other_deps[index]:
            other_deps[index] = declaration
            changed = True
        if logger:
            logger.progress(f"{identity} is declared in devDependencies; kept it there")
    action = "Would move" if dry_run else "Moved"
    for identity in declarations.moved if logger else ():
        logger.progress(f"{action} {identity} from dependencies to devDependencies")
    return changed


def persist_skill_selector_folders(ctx: Any, dep_key: str, mapping: dict[str, str]) -> None:
    """Rewrite *dep_key*'s apm.yml ``skills:`` from frontmatter names to their folders.

    Every entry for *dep_key*, in ``dependencies`` and ``devDependencies``,
    changes; the manifest is published once through the journaled writer, so the
    rest of apm.yml keeps its bytes (#5990).
    """
    from apm_cli.core.scope import InstallScope, get_manifest_path
    from apm_cli.install.manifest_journal import publish_journaled_manifest
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.models.manifest_io import load_manifest_roundtrip
    from apm_cli.utils.yaml_io import dump_yaml_roundtrip

    manifest = get_manifest_path(getattr(ctx, "scope", None) or InstallScope.PROJECT)
    if not manifest.is_file():
        return
    data = load_manifest_roundtrip(manifest)
    changed = False
    for section in ("dependencies", "devDependencies"):
        for entry in (data.get(section) or {}).get("apm") or ():
            if not isinstance(entry, dict) or not entry.get("skills"):
                continue
            try:
                key = DependencyReference.parse_from_dict(dict(entry)).get_unique_key()
            except (ValueError, TypeError, AttributeError):
                continue
            skills = sorted(dict.fromkeys(mapping.get(str(n), str(n)) for n in entry["skills"]))
            if key == dep_key and skills != sorted(dict.fromkeys(map(str, entry["skills"]))):
                entry["skills"], changed = skills, True
    if changed and not publish_journaled_manifest(manifest, data):
        dump_yaml_roundtrip(data, manifest)
