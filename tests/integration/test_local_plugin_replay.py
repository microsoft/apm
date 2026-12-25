"""A verified unchanged local plugin replays its deploy instead of re-planning it (#5838 8b).

A re-pass over a local skills-only plugin whose image was verified this run
(source digest, image bytes, in-memory synthesis) re-derives its deployed paths
from the seal and checks each deployed file against the sealed member digest;
it skips link-resolver discovery and skill planning. Anything that cannot be
proven that way takes today's full integrate: an edited or missing deployed
file, a lock that claims another path, a rendered (link-rewritten) member, a
sibling that changes the render, a target change, or an active policy. The
scanner, policy and commit gate run on every path.

The oracle for "replayed" is the counted ``discover_primitives`` and
``planned_skill_files`` calls: one each per package that takes the full path.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from apm_cli.utils.yaml_io import dump_yaml_roundtrip, load_yaml, load_yaml_roundtrip
from tests.fixtures.perf import serve_offline
from tests.fixtures.perf.counters import run_counted
from tests.utils.apm_launcher import guarded_env, startup_env

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-PERF-count-budgets"),
]

_SKILLS = Path(".agents") / "skills"
_PLANNING = ("discover_primitives", "planned_skill_files")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _plugin(root: Path, name: str, body: str = "Body.\n", extra: dict | None = None) -> Path:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0.0"}), encoding="utf-8"
    )
    skill = root / "skills" / f"{name}-s0"
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}-s0\ndescription: d\n---\n# {name}\n{body}", encoding="utf-8"
    )
    (skill / "references" / "r.md").write_text(f"# {name} reference\n", encoding="ascii")
    for relative, text in (extra or {}).items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


@dataclass
class _World:
    root: Path
    consumer: Path
    plugins: Path
    env: dict[str, str]
    apm: list[str]
    runs: int = 0

    def manifest(self, names: list[str], targets: str = "[opencode]") -> None:
        deps = "".join(f"    - path: ../plugins/{name}\n" for name in names)
        (self.consumer / "apm.yml").write_text(
            f"name: consumer\nversion: 1.0.0\ntargets: {targets}\ndependencies:\n  apm:\n{deps}",
            encoding="utf-8",
        )

    def install(self, *extra: str):
        self.runs += 1
        result, counts = run_counted(
            [*self.apm, "install", *extra],
            cwd=self.consumer,
            env=self.env,
            log=self.root / f"run-{self.runs}.jsonl",
            fs=False,
            calls=True,
        )
        return result, counts["calls"]

    def deployed(self, name: str) -> dict[str, bytes]:
        skill = self.consumer / _SKILLS / f"{name}-s0"
        return {
            p.relative_to(skill).as_posix(): p.read_bytes()
            for p in sorted(skill.rglob("*"))
            if p.is_file()
        }

    def source(self, name: str) -> dict[str, bytes]:
        skill = self.plugins / name / "skills" / f"{name}-s0"
        return {
            p.relative_to(skill).as_posix(): p.read_bytes()
            for p in sorted(skill.rglob("*"))
            if p.is_file()
        }

    def lock(self) -> dict:
        return load_yaml(self.consumer / "apm.lock.yaml")

    def row(self, name: str) -> dict:
        return next(
            r
            for r in self.lock()["dependencies"]
            if str(r.get("local_path", "")).rstrip("/").endswith(name)
        )

    def state(self) -> dict[str, bytes]:
        """Every byte in the project outside ``apm_modules``: deployed trees, lock, receipts."""
        return {
            p.relative_to(self.consumer).as_posix(): p.read_bytes()
            for p in sorted(self.consumer.rglob("*"))
            if p.is_file() and "apm_modules" not in p.relative_to(self.consumer).parts
        }


@pytest.fixture
def world(tmp_path: Path, apm_engine_command) -> Iterator[_World]:
    with serve_offline((), tmp_path / "world") as offline:
        consumer = tmp_path / "consumer"
        consumer.mkdir()
        plugins = tmp_path / "plugins"
        plugins.mkdir()
        yield _World(
            root=tmp_path,
            consumer=consumer,
            plugins=plugins,
            env={**offline.env, "APM_GITHUB_AUTH_FIRST": "0"},
            apm=list(apm_engine_command),
        )


def _planned(calls: dict) -> tuple[int, int]:
    return tuple(calls.get(name, 0) for name in _PLANNING)


def _converged(world: _World, names: list[str], **plugin_kwargs) -> None:
    for name in names:
        _plugin(world.plugins / name, name, **plugin_kwargs.get(name, {}))
    world.manifest(names)
    first, calls = world.install()
    assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
    assert _planned(calls) == (len(names), len(names)), calls


def test_an_unchanged_plugin_replays_without_planning(world: _World) -> None:
    """I2: the re-pass changes no byte, and plans nothing for a verified plugin."""
    _converged(world, ["alpha", "beta"])
    before = world.state()

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (0, 0), calls
    assert world.state() == before
    for name in ("alpha", "beta"):
        assert world.deployed(name) == world.source(name)


def test_replay_rechecks_missing_context_links_without_replanning(world: _World) -> None:
    """#7252: the skill is unchanged, but its referenced project file can appear."""

    def warnings(output: str) -> list[str]:
        return [line for line in output.splitlines() if "Referenced file not found" in line]

    link = "[guide](guide.context.md)"
    # The deployed sibling uses its skill name, not its source directory.
    sibling = "../beta-s1/notes.context.md"
    _plugin(
        world.plugins / "alpha",
        "alpha",
        body=(
            f"{link} and {link}\n`[example](example.context.md)`\n"
            f"[readme](../README.md)\n[notes]({sibling})\n"
            "[extra](../../../apm_modules/_local/alpha/docs/extra.context.md)\n"
        ),
        extra={
            "skills/beta_s1/SKILL.md": "---\nname: beta-s1\ndescription: d\n---\nBody.\n",
            "skills/beta_s1/notes.context.md": "# Notes\n",
            "docs/extra.context.md": "# Extra\n",
            "vendor/guide.context.md": "# Excluded from discovery\n",
        },
    )
    world.manifest(["alpha"])
    first, _ = world.install()
    assert first.returncode == 0, first.stdout + first.stderr
    assert (world.consumer / _SKILLS / "alpha-s0" / sibling).is_file()
    expected = warnings(first.stdout)
    assert len(expected) == 2, first.stdout + first.stderr
    assert all(
        "alpha-s0/SKILL.md: Referenced file not found: guide.context.md" in line
        for line in expected
    )

    for present in (False, True):
        if present:
            (world.consumer / "guide.context.md").write_text("# Guide\n", encoding="ascii")
        before = world.state()
        again, calls = world.install()
        assert again.returncode == 0, again.stdout + again.stderr
        assert _planned(calls) == (0, 0), calls
        assert world.state() == before
        assert warnings(again.stdout) == ([] if present else expected)


