"""An unchanged install replays a package with an executable file, and a replay never
grants a mode (#7352).

PROMISE: P-LAW-replay.equals_full_run -- the no-op replay of an unchanged install
leaves every deployed byte and file mode as the full run left them; a file mode
the user changed, or a deploy record APM cannot trust for a mode, takes the full
run (source: #7352 record; cache/deploy_store.py, the one owner of replay modes).
CELL: OP=install(x2) SRC=git(offline) PRIM=skills+script SCOPE=project UMASK=0022|0002.
OWNER: cache/deploy_store.py (recordable_file_mode, replay_mode_matches, replay_writes).
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
from pathlib import Path

import pytest

from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline
from tests.integration.test_install_umask_replay import _deployed, _install, _records, _state

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-replay.equals_full_run"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX deployment modes"),
]


def _world(tmp_path: Path):
    """tree-10 with one executable skill script; returns (tree, script's deployed suffix)."""
    tree = build_tree(TREE_RECIPES["tree-10"], tmp_path / "fixture")
    name = tree.roots[0]
    script = tree.packages[name] / "skills" / f"{name}-skill-0" / "scripts" / "run.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\necho ok\n", encoding="ascii")
    script.chmod(0o755)
    return tree


def _record_naming(cache: Path, rel: str) -> Path:
    (found,) = [
        path
        for path in (cache / "deploy_v1" / "records").rglob("*.json")
        if rel in json.loads(path.read_text(encoding="utf-8")).get("files", {})
    ]
    return found


_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
    "mcp:\n  trust_transitive: true\n"  # tree-10 ships a transitive MCP server
)


@contextlib.contextmanager
def _installed(tmp_path: Path, apm: Path, umask: str):
    """A project after one full install, policy on; yields (world, project, deployed,
    every deployed path, the executable script's path)."""
    tree = _world(tmp_path)
    with serve_offline(tree, tmp_path / "world") as world:
        policy = tmp_path / "org-policy.yml"
        policy.write_text(_POLICY, encoding="ascii")
        world.env = {**world.env, "APM_POLICY_SOURCE": str(policy)}
        project = tmp_path / "project"
        shutil.copytree(tree.project, project)
        assert _install(apm, project, world.env, umask).startswith("full run")
        deployed = _deployed(project)
        paths = sorted(rel for rels in deployed.values() for rel in rels)
        (executable,) = [rel for rel in paths if rel.endswith("/scripts/run.sh")]
        yield world, project, deployed, paths, executable


@pytest.mark.parametrize("umask", ["0022", "0002"])
def test_an_unchanged_install_with_an_executable_file_replays(
    apm_binary_path: Path, tmp_path: Path, umask: str
) -> None:
    mask = int(umask, 8)
    with _installed(tmp_path, apm_binary_path, umask) as (
        world,
        project,
        deployed,
        paths,
        executable,
    ):
        full = _state(project, paths)
        assert full[executable][1] == 0o755 & ~mask, oct(full[executable][1])
        # Every package now has a record; the executable one names its mode (v2).
        assert _records(world.cache_dir) == len(deployed)
        record = json.loads(_record_naming(world.cache_dir, executable).read_text("utf-8"))
        assert (record["v"], record["modes"]) == (2, {executable: 0o755 & ~mask})

        decision = _install(apm_binary_path, project, world.env, umask)

        assert decision == "no-op (desired state already deployed)", decision
        assert _state(project, paths) == full
        assert stat.S_IMODE((project / executable).stat().st_mode) == 0o755 & ~mask


@pytest.mark.parametrize("change", ["executable-made-plain", "plain-made-executable"])
def test_a_mode_the_user_changed_takes_the_full_run(
    apm_binary_path: Path, tmp_path: Path, change: str
) -> None:
    with _installed(tmp_path, apm_binary_path, "0022") as (
        world,
        project,
        _,
        paths,
        executable,
    ):
        plain = next(rel for rel in paths if rel != executable and rel.endswith(".md"))
        target, mode = (executable, 0o644) if change == "executable-made-plain" else (plain, 0o755)
        (project / target).chmod(mode)
        before = _state(project, paths)

        decision = _install(apm_binary_path, project, world.env, "0022")

        assert decision == "full run (deployed file mode)", decision
        # The full run keeps the user's file as it is, bytes and mode.
        assert _state(project, paths) == before
        assert stat.S_IMODE((project / target).stat().st_mode) == mode


