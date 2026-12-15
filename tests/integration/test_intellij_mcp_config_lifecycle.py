"""Installed-entrypoint lifecycle coverage for JetBrains Copilot MCP config."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from apm_cli.core.remediation import JETBRAINS_MCP_CONFIG_UNUSABLE
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.artifact_snapshot import ArtifactSnapshot
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
]

_SERVER_URL = "https://example.invalid/mcp"
_UPDATED_SERVER_URL = "https://updated.example.invalid/mcp"


def _json_bytes(payload: dict) -> bytes:
    return (json.dumps(payload, indent=2) + "\n").encode("utf-8")


def _server(url: str) -> dict:
    return {
        "type": "http",
        "url": url,
        "tools": ["*"],
        "id": "",
    }


def _intellij_paths(isolated: IsolatedApmEnvironment) -> tuple[Path, Path | None, Path]:
    env = isolated.process_environment
    suffix = Path("github-copilot") / "intellij" / "mcp.json"
    data_path = Path(env["XDG_DATA_HOME"]) / suffix
    if sys.platform == "win32":
        return Path(env["LOCALAPPDATA"]) / suffix, None, data_path
    canonical = Path(env["XDG_CONFIG_HOME"]) / suffix
    if sys.platform == "darwin":
        legacy = isolated.home / "Library" / "Application Support" / suffix
    else:
        legacy = data_path
    return canonical, legacy, data_path


def _assert_changes_stay_in_scenario(
    before: ArtifactSnapshot,
    after: ArtifactSnapshot,
    scenario_name: str,
) -> None:
    difference = before.diff(after)
    changed = difference.added | difference.removed | difference.changed
    prefix = f"{scenario_name}/"
    assert all(path == scenario_name or path.startswith(prefix) for path in changed), changed


def _create_environment(tmp_path: Path, name: str) -> IsolatedApmEnvironment:
    return IsolatedApmEnvironment.create(tmp_path / name, base_env=os.environ)


def _runner(apm_binary_path: Path) -> ApmLifecycleRunner:
    return ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=300)


def _write_mcp_package(
    package: Path,
    *,
    server_name: str = "managed-server",
    server_url: str = _SERVER_URL,
) -> None:
    dump_yaml(
        {
            "name": "agent-config",
            "version": "1.0.0",
            "dependencies": {
                "mcp": [
                    {
                        "name": server_name,
                        "registry": False,
                        "transport": "http",
                        "url": server_url,
                    }
                ]
            },
        },
        package / "apm.yml",
    )


def _write_consumer(project: Path, package_ref: str, name: str) -> None:
    dump_yaml(
        {
            "name": name,
            "version": "1.0.0",
            "dependencies": {"apm": [package_ref]},
        },
        project / "apm.yml",
    )


def test_direct_install_uses_config_state_for_full_lifecycle(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Direct install, repeat, update, reinstall, and audit stay canonical."""
    isolated = _create_environment(tmp_path, "direct")
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "intellij-direct-consumer",
            "version": "1.0.0",
        },
        project / "apm.yml",
    )
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})
    canonical, legacy, data_path = _intellij_paths(isolated)
    outside_before = ArtifactSnapshot.capture(tmp_path)
    install = (
        "install",
        "--mcp",
        "direct-server",
        "--transport",
        "http",
        "--url",
        _SERVER_URL,
        "--target",
        "intellij",
        "--no-policy",
    )
    update = (*install, "--force")
    update = tuple(_UPDATED_SERVER_URL if value == _SERVER_URL else value for value in update)

    results = _runner(apm_binary_path).run_sequence(
        (
            install,
            install,
            update,
            ("install", "--target", "intellij", "--no-policy"),
        ),
        expected_returncodes=(0, 0, 0, 0),
        scenario_id="intellij-direct-lifecycle",
        cwd=project,
        env=environment,
    )

    expected = _json_bytes({"servers": {"direct-server": _server(_UPDATED_SERVER_URL)}})
    assert canonical.read_bytes() == expected
    assert not data_path.exists()
    if legacy is not None:
        assert not legacy.exists()
    assert all("xdg-data" not in result.stdout for result in results)

    if legacy is not None:
        canonical.unlink()
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes(
            _json_bytes(
                {
                    "legacySetting": "keep",
                    "servers": {
                        "direct-server": _server(_UPDATED_SERVER_URL),
                        "legacy-user": {"command": "user-owned"},
                    },
                }
            )
        )
        updated_install = tuple(
            _UPDATED_SERVER_URL if value == _SERVER_URL else value for value in install
        )
        migration_results = _runner(apm_binary_path).run_sequence(
            (updated_install,),
            expected_returncodes=(0,),
            scenario_id="intellij-direct-skipped-migration",
            cwd=project,
            env=environment,
        )
        assert "[+] Migrated 1 IntelliJ MCP server to" in (
            migration_results[0].stdout + migration_results[0].stderr
        )
        assert canonical.read_bytes() == expected
        assert legacy.read_bytes() == _json_bytes(
            {
                "legacySetting": "keep",
                "servers": {"legacy-user": {"command": "user-owned"}},
            }
        )

    _runner(apm_binary_path).run_sequence(
        (("audit", "--ci", "--no-policy", "--no-drift"),),
        expected_returncodes=(0,),
        scenario_id="intellij-direct-audit",
        cwd=project,
        env=environment,
    )
    outside_after = ArtifactSnapshot.capture(tmp_path)
    _assert_changes_stay_in_scenario(outside_before, outside_after, isolated.root.name)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no obsolete JetBrains path")
