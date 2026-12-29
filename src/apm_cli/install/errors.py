"""Canonical exception types for the install pipeline.

Centralises typed errors raised by the install machinery so call sites
in ``commands/install.py``, ``install/pipeline.py``, ``install/phases/``,
and ``policy/install_preflight.py`` can ``except`` a single class.

Exception hierarchy
-------------------
* :class:`DirectDependencyError` -- one or more deps failed validation.
* :class:`PolicyViolationError` -- org-policy enforcement halted install.
* :class:`AuthenticationError`  -- remote-host auth failure (PAT rejected,
  bearer rejected, no credentials available).  Carries a pre-rendered
  ``diagnostic_context`` produced by
  :meth:`~apm_cli.core.auth.AuthResolver.build_error_context` so the
  renderer in ``commands/install.py`` can display actionable guidance on
  the **default** output path (not ``--verbose``-gated).  Added in #1015.

Historical note
---------------
Two classes carried the same semantic until #832: ``PolicyViolationError``
(raised from ``install/phases/policy_gate.py``) and ``PolicyBlockError``
(raised from ``policy/install_preflight.py``).  They are now consolidated
on :class:`PolicyViolationError` here.  ``PolicyBlockError`` remains as
a deprecated alias re-exported from ``policy/install_preflight`` so any
external callers keep working.
"""

from __future__ import annotations

import contextlib
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any

import click

if TYPE_CHECKING:  # pragma: no cover - import for type hints only
    from apm_cli.core.command_logger import InstallLogger
    from apm_cli.integration.mcp_config_view import CurrentMcpConfigView
    from apm_cli.policy.models import CIAuditResult
    from apm_cli.security.trust import McpAdmission


class DirectDependencyError(RuntimeError):
    """Raised when one or more direct dependencies fail validation or integration.

    Bypasses the broad ``except Exception`` wrapper in ``pipeline.py`` so the
    original message reaches ``commands/install.py`` without being double-wrapped
    as ``"Failed to resolve APM dependencies: ..."`` (same pattern as
    :class:`PolicyViolationError`).
    """


class NoEnabledTargetRequested(SystemExit):
    """Every ``--target`` is a disabled experimental target; hints are printed.

    ``install`` exits 0 without writing anything (#6328). A ``SystemExit`` so
    the install teardown treats it as an early exit and discards a ``--root``
    it created.
    """

    def __init__(self) -> None:
        super().__init__(0)


class LocalBundleFlagRefusal(click.UsageError):
    """A local bundle install refused for flags it does not take (#7538).

    Exit 2 like any usage error, shown as one ``[x]`` block without Click's usage
    lines (their only command, ``apm install --help``, installs nothing); the message
    names the command to run instead. Nothing ran, so no elapsed line is owed.
    """

    def show(self, file=None) -> None:
        from apm_cli.utils.console import _rich_echo

        # Never hard-wrapped: the printed command must copy as one line on a terminal.
        _rich_echo(self.format_message(), color="red", symbol="error", err=True, soft_wrap=True)


def _reject_shared_local_slots(refs: list[Any], source_root: Path | None) -> None:
    """Refuse two root local directories on one ``_local/<name>`` slot (#6544).

    The resolver's slot claim refuses them too, but only after scripts,
    marketplace resolution and positional validation. *refs* are in manifest
    order, production first; like the resolver's root queue, only the first
    declaration of a resolution key is selected and claims a slot.
    """
    from collections import Counter

    from apm_cli.models.dependency.materialization import MaterializationSlots

    selected: dict[str, Any] = {}
    for ref in refs:
        selected.setdefault(ref.get_resolution_key(), ref)
    local = [ref for ref in selected.values() if ref.is_local]
    # Only locals whose slot names match can collide; the claim resolves paths,
    # so it runs for those alone (count budgets, #5838).
    names = Counter(_local_slot_name(ref) for ref in local)
    slots = MaterializationSlots(Path("apm_modules"), source_root)
    for ref in local:
        if names[_local_slot_name(ref)] > 1 and (collision := slots.claim(ref)) is not None:
            raise DirectDependencyError(collision)


def _local_slot_name(ref: Any) -> str:
    """The ``_local`` directory name a root local lands in, before any path checks."""
    alias = ref.alias.strip() if isinstance(ref.alias, str) else ""
    return (alias or PurePath(ref.local_path or "").name).casefold()


