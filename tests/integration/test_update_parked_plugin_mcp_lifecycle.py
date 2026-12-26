"""APMLifecycle: ``apm update -g`` honours the parking install decided (#7419).

PROMISE: install and update reach one outcome for the same state; a parked
plugin contributes nothing to the harnesses it is routed to, its MCP server
included, while a harness that deploys it loose gets the server (source: issues
#7419 and #7465, claude_plugins/admission.native_service_runtimes).
CELL: OP=install-g,update-g-y SRC=local(packed bundle) PRIM=skill+hook+mcp
SCOPE=user TGT=claude|claude+copilot|--target copilot POLICY=enforcing(block)
ROUTE=native-parked(skills selection) | added | re-keyed | legacy row | unparked
| loose control | admitted at mixed targets; plus a project-scope control

Before the fix ``install -g`` withheld the parked plugin's ``echo-srv`` while
``update -g -y`` wrote it into ``~/.claude.json``.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle.known import KnownFailure
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state", "P-INV-I5"),
]

_SERVER = "echo-srv"
_PRODUCER_MANIFEST = (
    "name: producer\nversion: 1.0.0\ndescription: Producer\n"
    "dependencies:\n  mcp:\n    - name: echo-srv\n      registry: false\n"
    "      transport: stdio\n      command: echo\n      args: [hi]\n"
)
_HOOKS = {
    "hooks": {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/check.sh"}]}
        ]
    }
}
# What update writes beside install's state whatever it reconciles: the rollback
# copy of the manifest and lock (#6330).
_UPDATE_BOOKKEEPING = (".apm/previous/apm.lock.yaml", ".apm/previous/apm.yml")


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _assert_output_oracles(result: CommandResult) -> None:
    """I6 ASCII and I9 no duplicate status lines per stream."""
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), _evidence(result)
        lines = [line.strip() for line in stream.splitlines() if line.lstrip().startswith("[")]
        assert len(lines) == len(set(lines)), _evidence(result)


_LSP_SERVER = "echo-lsp"
_PRODUCER_LSP = (
    "  lsp:\n    - name: echo-lsp\n      command: echo-lsp\n"
    "      extensionToLanguage: {'.ech': echo}\n"
)


def _write_producer(root: Path, lsp: bool = False) -> None:
    root.mkdir(parents=True)
    manifest = _PRODUCER_MANIFEST + (_PRODUCER_LSP if lsp else "")
    (root / "apm.yml").write_text(manifest, encoding="utf-8")
    for name in ("s0", "s1"):
        skill = root / ".apm" / "skills" / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: d\n---\nBody\n", encoding="utf-8")
    hooks = root / ".apm" / "hooks" / "pre.json"
    hooks.parent.mkdir(parents=True)
    hooks.write_text(json.dumps(_HOOKS), encoding="utf-8")
    script = root / "scripts" / "check.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)


_POLICY = (
    "name: org-policy\nversion: 1.0.0\nenforcement: block\n"
    "dependencies:\n  deny: ['blocked-org/**']\n"
)
_PARKED = "Parked native plugin"


def _servers(config: Path, key: str = "mcpServers") -> set[str]:
    if not config.exists():
        return set()
    return set(json.loads(config.read_text(encoding="utf-8")).get(key) or {})


def _claude_servers(home: Path) -> set[str]:
    return _servers(home / ".claude.json")


def _copilot_servers(home: Path) -> set[str]:
    return _servers(home / ".copilot" / "mcp-config.json")


def _changed(before: ArtifactSnapshotSet, after: ArtifactSnapshotSet) -> set[str]:
    diff = before.snapshot("home").diff(after.snapshot("home"))
    return set(diff.added | diff.removed | diff.changed)


class _UserWorld:
    """A user-scope world: a packed producer bundle and an enforcing org policy."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path, lsp: bool = False) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        self.env = isolated.subprocess_env()
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
        self.home = isolated.home
        self.work = isolated.work_root
        self.producer = self.work / "producer"
        _write_producer(self.producer, lsp)
        packed = self.apm(self.producer, "pack")
        assert packed.returncode == 0, _evidence(packed)
        self.bundle = self.producer / "build" / "producer-1.0.0"
        for harness in (".claude", ".copilot", ".apm"):
            (self.home / harness).mkdir(parents=True, exist_ok=True)
        policy = self.work / "org-policy.yml"
        policy.write_text(_POLICY, encoding="utf-8")
        configured = self.apm(self.home, "config", "set", "policy-source", str(policy))
        assert configured.returncode == 0, _evidence(configured)

    def apm(self, cwd: Path, *args: str) -> CommandResult:
        result = self.runner.run(args, cwd=cwd, env=self.env)
        _assert_output_oracles(result)
        return result

    def run(self, *args: str) -> CommandResult:
        result = self.apm(self.home, *args)
        assert result.returncode == 0, _evidence(result)
        return result

    def declare(self, *sources: Path, targets: str = "[claude]", skills: bool = True) -> None:
        selection = "\n      skills: ['*']" if skills else ""
        deps = "".join(f"\n    - path: {source.as_posix()}{selection}" for source in sources)
        (self.home / ".apm" / "apm.yml").write_text(
            f"name: user\nversion: 1.0.0\ntargets: {targets}\n"
            + (f"dependencies:\n  apm:{deps}\n" if deps else "dependencies:\n  apm: []\n"),
            encoding="utf-8",
        )

    def snapshot(self) -> ArtifactSnapshotSet:
        return ArtifactSnapshotSet.capture({"home": self.home})