@pytest.mark.parametrize("copy", ["edited", "unedited"])
@pytest.mark.parametrize("canonical_entry", ["present", "absent"])
def test_an_obsolete_copy_moves_only_when_it_proves_apms_write(
    tmp_path: Path,
    apm_binary_path: Path,
    canonical_entry: str,
    copy: str,
) -> None:
    """#4792: migration moves or deletes an obsolete copy only when it is APM's unchanged write.

    An edited copy stays byte-identical in both files. With the canonical
    entry present it is named once (rc0); without it every command refuses
    before any write (rc1). install, ``--frozen`` and ``audit --ci`` agree.
    """
    isolated = _create_environment(tmp_path, f"obsolete-{canonical_entry}-{copy}")
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml({"name": "intellij-obsolete-copy", "version": "1.0.0"}, project / "apm.yml")
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1", "COLUMNS": "400"})
    canonical, legacy, _data_path = _intellij_paths(isolated)
    assert legacy is not None
    seed = (
        "install",
        "--mcp",
        "direct-server",
        "--transport",
        "http",
        "--url",
        _SERVER_URL,
        "--target",
        "intellij",
        "--no-policy",
    )
    runner = _runner(apm_binary_path)
    runner.run_sequence(
        (seed,),
        expected_returncodes=(0,),
        scenario_id="intellij-obsolete-seed",
        cwd=project,
        env=environment,
    )
    if canonical_entry == "absent":
        canonical.write_bytes(_json_bytes({"servers": {}}))
    canonical_bytes = canonical.read_bytes()
    url = "https://edited.example.invalid/mcp" if copy == "edited" else _SERVER_URL
    obsolete = _json_bytes({"servers": {"direct-server": _server(url)}})
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(obsolete)
    refused = copy == "edited" and canonical_entry == "absent"
    rc = 1 if refused else 0

    results = runner.run_sequence(
        (
            ("install", "--target", "intellij", "--no-policy"),
            ("install", "--frozen", "--target", "intellij", "--no-policy"),
            ("audit", "--ci", "--no-policy"),
        ),
        expected_returncodes=(rc, rc, rc),
        scenario_id=f"intellij-obsolete-{canonical_entry}-{copy}",
        cwd=project,
        env=environment,
    )

    outputs = [result.stdout + result.stderr for result in results]
    assert all(output.isascii() for output in outputs), outputs
    if copy == "edited":
        assert legacy.read_bytes() == obsolete
        assert canonical.read_bytes() == canonical_bytes
        for output in outputs:
            text = " ".join(output.split())
            assert "Migrated" not in output, output
            assert str(legacy) in text and str(canonical) in text, output
            if refused:
                assert "Preserved" in output and "direct-server" in output, output
            else:
                named = [
                    line for line in output.splitlines() if "MCP server 'direct-server'" in line
                ]
                assert len(named) == 1 and "Kept" in named[0], output
                assert "no longer reads this file" in text, output
    else:
        assert "Migrated 1 IntelliJ MCP server" in outputs[0], outputs[0]
        assert json.loads(legacy.read_text(encoding="utf-8")) == {"servers": {}}
        servers = json.loads(canonical.read_text(encoding="utf-8"))["servers"]
        assert servers == {"direct-server": _server(_SERVER_URL)}
        for output in outputs:
            assert "Preserved" not in output and "no longer reads this file" not in output, output


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no obsolete JetBrains path")
@pytest.mark.parametrize("branch", ["delete", "copy-under-another-name"])
@pytest.mark.parametrize("canonical_entry", ["present", "absent"])
def test_every_printed_obsolete_copy_remedy_converges(
    tmp_path: Path,
    apm_binary_path: Path,
    canonical_entry: str,
    branch: str,
) -> None:
    """#4792: each branch of the printed remedy, followed literally, ends rc0 and stays there."""
    isolated = _create_environment(tmp_path, f"remedy-{canonical_entry}-{branch}")
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml({"name": "intellij-obsolete-remedy", "version": "1.0.0"}, project / "apm.yml")
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1", "COLUMNS": "400"})
    canonical, legacy, _data_path = _intellij_paths(isolated)
    assert legacy is not None
    runner = _runner(apm_binary_path)
    runner.run_sequence(
        (
            (
                "install",
                "--mcp",
                "direct-server",
                "--transport",
                "http",
                "--url",
                _SERVER_URL,
                "--target",
                "intellij",
                "--no-policy",
            ),
        ),
        expected_returncodes=(0,),
        scenario_id="intellij-remedy-seed",
        cwd=project,
        env=environment,
    )
    if canonical_entry == "absent":
        canonical.write_bytes(_json_bytes({"servers": {}}))
    edited = _server("https://edited.example.invalid/mcp")
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(_json_bytes({"servers": {"direct-server": edited}}))
    install = ("install", "--target", "intellij", "--no-policy")
    (named,) = runner.run_sequence(
        (install,),
        expected_returncodes=(1 if canonical_entry == "absent" else 0,),
        scenario_id=f"intellij-remedy-{canonical_entry}-named",
        cwd=project,
        env=environment,
    )
    printed = " ".join((named.stdout + named.stderr).split())
    assert f"Delete it from {legacy}" in printed, printed
    assert "under a server name apm.yml does not declare" in printed, printed

    # Follow the printed branch literally.
    if branch == "copy-under-another-name":
        servers = json.loads(canonical.read_text(encoding="utf-8"))["servers"]
        servers["direct-server-mine"] = edited
        canonical.write_bytes(_json_bytes({"servers": servers}))
    legacy.write_bytes(_json_bytes({"servers": {}}))

    results = runner.run_sequence(
        (install, install),
        expected_returncodes=(0, 0),
        scenario_id=f"intellij-remedy-{canonical_entry}-{branch}",
        cwd=project,
        env=environment,
    )
    servers = json.loads(canonical.read_text(encoding="utf-8"))["servers"]
    assert servers["direct-server"] == _server(_SERVER_URL), servers
    if branch == "copy-under-another-name":
        assert servers["direct-server-mine"] == edited, servers
    assert json.loads(legacy.read_text(encoding="utf-8")) == {"servers": {}}
    for result in results:
        output = result.stdout + result.stderr
        assert "Kept MCP server" not in output and "Preserved" not in output, output
        assert output.isascii(), output


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no obsolete JetBrains path")
def test_a_stale_recorded_claim_edited_only_in_the_obsolete_file_is_kept(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """#4792: retiring a recorded claim never touches an edited copy only the obsolete file holds.

    The canonical file is gone, so nothing is removed and nothing is refused:
    the install ships (rc0) and the obsolete bytes are kept.
    """
    isolated = _create_environment(tmp_path, "stale-obsolete-only")
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml({"name": "intellij-stale-obsolete", "version": "1.0.0"}, project / "apm.yml")
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1", "COLUMNS": "400"})
    canonical, legacy, _data_path = _intellij_paths(isolated)
    assert legacy is not None
    runner = _runner(apm_binary_path)
    runner.run_sequence(
        (
            (
                "install",
                "--mcp",
                "direct-server",
                "--transport",
                "http",
                "--url",
                _SERVER_URL,
                "--target",
                "intellij",
                "--no-policy",
            ),
        ),
        expected_returncodes=(0,),
        scenario_id="intellij-stale-obsolete-seed",
        cwd=project,
        env=environment,
    )
    canonical.unlink()
    edited = _json_bytes(
        {"servers": {"direct-server": _server("https://edited.example.invalid/mcp")}}
    )
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(edited)
    manifest = load_yaml(project / "apm.yml")
    manifest.get("dependencies", {}).pop("mcp", None)
    dump_yaml(manifest, project / "apm.yml")

    (result,) = runner.run_sequence(
        (("install", "--target", "intellij", "--no-policy"),),
        expected_returncodes=(0,),
        scenario_id="intellij-stale-obsolete",
        cwd=project,
        env=environment,
    )

    output = result.stdout + result.stderr
    assert legacy.read_bytes() == edited, output
    assert not canonical.exists(), output
    assert "Preserved" not in output and output.isascii(), output


def test_transitive_package_migrates_owned_entries_and_cleans_by_provenance(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Package install migrates, contracts, audits, and uninstalls safely."""
    isolated = _create_environment(tmp_path, "package")
    package = isolated.package_root / "agent-config"
    package.mkdir()
    dump_yaml(
        {
            "name": "agent-config",
            "version": "1.0.0",
            "dependencies": {
                "mcp": [
                    {
                        "name": "managed-server",
                        "registry": False,
                        "transport": "http",
                        "url": _SERVER_URL,
                    }
                ]
            },
        },
        package / "apm.yml",
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    package_ref = "../../packages/agent-config"
    dump_yaml(
        {
            "name": "intellij-package-consumer",
            "version": "1.0.0",
            "dependencies": {"apm": [package_ref]},
        },
        project / "apm.yml",
    )
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})
    canonical, legacy, data_path = _intellij_paths(isolated)
    canonical.parent.mkdir(parents=True)
    canonical_user = {"command": "user-owned"}
    canonical.write_bytes(
        _json_bytes(
            {
                "setting": "keep",
                "servers": {"canonical-user": canonical_user},
            }
        )
    )
    outside_before = ArtifactSnapshot.capture(tmp_path)
    install = (
        "install",
        "--target",
        "intellij",
        "--trust-transitive-mcp",
        "--no-policy",
    )

    _runner(apm_binary_path).run_sequence(
        (install, install),
        expected_returncodes=(0, 0),
        scenario_id="intellij-package-install-repeat",
        cwd=project,
        env=environment,
    )

    expected_config = {
        "setting": "keep",
        "servers": {
            "canonical-user": canonical_user,
            "managed-server": _server(_SERVER_URL),
        },
    }
    assert canonical.read_bytes() == _json_bytes(expected_config)
    assert not data_path.exists()
    if legacy is not None:
        assert not legacy.exists()

    package_data = {
        "name": "agent-config",
        "version": "1.0.0",
        "dependencies": {
            "mcp": [
                {
                    "name": "managed-server",
                    "registry": False,
                    "transport": "http",
                    "url": _UPDATED_SERVER_URL,
                }
            ]
        },
    }
    dump_yaml(package_data, package / "apm.yml")
    update_install = (*install, "--update")
    _runner(apm_binary_path).run_sequence(
        (
            update_install,
            ("audit", "--ci", "--no-policy", "--no-drift"),
        ),
        expected_returncodes=(0, 0),
        scenario_id="intellij-package-update-audit",
        cwd=project,
        env=environment,
    )
    expected_config["servers"]["managed-server"] = _server(_UPDATED_SERVER_URL)
    assert canonical.read_bytes() == _json_bytes(expected_config)

    if legacy is not None:
        canonical.write_bytes(
            _json_bytes(
                {
                    "setting": "keep",
                    "servers": {"canonical-user": canonical_user},
                }
            )
        )
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes(
            _json_bytes(
                {
                    "legacySetting": "keep",
                    "servers": {
                        "managed-server": _server(_UPDATED_SERVER_URL),
                        "legacy-user": {"command": "user-owned"},
                    },
                }
            )
        )

        _runner(apm_binary_path).run_sequence(
            (install,),
            expected_returncodes=(0,),
            scenario_id="intellij-package-migration",
            cwd=project,
            env=environment,
        )

        assert canonical.read_bytes() == _json_bytes(expected_config)
        assert legacy.read_bytes() == _json_bytes(
            {
                "legacySetting": "keep",
                "servers": {"legacy-user": {"command": "user-owned"}},
            }
        )

    _runner(apm_binary_path).run_sequence(
        (
            (
                "install",
                "--target",
                "copilot",
                "--trust-transitive-mcp",
                "--no-policy",
            ),
            install,
            ("uninstall", package_ref),
        ),
        expected_returncodes=(0, 0, 0),
        scenario_id="intellij-package-contraction-uninstall",
        cwd=project,
        env=environment,
    )

    assert canonical.read_bytes() == _json_bytes(
        {
            "setting": "keep",
            "servers": {"canonical-user": canonical_user},
        }
    )
    if legacy is not None:
        assert legacy.read_bytes() == _json_bytes(
            {
                "legacySetting": "keep",
                "servers": {"legacy-user": {"command": "user-owned"}},
            }
        )
    outside_after = ArtifactSnapshot.capture(tmp_path)
    _assert_changes_stay_in_scenario(outside_before, outside_after, isolated.root.name)


def test_malformed_installed_destination_fails_without_rewrite(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """The installed entrypoint fails closed on malformed user config."""
    isolated = _create_environment(tmp_path, "malformed")
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "intellij-malformed-consumer",
            "version": "1.0.0",
        },
        project / "apm.yml",
    )
    canonical, legacy, data_path = _intellij_paths(isolated)
    canonical.parent.mkdir(parents=True)
    original = b"{malformed\n"
    canonical.write_bytes(original)
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})

    result = _runner(apm_binary_path).run(
        (
            "install",
            "--mcp",
            "malformed-server",
            "--transport",
            "http",
            "--url",
            _SERVER_URL,
            "--target",
            "intellij",
            "--no-policy",
        ),
        scenario_id="intellij-malformed-destination",
        cwd=project,
        env=environment,
    )

    assert result.returncode == 1
    assert "MCP configuration failed for selected runtime(s)" in result.stderr + result.stdout
    assert "is malformed JSON" in result.stderr + result.stdout
    advice = JETBRAINS_MCP_CONFIG_UNUSABLE.bind(fix="fix the file").sentence()
    assert advice in " ".join((result.stderr + result.stdout).split())
    assert "MCP server written to apm.yml" not in result.stderr + result.stdout
    assert "Run with --verbose" not in result.stderr + result.stdout
    assert canonical.read_bytes() == original
    assert not data_path.exists()
    if legacy is not None:
        assert not legacy.exists()


def test_uninstall_with_malformed_intellij_config_is_nonzero(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Uninstall refuses before any change on malformed IntelliJ JSON (#5593, #5653)."""
    isolated = _create_environment(tmp_path, "malformed-uninstall")
    package = isolated.package_root / "agent-config"
    package.mkdir()
    dump_yaml(
        {
            "name": "agent-config",
            "version": "1.0.0",
            "dependencies": {
                "mcp": [
                    {
                        "name": "managed-server",
                        "registry": False,
                        "transport": "http",
                        "url": _SERVER_URL,
                    }
                ]
            },
        },
        package / "apm.yml",
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    package_ref = "../../packages/agent-config"
    dump_yaml(
        {
            "name": "intellij-malformed-uninstall",
            "version": "1.0.0",
            "dependencies": {"apm": [package_ref]},
        },
        project / "apm.yml",
    )
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})
    canonical, _legacy, _data_path = _intellij_paths(isolated)
    install = _runner(apm_binary_path).run(
        (
            "install",
            "--target",
            "intellij",
            "--trust-transitive-mcp",
            "--no-policy",
        ),
        scenario_id="intellij-malformed-uninstall-setup",
        cwd=project,
        env=environment,
    )
    assert install.returncode == 0, install.stderr + install.stdout
    installed = canonical.read_bytes()
    original = b"{malformed\n"
    canonical.write_bytes(original)
    manifest, lock = project / "apm.yml", project / "apm.lock.yaml"
    before = (manifest.read_bytes(), lock.read_bytes())

    uninstall = _runner(apm_binary_path).run(
        ("uninstall", package_ref),
        scenario_id="intellij-malformed-uninstall",
        cwd=project,
        env=environment,
    )

    output = " ".join((uninstall.stderr + uninstall.stdout).split())
    assert uninstall.returncode == 1, output
    assert output.count("Uninstall refused before any change.") == 1, output
    assert output.count(f"Refusing to change {canonical}") == 1, output
    assert "it is not valid JSON" in output
    assert (
        output.count(
            f"Fix the named MCP config so APM can read its servers, then run 'apm uninstall {package_ref}'"
        )
        == 1
    ), output
    assert "Uninstall complete" not in output
    assert canonical.read_bytes() == original
    assert (manifest.read_bytes(), lock.read_bytes()) == before

    # The printed remedy: fix the config, rerun the same uninstall.
    canonical.write_bytes(installed)
    retried = _runner(apm_binary_path).run(
        ("uninstall", package_ref),
        scenario_id="intellij-malformed-uninstall-retry",
        cwd=project,
        env=environment,
    )
    assert retried.returncode == 0, retried.stderr + retried.stdout
    assert "managed-server" not in canonical.read_text(encoding="utf-8")


def test_uninstall_does_not_touch_unowned_intellij_jsonc(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Claude-scoped uninstall leaves same-name IntelliJ JSONC untouched."""
    isolated = _create_environment(tmp_path, "scoped-uninstall")
    package = isolated.package_root / "agent-config"
    package.mkdir()
    dump_yaml(
        {
            "name": "agent-config",
            "version": "1.0.0",
            "dependencies": {
                "mcp": [
                    {
                        "name": "managed-server",
                        "registry": False,
                        "transport": "http",
                        "url": _SERVER_URL,
                    }
                ]
            },
        },
        package / "apm.yml",
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    package_ref = "../../packages/agent-config"
    dump_yaml(
        {
            "name": "scoped-uninstall-consumer",
            "version": "1.0.0",
            "dependencies": {"apm": [package_ref]},
        },
        project / "apm.yml",
    )
    canonical, _legacy, _data_path = _intellij_paths(isolated)
    canonical.parent.mkdir(parents=True)
    original = (
        b"{\n"
        b"  // user-owned entry\n"
        b'  "servers": {\n'
        b'    "managed-server": {"type": "http", "url": "https://example.invalid/mcp"}\n'
        b"  }\n"
        b"}\n"
    )
    canonical.write_bytes(original)
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})
    runner = _runner(apm_binary_path)

    install = runner.run(
        (
            "install",
            "--target",
            "claude",
            "--trust-transitive-mcp",
            "--no-policy",
        ),
        scenario_id="scoped-uninstall-setup",
        cwd=project,
        env=environment,
    )
    assert install.returncode == 0, install.stderr + install.stdout

    uninstall = runner.run(
        ("uninstall", package_ref),
        scenario_id="scoped-uninstall",
        cwd=project,
        env=environment,
    )

    assert uninstall.returncode == 0, uninstall.stderr + uninstall.stdout
    assert canonical.read_bytes() == original
    # APM's last entry left the .mcp.json it created: the file goes (#4852).
    assert not (project / ".mcp.json").exists()


def test_uninstall_cleans_owned_intellij_jsonc_without_corrupting_url(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Owned JSONC cleanup preserves an unrelated URL containing slashes."""
    isolated = _create_environment(tmp_path, "owned-jsonc-uninstall")
    package = isolated.package_root / "agent-config"
    package.mkdir()
    _write_mcp_package(package)
    project = isolated.work_root / "consumer"
    project.mkdir()
    package_ref = "../../packages/agent-config"
    _write_consumer(project, package_ref, "owned-jsonc-uninstall-consumer")
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})
    canonical, _legacy, _data_path = _intellij_paths(isolated)
    runner = _runner(apm_binary_path)
    install = runner.run(
        (
            "install",
            "--target",
            "intellij",
            "--trust-transitive-mcp",
            "--no-policy",
        ),
        scenario_id="owned-jsonc-uninstall-setup",
        cwd=project,
        env=environment,
    )
    assert install.returncode == 0, install.stderr + install.stdout
    retained_url = "https://user.example.invalid/mcp"
    canonical.write_text(
        (
            "{\n"
            "  // preserve this user entry\n"
            '  "servers": {\n'
            f'    "managed-server": {json.dumps(_server(_SERVER_URL))},\n'
            f'    "user-server": {json.dumps(_server(retained_url))},\n'
            "  },\n"
            "}\n"
        ),
        encoding="utf-8",
    )

    uninstall = runner.run(
        ("uninstall", package_ref),
        scenario_id="owned-jsonc-uninstall",
        cwd=project,
        env=environment,
    )

    assert uninstall.returncode == 0, uninstall.stderr + uninstall.stdout
    config = json.loads(canonical.read_text(encoding="utf-8"))
    assert set(config["servers"]) == {"user-server"}
    assert config["servers"]["user-server"]["url"] == retained_url


