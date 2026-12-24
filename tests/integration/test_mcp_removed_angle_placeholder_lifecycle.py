"""``<VAR>`` placeholders in apm.yml MCP config were removed in v1.0.0 (#6297).

PROMISE: #6297 scope record (issue comment 7741217185) -- a project apm.yml MCP
server whose env, headers, args or url uses ``<UPPER_NAME>`` makes install fail
before any write, naming the server, the field, the variable and the ``${VAR}``
replacement; a dependency's such server is held back with one warning naming the
package, the server and the fix, and the rest installs; ``${VAR}`` output is
unchanged; values from an MCP registry that look like ``<UPPER>`` keep today's
behaviour. req-mf-013 -- no generated config carries an unsupported placeholder
as literal text (source: docs/src/content/docs/specs/openapm-v0.1.md).
PROMISE: P-INV-I1, P-INV-I2, P-INV-I7 -- the lockfile matches the MCP config, a
converged repeat changes no bytes, and a refused install preserves state.
OWNER: ``MCPDependency.removed_placeholders`` (models/dependency/mcp.py) detects;
the install entry refuses the root manifest, the MCP view holds a dependency back.
CELL: OP=install SRC={root manifest, local dependency, --mcp, registry} PRIM=mcp
TGT=copilot SCOPE=project LOCK={none, recorded <VAR> by 0.41}.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.integration._harness_output_kit import (
    HarnessScene,
    describe,
    flat,
    warning_segments,
)
from tests.integration.test_install_policy_fields_lifecycle import _assert_refused, _seed
from tests.lifecycle.world import World
from tests.lifecycle.world.fixtures import (  # noqa: F401
    _world_dir,
    lifecycle_template,
    lifecycle_world,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-mcp-package-launcher", "P-INV-I1", "P-INV-I2", "P-INV-I7"),
]

_REMOVED = "<VAR> placeholders were removed in v1.0.0."

# What 0.41 wrote for a root server declared with <TOKEN> (captured from v0.41.0).
_LOCK_041 = """\
lockfile_version: '1'
apm_version: 0.41.0
manifest_targets:
- copilot
dependencies: []
deployments:
- kind: uri
  target: mcp
  value: srv
  runtime: copilot
  scope: project
  owners:
  - .
  active_owner: .
  content_hash: sha256:33675e18d9f5c751d6a27850e10ee733a2485134aebcca0d724c4c3af7d2de94
mcp_servers:
- srv
mcp_configs:
  srv:
    name: srv
    transport: stdio
    env:
      TOK: <TOKEN>
    args:
    - --token
    - <TOKEN>
    registry: false
    command: echo
mcp_target_servers:
  copilot:
  - srv
