"""Frozen dataclasses modeling the full apm-policy.yml schema.

Every field maps 1:1 to a concrete ``apm audit`` check.

Allow-list semantics:
  * ``None``  -- "no opinion" (transparent during inheritance merge).
  * ``()``    -- "explicitly empty" (after merge: nothing is allowed).
  * ``(...)`` -- "allow only matching patterns".

Deny/require list semantics:
  * ``None``  -- "no opinion" (transparent during inheritance merge).
  * ``()``    -- "explicitly empty" (overrides parent in merge).
  * ``(...)`` -- union-merged with parent during inheritance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass(frozen=True)
class PolicyCache:
    """Cache configuration for remote policy resolution."""

    ttl: int = 3600  # seconds, default 1 hour


@dataclass(frozen=True)
class DependencyPolicy:
    """Rules governing which APM dependencies are permitted."""

    allow: tuple[str, ...] | None = None
    deny: tuple[str, ...] | None = None  # None = no opinion; () = explicit empty
    require: tuple[str, ...] | None = None  # None = no opinion; () = explicit empty
    require_resolution: str = "project-wins"  # project-wins | policy-wins | block
    max_depth: int = 50
    # When True, every direct APM dep must declare a bounded constraint
    # (exact version, caret/tilde range, bounded range, literal tag,
    # SHA, or local path). Unbounded refs ('*', bare '>=X', missing ref,
    # bare branch name) are reported as policy violations and routed
    # through ``policy.enforcement`` (off | warn | block). See
    # ``policy/_constraint_pinning.py`` for classification rules.
    require_pinned_constraint: bool = False

    @property
    def effective_deny(self) -> tuple[str, ...]:
        """Resolved deny list for runtime checks (None -> ())."""
        return self.deny if self.deny is not None else ()

    @property
    def effective_require(self) -> tuple[str, ...]:
        """Resolved require list for runtime checks (None -> ())."""
        return self.require if self.require is not None else ()


@dataclass(frozen=True)
class McpTransportPolicy:
    """Allowed MCP transport protocols.

    ``allow`` holds canonical names only (stdio, streamable-http, sse); the
    parser folds the ``http`` alias into ``streamable-http``.
    """

    allow: tuple[str, ...] | None = None


@dataclass(frozen=True)
class McpPolicy:
    """Rules governing MCP server references."""

    allow: tuple[str, ...] | None = None
    deny: tuple[str, ...] = ()
    transport: McpTransportPolicy = field(default_factory=McpTransportPolicy)
    self_defined: str = "warn"  # deny | warn | allow
    # None: not set (effective false); an explicit value makes the policy non-empty.
    trust_transitive: bool | None = None
    # When True, every registry MCP server the root apm.yml declares must name an
    # exact version (pre-release allowed). Missing, empty, 'latest', ranges and
    # wildcards are violations routed through ``policy.enforcement`` (#5542).
    require_pinned_version: bool = False


@dataclass(frozen=True)
class CompilationTargetPolicy:
    """Allowed compilation targets."""

    allow: tuple[str, ...] | None = None  # vscode, claude, all
    enforce: str | None = None


@dataclass(frozen=True)
class CompilationStrategyPolicy:
    """Compilation strategy constraints."""

    enforce: str | None = None  # distributed | single-file


@dataclass(frozen=True)
class CompilationPolicy:
    """Rules governing prompt compilation."""

    target: CompilationTargetPolicy = field(default_factory=CompilationTargetPolicy)
    strategy: CompilationStrategyPolicy = field(default_factory=CompilationStrategyPolicy)
    source_attribution: bool = False


@dataclass(frozen=True)
class ManifestPolicy:
    """Rules governing apm.yml manifest content."""

    required_fields: tuple[str, ...] = ()
    scripts: str = "allow"  # allow | deny
    content_types: dict | None = None  # {"allow": [...]}
    require_explicit_includes: bool = False
    # Audit-only: apm.yml must declare its targets (#1882). Never gates install or compile.
    require_explicit_targets: bool = False


@dataclass(frozen=True)
class UnmanagedFilesPolicy:
    """Rules for files not tracked in apm.lock.

    ``action=None`` and ``directories=None`` together mean the policy file
    expressed no ``unmanaged_files:`` section (or an empty mapping); during
    :func:`~apm_cli.policy.inheritance.merge_policies` the child is transparent
    and the parent block is inherited unchanged.

    When either field is set (including ``directories=()`` with a declared
    ``directories`` key), the merge applies escalation / union rules.
    ``action`` is then one of ``ignore`` | ``warn`` | ``deny``.

    ``exclude`` is a glob allow-list of workspace paths to suppress from the
    report -- used to silence known harness-managed artifacts. ``None`` means
    "no opinion" (transparent during merge); a set list is union-merged.
    """

    action: str | None = None  # None | ignore | warn | deny
    directories: tuple[str, ...] | None = None  # None -> no opinion; () explicit
    exclude: tuple[str, ...] | None = None  # None -> no opinion; globs to suppress
    # Each ancestor layer's own effective rule, in chain order (#7084): never authored,
    # not a field (no YAML, cache or equality shape); only inheritance.with_floors sets it.
    floors: ClassVar[tuple[UnmanagedFilesPolicy, ...]] = ()

    @property
    def effective_action(self) -> str:
        """Resolved action for runtime checks (None -> 'ignore')."""
        return self.action if self.action is not None else "ignore"


@dataclass(frozen=True)
class RegistrySourcePolicy:
    """Rules governing which registries APM dependencies may use.

    ``require``: registry names that MUST be the source for all deps.
    ``allow_non_registry``: when ``False``, any dep that is not
    registry-sourced (git, local, etc.) is blocked. Applied transitively
    across the full resolved dep graph.
    """

    require: tuple[str, ...] = ()
    allow_non_registry: bool = True


@dataclass(frozen=True)
class MarketplacePolicy:
    """Rules governing the marketplaces a root project's apm.yml may declare.

    ``allow``: origin patterns (``host/path`` globs such as
    ``github.com/contoso/*``) that every ``marketplaces:`` entry in the root
    project manifest must match (#2903 D1). ``None`` = no opinion;
    ``()`` = no declared marketplace is allowed. A local catalog has no
    origin and never matches.
    """

    allow: tuple[str, ...] | None = None


@dataclass(frozen=True)
class ScannerGovernance:
    """Per-scanner governance applied at install-time audit (org floor).

    Restrict-only by design: policy may tighten what a user/CLI can do, but it
    never injects argv tokens of its own.

      * ``allow_args`` -- ``False`` forbids *all* extra-args passthrough for the
        scanner (a governance kill-switch: user/CLI ``--external-args`` and the
        ``external.<name>.args`` config are stripped to ``()``). ``None``/``True``
        permit the (allowlist-validated) passthrough.

    ``llm`` mandation is intentionally NOT modelled in v1: forcing outbound LLM
    egress from a project-shipped ``apm-policy.yml`` would be a trust-domain
    change, so orgs forbid LLM by not enabling it / denylisting the scanner.
    """

    allow_args: bool | None = None


@dataclass(frozen=True)
class AuditPolicy:
    """Rules governing the ``apm audit`` content scan, including at install time.

    ``on_install`` semantics (mirrors the ``None = no opinion`` convention so
    inheritance merge stays transparent):
      * ``None``    -- no opinion (inherit parent / fall through to config).
      * ``"off"``   -- never run audit during ``apm install``.
      * ``"warn"``  -- run audit at install, surface findings, never block.
      * ``"block"`` -- run audit at install, fail the install on critical findings.

    ``external`` lists external SARIF scanner names (see
    ``security/external/registry.SUPPORTED_SCANNERS``) that MUST run as part of
    the install-time audit.  ``None`` = no opinion; ``()`` = explicitly none.
    Requires the ``external_scanners`` experimental flag to take effect.

    ``scanners`` carries optional per-scanner governance (see
    :class:`ScannerGovernance`) as a tuple of ``(name, governance)`` pairs to
    stay frozen/hashable, consistent with the other tuple-typed policy fields.
    ``None`` = no opinion. Enforced only at the install-time audit phase and
    only while the ``external_scanners`` flag is enabled.
    """

    on_install: str | None = None  # None | off | warn | block
    external: tuple[str, ...] | None = None  # required external scanners at install
    scanners: tuple[tuple[str, ScannerGovernance], ...] | None = None
    # When True, ``apm audit`` exits non-zero if the workspace content drifts
    # from the lockfile. Default off preserves today's advisory behavior (bare
    # ``apm audit`` renders drift but exits 0). Tighten-not-relax on merge.
    fail_on_drift: bool = False


@dataclass(frozen=True)
class IntegrityPolicy:
    """Rules governing supply-chain integrity of locked dependencies.

    ``require_hashes``: when ``True``, every non-local lockfile entry MUST carry
    a content hash. A missing or empty hash is a FAILURE (fail-closed), never a
    silent pass -- an unhashed entry could let a tampered lockfile redirect a
    download without detection. Default off preserves today's behavior. The key
    only asserts hash-presence on the lockfile entry; it does not add a second
    filesystem hash pass (the install pipeline already computes+records hashes).
    """

    require_hashes: bool = False


@dataclass(frozen=True)
class SecurityPolicy:
    """Rules governing APM's security checks (content audit and scanners)."""

    audit: AuditPolicy = field(default_factory=AuditPolicy)
    integrity: IntegrityPolicy = field(default_factory=IntegrityPolicy)


@dataclass(frozen=True)
class BinDeployPolicy:
    """Policy controls for marketplace_plugin bin/ deployment.

    ``deny_all``: when ``True``, bin/ deployment is suppressed for all
    marketplace_plugin packages regardless of the ``deny`` list.

    ``deny``: package identities whose bin/ executables must NOT be
    deployed. Entries normalize common GitHub forms (case, ``.git`` suffix,
    and ``github.com/`` prefix) before matching.
    """

    deny_all: bool = False
    deny: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExecutablesPolicy:
    """Org policy controls for executable-primitive trust (issue #1873, Gap A).

    Unifies the executable-trust vocabulary onto one noun, ``executables``,
    and closes the GRANT asymmetry: ``apm-policy.yml`` could previously only
    DENY executables (via the deprecated ``bin_deploy`` block, bin-scoped),
    never GRANT or recommend them fleet-wide.

    All five fields ratchet tighten-only through inheritance
    (:func:`~apm_cli.policy.inheritance._merge_executables`):

      * ``deny_all``  -- kill-switch denying every executable type for all
        packages (OR-merged: any ancestor's ``True`` sticks).
      * ``deny``      -- package canonical strings denied for ALL exec types
        (union-merged; absolute ceiling on DENY).
      * ``require``   -- packages whose executables are mandated PRESENT; the
        ``required-executable-untrusted`` audit hard-fails CI when a required
        package is present-but-parked (union-merged).
      * ``recommend`` -- org-vetted set; default-allow but user-overridable
        (union-merged). Bulk-accepted via ``apm approve --recommended``.
      * ``enforce``   -- v2 mandate tier (force-execute when provenance is
        verified). In v1 this NEVER force-executes: it fail-safe degrades to
        ``recommend`` with no force path (union-merged, known-but-degraded).
    """

    deny_all: bool = False
    deny: tuple[str, ...] = ()
    require: tuple[str, ...] = ()
    recommend: tuple[str, ...] = ()
    enforce: tuple[str, ...] = ()  # v2 mandate tier; v1 degrades to recommend


@dataclass(frozen=True)
class OciTrustAnchor:
    """One org trust rule for ``oci://`` dependencies (#6989, OpenAPM 0.1.106 item 3).

    ``keys``/``roots`` are ``sha256:`` fingerprints; ``key_pem``/``root_pem``
    carry inline PEM material whose bytes the parser proved hash to one of them.
    """

    path: str
    evidence: str
    keys: tuple[str, ...] = ()
    roots: tuple[str, ...] = ()
    signer_subjects: tuple[str, ...] | None = None
    key_pem: tuple[str, ...] = ()
    root_pem: tuple[str, ...] = ()


@dataclass(frozen=True)
class OciStatusPolicy:
    """Org withdrawal-status settings; ``None`` = no opinion."""

    on_unknown: str | None = None  # None | warn | block
    operator_keys: tuple[str, ...] | None = None
    publisher_keys: tuple[str, ...] | None = None
    key_pem: tuple[str, ...] = ()
    sources: tuple[tuple[str, str], ...] | None = None  # (match glob, url template)


@dataclass(frozen=True)
class OciPolicy:
    """Org settings for the read-only OCI source (#6989).

    ``trust`` is an allow-list of signers: ``None`` = no opinion, ``()`` =
    trust no org anchor. A child policy narrows it and never adds an anchor
    (:mod:`apm_cli.policy.oci_policy`). ``allow_overrides`` ``None`` reads as
    true; ``allow_oms_payload`` ``None`` reads as false for org rules and
    forbids user-scope ``oms-payload`` rules only when explicitly false.
    """

    trust: tuple[OciTrustAnchor, ...] | None = None
    status: OciStatusPolicy = field(default_factory=OciStatusPolicy)
    allow_overrides: bool | None = None
    allow_oms_payload: bool | None = None


@dataclass(frozen=True)
class ApmPolicy:
    """Top-level APM policy model."""

    name: str = ""
    version: str = ""
    extends: str | None = None  # "org", "<owner>/<repo>", or URL
    enforcement: str = "warn"  # warn | block | off
    fetch_failure: str = "warn"  # warn | block (closes #829)
    cache: PolicyCache = field(default_factory=PolicyCache)
    dependencies: DependencyPolicy = field(default_factory=DependencyPolicy)
    mcp: McpPolicy = field(default_factory=McpPolicy)
    compilation: CompilationPolicy = field(default_factory=CompilationPolicy)
    manifest: ManifestPolicy = field(default_factory=ManifestPolicy)
    unmanaged_files: UnmanagedFilesPolicy = field(default_factory=UnmanagedFilesPolicy)
    registry_source: RegistrySourcePolicy = field(default_factory=RegistrySourcePolicy)
    marketplace: MarketplacePolicy = field(default_factory=MarketplacePolicy)
    security: SecurityPolicy = field(default_factory=SecurityPolicy)
    # ``bin_deploy`` is the DEPRECATED bin-scoped predecessor of
    # ``executables`` (issue #1873). Retained one minor cycle as an alias the
    # resolver still honors for the ``bin`` exec type; new policies use
    # ``executables:`` instead.
    bin_deploy: BinDeployPolicy = field(default_factory=BinDeployPolicy)
    executables: ExecutablesPolicy = field(default_factory=ExecutablesPolicy)
    oci: OciPolicy = field(default_factory=OciPolicy)


def unmanaged_deny_refuses(policy: ApmPolicy | None) -> bool:
    """Whether ``unmanaged_files: deny`` refuses (fails the install) under *policy*: only
    with blocking enforcement. Under ``enforcement: warn`` a denied file is warned and
    kept, never a failure (#6836 FWc8a); the one predicate every personal-edit site reads."""
    return (
        policy is not None
        and policy.enforcement == "block"
        and policy.unmanaged_files.effective_action == "deny"
    )