def test_a_plugin_added_later_deploys_while_the_first_replays(world: _World) -> None:
    """Replay never masks a new package: the added plugin deploys, the first one replays."""
    _converged(world, ["alpha"])
    alpha_before = world.deployed("alpha")
    _plugin(world.plugins / "beta", "beta")
    world.manifest(["alpha", "beta"])

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (1, 1), calls  # beta only
    assert world.deployed("beta") == world.source("beta")
    assert world.deployed("alpha") == alpha_before
    assert {row.get("local_path") for row in world.lock()["dependencies"]} == {
        "../plugins/alpha",
        "../plugins/beta",
    }


def test_a_deleted_deployed_file_is_restored_from_the_source(world: _World) -> None:
    """The deployed bytes decide: a missing file sends only its package down the full path."""
    _converged(world, ["alpha", "beta"])
    member = world.consumer / _SKILLS / "alpha-s0" / "references" / "r.md"
    member.unlink()

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (1, 1), calls
    assert world.deployed("alpha") == world.source("alpha")
    assert world.deployed("beta") == world.source("beta")


def test_an_edited_deployed_file_is_kept_as_today(world: _World) -> None:
    """A user edit sends only its package down the full path, which keeps it and says so."""
    _converged(world, ["alpha", "beta"])
    member = world.consumer / _SKILLS / "alpha-s0" / "references" / "r.md"
    member.write_text("# user edit\n", encoding="ascii")
    lock_before = (world.consumer / "apm.lock.yaml").read_bytes()

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (1, 1), calls
    assert member.read_text(encoding="ascii") == "# user edit\n"
    output = again.stdout + again.stderr
    assert output.count("Kept .agents/skills/alpha-s0/references/r.md") == 1, output
    assert (world.consumer / "apm.lock.yaml").read_bytes() == lock_before


