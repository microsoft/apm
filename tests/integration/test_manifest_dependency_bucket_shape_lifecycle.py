"""A dependency bucket written as a single value is refused, never ignored (#7081).

PROMISE: #7081 scope record (issue comment 7867143413) -- ``dependencies.apm:`` or
``dependencies.mcp:`` written as one string instead of a list makes ``apm install``
exit non-zero naming the field and the fix (write it as a list), with nothing
installed or changed, and ``apm audit`` reports the same; the list form behaves as
before. P-INV-I7 -- nothing is skipped silently and a failed command preserves state.
OWNER: ``models/manifest_io.py`` (``check_manifest_text``), the read owner every
``apm.yml`` read routes through, so every command refuses the same manifest.
CELL: OP={install, update, compile, prune, deps list|tree|update, audit, audit --ci} SRC=local PRIM={apm, mcp} SCOPE=project
SECTION={dependencies, devDependencies} LOCK=converged-from-the-list-form.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.integration.test_manifest_anchor_rejection_lifecycle import _package, _snapshot
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I7"),
]

_MCP_ENTRY = "{name: srv, registry: false, transport: stdio, command: echo}"
_LISTS = {"apm": "[./pkgs/alpha]", "mcp": f"[{_MCP_ENTRY}]"}
# Each refused shape: the bucket's value, how the message names it, and the fix it prints.
_SHAPES = {
    "single": (
        {"apm": "./pkgs/alpha", "mcp": "srv"},
        "a single value",
        {"apm": 'apm: ["./pkgs/alpha"]', "mcp": 'mcp: ["srv"]'},
    ),
    "mapping": (
        {"apm": "{path: ./pkgs/alpha}", "mcp": _MCP_ENTRY},
        "a mapping",
        {"apm": "apm: [...]", "mcp": "mcp: [...]"},
    ),
}


def _manifest(section: str, bucket: str | None = None, value: str = "") -> str:
    buckets = "".join(
        f"  {name}: {value if name == bucket else listed}\n" for name, listed in _LISTS.items()
    )
    return f"name: consumer\nversion: 0.1.0\ntargets: [copilot]\n{section}:\n{buckets}"


def _world(tmp_path: Path, apm_binary_path: Path):
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = dict(isolated.subprocess_env())
    env.pop("CI", None)
    project = isolated.work_root / "consumer"
    _package(project / "pkgs" / "alpha", "alpha")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    return project, env, runner


@pytest.mark.parametrize("shape", sorted(_SHAPES))
@pytest.mark.parametrize("bucket", ["apm", "mcp"])
@pytest.mark.parametrize("section", ["dependencies", "devDependencies"])
def test_a_single_value_dependency_bucket_is_refused_before_any_write(
    tmp_path: Path, apm_binary_path: Path, section: str, bucket: str, shape: str
) -> None:
    """A bucket written as one value, or as a mapping, is refused by every command
    that reads apm.yml, naming the field, its line and the list fix; nothing changes.
    QL 14:35 accepted the devDependencies and mapping forms: the same two fields."""
    values, kind, fixes = _SHAPES[shape]
    project, env, runner = _world(tmp_path, apm_binary_path)
    manifest = project / "apm.yml"
    manifest.write_text(_manifest(section), encoding="ascii")
    first = runner.run(("install",), cwd=project, env=env)
    assert first.returncode == 0, first.stdout + first.stderr
    assert (project / ".github" / "instructions" / "alpha.instructions.md").is_file()

    manifest.write_text(_manifest(section, bucket, values[bucket]), encoding="ascii")
    before = _snapshot(project)
    field = f"'{section}.{bucket}'"

    # Every command a sweep of the CLI tree finds reading apm.yml through the read owner.
    for args in (
        ("install",),
        ("update",),
        ("compile",),
        ("prune",),
        ("deps", "list"),
        ("deps", "tree"),
        ("deps", "update"),
        ("audit",),
        ("audit", "--ci"),
    ):
        result = runner.run(args, cwd=project, env=env)
        # audit --ci wraps its message across table rows: drop the borders, then join.
        output = " ".join((result.stdout + result.stderr).replace("|", " ").split())
        assert result.returncode != 0, f"apm {' '.join(args)} accepted the manifest\n{output}"
        line = 5 if bucket == "apm" else 6
        assert "apm.yml" in output, output
        assert f"{field} on line {line} must be a list, but it is {kind}" in output
        assert f"Write it as a list: '{fixes[bucket]}', then retry." in output
        assert "Traceback" not in output, output
        assert _snapshot(project) == before, f"apm {' '.join(args)} changed the project"

    # Writing the bucket as a list, as the message says, installs as before.
    manifest.write_text(_manifest(section), encoding="ascii")
    again = runner.run(("install",), cwd=project, env=env)
    assert again.returncode == 0, again.stdout + again.stderr


@pytest.mark.parametrize("value", ["", "~", "{}"], ids=["empty", "null", "empty-mapping"])
@pytest.mark.parametrize("bucket", ["apm", "mcp"])
def test_an_empty_dependency_bucket_installs_and_audits_as_before(
    tmp_path: Path, apm_binary_path: Path, bucket: str, value: str
) -> None:
    """Control (#7081): an empty, null or ``{}`` bucket declares nothing: install and
    audit --ci pass, and only the other bucket's dependency deploys."""
    project, env, runner = _world(tmp_path, apm_binary_path)
    (project / "apm.yml").write_text(_manifest("dependencies", bucket, value), encoding="ascii")

    installed = runner.run(("install",), cwd=project, env=env)
    audited = runner.run(("audit", "--ci"), cwd=project, env=env)

    output = installed.stdout + installed.stderr + audited.stdout + audited.stderr
    assert installed.returncode == 0, output
    assert audited.returncode == 0, output
    assert "must be a list" not in output, output
    deployed = (project / ".github" / "instructions" / "alpha.instructions.md").is_file()
    assert deployed == (bucket == "mcp"), output


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_the_mcp_entry_refuses_a_single_value_mcp_bucket_as_a_usage_error(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """QL 15:10 (#7081): ``apm install --mcp`` against a single-value or mapping
    ``dependencies.mcp`` still exits 2, a usage error as in 1.0.0, now with the read
    owner's field, line and fix; nothing is written."""
    values, kind, fixes = _SHAPES[shape]
    project, env, runner = _world(tmp_path, apm_binary_path)
    manifest = project / "apm.yml"
    manifest.write_text(_manifest("dependencies", "mcp", values["mcp"]), encoding="ascii")
    before = _snapshot(project)

    result = runner.run(
        ("install", "--mcp", "added", "--target", "copilot", "--", "echo"), cwd=project, env=env
    )

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 2, output
    assert f"'dependencies.mcp' on line 6 must be a list, but it is {kind}" in output, output
    assert f"Write it as a list: '{fixes['mcp']}', then retry." in output, output
    assert "Traceback" not in output, output
    assert _snapshot(project) == before


def test_deps_tree_roots_a_valid_manifest_at_its_own_name(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL 15:22 (#7081): ``apm deps tree`` no longer swallows a manifest refusal into
    the fallback root "my-project"; a valid manifest still roots the tree at its own
    name."""
    project, env, runner = _world(tmp_path, apm_binary_path)
    (project / "apm.yml").write_text(_manifest("dependencies"), encoding="ascii")
    assert runner.run(("install",), cwd=project, env=env).returncode == 0

    result = runner.run(("deps", "tree"), cwd=project, env=env)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "consumer" in output, output
    assert "my-project" not in output, output
