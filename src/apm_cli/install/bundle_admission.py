"""Bundle admission: the one owner every bundle deploy entry point calls.

``apm install <bundle>`` and ``apm unpack`` admit a bundle here before any
file is written: org policy is discovered and enforced through the shared
install preflight (outcome routing, dependency allow/deny, MCP and target
checks), then the bundle's integrity is checked under the policy's
``security.integrity.require_hashes`` setting. A local bundle and the
packages it records meet ``dependencies.deny``; only the packages meet
``dependencies.allow`` (:func:`bundle_policy_subjects`, #4646).

Each bundle format brings its own integrity check; the policy gate and the
``require_hashes`` decision stay here.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from ..utils.credential_rendering import UNPRINTED_BUNDLE_PATH

if TYPE_CHECKING:
    from functools import partial

    from apm_cli.bundle.unpacker import UnpackCandidate
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.models.dependency.mcp import MCPDependency
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.policy.models import LocalBundleSubjects
    from apm_cli.policy.schema import ApmPolicy

IntegrityCheck = Callable[[bool], None]
"""Format-specific integrity check; receives whether policy requires hashes."""


def admit_bundle(
    *,
    policy_root: Path,
    apm_deps: Iterable[DependencyReference],
    mcp_deps: Sequence[MCPDependency],
    target_decision: EffectiveTargetDecision,
    integrity_check: IntegrityCheck,
    no_policy: bool,
    logger: Any,
    dry_run: bool,
    fetch_result: Any = None,
    registries: dict[str, str] | None = None,
    bundled_deps: LocalBundleSubjects | None = None,
) -> ApmPolicy | None:
    """Admit a bundle for deployment, or raise before anything is written.

    *bundled_deps* (see :func:`bundle_policy_subjects`) meet the org
    ``dependencies.deny`` list as a declared dependency would; under an allow
    list the bundle is judged by its recorded packages alone.

    Raises :class:`~apm_cli.install.errors.PolicyViolationError` when org
    policy blocks the bundle or cannot be verified under
    ``fetch_failure_default: block``, and the integrity check's own error
    when the bundle fails it.
    """
    from ..policy.install_preflight import run_policy_preflight
    from ..policy.mcp_version_pinning import bundle_mcp_policy_subjects
    from .integrity import require_hashes_enabled

    policy_fetch, _enforcement_active = run_policy_preflight(
        project_root=policy_root,
        apm_deps=list(apm_deps),
        mcp_deps=bundle_mcp_policy_subjects(mcp_deps),
        no_policy=no_policy,
        logger=logger,
        dry_run=dry_run,
        effective_target=target_decision.canonical_targets,
        effective_target_source=target_decision.source,
        fetch_result=fetch_result,
        registries=registries,
        bundled_deps=() if bundled_deps is None else bundled_deps,
    )
    policy = policy_fetch.policy if policy_fetch is not None else None
    integrity_check(require_hashes_enabled(policy.security.integrity if policy else None))
    return policy


def refuse_unmanaged_bundle_files(
    policy: ApmPolicy | None,
    deploy: partial[Mapping[str, Any]],
    *,
    user_scope: bool,
    logger: Any,
    dry_run: bool,
    service_writes: tuple[Sequence[Any], Sequence[Any], Sequence[str]] = ((), (), ()),
) -> None:
    """Judge ``unmanaged_files`` on the claims a bundle install leaves (#4826).

    *deploy* is the bundle's ``integrate_local_bundle`` call, run here as a
    dry run, which adopts or skips each file as the deploy does. Its claims
    join the current lockfile's, so a governed file none of them claims
    refuses the install before the bundle writes anything. *service_writes*
    (MCP dependencies, LSP dependencies, target names) add the MCP and LSP
    config files the bundle's servers are written to (#4956).
    """
    from .commit_gate import judges_unmanaged_files

    if not judges_unmanaged_files(policy) or policy.enforcement == "off":
        return
    from ..core.deployment_ledger import DeploymentLedgerCodec
    from ..core.scope import InstallScope
    from ..deps.lockfile import LockFile
    from .commit_gate import refuse_unmanaged_files
    from .config_writes import lsp_config_files, mcp_config_files, writing_runtimes
    from .local_bundle_handler import _bundle_lock_root, _home_relative_claims
    from .local_bundle_hooks import created_roots

    project_root = deploy.args[1]
    # The dry run applies the deploy's own adopt-or-skip decision to every file.
    result = deploy(dry_run=True, logger=None, create_config=False)
    digests = result.get("deployed_file_hashes", {})
    hashes = {record: digests[record] for record in result.get("deployed_files", [])}
    hook_claims, projected = _hook_config_claims(
        result.get("hook_config_files", []),
        result.get("verified_hook_config_files", []),
        project_root,
    )
    hashes.update(hook_claims)
    files = sorted(hashes)
    # The deploy writes these files first, creating their target roots (#5488).
    roots = () if user_scope else created_roots(files)
    if user_scope:
        files, hashes = _home_relative_claims(files, hashes, project_root)
    lockfile = _recorded_lockfile(_bundle_lock_root(user_scope)) or LockFile()
    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    DeploymentLedgerCodec.record_local_bundle_files(lockfile, files, hashes, scope=scope)
    # The project's own entry carries those claims, as it does once read back.
    lockfile.dependencies["."] = lockfile.project_self_entry()
    mcp_deps, lsp_deps, runtimes = service_writes
    projected += mcp_config_files(
        writing_runtimes(runtimes, mcp_deps, lockfile),
        project_root=Path(project_root),
        user_scope=user_scope,
        materialized_roots=roots,
    )
    projected += lsp_config_files(
        runtimes, list(lsp_deps), project_root=Path(project_root), user_scope=user_scope
    )
    refuse_unmanaged_files(
        logger, policy, project_root, lockfile, dry_run=dry_run, projected_writes=projected
    )


def _hook_config_claims(
    configs: Sequence[str], verified: Sequence[str], project_root: Any
) -> tuple[dict[str, str], list]:
    """Split the hook files a bundle install writes into claims and files still judged (#4956).

    A merged hook config and its sidecar stay managed once their ownership
    verifies, as the audit counts them (#5277), so only the *verified* ones
    are claims here. Any other hook config (Kiro's sidecar, or a config
    merged beside hooks the bundle does not own) carries no claim and is judged.
    """
    from ..utils.content_hash import compute_file_hash

    claims: dict[str, str] = {}
    projected = []
    for rel in configs:
        if rel not in verified:
            projected.append(rel)
            continue
        path = Path(project_root) / rel
        claims[rel] = compute_file_hash(path) if path.is_file() else "sha256:" + "0" * 64
    return claims, projected


def bundle_policy_subjects(bundle_info: Any) -> LocalBundleSubjects:
    """The package identities a local bundle presents to org dependency policy.

    The bundle itself, named by its ``plugin.json`` id and name as a local
    package (``_local/<name>``, as a local-path dependency is keyed), plus
    every package its embedded ``apm.lock.yaml`` records. A bundle without
    one presents its names only; one it cannot read is refused with
    ``ValueError``, never judged as recording nothing.
    """
    from ..policy.models import LocalBundleSubjects

    subjects = bundle_name_subjects(bundle_info)
    root = bundle_info.source_dir
    try:
        locked = locked_package_refs(root / "apm.lock.yaml" if root is not None else None)
    except ValueError as exc:
        raise ValueError(
            f"Bundle apm.lock.yaml cannot be read ({exc.__cause__ or exc}), so org policy "
            "cannot check the packages it records. Repack the bundle with 'apm pack' "
            "and retry."
        ) from exc
    return LocalBundleSubjects(tuple(subjects), tuple(locked))


def filter_bundle_services(
    mcp_deps: list[Any],
    lsp_deps: list[Any],
    *,
    bundle_info,
    allow_executables: dict[str, dict[str, bool]] | None,
    approval_key: str | None,
    user_scope: bool,
) -> tuple[list[Any], list[Any], list[str]]:
    """The bundle's MCP and LSP servers trust admits, and the skip notices.

    The notices are returned, not printed: a bundle the policy refuses is never
    offered for approval (#7341).
    """
    notices: list[str] = []
    kept = [
        _filter_bundle_executables(
            deps,
            bundle_info=bundle_info,
            allow_executables=allow_executables,
            approval_key=approval_key,
            exec_type=exec_type,
            notices=notices,
            user_scope=user_scope,
        )
        for deps, exec_type in ((mcp_deps, "mcp"), (lsp_deps, "lsp"))
    ]
    return kept[0], kept[1], notices


def warn_all(logger, notices: list[str]) -> None:
    for notice in notices:
        logger.warning(notice)


def _filter_bundle_executables(
    dependencies: list[Any],
    *,
    bundle_info,
    allow_executables: dict[str, dict[str, bool]] | None,
    approval_key: str | None,
    exec_type: str,
    notices: list[str],
    user_scope: bool,
) -> list[Any]:
    """Apply executable trust to the exact bundle artifact, never its claimed name.

    The skip notice goes to *notices*; the caller prints it once policy admits
    the bundle.
    """
    from ..security.executables import (
        exec_map_authorizes_all,
        local_bundle_approval_hint,
        package_type_approved,
    )

    if not dependencies or exec_map_authorizes_all(allow_executables):
        return dependencies
    if approval_key is None:
        raise ValueError("Local bundle executable approval requires an artifact digest")
    if package_type_approved(allow_executables, (approval_key,), exec_type):
        return dependencies
    from .local_bundle_handler import bundle_denied_hint, bundle_type_denied

    noun = "executable" if len(dependencies) == 1 else "executables"
    lead = f"Skipped {len(dependencies)} bundle {exec_type.upper()} {noun} from {bundle_info.package_id}"
    if bundle_type_denied(allow_executables, approval_key, exec_type):
        notices.append(
            f"{lead}: {bundle_denied_hint(approval_key, exec_type, user_scope=user_scope, allow_executables=allow_executables)}"
        )
    else:
        notices.append(
            f"{lead}. " + local_bundle_approval_hint(approval_key, exec_type, user_scope=user_scope)
        )
    return []


def with_path_subject(subjects: LocalBundleSubjects, path: str) -> LocalBundleSubjects:
    """*subjects* plus the bundle path as given, a deny-only name (#7341).

    A bundle path declared in ``apm.yml`` is matched by that path; the same
    path given to ``apm install [-g] <path>`` meets the same ``deny`` entry.
    The stored approval record keeps :func:`bundle_policy_subjects` as built.
    """
    from ..models.dependency.reference import DependencyReference
    from ..policy.models import LocalBundleSubjects

    try:
        reference = DependencyReference.parse(path)
    except ValueError:
        return subjects
    if not reference.is_local:
        return subjects
    return LocalBundleSubjects((*subjects.names, reference), subjects.packages)


def bundle_name_subjects(bundle_info: Any) -> list[DependencyReference]:
    """The bundle itself as a local package, ``_local/<name>``, for its id and name.

    The one builder of a local bundle's name subjects: an install of a bundle
    path and a bundle declared in ``apm.yml`` present the same names (#7341).
    """
    from ..models.dependency.reference import DependencyReference

    names = {
        str(value).strip()
        for value in (bundle_info.package_id, bundle_info.plugin_json.get("name"))
        if value and str(value).strip()
    }
    return [
        DependencyReference(repo_url=f"_local/{name}", is_local=True, source="local")
        for name in sorted(names)
    ]


class BundleNameUnreadable(ValueError):
    """A declared local bundle whose package name cannot be read for policy (#7341)."""


def declared_bundle_name_subjects(
    dep: Any, *, source_root: Path | None, user_scope: bool
) -> list[DependencyReference]:
    """The name subjects of the local bundle a root manifest entry points at (#7341).

    Empty when *dep* is not a root-declared local path or the path holds no
    bundle. These subjects meet ``dependencies.deny`` only, as the bundle's
    names do on the path install. A bundle that cannot be read raises
    :class:`BundleNameUnreadable`; the policy gate decides what that means.
    """
    import shutil

    from ..agent_plugins.errors import AgentPluginError
    from ..bundle.local_bundle import detect_local_bundle
    from ..deps.path_anchoring import local_dep_base_dir

    local_path = getattr(dep, "local_path", None)
    if not getattr(dep, "is_local", False) or not local_path:
        return []
    if getattr(dep, "declaring_parent", None):
        return []
    base = local_dep_base_dir(
        local_path, declaring_dir=None, source_root=source_root, user_scope=user_scope
    )
    if base is None:
        return []
    try:
        info = detect_local_bundle(base / Path(local_path).expanduser())
    except (AgentPluginError, OSError, ValueError) as exc:
        raise BundleNameUnreadable(f"{local_path} ({exc})") from exc
    if info is None:
        return []
    try:
        return bundle_name_subjects(info)
    finally:
        if info.temp_dir is not None:
            shutil.rmtree(info.temp_dir, ignore_errors=True)


def locked_package_refs(path: Path | None) -> list[DependencyReference]:
    """Every package the lockfile at *path* records; none when it is absent.

    Read without side effects. A lockfile that exists but cannot be read
    raises ``ValueError``: org policy cannot judge packages it cannot list.
    """
    from ..deps.lockfile import LockFile
    from ..deps.lockfile_regular import read_lockfile_text

    if path is None or not (path.exists() or path.is_symlink()):
        return []
    try:
        lockfile = LockFile.from_yaml(read_lockfile_text(path))
        return [dep.to_dependency_ref() for dep in lockfile.get_package_dependencies()]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(
            f"Cannot read {path.name} to check its packages against org policy: {exc}"
        ) from exc


def apm_bundle_admission(
    output_dir: Path, logger: Any, *, dry_run: bool
) -> Callable[[UnpackCandidate], None]:
    """Admission for ``apm unpack`` of a ``--format apm`` bundle.

    Org policy resolves from *output_dir*, the project the files deploy
    into, and checks the bundle's locked dependencies and pack target.
    Executable content never reaches here: the unpacker refuses it first.
    """

    def admit(candidate: UnpackCandidate) -> None:
        from ..deps.registry.auth import dependency_ref_with_registry_name_from_lockfile

        prepare_unpack_record(output_dir)
        registries = _project_registries(output_dir)
        admit_bundle(
            policy_root=output_dir,
            apm_deps=(
                dependency_ref_with_registry_name_from_lockfile(
                    dep.to_dependency_ref(), registries or {}, locked_dep=dep
                )
                for dep in candidate.lockfile.get_package_dependencies()
            ),
            mcp_deps=(),
            target_decision=_bundle_target_decision(candidate),
            integrity_check=apm_bundle_integrity(
                candidate.source_dir, candidate.lockfile, candidate.files, logger
            ),
            no_policy=False,
            logger=logger,
            dry_run=dry_run,
            registries=registries,
        )

    return admit


def _bundle_target_decision(candidate: UnpackCandidate) -> EffectiveTargetDecision:
    """The targets a ``--format apm`` bundle deploys to, for target policy.

    A bundle with no recorded pack target is evaluated as deploying to every
    target. A pack target this APM version does not know, or a bundle file
    outside its pack target's paths, is refused: the files would land where
    target policy cannot evaluate them.
    """
    from ..bundle.local_bundle import _extract_pack_targets
    from ..bundle.lockfile_enrichment import pack_target_prefixes
    from ..core.target_detection import EffectiveTargetDecision

    targets = _extract_pack_targets({"pack": candidate.pack_meta})
    if not targets:
        return EffectiveTargetDecision("all", "bundle files (no pack target recorded)")
    decision = EffectiveTargetDecision(targets, "bundle pack target")
    try:
        decision.canonical_targets  # noqa: B018 -- validate the projection
    except KeyError as exc:
        raise ValueError(
            f"Bundle pack target '{','.join(targets)}' is not a target this APM version "
            "supports. Repack the bundle with a supported '--target' and retry."
        ) from exc
    prefixes = pack_target_prefixes(targets)
    outside = [rel for rel in candidate.files if not rel.startswith(prefixes)]
    if outside:
        raise ValueError(
            f"Bundle files are outside its pack target '{','.join(targets)}':\n"
            + "\n".join(f"  - {rel}" for rel in outside)
            + "\nRepack the bundle with 'apm pack --format apm' and retry."
        )
    return decision


def _project_registries(output_dir: Path) -> dict[str, str] | None:
    """The ``registries:`` map of the project at *output_dir*, if any."""
    from ..core.scope import manifest_file
    from ..models.apm_package import APMPackage

    manifest = manifest_file(output_dir)
    if not manifest.is_file():
        return None
    try:
        package = APMPackage.from_apm_yml(manifest)
    except ValueError:
        # Unreadable: a registry policy then reports the registry as unconfigured.
        return None
    return getattr(package, "registries", None) or None


def prepare_unpack_record(output_dir: Path) -> None:
    """Refuse, before any file is written, a lockfile the unpack record cannot update."""
    root = unpack_record_root(output_dir)
    if root is None:
        return
    from ..deps.lockfile import (
        LockFile,
        LockfileRefusal,
        ensure_lockfile_writable,
        get_lockfile_path,
    )

    lockfile_path = get_lockfile_path(root)
    try:
        ensure_lockfile_writable(lockfile_path)
        if lockfile_path.exists():
            LockFile.read(lockfile_path)
    except LockfileRefusal as exc:
        raise ValueError(str(exc)) from exc


def unpack_record_root(output_dir: Path) -> Path | None:
    """The project whose lockfile records an unpack into *output_dir*, or ``None``.

    An APM project root (``apm.yml`` present) records the files, exactly as
    ``apm install <bundle>`` does; any other directory stays untracked.
    """
    from ..core.scope import manifest_file

    return output_dir if manifest_file(output_dir).is_file() else None


def _recorded_lockfile(root: Path) -> Any:
    """Read the project's lockfile without migrating a legacy ``apm.lock``."""
    from ..deps.lockfile import LockFile, resolve_lockfile_path_for_read

    return LockFile.read(resolve_lockfile_path_for_read(root, read_only=True))


def record_unpacked_files(output_dir: Path, files: Sequence[str], logger: Any) -> None:
    """Record the files ``apm unpack`` wrote, or announce that they are untracked.

    The record goes through the shared local-bundle lockfile owner, so audit
    checks the files and a later install reconciles them. A file the lockfile
    already records with the same content hash stays with its recorded owner;
    when no file is left to record, the lockfile is not touched (#4556).
    """
    root = unpack_record_root(output_dir)
    if root is None:
        logger.info(
            "unpack output is not tracked: the output directory has no apm.yml. "
            "Unpack into an APM project to record the deployed files."
        )
        return
    if not files:
        return
    from ..core.deployment_ledger import DeploymentLedgerCodec
    from ..core.scope import InstallScope
    from ..deps.lockfile import LockFile, resolve_lockfile_path_for_read
    from ..utils.content_hash import compute_file_hash

    lockfile = _recorded_lockfile(root)
    claimed = DeploymentLedgerCodec.deployed_file_hashes(lockfile) if lockfile else {}
    hashes = {
        rel: digest
        for rel in files
        if claimed.get(rel) != (digest := compute_file_hash(root / rel))
    }
    if not hashes:
        return
    # Only a write migrates a legacy apm.lock; a no-op restore leaves it as is.
    lockfile_path = resolve_lockfile_path_for_read(root, read_only=False)
    lockfile = lockfile or LockFile()
    DeploymentLedgerCodec.record_local_bundle_files(
        lockfile, list(hashes), hashes, scope=InstallScope.PROJECT
    )
    lockfile.write(lockfile_path)


def _changed_bundle_step(bundle_info: Any, bundle_arg: str | None) -> str:
    """The step that clears a changed bundle for whoever is installing it (#7593).

    Only the bundle's author can rebuild it, so 'apm pack' is named only when the
    bundle is installed by path from the project it was packed from. Anyone else needs
    a fresh copy, then the same install with the same options: of *bundle_arg*, or,
    when it is ``None``, of the package arguments the command was given (the package
    that declares the bundle among them, 5047455894) or the manifest.
    """
    from ..core.remediation import BUNDLE_COPY_CHANGED, BUNDLE_INTEGRITY_FAILED
    from ..core.scope import InstallScope, get_source_root
    from ..utils.credential_rendering import (
        UNPRINTED_PACKAGE,
        holds_credential,
        operand_placeholder,
        printable_package,
        unrecorded_package_step,
    )
    from ..utils.diagnostics import printable_ascii_text
    from .manifest_journal import shell_words
    from .typed_options import typed_install_options, typed_install_packages

    def exact(text: str) -> bool:
        return printable_ascii_text(text) == text

    options = typed_install_options()
    if options is None:
        options = _RUN_OPTIONS
    words: list[str | tuple[str, str]] = []
    if bundle_arg is not None:
        # Under --root the cwd is the deploy root; 'apm pack' runs where the user is.
        if _is_bundle_source(get_source_root(InstallScope.PROJECT), bundle_info):
            return BUNDLE_INTEGRITY_FAILED.sentence()
        # Forward slashes work on every platform and need no quoting of their own.
        path = bundle_arg.replace(os.sep, "/")
        # A leading dash would read as an option in the printed command.
        words.append(f"./{path}" if path.startswith("-") else path)
        # Output is ASCII: a word it cannot show would name something else. The path is
        # then a placeholder, which installs nothing if the command is run as printed.
        # A path holding a credential is never repeated either (5049858513).
        if holds_credential(path) or not all(
            exact(text) for text in (path, *(value or "" for _, value in options))
        ):
            words = [UNPRINTED_BUNDLE_PATH]
    else:
        packages = typed_install_packages()
        if packages is None:
            packages = _RUN_PACKAGES
        # A package argument can carry a credential (URL userinfo, a query token): the
        # step never reprints one; the reader types their own (#7874).
        words.extend(printable_package(word) for word in packages)
    for option, value in options:  # a value prints as its own placeholder (5053946208)
        if value is None:
            words.append(option)
        else:
            words.append((option, value if exact(value) else operand_placeholder(option)))
    if not words:
        return BUNDLE_COPY_CHANGED.bind(bundle="").with_command("apm install").sentence()
    # A word a Windows shell would expand prints as the placeholder of what it stands for.
    shown = UNPRINTED_PACKAGE if bundle_arg is None else UNPRINTED_BUNDLE_PATH
    rendered = shell_words(words, placeholder=shown)
    return BUNDLE_COPY_CHANGED.bind(bundle=rendered).sentence() + unrecorded_package_step(rendered)


def _is_bundle_source(directory: Path, bundle_info: Any) -> bool:
    """Whether packing *directory* gives the identity the bundle states.

    A consumer's project can share the bundle's name, so the version and description
    count too, and a missing one only matches a missing one. Each is read where
    'apm pack' reads it: the version from ``apm.yml``, the rest from an authored
    ``plugin.json`` when the pack would use one it can parse.
    """
    from ..bundle.formats import BundleFormat
    from ..core.plugin_manifest import find_or_synthesize_plugin_json, pack_written_manifests
    from ..core.scope import manifest_file
    from ..deps.plugin_parser import synthesize_plugin_json_from_apm_yml
    from .commit_gate import _SilentLogger

    apm_yml = manifest_file(directory)
    try:
        packed = synthesize_plugin_json_from_apm_yml(apm_yml)
        version = packed.get("version")
        if bundle_info.agent_plugin is None:
            version = version or "0.0.0"
            written = pack_written_manifests(directory, apm_yml, BundleFormat.CLAUDE_PLUGIN)
            packed = find_or_synthesize_plugin_json(
                directory, apm_yml, written=written, logger=_SilentLogger()
            )
    except (OSError, ValueError, yaml.YAMLError):
        return False
    stated = bundle_info.plugin_json
    if not isinstance(packed, dict):
        return False
    packed = {**packed, "version": version}
    return all(
        str(packed.get(field) or "") == str(stated.get(field) or "")
        for field in ("name", "version", "description")
    )


def bundle_integrity_outcome(
    bundle_info: Any,
    require_hashes: bool,
    *,
    bundle_arg: str | None = None,
) -> tuple[str | None, str | None]:
    """``(refusal, warning)`` of a plugin bundle's integrity check: one decision for
    every route a bundle is installed by (path argument or manifest). *bundle_arg* (the
    path route's) only picks the command the refusal names."""
    if bundle_info.lockfile is None and require_hashes:
        return (
            "Bundle has no apm.lock.yaml, but org policy requires integrity hashes. "
            "Repack it with the current APM version and retry."
        ), None
    if bundle_info.lockfile is None:
        return None, (
            "Bundle has no apm.lock.yaml -- skipping integrity check. "
            "It was produced by an older APM version or by another tool; "
            "repack it with 'apm pack' to embed an integrity manifest."
        )
    from ..bundle.local_bundle import verify_bundle_integrity

    errors = verify_bundle_integrity(bundle_info.source_dir, bundle_info.lockfile)
    if not errors:
        return None, None
    step = _changed_bundle_step(bundle_info, bundle_arg)
    refusal = "\n".join(
        (
            "Bundle integrity check failed:",
            *(f"  {err}" for err in errors),
            f"The bundle changed after it was packed. {step}",
        )
    )
    return refusal, None


# The install run's org policy reader, published when resolve starts; none elsewhere.
_RUN_POLICY: list = []
# The install run's typed options and package arguments, for a refusal raised in one of
# its worker threads.
_RUN_OPTIONS: list[tuple[str, str | None]] = []
_RUN_PACKAGES: list[str] = []
# One integrity outcome per local bundle directory per run, whichever route judged it.
_OUTCOMES: dict[str, tuple[str | None, str | None]] = {}
_WARNED: set[str] = set()
# Set by a cache-only replay: the audit reports a bundle's outcome, the replay does not.
_MUTED: list[bool] = []


def mute_bundle_warnings() -> None:
    """Keep a replay of the install from printing bundle warnings."""
    _MUTED[:] = [True]


def use_run_policy(read: Callable[[], Any]) -> None:
    """Start an install run: publish its org policy reader (read once, lazily) and its
    typed options to the manifest route, and forget every earlier run's bundle outcome
    and warning."""
    from .typed_options import typed_install_options, typed_install_packages

    _OUTCOMES.clear()
    _WARNED.clear()
    _MUTED.clear()
    cache: list = []

    def once() -> Any:
        if not cache:
            cache.append(read())
        return cache[0]

    _RUN_POLICY[:] = [once]
    _RUN_OPTIONS[:] = typed_install_options() or []
    _RUN_PACKAGES[:] = typed_install_packages() or []


def _run_requires_hashes() -> bool:
    from .integrity import require_hashes_enabled

    policy = _RUN_POLICY[0]() if _RUN_POLICY else None
    return require_hashes_enabled(policy.security.integrity if policy else None)


def _bundle_key(source: Path) -> str:
    return os.path.abspath(source)


def declared_bundle_refusal(source: Path, *, warn: bool = True) -> str | None:
    """The refusal of a local bundle a manifest declares, as the path argument gets it.

    The directory is classified by :func:`detect_local_bundle`, the path route's
    rule, and judged by :func:`bundle_integrity_outcome` under the run's policy,
    once per directory per run. A warning is printed once per bundle when *warn*.
    """
    key = _bundle_key(source)
    if key not in _OUTCOMES:
        info, refusal = _classify_bundle(source)
        _OUTCOMES[key] = (
            (refusal, None)
            if info is None
            else bundle_integrity_outcome(info, _run_requires_hashes())
        )
    refusal, warning = _OUTCOMES[key]
    if warning and warn and not _MUTED and key not in _WARNED:
        from ..utils.console import _rich_warning

        _WARNED.add(key)
        _rich_warning(warning, symbol="warning")
    return refusal


@dataclass(frozen=True)
class LocalBundleReport:
    """What the audit's hash check finds in a lockfile's local rows (one owner, one text)."""

    refusals: list[str]
    unchecked: list[str]
    summary: str | None


def locked_local_bundle_report(
    lockfile: Any, project_root: Path, *, require_hashes: bool
) -> LocalBundleReport:
    """Judge each locked local row as install judges it: a bundle by its packed manifest.

    A row that cannot be resolved or classified is refused under required hashes.
    *summary* names only what was checked; ``None`` when no row is local.
    """
    from ..deps.path_anchoring import (
        LocalResolutionError,
        build_local_parent_index,
        resolve_local_dep_dir,
    )

    deps = lockfile.get_package_dependencies()
    parent_index, resolved, local = build_local_parent_index(lockfile), {}, 0
    refusals: list[str] = []
    unchecked: list[str] = []
    judged = 0
    for dep in deps:
        if not dep.is_local_source:
            continue
        local += 1
        try:
            source = resolve_local_dep_dir(
                dep, lockfile, project_root, parent_index=parent_index, resolved_cache=resolved
            )
        except LocalResolutionError as exc:
            refusals.append(f"Cannot resolve local dependency {dep.local_path!r}: {exc}")
            continue
        try:
            source.stat()
        except OSError as exc:
            refusals.append(f"Cannot read local dependency {dep.local_path!r} at {source}: {exc}")
            continue
        info, refusal = _classify_bundle(source)
        if info is not None:
            judged += 1
            refusal, warning = bundle_integrity_outcome(info, require_hashes)
            if warning:
                unchecked.append(f"{source}: no apm.lock.yaml, integrity not checked")
        if refusal:
            refusals.append(refusal)
    if not local:
        return LocalBundleReport(refusals if require_hashes else [], unchecked, None)
    parts = []
    if len(deps) > local:
        parts.append("Remote locked dependencies carry required content hashes")
    if judged:
        parts.append(f"{judged} local bundle(s) match their packed manifests")
    if local > judged:
        parts.append(f"{local - judged} local package(s) are not hash-checked")
    return LocalBundleReport(refusals if require_hashes else [], unchecked, "; ".join(parts))


def _classify_bundle(source: Path) -> tuple[Any, str | None]:
    """``(bundle info or None, refusal)``: the path route's directory rule, where a
    directory it cannot read is refused rather than taken for a plain package."""
    from ..agent_plugins.errors import AgentPluginError
    from ..bundle.local_bundle import detect_local_bundle

    try:
        return (detect_local_bundle(source) if source.is_dir() else None), None
    except (AgentPluginError, OSError, ValueError) as exc:
        # plugin.json is the bundle's own metadata; anything else (its lock) comes from pack.
        step = (
            "Repair the bundle's plugin.json, then run the same install again."
            if isinstance(exc, AgentPluginError)
            else "Repack the bundle from its source, then run the same install again."
        )
        return None, f"Cannot read local bundle {source}: {exc}\n{step}"


def plugin_bundle_integrity(bundle_info: Any, logger: Any, *, bundle_arg: str) -> IntegrityCheck:
    """Integrity check for a plugin bundle: its ``pack.bundle_files`` manifest."""

    def check(require_hashes: bool) -> None:
        from .errors import InstallFailureAlreadyRendered

        refusal, warning = bundle_integrity_outcome(
            bundle_info, require_hashes, bundle_arg=bundle_arg
        )
        if not bundle_info.is_archive:
            key = _bundle_key(bundle_info.source_dir)
            _OUTCOMES[key] = (refusal, warning)
            if warning:
                _WARNED.add(key)
        if warning:
            logger.warning(warning)
            return
        if refusal and bundle_info.lockfile is None:
            logger.error(refusal)
            raise InstallFailureAlreadyRendered(
                "Org policy requires integrity hashes for this bundle"
            )
        if refusal:
            # One refusal, one stream: headline, reasons and remedy all on stderr.
            logger.refusal(refusal)
            raise InstallFailureAlreadyRendered("Bundle integrity check failed")
        logger.verbose_detail("Bundle integrity verified")

    return check


def apm_bundle_integrity(
    source_dir: Path, lockfile: LockFile, files: Sequence[str], logger: Any
) -> IntegrityCheck:
    """Integrity check for a ``--format apm`` bundle: its per-file lock hashes.

    *files* are the regular files the bundle would write. A file whose bytes
    differ from its locked hash, or that has no locked hash, is refused when
    policy requires hashes; otherwise an altered file is a warning.
    """

    def check(require_hashes: bool) -> None:
        locked: dict[str, str] = {}
        for dep in lockfile.get_all_dependencies():
            locked.update(dep.deployed_file_hashes)
        locked.update(lockfile.local_deployed_file_hashes)
        altered, unhashed = _unverified_files(source_dir, files, locked)
        if require_hashes and (altered or unhashed):
            details = [f"Hash mismatch: {rel}" for rel in altered]
            details += [f"No locked hash: {rel}" for rel in unhashed]
            raise ValueError(
                "Org policy requires integrity hashes, and the bundle failed its "
                "integrity check:\n" + "\n".join(f"  - {line}" for line in details)
            )
        for rel in altered:
            logger.warning(f"Bundle file differs from its locked hash: {rel}")

    return check


def _unverified_files(
    source_dir: Path, files: Sequence[str], locked: Mapping[str, str]
) -> tuple[list[str], list[str]]:
    from ..utils.content_hash import compute_file_hash

    altered: list[str] = []
    unhashed: list[str] = []
    for rel in files:
        path = source_dir / rel
        if not path.is_file() or path.is_symlink():
            continue
        expected = locked.get(rel)
        if not expected:
            unhashed.append(rel)
        elif compute_file_hash(path) != expected:
            altered.append(rel)
    return altered, unhashed
