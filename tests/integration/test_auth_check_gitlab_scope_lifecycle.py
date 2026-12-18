"""`apm auth gitlab.com --check` on the shipped command with a repository-scoped token (#6757).

PROMISE: a GitLab token whose scopes do not reach ``GET /user`` (HTTP 403
``insufficient_granular_scope``) is kept: exit 0 and one kept line; a 401 is
still rejected with a non-zero exit (source: src/apm_cli/commands/auth.py
check_token).
CELL: OP=auth-check HOST=gitlab.com NET=localhost-stub
The shipped ``apm`` command runs with a startup hook that routes only
``https://gitlab.com/api/v4`` to a localhost HTTP stub; the request, the
verdict, the stream and the exit code are the real ones.
"""

from __future__ import annotations

import http.server
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.utils.apm_launcher import apm_command, preloaded_env
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-auth.non_interactive_never_prompts"),
]

_ROUTE = """\
import os

import requests

_STUB = os.environ["APM_TEST_GITLAB_API_STUB"]
_real_request = requests.Session.request


def _routed(self, method, url, *args, **kwargs):
    if isinstance(url, str) and url.startswith("https://gitlab.com/api/v4"):
        url = _STUB + url[len("https://gitlab.com/api/v4") :]
    return _real_request(self, method, url, *args, **kwargs)


requests.Session.request = _routed
"""
_KEPT = (
    "[!] gitlab.com: could not validate the credential from GITLAB_APM_PAT (HTTP 403 "
    "-- the token cannot read /user; repository access is not checked). Keeping it."
)


@contextmanager
def _gitlab_api(status: int, body: str) -> Iterator[tuple[str, int, list[str]]]:
    """A localhost GitLab API answering every request with *status* and *body*."""
    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            payload = body.encode("ascii")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        yield f"http://127.0.0.1:{port}/api/v4", port, seen
    finally:
        server.shutdown()
        server.server_close()


def _check(tmp_path: Path, status: int, body: str):
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    with _gitlab_api(status, body) as (stub, port, seen):
        env = {
            **isolated.subprocess_env(),
            "APM_TEST_LOOPBACK_PORTS": str(port),  # the guard admits this stub only
            "GITLAB_APM_PAT": "glpat-repositoryscopedtoken01",
            "APM_NON_INTERACTIVE": "1",
            "APM_TEST_GITLAB_API_STUB": stub,
        }
        result = ApmLifecycleRunner(apm_command(instrumented=True), timeout_seconds=60).run(
            ("auth", "gitlab.com", "--check"),
            cwd=isolated.work_root,
            env=preloaded_env(env, _ROUTE, tmp_path / "preload"),
        )
    assert seen == ["/api/v4/user"], (seen, result.stdout, result.stderr)
    return result


def test_a_repository_scoped_gitlab_token_is_kept_by_the_shipped_command(tmp_path: Path) -> None:
    result = _check(tmp_path, 403, '{"error":"insufficient_granular_scope"}')

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    kept = [line for line in output.splitlines() if line.startswith("[!]")]
    assert kept == [_KEPT], output
    assert "rejected" not in output


def test_an_unauthorized_gitlab_token_is_rejected_by_the_shipped_command(tmp_path: Path) -> None:
    result = _check(tmp_path, 401, '{"message":"401 Unauthorized"}')

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "rejected (HTTP 401)" in output, output