def _reject_duplicate_local_refs(refs: list[Any], source_root: Path | None) -> None:
    from apm_cli.deps.local_identity import find_duplicate_local_declarations

    duplicates = find_duplicate_local_declarations(refs)
    if duplicates:
        details = "; ".join(f"{first!r} and {second!r}" for first, second in duplicates)
        raise DirectDependencyError(
            f"apm.yml declares the same local dependency directory twice: {details}. "
            "Remove the duplicate entry and re-run."
        )
    _reject_shared_local_slots(refs, source_root)


def reject_duplicate_local_declarations(apm_package: Any) -> None:
    """Refuse a manifest that names one local dependency directory twice (#5455)."""
    _reject_duplicate_local_refs(
        [*apm_package.get_apm_dependencies(), *apm_package.get_dev_apm_dependencies()],
        getattr(apm_package, "source_path", None) or getattr(apm_package, "package_path", None),
    )


def _plain_local(ref: Any) -> bool:
    """Whether *ref* is owned at ``apm_modules/_local/<name>`` (a local source, no alias)."""
    owner = ref.ownership_reference
    return bool(owner.is_local and owner.local_path and not owner.alias)


def _nesting_candidates(roots: list[Any]) -> list[Any]:
    """*roots* whose directories can nest, judged on canonical ownership paths.

    A plain local root lands at ``apm_modules/_local/<name>``, beside every
    other root, so it is dropped (sparing its path resolution) unless another
    root's directory starts with ``_local`` (an alias or a repository owner
    spelled so). A local replacement of a Git root keeps its Git ownership path.
    """
    others = [ref for ref in roots if not _plain_local(ref)]
    shares_local = any(
        str(ref.ownership_reference.alias or ref.ownership_reference.repo_url or "")
        .split("/", 1)[0]
        .casefold()
        == "_local"
        for ref in others
    )
    return roots if shares_local else others


def reject_nested_root_declarations(apm_package: Any) -> None:
    """Refuse a repository declared beside its own subdirectory package (#3699).

    Decided from apm.yml alone (root declarations through ``replace:``), so it
    refuses before any hook, script or lock write (#6448). Marketplace
    declarations resolve later; the resolver judges those with the same wording.
    """
    from apm_cli.deps.root_declarations import dev_root_kept
    from apm_cli.models.dependency.materialization import (
        nested_materialization_pairs,
        nested_root_declaration_message,
    )
    from apm_cli.models.dependency.replacement import project_manifest_dependencies

    try:
        production = project_manifest_dependencies(apm_package, include_dev=False)
        refs = project_manifest_dependencies(apm_package)
    except (ValueError, TypeError):
        return  # an unbindable or rootless replace table is the resolver's to report
    # The resolver's own root selection: a dev root production already selects is skipped.
    selected = {ref.get_resolution_key() for ref in production}
    kept = production + [ref for ref in refs[len(production) :] if dev_root_kept(ref, selected)]
    roots = _nesting_candidates([ref for ref in kept if not ref.is_marketplace])
    nested = nested_materialization_pairs(roots, Path("apm_modules"))
    if nested:
        raise DirectDependencyError(
            "\n".join(nested_root_declaration_message(outer, inner) for outer, inner in nested)
        )


def reject_manifest_before_write(
    apm_package: Any,
    logger: Any,
    *,
    cli_target: str | list[str] | None = None,
    create_config: bool = True,
    preview: bool = False,
    scope: Any = None,
) -> None:
    """Refuse a manifest install cannot honour, before the command writes anything.

    The one pre-write manifest check of ``install`` and ``update``, called
    before any hook, script, marketplace or lock write. An undeployable manifest
    target exits 2 (``phases.targets``); one local dependency directory declared
    twice raises :class:`DirectDependencyError`; a ``--target`` (*cli_target*) naming only
    disabled experimental targets prints the enable hints and raises
    :class:`NoEnabledTargetRequested` (#6328). A repository declared beside its
    own subdirectory package raises :class:`DirectDependencyError` (#6448),
    except in a *preview*, which reports it as incomplete. A ``--target`` outside apm.yml's
    declared ``targets:`` deploys as a personal harness (install/harness_overlay.py, #5955).
    """
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.phases.targets import reject_undeployable_manifest_targets
    from apm_cli.install.target_hints import only_disabled_experimental_targets

    if scope is InstallScope.USER:  # req-mf-030 (g): refuse before any script (FSjWe)
        from apm_cli.core.target_detection import reject_user_scope_empty_team
        from apm_cli.models.apm_package import package_target_selection

        reject_user_scope_empty_team(package_target_selection(apm_package))
    reject_undeployable_manifest_targets(apm_package, logger)
    reject_duplicate_local_declarations(apm_package)
    if not preview:
        reject_nested_root_declarations(apm_package)
    if only_disabled_experimental_targets(cli_target, logger, create_config=create_config):
        raise NoEnabledTargetRequested


