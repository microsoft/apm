"""Installed-CLI receipts for OpenAPM lockfile requirements (req-lk-*).

Each test runs the packaged `apm` binary against a hermetic, GitHub-shaped
local origin. In-process lockfile receipts live in
test_lockfile_behavior_reqs.py.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest
import yaml

from tests.integration.conftest import apm_binary_path as apm_binary_path
from tests.utils.hermetic_packaged_sample import (
    DEPENDENCY,
    HermeticPackagedSample,
    create_hermetic_packaged_sample,
)
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("req-lk-015", "req-lk-017", "req-lk-018"),
]

_AGENT = Path(".apm") / "agents" / "fixture-agent.agent.md"
_DEPLOYED_AGENT = ".github/agents/fixture-agent.agent.md"
_VERIFY = {
    "install-frozen": ("install", "--frozen"),
    "audit-ci": ("audit", "--ci"),
}


def _installed(tmp_path: Path, apm_binary_path: Path) -> HermeticPackagedSample:
    sample = create_hermetic_packaged_sample(
        tmp_path, apm_binary_path=apm_binary_path, project_name="consumer"
    )
    result = sample.run(("install",), scenario_id="lk-baseline-install")
    assert result.returncode == 0, result.stdout + result.stderr
    return sample


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _locked_entry(project: Path) -> dict:
    lock = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    return next(entry for entry in lock["dependencies"] if DEPENDENCY in entry["repo_url"])


def _deployed_bytes(project: Path) -> dict[str, bytes]:
    lock = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    paths = sorted(_locked_entry(project)["deployed_file_hashes"])
    assert paths, lock
    return {path: (project / path).read_bytes() for path in paths}


# --- req-lk-017: deployed file hashes are re-verified --------------------------


@pytest.mark.req("req-lk-017")
@pytest.mark.parametrize("command", sorted(_VERIFY))
def test_tampered_deployed_file_fails_closed_naming_both_hashes(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """Both verifiers recompute the hash, fail, and name the file and both digests."""
    sample = _installed(tmp_path, apm_binary_path)
    project = sample.project.root
    expected = _locked_entry(project)["deployed_file_hashes"][_DEPLOYED_AGENT]
    target = project / _DEPLOYED_AGENT
    target.write_bytes(target.read_bytes() + b"\ntampered\n")
    observed = hashlib.sha256(target.read_bytes()).hexdigest()
    tampered = target.read_bytes()
    lock_before = (project / "apm.lock.yaml").read_bytes()

    result = sample.run(_VERIFY[command], scenario_id=f"lk-017-{command}")

    output = _text(result)
    assert result.returncode == 1, output
    assert _DEPLOYED_AGENT in output
    assert expected.removeprefix("sha256:")[:12] in output
    assert observed[:12] in output
    assert target.read_bytes() == tampered
    assert (project / "apm.lock.yaml").read_bytes() == lock_before


@pytest.mark.req("req-lk-017")
def test_missing_ledger_skill_file_fails_no_drift_naming_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``audit --ci --no-drift`` fails closed naming a missing recorded skill file.

    The ledger records a deployed skill's shipped file that is absent
    from disk; presence is not drift, so skipping the replay must not
    pass it. The output names the path and says it is missing.
    """
    sample = _installed(tmp_path, apm_binary_path)
    project = sample.project.root
    recorded = ".agents/skills/review/references/checklist.md"
    assert not (project / recorded).exists()
    lock_path = project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    lock.setdefault("deployments", []).append(
        {
            "kind": "project-relative",
            "target": "copilot",
            "value": recorded,
            "runtime": None,
            "scope": "project",
            "owners": [DEPENDENCY],
            "active_owner": DEPENDENCY,
            "content_hash": None,
        }
    )
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")

    result = sample.run(
        ("audit", "--ci", "--no-drift", "--format", "json", "--no-fail-fast"),
        scenario_id="lk-017-no-drift-skill",
    )

    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    check = next(c for c in payload["checks"] if c["name"] == "deployed-files-present")
    assert check["passed"] is False, payload
    assert recorded in check["details"], check
    assert recorded in check["message"], check
    assert "missing" in check["message"].lower(), check


# --- req-lk-015: locked package content is recomputed and enforced -----------


