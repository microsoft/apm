"""Serve a policy leaf at a repository reference's remote meaning (#6475).

A bare ``host/owner/repo`` policy reference names a policy repository. A local
file at that path never stands in for it (``apm`` refuses the ambiguous
reference), so a test that needs the remote reading serves the leaf over the
host's contents API through a scripted HTTPS proxy, and the product fetches
and caches it itself.
"""

from __future__ import annotations

import base64
import contextlib
import json
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

from tests.utils.local_scripted_https_proxy import (
    ScriptedHttpsProxy,
    ScriptedRequest,
    ScriptedResponse,
    local_scripted_https_proxy,
)

REMOTE_POLICY_PAT = "remote-policy-leaf-pat"


@contextlib.contextmanager
def remote_policy_leaf(
    source: str,
    leaf: str | Path | Callable[[], str],
    tls_directory: Path,
    env: Mapping[str, str],
    *,
    pat: str = REMOTE_POLICY_PAT,
) -> Iterator[tuple[dict[str, str], ScriptedHttpsProxy]]:
    """Serve *leaf* (text, a file read per request, or a callable) at *source*'s remote.

    Yields the child environment that routes HTTPS through the proxy, and the proxy.
    """
    host, repo_path = source.split("/", 1)
    route = f"/api/v3/repos/{repo_path}/contents/apm-policy.yml"
    if callable(leaf):
        read = leaf
    elif isinstance(leaf, Path):
        read = lambda: leaf.read_text(encoding="utf-8")  # noqa: E731
    else:
        read = lambda: leaf  # noqa: E731

    def contents(request: ScriptedRequest) -> ScriptedResponse:
        if request.path != route:
            return ScriptedResponse(404)
        encoded = base64.b64encode(read().encode("utf-8")).decode("ascii")
        body = json.dumps({"encoding": "base64", "content": encoded}).encode()
        return ScriptedResponse(200, {"Content-Type": "application/json"}, body)

    with local_scripted_https_proxy(tls_directory, {host: contents}) as proxy:
        yield {**proxy.child_environment(env), "ADO_APM_PAT": pat}, proxy