def _declared_local_refs(data: Any) -> list[Any]:
    """The ``apm`` entries of both dependency sections that parse; others are skipped."""
    from apm_cli.models.dependency.reference import DependencyReference

    refs: list[Any] = []
    for section in ("dependencies", "devDependencies"):
        block = data.get(section) if isinstance(data, dict) else None
        entries = block.get("apm") if isinstance(block, dict) else None
        for entry in entries if isinstance(entries, list) else ():
            # The normal flow reports an entry that does not parse.
            with contextlib.suppress(Exception):
                if isinstance(entry, str):
                    refs.append(DependencyReference.parse(entry))
                elif isinstance(entry, dict):
                    refs.append(DependencyReference.parse_from_dict(entry))
    return refs


def reject_disabled_targets_before_entry(
    manifest_path: Path, cli_target: Any, logger: Any, *, packages: bool = False
) -> None:
    """:func:`reject_manifest_before_write` on the manifest file, for a disabled-only ``--target``.

    Runs at install entry, before policy discovery, marketplace reconcile and
    positional package probes, so the refusal needs no network and the
    manifest checks keep their precedence (#6328). With no manifest, an
    install naming *packages* refuses too (#6447); a bare install keeps its
    missing-manifest error. Any other ``--target`` costs no manifest read.
    """
    from apm_cli.install.target_hints import only_disabled_experimental_targets
    from apm_cli.models.apm_package import APMPackage

    if not only_disabled_experimental_targets(cli_target, None):
        return
    if not manifest_path.exists():
        if packages:
            only_disabled_experimental_targets(cli_target, logger)
            raise NoEnabledTargetRequested
        return  # a bare install keeps its missing-manifest error
    try:
        # An invalid manifest raises its exit-2 UsageError here, before any probe (#5815).
        apm_package = APMPackage.from_apm_yml(manifest_path)
    except (ValueError, OSError):  # the normal flow reports an unreadable manifest, named
        return
    reject_manifest_before_write(apm_package, logger, cli_target=cli_target)


def reject_manifest_file_before_write(manifest_path: Path, scope: Any) -> None:
    """:func:`reject_duplicate_local_declarations` before marketplaces and positionals.

    Runs once, at install entry: before the scripts gate discovers policy and
    before ``apm install -g`` reconciles marketplaces, so the manifest's
    dependency entries are checked before any network access, positional
    validation, fetch or write (#6544). It reads the raw entries in either
    *scope*, so it never prints the manifest's own warnings a second time. The
    read is quiet: a manifest or entry that does not parse falls through to the
    normal flow, which reports it. Cost: one manifest read.
    """
    from apm_cli.utils.yaml_io import load_yaml

    del scope  # both scopes read the same raw entries
    try:
        data = load_yaml(manifest_path)
    except Exception:  # the normal flow reports a missing or unreadable manifest
        return
    try:
        _reject_duplicate_local_refs(_declared_local_refs(data), manifest_path.parent)
    except DirectDependencyError:
        # An invalid manifest keeps its own error first, as v0.40.2 reported it;
        # parsing only on this path keeps the manifest's warnings to one print.
        from apm_cli.models.apm_package import APMPackage

        try:
            APMPackage.from_apm_yml(manifest_path, create_config=False)
        except Exception:
            return
        raise


class PreviewIncomplete(Exception):
    """``--dry-run`` stops where install would refuse; errors are on the context."""


class InstallFailureAlreadyRendered(RuntimeError):
    """Signal a failed install whose user-facing diagnostics are complete."""


class NonRegularPackageFileError(RuntimeError):
    """A package copy holds a FIFO, socket or device; install never reads it (#6397).

    Raised by the pre-deploy source scan (``install/noop_diff.py``) with the
    file's project-relative path; the install refuses by that name.
    """

    def __init__(self, shown: str) -> None:
        from apm_cli.core.remediation import PACKAGE_FILE_NOT_REGULAR

        self.shown = shown
        super().__init__(
            "Refusing to read a package file that is not a regular file: "
            f"{shown}. {PACKAGE_FILE_NOT_REGULAR.sentence()}"
        )


