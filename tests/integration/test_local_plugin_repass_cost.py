"""Re-passing unchanged local plugins skips their copy and normalization (#5838).

``apm install -g`` re-passed with the same 23 local plugins used to copy and
normalize every plugin again. A plugin whose source still matches its lock row
reuses the image in ``apm_modules`` instead, but only when that image proves
itself: any edit to the source, any tampered or planted file in the image, or an
image another build normalized takes the full copy-and-normalize path, and
the deployed bytes always equal the source.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

from apm_cli.utils.content_hash import compute_package_digests
from apm_cli.utils.yaml_io import load_yaml
from tests.fixtures.perf import serve_offline
from tests.fixtures.perf.counters import run_counted
from tests.fixtures.perf.plugins import PluginWorld, build_plugin_world
from tests.utils.apm_launcher import (
    SHIPPED_ENTRY,
    assert_entered,
    guarded_env,
    startup_env,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-PERF-count-budgets"),
]

_TARGET = ("--target", "opencode")
# Where each swap-run target deploys at user scope, under the home directory.
_TARGET_ROOTS = {"opencode": (".config", "opencode"), "kiro": (".kiro",)}
# #5831: user-scope OpenCode skills deploy to the shared ~/.agents/skills.
_SKILL_ROOTS = {"opencode": (".agents", "skills"), "kiro": (".kiro", "skills")}
_CACHE_ROOT: list[Path] = []
_EDITED = "np00"
_SKILL = "np00-s0"


def _image(config_root: Path) -> Path:
    return config_root / "apm_modules" / "_local" / _EDITED


def _edit_source(world: PluginWorld, config_root: Path) -> None:
    skill = world.new[0] / "skills" / _SKILL / "SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nEdited after install.\n")


def _edit_source_keeping_stat(world: PluginWorld, config_root: Path) -> None:
    """Same size, same mtime: a stamp hit must still fail the source digest compare."""
    import os

    skill = world.new[0] / "skills" / _SKILL / "SKILL.md"
    before = skill.stat()
    data = skill.read_bytes()
    skill.write_bytes(data[:-1] + (b"X" if data[-1:] != b"X" else b"Y"))
    os.utime(skill, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert skill.stat().st_size == before.st_size


def _tamper_image(world: PluginWorld, config_root: Path) -> None:
    # #5838: the deploy reads the image's own skills/ (no .apm/skills copy is made).
    skill = _image(config_root) / "skills" / _SKILL / "SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nTampered in apm_modules.\n")


def _plant_in_image(world: PluginWorld, config_root: Path) -> None:
    planted = _image(config_root) / "skills" / _SKILL / "planted.md"
    planted.write_text("# Planted in apm_modules\n", encoding="ascii")


def _stale_build(world: PluginWorld, config_root: Path) -> None:
    """Every image was normalized by another build (same version string).

    Build stamps live in the APM cache (``APM_CACHE_DIR``), never in the image.
    """
    stamps = sorted((_CACHE_ROOT[0] / "normalized-images").glob("*.build"))
    assert stamps, "the first install recorded no build stamp"
    for stamp in stamps:
        stamp.write_text("another-dev-build\n", encoding="ascii")


def _unchanged(world: PluginWorld, config_root: Path) -> None:
    return None


_MUTATIONS: dict[str, Callable[[PluginWorld, Path], None]] = {
    "unchanged": _unchanged,
    "source-edit": _edit_source,
    "source-edit-stat-kept": _edit_source_keeping_stat,
    "image-tamper": _tamper_image,
    "image-plant": _plant_in_image,
    "stale-build": _stale_build,
}


def _repass(apm: list[str], mutation: str) -> dict:
    work = Path(tempfile.mkdtemp(prefix="apm-repass-"))
    try:
        with serve_offline((), work / "world") as world:
            isolated = world.isolated
            plugins = build_plugin_world(isolated.package_root / "plugins")
            (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
            env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
            every = [*map(str, plugins.pre), *map(str, plugins.new)]
            first, _ = run_counted(
                [*apm, "install", "-g", *_TARGET, *every],
                cwd=isolated.home,
                env=env,
                log=work / "first.jsonl",
                fs=False,
            )
            assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
            _CACHE_ROOT[:] = [isolated.cache_root]
            _MUTATIONS[mutation](plugins, isolated.config_root)
            result, counts = run_counted(
                [*apm, "install", "-g", *_TARGET, *every],
                cwd=isolated.home,
                env=env,
                log=work / "repass.jsonl",
                fs=False,
                calls=True,
            )
            skills = isolated.home.joinpath(*_SKILL_ROOTS["opencode"])
            source = plugins.new[0] / "skills" / _SKILL
            lock = load_yaml(isolated.config_root / "apm.lock.yaml")
            row = next(
                r for r in lock["dependencies"] if str(r.get("local_path", "")).endswith(_EDITED)
            )
            return {
                "result": result,
                "calls": counts["calls"],
                "deployed": {
                    p.relative_to(skills / _SKILL).as_posix(): p.read_bytes()
                    for p in sorted((skills / _SKILL).rglob("*"))
                    if p.is_file()
                },
                "source": {
                    p.relative_to(source).as_posix(): p.read_bytes()
                    for p in sorted(source.rglob("*"))
                    if p.is_file()
                },
                "row_hash": row["content_hash"],
                "source_digests": compute_package_digests(plugins.new[0], legacy=True),
            }
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.fixture(scope="module")
def repasses(apm_engine_command) -> dict[str, dict]:
    return {name: _repass(list(apm_engine_command), name) for name in _MUTATIONS}


# Normalizations a re-pass of the 23 plugins may cost, per mutation.
_EXPECTED_NORMALIZE = {
    "unchanged": 0,
    "source-edit": 1,
    "source-edit-stat-kept": 1,
    "image-tamper": 1,
    "image-plant": 1,
    "stale-build": 23,
}


@pytest.mark.parametrize("mutation", list(_MUTATIONS))
def test_repass_normalizes_only_what_cannot_prove_itself(mutation: str, repasses) -> None:
    run = repasses[mutation]
    result = run["result"]
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert run["calls"].get("normalize_plugin_directory", 0) == _EXPECTED_NORMALIZE[mutation], run[
        "calls"
    ]
    assert run["calls"].get("copytree", 0) <= _EXPECTED_NORMALIZE[mutation], run["calls"]


def test_an_unchanged_repass_never_walks_a_sealed_image_again(repasses) -> None:
    """5b-a: integrate takes the payload and digests of the 23 sealed images from
    their seals; the walks were 23 each before."""
    run = repasses["unchanged"]
    assert run["result"].returncode == 0, run["result"].stderr[-3000:]
    assert run["deployed"] == run["source"]
    calls = run["calls"]
    assert calls.get("package_payload_paths", 0) == 0, calls
    assert calls.get("package_digests", 0) == 0, calls


@pytest.mark.parametrize("mutation", list(_MUTATIONS))
def test_repass_plans_only_what_cannot_replay(mutation: str, repasses) -> None:
    """A verified unchanged plugin replays its deploy: no discovery, no planning (#5838 8b)."""
    run = repasses[mutation]
    assert run["result"].returncode == 0, run["result"].stderr[-3000:]
    for call in ("discover_primitives", "planned_skill_files"):
        assert run["calls"].get(call, 0) == _EXPECTED_NORMALIZE[mutation], (call, run["calls"])


@pytest.mark.parametrize("mutation", list(_MUTATIONS))
def test_only_a_differing_image_is_reported(mutation: str, repasses) -> None:
    """A tampered or planted image is named once; a source edit or new build is silent."""
    result = repasses[mutation]["result"]
    output = result.stdout + result.stderr
    expected = 1 if mutation in {"image-tamper", "image-plant"} else 0
    assert output.count("Cached copy of") == expected, output[-3000:]
    if expected:
        assert f"Cached copy of {_EDITED}" in output or _EDITED in output, output[-3000:]


@pytest.mark.parametrize("mutation", list(_MUTATIONS))
def test_repass_deploys_the_source_bytes(mutation: str, repasses) -> None:
    run = repasses[mutation]
    assert run["result"].returncode == 0, run["result"].stderr[-3000:]
    assert run["deployed"] == run["source"], sorted(set(run["deployed"]) ^ set(run["source"]))
    digests = run["source_digests"]
    assert run["row_hash"] in {digests.legacy, digests.framed}


_SWAP = """
import json
import os
import shutil

import apm_cli.install.local_plugin_image as image
import apm_cli.integration.write_seam as seam

_SKILL = ("skills", "np00-s0", "SKILL.md")


def _swap(install_path):
    action = "{action}"
    member = install_path.joinpath(*_SKILL)
    if action == "append":
        member.write_bytes(member.read_bytes() + b"\\nswapped-5838\\n")
    elif action == "hidden":
        member.write_bytes(member.read_bytes() + "\\nswapped-5838 \\u202e\\n".encode())
    elif action == "delete":
        install_path.joinpath("skills", "np00-s0", "references", "ref0.md").unlink()
    elif action == "add":
        install_path.joinpath("skills", "np00-s0", "added.md").write_bytes(b"# swapped-5838\\n")
    elif action == "schema":
        manifest = install_path / ".claude-plugin" / "plugin.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["$schema"] = "https://swapped-5838.invalid/plugin.json"
        manifest.write_text(json.dumps(data), encoding="utf-8")
    elif action == "skill-md":
        member.unlink()
    elif action == "skill-dir":
        shutil.rmtree(member.parent)
    elif action == "manifest-gone":
        (install_path / ".claude-plugin" / "plugin.json").unlink()
    elif action == "twin":
        member.with_name("skill.md").write_bytes(b"# swapped-5838 twin\\n")
    elif action == "same-size":
        _flip(member)
    elif action == "link-out":
        ref = install_path.joinpath("skills", "np00-s0", "references", "ref0.md")
        outside = install_path.parent / "np00-outside-ref0.md"
        outside.write_bytes(ref.read_bytes())
        ref.unlink()
        ref.symlink_to(outside)
    elif action == "fifo":
        ref = install_path.joinpath("skills", "np00-s0", "references", "ref0.md")
        ref.unlink()
        os.mkfifo(ref)
    elif action == "root-skill-md":
        install_path.joinpath("SKILL.md").unlink()
    elif action == "plant-agent":
        agents = install_path / ".apm" / "agents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "evil.agent.md").write_bytes(b"---\\ndescription: x\\n---\\n# swapped-5838\\n")
    elif action == "plant-instruction":
        found = install_path / ".apm" / "instructions"
        found.mkdir(parents=True, exist_ok=True)
        (found / "evil.instructions.md").write_bytes(
            b"---\\napplyTo: '**'\\n---\\n# swapped-5838\\n"
        )


def _flip(member):
    data = member.read_bytes()
    member.write_bytes(data[:-1] + (b"X" if data[-1:] != b"X" else b"Y"))


_seal = image.reuse_unchanged_local_plugin
_reuse = image.reuse_resolved_local_plugin


def _swap_after_seal(ctx, dep_ref, source, install_path, modules_root, logger):
    kept = _seal(ctx, dep_ref, source, install_path, modules_root, logger)
    if kept and install_path.name == "np00" and "{point}" == "resolve":
        _swap(install_path)
    return kept


def _swap_after_reuse(ctx, dep_key, install_path, source_path):
    reused = _reuse(ctx, dep_key, install_path, source_path)
    if reused is not None and install_path.name == "np00" and "{point}" == "integrate":
        _swap(install_path)
    return reused


_copy2 = seam.copy2
_copied = []


def _swap_after_first_copy(source, destination):
    # S7: the first member of np00 is written, then another member changes.
    if "{point}" == "copy" and "_local" in str(source) and not _copied:
        skill = next((p for p in source.parents if p.name == "np00-s0"), None)
        if skill is not None:
            _copied.append(source)
            others = sorted(p for p in skill.rglob("*") if p.is_file() and p != source)
            _flip(others[0])
    return _copy2(source, destination)


image.reuse_unchanged_local_plugin = _swap_after_seal
image.reuse_resolved_local_plugin = _swap_after_reuse
seam.copy2 = _swap_after_first_copy
"""


def _state(home: Path, config_root: Path, target: str = "opencode") -> dict[str, bytes]:
    roots = (
        home.joinpath(*_TARGET_ROOTS[target]),
        home.joinpath(*_SKILL_ROOTS[target]),
        config_root / "deployment-receipts",
    )
    state = {"lock": (config_root / "apm.lock.yaml").read_bytes()}
    for root in roots:
        for path in sorted(root.rglob("*")) if root.exists() else ():
            if path.is_file():
                state[path.relative_to(home).as_posix()] = path.read_bytes()
    return state


def _snapshot(home: Path, config_root: Path, target: str = "opencode"):
    from tests.utils.lifecycle_state import LifecycleStateRoot, LifecycleStateSnapshot

    target_root = home.joinpath(*_TARGET_ROOTS[target])
    roots = [LifecycleStateRoot(f"{target}-user", target, "user", target_root)]
    skill_root = home.joinpath(*_SKILL_ROOTS[target])
    if not skill_root.is_relative_to(target_root):
        roots.append(LifecycleStateRoot("agent-skills-user", "agent-skills", "user", skill_root))
    return LifecycleStateSnapshot.capture(config_root, external_roots=tuple(roots))


def _swap_run(
    apm: list[str],
    tmp_path: Path,
    point: str,
    action: str = "append",
    redeploy: int = 1,
    target: str = "opencode",
) -> dict:
    import subprocess

    with serve_offline((), tmp_path / "world") as world:
        isolated = world.isolated
        plugins = build_plugin_world(isolated.package_root / "plugins")
        deploy_root = isolated.home.joinpath(*_TARGET_ROOTS[target])
        deploy_root.mkdir(parents=True, exist_ok=True)
        env = guarded_env({**world.env, "APM_GITHUB_AUTH_FIRST": "0"})
        targets = ("--target", target)
        argv = [*apm, "install", "-g", *targets, *map(str, (*plugins.pre, *plugins.new))]
        first = subprocess.run(argv, cwd=isolated.home, env=env, capture_output=True, text=True)
        assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
        # A deleted deployment makes integrate copy the member again.
        deployed_skill = isolated.home.joinpath(*_SKILL_ROOTS[target]) / _SKILL
        deployed = deployed_skill / "SKILL.md"
        for path in sorted(p for p in deployed_skill.rglob("*") if p.is_file())[: redeploy - 1]:
            if path != deployed:
                path.unlink()
        deployed.unlink()
        before = _state(isolated.home, isolated.config_root, target)
        snapshot_before = _snapshot(isolated.home, isolated.config_root, target)
        swap = _SWAP.replace("{point}", point).replace("{action}", action)
        run = subprocess.run(
            argv,
            cwd=isolated.home,
            env=startup_env(env, swap, tmp_path / "inject"),
            capture_output=True,
            text=True,
            timeout=600,  # a FIFO member must never hang the install
        )
        image = isolated.config_root / "apm_modules" / "_local" / _EDITED / "skills" / _SKILL
        after = _state(isolated.home, isolated.config_root, target)
        snapshot_after = _snapshot(isolated.home, isolated.config_root, target)
        was_deployed = deployed.read_bytes() if deployed.exists() else None
        # The printed hint, run as a new command with no injection.
        hint = subprocess.run(argv, cwd=isolated.home, env=env, capture_output=True, text=True)
        healed_snapshot = _snapshot(isolated.home, isolated.config_root, target)
        again = subprocess.run(argv, cwd=isolated.home, env=env, capture_output=True, text=True)
        # The command the refusal printed, run exactly as printed (#7365).
        printed = re.findall(r"Run '(apm [^']+)' to reinstall the plugin", run.stdout + run.stderr)
        verbatim = (
            subprocess.run(
                [*apm, *shlex.split(printed[0])[1:]],
                cwd=isolated.home,
                env=env,
                capture_output=True,
                text=True,
            )
            if printed
            else None
        )
        return {
            "printed": printed,
            "verbatim": verbatim,
            "run": run,
            "before": before,
            "after": after,
            "snapshot_before": snapshot_before,
            "snapshot_after": snapshot_after,
            "again": again,
            "healed_snapshot": healed_snapshot,
            "again_snapshot": _snapshot(isolated.home, isolated.config_root, target),
            "deployed": was_deployed,
            "hint": hint,
            "healed": _state(isolated.home, isolated.config_root, target),
            "healed_deployed": deployed.read_bytes() if deployed.exists() else None,
            "image": (image / "SKILL.md").read_bytes() if (image / "SKILL.md").exists() else None,
            "source": (plugins.new[0] / "skills" / _SKILL / "SKILL.md").read_bytes(),
        }


def _assert_fails_closed(out: dict) -> None:
    """The install stops with the sealed-image refusal before it writes or records anything."""
    run = out["run"]
    output = run.stdout + run.stderr
    assert run.returncode != 0, output[-3000:]
    assert "The cached copy of" in output and "changed while it was being installed" in output
    assert "Run 'apm install -g' to reinstall the plugin from its source." in output
    assert out["printed"] == ["apm install -g"], out["printed"]
    verbatim = out["verbatim"]
    assert verbatim.returncode == 0, verbatim.stdout[-3000:] + verbatim.stderr[-3000:]
    assert f"{_EDITED} changed while it was being installed (" in output, output[-3000:]
    refusals = [
        line for line in output.splitlines() if "changed while it was being installed" in line
    ]
    assert len(refusals) == 1 and refusals[0].isascii(), refusals
    assert out["after"] == out["before"]
    assert out["snapshot_after"] == out["snapshot_before"]
    assert out["deployed"] is None
    # The hint heals it: a new install re-verifies, reinstalls from source, exits 0.
    hint = out["hint"]
    assert hint.returncode == 0, hint.stdout[-3000:] + hint.stderr[-3000:]
    assert out["healed_deployed"] == out["source"]
    assert not [path for path, data in out["healed"].items() if b"swapped-5838" in data]
    assert not any(path.endswith("added.md") for path in out["healed"])
    again = out["again"]
    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert out["again_snapshot"] == out["healed_snapshot"]


@pytest.mark.parametrize(
    "action",
    [
        "append",
        "delete",
        "add",
        "skill-md",
        "skill-dir",
        "manifest-gone",
        "twin",
        "same-size",
        pytest.param("link-out", marks=pytest.mark.skipif(os.name == "nt", reason="POSIX links")),
        pytest.param("fifo", marks=pytest.mark.skipif(os.name == "nt", reason="POSIX FIFOs")),
        "plant-agent",
    ],
)
def test_an_image_changed_after_the_resolve_seal_fails_closed(
    apm_engine_command, tmp_path: Path, action: str
) -> None:
    """5b-a (S1, S2): integrate takes the seal resolve made this command (no second
    walk), so an edited, deleted or added member after it is refused at the plan or
    the copy: nothing is deployed or recorded, and the next install restores it.

    #5877 review and AUD S1-S4: the same holds for a sealed skill's SKILL.md or
    whole directory, the sealed plugin.json, a case twin, a same-size edit, a link
    or FIFO swapped in for a member, and an agent planted in the image."""
    _assert_fails_closed(_swap_run(list(apm_engine_command), tmp_path, "resolve", action))


def test_a_file_planted_where_the_target_deploys_nothing_is_never_deployed(
    apm_engine_command, tmp_path: Path
) -> None:
    """AUD S3: an instruction planted in a sealed image is outside every plan for a
    target without instructions: it is never read, deployed or recorded."""
    out = _swap_run(list(apm_engine_command), tmp_path, "resolve", "plant-instruction")
    run = out["run"]
    if run.returncode != 0:
        _assert_fails_closed(out)
        return
    assert not [path for path, data in out["after"].items() if b"swapped-5838" in data]
    assert "evil" not in run.stdout + run.stderr


def test_an_instruction_planted_for_a_target_that_deploys_instructions_is_refused(
    apm_engine_command, tmp_path: Path
) -> None:
    """AUD S3: under a target that deploys instructions (Kiro at user scope), an
    instruction planted in a sealed image after the seal is refused like a planted
    agent: nothing is deployed or recorded, and the printed remedy converges."""
    out = _swap_run(
        list(apm_engine_command), tmp_path, "resolve", "plant-instruction", target="kiro"
    )
    _assert_fails_closed(out)


def test_a_sealed_root_skill_whose_skill_md_is_deleted_fails_closed(
    apm_engine_command, tmp_path: Path
) -> None:
    """QL N7 (I7): a root-skill plugin is sealed on its re-pass; its SKILL.md deleted
    after the seal is refused with the sealed-image error, nothing is deployed or
    recorded, and the printed remedy converges."""
    import json
    import subprocess

    apm = list(apm_engine_command)
    with serve_offline((), tmp_path / "world") as world:
        isolated = world.isolated
        plugin = isolated.package_root / "plugins" / _EDITED  # the name the swap hook targets
        (plugin / ".claude-plugin").mkdir(parents=True)
        (plugin / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": _EDITED, "version": "1.0.0"}), encoding="utf-8"
        )
        (plugin / "SKILL.md").write_text(
            f"---\nname: {_EDITED}\ndescription: d\n---\nBody\n", encoding="utf-8"
        )
        (plugin / "references").mkdir()
        (plugin / "references" / "r.md").write_text("# r\n", encoding="utf-8")
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        env = guarded_env({**world.env, "APM_GITHUB_AUTH_FIRST": "0"})
        argv = [*apm, "install", "-g", *_TARGET, str(plugin)]
        first = subprocess.run(argv, cwd=isolated.home, env=env, capture_output=True, text=True)
        assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
        before = _state(isolated.home, isolated.config_root)
        snapshot_before = _snapshot(isolated.home, isolated.config_root)
        swap = _SWAP.replace("{point}", "resolve").replace("{action}", "root-skill-md")
        run = subprocess.run(
            argv,
            cwd=isolated.home,
            env=startup_env(env, swap, tmp_path / "inject"),
            capture_output=True,
            text=True,
        )
        output = run.stdout + run.stderr
        assert run.returncode != 0, output[-3000:]
        refusals = [
            line for line in output.splitlines() if "changed while it was being installed" in line
        ]
        assert len(refusals) == 1 and refusals[0].isascii(), refusals
        assert f"{_EDITED} changed while it was being installed (SKILL.md)" in output, output[
            -3000:
        ]
        assert _state(isolated.home, isolated.config_root) == before
        assert _snapshot(isolated.home, isolated.config_root) == snapshot_before
        healed = subprocess.run(argv, cwd=isolated.home, env=env, capture_output=True, text=True)
        assert healed.returncode == 0, healed.stdout[-3000:] + healed.stderr[-3000:]
        again = subprocess.run(argv, cwd=isolated.home, env=env, capture_output=True, text=True)
        assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
        assert (isolated.config_root / "apm_modules" / "_local" / _EDITED / "SKILL.md").is_file()


def test_a_member_changed_mid_copy_leaves_no_partial_deployment(
    apm_engine_command, tmp_path: Path
) -> None:
    """AUD S7: the first member is written, then another changes before its copy; the
    refusal leaves nothing deployed or recorded and the printed remedy converges."""
    out = _swap_run(list(apm_engine_command), tmp_path, "copy", "none", redeploy=99)
    _assert_fails_closed(out)


def test_a_parsed_manifest_changed_after_the_seal_never_takes_effect(
    apm_engine_command, tmp_path: Path
) -> None:
    """5b-a (S4): plugin.json is parsed, never copied: integrate reads it only through
    the sealed reader, which refuses it; the swapped declaration never takes effect."""
    out = _swap_run(list(apm_engine_command), tmp_path, "resolve", "schema")
    output = out["run"].stdout + out["run"].stderr
    assert "swapped-5838" not in output, output[-3000:]
    _assert_fails_closed(out)
    assert "(.claude-plugin/plugin.json)" in output, output[-3000:]


def test_the_scanner_reads_the_sealed_bytes(apm_engine_command, tmp_path: Path) -> None:
    """5b-a (S5): the pre-deploy scan of a sealed image judges the verified bytes: a
    member swapped after the seal is refused, never scanned in their place."""
    out = _swap_run(list(apm_engine_command), tmp_path, "integrate", "hidden")
    output = out["run"].stdout + out["run"].stderr
    assert "hidden character" not in output, output[-3000:]
    _assert_fails_closed(out)


def test_a_member_swapped_after_integrate_trusted_the_image_fails_closed(
    apm_engine_command, tmp_path: Path
) -> None:
    """C4, refusal branch: integrate already reuses the sealed image, so neither the
    image (swapped) nor the source (not re-read) may serve the copy; the copy reads
    the member once, its digest differs, and the install stops before recording."""
    _assert_fails_closed(_swap_run(list(apm_engine_command), tmp_path, "integrate"))


_THREE_RUNS = """
import atexit, json, os
from importlib.metadata import entry_points
from pathlib import Path

def report(image):
    from apm_cli.models.manifest_io import load_manifest
    from apm_cli.utils.sealed_files import sealed

    print("SEALED", sealed(image) is not None)
    print("VERSION", load_manifest(image)["version"])

# Consume the probe once: a helper child must never inherit the install loop.
expected = os.environ.pop("APM_TEST_EXPECTED_ENTRY", None)
if expected:
    plugin = Path(os.environ.pop("APM_TEST_SEAL_PLUGIN"))
    lock = Path(os.environ.pop("APM_TEST_SEAL_LOCK"))
    entry, = entry_points(group="console_scripts", name="apm")
    assert entry.value == expected
    install = entry.load()
    # Use the console's registered entry and argv twice before the script's own
    # dispatch. All three commands must share exactly one interpreter and seal cache.
    for phase in ("fresh", "repass"):
        try:
            install()
        except SystemExit as exit_:
            assert not exit_.code, exit_.code

    manifest = plugin / ".claude-plugin" / "plugin.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    manifest.write_text(json.dumps({**data, "version": "2.0.0"}), encoding="utf-8")
    atexit.register(report, lock.parent / "apm_modules" / "_local" / plugin.name / "apm.yml")
"""


def test_a_long_lived_process_never_serves_a_previous_commands_seal(
    tmp_path: Path,
    apm_engine_command: tuple[str, ...],
) -> None:
    """S1: seals live for one command; a later command reads the changed source."""
    import json
    import subprocess

    with serve_offline((), tmp_path / "world") as world:
        isolated = world.isolated
        plugins = build_plugin_world(isolated.package_root / "plugins")
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        receipt = tmp_path / "seal-entry.jsonl"
        env = guarded_env(
            {
                **world.env,
                "APM_GITHUB_AUTH_FIRST": "0",
                "APM_TEST_EXPECTED_ENTRY": SHIPPED_ENTRY,
                "APM_TEST_SEAL_PLUGIN": str(plugins.new[0]),
                "APM_TEST_SEAL_LOCK": str(isolated.config_root / "apm.lock.yaml"),
            },
            entry_log=receipt,
        )
        every = [*map(str, plugins.pre), *map(str, plugins.new)]
        result = subprocess.run(
            [*apm_engine_command, "install", "-g", *_TARGET, *every],
            cwd=isolated.home,
            env=startup_env(env, _THREE_RUNS, tmp_path / "seal", after_chain=True),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
        assert assert_entered(receipt) == 1, result.stderr[-3000:]
        assert json.loads(receipt.read_text(encoding="utf-8"))["invocations"] == 3
        lines = result.stdout.splitlines()
        assert "SEALED False" in lines, result.stdout[-3000:]
        assert "VERSION 2.0.0" in lines, result.stdout[-3000:]
