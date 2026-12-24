"""Install diagnostics for a repository the host did not serve (#4199, #4174).

One owner for the wording and the runnable next step of "not accessible" and
"not found" failures. Credential sources come from
:meth:`AuthResolver.describe_credential_tried`, which names sources and never
their values.
"""

from __future__ import annotations

import shlex

from apm_cli.core.auth_outcome import (
    classify_auth_outcome,
    reports_repository_not_found,
)
from apm_cli.core.remediation import SSH_KEY_REMEDY
from apm_cli.deps.transport_selection import contact_scheme, is_ado_services
from apm_cli.deps.transport_selection import initial_transport_scheme as _initial_scheme
from apm_cli.install.errors import AuthenticationError, SshProbeConnectionError
from apm_cli.install.validation import _github_repository_over_ssh, _uses_clone_root_probe
from apm_cli.models.dependency.host_virtual import dependency_repository_owner
from apm_cli.utils.git_env import redact_git_diagnostic
from apm_cli.utils.github_host import (
    default_host,
    is_openssh_auth_refusal,
    is_ssh_auth_failure_signal,
    is_ssh_connectivity_failure,
    is_ssh_key_failure_signal,
    is_ssh_repository_not_found,
    ssh_connection_failure,
    ssh_failure_names_cause,
)


def inaccessible_package_reason(
    dep_ref, package: str, auth_resolver, verbose: bool, *, user_scope: bool = False
) -> str:
    """Explain a package the host did not serve: host, credential tried, next step.

    Names credential sources, never their values. Outside verbose mode the
    reason ends with the one command that shows each probe and credential,
    quoted for the shell and in the original scope.
    """
    host = dep_ref.host or default_host()
    tried = (
        auth_resolver.describe_credential_tried(
            host,
            dependency_repository_owner(dep_ref),
            port=dep_ref.port,
            host_type=dep_ref.host_type,
        )
        if auth_resolver is not None
        else "no credential sent"
    )
    reason = f"not accessible or doesn't exist (host: {host}, {tried})"
    if verbose:
        return reason
    scope = "-g " if user_scope else ""
    from ..utils.credential_rendering import (
        UNPRINTED_PACKAGE,
        printable_package,
        shell_words,
        unrecorded_package_step,
    )

    word = shell_words([printable_package(package)], placeholder=UNPRINTED_PACKAGE)
    retry = f"apm install {scope}--verbose {word}"
    step = unrecorded_package_step(retry)
    return f"{reason}. Run '{retry}' to see each probe and credential.{step}"


def probe_failure_reason(
    dep_ref,
    package: str,
    auth_resolver,
    verbose: bool,
    *,
    scope=None,
    protocol_pref=None,
) -> str:
    """Explain why the install probe could not reach ``package``, keeping its scope."""
    from apm_cli.core.scope import is_user_scope

    clone_root_probe = _uses_clone_root_probe(dep_ref, protocol_pref=protocol_pref)
    ado_services = is_ado_services(dep_ref)
    initial_scheme = (
        contact_scheme(dep_ref, protocol_pref)
        if ado_services
        else _initial_scheme(dep_ref, protocol_pref)
    )
    # A virtual subdirectory with an explicit ref exhausts the four-step probe
    # chain; name it instead of the generic "not accessible". A clone-root
    # ``git ls-remote`` probe never ran that chain.
    if (
        dep_ref.is_virtual
        and dep_ref.is_virtual_subdirectory()
        and bool(dep_ref.reference)
        and not clone_root_probe
    ):
        reason = (
            "all probes failed (marker-file, Contents API, git ls-remote, "
            "shallow-fetch) -- verify the path and ref exist and that your "
            "credentials have read access"
        )
        return reason if verbose else reason + " (run with --verbose for the full probe log)"
    ssh_repository = (ado_services and not dep_ref.is_virtual) or _github_repository_over_ssh(
        dep_ref, protocol_pref
    )
    if (clone_root_probe or ssh_repository) and initial_scheme == "ssh":
        reason = "git ls-remote over SSH failed -- verify that your SSH key has read access to the repository"
        return reason if verbose else reason + " (run with --verbose for the git output)"
    return inaccessible_package_reason(
        dep_ref, package, auth_resolver, verbose, user_scope=is_user_scope(scope)
    )


def not_found_next_step(error: BaseException, dep_ref, *, is_direct: bool, scope=None) -> str:
    """Return the next step for a direct dependency whose repository is missing, in its scope."""
    from apm_cli.core.scope import is_user_scope

    if not is_direct or not reports_repository_not_found(error):
        return ""
    from apm_cli.core.remediation import REPOSITORY_NOT_FOUND

    step = REPOSITORY_NOT_FOUND.bind(package=shlex.quote(dep_ref.get_identity()))
    if is_user_scope(scope):
        step = step.with_command(step.command.replace("apm uninstall ", "apm uninstall -g ", 1))
    return f" {step.sentence()}"


