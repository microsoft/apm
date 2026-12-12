"""Per-harness MCP config goldens, parent release vs this change (#5773).

Every adapter the change touches writes its native config for one authored
(root) server set and one dependency server set. The goldens under
``tests/fixtures/mcp_env_reference_goldens/`` hold the parent's bytes and this
change's bytes. Harnesses whose output must not change compare byte-for-byte;
the ones that change (Gemini CLI and Codex CLI: references by name instead of
resolved values; Claude Code user scope since #5883) are pinned to their new
bytes. A dependency ``!`` value is
covered by ``test_mcp_env_reference_lifecycle.py`` and kept out of this world so
the parity comparison stays byte-exact.

Regenerate with ``APM_MCP_GOLDEN_WRITE=parent|head`` and ``APM_BINARY_PATH``
pointing at that build.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-mcp-env-reference"),
]

GOLDENS = Path(__file__).parents[1] / "fixtures" / "mcp_env_reference_goldens"
HOST_VALUE = "host-env-sentinel-golden"
# Harnesses whose written output this change alters (documented in #5777).
CHANGED = ("gemini", "codex", "claude-user")
# Files the parent wrote that this change no longer writes: every server here
# takes a value from the environment, which the Antigravity project file
# cannot reference, so each is skipped for it (#5911).
REMOVED = {"PROJECT/.agents/mcp_config.json"}

_DEP_YML = """name: depmcp
version: 1.0.0
description: dep
author: t
license: MIT
dependencies:
  mcp:
    - name: dep-stdio
      registry: false
      transport: stdio
      command: node
      args: ["dep.js", "--level", "info"]
      env:
        DEP_API_TOKEN: "dep-literal-golden"
        DEP_PLAIN: "plain-value"
        HOME_VAR: "${HOME_VAR}"
    - name: dep-http
      registry: false
      transport: http
      url: https://mcp.example.test/dep
      headers:
        X-Key: "${HOME_VAR}"
"""

_ROOT_MCP = """  mcp:
    - name: root-stdio
      registry: false
      transport: stdio
      command: node
      args: ["s.js"]
      env:
        PRICE: "costs $5"
        ROOT_TOKEN: "root-literal-golden"
        HOME_VAR: "${HOME_VAR}"
    - name: root-renamed
      registry: false
      transport: stdio
      command: node
      env:
        REF: "${HOME_VAR}"
    - name: root-http
      registry: false
      transport: http
      url: https://mcp.example.test/root
      headers:
        Authorization: "Bearer ${HOME_VAR}"
"""

_CASES = {
    "project": (
        "-t",
        "claude,copilot,cursor,gemini,codex,kiro,opencode,windsurf,antigravity,hermes",
    ),
    "user": ("-g", "-t", "claude,copilot,cursor,gemini,codex,kiro,opencode,antigravity"),
    "intellij": ("--runtime", "intellij"),
}
_OPT_IN_DIRS = (".claude", ".cursor", ".gemini", ".codex", ".kiro", ".agents", ".opencode")


def _harness_of(relative: str) -> str:
    if relative.endswith(".gemini/settings.json"):
        return "gemini"
    if relative.endswith(".codex/config.toml"):
        return "codex"
    if relative.endswith(".claude.json"):
        return "claude-user"
    return "other"


def _install(tmp_path: Path, binary: Path, case: str) -> tuple[CommandResult, dict[str, str]]:
    isolated = IsolatedApmEnvironment.create(tmp_path / case, base_env=dict(os.environ))
    home = isolated.home
    project = isolated.work_root / "consumer"
    project.mkdir(parents=True)
    dep = isolated.work_root / "dep"
    (dep / ".apm" / "instructions").mkdir(parents=True)
    (dep / ".apm" / "instructions" / "x.instructions.md").write_text("# x\n", "utf-8")
    (dep / "apm.yml").write_text(_DEP_YML, encoding="utf-8")
    manifest = (
        "name: consumer\nversion: 1.0.0\ndescription: c\nauthor: t\nlicense: MIT\n"
        f"dependencies:\n  apm:\n    - {dep.as_posix()}\n{_ROOT_MCP}"
    )
    (project / "apm.yml").write_text(manifest, encoding="utf-8")
    (home / ".apm").mkdir(parents=True, exist_ok=True)
    (home / ".apm" / "apm.yml").write_text(manifest, encoding="utf-8")
    for name in _OPT_IN_DIRS:
        (project / name).mkdir()
    env = isolated.subprocess_env()
    env.pop("PYTHONPATH", None)
    env["APM_NON_INTERACTIVE"] = "1"
    env["HOME_VAR"] = HOST_VALUE
    # A config root outside HOME keeps the XDG-rooted configs (IntelliJ, and
    # OpenCode at user scope, #5844) apart from the HOME-rooted ones.
    xdg_root = isolated.root / "xdg-config-separate"
    xdg_root.mkdir()
    env["XDG_CONFIG_HOME"] = str(xdg_root)
    runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
    result = runner.run(("install", *_CASES[case]), cwd=project, env=env, scenario_id=case)
    written: dict[str, str] = {}
    xdg = Path(env["XDG_CONFIG_HOME"])
    for root, label in ((project, "PROJECT"), (home, "HOME"), (xdg, "XDG")):
        for path in sorted(root.rglob("*")):
            if (
                not path.is_file()
                or path.suffix not in (".json", ".toml", ".yaml")
                or "apm_modules" in path.parts
                or ".apm" in path.parts
                or path.name in ("apm.lock.yaml", "apm.yml")
            ):
                continue
            text = path.read_text(encoding="utf-8")
            for real, token in (
                (str(dep), "<DEP>"),
                (str(project), "<PROJECT>"),
                (str(xdg), "<XDG>"),
                (str(home), "<HOME>"),
            ):
                text = text.replace(real, token)
            written[f"{label}/{path.relative_to(root).as_posix()}"] = text
    return result, written


def _encode(relative: str) -> str:
    """Spell dot-directories as ``_dot_<name>`` so no golden matches .gitignore."""
    return "/".join(
        f"_dot_{part[1:]}" if part.startswith(".") else part for part in relative.split("/")
    )


def _decode(relative: str) -> str:
    return "/".join(
        f".{part[5:]}" if part.startswith("_dot_") else part for part in relative.split("/")
    )


def _golden_dir(side: str, case: str) -> Path:
    return GOLDENS / side / case


def _read_goldens(side: str, case: str) -> dict[str, str]:
    root = _golden_dir(side, case)
    return {
        _decode(path.relative_to(root).as_posix()): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("case", sorted(_CASES))
def test_written_mcp_configs_match_goldens(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    result, written = _install(tmp_path, apm_binary_path, case)
    assert result.returncode == 0, result.stdout + result.stderr
    side = os.environ.get("APM_MCP_GOLDEN_WRITE")
    if side in ("parent", "head"):
        target = _golden_dir(side, case)
        for relative, text in written.items():
            out = target / _encode(relative)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        pytest.skip(f"wrote {side} goldens for {case}")

    head = _read_goldens("head", case)
    parent = _read_goldens("parent", case)
    assert written == head
    assert set(head) == set(parent) - REMOVED
    for relative, text in head.items():
        if _harness_of(relative) in CHANGED:
            assert HOST_VALUE not in text, relative
            assert text != parent[relative], relative
        else:
            assert text == parent[relative], relative
