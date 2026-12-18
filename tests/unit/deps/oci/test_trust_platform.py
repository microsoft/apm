"""Where `cryptography` cannot be installed, OCI trust fails closed with a distinct outcome (#6989).

`cryptography` publishes no macOS x86_64 wheel since 49.0.0, so APM's dependency
marker leaves it out there (D6 review, condition C1). An oci:// dependency that
needs a signature then stops with `unsupported-platform`, naming the platform,
and never reads as a publisher evidence problem. Nothing else in APM imports
`cryptography`: the verifier modules import it inside functions only.
"""

from __future__ import annotations

import ast
import platform
import sys
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement

from apm_cli.deps.oci.outcomes import OciError, OciOutcome
from apm_cli.deps.oci.trust import TrustRule
from apm_cli.deps.oci.trust_manifest import verify_manifest_evidence
from apm_cli.deps.oci.trust_ocsp import check_ocsp
from apm_cli.deps.oci.trust_oms import verify_oms_payload

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-unsupported-platform")]

REPO = Path(__file__).resolve().parents[4]

OCI_DIR = REPO / "src" / "apm_cli" / "deps" / "oci"


class _NoDiscovery:
    def __getattr__(self, name):
        raise AssertionError(f"discovery must not run without a verifier: {name}")


@pytest.fixture
def intel_mac_without_cryptography(monkeypatch):
    """The wheel is absent: `import cryptography` fails, as on macOS x86_64."""
    monkeypatch.setitem(sys.modules, "cryptography", None)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")


def test_missing_cryptography_on_intel_macos_is_unsupported_platform_not_missing_evidence(
    intel_mac_without_cryptography,
):
    manifest = verify_manifest_evidence(
        _NoDiscovery(),
        "sha256:" + "c" * 64,
        TrustRule("nvcr.io/*", "manifest", keys=("sha256:" + "a" * 64,)),
    )
    oms = verify_oms_payload(
        {"SKILL.md": b"x"},
        b"{}",
        TrustRule("nvcr.io/*", "oms-payload", roots=("sha256:" + "b" * 64,)),
    )
    revocation = check_ocsp(b"", b"", lambda *a: b"")

    for ev in (manifest, oms):
        assert ev.outcome is OciOutcome.UNSUPPORTED_PLATFORM
        assert "darwin x86_64" in ev.detail and "no macOS x86_64 wheel" in ev.detail
        assert "not of the artifact or its publisher" in ev.detail
        with pytest.raises(OciError) as err:
            ev.raise_for_outcome()
        assert err.value.pilot_code is None
    assert revocation.status == "unsupported-platform"


def test_verifier_modules_import_cryptography_only_inside_functions():
    """Static guard; the installed-CLI startup budget proves it at runtime."""
    offenders = []
    for path in sorted(OCI_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            offenders += [
                f"{path.name}: {n}"
                for n in names
                if n.split(".")[0] in ("cryptography", "_cffi_backend")
            ]

    assert offenders == []
    assert (OCI_DIR / "trust.py").read_text(encoding="utf-8").count("from cryptography") >= 1


def test_dependency_marker_excludes_only_intel_macos():
    deps = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "dependencies"
    ]
    req = next(Requirement(d) for d in deps if d.startswith("cryptography"))

    def wanted(system: str, machine: str) -> bool:
        return req.marker.evaluate({"sys_platform": system, "platform_machine": machine})

    assert not wanted("darwin", "x86_64")
    assert all(
        wanted(s, m)
        for s, m in [
            ("darwin", "arm64"),
            ("linux", "x86_64"),
            ("linux", "aarch64"),
            ("win32", "AMD64"),
        ]
    )
    assert req.specifier.contains("51.0.1") and not req.specifier.contains("52.0.0")
    assert not req.specifier.contains("48.0.1")


@pytest.mark.parametrize(
    ("kwargs", "needle"),
    [
        ({"evidence": "signature"}, "evidence must be one of"),
        ({"evidence": "manifest", "keys": ("SHA256:AB",)}, "fingerprints must be"),
        ({"evidence": "manifest"}, "at least one pinned key or root"),
    ],
)
def test_trust_rule_refuses_an_unusable_policy(kwargs, needle):
    with pytest.raises(ValueError, match=needle):
        TrustRule("nvcr.io/*", **kwargs)


def test_trust_rule_scope_and_policy_hash():
    a = TrustRule(
        "nvcr.io/nvidia/skills/*", "manifest", keys=("sha256:" + "a" * 64, "sha256:" + "b" * 64)
    )
    b = TrustRule(
        "nvcr.io/nvidia/skills/*", "manifest", keys=("sha256:" + "b" * 64, "sha256:" + "a" * 64)
    )

    assert a.matches("nvcr.io/nvidia/skills/openfold3-nim")
    assert not a.matches("nvcr.io/other/skills/x")
    assert a.policy_hash == b.policy_hash
    assert (
        a.policy_hash
        != TrustRule("nvcr.io/*", "manifest", keys=("sha256:" + "a" * 64,)).policy_hash
    )