def test_an_edit_recorded_in_the_lock_too_is_never_adopted(world: _World) -> None:
    """The lock says where to look, never what is correct (AUD RP1)."""
    _converged(world, ["alpha"])
    member = world.consumer / _SKILLS / "alpha-s0" / "references" / "r.md"
    edited = b"# user edit\n"
    member.write_bytes(edited)
    lock_path = world.consumer / "apm.lock.yaml"
    text = lock_path.read_text(encoding="utf-8")
    original = _sha256(world.source("alpha")["references/r.md"])
    assert original in text
    lock_path.write_text(text.replace(original, _sha256(edited)), encoding="utf-8")

    before = world.state()

    again, calls = world.install()

    # The full path refuses: the lock's baseline no longer matches the image.
    assert again.returncode != 0, again.stdout[-3000:]
    assert "no trustworthy local deployment baseline" in again.stdout + again.stderr
    assert _planned(calls) != (0, 0), calls
    assert world.state() == before


def test_a_path_the_lock_adds_is_never_adopted(world: _World) -> None:
    """A lock row claiming a path the seal does not derive takes the full path (AUD RP2).

    A replay that trusted the lock's path list and wrote receipts for it would let
    a later removal delete the user's file.
    """
    _converged(world, ["alpha"])
    user_file = world.consumer / _SKILLS / "user-notes" / "NOTES.md"
    user_file.parent.mkdir(parents=True)
    user_file.write_text("# mine\n", encoding="ascii")
    claim = user_file.relative_to(world.consumer).as_posix()
    lock_path = world.consumer / "apm.lock.yaml"
    lock = load_yaml_roundtrip(lock_path)  # every other byte of the row stays as written
    row = next(r for r in lock["dependencies"] if "alpha" in str(r.get("local_path", "")))
    row["deployed_files"].append(claim)
    row["deployed_file_hashes"][claim] = "sha256:" + _sha256(user_file.read_bytes())
    dump_yaml_roundtrip(lock, lock_path)

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    # One plan for the full path, one for cleanup's render evidence of the claim.
    assert _planned(calls) == (2, 2), calls
    # No receipt may vouch for the claimed path, so removing the plugin keeps it.
    world.manifest([])
    gone, _ = world.install()
    assert gone.returncode == 0, gone.stdout[-3000:] + gone.stderr[-3000:]
    assert user_file.read_text(encoding="ascii") == "# mine\n"


def test_an_active_policy_still_judges_the_repass(world: _World) -> None:
    """P4: a policy in effect takes the full path, and a newly denied type refuses the re-pass."""
    _converged(world, ["alpha"])
    before = world.state()
    policy = world.root / "policy.yml"
    policy.write_text(
        "name: deny-skills\nversion: '1.0'\nenforcement: block\n"
        "manifest:\n  content_types:\n    allow: [instructions]\n",
        encoding="utf-8",
    )

    again, _calls = world.install("--policy", str(policy))

    assert again.returncode != 0, again.stdout[-3000:]
    assert "skill" in (again.stdout + again.stderr).lower()
    assert world.state() == before


def test_any_policy_in_effect_takes_the_full_path(world: _World) -> None:
    """P4: no cached policy verdict; with a policy in effect every package is planned."""
    _converged(world, ["alpha"])
    before = world.state()
    policy = world.root / "policy.yml"
    policy.write_text(
        "name: allow-skills\nversion: '1.0'\nenforcement: block\n"
        "manifest:\n  content_types:\n    allow: [skills, instructions]\n",
        encoding="utf-8",
    )

    again, calls = world.install("--policy", str(policy))

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (1, 1), calls
    assert world.deployed("alpha") == world.source("alpha")
    assert world.state() == before