class DependencyResolutionError(RuntimeError):
    """Dependency resolution failed; *unprinted* lists the errors not yet shown (#5272).

    The resolve phase prints each error with its remedy as it raises, so the
    install summary repeats only the ones it did not print.
    """

    def __init__(self, errors: list[str], *, unprinted: list[str]) -> None:
        super().__init__(f"Dependency resolution failed: {'; '.join(errors)}")
        self.unprinted = tuple(unprinted)
        self.printed = len(errors) - len(self.unprinted)

    def summary(self) -> str:
        """Name the failure without repeating an error already printed above."""
        if self.unprinted:
            return f"Dependency resolution failed: {'; '.join(self.unprinted)}"
        noun = "error" if self.printed == 1 else "errors"
        return f"Dependency resolution failed (see the {noun} above)."


class MCPNativeConflictError(InstallFailureAlreadyRendered):
    """Native connections were preserved; actual nonconflicting writes may remain."""

    def __init__(self, message: str, *, wrote_connections: bool) -> None:
        super().__init__(message)
        self.wrote_connections = wrote_connections


class LSPUserEntryConflictError(InstallFailureAlreadyRendered):
    """Same-name LSP entries APM did not write were preserved (#4628), or
    managed entries a user edited were kept with no collector to count them (#4626).

    *preserved* maps each runtime to the server names left as the user wrote
    them; every other server in the install was still configured, and
    *wrote_servers* says whether any of them changed a config.
    """

    def __init__(
        self, message: str, *, preserved: dict[str, set[str]], wrote_servers: bool = True
    ) -> None:
        super().__init__(message)
        self.preserved = preserved
        self.wrote_servers = wrote_servers


class LSPUserEntryRefusal(LSPUserEntryConflictError):
    """An LSP user-entry conflict that wrote no server: the install commits nothing (#4697)."""

    # A check refusal: the lockfile writer scope commits nothing (#4085).
    refuses_commit = True


class RequiredIntegrationError(RuntimeError):
    """Raised when a declared MCP or LSP write cannot be completed."""


class McpOwnershipRefusal(RequiredIntegrationError):
    """A removal refused because the native entry does not prove APM's unchanged content.

    The one refusal a caller may turn into a kept-entry warning; a malformed config,
    a link refusal or a failed write keeps its own diagnosis (#4864).
    """


class AuthenticationError(RuntimeError):
    """Raised when a remote host rejects credentials or none are available.

    Parameters
    ----------
    message:
        Short summary suitable for the ``_rich_error`` header line
        (e.g. ``"Authentication failed for dev.azure.com"``).
    diagnostic_context:
        Pre-rendered multi-line guidance produced by
        :meth:`~apm_cli.core.auth.AuthResolver.build_error_context`.
        Embedded at raise time so the renderer never re-resolves.
    """

    def __init__(self, message: str, *, diagnostic_context: str = ""):
        super().__init__(message)
        self.diagnostic_context = diagnostic_context


class SshProbeConnectionError(RuntimeError):
    """A strict SSH validation probe could not connect (refused, timed out, DNS).

    The package is rejected on its own, as before #7448; the message is its reason.
    """


class FrozenInstallError(RuntimeError):
    """Raised when ``apm install --frozen`` cannot proceed.

    Three trigger conditions:

    * Lockfile (``apm.lock.yaml``) is missing entirely.
    * Lockfile is structurally out of sync with ``apm.yml`` -- a direct
      dependency declared in the manifest has no entry in the lockfile.
      In that case ``reasons`` carries one human-readable line per
      missing dep so the renderer can list them.
    * The install deploys files the committed lockfile does not record, so
      honouring req-lk-006's "never written or rewritten" would have left
      the project claiming less than it deploys -- and unclaimed files are
      outside the audit's content checks.  ``reasons`` names those paths.

    The first two are structural and run before the pipeline.  Drift in
    transitive deps or removed deps is allowed, mirroring how ``uv``
    treats ``--frozen`` and how ``npm ci`` only enforces direct-deps
    presence; the third follows the same rule and ignores claims the
    install would *drop*.

    ``tip`` overrides the drift remediation line the CLI prints, carried on
    the error because the no-rewrite check has a different remedy and both
    Click handlers render this exception the same way.
    """

    def __init__(
        self,
        message: str,
        *,
        reasons: list[str] | None = None,
        tip: str | None = None,
    ):
        super().__init__(message)
        self.reasons = list(reasons or [])
        self.tip = tip


