"""`apm view NAME` shows the ref and commit of NAME's own lock entry (#5996).

PROMISE: `apm view` reports the dependency the user named: its Ref, Commit and
Source come from that dependency's lock entry, never from another entry whose
key merely contains the name (source: docs/src/content/docs/reference/cli/view.md).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-outcome.status_matches_state", "P-INV-I7"),
]

_DEPS = {
    "alpha/foo-utils": ("v9.9.9", "b" * 40),
    "zeta/foo": ("v1.0.0", "a" * 40),
}


def _project(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "lifecycle", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    environment["COLUMNS"] = "200"
    root = isolated.work_root / "consumer"
    root.mkdir(parents=True)
    (root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ndependencies:\n  apm:\n"
        + "".join(f"    - {key}#{ref}\n" for key, (ref, _) in _DEPS.items()),
        encoding="utf-8",
    )
    lock = LockFile()
    for key, (ref, commit) in _DEPS.items():
        lock.add_dependency(
            LockedDependency(repo_url=key, resolved_ref=ref, resolved_commit=commit)
        )
        package = root / "apm_modules" / key
        package.mkdir(parents=True)
        name = key.split("/")[1]
        (package / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="utf-8")
    (root / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")
    return root, environment


@pytest.mark.parametrize("name", ["foo", "zeta/foo", "foo-utils", "alpha/foo-utils"])
def test_view_shows_the_named_dependencys_own_ref_and_commit(
    tmp_path: Path, apm_binary_path: Path, name: str
) -> None:
    root, environment = _project(tmp_path)
    lock_before = (root / "apm.lock.yaml").read_bytes()
    key = name if "/" in name else next(k for k in _DEPS if k.endswith(f"/{name}"))
    ref, commit = _DEPS[key]
    other_ref, other_commit = next(v for k, v in _DEPS.items() if k != key)

    result = ApmLifecycleRunner((str(apm_binary_path),)).run(
        ("view", name), scenario_id="view-lock-identity", cwd=root, env=environment
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert f"Ref: {ref}" in result.stdout, result.stdout
    assert commit[:12] in result.stdout, result.stdout
    assert other_ref not in result.stdout
    assert other_commit[:12] not in result.stdout
    # view is read-only.
    assert (root / "apm.lock.yaml").read_bytes() == lock_before


def test_view_refuses_a_name_two_dependencies_share_and_the_hint_works(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    root, environment = _project(tmp_path)
    lock = LockFile.read(root / "apm.lock.yaml")
    lock.add_dependency(
        LockedDependency(repo_url="omega/foo", resolved_ref="v3.0.0", resolved_commit="c" * 40)
    )
    (root / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")
    omega = root / "apm_modules" / "omega" / "foo"
    omega.mkdir(parents=True)
    (omega / "apm.yml").write_text("name: foo\nversion: 3.0.0\n", encoding="utf-8")
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    result = runner.run(
        ("view", "foo"), scenario_id="view-lock-identity", cwd=root, env=environment
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    output = result.stdout + result.stderr
    assert "'foo' matches more than one dependency: omega/foo, zeta/foo" in output, output
    assert "Ref:" not in output
    assert output.count("matches more than one dependency") == 1

    # The printed hint: the full name picks one.
    hint = runner.run(
        ("view", "omega/foo"), scenario_id="view-lock-identity", cwd=root, env=environment
    )
    assert hint.returncode == 0, (hint.stdout, hint.stderr)
    assert "Ref: v3.0.0" in hint.stdout, hint.stdout
    assert "c" * 12 in hint.stdout


def test_view_versions_routes_through_the_named_dependencys_own_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """`versions` asks the registry the named dependency was locked from, not a neighbour's."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "lifecycle", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    environment["COLUMNS"] = "400"
    root = isolated.work_root / "consumer"
    root.mkdir(parents=True)
    (root / "apm.yml").write_text("name: consumer\nversion: 1.0.0\n", encoding="utf-8")
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            # Sorts first and contains "org/foo" only as a substring.
            repo_url="cyborg/foo",
            host="ghe.example.com",
            resolved_ref="v9.9.9",
            resolved_commit="b" * 40,
        )
    )
    # A closed local port: the refusal names the registry the command chose.
    lock.add_dependency(
        LockedDependency(
            repo_url="org/foo",
            host="ghe.example.com",
            source="registry",
            resolved_ref="1.0.0",
            resolved_url="http://127.0.0.1:9/v1/packages/org/foo/versions/1.0.0/download",
        )
    )
    (root / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")
    lock_before = (root / "apm.lock.yaml").read_bytes()

    result = ApmLifecycleRunner((str(apm_binary_path),)).run(
        ("view", "org/foo", "versions"),
        scenario_id="view-lock-identity",
        cwd=root,
        env=environment,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "Failed to list versions for 'org/foo'" in output, output
    assert "127.0.0.1" in output, output
    assert (root / "apm.lock.yaml").read_bytes() == lock_before