def test_a_skill_directory_another_package_deploys_takes_the_full_path(world: _World) -> None:
    """P5: this run's claims decide; a contested skill directory never replays."""
    _converged(world, ["alpha"])
    gamma = _plugin(world.plugins / "gamma", "gamma")
    shutil.copytree(gamma / "skills" / "gamma-s0", gamma / "skills" / "alpha-s0")
    world.manifest(["alpha", "gamma"])

    again, calls = world.install()

    assert _planned(calls) == (2, 2), calls
    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    # The full path's outcome: alpha is declared first, so its copy stays (#6300).
    assert "replaced by a different package" not in again.stdout + again.stderr
    assert world.deployed("alpha") == world.source("alpha")


@pytest.mark.parametrize("same", [True, False], ids=["identical-bytes", "different-bytes"])
def test_a_shadowed_unchanged_plugin_never_keeps_the_skill_owner(world: _World, same: bool) -> None:
    """#5832: a declared native skill wins over an unchanged depth-2 plugin's same-name skill,
    in the deployed bytes and in the lockfile's owner, even when the plugin would replay."""
    _plugin(world.plugins / "alpha", "alpha", body="[old](old.context.md)\n")
    mid = world.plugins / "mid"
    mid.mkdir()
    (mid / "apm.yml").write_text(
        "name: mid\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ../alpha\n",
        encoding="utf-8",
    )
    world.manifest(["mid"])
    first, _calls = world.install()
    assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
    native = world.plugins / "alpha-s0"
    native.mkdir()
    source = world.plugins / "alpha" / "skills" / "alpha-s0" / "SKILL.md"
    body = source.read_bytes() if same else b"---\nname: alpha-s0\ndescription: d\n---\n# native\n"
    (native / "SKILL.md").write_bytes(body)
    world.manifest(["alpha-s0", "mid"])

    again, _calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    if not same:
        assert "Referenced file not found: old.context.md" not in again.stdout
    assert (world.consumer / _SKILLS / "alpha-s0" / "SKILL.md").read_bytes() == body
    folder = (_SKILLS / "alpha-s0").as_posix()
    owners = {
        row["value"].rstrip("/"): row.get("active_owner")
        for row in world.lock().get("deployments", [])
        if row["value"].rstrip("/") in (folder, folder + "/SKILL.md")
    }
    assert owners and all("alpha-s0" in str(owner) for owner in owners.values()), owners
    assert not any(
        path.rstrip("/").startswith(folder)
        for path in world.row("alpha").get("deployed_files") or ()
    ), world.row("alpha")
    lock_before = (world.consumer / "apm.lock.yaml").read_bytes()

    third, _calls = world.install()

    assert third.returncode == 0, third.stdout[-3000:] + third.stderr[-3000:]
    assert (world.consumer / "apm.lock.yaml").read_bytes() == lock_before
    assert (world.consumer / _SKILLS / "alpha-s0" / "SKILL.md").read_bytes() == body


def test_a_scanner_critical_byte_still_blocks_the_repass(world: _World) -> None:
    """RP5: the scanner judges a replayed package; only --force deployed it the first time."""
    _plugin(world.plugins / "alpha", "alpha", body="Hidden \u202e text.\n")
    world.manifest(["alpha"])
    forced, _ = world.install("--force")
    assert forced.returncode == 0, forced.stdout[-3000:] + forced.stderr[-3000:]
    before = world.state()

    again, _calls = world.install()

    assert again.returncode != 0, again.stdout[-3000:]
    assert world.state() == before


