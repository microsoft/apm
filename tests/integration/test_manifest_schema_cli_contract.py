"""Real installed-CLI parsing for the corrected explicit manifest identity.

Compile dry-run reads the real manifest without resolving remote packages or
starting MCP servers. This qualifies contract parsing, not install resolution.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.artifact_snapshot import ArtifactSnapshot
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [pytest.mark.e2e, pytest.mark.requires_apm_binary]

_ROOT = Path(__file__).resolve().parents[2]
_CASES = json.loads(
    (_ROOT / "tests/fixtures/spec-conformance/manifest/dependency-schema-cases.json").read_text(
        encoding="utf-8"
    )
)
_SCHEMA_URI = "https://microsoft.github.io/apm/specs/schemas/manifest-v0.1.48.schema.json"


def _project(tmp_path: Path, document: dict[str, Any]) -> tuple[IsolatedApmEnvironment, Path]:
    """Create only local inputs in the canonical credential-free environment."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(document, project / "apm.yml")
    instructions = project / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (instructions / "repro.instructions.md").write_text(
        "---\napplyTo: '**'\ndescription: Contract fixture\n---\n# Repro\nUse clear names.\n",
        encoding="utf-8",
    )
    (isolated.config_root / "config.json").write_text(
        json.dumps({"experimental": {"registries": True}}), encoding="utf-8"
    )
    return isolated, project


@pytest.mark.parametrize("section", ["dependencies", "devDependencies"])
@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_installed_cli_dependency_contract(
    apm_binary_path: Path, tmp_path: Path, section: str, case: dict[str, Any]
) -> None:
    """The installed CLI must accept positives and diagnose the paired negatives."""
    document = {
        "$schema": _SCHEMA_URI,
        "name": "schema-repro",
        "version": "0.0.0",
        "target": "copilot",
        section: {case["kind"]: [case["entry"]]},
    }
    isolated, project = _project(tmp_path, document)
    original = (project / "apm.yml").read_bytes()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=30)
    result = runner.run(
        ("compile", "--dry-run", "--local-only", "--target", "copilot"),
        scenario_id=f"schema-0148-{section}-{case['name']}",
        cwd=project,
        env=isolated.subprocess_env(),
    )
    output = result.stdout + result.stderr
    assert result.returncode == (0 if case["valid"] else 1), output
    if not case["valid"]:
        assert " ".join(case["diagnostic"].split()) in " ".join(output.split())
    assert (project / "apm.yml").read_bytes() == original
    assert not (project / "apm.lock.yaml").exists()
    assert not (project / "apm_modules").exists()


@pytest.mark.parametrize("identity", [None, "0.1", "0.1.41", "0.1.48", "9.9.9"])
def test_installed_cli_contract_identity_boundaries(
    apm_binary_path: Path, tmp_path: Path, identity: str | None
) -> None:
    """Old opt-ins and omission keep working; arbitrary IDs never fall back."""
    document = {"name": "contract-repro", "version": "0.0.0", "target": "copilot"}
    if identity is not None:
        document["$schema"] = (
            f"https://microsoft.github.io/apm/specs/schemas/manifest-v{identity}.schema.json"
        )
    isolated, project = _project(tmp_path, document)
    result = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=30).run(
        ("compile", "--dry-run", "--local-only", "--target", "copilot"),
        scenario_id=f"schema-identity-{identity}",
        cwd=project,
        env=isolated.subprocess_env(),
    )
    output = result.stdout + result.stderr
    assert result.returncode == (1 if identity == "9.9.9" else 0), output
    if identity == "9.9.9":
        assert "Unsupported apm.yml $schema contract" in output


_SCHEMAS = "https://microsoft.github.io/apm/specs/schemas/"
_NEWER_NOTICE = (
    "apm.yml targets OpenAPM 1.1.0, newer than OpenAPM 1.0.0-rc.2, the newest version "
    "this APM reads."
)


def _install(apm_binary_path: Path, tmp_path: Path, document: dict[str, Any], scenario: str):
    """Run ``apm install`` on a local-only project; return result, before and after trees."""
    isolated, project = _project(tmp_path, document)
    before = ArtifactSnapshot.capture(project)
    result = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=60).run(
        ("install",),
        scenario_id=scenario,
        cwd=project,
        env=isolated.subprocess_env(),
    )
    return result, project, before, ArtifactSnapshot.capture(project)


