"""Dedicated registry API resolver.

Additive resolver mode that fetches APM packages over a REST registry contract
(see docs/proposals/registry-api.md). Sits alongside the existing Git resolver;
opt-in via ``apm experimental enable registries`` before using the
top-level ``registries:`` block in ``apm.yml``.

This package is intentionally separate from ``src/apm_cli/registry/`` (the MCP
registry client) — the two address different concepts and must not be confused.
"""

from apm_cli._lazy_exports import lazy_exports

_EXPORTS = {
    "DISPLAY_NAME": "feature_gate",
    "ENABLE_COMMAND": "feature_gate",
    "FLAG_NAME": "feature_gate",
    "PackageRegistryFeatureDisabledError": "feature_gate",
    "RegistryAuthContext": "auth",
    "RegistryClient": "client",
    "RegistryError": "client",
    "RegistryPackageResolver": "resolver",
    "VersionEntry": "client",
    "extract_archive": "extractor",
    "extract_tarball": "extractor",
    "extract_zip": "extractor",
    "is_package_registry_enabled": "feature_gate",
    "is_semver_range": "semver",
    "load_merged_registries": "config_loader",
    "make_auth_context": "auth",
    "match_version": "semver",
    "registry_token_env_var": "auth",
    "require_package_registry_enabled": "feature_gate",
    "resolve_effective_registries": "config_loader",
    "resolve_registry_basic": "auth",
    "resolve_registry_token": "auth",
    "verify_sha256": "extractor",
}

__getattr__ = lazy_exports(__name__, _EXPORTS)

__all__ = [
    "DISPLAY_NAME",
    "ENABLE_COMMAND",
    "FLAG_NAME",
    "PackageRegistryFeatureDisabledError",
    "RegistryAuthContext",
    "RegistryClient",
    "RegistryError",
    "RegistryPackageResolver",
    "VersionEntry",
    "extract_archive",
    "extract_tarball",
    "extract_zip",
    "is_package_registry_enabled",
    "is_semver_range",
    "load_merged_registries",
    "make_auth_context",
    "match_version",
    "registry_token_env_var",
    "require_package_registry_enabled",
    "resolve_effective_registries",
    "resolve_registry_basic",
    "resolve_registry_token",
    "verify_sha256",
]
