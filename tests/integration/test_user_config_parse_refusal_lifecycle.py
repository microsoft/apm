"""APM never rewrites a user-owned hook or MCP config it cannot parse (#5596).

PROMISE: P-LAW-ownership.preserve_unowned -- merge and cleanup change only
APM-owned state: a user-owned config that exists but is not valid JSON (or
TOML for Codex) is refused by name with the parse position, the command
exits non-zero, and every byte of the project (apm.yml, lockfile, deployed
tree and the user file) is unchanged. A leading UTF-8 byte order mark on a
JSON config is valid input: the merge keeps the BOM and the user's keys
(source: https://github.com/microsoft/apm/issues/5596#issuecomment-7285416422).
PROMISES (refusals): P-LAW-transaction.failed_command_preserves_state and
P-LAW-outcome.status_matches_state -- a refused command exits 1 and changes nothing.
CELLS: OP={install,uninstall} SRC=local PRIM=hook(merged) SCOPE={project,user}
TGT=every merge hook target DEPLOYED={none,owned} CONFIG={trailing-comma,truncated,bom};
OP=install PRIM=mcp(self-defined) TGT={copilot,claude,cursor,codex}
CONFIG={trailing-comma,bom,toml-error}.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, tree_digest, write
from tests.integration.test_intellij_mcp_config_lifecycle import (
    _SERVER_URL,
    _create_environment,
    _intellij_paths,
    _json_bytes,
    _runner,
    _write_consumer,
    _write_mcp_package,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-LAW-outcome.status_matches_state",
    ),
]

BOM = "\ufeff"
_HOOK = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo h"}]}
_USER_KEYS = {"permissions": {"allow": ["Bash(ls)"]}, "model": "opus"}
_TRAILING_COMMA = '{\n  "permissions": {"allow": ["Bash(ls)"]},\n  "model": "opus",\n}\n'
_TRUNCATED = '{\n  "permissions": {"allow": ["Bash(ls)"]},\n  "model": "op'
# Derived, never hardcoded: every target whose hooks merge into a shared config.
_HOOK_CONFIGS = {
    name: f"{KNOWN_TARGETS[name].root_dir}/{config.config_filename}"
    for name, config in _MERGE_HOOK_TARGETS.items()
}


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _hook_world(tmp_path: Path, apm_binary_path: Path, target: str) -> ReplayWorld:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.project / "vendor" / "h"
    write(package / "apm.yml", "name: h\nversion: 1.0.0\n")
    write(package / ".apm" / "hooks" / "h.json", json.dumps({"hooks": {"PreToolUse": [_HOOK]}}))
    (world.project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True, exist_ok=True)
    _hook_manifest(world, target, ["h"])
    return world


def _hook_manifest(world: ReplayWorld, target: str, names: list[str]) -> None:
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"apm": [f"./vendor/{name}" for name in names]},
            "executables": {"allow": {f"./vendor/{name}": {"hooks": True} for name in names}},
        },
        world.project / "apm.yml",
    )


def _assert_refused(
    result, shown: str, position: str, before: dict[str, bytes], world, op: str = "install"
) -> None:
    text = _text(result)
    # Class 1 (R132r-x): requested content cannot be delivered; one exit (I8).
    assert result.returncode == 1, text
    assert "Traceback" not in text, text
    assert text.count(f"Refusing to change {shown}: it is not ") == 1, text
    assert position in text, text
    assert f"Fix or remove {shown}, then re-run." in text, text
    assert text.isascii(), text
    # Full-state oracle: apm.yml, lockfile, deployed tree and user file bytes.
    assert tree_digest(world.project) == before, f"state changed after a refused {op}: {text}"


def _assert_kept_by_name(result, shown: str, position: str) -> None:
    """Housekeeping refusal (R132r class 3): exit 0 and exactly ONE [!] line that names
    the file and carries both the parse position and the remedy."""
    text = _text(result)
    assert result.returncode == 0, text
    assert "Traceback" not in text and text.isascii(), text
    assert text.count(f"Refusing to change {shown}: it is not valid JSON (") == 1, text
    # One warning line ([!], optional [package] prefix), wrapped lines joined.
    line = re.compile(
        r"\[!\] (?:\[[^\]]*\] )?"
        + re.escape(f"Refusing to change {shown}: it is not valid JSON ({position}:")
        + r"[^)]*\)\. "
        + re.escape(f"APM left the file unchanged. Fix or remove {shown}, then re-run.")
    )
    assert len(line.findall(text)) == 1, text


@pytest.mark.parametrize(
    ("target", "content", "position"),
    [
        *[(name, _TRAILING_COMMA, "line 4 column 1") for name in sorted(_HOOK_CONFIGS)],
        ("claude", _TRUNCATED, "line 3 column 12"),
        ("claude", "[]\n", "root: found an array"),
    ],
    ids=[
        *[f"{name}-trailing-comma" for name in sorted(_HOOK_CONFIGS)],
        "claude-truncated",
        "claude-array-root",
    ],
)
def test_merge_refuses_an_unparseable_hook_config_by_name(
    tmp_path: Path, apm_binary_path: Path, target: str, content: str, position: str
) -> None:
    """A deployed hook config the user broke is refused, never rewritten."""
    world = _hook_world(tmp_path, apm_binary_path, target)
    world.apm("install")
    config = world.project / _HOOK_CONFIGS[target]
    deployed = config.read_text(encoding="utf-8")
    config.write_text(content, encoding="utf-8")
    before = tree_digest(world.project)

    result = world.apm("install", expect=None)

    _assert_refused(result, _HOOK_CONFIGS[target], position, before, world)
    # The printed remedy: fix the file, keeping the user's own content, then rerun.
    fixed, user_marker = _with_user_content(json.loads(deployed), target)
    config.write_text(json.dumps(fixed, indent=2) + "\n", encoding="utf-8")
    world.apm("install")
    rerun = config.read_text(encoding="utf-8")
    assert "echo h" in rerun and user_marker in rerun, rerun


def _with_user_content(document: dict, target: str) -> tuple[dict, str]:
    """The deployed document plus user-owned content the target accepts, and its marker."""
    if target == "cursor":
        # Cursor's hooks.json allows no foreign top-level key: the user owns a hook entry.
        hooks = document["hooks"]
        event = sorted(hooks)[0]
        user_entry = json.loads(json.dumps(hooks[event][0]).replace("echo h", "echo user-own"))
        user_entry.pop("_apm_source", None)
        hooks[event].append(user_entry)
        return document, "echo user-own"
    return {**document, "model": "opus"}, '"model": "opus"'


def test_merge_keeps_a_bom_and_the_user_keys(tmp_path: Path, apm_binary_path: Path) -> None:
    """A BOM-prefixed settings.json is valid input: the hook merges, BOM and keys stay."""
    world = _hook_world(tmp_path, apm_binary_path, "claude")
    settings = world.project / ".claude" / "settings.json"
    settings.write_text(BOM + json.dumps(_USER_KEYS, indent=2) + "\n", encoding="utf-8")

    world.apm("install")

    text = settings.read_text(encoding="utf-8")
    assert text.startswith(BOM), text[:20]
    merged = json.loads(text[1:])
    assert {key: merged[key] for key in _USER_KEYS} == _USER_KEYS
    assert "echo h" in json.dumps(merged["hooks"])
    converged = tree_digest(world.project)
    world.apm("install")
    assert tree_digest(world.project) == converged
    # The audit's content-integrity and ownership readers accept the BOM too (#5596).
    world.audit_clean()
    # ...and still catch an edit of APM's entry in that BOM-prefixed file.
    settings.write_text(text.replace("echo h", "echo edited"), encoding="utf-8")
    edited = world.apm("audit", "--ci", "--no-policy", "--no-fail-fast", expect=None)
    assert edited.returncode == 1, _text(edited)
    assert ".claude/settings.json" in _text(edited) and "Traceback" not in _text(edited)


def _deploy_then_drop(
    tmp_path: Path, apm_binary_path: Path, drop: str = "package"
) -> tuple[ReplayWorld, Path, dict]:
    """Deploy the hook, then drop the package (orphan) or only its hook file (unshipped)."""
    world = _hook_world(tmp_path, apm_binary_path, "claude")
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    deployed = json.loads(settings.read_text(encoding="utf-8"))
    assert "echo h" in json.dumps(deployed)
    if drop == "package":
        _hook_manifest(world, "claude", [])
    else:
        (world.project / "vendor" / "h" / ".apm" / "hooks" / "h.json").unlink()
    return world, settings, {**_USER_KEYS, **deployed}


def test_cleanup_keeps_a_bom_and_the_user_keys(tmp_path: Path, apm_binary_path: Path) -> None:
    """Stale-hook cleanup reads a BOM-prefixed config and writes the BOM back."""
    world, settings, document = _deploy_then_drop(tmp_path, apm_binary_path)
    settings.write_text(BOM + json.dumps(document, indent=2) + "\n", encoding="utf-8")

    world.apm("install")

    text = settings.read_text(encoding="utf-8")
    assert text.startswith(BOM), text[:20]
    assert "echo h" not in text
    cleaned = json.loads(text[1:])
    assert {key: cleaned[key] for key in _USER_KEYS} == _USER_KEYS


@pytest.mark.parametrize("drop", ["package", "hooks"], ids=["orphan", "unshipped"])
def test_cleanup_refuses_an_unparseable_hook_config_by_name(
    tmp_path: Path, apm_binary_path: Path, drop: str
) -> None:
    """Stale-hook cleanup never treats a broken config as empty or rewrites it.

    Retiring entries a package no longer ships is housekeeping, so the shipped
    exit code stays 0 (R132r): the config and its ownership record keep their
    bytes and one [!] line names the file and the parse position.
    """
    world, settings, document = _deploy_then_drop(tmp_path, apm_binary_path, drop)
    broken = json.dumps(document, indent=2)[:-2] + ",\n}\n"
    settings.write_text(broken, encoding="utf-8")
    sidecar = settings.with_name("apm-hooks.json")
    kept = {path: path.read_bytes() for path in (settings, sidecar)}

    result = world.apm("install", expect=None)

    _assert_kept_by_name(result, ".claude/settings.json", f"line {broken.count(chr(10))} column 1")
    assert {path: path.read_bytes() for path in kept} == kept
    settings.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    world.apm("install")
    cleaned = json.loads(settings.read_text(encoding="utf-8"))
    assert "echo h" not in json.dumps(cleaned)
    assert {key: cleaned[key] for key in _USER_KEYS} == _USER_KEYS


def test_uninstall_refuses_an_unparseable_hook_config_by_name(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The uninstall engine refuses a broken config like install cleanup does."""
    world = _hook_world(tmp_path, apm_binary_path, "claude")
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    settings.write_text(_TRAILING_COMMA, encoding="utf-8")
    before = tree_digest(world.project)

    result = world.apm("uninstall", "./vendor/h", expect=None)

    # The #5593 preflight refuses through the parse owner (#5677 fc7273cf), so the
    # user is told WHY: never misnamed as a linked config (I9).
    _assert_refused(result, ".claude/settings.json", "line 4 column 1", before, world, "uninstall")
    text = _text(result)
    assert "Preserved managed hook path" not in text, text
    assert "linked hook config" not in text, text


