"""Git credentials stay on the dependency's own host.

Every HTTP(S) network git process runs with ``http.followRedirects=false``,
also at the remote URL's own scope, with or without a credential; no inherited
``followRedirects`` survives (``git_env._materialize_git_config_snapshot``). A
credential-free request is fenced too (#6024 D1): a listing that followed a
move to another host would vouch for a commit that host serves. When a request
answers with a redirect, git itself reads the target once (the same transport,
proxy, CA and URL handling as the failed command):

- the same origin (scheme, host and port), for example a renamed repository:
  the command is retried once at the new location, in the dependency's own URL
  form, with the same credential (or none);
- any other origin: the command fails naming both hosts; git never contacts
  the other host.

Happy path cost: 0 (no extra request or process). A redirect costs one more
git process (one request) to read the target, plus the retry on the same origin,
and once per process a ``git --version`` check: the target is read only with a
git that redacts credential headers in its trace (2.27 or later); an older git
keeps the original failure.
"""

from __future__ import annotations

import functools
import re
import subprocess
from collections.abc import Callable, Mapping
from typing import TypeVar
from urllib.parse import urljoin, urlsplit, urlunsplit

_REDIRECT_ERROR_RE = re.compile(r"returned error: 30[12378]\b")
_INFO_REFS = "/info/refs"
T = TypeVar("T")


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or {"https": 443, "http": 80}.get(scheme)
    return scheme, (parts.hostname or "").lower(), port


