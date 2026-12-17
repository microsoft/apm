"""Local multi-plugin ``install -g`` normalizes each plugin once (#5838).

Resolve copies a local Claude-style plugin into ``apm_modules`` and normalizes
that image; integrate used to delete it, copy the source again and normalize a
second time. The 14 new plugins of the #5838 world (39 skills, 166 non-ASCII
Markdown files, 9 plugins already installed) must cost one normalization each,
and the install must deploy and record exactly what the full path did:

- every deployed file carries the source bytes and a receipt of those bytes;
- each lock row records the digest of the raw source image (before synthesis)
  and the plugin's package type.

The source shapes AUD named run too: a plugin reached through a symlink and a
read-only plugin directory.
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from apm_cli.utils.content_hash import compute_file_hash, compute_package_digests
from apm_cli.utils.yaml_io import load_yaml
from tests.fixtures.perf import serve_offline
from tests.fixtures.perf.counters import run_counted
from tests.fixtures.perf.plugins import build_plugin_world

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-PERF-count-budgets"),
]

_SHAPES = ("plain", "linked", "read-only")
_TARGET = ("--target", "opencode")
# The install hint lists apm_modules and its _local owner level only: every package
# root reads its record, and the staging tree is not entered (#5838 slice 3d).
HINT_LISTED_DIRS = 2


def _skill_files(plugin: Path) -> dict[str, bytes]:
    skills = plugin / "skills"
    return {
        path.relative_to(skills).as_posix(): path.read_bytes()
        for path in sorted(skills.rglob("*"))
        if path.is_file()
    }


def _shape(world_new: tuple[Path, ...], base: Path, shape: str) -> list[Path]:
    """The install arguments for the new plugins in *shape*."""
    if shape == "linked":
        links = base / "links"
        links.mkdir()
        paths = []
        for plugin in world_new:
            (links / plugin.name).symlink_to(plugin, target_is_directory=True)
            paths.append(links / plugin.name)
        return paths
    if shape == "read-only":
        for plugin in world_new:
            for path in sorted(plugin.rglob("*"), reverse=True):
                path.chmod(path.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
            plugin.chmod(plugin.stat().st_mode & ~stat.S_IWUSR)
    return list(world_new)


def _make_writable(root: Path) -> None:
    for dirpath, _dirs, _files in os.walk(root):
        os.chmod(dirpath, 0o700)


@pytest.fixture(scope="module")
def plugin_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    # Link-free root: macOS /tmp is a link that defeats resolve_path's proofs.
    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="apm-perf-")))
    try:
        yield {shape: _run(work / shape, list(apm_engine_command), shape) for shape in _SHAPES}
    finally:
        _make_writable(work)
        shutil.rmtree(work, ignore_errors=True)


def _run(work: Path, apm: list[str], shape: str) -> tuple:
    work.mkdir(parents=True)
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        plugins = build_plugin_world(isolated.package_root / "plugins")
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
        pre, _ = run_counted(
            [*apm, "install", "-g", *_TARGET, *map(str, plugins.pre)],
            cwd=isolated.home,
            env=env,
            log=work / "pre.jsonl",
            fs=False,
        )
        assert pre.returncode == 0, pre.stdout[-3000:] + pre.stderr[-3000:]
        sources = {plugin.name: _skill_files(plugin) for plugin in plugins.new}
        args = _shape(plugins.new, work, shape)
        result, counts = run_counted(
            [*apm, "install", "-g", *_TARGET, *map(str, args)],
            cwd=isolated.home,
            env=env,
            log=work / "new.jsonl",
            fs=False,
            calls=True,
        )
        raw = {plugin.name: compute_package_digests(plugin, legacy=True) for plugin in plugins.new}
        home = isolated.home
        # #5831: user-scope OpenCode skills deploy to the shared ~/.agents/skills.
        skills = home / ".agents" / "skills"
        deployed = {
            path.relative_to(skills).as_posix(): path.read_bytes()
            for path in sorted(skills.rglob("*"))
            if path.is_file()
        }
        lock = load_yaml(isolated.config_root / "apm.lock.yaml")
        receipts = _receipts(isolated.home)
        repass, repass_counts = run_counted(
            [*apm, "install", "-g", *_TARGET, *map(str, (*plugins.pre, *args))],
            cwd=isolated.home,
            env=env,
            log=work / "repass.jsonl",
            fs=False,
            calls=True,
        )
        return result, counts, sources, raw, deployed, lock, receipts, (repass, repass_counts)


def _receipts(home: Path) -> dict[str, str]:
    from apm_cli.core.deployment_ledger import DeploymentMaterializationSession
    from apm_cli.core.scope import InstallScope

    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        session = DeploymentMaterializationSession(home, InstallScope.USER, None)
        return dict(session.receipt_hashes())
    finally:
        if previous is not None:
            os.environ["HOME"] = previous


@pytest.mark.parametrize("shape", _SHAPES)
def test_each_new_local_plugin_is_normalized_once(shape: str, plugin_runs) -> None:
    """#5838: 14 new plugins cost 14 normalizations, not 28, and copy each skill file once."""
    result, counts, sources, *_ = plugin_runs[shape]
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    calls = counts["calls"]
    assert calls.get("normalize_plugin_directory") == 14, calls
    # No scratch tree copy into .apm/skills (main copies 28 trees, then 14).
    assert calls.get("copytree", 0) == 0, calls
    # One copy per skill file, from its source to the deploy root; one plugin.json
    # copy per plugin into its staged manifest; one journal backup for the commit.
    skill_files = sum(len(files) for files in sources.values())
    assert calls.get("copyfile", 0) == skill_files + 14 + 1, (skill_files, calls)


