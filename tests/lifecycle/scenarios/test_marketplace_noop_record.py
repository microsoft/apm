"""A converged catalog plugin install is served by the verified-state record (#6332).

PROMISE: P-INV-I2 -- repeating a converged install changes no bytes, and a
catalog entry that resolves to a plugin folder costs what a plain repository row
costs: once proven, the repeat is served by the verified-state record, even when
Copilot loads the plugin natively from ``.agents/plugins`` (source: #6332 item 5,
the plain-repository control).
PROMISE: P-INV-I4 -- a tampered, truncated or missing native root file, a widened
file mode, an edited Copilot settings entry, a moved catalog entry or a moved
commit is never served by the record: the next install decides again and
restores the deployment.
PROMISE: P-INV-I1 -- the record is no more lenient than the full pipeline: a
policy that denies the source refuses the repeat install, as for a plain row.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.builder import marketplace_document
from tests.lifecycle.world.services import MARKETPLACE_NAME, MARKETPLACE_REPO, ORG

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I4"),
]

_HIT = "[i] verdict record: hit"
_REPO = f"{ORG}/p-skill"
_TAG = "v1.1.0"
_PLUGIN = "p-cplug"
_DIR = f"plugins/{_PLUGIN}"
_SETTINGS = ".github/copilot/settings.json"


def _run(world: World, *argv: str) -> str:
    result = driver.run(world, argv)
    assert result.returncode == 0, f"{argv}: {result.stdout}{result.stderr}"
    return result.stdout + result.stderr


def _publish(world: World, body: str = "Claude-format plugin skill.", tag: str = _TAG) -> None:
    manifest = json.dumps({"name": _PLUGIN, "version": "1.0.0", "description": "p"})
    skill = f"---\nname: {_PLUGIN}\ndescription: lifecycle plugin skill.\n---\n\n{body}\n"
    files = {
        f"{_DIR}/.claude-plugin/plugin.json": manifest + "\n",
        f"{_DIR}/skills/{_PLUGIN}/SKILL.md": skill,
    }
    world.services.publish_revision(_REPO, files, tag=tag)


def _list_in_catalog(world: World, subdir: str = _DIR, ref: str = _TAG) -> None:
    """The world catalog gains an entry that resolves to a repository plugin folder."""
    document = marketplace_document()
    entry = {
        "name": _PLUGIN,
        "description": "Lifecycle plugin folder entry",
        "source": {"source": "github", "repo": _REPO, "path": subdir, "ref": ref},
    }
    document["plugins"] = [*document["plugins"], entry]  # type: ignore[misc]
    text = json.dumps(document, indent=2) + "\n"
    world.services.publish_revision(
        f"{ORG}/{MARKETPLACE_REPO}", {".claude-plugin/marketplace.json": text}
    )


def _target(world: World, *targets: str) -> None:
    path = world.project / "apm.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data["targets"] = list(targets)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _converge(world: World, *targets: str, before_record=None) -> None:
    """Install the catalog plugin, then prove the no-op once: it records."""
    # A CA directory turns the record off (verdict_record._NO_HIT_ENV); these cells need it on.
    world.env.pop("SSL_CERT_DIR", None)
    world.env["APM_INSTALL_FAST_PATH"] = "verdict"
    _publish(world)
    _list_in_catalog(world)
    _target(world, *(targets or ("copilot",)))
    _run(world, "marketplace", "add", world.services.marketplace_url)
    _run(world, "install", f"{_PLUGIN}@{MARKETPLACE_NAME}")
    lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert f"discovered_via: {MARKETPLACE_NAME}" in lock, "precondition: a catalog row"
    assert "native_plugin:" in lock, "precondition: a native row"
    if before_record is not None:
        before_record(world)
    recorded = _run(world, "install")  # a verified no-op: it writes the record
    assert "[i] verdict record: recorded" in recorded, recorded


def _native_skill(world: World) -> Path:
    return world.project / ".agents/plugins" / _PLUGIN / "skills" / _PLUGIN / "SKILL.md"


def test_a_converged_native_catalog_plugin_replays_its_record(lifecycle_world: World) -> None:
    """Red at main: a native row never recorded (``verdict_record.unknown("native
    plugin")``), so every repeat re-proved the deployed state, 3.7x the control."""
    world = lifecycle_world
    _converge(world)
    before = _native_skill(world).read_bytes()

    first, second = _run(world, "install"), _run(world, "install")

    assert _HIT in first, first
    assert _HIT in second, second
    assert _native_skill(world).read_bytes() == before


def _tamper(world: World) -> None:
    path = _native_skill(world)
    path.write_bytes(path.read_bytes() + b"\nedit\n")


def _truncate(world: World) -> None:
    path = _native_skill(world)
    path.write_bytes(path.read_bytes()[:10])


def _delete(world: World) -> None:
    _native_skill(world).unlink()


def _widen_mode(world: World) -> None:
    _native_skill(world).chmod(0o666)


def _drop_settings_entry(world: World) -> None:
    path = world.project / _SETTINGS
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data.pop("enabledPlugins"), "precondition: Copilot's plugin entry"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _edit_claude_settings(world: World) -> None:
    """Copilot-only world: Claude's project settings are keyed too (native_replay)."""
    path = world.project / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"enabledPlugins": {"other@elsewhere": true}}\n', encoding="utf-8")


DOUBTS = {
    "native-file-tampered": _tamper,
    "native-file-truncated": _truncate,
    "native-file-missing": _delete,
    "native-file-mode-widened": _widen_mode,
    "copilot-settings-entry-edited": _drop_settings_entry,
    "claude-settings-edited": _edit_claude_settings,
}


_POSIX_MODES = pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX permission bits: Windows reports one writable mode"
)


