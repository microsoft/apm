"""#6299 guards T5 and T6 through APM's own readers and writers.

T5: documents a later OpenAPM 1.x writer produced load, and APM's writers keep
the fields APM does not know, the ``x-`` extensions and the lockfile version.
T6: each deprecated target form OpenAPM 1.0.0 names (Section 9.5) still parses
and warns. The bare-hex and catalog-horizon checks are pure, in
``test_version_guards.py``.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from apm_cli.core.target_detection import resolve_manifest_target_decision
from apm_cli.deps.lockfile import LockFile
from apm_cli.models.apm_package import APMPackage, clear_apm_yml_cache
from apm_cli.models.manifest_io import load_manifest_roundtrip
from apm_cli.models.manifest_targets import reset_manifest_deprecation_warnings
from tests.spec_conformance._manifest import FIXTURE_ROOT

pytestmark = [pytest.mark.component, pytest.mark.promise("P-SPEC-release-file-set-immutable")]

FORWARD = FIXTURE_ROOT / "forward-compat"
UNKNOWN_MANIFEST = ("future_top_level: true", "x-acme-build: ci-1", "future_field: 1")
UNKNOWN_LOCK = ("future_top_level: kept", "x-acme-build-id: ci-12345", "future_field: kept")


@pytest.fixture(autouse=True)
def _fresh_reads() -> None:
    clear_apm_yml_cache()
    reset_manifest_deprecation_warnings()


def test_a_later_minor_manifest_loads_and_its_rewrite_keeps_unknown_fields(tmp_path: Path) -> None:
    from apm_cli.commands.uninstall.manifest_commit import write_manifest

    manifest = tmp_path / "apm.yml"
    shutil.copy(FORWARD / "manifest-later-minor.yml", manifest)

    assert len(APMPackage.from_apm_yml(manifest).get_apm_dependencies()) == 1
    data = load_manifest_roundtrip(manifest)
    data["dependencies"]["apm"].append("acme/other")
    write_manifest(manifest, data)
    clear_apm_yml_cache()

    text = manifest.read_text(encoding="utf-8")
    assert len(APMPackage.from_apm_yml(manifest).get_apm_dependencies()) == 2
    assert "manifest-1.9.0.schema.json" in text
    assert [needle for needle in UNKNOWN_MANIFEST if needle not in text] == []


def test_a_later_minor_lockfile_rewrite_keeps_unknown_fields_and_its_version(
    tmp_path: Path,
) -> None:
    lock_path = tmp_path / "apm.lock.yaml"
    shutil.copy(FORWARD / "lockfile-later-minor.yml", lock_path)

    lock = LockFile.read(lock_path)
    assert lock is not None
    next(iter(lock.dependencies.values())).resolved_ref = "v1.2.1"
    lock.write(lock_path)

    text = lock_path.read_text(encoding="utf-8")
    assert "lockfile_version: '2'" in text
    assert "resolved_ref: v1.2.1" in text
    assert [needle for needle in UNKNOWN_LOCK if needle not in text] == []


@pytest.mark.parametrize(
    ("body", "selection", "warning"),
    [
        ("target: copilot\n", "copilot", "uses the deprecated 'target:' key"),
        ("targets: [vscode]\n", ["copilot"], "`vscode` is deprecated"),
    ],
    ids=["singular-target", "vscode-alias"],
)
def test_a_deprecated_target_form_still_parses_and_warns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    body: str,
    selection: object,
    warning: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    manifest = tmp_path / "apm.yml"
    manifest.write_text(f"name: probe\nversion: 1.0.0\n{body}", encoding="ascii")

    decision = resolve_manifest_target_decision(
        tmp_path, manifest_path=manifest, explicit_target=None, create_config=False
    )

    assert decision.value == selection
    assert warning in capsys.readouterr().err