@pytest.mark.req("req-lk-015")
@pytest.mark.parametrize("command", sorted(_VERIFY))
def test_cached_copy_contradicting_the_lock_is_named_and_verified_from_source(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """A cached copy that contradicts the lock is named, then verified from the locked source."""
    sample = _installed(tmp_path, apm_binary_path)
    project = sample.project.root
    expected = _locked_entry(project)["content_hash"]
    content = project / "apm_modules" / DEPENDENCY / _AGENT
    content.write_bytes(content.read_bytes() + b"\nedited\n")
    lock_before = (project / "apm.lock.yaml").read_bytes()
    deployed_before = _deployed_bytes(project)

    result = sample.run(_VERIFY[command], scenario_id=f"lk-015-content-{command}")

    output = _text(result)
    assert result.returncode == 0, output
    named = re.search(
        rf"Content hash mismatch for {re.escape(DEPENDENCY)}: "
        rf"expected {re.escape(expected)}, got (sha256:[0-9a-f]{{64}})\.",
        output,
    )
    assert named is not None and named.group(1) != expected, output
    assert (project / "apm.lock.yaml").read_bytes() == lock_before
    assert _deployed_bytes(project) == deployed_before


@pytest.mark.req("req-lk-015")
@pytest.mark.parametrize("command", sorted(_VERIFY))
def test_locked_content_hash_is_recomputed_and_names_both_envelopes(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """Both verifiers recompute the tree at the locked commit and name the entry and both envelopes."""
    sample = _installed(tmp_path, apm_binary_path)
    project = sample.project.root
    lock_path = project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    entry = next(row for row in lock["dependencies"] if DEPENDENCY in row["repo_url"])
    observed = entry["content_hash"]
    expected = "sha256:" + "0" * 64
    entry["content_hash"] = expected
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    lock_before = lock_path.read_bytes()

    result = sample.run(_VERIFY[command], scenario_id=f"lk-015-lock-{command}")

    output = _text(result)
    assert result.returncode == 1, output
    assert (
        f"Content hash mismatch for {DEPENDENCY}: expected {expected}, got {observed}." in output
    ), output
    assert lock_path.read_bytes() == lock_before


# --- req-lk-018: frozen by default under CI ------------------------------------


def _install_with_ci(sample: HermeticPackagedSample, ci: str | None, *args: str):
    env = {key: value for key, value in sample.environment.items() if key != "CI"}
    if ci is not None:
        env["CI"] = ci
    return sample.runner.run(
        ("install", *args), scenario_id="lk-018-ci-default", cwd=sample.project.root, env=env
    )


def _locked_then_drifted(tmp_path: Path, apm_binary_path: Path) -> HermeticPackagedSample:
    """A committed lockfile, then a new local dependency apm.yml declares but the lock lacks."""
    sample = _installed(tmp_path, apm_binary_path)
    packages = LocalPackageFactory(sample.project.root.parent)
    extra = packages.create("extra", targets=("copilot",))
    packages.add_instruction(
        extra, "extra", "---\napplyTo: '**'\ndescription: Extra\n---\n# Extra\n"
    )
    manifest_path = sample.project.root / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"].append({"path": "../extra"})
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return sample


@pytest.mark.req("req-lk-018")
@pytest.mark.parametrize("ci", ["true", "1", "TRUE"])
def test_install_under_ci_with_lockfile_defaults_to_frozen(
    tmp_path: Path, apm_binary_path: Path, ci: str
) -> None:
    sample = _locked_then_drifted(tmp_path, apm_binary_path)
    lock_path = sample.project.root / "apm.lock.yaml"
    lock_before = lock_path.read_bytes()

    result = _install_with_ci(sample, ci)

    output = _text(result)
    assert result.returncode == 1, output
    assert "installing as --frozen" in output
    assert "--no-frozen" in output
    assert lock_path.read_bytes() == lock_before
    assert b"extra" not in lock_before


@pytest.mark.req("req-lk-018")
@pytest.mark.parametrize(
    ("ci", "args"),
    [
        pytest.param(None, (), id="unset"),
        pytest.param("", (), id="empty"),
        pytest.param("0", (), id="zero"),
        pytest.param("FALSE", (), id="false"),
        pytest.param("true", ("--no-frozen",), id="explicit-no-frozen"),
    ],
)
def test_install_with_lockfile_without_truthy_ci_or_with_no_frozen_resolves(
    tmp_path: Path, apm_binary_path: Path, ci: str | None, args: tuple[str, ...]
) -> None:
    sample = _locked_then_drifted(tmp_path, apm_binary_path)

    result = _install_with_ci(sample, ci, *args)

    output = _text(result)
    assert result.returncode == 0, output
    assert "installing as --frozen" not in output
    assert "extra" in (sample.project.root / "apm.lock.yaml").read_text(encoding="utf-8")


@pytest.mark.req("req-lk-018")
def test_install_under_ci_without_lockfile_resolves_and_writes_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    sample = create_hermetic_packaged_sample(
        tmp_path, apm_binary_path=apm_binary_path, project_name="consumer"
    )

    result = _install_with_ci(sample, "true")

    output = _text(result)
    assert result.returncode == 0, output
    assert "installing as --frozen" not in output
    assert (sample.project.root / "apm.lock.yaml").is_file()


# --- req-lk-014: top-level vendor keys survive a rewrite ------------------------


@pytest.mark.req("req-lk-014")
def test_install_rewrite_keeps_top_level_vendor_keys(tmp_path: Path, apm_binary_path: Path) -> None:
    """#4261: an install that rewrites the lockfile keeps its top-level x- keys."""
    sample = _installed(tmp_path, apm_binary_path)
    lock_path = sample.project.root / "apm.lock.yaml"
    lock_path.write_text(
        lock_path.read_text(encoding="utf-8") + "x-acme-build-id: ci-12345\n", encoding="utf-8"
    )
    # A second dependency makes the next install rewrite the lockfile.
    project = sample.project.root
    LocalPackageFactory(project / "packages").create("local-dep", targets=("copilot",))
    manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"].append("./packages/local-dep")
    (project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    result = sample.run(("install",), scenario_id="lk-014-rewrite")
    assert result.returncode == 0, _text(result)
    rewritten = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    assert any("local-dep" in str(dep.get("repo_url")) for dep in rewritten["dependencies"])
    assert rewritten["x-acme-build-id"] == "ci-12345", rewritten

    # Paired probe: both verifiers accept the rewritten lockfile.
    for name, args in sorted(_VERIFY.items()):
        verified = sample.run(args, scenario_id=f"lk-014-{name}")
        assert verified.returncode == 0, _text(verified)
    assert yaml.safe_load(lock_path.read_text(encoding="utf-8"))["x-acme-build-id"] == "ci-12345"
