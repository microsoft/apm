"""User scope writes MCP config through the links a user owns, never replacing them.

PROMISE: P-LAW-links.scope_policy -- at user scope (``apm install -g``) a
dotfiles-managed MCP config (``~/.cursor/mcp.json``, ``~/.codex/config.toml``,
``~/.copilot/mcp-config.json``, ``~/.claude.json``) that the user linked is
written through: the link stays a link to the same file, the file gains the
server and keeps the user's own keys. At project scope a linked MCP config stays
refused: the link and its target are unchanged (source: AUD L6 / regent 18:42
ruling on #5578; LINK POLICY R45/A2/S113; owner utils/atomic_io.publish_target).
CELL: OP=install|update|uninstall|install-orphan SRC=local PRIM=mcp SCOPE=user|project
TGT=cursor|codex|copilot|claude (user), cursor|codex|vscode (project; vscode has no user scope)
LINK=config-file
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tomllib
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, tree_digest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
    pytest.mark.promise("P-LAW-links.scope_policy", "P-INV-I5"),
]

_SERVER = {"name": "echo-srv", "registry": False, "transport": "stdio", "command": "echo"}

# target -> (user MCP config under HOME, the user's own content kept by the merge)
_USER_CONFIGS = {
    "cursor": (".cursor/mcp.json", '{"mcpServers": {"mine": {"command": "true"}}}\n'),
    "codex": (".codex/config.toml", '[mcp_servers.mine]\ncommand = "true"\n'),
    "copilot": (".copilot/mcp-config.json", '{"mcpServers": {"mine": {"command": "true"}}}\n'),
    "claude": (".claude.json", '{"mcpServers": {"mine": {"command": "true"}}}\n'),
}


def _manifest(directory: Path, target: str) -> None:
    dump_yaml(
        {
            "name": "me",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"mcp": [_SERVER]},
        },
        directory / "apm.yml",
    )


def _linked_config(home: Path, relative: str, content: str) -> tuple[Path, Path, str]:
    real = home / "dotfiles" / Path(relative).name
    real.parent.mkdir(parents=True, exist_ok=True)
    real.write_text(content, encoding="utf-8")
    link = home / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(real, link)
    return link, real, os.readlink(link)


@pytest.mark.parametrize("target", sorted(_USER_CONFIGS))
def test_user_scope_mcp_writes_through_a_linked_config(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """install -g merges the server into the link's target; the link and user keys stay."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    _manifest(world.isolated.config_root, target)
    relative, content = _USER_CONFIGS[target]
    link, real, pointer = _linked_config(home, relative, content)

    world.apm("install", "-g", cwd=home)

    assert link.is_symlink() and os.readlink(link) == pointer, "the link was replaced"
    text = real.read_text(encoding="utf-8")
    assert "echo-srv" in text and "mine" in text, text
    before = real.read_bytes()
    world.apm("install", "-g", cwd=home)  # I2: converged, still through the link
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_bytes() == before


