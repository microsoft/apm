"""A dependency bucket written as a single value is refused, never ignored (#7081).

PROMISE: #7081 scope record (issue comment 7867143413) -- ``dependencies.apm:`` or
``dependencies.mcp:`` written as one string instead of a list makes ``apm install``
exit non-zero naming the field and the fix (write it as a list), with nothing
installed or changed, and ``apm audit`` reports the same; the list form behaves as
before. P-INV-I7 -- nothing is skipped silently and a failed command preserves state.
OWNER: ``models/manifest_io.py`` (``check_manifest_text``), the read owner every
``apm.yml`` read routes through, so every command refuses the same manifest.
CELL: OP={install, audit, audit --ci} SRC=local PRIM={apm, mcp} SCOPE=project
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
_SCALARS = {"apm": "./pkgs/alpha", "mcp": "srv"}


def _manifest(section: str, scalar: str | None) -> str:
    buckets = "".join(
        f"  {bucket}: {_SCALARS[bucket] if bucket == scalar else value}\n"
        for bucket, value in _LISTS.items()
    )
    return f"name: consumer\nversion: 0.1.0\ntargets: [copilot]\n{section}:\n{buckets}"


@pytest.mark.parametrize("bucket", ["apm", "mcp"])
@pytest.mark.parametrize("section", ["dependencies", "devDependencies"])
def test_a_single_value_dependency_bucket_is_refused_before_any_write(
    tmp_path: Path, apm_binary_path: Path, section: str, bucket: str
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = dict(isolated.subprocess_env())
    env.pop("CI", None)
    project = isolated.work_root / "consumer"
    _package(project / "pkgs" / "alpha", "alpha")
    manifest = project / "apm.yml"
    manifest.write_text(_manifest(section, None), encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    first = runner.run(("install",), cwd=project, env=env)
    assert first.returncode == 0, first.stdout + first.stderr
    assert (project / ".github" / "instructions" / "alpha.instructions.md").is_file()

    manifest.write_text(_manifest(section, bucket), encoding="ascii")
    before = _snapshot(project)
    field = f"'{section}.{bucket}'"

    for args in (("install",), ("audit",), ("audit", "--ci")):
        result = runner.run(args, cwd=project, env=env)
        # audit --ci wraps its message across table rows: drop the borders, then join.
        output = " ".join((result.stdout + result.stderr).replace("|", " ").split())
        assert result.returncode != 0, f"apm {' '.join(args)} accepted the manifest\n{output}"
        line = 5 if bucket == "apm" else 6
        assert "apm.yml" in output, output
        assert f"{field} on line {line} must be a list, but it is a single value" in output
        assert f"Write it as a list: '{bucket}: [{_SCALARS[bucket]}]', then retry." in output
        assert "Traceback" not in output, output
        assert _snapshot(project) == before, f"apm {' '.join(args)} changed the project"

    # Writing the bucket as a list, as the message says, installs as before.
    manifest.write_text(_manifest(section, None), encoding="ascii")
    again = runner.run(("install",), cwd=project, env=env)
    assert again.returncode == 0, again.stdout + again.stderr