def symlinked_deploy_cause(error: BaseException) -> Exception | None:
    """The symlinked-deploy refusal behind *error*, however it was wrapped (#5287)."""
    from apm_cli.utils.path_security import LinkedDestinationError, SymlinkedDeployError

    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, (SymlinkedDeployError, LinkedDestinationError)):
            return current
        seen.add(id(current))
        # An implicit context counts only when not suppressed (``raise ... from None``).
        context = None if current.__suppress_context__ else current.__context__
        current = current.__cause__ or context
    return None


def install_failure_message(error: Exception) -> str:
    """Keep canonical lockfile guidance intact and frame other install failures."""
    from apm_cli.deps.lockfile import LockfileConflictError, LockfileRefusal

    if (refusal := symlinked_deploy_cause(error)) is not None:
        return str(refusal)
    return (
        str(error)
        if isinstance(error, (LockfileConflictError, LockfileRefusal))
        else f"Error installing dependencies: {error}"
    )


def log_frozen_install_error(error: FrozenInstallError, logger: InstallLogger) -> None:
    """Render the same frozen diagnostic and optional tip in both CLI handlers."""
    logger.error(str(error))
    for reason in error.reasons:
        logger.error_detail(reason)
    if tip := frozen_install_tip(error):
        logger.error_tip(tip)


def log_authentication_error(error: AuthenticationError, logger: InstallLogger) -> None:
    """Render auth diagnostics on the default path, not only under --verbose (#1015)."""
    logger.error(str(error))
    if error.diagnostic_context:
        logger.error_detail(error.diagnostic_context)
    logger.error_tip("Tip: run 'apm doctor' to diagnose auth and connectivity.")


def render_apm_dependency_failure(
    error: Exception, logger: InstallLogger, *, verbose: bool
) -> InstallFailureAlreadyRendered:
    """Render a failed APM dependency phase once; the caller raises the returned marker.

    Auth and frozen errors use their own renderers. A native plugin settings refusal
    or the LSP capability gate is already actionable, so it prints verbatim with any
    raw decoder detail behind --verbose. A policy violation prints as a refusal
    without nesting (#832); anything else gets the "Failed to install" prefix.
    """
    from apm_cli.claude_plugins.admission import ClaudeNativePluginError
    from apm_cli.copilot_plugins.settings import CopilotSettingsCollisionError
    from apm_cli.utils.path_security import SymlinkedDeployError

    if isinstance(error, AuthenticationError):
        log_authentication_error(error, logger)
        return InstallFailureAlreadyRendered(str(error))
    if isinstance(error, FrozenInstallError):
        log_frozen_install_error(error, logger)
        return InstallFailureAlreadyRendered(str(error))
    error = symlinked_deploy_cause(error) or error
    verbatim = (
        CopilotSettingsCollisionError,
        ClaudeNativePluginError,
        RequiredIntegrationError,
        SymlinkedDeployError,
    )
    if isinstance(error, verbatim):
        logger.error(str(error))
        if detail := getattr(error, "detail", None):
            logger.verbose_detail(detail)
        return InstallFailureAlreadyRendered(str(error))
    if isinstance(error, PolicyViolationError):
        message = str(error)
        logger.refusal(message)
    else:
        cause = error.summary() if isinstance(error, DependencyResolutionError) else error
        message = f"Failed to install APM dependencies: {cause}"
        logger.error(message)
    if not verbose:
        logger.progress("Run with --verbose for detailed diagnostics")
    return InstallFailureAlreadyRendered(message)


def frozen_install_tip(error: FrozenInstallError) -> str:
    """Return recovery guidance for package or MCP lock drift.

    An explicit empty tip suppresses drift advice when the error already
    names its own action, including missing and unreadable lockfiles.
    """
    if error.tip is not None:
        return error.tip  # the no-rewrite check carries its own remedy
    from apm_cli.core.remediation import FROZEN_LOCK_STATE_DRIFT

    return f"Tip: {FROZEN_LOCK_STATE_DRIFT.sentence()}"