def test_uninstall_names_an_unparseable_and_a_linked_hook_config_in_one_refusal(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """One preflight block names each refused config once, whatever the reason (#5609)."""
    world = _hook_world(tmp_path, apm_binary_path, "claude")
    (world.project / KNOWN_TARGETS["gemini"].root_dir).mkdir(exist_ok=True)
    manifest = load_yaml(world.project / "apm.yml")
    manifest["targets"] = ["claude", "gemini"]
    dump_yaml(manifest, world.project / "apm.yml")
    world.apm("install")
    (world.project / ".claude" / "settings.json").write_text(_TRAILING_COMMA, encoding="utf-8")
    linked = world.project / _HOOK_CONFIGS["gemini"]
    outside = tmp_path / "outside-hooks.json"
    outside.write_bytes(linked.read_bytes())
    linked.unlink()
    linked.symlink_to(outside)
    before = tree_digest(world.project)
    kept = outside.read_bytes()

    result = world.apm("uninstall", "./vendor/h", expect=None)

    text = _text(result)
    assert result.returncode == 1, text
    assert text.count("Refusing to change .claude/settings.json: it is not ") == 1, text
    assert text.count("Preserved managed hook path: ") == 1, text
    assert text.count(f"Preserved managed hook path: {_HOOK_CONFIGS['gemini']}") == 1, text
    assert text.count("Uninstall refused before any change.") == 1, text
    assert text.count("Repair each hook config named above") == 1, text
    assert tree_digest(world.project) == before
    assert outside.read_bytes() == kept


def _user_state(home: Path, config_root: Path) -> dict[str, bytes]:
    """User manifest, user lockfile and the harness tree, byte for byte."""
    state = {f"claude/{key}": value for key, value in tree_digest(home / ".claude").items()}
    for name in ("apm.yml", "apm.lock.yaml"):
        if (config_root / name).is_file():
            state[name] = (config_root / name).read_bytes()
    return state


def test_user_scope_merge_refuses_an_unparseable_hook_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """-g refuses ~/.claude/settings.json by name; the user state stays byte-for-byte."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "h"
    write(package / "apm.yml", "name: h\nversion: 1.0.0\n")
    write(package / ".apm" / "hooks" / "h.json", json.dumps({"hooks": {"PreToolUse": [_HOOK]}}))
    home, config_root = world.isolated.home, world.isolated.config_root
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
            "executables": {"allow": {str(package): {"hooks": True}}},
        },
        config_root / "apm.yml",
    )
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    world.apm("install", "-g", cwd=home)
    settings = home / ".claude" / "settings.json"
    settings.write_text(_TRAILING_COMMA, encoding="utf-8")
    before = _user_state(home, config_root)

    result = world.apm("install", "-g", cwd=home, expect=None)

    text, compact = _text(result), _compact(result)
    assert result.returncode == 1, text
    # Named by its full path, never relative to a harness root.
    assert compact.count(f"Refusingtochange{settings}:itisnotvalidJSON") == 1, text
    assert "line 4 column 1" in text and "Traceback" not in text, text
    assert _user_state(home, config_root) == before, text


def _mcp_world(tmp_path: Path, apm_binary_path: Path, target: str) -> ReplayWorld:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {
                "mcp": [
                    {
                        "name": "apm-srv",
                        "registry": False,
                        "transport": "stdio",
                        "command": "echo",
                        "args": ["hello"],
                    }
                ]
            },
        },
        world.project / "apm.yml",
    )
    return world


_MCP_TRAILING_COMMA = (
    '{\n  "mcpServers": {\n    "user-srv": {"type": "stdio", "command": "mine"},\n  }\n}\n'
)
_CODEX_BROKEN = '# personal\nmodel = "gpt-5"\n[mcp_servers.personal\ncommand = "custom"\n'


@pytest.mark.parametrize(
    ("target", "relative", "content", "position"),
    [
        ("copilot", ".mcp.json", _MCP_TRAILING_COMMA, "line 4 column 3"),
        ("claude", ".mcp.json", _MCP_TRAILING_COMMA, "line 4 column 3"),
        ("cursor", ".cursor/mcp.json", _MCP_TRAILING_COMMA, "line 4 column 3"),
        ("codex", ".codex/config.toml", _CODEX_BROKEN, "line 3"),
        ("copilot", ".mcp.json", "[]\n", "it is not a JSON object (root: found an array)"),
    ],
    ids=["copilot-json", "claude-json", "cursor-json", "codex-toml", "copilot-array-root"],
)
def test_mcp_merge_refuses_an_unparseable_config_by_name(
    tmp_path: Path,
    apm_binary_path: Path,
    target: str,
    relative: str,
    content: str,
    position: str,
) -> None:
    """An MCP config APM merges into is refused with its parse position, bytes unchanged."""
    world = _mcp_world(tmp_path, apm_binary_path, target)
    config = world.project / relative
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(content, encoding="utf-8")
    before = tree_digest(world.project)

    result = world.apm("install", expect=None)

    _assert_refused(result, relative, position, before, world)


def test_mcp_merge_keeps_a_bom_and_the_user_servers(tmp_path: Path, apm_binary_path: Path) -> None:
    """A BOM-prefixed MCP JSON config merges and keeps the BOM and user servers."""
    world = _mcp_world(tmp_path, apm_binary_path, "copilot")
    config = world.project / ".mcp.json"
    user = {"mcpServers": {"user-srv": {"type": "stdio", "command": "mine"}}, "x-user": 1}
    config.write_text(BOM + json.dumps(user, indent=2) + "\n", encoding="utf-8")

    world.apm("install")

    text = config.read_text(encoding="utf-8")
    assert text.startswith(BOM), text[:20]
    merged = json.loads(text[1:])
    assert merged["x-user"] == 1
    assert merged["mcpServers"]["user-srv"] == user["mcpServers"]["user-srv"]
    assert "apm-srv" in merged["mcpServers"]


def _user_mcp_world(tmp_path: Path, apm_binary_path: Path, target: str, servers: list[dict]):
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"mcp": servers},
        },
        world.isolated.config_root / "apm.yml",
    )
    return world


_APM_SRV = {
    "name": "apm-srv",
    "registry": False,
    "transport": "stdio",
    "command": "echo",
    "args": ["hello"],
}


def _compact(result) -> str:
    """Output with every whitespace run removed, so a wrapped long path still matches."""
    return "".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize(
    ("target", "relative"),
    [("cursor", ".cursor/mcp.json"), ("copilot", ".copilot/mcp-config.json")],
    ids=["cursor", "copilot"],
)
def test_user_scope_mcp_remove_names_the_full_config_path(
    tmp_path: Path, apm_binary_path: Path, target: str, relative: str
) -> None:
    """Removing a server from a broken user MCP config names its full path, as install does."""
    world = _user_mcp_world(tmp_path, apm_binary_path, target, [_APM_SRV])
    home = world.isolated.home
    config = home / relative
    config.parent.mkdir(parents=True, exist_ok=True)
    world.apm("install", "-g", cwd=home)
    assert "apm-srv" in config.read_text(encoding="utf-8")
    broken = config.read_text(encoding="utf-8").rstrip().rstrip("}").rstrip() + ",\n}\n"
    config.write_text(broken, encoding="utf-8")
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": [target]},
        world.isolated.config_root / "apm.yml",
    )
    before = _user_state(home, world.isolated.config_root) | {"config": config.read_bytes()}

    result = world.apm("install", "-g", cwd=home, expect=None)

    compact = _compact(result)
    assert result.returncode == 1, _text(result)
    assert f"Refusingtochange{config}:itisnotvalidJSON(line" in compact, _text(result)
    assert "Traceback" not in compact, _text(result)
    assert config.read_text(encoding="utf-8") == broken
    assert _user_state(home, world.isolated.config_root) | {"config": config.read_bytes()} == before


def test_user_scope_codex_toml_refusal_is_one_line_without_a_none_tail(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A broken ~/.codex/config.toml ends in one named refusal and exit 1, no NoneType tail."""
    world = _user_mcp_world(tmp_path, apm_binary_path, "codex", [_APM_SRV])
    home = world.isolated.home
    config = home / ".codex" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(_CODEX_BROKEN, encoding="utf-8")

    result = world.apm("install", "-g", cwd=home, expect=None)

    compact = _compact(result)
    assert result.returncode == 1, _text(result)
    assert compact.count("Refusingtochange") == 1, _text(result)
    assert f"Refusingtochange{config}:itisnotvalidTOML(line3" in compact, _text(result)
    assert "NoneType" not in compact and "Traceback" not in compact, _text(result)
    assert config.read_text(encoding="utf-8") == _CODEX_BROKEN


def test_cursor_hook_config_directory_is_refused_by_name(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A .cursor/hooks.json directory is named with the special-file remedy only."""
    world = _hook_world(tmp_path, apm_binary_path, "cursor")
    config = world.project / ".cursor" / "hooks.json"
    config.mkdir()
    before = tree_digest(world.project)

    result = world.apm("install", expect=None)

    text = _text(result)
    assert result.returncode == 1, text
    assert (
        "Refusing to merge hooks into a config that is not a regular file: .cursor/hooks.json."
        in text
    ), text
    assert "Replace it with a regular file or remove it" in text, text
    assert "Cursor-native" not in text and "Traceback" not in text, text
    assert config.is_dir() and tree_digest(world.project) == before


def test_codex_mcp_servers_scalar_is_refused_by_name(tmp_path: Path, apm_binary_path: Path) -> None:
    """`mcp_servers = 5` is refused by name, with no internal error text."""
    world = _mcp_world(tmp_path, apm_binary_path, "codex")
    config = world.project / ".codex" / "config.toml"
    config.parent.mkdir(parents=True)
    content = 'model = "gpt-5"\nmcp_servers = 5\n'
    config.write_text(content, encoding="utf-8")
    before = tree_digest(world.project)

    result = world.apm("install", expect=None)

    _assert_refused(result, ".codex/config.toml", "key mcp_servers: must be a table", before, world)
    text = _text(result)
    assert "Integer" not in text and "item access" not in text, text
    assert config.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("command", ["install", "compile", "update --verbose"])
def test_dropped_target_cleanup_refuses_an_unparseable_hook_config(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """Dropping claude from targets never rewrites a broken settings.json (exit stays 0);
    install and compile both name it once with its parse position (#5596, #5677 review)."""
    world = _hook_world(tmp_path, apm_binary_path, "claude")
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    broken = settings.read_text(encoding="utf-8").rstrip().rstrip("}").rstrip() + ",\n}\n"
    settings.write_text(broken, encoding="utf-8")
    sidecar = settings.with_name("apm-hooks.json")
    sidecar_before = sidecar.read_bytes()
    (world.project / ".codex").mkdir()
    _hook_manifest(world, "codex", ["h"])

    result = world.apm(*command.split(), expect=None)

    _assert_kept_by_name(result, ".claude/settings.json", f"line {broken.count(chr(10))} column 1")
    assert settings.read_text(encoding="utf-8") == broken
    assert sidecar.read_bytes() == sidecar_before


def _user_hook_world(tmp_path: Path, apm_binary_path: Path, target: str) -> ReplayWorld:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "h"
    write(package / "apm.yml", "name: h\nversion: 1.0.0\n")
    write(package / ".apm" / "hooks" / "h.json", json.dumps({"hooks": {"PreToolUse": [_HOOK]}}))
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"apm": [str(package)]},
            "executables": {"allow": {str(package): {"hooks": True}}},
        },
        world.isolated.config_root / "apm.yml",
    )
    root = KNOWN_TARGETS[target].for_scope(user_scope=True).root_dir
    (world.isolated.home / root).mkdir(parents=True, exist_ok=True)
    return world


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
@pytest.mark.parametrize("kind", ["project-config", "user-config", "user-sidecar"])
def test_cursor_preflight_link_policy(tmp_path: Path, apm_binary_path: Path, kind: str) -> None:
    """Cursor preflight: a project link is refused, a -g user link is read through, and
    APM's own sidecar is never followed (#5596)."""
    if kind == "project-config":
        world = _hook_world(tmp_path, apm_binary_path, "cursor")
        base, argv = world.project, ("install",)
    else:
        world = _user_hook_world(tmp_path, apm_binary_path, "cursor")
        base, argv = world.isolated.home, ("install", "-g")
    dotfiles = world.isolated.work_root / "dotfiles"
    dotfiles.mkdir()
    name = "apm-hooks.json" if kind == "user-sidecar" else "hooks.json"
    target = dotfiles / name
    body = '{"version": 1, "hooks": {}}\n' if name == "hooks.json" else "{}\n"
    target.write_text(body, encoding="utf-8")
    link = base / ".cursor" / name
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)

    result = world.apm(*argv, cwd=base, expect=None)

    text = _text(result)
    assert link.is_symlink() and os.readlink(link) == str(target), text
    assert "Traceback" not in text, text
    if kind == "user-config":
        # A user-owned -g link is written through: the hook lands in its target.
        assert result.returncode == 0, text
        assert "echo h" in target.read_text(encoding="utf-8")
    else:
        assert result.returncode == 1, text
        assert name in text, text
        assert target.read_text(encoding="utf-8") == body


