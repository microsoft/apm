"""Upgrade from 1.0.1: a home's hook entries in a shared hooks file (#7606, #7946).

1.0.1's config-file receipt does not record which hook entries its home wrote, and a
record an upgraded install begins cannot tell the entries written before it. So an
upgraded home names every entry its lockfile does not record, the other home's too
(display only), on every run, never silently; it removes only what 1.0.1 would. Every
release in the lane records the merged hook files it writes, so an upgraded uninstall
still removes the home's own entries.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_apm_home_shared_harness_hooks_lifecycle import (
    _STALE_A_TWO,
    _groups,
    _Homes,
    _kept,
    a_goes_stale_and_drops_codex,
    two_homes_share_codex_hooks,
)
from tests.lifecycle.upgrade.lane import candidate_engine, producer_engine
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted", "P-INV-I7"),
    pytest.mark.skipif(os.name == "nt", reason="one POSIX HOME holds both APM_HOMEs"),
]

PREVIOUS = "1.0.1"


def _use(homes: _Homes, engine) -> None:
    homes.world.runner = ApmLifecycleRunner(engine.command, timeout_seconds=300)


_FALLBACK = _STALE_A_TWO.replace("_local/a-two in", "_local/a-two, _local/b-pkg in")


def _upgraded(tmp_path: Path) -> tuple[_Homes, Path, object]:
    """Two homes sharing ~/.codex/hooks.json as 1.0.1 left them; the candidate next."""
    candidate = candidate_engine()
    homes = _Homes(tmp_path, Path(candidate.command[0]))
    _use(homes, producer_engine(PREVIOUS))
    assert PREVIOUS in homes.a("--version").stdout
    hooks = two_homes_share_codex_hooks(homes, tmp_path)
    receipts = homes.home / ".apm/deployment-receipts/config-files"
    assert all("hook_markers" not in p.read_text(encoding="utf-8") for p in receipts.iterdir())
    _use(homes, candidate)
    return homes, hooks, candidate


@pytest.mark.parametrize("history", ["first-run-narrows", "installed-once", "stale-before-upgrade"])
def test_a_home_upgraded_from_1_0_1_names_its_stale_hook_entry_on_every_run(
    tmp_path: Path, history: str
) -> None:
    """QL 04:27 (Copilot 5052117818): the fallback line, on every run (three here).
    [installed-once]: one upgraded install first. [stale-before-upgrade]: a-two went
    stale before the first upgraded install, which recorded a-one alone. Red when a
    record begun by an upgraded install reads as attributing every entry (a-two is then
    named only once, or never)."""
    homes, hooks, _candidate = _upgraded(tmp_path)
    b_groups = _groups(hooks, "echo b-guard")
    if history == "installed-once":
        homes.a("install", "-g")
    if history == "stale-before-upgrade":
        lock = homes.home / ".apm/apm.lock.yaml"
        data = load_yaml(lock)
        data["dependencies"] = [d for d in data["dependencies"] if "a-two" not in json.dumps(d)]
        dump_yaml(data, lock)
        homes.manifest_a("codex", tmp_path / "a-one")
        homes.a("install", "-g")
        homes.manifest_a("claude", tmp_path / "a-one")
    else:
        a_goes_stale_and_drops_codex(homes, tmp_path)

    for run in (1, 2, 3):
        ran = homes.a("install", "-g")
        said = ran.stdout + ran.stderr
        assert ran.returncode == 0, (run, said)
        assert _FALLBACK in said, (run, said)
        assert _kept(ran) == [_FALLBACK], (run, said)
        assert not _groups(hooks, "echo a-one") and _groups(hooks, "echo a-two"), (run, said)
        assert _groups(hooks, "echo b-guard") == b_groups, (run, said)


_CONFIGS = {
    "claude": ".claude/settings.json",
    "codex": ".codex/hooks.json",
    "cursor": ".cursor/hooks.json",
    "gemini": ".gemini/settings.json",
}


@pytest.mark.parametrize("producer", ["0.42.0", "1.0.0", PREVIOUS])
@pytest.mark.parametrize("target", [*sorted(_CONFIGS), "claude-preexisting"])
def test_an_upgraded_uninstall_still_removes_the_homes_own_hook_entry(
    tmp_path: Path, producer: str, target: str
) -> None:
    """QL 04:35 (#7946): 1.0.2's dropped-target retirement skips a user-scope hook file
    this home has no record of writing. Every release in the upgrade lane (0.42.0, 1.0.0,
    1.0.1) records each merged hook file it writes, created or already the user's
    (``-preexisting``), so after the upgrade the uninstall still removes the home's own
    entry from the file that release wrote."""
    harness = target.removesuffix("-preexisting")
    candidate = candidate_engine()
    homes = _Homes(tmp_path, Path(candidate.command[0]))
    _use(homes, producer_engine(producer))
    assert producer in homes.a("--version").stdout
    config = homes.home / _CONFIGS[harness]
    if target.endswith("-preexisting"):
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text('{"theme": "mine"}\n', encoding="utf-8")
    homes.manifest_a(harness)
    homes.a("install", "-g")
    assert "echo a-guard" in config.read_text(encoding="utf-8")
    rows = [
        row["path"]
        for shard in (homes.home / ".apm/deployment-receipts/config-files").glob("*.json")
        for row in json.loads(shard.read_text(encoding="utf-8")).get("files", [])
    ]
    assert str(config) in rows, rows

    _use(homes, candidate)
    removed = homes.a("uninstall", "-g", str(tmp_path / "a-pkg"))
    said = removed.stdout + removed.stderr
    assert removed.returncode == 0, said
    assert not config.exists() or "echo a-guard" not in config.read_text(encoding="utf-8"), said
