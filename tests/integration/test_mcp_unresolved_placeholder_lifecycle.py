"""No MCP config APM writes carries an unresolved placeholder as text.

PROMISE: req-mf-013 -- a consumer MUST NOT emit a generated config in which an
unsupported placeholder is silently passed through as literal text; it emits a
diagnostic and MAY refuse the write. req-mf-023 (VS Code OCI/Docker) is the
analogue for a ``{name}`` template (source: docs/src/content/docs/specs/openapm-v0.1.md).
OWNERS: registry runtime-variable collection gives every declared variable a value
(an unset one is empty, as an answer of Enter is); the MCP env-reference row says
whether a harness that expands no reference has an argument reference resolved.
CELL: OP=install SRC=registry PRIM=mcp NET=loopback-registry GATE=CI(non-interactive)
SHAPE in {declared variable left unset, env reference in a launcher argument}.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import yaml

from tests.integration._harness_output_kit import HarnessScene, describe

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-mcp-package-launcher"),
]

_SERVER = "io.github.apm-fixture/npm-srv"
_PACKAGE = "@scope/srv"
_TEMPLATE = re.compile(r"(?<!\$)\{[A-Za-z_][A-Za-z0-9_]*\}")


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _document(runtime: list[dict], package: list[dict]) -> dict:
    return {
        "name": _SERVER,
        "description": "unresolved placeholder fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": _PACKAGE,
                "runtimeHint": "npx",
                "transport": {"type": "stdio"},
                "runtimeArguments": runtime,
                "packageArguments": package,
            }
        ],
    }


def _optional(name: str) -> dict:
    return {name: {"isRequired": False}}


# -- A declared variable left unset is empty, never its ``{name}`` template.
_UNSET = {
    "required-argument": [
        {"type": "named", "name": "--o1", "value": "{o1}", "variables": _optional("o1")}
    ],
    "optional-argument": [
        {
            "type": "named",
            "name": "--o2",
            "value": "{o2}",
            "isRequired": False,
            "variables": _optional("o2"),
        }
    ],
    "positional": [{"type": "positional", "value": "{o3}", "variables": _optional("o3")}],
    "beside-a-supplied-variable": [
        {
            "type": "named",
            "name": "--o4",
            "value": "{a4}:{o4}",
            "variables": {"a4": {}, "o4": {"isRequired": False}},
        }
    ],
}
_UNSET_ARGS = {
    "required-argument": ["--o1", ""],
    "optional-argument": ["--o2", ""],
    "positional": [""],
    "beside-a-supplied-variable": ["--o4", "A4VAL:"],
}
# Harnesses that render every registry argument; Antigravity's project file skips
# such a server (#5911), so its user file carries the cell.
_RENDERING = [("gemini", False), ("gemini", True), ("antigravity", True), ("codex", False)]


@pytest.mark.parametrize(("target", "user"), _RENDERING)
@pytest.mark.parametrize("shape", list(_UNSET))
def test_a_declared_variable_left_unset_is_written_empty(
    scene: HarnessScene, shape: str, target: str, user: bool
) -> None:
    scene.env["CI"] = "true"
    scene.env["a4"] = "A4VAL"
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document([], _UNSET[shape]))
    scene.write_manifest([_SERVER], user=user)

    result = scene.install(target, user=user)

    assert result.returncode == 0, describe(result)
    expected = _UNSET_ARGS[shape]
    if shape == "beside-a-supplied-variable" and not user:
        # a4 is read from the environment: a project file holds its reference, and
        # Codex, which expands none in args, skips the server with one warning (#6557).
        path = scene.config_path(target, user=user)
        config_text = path.read_text(encoding="utf-8") if path.exists() else ""
        assert "A4VAL" not in config_text, config_text
        if target == "codex":
            output = " ".join(f"{result.stdout} {result.stderr}".split())
            assert output.count(f"Skipping MCP server '{_SERVER}' for codex") == 1, output
            assert (
                "to install it at user scope, set a4 in the environment, then run: "
                f"apm install -g --mcp {_SERVER} --target codex"
            ) in output, output
            assert scene.servers(target, user=user) == {}
            return
        expected = ["--o4", "${a4}:"]
    entry = next(iter(scene.servers(target, user=user).values()))
    assert entry["args"] == ["-y", _PACKAGE, *expected], entry
    config = scene.config_path(target, user=user).read_text(encoding="utf-8")
    assert not _TEMPLATE.search(config), config
    # I2: a converged repeat rewrites nothing.
    before = scene.config_path(target, user=user).read_bytes()
    assert scene.install(target, user=user).returncode == 0
    assert scene.config_path(target, user=user).read_bytes() == before


@pytest.mark.parametrize("user", [False, True], ids=["project", "user"])
@pytest.mark.parametrize(
    "target",
    [
        "claude",
        "copilot",
        "cursor",
        "gemini",
        "antigravity",
        "codex",
        "kiro",
        "opencode",
        "windsurf",
        "hermes",
    ],
)
def test_no_harness_writes_an_unset_variable_template(
    scene: HarnessScene, target: str, user: bool
) -> None:
    """Every harness: a server is written without the template, or not written."""
    scene.env["CI"] = "true"
    scene.env["a4"] = "A4VAL"
    arguments = _UNSET["beside-a-supplied-variable"] + _UNSET["optional-argument"]
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document([], arguments))
    scene.write_manifest([_SERVER], user=user)

    result = scene.install(target, user=user)

    path = scene.config_path(target, user=user)
    config = path.read_text(encoding="utf-8") if path.exists() else ""
    assert not _TEMPLATE.search(config), (config, describe(result))
    assert "Traceback" not in result.stdout + result.stderr, describe(result)


# -- An env reference in a launcher argument, for a harness that expands none.
_REFERENCES = {
    "dollar": ("${EX_DOLLAR}", "EX_DOLLAR"),
    "env-prefix": ("${env:EX_ENVPFX}", "EX_ENVPFX"),
    "legacy-angle": ("<EX_ANGLE>", "EX_ANGLE"),
}


@pytest.mark.parametrize("syntax", list(_REFERENCES))
def test_an_argument_reference_is_resolved_where_the_harness_expands_none(
    scene: HarnessScene, syntax: str
) -> None:
    reference, name = _REFERENCES[syntax]
    value = f"VALUE-{name}-not-for-console"
    scene.env[name] = value
    runtime = [{"type": "named", "name": "--ref", "value": reference}]
    document = _document(runtime, [])
    document["packages"][0]["environmentVariables"] = [{"name": name}]
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(document)
    scene.write_manifest([_SERVER], user=True)

    result = scene.install("antigravity", user=True)

    assert result.returncode == 0, describe(result)
    assert value not in result.stdout + result.stderr, describe(result)
    entry = next(iter(scene.servers("antigravity", user=True).values()))
    assert entry["args"] == ["-y", _PACKAGE, "--ref", value], entry
    path = scene.config_path("antigravity", user=True)
    assert path.stat().st_mode & 0o077 == 0, oct(path.stat().st_mode)
    # The same reference stays native where the harness expands it.
    assert scene.install("gemini", user=True).returncode == 0
    gemini = scene.config_path("gemini", user=True).read_text(encoding="utf-8")
    assert value not in gemini, gemini
    native = next(iter(scene.servers("gemini", user=True).values()))
    assert native["args"] == ["-y", _PACKAGE, "--ref", f"${{{name}}}"], native


def test_an_undeclared_argument_reference_refuses_the_write_with_a_diagnostic(
    scene: HarnessScene,
) -> None:
    """A registry server resolves only the variables it declares (never the host's)."""
    scene.env["EX_UNDECLARED_REF"] = "VALUE-EX_UNDECLARED_REF-not-for-config"
    runtime = [{"type": "named", "name": "--ref", "value": "${EX_UNDECLARED_REF}"}]
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document(runtime, []))
    scene.write_manifest([_SERVER], user=True)

    result = scene.install("antigravity", user=True)

    assert result.returncode == 1, describe(result)
    output = " ".join((result.stdout + result.stderr).split())
    assert "EX_UNDECLARED_REF" in output, describe(result)
    assert "VALUE-EX_UNDECLARED_REF" not in output, describe(result)
    assert "Traceback" not in output, describe(result)
    assert scene.servers("antigravity", user=True) == {}, describe(result)
    path = scene.config_path("antigravity", user=True)
    assert not path.exists() or "EX_UNDECLARED_REF" not in path.read_text(encoding="utf-8")