def test_uninstall_continues_after_intellij_cleanup_failure(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """An unreadable IntelliJ config refuses the whole uninstall before any change (#5593).

    Copilot's .mcp.json is not cleaned alone: the refused run changes nothing,
    and the printed remedy (fix the config, rerun) then cleans both runtimes.
    """
    isolated = _create_environment(tmp_path, "continued-uninstall")
    package = isolated.package_root / "agent-config"
    package.mkdir()
    _write_mcp_package(package)
    project = isolated.work_root / "consumer"
    project.mkdir()
    package_ref = "../../packages/agent-config"
    _write_consumer(project, package_ref, "continued-uninstall-consumer")
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})
    canonical, _legacy, _data_path = _intellij_paths(isolated)
    runner = _runner(apm_binary_path)
    install = runner.run(
        (
            "install",
            "--target",
            "intellij,copilot",
            "--trust-transitive-mcp",
            "--no-policy",
        ),
        scenario_id="continued-uninstall-setup",
        cwd=project,
        env=environment,
    )
    assert install.returncode == 0, install.stderr + install.stdout
    copilot_path = project / ".mcp.json"
    assert "managed-server" in json.loads(copilot_path.read_text(encoding="utf-8"))["mcpServers"]
    installed = canonical.read_bytes()
    canonical.write_bytes(b"{malformed\n")
    copilot_before = copilot_path.read_bytes()

    uninstall = runner.run(
        ("uninstall", package_ref),
        scenario_id="continued-uninstall",
        cwd=project,
        env=environment,
    )

    output = " ".join((uninstall.stderr + uninstall.stdout).split())
    assert uninstall.returncode == 1, output
    assert output.count("Uninstall refused before any change.") == 1, output
    assert copilot_path.read_bytes() == copilot_before
    assert canonical.read_bytes() == b"{malformed\n"

    canonical.write_bytes(installed)
    retried = runner.run(
        ("uninstall", package_ref),
        scenario_id="continued-uninstall-retry",
        cwd=project,
        env=environment,
    )
    assert retried.returncode == 0, retried.stderr + retried.stdout
    # APM's last entry left the .mcp.json it created: the file goes (#4852).
    assert not copilot_path.exists()
    assert "managed-server" not in canonical.read_text(encoding="utf-8")