def _host_label(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or "the server"
    return f"{host}:{parts.port}" if parts.port else host


def managed_authorization(env: Mapping[str, str]) -> str | None:
    """The APM-managed ``Authorization`` header a materialized git env carries, if any."""
    try:
        count = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    except ValueError:
        return None
    header = None
    for index in range(max(0, count)):
        key = str(env.get(f"GIT_CONFIG_KEY_{index}", "")).lower()
        value = str(env.get(f"GIT_CONFIG_VALUE_{index}", ""))
        if key.startswith("http.") and key.endswith(".extraheader"):
            if value.strip().lower().startswith("authorization:"):
                header = value
            elif not value.strip():
                header = None
    return header


_TRACE_LINE = re.compile(r"(=>|<=) (Send|Recv) header: (.*)$")
_PROBE_PATTERN = "refs/heads/apm-redirect-probe"


def _trace_move(trace: str) -> tuple[str, str, str, str] | None:
    """``(scheme, host, request path, location)`` of the first redirect in a curl trace."""
    tls = False
    host = path = None
    for line in trace.splitlines():
        if "== Info:" in line and ("SSL connection" in line or "TLS" in line):
            tls = True
        match = _TRACE_LINE.search(line)
        if match is None:
            continue
        text = match.group(3).strip()
        name, _sep, value = text.partition(":")
        if match.group(2) == "Send":
            if text.upper().startswith("GET "):
                path = text.split()[1]
            elif name.lower() == "host" and value.strip():
                host = value.strip()
            elif text.startswith(":path:"):
                path = text[len(":path:") :].strip()
            elif text.startswith(":authority:"):
                host = text[len(":authority:") :].strip()
        elif name.lower() == "location" and value.strip() and host and path:
            return ("https" if tls else "http"), host, path, value.strip()
    return None


_REDACTING_GIT = (2, 27)  # GIT_TRACE_REDACT: credential header values never reach the trace


@functools.lru_cache(maxsize=4)
def _git_redacts_traces(git: str) -> bool:
    """Whether *git* writes redacted header values to a curl trace (git >= 2.27)."""
    from apm_cli.utils.git_env import run_git_text

    try:
        out = run_git_text([git, "--version"], capture_output=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    match = re.search(r"(\d+)\.(\d+)", out or "")
    return bool(match) and (int(match.group(1)), int(match.group(2))) >= _REDACTING_GIT


def _git_redirect_target(
    remote_url: str, env: Mapping[str, str], timeout: float
) -> tuple[str, str] | None:
    """``(contacted URL, absolute target)`` of the move git sees for *remote_url*, else ``None``."""
    import os
    import tempfile
    from pathlib import Path

    from apm_cli.utils.git_env import get_git_executable, run_git_text

    git = get_git_executable()
    if not _git_redacts_traces(git):
        return None
    with tempfile.TemporaryDirectory(prefix="apm-move-") as tmp:
        trace = Path(tmp) / "trace"
        run_git_text(
            [git, "ls-remote", "--heads", remote_url, _PROBE_PATTERN],
            env={
                **env,
                "GIT_TRACE_CURL": str(trace),
                "GIT_TRACE_CURL_NO_DATA": "1",
                "GIT_TRACE_REDACT": "1",
            },
            capture_output=True,
            cwd=str(Path(git).resolve().parent) if os.path.isabs(git) else None,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
        text = trace.read_text(encoding="utf-8", errors="replace") if trace.exists() else ""
    move = _trace_move(text)
    if move is None:
        return None
    scheme, host, path, location = move
    contacted = f"{scheme}://{host}{path}"
    return contacted, urljoin(contacted, location)


def _logical_move(remote_url: str, contacted: str, target: str) -> str | None:
    """*target*'s repository in *remote_url*'s own URL form (scheme, host, path prefix)."""
    logical = urlsplit(remote_url)
    seen = urlsplit(contacted).path
    moved = urlsplit(target).path
    if not (seen.endswith(_INFO_REFS) and moved.endswith(_INFO_REFS)):
        return None
    seen, moved = seen[: -len(_INFO_REFS)], moved[: -len(_INFO_REFS)]
    own = logical.path.rstrip("/")
    common = 0
    while common < min(len(seen), len(own)) and seen[-1 - common] == own[-1 - common]:
        common += 1
    seen_prefix, own_prefix = seen[: len(seen) - common], own[: len(own) - common]
    if not moved.startswith(seen_prefix):
        return None
    return urlunsplit(
        (logical.scheme, logical.netloc, own_prefix + moved[len(seen_prefix) :], "", "")
    )


def _rewritten(url: str, env: Mapping[str, str], timeout: float) -> str | None:
    """*url* after git's ``url.*.insteadOf`` rewrites under *env* (no network)."""
    import os
    from pathlib import Path

    from apm_cli.utils.git_env import get_git_executable, run_git_text

    git = get_git_executable()
    try:
        result = run_git_text(
            [git, "ls-remote", "--get-url", url],
            env=dict(env),
            capture_output=True,
            cwd=str(Path(git).resolve().parent) if os.path.isabs(git) else None,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip().rstrip("/") if result.returncode == 0 else None


def _physical_move(target: str) -> str | None:
    """The repository URL of a same-origin ``info/refs`` *target*, without query."""
    parts = urlsplit(target)
    if not parts.path.endswith(_INFO_REFS):
        return None
    return urlunsplit((parts.scheme, parts.netloc, parts.path[: -len(_INFO_REFS)], "", ""))


class GitCredentialOriginError(RuntimeError):
    """A credentialed git request was moved to another host; it was not followed."""


def _dependency_label(remote_url: str) -> str:
    """``host[:port]/path`` of the dependency's repository URL: no userinfo, query or ``.git``."""
    path = urlsplit(remote_url).path.strip("/").removesuffix(".git")
    return f"{_host_label(remote_url)}/{path}" if path else _host_label(remote_url)


def _refusal(remote_url: str, target: str, *, credentialed: bool) -> str:
    following = "not following with credentials" if credentialed else "not following"
    return (
        f"[x] {_dependency_label(remote_url)}: {_host_label(remote_url)} redirected to "
        f"{_host_label(target)}; {following}. Pin the final URL."
    )


_REFUSAL_RE = re.compile(
    # Never a server-echoed ``remote:`` line: only APM's own refusal is typed.
    r"(?<!remote: )\[x\] \S+: \S+ redirected to \S+; "
    r"not following(?: with credentials)?\. Pin the final URL\."
)


def refusal_in(text: str) -> str | None:
    """The full cross-host refusal line inside *text* (a git error), if any."""
    match = _REFUSAL_RE.search(text)
    return match.group(0) if match else None


def moved_on_credential_origin(
    remote_url: str,
    stderr: object,
    child_env: Callable[[str], Mapping[str, str]],
    *,
    timeout: float = 30,
) -> str | None:
    """The same-origin URL a git request was moved to, else ``None``.

    *stderr* is the failed git command's error text; *child_env(url)* returns
    the materialized git env for *url* (no redirect is followed, credential or
    not; the managed credential only words the refusal).

    Raises:
        GitCredentialOriginError: The move names another origin.
    """
    if not _REDIRECT_ERROR_RE.search(str(stderr or "")):
        return None
    env = child_env(remote_url)
    try:
        move = _git_redirect_target(remote_url, env, timeout)
    except Exception:
        return None
    if move is None:
        return None
    contacted, target = move
    if _origin(target) != _origin(contacted) or urlsplit(target).username is not None:
        credentialed = managed_authorization(env) is not None
        raise GitCredentialOriginError(_refusal(remote_url, target, credentialed=credentialed))
    # The dependency's own URL form when the move maps onto it (git's own URL
    # rewrite takes it to the target); otherwise the same-origin URL git was moved to.
    physical = _physical_move(target)
    logical = _logical_move(remote_url, contacted, target)
    if logical is not None and logical != physical:
        if _rewritten(logical, env, timeout) != (physical or "").rstrip("/"):
            logical = None
    return logical or physical


def run_on_credential_origin(
    run: Callable[[str], subprocess.CompletedProcess[str]],
    remote_url: str,
    child_env: Callable[[str], Mapping[str, str]],
    *,
    timeout: float = 30,
) -> subprocess.CompletedProcess[str]:
    """Run *run(remote_url)*; follow a credentialed move only on the same origin, once."""
    result = run(remote_url)
    if result.returncode == 0:
        return result
    try:
        moved = moved_on_credential_origin(remote_url, result.stderr, child_env, timeout=timeout)
    except GitCredentialOriginError as refused:
        return subprocess.CompletedProcess(result.args, 128, stdout="", stderr=str(refused))
    return result if moved is None else run(moved)


def run_moved_once(
    run: Callable[[str], T],
    remote_url: str,
    child_env: Callable[[str], Mapping[str, str]],
    *,
    timeout: float = 30,
) -> T:
    """Run *run(remote_url)*; once more at the same-origin URL a credentialed move names.

    *run* either raises :class:`subprocess.CalledProcessError` or returns a
    ``CompletedProcess``. A move to another origin raises (or returns) a
    failure carrying the ``[x]`` refusal, so callers keep their error paths.
    """
    from apm_cli.utils.git_env import git_subprocess_error_text

    try:
        result = run(remote_url)
    except subprocess.CalledProcessError as exc:
        failure: subprocess.CalledProcessError | None = exc
        stderr: object = git_subprocess_error_text(exc)
    else:
        if getattr(result, "returncode", 0) == 0:
            return result
        failure, stderr = None, getattr(result, "stderr", "")
    try:
        moved = moved_on_credential_origin(remote_url, stderr, child_env, timeout=timeout)
    except GitCredentialOriginError as refused:
        if failure is not None:
            raise subprocess.CalledProcessError(
                128, failure.cmd, output=failure.output, stderr=str(refused)
            ) from None
        return subprocess.CompletedProcess(result.args, 128, stdout="", stderr=str(refused))
    if moved is None:
        if failure is not None:
            raise failure
        return result
    return run(moved)


def run_origin_moved_once(
    cmd: list[str],
    *,
    remote_url: str,
    env: dict[str, str],
    cwd: str,
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    """Run a git command against ``origin`` (*remote_url*) in *cwd*; once more after a move.

    A credentialed move on the same origin re-points ``origin`` at the new URL
    (``git remote set-url``), rebuilds the worktree's network env and reruns
    *cmd* once. A move to another origin returns a failure carrying the
    ``[x]`` refusal.
    """
    from pathlib import Path

    from apm_cli.utils.git_env import git_network_env, run_git_text

    def _run(url: str) -> subprocess.CompletedProcess[str]:
        run_env = env
        if url != remote_url:
            run_env = git_network_env(url, env, worktree=Path(cwd))
            moved = run_git_text(
                [cmd[0], "remote", "set-url", "origin", url],
                cwd=cwd,
                env=run_env,
                capture_output=True,
                timeout=timeout,
            )
            if moved.returncode != 0:
                return moved
        return run_git_text(cmd, cwd=cwd, env=run_env, capture_output=True, timeout=timeout)

    return run_moved_once(_run, remote_url, lambda _url: env, timeout=timeout)


def git_remote_refs(
    remote_url: str,
    *patterns: str,
    env: dict[str, object] | None = None,
    check: bool = False,
    **kwargs,
) -> subprocess.CompletedProcess[str]:
    """Run ``git ls-remote`` (see ``git_env._git_remote_refs_once``) on the credential's origin."""
    from apm_cli.utils import git_env

    result = run_on_credential_origin(
        lambda url: git_env._git_remote_refs_once(url, *patterns, env=env, **kwargs),
        remote_url,
        lambda url: git_env.git_network_env(url, env),
        timeout=kwargs.get("timeout", 30),
    )
    if check and result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode, result.args, output=result.stdout, stderr=result.stderr
        )
    return result