def test_link_resolver_inits_only_for_primitives_with_files(plugin_runs) -> None:
    """#5838 slice 2a: skills-only plugins build no agent, prompt or instruction resolver."""
    result, counts, *_ = plugin_runs["plain"]
    repass, repass_counts = plugin_runs["plain"][-1]
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert repass.returncode == 0, repass.stdout[-3000:] + repass.stderr[-3000:]
    # One resolver per plugin, for its skills; main builds 44 and 71, once per
    # gated integrator in the commit gate's dry run and again in the real run.
    # The re-pass replays every verified unchanged plugin: no resolver (#5838 8b).
    for calls, plugins in ((counts["calls"], 14), (repass_counts["calls"], 0)):
        assert calls.get("discover_primitives", 0) == plugins, calls
        assert calls.get("planned_skill_files", 0) == plugins, calls


def test_user_scope_link_walk_reads_home_once_per_write(plugin_runs) -> None:
    """#5838 slice 4a: the -g write walk reads HOME once per write, not per component and root."""
    result, counts, *_ = plugin_runs["plain"]
    repass, repass_counts = plugin_runs["plain"][-1]
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert repass.returncode == 0, repass.stdout[-3000:] + repass.stderr[-3000:]
    # Main reads HOME 42,056 times here (once per component per harness root per write).
    assert counts["calls"].get("path_home", 0) < 1000, counts["calls"]
    assert repass_counts["calls"].get("path_home", 0) < 1000, repass_counts["calls"]


def test_the_install_hint_walks_no_recorded_package(plugin_runs) -> None:
    """#5838 slice 3d: finalize reads per-package instruction records, never walks apm_modules."""
    result, counts, *_ = plugin_runs["plain"]
    repass, repass_counts = plugin_runs["plain"][-1]
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert repass.returncode == 0, repass.stdout[-3000:] + repass.stderr[-3000:]
    for calls in (counts["calls"], repass_counts["calls"]):
        assert calls.get("_parsed_instructions", 0) == 0, calls
        assert calls.get("_hint_listing", 0) == HINT_LISTED_DIRS, calls


@pytest.mark.parametrize("shape", _SHAPES)
def test_reused_image_deploys_and_records_the_full_path_outcome(shape: str, plugin_runs) -> None:
    """Deployed bytes, receipts and lock rows are what the copy-and-validate path produced."""
    result, _counts, sources, raw, deployed, lock, receipts, _repass = plugin_runs[shape]
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    for files in sources.values():
        for rel, data in files.items():
            assert deployed.get(rel) == data, rel
    receipted = {Path(path).name for path in receipts}
    assert receipted, receipts
    for physical, recorded in receipts.items():
        path = Path(physical)
        if path.is_file() and ".agents/skills/" in path.as_posix():
            assert compute_file_hash(path) == recorded, physical
    rows = {
        Path(str(row.get("local_path") or row.get("repo_url"))).name: row
        for row in lock["dependencies"]
    }
    for name, digests in raw.items():
        row = rows[name]
        assert row["content_hash"] in {digests.legacy, digests.framed}, (name, row)
        assert row["package_type"] == "marketplace_plugin", row