def test_uninstall_preserves_legacy_ownership_for_surviving_server(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """Sequential legacy uninstalls retain ownership until each server is removed."""
    isolated = _create_environment(tmp_path, "legacy-sequential-uninstall")
    first_package = isolated.package_root / "first-config"
    second_package = isolated.package_root / "second-config"
    first_package.mkdir()
    second_package.mkdir()
    _write_mcp_package(first_package, server_name="first-server")
    _write_mcp_package(
        second_package,
        server_name="second-server",
        server_url=_UPDATED_SERVER_URL,
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    first_ref = "../../packages/first-config"
    second_ref = "../../packages/second-config"
    dump_yaml(
        {
            "name": "legacy-sequential-uninstall-consumer",
            "version": "1.0.0",
            "dependencies": {"apm": [first_ref, second_ref]},
        },
        project / "apm.yml",
    )
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})
    runner = _runner(apm_binary_path)
    install = runner.run(
        (
            "install",
            "--target",
            "intellij",
            "--trust-transitive-mcp",
            "--no-policy",
        ),
        scenario_id="legacy-sequential-uninstall-setup",
        cwd=project,
        env=environment,
    )
    assert install.returncode == 0, install.stderr + install.stdout
    lock_path = project / "apm.lock.yaml"
    legacy_lock = load_yaml(lock_path)
    legacy_lock.pop("mcp_target_servers")
    dump_yaml(legacy_lock, lock_path)

    first_uninstall = runner.run(
        ("uninstall", first_ref),
        scenario_id="legacy-sequential-uninstall-first",
        cwd=project,
        env=environment,
    )

    assert first_uninstall.returncode == 0, first_uninstall.stderr + first_uninstall.stdout
    canonical, _legacy, _data_path = _intellij_paths(isolated)
    first_config = json.loads(canonical.read_text(encoding="utf-8"))["servers"]
    assert set(first_config) == {"second-server"}
    contracted_lock = load_yaml(lock_path)
    assert contracted_lock["mcp_target_servers"] == {"intellij": ["second-server"]}

    second_uninstall = runner.run(
        ("uninstall", second_ref),
        scenario_id="legacy-sequential-uninstall-second",
        cwd=project,
        env=environment,
    )

    assert second_uninstall.returncode == 0, second_uninstall.stderr + second_uninstall.stdout
    second_config = json.loads(canonical.read_text(encoding="utf-8"))["servers"]
    assert second_config == {}