def test_a_rendered_member_takes_the_full_path(world: _World) -> None:
    """P7: a member whose deployed bytes are not the sealed bytes (a rewritten link) re-plans."""
    _converged(
        world,
        ["alpha", "beta"],
        alpha={"body": "See [guide](../../docs/guide.md).\n", "extra": {"docs/guide.md": "# g\n"}},
    )
    assert world.deployed("alpha")["SKILL.md"] != world.source("alpha")["SKILL.md"]
    before = world.state()

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (1, 1), calls
    assert world.state() == before


def test_a_new_sibling_leaves_the_replayed_render_byte_equal(world: _World) -> None:
    """A sibling added this run that the skill links to: the replay equals a fresh install.

    A package's render depends only on its own root (the link resolver discovers
    and maps only that package), so the linking plugin replays and the new
    sibling alone is planned.
    """
    link = {"body": "See [beta](../beta-s0/SKILL.md).\n"}
    _converged(world, ["alpha"], alpha=link)
    _plugin(world.plugins / "beta", "beta")
    world.manifest(["alpha", "beta"])

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (1, 1), calls  # beta only: alpha's render is its own
    fresh = world.consumer.parent / "fresh"
    shutil.copytree(world.consumer, fresh, ignore=shutil.ignore_patterns(".agents", "*.lock.yaml"))
    world.consumer, kept = fresh, world.consumer
    try:
        first, _ = world.install()
        assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
        expected = world.deployed("alpha")
    finally:
        world.consumer = kept
    assert world.deployed("alpha") == expected


def test_a_target_change_takes_the_full_path(world: _World) -> None:
    """P3: the current run's targets decide; a widened target set re-plans every package."""
    _converged(world, ["alpha"])
    world.manifest(["alpha"], targets="[opencode, claude]")

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (1, 1), calls
    assert world.deployed("alpha") == world.source("alpha")


def _skill_targets() -> list[str]:
    from apm_cli.integration.targets import KNOWN_TARGETS

    # Experimental targets need their flag enabled; they are not project targets by default.
    return [
        name
        for name, target in KNOWN_TARGETS.items()
        if target.supports("skills") and not target.capability.experimental_flag
    ]


@pytest.mark.parametrize("target", _skill_targets())
def test_the_seal_derives_the_full_paths_deployed_set_for_every_target(
    world: _World, target: str
) -> None:
    """CG1: per target, the replay's seal-derived set is exactly what the full path recorded.

    A skills-copy route plans once, then replays with no byte changed (a derived
    set that differed from the lock row would refuse the replay). A native route
    plans no skills at all and stays converged.
    """
    _plugin(world.plugins / "alpha", "alpha")
    world.manifest(["alpha"], targets=f"[{target}]")
    first, first_calls = world.install()
    assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
    before = world.state()

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (0, 0), calls
    assert world.state() == before
    if _planned(first_calls) == (1, 1):
        assert any(
            entry.endswith("alpha-s0/SKILL.md") for entry in world.row("alpha")["deployed_files"]
        )


def test_a_link_into_another_plugin_root_replays_byte_equal(world: _World) -> None:
    """The resolver never widens past the package root: a plugin installed later changes nothing.

    alpha links into beta's root; beta arrives in a later run and alpha is
    re-passed. A resolver that mapped other packages would render that link
    differently on a fresh install than the replay keeps, and this cell goes red.
    """
    link = {"body": "See [beta](../../../beta/skills/beta-s0/SKILL.md).\n"}
    _converged(world, ["alpha"], alpha=link)
    _plugin(world.plugins / "beta", "beta")
    world.manifest(["alpha", "beta"])

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (1, 1), calls  # beta only
    replayed = world.deployed("alpha")
    fresh = world.root / "fresh"
    shutil.copytree(world.consumer, fresh, ignore=shutil.ignore_patterns(".agents", "*.lock.yaml"))
    world.consumer, kept = fresh, world.consumer
    try:
        first, _ = world.install()
        assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
        assert world.deployed("alpha") == replayed
    finally:
        world.consumer = kept