def test_user_scope_cells_run_under_an_enforcing_policy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _UserWorld(tmp_path, apm_binary_path)
    status = world.run("policy", "status", "-g")
    assert "found" in status.stdout and "block" in status.stdout, _evidence(status)


@pytest.mark.parametrize("parked", [True, False], ids=["parked-plugin", "loose-control"])
def test_update_reaches_the_outcome_install_reached_for_the_plugin_mcp_server(
    tmp_path: Path, apm_binary_path: Path, parked: bool
) -> None:
    world = _UserWorld(tmp_path, apm_binary_path)
    home = world.home
    # Parked: the packed plugin with a skills selection Claude cannot honour.
    # Control: the same package from source, deployed loose.
    world.declare(world.bundle if parked else world.producer)

    # GIVEN: install -g, run until converged, under the enforcing policy.
    installed = world.run("install", "-g")
    assert (_PARKED in installed.stdout + installed.stderr) is parked, _evidence(installed)
    world.run("install", "-g")
    after_install = world.snapshot()
    expected = set() if parked else {_SERVER}
    assert _claude_servers(home) == expected, _evidence(installed)

    # WHEN: update -g -y with nothing upstream to change.
    updated = world.run("update", "-g", "-y")
    after_update = world.snapshot()

    # THEN: update reached install's outcome, and nothing outside update's
    # bookkeeping changed.
    assert _claude_servers(home) == expected, _evidence(updated)
    if parked:
        assert not (home / ".claude.json").exists(), _evidence(updated)
    assert _changed(after_install, after_update) <= set(_UPDATE_BOOKKEEPING), _evidence(updated)