def test_project_scope_refuses_a_linked_mcp_config(tmp_path: Path, apm_binary_path: Path) -> None:
    """The project twin: a linked .cursor/mcp.json is refused; nothing in the project changes (A2)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _manifest(world.project, "cursor")
    link, real, pointer = _linked_config(
        world.project, ".cursor/mcp.json", _USER_CONFIGS["cursor"][1]
    )
    project_before, real_before = tree_digest(world.project), real.read_bytes()

    result = world.apm("install", expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert link.is_symlink() and os.readlink(link) == pointer
    assert real.read_bytes() == real_before, "the linked project config was written through"
    assert f".cursor/mcp.json -> {pointer}" in output, output
    assert tree_digest(world.project) == project_before, (
        f"state changed after a refused install: {output}"
    )


# -- cleanup: removing APM's servers goes through the same link (RT-HK 1) --------------

_KEEP, _GONE = "keep-srv", "gone-srv"
_JSON_SEED = {"personal": {"theme": "mine"}, "mcpServers": {"mine": {"command": "true"}}}
_CODEX_SEED = 'model = "x"\n\n[mcp_servers.mine]\ncommand = "true"\n'
_CLEANUP_OPS = ("update-drops-one", "uninstall-package", "manifest-drop")


def _mcp_server(name: str) -> dict:
    return {"name": name, "registry": False, "transport": "stdio", "command": "echo"}


def _mcp_package(root: Path, servers: list[str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "mcp-pkg",
            "version": "1.0.0",
            "dependencies": {"mcp": [_mcp_server(name) for name in servers]},
        },
        root / "apm.yml",
    )


def _package_manifest(directory: Path, target: str, package: Path | None) -> None:
    dump_yaml(
        {
            "name": "me",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"apm": [str(package)] if package else []},
        },
        directory / "apm.yml",
    )


def _servers(real: Path, target: str) -> dict:
    """The server map of *real*, after checking the user's own content survived byte-equal."""
    if target == "codex":
        document = tomllib.loads(real.read_text(encoding="utf-8"))
        assert document["model"] == "x", document
        servers = document.get("mcp_servers", {})
    else:
        document = json.loads(real.read_text(encoding="utf-8"))
        assert document["personal"] == _JSON_SEED["personal"], document
        servers = document.get("mcpServers", {})
    assert servers.get("mine") == {"command": "true"}, servers
    return servers


def _seed(target: str) -> str:
    return _CODEX_SEED if target == "codex" else json.dumps(_JSON_SEED) + "\n"


