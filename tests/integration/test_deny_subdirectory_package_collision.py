"""A deny of a name that is an installed package and a bundle path names both meanings.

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


def test_a_package_name_that_is_also_a_bundle_path_is_refused_naming_both(
    tmp_path: Path, apm_engine_command
) -> None:
    """An installed package known by its own name (``hooky``, from ``acme/hooky``) and a
    bundle installed from ``./hooky``: ``apm deny hooky`` is refused with nothing
    written; each printed command, run verbatim, denies its own meaning."""
    env = IsolatedApmEnvironment.create(tmp_path / "world", base_env=os.environ)
    project = env.work_root / "project"
    (project / "hooky").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: demo\nversion: 1.0.0\ndependencies:\n  apm: ['acme/hooky#v1']\n", encoding="utf-8"
    )
    (project / "apm.lock.yaml").write_text(
        "lockfile_version: '1'\ngenerated_at: '2025-01-01T00:00:00Z'\ndependencies:\n"
        f"  - repo_url: acme/hooky\n    resolved_ref: v1\n    resolved_commit: '{'a' * 40}'\n",
        encoding="utf-8",
    )
    installed = project / "apm_modules" / "acme" / "hooky"
    (installed / ".apm" / "hooks").mkdir(parents=True)
    (installed / "apm.yml").write_text("name: hooky\nversion: 1.0.0\n", encoding="utf-8")
    (installed / ".apm" / "hooks" / "pre.json").write_text('{"hooks": {}}\n', encoding="utf-8")
    entry = {
        "approval_key": _BUNDLE_KEY,
        "exec_types": ["hook"],
        "source": os.path.realpath(project / "hooky"),
    }
    (project / "apm_modules" / ".local-bundle-pending.json").write_text(
        json.dumps({"bundles": {"p-exec": entry}}), encoding="utf-8"
    )
    manifest = (project / "apm.yml").read_bytes()

    refused, output = _apm(apm_engine_command, env, project, "deny", "hooky")

    assert refused.returncode == 1, output
    assert (project / "apm.yml").read_bytes() == manifest, output
    printed = _PRINTED.findall(" ".join(output.partition("Run: ")[2].split()))
    assert len(printed) == 2, output
    for command in printed:
        ran, ran_output = _apm(apm_engine_command, env, project, *shlex.split(command)[1:])
        assert ran.returncode == 0, (command, ran_output)
    denied = _denied(project)
    assert len(denied) == 2, (printed, denied)
    assert _BUNDLE_KEY in denied, (printed, denied)
    assert any(entry.split("#", 1)[0] == "acme/hooky" for entry in denied), (printed, denied)


def test_a_deny_of_an_unreadable_bundle_path_names_the_recorded_key(
    tmp_path: Path, apm_engine_command
) -> None:
    """A bundle recorded by an earlier APM (no install path) whose folder now holds a
    link cannot be read: ``apm deny ./kit`` refuses with nothing written and names the
    recorded key; that command, run verbatim, records the deny."""
    env = IsolatedApmEnvironment.create(tmp_path / "world", base_env=os.environ)
    project = env.work_root / "project"
    kit = project / "kit"
    kit.mkdir(parents=True)
    (project / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    (kit / "plugin.json").write_text('{"name": "p-exec", "version": "1.0.0"}', encoding="utf-8")
    (kit / "elsewhere").symlink_to(tmp_path)
    record = project / "apm_modules" / ".local-bundle-pending.json"
    record.parent.mkdir()
    entry = {"approval_key": _BUNDLE_KEY, "exec_types": ["hook"]}
    record.write_text(json.dumps({"bundles": {"p-exec": entry}}), encoding="utf-8")
    manifest = (project / "apm.yml").read_bytes()

    refused, output = _apm(apm_engine_command, env, project, "deny", "./kit")

    assert refused.returncode == 1, output
    assert "Traceback" not in output, output
    assert "cannot be read" in output, output
    assert (project / "apm.yml").read_bytes() == manifest, output
    printed = _PRINTED.findall(" ".join(output.partition("Run: ")[2].split()))
    assert printed and all(_BUNDLE_KEY in command for command in printed), output
    for command in printed:
        ran, ran_output = _apm(apm_engine_command, env, project, *shlex.split(command)[1:])
        assert ran.returncode == 0, (command, ran_output)
    assert _denied(project) == [_BUNDLE_KEY], printed