def test_update_leaves_an_added_parked_plugin_server_unwritten(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _UserWorld(tmp_path, apm_binary_path)
    world.declare()
    world.run("install", "-g")
    # GIVEN: the plugin is declared after the last install, so the lock has no row.
    world.declare(world.bundle)

    updated = world.run("update", "-g", "-y")

    assert _PARKED in updated.stdout + updated.stderr, _evidence(updated)
    assert _claude_servers(world.home) == set(), _evidence(updated)


def test_update_leaves_a_re_keyed_parked_plugin_server_unwritten(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _UserWorld(tmp_path, apm_binary_path)
    world.declare(world.bundle)
    world.run("install", "-g")
    # GIVEN: the same plugin now declared from another path: a new lock key.
    moved = world.work / "moved" / "producer-1.0.0"
    shutil.copytree(world.bundle, moved)
    world.declare(moved)

    updated = world.run("update", "-g", "-y")

    assert not (world.home / ".claude.json").exists(), _evidence(updated)


def test_update_leaves_a_legacy_parked_row_server_unwritten(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _UserWorld(tmp_path, apm_binary_path)
    world.declare(world.bundle)
    world.run("install", "-g")
    # GIVEN: a lock row written before package_type was recorded.
    lock_path = world.home / ".apm" / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (row,) = lock["dependencies"]
    assert row.pop("package_type") == "marketplace_plugin", row
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")

    updated = world.run("update", "-g", "-y")

    assert _claude_servers(world.home) == set(), _evidence(updated)


def test_update_with_target_classifies_on_the_targets_it_deploys_to(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _UserWorld(tmp_path, apm_binary_path)
    world.declare(world.bundle)
    # GIVEN: --target copilot leaves Claude out, so nothing parks: the server is loose.
    installed = world.run("install", "-g", "--target", "copilot")
    assert _PARKED not in installed.stdout + installed.stderr, _evidence(installed)
    written = _copilot_servers(world.home)
    assert written == {_SERVER}, _evidence(installed)
    before = (world.home / ".copilot" / "mcp-config.json").read_bytes()

    updated = world.run("update", "-g", "-y", "--target", "copilot")

    assert (world.home / ".copilot" / "mcp-config.json").read_bytes() == before, _evidence(updated)
    assert _claude_servers(world.home) == set(), _evidence(updated)


def test_update_decides_a_row_it_re_resolved_off_the_native_route_as_install_does(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _UserWorld(tmp_path, apm_binary_path)
    world.declare(world.bundle, targets="[claude, copilot]")
    installed = world.run("install", "-g")
    assert _PARKED in installed.stdout + installed.stderr, _evidence(installed)
    # GIVEN: the dependency narrowed to Copilot, so it no longer routes to Claude.
    manifest = world.home / ".apm" / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            "skills: ['*']", "skills: ['*']\n      targets: [copilot]"
        ),
        encoding="utf-8",
    )

    updated = world.run("update", "-g", "-y")
    configs = (world.home / ".copilot" / "mcp-config.json", world.home / ".claude.json")
    after_update = [path.read_bytes() if path.exists() else None for path in configs]
    reinstalled = world.run("install", "-g")

    # THEN: update wrote, on every harness, what install writes for the re-resolved
    # row, which now reaches Copilot loose.
    assert configs[0].exists(), _evidence(reinstalled)
    assert _copilot_servers(world.home) == {_SERVER}, _evidence(reinstalled)
    after_install = [path.read_bytes() if path.exists() else None for path in configs]
    assert after_update == after_install, _evidence(updated)


def test_a_named_update_leaves_an_untouched_parked_plugin_server_unwritten(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _UserWorld(tmp_path, apm_binary_path)
    other = _write_other(world)
    manifest = world.home / ".apm" / "apm.yml"
    world.declare(world.bundle)
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + f"    - path: {other.as_posix()}\n",
        encoding="utf-8",
    )
    installed = world.run("install", "-g")
    assert _PARKED in installed.stdout + installed.stderr, _evidence(installed)
    # GIVEN: the other package's copy is gone, so a named update re-resolves it alone.
    _remove_installed_copy(world, "other")

    updated = world.run("update", "-g", other.as_posix(), "-y")

    assert not (world.home / ".claude.json").exists(), _evidence(updated)


def _write_other(world: _UserWorld) -> Path:
    other = world.work / "other"
    other_skill = other / ".apm" / "skills" / "o0" / "SKILL.md"
    other_skill.parent.mkdir(parents=True)
    other_skill.write_text("---\nname: o0\ndescription: d\n---\nBody\n", encoding="utf-8")
    (other / "apm.yml").write_text("name: other\nversion: 1.0.0\n", encoding="utf-8")
    return other


def _remove_installed_copy(world: _UserWorld, name: str) -> None:
    lock = yaml.safe_load((world.home / ".apm" / "apm.lock.yaml").read_text("utf-8"))
    (row,) = [row for row in lock["dependencies"] if row["name"] == name]
    shutil.rmtree(world.home / ".apm" / "apm_modules" / row["repo_url"])


@pytest.mark.parametrize(
    ("installed_for", "edited_to", "expected"),
    [("copilot", "claude", set()), ("claude", "copilot", {_SERVER})],
    ids=["parked-by-the-edit", "unparked-by-the-edit"],
)
def test_a_named_update_decides_an_edited_untouched_row_as_install_does(
    tmp_path: Path, apm_binary_path: Path, installed_for: str, edited_to: str, expected: set[str]
) -> None:
    """The bundle's targets are edited after install, then another package is
    updated by name. The bundle's row is not re-resolved, so only the manifest's
    selection, not the one the lock recorded, says whether it is parked."""
    world = _UserWorld(tmp_path, apm_binary_path)
    other = _write_other(world)
    head = "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\ndependencies:\n  apm:\n"
    manifest = world.home / ".apm" / "apm.yml"
    for target in (installed_for, edited_to):
        manifest.write_text(
            head + _edge(world.bundle.as_posix(), target) + f"    - path: {other.as_posix()}\n",
            encoding="utf-8",
        )
        if target == installed_for:
            world.run("install", "-g")
    _remove_installed_copy(world, "other")

    updated = world.run("update", "-g", other.as_posix(), "-y")

    assert _claude_servers(world.home) == expected, _evidence(updated)
    assert _copilot_servers(world.home) == expected, _evidence(updated)
    installed = world.run("install", "-g")
    assert (_PARKED in installed.stdout + installed.stderr) == (not expected), _evidence(installed)
    assert _claude_servers(world.home) == expected, _evidence(installed)
    assert _copilot_servers(world.home) == expected, _evidence(installed)


def _edge(path: str, target: str) -> str:
    return f"    - path: {path}\n      skills: ['*']\n      targets: [{target}]\n"


def _declare_edges(world: _UserWorld, edges: str) -> None:
    """Declare the bundle through two edges, [copilot] and [claude], as *edges* says."""
    path = world.bundle.as_posix()
    head = "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\ndependencies:\n  apm:\n"
    if edges.startswith("direct"):
        first, second = ("claude", "copilot") if edges == "direct-claude" else ("copilot", "claude")
        manifest = head + _edge(path, first) + _edge(path, second)
    elif edges == "dev":
        manifest = (
            head + _edge(path, "copilot") + "devDependencies:\n  apm:\n" + _edge(path, "claude")
        )
    else:  # transitive: a wrapper package declares the [claude] edge
        wrapper = world.work / "wrapper"
        skill = wrapper / ".apm" / "skills" / "w0" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: w0\ndescription: d\n---\nBody\n", encoding="utf-8")
        (wrapper / "apm.yml").write_text(
            "name: wrapper\nversion: 1.0.0\ndescription: W\ndependencies:\n  apm:\n"
            + _edge(path, "claude"),
            encoding="utf-8",
        )
        manifest = head + _edge(path, "copilot") + f"    - path: {wrapper.as_posix()}\n"
    (world.home / ".apm" / "apm.yml").write_text(manifest, encoding="utf-8")


@pytest.mark.parametrize("edges", ["direct-claude", "direct-copilot", "dev", "transitive"])
def test_update_merges_every_declaring_edge_as_install_does(
    tmp_path: Path, apm_binary_path: Path, edges: str
) -> None:
    """Install merges the selection of every edge that declares the bundle: direct,
    dev and transitive. A no-change update merges the same edges, so it keeps the
    parked plugin's server out of ~/.claude.json and changes nothing else."""
    world = _UserWorld(tmp_path, apm_binary_path)
    _declare_edges(world, edges)
    installed = world.run("install", "-g")
    assert _PARKED in installed.stdout + installed.stderr, _evidence(installed)
    world.run("install", "-g")
    after_install = world.snapshot()
    assert _claude_servers(world.home) == set(), _evidence(installed)

    updated = world.run("update", "-g", "-y")

    assert _claude_servers(world.home) == set(), _evidence(updated)
    assert _changed(after_install, world.snapshot()) <= set(_UPDATE_BOOKKEEPING), _evidence(updated)


_MIXED_TARGETS = "[claude, copilot]"


def test_mixed_targets_update_matches_install_on_every_harness(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _UserWorld(tmp_path, apm_binary_path)
    world.declare(world.bundle, targets=_MIXED_TARGETS)
    installed = world.run("install", "-g")
    assert _PARKED in installed.stdout + installed.stderr, _evidence(installed)
    world.run("install", "-g")
    after_install = (_claude_servers(world.home), _copilot_servers(world.home))

    updated = world.run("update", "-g", "-y")

    assert (_claude_servers(world.home), _copilot_servers(world.home)) == after_install, _evidence(
        updated
    )
    assert _SERVER not in _claude_servers(world.home), _evidence(updated)


def _servers_by_harness(home: Path) -> tuple[set[str], set[str]]:
    return _claude_servers(home), _copilot_servers(home)


def _assert_frozen_and_audit_agree(world: _UserWorld, expected: tuple[set[str], set[str]]) -> None:
    """I3: install --frozen and audit --ci accept the converged state and keep its servers."""
    frozen = world.run("install", "-g", "--frozen")
    assert _servers_by_harness(world.home) == expected, _evidence(frozen)
    # audit has no -g: it audits the user installation from its own directory.
    audited = world.apm(world.home / ".apm", "audit", "--ci")
    assert audited.returncode == 0, _evidence(audited)
    assert _servers_by_harness(world.home) == expected, _evidence(audited)


_PARKED_COPILOT_7465 = KnownFailure(
    "#7465",
    "a parked plugin's servers stay out of Copilot at user scope, where its skills and hooks "
    "deploy loose (as in 1.0.1)",
    r"\(set\(\), set\(\)\) == \(set\(\), \{'echo-(srv|lsp)'\}\)",
)


@_PARKED_COPILOT_7465.mark()
def test_mixed_targets_configure_the_server_for_the_harness_it_deploys_to_loose(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7465: at [claude, copilot] the parked plugin is routed to Claude alone, so
    Copilot, where its skills and hooks deploy loose, gets its MCP server and Claude
    does not: the first install configures the server for exactly the harnesses it
    deploys to. A second install and update change no byte; --frozen and audit --ci
    agree; uninstall removes it from Copilot only, Claude's config byte-equal."""
    world = _UserWorld(tmp_path, apm_binary_path)
    claude_config = world.home / ".claude.json"
    claude_config.write_text('{"theme": "dark"}\n', encoding="utf-8")
    claude_bytes = claude_config.read_bytes()
    world.declare(world.bundle, targets=_MIXED_TARGETS)
    expected = (set(), {_SERVER})

    installed = world.run("install", "-g")

    assert _PARKED in installed.stdout + installed.stderr, _evidence(installed)
    assert _servers_by_harness(world.home) == expected, _evidence(installed)
    assert claude_config.read_bytes() == claude_bytes, _evidence(installed)
    after_install = world.snapshot()
    again = world.run("install", "-g")
    assert _changed(after_install, world.snapshot()) == set(), _evidence(again)
    _assert_frozen_and_audit_agree(world, expected)

    updated = world.run("update", "-g", "-y")

    assert _servers_by_harness(world.home) == expected, _evidence(updated)
    assert _changed(after_install, world.snapshot()) <= set(_UPDATE_BOOKKEEPING), _evidence(updated)
    _assert_frozen_and_audit_agree(world, expected)

    removed = world.run("uninstall", "-g", world.bundle.as_posix())

    assert _servers_by_harness(world.home) == (set(), set()), _evidence(removed)
    assert claude_config.read_bytes() == claude_bytes, _evidence(removed)


def test_an_admitted_plugin_at_mixed_targets_writes_the_same_servers_on_every_run(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7465: the first install, with no lock record yet, withholds the server from
    exactly the harness the record names on later runs (Claude loads it whole)."""
    world = _UserWorld(tmp_path, apm_binary_path)
    world.declare(world.bundle, targets=_MIXED_TARGETS, skills=False)

    first = world.run("install", "-g")

    assert _PARKED not in first.stdout + first.stderr, _evidence(first)
    assert _servers_by_harness(world.home) == (set(), {_SERVER}), _evidence(first)
    again = world.run("install", "-g")
    assert _servers_by_harness(world.home) == (set(), {_SERVER}), _evidence(again)
    updated = world.run("update", "-g", "-y")
    assert _servers_by_harness(world.home) == (set(), {_SERVER}), _evidence(updated)


def test_a_native_plugin_declared_for_claude_keeps_its_server_out_of_copilot(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7465: at targets [claude, copilot], a native plugin whose dependency declares
    ``targets: [claude]`` deploys nothing loose to Copilot, so its MCP server reaches
    neither harness, on install, a repeat and update; --frozen and audit --ci agree.
    Red with the routed harnesses alone as the withheld set: the server reaches
    Copilot."""
    world = _UserWorld(tmp_path, apm_binary_path)
    (world.home / ".apm" / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\ndependencies:\n  apm:\n"
        + _edge(world.bundle.as_posix(), "claude"),
        encoding="utf-8",
    )
    expected: tuple[set[str], set[str]] = (set(), set())

    for args in (("install", "-g"), ("install", "-g"), ("update", "-g", "-y")):
        ran = world.run(*args)
        assert _servers_by_harness(world.home) == expected, _evidence(ran)
    _assert_frozen_and_audit_agree(world, expected)


def _lsp_by_harness(home: Path) -> tuple[set[str], set[str]]:
    claude = home / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"
    return _servers(claude, "lspServers"), _servers(
        home / ".copilot" / "lsp-config.json", "lspServers"
    )


@pytest.mark.parametrize(
    ("targets", "expected"),
    [
        pytest.param("[claude]", (set(), set()), id="claude"),
        pytest.param(
            _MIXED_TARGETS,
            (set(), {_LSP_SERVER}),
            id="claude-copilot",
            marks=_PARKED_COPILOT_7465.mark(),
        ),
    ],
)
def test_update_withholds_a_parked_plugin_lsp_server_as_install_does(
    tmp_path: Path, apm_binary_path: Path, targets: str, expected: tuple[set[str], set[str]]
) -> None:
    """#7465: update decides a parked plugin's LSP server with the same native routes
    as its MCP server, so the server never reaches Claude loose, where install withheld
    it; Copilot, where the plugin deploys loose, keeps it. Red when update prepares LSP
    without the routes: update writes it to ~/.claude/skills/apm-lsp."""
    world = _UserWorld(tmp_path, apm_binary_path, lsp=True)
    world.declare(world.bundle, targets=targets)
    installed = world.run("install", "-g")
    assert _PARKED in installed.stdout + installed.stderr, _evidence(installed)
    assert _lsp_by_harness(world.home) == expected, _evidence(installed)
    world.run("install", "-g")
    after_install = world.snapshot()

    updated = world.run("update", "-g", "-y")

    assert _lsp_by_harness(world.home) == expected, _evidence(updated)
    assert _changed(after_install, world.snapshot()) <= set(_UPDATE_BOOKKEEPING), _evidence(updated)


_DEPENDENCY_TARGETS_7406 = KnownFailure(
    "#7406",
    "a dependency's own targets do not scope an admitted native plugin's MCP server: "
    "Copilot gets it on every run",
    r"\(set\(\), \{'echo-srv'\}\)",
)


@_DEPENDENCY_TARGETS_7406.mark()
def test_an_admitted_native_plugin_declared_for_claude_keeps_its_server_out_of_copilot(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """At targets [claude, copilot], an admitted native plugin (no skills selection)
    whose dependency declares ``targets: [claude]`` deploys nothing loose to Copilot,
    so its MCP server should reach neither harness on any run. Once recorded, its
    native record decides alone ({claude}), and the dependency's own targets are
    not read there (#7406)."""
    world = _UserWorld(tmp_path, apm_binary_path)
    (world.home / ".apm" / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\ndependencies:\n  apm:\n"
        f"    - path: {world.bundle.as_posix()}\n      targets: [claude]\n",
        encoding="utf-8",
    )
    seen = []
    for args in (("install", "-g"), ("install", "-g"), ("update", "-g", "-y")):
        ran = world.run(*args)
        assert _PARKED not in ran.stdout + ran.stderr, _evidence(ran)
        seen.append(_servers_by_harness(world.home))
    assert seen == [(set(), set())] * 3, seen


def test_the_commit_gate_projects_a_declared_native_plugin_server_as_install_routes_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7465 (L1): the commit gate's projected MCP merge reads the one withheld rule. At
    targets [claude, copilot], a native plugin declared for claude deploys nothing loose
    to Copilot, so a server of the user's own in ~/.copilot/mcp-config.json under the same
    name is no collision: install succeeds and leaves that file byte-equal. Red when the
    gate projects with the routed harnesses alone (it would place the server in Copilot
    and refuse the collision)."""
    world = _UserWorld(tmp_path, apm_binary_path)
    (world.home / ".apm" / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\ndependencies:\n  apm:\n"
        + _edge(world.bundle.as_posix(), "claude"),
        encoding="utf-8",
    )
    config = world.home / ".copilot" / "mcp-config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        json.dumps({"mcpServers": {_SERVER: {"command": "my-own-echo"}}}), encoding="utf-8"
    )
    before = config.read_bytes()

    ran = world.run("install", "-g")

    assert config.read_bytes() == before, _evidence(ran)
    assert _claude_servers(world.home) == set(), _evidence(ran)


@pytest.mark.parametrize(
    ("targets", "expected"),
    [("[claude]", (set(), set())), ("[copilot]", (set(), {_SERVER}))],
    ids=["claude", "copilot"],
)
def test_single_target_installs_configure_the_server_as_on_main(
    tmp_path: Path, apm_binary_path: Path, targets: str, expected: tuple[set[str], set[str]]
) -> None:
    """Control (#7465): one target routes the bundle as before, so install and update
    configure its server exactly as main does (parked for Claude, loose for Copilot)."""
    world = _UserWorld(tmp_path, apm_binary_path)
    world.declare(world.bundle, targets=targets)

    installed = world.run("install", "-g")

    parked = targets == "[claude]"
    assert (_PARKED in installed.stdout + installed.stderr) is parked, _evidence(installed)
    assert _servers_by_harness(world.home) == expected, _evidence(installed)
    updated = world.run("update", "-g", "-y")
    assert _servers_by_harness(world.home) == expected, _evidence(updated)


def test_the_printed_unpark_step_lets_install_and_update_load_the_server(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _UserWorld(tmp_path, apm_binary_path)
    world.declare(world.bundle)
    installed = world.run("install", "-g")
    step = "Remove the skills: selection to install the complete plugin"
    assert step in installed.stdout + installed.stderr, _evidence(installed)

    # WHEN: the printed step, as printed: the skills selection is removed.
    world.declare(world.bundle, skills=False)
    unparked = world.run("install", "-g")
    assert _PARKED not in unparked.stdout + unparked.stderr, _evidence(unparked)
    updated = world.run("update", "-g", "-y")

    # THEN: Claude loads the whole plugin, its server included, after both.
    settings = json.loads((world.home / ".claude" / "settings.json").read_text("utf-8"))
    assert [key for key, on in settings["enabledPlugins"].items() if on] == [
        next(iter(settings["enabledPlugins"]))
    ], settings
    plugin_mcp = world.home / ".agents" / "plugins" / "producer" / ".mcp.json"
    assert _servers(plugin_mcp) == {_SERVER}, _evidence(updated)
    assert _claude_servers(world.home) == set(), _evidence(updated)  # never also loose


def test_project_update_keeps_the_loose_plugin_server_install_wrote(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: at project scope the same recipe deploys loose, so install, a
    reinstall and update all leave ``.mcp.json`` byte-equal (as on main)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    def apm(cwd: Path, *args: str) -> CommandResult:
        result = runner.run(args, cwd=cwd, env=env)
        _assert_output_oracles(result)
        return result

    producer = isolated.work_root / "producer"
    _write_producer(producer)
    assert apm(producer, "pack").returncode == 0
    project = isolated.work_root / "consumer"
    (project / ".claude").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: cons\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ../producer/build/producer-1.0.0\n"
        "      skills: ['*']\n",
        encoding="utf-8",
    )
    config = project / ".mcp.json"

    installed = apm(project, "install")
    assert installed.returncode == 0, _evidence(installed)
    assert "Parked native plugin" not in installed.stdout + installed.stderr, _evidence(installed)
    written = config.read_bytes()
    assert set(json.loads(written)["mcpServers"]) == {_SERVER}, _evidence(installed)

    again = apm(project, "install")
    assert again.returncode == 0, _evidence(again)
    assert config.read_bytes() == written, _evidence(again)
    updated = apm(project, "update", "-y")
    assert updated.returncode == 0, _evidence(updated)
    assert config.read_bytes() == written, _evidence(updated)


def _declare_gated(world: _UserWorld, *, skills: bool, own_copilot_server: bool = False) -> None:
    """Targets [claude, copilot] with the executables gate on (no grant yet)."""
    selection = "\n      skills: ['*']" if skills else ""
    (world.home / ".apm" / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ntargets: {_MIXED_TARGETS}\n"
        "executables:\n  allow: {}\n"
        f"dependencies:\n  apm:\n    - path: {world.bundle.as_posix()}{selection}\n",
        encoding="utf-8",
    )


def _every_harness_server(
    home: Path,
) -> tuple[tuple[set[str], set[str]], tuple[set[str], set[str]]]:
    return _servers_by_harness(home), _lsp_by_harness(home)


_NONE = ((set(), set()), (set(), set()))


def _approve_then_change(world: _UserWorld) -> tuple[CommandResult, CommandResult]:
    """Install (parked: nothing approved yet), approve the plugin, install it twice (the
    second run reads its native record), then change one byte of its content and repack;
    return the second approved install and the changed one."""
    world.run("install", "-g")
    world.run("approve", "-g", world.bundle.as_posix())
    world.run("install", "-g")
    approved = world.run("install", "-g")
    script = world.producer / "scripts" / "check.sh"
    script.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    repacked = world.apm(world.producer, "pack")
    assert repacked.returncode == 0, _evidence(repacked)
    return approved, world.run("install", "-g")


def test_a_plugin_parked_for_changed_content_keeps_its_servers_out_of_copilot(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """At [claude, copilot] an approved plugin's servers reach Copilot, where it deploys
    loose (#7465). Once its content changes since approval it is parked and deployed
    nowhere, so install, update, --frozen and audit --ci keep its MCP and LSP servers
    out of Copilot too, as before #7835. Red when the park withholds them only from
    the harness that loads the plugin natively."""
    world = _UserWorld(tmp_path, apm_binary_path, lsp=True)
    _declare_gated(world, skills=False)

    approved, installed = _approve_then_change(world)

    assert _PARKED not in approved.stdout + approved.stderr, _evidence(approved)
    assert _every_harness_server(world.home) == (
        (set(), {_SERVER}),
        (set(), {_LSP_SERVER}),
    ), _evidence(approved)
    assert "content changed since approval" in installed.stdout + installed.stderr, _evidence(
        installed
    )
    assert _every_harness_server(world.home) == _NONE, _evidence(installed)
    updated = world.run("update", "-g", "-y")
    assert _every_harness_server(world.home) == _NONE, _evidence(updated)
    _assert_frozen_and_audit_agree(world, (set(), set()))
    assert _lsp_by_harness(world.home) == (set(), set())


def test_a_plugin_parked_for_its_skills_selection_and_unapproved_content_keeps_its_servers_out_of_both(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Both reasons park the plugin: its skills selection, and content changed since
    approval. Whichever reason wins, the trust verdict refuses it, so install and
    update keep its MCP and LSP servers out of both harnesses. Red when a skills
    selection park withholds them only from Claude."""
    world = _UserWorld(tmp_path, apm_binary_path, lsp=True)
    _declare_gated(world, skills=True)

    _approved, installed = _approve_then_change(world)

    assert _PARKED in installed.stdout + installed.stderr, _evidence(installed)
    assert _every_harness_server(world.home) == _NONE, _evidence(installed)
    updated = world.run("update", "-g", "-y")
    assert _every_harness_server(world.home) == _NONE, _evidence(updated)


def test_the_commit_gate_keeps_an_unapproved_parked_plugin_server_out_of_copilot(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The commit gate reads the same rule: a server of the user's own in
    ~/.copilot/mcp-config.json under the parked plugin's server name is no collision,
    so install succeeds and leaves that file byte-equal. Red when the gate projects the
    parked plugin's server into Copilot (it refuses the collision)."""
    world = _UserWorld(tmp_path, apm_binary_path)
    _declare_gated(world, skills=False)
    config = world.home / ".copilot" / "mcp-config.json"
    config.write_text(
        json.dumps({"mcpServers": {_SERVER: {"command": "my-own-echo"}}}), encoding="utf-8"
    )
    before = config.read_bytes()

    ran = world.run("install", "-g")

    assert _PARKED in ran.stdout + ran.stderr, _evidence(ran)
    assert config.read_bytes() == before, _evidence(ran)
    assert _claude_servers(world.home) == set(), _evidence(ran)
