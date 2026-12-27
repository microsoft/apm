"""Installed-CLI cells for the four CLI wording/stream lines (#6986).

Each cell runs the shipped ``apm`` command through ``ApmLifecycleRunner``
and shows the new text on its expected stream, the old text absent, and
the exit code and files on disk main produces. Case 4 also runs the
printed remedy and observes it doing what it says.
"""

from __future__ import annotations

import json
import os
import subprocess
import tomllib
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I9", "P-OWN-user-facing-output-diagnostics"),
]

_SCHEMA = (
    "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"
)
_REMEDY = (
    "Remove the replaced dependency's replace entry from apm.yml, or keep the "
    "package that declares it, then run 'apm install' to rebuild the lockfile, "
    "then run 'apm prune'."
)


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"


def _assert_ascii(result: CommandResult) -> None:
    assert result.stdout.isascii(), _evidence(result)
    assert result.stderr.isascii(), _evidence(result)


def _runner(apm_binary_path: Path) -> ApmLifecycleRunner:
    return ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)


def _project(tmp_path: Path, name: str) -> tuple[IsolatedApmEnvironment, Path, dict[str, str]]:
    isolated = IsolatedApmEnvironment.create(tmp_path / name, base_env=dict(os.environ))
    env = {**isolated.subprocess_env(), "COLUMNS": "400"}
    root = isolated.work_root / "app"
    root.mkdir(parents=True)
    return isolated, root, env


def test_usage_refusal_reads_refused_on_stderr(tmp_path: Path, apm_binary_path: Path) -> None:
    """Case 1: ``apm install -g`` with ``targets: []`` refuses, exit 2 (#6986)."""
    isolated, root, env = _project(tmp_path, "refusal")
    manifest = isolated.config_root / "apm.yml"
    manifest.write_text("name: app\nversion: 1.0.0\ntargets: []\n", encoding="utf-8")
    before = manifest.read_bytes()

    result = _runner(apm_binary_path).run(
        ("install", "-g"), cwd=root, env=env, scenario_id="6986-refusal"
    )

    assert result.returncode == 2, _evidence(result)
    _assert_ascii(result)
    assert "Install refused after" in result.stderr, _evidence(result)
    assert "Install interrupted" not in result.stdout + result.stderr, _evidence(result)
    assert "Install refused" not in result.stdout, _evidence(result)
    # Files on disk equal main's: the manifest is untouched, no lockfile.
    assert manifest.read_bytes() == before
    assert not (isolated.config_root / "apm.lock.yaml").exists()


@pytest.mark.parametrize(
    ("target", "signal_dir", "config_rel", "display", "old_label", "config_format"),
    [
        ("cursor", ".cursor", ".cursor/mcp.json", ".cursor/mcp.json", "Cursor MCP config", "json"),
        (
            "codex",
            ".codex",
            ".codex/config.toml",
            ".codex/config.toml",
            "Codex CLI config",
            "toml",
        ),
        ("claude", ".claude", ".mcp.json", ".mcp.json", "Claude MCP config", "json"),
        # Hermes config lives under the isolated home, so display is ~/...
        (
            "hermes",
            None,
            ".hermes/config.yaml",
            "~/.hermes/config.yaml",
            "Hermes config.yaml",
            "yaml",
        ),
    ],
)
def test_mcp_cleanup_names_the_config_file(
    tmp_path: Path,
    apm_binary_path: Path,
    target: str,
    signal_dir: str | None,
    config_rel: str,
    display: str,
    old_label: str,
    config_format: str,
) -> None:
    """Case 2: stale MCP cleanup names the config file, not the label (#6986)."""
    isolated, root, env = _project(tmp_path, f"mcp-cleanup-{target}")
    if signal_dir is not None:
        (root / signal_dir).mkdir()
    config_path = (isolated.home if target == "hermes" else root) / config_rel
    dump_yaml({"name": "app", "version": "1.0.0", "targets": [target]}, root / "apm.yml")
    runner = _runner(apm_binary_path)
    added = runner.run(
        ("install", "--no-policy", "--mcp", "fetch", "--", "echo", "ready"),
        cwd=root,
        env=env,
        scenario_id=f"6986-mcp-add-{target}",
    )
    assert added.returncode == 0, _evidence(added)
    _assert_ascii(added)
    assert _server_names(config_path, config_format) == {"fetch"}

    dump_yaml({"name": "app", "version": "1.0.0", "targets": [target]}, root / "apm.yml")
    manifest_before = (root / "apm.yml").read_bytes()
    result = runner.run(
        ("install", "--no-policy"), cwd=root, env=env, scenario_id=f"6986-mcp-cleanup-{target}"
    )

    assert result.returncode == 0, _evidence(result)
    _assert_ascii(result)
    assert f"Removed stale MCP server 'fetch' from {display}" in result.stdout, _evidence(result)
    assert old_label not in result.stdout + result.stderr, _evidence(result)
    # Files on disk equal main's: the server is gone, the manifest untouched.
    if config_path.exists():
        assert _server_names(config_path, config_format) == set()
    assert (root / "apm.yml").read_bytes() == manifest_before


def _server_names(config_path: Path, config_format: str) -> set[str]:
    if config_format == "json":
        config = json.loads(config_path.read_text(encoding="utf-8"))
        return set(config.get("mcpServers") or {})
    if config_format == "toml":
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
        return set(config.get("mcp_servers") or {})
    config = load_yaml(config_path)
    return set((config or {}).get("mcp_servers") or {})