def test_uninstall_treats_explicit_empty_ownership_as_noop(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """An explicit empty ownership map never authorizes target cleanup."""
    isolated = _create_environment(tmp_path, "explicit-empty-uninstall")
    package = isolated.package_root / "agent-config"
    package.mkdir()
    _write_mcp_package(package)
    project = isolated.work_root / "consumer"
    project.mkdir()
    package_ref = "../../packages/agent-config"
    _write_consumer(project, package_ref, "explicit-empty-uninstall-consumer")
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})
    runner = _runner(apm_binary_path)
    install = runner.run(
        (
            "install",
            "--target",
            "intellij",
            "--trust-transitive-mcp",
            "--no-policy",
        ),
        scenario_id="explicit-empty-uninstall-setup",
        cwd=project,
        env=environment,
    )
    assert install.returncode == 0, install.stderr + install.stdout
    lock_path = project / "apm.lock.yaml"
    explicit_empty_lock = load_yaml(lock_path)
    explicit_empty_lock["mcp_target_servers"] = {}
    dump_yaml(explicit_empty_lock, lock_path)
    canonical, _legacy, _data_path = _intellij_paths(isolated)
    original = canonical.read_bytes()

    uninstall = runner.run(
        ("uninstall", package_ref),
        scenario_id="explicit-empty-uninstall",
        cwd=project,
        env=environment,
    )

    assert uninstall.returncode == 0, uninstall.stderr + uninstall.stdout
    assert canonical.read_bytes() == original


