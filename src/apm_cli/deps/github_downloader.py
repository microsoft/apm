"""GitHub package downloader for APM dependencies."""

import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Union

import requests

from ..cache.cached_repo import validate_cached_links
from ..cache.checkout_verify import require_verified_checkout, require_verified_copy
from ..cache.commit_reachability import name_a_lost_admitted_commit
from ..cache.git_cache import dir_size, raise_if_tampered
from ..core.auth import AuthContext, AuthResolver
from ..models.apm_package import (
    DependencyReference,
    GitReferenceType,
    PackageInfo,
    RemoteRef,
    ResolvedReference,
    validate_apm_package,
)
from ..models.dependency.host_virtual import dependency_repository_owner, repository_path_segments
from ..utils.console import (
    _rich_warning,  # noqa: F401  -- re-exported; tests patch github_downloader._rich_warning
)
from ..utils.git_env import (
    checkout_git_worktree,
    get_git_executable,
    git_no_hooks_args,
    git_subprocess_error_text,
    git_worktree_head,
    redact_git_diagnostic,
    run_git_text,
)
from ..utils.git_sparse import (
    apply_sparse_cone,
    materialize_tracked_symlinks,
    sparse_checkout_active,
)
from ..utils.github_host import (
    InvalidGitHubHostError,
    default_host,
    is_github_hostname,
)
from .artifactory_orchestrator import ArtifactoryRouter
from .bare_cache import (
    bare_clone_with_fallback,
    clone_with_fallback,
    fetch_commit_worktree,
    fetch_sha_into_bare,
    materialize_from_bare,
)
from .carried_license import carry_licenses, checked_license
from .download_strategies import DownloadDelegate
from .git_lazy import bind_git_name, close_repo, git_command_error
from .git_remote_ops import (
    parse_ls_remote_output,
    semver_sort_key,
    sort_remote_refs,
)
from .github_rate_limit import GitHubThrottleError
from .host_backends import anonymous_https_transport as _anonymous_https
from .host_backends import ssh_derived_https_port as _ssh_derived
from .transport_selection import (
    ProtocolPreference,
    TransportSelector,
)
from .virtual_file import materialize_virtual_file_package

if TYPE_CHECKING:
    from git import Repo

_log = logging.getLogger(__name__)

# Public docs anchor for the cross-protocol fallback caveat surfaced by the
# #786 warning. Lives under the dependencies guide, next to the canonical
# `--allow-protocol-fallback` section (Starlight site defined in
# docs/astro.config.mjs).
_PROTOCOL_FALLBACK_DOCS_URL = (
    "https://microsoft.github.io/apm/consumer/install-packages/#transport-selection"
)


def _debug(message: str) -> None:
    """Print debug message if APM_DEBUG environment variable is set."""
    if os.environ.get("APM_DEBUG"):
        print(f"[DEBUG] {redact_git_diagnostic(message)}", file=sys.stderr)


# Moved to git_lazy.close_repo; the name stays for importers and patch targets.
_close_repo = close_repo


def _rmtree(path) -> None:
    """Remove a directory tree, handling read-only files and brief Windows locks.

    Delegates to :func:`robust_rmtree` which retries with exponential backoff
    on transient lock errors (e.g. antivirus scanning on Windows).
    """
    from ..utils.file_ops import robust_rmtree

    robust_rmtree(path, ignore_errors=True)


def _git_progress_reporter_class() -> type:
    """Return ``GitProgressReporter``, defining it (and importing GitPython) on first use."""
    cls = globals().get("GitProgressReporter")
    if cls is not None:
        return cls
    RemoteProgress = bind_git_name(globals(), "RemoteProgress")

    class GitProgressReporter(RemoteProgress):
        """Report git clone progress to Rich Progress."""

        def __init__(self, progress_task_id=None, progress_obj=None, package_name=None):
            super().__init__()
            self.task_id = progress_task_id
            self.progress = progress_obj
            self.package_name = package_name  # Keep consistent name throughout download
            self.last_op = None
            self.disabled = False  # Flag to stop updates after download completes

        def update(self, op_code, cur_count, max_count=None, message=""):
            """Called by GitPython during clone operations."""
            if not self.progress or self.task_id is None or self.disabled:
                return

            # Keep the package name consistent - don't change description to git operations
            # This keeps the UI clean and scannable

            # Update progress bar naturally - let it reach 100%
            if max_count and max_count > 0:
                # Determinate progress (we have total count)
                self.progress.update(
                    self.task_id,
                    completed=cur_count,
                    total=max_count,
                    # Note: We don't update description - keep the original package name
                )
            else:
                # Indeterminate progress (just show activity)
                self.progress.update(
                    self.task_id,
                    total=100,  # Set fake total for indeterminate tasks
                    completed=min(cur_count, 100) if cur_count else 0,
                    # Note: We don't update description - keep the original package name
                )

            self.last_op = cur_count

        def _get_op_name(self, op_code):
            """Convert git operation code to human-readable name."""
            from git import RemoteProgress

            # Extract operation type from op_code
            if op_code & RemoteProgress.COUNTING:
                return "Counting objects"
            elif op_code & RemoteProgress.COMPRESSING:
                return "Compressing objects"
            elif op_code & RemoteProgress.WRITING:
                return "Writing objects"
            elif op_code & RemoteProgress.RECEIVING:
                return "Receiving objects"
            elif op_code & RemoteProgress.RESOLVING:
                return "Resolving deltas"
            elif op_code & RemoteProgress.FINDING_SOURCES:
                return "Finding sources"
            elif op_code & RemoteProgress.CHECKING_OUT:
                return "Checking out files"
            else:
                return "Cloning"

    GitProgressReporter.__qualname__ = "GitProgressReporter"
    globals()["GitProgressReporter"] = GitProgressReporter
    return GitProgressReporter