@pytest.mark.parametrize("shape", _SHAPES)
def test_re_passing_every_local_plugin_normalizes_none(shape: str, plugin_runs) -> None:
    """#5838: re-passing 23 unchanged plugins reuses every image that proves itself
    (main: 46 normalizations; slice 1: 23; slice 8: none)."""
    repass, counts = plugin_runs[shape][-1]
    assert repass.returncode == 0, repass.stdout[-3000:] + repass.stderr[-3000:]
    assert counts["calls"].get("normalize_plugin_directory", 0) == 0, counts["calls"]
    assert counts["calls"].get("copytree", 0) == 0, counts["calls"]


def test_a_plugin_that_fails_validation_is_neither_reused_nor_deployed(
    tmp_path: Path, apm_engine_command
) -> None:
    """#5838: reuse binds to resolve's successful validation; a broken plugin installs nothing."""
    with serve_offline((), tmp_path / "world") as world:
        isolated = world.isolated
        plugins = build_plugin_world(isolated.package_root / "plugins")
        broken = plugins.new[0]
        (broken / ".claude-plugin" / "plugin.json").write_text("{not json", encoding="utf-8")
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        result, counts = run_counted(
            [*apm_engine_command, "install", "-g", *_TARGET, str(broken)],
            cwd=isolated.home,
            env={**world.env, "APM_GITHUB_AUTH_FIRST": "0"},
            log=tmp_path / "broken.jsonl",
            fs=False,
            calls=True,
        )
        skills = isolated.home / ".agents" / "skills"
        deployed = sorted(p.name for p in skills.iterdir()) if skills.is_dir() else []
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert not [name for name in deployed if name.startswith(broken.name)], deployed
    assert counts["calls"].get("normalize_plugin_directory", 0) <= 1, counts["calls"]


@pytest.mark.parametrize("scope", ["user", "project"])
def test_a_root_declared_skill_is_never_named_after_a_staging_slot(
    tmp_path: Path, apm_engine_command, scope: str
) -> None:
    """#5838: resolve normalizes in an opaque staging slot; no deployed skill takes its name."""
    import json
    import re

    with serve_offline((), tmp_path / "world") as world:
        isolated = world.isolated
        plugin = isolated.package_root / "root-skill-plugin"
        (plugin / ".claude-plugin").mkdir(parents=True)
        (plugin / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "root-skill-plugin", "version": "1.0.0", "skills": ["./"]}),
            encoding="utf-8",
        )
        (plugin / "SKILL.md").write_text(
            "---\nname: root-skill\ndescription: Root skill.\n---\n\n# Root\n", encoding="utf-8"
        )
        if scope == "user":
            (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
            cwd, argv = isolated.home, ["install", "-g", *_TARGET, str(plugin)]
            skills = isolated.home / ".agents" / "skills"
        else:
            cwd = isolated.home / "project"
            (cwd / ".opencode").mkdir(parents=True)
            (cwd / "apm.yml").write_text(
                "name: p\nversion: 1.0.0\ndependencies:\n  apm: []\n", encoding="utf-8"
            )
            argv = ["install", *_TARGET, str(plugin)]
            skills = cwd / ".agents" / "skills"
        result, counts = run_counted(
            [*apm_engine_command, *argv],
            cwd=cwd,
            env={**world.env, "APM_GITHUB_AUTH_FIRST": "0"},
            log=tmp_path / "root.jsonl",
            fs=False,
            calls=True,
        )
        deployed = (
            sorted(p.parent.name for p in skills.rglob("SKILL.md")) if skills.is_dir() else []
        )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert deployed == ["root-skill-plugin"], deployed
    assert not [name for name in deployed if re.fullmatch(r"[0-9a-f]{16}", name)], deployed
    # The staged image carries the slot name, so integrate normalizes again at its destination.
    assert counts["calls"].get("normalize_plugin_directory") == 2, counts["calls"]
