"""Installed-CLI output contract: error lines go to stderr and are never hard-wrapped.

Promise (console owner, ``src/apm_cli/utils/console.py``): a ``[x]`` error line
is diagnostics, so it is written to stderr while stdout keeps the command's
progress output; and output that is piped or captured (not a TTY) is never
hard-wrapped, so a command, path or sentence stays on one copy-pasteable line.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-user-facing-output-diagnostics"),
]

_LONG_NAME = "a-deliberately-long-local-package-directory-name-that-exceeds-eighty-columns"


@dataclass(frozen=True)
class _Run:
    returncode: int
    stdout: str
    stderr: str


def _project(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "environment", base_env=dict(os.environ))
    environment = isolated.subprocess_env(overrides={"COLUMNS": "80"})
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml({"name": "consumer", "version": "1.0.0"}, project / "apm.yml")
    return project, environment


def _apm(binary: Path, project: Path, environment: dict[str, str], *args: str) -> _Run:
    result = subprocess.run(
        (str(binary), *args),
        cwd=project,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return _Run(result.returncode, result.stdout, result.stderr)


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(("install", "./missing"), id="install-missing-local-path"),
        pytest.param(("uninstall", "nothere"), id="uninstall-unknown-package"),
        pytest.param(("lifecycle", "trust"), id="lifecycle-trust-without-lifecycle-block"),
    ],
)
def test_error_lines_go_to_stderr(
    apm_binary_path: Path, tmp_path: Path, argv: tuple[str, ...]
) -> None:
    project, environment = _project(tmp_path)

    run = _apm(apm_binary_path, project, environment, *argv)

    assert run.returncode == 1, run.stdout + run.stderr
    assert "[x]" not in run.stdout, f"error lines leaked to stdout:\n{run.stdout}"
    assert "[x]" in run.stderr, f"stderr carries no error line:\n{run.stderr}"
    assert run.stdout.isascii() and run.stderr.isascii()


def test_piped_output_is_not_hard_wrapped(apm_binary_path: Path, tmp_path: Path) -> None:
    project, environment = _project(tmp_path)
    missing = f"./{_LONG_NAME}"

    run = _apm(apm_binary_path, project, environment, "install", missing)

    assert run.returncode == 1, run.stdout + run.stderr
    lines = (run.stdout + run.stderr).splitlines()
    head = f"Local package path does not exist: {missing}."
    line = next((item for item in lines if head in item), "")
    # The whole sentence, its long path and its remediation stay on one line.
    assert "Restore the source or correct the dependency path, then" in line, "\n".join(lines)


def test_a_resolution_error_prints_once_through_the_installed_cli(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    """#5272: a failed dependency resolution names its cause once; the install summary
    points back at it instead of printing the cause and its remedy again."""
    project, environment = _project(tmp_path)
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["copilot"],
            "dependencies": {
                "apm": [{"name": "missing-plugin", "marketplace": "missing-marketplace"}]
            },
        },
        project / "apm.yml",
    )

    run = _apm(apm_binary_path, project, environment, "install", "--no-policy")

    output = run.stdout + run.stderr
    assert run.returncode == 1, output
    causes = [line for line in output.splitlines() if "missing-marketplace" in line]
    assert len(causes) == 1, output
    assert "Dependency resolution failed (see the error above)." in output, output


def test_a_rejected_install_argv_writes_nothing_and_prints_no_interruption(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    """#6736: an argv the pure checks reject fails with Click's usage error before the
    root redirect or any write, so there is no "Install interrupted" line."""
    project, environment = _project(tmp_path)
    before = (project / "apm.yml").read_bytes()
    argv = ("install", "--root", "new-root", "--mcp", "x", "--url", "http://a")

    run = _apm(apm_binary_path, project, environment, *argv, "--transport", "stdio")

    output = run.stdout + run.stderr
    assert run.returncode == 2, output
    assert "stdio transport doesn't accept --url" in run.stderr, output
    assert "Install interrupted" not in output, output
    assert not (project / "new-root").exists()
    assert sorted(path.name for path in project.iterdir()) == ["apm.yml"]
    assert (project / "apm.yml").read_bytes() == before


def test_view_registry_names_the_apm_yml_refusal_not_a_missing_registry(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    """#6569: `apm view --registry NAME` on a project whose apm.yml cannot be used names
    that refusal (here the YAML error's location), as install does, and never reports
    the registry as not configured or quotes a value from the file."""
    project, environment = _project(tmp_path)
    enable = _apm(apm_binary_path, project, environment, "experimental", "enable", "registries")
    assert enable.returncode == 0, enable.stdout + enable.stderr
    (project / "apm.yml").write_text(
        "name: p\nversion: 0.1.0\nenv:\n  API_KEY: [ViewOnlyValue1234\n", encoding="utf-8"
    )

    run = _apm(
        apm_binary_path,
        project,
        environment,
        "view",
        "acme/web-skills",
        "versions",
        "--registry",
        "corp",
    )

    output = run.stdout + run.stderr
    assert run.returncode == 1, output
    assert "Failed to parse apm.yml: invalid YAML at line 4" in output, output
    assert "not configured" not in output, output
    assert "ViewOnlyValue1234" not in output, output


def test_an_address_with_a_slash_before_its_userinfo_at_is_refused_unprinted(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    """#6524: a registry address whose user-info holds an unencoded '/' before its last
    '@' is refused with the percent-encoding hint, and no part of that user-info is
    printed (the shared address formatter)."""
    project, environment = _project(tmp_path)
    enable = _apm(apm_binary_path, project, environment, "experimental", "enable", "registries")
    assert enable.returncode == 0, enable.stdout + enable.stderr
    (project / "apm.yml").write_text(
        "name: p\nversion: 0.1.0\nregistries:\n"
        "  corp:\n    url: https://Tok0q/Ss0q@reg.example/apm\n",
        encoding="utf-8",
    )

    run = _apm(
        apm_binary_path,
        project,
        environment,
        *("view", "acme/web-skills", "versions", "--registry", "corp"),
    )

    output = run.stdout + run.stderr
    assert run.returncode == 1, output
    assert "percent-encode '/', '?' or '#' in the URL's user-info part" in output, output
    for part in ("Tok0q", "Ss0q"):
        assert part not in output, output


@pytest.mark.parametrize(
    "schema_line",
    [
        pytest.param("", id="default"),
        pytest.param(
            "$schema: https://microsoft.github.io/apm/specs/schemas/manifest-v0.1.schema.json\n",
            id="openapm-v0.1",
        ),
    ],
)
def test_a_mistyped_registry_key_is_named_under_either_contract(
    apm_binary_path: Path, tmp_path: Path, schema_line: str
) -> None:
    """#4252: under the default and the OpenAPM v0.1 manifest contract alike, a mistyped
    registries.<name> key is refused naming the key and the registry, and an x- vendor
    key is ignored."""
    project, environment = _project(tmp_path)
    enable = _apm(apm_binary_path, project, environment, "experimental", "enable", "registries")
    assert enable.returncode == 0, enable.stdout + enable.stderr
    (project / "apm.yml").write_text(
        f"{schema_line}name: p\nversion: 0.1.0\nregistries:\n  corp:\n"
        "    url: https://reg.example/apm\n    tokn: x\n    x-acme-note: 1\n",
        encoding="utf-8",
    )

    run = _apm(
        apm_binary_path,
        project,
        environment,
        *("view", "acme/web-skills", "versions", "--registry", "corp"),
    )

    output = " ".join((run.stdout + run.stderr).split())
    assert run.returncode == 1, output
    assert "Registry 'corp' has unknown fields: ['tokn']" in output, output
    assert "x-acme-note" not in output, output
