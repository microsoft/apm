"""An Azure DevOps clone attempt the plan marks anonymous never enters the auth chain.

The transport plan owner (``transport_selection._fence_ssh_port`` through
``host_backends.anonymous_https_transport``) marks every HTTPS attempt of an
anonymous-HTTPS dependency anonymous. The clone honours that mark: no PAT, bearer
or helper answer is presented to the port, and the request goes with the isolated
environment. A default-port Azure DevOps dependency still authenticates.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.core import ssh_origins
from apm_cli.core.auth import AuthResolver
from apm_cli.deps.clone_engine import CloneEngine
from apm_cli.deps.transport_selection import ProtocolPreference, TransportSelector
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-git-transport-selection")]

_PAT = "LifecycleAdoPatForThePortedRow"


@pytest.fixture
def _fresh_ssh_origins():
    saved = set(ssh_origins._ORIGINS)
    ssh_origins._ORIGINS.clear()
    yield ssh_origins
    ssh_origins._ORIGINS.clear()
    ssh_origins._ORIGINS.update(saved)


def _host(url: str) -> MagicMock:
    host = MagicMock()
    host._protocol_pref = ProtocolPreference.NONE
    host._allow_fallback = False
    host._transport_selector = TransportSelector()
    host._resolve_dep_token.return_value = _PAT
    host._resolve_dep_auth_ctx.return_value = SimpleNamespace(auth_scheme="basic")
    host._build_repo_url.return_value = url
    host._sanitize_git_error.side_effect = lambda text: text
    host.has_ado_token = True
    host.git_env = {}
    host.auth_resolver = AuthResolver()
    return host


def _clone(dep: DependencyReference, url: str, tmp_path: Path) -> MagicMock:
    """Clone through the real plan and the real auth chain; the Git action is the I/O
    boundary, so its environment is what the request would carry."""
    action = MagicMock()
    with patch.dict("os.environ", {"ADO_APM_PAT": _PAT}):
        CloneEngine(_host(url)).execute(
            "org/proj/_git/repo", tmp_path / "target", dep_ref=dep, clone_action=action
        )
    return action


@pytest.mark.parametrize("row", ["transport-unknown", "noted-ssh-origin"])
def test_an_ado_attempt_the_plan_marks_anonymous_never_enters_the_auth_chain(
    _fresh_ssh_origins, tmp_path: Path, row: str
) -> None:
    url = "https://dev.azure.com:2222/org/proj/_git/repo"
    dep = DependencyReference.parse(url)
    if row == "transport-unknown":
        # A lock row on an explicit port whose declared scheme was not recovered.
        dep = replace(dep, explicit_scheme=None, transport_unknown=True)
    else:
        _fresh_ssh_origins.note_ssh_origin("dev.azure.com", 2222)

    action = _clone(dep, url, tmp_path)

    action.assert_called_once()
    sent_url, env, _target = action.call_args.args
    assert sent_url == url
    assert _PAT not in repr(env) and "authorization" not in repr(env).lower()
    assert "ADO_APM_PAT" not in env
    assert not any(Path(env["HOME"]).iterdir())  # the isolated, empty home: no netrc


def test_a_default_port_ado_attempt_still_authenticates(_fresh_ssh_origins, tmp_path: Path) -> None:
    url = "https://dev.azure.com/org/proj/_git/repo"

    action = _clone(DependencyReference.parse(url), url, tmp_path)

    action.assert_called_once()
    _sent_url, env, _target = action.call_args.args
    assert "authorization" in repr(env).lower() or _PAT in repr(env)
    assert not (tmp_path / "target").exists()  # the mocked Git action wrote nothing
