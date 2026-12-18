"""Read-only admission for executable-bearing retained patch images."""

from __future__ import annotations

from typing import TYPE_CHECKING

from apm_cli.core import remediation
from apm_cli.security.executables import (
    PATCHED_NATIVE_GRANT_KEY,
    RETAINED_PATCH_GRANT_KEY,
    scan_package_executables,
)
from apm_cli.security.trust import TrustSubject, package_denies_type, pinned_layer

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from apm_cli.integration.service_sources import EffectiveServiceSource
    from apm_cli.security.executables import ExecTrustContext


class PatchConsentError(ValueError):
    """A retained image lacks valid executable consent."""


def patch_executable_types(
    image: EffectiveServiceSource, upstream: Path, *, native: bool = False
) -> frozenset[str]:
    """Scan both verified trees for split and, where relevant, native executables."""
    from apm_cli.security.trust import native_plugin_exec_types

    key = image.evidence.record.package
    image.manifest(key)
    roots = (image.path, upstream)
    types = frozenset(
        kind for root in roots for kind in scan_package_executables(root, key, "").exec_types
    )
    if native:
        types |= frozenset(kind for root in roots for kind in native_plugin_exec_types(root))
    return types


def check_patch_denials(
    ctx: ExecTrustContext, key: str, approval_key: str, types: frozenset[str]
) -> None:
    """Deny across canonical identity and the existing approval aliases."""
    keys = {key, approval_key, approval_key.split("#", 1)[0]}
    if any(package_denies_type(ctx, (candidate,), kind) for candidate in keys for kind in types):
        raise PatchConsentError(f"{key}: retained patch executable content is denied.")


def require_patch_consent(
    image: EffectiveServiceSource,
    upstream: Path,
    trust_provider: Callable[[], ExecTrustContext | None],
    *,
    approval_key: str,
    native: bool = False,
) -> None:
    """Require the exact current image pin after applying existing denies."""
    types = patch_executable_types(image, upstream, native=native)
    if not types and not native:
        return
    record = image.evidence.record
    key = record.package
    ctx = trust_provider()
    if ctx is not None:
        check_patch_denials(ctx, key, approval_key, types or frozenset({"hooks"}))
        subject = TrustSubject((key,), RETAINED_PATCH_GRANT_KEY, ".", record.image_hash)
        pin = pinned_layer(ctx, subject)
        if pin is not None and pin[1] == subject.fingerprint:
            if native:
                _require_native_payload_pin(ctx, image)
            return
    raise PatchConsentError(
        f"{key}: retained patch requires content-bound executable consent. "
        + remediation.RETAINED_PATCH_APPROVAL.bind(package=key).sentence()
    )


def native_patch_payload_fingerprint(image: EffectiveServiceSource) -> str:
    """Verify the full image, then apply the existing whole-plugin pin boundary."""
    from apm_cli.security.trust import apm_owned_reference, unpinned_apm_copy
    from apm_cli.security.trust_fingerprint import native_plugin_fingerprint

    key = image.evidence.record.package
    image.manifest(key)
    reference = apm_owned_reference(image.path) or unpinned_apm_copy(image.path)
    if reference is not None:
        raise PatchConsentError(
            f"{key}: native payload contains an unpinnable reference: {reference}"
        )
    return native_plugin_fingerprint(image.path)


def _require_native_payload_pin(ctx: ExecTrustContext, image: EffectiveServiceSource) -> None:
    key = image.evidence.record.package
    payload = native_patch_payload_fingerprint(image)
    fingerprint = image.evidence.record.image_hash
    subject = TrustSubject((key,), PATCHED_NATIVE_GRANT_KEY, payload, fingerprint)
    pin = pinned_layer(ctx, subject)
    if pin is None or pin[1] != fingerprint:
        raise PatchConsentError(f"{key}: retained patch requires native payload consent.")


def is_native_patch_source(path: Path) -> bool:
    from apm_cli.codex_plugins.manifest import is_codex_compatibility_manifest
    from apm_cli.models.validation import PackageType, detect_package_type

    kind, manifest = detect_package_type(path)
    return kind in {PackageType.AGENT_PLUGIN, PackageType.MARKETPLACE_PLUGIN} or (
        is_codex_compatibility_manifest(path, manifest)
    )
