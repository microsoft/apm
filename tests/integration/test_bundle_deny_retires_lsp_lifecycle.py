"""APMLifecycle: a deny retires an installed local bundle's LSP server (RA-041).

PROMISE: P-INV-I4 -- deny, revoke and tightening never widen what is deployed.
The LSP twin of RA-025, on the native plugin a local packed bundle installs as
for Claude: after ``apm deny <bundle path>``, ``apm audit --ci`` and ``apm
install --frozen`` both refuse the deployed server (I3, nothing written), the
``apm install`` the deny names retires it, and a reinstall of the bundle says
the server is denied, not merely awaiting approval.
"""

from __future__ import annotations

import json
import re

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.lifecycle.world.fixtures import (  # noqa: F401
    _world_dir,
    lifecycle_template,
    lifecycle_world,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I4"),
    pytest.mark.promise("P-INV-I3"),
]

_SERVER = "p-lsp-pyright"


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _apm(world: World, *args: str) -> CommandResult:
    return driver.run(world, list(args), entry_point=driver.driver_command("binary"))


def _ok(world: World, *args: str) -> CommandResult:
    result = _apm(world, *args)
    assert result.returncode == 0, _evidence(result)
    return result


def _lsp_bundle(world: World) -> str:
    """Pack a local bundle whose only executable is one LSP server."""
    author = world.root / "authored" / "p-lsp"
    author.mkdir(parents=True)
    (author / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "p-lsp",
                "version": "1.0.0",
                "description": "lsp bundle",
                "license": "MIT",
                "targets": ["claude"],
                "dependencies": {},
            }
        ),
        encoding="utf-8",
    )
    server = {"command": "pyright-langserver", "args": ["--stdio"]}
    server["extensionToLanguage"] = {".py": "python"}
    (author / ".lsp.json").write_text(json.dumps({_SERVER: server}) + "\n", encoding="ascii")
    runner = ApmLifecycleRunner(driver.driver_command("binary"), timeout_seconds=180)
    packed = runner.run(("pack",), cwd=author, env=world.env, scenario_id="lsp-bundle-pack")
    assert packed.returncode == 0, _evidence(packed)
    (bundle,) = [path for path in (author / "build").iterdir() if path.is_dir()]
    return bundle.as_posix()


def _state(world: World) -> dict[str, bytes]:
    root = world.project
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not {".git"} & set(path.relative_to(root).parts)
    }


def _lsp_deployed(world: World) -> list[str]:
    root = world.project
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file()
        and not {"apm_modules", ".git", ".apm"} & set(path.relative_to(root).parts)
        and path.name not in ("apm.yml", "apm.lock.yaml")
        and _SERVER in path.read_text(encoding="utf-8", errors="replace")
    )


def test_deny_then_install_retires_the_bundle_lsp_server(
    lifecycle_world: World,  # noqa: F811
) -> None:
    world = lifecycle_world
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["targets"] = ["claude"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    bundle = _lsp_bundle(world)

    # Not yet approved, the bundle takes main's route: its server skipped, the
    # exact-content key printed; approving that key makes the next install native.
    first = _apm(world, "install", bundle)
    keys = set(re.findall(r"apm approve '([^']+)'", first.stdout + first.stderr))
    assert len(keys) == 1, _evidence(first)
    assert _lsp_deployed(world) == [], _evidence(first)
    _ok(world, "approve", keys.pop())
    _ok(world, "install", bundle)
    assert _lsp_deployed(world), "the approved bundle LSP server must deploy"

    denied = _ok(world, "deny", bundle)
    hint = " ".join(f"{denied.stdout} {denied.stderr}".split())
    assert "Run 'apm install'" in hint, _evidence(denied)

    # I3: before the install, audit --ci and --frozen both refuse the server.
    before = _state(world)
    audit = _apm(world, "audit", "--ci")
    assert audit.returncode == 1, _evidence(audit)
    frozen = _apm(world, "install", "--frozen")
    assert frozen.returncode == 1, _evidence(frozen)
    frozen_text = " ".join(f"{frozen.stdout} {frozen.stderr}".split())
    # The native route judges the plugin's recorded decision as a whole.
    assert "records an executables decision the gate no longer makes" in frozen_text, _evidence(
        frozen
    )
    assert "apm install" in frozen_text, _evidence(frozen)
    assert _state(world) == before, "a refused --frozen changed durable state"

    # The deny's hinted command retires the server; then both commands pass.
    retired = _ok(world, "install")
    assert _lsp_deployed(world) == [], _evidence(retired)
    _ok(world, "install", "--frozen")
    _ok(world, "audit", "--ci")
    again = _ok(world, "install", bundle)
    assert "declaring package is denied" in " ".join((again.stdout + again.stderr).split()), (
        _evidence(again)
    )
    assert _lsp_deployed(world) == [], _evidence(again)


def _deployed_with(world: World, marker: str) -> list[str]:
    root = world.project
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file()
        and not {"apm_modules", ".git", ".apm"} & set(path.relative_to(root).parts)
        and path.name not in ("apm.yml", "apm.lock.yaml")
        and marker in path.read_text(encoding="utf-8", errors="replace")
    )


