"""Installed-CLI contract: ``apm install --dry-run`` refuses the lockfile ``apm install`` refuses (#6224).

A non-frozen dry run previews an existing manifest. It reads ``apm.lock.yaml``
with the loader the real install uses before it prints any plan. When that
loader refuses the lockfile (YAML that does not parse, an unsupported
``lockfile_version``), the dry run names the same cause and remedy as the real
install, prints no plan and no completed or incomplete summary, writes nothing
and exits 1. A valid lockfile, or none, keeps the preview and exit 0. The
git conflict-marker dry-run contract (warn, exit 0) is pinned in
``test_install_conflicted_lockfile_e2e.py`` and is unchanged.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "req-lk-004",
        "P-INV-I5",
        "P-INV-I7",
        "P-INV-I8",
        "P-LAW-transaction.failed_command_preserves_state",
    ),
]

_MALFORMED = "lockfile_version: [\n  :: {{\n"
_CAUSES = {
    "malformed-yaml": "Invalid lockfile YAML",
    "unsupported-version": "lockfile version '99'",
}
_PLAN_LINES = ("Dry run mode", "Dry run completed", "Dry run incomplete", "would configure")
_ARGS = ("install", "--no-frozen")


def _lsp_manifest(root: Path, name: str) -> None:
    server = {
        "name": f"{name}-server",
        "command": "true",
        "args": ["--stdio"],
        "extensionToLanguage": {f".{name}": name},
    }
    manifest = {"name": name, "version": "1.0.0", "targets": ["copilot"]}
    dump_yaml({**manifest, "dependencies": {"lsp": [server]}}, root / "apm.yml")


def _local_apm_manifest(root: Path, name: str) -> None:
    package = root / "pkgs" / "local-a"
    (package / ".apm" / "instructions").mkdir(parents=True)
    dump_yaml({"name": "local-a", "version": "1.0.0"}, package / "apm.yml")
    (package / ".apm" / "instructions" / "a.instructions.md").write_text(
        "---\napplyTo: '**'\n---\nLocal A.\n", encoding="utf-8"
    )
    manifest = {"name": name, "version": "1.0.0", "targets": ["copilot"]}
    dump_yaml({**manifest, "dependencies": {"apm": ["./pkgs/local-a"]}}, root / "apm.yml")


_MANIFESTS = {"lsp-only": _lsp_manifest, "local-apm": _local_apm_manifest}


def _world(
    tmp_path: Path, binary: Path
) -> tuple[IsolatedApmEnvironment, dict[str, str], ApmLifecycleRunner]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    # Wide output keeps each diagnostic on one line.
    env = {**isolated.subprocess_env(), "COLUMNS": "400"}
    return isolated, env, ApmLifecycleRunner((str(binary),), timeout_seconds=180)


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in sorted(root.rglob("*"))
    }


def _verdict(output: str) -> list[str]:
    """The cause and remedy lines: every ``[x]`` line but the timing, and the next step."""
    lines = [line.strip() for line in output.splitlines()]
    return [
        line
        for line in lines
        if (line.startswith("[x]") and "failed after" not in line)
        or "then run 'apm install" in line
    ]


def _refuse(lock: Path, kind: str) -> None:
    if kind == "malformed-yaml":
        lock.write_text(_MALFORMED, encoding="utf-8")
    else:
        lock.write_bytes(
            b"\n".join(
                b"lockfile_version: '99'" if line.startswith(b"lockfile_version:") else line
                for line in lock.read_bytes().split(b"\n")
            )
        )


@pytest.mark.parametrize("kind", ["malformed-yaml", "unsupported-version"])
@pytest.mark.parametrize("manifest", sorted(_MANIFESTS))
def test_dry_run_refuses_the_lockfile_the_install_refuses(
    tmp_path: Path, apm_binary_path: Path, manifest: str, kind: str
) -> None:
    isolated, env, runner = _world(tmp_path, apm_binary_path)
    project = isolated.work_root / "consumer"
    project.mkdir(parents=True)
    _MANIFESTS[manifest](project, "consumer")
    seeded = runner.run(_ARGS, cwd=project, env=env)
    assert seeded.returncode == 0, seeded.stdout + seeded.stderr
    _refuse(project / "apm.lock.yaml", kind)
    before = _tree(project)

    dry = runner.run((*_ARGS, "--dry-run"), cwd=project, env=env)
    dry_output = dry.stdout + dry.stderr
    assert dry.returncode == 1, dry_output
    assert _tree(project) == before
    assert not [line for line in dry_output.splitlines() if any(p in line for p in _PLAN_LINES)]
    real = runner.run(_ARGS, cwd=project, env=env)
    real_output = real.stdout + real.stderr

    assert real.returncode == 1, real_output
    assert _tree(project) == before
    expected = _verdict(real_output)
    assert any(_CAUSES[kind] in line for line in expected), real_output
    assert _verdict(dry_output) == expected, dry_output
    assert dry_output.isascii()


def test_dry_run_names_the_user_lockfile_it_refuses(tmp_path: Path, apm_binary_path: Path) -> None:
    isolated, env, runner = _world(tmp_path, apm_binary_path)
    project = isolated.work_root / "consumer"
    project.mkdir(parents=True)
    _lsp_manifest(project, "consumer")
    _lsp_manifest(isolated.config_root, "user")
    assert runner.run(_ARGS, cwd=project, env=env).returncode == 0
    assert runner.run((*_ARGS, "-g"), cwd=project, env=env).returncode == 0
    user_lock = isolated.config_root / "apm.lock.yaml"
    _refuse(user_lock, "malformed-yaml")
    before = (_tree(project), _tree(isolated.config_root))

    dry = runner.run((*_ARGS, "-g", "--dry-run"), cwd=project, env=env)
    dry_output = dry.stdout + dry.stderr
    assert dry.returncode == 1, dry_output
    assert (_tree(project), _tree(isolated.config_root)) == before
    assert not [line for line in dry_output.splitlines() if any(p in line for p in _PLAN_LINES)]
    real = runner.run((*_ARGS, "-g"), cwd=project, env=env)
    real_output = real.stdout + real.stderr

    assert real.returncode == 1, real_output
    expected = _verdict(real_output)
    assert any(_CAUSES["malformed-yaml"] in line for line in expected), real_output
    assert "then run 'apm install -g'" in " ".join(expected), real_output
    assert _verdict(dry_output) == expected, dry_output
    # The project lockfile stays valid: the user lockfile is the one refused.
    assert runner.run((*_ARGS, "--dry-run"), cwd=project, env=env).returncode == 0


# The arguments before and after ``--dry-run``: a direct MCP command follows ``--``.
_ADDS = {
    "positional-package": (("install", "--no-frozen", "./pkgs/local-a"), ()),
    "direct-mcp": (
        ("install", "--no-frozen", "--mcp", "direct-srv", "--target", "copilot"),
        ("--", "echo", "hi"),
    ),
}


@pytest.mark.parametrize("add", sorted(_ADDS))
def test_dry_run_that_adds_refuses_the_lockfile_the_install_refuses(
    tmp_path: Path, apm_binary_path: Path, add: str
) -> None:
    isolated, env, runner = _world(tmp_path, apm_binary_path)
    project = isolated.work_root / "consumer"
    project.mkdir(parents=True)
    _local_apm_manifest(project, "consumer")
    _lsp_manifest(project, "consumer")  # the package stays on disk, undeclared
    assert runner.run(_ARGS, cwd=project, env=env).returncode == 0
    _refuse(project / "apm.lock.yaml", "malformed-yaml")
    before = _tree(project)
    head, tail = _ADDS[add]

    dry = runner.run((*head, "--dry-run", *tail), cwd=project, env=env)
    dry_output = dry.stdout + dry.stderr
    assert dry.returncode == 1, dry_output
    assert _tree(project) == before
    assert not [line for line in dry_output.splitlines() if any(p in line for p in _PLAN_LINES)]
    real = runner.run((*head, *tail), cwd=project, env=env)
    real_output = real.stdout + real.stderr

    assert real.returncode == 1, real_output
    assert (project / "apm.yml").read_bytes() == before["apm.yml"]
    assert (project / "apm.lock.yaml").read_bytes() == before["apm.lock.yaml"]
    expected = _verdict(real_output)
    assert any(_CAUSES["malformed-yaml"] in line for line in expected), real_output
    assert _verdict(dry_output) == expected, dry_output


@pytest.mark.parametrize("lockfile", ["valid", "absent"])
@pytest.mark.parametrize("manifest", sorted(_MANIFESTS))
def test_dry_run_keeps_its_preview_for_a_lockfile_it_can_read(
    tmp_path: Path, apm_binary_path: Path, manifest: str, lockfile: str
) -> None:
    isolated, env, runner = _world(tmp_path, apm_binary_path)
    project = isolated.work_root / "consumer"
    project.mkdir(parents=True)
    _MANIFESTS[manifest](project, "consumer")
    if lockfile == "valid":
        assert runner.run(_ARGS, cwd=project, env=env).returncode == 0
    before = _tree(project)

    dry = runner.run((*_ARGS, "--dry-run"), cwd=project, env=env)

    output = dry.stdout + dry.stderr
    assert dry.returncode == 0, output
    assert "Dry run completed" in output, output
    assert not [line for line in output.splitlines() if line.startswith("[x]")]
    assert _tree(project) == before