"""
# The .mcp.json both 0.41 (from <TOKEN>) and 1.0 (from ${TOKEN}) write for `srv`.
_MCP_JSON = (
    "{\n"
    '  "mcpServers": {\n'
    '    "srv": {\n'
    '      "type": "stdio",\n'
    '      "command": "echo",\n'
    '      "env": {\n'
    '        "TOK": "${TOKEN}"\n'
    "      },\n"
    '      "args": [\n'
    '        "--token",\n'
    '        "${TOKEN}"\n'
    "      ]\n"
    "    }\n"
    "  }\n"
    "}\n"
)


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _stdio(name: str, token: str) -> dict[str, Any]:
    return {
        "name": name,
        "registry": False,
        "transport": "stdio",
        "command": "echo",
        "args": ["--token", token],
        "env": {"TOK": token},
    }


def _tree(scene: HarnessScene) -> dict[str, bytes]:
    """Every durable byte in the project and HOME; the process mutex is not state."""
    files: dict[str, bytes] = {}
    for label, root in (("project", scene.project), ("home", scene.home)):
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root).as_posix()
            if (
                path.is_file()
                and path.name != ".apm-lifecycle.lock"
                and not relative.startswith((".apm/cache", ".cache"))
            ):
                files[f"{label}:{relative}"] = path.read_bytes()
    return files


def _install(scene: HarnessScene, *extra: str):
    return scene.run("install", "--target", "copilot", *extra)


# -- Root manifest: refused before any write -------------------------------------

_ROOT_SHAPES = {
    "env": (
        {"transport": "stdio", "command": "echo", "env": {"TOK": "<TOKEN>"}},
        "env.TOK",
    ),
    "args": (
        {"transport": "stdio", "command": "echo", "args": ["--token", "<TOKEN>"]},
        "args[1]",
    ),
    "headers": (
        {
            "transport": "http",
            "url": "https://mcp.example.test/mcp",
            "headers": {"Authorization": "Bearer <TOKEN>"},
        },
        "headers.Authorization",
    ),
    "url": (
        {"transport": "http", "url": "https://mcp.example.test/<TOKEN>/mcp"},
        "url",
    ),
}


@pytest.mark.parametrize("prior", ["fresh", "installed-by-041"])
@pytest.mark.parametrize("field", list(_ROOT_SHAPES))
def test_project_angle_placeholder_is_refused_before_any_write(
    scene: HarnessScene, field: str, prior: str
) -> None:
    shape, where = _ROOT_SHAPES[field]
    scene.write_manifest(
        [{"name": "srv", "registry": False, **shape}], user=False, targets=["copilot"]
    )
    if prior == "installed-by-041":
        (scene.project / "apm.lock.yaml").write_text(_LOCK_041, encoding="utf-8")
        (scene.project / ".mcp.json").write_text(_MCP_JSON, encoding="utf-8")
    before = _tree(scene)

    result = _install(scene)

    assert result.returncode == 1, describe(result)
    output = flat(result.stdout + " " + result.stderr)
    assert (
        f"[x] MCP server 'srv' in apm.yml uses '<TOKEN>' in {where}; {_REMOVED} "
        "Write '${TOKEN}' instead." in output
    ), describe(result)
    assert output.count(_REMOVED) == 1, describe(result)
    assert "Deprecated" not in output, describe(result)
    # I7: a refused install preserves state, byte for byte.
    assert _tree(scene) == before


def test_bare_install_fast_path_still_refuses_a_project_angle_placeholder(
    scene: HarnessScene,
) -> None:
    """A converged project whose apm.yml and lock say <TOKEN> (0.41 state, current lock
    version) must not exit through the no-op or diff-apply fast path (#6297, L1)."""
    scene.write_manifest([_stdio("srv", "${TOKEN}")], user=False, targets=["copilot"])
    assert scene.run("install").returncode == 0
    for name in ("apm.yml", "apm.lock.yaml"):
        path = scene.project / name
        path.write_text(
            path.read_text(encoding="utf-8").replace("${TOKEN}", "<TOKEN>"), encoding="utf-8"
        )
    before = _tree(scene)

    result = scene.run("install")

    assert result.returncode == 1, describe(result)
    assert (
        f"[x] MCP server 'srv' in apm.yml uses '<TOKEN>' in env.TOK, args[1]; {_REMOVED} "
        "Write '${TOKEN}' instead." in flat(result.stdout + " " + result.stderr)
    ), describe(result)
    assert _tree(scene) == before


def test_mcp_side_door_angle_placeholder_is_refused_before_apm_yml_is_written(
    scene: HarnessScene,
) -> None:
    scene.write_manifest([], user=False, targets=["copilot"])
    before = _tree(scene)

    result = scene.run(
        "install", "--mcp", "srv", "--env", "TOK=<TOKEN>", "--target", "copilot", "--", "echo"
    )

    assert result.returncode != 0, describe(result)
    output = flat(result.stdout + " " + result.stderr)
    assert (
        f"MCP server 'srv' in apm.yml uses '<TOKEN>' in env.TOK; {_REMOVED} "
        "Write '${TOKEN}' instead." in output
    ), describe(result)
    assert _tree(scene) == before


def test_a_local_bundle_install_refuses_a_project_angle_server_before_any_write(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """The local-bundle entry runs the root-manifest <VAR> refusal too, before any write:
    project, lockfile, HOME, APM_HOME and cache stay byte-identical (L1c gate)."""
    world = lifecycle_world
    _seed(world)
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {}).setdefault("mcp", []).append(_stdio("srv", "<PROBE_TOKEN>"))
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    text = _assert_refused(
        world,
        ("MCP server 'srv' in apm.yml uses '<PROBE_TOKEN>'", "Write '${PROBE_TOKEN}' instead."),
        world.packages["p-exec:bundle"].spec,
    )

    assert text.count(_REMOVED) == 1, text


# -- ${VAR}: unchanged ----------------------------------------------------------


def test_dollar_brace_placeholder_writes_the_same_config_as_before(scene: HarnessScene) -> None:
    scene.write_manifest([_stdio("srv", "${TOKEN}")], user=False, targets=["copilot"])

    result = _install(scene)

    assert result.returncode == 0, describe(result)
    assert (scene.project / ".mcp.json").read_text(encoding="utf-8") == _MCP_JSON
    assert _REMOVED not in flat(result.stdout + result.stderr)
    # I2: a converged repeat changes no bytes.
    before = _tree(scene)
    assert _install(scene).returncode == 0
    assert _tree(scene) == before


def test_migrating_a_041_project_to_dollar_brace_rewrites_the_lock(scene: HarnessScene) -> None:
    """The lock 0.41 recorded with <TOKEN> stays readable; install records ${TOKEN}."""
    scene.write_manifest([_stdio("srv", "${TOKEN}")], user=False, targets=["copilot"])
    (scene.project / "apm.lock.yaml").write_text(_LOCK_041, encoding="utf-8")
    (scene.project / ".mcp.json").write_text(_MCP_JSON, encoding="utf-8")

    result = _install(scene)

    assert result.returncode == 0, describe(result)
    # I1: the lockfile matches what the MCP config holds.
    config = scene.lockfile(user=False)["mcp_configs"]["srv"]
    assert config["env"] == {"TOK": "${TOKEN}"}
    assert config["args"] == ["--token", "${TOKEN}"]
    assert (scene.project / ".mcp.json").read_text(encoding="utf-8") == _MCP_JSON


def test_removing_a_041_angle_server_from_apm_yml_removes_it(scene: HarnessScene) -> None:
    """The printed hint for 'apm uninstall srv' (edit apm.yml, then install) works."""
    scene.write_manifest([_stdio("srv", "<TOKEN>")], user=False, targets=["copilot"])
    (scene.project / "apm.lock.yaml").write_text(_LOCK_041, encoding="utf-8")
    (scene.project / ".mcp.json").write_text(_MCP_JSON, encoding="utf-8")

    hint = scene.run("uninstall", "srv")
    assert "Remove 'srv' under dependencies.mcp in apm.yml, then run 'apm install'" in flat(
        hint.stdout + " " + hint.stderr
    ), describe(hint)

    scene.write_manifest([], user=False, targets=["copilot"])
    result = _install(scene)

    assert result.returncode == 0, describe(result)
    assert scene.servers("copilot", user=False) == {}
    lock = scene.lockfile(user=False)
    assert "srv" not in (lock.get("mcp_servers") or [])
    assert "srv" not in (lock.get("mcp_configs") or {})


def test_ci_audit_refuses_a_project_angle_placeholder_as_install_does(
    scene: HarnessScene,
) -> None:
    """I3 (#7082): on a project 0.41 left with <TOKEN> in apm.yml and the lock, 'apm
    audit --ci' fails with the refusal 'apm install --frozen' prints, and writes
    nothing. Following that fix ('${TOKEN}', then 'apm install') turns the audit green."""
    scene.write_manifest([_stdio("srv", "<TOKEN>")], user=False, targets=["copilot"])
    (scene.project / "apm.lock.yaml").write_text(_LOCK_041, encoding="utf-8")
    (scene.project / ".mcp.json").write_text(_MCP_JSON, encoding="utf-8")
    refusal = (
        f"MCP server 'srv' in apm.yml uses '<TOKEN>' in env.TOK, args[1]; {_REMOVED} "
        "Write '${TOKEN}' instead."
    )
    before = _tree(scene)

    audit = scene.run("audit", "--ci")
    frozen = scene.run("install", "--frozen")

    audit_output = flat(audit.stdout + " " + audit.stderr)
    assert audit.returncode == 1, describe(audit)
    assert refusal in audit_output, describe(audit)
    assert audit_output.count(_REMOVED) == 1, describe(audit)
    assert frozen.returncode == 1, describe(frozen)
    assert refusal in flat(frozen.stdout + " " + frozen.stderr), describe(frozen)
    # I7: neither command writes.
    assert _tree(scene) == before

    scene.write_manifest([_stdio("srv", "${TOKEN}")], user=False, targets=["copilot"])
    fixed = _install(scene)
    green = scene.run("audit", "--ci")

    assert fixed.returncode == 0, describe(fixed)
    assert green.returncode == 0, describe(green)
    assert _REMOVED not in flat(green.stdout + " " + green.stderr), describe(green)


_BUNDLE_SKILL = ".claude/skills/s0/SKILL.md"
# A local-bundle claim whose recorded hash is not one canonical digest: a corrupt lock (R140).
_CORRUPT_BUNDLE_LOCK = f"""\
lockfile_version: '4'
apm_version: 0.37.0
dependencies: []
deployments:
- kind: project-relative
  target: claude
  value: {_BUNDLE_SKILL}
  runtime: null
  scope: project
  owners:
  - local-bundle
  active_owner: local-bundle
  content_hash: sha256:not-a-digest
local_deployed_files:
- {_BUNDLE_SKILL}
local_deployed_file_hashes:
  {_BUNDLE_SKILL}: sha256:not-a-digest
"""


@pytest.mark.parametrize("output_format", ["text", "json", "sarif"])
def test_ci_audit_reports_a_corrupt_lock_beside_an_angle_placeholder(
    scene: HarnessScene, output_format: str
) -> None:
    """#7082 review: the <VAR> refusal stops a fail-fast audit, but a lockfile it has
    already found unreadable is still reported, so no later step reads the corrupt
    lock: exit 1, both failures named, a valid JSON or SARIF document, no traceback."""
    scene.write_manifest([_stdio("srv", "<TOKEN>")], user=False, targets=["copilot"])
    (scene.project / "apm.lock.yaml").write_text(_CORRUPT_BUNDLE_LOCK, encoding="utf-8")
    before = _tree(scene)

    args = ("audit", "--ci") + (() if output_format == "text" else ("-f", output_format))
    result = scene.run(*args)

    assert result.returncode == 1, describe(result)
    assert "Traceback" not in result.stdout + result.stderr, describe(result)
    if output_format == "text":
        text = flat(result.stdout.replace("|", " ") + " " + result.stderr)
        assert "removed-mcp-placeholders" in text and "lockfile-exists" in text, text
        assert "local_deployed_file_hashes" in text, text
    else:
        document = json.loads(result.stdout)
        names = (
            {check["name"] for check in document["checks"] if not check["passed"]}
            if output_format == "json"
            else {hit["ruleId"] for run in document["runs"] for hit in run["results"]}
        )
        assert {"removed-mcp-placeholders", "lockfile-exists"} <= {
            name.rsplit("/", 1)[-1] for name in names
        }, names
    assert _tree(scene) == before


# -- A dependency's <VAR>: that server is held back, the rest installs ----------


def _dependency_scene(scene: HarnessScene) -> Path:
    package = scene.isolated.work_root / "pkg"
    (package / ".apm" / "skills" / "s").mkdir(parents=True)
    (package / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: s\n---\n# s\n", encoding="utf-8"
    )
    (package / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "pkg",
                "version": "1.0.0",
                "dependencies": {"mcp": [_stdio("bad", "<TOKEN>"), _stdio("good", "${TOKEN}")]},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    ok = {"name": "ok", "registry": False, "transport": "stdio", "command": "echo"}
    manifest = scene.write_manifest([ok], user=False, targets=["copilot"])
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = ["../pkg"]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return package


def _package_files(lock: dict[str, Any]) -> list[str]:
    """The files the lockfile records for the local package ``pkg``."""
    return [
        path
        for row in lock.get("dependencies") or []
        if row.get("name") == "pkg"
        for path in row.get("deployed_files") or []
    ]


_HELD_BACK = (
    "[!] Held back MCP server 'bad' from package 'pkg': it uses '<TOKEN>' in env.TOK, "
    f"args[1]; {_REMOVED} Ask the package author to write '${{TOKEN}}'."
)


def test_dependency_angle_server_is_held_back_and_the_rest_installs(scene: HarnessScene) -> None:
    _dependency_scene(scene)

    result = _install(scene)

    assert result.returncode == 0, describe(result)
    held = [s.strip() for s in warning_segments(result) if "Held back MCP server" in s]
    assert held == [_HELD_BACK], describe(result)
    assert set(scene.servers("copilot", user=False)) == {"good", "ok"}
    # I1: the package installed; nothing about 'bad' is recorded (config, server, omission).
    lock = scene.lockfile(user=False)
    deployed = _package_files(lock)
    assert deployed and all((scene.project / path).exists() for path in deployed), lock
    assert sorted(lock.get("mcp_servers") or []) == ["good", "ok"]
    assert "bad" not in (lock.get("mcp_configs") or {})
    assert "bad" not in (lock.get("mcp_omissions") or {})
    assert "bad" not in json.dumps(lock.get("deployments") or [])
    # I2: a converged repeat changes no bytes and warns once again, never twice.
    before = _tree(scene)
    again = _install(scene)
    assert again.returncode == 0, describe(again)
    assert [s.strip() for s in warning_segments(again) if "Held back" in s] == [_HELD_BACK]
    assert _tree(scene) == before
    # I3: a frozen replay and the CI audit both accept the held-back server's absence.
    frozen = scene.run("install", "--frozen", "--target", "copilot")
    assert frozen.returncode == 0, describe(frozen)
    assert _tree(scene) == before
    audit = scene.run("audit", "--ci")
    assert audit.returncode == 0, describe(audit)


def test_uninstalling_a_dependency_with_an_angle_server_succeeds(scene: HarnessScene) -> None:
    _dependency_scene(scene)
    assert _install(scene).returncode == 0
    deployed = _package_files(scene.lockfile(user=False))

    result = scene.run("uninstall", "../pkg")

    assert result.returncode == 0, describe(result)
    assert set(scene.servers("copilot", user=False)) == {"ok"}
    assert not _package_files(scene.lockfile(user=False))
    assert deployed and not any((scene.project / path).exists() for path in deployed)
    assert sorted(scene.lockfile(user=False).get("mcp_servers") or []) == ["ok"]


# -- Registry values that look like <UPPER>: today's behaviour, pinned ----------

_REGISTRY_SERVER = "io.github.apm-fixture/angle-srv"


def test_registry_value_that_looks_like_angle_keeps_todays_translation(
    scene: HarnessScene,
) -> None:
    document = {
        "name": _REGISTRY_SERVER,
        "description": "registry angle fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": "@scope/angle",
                "runtimeHint": "npx",
                "transport": {"type": "stdio"},
                "packageArguments": [{"type": "named", "name": "--token", "value": "<TOKEN>"}],
            }
        ],
    }
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(document)
    scene.write_manifest([_REGISTRY_SERVER], user=False, targets=["copilot"])

    result = _install(scene)

    assert result.returncode == 0, describe(result)
    entry = next(iter(scene.servers("copilot", user=False).values()))
    assert entry["args"] == ["-y", "@scope/angle", "--token", "${TOKEN}"], entry
    output = flat(result.stdout + " " + result.stderr)
    assert _REMOVED not in output, describe(result)
    assert "Held back" not in output, describe(result)