@pytest.mark.parametrize("kind", ["lsp", "hooks"])
def test_a_deny_on_the_bundle_path_wins_over_an_allow_on_its_content_key(
    lifecycle_world: World,  # noqa: F811
    kind: str,
) -> None:
    """Both keys name the same bundle bytes, so a hand-written deny on the path key
    beats the exact-content allow: audit --ci and --frozen refuse, the install
    retires, and approving the content key lifts that deny and deploys again."""
    world = lifecycle_world
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["targets"] = ["claude"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    if kind == "lsp":
        bundle, marker = _lsp_bundle(world), _SERVER
    else:
        bundle, marker = world.packages["p-exec:bundle"].spec, "echo p-exec"
    first = _apm(world, "install", bundle)
    keys = set(re.findall(r"apm approve '([^']+)'", first.stdout + first.stderr))
    assert len(keys) == 1, _evidence(first)
    content_key = keys.pop()
    assert _ok(world, "approve", content_key).returncode == 0
    assert _ok(world, "install", bundle).returncode == 0
    assert _deployed_with(world, marker), "the approved bundle must deploy natively"

    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row,) = [d for d in lock["dependencies"] if d.get("local_path") == bundle]
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    assert content_key in data["executables"]["allow"], data
    types = ("hooks", "mcp", "lsp", "bin", "canvas")
    data["executables"]["deny"] = {f"{bundle}#{row['version']}": dict.fromkeys(types, True)}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    before = _state(world)
    audit = _apm(world, "audit", "--ci")
    assert audit.returncode == 1, _evidence(audit)
    frozen = _apm(world, "install", "--frozen")
    assert frozen.returncode == 1, _evidence(frozen)
    assert _state(world) == before, "a refused --frozen changed durable state"
    retired = _apm(world, "install")
    assert retired.returncode == 0, _evidence(retired)
    assert _deployed_with(world, marker) == [], _evidence(retired)
    refrozen = _apm(world, "install", "--frozen")
    assert refrozen.returncode == 0, _evidence(refrozen)
    reaudit = _apm(world, "audit", "--ci")
    assert reaudit.returncode == 0, _evidence(reaudit)

    lifted = _apm(world, "approve", content_key)
    assert lifted.returncode == 0, _evidence(lifted)
    assert f"Cleared deny for {bundle}#{row['version']}" in lifted.stdout, _evidence(lifted)
    assert "deny" not in yaml.safe_load(manifest.read_text(encoding="utf-8"))["executables"]
    again = _apm(world, "install")
    assert again.returncode == 0, _evidence(again)
    assert _deployed_with(world, marker), _evidence(again)
    assert _apm(world, "audit", "--ci").returncode == 0


@pytest.mark.parametrize("kind", ["lsp", "hooks"])
def test_approving_a_denied_bundle_by_path_lifts_every_deny_its_deny_wrote(
    lifecycle_world: World,  # noqa: F811
    kind: str,
) -> None:
    """``apm deny <path>`` denies the path and the exact-content key of the same
    bytes; ``apm approve <path>`` lifts both in that store, so the next install
    deploys again and audit --ci passes (approve never reports success without
    effect)."""
    world = lifecycle_world
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["targets"] = ["claude"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    if kind == "lsp":
        bundle, marker = _lsp_bundle(world), _SERVER
    else:
        bundle, marker = world.packages["p-exec:bundle"].spec, "echo p-exec"
    first = _apm(world, "install", bundle)
    keys = set(re.findall(r"apm approve '([^']+)'", first.stdout + first.stderr))
    assert len(keys) == 1, _evidence(first)
    content_key = keys.pop()
    assert _apm(world, "approve", content_key).returncode == 0
    assert _apm(world, "install", bundle).returncode == 0
    assert _deployed_with(world, marker), "the approved bundle must deploy natively"

    denied = _apm(world, "deny", bundle)
    assert denied.returncode == 0, _evidence(denied)
    stored = yaml.safe_load(manifest.read_text(encoding="utf-8"))["executables"]
    assert content_key in stored["deny"], stored
    retired = _apm(world, "install")
    assert retired.returncode == 0, _evidence(retired)
    assert _deployed_with(world, marker) == [], _evidence(retired)

    lifted = _apm(world, "approve", bundle)
    assert lifted.returncode == 0, _evidence(lifted)
    assert f"Cleared deny for {content_key}" in lifted.stdout, _evidence(lifted)
    stored = yaml.safe_load(manifest.read_text(encoding="utf-8"))["executables"]
    assert not stored.get("deny"), stored
    again = _apm(world, "install")
    assert again.returncode == 0, _evidence(again)
    assert _deployed_with(world, marker), _evidence(again)
    audit = _apm(world, "audit", "--ci")
    assert audit.returncode == 0, _evidence(audit)
