"""APMLifecycle: a repeat install replays a project whose lock records native plugins (#6361).

PROMISE: P-INV-I2 -- repeating a converged ``apm install`` changes no bytes; the
replay serves it only while every recorded native plugin root, its settings
entries and Claude's marketplace registry are in place, and any difference
(a deleted root, an edited or removed settings entry, a pending Claude
release, owned Codex registrations) takes the full install, which converges
(source: src/apm_cli/install/native_replay.py, claude_plugins/registrar.py
project_replay_refusal).
CELL: OP=install(repeat) SRC=git PRIM=plugin(native) SCOPE=project TGT=claude+copilot
DEPLOYED=intact|root-deleted|entry-edited|entry-removed|release-pending|codex-owned
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.integration._install_audit_replay_kit import ReplayWorld, Shape, tree_digest, write

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I2", "P-INV-I7"),
]

_HIT = "install fast path: no-op (desired state already deployed)"


def _plugin(root: Path, name: str) -> None:
    write(root / ".claude-plugin/plugin.json", json.dumps({"name": name, "version": "1.0.0"}))
    write(root / "skills/alpha/SKILL.md", "---\nname: alpha\ndescription: alpha\n---\nAlpha.\n")


def _world(
    tmp_path: Path,
    apm_binary_path: Path,
    targets: tuple[str, ...],
    author: Callable[[Path, str], None] = _plugin,
    *install_args: str,
) -> ReplayWorld:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    dep = world.publish("kit", author)
    sha = world.git(world.repos["kit"].worktree, "rev-parse", "HEAD").strip()
    world.manifest(Shape(deps=[f"{dep}#{sha}"], uninstall="", targets=targets))
    claude_json = world.isolated.home / ".claude.json"
    trusted = {"projects": {str(world.project.resolve()): {"hasTrustDialogAccepted": True}}}
    claude_json.write_text(json.dumps(trusted), encoding="utf-8")
    world.env = {**world.env, "APM_INSTALL_FAST_PATH": "trace", "NO_COLOR": "1"}
    world.apm("install", *install_args)
    assert (world.project / ".agents/plugins/kit").is_dir()
    return world


def _state(world: ReplayWorld) -> dict[str, bytes]:
    """Project bytes plus the HOME state native registration writes."""
    state = {f"project/{k}": v for k, v in tree_digest(world.project).items()}
    for root in (world.isolated.home / ".claude", world.isolated.config_root):
        if root.exists():
            state.update({f"{root.name}/{k}": v for k, v in tree_digest(root).items()})
    known = state.get(".claude/plugins/known_marketplaces.json")
    if known:  # a re-registered entry carries its own time
        entries = json.loads(known)
        for entry in entries.values():
            entry.pop("lastUpdated", None)
        state[".claude/plugins/known_marketplaces.json"] = json.dumps(entries).encode()
    return state


def _timeless(text: str) -> list[str]:
    return [re.sub(r"\d+(\.\d+)?s\b", "<T>", line) for line in text.splitlines()]


def _install(world: ReplayWorld, **env: str):
    saved = world.env
    world.env = {**saved, **env}
    try:
        return world.apm("install", expect=None)
    finally:
        world.env = saved


def _assert_full_run_converged(world: ReplayWorld, reason: str) -> None:
    """The fallback names *reason* and leaves the state a full install leaves."""
    fallback = _install(world)
    assert f"install fast path: full run ({reason})" in fallback.stderr, fallback.stderr
    after = _state(world)
    full = _install(world, APM_INSTALL_FAST_PATH="0")
    assert full.returncode == fallback.returncode, (fallback.stdout, full.stdout)
    assert _state(world) == after


def _set_ci(world: ReplayWorld, ci: bool) -> None:
    """Run the world's later installs as CI (verdict recording off) or as a developer."""
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    world.env = {k: v for k, v in world.env.items() if k not in CI_ENV_VARS}
    if ci:
        world.env["CI"] = "true"