@pytest.mark.parametrize("rewritten", [False, True], ids=["alone", "beside-a-rewrite"])
@pytest.mark.parametrize("lockfile", ["kept", "removed"])
def test_a_kept_mode_change_never_lowers_the_mode_a_later_install_restores(
    apm_binary_path: Path, tmp_path: Path, lockfile: str, rewritten: bool
) -> None:
    """The user makes the executable plain and the full run keeps it (with apm.lock.yaml
    kept, or removed so the run adopts the deployed files; alone, or while it rewrites
    another file of the package); once the package's deployed files are deleted, the next
    install restores the script with its source's mode (executable), never the plain mode
    the kept change showed."""
    with _installed(tmp_path, apm_binary_path, "0022") as (
        world,
        project,
        deployed,
        _,
        executable,
    ):
        (owned,) = [rels for rels in deployed.values() if executable in rels]
        (project / executable).chmod(0o644)
        if rewritten:
            # Another primitive of the package (outside the script's skill folder): the
            # run rewrites it, and prints the package's render body, but keeps the folder.
            sibling = next(rel for rel in owned if rel.endswith(".instructions.md"))
            (project / sibling).unlink()
        if lockfile == "removed":
            (project / "apm.lock.yaml").unlink()
        kept = _install(apm_binary_path, project, world.env, "0022")
        assert kept.startswith("full run"), kept
        assert stat.S_IMODE((project / executable).stat().st_mode) == 0o644
        # The record a replay restores from still names the script's source mode.
        record = json.loads(_record_naming(world.cache_dir, executable).read_text("utf-8"))
        assert record.get("modes") == {executable: 0o755}, (kept, record.get("modes"))
        settled = _install(apm_binary_path, project, world.env, "0022")
        assert stat.S_IMODE((project / executable).stat().st_mode) == 0o644, settled
        for rel in owned:
            (project / rel).unlink()

        decision = _install(apm_binary_path, project, world.env, "0022")

        assert all((project / rel).is_file() for rel in owned), decision
        assert stat.S_IMODE((project / executable).stat().st_mode) == 0o755, decision


@pytest.mark.parametrize("deleted", [False, True], ids=["present", "deleted"])
def test_a_record_claiming_an_executable_mode_never_grants_it(
    apm_binary_path: Path, tmp_path: Path, deleted: bool
) -> None:
    """SECURITY: a deploy record tampered to name a plain file executable never makes
    that file executable: present, its mode no longer matches and the full run keeps
    it; deleted, the replay refuses to write an executable file and the full run
    restores it plain."""
    with _installed(tmp_path, apm_binary_path, "0022") as (
        world,
        project,
        _,
        paths,
        executable,
    ):
        plain = next(rel for rel in paths if rel != executable and rel.endswith(".md"))
        source = _record_naming(world.cache_dir, plain)
        record = json.loads(source.read_text("utf-8"))
        record["v"] = 2
        record.setdefault("modes", {})[plain] = 0o755
        source.write_text(json.dumps(record), encoding="utf-8")
        if deleted:
            (project / plain).unlink()

        decision = _install(apm_binary_path, project, world.env, "0022")

        expected = "missing executable file" if deleted else "deployed file mode"
        assert decision == f"full run ({expected})", decision
        assert stat.S_IMODE((project / plain).stat().st_mode) == 0o644, oct(
            stat.S_IMODE((project / plain).stat().st_mode)
        )