@pytest.mark.parametrize(
    "doubt",
    [pytest.param(d, marks=_POSIX_MODES) if "mode" in d else d for d in sorted(DOUBTS)],
)
def test_a_changed_native_deployment_is_never_replayed(lifecycle_world: World, doubt: str) -> None:
    """QL (b), (d), (f): the change misses the record; the full run restores the
    deployment (bytes, the owner-only mode, the settings entry), which then replays."""
    world = lifecycle_world
    _converge(world)
    assert _HIT in _run(world, "install"), "precondition: a recorded hit"
    skill, settings = _native_skill(world), world.project / _SETTINGS
    before = (skill.read_bytes(), stat.S_IMODE(skill.stat().st_mode), settings.read_bytes())

    DOUBTS[doubt](world)
    output = _run(world, "install")

    assert _HIT not in output, output
    after = (skill.read_bytes(), stat.S_IMODE(skill.stat().st_mode), settings.read_bytes())
    assert after == before, f"{doubt}: the full run left {after!r}, expected {before!r}"


@_POSIX_MODES
def test_a_source_exec_bit_change_redeploys_the_native_root(lifecycle_world: World) -> None:
    """Copilot review on 13c6a5dc (red at 13c6a5dc): a chmod +x on the source copy only
    misses the record, and the full run redeploys the native root with that bit."""
    world = lifecycle_world
    _converge(world)
    assert _HIT in _run(world, "install"), "precondition: a recorded hit"
    source = next((world.project / "apm_modules").rglob(f"skills/{_PLUGIN}/SKILL.md"))
    source.chmod(source.stat().st_mode | stat.S_IXUSR)

    output = _run(world, "install")

    assert _HIT not in output, output
    assert _native_skill(world).stat().st_mode & stat.S_IXUSR, "the native root kept the old mode"


def _move_entry(world: World) -> None:
    _publish(world)
    _publish_folder_at(world, "plugins/p-moved")
    _list_in_catalog(world, subdir="plugins/p-moved")


def _move_commit(world: World) -> None:
    _publish(world, body="Second revision.", tag=_TAG)  # the tag now names a new commit