_SWAP_AFTER_VERIFY = """
import apm_cli.install.local_plugin_replay as replay

_record = replay.record_replay


def _swap_after_verify(ctx, materialization, verified, terminal):
    result = _record(ctx, materialization, verified, terminal)
    if verified is not None:
        for entry in verified.skill_values:
            if entry.endswith("references/r.md"):
                path = ctx.project_root / entry
                path.write_bytes(path.read_bytes() + b"swapped after verify\\n")
    return result


replay.record_replay = _swap_after_verify
"""


def test_the_lock_records_the_verified_digest_never_a_later_read(world: _World) -> None:
    """N1: bytes swapped into a deployed file after the replay verified it are never adopted.

    The lock takes the sealed digest the replay verified, so the next run sees
    the swap as an edit instead of a recorded deploy.
    """
    import subprocess

    _converged(world, ["alpha"])
    member = world.consumer / _SKILLS / "alpha-s0" / "references" / "r.md"
    verified = _sha256(member.read_bytes())

    swapped = subprocess.run(
        [*world.apm, "install"],
        cwd=world.consumer,
        env=startup_env(world.env, _SWAP_AFTER_VERIFY, world.root / "inject"),
        capture_output=True,
        text=True,
        check=False,
    )

    assert swapped.returncode == 0, swapped.stdout[-3000:] + swapped.stderr[-3000:]
    assert member.read_bytes().endswith(b"swapped after verify\n")
    hashes = world.row("alpha")["deployed_file_hashes"]
    recorded = next(v for k, v in hashes.items() if k.endswith("alpha-s0/references/r.md"))
    assert recorded == f"sha256:{verified}"


def test_a_crlf_member_replays_with_the_lock_domain_hash(world: _World) -> None:
    """D1: the lock records the line-ending-normalized hash audit verifies (apm#1952)."""
    import subprocess

    from apm_cli.utils.content_hash import compute_file_hash

    root = _plugin(world.plugins / "alpha", "alpha")
    skill = root / "skills" / "alpha-s0" / "SKILL.md"
    skill.write_bytes(skill.read_bytes().replace(b"\n", b"\r\n"))
    world.manifest(["alpha"])
    first, _ = world.install()
    assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
    deployed = world.consumer / _SKILLS / "alpha-s0" / "SKILL.md"
    assert b"\r\n" in deployed.read_bytes()

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (0, 0), calls
    hashes = world.row("alpha")["deployed_file_hashes"]
    recorded = next(v for k, v in hashes.items() if k.endswith("alpha-s0/SKILL.md"))
    assert recorded == compute_file_hash(deployed)
    audit = subprocess.run(
        [*world.apm, "audit"],
        cwd=world.consumer,
        env=guarded_env(world.env),
        capture_output=True,
        text=True,
        check=False,
    )
    assert audit.returncode == 0, audit.stdout[-3000:] + audit.stderr[-3000:]


def _user_scope_repass(tmp_path: Path, apm: list[str], mutate) -> tuple[Any, dict, bytes, bytes]:
    """``install -g --target opencode`` a plugin, run *mutate* on the home, re-pass it."""
    with serve_offline((), tmp_path / "world") as offline:
        isolated = offline.isolated
        env = {**offline.env, "APM_GITHUB_AUTH_FIRST": "0"}
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        plugin = _plugin(isolated.package_root / "alpha", "alpha")
        argv = [*apm, "install", "-g", "--target", "opencode", str(plugin)]
        first, _ = run_counted(argv, cwd=isolated.home, env=env, log=tmp_path / "1.jsonl", fs=False)
        assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
        lock = isolated.config_root / "apm.lock.yaml"
        before = lock.read_bytes()
        mutate(isolated.home, tmp_path)
        again, counts = run_counted(
            argv, cwd=isolated.home, env=env, log=tmp_path / "2.jsonl", fs=False, calls=True
        )
        return again, counts["calls"], before, lock.read_bytes()