@pytest.mark.parametrize("op", _CLEANUP_OPS)
@pytest.mark.parametrize("target", sorted(_USER_CONFIGS))
def test_user_scope_mcp_cleanup_writes_through_a_linked_config(
    tmp_path: Path, apm_binary_path: Path, target: str, op: str
) -> None:
    """-g removes only APM's servers through the link; the link and the user's servers stay."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    package = world.isolated.package_root / "mcp-pkg"
    _mcp_package(package, [_KEEP, _GONE])
    _package_manifest(user_dir, target, package)
    link, real, pointer = _linked_config(home, _USER_CONFIGS[target][0], _seed(target))
    world.apm("install", "-g", "--trust-transitive-mcp", cwd=home)
    assert {_KEEP, _GONE} <= set(_servers(real, target)), real.read_text(encoding="utf-8")

    if op == "update-drops-one":
        _mcp_package(package, [_KEEP])
        world.apm("update", "-g", "--yes", cwd=home)
        expected = {"mine", _KEEP}
    elif op == "uninstall-package":
        world.apm("uninstall", "-g", str(package), cwd=home)
        expected = {"mine"}
    else:
        _package_manifest(user_dir, target, None)
        world.apm("install", "-g", "--trust-transitive-mcp", cwd=home)
        expected = {"mine"}

    assert link.is_symlink() and os.readlink(link) == pointer, "the link was replaced"
    assert set(_servers(real, target)) == expected, real.read_text(encoding="utf-8")


# Project configs: id -> (target, config, harness dir the project opts in with). VS Code
# reads the workspace .mcp.json the copilot target writes once .vscode/ exists (#3866).
_PROJECT_CONFIGS = {
    "codex": ("codex", ".codex/config.toml", ".codex"),
    "cursor": ("cursor", ".cursor/mcp.json", ".cursor"),
    "vscode": ("copilot", ".mcp.json", ".vscode"),
}


@pytest.mark.parametrize("harness", sorted(_PROJECT_CONFIGS))
def test_project_scope_mcp_cleanup_refuses_a_linked_config(
    tmp_path: Path, apm_binary_path: Path, harness: str
) -> None:
    """At project scope a config linked after install is never cleaned through (A2)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "mcp-pkg"
    _mcp_package(package, [_KEEP])
    target, relative, opt_in = _PROJECT_CONFIGS[harness]
    _package_manifest(world.project, target, package)
    (world.project / opt_in).mkdir()
    world.apm("install", "--trust-transitive-mcp")
    config = world.project / relative
    assert _KEEP in config.read_text(encoding="utf-8")
    real = world.isolated.work_root / "dotfiles" / config.name
    real.parent.mkdir(parents=True)
    real.write_bytes(config.read_bytes())
    config.unlink()
    os.symlink(real, config)
    pointer, before = os.readlink(config), real.read_bytes()
    project_before = tree_digest(world.project)

    result = world.apm("uninstall", str(package), expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert config.is_symlink() and os.readlink(config) == pointer, output
    assert real.read_bytes() == before, "the linked project config was cleaned through"
    assert f"{relative} -> {pointer}" in output, output
    assert tree_digest(world.project) == project_before, (
        f"state changed after a refused uninstall: {output}"
    )

    # #5625: once the link is a regular file again, the same uninstall completes.
    config.unlink()
    config.write_bytes(before)
    retried = world.apm("uninstall", str(package))
    retried_out = " ".join((retried.stdout + retried.stderr).split())
    assert str(package) not in (world.project / "apm.yml").read_text(encoding="utf-8"), retried_out
    lock = world.project / "apm.lock.yaml"
    assert not lock.exists() or "mcp-pkg" not in lock.read_text(encoding="utf-8"), retried_out
    assert not config.exists() or _KEEP not in config.read_text(encoding="utf-8"), retried_out


def _linked_harness_dir(home: Path, relative: str, content: str) -> tuple[Path, Path, str]:
    """A dotfiles-linked harness root (``~/.cursor``) holding the config *relative* names."""
    harness = Path(relative).parts[0]
    real_dir = home / "dotfiles" / harness.lstrip(".")
    real_dir.mkdir(parents=True)
    real = real_dir.joinpath(*Path(relative).parts[1:])
    real.parent.mkdir(parents=True, exist_ok=True)
    real.write_text(content, encoding="utf-8")
    link = home / harness
    os.symlink(real_dir, link, target_is_directory=True)
    return link, real, os.readlink(link)


# A linked harness directory holds the config; ~/.claude.json sits in no harness dir.
_LINK_KINDS = [
    *((target, "config-file") for target in sorted(_USER_CONFIGS)),
    *((target, "harness-dir") for target in sorted(_USER_CONFIGS) if target != "claude"),
]


@pytest.mark.parametrize(("target", "link_kind"), _LINK_KINDS)
def test_user_scope_mcp_cleanup_that_empties_a_linked_config_keeps_it(
    tmp_path: Path, apm_binary_path: Path, target: str, link_kind: str
) -> None:
    """Removing APM's last server through a link leaves a valid file and the link (S113)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    package = world.isolated.package_root / "mcp-pkg"
    _mcp_package(package, [_KEEP])
    _package_manifest(user_dir, target, package)
    seed = 'model = "x"\n' if target == "codex" else json.dumps({"personal": {"theme": "mine"}})
    linker = _linked_config if link_kind == "config-file" else _linked_harness_dir
    link, real, pointer = linker(home, _USER_CONFIGS[target][0], seed + "\n")
    world.apm("install", "-g", "--trust-transitive-mcp", cwd=home)
    assert _KEEP in real.read_text(encoding="utf-8")

    world.apm("uninstall", "-g", str(package), cwd=home)

    assert link.is_symlink() and os.readlink(link) == pointer, "the link was removed or replaced"
    text = real.read_text(encoding="utf-8")
    if target == "codex":
        document = tomllib.loads(text)
        assert document["model"] == "x" and not document.get("mcp_servers"), text
    else:
        document = json.loads(text)
        assert document["personal"] == {"theme": "mine"} and not document.get("mcpServers"), text


# An external harness home (outside HOME): env var -> (target, config file).
_EXTERNAL_HOMES = {
    "CODEX_HOME": ("codex", "config.toml"),
    "COPILOT_HOME": ("copilot", "mcp-config.json"),
}


@pytest.mark.parametrize("linked", ["config", "home"])
@pytest.mark.parametrize("variable", sorted(_EXTERNAL_HOMES))
def test_user_scope_mcp_writes_and_cleans_through_a_link_in_an_external_home(
    tmp_path: Path, apm_binary_path: Path, variable: str, linked: str
) -> None:
    """A linked MCP config under an external CODEX_HOME/COPILOT_HOME: install and uninstall
    -g both go through the link; the link is never replaced (symmetric, R45)."""
    target, name = _EXTERNAL_HOMES[variable]
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    external = tmp_path / "external" / target
    if linked == "home":
        (tmp_path / "external" / "dotfiles-home").mkdir(parents=True)
        os.symlink(tmp_path / "external" / "dotfiles-home", external, target_is_directory=True)
    else:
        external.mkdir(parents=True)
    world.env[variable] = str(external)
    package = world.isolated.package_root / "mcp-pkg"
    _mcp_package(package, [_KEEP])
    _package_manifest(user_dir, target, package)
    if linked == "home":
        link, real = external, external / name
        real.write_text(_seed(target), encoding="utf-8")
    else:
        real = tmp_path / "external" / "dotfiles" / name
        real.parent.mkdir()
        real.write_text(_seed(target), encoding="utf-8")
        link = external / name
        os.symlink(real, link)
    pointer = os.readlink(link)

    world.apm("install", "-g", "--trust-transitive-mcp", cwd=home)
    assert link.is_symlink() and os.readlink(link) == pointer, "the link was replaced"
    assert _KEEP in set(_servers(real, target)), real.read_text(encoding="utf-8")

    world.apm("uninstall", "-g", str(package), cwd=home)
    assert link.is_symlink() and os.readlink(link) == pointer, "the link was replaced"
    assert set(_servers(real, target)) == {"mine"}, real.read_text(encoding="utf-8")


@pytest.mark.parametrize("variable", sorted(_EXTERNAL_HOMES))
def test_user_scope_mcp_refuses_an_external_home_link_another_user_owns(
    tmp_path: Path, apm_binary_path: Path, variable: str
) -> None:
    """The external-home allowance carries the owner check: a foreign target is refused."""
    target, name = _EXTERNAL_HOMES[variable]
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    foreign = tmp_path / "external" / "foreign-home"
    foreign.mkdir(parents=True)
    (foreign / name).write_text(_seed(target), encoding="utf-8")
    external = tmp_path / "external" / target
    os.symlink(foreign, external, target_is_directory=True)
    world.env[variable] = str(external)
    world.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join({str(foreign), str(foreign.resolve())})
    package = world.isolated.package_root / "mcp-pkg"
    _mcp_package(package, [_KEEP])
    _package_manifest(user_dir, target, package)
    before = (foreign / name).read_bytes()

    result = world.apm("install", "-g", "--trust-transitive-mcp", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert external.is_symlink() and (foreign / name).read_bytes() == before, text


def test_project_uninstall_keeps_a_server_another_package_still_declares(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5625 review: a linked config is no refusal when the server does not become stale.

    A and B both declare the server; uninstalling A leaves it to B, so cleanup
    would not touch the linked config and the preflight must not refuse.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    first = world.isolated.package_root / "mcp-a"
    _mcp_package(first, [_KEEP])
    second = world.isolated.package_root / "mcp-b"
    second.mkdir(parents=True)
    dump_yaml(
        {"name": "mcp-b", "version": "1.0.0", "dependencies": {"mcp": [_mcp_server(_KEEP)]}},
        second / "apm.yml",
    )
    dump_yaml(
        {
            "name": "me",
            "version": "1.0.0",
            "targets": ["cursor"],
            "dependencies": {"apm": [str(first), str(second)]},
        },
        world.project / "apm.yml",
    )
    (world.project / ".cursor").mkdir()
    world.apm("install", "--trust-transitive-mcp")
    config = world.project / ".cursor" / "mcp.json"
    assert _KEEP in config.read_text(encoding="utf-8")
    real = world.isolated.work_root / "dotfiles" / config.name
    real.parent.mkdir(parents=True)
    real.write_bytes(config.read_bytes())
    config.unlink()
    os.symlink(real, config)
    pointer, before = os.readlink(config), real.read_bytes()

    world.apm("uninstall", str(first))

    assert config.is_symlink() and os.readlink(config) == pointer
    assert real.read_bytes() == before
    assert str(second) in (world.project / "apm.yml").read_text(encoding="utf-8")


def test_project_uninstall_refuses_a_linked_config_when_the_installed_manifest_is_gone(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5625 review: an unreadable installed apm.yml fails closed, never a missed refusal.

    Without the package's declaration APM cannot tell which servers go stale, so
    the linked config is refused before the manifest entry is removed.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "mcp-pkg"
    _mcp_package(package, [_KEEP])
    _package_manifest(world.project, "cursor", package)
    (world.project / ".cursor").mkdir()
    world.apm("install", "--trust-transitive-mcp")
    config = world.project / ".cursor" / "mcp.json"
    real = world.isolated.work_root / "dotfiles" / config.name
    real.parent.mkdir(parents=True)
    real.write_bytes(config.read_bytes())
    config.unlink()
    os.symlink(real, config)
    (installed,) = sorted((world.project / "apm_modules").rglob("apm.yml"))
    installed.unlink()
    pointer, before = os.readlink(config), real.read_bytes()
    project_before = tree_digest(world.project)

    result = world.apm("uninstall", str(package), expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert config.is_symlink() and os.readlink(config) == pointer, output
    assert real.read_bytes() == before, output
    assert output.count(f".cursor/mcp.json -> {pointer}") == 1, output
    assert tree_digest(world.project) == project_before, output


def _linked_cursor_config(world: ReplayWorld) -> tuple[Path, Path, str, bytes]:
    """Replace the deployed .cursor/mcp.json with a link to an identical dotfile."""
    config = world.project / ".cursor" / "mcp.json"
    real = world.isolated.work_root / "dotfiles" / config.name
    real.parent.mkdir(parents=True)
    real.write_bytes(config.read_bytes())
    config.unlink()
    os.symlink(real, config)
    return config, real, os.readlink(config), real.read_bytes()


def test_uninstall_refuses_before_any_change_when_a_denied_survivor_shares_the_server(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5602 review (i): B shares A's server, but B is now denied. The cleanup the
    uninstall of A would run removes the server, so the preflight refuses the linked
    config FIRST: exit 1, named once, apm.yml, the lock and every file unchanged."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    first = world.isolated.package_root / "mcp-a"
    _mcp_package(first, [_KEEP])
    second = world.isolated.package_root / "mcp-b"
    second.mkdir(parents=True)
    dump_yaml(
        {"name": "mcp-b", "version": "1.0.0", "dependencies": {"mcp": [_mcp_server(_KEEP)]}},
        second / "apm.yml",
    )
    dump_yaml(
        {
            "name": "me",
            "version": "1.0.0",
            "targets": ["cursor"],
            "dependencies": {"apm": [str(first), str(second)]},
        },
        world.project / "apm.yml",
    )
    (world.project / ".cursor").mkdir()
    world.apm("install", "--trust-transitive-mcp")
    config, real, pointer, before = _linked_cursor_config(world)
    world.apm("deny", str(second))
    project_before = tree_digest(world.project)

    result = world.apm("uninstall", str(first), expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert config.is_symlink() and os.readlink(config) == pointer, output
    assert real.read_bytes() == before, output
    assert output.count(f".cursor/mcp.json -> {pointer}") == 1, output
    assert tree_digest(world.project) == project_before, output


def test_uninstall_keeps_a_server_the_root_dev_dependencies_declare(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5602 review (ii): the root's devDependencies.mcp keeps A's server, so cleanup
    leaves the linked config alone and the preflight never refuses: exit 0, the link
    and its bytes unchanged, A removed from apm.yml."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    first = world.isolated.package_root / "mcp-a"
    _mcp_package(first, [_KEEP])
    dump_yaml(
        {
            "name": "me",
            "version": "1.0.0",
            "targets": ["cursor"],
            "dependencies": {"apm": [str(first)]},
            "devDependencies": {"mcp": [_mcp_server(_KEEP)]},
        },
        world.project / "apm.yml",
    )
    (world.project / ".cursor").mkdir()
    world.apm("install", "--trust-transitive-mcp")
    config, real, pointer, before = _linked_cursor_config(world)

    result = world.apm("uninstall", str(first), expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert config.is_symlink() and os.readlink(config) == pointer, output
    assert real.read_bytes() == before, output
    assert str(first) not in (world.project / "apm.yml").read_text(encoding="utf-8"), output


def test_uninstall_refuses_a_linked_config_a_legacy_lock_owns(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5602 review: a lock without ``mcp_target_servers`` (an older APM) still has its
    linked codex config refused before any change, as cleanup's legacy adoption owns it."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "mcp-pkg"
    _mcp_package(package, [_KEEP])
    _package_manifest(world.project, "codex", package)
    (world.project / ".codex").mkdir()
    world.apm("install", "--trust-transitive-mcp")
    lock_path = world.project / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    assert lock.pop("mcp_target_servers", None), lock
    dump_yaml(lock, lock_path)
    config = world.project / ".codex" / "config.toml"
    real = world.isolated.work_root / "dotfiles" / config.name
    real.parent.mkdir(parents=True)
    real.write_bytes(config.read_bytes())
    config.unlink()
    os.symlink(real, config)
    pointer, before = os.readlink(config), real.read_bytes()
    project_before = tree_digest(world.project)

    result = world.apm("uninstall", str(package), expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert output.count(f".codex/config.toml -> {pointer}") == 1, output
    assert real.read_bytes() == before and os.readlink(config) == pointer
    assert tree_digest(world.project) == project_before, output


@pytest.mark.parametrize("kind", ["empty-directory", "dangling"])
def test_uninstall_refuses_a_linked_config_directory_without_the_config(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """#5602 review: a recorded cursor runtime whose ``.cursor`` is a link (to an empty
    directory, or dangling) has no mcp.json, but cleanup refuses the linked parent, so
    the preflight names it before any change."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "mcp-pkg"
    _mcp_package(package, [_KEEP])
    _package_manifest(world.project, "cursor", package)
    (world.project / ".cursor").mkdir()
    world.apm("install", "--trust-transitive-mcp")
    shutil.rmtree(world.project / ".cursor")
    target = world.isolated.work_root / "elsewhere-cursor"
    if kind == "empty-directory":
        target.mkdir()
    os.symlink(target, world.project / ".cursor", target_is_directory=True)
    pointer = os.readlink(world.project / ".cursor")
    project_before = tree_digest(world.project)

    result = world.apm("uninstall", str(package), expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    # One refusal names the linked parent once: the preflight's link line, or the
    # deploy seam's symlinked-component refusal when that owner refuses first.
    named = output.count(f".cursor -> {pointer}")
    seam = output.count("symlinked path component: .cursor.")
    assert (named, seam) in {(1, 0), (0, 1)}, output
    assert tree_digest(world.project) == project_before, output


@pytest.mark.parametrize("scope", ["project", "user"])
def test_uninstall_refuses_an_unparseable_config_a_legacy_lock_owns(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#5653 x #5602: a lock without ``mcp_target_servers`` (an older APM) still has its
    unparseable cursor MCP config refused in the uninstall PREFLIGHT, at either scope:
    the legacy adoption (``_cleanup_mcp_ownership``) feeds the readability leg too, so
    the config is named once and nothing changes."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "mcp-pkg"
    _mcp_package(package, [_KEEP])
    user = scope == "user"
    home, user_dir = world.isolated.home, world.isolated.config_root
    manifest_dir = user_dir if user else world.project
    _package_manifest(manifest_dir, "cursor", package)
    flags = ("-g",) if user else ()
    cwd = home if user else world.project
    if not user:
        (world.project / ".cursor").mkdir()
    world.apm("install", *flags, "--trust-transitive-mcp", cwd=cwd)
    lock_path = manifest_dir / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    assert lock.pop("mcp_target_servers", None), lock
    dump_yaml(lock, lock_path)
    config = (home if user else world.project) / ".cursor" / "mcp.json"
    assert _KEEP in json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
    config.write_text(config.read_text(encoding="utf-8").rstrip().rstrip("}") + ",}\n", "utf-8")
    watched = [config, lock_path, manifest_dir / "apm.yml"]
    before = {path: path.read_bytes() for path in watched}
    project_before = tree_digest(world.project)

    result = world.apm("uninstall", *flags, str(package), cwd=cwd, expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert output.count("Refusing to change ") == 1, output
    assert ".cursor/mcp.json" in output and "is not valid JSON" in output, output
    assert output.count("Uninstall refused before any change.") == 1, output
    assert {path: path.read_bytes() for path in watched} == before, output
    assert tree_digest(world.project) == project_before, output


@pytest.mark.parametrize("scope", ["project", "user"])
def test_uninstall_cleans_a_parseable_config_a_legacy_lock_owns(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#5653 over-refusal guard: with a lock without ``mcp_target_servers`` the preflight
    judges every runtime (fail closed), yet a parseable config, and a runtime with no
    config at all, are NOT refused. Uninstall exits 0, the package's server goes, the
    user's own server and an unrelated parseable config keep their bytes."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "mcp-pkg"
    _mcp_package(package, [_KEEP])
    user = scope == "user"
    home, user_dir = world.isolated.home, world.isolated.config_root
    manifest_dir = user_dir if user else world.project
    _package_manifest(manifest_dir, "cursor", package)
    flags = ("-g",) if user else ()
    cwd = home if user else world.project
    if not user:
        (world.project / ".cursor").mkdir()
    world.apm("install", *flags, "--trust-transitive-mcp", cwd=cwd)
    lock_path = manifest_dir / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    assert lock.pop("mcp_target_servers", None), lock
    dump_yaml(lock, lock_path)
    config = (home if user else world.project) / ".cursor" / "mcp.json"
    data = json.loads(config.read_text(encoding="utf-8"))
    assert _KEEP in data["mcpServers"], data
    mine = {"command": "my-own-server", "args": ["--stdio"]}
    data["mcpServers"]["mine"] = mine
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    unrelated = None
    if not user:  # a parseable config of a runtime this package never targeted
        unrelated = world.project / ".vscode" / "mcp.json"
        unrelated.parent.mkdir()
        unrelated.write_text('{"servers": {"theirs": {"command": "x"}}}\n', encoding="utf-8")
    unrelated_before = unrelated.read_bytes() if unrelated is not None else None

    result = world.apm("uninstall", *flags, str(package), cwd=cwd, expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert "Refusing to change " not in output, output
    assert "Preserved MCP config" not in output, output
    assert "Uninstall refused" not in output, output
    after = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
    assert _KEEP not in after, after
    assert after.get("mine") == mine, after
    assert str(package) not in (manifest_dir / "apm.yml").read_text(encoding="utf-8"), output
    # The last dependency gone, the lock goes too; any lock left records no mcp-pkg.
    assert "mcp-pkg" not in (lock_path.read_text("utf-8") if lock_path.exists() else ""), output
    if unrelated is not None:
        assert unrelated.read_bytes() == unrelated_before, output
