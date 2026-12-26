"""Each printed approve key is judged against its own package, port included (5045313896)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.security.approve_remedy import approve_blocker, match_declarations
from apm_cli.security.executables import build_exec_trust_context

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.printed_remedy_converges")]

_A = "github.com:8443/acme/pkg"
_B = "github.com:9443/acme/pkg"


def _decl(key: str, *, verified: bool) -> SimpleNamespace:
    return SimpleNamespace(
        package_key=key,
        original_identity=None,
        content_verified=verified,
        native_plugin=False,
        install_path=None,
        depth=1,
        exec_types=("hooks",),
    )


def _ctx():
    grants = {_A: {"hooks": True}, _B: {"hooks": True}}
    return build_exec_trust_context(
        policy=None, project_data={"executables": {"allow": grants}}, include_user=False
    )


@pytest.mark.parametrize("verified", [_A, _B], ids=["8443-verified", "9443-verified"])
def test_two_keys_differing_only_by_port_get_their_own_verdict(verified: str) -> None:
    declarations = [_decl(key, verified=key == verified) for key in (_A, _B)]

    found = match_declarations(declarations, [_A, _B])

    for key in (_A, _B):
        assert found[key].package_key == key, found
        cause = approve_blocker(_ctx(), key, found[key])
        if key == verified:
            assert cause is None, (key, cause)
        else:
            assert "installed files differ" in (cause or ""), (key, cause)


def test_a_port_blind_key_matching_two_packages_names_neither() -> None:
    declarations = [_decl(key, verified=True) for key in (_A, _B)]

    found = match_declarations(declarations, ["github.com/acme/pkg"])

    cause = approve_blocker(_ctx(), "github.com/acme/pkg", found["github.com/acme/pkg"])
    assert "name it with its port" in (cause or ""), cause