def test_install_reads_a_later_minor_manifest_under_the_known_major(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    """#6625 promise 1: a later 1.x minor installs with one [i] line; unknown fields are kept."""
    document = {
        "$schema": f"{_SCHEMAS}manifest-1.1.0.schema.json",
        "name": "minor-repro",
        "version": "0.0.0",
        "target": "copilot",
        "future_option": {"enabled": True},
    }
    result, project, before, after = _install(
        apm_binary_path, tmp_path, document, "schema-later-minor-install"
    )
    output = " ".join((result.stdout + result.stderr).split())

    assert result.returncode == 0, output
    assert output.count(_NEWER_NOTICE) == 1
    assert "Unknown top-level key" not in output
    assert before.diff(after).changed == frozenset()
    assert "apm.lock.yaml" in before.diff(after).added
    assert "future_option" in (project / "apm.yml").read_text(encoding="utf-8")


def test_install_refuses_an_unsafe_construct_in_a_later_minor_manifest(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    """#6625: the newer-minor path still refuses what the spec marks unsafe (req-rs-013)."""
    document = {
        "$schema": f"{_SCHEMAS}manifest-1.1.0.schema.json",
        "name": "minor-repro",
        "version": "0.0.0",
        "target": "copilot",
        "dependencies": {"apm": [], "conflict_resolution": "nest"},
    }
    result, _project_dir, before, after = _install(
        apm_binary_path, tmp_path, document, "schema-later-minor-unsafe"
    )
    output = " ".join((result.stdout + result.stderr).split())

    assert result.returncode == 1, output
    assert "'dependencies.conflict_resolution: nest'" in output
    assert after == before


@pytest.mark.parametrize("version", ["2.0.0", "2.1.0-rc.1"])
def test_install_refuses_an_unknown_major_before_any_write(
    apm_binary_path: Path, tmp_path: Path, version: str
) -> None:
    """#6625 promise 2: an unknown major fails before any write, naming the supported major."""
    document = {
        "$schema": f"{_SCHEMAS}manifest-{version}.schema.json",
        "name": "major-repro",
        "version": "0.0.0",
        "target": "copilot",
    }
    result, _project_dir, before, after = _install(
        apm_binary_path, tmp_path, document, f"schema-unknown-major-{version}"
    )
    output = " ".join((result.stdout + result.stderr).split())

    assert result.returncode == 1, output
    assert f"It names OpenAPM {version}, major 2; this APM reads OpenAPM major 1" in output
    assert after == before


@pytest.mark.parametrize("identity", [None, "v0.1.48", "1.0.0-rc.1", "1.0.0-rc.2", "0.2.0"])
def test_install_known_identities_and_zero_x_exact_match(
    apm_binary_path: Path, tmp_path: Path, identity: str | None
) -> None:
    """#6625 promises 3 and 4: known identities install quietly; 0.x matches only exactly."""
    document = {"name": "identity-repro", "version": "0.0.0", "target": "copilot"}
    if identity is not None:
        document["$schema"] = f"{_SCHEMAS}manifest-{identity}.schema.json"
    result, _project_dir, before, after = _install(
        apm_binary_path, tmp_path, document, f"schema-identity-install-{identity}"
    )
    output = " ".join((result.stdout + result.stderr).split())

    if identity == "0.2.0":
        assert result.returncode == 1, output
        assert "Unsupported apm.yml $schema contract" in output
        assert after == before
        return
    assert result.returncode == 0, output
    assert "newer than OpenAPM" not in output
    assert "apm.lock.yaml" in before.diff(after).added


@pytest.mark.parametrize("identity", ["1.1.0", "v0.1.48"])
def test_install_unknown_nested_registry_field_by_contract(
    apm_binary_path: Path, tmp_path: Path, identity: str
) -> None:
    """#6625: a later minor ignores an unknown nested field; an exact contract still refuses it."""
    document = {
        "$schema": f"{_SCHEMAS}manifest-{identity}.schema.json",
        "name": "nested-repro",
        "version": "0.0.0",
        "target": "copilot",
        "registries": {"corp": {"url": "https://registry.example.invalid", "future_option": True}},
    }
    result, project, before, after = _install(
        apm_binary_path, tmp_path, document, f"schema-nested-unknown-{identity}"
    )
    output = " ".join((result.stdout + result.stderr).split())

    if identity == "v0.1.48":
        assert result.returncode == 1, output
        assert "Registry 'corp' has unknown fields: ['future_option']" in output
        assert after == before
        return
    assert result.returncode == 0, output
    assert output.count(_NEWER_NOTICE) == 1
    assert "unknown fields" not in output
    assert "apm.lock.yaml" in before.diff(after).added
    assert "future_option" in (project / "apm.yml").read_text(encoding="utf-8")


@pytest.mark.parametrize("identity", ["1.1.0", "v0.1.48"])
def test_uninstall_removes_a_later_minor_dependency_with_an_unknown_field(
    apm_binary_path: Path, tmp_path: Path, identity: str
) -> None:
    """#6625 review: uninstall reads declarations under the manifest's contract, as install did."""
    document = {
        "$schema": f"{_SCHEMAS}manifest-{identity}.schema.json",
        "name": "uninstall-repro",
        "version": "0.0.0",
        "target": "copilot",
        "dependencies": {"apm": [{"path": "./pkg", "future_field": 1}]},
    }
    isolated, project = _project(tmp_path, document)
    instructions = project / "pkg" / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    dump_yaml({"name": "pkg", "version": "1.0.0"}, project / "pkg" / "apm.yml")
    (instructions / "pkg.instructions.md").write_text(
        "---\napplyTo: '**'\ndescription: Local package\n---\n# Pkg\n", encoding="utf-8"
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=60)
    env = isolated.subprocess_env()

    installed = runner.run(
        ("install",), scenario_id=f"schema-uninstall-install-{identity}", cwd=project, env=env
    )
    install_output = " ".join((installed.stdout + installed.stderr).split())
    if identity == "v0.1.48":
        assert installed.returncode == 1, install_output
        assert "future_field" in install_output
        return
    assert installed.returncode == 0, install_output
    assert (project / "apm.lock.yaml").is_file()

    removed = runner.run(
        ("uninstall", "./pkg"), scenario_id="schema-uninstall-later-minor", cwd=project, env=env
    )
    output = " ".join((removed.stdout + removed.stderr).split())

    assert removed.returncode == 0, output
    manifest = (project / "apm.yml").read_text(encoding="utf-8")
    assert "future_field" not in manifest
    assert "./pkg" not in manifest
    locked = load_yaml(project / "apm.lock.yaml") or {}
    assert [entry for entry in locked.get("dependencies") or [] if "pkg" in str(entry)] == []
