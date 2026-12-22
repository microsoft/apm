"""Validate a virtual package (a file or subdirectory of a repository) before install.

Extracted from ``install/validation.py``, which re-exports
:func:`_validate_virtual_package` so existing callers and patches keep working.
"""

from ..models.dependency.host_virtual import dependency_repository_owner
from ..utils.console import _rich_warning
from ..utils.github_host import default_host


def _validate_virtual_package(
    dep_ref,
    auth_resolver,
    verbose: bool,
    verbose_log,
    package: str,
    logger,
    *,
    protocol_pref=None,
    allow_fallback: bool | None = None,
) -> bool:
    """Validate a virtual package using ``GitHubPackageDownloader``.

    Returns True when ``PROXY_REGISTRY_ONLY=1`` (proxy handles the 404 case),
    or delegates to the downloader's ``validate_virtual_package_exists`` and
    surfaces a verbose auth context on failure. The downloader resolves refs
    over the transport *protocol_pref* selects (``--ssh`` reaches it here, as
    ``APM_GIT_PROTOCOL`` and ``prefer-ssh`` do, #7469); ``None`` keeps the
    downloader's own env/config resolution.
    """
    from apm_cli.deps.github_downloader import GitHubPackageDownloader
    from apm_cli.deps.host_backends import https_api_reference

    from ..deps.egress_route import EgressSurface, is_refused

    if is_refused(EgressSurface.SOURCE_PROBE):
        # PROXY_REGISTRY_ONLY=1: skip virtual package validation probe.
        # The download step will surface a proxy 404 if the package is absent.
        if logger:
            logger.info(
                "Skipping virtual package validation for"
                f" {dep_ref.host or 'remote'}: proxy-only mode is active"
            )
        return True

    host = dep_ref.host or default_host()
    org = dependency_repository_owner(dep_ref)
    if verbose_log:
        if (
            auth_resolver.uses_public_github_anonymous_first(
                host,
                port=dep_ref.https_port,
                host_type=dep_ref.host_type,
            )
            is True
        ):
            verbose_log(
                f"Auth deferred: host={host}, org={org} -- "
                "anonymous probe before credential resolution"
            )
        else:
            ctx = auth_resolver.resolve_for_dep(https_api_reference(dep_ref))
            verbose_log(
                f"Auth resolved: host={host}, org={org}, source={ctx.source}, type={ctx.token_type}"
            )
    virtual_downloader = GitHubPackageDownloader(
        auth_resolver=auth_resolver, protocol_pref=protocol_pref, allow_fallback=allow_fallback
    )

    def _warn(msg: str) -> None:
        # Round-4 panel fix (cli-logging + devx-ux converge):
        #   * Yellow warnings MUST reach the user in BOTH
        #     verbose and non-verbose modes -- the git-fallback
        #     signal is security-relevant (a scoped PAT may
        #     have correctly rejected the package on the API
        #     surface and the broader git-credential chain
        #     accepted it). Operators must see this in default
        #     CI logs.
        #   * Strip the "Run with --verbose for details."
        #     suffix only when --verbose is already set; the
        #     suffix is meaningful only when it tells the user
        #     a follow-up is available.
        #   * Fall back to ``_rich_warning`` when ``logger`` is
        #     None so production callers without a
        #     CommandLogger still emit the yellow signal --
        #     comments are not enforcement.
        display = msg
        verbose_suffix = " Run with --verbose for details."
        if verbose and msg.endswith(verbose_suffix):
            display = msg[: -len(verbose_suffix)]
        if logger:
            logger.warning(display)
        else:
            _rich_warning(display)

    result = virtual_downloader.validate_virtual_package_exists(
        dep_ref,
        verbose_callback=verbose_log,
        warn_callback=_warn,
    )
    public_github = auth_resolver.uses_public_github_anonymous_first(
        host,
        port=dep_ref.https_port,
        host_type=dep_ref.host_type,
    )
    auth_was_resolved = auth_resolver.has_cached_resolution(
        host,
        org,
        port=dep_ref.https_port,
        host_type=dep_ref.host_type,
        path=dep_ref.repo_url,
    )
    if not result and verbose_log and (public_github is not True or auth_was_resolved):
        try:
            err_ctx = auth_resolver.build_error_context(
                host,
                f"accessing {package}",
                org=org,
                port=dep_ref.https_port,
                dep_url=dep_ref.repo_url,
            )
            for line in err_ctx.splitlines():
                verbose_log(line)
        except Exception:
            pass
    return result