def _verdict_writes(before: dict[str, bytes], after: dict[str, bytes]) -> set[str]:
    """The state paths that changed, with the verdict record's name folded to <sha>."""
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    return {re.sub(r"verdicts/[0-9a-f]+\.json$", "verdicts/<sha>.json", k) for k in changed}


_VERDICT_RECORD = {".apm/verdict.key", ".apm/verdicts/<sha>.json"}
# A developer's later repeat hits the verified no-op its first repeat recorded.
_RECORD_HIT = "install fast path: no-op (verified-state record)"


def _replayed(result) -> bool:
    return _HIT in result.stderr or _RECORD_HIT in result.stderr


@pytest.mark.parametrize("ci", [False, True], ids=["dev", "ci"])
def test_a_repeat_install_with_native_plugins_replays_and_writes_nothing(
    tmp_path: Path, apm_binary_path: Path, ci: bool
) -> None:
    """A replay writes no project or HOME state. On a developer host the first repeat
    records the verified no-op (the verdict key and one record), and the next writes
    nothing; CI never records, so every repeat writes nothing."""
    world = _world(tmp_path, apm_binary_path, ("claude", "copilot"))
    _set_ci(world, ci)
    before = _state(world)
    full = _install(world, APM_INSTALL_FAST_PATH="0")

    for repeat in range(2):
        hit = _install(world)
        assert hit.returncode == 0, hit.stderr
        assert _replayed(hit), hit.stderr
        recorded = set() if ci or repeat else _VERDICT_RECORD
        assert _verdict_writes(before, _state(world)) == recorded, hit.stderr
        before = _state(world)
    # The replay prints the full run's lines, native-route notice and summary included.
    assert _timeless(hit.stdout) == _timeless(full.stdout)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("root-deleted", "native plugin directory"),
        ("root-edited", "native plugin directory"),
        ("claude-binding-edited", "native plugin settings entry"),
        ("copilot-entry-removed", "native plugin settings entry"),
        ("registry-entry-removed", "claude marketplace registration"),
        ("catalog-crlf", "native plugin catalog"),
        # The full run's layout guard refuses a linked catalog; a byte-equal one too (#6376).
        pytest.param(
            "catalog-symlink",
            "native plugin catalog",
            marks=pytest.mark.skipif(os.name == "nt", reason="POSIX symlink"),
        ),
    ],
)
def test_a_changed_registration_takes_the_full_install(
    tmp_path: Path, apm_binary_path: Path, change: str, reason: str
) -> None:
    world = _world(tmp_path, apm_binary_path, ("claude", "copilot"))
    assert _HIT in _install(world).stderr  # converged, and a verdict may be recorded
    converged = _state(world)
    root = world.project / ".agents/plugins/kit"
    claude = world.project / ".claude/settings.json"
    copilot = world.project / ".github/copilot/settings.json"
    if change == "root-deleted":
        for path in sorted(root.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        root.rmdir()
    elif change == "root-edited":
        (root / "skills/alpha/SKILL.md").write_text("edited\n", encoding="utf-8")
    elif change == "claude-binding-edited":
        doc = json.loads(claude.read_text("utf-8"))
        (name,) = doc["extraKnownMarketplaces"]
        doc["extraKnownMarketplaces"][name]["source"]["path"] = "./elsewhere"
        claude.write_text(json.dumps(doc), encoding="utf-8")
    elif change == "copilot-entry-removed":
        doc = json.loads(copilot.read_text("utf-8"))
        doc["enabledPlugins"] = {}
        copilot.write_text(json.dumps(doc), encoding="utf-8")
    elif change == "catalog-crlf":
        catalog = world.project / ".agents/plugins/.claude-plugin/marketplace.json"
        catalog.write_bytes(catalog.read_bytes().replace(b"\n", b"\r\n"))
    elif change == "catalog-symlink":
        catalog = world.project / ".agents/plugins/.claude-plugin/marketplace.json"
        twin = tmp_path / "linked-marketplace.json"
        twin.write_bytes(catalog.read_bytes())
        catalog.unlink()
        catalog.symlink_to(twin)
    else:
        known = world.isolated.home / ".claude/plugins/known_marketplaces.json"
        known.write_text("{}\n", encoding="utf-8")

    _assert_full_run_converged(world, reason)
    if change not in {"claude-binding-edited", "catalog-symlink"}:
        # APM never rewrites a binding it did not write, nor writes through a link.
        assert _state(world) == converged


def test_a_pending_claude_release_takes_the_full_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot alone declares the plugin; APM's receipt still lists this root (#5258)."""
    world = _world(tmp_path, apm_binary_path, ("copilot",))
    assert _HIT in _install(world).stderr
    root = str((world.project / ".agents/plugins").resolve())
    registry = world.isolated.home / ".claude/plugins/known_marketplaces.json"
    settings = json.loads((world.project / ".github/copilot/settings.json").read_text("utf-8"))
    (name,) = settings["extraKnownMarketplaces"]
    entry = {"source": {"source": "directory", "path": root}, "installLocation": root}
    write(registry, json.dumps({name: entry}) + "\n")
    receipt = {"name": name, "root": root, "registry": str(registry)}
    write(
        world.isolated.config_root / "claude-known-marketplaces.json",
        json.dumps({"version": 3, "entries": {f"{name}@{registry}": receipt}}),
    )

    _assert_full_run_converged(world, "claude marketplace registration")
    assert json.loads(registry.read_text("utf-8")) == {}  # released
    assert _HIT in _install(world).stderr


@pytest.mark.parametrize(
    ("ci", "reason"),
    [
        (False, "native plugin with a personal harness selected"),
        # D3: CI selects no personal harness, so the saved one leaves the run's set.
        (True, "personal harness set changed"),
    ],
    ids=["dev", "ci"],
)
def test_in_a_git_checkout_a_personal_claude_takes_the_full_run_and_keeps_the_plugin(
    tmp_path: Path, apm_binary_path: Path, ci: bool, reason: str
) -> None:
    """Negative control for the outside-git replay (targets.md:69-71): in a git checkout
    a personal claude (saved for this clone) makes a native plugin take the full run,
    and that run keeps the plugin deployed (no release is lost)."""
    world = _world(tmp_path, apm_binary_path, ("copilot",))
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    world.env = {k: v for k, v in world.env.items() if k not in CI_ENV_VARS}
    if ci:
        world.env["CI"] = "true"
    world.git(world.project, "init", "-q", "--initial-branch=main")
    world.apm("targets", "add", "claude", "--local")  # this clone's personal claude
    assert _install(world, APM_INSTALL_FAST_PATH="0").returncode == 0

    replay = _install(world)

    assert replay.returncode == 0, (replay.stdout, replay.stderr)
    assert f"full run ({reason})" in replay.stderr
    assert (world.project / ".agents/plugins/kit").is_dir()


def test_owned_codex_registrations_take_the_full_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path, ("claude", "copilot"))
    record = {
        "name": "kit",
        "source_hash": "sha256:" + "0" * 64,
        "snapshot": None,
        "config_path": str(world.isolated.home / ".codex/config.toml"),
        "pending": True,
    }
    write(
        world.project / ".codex-native/ownership.json",
        json.dumps({"version": 1, "plugins": {"test/kit": record}}),
    )

    _assert_full_run_converged(world, "codex native registrations")