def raise_if_managed_auth_failure(
    dep_ref,
    auth_resolver,
    dep_ctx,
    failed_attempt,
    result,
    chain_attempts,
    *,
    is_ado: bool,
    strict: bool = False,
) -> None:
    """Raise ``AuthenticationError`` with transport-appropriate context on auth failures.

    *strict*: the plan was SSH only, so no HTTPS request was made (#7307 B5).
    """
    host = dep_ref.host or "dev.azure.com"
    stderr_text = result.stderr or ""
    if strict and getattr(failed_attempt, "scheme", None) == "ssh":
        # Exit 2: SSH worked but no branch matched, a validation miss as on main.
        if result.returncode == 2 or is_ssh_repository_not_found(stderr_text):
            return
        git_output = f"    git output: {redact_git_diagnostic(stderr_text.strip())}"
        if is_ssh_key_failure_signal(stderr_text, strict=True):
            raise AuthenticationError(
                f"SSH authentication failed for {host}",
                diagnostic_context=(
                    f"    SSH authentication was rejected by {host}.\n"
                    f"    {SSH_KEY_REMEDY}\n{git_output}"
                ),
            )
        # Any other strict SSH failure names its cause: no HTTPS step applies (#7307 B5).
        if ssh_failure_names_cause(host, dep_ref.host_type):
            from apm_cli.deps.host_backends import ssh_attempt_port  # lazy: import budget

            headline = ssh_connection_failure(
                host, stderr_text, ssh_attempt_port(dep_ref, failed_attempt)
            )
            if not is_ado_services(dep_ref) and is_ssh_connectivity_failure(stderr_text):
                # No connection: this package alone is rejected, as before #7448.
                raise SshProbeConnectionError(f"{headline}; this SSH probe made no HTTPS request")
            raise AuthenticationError(
                headline,
                diagnostic_context=f"    This SSH probe made no HTTPS request.\n{git_output}",
            )
    outcome = classify_auth_outcome(
        host_info=auth_resolver.classify_host(
            host,
            port=dep_ref.port,
            host_type=dep_ref.host_type,
        ),
        error=stderr_text,
        credential_presented=bool(dep_ctx and getattr(dep_ctx, "token", None)),
    )
    if outcome.is_auth_failure:
        org = dependency_repository_owner(dep_ref)
        diag = auth_resolver.build_error_context(
            host,
            "validate",
            org=org,
            dep_url=dep_ref.repo_url,
            attempts=chain_attempts if is_ado else None,
        )
        raise AuthenticationError(
            f"Authentication failed for {host}",
            diagnostic_context=diag,
        )


def preflight_reports_ssh_failure(dep_ref, stderr_text: str) -> bool:
    """Whether an ``--update`` preflight SSH failure is reported there, not deferred.

    Azure DevOps Services reports any SSH auth or host-key failure (#7307 B5).
    Every other host reports only a refused key or exhausted authentication
    (``Permission denied (publickey,password)`` included); an unknown or changed
    host key, a refused connection or a timeout is left to the download phase,
    which names its cause (#7454).
    """
    if is_ado_services(dep_ref):
        return is_ssh_auth_failure_signal(stderr_text)
    return is_ssh_key_failure_signal(stderr_text) or is_openssh_auth_refusal(stderr_text)


def preflight_ssh_failure(dep_ref, host: str, host_display: str, stderr_text: str):
    """The error an update preflight raises for an SSH auth failure on every host:
    the one converging key remedy for a key failure, else the one cause headline
    (#7307 B5, #7448)."""
    git_output = f"    git output: {redact_git_diagnostic(stderr_text.strip())}\n\n"
    unchanged = (
        "    No files were modified.\n    apm.yml, apm.lock.yaml, and apm_modules/ are unchanged."
    )
    key_failure = is_ssh_key_failure_signal(stderr_text, strict=True)
    if not key_failure and ssh_failure_names_cause(host, dep_ref.host_type):
        from apm_cli.deps.host_backends import ssh_attempt_port  # lazy: import budget

        return AuthenticationError(
            ssh_connection_failure(host, stderr_text, ssh_attempt_port(dep_ref)),
            # An --update may probe an HTTPS sibling first: the claim is this probe's.
            diagnostic_context=f"    This SSH probe made no HTTPS request.\n\n{git_output}{unchanged}",
        )
    step = (
        f"    {SSH_KEY_REMEDY}\n"
        if key_failure
        else (
            "    Ensure your SSH key is loaded in ssh-agent (ssh-add -l) and that the\n"
            "    public key is authorised on the server.\n"
        )
    )
    return AuthenticationError(
        f"SSH authentication failed for {host}",
        diagnostic_context=(
            f"    SSH authentication was rejected by {host_display}.\n{step}\n{git_output}{unchanged}"
        ),
    )
