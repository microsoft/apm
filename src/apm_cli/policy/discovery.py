"""Discover, resolve, and cache org-level policy from GitHub, ADO, or GitLab."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlparse, urlsplit

import yaml

from ..cache.paths import cache_writes_allowed, get_cache_root
from ..core.auth_chain import AdoAuthChainExhaustedError
from ..core.host_providers import github_api_base
from ..core.invocation_memo import memoized_per_invocation
from ..utils.file_ops import robust_replace
from ..utils.github_host import (
    build_ado_api_url,
    is_azure_devops_hostname,
    is_gitlab_hostname,
    is_visualstudio_legacy_hostname,
)
from ..utils.path_security import ensure_path_within
from . import _gitlab, _ref_kind
from . import attribution as _attribution
from ._cache_verify import (
    _cache_only_policy_result,
    _cached_policy_verified,
    _stale_fallback_or_error,
    _unverifiable_cache_pin,
    _unverified_pinned_cache,
    cached_document,
    capped_ttl,
    load_cache_meta,
    store_raw_leaf,
)
from ._github_family import _is_github_host
from ._policy_http import policy_get
from ._remote import (  # noqa: F401  -- re-exported for callers/tests
    AmbiguousGitRemoteError,
    GitRemoteUnreadableError,
    _extract_org_from_git_remote,
    _extract_org_host_port_from_git_remote,
    _git_remote_origin_url,
    _parse_remote_url,
    _remote_url_parts,
    ado_parent_override,
    extends_origin_crossed,
    github_policy_host,
    github_policy_origin,
    github_policy_refs,
    github_policy_repo,
    project_https_port,
    remote_https_port,
)
from .discovery_support import (
    _SELECTED_CHAIN,
    SELECTED_ORIGIN,
    PolicyFetchResult,
    _cache_key,
    _CacheEntry,
    _detect_garbage,
    _expand_policy_path,
    _github_candidate_refs,
    _is_policy_empty,
    _masked_private_policy_hint,
    _policy_fingerprint,
    _redact_policy_ref,
    _strip_source_prefix,
    _unsupported_schema,
    merged_outcome,
    policy_flag_scope,
    raw_policy_fetch_error,
    reset_selected_chain,
    selected_chain_tokens,
    with_admin_layer,
)
from .explicit_source import (
    audit_policy_is_required,
    compose_explicit_policy,
    with_replacing_selection,
)
from .outcome_routing import keep_policy_answer
from .parser import (
    PolicyValidationError,
    UnsupportedPolicySchemaError,
    compose_contract,
    contract_header,
    forget_authorship,
    load_policy,
    normalize_schema_notices,
    with_policy_contract,
)
from .project_config import (
    _DEFAULT_HASH_ALGORITHM,
    ProjectPolicyConfigError,
    _split_hash_pin,
    compute_policy_hash,
    read_project_policy_hash_pin,
)
from .schema import ApmPolicy

logger = logging.getLogger(__name__)

# -- Policy repo discovery: cascading candidate repos per host profile ----------
# Candidate repo names in precedence order (first valid policy wins); host
# profiles select which candidates are valid for a given git host.
_DEFAULT_POLICY_REPOS: tuple[str, ...] = (".github-private", ".github", ".apm", "_apm")

# Azure DevOps project and repository names cannot begin with ``_``.
ADO_POLICY_PROJECT = "apm"
ADO_POLICY_REPOSITORY = "apm-policy"
_ADO_POLICY_REPOS: tuple[str, ...] = (ADO_POLICY_REPOSITORY,)
_LEGACY_ADO_POLICY_PROJECT = "_apm"
_LEGACY_ADO_POLICY_REPOSITORY = "_apm"
_LEGACY_ADO_POLICY_WARNING = (
    "Azure DevOps policy was discovered at legacy _apm/_apm. Move it to apm/apm-policy; "
    "the legacy coordinate is a temporary compatibility fallback."
)


def _derive_leaf_identity(source: str, project_root: Path) -> tuple[str | None, int | None]:
    """Return the credential-pinned leaf host and optional port."""
    bare = _strip_source_prefix(source) if source else ""
    if source.startswith("url:") or bare.startswith(("https://", "http://")):
        try:
            parsed = urlparse(bare)
            return (parsed.hostname.lower(), parsed.port) if parsed.hostname else (None, None)
        except Exception:
            return None, None
    if source.startswith("org:") or (bare and "://" not in bare and "/" in bare):
        parts = bare.split("/")
        if len(parts) >= 3:
            try:
                parsed = urlsplit(f"//{parts[0]}")
                return (parsed.hostname.lower(), parsed.port) if parsed.hostname else (None, None)
            except ValueError:
                return None, None
        if len(parts) == 2:
            return "github.com", None
    org_and_host = _extract_org_from_git_remote(project_root)
    if org_and_host is None:
        return None, None
    _, host = org_and_host
    return host.lower(), project_https_port(project_root, host)


def _derive_leaf_host(source: str, project_root: Path) -> str | None:
    """Derive the credential-pinned host of the leaf policy."""
    return _derive_leaf_identity(source, project_root)[0]


def _policy_repo_candidates(host: str) -> tuple[str, ...]:
    """Return host-specific policy candidates."""
    if is_azure_devops_hostname(host):
        return _ADO_POLICY_REPOS
    if is_gitlab_hostname(host):
        return _gitlab._gitlab_policy_repo_candidates()
    return _DEFAULT_POLICY_REPOS


def _compute_hash_normalized(content: str | bytes, expected_hash: str | None) -> str:
    """Compute the digest of *content* under the algorithm declared by
    *expected_hash*, returning the canonical ``"<algo>:<hex>"`` form.

    When *expected_hash* is ``None`` the default algorithm (sha256) is
    used so the cache always carries a digest for later pin verification.
    """
    algo = _DEFAULT_HASH_ALGORITHM
    if expected_hash:
        try:
            algo, _ = _split_hash_pin(expected_hash)
        except ProjectPolicyConfigError:
            algo = _DEFAULT_HASH_ALGORITHM
    digest = compute_policy_hash(content, algo)
    return f"{algo}:{digest}"


def _verify_hash_pin(
    content: object,
    expected_hash: str | None,
    source_label: str,
) -> PolicyFetchResult | None:
    """Verify fetched policy bytes against the project's pin (#827).

    Returns ``None`` when there is no pin, or the digest matches. On
    mismatch -- or on a structurally invalid pin, which is treated as a
    mismatch to stay fail-closed -- returns a :class:`PolicyFetchResult`
    with ``outcome="hash_mismatch"`` that callers must propagate. For URL
    and repository sources the hash is computed on the served bytes; local
    files pass content with line endings normalized to LF (CRLF and CR
    become LF).
    """
    if expected_hash is None:
        return None

    raw_bytes: bytes
    if isinstance(content, bytes):
        raw_bytes = content
    elif isinstance(content, str):
        raw_bytes = content.encode("utf-8")
    else:
        return PolicyFetchResult(
            outcome="hash_mismatch",
            source=source_label,
            error=(
                f"Policy hash mismatch from {source_label}: "
                "no content available to verify against pin"
            ),
            expected_hash=expected_hash,
        )

    try:
        algo, expected_hex = _split_hash_pin(expected_hash)
    except ProjectPolicyConfigError as exc:
        return PolicyFetchResult(
            outcome="hash_mismatch",
            source=source_label,
            error=(f"Policy hash mismatch from {source_label}: invalid pin ({exc})"),
            expected_hash=expected_hash,
        )

    actual_hex = compute_policy_hash(raw_bytes, algo)
    if actual_hex == expected_hex:
        return None

    expected_norm = f"{algo}:{expected_hex}"
    actual_norm = f"{algo}:{actual_hex}"
    return PolicyFetchResult(
        outcome="hash_mismatch",
        source=source_label,
        error=(
            f"Policy hash mismatch from {source_label}: expected {expected_norm}, got {actual_norm}"
        ),
        expected_hash=expected_norm,
        raw_bytes_hash=actual_norm,
    )


# Cache location: user cache root/policy_v1/<project-hash>/<source-hash>.*
POLICY_CACHE_DIR = "policy_v1"
DEFAULT_CACHE_TTL = 3600  # 1 hour
MAX_STALE_TTL = 7 * 24 * 3600  # 7 days -- stale cache usable on refresh failure
CACHE_SCHEMA_VERSION = "10"  # Bump when cache format changes to auto-invalidate


def policy_disabled_by_env(*, requested: bool = False) -> bool:
    """Return True when ``APM_POLICY_DISABLE`` disables org policy for this process.

    The documented switch value is ``1``; other values leave policy on. Every
    command that honours the switch reads it through this function. A required admin
    file refuses it (#3703 slice 2); *requested* reports the switch for that refusal.
    """
    if os.environ.get("APM_POLICY_DISABLE", "").strip() != "1":
        return False
    from .admin_source import required_admin_file  # only when the switch is set

    return requested or required_admin_file() is None


@with_replacing_selection
@memoized_per_invocation("policy-chain", keep=keep_policy_answer)
@with_admin_layer
def discover_policy_with_chain(
    project_root: Path,
    *,
    expected_hash: str | None = None,
    policy_override: str | None = None,
    additive_sources: tuple[str, ...] = (),
    no_cache: bool = False,
    cache_only: bool = False,
    policy_flag: str = "--policy",
) -> PolicyFetchResult:
    """Discover policy with full inheritance chain resolution.

    This is the **shared entry point** for all command sites that need
    chain-aware policy discovery (gate phase, ``--mcp`` preflight,
    ``--dry-run`` preflight).  It ensures every path resolves the same
    merged effective policy with real ``chain_refs``.

    Parameters
    ----------
    project_root:
        Project root directory (used for git-remote org extraction and cache).
    expected_hash:
        Optional pin in ``"<algo>:<hex>"`` form (sourced from
        ``policy.hash`` in the project's ``apm.yml``). When set, the
        digest of the leaf policy must match (served bytes for URL/repo,
        LF-normalized content for local files); otherwise outcome is
        ``"hash_mismatch"`` and ``policy`` is cleared. The pin applies only to the **leaf** -- parent policies
        in an ``extends:`` chain are the leaf author's responsibility.
    policy_override:
        Replaces discovery; otherwise an ``install --policy`` source is composed.
    additive_sources:
        Ordered, concrete ``audit --ci --policy-add`` sources (req-pl-022).
        The project pin applies to the selected base, not these layers.

    Notes
    -----
    Callers enforce ``--no-policy`` first; ``APM_POLICY_DISABLE=1`` is honoured here
    too, and refused (always blocking) under a required admin file (with_admin_layer).

    Returns
    -------
    PolicyFetchResult
        With merged effective policy and real chain_refs when inheritance
        is present.  Outcome is one of ``POLICY_DISCOVERY_OUTCOMES``.
    """
    # Escape hatch, defence-in-depth for API callers (the CLI refuses or honours it first).
    if policy_disabled_by_env():
        return PolicyFetchResult(outcome="disabled")

    # -- Resolve project-side hash pin (#827) --------------------------
    # An explicit *expected_hash* argument always wins (test seam, future
    # CLI override). Otherwise fall back to ``policy.hash`` in the
    # project's apm.yml. A malformed pin surfaces as ``hash_mismatch``
    # rather than a crash so install fails closed with a clear error.
    if expected_hash is None:
        try:
            pin = read_project_policy_hash_pin(project_root)
        except ProjectPolicyConfigError as exc:
            return PolicyFetchResult(
                outcome="hash_mismatch",
                source="apm.yml",
                error=f"Invalid policy.hash in apm.yml: {exc}",
            )
        if pin is not None:
            expected_hash = pin.normalized

    with policy_flag_scope(policy_flag):
        fetch_result, selected_failed = _discover_base(
            project_root,
            expected_hash,
            policy_override,
            no_cache=no_cache,
            cache_only=cache_only,
            tolerate_errors=bool(additive_sources),
        )
    if selected_failed:
        # An unusable APM_POLICY_SOURCE blocks; nothing composes over it.
        return fetch_result
    if additive_sources:
        from .outcome_routing import classify_project_policy

        # A valid addition cannot rescue a missing replacement or a blocked base.
        if audit_policy_is_required(policy_override, project_root) and not fetch_result.found:
            return fetch_result
        if classify_project_policy(project_root, fetch_result=fetch_result).blocks:
            return fetch_result
    elif policy_override:
        return fetch_result
    # Additions on top of APM_POLICY_SOURCE may not use Git-remote discovery either.
    selected = not policy_override and _selected_project_source(project_root) is not None
    token = _SELECTED_CHAIN.set(selected)
    try:
        with policy_flag_scope("--policy-add" if additive_sources else policy_flag):
            return compose_explicit_policy(
                fetch_result,
                lambda src: _discover_one_with_chain(
                    project_root, None, src, no_cache=no_cache, cache_only=cache_only
                ),
                additive_sources=additive_sources,
            )
    finally:
        _SELECTED_CHAIN.reset(token)


def _discover_base(
    project_root: Path,
    expected_hash: str | None,
    policy_override: str | None,
    *,
    no_cache: bool,
    cache_only: bool,
    tolerate_errors: bool,
) -> tuple[PolicyFetchResult, bool]:
    """The base policy: an explicit override, the selected source, or discovery.

    Returns the result and whether it is an unusable selected source. With
    *tolerate_errors* (audit additions follow), a discovery error becomes a
    routed failure result instead of propagating.
    """
    selected = None if policy_override else _selected_project_source(project_root)
    if selected is not None:
        from apm_cli.core.scope import policy_discovery_uses_git_remote

        from .selected_source import selection_origin

        # APM_POLICY_SOURCE (or the user policy-source key) replaces discovery (#5547, #3703).
        with selection_origin(user_scope=not policy_discovery_uses_git_remote(project_root)):
            result = _discover_selected_source(
                project_root, selected, expected_hash, no_cache=no_cache, cache_only=cache_only
            )
        return result, result.policy is None
    from .outcome_routing import POLICY_DISCOVERY_ERRORS, discovery_failure_result

    try:
        result = _discover_one_with_chain(
            project_root, expected_hash, policy_override, no_cache=no_cache, cache_only=cache_only
        )
    except POLICY_DISCOVERY_ERRORS as exc:
        if not tolerate_errors:
            raise
        result = discovery_failure_result(exc)
    return result, False


def _selected_project_source(project_root: Path) -> str | None:
    """The selected source for *project_root*'s scope: the variable or the user key (#3703)."""
    from apm_cli.core.scope import policy_discovery_uses_git_remote

    from .selected_source import scope_selected_source

    return scope_selected_source(user_scope=not policy_discovery_uses_git_remote(project_root))


def _discover_selected_source(
    project_root: Path,
    ref: str,
    expected_hash: str | None,
    *,
    no_cache: bool,
    cache_only: bool,
) -> PolicyFetchResult:
    """Load the selected source and its chain; anything unusable fails closed."""
    from dataclasses import replace

    from .outcome_routing import POLICY_DISCOVERY_ERRORS
    from .selected_source import (
        is_usable,
        selected_fetch_ref,
        selected_source_failure,
        unsupported_selected_source,
    )

    tokens = selected_chain_tokens()
    try:
        reason = unsupported_selected_source(ref)
        if reason is not None:
            unsupported = PolicyFetchResult(error=reason, outcome="cache_miss_fetch_fail")
            return selected_source_failure(unsupported, ref)
        result = _discover_one_with_chain(
            project_root,
            expected_hash,
            selected_fetch_ref(ref),
            no_cache=no_cache,
            cache_only=cache_only,
        )
    except POLICY_DISCOVERY_ERRORS as exc:
        # Any load error is a failed selected source, never a discovery miss.
        failed = PolicyFetchResult(error=str(exc), outcome="cache_miss_fetch_fail")
        return selected_source_failure(failed, ref)
    finally:
        reset_selected_chain(tokens)
    if result.outcome == "hash_mismatch" or not is_usable(result):
        return selected_source_failure(result, ref)
    # Named at every verbosity, like an explicit --policy source.
    return replace(result, explicit=True)


def _discover_one_with_chain(
    project_root: Path,
    expected_hash: str | None,
    policy_override: str | None,
    *,
    no_cache: bool,
    cache_only: bool,
) -> PolicyFetchResult:
    """Resolve one policy source and its inheritance chain."""
    from . import opened_files as _opened_files

    local_override = bool(policy_override and _expand_policy_path(policy_override).is_file())
    if cache_only and not local_override and not policy_cache_available(project_root):
        if expected_hash is not None:
            return _unverifiable_cache_pin(expected_hash, "")
        return PolicyFetchResult(outcome="absent")

    # -- Base discovery ------------------------------------------------
    discovery_kwargs = {"cache_only": True} if cache_only else {}
    # Also records a namespace's local files noted while discovery reads its
    # cache, before the chain walk, so they key the composed entry (#6475).
    with _opened_files.recording() as opened:
        fetch_result = discover_policy(
            project_root,
            policy_override=policy_override,
            no_cache=no_cache,
            expected_hash=expected_hash,
            **discovery_kwargs,
        )

    if not fetch_result.cached and getattr(fetch_result, "rule_origins", None) is None:
        # A freshly parsed single policy proves its own authorship (#6000).
        fetch_result.rule_origins = _attribution.single_origins(fetch_result.policy)

    # -- Chain resolution if leaf has extends: -------------------------
    # Duck-typed results (other discovery callers, test doubles) may predate the
    # GitLab ancestry fields, so read them defensively.
    if fetch_result.policy is not None and (
        # Don't re-resolve if served from cache
        (fetch_result.policy.extends is not None and not fetch_result.cached)
        or getattr(fetch_result, "ancestry_parents", None) is not None
    ):
        _resolve_and_persist_chain(
            fetch_result,
            project_root,
            no_cache=no_cache or expected_hash is not None,  # pinned: parents never from cache
            cache_only=cache_only,
            discovery_opened=opened,
        )
    return fetch_result


def _extract_extends_host(ref: str, leaf_host: str | None = None) -> str | None:
    """Return the host an ``extends:`` ref resolves against, if explicit.

    * Full URL -> URL host (lowercase)
    * ``<host>/<owner>/<repo>`` (3+ slash-segments) -> ``<host>`` (lowercase)
    * ``<owner>/<repo>`` shorthand -> None (intrinsically same-host)
    * ``<org>`` shorthand (no slash) -> None (intrinsically same-host)

    ``leaf_host`` gates the GitLab-only relaxation for nested-subgroup refs
    (see the 3-segment branch below); it defaults to ``None`` so non-GitLab
    callers keep the strict host-pin behaviour.
    """
    if not ref:
        return None
    if ref.startswith("http://") or ref.startswith("https://"):
        try:
            parsed = urlparse(ref)
            if parsed.hostname:
                return parsed.hostname.lower()
        except Exception:
            return None
        return None
    if "/" not in ref:
        return None
    parts = ref.split("/")
    if len(parts) >= 3:
        first = parts[0]
        host_like = "." in first or ":" in first
        # A bare single-label first segment is a namespace segment ONLY on
        # GitLab, where nested subgroups make ``acme/dept-a/apm-policy`` a valid
        # same-host ``extends:`` ref (#2753). On every other provider a
        # 3-segment ref is ``host/owner/repo``; treating a single label as a
        # namespace there would let ``extends: "evil/org/repo"`` bypass the
        # host-pin and route a credential to ``evil`` (Security Finding F1), so
        # the first segment is parsed as a (cross-)host and rejected.
        if is_gitlab_hostname(leaf_host) and not host_like:
            return None
        try:
            return (urlsplit(f"//{first}").hostname or "").lower() or None
        except ValueError:
            return None
    return None


def _validate_extends_host(
    leaf_host: str | None, extends_ref: str, leaf_port: int | None = None
) -> None:
    """Reject ``extends:`` refs that point at a different host than the leaf.

    Raises :class:`PolicyInheritanceError` (imported lazily to avoid a
    module-level cycle) when the ``extends:`` ref names a host that does
    not match *leaf_host*. Pure shorthand refs (``owner/repo``, ``org``)
    are intrinsically same-host and always pass.

    See Security Finding F1: a malicious org policy author setting
    ``extends: "evil.example.com/org/.github"`` could otherwise route
    ``git credential fill`` against an attacker-controlled host.
    """
    from . import inheritance as _inheritance_mod

    extends_host = _extract_extends_host(extends_ref, leaf_host)
    if extends_host is None:
        return  # shorthand: intrinsically same-host, allowed.

    if leaf_host is None:
        raise _inheritance_mod.PolicyInheritanceError(
            f"Policy extends: cross-host reference rejected "
            f"(leaf host: <unknown>, extends host: {extends_host}); "
            f"cross-host policy chains are not allowed"
        )

    if extends_host != leaf_host.lower():
        raise _inheritance_mod.PolicyInheritanceError(
            f"Policy extends: cross-host reference rejected "
            f"(leaf host: {leaf_host}, extends host: {extends_host}); "
            f"cross-host policy chains are not allowed"
        )
    if crossed := extends_origin_crossed(leaf_host, leaf_port, extends_ref):
        raise _inheritance_mod.PolicyInheritanceError(crossed)


def _resolve_ado_parent_ref(
    parent_ref: str,
    current_source: str,
    leaf_host: str,
) -> tuple[str, str, str, str] | None:
    """Normalize an ADO parent ref to ``(org, project, repo, host)``."""
    current_parts = _strip_source_prefix(current_source).split("/")
    if is_visualstudio_legacy_hostname(leaf_host):
        current_org = leaf_host[: -len(".visualstudio.com")]
    elif len(current_parts) >= 2:
        current_org = current_parts[1]
    else:
        current_org = ""

    if parent_ref == "org":
        resolved = (current_org, ADO_POLICY_PROJECT, ADO_POLICY_REPOSITORY, leaf_host)
    else:
        parts = parent_ref.strip("/").split("/")
        explicit_host = _extract_extends_host(parent_ref)
        if explicit_host is None and len(parts) == 2:
            resolved = (current_org, parts[0], parts[1], leaf_host)
        elif explicit_host and is_visualstudio_legacy_hostname(explicit_host) and len(parts) >= 3:
            resolved = (
                explicit_host[: -len(".visualstudio.com")],
                parts[1],
                "/".join(parts[2:]),
                explicit_host,
            )
        elif explicit_host and is_azure_devops_hostname(explicit_host) and len(parts) >= 4:
            resolved = (
                parts[1],
                parts[2],
                "/".join(parts[3:]),
                explicit_host,
            )
        else:
            return None

    return resolved if all(resolved[:3]) else None


def _chain_parent_file(parent_ref: str) -> bool:
    """An ``extends:`` ref the chain loads as a local file (any other is remote)."""
    return not parent_ref.startswith(("http://", "https://")) and Path(parent_ref).is_file()


def _fetch_chain_parent(
    parent_ref: str,
    *,
    current_source: str,
    leaf_host: str | None,
    project_root: Path,
    no_cache: bool,
    cache_only: bool = False,
    leaf_port: int | None = None,
) -> PolicyFetchResult:
    """Fetch one parent through the leaf host's policy backend."""
    if parent_ref == "org" and _SELECTED_CHAIN.get():
        # APM_POLICY_SOURCE replaces Git-remote discovery, inherited parents included.
        return PolicyFetchResult(
            source="org:org",
            error="extends: org needs Git-remote discovery, which APM_POLICY_SOURCE replaces",
            outcome="cache_miss_fetch_fail",
        )
    cache_kwargs = {"cache_only": True} if cache_only else {}
    if parent_ref.startswith(("http://", "https://")) or _chain_parent_file(parent_ref):
        return discover_policy(
            project_root,
            policy_override=parent_ref,
            no_cache=no_cache,
            **cache_kwargs,
        )
    if leaf_host and is_azure_devops_hostname(leaf_host):
        resolved = _resolve_ado_parent_ref(parent_ref, current_source, leaf_host)
        if resolved is None:
            return PolicyFetchResult(
                source=f"org:{parent_ref}",
                error=f"Invalid Azure DevOps policy reference: {parent_ref}",
                outcome="cache_miss_fetch_fail",
            )
        if override := ado_parent_override(parent_ref, resolved, leaf_host, leaf_port):
            # Another origin of the leaf's host: read exactly as the URL form is (#7236).
            return discover_policy(
                project_root, policy_override=override, no_cache=no_cache, **cache_kwargs
            )
        org, project, repo, host = resolved
        # A parent on the leaf's host is read on the leaf's port (#7236).
        port = leaf_port if host == leaf_host else None
        ado = {"org": org, "host": host, "port": port, "project_root": project_root}
        if parent_ref == "org":
            return _fetch_ado_org_policy(**ado, no_cache=no_cache, cache_only=cache_only)
        return _fetch_from_ado_repo(
            **ado, project=project, repo=repo, no_cache=no_cache, **cache_kwargs
        )
    if leaf_host and is_gitlab_hostname(leaf_host):
        return _gitlab._fetch_gitlab_chain_parent(
            parent_ref,
            current_source=current_source,
            leaf_host=leaf_host,
            port=leaf_port,
            project_root=project_root,
            no_cache=no_cache,
            cache_only=cache_only,
        )

    normalized_ref = parent_ref
    if leaf_host and leaf_host != "github.com" and _extract_extends_host(parent_ref) is None:
        if "/" in parent_ref:
            normalized_ref = f"{github_policy_origin(leaf_host, leaf_port)}/{parent_ref}"
    return discover_policy(
        project_root,
        policy_override=normalized_ref,
        no_cache=no_cache,
        **cache_kwargs,
    )


def _resolve_and_persist_chain(
    fetch_result: PolicyFetchResult,
    project_root: Path,
    *,
    no_cache: bool = False,
    cache_only: bool = False,
    discovery_opened: dict[str, None] | None = None,
) -> None:
    """Resolve inheritance chain and update cache with merged policy + chain_refs.

    Walks the ``extends:`` chain depth-first, fetching each parent via the
    single-policy fetch path.  Cycle detection on normalized ``extends:``
    refs and ``MAX_CHAIN_DEPTH`` enforcement protect against runaway or
    self-referential chains.

    GitLab ancestry composition (#2753) seeds ``ancestry_parents``: after the
    leaf's own ``extends:`` chain, every discovered ancestor (nearest first)
    joins with its own ``extends:`` chain, so an ancestor restriction applies
    even when a closer policy omits ``extends:``. An ``extends:`` naming a
    policy already in the composed chain is a duplicate ancestor: reused,
    never refetched, and not a cycle. ``MAX_CHAIN_DEPTH`` counts distinct
    policies across the whole composed chain.

    If any parent fetch fails, mark the chain incomplete and clear the
    partial policy so enforcement cannot proceed with weaker constraints.

    ``discovery_opened`` names the local policy files noted while discovery
    produced *fetch_result*, such as a cached namespace's local ancestors; they
    key the composed cache entry with the files the chain walk opens.

    Mutates *fetch_result*.policy in-place with the merged effective policy.
    Called by :func:`discover_policy_with_chain` -- not intended for direct
    use.
    """
    from . import inheritance as _inheritance_mod
    from . import opened_files as _opened_files

    leaf_source = fetch_result.source
    leaf_cache_ref = fetch_result.cache_ref or _strip_source_prefix(leaf_source)
    leaf_host, leaf_port = _derive_leaf_identity(leaf_source, project_root)
    ancestry = getattr(fetch_result, "ancestry_parents", None)
    # Composition levels run farthest ancestor first, so the chain is root-first.
    levels = [*reversed(ancestry or ()), fetch_result]
    discovered = {level.source: level for level in levels}
    # Composed (policy, source, fetch result) entries, root first.
    composed: list[tuple[ApmPolicy, str, PolicyFetchResult]] = []
    composed_sources: set[str] = set()

    def _chain_error(kind: str, refs: list[str], next_ref: str) -> Exception:
        trail = " -> ".join(_redact_policy_ref(ref) for ref in [*refs, next_ref])
        if kind == "cycle":
            message = f"Cycle detected in policy extends chain: {trail}"
        else:
            message = (
                f"Policy chain depth exceeds maximum of "
                f"{_inheritance_mod.MAX_CHAIN_DEPTH} (chain: {trail})"
            )
        return _inheritance_mod.PolicyInheritanceError(message)

    def _segment(
        level: PolicyFetchResult, nearer: set[str]
    ) -> list[tuple[ApmPolicy, str, PolicyFetchResult]] | tuple[str, int, int, PolicyFetchResult]:
        """Return *level* plus its ``extends:`` ancestors (leaf-first), or the
        ``(ref, resolved, attempted, failed)`` incomplete-chain marker on a failure."""
        seed_ref = _strip_source_prefix(level.source) if ancestry is not None else leaf_cache_ref
        # Refs followed in this segment; seeded so a self-reference is a cycle.
        visited: list[str] = [seed_ref] if level.source else []
        segment = [(level.policy, level.source, level)]
        current = level.policy
        while current.extends:
            next_ref = _ref_kind.extends_from(current.extends, segment[-1][1])
            # Host pin enforcement: must validate BEFORE any fetch so we never
            # call git credential fill against an attacker-controlled host.
            _validate_extends_host(leaf_host, next_ref, leaf_port)
            if _inheritance_mod.detect_cycle(visited, next_ref):
                raise _chain_error("cycle", visited, next_ref)
            parent_result = None
            if ancestry is not None and leaf_host:
                coordinates = _gitlab._gitlab_parent_coordinates(
                    next_ref, current_source=segment[-1][1], leaf_host=leaf_host, port=leaf_port
                )
                if coordinates is not None:
                    source = _gitlab._gitlab_source_label(leaf_host, leaf_port, *coordinates)
                    # An ancestor extending itself or a nearer namespace is a cycle.
                    if source in nearer or any(source == item[1] for item in segment):
                        raise _chain_error("cycle", visited, next_ref)
                    if source in composed_sources:
                        break  # duplicate ancestor, already composed
                    parent_result = discovered.get(source)
            if len(composed) + len(segment) + 1 > _inheritance_mod.MAX_CHAIN_DEPTH:
                raise _chain_error("depth", visited, next_ref)
            if parent_result is None:
                parent_result = _fetch_chain_parent(
                    next_ref,
                    current_source=segment[-1][1],
                    leaf_host=leaf_host,
                    leaf_port=leaf_port,
                    project_root=project_root,
                    no_cache=no_cache,
                    cache_only=cache_only,
                )
                fetch_result.warnings.extend(parent_result.warnings)
            if parent_result.policy is None:
                # Parent fetch failed -- never enforce the weaker partial chain.
                resolved = len(composed) + len(segment)
                return next_ref, resolved, resolved + 1, parent_result
            segment.append((parent_result.policy, parent_result.source, parent_result))
            visited.append(next_ref)
            current = parent_result.policy
        return segment

    incomplete_chain = None
    # Every local file the walk opens, also one a cached parent was built from (#6475).
    with _opened_files.recording() as opened:
        for index, level in enumerate(levels):
            if level.source in composed_sources:
                continue
            if len(composed) + 1 > _inheritance_mod.MAX_CHAIN_DEPTH:
                raise _chain_error("depth", [src for _, src, _ in composed], level.source)
            if level is not fetch_result:
                fetch_result.warnings.extend(level.warnings)
            outcome = _segment(level, {nearer.source for nearer in levels[index + 1 :]})
            if isinstance(outcome, tuple):
                incomplete_chain = outcome
                break
            composed.extend(reversed(outcome))
            composed_sources.update(source for _, source, _ in outcome)

    # Keep the nearest stale policy's refresh diagnostic. Continue merging its
    # usable cached policy, but never relabel that ancestry as fresh or replace
    # a nearer failure with a farther one. The leaf counts only when composed.
    stale_ancestor = next(
        (
            result
            for _, _, result in reversed(composed)
            if result.outcome == "cached_stale"
            and (result is not fetch_result or ancestry is not None)
        ),
        None,
    )
    chain_policies = [policy for policy, _, _ in composed]
    chain_sources = [source for _, source, _ in composed]

    if incomplete_chain is not None:
        ref, resolved, attempted, failed = incomplete_chain
        fetch_result.outcome = "incomplete_chain"
        fetch_result.error = (
            f"Policy chain incomplete: {_redact_policy_ref(ref)} unreachable "
            f"({resolved} of {attempted} policies resolved)"
        )
        if failed.outcome == "unsupported_schema":
            # An ancestor this APM cannot read names its contract (#6626).
            fetch_result.outcome, fetch_result.error = failed.outcome, failed.error
        fetch_result.policy = None
        return
    # No actual ancestors fetched -- nothing to merge or re-cache.
    if len(chain_policies) == 1 and ancestry is None:
        return

    # chain_policies is already ordered [root, ..., leaf].
    merged = _inheritance_mod.resolve_policy_chain(chain_policies, chain_sources)
    # The composition keeps every level's required contract, else the leaf's pin.
    with_policy_contract(merged, *compose_contract(fetch_result.policy, chain_policies))
    fetch_result.warnings[:] = normalize_schema_notices(fetch_result.warnings)
    # Each composed policy's own evidence, in the merge's order (#6000).
    fetch_result.rule_origins = _attribution.compose_origins(
        [_level_origins(result, policy) for policy, _, result in composed]
    )
    chain_refs = [_strip_source_prefix(src) for src in chain_sources if src]
    if ancestry is not None:
        fetch_result.chain_sources = [_redact_policy_ref(ref) for ref in chain_refs]
        fetch_result.subgroup_scoped = _gitlab._gitlab_subgroup_scoped(chain_refs)

    cache_key = _ref_kind.leaf_cache_key(leaf_source, leaf_cache_ref) if leaf_source else ""
    if cache_key and stale_ancestor is None:
        _write_cache(
            cache_key,
            merged,
            project_root,
            chain_refs=chain_refs,
            raw_bytes_hash=fetch_result.raw_bytes_hash,
            warnings=fetch_result.warnings,
            rule_origins=fetch_result.rule_origins,
            local_files={
                **_opened_files.chain_file_identities(chain_sources),
                **_opened_files.identities([*(discovery_opened or ()), *opened]),
            },
        )

    fetch_result.policy = merged
    if stale_ancestor is not None:
        fetch_result.outcome = "cached_stale"
        fetch_result.fetch_error = stale_ancestor.fetch_error or stale_ancestor.error
        fetch_result.cached = True
        fetch_result.cache_stale = True
        fetch_result.cache_age_seconds = stale_ancestor.cache_age_seconds
        return
    fetch_result.outcome = merged_outcome(merged, ())


def _level_origins(result: PolicyFetchResult, policy: ApmPolicy):
    """One composed level's evidence: its own record, or a fresh parse's authorship."""
    origins = getattr(result, "rule_origins", None)
    if origins is not None or getattr(result, "cached", False):
        return origins
    return _attribution.single_origins(policy)


def discover_policy(project_root: Path, **kwargs) -> PolicyFetchResult:
    """:func:`_discover_policy`; an unreadable cached contract blocks, never a miss (#6626)."""
    try:
        return _discover_policy(project_root, **kwargs)
    except UnsupportedPolicySchemaError as exc:
        return _unsupported_schema(f"Cached policy: {exc}", "cache", exc)


def _discover_policy(
    project_root: Path,
    *,
    policy_override: str | None = None,
    no_cache: bool = False,
    expected_hash: str | None = None,
    cache_only: bool = False,
) -> PolicyFetchResult:
    """Discover and load the applicable policy for a project.

    Resolution order:
    1. If policy_override is a local file path -> load from file
       (an unambiguous local path that does not exist returns
       ``outcome="absent"`` with an error instead of a repo lookup)
    2. If policy_override is an https:// URL -> fetch from URL
       (http:// is rejected for security)
    3. If policy_override is "org" -> auto-discover from project's git remote
    4. If policy_override is "owner/repo" (or "host/owner/repo")
       -> fetch from that repo via GitHub Contents API
    5. If policy_override is None -> auto-discover from project's git remote

    The user-facing forms are documented in
    ``apm_cli.policy._help_text.POLICY_SOURCE_FORMS_HELP``; that constant
    is the single source of truth shared by ``apm audit --policy`` and
    ``apm policy status --policy-source``.

    The optional ``expected_hash`` (``"<algo>:<hex>"``) pins the leaf
    policy bytes; mismatches return ``outcome="hash_mismatch"`` and
    must always be treated fail-closed by callers.
    """
    if policy_override:
        path = _expand_policy_path(policy_override)
        load = lambda file: _load_from_file(file, expected_hash=expected_hash)  # noqa: E731
        if (local := _ref_kind.local_override(policy_override, path, load=load)) is not None:
            return local
        if policy_override.startswith("http://"):
            return PolicyFetchResult(
                error="Refusing plaintext http:// policy URL -- use https://",
                source=f"url:{policy_override}",
                outcome="cache_miss_fetch_fail",
            )
        if policy_override.startswith("https://"):
            result = _fetch_from_url(
                policy_override,
                project_root,
                no_cache=no_cache,
                expected_hash=expected_hash,
                cache_only=cache_only,
            )
            if cache_only and expected_hash is not None and result.outcome == "absent":
                return _unverifiable_cache_pin(expected_hash, result.source)
            return result
        if policy_override != "org":
            # Try as owner/repo reference
            result = _fetch_from_repo(
                policy_override,
                project_root,
                no_cache=no_cache,
                expected_hash=expected_hash,
                cache_only=cache_only,
            )
            if cache_only and expected_hash is not None and result.outcome == "absent":
                return _unverifiable_cache_pin(expected_hash, result.source)
            return result

    # Auto-discover from git remote
    return _auto_discover(
        project_root,
        no_cache=no_cache,
        expected_hash=expected_hash,
        cache_only=cache_only,
    )


_is_unambiguous_local_policy_path = _ref_kind.unambiguous_local_path


def _load_from_file(path: Path, *, expected_hash: str | None = None) -> PolicyFetchResult:
    """Load policy from a local file."""
    from . import opened_files as _opened_files

    _opened_files.note_opened(path)  # the replay record keys it (#6475)
    try:
        # One read feeds both hash check and parser. Local files hash content
        # with line endings normalized to LF; URL/repo keep served bytes.
        raw_bytes = path.read_bytes()
        normalized = raw_bytes.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        content = normalized.decode("utf-8")
    except Exception as e:
        return PolicyFetchResult(
            error=f"Failed to read {path}: {e}", outcome="cache_miss_fetch_fail"
        )
    source_label = f"file:{path}"
    mismatch = _verify_hash_pin(normalized, expected_hash, source_label)
    if mismatch is not None:
        if b"\r" in raw_bytes and mismatch.raw_bytes_hash:
            mismatch.error += (
                ". Local policy files are hashed with line endings normalized to LF; "
                "confirm the policy content is the approved version before changing policy.hash"
            )
        return mismatch
    try:
        policy, warnings = load_policy(content)
        outcome = "empty" if _is_policy_empty(policy) else "found"
        actual_hash = (
            _compute_hash_normalized(normalized, expected_hash)
            if expected_hash is not None
            else None
        )
        return PolicyFetchResult(
            policy=policy,
            source=source_label,
            outcome=outcome,
            raw_bytes_hash=actual_hash,
            expected_hash=expected_hash,
            warnings=warnings,
        )
    except UnsupportedPolicySchemaError as e:
        return _unsupported_schema(f"Invalid policy file {path}: {e}", source_label, e)
    except PolicyValidationError as e:
        return PolicyFetchResult(
            error=f"Invalid policy file {path}: {e}",
            outcome="malformed",
            warnings=e.warnings,
        )


def _auto_discover(
    project_root: Path,
    *,
    no_cache: bool = False,
    expected_hash: str | None = None,
    cache_only: bool = False,
) -> PolicyFetchResult:
    """Auto-discover policy by cascading through candidate repos.

    1. Read the project's remote (origin, else the single remote)
    2. Parse org + host from URL
    3. Select host profile to determine candidate repos
    4. Try each candidate in precedence order (.github-private > .github > .apm > _apm)
       - 404/absent -> continue to next candidate
       - Error (auth, timeout, malformed) -> fail-closed immediately
       - Found -> return (first match wins)
    5. All candidates exhausted -> outcome="absent"
    """
    from apm_cli.core.scope import policy_discovery_uses_git_remote

    if not policy_discovery_uses_git_remote(project_root):
        return PolicyFetchResult(
            error="User scope has no git remote",
            outcome="no_git_remote",
        )
    # Read the remote once: identity and GitLab ancestry share it.
    try:
        remote_url = _git_remote_origin_url(project_root)
    except (AmbiguousGitRemoteError, GitRemoteUnreadableError) as exc:
        # req-pl-012 (#4279): several remotes and no origin fail closed. A
        # remote git could not read is never "no remote".
        from .outcome_routing import AMBIGUOUS_GIT_REMOTE_OUTCOME, REMOTE_UNREADABLE_OUTCOME

        ambiguous = isinstance(exc, AmbiguousGitRemoteError)
        outcome = AMBIGUOUS_GIT_REMOTE_OUTCOME if ambiguous else REMOTE_UNREADABLE_OUTCOME
        return PolicyFetchResult(error=str(exc), outcome=outcome)
    identity = _extract_org_host_port_from_git_remote(project_root, remote_url=remote_url)
    if identity is None:
        return PolicyFetchResult(
            error="Could not determine org from git remote",
            outcome="no_git_remote",
        )

    org, host, port = identity
    port = remote_https_port(remote_url, port)  # never an SSH port, for any host (#7253)
    try:
        candidates = _policy_repo_candidates(host)
    except ValueError as exc:
        return PolicyFetchResult(error=str(exc), outcome="cache_miss_fetch_fail")
    is_ado = is_azure_devops_hostname(host)
    api_host = github_policy_host(remote_url, host, port)  # the remote's exact origin (#7236)
    masked_private_hint: str | None = None

    for index, candidate_repo in enumerate(candidates):
        logger.debug("Trying org policy repo candidate %s on host %s", candidate_repo, host)
        if is_ado:
            result = _fetch_ado_org_policy(
                org=org,
                host=host,
                port=port,
                project_root=project_root,
                no_cache=no_cache,
                expected_hash=expected_hash,
                cache_only=cache_only,
            )
        elif is_gitlab_hostname(host):
            result = _gitlab._fetch_gitlab_ancestry(
                candidate_repo=candidate_repo,
                remote_url=remote_url,
                org=org,
                host=host,
                port=port,
                project_root=project_root,
                no_cache=no_cache,
                expected_hash=expected_hash,
                cache_only=cache_only,
            )
        else:
            repo_ref = github_policy_refs(org, api_host, (candidate_repo,))[0]
            result = _fetch_from_repo(
                repo_ref,
                project_root,
                no_cache=no_cache,
                expected_hash=expected_hash,
                cache_only=cache_only,
            )

        # 404 / absent -> try the next candidate
        if result.outcome == "absent":
            logger.debug(
                "Policy repo candidate %s absent on host %s; trying next candidate",
                candidate_repo,
                host,
            )
            # GitHub answers 404 (not 403) for a private repo the caller
            # cannot read, so an absent .github-private may mask a permission
            # problem. Record it; it only matters if every candidate is absent.
            # ``not_found`` marks a real 404, not a cache-only miss.
            if candidate_repo == ".github-private" and _is_github_host(host) and result.not_found:
                masked_private_hint = _masked_private_policy_hint(org, candidate_repo)
            continue

        if not (is_ado or is_gitlab_hostname(host)):
            from apm_cli.policy import _cached_candidates as resolved

            # A recorded resolution lets an unreachable candidate that was absent
            # when the policy was cached fall through to that policy (#4456).
            refs = resolved.candidate_refs(org, api_host, candidates)
            resolved.record(result, refs, index, project_root)
            if not (no_cache or cache_only):
                fallback = resolved.after_failure(result, refs, index, project_root, expected_hash)
                result = fallback or result

        # Any other outcome (found, error, malformed, etc.) -> return immediately
        if result.outcome == "cache_miss_fetch_fail" and _rejected_pinned_cache(
            _github_candidate_refs(org, api_host, candidates, is_ado or is_gitlab_hostname(host)),
            project_root,
            expected_hash,
        ):
            return _unverified_pinned_cache(
                expected_hash,
                result.source,
                error=(
                    "Policy hash pin cannot be verified: the cached policy was not usable "
                    f"and a fresh fetch failed ({result.fetch_error or result.error})"
                ),
            )
        return result

    # All candidates exhausted: no policy published anywhere.
    if cache_only and expected_hash is not None:
        return _unverifiable_cache_pin(expected_hash, "")
    return PolicyFetchResult(error=None, outcome="absent", discovery_hint=masked_private_hint)


def _fetch_from_url(
    url: str,
    project_root: Path,
    *,
    no_cache: bool = False,
    expected_hash: str | None = None,
    cache_only: bool = False,
) -> PolicyFetchResult:
    """Fetch policy YAML from a direct URL."""
    safe_url = _redact_policy_ref(url)
    source_label = f"url:{safe_url}"
    cache_key = url
    cache_entry: _CacheEntry | None = None
    cache_entry_persisted = _cache_entry_files_exist(cache_key, project_root)

    # Use URL as cache key
    if not no_cache:
        cache_entry = _read_cache_entry(cache_key, project_root, expected_hash=expected_hash)
        if cache_entry is not None and not cache_entry.stale:
            outcome = "empty" if _is_policy_empty(cache_entry.policy) else "found"
            return PolicyFetchResult(
                policy=cache_entry.policy,
                rule_origins=cache_entry.rule_origins,
                source=cache_entry.source,
                cache_ref=cache_key,
                cached=True,
                cache_age_seconds=cache_entry.age_seconds,
                outcome=outcome,
                raw_bytes_hash=cache_entry.raw_bytes_hash or None,
                expected_hash=expected_hash,
                warnings=cache_entry.warnings,
            )

    if cache_only:
        result = _cache_only_policy_result(
            cache_entry,
            source_label=source_label,
            expected_hash=expected_hash,
            cache_entry_persisted=cache_entry_persisted,
        )
        result.cache_ref = cache_key
        return result

    import requests  # only a network fetch needs the HTTP stack

    fetch_error: str | None = None
    content: str | None = None

    try:
        # A raw URL gets only credentials embedded in it, never ambient ones (#5793).
        resp = policy_get(url, ambient_credentials=False)
        if resp.status_code == 404:
            return PolicyFetchResult(
                source=source_label,
                cache_ref=cache_key,
                error="404: Policy file not found",
                outcome="absent",
            )
        if 300 <= resp.status_code < 400:
            # Redirects are refused: a malicious or compromised origin
            # could otherwise bounce us to an attacker-controlled host
            # (SSRF / Referer leakage). Treat as fetch failure.
            location = _redact_policy_ref(resp.headers.get("Location", "<no Location header>"))
            fetch_error = (
                f"Refusing HTTP redirect ({resp.status_code}) from {safe_url} to {location}"
            )
        elif resp.status_code != 200:
            fetch_error = raw_policy_fetch_error(
                resp.status_code, url, safe_url, SELECTED_ORIGIN.get()
            )
        else:
            content = resp.text
    except requests.exceptions.Timeout:
        fetch_error = f"Timeout fetching {safe_url}"
    except requests.exceptions.ConnectionError:
        fetch_error = f"Connection error fetching {safe_url}"
    except Exception as e:
        fetch_error = f"Error fetching {safe_url}: {type(e).__name__}"

    if fetch_error:
        result = _stale_fallback_or_error(
            cache_entry,
            fetch_error,
            source_label,
            "cache_miss_fetch_fail",
            unverified_pin=expected_hash if cache_entry_persisted else None,
        )
        result.cache_ref = cache_key
        return result

    # Garbage-response detection: body must be valid YAML mapping
    garbage_result = _detect_garbage(content, safe_url, source_label, cache_entry)
    if garbage_result is not None:
        garbage_result.cache_ref = cache_key
        return garbage_result

    # Hash pin verification (#827) -- BEFORE parse, on raw bytes off wire.
    # A mismatch is a hard failure regardless of cache_entry availability:
    # falling back to a "good" cache when the pin doesn't match would mask
    # exactly the compromise this pin is designed to catch.
    mismatch = _verify_hash_pin(content, expected_hash, source_label)
    if mismatch is not None:
        mismatch.cache_ref = cache_key
        return mismatch

    try:
        policy, warnings = load_policy(content)
    except PolicyValidationError as e:
        result = _malformed_refresh(
            cache_entry, f"Invalid policy from {safe_url}: {e}", source_label, e
        )
        result.cache_ref = cache_key
        return result

    chain_refs = [url]
    actual_hash = _compute_hash_normalized(content, expected_hash)
    if policy.extends is None:
        _write_cache(
            cache_key,
            policy,
            project_root,
            chain_refs=chain_refs,
            raw_bytes_hash=actual_hash,
            warnings=warnings,
            raw_content=content,
        )
    outcome = "empty" if _is_policy_empty(policy) else "found"
    return PolicyFetchResult(
        policy=policy,
        source=source_label,
        cache_ref=cache_key,
        outcome=outcome,
        raw_bytes_hash=actual_hash,
        expected_hash=expected_hash,
        warnings=warnings,
    )


def _fetch_from_repo(
    repo_ref: str,
    project_root: Path,
    *,
    no_cache: bool = False,
    expected_hash: str | None = None,
    cache_only: bool = False,
) -> PolicyFetchResult:
    """Fetch apm-policy.yml from a GitHub repo via Contents API.

    repo_ref format: "owner/.github" or "host/owner/.github"
    """
    source_label = f"org:{repo_ref}"
    cache_entry: _CacheEntry | None = None
    cache_entry_persisted = _cache_entry_files_exist(repo_ref, project_root)

    if not no_cache:
        cache_entry = _read_cache_entry(repo_ref, project_root, expected_hash=expected_hash)
        if cache_entry is not None and not cache_entry.stale:
            return _cached_entry_result(cache_entry, expected_hash, "")

    if cache_only:
        return _cache_only_policy_result(
            cache_entry,
            source_label=source_label,
            expected_hash=expected_hash,
            cache_entry_persisted=cache_entry_persisted,
        )

    content, error = _fetch_github_contents(repo_ref, "apm-policy.yml")

    if error:
        # 404 = no policy, not an error
        if error.startswith("404:"):
            return PolicyFetchResult(source=source_label, outcome="absent", not_found=True)
        # Fetch failed -- try stale cache fallback
        return _stale_fallback_or_error(
            cache_entry,
            error,
            source_label,
            "cache_miss_fetch_fail",
            unverified_pin=expected_hash if cache_entry_persisted else None,
        )

    if content is None:
        return PolicyFetchResult(source=source_label, outcome="absent")

    # Garbage-response detection
    garbage_result = _detect_garbage(content, repo_ref, source_label, cache_entry)
    if garbage_result is not None:
        return garbage_result

    # Hash pin verification (#827) -- BEFORE parse, on raw bytes off wire.
    mismatch = _verify_hash_pin(content, expected_hash, source_label)
    if mismatch is not None:
        return mismatch

    try:
        policy, warnings = load_policy(content)
    except PolicyValidationError as e:
        return _malformed_refresh(
            cache_entry, f"Invalid policy in {repo_ref}: {e}", source_label, e
        )

    chain_refs = [repo_ref]
    actual_hash = _compute_hash_normalized(content, expected_hash)
    if policy.extends is None:
        _write_cache(
            repo_ref,
            policy,
            project_root,
            chain_refs=chain_refs,
            raw_bytes_hash=actual_hash,
            warnings=warnings,
            raw_content=content,
        )
    outcome = "empty" if _is_policy_empty(policy) else "found"
    return PolicyFetchResult(
        policy=policy,
        source=source_label,
        outcome=outcome,
        raw_bytes_hash=actual_hash,
        expected_hash=expected_hash,
        warnings=warnings,
    )


@memoized_per_invocation("github-policy-404", keep=lambda r: str(r[1]).startswith("404:"))
def _fetch_github_contents(
    repo_ref: str,
    file_path: str,
) -> tuple[str | None, str | None]:
    """Fetch file contents from GitHub API.

    Returns (content_string, error_string). One will be None.
    """
    import requests

    parsed = github_policy_repo(repo_ref)  # "[host[:port]/]owner/repo"
    if parsed is None:
        return None, f"Invalid repo reference: {repo_ref}"
    host, port, owner, repo = parsed
    try:  # the host-provider owner builds the API base (#5575)
        api_url = f"{github_api_base(host, port)}/repos/{owner}/{repo}/contents/{file_path}"
    except ValueError as exc:
        return None, str(exc)

    from ..core.auth_outcome import AuthAttemptFailed

    def _request(token: str | None, _git_env: dict[str, str]):
        from ..core.auth import AuthResolver

        headers = {"Accept": "application/vnd.github.v3+json"}
        headers.update(AuthResolver.github_rest_headers(token))
        resp = policy_get(api_url, headers=headers)
        if resp.status_code != 200:
            raise AuthAttemptFailed(response=resp)
        return resp

    try:
        # Per-org GITHUB_APM_PAT_{ORG} applies to <org>/.github, and a rejected
        # credential walks the same fallback chain as dependency access.
        resp = _policy_auth_resolver().try_with_fallback(
            host,
            _request,
            org=owner,
            port=port,
            path=f"{owner}/{repo}",
            unauth_first=False,
        )
        data = resp.json()
        if data.get("encoding") == "base64" and data.get("content"):
            content = base64.b64decode(data["content"]).decode("utf-8")
            return content, None
        elif data.get("content"):
            return data["content"], None
        else:
            return None, f"Unexpected response format from {repo_ref}"
    except AuthAttemptFailed as failed:
        status = getattr(failed.response, "status_code", None)
        if status == 404:
            return None, "404: Policy file not found"
        if status == 403:
            return None, f"403: Access denied to {repo_ref}"
        if isinstance(status, int) and 300 <= status < 400:
            location = failed.response.headers.get("Location", "<no Location header>")
            return None, (f"Refusing HTTP redirect ({status}) from {api_url} to {location}")
        return None, f"HTTP {status} fetching policy from {repo_ref}"
    except requests.exceptions.Timeout:
        return None, f"Timeout fetching policy from {repo_ref}"
    except requests.exceptions.ConnectionError:
        return None, f"Connection error fetching policy from {repo_ref}"
    except Exception as e:
        return None, f"Error fetching policy from {repo_ref}: {e}"


def _policy_auth_resolver():
    """Return the AuthResolver every policy repository fetch routes through."""
    from ..core import auth, policy_fetch_ledger

    policy_fetch_ledger.note_fetch_attempt("repository")  # before any credential lookup
    return auth.AuthResolver()


# ---------------------------------------------------------------------------
# ADO policy fetch
# ---------------------------------------------------------------------------


def _fetch_from_ado_repo(
    *,
    org: str,
    project: str,
    repo: str,
    host: str,
    port: int | None = None,
    project_root: Path,
    no_cache: bool = False,
    expected_hash: str | None = None,
    cache_only: bool = False,
) -> PolicyFetchResult:
    """Fetch apm-policy.yml from an Azure DevOps repo.

    Mirrors ``_fetch_from_repo`` but uses ``_fetch_ado_contents`` (ADO
    Items API) instead of ``_fetch_github_contents`` (GitHub Contents API).
    """
    host_label = f"{host}:{port}" if port is not None else host
    repo_ref = f"{host_label}/{org}/{project}/{repo}"
    source_label = f"org:{repo_ref}"
    cache_entry: _CacheEntry | None = None
    cache_entry_persisted = _cache_entry_files_exist(repo_ref, project_root)

    if not no_cache:
        cache_entry = _read_cache_entry(repo_ref, project_root, expected_hash=expected_hash)
        if cache_entry is not None and not cache_entry.stale:
            return _cached_entry_result(cache_entry, expected_hash, "")

    if cache_only:
        return _cache_only_policy_result(
            cache_entry,
            source_label=source_label,
            expected_hash=expected_hash,
            cache_entry_persisted=cache_entry_persisted,
        )

    fetch_kwargs = {"host": host}
    if port is not None:
        fetch_kwargs["port"] = port
    content, error = _fetch_ado_contents(
        org,
        project,
        repo,
        "apm-policy.yml",
        **fetch_kwargs,
    )

    if error:
        if error.startswith("404:"):
            return PolicyFetchResult(source=source_label, outcome="absent", not_found=True)
        return _stale_fallback_or_error(
            cache_entry,
            error,
            source_label,
            "cache_miss_fetch_fail",
            unverified_pin=expected_hash if cache_entry_persisted else None,
        )

    if content is None:
        return PolicyFetchResult(source=source_label, outcome="absent")

    garbage_result = _detect_garbage(content, repo_ref, source_label, cache_entry)
    if garbage_result is not None:
        return garbage_result

    mismatch = _verify_hash_pin(content, expected_hash, source_label)
    if mismatch is not None:
        return mismatch

    try:
        policy, warnings = load_policy(content)
    except PolicyValidationError as e:
        return _malformed_refresh(
            cache_entry, f"Invalid policy in {repo_ref}: {e}", source_label, e
        )

    chain_refs = [repo_ref]
    actual_hash = _compute_hash_normalized(content, expected_hash)
    if policy.extends is None:
        _write_cache(
            repo_ref,
            policy,
            project_root,
            chain_refs=chain_refs,
            raw_bytes_hash=actual_hash,
            warnings=warnings,
            raw_content=content,
        )
    outcome = "empty" if _is_policy_empty(policy) else "found"
    return PolicyFetchResult(
        policy=policy,
        source=source_label,
        outcome=outcome,
        raw_bytes_hash=actual_hash,
        expected_hash=expected_hash,
        warnings=warnings,
    )


def _fetch_ado_org_policy(**fetch_kwargs) -> PolicyFetchResult:
    primary = _fetch_from_ado_repo(
        project=ADO_POLICY_PROJECT, repo=ADO_POLICY_REPOSITORY, **fetch_kwargs
    )
    if not primary.not_found:
        return primary
    legacy = _fetch_from_ado_repo(
        project=_LEGACY_ADO_POLICY_PROJECT, repo=_LEGACY_ADO_POLICY_REPOSITORY, **fetch_kwargs
    )
    if legacy.found:
        legacy.warnings.append(_LEGACY_ADO_POLICY_WARNING)
    return legacy


def _fetch_ado_contents(
    org: str,
    project: str,
    repo: str,
    file_path: str,
    *,
    host: str = "dev.azure.com",
    port: int | None = None,
) -> tuple[str | None, str | None]:
    """Fetch file contents from Azure DevOps Items API.

    Returns ``(content_string, error_string)``. One will be ``None``.
    """
    import requests

    api_url = build_ado_api_url(
        org,
        project,
        repo,
        file_path,
        host=host,
        port=port,
    )
    host_label = f"{host}:{port}" if port is not None else host
    repo_ref = f"{host_label}/{org}/{project}/{repo}"

    from ..core.auth_chain import authorization_headers
    from ..core.auth_outcome import AuthAttemptFailed

    auth_resolver = _policy_auth_resolver()

    def _request(_token: str | None, git_env: dict[str, str]):
        # Send exactly the credential the auth chain selected (PAT, az
        # bearer, or the path-scoped helper); ambient netrc never replaces it.
        response = policy_get(
            api_url,
            headers=authorization_headers(git_env),
            ambient_credentials=False,
        )
        if response.status_code != 200:
            raise AuthAttemptFailed(response=response)
        return response

    try:
        resp = auth_resolver.try_with_fallback(
            host,
            _request,
            org=org,
            port=port,
            path=f"{org}/{project}/_git/{repo}",
            unauth_first=False,
        )
        # ADO Items API returns raw file content by default
        return resp.text, None
    except AuthAttemptFailed as failed:
        status = getattr(failed.response, "status_code", None)
        if status == 404:
            return None, "404: Policy file not found"
        if isinstance(status, int) and 300 <= status < 400:
            location = failed.response.headers.get("Location", "<no Location header>")
            return None, (f"Refusing HTTP redirect ({status}) from {api_url} to {location}")
        return None, f"HTTP {status} fetching policy from {repo_ref}"
    except requests.exceptions.Timeout:
        return None, f"Timeout fetching policy from {repo_ref}"
    except requests.exceptions.ConnectionError:
        return None, f"Connection error fetching policy from {repo_ref}"
    except AdoAuthChainExhaustedError as exc:
        error_kwargs = {"org": org, "attempts": exc.attempts}
        if port is not None:
            error_kwargs["port"] = port
        remediation = auth_resolver.build_error_context(
            host,
            "fetch org policy",
            **error_kwargs,
        )
        return None, f"{exc}: Access denied to {repo_ref}{remediation}"
    except Exception as e:
        return None, f"Error fetching policy from {repo_ref}: {e}"


# ---------------------------------------------------------------------------
# GitLab policy fetch
# ---------------------------------------------------------------------------


# -- Cache ----------------------------------------------------------


def _rejected_pinned_cache(
    refs: tuple[str, ...], project_root: Path, expected_hash: str | None
) -> bool:
    """Whether a pinned project holds a persisted policy cache entry it cannot use."""
    if expected_hash is None:
        return False
    return any(
        _cache_entry_files_exist(ref, project_root)
        and _read_cache_entry(ref, project_root, expected_hash=expected_hash) is None
        for ref in refs
    )


def _get_cache_dir(project_root: Path) -> Path:
    """Return the user-owned policy cache directory for one project."""
    cache_root = get_cache_root()
    project_identity = str(project_root.expanduser().resolve()).encode("utf-8")
    project_key = hashlib.sha256(project_identity).hexdigest()[:16]
    project_dir = cache_root / POLICY_CACHE_DIR / project_key
    if _SELECTED_CHAIN.get():
        # Selected-source resolution never shares an entry with discovery or an
        # inspection (#5547): a directory no source ref can name.
        project_dir = project_dir / "selected-source"
    return ensure_path_within(project_dir, cache_root)


def _resolution_record_path(refs: list[str], project_root: Path) -> Path:
    """Where discovery records which candidate resolved, and those absent above it."""
    key = _cache_key("resolution:" + "|".join(refs))
    return _get_cache_dir(project_root) / f"{key}.resolution.json"


def _cached_entry_result(
    entry: _CacheEntry, expected_hash: str | None, fetch_error: str
) -> PolicyFetchResult:
    """Serve one cache entry: fresh as found, stale with *fetch_error* (#4456)."""
    if entry.stale:
        return _stale_fallback_or_error(entry, fetch_error, entry.source, "cache_miss_fetch_fail")
    return PolicyFetchResult(
        policy=entry.policy,
        rule_origins=entry.rule_origins,
        source=entry.source,
        cached=True,
        cache_age_seconds=entry.age_seconds,
        outcome="empty" if _is_policy_empty(entry.policy) else "found",
        raw_bytes_hash=entry.raw_bytes_hash or None,
        expected_hash=expected_hash,
        warnings=entry.warnings,
    )


def _cache_entry_files_exist(repo_ref: str, project_root: Path) -> bool:
    """Return whether both persisted files exist for one policy source."""
    cache_dir = _get_cache_dir(project_root)
    key = _cache_key(repo_ref)
    return (cache_dir / f"{key}.yml").is_file() and (cache_dir / f"{key}.meta.json").is_file()


def policy_cache_available(project_root: Path) -> bool:
    """Return whether the project has any complete persisted policy entry."""
    cache_dir = _get_cache_dir(project_root)
    if not cache_dir.is_dir():
        return False
    for policy_file in cache_dir.glob("*.yml"):
        metadata_file = cache_dir / f"{policy_file.stem}.meta.json"
        if metadata_file.is_file():
            return True
    return False


def _policy_to_dict(policy: ApmPolicy) -> dict:
    """Serialize an ApmPolicy to a dict matching the YAML schema."""

    def _opt_list(val: tuple[str, ...] | None) -> list | None:
        return None if val is None else list(val)

    serialized = {
        "name": policy.name,
        "version": policy.version,
        "extends": policy.extends,
        "enforcement": policy.enforcement,
        "fetch_failure": policy.fetch_failure,
        "cache": {"ttl": policy.cache.ttl},
        "dependencies": {
            "allow": _opt_list(policy.dependencies.allow),
            "deny": _opt_list(policy.dependencies.deny),
            "require": _opt_list(policy.dependencies.require),
            "require_resolution": policy.dependencies.require_resolution,
            "max_depth": policy.dependencies.max_depth,
            "require_pinned_constraint": policy.dependencies.require_pinned_constraint,
        },
        "mcp": {
            "allow": _opt_list(policy.mcp.allow),
            "deny": list(policy.mcp.deny),
            "transport": {
                "allow": _opt_list(policy.mcp.transport.allow),
            },
            "self_defined": policy.mcp.self_defined,
            "trust_transitive": policy.mcp.trust_transitive,
            "require_pinned_version": policy.mcp.require_pinned_version,
        },
        "compilation": {
            "target": {
                "allow": _opt_list(policy.compilation.target.allow),
                "enforce": policy.compilation.target.enforce,
            },
            "strategy": {
                "enforce": policy.compilation.strategy.enforce,
            },
            "source_attribution": policy.compilation.source_attribution,
        },
        "manifest": {
            "required_fields": list(policy.manifest.required_fields),
            "scripts": policy.manifest.scripts,
            "content_types": policy.manifest.content_types,
            "require_explicit_includes": policy.manifest.require_explicit_includes,
            "require_explicit_targets": policy.manifest.require_explicit_targets,
        },
        "unmanaged_files": {
            "action": policy.unmanaged_files.action,
            "directories": _opt_list(policy.unmanaged_files.directories),
            "exclude": _opt_list(policy.unmanaged_files.exclude),
        },
        "registry_source": {
            "require": list(policy.registry_source.require),
            "allow_non_registry": policy.registry_source.allow_non_registry,
        },
        "security": {
            "audit": {
                "on_install": policy.security.audit.on_install,
                "external": _opt_list(policy.security.audit.external),
                "scanners": None
                if policy.security.audit.scanners is None
                else {
                    name: {"allow_args": governance.allow_args}
                    for name, governance in policy.security.audit.scanners
                },
                "fail_on_drift": policy.security.audit.fail_on_drift,
            },
            "integrity": {
                "require_hashes": policy.security.integrity.require_hashes,
            },
        },
        "executables": {
            "deny_all": policy.executables.deny_all,
            "deny": list(policy.executables.deny),
            "require": list(policy.executables.require),
            "recommend": list(policy.executables.recommend),
            "enforce": list(policy.executables.enforce),
        },
    }
    if policy.marketplace.allow is not None:
        serialized["marketplace"] = {"allow": list(policy.marketplace.allow)}
    if policy.bin_deploy.deny_all or policy.bin_deploy.deny:
        serialized["bin_deploy"] = {
            "deny_all": policy.bin_deploy.deny_all,
            "deny": list(policy.bin_deploy.deny),
        }
    return serialized


def _serialize_policy(policy: ApmPolicy) -> str:
    """Serialize an ApmPolicy to deterministic YAML for caching."""
    return yaml.dump(
        _policy_to_dict(policy), default_flow_style=False, sort_keys=True
    )  # yaml-io-exempt


def _malformed_refresh(
    cache_entry: _CacheEntry | None,
    error: str,
    source_label: str,
    exc: PolicyValidationError,
) -> PolicyFetchResult:
    """A refreshed policy failed validation: keep a usable cached policy (#4476).

    Like a garbage response or a fetch failure, the refresh did not yield a
    usable policy, so a cached one within the stale window stays applied.
    Without one, the outcome is ``malformed``. A ``$schema`` naming a contract
    this APM cannot read is ``unsupported_schema`` and never falls back (#6626).
    """
    if isinstance(exc, UnsupportedPolicySchemaError):
        return _unsupported_schema(error, source_label, exc)
    if cache_entry is not None:
        return _stale_fallback_or_error(cache_entry, error, source_label, "malformed")
    return PolicyFetchResult(
        error=error, source=source_label, outcome="malformed", warnings=exc.warnings
    )


def _read_cache_entry(
    repo_ref: str,
    project_root: Path,
    ttl: int | None = None,
    *,
    expected_hash: str | None = None,
) -> _CacheEntry | None:
    """Read cache entry with stale-awareness.

    Returns:
    * ``_CacheEntry(stale=False)`` -- within TTL, ready for immediate use
    * ``_CacheEntry(stale=True)``  -- past TTL but within MAX_STALE_TTL
    * ``None``                     -- no cache file, corrupt, past MAX_STALE_TTL,
                                       or pin verification failure (#827).

    With *expected_hash* the entry's stored leaf bytes must hash to the pin
    and are parsed; otherwise the caller fetches again (#827). Without an
    explicit *ttl*, staleness follows ``cache.ttl`` bounded by ``capped_ttl``.
    """
    from . import opened_files as _opened_files

    cache_dir = _get_cache_dir(project_root)
    key = _cache_key(repo_ref)
    policy_file = cache_dir / f"{key}.yml"
    meta_file = cache_dir / f"{key}.meta.json"

    if not policy_file.exists() or not meta_file.exists():
        return None

    try:
        meta = load_cache_meta(meta_file)
        if meta is None:
            return None
        if meta.get("schema_version") != CACHE_SCHEMA_VERSION:
            if cache_writes_allowed():
                meta_file.unlink(missing_ok=True)
            return None
        if not _opened_files.chain_files_unchanged(meta.get("local_files")):
            return None  # a local chain file changed: re-resolve the chain (#6475)

        cached_at = meta.get("cached_at", 0)
        age = int(time.time() - cached_at)

        if age < 0 or age > MAX_STALE_TTL:
            return None  # From the future, or past MAX_STALE_TTL: unusable

        raw_bytes_hash = meta.get("raw_bytes_hash", "") or ""
        serialized = cached_document(policy_file, meta, expected_hash, repo_ref)
        if not _cached_policy_verified(serialized, meta, expected_hash):
            return None

        # The sidecar preserves warnings from the authored cold input. Parser
        # warnings from canonical cache YAML are intentionally not user-facing.
        policy, _warnings = load_policy(serialized)
        # The unmanaged rule's floors and the layer that set it (#7084, #7210).
        policy = _attribution.with_cached_unmanaged(policy, meta)
        # Canonical cache YAML spells out every field: it proves no authorship.
        forget_authorship(policy)
        effective_ttl = capped_ttl(policy.cache.ttl) if ttl is None else ttl
        cached_warnings = meta.get("warnings", [])
        if not isinstance(cached_warnings, list):
            cached_warnings = []
        else:
            cached_warnings = [str(warning) for warning in cached_warnings]

        # Determine source label
        if repo_ref.startswith("http://") or repo_ref.startswith("https://"):
            source = f"url:{_redact_policy_ref(repo_ref)}"
        else:
            source = f"org:{repo_ref}"

        return _CacheEntry(
            policy=policy,
            source=source,
            age_seconds=age,
            stale=age > effective_ttl,
            chain_refs=[_redact_policy_ref(str(ref)) for ref in meta.get("chain_refs", [repo_ref])],
            warnings=cached_warnings,
            fingerprint=meta.get("fingerprint", ""),
            raw_bytes_hash=raw_bytes_hash,
            rule_origins=_attribution.origins_from_cache(
                meta.get("rule_origins"),
                fingerprint=meta.get("fingerprint", ""),
                chain_refs=[str(ref) for ref in meta.get("chain_refs", [repo_ref])],
            ),
        )
    except UnsupportedPolicySchemaError:
        raise  # a contract this reader cannot honour blocks; never a cache miss
    except Exception:
        return None


def _read_cache(
    repo_ref: str,
    project_root: Path,
    ttl: int | None = None,
) -> PolicyFetchResult | None:
    """Read policy from cache if still valid (within TTL).

    Legacy wrapper around ``_read_cache_entry`` for backward compatibility.
    The cached effective policy's TTL applies unless *ttl* is explicit.
    Returns None if cache miss, expired, or past MAX_STALE_TTL.
    """
    entry = _read_cache_entry(repo_ref, project_root, ttl=ttl)
    if entry is None or entry.stale:
        return None
    outcome = "empty" if _is_policy_empty(entry.policy) else "found"
    return PolicyFetchResult(
        policy=entry.policy,
        rule_origins=entry.rule_origins,
        source=entry.source,
        cached=True,
        cache_age_seconds=entry.age_seconds,
        outcome=outcome,
        warnings=entry.warnings,
    )


_CACHE_PAIR_LOCK = threading.Lock()


def _write_cache(
    repo_ref: str,
    policy: ApmPolicy,
    project_root: Path,
    *,
    chain_refs: list[str] | None = None,
    raw_bytes_hash: str | None = None,
    warnings: list[str] | None = None,
    raw_content: str | bytes | None = None,
    rule_origins=None,
    local_files: dict[str, str] | None = None,
) -> None:
    """Write merged effective policy and metadata to cache atomically.

    Uses temp file + ``robust_replace()`` to prevent torn writes from parallel
    installs.  Both the policy file and metadata sidecar are written
    atomically and independently.

    ``raw_content`` is the fetched leaf document (only for unextended
    leaves); a pinned read verifies and parses it instead (#827).
    ``rule_origins`` is the composition's attribution evidence (#6000); a
    single freshly parsed policy supplies its own. ``local_files`` names the
    local chain files the merged policy was built from, by content (#6475).
    """
    if not cache_writes_allowed():
        return
    cache_dir = _get_cache_dir(project_root)
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = _cache_key(repo_ref)
    policy_file = cache_dir / f"{key}.yml"
    meta_file = cache_dir / f"{key}.meta.json"

    serialized = _serialize_policy(policy)
    # The contract lines lead the cached document, so a reload re-validates it (#6626).
    serialized = contract_header(policy) + serialized
    fingerprint = _policy_fingerprint(serialized)

    # The document and its metadata are one pair: a reader rejects a document
    # whose recorded fingerprint differs (#4218), so writers in this process
    # replace the pair together.
    with _CACHE_PAIR_LOCK:
        # Unique tmp suffix to avoid collisions from parallel writers
        uid = f"{os.getpid()}.{threading.get_ident()}"

        # Atomic write: policy file
        tmp_policy = cache_dir / f"{key}.{uid}.yml.tmp"
        try:
            tmp_policy.write_text(serialized, encoding="utf-8")
            # On Windows a concurrent reader's open handle blocks the replace
            # for a moment; failing here would leave a torn pair (#4601).
            robust_replace(tmp_policy, policy_file)
        except OSError:
            # Best-effort cleanup
            try:  # noqa: SIM105
                tmp_policy.unlink(missing_ok=True)
            except OSError:
                pass
            return
        store_raw_leaf(policy_file, raw_content, uid)
        persisted_chain_refs = chain_refs if chain_refs is not None else [repo_ref]
        meta = {
            "repo_ref": _redact_policy_ref(repo_ref),
            "cached_at": time.time(),
            "chain_refs": [_redact_policy_ref(ref) for ref in persisted_chain_refs],
            "warnings": warnings or [],
            "schema_version": CACHE_SCHEMA_VERSION,
            "fingerprint": fingerprint,
            "raw_bytes_hash": raw_bytes_hash or "",
        }
        if rule_origins is None and len(meta["chain_refs"]) == 1:
            rule_origins = _attribution.single_origins(policy)
        evidence = _attribution.origins_to_cache(
            rule_origins, fingerprint=fingerprint, chain_refs=meta["chain_refs"]
        )
        if evidence is not None:
            meta["rule_origins"] = evidence
        if local_files:
            meta["local_files"] = local_files
        meta.update(_attribution.unmanaged_to_cache(policy))  # floors + origin (#7084, #7210)
        tmp_meta = cache_dir / f"{key}.{uid}.meta.json.tmp"
        try:
            tmp_meta.write_text(json.dumps(meta), encoding="utf-8")
            robust_replace(tmp_meta, meta_file)
        except OSError:
            try:  # noqa: SIM105
                tmp_meta.unlink(missing_ok=True)
            except OSError:
                pass
