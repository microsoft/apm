"""Pipeline rejects an undeployable manifest target before any write."""

from __future__ import annotations

import pytest

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]

# ---------------------------------------------------------------------------
# Helpers shared across tests
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _run_phase: basic contracts
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _preflight_auth_check: github host skipped
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _preflight_auth_check: timeout sentinel continues
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _preflight_auth_check: non-auth failure continues
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _preflight_auth_check: ADO auth failure raises AuthenticationError
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _preflight_auth_check: generic host prunes isolation env keys
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _preflight_auth_check: verbose mode calls logger trace
# ---------------------------------------------------------------------------


# Trace may or may not fire depending on host type; main assertion is no exception.


# ---------------------------------------------------------------------------
# _preflight_auth_check: deduplication via seen set
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# run_install_pipeline: early returns
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# run_install_pipeline: exception re-raise contracts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("token", ["intellij", "copilot-app"])
def test_pipeline_rejects_undeployable_manifest_target_before_any_write(
    token: str, tmp_path, monkeypatch
) -> None:
    """Direct pipeline callers get the CLI promise: exit 2 before writing anything."""
    from apm_cli.install.pipeline import run_install_pipeline
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.utils.yaml_io import dump_yaml

    manifest = tmp_path / "apm.yml"
    dump_yaml({"name": "p", "version": "1.0.0", "target": token}, manifest)
    pkg = APMPackage.from_apm_yml(manifest)
    monkeypatch.chdir(tmp_path)
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))

    with pytest.raises(SystemExit) as excinfo:
        run_install_pipeline(pkg)

    assert excinfo.value.code == 2
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == before


@pytest.mark.parametrize("second_spelling", ["./vendor/a/", "./vendor/./a"])
def test_pipeline_rejects_one_local_directory_spelled_twice_before_any_write(
    second_spelling: str, tmp_path, monkeypatch
) -> None:
    """#5455: direct pipeline callers get the CLI refusal, naming both entries, before any write."""
    from apm_cli.install.errors import DirectDependencyError
    from apm_cli.install.pipeline import run_install_pipeline
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.utils.yaml_io import dump_yaml

    package = tmp_path / "vendor" / "a"
    package.mkdir(parents=True)
    (package / "apm.yml").write_text("name: a\nversion: 1.0.0\n", encoding="ascii")
    manifest = tmp_path / "apm.yml"
    dump_yaml(
        {
            "name": "p",
            "version": "1.0.0",
            "targets": ["copilot"],
            "dependencies": {"apm": ["./vendor/a", second_spelling]},
        },
        manifest,
    )
    pkg = APMPackage.from_apm_yml(manifest)
    monkeypatch.chdir(tmp_path)
    before = {
        p.relative_to(tmp_path).as_posix(): p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file()
    }

    with pytest.raises(DirectDependencyError) as excinfo:
        run_install_pipeline(pkg)

    assert str(excinfo.value) == (
        "apm.yml declares the same local dependency directory twice: "
        f"'./vendor/a' and '{second_spelling}'. Remove the duplicate entry and re-run."
    )
    after = {
        p.relative_to(tmp_path).as_posix(): p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file()
    }
    assert after == before
