"""Tests for SBOM serialization (U5): CycloneDX + SPDX, deterministic output.

Invariants under test (supply-chain critical):
* licenses[] representation table (id / expression / named / omit) is exact.
* CycloneDX OMITS licenses for undeclared deps; SPDX writes literal NOASSERTION.
* declared assertions (UNLICENSED) are NEVER rendered as NOASSERTION.
* output is byte-identical across runs with a pinned timestamp (golden).
* export reads the lockfile ONLY -- never re-hashes or touches the filesystem.
* credentials in recorded URLs never leak into output.
"""

from __future__ import annotations

import json

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.export.sbom import export_sbom

pytestmark = pytest.mark.unit

_TS = "2024-01-01T00:00:00+00:00"


def _lockfile(*deps):
    lf = LockFile()
    for dep in deps:
        lf.add_dependency(dep)
    return lf


def _git(repo, commit, **kw):
    return LockedDependency(repo_url=repo, host_type="github", resolved_commit=commit, **kw)


def _components(doc):
    return doc["components"]


def _by_purl(doc, purl):
    for comp in doc["components"]:
        if comp["purl"] == purl:
            return comp
    raise AssertionError(f"component {purl} not found")


# --------------------------------------------------------------- CycloneDX


def test_cyclonedx_basic_structure():
    lf = _lockfile(_git("github.com/acme/a", "c1", declared_license="MIT"))
    doc = json.loads(export_sbom(lf, "cyclonedx", timestamp=_TS))
    assert doc["bomFormat"] == "CycloneDX"
    assert doc["specVersion"]
    assert len(doc["components"]) == 1


def test_cyclonedx_single_spdx_id_uses_license_id():
    lf = _lockfile(_git("github.com/acme/a", "c1", declared_license="MIT"))
    doc = json.loads(export_sbom(lf, "cyclonedx", timestamp=_TS))
    comp = _by_purl(doc, "pkg:github/acme/a@c1")
    assert comp["licenses"] == [{"license": {"id": "MIT"}}]


def test_cyclonedx_expression_uses_expression_key():
    lf = _lockfile(_git("github.com/acme/a", "c1", declared_license="(MIT OR Apache-2.0)"))
    doc = json.loads(export_sbom(lf, "cyclonedx", timestamp=_TS))
    comp = _by_purl(doc, "pkg:github/acme/a@c1")
    assert comp["licenses"] == [{"expression": "(MIT OR Apache-2.0)"}]


def test_cyclonedx_named_for_unlicensed():
    lf = _lockfile(_git("github.com/acme/a", "c1", declared_license="UNLICENSED"))
    doc = json.loads(export_sbom(lf, "cyclonedx", timestamp=_TS))
    comp = _by_purl(doc, "pkg:github/acme/a@c1")
    assert comp["licenses"] == [{"license": {"name": "UNLICENSED"}}]


def test_cyclonedx_named_for_see_license_in():
    lf = _lockfile(_git("github.com/acme/a", "c1", declared_license="SEE LICENSE IN LICENSE.txt"))
    doc = json.loads(export_sbom(lf, "cyclonedx", timestamp=_TS))
    comp = _by_purl(doc, "pkg:github/acme/a@c1")
    assert comp["licenses"] == [{"license": {"name": "SEE LICENSE IN LICENSE.txt"}}]


def test_cyclonedx_omits_licenses_when_undeclared():
    lf = _lockfile(_git("github.com/acme/a", "c1"))
    doc = json.loads(export_sbom(lf, "cyclonedx", timestamp=_TS))
    comp = _by_purl(doc, "pkg:github/acme/a@c1")
    assert "licenses" not in comp


# --------------------------------------------------------------- SPDX


def test_spdx_basic_structure():
    lf = _lockfile(_git("github.com/acme/a", "c1", declared_license="MIT"))
    doc = json.loads(export_sbom(lf, "spdx", timestamp=_TS))
    assert doc["spdxVersion"].startswith("SPDX-")
    assert doc["packages"]


def test_spdx_license_declared_passthrough():
    lf = _lockfile(_git("github.com/acme/a", "c1", declared_license="MIT"))
    doc = json.loads(export_sbom(lf, "spdx", timestamp=_TS))
    pkg = doc["packages"][0]
    assert pkg["licenseDeclared"] == "MIT"


def test_spdx_noassertion_when_undeclared():
    lf = _lockfile(_git("github.com/acme/a", "c1"))
    doc = json.loads(export_sbom(lf, "spdx", timestamp=_TS))
    pkg = doc["packages"][0]
    assert pkg["licenseDeclared"] == "NOASSERTION"


def test_spdx_unlicensed_is_not_noassertion():
    # CRITICAL mutation-break: a declared assertion must never collapse to the
    # genuinely-unknown NOASSERTION sentinel.
    lf = _lockfile(_git("github.com/acme/a", "c1", declared_license="UNLICENSED"))
    doc = json.loads(export_sbom(lf, "spdx", timestamp=_TS))
    pkg = doc["packages"][0]
    assert pkg["licenseDeclared"] == "UNLICENSED"
    assert pkg["licenseDeclared"] != "NOASSERTION"


# --------------------------------------------------------------- determinism


def test_output_is_byte_identical_across_runs():
    lf = _lockfile(
        _git("github.com/acme/b", "c2", declared_license="MIT"),
        _git("github.com/acme/a", "c1", declared_license="Apache-2.0"),
    )
    first = export_sbom(lf, "cyclonedx", timestamp=_TS)
    second = export_sbom(lf, "cyclonedx", timestamp=_TS)
    assert first == second