def __getattr__(name: str) -> Any:
    # GitPython names stay module attributes (stable patch targets such as
    # ``apm_cli.deps.github_downloader.Repo``) but import only on first use, so
    # building a downloader on a no-op install never loads GitPython.
    if name in ("git", "Repo", "RemoteProgress", "GitCommandError"):
        return bind_git_name(globals(), name)
    if name == "GitProgressReporter":
        return _git_progress_reporter_class()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class GitHubPackageDownloader:
    """Downloads and validates APM packages from GitHub repositories."""

    def __init__(
        self,
        auth_resolver=None,
        transport_selector: TransportSelector | None = None,
        protocol_pref: ProtocolPreference | None = None,
        allow_fallback: bool | None = None,
    ):
        """Initialize the GitHub package downloader.

        Args:
            auth_resolver: Auth resolver instance. Defaults to a new AuthResolver.
            transport_selector: TransportSelector for protocol decisions.
                Defaults to a new selector with GitConfigInsteadOfResolver.
            protocol_pref: User-stated transport preference for shorthand
                deps. When None, resolved from ``APM_GIT_PROTOCOL`` env var,
                then ``prefer-ssh`` in ``~/.apm/config.json``, then ``None``
                (let git insteadOf rules decide).
            allow_fallback: When True, permits cross-protocol fallback
                (legacy behavior). When None, resolved from
                ``APM_ALLOW_PROTOCOL_FALLBACK`` env var, then
                ``allow-protocol-fallback`` in ``~/.apm/config.json``,
                then ``False``.
        """
        self.auth_resolver = auth_resolver or AuthResolver()
        self.token_manager = self.auth_resolver._token_manager  # Backward compat
        self.git_env = self._setup_git_environment()
        self._transport_selector = transport_selector or TransportSelector()
        if protocol_pref is not None:
            self._protocol_pref = protocol_pref
        else:
            # Use the config-aware helper (env > apm config > None) so that
            # ``apm config set ssh true`` is honoured even when the downloader
            # is constructed without explicit args (e.g. in validation.py).
            from ..config import get_apm_protocol_pref as _get_pref
            from .transport_selection import ProtocolPreference

            _pref_str = _get_pref()
            self._protocol_pref = ProtocolPreference.from_str(_pref_str)
        if allow_fallback is not None:
            self._allow_fallback = allow_fallback
        else:
            # Config-aware helper (env > apm config > False).
            from ..config import get_apm_allow_protocol_fallback as _get_fallback

            self._allow_fallback = _get_fallback()
        # Dedup set for the issue #786 cross-protocol port warning: one install
        # run calls _clone_with_fallback multiple times per dep (ref-resolution
        # clone, then the actual dep clone). We want the warning exactly once
        # per (host, repo, port) identity across all those calls.
        self._fallback_port_warned: set = set()
        self._fallback_port_warned_lock = threading.Lock()

        # Delegate backend-specific download logic to the download delegate.
        self._strategies = DownloadDelegate(host=self)

        # Artifactory orchestration is encapsulated in a dedicated facade
        # (download_package / download_subdirectory) backed by the
        # DownloadDelegate's HTTP archive downloader.
        from .artifactory_orchestrator import ArtifactoryOrchestrator
        from .clone_engine import CloneEngine
        from .git_reference_resolver import GitReferenceResolver

        self._artifactory = ArtifactoryOrchestrator(archive_downloader=self._strategies)
        self._refs = GitReferenceResolver(host=self)
        self._clone_engine = CloneEngine(host=self)

        # WS2a (#1116): per-run shared clone cache for subdirectory dep
        # deduplication.  Set by the install pipeline before resolution
        # starts; None means no dedup (each subdir dep clones independently).
        self.shared_clone_cache = None

        # WS3 (#1116): persistent cross-run git cache.  When set, the
        # download flow checks the on-disk cache before any network clone.
        # Set by the install pipeline; None disables persistent caching.
        self.persistent_git_cache = None

        # #1369: tiered ref resolver. Attached by resolve.py / outdated.py
        # after construction via ``build_tiered_ref_resolver``. When set,
        # :meth:`resolve_git_reference` delegates to it before falling
        # through to ``self._refs.resolve``. Declared here so the
        # attribute is part of the documented downloader surface rather
        # than a monkey-patched field.
        self._tiered_resolver = None

        # Perf #1433: optional InstallLogger attached by the install
        # pipeline. When set, the subdir download path emits structured
        # verbose-only [perf] lines (subdir_download_start /
        # bare_clone_strategy / materialize_result). None means the
        # downloader is being driven outside the install pipeline (e.g.
        # tests, marketplace) -- the [perf] channel stays silent.
        self.install_logger = None

    def _git_env_dict(self) -> dict[str, str]:
        """Return a sanitized git env dict for cache-layer subprocess calls.

        Delegates to :class:`GitAuthEnvBuilder.subprocess_env_dict`.
        """
        from .git_auth_env import GitAuthEnvBuilder

        return GitAuthEnvBuilder.subprocess_env_dict(self.git_env)

    def _persistent_cache_remote(self, dep_ref: DependencyReference, repository_url: str) -> str:
        """Return the remote the persistent Git cache keys and contacts for ``dep_ref``.

        One owner for every cache reader and writer (``deps/cache_remote.py``).
        """
        from .cache_remote import cache_remote

        remote = cache_remote(dep_ref, self.auth_resolver, getattr(self, "_protocol_pref", None))
        if remote != dep_ref.to_github_url():
            return remote
        return repository_url

    def _cache_contact(self, dep_ref: DependencyReference, cache_remote: str) -> str | None:
        """The URL this run's cache git calls reach when it differs from *cache_remote*.

        The transport owner decides it with this run's preference: under SSH the
        cache fetches the SSH clone URL while *cache_remote* keeps keying the
        cache (#7483). ``None`` means the cache contacts *cache_remote*.
        """
        from .transport_selection import initial_transport_scheme

        if dep_ref.artifactory_prefix or (
            initial_transport_scheme(dep_ref, getattr(self, "_protocol_pref", None)) != "ssh"
        ):
            return None
        contact = self._build_repo_url(dep_ref.repo_url, use_ssh=True, dep_ref=dep_ref)
        return None if contact == cache_remote else contact

    def _cache_git_env(
        self, dep_ref: DependencyReference, remote_url: str | None = None
    ) -> dict[str, str]:
        """Return the subprocess environment for persistent Git cache operations.

        Plaintext HTTP repositories must not inherit ambient credential helpers:
        GitCache performs network fetches as well as local checkout operations, so
        it needs the same credential-suppression fence as direct HTTP transport.
        ``remote_url`` selects the transport policy; it defaults to HTTPS.
        """
        from .git_auth_env import GitAuthEnvBuilder
        from .transport_selection import ado_services_ssh

        if (
            self.auth_resolver.uses_public_github_anonymous_first(
                dep_ref.host or default_host(),
                port=dep_ref.port,
                host_type=dep_ref.host_type,
            )
            is True
            and not dep_ref.is_insecure
        ):
            return self.auth_resolver.build_public_github_anonymous_git_env(
                base_env=self.git_env,
            )

        if _anonymous_https(dep_ref):
            from ..core.auth_chain import anonymous_git_env

            return GitAuthEnvBuilder.subprocess_env_dict(
                anonymous_git_env(self.auth_resolver, None)
            )
        auth_ctx = self._resolve_dep_auth_ctx(dep_ref)
        if remote_url is None:
            remote_url = self._build_repo_url(
                dep_ref.repo_url,
                use_ssh=ado_services_ssh(dep_ref, self._protocol_pref),
                dep_ref=dep_ref,
            )
        if auth_ctx is None:
            auth_ctx = self.auth_resolver.resolve_for_remote(
                dep_ref.host or default_host(),
                remote_url,
                dependency_repository_owner(dep_ref),
                port=dep_ref.port,
                host_type=dep_ref.host_type,
            )
        base_env = self.auth_resolver.git_env_for_remote(auth_ctx, remote_url)
        git_env = GitAuthEnvBuilder.subprocess_env_dict(base_env)
        return git_env

    def _persistent_cache_checkout(
        self,
        cache: Any,
        dep_ref: DependencyReference,
        repository_url: str,
        ref: str | None,
        *,
        locked_sha: str | None,
        sparse_paths: list[str] | None = None,
    ) -> Path:
        """Return a persistent checkout using the canonical auth fallback."""
        from .git_auth_env import GitAuthEnvBuilder

        cache_remote = self._persistent_cache_remote(dep_ref, repository_url)
        contact = self._cache_contact(dep_ref, cache_remote)
        if contact is not None:
            from ..utils.git_env import clear_git_platform_token_env

            # An SSH contact carries no HTTPS credential: none is looked up (as the clone).
            ssh_env = self._build_noninteractive_git_env()
            clear_git_platform_token_env(ssh_env, remove=True)
            checkout = cache.get_checkout(
                cache_remote,
                ref,
                locked_sha=locked_sha,
                env=ssh_env,
                sparse_paths=sparse_paths,
                label=dep_ref.get_unique_key(),
                contact=contact,
            )
        elif (
            self.auth_resolver.uses_public_github_anonymous_first(
                dep_ref.host or default_host(),
                port=dep_ref.port,
                host_type=dep_ref.host_type,
            )
            is True
            and not dep_ref.is_insecure
            and not _ssh_derived(dep_ref)
        ):
            org = dependency_repository_owner(dep_ref)

            def _checkout(token: str | None, env: dict[str, str]) -> Path:
                attempt_env = GitAuthEnvBuilder.subprocess_env_dict(env)
                if token:
                    attempt_env = self.auth_resolver.build_public_github_authenticated_git_env(
                        token,
                        base_env=attempt_env,
                    )
                return cache.get_checkout(
                    cache_remote,  # the owner's remote: repository_url for any portless ref
                    ref,
                    locked_sha=locked_sha,
                    env=attempt_env,
                    sparse_paths=sparse_paths,
                    label=dep_ref.get_unique_key(),
                )

            checkout = self.auth_resolver.try_with_fallback(
                dep_ref.host or default_host(),
                _checkout,
                org=org,
                port=dep_ref.port,
                path=dep_ref.repo_url,
                host_type=dep_ref.host_type,
                unauth_first=True,
                base_env=self.git_env,
            )

        else:
            checkout = cache.get_checkout(
                cache_remote,
                ref,
                locked_sha=locked_sha,
                env=self._cache_git_env(
                    dep_ref,
                    remote_url=None if cache_remote == repository_url else cache_remote,
                ),
                sparse_paths=sparse_paths,
                label=dep_ref.get_unique_key(),
            )
        resolver = getattr(self, "_tiered_resolver", None)
        if (
            resolver is not None
            and locked_sha
            and dep_ref.reference
            and resolver.remotely_resolved(dep_ref, locked_sha) is True
        ):
            cache.remember_resolved_ref(cache_remote, dep_ref.reference, locked_sha)
        return checkout

    def _setup_git_environment(self) -> dict[str, Any]:
        """Set up Git environment with authentication using centralized token manager.

        Builds the auth-bearing env via :class:`GitAuthEnvBuilder`, then
        records token-state attributes on the downloader (these are read
        by many other methods on the class).
        """
        from .git_auth_env import GitAuthEnvBuilder

        builder = GitAuthEnvBuilder(self.token_manager)
        env = builder.setup_environment()

        # IMPORTANT: Do not resolve credentials via helpers at construction time.
        # AuthResolver.resolve(...) can trigger OS credential helper UI. If we do
        # this eagerly (host-only key) and later resolve per-dependency (host+org),
        # users can see duplicate auth prompts. Keep constructor token state env-only
        # and resolve lazily per dependency during clone/validate flows.
        self.github_token = self.token_manager.get_token_for_purpose("modules", env)
        self.has_github_token = self.github_token is not None
        self._github_token_from_credential_fill = False

        # GitLab (env-only at init; lazy auth resolution happens per dep)
        self.gitlab_token = self.token_manager.get_token_for_purpose("gitlab_modules", env)
        self.has_gitlab_token = self.gitlab_token is not None

        # Azure DevOps (env-only at init; lazy auth resolution happens per dep)
        self.ado_token = self.token_manager.get_token_for_purpose("ado_modules", env)
        self.has_ado_token = self.ado_token is not None

        # JFrog Artifactory (not host-based, uses dedicated env var)
        self.artifactory_token = self.token_manager.get_token_for_purpose(
            "artifactory_modules", env
        )
        self.has_artifactory_token = self.artifactory_token is not None

        _debug(
            f"Token setup: has_github_token={self.has_github_token}, "
            f"has_gitlab_token={self.has_gitlab_token}, "
            f"has_ado_token={self.has_ado_token}, "
            f"has_artifactory_token={self.has_artifactory_token}"
            f"{', source=credential_helper' if self._github_token_from_credential_fill else ''}"
        )

        return env

    # --- Registry proxy support ---

    @property
    def registry_config(self):
        """Lazily-constructed :class:`~apm_cli.deps.registry_proxy.RegistryConfig`.

        Returns ``None`` when no registry proxy is configured.
        """
        if not hasattr(self, "_registry_config_cache"):
            from .registry_proxy import RegistryConfig

            self._registry_config_cache = RegistryConfig.from_env()
        return self._registry_config_cache

    # --- Artifactory VCS archive download support ---

    def _get_artifactory_headers(self, *, scheme: str, host: str) -> dict[str, str]:
        """Backward-compat stub -- delegates to download strategies."""
        return self._strategies.get_artifactory_headers(scheme=scheme, host=host)

    def _download_artifactory_archive(
        self,
        host: str,
        prefix: str,
        owner: str,
        repo: str,
        ref: str,
        target_path: Path,
        scheme: str = "https",
    ) -> None:
        """Backward-compat stub -- delegates to download strategies."""
        return self._strategies.download_artifactory_archive(
            host,
            prefix,
            owner,
            repo,
            ref,
            target_path,
            scheme=scheme,
        )

    def _download_file_from_artifactory(
        self,
        host: str,
        prefix: str,
        owner: str,
        repo: str,
        file_path: str,
        ref: str,
        scheme: str = "https",
        fold_case: bool = False,
    ) -> bytes:
        """Backward-compat stub -- delegates to download strategies."""
        return self._strategies.download_file_from_artifactory(
            host,
            prefix,
            owner,
            repo,
            file_path,
            ref,
            scheme=scheme,
            fold_case=fold_case,
        )

    @staticmethod
    def _is_artifactory_only() -> bool:
        """Backward-compat stub -- delegates to ArtifactoryRouter."""
        from .artifactory_orchestrator import ArtifactoryRouter

        return ArtifactoryRouter.is_registry_only()

    def _should_use_artifactory_proxy(self, dep_ref: "DependencyReference") -> bool:
        """Backward-compat stub -- delegates to ArtifactoryRouter."""
        from .artifactory_orchestrator import ArtifactoryRouter

        return ArtifactoryRouter.should_use_proxy(dep_ref)

    def _is_generic_dependency_host(self, dep_ref: DependencyReference | None) -> bool:
        """Return True for hosts where git credential helpers own auth."""
        if dep_ref is None or dep_ref.is_azure_devops():
            return False
        dep_host = dep_ref.host
        if not dep_host or is_github_hostname(dep_host):
            return False
        return (
            self.auth_resolver.classify_host(
                dep_host,
                port=dep_ref.port,
                host_type=dep_ref.host_type,
            ).kind
            != "gitlab"
        )

    def _parse_artifactory_base_url(self) -> tuple | None:
        """Backward-compat stub -- delegates to ArtifactoryRouter."""
        from .artifactory_orchestrator import ArtifactoryRouter

        return ArtifactoryRouter.parse_proxy_config()

    def _resolve_dep_token(self, dep_ref: DependencyReference | None = None) -> str | None:
        """Resolve the per-dependency auth token via AuthResolver.

        GitHub, GitLab, and ADO hosts use the token resolved by AuthResolver.
        Other generic hosts return None so git credential helpers can provide
        credentials instead.

        Args:
            dep_ref: Optional dependency reference for host/org lookup.

        Returns:
            Token string or None.
        """
        if dep_ref is None:
            return self.github_token
        if _anonymous_https(dep_ref):
            return None  # an ssh:// or unrecovered port goes anonymously (#7253)

        if self._is_generic_dependency_host(dep_ref):
            return None

        dep_ctx = self.auth_resolver.resolve_for_dep(dep_ref)
        return dep_ctx.token

    def _resolve_dep_auth_ctx(
        self, dep_ref: DependencyReference | None = None
    ) -> AuthContext | None:
        """Resolve the full AuthContext for a dependency.

        Returns the AuthContext from AuthResolver, or None for generic hosts
        or when no dep_ref is provided.
        """
        if dep_ref is None or _anonymous_https(dep_ref):
            return None  # an ssh:// or unrecovered port goes anonymously (#7253)

        dep_host = dep_ref.host
        if self._is_generic_dependency_host(dep_ref):
            return None

        ctx = self.auth_resolver.resolve_for_dep(dep_ref)
        # Verbose source surfacing (#852): one-time per-host log line so users
        # can see which credential source was actually used. Routed through
        # AuthResolver.notify_auth_source() (#856 follow-up F2) so the line
        # obeys the same verbose-channel logic as every other diagnostic.
        if os.environ.get("APM_VERBOSE") == "1":
            self.auth_resolver.notify_auth_source(dep_host or "", ctx)
        return ctx

    def _build_noninteractive_git_env(
        self,
        *,
        preserve_config_isolation: bool = False,
        suppress_credential_helpers: bool = False,
    ) -> dict[str, str]:
        """Return a non-interactive git env for unauthenticated git operations.

        Delegates to :class:`GitAuthEnvBuilder.noninteractive_env`.
        """
        return self.auth_resolver.build_noninteractive_git_env(
            base_env=self.git_env,
            preserve_config_isolation=preserve_config_isolation,
            suppress_credential_helpers=suppress_credential_helpers,
        )

    def _resilient_get(
        self,
        url: str,
        headers: dict[str, str],
        timeout: int = 30,
        max_retries: int = 3,
        *,
        stream: bool = False,
        retry_throttles: bool = True,
        allow_netrc: bool = True,
        redirect_base: str | None = None,
    ) -> requests.Response:
        """Backward-compat stub -- delegates to download strategies."""
        extra = {} if redirect_base is None else {"redirect_base": redirect_base}
        return self._strategies.resilient_get(
            url,
            headers,
            timeout=timeout,
            max_retries=max_retries,
            stream=stream,
            retry_throttles=retry_throttles,
            allow_netrc=allow_netrc,
            **extra,
        )

    def _sanitize_git_error(self, error_message: str) -> str:
        """Delegate Git diagnostic redaction to its canonical owner."""
        return redact_git_diagnostic(error_message)

    def _build_repo_url(
        self,
        repo_ref: str,
        use_ssh: bool = False,
        *,
        dep_ref: DependencyReference,
    ) -> str:
        """Backward-compat stub -- delegates to download strategies."""
        return self._strategies.build_repo_url(repo_ref, use_ssh=use_ssh, dep_ref=dep_ref)

    def _clone_with_fallback(
        self,
        repo_url_base: str,
        target_path: Path,
        progress_reporter=None,
        dep_ref: DependencyReference = None,
        verbose_callback=None,
        **clone_kwargs,
    ) -> "Repo":
        """Thin delegate to :func:`bare_cache.clone_with_fallback` (kept on the class so test patches still work)."""
        return clone_with_fallback(
            self._execute_transport_plan,
            repo_url_base,
            target_path,
            progress_reporter=progress_reporter,
            dep_ref=dep_ref,
            verbose_callback=verbose_callback,
            repo_cls=bind_git_name(globals(), "Repo"),
            **clone_kwargs,
        )

    def _execute_transport_plan(
        self,
        repo_url_base: str,
        target_path: Path,
        *,
        dep_ref: DependencyReference | None = None,
        clone_action: Callable[[str, dict[str, str], Path], None],
        verbose_callback=None,
    ) -> None:
        """Execute a clone action against a TransportPlan with full fallback.

        Delegates to :class:`CloneEngine`. Stub kept on the downloader so
        existing test patches that target this method on the class still
        work.
        """
        return self._get_clone_engine().execute(
            repo_url_base,
            target_path,
            dep_ref=dep_ref,
            clone_action=clone_action,
            verbose_callback=verbose_callback,
        )

    def _get_clone_engine(self):
        """Return the CloneEngine, lazily constructing it if needed.

        Lazy construction matters for tests that build a downloader via
        ``GitHubPackageDownloader.__new__(...)`` and skip ``__init__``;
        they only set the attributes the engine actually reads.
        """
        engine = getattr(self, "_clone_engine", None)
        if engine is None:
            from .clone_engine import CloneEngine

            engine = CloneEngine(host=self)
            self._clone_engine = engine
        return engine

    # ------------------------------------------------------------------
    # Bare-clone helpers (#1126: subdir-agnostic shared cache)
    # ------------------------------------------------------------------

    def _bare_clone_with_fallback(
        self,
        repo_url_base: str,
        bare_target: Path,
        *,
        dep_ref: DependencyReference,
        ref: str | None,
        is_commit_sha: bool,
    ) -> None:
        """Thin delegate to :func:`bare_cache.bare_clone_with_fallback` (kept on the class so test patches still work)."""
        bare_clone_with_fallback(
            self._execute_transport_plan,
            repo_url_base,
            bare_target,
            dep_ref=dep_ref,
            ref=ref,
            is_commit_sha=is_commit_sha,
        )

    def _materialize_from_bare(
        self,
        bare_path: Path,
        consumer_dir: Path,
        *,
        ref: str | None,
        env: dict[str, str],
        known_sha: str | None = None,
        sparse_paths: list[str] | None = None,
    ) -> str:
        """Thin delegate to :func:`bare_cache.materialize_from_bare` (kept on the class so test patches still work)."""
        return materialize_from_bare(
            bare_path,
            consumer_dir,
            ref=ref,
            env=env,
            known_sha=known_sha,
            sparse_paths=sparse_paths,
        )

    def _require_commit_in_bare(
        self, bare_path: Path, sha: str | None, dep_ref: "DependencyReference"
    ) -> None:
        """Fetch admitted full commit *sha* into a cached bare that predates it (#5199).

        A no-op for a ref that is not a full commit, or when the bare holds it.
        Raises ``RuntimeError`` when it cannot be fetched, so no other commit is
        ever checked out in its place.
        """
        if not sha or not re.fullmatch(r"[0-9a-f]{40}", sha):
            return
        if not self._fetch_sha_into_bare(bare_path, sha, dep_ref=dep_ref):
            raise RuntimeError(
                f"The cached clone of {dep_ref.repo_url} does not hold the admitted "
                f"commit {sha[:12]} and it could not be fetched."
            )

    def _fetch_sha_into_bare(
        self,
        bare_path: Path,
        sha: str,
        *,
        dep_ref: "DependencyReference",
    ) -> bool:
        """Thin delegate to :func:`bare_cache.fetch_sha_into_bare` (kept on the class so test patches still work)."""
        return fetch_sha_into_bare(
            self._execute_transport_plan,
            dep_ref.repo_url,
            bare_path,
            sha,
            dep_ref=dep_ref,
        )

    @staticmethod
    def _parse_ls_remote_output(output: str) -> list[RemoteRef]:
        """Backward-compat stub -- delegates to git_remote_ops."""
        return parse_ls_remote_output(output)

    @staticmethod
    def _semver_sort_key(name: str):
        """Backward-compat stub -- delegates to git_remote_ops."""
        return semver_sort_key(name)

    @classmethod
    def _sort_remote_refs(cls, refs: list[RemoteRef]) -> list[RemoteRef]:
        """Backward-compat stub -- delegates to git_remote_ops."""
        return sort_remote_refs(refs)

    def list_remote_refs(self, dep_ref: DependencyReference) -> list[RemoteRef]:
        """Enumerate remote tags and branches without cloning.

        Delegates to :class:`GitReferenceResolver`. Stub kept on the
        downloader for backward compatibility with callers/tests that
        access this method directly.
        """
        return self._refs.list_remote_refs(dep_ref)

    def memoized_remote_refs(self, dep_ref: DependencyReference) -> list[RemoteRef]:
        """Branches and tags through the run's listing memo (one ls-remote per origin)."""
        return self._refs.memoized_remote_refs(dep_ref)

    def list_remote_tag_refs(self, dep_ref: DependencyReference) -> list[RemoteRef]:
        """Enumerate remote tags only without cloning."""
        return self._refs.list_remote_tag_refs(dep_ref)

    def resolve_git_reference(
        self, repo_ref: Union[str, "DependencyReference"]
    ) -> ResolvedReference:
        """Resolve a Git reference (branch/tag/commit) to a specific commit SHA.

        Delegates to :class:`TieredRefResolver` when one is attached
        (per-run, by the install resolve phase or outdated command) for
        the #1369 fast-path; falls through to the legacy
        :class:`GitReferenceResolver` otherwise.
        """
        tiered = getattr(self, "_tiered_resolver", None)
        if tiered is not None:
            return tiered.resolve(repo_ref)
        return self._refs.resolve(repo_ref)

    def _resolve_commit_sha_for_ref(self, dep_ref: DependencyReference, ref: str) -> str | None:
        """Resolve *ref* via the commits API (delegates to :class:`GitReferenceResolver`)."""
        return self._refs.resolve_commit_sha_for_ref(dep_ref, ref)

    def unresolved_commit_repositories(self):
        """Repository -> remedy for commits this run could not resolve (#5552)."""
        return self._refs.unresolved_commit_repositories()

    def download_raw_file(
        self,
        dep_ref: DependencyReference,
        file_path: str,
        ref: str = "main",
        verbose_callback=None,
        raw_only: bool = False,
    ) -> bytes:
        """Download a single file from repository (GitHub or Azure DevOps).

        Args:
            dep_ref: Parsed dependency reference
            file_path: Path to file within the repository (e.g., "prompts/code-review.prompt.md")
            ref: Git reference (branch, tag, or commit SHA). Defaults to "main"
            verbose_callback: Optional callable for verbose logging (receives str messages)
            raw_only: Skip the Contents API fallback on the public-github
                anonymous-first path and report a miss via ``RuntimeError``
                when the raw CDN does not have the file (microsoft/apm#3283
                virtual-package marker sweep).  Ignored everywhere else.

        Returns:
            bytes: File content

        Raises:
            RuntimeError: If download fails or file not found
        """
        _ = dep_ref.host or default_host()

        proxied = ArtifactoryRouter.download_file_via_proxy(self, dep_ref, file_path, ref)
        if proxied is not None:
            return proxied

        # Check if this is Azure DevOps
        if dep_ref.is_azure_devops():
            return self._download_ado_file(dep_ref, file_path, ref)

        # GitHub API
        return self._download_github_file(
            dep_ref, file_path, ref, verbose_callback=verbose_callback, raw_only=raw_only
        )

    def _download_ado_file(
        self, dep_ref: DependencyReference, file_path: str, ref: str = "main"
    ) -> bytes:
        """Backward-compat stub -- delegates to download strategies."""
        return self._strategies.download_ado_file(dep_ref, file_path, ref=ref)

    def _try_raw_download(self, owner: str, repo: str, ref: str, file_path: str) -> bytes | None:
        """Backward-compat stub -- delegates to download strategies."""
        return self._strategies.try_raw_download(owner, repo, ref, file_path)

    def _download_gitlab_file(
        self,
        dep_ref: DependencyReference,
        file_path: str,
        ref: str = "main",
        verbose_callback=None,
    ) -> bytes:
        """Backward-compat stub -- delegates to backend-specific strategies."""
        return self._strategies.download_gitlab_file(
            dep_ref, file_path, ref=ref, verbose_callback=verbose_callback
        )

    def _download_github_file(
        self,
        dep_ref: DependencyReference,
        file_path: str,
        ref: str = "main",
        verbose_callback=None,
        raw_only: bool = False,
    ) -> bytes:
        """Backward-compat stub -- delegates to backend-specific strategies."""
        host = dep_ref.host or default_host()
        if (
            self.auth_resolver.classify_host(
                host,
                port=dep_ref.port,
                host_type=dep_ref.host_type,
            ).kind
            == "gitlab"
        ):
            return self._download_gitlab_file(
                dep_ref, file_path, ref, verbose_callback=verbose_callback
            )
        return self._strategies.download_github_file(
            dep_ref,
            file_path,
            ref=ref,
            verbose_callback=verbose_callback,
            raw_only=raw_only,
        )

    def validate_virtual_package_exists(
        self,
        dep_ref: DependencyReference,
        verbose_callback: Callable[[str], None] | None = None,
        warn_callback: Callable[[str], None] | None = None,
    ) -> bool:
        """Validate that a virtual package exists at ``dep_ref``.

        Thin delegation to :func:`github_downloader_validation.validate_virtual_package_exists`
        -- see that module for the full validation strategy (marker-file
        probes, Contents API directory probe, ``git ls-remote`` fallback).
        """
        from .github_downloader_validation import validate_virtual_package_exists as _v

        return _v(
            self,
            dep_ref,
            verbose_callback=verbose_callback,
            warn_callback=warn_callback,
        )

    def _directory_exists_at_ref(
        self,
        dep_ref: DependencyReference,
        path: str,
        ref: str,
        log: Callable[[str], None],
    ) -> bool:
        """Backward-compat shim -- delegates to the validation module."""
        from .github_downloader_validation import _directory_exists_at_ref as _impl

        return _impl(self, dep_ref, path, ref, log)

    def _ref_exists_via_ls_remote(
        self,
        dep_ref: DependencyReference,
        ref: str,
        log: Callable[[str], None],
    ) -> bool:
        """Backward-compat shim -- delegates to the validation module.

        Returns ``bool`` (success only); the underlying impl now also
        returns the winning AttemptSpec, but legacy callers only need
        the success flag.
        """
        from .github_downloader_validation import _ref_exists_via_ls_remote as _impl

        ok, _winning = _impl(self, dep_ref, ref, log)
        return ok

    def _ssh_attempt_allowed(self) -> bool:
        """Backward-compat shim -- delegates to the validation module."""
        from .github_downloader_validation import _ssh_attempt_allowed as _impl

        return _impl(self)

    def download_virtual_file_package(
        self,
        dep_ref: DependencyReference,
        target_path: Path,
        progress_task_id=None,
        progress_obj=None,
    ) -> PackageInfo:
        """Download a single file as a virtual APM package.

        Creates a minimal APM package structure with the file placed in the appropriate
        .apm/ subdirectory based on its extension.

        Args:
            dep_ref: Dependency reference with virtual_path set
            target_path: Local path where virtual package should be created
            progress_task_id: Rich Progress task ID for progress updates
            progress_obj: Rich Progress object for progress updates

        Returns:
            PackageInfo: Information about the created virtual package

        Raises:
            ValueError: If the dependency is not a valid virtual file package
            RuntimeError: If download fails
        """
        if not dep_ref.is_virtual or not dep_ref.virtual_path:
            raise ValueError("Dependency must be a virtual file package")

        if not dep_ref.is_virtual_file():
            raise ValueError(
                f"Path '{dep_ref.virtual_path}' is not a valid individual file. "
                f"Must end with one of: {', '.join(DependencyReference.VIRTUAL_FILE_EXTENSIONS)}"
            )

        # No declared ref: the origin's default branch (HEAD), never a guessed name (#5560).
        ref = dep_ref.reference or "HEAD"

        # Resolve and admit the commit BEFORE the file download. A ref is
        # fetched by its resolved commit, never by name (#5583), and the commit
        # is propagated into PackageInfo so the lockfile records it. A ref
        # that names no origin branch or tag, or an unreachable commit,
        # raises CommitNotReachableError.
        from ..cache.commit_reachability import admit_ref_commit, fetched_at_commit

        fetch_ref, resolved_commit = admit_ref_commit(self, dep_ref, ref)

        # Update progress - downloading
        if progress_obj and progress_task_id is not None:
            progress_obj.update(progress_task_id, completed=50, total=100)

        # Download the file content. A confirmed API throttle is
        # indeterminate, not an accessibility failure, so select the one
        # sparse-Git fallback and use its observed commit for lock provenance.
        api_throttle: GitHubThrottleError | None = None
        try:
            file_content = self.download_raw_file(dep_ref, dep_ref.virtual_path, fetch_ref)
        except GitHubThrottleError as throttle:
            api_throttle = throttle
        except RuntimeError as e:
            raise RuntimeError(f"Failed to download virtual package: {e}") from e

        # Git is a separate attempt: do not attach the prior API throttle as
        # implicit context to its auth failures. Keep it for fallback diagnostics.
        if api_throttle is not None:
            fetched = self._strategies.download_github_file_via_throttle_fallback(
                dep_ref,
                dep_ref.virtual_path,
                fetch_ref,
                api_throttle,
            )
            file_content = fetched.content
            resolved_commit = fetched_at_commit(
                dep_ref, fetch_ref, resolved_commit, fetched.resolved_commit
            )

        # Update progress - processing
        if progress_obj and progress_task_id is not None:
            progress_obj.update(progress_task_id, completed=90, total=100)

        package = materialize_virtual_file_package(
            dep_ref,
            target_path,
            dep_ref.virtual_path.split("/")[-1],
            file_content,
        )

        # Build the resolved reference. On non-GitHub hosts or SHA-resolve
        # failure the resolved_commit stays None and the suffix renders as
        # "#ref" only -- matching the existing subdirectory behavior in
        # _try_sparse_checkout / _download_subdirectory.
        ref_type = (
            GitReferenceType.COMMIT
            if re.match(r"^[a-f0-9]{40}$", ref.lower())
            else GitReferenceType.BRANCH
        )
        resolved_ref = ResolvedReference(
            original_ref=str(dep_ref.reference) if dep_ref.reference else ref,
            ref_name=ref,
            ref_type=ref_type,
            resolved_commit=resolved_commit,
        )

        # Return PackageInfo
        return PackageInfo(
            package=package,
            install_path=target_path,
            installed_at=datetime.now().isoformat(),
            dependency_ref=dep_ref,  # Store for canonical dependency string
            resolved_reference=resolved_ref,
        )

    def _try_sparse_checkout(
        self,
        dep_ref: DependencyReference,
        temp_clone_path: Path,
        subdir_path: str,
        ref: str | None = None,
    ) -> bool:
        """Attempt sparse-checkout to download only a subdirectory (git 2.25+).

        Returns True on success. Falls back silently on failure.
        """
        if _ssh_derived(dep_ref):
            return False  # an HTTPS optimization; an ssh:// port takes the SSH plan (#7253)
        try:
            temp_clone_path.mkdir(parents=True, exist_ok=True)

            def _repair(repo_env: dict[str, str]) -> bool:
                # Lenient: download_subdirectory_package rejects what remains.
                materialize_tracked_symlinks(
                    "git", temp_clone_path, [subdir_path], env=repo_env, strict=False
                )
                return True

            public_github_anonymous_first = (
                not dep_ref.is_insecure
                and self.auth_resolver.uses_public_github_anonymous_first(
                    dep_ref.host or default_host(),
                    port=dep_ref.port,
                    host_type=dep_ref.host_type,
                )
                is True
            )
            if public_github_anonymous_first:
                anonymous_url = self._build_repo_url(
                    dep_ref.repo_url,
                    use_ssh=False,
                    dep_ref=dep_ref,
                )
                setup_env = self.auth_resolver.build_public_github_anonymous_git_env(
                    base_env=self.git_env,
                )
                from ..utils.git_env import init_git_remote_worktree

                setup_env = init_git_remote_worktree(
                    temp_clone_path,
                    anonymous_url,
                    setup_env,
                    run=subprocess.run,
                )
                apply_sparse_cone(
                    "git",
                    temp_clone_path,
                    [subdir_path],
                    env=setup_env,
                    timeout=120,
                )

                def _fetch(token: str | None, git_env: dict[str, str]) -> None:
                    from ..utils.git_credential_origin import run_origin_moved_once
                    from ..utils.git_env import git_network_env

                    winning_url = anonymous_url
                    if token is not None:
                        authenticated_url = self._build_repo_url(
                            dep_ref.repo_url,
                            use_ssh=False,
                            dep_ref=dep_ref,
                        )
                        winning_url = authenticated_url
                    git_env = git_network_env(
                        winning_url,
                        git_env,
                        worktree=temp_clone_path,
                    )
                    if token is not None:
                        remote_result = run_git_text(
                            [
                                get_git_executable(),
                                "remote",
                                "set-url",
                                "origin",
                                authenticated_url,
                            ],
                            cwd=str(temp_clone_path),
                            env=git_env,
                            capture_output=True,
                            timeout=120,
                        )
                        if remote_result.returncode != 0:
                            raise subprocess.CalledProcessError(
                                remote_result.returncode,
                                remote_result.args,
                                output=remote_result.stdout,
                                stderr=remote_result.stderr,
                            )
                    fetch_result = run_origin_moved_once(
                        [get_git_executable(), "fetch", "origin", ref or "HEAD", "--depth=1"],
                        cwd=str(temp_clone_path),
                        env=git_env,
                        remote_url=winning_url,
                        timeout=120,
                    )
                    if fetch_result.returncode != 0:
                        raise subprocess.CalledProcessError(
                            fetch_result.returncode,
                            fetch_result.args,
                            output=fetch_result.stdout,
                            stderr=fetch_result.stderr,
                        )

                org = dependency_repository_owner(dep_ref)
                self.auth_resolver.try_with_fallback(
                    dep_ref.host or default_host(),
                    _fetch,
                    org=org,
                    port=dep_ref.port,
                    path=dep_ref.repo_url,
                    host_type=dep_ref.host_type,
                    unauth_first=True,
                    base_env=self.git_env,
                )
                checkout_result = run_git_text(
                    [get_git_executable(), *git_no_hooks_args(), "checkout", "FETCH_HEAD"],
                    cwd=str(temp_clone_path),
                    env=setup_env,
                    capture_output=True,
                    timeout=120,
                )
                if checkout_result.returncode != 0:
                    return False
                return _repair(setup_env)

            # Resolve per-dependency auth via AuthResolver.
            dep_auth_ctx = self._resolve_dep_auth_ctx(dep_ref)
            auth_url = self._build_repo_url(
                dep_ref.repo_url,
                use_ssh=False,
                dep_ref=dep_ref,
            )
            if dep_auth_ctx is not None:
                env = self.auth_resolver.git_env_for_remote(
                    dep_auth_ctx,
                    auth_url,
                )
            else:
                org = dependency_repository_owner(dep_ref)
                generic_ctx = self.auth_resolver.resolve_for_remote(
                    dep_ref.host or default_host(),
                    auth_url,
                    org,
                    port=dep_ref.port,
                    host_type=dep_ref.host_type,
                )
                env = self.auth_resolver.git_env_for_remote(generic_ctx, auth_url)

            from ..utils.git_credential_origin import run_origin_moved_once
            from ..utils.git_env import init_git_remote_worktree

            env = init_git_remote_worktree(
                temp_clone_path,
                auth_url,
                env,
                run=subprocess.run,
            )
            apply_sparse_cone(
                "git",
                temp_clone_path,
                [subdir_path],
                env=env,
                timeout=120,
            )
            fetch_cmd = [get_git_executable(), "fetch", "origin"]
            fetch_cmd.append(ref or "HEAD")
            fetch_cmd.append("--depth=1")
            checkout_steps = [
                ("fetch", fetch_cmd),
                (
                    "checkout",
                    [get_git_executable(), *git_no_hooks_args(), "checkout", "FETCH_HEAD"],
                ),
            ]

            for step_name, cmd in checkout_steps:
                result = run_origin_moved_once(
                    cmd,
                    cwd=str(temp_clone_path),
                    env=env,
                    remote_url=auth_url,
                    timeout=120,
                )
                if result.returncode != 0:
                    _debug(
                        f"Sparse-checkout {step_name} failed: "
                        f"{redact_git_diagnostic(result.stderr.strip())}"
                    )
                    return False

            return _repair(env)
        except InvalidGitHubHostError:
            raise
        except Exception as e:
            _debug(f"Sparse-checkout failed: {git_subprocess_error_text(e)}")
            return False

    def download_subdirectory_package(
        self,
        dep_ref: DependencyReference,
        target_path: Path,
        progress_task_id=None,
        progress_obj=None,
    ) -> PackageInfo:
        """Download a subdirectory from a repo as an APM package.

        Used for Claude Skills or APM packages nested in monorepos.
        Clones the repo, extracts the subdirectory, and cleans up.

        Args:
            dep_ref: Dependency reference with virtual_path set to subdirectory
            target_path: Local path where package should be created
            progress_task_id: Rich Progress task ID for progress updates
            progress_obj: Rich Progress object for progress updates

        Returns:
            PackageInfo: Information about the downloaded package

        Raises:
            ValueError: If the dependency is not a valid subdirectory package
            RuntimeError: If download or validation fails
        """
        if not dep_ref.is_virtual or not dep_ref.virtual_path:
            raise ValueError("Dependency must be a virtual subdirectory package")

        if not dep_ref.is_virtual_subdirectory():
            raise ValueError(f"Path '{dep_ref.virtual_path}' is not a valid subdirectory package")

        # Use user-specified ref, or None to use repo's default branch
        ref = dep_ref.reference  # None if not specified
        subdir_path = dep_ref.virtual_path
        _perf_logger = getattr(self, "install_logger", None)
        _dep_display = str(dep_ref)

        # Update progress - starting
        if progress_obj and progress_task_id is not None:
            progress_obj.update(progress_task_id, completed=10, total=100)

        # WS2a (#1116): attempt shared clone dedup when a per-run cache
        # is available.  Two subdir deps from the same (repository URL, ref)
        # share one clone; different refs always get independent clones.
        shared_cache = self.shared_clone_cache
        use_shared = shared_cache is not None
        repository_url = dep_ref.to_github_url()

        # WS3 (#1116): try persistent cross-run cache first.
        # Build a canonical URL for cache key derivation.
        from ..cache.commit_reachability import admit_fetch_ref

        ref = admit_fetch_ref(self, dep_ref, ref)  # before any cache, bare or clone fetch
        _persistent_cache = self.persistent_git_cache
        _persistent_checkout: Path | None = None
        _resolved_sha_for_cache: str | None = None
        if _persistent_cache is not None:
            try:
                # Tiered ref resolution (perf #1433 follow-up): resolve
                # the ref through the attached TieredRefResolver BEFORE
                # calling get_checkout so the cache skips its internal
                # ls-remote. Same pattern as the non-subdir path at
                # line ~1604 which passes locked_sha=resolved.
                try:  # An admitted ref is already its commit; never resolve it again.
                    _resolved = None if ref else self.resolve_git_reference(dep_ref)
                    _resolved_sha_for_cache = _resolved.resolved_commit if _resolved else ref
                except Exception:
                    _resolved_sha_for_cache = None
                # Sparse-cone (#1433): keying the persistent shard by
                # (sha, subdir) ensures the cached working tree is the
                # subdir only (<2 MB) instead of the full repo
                # (~78 MB for dotnet/skills). Different subdirs of the
                # same SHA land in separate variant shards; bare cache
                # is unchanged so they still share object data.
                _persistent_checkout = self._persistent_cache_checkout(
                    _persistent_cache,
                    dep_ref,
                    repository_url,
                    _resolved_sha_for_cache or ref,
                    locked_sha=_resolved_sha_for_cache,
                    sparse_paths=[subdir_path],
                )
            except Exception as exc:
                # A read-only reader reports a tampered cache instead of cloning past it.
                raise_if_tampered(exc)
                # Cache miss or failure -- fall through to normal clone path.
                _persistent_checkout = None

        # Use mkdtemp + explicit cleanup so we control when rmtree runs.
        # tempfile.TemporaryDirectory().__exit__ calls shutil.rmtree without our
        # retry logic, which raises WinError 32 when git processes still hold
        # handles at the end of the with-block.
        from ..config import get_apm_temp_dir

        temp_dir = None
        shared_bare_path: Path | None = None
        # WS2 resolves the SHA from the bare and a persistent hit from its
        # verified shard, so neither re-reads the working tree's mutable HEAD
        # (design.md sec 5.5: this threads the SHA past the block below).
        _ws2_resolved_commit: str | None = None
        try:
            if _persistent_checkout is not None:
                # WS3: persistent cache hit -- use the cached checkout directly.
                temp_clone_path = _persistent_checkout
                _ws2_resolved_commit = _persistent_checkout.parent.name
                if _perf_logger is not None and getattr(_perf_logger, "verbose", False):
                    _sha_short = (
                        (ref or "")[:12] if ref and re.match(r"^[a-f0-9]{7,40}$", ref) else ""
                    )
                    _perf_logger.subdir_download_start(
                        _dep_display,
                        cache_state="persistent-hit",
                        sha_short=_sha_short,
                        sparse_paths=[subdir_path],
                    )
                    _perf_logger.materialize_result(
                        _dep_display,
                        sparse_applied=sparse_checkout_active(
                            "git",
                            _persistent_checkout,
                            env=self._git_env_dict(),
                        ),
                        consumer_size_bytes=dir_size(_persistent_checkout),
                    )
            elif use_shared:
                # WS2 (#1126): shared cache holds BARE clones keyed by
                # (repository URL, ref). Each consumer materializes its
                # own working tree from the bare; this is subdir-agnostic
                # so two parallel consumers requesting different
                # subdirectories of the same repo+ref can share one bare
                # without racing on sparse-checkout. See design.md sec 5.5.
                is_commit_sha = ref and re.match(r"^[a-f0-9]{7,40}$", ref) is not None
                _perf_t0_bare = time.monotonic()

                def _shared_bare_clone_fn(bare_target: Path) -> None:
                    self._bare_clone_with_fallback(
                        dep_ref.repo_url,
                        bare_target,
                        dep_ref=dep_ref,
                        ref=ref,
                        is_commit_sha=bool(is_commit_sha),
                    )
                    # Under the cache lock, before the bare is shared (#5199).
                    self._require_commit_in_bare(bare_target, ref, dep_ref)

                def _shared_bare_fetch_fn(existing_bare: Path, ref_or_sha: str) -> bool:
                    # get_or_clone passes `ref` here; for SHA pins it is the SHA.
                    return self._fetch_sha_into_bare(
                        existing_bare,
                        ref_or_sha,
                        dep_ref=dep_ref,
                    )

                try:
                    shared_bare_path = shared_cache.get_or_clone(
                        repository_url,
                        ref,
                        _shared_bare_clone_fn,
                        fetch_fn=_shared_bare_fetch_fn if is_commit_sha else None,
                    )
                except Exception as e:
                    raise RuntimeError(f"Failed to clone repository: {e}") from e
                _perf_bare_elapsed_ms = int((time.monotonic() - _perf_t0_bare) * 1000)
                if _perf_logger is not None:
                    _strategy = (
                        f"init+fetch --depth=1 origin {ref[:12]}"
                        if is_commit_sha
                        else f"--depth=1 --branch {ref or '<default>'}"
                    )
                    _perf_logger.subdir_download_start(
                        _dep_display,
                        cache_state="shared-bare",
                        sha_short=ref[:12] if is_commit_sha and ref else "",
                        sparse_paths=[subdir_path],
                    )
                    _perf_logger.bare_clone_strategy(_strategy, _perf_bare_elapsed_ms)

                # Per-consumer materialization. mkdtemp gives a unique
                # path so concurrent consumers do not collide. The bare
                # is read-only after this point; only the consumer dir
                # is written to.
                temp_dir = tempfile.mkdtemp(dir=get_apm_temp_dir())
                temp_clone_path = Path(temp_dir) / "consumer"
                try:
                    _ws2_resolved_commit = self._materialize_from_bare(
                        shared_bare_path,
                        temp_clone_path,
                        ref=ref,
                        env=self._git_env_dict(),
                        # Only short-circuit SHA resolution when the user
                        # pinned a full 40-char SHA. Abbreviated SHAs
                        # (7-39 chars) must be resolved to the full
                        # SHA against the bare so resolved_commit
                        # matches `head.commit.hexsha` (always 40-char)
                        # in lockfile comparisons. The bare's HEAD has
                        # already been update-ref'd to the full SHA in
                        # _bare_action, so rev-parse HEAD returns 40 chars.
                        # Copilot review finding (#1135).
                        known_sha=ref if (is_commit_sha and len(ref) == 40) else None,
                        # Sparse-cone (#1433): materialize ONLY the
                        # subdirectory we need. Cuts the consumer
                        # working tree from full-repo to subdir-size
                        # on a typical monorepo (78 MB -> <2 MB for
                        # dotnet/skills). Bare cache is unchanged
                        # (subdir-agnostic) so multiple consumers
                        # requesting different subdirs of the same
                        # repo+SHA still share the object DB.
                        sparse_paths=[subdir_path],
                    )
                except Exception as e:
                    raise RuntimeError(
                        f"Failed to prepare dependency from cached clone: {e}"
                    ) from e
                if _perf_logger is not None and getattr(_perf_logger, "verbose", False):
                    _perf_logger.materialize_result(
                        _dep_display,
                        sparse_applied=sparse_checkout_active(
                            "git",
                            temp_clone_path,
                            env=self._git_env_dict(),
                        ),
                        consumer_size_bytes=dir_size(temp_clone_path),
                    )
            else:
                # Legacy per-dep clone path (no shared cache).
                temp_dir = tempfile.mkdtemp(dir=get_apm_temp_dir())
                # Sparse checkout always targets "repo/".  If it fails we clone into
                # "repo_clone/" so we never have to rmtree a directory that may still
                # have live git handles from the failed subprocess.
                sparse_clone_path = Path(temp_dir) / "repo"
                temp_clone_path = sparse_clone_path

                # Update progress - cloning
                if progress_obj and progress_task_id is not None:
                    progress_obj.update(progress_task_id, completed=20, total=100)

                # Phase 4 (#171): Try sparse-checkout first (git 2.25+), fall back to full clone
                sparse_ok = self._try_sparse_checkout(dep_ref, sparse_clone_path, subdir_path, ref)

                if not sparse_ok:
                    # Full clone into a fresh subdirectory so we don't have to touch
                    # the (possibly locked) sparse-checkout directory at all.
                    temp_clone_path = Path(temp_dir) / "repo_clone"

                    package_display_name = subdir_path.split("/")[-1]
                    progress_reporter = (
                        _git_progress_reporter_class()(
                            progress_task_id, progress_obj, package_display_name
                        )
                        if progress_task_id and progress_obj
                        else None
                    )

                    # Detect if ref is a commit SHA (can't be used with --branch in shallow clones)
                    is_commit_sha = ref and re.match(r"^[a-f0-9]{7,40}$", ref) is not None

                    clone_kwargs = {
                        "dep_ref": dep_ref,
                    }
                    if is_commit_sha:
                        # For commit SHAs, clone without checkout then checkout the specific commit.
                        # Shallow clone doesn't support fetching by arbitrary SHA.
                        clone_kwargs["no_checkout"] = True
                    else:
                        clone_kwargs["depth"] = 1
                        if ref:
                            clone_kwargs["branch"] = ref

                    try:
                        self._clone_with_fallback(
                            dep_ref.repo_url,
                            temp_clone_path,
                            progress_reporter=progress_reporter,
                            **clone_kwargs,
                        )
                    except Exception as e:
                        raise RuntimeError(f"Failed to clone repository: {e}") from e

                    if is_commit_sha:
                        try:
                            checkout_git_worktree(temp_clone_path, ref, env=self.git_env)
                        except Exception as e:
                            detail = self._sanitize_git_error(git_subprocess_error_text(e))
                            raise RuntimeError(f"Failed to checkout commit {ref}: {detail}") from e
                    materialize_tracked_symlinks(
                        "git",
                        temp_clone_path,
                        [subdir_path],
                        env=self._git_env_dict(),
                        strict=False,
                    )

                    # Disable progress reporter after clone
                    if progress_reporter:
                        progress_reporter.disabled = True

            # Update progress - extracting subdirectory
            if progress_obj and progress_task_id is not None:
                progress_obj.update(progress_task_id, completed=70, total=100)

            # Check if subdirectory exists
            source_subdir = temp_clone_path / subdir_path
            # Security: ensure subdirectory resolves within the cloned repo
            from ..utils.path_security import ensure_path_within

            ensure_path_within(source_subdir, temp_clone_path)
            if not source_subdir.exists():
                raise RuntimeError(f"Subdirectory '{subdir_path}' not found in repository")

            if not source_subdir.is_dir():
                raise RuntimeError(f"Path '{subdir_path}' is not a directory")
            _env, _scope = self._git_env_dict(), [subdir_path]
            validate_cached_links(temp_clone_path, _scope, _env)

            # Create target directory
            target_path.mkdir(parents=True, exist_ok=True)

            # If target exists and has content, remove it
            if target_path.exists() and any(target_path.iterdir()):
                _rmtree(target_path)
                target_path.mkdir(parents=True, exist_ok=True)

            # Copy subdirectory contents to target (retry on transient
            # file-lock errors caused by antivirus scanning on Windows).
            from ..utils.file_ops import robust_copy_entry

            for item in source_subdir.iterdir():
                robust_copy_entry(source_subdir / item.name, target_path / item.name)
            require_verified_copy(
                target_path, temp_clone_path, _ws2_resolved_commit, subdir_path, _env
            )
            # Sparse cones keep ancestor-directory files, so read the repository
            # licence before cleanup; it is written after validation (#3556).
            repository_license = checked_license(temp_clone_path, subdir_path, _ws2_resolved_commit)

            # Capture commit SHA; close the Repo object immediately so its file
            # handles are released before _rmtree() runs in the finally block.
            # WS2 path skips this because _materialize_from_bare already
            # resolved the SHA from the bare (avoids opening Repo on the
            # consumer dir, which leaks a Windows file handle that would
            # block the rmtree below; see design.md sec 5.5).
            if _ws2_resolved_commit is not None:
                resolved_commit = _ws2_resolved_commit
            else:
                try:
                    resolved_commit = git_worktree_head(temp_clone_path, env=self.git_env)
                except Exception:
                    resolved_commit = "unknown"

            # Update progress - validating
            if progress_obj and progress_task_id is not None:
                progress_obj.update(progress_task_id, completed=90, total=100)

        except PermissionError as exc:
            exc_path = getattr(exc, "filename", None)
            # If temp_dir wasn't created (mkdtemp failed) or the error is within
            # the temp tree, this is likely a restricted temp directory issue.
            if temp_dir is None or (exc_path and str(exc_path).startswith(str(temp_dir))):
                raise RuntimeError(
                    "Access denied in temporary directory"
                    + (f" '{temp_dir}'" if temp_dir else "")
                    + ". Corporate security may restrict this path. "
                    "Fix: apm config set temp-dir <WRITABLE_PATH>"
                ) from None
            raise
        except OSError as exc:
            if getattr(exc, "errno", None) == 13 or getattr(exc, "winerror", None) == 5:
                exc_path = getattr(exc, "filename", None)
                if temp_dir is None or (exc_path and str(exc_path).startswith(str(temp_dir))):
                    raise RuntimeError(
                        "Access denied in temporary directory"
                        + (f" '{temp_dir}'" if temp_dir else "")
                        + ". Corporate security may restrict this path. "
                        "Fix: apm config set temp-dir <WRITABLE_PATH>"
                    ) from None
            raise
        finally:
            if temp_dir:
                _rmtree(temp_dir)

        # Validate the extracted package (after temp dir is cleaned up)
        from ._shared import _validate_and_load_package

        validation_result = validate_apm_package(target_path)
        package = _validate_and_load_package(validation_result, target_path, dep_ref)

        # Get the resolved reference for metadata
        resolved_ref = ResolvedReference(
            original_ref=dep_ref.reference or "default",
            ref_name=dep_ref.reference or "default",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit=resolved_commit,
        )

        # For plugins without an explicit version, stamp with the short commit SHA.
        from .package_validator import stamp_plugin_version

        stamp_plugin_version(
            package,
            validation_result.package_type,
            resolved_commit,
            target_path,
        )

        # Update progress - complete
        if progress_obj and progress_task_id is not None:
            progress_obj.update(progress_task_id, completed=100, total=100)

        return PackageInfo(
            package=package,
            install_path=target_path,
            resolved_reference=resolved_ref,
            installed_at=datetime.now().isoformat(),
            dependency_ref=dep_ref,
            package_type=validation_result.package_type,
            carried_licenses=carry_licenses(
                target_path, repository_license=repository_license, package_subpath=subdir_path
            ),
        )

    def _download_subdirectory_from_artifactory(
        self,
        dep_ref: "DependencyReference",
        target_path: Path,
        proxy_info: tuple,
        progress_task_id=None,
        progress_obj=None,
    ) -> PackageInfo:
        """Backward-compat stub -- delegates to ArtifactoryOrchestrator."""
        return self._artifactory.download_subdirectory(
            dep_ref,
            target_path,
            proxy_info,
            progress_task_id=progress_task_id,
            progress_obj=progress_obj,
        )

    def _download_package_from_artifactory(
        self,
        dep_ref: "DependencyReference",
        target_path: Path,
        proxy_info: tuple | None = None,
        progress_task_id=None,
        progress_obj=None,
    ) -> PackageInfo:
        """Backward-compat stub -- delegates to ArtifactoryOrchestrator."""
        return self._artifactory.download_package(
            dep_ref,
            target_path,
            proxy_info=proxy_info,
            progress_task_id=progress_task_id,
            progress_obj=progress_obj,
        )

    @name_a_lost_admitted_commit
    def download_package(
        self,
        repo_ref: Union[str, "DependencyReference"],
        target_path: Path,
        progress_task_id=None,
        progress_obj=None,
        verbose_callback=None,
    ) -> PackageInfo:
        """Download a GitHub repository and validate it as an APM package.

        For virtual packages (individual files or collections), creates a minimal
        package structure instead of cloning the full repository.

        Args:
            repo_ref: Repository reference -- either a DependencyReference object
                or a string (e.g., "user/repo#branch"). Passing the object
                directly avoids a lossy parse round-trip for generic git hosts.
            target_path: Local path where package should be downloaded
            progress_task_id: Rich Progress task ID for progress updates
            progress_obj: Rich Progress object for progress updates
            verbose_callback: Optional callable for verbose logging (receives str messages)

        Returns:
            PackageInfo: Information about the downloaded package

        Raises:
            ValueError: If the repository reference is invalid
            RuntimeError: If download or validation fails
        """
        # Accept both string and DependencyReference to avoid lossy round-trips
        if isinstance(repo_ref, DependencyReference):
            dep_ref = repo_ref
        else:
            try:
                dep_ref = DependencyReference.parse(repo_ref)
            except ValueError as e:
                raise ValueError(f"Invalid repository reference '{repo_ref}': {e}") from e

        # Handle virtual packages differently
        if dep_ref.is_virtual:
            art_proxy = self._parse_artifactory_base_url()
            if self._is_artifactory_only() and not dep_ref.is_artifactory() and not art_proxy:
                raise RuntimeError(
                    f"PROXY_REGISTRY_ONLY is set but no Artifactory proxy is configured for '{repo_ref}'. "
                    "Set PROXY_REGISTRY_URL or use explicit Artifactory FQDN syntax."
                )
            if dep_ref.is_virtual_file():
                return self.download_virtual_file_package(
                    dep_ref, target_path, progress_task_id, progress_obj
                )
            # SUBDIRECTORY (the only other virtual type after #1094 dropped
            # the `.collection.yml` form): includes Artifactory modes.
            if dep_ref.is_artifactory():
                proxy_info = ArtifactoryRouter.explicit_target(dep_ref)
                return self._download_subdirectory_from_artifactory(
                    dep_ref, target_path, proxy_info, progress_task_id, progress_obj
                )
            if self._is_artifactory_only() and art_proxy:
                return self._download_subdirectory_from_artifactory(
                    dep_ref, target_path, art_proxy, progress_task_id, progress_obj
                )
            return self.download_subdirectory_package(
                dep_ref, target_path, progress_task_id, progress_obj
            )

        # Artifactory download path (Mode 1: explicit FQDN, Mode 2: transparent proxy)
        use_artifactory = dep_ref.is_artifactory()
        art_proxy = None
        if not use_artifactory:
            art_proxy = self._parse_artifactory_base_url()
            if art_proxy and self._should_use_artifactory_proxy(dep_ref):
                use_artifactory = True

        if use_artifactory:
            return self._download_package_from_artifactory(
                dep_ref, target_path, art_proxy, progress_task_id, progress_obj
            )

        # When PROXY_REGISTRY_ONLY is set but no Artifactory proxy matched, block direct git
        if self._is_artifactory_only():
            raise RuntimeError(
                f"PROXY_REGISTRY_ONLY is set but no Artifactory proxy is configured for '{dep_ref}'. "
                "Set PROXY_REGISTRY_URL or use explicit Artifactory FQDN syntax."
            )

        # Regular package download: a declared commit is admitted before resolution can fetch it.
        from ..cache.commit_reachability import admit_and_resolve, admitted_full_commit

        resolved_ref = admit_and_resolve(self, dep_ref)

        # Create target directory if it doesn't exist
        target_path.mkdir(parents=True, exist_ok=True)

        # If directory already exists and has content, remove it
        if target_path.exists() and any(target_path.iterdir()):
            _rmtree(target_path)
            target_path.mkdir(parents=True, exist_ok=True)

        # WS3 (#1116): persistent cross-run cache fast path for whole-repo
        # deps.  When a cached checkout exists for the resolved SHA, copy
        # files directly into target_path and skip the network clone.
        _persistent_cache = self.persistent_git_cache
        if _persistent_cache is not None:
            from ..agent_plugins.errors import AgentPluginError
            from ..bundle.local_bundle import route_agent_plugin_package

            try:
                _cached = self._persistent_cache_checkout(
                    _persistent_cache,
                    dep_ref,
                    dep_ref.to_github_url(),
                    resolved_ref.resolved_commit or resolved_ref.ref_name,
                    locked_sha=resolved_ref.resolved_commit,
                )
                # A shard keeps unresolvable links as text; the clone path
                # below then raises the strict diagnostic (#3457).
                validate_cached_links(_cached, None, self._git_env_dict())
                from ..utils.file_ops import robust_copy_entry

                for item in _cached.iterdir():
                    if item.name == ".git":
                        continue
                    robust_copy_entry(_cached / item.name, target_path / item.name)
                require_verified_copy(target_path, _cached, _cached.parent.name)

                # Validate, then return without cloning.
                route_agent_plugin_package(target_path)
                validation_result = validate_apm_package(target_path)
                if validation_result.is_valid and validation_result.package:
                    package = validation_result.package
                    package.source = dep_ref.to_github_url()
                    package.resolved_commit = resolved_ref.resolved_commit
                    # Single stamping implementation (shared with the clone
                    # paths): also invalidates the from_apm_yml cache entry
                    # after rewriting apm.yml (apm#2619 migration fallout).
                    from .package_validator import stamp_plugin_version

                    stamp_plugin_version(
                        package,
                        validation_result.package_type,
                        resolved_ref.resolved_commit,
                        target_path,
                    )
                    return PackageInfo(
                        package=package,
                        install_path=target_path,
                        resolved_reference=resolved_ref,
                        installed_at=datetime.now().isoformat(),
                        dependency_ref=dep_ref,
                        package_type=validation_result.package_type,
                        carried_licenses=carry_licenses(target_path),
                    )
                # Validation failed against cached copy: fall through to a
                # fresh clone (cache may be stale or repo structure changed).
                if target_path.exists() and any(target_path.iterdir()):
                    _rmtree(target_path)
                    target_path.mkdir(parents=True, exist_ok=True)
            except AgentPluginError:
                if target_path.exists():
                    _rmtree(target_path)
                raise
            except Exception as exc:
                raise_if_tampered(exc)
                # Any cache failure -> fall back to network clone.
                if target_path.exists() and any(target_path.iterdir()):
                    _rmtree(target_path)
                    target_path.mkdir(parents=True, exist_ok=True)

        # Store progress reporter so we can disable it after clone
        progress_reporter = None
        repo_segments = repository_path_segments(dep_ref.repo_url)
        package_display_name = repo_segments[-1] if repo_segments else dep_ref.repo_url

        try:
            progress_reporter = (
                _git_progress_reporter_class()(progress_task_id, progress_obj, package_display_name)
                if progress_task_id and progress_obj
                else None
            )
            if resolved_ref.ref_type == GitReferenceType.COMMIT:
                self._clone_with_fallback(
                    dep_ref.repo_url,
                    target_path,
                    progress_reporter=progress_reporter,
                    dep_ref=dep_ref,
                    verbose_callback=verbose_callback,
                )
                checkout_git_worktree(target_path, resolved_ref.resolved_commit, env=self.git_env)
            elif dep_ref.reference or admitted_full_commit(resolved_ref):
                # A named ref (#5138) or the default branch (#5199): its admitted
                # commit, fetched shallowly by commit
                fetch_commit_worktree(
                    self._execute_transport_plan,
                    dep_ref.repo_url,
                    target_path,
                    dep_ref=dep_ref,
                    sha=resolved_ref.resolved_commit,
                    verbose_callback=verbose_callback,
                )
            else:
                self._clone_with_fallback(
                    dep_ref.repo_url,
                    target_path,
                    progress_reporter=progress_reporter,
                    dep_ref=dep_ref,
                    verbose_callback=verbose_callback,
                    depth=1,
                    branch=resolved_ref.ref_name,
                )

            # Disable progress reporter to prevent late git updates
            if progress_reporter:
                progress_reporter.disabled = True

            # Links become their Git-object content while .git exists (#3457).
            materialize_tracked_symlinks("git", target_path, None, env=self._git_env_dict())
            require_verified_checkout(target_path, resolved_ref.resolved_commit)

            # Remove .git directory to save space and prevent treating as a Git repository
            git_dir = target_path / ".git"
            if git_dir.exists():
                _rmtree(git_dir)

        except (git_command_error(), subprocess.CalledProcessError) as e:
            # Check if this might be a private repository access issue
            if "Authentication failed" in str(e) or "remote: Repository not found" in str(e):
                error_msg = f"Failed to clone repository {dep_ref.repo_url}. "
                host = dep_ref.host or default_host()
                org = dependency_repository_owner(dep_ref)
                error_msg += self.auth_resolver.build_error_context(
                    host,
                    "clone",
                    org=org,
                    port=dep_ref.port,
                    dep_url=dep_ref.repo_url,
                )
                raise RuntimeError(error_msg) from e
            else:
                sanitized_error = self._sanitize_git_error(git_subprocess_error_text(e))
                raise RuntimeError(
                    f"Failed to clone repository {dep_ref.repo_url}: {sanitized_error}"
                ) from e
        except RuntimeError:
            # Re-raise RuntimeError from _clone_with_fallback
            raise

        # Validate the downloaded package
        from ._shared import _validate_and_load_package

        validation_result = validate_apm_package(target_path)
        package = _validate_and_load_package(validation_result, target_path, dep_ref)
        package.resolved_commit = resolved_ref.resolved_commit

        # For plugins without an explicit version, use the short commit SHA so the
        # lock file and conflict detection have a meaningful, stable version string.
        from .package_validator import stamp_plugin_version

        stamp_plugin_version(
            package,
            validation_result.package_type,
            resolved_ref.resolved_commit,
            target_path,
        )

        # Create and return PackageInfo
        return PackageInfo(
            package=package,
            install_path=target_path,
            resolved_reference=resolved_ref,
            installed_at=datetime.now().isoformat(),
            dependency_ref=dep_ref,  # Store for canonical dependency string
            package_type=validation_result.package_type,  # Track if APM, Claude Skill, or Hybrid
            carried_licenses=carry_licenses(target_path),
        )

    def _get_clone_progress_callback(self):
        """Get a progress callback for Git clone operations.

        Returns:
            Callable that can be used as progress callback for GitPython
        """

        def progress_callback(op_code, cur_count, max_count=None, message=""):
            """Progress callback for Git operations."""
            if max_count:
                percentage = int((cur_count / max_count) * 100)
                print(
                    f"\r Cloning: {percentage}% ({cur_count}/{max_count}) {message}",
                    end="",
                    flush=True,
                )
            else:
                print(f"\r Cloning: {message} ({cur_count})", end="", flush=True)

        return progress_callback
