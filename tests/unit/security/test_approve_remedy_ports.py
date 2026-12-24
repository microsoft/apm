"""approve_blockers judges each key against its own package, port included (5045313896)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.security.approve_remedy import approve_blockers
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
        lock_key=key,
    )


def _ctx():
    grants = {_A: {"hooks": True}, _B: {"hooks": True}}
    return build_exec_trust_context(
        policy=None, project_data={"executables": {"allow": grants}}, include_user=False
    )


@pytest.mark.parametrize(
    ("verified", "expected"),
    [((_A,), {_A: None, _B: "differ"}), ((_B,), {_A: "differ", _B: None})],
    ids=["8443-verified", "9443-verified"],
)
def test_two_keys_differing_only_by_port_get_their_own_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified: tuple, expected: dict
) -> None:
    declarations = [_decl(key, verified=key in verified) for key in (_A, _B)]
    monkeypatch.setattr(
        "apm_cli.commands.approve.scan_installed_executable_packages",
        lambda _manifest: declarations,
    )
    monkeypatch.setattr("apm_cli.security.approve_remedy.unliftable_deny", lambda *_a, **_k: None)

    causes = approve_blockers([_A, _B], None, ctx=_ctx(), manifest=tmp_path / "apm.yml")

    for key, cause in expected.items():
        if cause is None:
            assert causes[key] is None, causes
        else:
            assert cause in (causes[key] or ""), causes


def test_a_port_blind_key_matching_two_packages_names_neither(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declarations = [_decl(key, verified=True) for key in (_A, _B)]
    monkeypatch.setattr(
        "apm_cli.commands.approve.scan_installed_executable_packages",
        lambda _manifest: declarations,
    )

    causes = approve_blockers(["github.com/acme/pkg"], None, ctx=_ctx(), manifest=tmp_path / "x")

    assert "name it with its port" in (causes["github.com/acme/pkg"] or ""), causes