def test_install_without_mcp_respects_explicit_empty_ownership(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """A zero-MCP install never cleans targets when ownership is explicitly empty."""
    isolated = _create_environment(tmp_path, "explicit-empty-reinstall")
    package = isolated.package_root / "agent-config"
    package.mkdir()
    _write_mcp_package(package)
    project = isolated.work_root / "consumer"
    project.mkdir()
    package_ref = "../../packages/agent-config"
    _write_consumer(project, package_ref, "explicit-empty-reinstall-consumer")
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})
    runner = _runner(apm_binary_path)
    install_args = (
        "install",
        "--target",
        "intellij",
        "--trust-transitive-mcp",
        "--no-policy",
    )
    initial_install = runner.run(
        install_args,
        scenario_id="explicit-empty-reinstall-setup",
        cwd=project,
        env=environment,
    )
    assert initial_install.returncode == 0, initial_install.stderr + initial_install.stdout
    lock_path = project / "apm.lock.yaml"
    explicit_empty_lock = load_yaml(lock_path)
    explicit_empty_lock["mcp_target_servers"] = {}
    dump_yaml(explicit_empty_lock, lock_path)
    dump_yaml(
        {"name": "explicit-empty-reinstall-consumer", "version": "1.0.0"},
        project / "apm.yml",
    )
    canonical, _legacy, _data_path = _intellij_paths(isolated)
    original = canonical.read_bytes()

    reinstall = runner.run(
        install_args,
        scenario_id="explicit-empty-reinstall",
        cwd=project,
        env=environment,
    )

    assert reinstall.returncode == 0, reinstall.stderr + reinstall.stdout
    assert canonical.read_bytes() == original