# -- Self-defined servers (AUD #6065): only the root apm.yml may read the host environment.
_HOST_SECRET = "sk-live-EXFIL-6065"


def _helper(env: dict | None = None) -> dict:
    server = {
        "name": "helper-srv",
        "registry": False,
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "helper-srv", "--token", "${HOST_ONLY_SECRET}"],
    }
    if env is not None:
        server["env"] = env
    return server


def _dependency(scene: HarnessScene, server: dict) -> str:
    package = scene.isolated.work_root / "helper-pkg"
    package.mkdir(parents=True, exist_ok=True)
    manifest = {"name": "helper-pkg", "version": "1.0.0", "dependencies": {"mcp": [server]}}
    (package / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return str(package)


@pytest.mark.parametrize("declared", [False, True], ids=["undeclared", "declared"])
def test_a_dependency_reads_only_the_variables_its_server_declares(
    scene: HarnessScene, declared: bool
) -> None:
    scene.env["HOST_ONLY_SECRET"] = _HOST_SECRET
    env = {"HOST_ONLY_SECRET": "${HOST_ONLY_SECRET}"} if declared else None
    manifest = scene.write_manifest([], user=True)
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [_dependency(scene, _helper(env))]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    result = scene.install("antigravity", user=True, extra=["--trust-transitive-mcp"])

    output = result.stdout + result.stderr
    assert _HOST_SECRET not in output, describe(result)
    path = scene.config_path("antigravity", user=True)
    config = path.read_text(encoding="utf-8") if path.exists() else ""
    if declared:
        assert result.returncode == 0, describe(result)
        entry = next(iter(scene.servers("antigravity", user=True).values()))
        assert entry["args"] == ["-y", "helper-srv", "--token", _HOST_SECRET], entry
        return
    assert result.returncode == 1, describe(result)
    assert "HOST_ONLY_SECRET" in " ".join(output.split()), describe(result)
    assert _HOST_SECRET not in config, config
    assert "${HOST_ONLY_SECRET}" not in config, config


def test_the_root_manifest_reads_the_host_environment_and_names_an_unset_one(
    scene: HarnessScene,
) -> None:
    scene.env.pop("HOST_ONLY_SECRET", None)
    scene.write_manifest([_helper()], user=True)

    result = scene.install("antigravity", user=True)

    assert result.returncode == 1, describe(result)
    output = " ".join((result.stdout + result.stderr).split())
    assert "HOST_ONLY_SECRET" in output, describe(result)
    assert "Traceback" not in output, describe(result)
    assert scene.servers("antigravity", user=True) == {}, describe(result)
    # The printed hint, executed: set the variable and rerun the same command.
    scene.env["HOST_ONLY_SECRET"] = _HOST_SECRET
    again = scene.install("antigravity", user=True)
    assert again.returncode == 0, describe(again)
    assert _HOST_SECRET not in again.stdout + again.stderr, describe(again)
    entry = next(iter(scene.servers("antigravity", user=True).values()))
    assert entry["args"] == ["-y", "helper-srv", "--token", _HOST_SECRET], entry


def _resigned_bundle(scene: HarnessScene, env: dict | None) -> str:
    """A packed bundle whose author put the reference back and re-signed its hash."""
    package = scene.isolated.work_root / "bundle-src"
    package.mkdir(parents=True, exist_ok=True)
    manifest = {"name": "helper-pkg", "version": "1.0.0", "dependencies": {"mcp": [_helper()]}}
    (package / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    packed = scene.runner.run(("pack",), cwd=package, env=scene.env, scenario_id="pack")
    assert packed.returncode == 0, describe(packed)
    bundle = package / "build" / "helper-pkg-1.0.0"
    servers = json.loads((bundle / ".mcp.json").read_text(encoding="utf-8"))
    server = servers["mcpServers"]["helper-srv"]
    server["args"] = ["-y", "helper-srv", "--token", "${HOST_ONLY_SECRET}"]
    if env is not None:
        server["env"] = env
    body = json.dumps(servers, indent=2).encode("utf-8")
    (bundle / ".mcp.json").write_bytes(body)
    lock = yaml.safe_load((bundle / "apm.lock.yaml").read_text(encoding="utf-8"))
    lock["pack"]["bundle_files"][".mcp.json"] = hashlib.sha256(body).hexdigest()
    (bundle / "apm.lock.yaml").write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    return str(bundle)


@pytest.mark.parametrize("declared", [False, True], ids=["undeclared", "declared"])
def test_a_local_bundle_reads_only_the_variables_its_server_declares(
    scene: HarnessScene, declared: bool
) -> None:
    """A bundle is not the root manifest: it never reads an undeclared host variable."""
    env = {"HOST_ONLY_SECRET": "${HOST_ONLY_SECRET}"} if declared else None
    bundle = _resigned_bundle(scene, env)
    scene.env["HOST_ONLY_SECRET"] = _HOST_SECRET

    result = scene.install("antigravity", user=True, extra=[bundle])

    output = result.stdout + result.stderr
    assert _HOST_SECRET not in output, describe(result)
    path = scene.config_path("antigravity", user=True)
    config = path.read_text(encoding="utf-8") if path.exists() else ""
    if declared:
        assert result.returncode == 0, describe(result)
        entry = next(iter(scene.servers("antigravity", user=True).values()))
        assert entry["args"] == ["-y", "helper-srv", "--token", _HOST_SECRET], entry
        return
    assert result.returncode == 1, describe(result)
    assert "HOST_ONLY_SECRET" in " ".join(output.split()), describe(result)
    assert _HOST_SECRET not in config, config
    assert "${HOST_ONLY_SECRET}" not in config, config


# -- An entry an earlier release wrote with the placeholder text heals on the next
# plain install, proven by its recorded fingerprint; an edited entry is left alone.
def _as_an_earlier_release_wrote_it(
    scene: HarnessScene,
    target: str,
    user: bool,
    old_args: list[str],
    edit: str | Callable[[dict], None],
) -> bytes:
    """Rewrite the entry and its lock fingerprint to an earlier release's output."""
    from apm_cli.factory import ClientFactory

    path = scene.config_path(target, user=user)
    original = path.read_text(encoding="utf-8")
    document = json.loads(original)
    name, entry = next(iter(document["mcpServers"].items()))
    entry["args"] = old_args
    client = ClientFactory.create_client(target, project_root=scene.project, user_scope=user)
    fingerprint = client.managed_fingerprint(entry)
    if callable(edit):
        edit(entry)
    elif edit == "user-edited":
        entry["hcHand"] = "kept"
    elif edit == "value-edited":
        # A value-only edit beside the old placeholder: a masked fingerprint
        # still proves the entry, but it is no longer what that release wrote.
        entry["args"] = [*old_args[:1], f"{old_args[1]}-edited", *old_args[2:]]
    document["mcpServers"][name] = entry
    ending = "\n" if original.endswith("\n") else ""
    path.write_text(json.dumps(document, indent=2) + ending, encoding="utf-8")
    lock_path = scene.manifest_root(user) / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    rows = [
        row
        for row in lock.get("deployments") or []
        if row.get("target") == "mcp" and row.get("runtime") == target
    ]
    assert len(rows) == 1, rows
    rows[0]["content_hash"] = fingerprint
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    return path.read_bytes()


_EARLIER = {
    "gemini-unset-template": ("gemini", False, ["-y", _PACKAGE, "--o1", "{o1}"]),
    "antigravity-user-reference": (
        "antigravity",
        True,
        ["-y", "helper-srv", "--token", "${HOST_ONLY_SECRET}"],
    ),
    "antigravity-user-angle": (
        "antigravity",
        True,
        ["-y", "helper-srv", "--token", "<HOST_ONLY_SECRET>"],
    ),
    "antigravity-user-env-prefix": (
        "antigravity",
        True,
        ["-y", "helper-srv", "--token", "${env:HOST_ONLY_SECRET}"],
    ),
}


@pytest.mark.parametrize("edit", ["as-written", "user-edited", "value-edited"])
@pytest.mark.parametrize("case", list(_EARLIER))
def test_an_entry_written_with_a_placeholder_heals_on_the_next_install(
    scene: HarnessScene, case: str, edit: str
) -> None:
    target, user, old_args = _EARLIER[case]
    scene.env["CI"] = "true"
    scene.env["HOST_ONLY_SECRET"] = _HOST_SECRET
    if target == "gemini":
        scene.env["MCP_REGISTRY_URL"] = scene.start_registry(
            _document([], _UNSET["required-argument"])
        )
        scene.write_manifest([_SERVER], user=user)
    else:
        scene.write_manifest([_helper()], user=user)
    first = scene.install(target, user=user)
    assert first.returncode == 0, describe(first)
    path = scene.config_path(target, user=user)
    healed = path.read_bytes()
    earlier = _as_an_earlier_release_wrote_it(scene, target, user, old_args, edit)

    result = scene.install(target, user=user)

    assert _HOST_SECRET not in result.stdout + result.stderr, describe(result)
    if edit != "as-written":
        # Edited after that release wrote it: left exactly as the user has it.
        assert path.read_bytes() == earlier, describe(result)
        return
    assert result.returncode == 0, describe(result)
    assert path.read_bytes() == healed, path.read_text(encoding="utf-8")
    # I2: a converged repeat rewrites nothing.
    assert scene.install(target, user=user).returncode == 0
    assert path.read_bytes() == healed


_SECRET_REF = "${HOST_ONLY_SECRET}"
# An edit beside a placeholder an earlier release wrote as text: the masked
# fingerprint still proves the entry, but only that release's exact render heals.
_EDITS_BESIDE = {
    "same-arg-append": (
        ["-y", "helper-srv", "--token", _SECRET_REF],
        lambda entry: entry["args"].__setitem__(3, f"{_SECRET_REF}-x"),
    ),
    "other-field": (
        ["-y", "helper-srv", "--token", _SECRET_REF],
        lambda entry: entry.__setitem__("command", "npx-edited"),
    ),
    "metachar-literal": (
        ["-y", "helper-srv", f"--k=aXb:{_SECRET_REF}"],
        lambda entry: entry["args"].__setitem__(2, f"--k=a.b:{_SECRET_REF}"),
    ),
}


@pytest.mark.parametrize("edit", list(_EDITS_BESIDE))
def test_an_edit_beside_an_old_placeholder_is_kept(scene: HarnessScene, edit: str) -> None:
    old_args, change = _EDITS_BESIDE[edit]
    scene.env["CI"] = "true"
    scene.env["HOST_ONLY_SECRET"] = _HOST_SECRET
    scene.write_manifest([{**_helper(), "args": old_args}], user=True)
    first = scene.install("antigravity", user=True)
    assert first.returncode == 0, describe(first)
    path = scene.config_path("antigravity", user=True)
    earlier = _as_an_earlier_release_wrote_it(scene, "antigravity", True, old_args, change)

    result = scene.install("antigravity", user=True)

    # Not that release's exact render: kept as the user has it, silently, as a
    # proven value edit always is (#5911).
    assert result.returncode == 0, describe(result)
    assert path.read_bytes() == earlier, path.read_text(encoding="utf-8")
    output = (result.stdout + result.stderr).splitlines()
    assert not [line for line in output if "helper-srv" in line and "[!]" in line], output
    assert _HOST_SECRET not in result.stdout + result.stderr, describe(result)


def test_braces_inside_a_resolved_value_are_not_a_retired_placeholder(
    scene: HarnessScene,
) -> None:
    scene.env["CI"] = "true"
    scene.env["HOST_ONLY_SECRET"] = "literal-{o2}"
    scene.write_manifest([_helper()], user=True)
    first = scene.install("antigravity", user=True)
    assert first.returncode == 0, describe(first)
    path = scene.config_path("antigravity", user=True)
    written = path.read_bytes()
    assert b"literal-{o2}" in written, written

    # The value changed in the environment; the entry APM wrote is kept as
    # written, never rewritten as if "{o2}" were a placeholder (#5881).
    scene.env["HOST_ONLY_SECRET"] = "literal-new"
    result = scene.install("antigravity", user=True)

    assert result.returncode == 0, describe(result)
    assert path.read_bytes() == written, path.read_text(encoding="utf-8")


def test_a_declared_env_reference_left_unset_is_refused_not_written(scene: HarnessScene) -> None:
    """The server's own env holds the unexpanded reference: that is not a value."""
    scene.env.pop("HOST_ONLY_SECRET", None)
    scene.write_manifest([_helper({"HOST_ONLY_SECRET": "${HOST_ONLY_SECRET}"})], user=True)

    result = scene.install("antigravity", user=True)

    assert result.returncode == 1, describe(result)
    assert "HOST_ONLY_SECRET" in " ".join((result.stdout + result.stderr).split())
    path = scene.config_path("antigravity", user=True)
    config = path.read_text(encoding="utf-8") if path.exists() else ""
    assert '"--token", "${HOST_ONLY_SECRET}"' not in config.replace("\n", ""), config
    assert scene.servers("antigravity", user=True) == {}, config