def test_components_sorted_by_purl():
    lf = _lockfile(
        _git("github.com/acme/z", "c9", declared_license="MIT"),
        _git("github.com/acme/a", "c1", declared_license="MIT"),
    )
    doc = json.loads(export_sbom(lf, "cyclonedx", timestamp=_TS))
    purls = [c["purl"] for c in doc["components"]]
    assert purls == sorted(purls)


def test_cyclonedx_distinct_forges_emit_unique_bom_refs():
    commit = "deadbeef" * 5
    lf = _lockfile(
        LockedDependency(
            repo_url="gitlab.corp.example/group/tool",
            host="gitlab.corp.example",
            host_type="gitlab",
            resolved_commit=commit,
        ),
        LockedDependency(
            repo_url="gitlab.com/group/tool",
            host="gitlab.com",
            resolved_commit=commit,
        ),
        LockedDependency(
            repo_url="github.com/group/tool",
            host="github.com",
            resolved_commit=commit,
        ),
        LockedDependency(
            repo_url="ghe.corp.example/group/tool",
            host="ghe.corp.example",
            resolved_commit=commit,
        ),
        LockedDependency(
            repo_url="forge1.example/team-a/tool",
            host="forge1.example",
            resolved_commit=commit,
        ),
        LockedDependency(
            repo_url="forge2.example/team-b/tool",
            host="forge2.example",
            resolved_commit=commit,
        ),
    )
    doc = json.loads(export_sbom(lf, "cyclonedx", timestamp=_TS))
    purls = [c["purl"] for c in doc["components"]]
    refs = [c["bom-ref"] for c in doc["components"]]
    assert len(doc["components"]) == 6
    assert len(set(purls)) == 6
    assert len(set(refs)) == 6
    assert f"pkg:gitlab/group/tool@{commit}?repository_url=https:%2F%2Fgitlab.corp.example" in purls
    assert f"pkg:gitlab/group/tool@{commit}" in purls
    assert (
        f"pkg:generic/tool@{commit}?vcs_url=git%2Bhttps:%2F%2Fforge1.example%2Fteam-a%2Ftool"
        in purls
    )


def test_cyclonedx_disambiguates_bom_ref_without_leaking_local_paths():
    from pathlib import Path

    project_root = "/fake/project/root"
    path_a = f"{project_root}/pkg-a/helper"
    path_b = f"{project_root}/pkg-b/helper"
    dep_a = LockedDependency(
        repo_url=path_a,
        source="local",
        local_path=path_a,
        content_hash="sha256:aaa111",
    )
    dep_b = LockedDependency(
        repo_url=path_b,
        source="local",
        local_path=path_b,
        content_hash="sha256:aaa111",
    )
    forward = export_sbom(_lockfile(dep_a, dep_b), "cyclonedx", timestamp=_TS)
    backward = export_sbom(_lockfile(dep_b, dep_a), "cyclonedx", timestamp=_TS)
    assert forward == backward
    doc = json.loads(forward)
    refs = [c["bom-ref"] for c in doc["components"]]
    assert len(doc["components"]) == 2
    assert len(set(refs)) == 2
    home = str(Path.home())
    for ref in refs:
        assert project_root not in ref
        assert home not in ref
        assert path_a not in ref
        assert path_b not in ref
        assert "pkg-a" not in ref
        assert "pkg-b" not in ref


# --------------------------------------------------- reads-lockfile-only


def test_export_does_not_touch_filesystem(monkeypatch):
    # A corrupted/missing on-disk tree must still export the lockfile-recorded
    # hash: export never re-hashes. We prove it by exporting a local dep whose
    # path does not exist and asserting its recorded content_hash surfaces.
    import apm_cli.utils.content_hash as ch

    def _boom(*_a, **_k):
        raise AssertionError("export must not hash files")

    monkeypatch.setattr(ch, "compute_file_hash", _boom, raising=False)

    dep = LockedDependency(
        repo_url="github.com/acme/local",
        source="local",
        local_path="/does/not/exist",
        content_hash="sha256:deadbeef",
    )
    doc = json.loads(export_sbom(_lockfile(dep), "cyclonedx", timestamp=_TS))
    comp = _by_purl(doc, "pkg:generic/local@sha256:deadbeef")
    assert comp is not None


# ------------------------------------------------------- credential scrub


def test_credentials_scrubbed_from_external_references():
    dep = LockedDependency(
        repo_url="registry.example.com/acme/oci-tools",
        source="registry",
        resolved_url="oci://user:secret@registry.example.com/acme/oci-tools@sha256:abc",
        resolved_hash="sha256:abc",
    )
    out = export_sbom(_lockfile(dep), "cyclonedx", timestamp=_TS)
    assert "secret" not in out


# ------------------------------------------------------- timestamp validation


def test_resolve_export_timestamp_valid_iso():
    from apm_cli.commands.lock import _resolve_export_timestamp

    valid_ts = "2024-06-01T00:00:00+00:00"
    assert _resolve_export_timestamp(valid_ts, None) == valid_ts
    assert _resolve_export_timestamp("2024-06-01T00:00:00Z", None) == valid_ts


def test_resolve_export_timestamp_invalid_iso_raises_bad_parameter():
    import click
    import pytest

    from apm_cli.commands.lock import _resolve_export_timestamp

    for invalid in [
        "",
        "   ",
        "not-a-date",
        "99999-99-99",
        "2024-13-45T99:99:99Z",
        "2024-06-01",
        "2024-06-01T12:00:00",
    ]:
        with pytest.raises(click.BadParameter) as exc_info:
            _resolve_export_timestamp(invalid, None)
        assert "Expected timezone-aware ISO 8601 format" in str(exc_info.value)

    with pytest.raises(click.BadParameter, match="Invalid timestamp ''"):
        _resolve_export_timestamp("   ", None)