def test_merge_refusal_changes_no_other_target(tmp_path: Path, apm_binary_path: Path) -> None:
    """R132r-x class 1: a corrupt .claude/settings.json fails install with exit 1 and the
    WHOLE project is unchanged: no other target's hooks, lockfile or sidecar move.

    v0.39.2 (7c7f7993, hook_ownership.read_merged_hook_config) read the corrupt
    file as {} and rewrote it, so this exit 0 -> 1 change is the upgrade note.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.project / "vendor" / "h"
    write(package / "apm.yml", "name: h\nversion: 1.0.0\n")
    hook_file = package / ".apm" / "hooks" / "h.json"
    write(hook_file, json.dumps({"hooks": {"PreToolUse": [_HOOK]}}))
    for target in ("claude", "codex"):
        (world.project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude", "codex"],
            "dependencies": {"apm": ["./vendor/h"]},
            "executables": {"allow": {"./vendor/h": {"hooks": True}}},
        },
        world.project / "apm.yml",
    )
    world.apm("install")
    # The next install has new hook content for BOTH targets to write.
    write(hook_file, hook_file.read_text(encoding="utf-8").replace("echo h", "echo h2"))
    settings = world.project / ".claude" / "settings.json"
    settings.write_text(_TRAILING_COMMA, encoding="utf-8")
    before = tree_digest(world.project)

    result = world.apm("install", expect=None)

    _assert_refused(result, ".claude/settings.json", "line 4 column 1", before, world)
    assert "echo h2" not in (world.project / _HOOK_CONFIGS["codex"]).read_text(encoding="utf-8")


def test_intellij_bom_config_merges_and_keeps_bom_and_user_server(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """#5664: a BOM-prefixed JetBrains MCP config is valid input (#5596 owner parser):
    the package's server merges, the BOM and the user's server stay; a malformed
    config is still refused by name with the file unchanged, and the printed remedy
    converges. Since #4792 (record v3) JetBrains compares entries like every other
    runtime, so the refusal uses the shared adapter wording ("Error configuring MCP
    server: ...") instead of the v0.39.2 one (PGM/QL ruling C on #6070)."""
    isolated = _create_environment(tmp_path, "bom")
    package = isolated.package_root / "agent-config"
    package.mkdir()
    _write_mcp_package(package)
    project = isolated.work_root / "consumer"
    project.mkdir()
    _write_consumer(project, "../../packages/agent-config", "intellij-bom-consumer")
    environment = isolated.subprocess_env(overrides={"APM_NON_INTERACTIVE": "1"})
    canonical, _legacy, _data_path = _intellij_paths(isolated)
    canonical.parent.mkdir(parents=True)
    user = {"command": "user-owned"}
    bom = b"\xef\xbb\xbf"
    canonical.write_bytes(bom + _json_bytes({"servers": {"user-server": user}}))
    install = ("install", "--target", "intellij", "--trust-transitive-mcp", "--no-policy")

    result = _runner(apm_binary_path).run(
        install, scenario_id="intellij-bom-merge", cwd=project, env=environment
    )

    assert result.returncode == 0, result.stdout + result.stderr
    written = canonical.read_bytes()
    assert written.startswith(bom), written[:16]
    servers = json.loads(written[len(bom) :].decode("utf-8"))["servers"]
    assert servers["user-server"] == user
    assert servers["managed-server"]["url"] == _SERVER_URL

    malformed = bom + b'{"servers": {"user-server": {"command": "user-owned"},}\n'
    canonical.write_bytes(malformed)
    state = (project / "apm.yml", project / "apm.lock.yaml", canonical)
    before = {path: path.read_bytes() for path in state}
    refused = _runner(apm_binary_path).run(
        install, scenario_id="intellij-bom-malformed", cwd=project, env=environment
    )

    text, compact = _text(refused), _compact(refused)
    assert refused.returncode == 1, text
    # The shared adapter refusal, named exactly once on its runtime line, then the
    # [x] install failure for that runtime.
    assert text.count("is malformed JSON") == 1, text
    assert text.isascii(), text
    refusal = (
        "Error configuring MCP server: JetBrains Copilot MCP "
        f"config at '{canonical}' is malformed JSON ("
    )
    assert compact.count("".join(refusal.split())) == 1, text
    assert compact.count("[x]Failedtoinstallmanaged-serverforJetBrainsCopilot") == 1, text
    # Full state: config bytes, manifest and lockfile unchanged on the refusal.
    assert {path: path.read_bytes() for path in state} == before
    assert "run 'apm install --target intellij'" in text, text

    # The printed remedy: fix the file, then run the printed command (Step 9).
    canonical.write_bytes(bom + _json_bytes({"servers": {"user-server": user}}))
    fixed = _runner(apm_binary_path).run(
        ("install", "--target", "intellij"),
        scenario_id="intellij-bom-remedy",
        cwd=project,
        env=environment,
    )
    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    assert "is malformed JSON" not in fixed.stdout + fixed.stderr
    remedied = canonical.read_bytes()
    assert remedied.startswith(bom), remedied[:16]
    assert json.loads(remedied[len(bom) :].decode("utf-8"))["servers"]["user-server"] == user
