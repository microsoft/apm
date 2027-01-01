"""A packed plugin-root MCP server is refused, never written literal (#6823).

OpenAPM v1.0.0 req-mf-013: a consumer must not emit a generated config in
which an unsupported placeholder is silently passed through as literal text;
it must emit a diagnostic and may refuse to write. The bundle install route
cannot bind ``${CLAUDE_PLUGIN_ROOT}``, so installing such a packed bundle
exits 1, names the server, and writes no target config holding the literal.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from tests.spec_conformance._helpers import assert_spec_contains
from tests.utils.apm_launcher import apm_command
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [pytest.mark.e2e, pytest.mark.promise("req-mf-013")]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)


@pytest.mark.req("req-mf-013")
def test_packed_plugin_root_bundle_is_refused_without_literal_config(tmp_path: Path) -> None:
    """Bundle install exits 1, names the server, writes no literal config."""
    assert_spec_contains(
        "in which an unsupported placeholder is silently passed through as",
        "the consumer MUST emit a diagnostic and MAY refuse to",
    )
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    producer = isolated.work_root / "producer"
    consumer = isolated.work_root / "consumer"
    producer.mkdir()
    consumer.mkdir()
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    env = isolated.subprocess_env()
    env["APM_POLICY_SOURCE"] = str(policy)
    env.pop("CLAUDE_PLUGIN_ROOT", None)
    runner = ApmLifecycleRunner(apm_command(instrumented=True))

    producer.joinpath("apm.yml").write_text(
        "name: my-plugin\nversion: 1.0.0\ndescription: p\nauthor: a\nlicense: MIT\n"
        "targets: [claude]\ndependencies:\n  apm: []\n  mcp:\n"
        "    - name: repro\n      registry: false\n      transport: stdio\n"
        f"      command: {json.dumps('${CLAUDE_PLUGIN_ROOT}/skills/hello/server')}\n",
        encoding="utf-8",
    )
    skill = producer / "skills" / "hello" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: hello\ndescription: hi\n---\n# hi\n", encoding="utf-8")
    script = producer / "skills" / "hello" / "server"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    packed = runner.run(("pack", "--format", "claude-plugin"), cwd=producer, env=env)
    assert packed.returncode == 0, packed.stdout + packed.stderr
    (bundle,) = sorted((producer / "build").iterdir())
    shutil.copytree(bundle, consumer / bundle.name)

    (consumer / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    refused = runner.run(
        ("install", "--target", "claude", f"./{bundle.name}"), cwd=consumer, env=env
    )
    output = refused.stdout + refused.stderr

    assert refused.returncode == 1, output
    assert "repro" in output, output
    for name in (".mcp.json", ".claude.json"):
        config = consumer / name
        if config.exists():
            assert "${CLAUDE_PLUGIN_ROOT}" not in config.read_text(encoding="utf-8"), name