class PolicyViolationError(RuntimeError):
    """Raised when org-policy enforcement halts an install.

    Attributes
    ----------
    audit_result:
        Optional :class:`~apm_cli.policy.models.CIAuditResult` containing
        the failed checks that triggered the block.  ``None`` when the
        block stems from a discovery-level failure (hash_mismatch, fetch
        failure under ``fetch_failure_default=block``) rather than from
        per-dependency check evaluation.
    policy_source:
        Human-readable origin string (e.g. ``"org:acme/.github"``).  May
        be empty when discovery failed before a source was resolved.
    """

    # A check refusal: the lockfile writer scope commits nothing (#4085).
    refuses_commit = True

    def __init__(
        self,
        message: str,
        *,
        audit_result: CIAuditResult | None = None,
        policy_source: str = "",
    ):
        super().__init__(message)
        self.audit_result = audit_result
        self.policy_source = policy_source


def policy_transitive_refusals(view: CurrentMcpConfigView) -> list[str]:
    """Transitive servers the trust owner withheld under org ``mcp.trust_transitive``."""
    from apm_cli.security.trust import REASON_POLICY_TRANSITIVE

    return sorted(
        name
        for name, evidence in view.omissions.items()
        if isinstance(evidence, dict) and evidence.get("reason") == REASON_POLICY_TRANSITIVE
    )


def refuse_policy_transitive(view: CurrentMcpConfigView, admission: McpAdmission) -> None:
    """Fail the install when an org policy that blocks refuses transitive servers.

    Under ``mcp.trust_transitive: false`` the trust owner parks every
    transitive server ``mcp.allow`` does not list; with ``enforcement: block``
    the install stops before any write, as the direct mcp-allowlist check does.
    """
    from apm_cli.security.trust import TRUST_TRANSITIVE_FIX

    refused = policy_transitive_refusals(view)
    policy = admission.org_policy()
    if not refused or getattr(policy, "enforcement", None) != "block":
        return
    raise PolicyViolationError(
        "Install blocked by org policy: mcp.trust_transitive is false and mcp.allow does "
        f"not list transitive MCP server(s) {', '.join(refused)}. Ask the policy owner to "
        f"{TRUST_TRANSITIVE_FIX}."
    )


def frozen_unrecorded_reason(service: str, name: str, target: str) -> str:
    """One ``--frozen`` refusal line for an unrecorded service claim."""
    return f"  - {service} server {name!a} target {target!a} ownership is not recorded in apm.lock.yaml"


def refuse_non_bundle_archive(_probe: Path, packages) -> None:
    """Refuse an archive path ``apm install`` cannot deploy as a plugin bundle (#7923).

    A path that is not a recognised bundle falls through to the dependency
    pipeline only as a directory (a local-path install); an archive is refused.
    """
    import click

    from ..core.remediation import (
        BUNDLE_REPACK_PLUGIN,
        LEGACY_BUNDLE_UNPACK,
        REGISTRY_PACKAGE_INSTALL,
        either_sentence,
    )

    # IM7: path exists but isn't a recognised bundle.  For archive
    # extensions (.zip / .tar.gz / .tgz) raise a targeted UsageError
    # instead of falling through to the registry clone path.
    # For bare directories we still fall through, because
    # ``apm install ./packages/source-pkg`` is a supported local-path
    # install that goes through the dependency-resolver pipeline.
    _suffix = _probe.name.lower()
    if _probe.is_file() and _suffix.endswith((".zip", ".tar.gz", ".tgz")):
        # Distinguish legacy --format apm bundles (apm.lock.yaml
        # present, plugin.json absent) from arbitrary tarballs so
        # the error message guides the user to the right next step.
        from ..bundle.local_bundle import _looks_like_legacy_apm_bundle

        if _looks_like_legacy_apm_bundle(_probe):
            raise click.UsageError(
                f"'{packages[0]}' was packed with '--format apm' (legacy format). "
                "'apm install <bundle>' requires the plugin format. "
                f"{either_sentence(BUNDLE_REPACK_PLUGIN, LEGACY_BUNDLE_UNPACK)}"
            )
        raise click.UsageError(
            f"'{packages[0]}' is not a valid APM bundle archive "
            "(no plugin.json found at the bundle root). "
            f"{either_sentence(REGISTRY_PACKAGE_INSTALL, BUNDLE_REPACK_PLUGIN)}"
        )