def test_one_harness_deploys_to_it(tmp_path: Path, apm_binary_path: Path) -> None:
    """Case 3: one harness saved for the clone reads ``deploys to it`` (#6986)."""
    _isolated, root, env = _project(tmp_path, "targets")
    subprocess.run(["git", "init", "--quiet", str(root)], check=True, env=env)
    manifest = root / "apm.yml"
    manifest.write_text("name: app\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8")
    before = manifest.read_bytes()

    result = _runner(apm_binary_path).run(
        ("targets", "add", "cursor", "--local"),
        cwd=root,
        env=env,
        scenario_id="6986-targets-one",
    )

    assert result.returncode == 0, _evidence(result)
    _assert_ascii(result)
    assert "the next install deploys to it" in result.stdout, _evidence(result)
    assert "deploys to them" not in result.stdout + result.stderr, _evidence(result)
    # Files on disk equal main's: a personal choice never touches apm.yml.
    assert manifest.read_bytes() == before


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _skill_package(root: Path, name: str, deps: tuple[str, ...] = ()) -> None:
    manifest = f"name: {name}\nversion: 1.0.0\n"
    if deps:
        manifest += "dependencies:\n  apm:\n" + "".join(f"    - {dep}\n" for dep in deps)
    _write(root / "apm.yml", manifest)
    _write(
        root / f".apm/skills/{name}-skill/SKILL.md",
        f"---\nname: {name}-skill\ndescription: Skill of {name}\n---\n# {name}\n",
    )


def _replace_manifest(world: ReplayWorld, deps: list[str]) -> None:
    dump_yaml(
        {
            "$schema": _SCHEMA,
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude", "copilot"],
            "dependencies": {"apm": deps},
            "replace": [
                {"for": {"git": "https://github.com/test/r"}, "with": {"path": "./vendor/r"}}
            ],
        },
        world.project / "apm.yml",
    )


def test_frozen_error_detail_and_tip_on_stderr(tmp_path: Path, apm_binary_path: Path) -> None:
    """Error lead: its reasons and its tip sit on stderr with it (#6986).

    Editing a deployed file makes ``apm install --frozen`` refuse over a
    hash mismatch. The reason lines are ``error_detail`` lines and the
    closing tip belongs to the same error, so both go to stderr and
    neither appears on stdout. The refusal changes no file.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    world.publish("r", _skill_package)
    (world.project / ".claude").mkdir()
    (world.project / ".github").mkdir()
    _replace_manifest(world, ["./vendor/d"])
    vendor = world.project / "vendor"
    _skill_package(vendor / "r", "r")
    _skill_package(vendor / "d", "d", ("test/r",))
    world.apm("install")
    deployed = sorted(world.project.glob(".claude/skills/*/SKILL.md"))
    assert deployed, "install deployed no skill to edit"
    deployed[0].write_text("Edited by hand.\n", encoding="utf-8")
    before = ArtifactSnapshot.capture(world.project)

    result = world.apm("install", "--frozen", expect=None)

    assert result.returncode == 1, _evidence(result)
    _assert_ascii(result)
    assert "do not match the hashes" in result.stderr, _evidence(result)
    assert "expected sha256:" in result.stderr, _evidence(result)
    assert "expected sha256:" not in result.stdout, _evidence(result)
    assert "Tip: nothing was deployed." in " ".join(result.stderr.split()), _evidence(result)
    assert "Tip: nothing was deployed." not in " ".join(result.stdout.split()), _evidence(result)
    assert_unchanged(before, ArtifactSnapshot.capture(world.project))


def test_error_remedy_on_stderr_and_remedy_runs(tmp_path: Path, apm_binary_path: Path) -> None:
    """Case 4: prune's remedy sits on stderr with its error, and works (#6986).

    Dropping the only parent of a replaced package makes ``apm prune``
    refuse; the remedy line is an ``error_detail`` line, so it belongs on
    stderr. Running the printed remedy (drop the replace entry, install,
    prune) then finishes the cleanup it promises.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    world.publish("r", _skill_package)
    vendor = world.project / "vendor"
    _skill_package(vendor / "r", "r")
    _skill_package(vendor / "d", "d", ("test/r",))
    (world.project / ".claude").mkdir()
    (world.project / ".github").mkdir()
    _replace_manifest(world, ["./vendor/d"])
    world.apm("install")
    _replace_manifest(world, [])
    before = ArtifactSnapshot.capture(world.project)

    result = world.apm("prune", expect=None)

    assert result.returncode == 1, _evidence(result)
    _assert_ascii(result)
    assert "Cannot prune" in result.stderr, _evidence(result)
    assert _REMEDY in " ".join(result.stderr.split()), _evidence(result)
    assert _REMEDY not in " ".join(result.stdout.split()), _evidence(result)
    # Files on disk equal main's: the refusal changed nothing.
    assert_unchanged(before, ArtifactSnapshot.capture(world.project))

    # Run the printed remedy exactly as printed.
    manifest = load_yaml(world.project / "apm.yml")
    manifest.pop("replace")
    dump_yaml(manifest, world.project / "apm.yml")
    install = world.apm("install", expect=None)
    assert install.returncode == 0, _evidence(install)
    _assert_ascii(install)
    prune = world.apm("prune", expect=None)
    assert prune.returncode == 0, _evidence(prune)
    _assert_ascii(prune)
    assert not (world.project / "apm_modules/_local/d").exists()

    # Convergence: one more remedy run is a no-op, files byte identical.
    converged = ArtifactSnapshot.capture(world.project)
    again_install = world.apm("install", expect=None)
    assert again_install.returncode == 0, _evidence(again_install)
    _assert_ascii(again_install)
    again_prune = world.apm("prune", expect=None)
    assert again_prune.returncode == 0, _evidence(again_prune)
    _assert_ascii(again_prune)
    assert_unchanged(converged, ArtifactSnapshot.capture(world.project))