@pytest.mark.parametrize("claimed", [0o4755, 0o777, 0o644])
def test_a_record_naming_any_other_mode_is_not_trusted(
    apm_binary_path: Path, tmp_path: Path, claimed: int
) -> None:
    """SECURITY: a v2 record whose mode is anything but this process's executable mode
    (a setuid bit, world write, a plain mode) is not a record: the full run decides,
    and no file gains a bit."""
    with _installed(tmp_path, apm_binary_path, "0022") as (
        world,
        project,
        _,
        paths,
        executable,
    ):
        source = _record_naming(world.cache_dir, executable)
        record = json.loads(source.read_text("utf-8"))
        record["modes"][executable] = claimed
        source.write_text(json.dumps(record), encoding="utf-8")
        (project / executable).unlink()
        before = {
            rel: mode
            for rel, (_data, mode) in _state(project, [p for p in paths if p != executable]).items()
        }

        decision = _install(apm_binary_path, project, world.env, "0022")

        assert decision.startswith("full run"), decision
        assert stat.S_IMODE((project / executable).stat().st_mode) == 0o755
        after = _state(project, [p for p in paths if p != executable])
        assert {rel: mode for rel, (_data, mode) in after.items()} == before


def test_a_v1_record_never_yields_an_executable_bit(apm_binary_path: Path, tmp_path: Path) -> None:
    """SECURITY: an older-format (v1) record carries no mode, so whatever it names, a
    file it restores is plain: it never yields an executable bit."""
    with _installed(tmp_path, apm_binary_path, "0022") as (
        world,
        project,
        deployed,
        _paths,
        executable,
    ):
        source = _record_naming(world.cache_dir, executable)
        record = json.loads(source.read_text("utf-8"))
        record["v"] = 1
        del record["modes"]
        source.write_text(json.dumps(record), encoding="utf-8")
        # The replay restores a whole package (a partial package diff takes the full run).
        owner = next(rels for rels in deployed.values() if executable in rels)
        for rel in owner:
            (project / rel).unlink()

        decision = _install(apm_binary_path, project, world.env, "0022")

        assert decision == f"applied a verified diff ({len(owner)} files)", decision
        assert not stat.S_IMODE((project / executable).stat().st_mode) & 0o111, oct(
            stat.S_IMODE((project / executable).stat().st_mode)
        )


def test_two_skill_selections_sharing_one_store_both_replay(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    """Two checkouts install the package with the script, one with every skill and one
    with a `skills:` selection leaving the script's skill out; both share one deploy store.
    Each converges: its next unchanged install is the no-op replay, never a full run on
    every install because the other selection recorded the script executable."""
    with _installed(tmp_path, apm_binary_path, "0022") as (world, project, _, _, executable):
        # The deploy-record replay decides (CI=1: the verified-state verdict serves no hit).
        env = {**world.env, "CI": "1"}
        skill = executable.split("/")[2]
        package = skill.rsplit("-skill-", 1)[0]
        subset = tmp_path / "subset"
        subset.mkdir()
        manifest = (project / "apm.yml").read_text(encoding="utf-8")
        line = f"  - perf-org/{package}#v1.0.0\n"
        assert line in manifest, manifest
        selected = f"{package}-skill-1"
        (subset / "apm.yml").write_text(
            manifest.replace(
                line, f"  - git: perf-org/{package}\n    ref: v1.0.0\n    skills: [{selected}]\n"
            ),
            encoding="utf-8",
        )

        first = _install(apm_binary_path, subset, env, "0022")
        second = _install(apm_binary_path, subset, env, "0022")

        assert first.startswith("full run"), first
        assert not (subset / executable).exists(), "the selection deployed the script's skill"
        assert second == "no-op (desired state already deployed)", second
        # Alternate: each checkout re-records after the other, then converges again.
        for checkout in (project, subset):
            again = _install(apm_binary_path, checkout, env, "0022")
            settled = _install(apm_binary_path, checkout, env, "0022")
            assert settled == "no-op (desired state already deployed)", (checkout, again, settled)
        assert stat.S_IMODE((project / executable).stat().st_mode) == 0o755
