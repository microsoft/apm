"""A deny of a name that is a subdirectory package and a bundle path names that package.

PROMISE: P-INV-I4 -- a deny reaches what the user named; when a name has two
meanings the refusal prints one command per meaning, and each runs as printed
(P-INV-I7). Source: docs/src/content/docs/enterprise/control-executables.mdx.
CELL: OP=deny SRC=git(subdirectory),local-bundle(argv path) SCOPE=project LOCK=written
OWNER: src/apm_cli/commands/approve.py::_installed_dependency_spelling

No clone: the project's lock records a package installed from a repository
subdirectory, and the machine-local bundle record holds a bundle installed from
the folder spelled the same. The real CLI refuses the ambiguous name; the package
command it prints, run verbatim, records a deny for that subdirectory package,
never for the repository root.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_launcher import guarded_env
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I4", "P-INV-I7"),
]

_PACKAGE = "acme/catalog/plugins/one"
_BUNDLE_KEY = "p-exec#1.0.0@sha256:" + "0" * 64
_PRINTED = re.compile(r"(apm deny (?:--user |-g )*\S+)")


def _project(root: Path) -> tuple[IsolatedApmEnvironment, Path]:
    env = IsolatedApmEnvironment.create(root, base_env=os.environ)
    project = env.work_root / "project"
    (project / _PACKAGE).mkdir(parents=True)
    (project / "apm.yml").write_text(
        f"name: demo\nversion: 1.0.0\ndependencies:\n  apm: ['{_PACKAGE}#v1']\n",
        encoding="utf-8",
    )
    (project / "apm.lock.yaml").write_text(
        "lockfile_version: '1'\ngenerated_at: '2025-01-01T00:00:00Z'\ndependencies:\n"
        "  - repo_url: acme/catalog\n    virtual_path: plugins/one\n    is_virtual: true\n"
        f"    resolved_ref: v1\n    resolved_commit: '{'a' * 40}'\n",
        encoding="utf-8",
    )
    record = project / "apm_modules" / ".local-bundle-pending.json"
    record.parent.mkdir()
    entry = {
        "approval_key": _BUNDLE_KEY,
        "exec_types": ["hook"],
        "source": os.path.realpath(project / _PACKAGE),
    }
    record.write_text(json.dumps({"bundles": {"p-exec": entry}}), encoding="utf-8")
    return env, project


def _apm(engine, env: IsolatedApmEnvironment, project: Path, *argv: str):
    result = subprocess.run(
        [*engine, *argv],
        cwd=project,
        env=guarded_env(env.subprocess_env()),
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    output = f"{result.stdout}\n{result.stderr}"
    assert output.isascii(), output
    return result, output


def _denied(project: Path) -> list[str]:
    data = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8")) or {}
    return list((data.get("executables") or {}).get("deny") or [])


def test_the_printed_package_command_denies_the_subdirectory_package(
    tmp_path: Path, apm_engine_command
) -> None:
    env, project = _project(tmp_path / "world")
    manifest = (project / "apm.yml").read_bytes()

    refused, output = _apm(apm_engine_command, env, project, "deny", _PACKAGE)

    assert refused.returncode == 1, output
    assert (project / "apm.yml").read_bytes() == manifest, output
    printed = _PRINTED.findall(" ".join(output.partition("Run: ")[2].split()))
    assert any(_BUNDLE_KEY in command for command in printed), output
    (package_command,) = [command for command in printed if _BUNDLE_KEY not in command]
    ran, ran_output = _apm(apm_engine_command, env, project, *shlex.split(package_command)[1:])
    assert ran.returncode == 0, (package_command, ran_output)
    assert _denied(project) == [_PACKAGE], (package_command, _denied(project))