@pytest.mark.parametrize("ci", [False, True], ids=["dev", "ci"])
def test_a_user_gitattributes_that_pins_the_roots_still_replays(
    tmp_path: Path, apm_binary_path: Path, ci: bool
) -> None:
    """The full run keeps a user's own file that leaves the roots unconverted. The
    replay writes nothing but, on a developer host, its first verified no-op record."""
    world = _world(tmp_path, apm_binary_path, ("claude", "copilot"))
    _set_ci(world, ci)
    attributes = world.project / ".agents/plugins/.gitattributes"
    attributes.write_text("# ours\n* -text\n", encoding="utf-8")
    assert _install(world, APM_INSTALL_FAST_PATH="0").returncode == 0
    before = _state(world)

    hit = _install(world)

    assert _HIT in hit.stderr, hit.stderr
    assert _verdict_writes(before, _state(world)) == (set() if ci else _VERDICT_RECORD)
    before = _state(world)
    again = _install(world)
    assert _replayed(again), again.stderr
    assert _verdict_writes(before, _state(world)) == set()


def test_a_plugin_shipping_executables_takes_the_full_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Whether its bin/ is trusted is this invocation's decision (--trust-bin, a TTY)."""

    def plugin(root: Path, name: str) -> None:
        _plugin(root, name)
        write(root / "bin/tool", "#!/bin/sh\nexit 0\n").chmod(0o755)

    world = _world(tmp_path, apm_binary_path, ("claude", "copilot"), plugin, "--trust-bin")

    repeat = _install(world)

    assert "install fast path: no-op" not in repeat.stderr, repeat.stderr