def _publish_folder_at(world: World, subdir: str) -> None:
    manifest = json.dumps({"name": _PLUGIN, "version": "1.0.0", "description": "p"})
    skill = f"---\nname: {_PLUGIN}\ndescription: moved.\n---\n\nMoved plugin skill.\n"
    files = {
        f"{subdir}/.claude-plugin/plugin.json": manifest + "\n",
        f"{subdir}/skills/{_PLUGIN}/SKILL.md": skill,
    }
    world.services.publish_revision(_REPO, files, tag=_TAG)


BINDING_MOVES = {"catalog-entry-moved": _move_entry, "commit-moved": _move_commit}


@pytest.mark.parametrize("move", sorted(BINDING_MOVES))
def test_a_moved_catalog_binding_is_never_replayed(lifecycle_world: World, move: str) -> None:
    """QL (b): the lock binds the catalog row (docs: installing-from-marketplaces), so a
    plain install keeps the locked bytes; ``apm update`` rebinds it, and the next
    install is decided again, never served by the record of the old binding."""
    world = lifecycle_world
    _converge(world)
    assert _HIT in _run(world, "install"), "precondition: a recorded hit"
    locked = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")

    BINDING_MOVES[move](world)
    _run(world, "marketplace", "update", MARKETPLACE_NAME)
    kept = _run(world, "install")
    assert (world.project / "apm.lock.yaml").read_text(encoding="utf-8") == locked, kept
    _run(world, "update", "--yes")
    rebound = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    output = _run(world, "install")

    assert rebound != locked, f"{move}: apm update kept the old binding"
    assert _HIT not in output, output


@pytest.mark.parametrize("world_kind", ["plain-row", "native-catalog-row"])
def test_a_policy_that_denies_the_source_refuses_the_repeat(
    lifecycle_world: World, world_kind: str
) -> None:
    """QL (c): once an org policy denying the source governs the project, the repeat
    install is refused for a catalog row exactly as for a plain row; neither replays
    (the remote that names the org is a verdict input, .git/config)."""
    world = lifecycle_world
    if world_kind == "plain-row":
        world.env.pop("SSL_CERT_DIR", None)
        world.env["APM_INSTALL_FAST_PATH"] = "verdict"
        _run(world, "install", world.packages["p-skill:git"].spec)
        _run(world, "install")
    else:
        _converge(world)
    assert _HIT in _run(world, "install"), "precondition: a recorded hit"

    use_policy(world, "deny-p-skill-tree")
    result = driver.run(world, ("install",))

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert _HIT not in output, output
    assert "p-skill" in output, output


def _trust_in_claude(world: World) -> None:
    """Claude Code's folder trust, where its owner reads it (claude_marketplaces._claude_trust_file)."""
    configured = world.env.get("CLAUDE_CONFIG_DIR")
    config = Path(configured) if configured else world.home
    config.mkdir(parents=True, exist_ok=True)
    trusted = {"projects": {str(world.project.resolve()): {"hasTrustDialogAccepted": True}}}
    (config / ".claude.json").write_text(json.dumps(trusted), encoding="utf-8")


def _claude_plugins(world: World) -> Path:
    configured = world.env.get("CLAUDE_CONFIG_DIR")
    return (Path(configured) if configured else world.home / ".claude") / "plugins"


def _marketplace(world: World) -> str:
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    rows = [row for row in lock["dependencies"] if row.get("native_plugin")]
    return rows[0]["native_plugin"]["marketplace"]["name"]


def _claude_session_installed(world: World) -> None:
    """What a Claude session leaves after loading the plugin: its install entry and tree."""
    plugins, marketplace = _claude_plugins(world), _marketplace(world)
    tree = plugins / "cache" / marketplace / _PLUGIN / "1.0.0"
    (tree / "skills" / _PLUGIN).mkdir(parents=True)
    (tree / "skills" / _PLUGIN / "SKILL.md").write_text("Claude's copy.\n", encoding="utf-8")
    install = {"scope": "project", "projectPath": str(world.project), "installPath": str(tree)}
    installed = {"version": 2, "plugins": {f"{_PLUGIN}@{marketplace}": [install]}}
    (plugins / "installed_plugins.json").write_text(json.dumps(installed), encoding="utf-8")