def test_a_user_linked_skill_directory_is_never_replayed(
    tmp_path: Path, apm_engine_command
) -> None:
    """Q9 (security): a deployed skill directory that is now a link is not proven by its bytes.

    At user scope a followed link keeps its logical name (#5578), so only the
    replay's own no-link check stands between a linked directory and a credited
    replay. The full path refuses it as today, and the lock is not credited.
    """

    def link_the_skill(home: Path, work: Path) -> None:
        skill = home / ".agents" / "skills" / "alpha-s0"
        dotfiles = work / "dotfiles"
        dotfiles.mkdir()
        shutil.move(str(skill), dotfiles / "alpha-s0")
        skill.symlink_to(dotfiles / "alpha-s0", target_is_directory=True)

    again, _calls, before, after = _user_scope_repass(
        tmp_path, list(apm_engine_command), link_the_skill
    )

    assert again.returncode != 0, again.stdout[-3000:]
    assert "Refusing deployment through a symlinked destination" in again.stdout + again.stderr
    assert "No changes" not in again.stdout
    assert after == before


_UNSEAL_AFTER_RESOLVE = """
import apm_cli.install.local_plugin_image as image
from apm_cli.utils import sealed_files

_reuse = image.reuse_unchanged_local_plugin


def _unsealed(ctx, dep_ref, source, install_path, modules_root, logger):
    kept = _reuse(ctx, dep_ref, source, install_path, modules_root, logger)
    if kept:
        sealed_files.unseal_image(install_path)  # as a re-materialization does
    return kept


image.reuse_unchanged_local_plugin = _unsealed
"""


def test_an_image_unsealed_after_resolve_takes_the_full_path(world: _World) -> None:
    """Q7: a plugin whose seal was dropped after resolve (its image was rewritten) re-plans."""
    import subprocess

    from tests.fixtures.perf.counters import counted_env, read_spawn_log

    _converged(world, ["alpha"])
    log = world.root / "unsealed.jsonl"
    env = counted_env(world.env, log, fs=False, calls=True)

    again = subprocess.run(
        [*world.apm, "install"],
        cwd=world.consumer,
        env=startup_env(env, _UNSEAL_AFTER_RESOLVE, world.root / "inject"),
        capture_output=True,
        text=True,
        check=False,
    )

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(read_spawn_log(log)["calls"]) == (1, 1)
    assert world.deployed("alpha") == world.source("alpha")


def test_install_force_takes_the_full_path(world: _World) -> None:
    """Q2: --force re-deploys every package through the full integrate, never a replay."""
    _converged(world, ["alpha"])

    again, calls = world.install("--force")

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (1, 1), calls
    assert world.deployed("alpha") == world.source("alpha")


def test_package_declared_targets_take_the_full_path(world: _World) -> None:
    """Q12: a package that excludes an active target re-plans, so excluded targets reconcile.

    Package-declared targets come only from a plugin's own apm.yml (synthesis
    keeps them, deps/plugin_parser.py), and such a dual-format plugin never
    seals today: its source digest counts the apm.yml the image replaces with
    the synthesized one (install/local_plugin_image.py _matching_members). So
    this cell pins that premise; if those plugins ever seal, it is the cell
    that catches a replay skipping the excluded targets' reconciliation.
    """
    _converged(
        world,
        ["alpha"],
        alpha={"extra": {"apm.yml": "name: alpha\nversion: 1.0.0\ntargets: [opencode]\n"}},
    )
    world.manifest(["alpha"], targets="[opencode, cursor]")
    first, _ = world.install()
    assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert min(_planned(calls)) > 0, calls  # planned, never replayed
    assert world.deployed("alpha") == world.source("alpha")
    assert not (world.consumer / ".cursor" / "skills" / "alpha-s0").exists()


def test_a_per_dependency_target_selection_takes_the_full_path(world: _World) -> None:
    """Q14: any consumer target selection on the dependency re-plans, even one naming every target."""
    _converged(world, ["alpha"])
    (world.consumer / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [opencode]\n"
        "dependencies:\n  apm:\n    - path: ../plugins/alpha\n      targets: [opencode]\n",
        encoding="utf-8",
    )
    first, _ = world.install()
    assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]

    again, calls = world.install()

    assert again.returncode == 0, again.stdout[-3000:] + again.stderr[-3000:]
    assert _planned(calls) == (1, 1), calls
    assert world.deployed("alpha") == world.source("alpha")
