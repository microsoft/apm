"""Install engine parity for subdirectory (virtual) and marketplace packages (#6332).

PROMISE: P-INV-I2 -- repeating a converged install changes no bytes, whichever
engine answers: a project whose dependency is a repository subdirectory, or a
marketplace entry that resolves to one, takes the fast path on a repeat install
(source: tests/lifecycle/scenarios/_engine_parity.py).
PROMISE: P-INV-I4 -- a tampered, truncated or missing deployed file, a changed
subdirectory selection, a changed commit or a moved catalog entry is honored by
the next install: the fast engine never replays it, and the result equals the
full pipeline's, byte for byte.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from tests.lifecycle.scenarios._engine_parity import (
    DIFF,
    FULL,
    NOOP,
    MissingDecision,
    Twin,
    _assert_decision,
    _deployed,
    make_twin,
)
from tests.lifecycle.world import World
from tests.lifecycle.world.builder import marketplace_document
from tests.lifecycle.world.services import MARKETPLACE_NAME, MARKETPLACE_REPO, ORG

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I4"),
]

_REPO = f"{ORG}/p-skill"
_TAG, _TAG2 = "v1.1.0", "v1.2.0"
_SUBDIRS = ("skills/p-sub", "skills/p-alt")
_PLUGIN = "p-sub"


@pytest.fixture
def twin(lifecycle_template: World, _world_dir: Path) -> Twin:
    # The short world root (Windows: git's '$GIT_DIR too big' workaround), both clones.
    return make_twin(lifecycle_template, _world_dir.parent)


def _skill(name: str, body: str) -> str:
    return f"---\nname: {name}\ndescription: lifecycle subdirectory skill.\n---\n\n{body}\n"


def _publish_subdirectories(twin: Twin, body: str = "Subdirectory skill.", tag: str = _TAG) -> None:
    """Two skill folders below one served repository, at *tag*."""
    files = {f"{sub}/SKILL.md": _skill(sub.rsplit("/", 1)[1], body) for sub in _SUBDIRS}
    twin.fast.services.publish_revision(_REPO, files, tag=tag)


def _list_in_catalog(twin: Twin, subdir: str = _SUBDIRS[0], name: str = _PLUGIN) -> None:
    """The world catalog gains an entry that resolves to a repository subdirectory."""
    document = marketplace_document()
    entry = {
        "name": name,
        "description": "Lifecycle subdirectory entry",
        "source": {"source": "github", "repo": _REPO, "path": subdir, "ref": _TAG},
    }
    document["plugins"] = [*document["plugins"], entry]  # type: ignore[misc]
    text = json.dumps(document, indent=2) + "\n"
    twin.fast.services.publish_revision(
        f"{ORG}/{MARKETPLACE_REPO}", {".claude-plugin/marketplace.json": text}
    )


def _declare_spec(world: World, spec: str) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.setdefault("dependencies", {})["apm"] = [spec]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _converge_subdirectory(twin: Twin) -> None:
    _publish_subdirectories(twin)
    twin.each(lambda w: _declare_spec(w, f"{_REPO}/{_SUBDIRS[0]}#{_TAG}"))
    twin.ok("install")


def _converge_marketplace(twin: Twin) -> None:
    _publish_subdirectories(twin)
    _list_in_catalog(twin)
    twin.ok("marketplace", "add", twin.fast.services.marketplace_url)
    twin.ok("install", f"{_PLUGIN}@{MARKETPLACE_NAME}")
    for world in twin.worlds:
        lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
        assert f"virtual_path: {_SUBDIRS[0]}" in lock, "the entry must lock a subdirectory"
        assert f"discovered_via: {MARKETPLACE_NAME}" in lock, "the row must keep its catalog"


CONVERGE: dict[str, Callable[[Twin], None]] = {
    "subdirectory": _converge_subdirectory,
    "marketplace": _converge_marketplace,
}


@pytest.mark.parametrize("world_kind", sorted(CONVERGE))
def test_repeat_install_takes_the_fast_path(twin: Twin, world_kind: str) -> None:
    """Red at main: the fast engine refused every subdirectory and marketplace row
    (``full run (virtual package)``); the replay must be byte-identical to a full run."""
    CONVERGE[world_kind](twin)
    _assert_decision(twin.ok("install"), NOOP)
    _assert_decision(twin.ok("install"), NOOP)
    _assert_decision(twin.ok("install", "--frozen"), NOOP)


def _tamper(world: World) -> None:
    path = _deployed(world, "p-skill")[0]
    path.write_bytes(path.read_bytes().replace(b"Subdirectory", b"Tampered"))


def _truncate(world: World) -> None:
    path = _deployed(world, "p-skill")[0]
    path.write_bytes(path.read_bytes()[:10])


def _delete(world: World) -> None:
    _deployed(world, "p-skill")[0].unlink()


def _select_another_subdirectory(world: World) -> None:
    _declare_spec(world, f"{_REPO}/{_SUBDIRS[1]}#{_TAG}")


def _select_another_commit(world: World) -> None:
    _declare_spec(world, f"{_REPO}/{_SUBDIRS[0]}#{_TAG2}")


FILE_DOUBTS: dict[str, tuple[Callable[[World], None], tuple[str, ...], bool]] = {
    # doubt: (change after a proven fast-path hit, decisions parity admits, restored)
    # The full run keeps (and reports) an edited file as a local edit.
    "deployed-file-tampered": (_tamper, (FULL,), False),
    "deployed-file-truncated": (_truncate, (FULL,), False),
    # A missing file is restored from the verified store (diff) or by the full run.
    "deployed-file-missing": (_delete, (DIFF, FULL), True),
}


@pytest.mark.parametrize("world_kind", sorted(CONVERGE))
@pytest.mark.parametrize("doubt", sorted(FILE_DOUBTS))
def test_a_changed_deployed_file_is_never_replayed(twin: Twin, world_kind: str, doubt: str) -> None:
    CONVERGE[world_kind](twin)
    _assert_decision(twin.ok("install"), NOOP)  # a hit is proven first (recorded)
    change, kinds, restored = FILE_DOUBTS[doubt]
    twin.each(change)
    _assert_decision(twin.ok("install"), *kinds)  # parity: same bytes as the full run
    for world in twin.worlds:
        data = _deployed(world, "p-skill")[0].read_bytes()
        assert (b"Subdirectory skill." in data) is restored, f"{doubt}: {data!r}"
    # A kept edit is never replayed as the locked state: the next install decides again.
    _assert_decision(twin.ok("install"), *((NOOP,) if restored else kinds))


SELECTION_DOUBTS: dict[str, Callable[[World], None]] = {
    "subdirectory-changed": _select_another_subdirectory,
    "commit-changed": _select_another_commit,
}


@pytest.mark.parametrize("doubt", sorted(SELECTION_DOUBTS))
def test_a_changed_subdirectory_or_commit_falls_back_to_the_full_pipeline(
    twin: Twin, doubt: str
) -> None:
    _converge_subdirectory(twin)
    _assert_decision(twin.ok("install"), NOOP)
    _publish_subdirectories(twin, body="Second revision.", tag=_TAG2)
    twin.each(SELECTION_DOUBTS[doubt])
    _assert_decision(twin.ok("install"), FULL)
    _assert_decision(twin.ok("install"), NOOP)  # the new selection converges again


def test_a_moved_catalog_entry_matches_the_full_pipeline(twin: Twin) -> None:
    """The lock binds a marketplace row: a catalog entry moved to another subdirectory
    changes nothing until ``apm update`` (docs: installing-from-marketplaces). Both
    engines keep the locked subdirectory, byte for byte, and the update moves both."""
    _converge_marketplace(twin)
    _assert_decision(twin.ok("install"), NOOP)
    _list_in_catalog(twin, subdir=_SUBDIRS[1])
    twin.ok("marketplace", "update", MARKETPLACE_NAME)
    _assert_decision(twin.ok("install"), NOOP, FULL)
    for world in twin.worlds:
        lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
        assert f"virtual_path: {_SUBDIRS[0]}" in lock, "install moved a locked row"


_CLAUDE_PLUGIN = "p-cplug"
_CLAUDE_PLUGIN_DIR = f"plugins/{_CLAUDE_PLUGIN}"


def _converge_claude_plugin_entry(twin: Twin, target: str) -> None:
    """A catalog entry resolving to a Claude-format plugin folder of a repository."""
    manifest = json.dumps({"name": _CLAUDE_PLUGIN, "version": "1.0.0", "description": "p"})
    files = {
        f"{_CLAUDE_PLUGIN_DIR}/.claude-plugin/plugin.json": manifest + "\n",
        f"{_CLAUDE_PLUGIN_DIR}/skills/{_CLAUDE_PLUGIN}/SKILL.md": _skill(
            _CLAUDE_PLUGIN, "Claude-format plugin skill."
        ),
    }
    twin.fast.services.publish_revision(_REPO, files, tag=_TAG)
    _list_in_catalog(twin, subdir=_CLAUDE_PLUGIN_DIR, name=_CLAUDE_PLUGIN)

    def retarget(world: World) -> None:
        path = world.project / "apm.yml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        data["targets"] = [target]
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    twin.each(retarget)
    twin.ok("marketplace", "add", twin.fast.services.marketplace_url)
    twin.ok("install", f"{_CLAUDE_PLUGIN}@{MARKETPLACE_NAME}")
    for world in twin.worlds:
        lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
        assert "package_type: marketplace_plugin" in lock, "the entry must lock a plugin"


@pytest.mark.parametrize(
    ("target", "kind"),
    [
        # #6332 (red at main: full run (plugin package)): no target loads it natively.
        ("cursor", NOOP),
        ("opencode", NOOP),
        # Copilot loads a Claude-format plugin natively: the native replay serves
        # it once the native phases are settled (#6361), byte-identical to a full run.
        ("copilot", NOOP),
    ],
)
def test_a_catalog_plugin_folder_replays_until_its_deployed_bytes_change(
    twin: Twin, target: str, kind: str
) -> None:
    """A loose row (cursor, opencode) or a native row (copilot) replays; an edit to
    its deployed bytes (a loose skill, or the native root under .agents/plugins) is
    never replayed. The full pipeline keeps a loose user edit and restores the
    native root, which the replay then serves again."""
    _converge_claude_plugin_entry(twin, target)
    _assert_decision(twin.ok("install"), kind)
    _assert_decision(twin.ok("install"), kind)
    if target != "copilot":
        twin.each(_tamper_plugin_skill)
        _assert_decision(twin.ok("install"), FULL)  # an edit is never replayed
        return
    native = _native_root_skill(twin.fast)
    original = native.read_bytes()
    twin.each(lambda world: _append(_native_root_skill(world)))
    _assert_decision(twin.ok("install"), FULL)  # an edit is never replayed
    assert native.read_bytes() == original, "the full run restores the native root"
    _assert_decision(twin.ok("install"), NOOP)


def _native_root_skill(world: World) -> Path:
    return (
        world.project / ".agents/plugins" / _CLAUDE_PLUGIN / "skills" / _CLAUDE_PLUGIN / "SKILL.md"
    )


def _append(path: Path) -> None:
    path.write_bytes(path.read_bytes() + b"\nedit\n")


def _tamper_plugin_skill(world: World) -> None:
    path = _deployed(world, "p-skill")[0]
    path.write_bytes(path.read_bytes() + b"\nedit\n")


def _drop_manifest_targets(world: World) -> None:
    path = world.project / "apm.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data.pop("targets", None)
    data.pop("target", None)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _converge_loose_plugin(twin: Twin) -> None:
    _converge_claude_plugin_entry(twin, "cursor")


SAVED_TARGET_WORLDS: dict[str, Callable[[Twin], None]] = {
    "subdirectory": _converge_subdirectory,
    "loose-plugin": _converge_loose_plugin,
}


@pytest.mark.parametrize("world_kind", sorted(SAVED_TARGET_WORLDS))
@pytest.mark.promise("P-LAW-replay.equals_full_run", "P-LAW-routing.authorized_targets_only")
def test_a_switched_saved_target_is_never_replayed(twin: Twin, world_kind: str) -> None:
    """#6370 review (red at 3130f569c, and at main for any row): with no manifest
    targets, a saved ``apm config target`` switch from cursor to opencode replayed the
    cursor deployment; the install must re-target exactly as the full pipeline does."""

    def traces() -> list[Path]:  # PROBE (do not merge): each world's own trace
        return [w.project / ".git" / "l3207-trace.log" for w in twin.worlds]

    def mark(step: str) -> None:
        for trace in traces():
            if trace.parent.is_dir():
                with trace.open("a") as fh:
                    fh.write(f"STEP {step}\n")

    def probed(step: str, *kinds: str) -> None:
        mark(step)
        decision = twin.ok("install")
        try:
            _assert_decision(decision, *kinds)
        except MissingDecision as exc:
            dump = "\n".join(
                f"== {t}\n{t.read_text() if t.exists() else '(no trace file)'}" for t in traces()
            )
            raise MissingDecision(f"{exc}\n--- PROBE TRACE ---\n{dump}") from exc

    twin.ok("config", "set", "target", "cursor")
    SAVED_TARGET_WORLDS[world_kind](twin)
    twin.each(_drop_manifest_targets)
    mark("303")
    twin.ok("install")
    probed("304", NOOP)  # converged on cursor: a hit is proven first
    twin.ok("config", "set", "target", "opencode")
    _assert_decision(twin.ok("install"), FULL)  # parity: the full pipeline's bytes
    _assert_decision(twin.ok("install"), NOOP)  # converged on opencode