def test_a_claude_only_catalog_plugin_replays_before_any_claude_session(
    lifecycle_world: World,
) -> None:
    """Seat J's real layout (#6332 comment 7788205483; red at 862ec42f): a trusted
    Claude-only project that APM registered, where Claude itself never ran, so
    ``installed_plugins.json`` does not exist. The repeat is served by the record."""
    world = lifecycle_world
    _trust_in_claude(world)
    _converge(world, "claude")
    assert (_claude_plugins(world) / "known_marketplaces.json").is_file(), "APM registered it"
    assert not (_claude_plugins(world) / "installed_plugins.json").exists(), "no Claude session"

    output = _run(world, "install")

    assert _HIT in output, output


def test_a_claude_loaded_catalog_plugin_replays_until_its_registration_changes(
    lifecycle_world: World,
) -> None:
    """INT/QL ruling (red at main: a row Claude loads never recorded): a converged
    Claude + Copilot catalog row is served by the record; removing its registry entry
    out of band misses, and the full run registers it again (#6361's check)."""
    world = lifecycle_world
    _trust_in_claude(world)
    _converge(world, "claude", "copilot", before_record=_claude_session_installed)
    known = _claude_plugins(world) / "known_marketplaces.json"
    marketplace = _marketplace(world)
    assert _HIT in _run(world, "install")

    data = json.loads(known.read_text(encoding="utf-8"))
    entry = data.pop(marketplace)
    known.write_text(json.dumps(data), encoding="utf-8")
    result = driver.run(world, ("install",))

    assert result.returncode == 0, result.stdout + result.stderr
    assert _HIT not in result.stderr, result.stderr
    registered = json.loads(known.read_text(encoding="utf-8"))[marketplace]
    # The full run writes the entry anew; only its stamp (lastUpdated) moves.
    assert {k: v for k, v in registered.items() if k != "lastUpdated"} == {
        k: v for k, v in entry.items() if k != "lastUpdated"
    }


def _durable(world: World) -> dict[str, bytes]:
    """The lock, the native roots and the settings an install writes, by content."""
    files = {"apm.lock.yaml": (world.project / "apm.lock.yaml").read_bytes()}
    for name in (".agents", ".github", ".claude"):
        for path in sorted((world.project / name).rglob("*")):
            if path.is_file():
                files[path.relative_to(world.project).as_posix()] = path.read_bytes()
    return files


# Not "scope": the world fixture seeds home harnesses for a scope="user" cell, and a
# home harness is a personal target, so the project install would decline the native
# replay (#6616) and never record. The install here is always project scope.
@pytest.mark.parametrize("deny_scope", ["project", "user"])
def test_a_deny_after_a_hit_is_decided_as_the_full_run_decides(
    lifecycle_world: World, deny_scope: str
) -> None:
    """QL proof (2): `apm deny` writes apm.yml or the user config (both verdict
    inputs), so the next install misses, and its outcome equals a forced full run's."""
    world = lifecycle_world
    _converge(world)
    assert _HIT in _run(world, "install"), "precondition: a recorded hit"
    _run(world, "deny", f"{_REPO}/{_DIR}", *(("--user",) if deny_scope == "user" else ()))

    decided = driver.run(world, ("install",))
    after = _durable(world)
    world.env["APM_INSTALL_FAST_PATH"] = "off"
    full = driver.run(world, ("install",))

    assert _HIT not in decided.stderr, decided.stderr
    assert decided.returncode == full.returncode, decided.stdout + full.stdout
    assert _durable(world) == after, "the full run changed what the decided install left"
