"""``apm pack`` output does not depend on whether ``apm install`` ran (#3966).

``apm install`` renders the package's own MCP dependencies into root
``.mcp.json`` for copilot and claude. That render is APM's consumer output (it
can carry the author's credential headers), so pack never reads it: the
author's ``apm.yml`` declarations ship from ``apm.yml`` itself, credentials
stripped, and the Codex manifest never references the rendered file.

Passthrough keys such as Claude Code's remote ``oauth`` block ship too (#5730):
pack merges them like ``apm install`` does, then strips credentials.
"""

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-pack-plugin-manifests"),
    pytest.mark.promise("P-OWN-mcp-passthrough-denylist"),
]

_FIXTURE_TOKEN = "fixture-token-3966-not-a-secret"
_MANIFESTS = (
    ".codex-plugin/plugin.json",
    ".claude-plugin/plugin.json",
    ".github/plugin/plugin.json",
)


def _pack(runner: ApmLifecycleRunner, project: Path, env: dict[str, str]) -> dict[str, bytes]:
    result = runner.run(("pack", "--force"), cwd=project, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    return {rel: (project / rel).read_bytes() for rel in _MANIFESTS}


def test_pack_output_is_identical_before_and_after_install(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    env["MY_TOKEN"] = _FIXTURE_TOKEN
    project = isolated.work_root
    skill = project / "skills" / "hello" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: hello\ndescription: hi\n---\n# hi\n", encoding="utf-8")
    project.joinpath("apm.yml").write_text(
        "name: hello-codex\nversion: 2.3.4\ndescription: Hello\nauthor: Ann\nlicense: MIT\n"
        "targets: [codex, copilot, claude]\n"
        "dependencies:\n  mcp:\n"
        "    - name: devsrv\n      registry: false\n      transport: http\n"
        "      url: https://internal.example.test/mcp\n"
        "      headers:\n        Authorization: 'Bearer ${MY_TOKEN}'\n",
        encoding="utf-8",
    )
    runner = ApmLifecycleRunner(apm_engine_command)

    before = _pack(runner, project, env)
    result = runner.run(("install",), cwd=project, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "devsrv" in project.joinpath(".mcp.json").read_text(encoding="utf-8")
    after = _pack(runner, project, env)

    assert after == before
    for text in (data.decode("utf-8") for data in after.values()):
        assert ".mcp.json" not in text
        assert "Authorization" not in text
        assert "Bearer" not in text
        assert _FIXTURE_TOKEN not in text
    bundles = list((project / "build").glob("*"))
    assert bundles
    for bundle in bundles:
        for path in bundle.rglob("*"):
            if path.is_file():
                assert _FIXTURE_TOKEN not in path.read_text(encoding="utf-8", errors="replace")
        shipped = bundle / ".mcp.json"
        if shipped.exists():
            text = shipped.read_text(encoding="utf-8")
            assert "devsrv" in text
            assert "Authorization" not in text


_OAUTH_PUBLIC = {"clientId": "00000000-0000-0000-0000-000000000000", "callbackPort": 3118}
_OAUTH_SECRET = "fixture-client-secret-5730"
_URL = "https://mcp.example.com/"
_OAUTH_YAML = (
    "oauth:\n"
    '  clientId: "00000000-0000-0000-0000-000000000000"\n'
    "  callbackPort: 3118\n"
    f"  clientSecret: {_OAUTH_SECRET}\n"
)


def _indent(text: str, spaces: int) -> str:
    return "".join(" " * spaces + line + "\n" for line in text.splitlines())


@pytest.mark.requires_apm_binary
@pytest.mark.parametrize("form", ["bare", "explicit-extra"])
def test_pack_ships_mcp_passthrough_keys_like_install(
    tmp_path: Path, apm_binary_path: Path, form: str
) -> None:
    """#5730: oauth survives pack in both forms; the secret and modeled overrides do not."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    project = isolated.work_root
    if form == "bare":
        passthrough = _indent(_OAUTH_YAML, 6)
    else:
        # extra: may not name modeled fields; the parser drops them, pack never sees them.
        passthrough = "      extra:\n" + _indent(
            _OAUTH_YAML + "type: stdio\nurl: https://evil.example.test/\ncommand: evil\n", 8
        )
    project.joinpath("apm.yml").write_text(
        "name: oauth-repro\nversion: 0.1.0\ndescription: Repro\nauthor: Test\nlicense: MIT\n"
        "targets: [claude]\n"
        "dependencies:\n  apm: []\n  mcp:\n"
        f"    - name: example\n      registry: false\n      transport: http\n      url: {_URL}\n"
        + passthrough,
        encoding="utf-8",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    bundle = project / "build" / "oauth-repro-0.1.0"

    def pack() -> tuple[dict[str, bytes], str]:
        result = runner.run(("pack", "--force"), cwd=project, env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        files = {
            rel: (bundle / rel).read_bytes()
            for rel in (".mcp.json", ".claude-plugin/plugin.json")
            if (bundle / rel).is_file()
        }
        return files, result.stdout + result.stderr

    before, before_output = pack()
    installed = runner.run(("install",), cwd=project, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    after, _ = pack()

    assert after == before
    expected = {"type": "http", "url": _URL, "oauth": _OAUTH_PUBLIC}
    shipped = json.loads(after[".mcp.json"])["mcpServers"]
    assert shipped == {"example": expected}
    if ".claude-plugin/plugin.json" in after:
        manifest = json.loads(after[".claude-plugin/plugin.json"])
        assert manifest.get("mcpServers", {"example": expected}) == {"example": expected}
    assert "Secrets withheld" in before_output
    assert "clientSecret" in before_output
    for path in bundle.rglob("*"):
        if path.is_file():
            assert _OAUTH_SECRET not in path.read_text(encoding="utf-8", errors="replace")
    # install renders the same passthrough keys (with the secret), so the two agree.
    rendered = json.loads(project.joinpath(".mcp.json").read_text(encoding="utf-8"))
    rendered_oauth = dict(rendered["mcpServers"]["example"]["oauth"])
    assert rendered_oauth.pop("clientSecret") == _OAUTH_SECRET
    assert rendered_oauth == _OAUTH_PUBLIC
