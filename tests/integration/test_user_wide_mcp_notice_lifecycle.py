"""A project install that writes a user-wide MCP config says so, once (#7323).

PROMISE: P-INV-I7 -- Hermes (``~/.hermes/config.yaml``) and Windsurf
(``~/.codeium/windsurf/mcp_config.json``) have no workspace MCP config, so a
project-scope install that wires an MCP server for them writes a file every
workspace reads. ``apm install`` says so in one ``[!]`` line naming the absolute
path; for a local bundle the line adds that ``apm uninstall`` does not remove the
entry and how to remove it by hand. The dry run names the same path. Targets with
a project MCP file print no such line (source: the #7323 scope record).

CELL. OP {install <bundle>, install (apm.yml), install --dry-run} x TGT {windsurf,
hermes; control cursor} SCOPE=project PRIM=mcp(stdio) SRC=local bundle | apm.yml,
policy enforcement on (a block-mode policy file). HOME is the world's.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7", "P-INV-I6", "P-INV-I9"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_LEAD = (
    "Project install wrote MCP servers to a user-wide config that every workspace "
    "reads, not only this project:"
)
_BUNDLE_TAIL = (
    "Uninstalling the bundle does not remove them; to remove one, delete its entry under "
    "that key in the file."
)
_SERVER = {"name": "srv", "registry": False, "transport": "stdio", "command": "node"}
# target -> (config path under HOME, servers key)
_USER_WIDE = {
    "windsurf": (".codeium/windsurf/mcp_config.json", "mcpServers"),
    "hermes": (".hermes/config.yaml", "mcp_servers"),
}
_REFUSED_SUMMARY = (
    "Dry run completed: policy would refuse this install, so nothing would be "
    "installed or configured"
)
_NOTICE_RE = re.compile(re.escape(_LEAD) + r" (\S+) \((\w+): srv\)\.")


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _words(result: CommandResult) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _dump(target: str, document: dict) -> str:
    if target == "hermes":
        return yaml.safe_dump(document, sort_keys=False)
    return json.dumps(document, indent=2) + "\n"


def _load(target: str, text: str) -> dict:
    return yaml.safe_load(text) if target == "hermes" else json.loads(text)


class _World:
    """A source package ``nb-srv`` (one stdio server ``srv``), its bundle, a consumer."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        self.home = isolated.home
        self.env = isolated.subprocess_env()
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        self.policy = isolated.work_root / "org-policy.yml"
        self.policy.write_text(_POLICY, encoding="ascii")
        self.consumer = isolated.work_root / "consumer"
        self.consumer.mkdir()
        self.source = isolated.work_root / "nb-srv"
        skill = self.source / ".apm" / "skills" / "s" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: s\ndescription: s\n---\n# s\n", encoding="ascii")

    def manifest(self, root: Path, name: str, targets: list[str], mcp: list[dict]) -> None:
        data = {"name": name, "version": "1.0.0", "license": "MIT", "description": "d"}
        data.update({"targets": targets, "dependencies": {"apm": [], "mcp": mcp}})
        (root / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")

    def bundle(self) -> Path:
        self.manifest(self.source, "nb-srv", ["claude"], [{**_SERVER, "args": ["--stdio"]}])
        installed = self.run(self.source, "install", "--policy", str(self.policy))
        assert installed.returncode == 0, _evidence(installed)
        packed = self.run(self.source, "pack", "--format", "claude-plugin", "-o", "dist")
        assert packed.returncode == 0, _evidence(packed)
        return self.source / "dist" / "nb-srv-1.0.0"

    def seed_user_config(self, target: str) -> tuple[Path, bytes]:
        """The user's own config with their own server ``mine``; return it and its bytes."""
        relative, key = _USER_WIDE[target]
        path = self.home / relative
        if target == "hermes" and self.env.get("HERMES_HOME"):
            path = Path(self.env["HERMES_HOME"]) / "config.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_dump(target, {key: {"mine": {"command": "mine"}}}), encoding="utf-8")
        return path, path.read_bytes()

    def run(self, cwd: Path, *argv: str) -> CommandResult:
        return self.runner.run(argv, cwd=cwd, env=self.env)


@pytest.mark.parametrize("target", sorted(_USER_WIDE))
def test_a_bundle_install_names_the_user_wide_config_and_its_manual_removal(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Red on main da8fda53: the install says nothing about the user-wide file."""
    world = _World(tmp_path, apm_binary_path)
    bundle = world.bundle()
    self_config, original = world.seed_user_config(target)
    world.manifest(world.consumer, "consumer", [target], [])

    result = world.run(
        world.consumer, "install", str(bundle), "--target", target, "--policy", str(world.policy)
    )

    assert result.returncode == 0, _evidence(result)
    output = _words(result)
    assert output.isascii(), _evidence(result)
    expected_path = self_config.absolute().as_posix()
    _relative, key = _USER_WIDE[target]
    notice = f"[!] {_LEAD} {expected_path} ({key}: srv). {_BUNDLE_TAIL}"
    assert output.count(_LEAD) == 1, _evidence(result)
    assert notice in output, _evidence(result)
    assert "srv" in _load(target, self_config.read_text(encoding="utf-8"))[key]

    # The entry stays after uninstall, as the line says.
    removed = world.run(world.consumer, "uninstall", str(bundle))
    assert "srv" in _load(target, self_config.read_text(encoding="utf-8"))[key], _evidence(removed)

    # The manual step, run as printed: delete the named server under the named key.
    printed_path, printed_key = _NOTICE_RE.search(output).groups()
    named = Path(printed_path)
    document = _load(target, named.read_text(encoding="utf-8"))
    del document[printed_key]["srv"]
    named.write_text(_dump(target, document), encoding="utf-8")

    assert self_config.read_bytes() == original
    again = world.run(world.consumer, "uninstall", str(bundle))
    assert self_config.read_bytes() == original, _evidence(again)


@pytest.mark.parametrize("target", sorted(_USER_WIDE))
def test_the_apm_yml_route_names_the_user_wide_config(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """The same line, without the bundle remedy, for a server declared in apm.yml."""
    world = _World(tmp_path, apm_binary_path)
    if target == "hermes":
        # A relocated Hermes home: the line names the file Hermes reads, not ~/.hermes.
        world.env["HERMES_HOME"] = str(tmp_path / "hermes-home")
    self_config, _original = world.seed_user_config(target)
    world.manifest(world.consumer, "consumer", [target], [{**_SERVER, "args": ["--stdio"]}])

    result = world.run(world.consumer, "install", "--policy", str(world.policy))

    assert result.returncode == 0, _evidence(result)
    output = _words(result)
    assert "enforcement=block" in output, _evidence(result)
    _relative, key = _USER_WIDE[target]
    notice = f"[!] {_LEAD} {self_config.absolute().as_posix()} ({key}: srv)."
    assert output.count(_LEAD) == 1, _evidence(result)
    assert notice in output, _evidence(result)
    assert _BUNDLE_TAIL not in output, _evidence(result)


def test_a_bundle_dry_run_names_the_user_wide_config_and_writes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    bundle = world.bundle()
    self_config, original = world.seed_user_config("windsurf")
    world.manifest(world.consumer, "consumer", ["windsurf"], [])

    result = world.run(
        world.consumer,
        "install",
        str(bundle),
        "--target",
        "windsurf",
        "--dry-run",
        "--policy",
        str(world.policy),
    )

    assert result.returncode == 0, _evidence(result)
    listed = f"{self_config.absolute().as_posix()} (user-wide MCP config: every workspace reads it)"
    assert listed in _words(result), _evidence(result)
    assert self_config.read_bytes() == original


def test_a_target_with_a_project_mcp_file_prints_no_user_wide_line(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control, as on main: Cursor keeps a project MCP file, so no user-wide line."""
    world = _World(tmp_path, apm_binary_path)
    bundle = world.bundle()
    (world.consumer / ".cursor").mkdir()
    world.manifest(world.consumer, "consumer", ["cursor"], [])

    result = world.run(
        world.consumer, "install", str(bundle), "--target", "cursor", "--policy", str(world.policy)
    )

    assert result.returncode == 0, _evidence(result)
    assert _LEAD not in _words(result), _evidence(result)
    assert (
        "srv"
        in json.loads((world.consumer / ".cursor" / "mcp.json").read_text("utf-8"))["mcpServers"]
    )


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


def _deny_srv(world: _World, enforcement: str, scope: str) -> tuple[str, ...]:
    """Point the run at a policy whose ``mcp.deny`` names ``srv``; return its policy args."""
    world.policy.write_text(
        _POLICY.replace("enforcement: block", f"enforcement: {enforcement}")
        + "mcp:\n  deny:\n    - srv\n",
        encoding="ascii",
    )
    if scope == "project":
        return ("--policy", str(world.policy))
    # --policy is refused with -g; user scope reads the configured policy source.
    configured = world.run(world.consumer, "config", "set", "policy-source", str(world.policy))
    assert configured.returncode == 0, _evidence(configured)
    return ()


def _windsurf_install(world: _World, route: str, scope: str) -> tuple[str, ...]:
    """The install argv for *route* x *scope*, every run targeting Windsurf (no policy yet:
    the bundle is packed first, under a policy that admits its server)."""
    server = [{**_SERVER, "args": ["--stdio"]}]
    if route == "bundle":
        world.manifest(world.consumer, "consumer", ["windsurf"], [])
        source: tuple[str, ...] = (str(world.bundle()),)
    else:
        source = ()
        if scope == "user":
            apm_home = Path(world.env.get("APM_HOME") or world.home / ".apm")
            apm_home.mkdir(parents=True, exist_ok=True)
            world.manifest(apm_home, "user", ["windsurf"], server)
        else:
            world.manifest(world.consumer, "consumer", ["windsurf"], server)
    scope_flag = ("-g",) if scope == "user" else ()
    return ("install", *scope_flag, *source, "--target", "windsurf")


_ROUTES = [("bundle", "project"), ("bundle", "user"), ("apm.yml", "project"), ("apm.yml", "user")]


@pytest.mark.parametrize(("route", "scope"), _ROUTES)
def test_a_dry_run_names_no_mcp_write_a_block_policy_refuses(
    tmp_path: Path, apm_binary_path: Path, route: str, scope: str
) -> None:
    """#7353: under a block-mode ``mcp.deny`` the real install writes nothing, so its
    dry run lists neither the user-wide config nor a server to configure. #7426: its
    summary says the install would be refused and counts nothing."""
    world = _World(tmp_path, apm_binary_path)
    self_config, original = world.seed_user_config("windsurf")
    args = (*_windsurf_install(world, route, scope), *_deny_srv(world, "block", scope))
    before = _tree(world.consumer)

    dry = world.run(world.consumer, *args, "--dry-run")

    assert dry.returncode == 0, _evidence(dry)
    output = _words(dry)
    # One line per policy finding, though two gates judge srv in a preview (#7353).
    assert output.count("Would be blocked by policy: srv") == 1, _evidence(dry)
    assert "user-wide MCP config" not in output, _evidence(dry)
    assert "Would configure MCP server" not in output, _evidence(dry)
    # The summary matches the real outcome below: refused, nothing written.
    assert output.count(_REFUSED_SUMMARY) == 1, _evidence(dry)
    assert "Dry run completed: would" not in output, _evidence(dry)
    assert "Would deploy" not in output, _evidence(dry)
    assert self_config.read_bytes() == original
    assert _tree(world.consumer) == before

    real = world.run(world.consumer, *args)

    assert real.returncode == 1, _evidence(real)
    assert "denied by pattern" in _words(real), _evidence(real)
    assert self_config.read_bytes() == original
    assert _tree(world.consumer) == before


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_verbose_bundle_dry_run_under_block_shows_only_the_refusal(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#7426 (QL): ``--dry-run --verbose`` on a blocked bundle names no file it would
    deploy before (or after) the refusal; the refusal prints once, as the real run
    refuses and writes nothing."""
    world = _World(tmp_path, apm_binary_path)
    self_config, original = world.seed_user_config("windsurf")
    args = (*_windsurf_install(world, "bundle", scope), *_deny_srv(world, "block", scope))
    before = _tree(world.consumer)

    dry = world.run(world.consumer, *args, "--dry-run", "--verbose")

    assert dry.returncode == 0, _evidence(dry)
    output = _words(dry)
    assert output.count(_REFUSED_SUMMARY) == 1, _evidence(dry)
    assert "would deploy" not in output.lower(), _evidence(dry)
    assert self_config.read_bytes() == original
    assert _tree(world.consumer) == before

    real = world.run(world.consumer, *args)

    assert real.returncode == 1, _evidence(real)
    assert self_config.read_bytes() == original
    assert _tree(world.consumer) == before


def test_a_dry_run_records_a_transitive_server_refusal_the_real_run_makes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7426 (QL): under block with ``mcp.trust_transitive: false`` the real install
    refuses a transitive MCP server (consumer -> mid -> pkg-srv); the dry run names it
    once and says the install would be refused, never "would install"."""
    world = _World(tmp_path, apm_binary_path)
    package = world.source.parent / "pkg-srv"
    package.mkdir()
    world.manifest(package, "pkg-srv", ["windsurf"], [{**_SERVER, "args": ["--stdio"]}])
    mid = world.source.parent / "mid"
    (mid / ".apm" / "skills" / "m").mkdir(parents=True)
    (mid / ".apm" / "skills" / "m" / "SKILL.md").write_text(
        "---\nname: m\ndescription: m\n---\n# m\n", encoding="ascii"
    )
    middle = {"name": "mid", "version": "1.0.0"}
    middle["dependencies"] = {"apm": [os.path.relpath(package, mid)]}
    (mid / "apm.yml").write_text(yaml.safe_dump(middle), encoding="utf-8")
    data = {"name": "consumer", "version": "1.0.0", "targets": ["windsurf"]}
    data["dependencies"] = {"apm": [os.path.relpath(mid, world.consumer)]}
    (world.consumer / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    world.policy.write_text(_POLICY + "mcp:\n  trust_transitive: false\n", encoding="ascii")
    self_config, original = world.seed_user_config("windsurf")
    args = ("install", "--target", "windsurf", "--policy", str(world.policy))
    before = _tree(world.consumer)

    dry = world.run(world.consumer, *args, "--dry-run")

    assert dry.returncode == 0, _evidence(dry)
    output = _words(dry)
    assert output.count("Would be blocked by policy: srv -- transitive server") == 1, _evidence(dry)
    assert output.count(_REFUSED_SUMMARY) == 1, _evidence(dry)
    assert "Dry run completed: would" not in output, _evidence(dry)
    assert _tree(world.consumer) == before

    real = world.run(world.consumer, *args)

    assert real.returncode == 1, _evidence(real)
    assert "mcp.trust_transitive is false" in _words(real), _evidence(real)
    assert self_config.read_bytes() == original
    assert _tree(world.consumer) == before


@pytest.mark.parametrize(("route", "scope"), _ROUTES)
def test_a_warn_policy_dry_run_plans_the_user_wide_write_the_real_run_makes(
    tmp_path: Path, apm_binary_path: Path, route: str, scope: str
) -> None:
    """Control: a warn-mode ``mcp.deny`` lets the install write ``srv``, so the dry
    run names that write and the real run makes it."""
    world = _World(tmp_path, apm_binary_path)
    self_config, original = world.seed_user_config("windsurf")
    args = (*_windsurf_install(world, route, scope), *_deny_srv(world, "warn", scope))

    dry = world.run(world.consumer, *args, "--dry-run")

    assert dry.returncode == 0, _evidence(dry)
    output = _words(dry)
    assert output.count("Policy warning: srv") == 1, _evidence(dry)
    assert _REFUSED_SUMMARY not in output, _evidence(dry)
    planned = "Would deploy" if route == "bundle" else "Dry run completed: would"
    assert planned in output, _evidence(dry)
    if route == "bundle":
        assert "Would configure MCP server srv for: windsurf" in output, _evidence(dry)
    else:
        assert "MCP dependencies (1): [i] - srv (stdio)" in output, _evidence(dry)
    listed = f"{self_config.absolute().as_posix()} (user-wide MCP config: every workspace reads it)"
    assert (listed in output) == (scope == "project"), _evidence(dry)
    assert self_config.read_bytes() == original

    real = world.run(world.consumer, *args)

    assert real.returncode == 0, _evidence(real)
    assert "srv" in _load("windsurf", self_config.read_text(encoding="utf-8"))["mcpServers"]


def test_a_dry_run_plans_no_mcp_config_for_a_target_without_mcp(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7353: Grok Build has no MCP adapter, so the real run writes no MCP config for
    it; the dry run names none either."""
    world = _World(tmp_path, apm_binary_path)
    bundle = world.bundle()
    world.manifest(world.consumer, "consumer", ["grok-build"], [])
    args = ("install", str(bundle), "--target", "grok-build", "--policy", str(world.policy))

    dry = world.run(world.consumer, *args, "--dry-run")

    assert dry.returncode == 0, _evidence(dry)
    assert "Would configure MCP server" not in _words(dry), _evidence(dry)

    real = world.run(world.consumer, *args)

    written = [
        p
        for p in (*world.consumer.rglob("*.json"), *world.home.rglob("*.json"))
        if "mcp" in p.name.lower() and "srv" in p.read_text("utf-8", errors="replace")
    ]
    assert written == [], (_evidence(real), written)