def test_a_verified_state_record_serves_a_native_plugin_project_until_its_registration_changes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6824: the record keys Claude's registry entries and the native roots' modes, so a
    converged Claude + Copilot native project is served by it; a wiped registry misses
    and the full run registers the marketplace again."""
    world = _world(tmp_path, apm_binary_path, ("claude", "copilot"))
    from apm_cli.install.verdict_record import _NO_HIT_ENV

    world.env = {k: v for k, v in world.env.items() if k not in _NO_HIT_ENV}
    runs = [_install(world) for _ in range(3)]  # converge, prove (it records), then hit
    assert "verified-state record" in runs[-1].stderr, runs[-1].stderr
    (world.isolated.home / ".claude/plugins/known_marketplaces.json").write_text("{}\n")

    repaired = _install(world)

    assert "verified-state record" not in repaired.stderr, repaired.stderr
    assert "full run (claude marketplace registration)" in repaired.stderr, repaired.stderr


def test_a_changed_plugin_approval_takes_the_full_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Native admission re-judges trust on every full run: with the executables gate
    on, a plugin pin that no longer matches parks the plugin (#6376 review)."""
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    world = _world(tmp_path, apm_binary_path, ("claude", "copilot"))
    manifest = world.project / "apm.yml"
    data = load_yaml(manifest)
    data["executables"] = {"allow": {}}  # the gate on; a skills-only plugin needs no pin
    dump_yaml(data, manifest)
    assert _install(world, APM_INSTALL_FAST_PATH="0").returncode == 0
    assert _HIT in _install(world).stderr  # converged under the gate: a hit is proven first
    data["executables"] = {"allow": {"test/kit": {"plugin": "sha256:" + "0" * 64}}}
    dump_yaml(data, manifest)

    _assert_full_run_converged(world, "native plugin admission")
    assert "Parked native plugin test/kit" in _install(world, APM_INSTALL_FAST_PATH="0").stdout


def test_a_target_without_native_support_takes_the_full_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A target that cannot load the plugin natively gets its skills loose, which only
    the full run deploys: adding one is never replayed (#6376 review)."""
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    world = _world(tmp_path, apm_binary_path, ("claude", "copilot"))
    assert _HIT in _install(world).stderr  # converged: a hit is proven first
    manifest = world.project / "apm.yml"
    data = load_yaml(manifest)
    data["targets"] = ["claude", "copilot", "cursor"]
    dump_yaml(data, manifest)

    _assert_full_run_converged(world, "native plugin loose target")
    loose = world.project / ".agents/skills/alpha/SKILL.md"  # cursor reads .agents/skills
    assert loose.is_file(), "the full run deploys it loose"
