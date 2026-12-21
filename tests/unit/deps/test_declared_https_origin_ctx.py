"""Unit tests for repository-scoped HTTPS lookup on declared ports (#7386).

Promise: ``_declared_https_origin_ctx`` passes ``path=dep_ref.repo_url`` so
``credential.useHttpPath = true`` helpers return the per-repository account
for explicit ``https://host:PORT/...`` generic Git dependencies, while
helpers without ``useHttpPath`` and non-HTTPS sources keep existing behavior.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.deps.download_strategies import DownloadDelegate
from apm_cli.models.dependency.reference import DependencyReference
from tests.utils.credential_popen import patched_credential_run

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-credential-origin-scope")]


def _make_dep(url: str) -> DependencyReference:
    return DependencyReference.parse(url)


def _credential_fill_handler(captured_stdin: list[str], *, use_http_path: bool):
    def _stub(*args, **kwargs):
        stdin = kwargs.get("input", "")
        captured_stdin.append(stdin)
        fields = dict(line.split("=", 1) for line in stdin.splitlines() if "=" in line)
        host = fields.get("host", "")
        path = fields.get("path", "") if use_http_path else ""
        tokens = {
            ("git.example.test:8443", "org-a/repo-a"): "tok-a",
            ("git.example.test:8443", "org-b/repo-b"): "tok-b",
            ("git.example.test:8443", ""): "tok-host",
        }
        tok = tokens.get((host, path))
        if tok is None:
            return MagicMock(returncode=1, stdout="")
        return MagicMock(
            returncode=0,
            stdout=f"protocol=https\nhost={host}\nusername=x\npassword={tok}\n",
        )

    return _stub


def test_declared_https_origin_ctx_passes_repo_path():
    host = MagicMock()
    host.auth_resolver.resolve.return_value = MagicMock(token="tok-a")
    delegate = DownloadDelegate(host)
    dep = _make_dep("https://git.example.test:8443/org-a/repo-a")

    delegate._declared_https_origin_ctx(dep, "org-a")

    host.auth_resolver.resolve.assert_called_once_with(
        "git.example.test",
        "org-a",
        port=8443,
        host_type=dep.host_type,
        path="org-a/repo-a",
    )


def test_declared_https_origin_ctx_returns_none_for_ssh_or_default_port():
    host = MagicMock()
    delegate = DownloadDelegate(host)

    ssh_dep = _make_dep("ssh://git.example.test:2222/org-a/repo-a")
    default_port_dep = _make_dep("https://git.example.test/org-a/repo-a")

    assert delegate._declared_https_origin_ctx(ssh_dep, "org-a") is None
    assert delegate._declared_https_origin_ctx(default_port_dep, "org-a") is None
    host.auth_resolver.resolve.assert_not_called()


def test_use_http_path_helper_selects_per_repo_account():
    captured_stdin: list[str] = []
    with (
        patch.dict("os.environ", {"GIT_TERMINAL_PROMPT": "0"}, clear=True),
        patched_credential_run(
            side_effect=_credential_fill_handler(captured_stdin, use_http_path=True)
        ),
    ):
        resolver = AuthResolver()
        host = MagicMock()
        host.auth_resolver = resolver
        delegate = DownloadDelegate(host)

        ctx_a = delegate._declared_https_origin_ctx(
            _make_dep("https://git.example.test:8443/org-a/repo-a"), "org-a"
        )
        ctx_b = delegate._declared_https_origin_ctx(
            _make_dep("https://git.example.test:8443/org-b/repo-b"), "org-b"
        )

    assert ctx_a is not None and ctx_a.token == "tok-a"
    assert ctx_b is not None and ctx_b.token == "tok-b"
    assert any(
        "host=git.example.test:8443" in s and "path=org-a/repo-a" in s for s in captured_stdin
    )
    assert any(
        "host=git.example.test:8443" in s and "path=org-b/repo-b" in s for s in captured_stdin
    )


def test_helper_without_use_http_path_keeps_host_token():
    captured_stdin: list[str] = []
    with (
        patch.dict("os.environ", {"GIT_TERMINAL_PROMPT": "0"}, clear=True),
        patched_credential_run(
            side_effect=_credential_fill_handler(captured_stdin, use_http_path=False)
        ),
    ):
        resolver = AuthResolver()
        host = MagicMock()
        host.auth_resolver = resolver
        delegate = DownloadDelegate(host)

        ctx_a = delegate._declared_https_origin_ctx(
            _make_dep("https://git.example.test:8443/org-a/repo-a"), "org-a"
        )

    assert ctx_a is not None and ctx_a.token == "tok-host"


def test_declared_https_origin_ctx_matches_resolve_for_dep_single_fill():
    captured_stdin: list[str] = []
    dep = _make_dep("https://git.example.test:8443/org-a/repo-a")
    with (
        patch.dict("os.environ", {"GIT_TERMINAL_PROMPT": "0"}, clear=True),
        patched_credential_run(
            side_effect=_credential_fill_handler(captured_stdin, use_http_path=True)
        ),
    ):
        resolver = AuthResolver()
        host = MagicMock()
        host.auth_resolver = resolver
        delegate = DownloadDelegate(host)

        clone_ctx = resolver.resolve_for_dep(dep)
        file_ctx = delegate._declared_https_origin_ctx(dep, "org-a")

    assert file_ctx is not None
    assert file_ctx.token == clone_ctx.token == "tok-a"
    assert file_ctx.source == clone_ctx.source
    assert len(captured_stdin) == 1
