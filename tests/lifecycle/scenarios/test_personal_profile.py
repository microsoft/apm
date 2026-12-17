"""Personal skill selection for one checkout, pilot A (#5757).

PROMISE: P-INV-I5 -- each command writes only its declared write set: saving a
selection changes no project, a preview writes nothing, an apply writes only
Git-ignored skill destinations of THIS checkout and a reset removes only
unchanged copies this checkout's selection owns (source: #5757 scope record).
PROMISE: P-INV-I7 -- a refused apply (conflict, shadowing, unignored or
tracked destination, policy denial, no current team install) preserves state
byte for byte; an interrupted apply recovers.
PROMISE: P-INV-I2 -- repeated reset and an ordinary `apm install` change no
bytes of the personal copies.
CELL: OP={profile-save, profile-apply, profile-apply --dry-run, profile-reset,
install, list, audit --ci, pack} SRC=local-path PRIM=skill SCOPE=project
GATE={policy-allow, policy-deny-pkg} NET={online, offline}; two linked
checkouts A (main worktree) and B (`git worktree add`).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I2", "P-INV-I5", "P-INV-I7"),
]

_CLOSED_PROXY = "http://127.0.0.1:9"
_PROXY_VARS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
_SHARED = ("apm.yml", "apm.lock.yaml", ".gitignore")
_IGNORE = "apm_modules/\n.claude/skills/my-*/\n"
_TEAM_SKILL = ".claude/skills/team-review/SKILL.md"


def _skill(name: str, text: str) -> bytes:
    return f"---\nname: {name}\ndescription: {text}.\n---\n{text}\n".encode("ascii")


def _package(root: Path, name: str, skills: dict[str, str], deps: list[str] = ()) -> Path:
    pkg = root / name
    manifest: dict = {"name": name, "version": "1.0.0"}
    if deps:
        manifest["dependencies"] = {"apm": list(deps)}
    pkg.mkdir(parents=True)
    (pkg / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    for skill, text in skills.items():
        (pkg / ".apm" / "skills" / skill).mkdir(parents=True)
        (pkg / ".apm" / "skills" / skill / "SKILL.md").write_bytes(_skill(skill, text))
    return pkg


def _git(world: World, cwd: Path, *args: str) -> str:
    return subprocess.run(
        ("git", "-C", str(cwd), *args),
        env=world.env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _run(world: World, *args: str, ok: bool = True):
    result = driver.run(world, args)
    if ok:
        assert result.returncode == 0, (args, result.stdout, result.stderr)
    return result


def _offline(world: World) -> World:
    return replace(world, env={**world.env, **dict.fromkeys(_PROXY_VARS, _CLOSED_PROXY)})


def _tree(root: Path) -> dict[str, bytes]:
    """Every file of a checkout outside .git, by POSIX path."""
    out: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel == ".git" or rel.startswith(".git/") or path.is_dir():
            continue
        out[rel] = path.read_bytes()
    return out


def _shared(root: Path) -> dict[str, bytes]:
    return {name: (root / name).read_bytes() for name in _SHARED}


def _git_dir(world: World, checkout: Path) -> Path:
    return Path(_git(world, checkout, "rev-parse", "--absolute-git-dir").strip())


def _personal_state(world: World, checkout: Path) -> dict[str, bytes]:
    state = _git_dir(world, checkout) / "apm"
    if not state.is_dir():
        return {}
    return {
        p.relative_to(state).as_posix(): p.read_bytes() for p in state.rglob("*") if p.is_file()
    }


def _assert_nothing_staged(world: World, checkout: Path) -> None:
    assert _git(world, checkout, "status", "--porcelain") == ""
    _git(world, checkout, "add", "-A")
    assert _git(world, checkout, "diff", "--cached", "--name-only") == ""


def _personal_items(world: World) -> dict[str, str]:
    """skill name -> profile of every personal item `apm list --json` reports."""
    listed = _run(world, "list", "--format", "json")
    data = json.loads(listed.stdout)
    return {
        item["name"]: item["source"]["profile"]
        for item in data["items"]
        if item["source"]["layer"] == "apm-profile"
    }


def _two_checkouts(
    world: World,
    policy: str = "allow",
    *,
    team: str | None = None,
    team_skill: str = _TEAM_SKILL,
    extra_ignore: str = "",
    targets: tuple[str, ...] = ("claude",),
) -> tuple[World, World, Path]:
    """Checkout A (the main worktree) and linked checkout B, both team-installed."""
    if team is None:
        team = str(_package(world.root, "team-pkg", {"team-review": "TEAM"}))
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = list(targets)
    manifest.setdefault("dependencies", {})["apm"] = [team]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    (world.project / ".gitignore").write_text(_IGNORE + extra_ignore, encoding="ascii")
    use_policy(world, policy)
    _run(world, "install")
    assert (world.project / team_skill).is_file()
    _git(world, world.project, "add", "-A")
    _git(
        world,
        world.project,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-q",
        "-m",
        "team",
    )
    b_root = world.root / "checkout-b"
    _git(world, world.project, "worktree", "add", "-q", str(b_root))
    b = replace(world, project=b_root)
    _run(b, "install")
    assert (b_root / team_skill).is_file()
    personal = world.root / "personal"
    personal.mkdir()
    return world, b, personal


def test_selections_apply_list_and_reset_per_checkout(lifecycle_world: World) -> None:
    a, b, personal = _two_checkouts(lifecycle_world)
    pkg_a = _package(personal, "pa", {"my-a": "MINE-A", "my-a2": "MINE-A2"})
    pkg_b = _package(personal, "pb", {"my-b": "MINE-B"})
    shared_a, shared_b = _shared(a.project), _shared(b.project)
    tree_a0, tree_b0 = _tree(a.project), _tree(b.project)

    # Saving changes no project.
    _run(a, "profile", "save", "mine-a", str(pkg_a))
    _run(b, "profile", "save", "mine-b", str(pkg_b))
    assert _tree(a.project) == tree_a0 and _tree(b.project) == tree_b0
    assert _personal_state(a, a.project) == {} and _personal_state(b, b.project) == {}

    # A preview writes nothing and names what an apply would write.
    preview = _run(a, "profile", "apply", "mine-a", "--dry-run")
    assert ".claude/skills/my-a" in preview.stdout
    assert _tree(a.project) == tree_a0 and _personal_state(a, a.project) == {}

    # Different selections in each checkout.
    _run(a, "profile", "apply", "mine-a")
    _run(b, "profile", "apply", "mine-b")
    assert (a.project / ".claude/skills/my-a/SKILL.md").read_bytes() == _skill("my-a", "MINE-A")
    assert (a.project / ".claude/skills/my-a2/SKILL.md").is_file()
    assert not (a.project / ".claude/skills/my-b").exists()
    assert (b.project / ".claude/skills/my-b/SKILL.md").read_bytes() == _skill("my-b", "MINE-B")
    assert not (b.project / ".claude/skills/my-a").exists()
    assert _shared(a.project) == shared_a and _shared(b.project) == shared_b
    _assert_nothing_staged(a, a.project)
    _assert_nothing_staged(b, b.project)

    # Offline `apm list` attributes every personal copy to its selection.
    off_a, off_b = _offline(a), _offline(b)
    assert _personal_items(off_a) == {"my-a": "personal:mine-a", "my-a2": "personal:mine-a"}
    assert _personal_items(off_b) == {"my-b": "personal:mine-b"}
    text = _run(off_a, "list").stdout
    assert "personal:mine-a" in text and "personal:mine-b" not in text

    # An ordinary install keeps the personal copies and changes nothing.
    applied_a = _tree(a.project)
    _run(a, "install")
    assert _tree(a.project) == applied_a

    # Delete A's saved selection: a bare install keeps the copies, the record
    # and the attribution; nothing is fetched, activated or refreshed.
    _run(a, "profile", "delete", "mine-a")
    record_a = _personal_state(a, a.project)
    _run(a, "install")
    assert _tree(a.project) == applied_a
    assert _personal_state(a, a.project) == record_a
    assert _personal_items(off_a) == {"my-a": "personal:mine-a", "my-a2": "personal:mine-a"}

    # Edit one copy, reset A offline.
    edited = a.project / ".claude/skills/my-a2/SKILL.md"
    edited.write_bytes(b"my own edit\n")
    tree_b1, state_b1 = _tree(b.project), _personal_state(b, b.project)
    reset = _run(off_a, "profile", "reset", "mine-a")
    assert not (a.project / ".claude/skills/my-a").exists()
    assert edited.read_bytes() == b"my own edit\n"
    assert ".claude/skills/my-a2" in reset.stdout
    assert _tree(b.project) == tree_b1 and _personal_state(b, b.project) == state_b1
    assert _personal_items(off_a) == {}
    assert _personal_items(off_b) == {"my-b": "personal:mine-b"}
    assert "personal:" not in _run(off_a, "list").stdout
    assert "personal:mine-b" in _run(off_b, "list").stdout
    assert _shared(a.project) == shared_a

    # Repeated reset and an identical manual copy: no stale ownership, no deletion.
    after_reset = _tree(a.project)
    _run(off_a, "profile", "reset", "mine-a")
    assert _tree(a.project) == after_reset
    manual = a.project / ".claude/skills/my-a/SKILL.md"
    manual.parent.mkdir(parents=True)
    manual.write_bytes(_skill("my-a", "MINE-A"))
    # The handmade copy is the user's: listed as unrecorded, never as personal.
    listed = json.loads(_run(off_a, "list", "--format", "json").stdout)
    layers = {i["source"]["layer"] for i in listed["items"] if i["name"] == "my-a"}
    assert layers == {"unrecorded"}
    _run(off_a, "profile", "reset", "mine-a")
    assert manual.read_bytes() == _skill("my-a", "MINE-A")
    assert _personal_items(off_a) == {}

    # B stays independently resettable.
    _run(off_b, "profile", "reset", "mine-b")
    assert not (b.project / ".claude/skills/my-b").exists()
    assert _tree(b.project) == tree_b0
    assert _personal_items(off_b) == {}
    assert "personal:" not in _run(off_b, "list").stdout
    assert _shared(b.project) == shared_b
    _assert_nothing_staged(b, b.project)


def test_an_ordinary_install_never_fetches_or_refreshes_a_personal_source(
    lifecycle_world: World,
) -> None:
    """#5757: a bare install keeps the applied personal copies as they are. It does not
    refresh them from a changed source, and it does not need the source at all."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    applied, record = _tree(a.project), _personal_state(a, a.project)

    # A refresh would copy the changed source; a fetch would fail on the removed one.
    (pkg / ".apm" / "skills" / "my-a" / "SKILL.md").write_bytes(_skill("my-a", "NEW"))
    changed = _run(a, "install")
    shutil.rmtree(pkg)
    gone = _run(a, "install")

    for result in (changed, gone):
        assert str(pkg) not in result.stdout + result.stderr
    assert _tree(a.project) == applied
    assert (a.project / ".claude/skills/my-a/SKILL.md").read_bytes() == _skill("my-a", "MINE-A")
    assert _personal_state(a, a.project) == record
    assert _personal_items(_offline(a)) == {"my-a": "personal:mine-a"}
    _assert_nothing_staged(a, a.project)


def _refusal_cases(personal: Path, world: World) -> dict[str, tuple[list[Path], str]]:
    dup1 = _package(personal, "dup1", {"my-dup": "ONE"})
    dup2 = _package(personal, "dup2", {"my-dup": "TWO"})
    shadow = _package(personal, "shadow", {"team-review": "MINE"})
    unignored = _package(personal, "unignored", {"notignored": "MINE"})
    tracked = _package(personal, "tracked", {"my-tracked": "MINE"})
    good = _package(personal, "good", {"my-good": "GOOD"})
    return {
        "conflict": ([good, dup1, dup2], "my-dup"),
        "conflict-reversed": ([dup2, good, dup1], "my-dup"),
        "shadow": ([good, shadow], "team-review"),
        "unignored": ([good, unignored], "notignored"),
        "tracked": ([good, tracked], "my-tracked"),
    }


@pytest.mark.parametrize(
    "case", ["conflict", "conflict-reversed", "shadow", "unignored", "tracked"]
)
def test_a_bad_selection_refuses_before_any_write(lifecycle_world: World, case: str) -> None:
    a, b, personal = _two_checkouts(lifecycle_world)
    pkgs, named = _refusal_cases(personal, a)[case]
    if case == "tracked":
        keep = b.project / ".claude/skills/my-tracked/NOTES.md"
        keep.parent.mkdir(parents=True)
        keep.write_text("tracked\n", encoding="ascii")
        _git(b, b.project, "add", "-f", ".claude/skills/my-tracked/NOTES.md")
        _git(
            b,
            b.project,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-q",
            "-m",
            "tracked",
        )
    _run(b, "profile", "save", "sel", *map(str, pkgs))
    before, shared = _tree(b.project), _shared(b.project)
    status = _git(b, b.project, "status", "--porcelain")
    refused = _run(b, "profile", "apply", "sel", ok=False)
    assert refused.returncode != 0
    assert named in refused.stdout + refused.stderr
    assert _tree(b.project) == before
    assert _shared(b.project) == shared
    assert _personal_state(b, b.project) == {}
    assert _git(b, b.project, "status", "--porcelain") == status == ""
    _assert_nothing_staged(b, b.project)
    assert not (b.project / ".claude/skills/my-good").exists()


def test_policy_denial_in_b_with_a_warm_cache_refuses_before_any_write(
    lifecycle_world: World,
) -> None:
    a, b, personal = _two_checkouts(lifecycle_world, policy="deny-pkg")
    ok = _package(personal, "pa", {"my-a": "MINE-A"})
    denied_spec = a.packages["p-exec:git"].spec
    bad = _package(personal, "pbad", {"my-bad": "BAD"}, deps=[denied_spec])
    _run(a, "profile", "save", "mine-a", str(ok))
    _run(a, "profile", "apply", "mine-a")
    _run(b, "profile", "save", "mine-b", str(bad))
    before, state = _tree(b.project), _personal_state(b, b.project)
    # B's team install warmed the policy cache: the denial needs no network.
    refused = _run(_offline(b), "profile", "apply", "mine-b", ok=False)
    assert refused.returncode != 0
    assert "p-exec" in refused.stdout + refused.stderr
    assert _tree(b.project) == before and _personal_state(b, b.project) == state
    # A keeps its own applied selection.
    assert (a.project / ".claude/skills/my-a/SKILL.md").is_file()


def test_apply_needs_a_current_team_install_and_pinned_sources(lifecycle_world: World) -> None:
    world = lifecycle_world
    a, _b, personal = _two_checkouts(world, extra_ignore=".claude/skills/p-skill/\n")
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    shutil.rmtree(a.project / "apm_modules")
    before = _tree(a.project)
    stale = _run(a, "profile", "apply", "mine-a", ok=False)
    assert stale.returncode != 0
    assert "apm install" in stale.stdout + stale.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}
    # The printed hint: install the team dependencies, then apply.
    _run(a, "install")
    _run(a, "profile", "apply", "mine-a")
    # Re-saved without my-a: the printed hint resets first, then the apply succeeds.
    other = _package(personal, "pc", {"my-c": "MINE-C"})
    _run(a, "profile", "save", "mine-a", str(other))
    applied = _tree(a.project)
    dropped = _run(a, "profile", "apply", "mine-a", ok=False)
    assert "apm profile reset mine-a" in dropped.stdout + dropped.stderr
    assert _tree(a.project) == applied
    _run(a, "profile", "reset", "mine-a")
    _run(a, "profile", "apply", "mine-a")
    assert (a.project / ".claude/skills/my-c/SKILL.md").is_file()
    assert not (a.project / ".claude/skills/my-a").exists()

    pinned = world.packages["p-skill:git"].spec
    _run(a, "profile", "save", "remote", pinned.split("#")[0])
    before, state = _tree(a.project), _personal_state(a, a.project)
    refused = _run(a, "profile", "apply", "remote", ok=False)
    assert refused.returncode != 0
    assert "not pinned" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == state

    # The same package pinned is fetched outside the project and applied.
    _run(a, "profile", "save", "remote", pinned)
    _run(a, "profile", "apply", "remote")
    assert (a.project / ".claude/skills/p-skill/SKILL.md").is_file()
    assert not (a.project / "apm_modules" / "lifecycle" / "p-skill").exists()
    assert _personal_items(_offline(a)) == {
        "my-c": "personal:mine-a",
        "p-skill": "personal:remote",
    }
    _assert_nothing_staged(a, a.project)


def test_an_interrupted_apply_recovers(lifecycle_world: World) -> None:
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A", "my-a2": "MINE-A2"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    clean = _tree(a.project)
    killed = replace(a, env={**a.env, "APM_TEST_PERSONAL_APPLY": "kill"})
    broken = _run(killed, "profile", "apply", "mine-a", ok=False)
    assert broken.returncode != 0
    # The next apply finishes the job.
    _run(a, "profile", "apply", "mine-a")
    assert (a.project / ".claude/skills/my-a/SKILL.md").is_file()
    assert (a.project / ".claude/skills/my-a2/SKILL.md").is_file()
    assert _personal_items(_offline(a)) == {"my-a": "personal:mine-a", "my-a2": "personal:mine-a"}
    _run(_offline(a), "profile", "reset", "mine-a")
    assert _tree(a.project) == clean

    # An interrupted apply followed by a reset also leaves nothing behind.
    broken = _run(killed, "profile", "apply", "mine-a", ok=False)
    assert broken.returncode != 0
    _run(_offline(a), "profile", "reset", "mine-a")
    assert _tree(a.project) == clean


def _bundle_names(project: Path) -> list[str]:
    names: list[str] = []
    for path in (project / "build").rglob("*"):
        if path.is_file() and tarfile.is_tarfile(path):
            with tarfile.open(path) as tar:
                for member in tar.getmembers():
                    names.append(member.name)
                    if member.isfile():
                        data = tar.extractfile(member).read()
                        assert b"mine-a" not in data and b"MINE-A" not in data
        elif path.is_file() and zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as zf:
                names.extend(zf.namelist())
                for member in zf.namelist():
                    data = zf.read(member)
                    assert b"mine-a" not in data and b"MINE-A" not in data, member
        elif path.is_file():
            names.append(path.relative_to(project).as_posix())
            data = path.read_bytes()
            assert b"mine-a" not in data and b"MINE-A" not in data, path
    return names


def test_ci_audit_and_pack_never_read_personal_state(lifecycle_world: World) -> None:
    world = lifecycle_world
    a, _b, personal = _two_checkouts(
        world, team=world.packages["p-skill:git"].spec, team_skill=".claude/skills/p-skill/SKILL.md"
    )
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    baseline = _run(a, "audit", "--ci")
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    audit = _run(a, "audit", "--ci")
    assert "my-a" not in audit.stdout + audit.stderr
    assert audit.stdout.count("\n") == baseline.stdout.count("\n")
    # Unreadable personal state changes neither audit nor pack.
    record_dir = _git_dir(a, a.project) / "apm"
    for path in record_dir.rglob("*"):
        if path.is_file():
            path.write_bytes(b"\x00garbage")
    garbled = _run(a, "audit", "--ci")
    assert garbled.returncode == 0
    frozen_before = _tree(a.project)
    _run(a, "install", "--frozen")
    assert _tree(a.project) == frozen_before
    _run(a, "pack")
    names = _bundle_names(a.project)
    assert names
    assert not any("my-a" in name for name in names)
    assert not any("personal" in name for name in names)


def _marketplace_catalog(world: World) -> bytes:
    """Build this checkout's marketplace catalog through the real CLI path (P03)."""
    _run(world, "marketplace", "init", "--owner", "acme-org")
    _run(world, "marketplace", "package", "remove", "example-package", "--yes")
    _run(
        world,
        "marketplace",
        "package",
        "add",
        "./",
        "--name",
        "team",
        "--version",
        "0.1.0",
        "--no-verify",
    )
    _run(world, "pack")
    return (world.project / ".claude-plugin" / "marketplace.json").read_bytes()


def test_a_marketplace_catalog_carries_no_personal_skill_or_metadata(
    lifecycle_world: World,
) -> None:
    """#5757: the catalog `apm pack` builds is the same with a personal copy applied
    (checkout A) as without one (checkout B), and names no personal skill, source,
    path or profile."""
    world = lifecycle_world
    # A remote team package: `apm pack` refuses local development dependencies.
    a, b, personal = _two_checkouts(
        world, team=world.packages["p-skill:git"].spec, team_skill=".claude/skills/p-skill/SKILL.md"
    )
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    assert (a.project / ".claude/skills/my-a/SKILL.md").is_file()

    with_personal, control = _marketplace_catalog(a), _marketplace_catalog(b)

    assert b'"team"' in control, control  # the catalog lists the checkout's package
    assert with_personal == control
    for needle in (b"my-a", b"MINE-A", b"mine-a", b"personal", str(pkg).encode()):
        assert needle not in with_personal, needle
    assert (a.project / ".claude/skills/my-a/SKILL.md").is_file()


def test_a_copied_record_grants_nothing(lifecycle_world: World) -> None:
    a, b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    # Copy A's record and A's copy into B.
    src = _git_dir(a, a.project) / "apm"
    dst = _git_dir(b, b.project) / "apm"
    shutil.copytree(src, dst)
    shutil.copytree(a.project / ".claude/skills/my-a", b.project / ".claude/skills/my-a")
    before = _tree(b.project)
    assert _personal_items(_offline(b)) == {}
    _run(b, "install")
    _run(_offline(b), "profile", "reset", "mine-a")
    assert _tree(b.project) == before
    assert (a.project / ".claude/skills/my-a/SKILL.md").is_file()


def test_links_and_an_unreadable_record_never_cross_checkouts(
    lifecycle_world: World,
) -> None:
    a, b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    git_meta = pkg / ".apm" / "skills" / "my-a" / ".git"
    git_meta.mkdir()
    (git_meta / "config").write_text("[credential]\n", encoding="ascii")
    for world in (a, b):
        _run(world, "profile", "save", "mine-a", str(pkg))
        _run(world, "profile", "apply", "mine-a")
    # A .git at the skill root is skipped, never copied.
    assert not (a.project / ".claude/skills/my-a/.git").exists()

    # A's applied folder replaced by a link to B's identical copy: list does not
    # attribute B's files as A's, and reset in A keeps the link and B's files.
    b_copy = b.project / ".claude/skills/my-a"
    shutil.rmtree(a.project / ".claude/skills/my-a")
    (a.project / ".claude/skills/my-a").symlink_to(b_copy, target_is_directory=True)
    listed = json.loads(_run(_offline(a), "list", "--format", "json").stdout)
    states = {
        i["name"]: i["state"] for i in listed["items"] if i["source"]["layer"] == "apm-profile"
    }
    assert states == {"my-a": "unverifiable"}
    tree_b = _tree(b.project)
    reset = _run(_offline(a), "profile", "reset", "mine-a")
    assert "Kept .claude/skills/my-a" in reset.stdout
    assert _tree(b.project) == tree_b
    assert (b_copy / "SKILL.md").read_bytes() == _skill("my-a", "MINE-A")

    # An unreadable record refuses apply and is kept byte for byte.
    (a.project / ".claude/skills/my-a").unlink()
    record = _git_dir(a, a.project) / "apm" / "personal-skills.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_bytes(b"{not json")
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "cannot be read" in refused.stdout + refused.stderr
    assert record.read_bytes() == b"{not json"
    assert _tree(a.project) == before


# -- regression traps for the review fold of #6358 -----------------------------


def _org(world: World) -> str:
    return world.packages["p-skill:git"].spec.split("/", 1)[0]


def _publish_root_skill(world: World, repo: str, text: str) -> str:
    """Serve a repository whose root SKILL.md is the skill; returns ``org/repo``."""
    slug = f"{_org(world)}/{repo}"
    tree = world.root / "published-src" / repo
    tree.mkdir(parents=True)
    (tree / "SKILL.md").write_bytes(_skill(repo, text))
    world.services.publish(slug, tree)
    return slug


def test_an_edited_copy_in_a_retired_target_survives_reapply(lifecycle_world: World) -> None:
    """Thread 1: a target the team drops keeps an edited personal copy, named."""
    a, _b, personal = _two_checkouts(
        lifecycle_world,
        targets=("claude", "copilot"),
        extra_ignore=".github/skills/my-*/\n.agents/skills/my-*/\n",
    )
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    copies = sorted(a.project.glob("*/skills/my-a/SKILL.md"))
    retired = next(p for p in copies if not p.is_relative_to(a.project / ".claude"))
    retired.write_bytes(b"my own edit\n")
    manifest = yaml.safe_load((a.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    (a.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    _run(a, "install")
    again = _run(a, "profile", "apply", "mine-a")
    assert retired.read_bytes() == b"my own edit\n"
    assert f"Kept {retired.relative_to(a.project).as_posix()}" in again.stdout


def test_reset_removes_nothing_when_the_team_lockfile_is_unreadable(
    lifecycle_world: World,
) -> None:
    """Thread 2: unreadable team ownership fails closed."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    (a.project / "apm.lock.yaml").write_text("dependencies: [unclosed\n", encoding="ascii")
    before, state = _tree(a.project), _personal_state(a, a.project)
    refused = _run(_offline(a), "profile", "reset", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "nothing was removed" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == state


def test_a_transitive_dependency_keeps_its_host(lifecycle_world: World) -> None:
    """Thread 4: a host-qualified transitive dependency is fetched from that host."""
    from tests.lifecycle.world.services import HOST_ALIASES

    ghes = HOST_ALIASES["ghes"][0]
    a, _b, personal = _two_checkouts(lifecycle_world)
    slug = _publish_root_skill(a, "my-ghes", "GHES")
    pkg = _package(personal, "pa", {"my-a": "MINE-A"}, deps=[f"{ghes}/{slug}#v1.0.0"])
    _run(a, "profile", "save", "mine-a", str(pkg))
    before = len(a.services.egress_log())
    _run(a, "profile", "apply", "mine-a")
    hosts = {r["host"] for r in a.services.egress_log()[before:] if "my-ghes" in r["path"]}
    assert hosts == {ghes}
    assert (a.project / ".claude/skills/my-ghes/SKILL.md").read_bytes() == _skill("my-ghes", "GHES")


def test_a_nested_link_never_reaches_another_checkout(lifecycle_world: World) -> None:
    """Threads 6 and 8: a nested folder replaced by a link is never trusted or written."""
    a, b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    refs = pkg / ".apm" / "skills" / "my-a" / "refs"
    refs.mkdir()
    (refs / "notes.md").write_text("v1\n", encoding="ascii")
    for world in (a, b):
        _run(world, "profile", "save", "mine-a", str(pkg))
        _run(world, "profile", "apply", "mine-a")
    nested = a.project / ".claude/skills/my-a/refs"
    shutil.rmtree(nested)
    nested.symlink_to(b.project / ".claude/skills/my-a/refs", target_is_directory=True)
    listed = json.loads(_run(_offline(a), "list", "--format", "json").stdout)
    states = {
        i["name"]: i["state"] for i in listed["items"] if i["source"]["layer"] == "apm-profile"
    }
    assert states == {"my-a": "unverifiable"}
    (refs / "notes.md").write_text("v2\n", encoding="ascii")
    tree_b = _tree(b.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert ".claude/skills/my-a" in refused.stdout + refused.stderr
    assert _tree(b.project) == tree_b


def test_an_interrupted_reapply_is_fully_undone_by_reset(lifecycle_world: World) -> None:
    """Thread 9: both the old and the new digest of a file count as this profile's."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    notes = pkg / ".apm" / "skills" / "my-a" / "notes.md"
    notes.write_text("v1\n", encoding="ascii")
    clean = _tree(a.project)
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    (pkg / ".apm" / "skills" / "my-a" / "SKILL.md").write_bytes(_skill("my-a", "MINE-A2"))
    notes.write_text("v2\n", encoding="ascii")
    killed = replace(a, env={**a.env, "APM_TEST_PERSONAL_APPLY": "kill"})
    assert _run(killed, "profile", "apply", "mine-a", ok=False).returncode != 0
    reset = _run(_offline(a), "profile", "reset", "mine-a")
    assert "Kept" not in reset.stdout
    assert _tree(a.project) == clean


def test_a_changed_team_ref_is_not_a_current_install(lifecycle_world: World) -> None:
    """Thread 10: a manifest ref the lock does not match refuses apply."""
    world = lifecycle_world
    spec = world.packages["p-skill:git"].spec
    a, _b, personal = _two_checkouts(world, team=spec, team_skill=".claude/skills/p-skill/SKILL.md")
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    manifest = yaml.safe_load((a.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [spec.split("#")[0] + "#main"]
    (a.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "apm install" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


def test_an_apm_package_deploys_its_authored_skills_only(lifecycle_world: World) -> None:
    """Thread 11: skills route like install; a committed harness copy is not content."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    other = pkg / ".github" / "skills" / "my-other"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_bytes(_skill("my-other", "OTHER"))
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    assert (a.project / ".claude/skills/my-a/SKILL.md").is_file()
    assert not (a.project / ".claude/skills/my-other").exists()


def test_a_failed_fetch_leaves_no_staging(lifecycle_world: World) -> None:
    """Thread 12: staging is removed when resolution fails."""
    a, _b, _personal = _two_checkouts(lifecycle_world)
    scratch = a.root / "scratch-tmp"
    scratch.mkdir()
    env = {**a.env, "TMPDIR": str(scratch), "TMP": str(scratch), "TEMP": str(scratch)}
    tmp_a = replace(a, env=env)
    missing = a.packages["p-skill:git"].spec.split("#")[0] + "#v9.9.9"
    _run(tmp_a, "profile", "save", "remote", missing)
    refused = _run(tmp_a, "profile", "apply", "remote", ok=False)
    assert refused.returncode != 0
    assert sorted(p.name for p in scratch.glob("apm-personal-*")) == []


def test_a_fetched_root_skill_keeps_its_repository_name(lifecycle_world: World) -> None:
    """Thread 13: the deployed name is the repository's, never a staging index."""
    a, _b, _personal = _two_checkouts(lifecycle_world)
    slug = _publish_root_skill(a, "my-root", "ROOT")
    _run(a, "profile", "save", "root", f"{slug}#v1.0.0")
    _run(a, "profile", "apply", "root")
    assert (a.project / ".claude/skills/my-root/SKILL.md").read_bytes() == _skill("my-root", "ROOT")
    assert not list((a.project / ".claude/skills").glob("pkg-*"))


# -- regression traps for the second review round of #6358 ----------------------


def test_a_remote_package_cannot_reach_local_folders(lifecycle_world: World) -> None:
    """A fetched package declaring a local path dependency is refused before any write."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    outside = _package(personal, "outside", {"my-out": "OUT"})
    tree = a.root / "published-src" / "my-remote"
    (tree / ".apm" / "skills" / "my-rl").mkdir(parents=True)
    (tree / ".apm" / "skills" / "my-rl" / "SKILL.md").write_bytes(_skill("my-rl", "RL"))
    manifest = {"name": "my-remote", "version": "1.0.0", "dependencies": {"apm": [str(outside)]}}
    (tree / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    slug = f"{_org(a)}/my-remote"
    a.services.publish(slug, tree)
    _run(a, "profile", "save", "remote", f"{slug}#v1.0.0")
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "remote", ok=False)
    assert refused.returncode != 0
    assert "local path dependencies" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


def test_an_uninstalled_dev_dependency_is_not_a_current_install(lifecycle_world: World) -> None:
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    dev = _package(personal, "dev-tools", {"dev-lint": "DEV"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    manifest = yaml.safe_load((a.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["devDependencies"] = {"apm": [str(dev)]}
    (a.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "apm install" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


def test_two_refs_of_one_repository_conflict_across_subpackages(lifecycle_world: World) -> None:
    a, _b, _personal = _two_checkouts(lifecycle_world)
    tree = a.root / "published-src" / "my-mono"
    for name in ("my-alpha", "my-beta"):
        (tree / "skills" / name).mkdir(parents=True)
        (tree / "skills" / name / "SKILL.md").write_bytes(_skill(name, name.upper()))
    slug = f"{_org(a)}/my-mono"
    a.services.publish(slug, tree)
    _run(
        a,
        "profile",
        "save",
        "mono",
        f"{slug}/skills/my-alpha#v1.0.0",
        f"{slug}/skills/my-beta#main",
    )
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mono", ok=False)
    assert refused.returncode != 0
    assert "conflicting versions" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


def test_a_linked_authored_skill_folder_is_refused(lifecycle_world: World) -> None:
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    elsewhere = personal / "elsewhere" / "my-link"
    elsewhere.mkdir(parents=True)
    (elsewhere / "SKILL.md").write_bytes(_skill("my-link", "PRIVATE"))
    (pkg / ".apm" / "skills" / "my-link").symlink_to(elsewhere, target_is_directory=True)
    _run(a, "profile", "save", "mine-a", str(pkg))
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "my-link" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


def test_a_file_turned_folder_refuses_before_any_write(lifecycle_world: World) -> None:
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    skill = pkg / ".apm" / "skills" / "my-a"
    (skill / "refs").write_text("v1\n", encoding="ascii")
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    (skill / "refs").unlink()
    (skill / "refs").mkdir()
    (skill / "refs" / "notes.md").write_text("v2\n", encoding="ascii")
    (skill / "SKILL.md").write_bytes(_skill("my-a", "MINE-A2"))
    before, state = _tree(a.project), _personal_state(a, a.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "is not a folder" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == state


# -- regression traps for the final review round of #6358 -----------------------


def test_a_root_skill_bin_folder_is_never_deployed(lifecycle_world: World) -> None:
    """Under a deny policy a root skill's bin/ is not deployed, and apply names it."""
    a, _b, personal = _two_checkouts(lifecycle_world, policy="exec-deny-all")
    pkg = personal / "my-tool"
    (pkg / "bin").mkdir(parents=True)
    (pkg / "SKILL.md").write_bytes(_skill("my-tool", "TOOL"))
    tool = pkg / "bin" / "tool"
    tool.write_text("#!/bin/sh\necho hi\n", encoding="ascii")
    tool.chmod(0o755)
    _run(a, "profile", "save", "tool", str(pkg))
    applied = _run(a, "profile", "apply", "tool")
    assert "skill 'my-tool': bin/ not deployed" in applied.stdout
    deployed = a.project / ".claude/skills/my-tool"
    assert (deployed / "SKILL.md").is_file()
    assert not (deployed / "bin").exists()
    assert [p for p in deployed.rglob("*") if p.is_file() and p.stat().st_mode & 0o111] == []


def test_a_hidden_tag_character_refuses_before_any_write(lifecycle_world: World) -> None:
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    skill = pkg / ".apm" / "skills" / "my-a" / "SKILL.md"
    skill.write_bytes(skill.read_bytes() + ("hidden" + chr(0xE0061) + "\n").encode("utf-8"))
    _run(a, "profile", "save", "mine-a", str(pkg))
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "content scan" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


def test_a_linked_record_folder_never_touches_another_checkout(lifecycle_world: World) -> None:
    a, b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    for world in (a, b):
        _run(world, "profile", "save", "mine-a", str(pkg))
    _run(b, "profile", "apply", "mine-a")
    b_record = _git_dir(b, b.project) / "apm"
    record_b = _personal_state(b, b.project)
    (_git_dir(a, a.project) / "apm").symlink_to(b_record, target_is_directory=True)
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "A link sits on the personal record path" in refused.stdout + refused.stderr
    reset = _run(_offline(a), "profile", "reset", "mine-a", ok=False)
    assert reset.returncode != 0
    assert "A link sits on the personal record path" in reset.stdout + reset.stderr
    assert _personal_state(b, b.project) == record_b
    assert _tree(a.project) == before


@pytest.mark.parametrize(
    ("entry", "kind"),
    [
        (".gitignore", "file"),
        (".GITIGNORE", "file"),
        ("refs/.GitIgnore", "file"),
        (".gitattributes", "file"),
        ("refs/.GITATTRIBUTES", "file"),
        (".gitmodules", "file"),
        ("refs/.git", "dir"),
        ("refs/.GIT", "file"),
    ],
)
def test_a_skill_shipping_git_control_files_refuses_before_any_write(
    lifecycle_world: World, entry: str, kind: str
) -> None:
    """Git honors these in any case; a skill shipping one is refused, nothing written."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    target = pkg / ".apm" / "skills" / "my-a" / entry
    target.parent.mkdir(parents=True, exist_ok=True)
    if kind == "dir":
        target.mkdir()
        (target / "config").write_text("[core]\n", encoding="ascii")
    else:
        target.write_text("!SKILL.md\n", encoding="ascii")
    _run(a, "profile", "save", "mine-a", str(pkg))
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert f"ships {entry}; Git control files are refused" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


@pytest.mark.parametrize("kind", ["dir", "gitlink"])
def test_a_root_git_entry_is_skipped_and_named(lifecycle_world: World, kind: str) -> None:
    """A clone's own .git at the skill root is never read or deployed, and is named once."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = personal / "my-clone"
    pkg.mkdir(parents=True)
    (pkg / "SKILL.md").write_bytes(_skill("my-clone", "CLONE"))
    if kind == "dir":
        (pkg / ".git").mkdir()
        (pkg / ".git" / "config").write_text("[credential]\n", encoding="ascii")
    else:
        (pkg / ".Git").write_text("gitdir: /elsewhere/.git/worktrees/x\n", encoding="ascii")
    _run(a, "profile", "save", "clone", str(pkg))
    applied = _run(a, "profile", "apply", "clone")
    named = [
        line for line in applied.stdout.splitlines() if "at the skill root not deployed" in line
    ]
    assert len(named) == 1 and named[0].startswith("[i]")
    deployed = a.project / ".claude/skills/my-clone"
    assert sorted(p.name for p in deployed.iterdir()) == ["SKILL.md"]


def test_an_authored_skill_bin_folder_follows_the_executables_policy(
    lifecycle_world: World,
) -> None:
    """The package's executables decision applies to every skill folder it ships."""
    a, _b, personal = _two_checkouts(lifecycle_world, policy="exec-deny-all")
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    tool = pkg / ".apm" / "skills" / "my-a" / "bin" / "tool"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\necho hi\n", encoding="ascii")
    tool.chmod(0o755)
    _run(a, "profile", "save", "mine-a", str(pkg))
    applied = _run(a, "profile", "apply", "mine-a")
    assert "skill 'my-a': bin/ not deployed" in applied.stdout
    deployed = a.project / ".claude/skills/my-a"
    assert (deployed / "SKILL.md").is_file()
    assert not (deployed / "bin").exists()
    assert [p for p in deployed.rglob("*") if p.is_file() and p.stat().st_mode & 0o111] == []


# -- self threat sweep of #6358 ---------------------------------------------------


@pytest.mark.parametrize(
    "claim",
    [".claude/skills/my-a", ".claude/skills/my-a/", ".claude/skills/MY-A/SKILL.MD"],
)
def test_reset_keeps_files_the_team_claims_by_folder_or_case_variant(
    lifecycle_world: World, claim: str
) -> None:
    """A team claim on the folder, or in another letter case, keeps the personal copy."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    lock_path = a.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (dep,) = lock["dependencies"]
    dep["deployed_files"] = sorted({*(dep.get("deployed_files") or []), claim})
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    reset = _run(_offline(a), "profile", "reset", "mine-a")
    assert (a.project / ".claude/skills/my-a/SKILL.md").read_bytes() == _skill("my-a", "MINE-A")
    assert "also claimed by the team install" in reset.stdout


def test_a_source_credential_is_never_stored_or_listed(lifecycle_world: World) -> None:
    a, _b, _personal = _two_checkouts(lifecycle_world)
    slug = _publish_root_skill(a, "my-cred", "CRED")
    secret = "s3cr3t-token-6358"
    saved = _run(a, "profile", "save", "cred", f"https://alice:{secret}@github.com/{slug}#v1.0.0")
    applied = _run(a, "profile", "apply", "cred")
    listed = _run(_offline(a), "list", "--format", "json")
    stored = (a.apm_home / "profiles" / "cred.yml").read_bytes()
    record = b"".join(_personal_state(a, a.project).values())
    assert (a.project / ".claude/skills/my-cred/SKILL.md").is_file()
    for text in (saved.stdout, applied.stdout, listed.stdout):
        assert secret not in text
    assert secret.encode() not in stored and secret.encode() not in record


def test_a_fifo_in_a_skill_refuses_without_waiting(lifecycle_world: World) -> None:
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    (pkg / ".apm" / "skills" / "my-a" / "refs").mkdir()
    os.mkfifo(pkg / ".apm" / "skills" / "my-a" / "refs" / "pipe")
    _run(a, "profile", "save", "mine-a", str(pkg))
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "refs/pipe is not a regular file" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


def test_a_linked_git_marker_never_reaches_another_checkout(lifecycle_world: World) -> None:
    """A checkout whose .git is a link to B's Git directory cannot touch B's record."""
    a, b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(b, "profile", "save", "mine-a", str(pkg))
    _run(b, "profile", "apply", "mine-a")
    record_b = _personal_state(b, b.project)
    c_root = a.root / "checkout-c"
    shutil.copytree(a.project, c_root, ignore=shutil.ignore_patterns(".git"))
    (c_root / ".git").symlink_to(_git_dir(b, b.project), target_is_directory=True)
    c = replace(a, project=c_root)
    before = _tree(c_root)
    refused = _run(c, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "is a link; it is not followed" in refused.stdout + refused.stderr
    assert _personal_state(b, b.project) == record_b
    assert _tree(c_root) == before


_CT_WARNING = "org policy manifest.content_types allows only: instruction"


def _serve_content_types_policy(world: World, org: str, enforcement: str) -> None:
    tree = world.root / f"policy-src-{org}"
    tree.mkdir()
    document = {
        "name": "ct",
        "version": "1.0",
        "enforcement": enforcement,
        "manifest": {"content_types": {"allow": ["instruction"]}},
    }
    (tree / "apm-policy.yml").write_text(yaml.safe_dump(document), encoding="utf-8")
    world.services.publish(f"{org}/.github", tree, tag=None)
    _git(
        world,
        world.project,
        "remote",
        "set-url",
        "origin",
        f"https://github.com/{org}/consumer.git",
    )


def test_a_content_types_policy_refuses_personal_skills(lifecycle_world: World) -> None:
    """Every policy gate install applies also applies to apply: content_types blocks."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    _serve_content_types_policy(a, "ct-personal", "block")
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "manifest.content_types allows only: instruction" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


def test_a_warn_content_types_policy_warns_once_and_deploys(lifecycle_world: World) -> None:
    """Warn mode: one warning line, as install prints, and the skill deploys (#6500)."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    _serve_content_types_policy(a, "ct-personal-warn", "warn")
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    applied = _run(a, "profile", "apply", "mine-a")
    output = applied.stdout + applied.stderr
    warnings = [line for line in output.splitlines() if _CT_WARNING in line]
    assert len(warnings) == 1, output
    assert (a.project / ".claude/skills/my-a/SKILL.md").read_bytes() == _skill("my-a", "MINE-A")


def test_a_warn_content_types_policy_warns_once_in_a_dry_run(lifecycle_world: World) -> None:
    """A preview shows the warn-mode finding once, as install's dry run does, and writes nothing."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    _serve_content_types_policy(a, "ct-personal-warn-dry", "warn")
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    before = _tree(a.project)
    preview = _run(a, "profile", "apply", "mine-a", "--dry-run")
    output = preview.stdout + preview.stderr
    warnings = [line for line in output.splitlines() if _CT_WARNING in line]
    assert len(warnings) == 1, output
    listing = [
        line for line in output.splitlines() if "  .claude/skills/my-a  (skill my-a from" in line
    ]
    assert len(listing) == 1, output
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


def test_a_recorded_credential_from_an_earlier_build_is_never_listed(
    lifecycle_world: World,
) -> None:
    """A record written before save-time redaction still prints no userinfo (#6500)."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    record = _git_dir(a, a.project) / "apm" / "personal-skills.json"
    data = json.loads(record.read_text(encoding="utf-8"))
    secret, token = "s3cr3t-old-record-6500", "t0k3n-fragment-6500"
    seeded = f"https://alice:{secret}@github.com/acme/review#token={token}"
    data["profiles"]["mine-a"]["skills"]["my-a"]["source"] = seeded
    record.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    text = _run(_offline(a), "list").stdout
    listed = _run(_offline(a), "list", "--format", "json").stdout
    assert "personal:mine-a" in text
    assert secret not in text and secret not in listed
    assert "alice" not in text and "alice" not in listed
    # Display masks credential-shaped values too; storage keeps them as given.
    assert token not in text and token not in listed


def test_reset_honors_a_dot_slash_team_claim(lifecycle_world: World) -> None:
    """A team claim spelled ./<path> matches <path> (#6500)."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    lock_path = a.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (dep,) = lock["dependencies"]
    dep["deployed_files"] = sorted({*(dep.get("deployed_files") or []), "./.claude/skills/my-a"})
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    reset = _run(_offline(a), "profile", "reset", "mine-a")
    assert (a.project / ".claude/skills/my-a/SKILL.md").read_bytes() == _skill("my-a", "MINE-A")
    assert "also claimed by the team install" in reset.stdout


def test_reapply_refuses_a_dot_slash_team_claim(lifecycle_world: World) -> None:
    """Shadow detection matches claims the way reset does: ./ spelling included (#6500)."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    lock_path = a.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (dep,) = lock["dependencies"]
    dep["deployed_files"] = sorted({*(dep.get("deployed_files") or []), "./.claude/skills/my-a"})
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    team_bytes = (a.project / ".claude/skills/my-a/SKILL.md").read_bytes()
    (pkg / ".apm" / "skills" / "my-a" / "SKILL.md").write_bytes(_skill("my-a", "MINE-A2"))
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine-a", ok=False)
    assert refused.returncode != 0
    assert "would shadow a team skill" in refused.stdout + refused.stderr
    assert (a.project / ".claude/skills/my-a/SKILL.md").read_bytes() == team_bytes
    assert _tree(a.project) == before


def test_a_ci_run_of_apm_list_reads_no_personal_state(lifecycle_world: World) -> None:
    """CI never reads personal state: apm list under CI lists no personal copy."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    assert _personal_items(_offline(a)) == {"my-a": "personal:mine-a"}
    ci = replace(_offline(a), env={**_offline(a).env, "CI": "true"})
    listed = _run(ci, "list", "--format", "json")
    text = _run(ci, "list").stdout
    assert "personal:" not in listed.stdout and "personal:" not in text


def test_a_backslash_skill_file_refuses_at_planning(lifecycle_world: World) -> None:
    """A file name with a backslash is refused before any journal or copy; the record stays readable."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    good = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(good))
    _run(a, "profile", "apply", "mine-a")
    bad = _package(personal, "pb", {"my-b": "MINE-B"})
    (bad / ".apm" / "skills" / "my-b" / "notes\\extra.md").write_text("x\n", encoding="ascii")
    _run(a, "profile", "save", "mine-b", str(bad))
    before, state = _tree(a.project), _personal_state(a, a.project)
    refused = _run(a, "profile", "apply", "mine-b", ok=False)
    assert refused.returncode != 0
    assert "notes\\extra.md has a backslash in its name" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == state
    assert _personal_items(_offline(a)) == {"my-a": "personal:mine-a"}


def test_a_backslash_skill_folder_refuses_at_planning(lifecycle_world: World) -> None:
    """A folder name with a backslash is refused like a file name; the record stays readable."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    good = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(good))
    _run(a, "profile", "apply", "mine-a")
    bad = _package(personal, "pb", {"my-b": "MINE-B"})
    folder = bad / ".apm" / "skills" / "my-b" / "refs\\extra"
    folder.mkdir()
    (folder / "notes.md").write_text("x\n", encoding="ascii")
    _run(a, "profile", "save", "mine-b", str(bad))
    before, state = _tree(a.project), _personal_state(a, a.project)
    refused = _run(a, "profile", "apply", "mine-b", ok=False)
    assert refused.returncode != 0
    assert "refs\\extra has a backslash in its name" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == state
    assert _personal_items(_offline(a)) == {"my-a": "personal:mine-a"}


@pytest.mark.parametrize("skill_under", ["first", "second"])
def test_a_content_types_policy_judges_every_root_that_shares_a_label(
    lifecycle_world: World, skill_under: str
) -> None:
    """Two parents naming ../common resolve to two roots; each root meets the policy."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    _serve_content_types_policy(a, f"ct-personal-shared-{skill_under}", "block")
    first, second = personal / "first", personal / "second"
    skilled, plain = (first, second) if skill_under == "first" else (second, first)
    _package(skilled, "common", {"my-shared": "SKILL"})
    instructions = plain / "common" / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (plain / "common" / "apm.yml").write_text("name: common\nversion: 1.0.0\n", encoding="ascii")
    (instructions / "only.instructions.md").write_text(
        "---\napplyTo: '**'\n---\nx\n", encoding="ascii"
    )
    for parent in (first, second):
        manifest = {"name": f"p-{parent.name}", "version": "1.0.0"}
        manifest["dependencies"] = {"apm": ["../common"]}
        (parent / "pkg").mkdir()
        (parent / "pkg" / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    _run(a, "profile", "save", "shared", str(first / "pkg"), str(second / "pkg"))
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "shared", ok=False)
    assert refused.returncode != 0
    assert "ships skill" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


def test_a_pinned_constraint_policy_refuses_a_branch_selection(lifecycle_world: World) -> None:
    """require_pinned_constraint blocks a '#main' selection before any fetch or write."""
    a, _b, _personal = _two_checkouts(lifecycle_world)
    org = "pin-personal"
    tree = a.root / "policy-src-pin-personal"
    tree.mkdir()
    document = {
        "name": "pin",
        "version": "1.0",
        "enforcement": "block",
        "dependencies": {"require_pinned_constraint": True},
    }
    (tree / "apm-policy.yml").write_text(yaml.safe_dump(document), encoding="utf-8")
    a.services.publish(f"{org}/.github", tree, tag=None)
    _git(a, a.project, "remote", "set-url", "origin", f"https://github.com/{org}/consumer.git")
    slug = _publish_root_skill(a, "my-pinned", "PINNED")
    _run(a, "profile", "save", "branch", f"{slug}#main")
    before = _tree(a.project)
    fetches = len(a.services.egress_log())
    refused = _run(a, "profile", "apply", "branch", ok=False)
    assert refused.returncode != 0
    assert "dependency-pinned-constraint" in refused.stdout + refused.stderr
    assert not [r for r in a.services.egress_log()[fetches:] if "my-pinned" in r["path"]]
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}
    bare = a.services.publish(f"{slug}-sha", a.root / "published-src" / "my-pinned")
    sha = _git(a, bare, "rev-parse", "v1.0.0").strip()
    _run(a, "profile", "save", "sha", f"{slug}-sha#{sha}")
    applied = _run(a, "profile", "apply", "sha")
    assert applied.returncode == 0
    assert _personal_state(a, a.project) != {}


@pytest.mark.home_harnesses
def test_a_profile_and_a_home_harness_share_one_checkout(lifecycle_world: World) -> None:
    """A developer with ~/.codex applies a personal profile: both kinds of personal
    state live side by side in <git-dir>/apm/, both stay out of git (#6608, C2)."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")

    again = _run(a, "install")

    state = _personal_state(a, a.project)
    assert {"personal-skills.json", "harness-overlay.json"} <= set(state), sorted(state)
    receipt = json.loads(state["harness-overlay.json"])["receipt"]["files"]
    assert any(entry["harness"] == "codex" for entry in receipt.values()), receipt
    assert (a.project / ".claude/skills/my-a/SKILL.md").read_bytes() == _skill("my-a", "MINE-A")
    assert _personal_items(_offline(a)) == {"my-a": "personal:mine-a"}, again.stdout
    _assert_nothing_staged(a, a.project)


# -- child-manifest selections (#6490) -------------------------------------------

_TWO_TARGET_IGNORE = ".github/skills/my-*/\n.agents/skills/my-*/\n"


def _deployed_skill_dirs(checkout: Path) -> set[str]:
    """Every personal-named skill folder deployed in *checkout*, by POSIX path."""
    return {
        p.parent.relative_to(checkout).as_posix() for p in checkout.glob("*/skills/my-*/SKILL.md")
    }


def _selecting_parent(personal: Path) -> Path:
    """A personal package whose own apm.yml narrows two local children."""
    narrow = _package(personal, "narrow", {"my-keep": "KEEP", "my-drop": "DROP"})
    claude_only = _package(personal, "claude-only", {"my-claude": "CLAUDE"})
    return _package(
        personal,
        "pa",
        {"my-a": "MINE-A"},
        deps=[
            {"path": str(narrow), "skills": ["my-keep"]},
            {"path": str(claude_only), "targets": ["claude"]},
        ],
    )


def test_a_child_skills_list_narrows_a_personal_selection(lifecycle_world: World) -> None:
    """A child `skills:` list deploys only the named skill; the others never land."""
    a, _b, personal = _two_checkouts(
        lifecycle_world, targets=("claude", "copilot"), extra_ignore=_TWO_TARGET_IGNORE
    )
    pkg = _selecting_parent(personal)
    shared = _shared(a.project)
    _run(a, "profile", "save", "mine", str(pkg))
    _run(a, "profile", "apply", "mine")
    names = {path.rsplit("/", 1)[1] for path in _deployed_skill_dirs(a.project)}
    assert "my-keep" in names
    assert "my-drop" not in names
    assert _shared(a.project) == shared
    _assert_nothing_staged(a, a.project)


def test_a_child_targets_list_narrows_a_personal_selection(lifecycle_world: World) -> None:
    """A child `targets:` list deploys its skills only to the named target."""
    a, _b, personal = _two_checkouts(
        lifecycle_world, targets=("claude", "copilot"), extra_ignore=_TWO_TARGET_IGNORE
    )
    pkg = _selecting_parent(personal)
    _run(a, "profile", "save", "mine", str(pkg))
    _run(a, "profile", "apply", "mine")
    deployed = _deployed_skill_dirs(a.project)
    assert (a.project / ".claude" / "skills" / "my-claude" / "SKILL.md").is_file()
    assert {d for d in deployed if d.endswith("/my-claude")} == {".claude/skills/my-claude"}
    assert len({d for d in deployed if d.endswith("/my-a")}) > 1  # unnarrowed: every target


def test_personal_and_team_selection_agree_on_one_manifest(lifecycle_world: World) -> None:
    """Parity: checkout A applies the package personally, checkout B installs it for
    the team; both deploy the same skill folders, and A's team files stay identical."""
    a, b, personal = _two_checkouts(
        lifecycle_world, targets=("claude", "copilot"), extra_ignore=_TWO_TARGET_IGNORE
    )
    pkg = _selecting_parent(personal)
    team_before = {k: v for k, v in _tree(a.project).items() if "/my-" not in k}
    audit_before = _run(a, "audit", "--ci", ok=False)
    _run(a, "profile", "save", "mine", str(pkg))
    _run(a, "profile", "apply", "mine")
    audit_after = _run(a, "audit", "--ci", ok=False)
    assert (audit_after.returncode, audit_after.stdout) == (
        audit_before.returncode,
        audit_before.stdout,
    )
    manifest = yaml.safe_load((b.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"].append(str(pkg))
    (b.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    _run(b, "install")
    assert _deployed_skill_dirs(a.project) == _deployed_skill_dirs(b.project)
    assert {k: v for k, v in _tree(a.project).items() if "/my-" not in k} == team_before


def test_a_package_without_child_selections_is_unchanged(lifecycle_world: World) -> None:
    """Control: children declared without `skills:` or `targets:` deploy everything."""
    a, _b, personal = _two_checkouts(
        lifecycle_world, targets=("claude", "copilot"), extra_ignore=_TWO_TARGET_IGNORE
    )
    child = _package(personal, "child", {"my-c1": "C1", "my-c2": "C2"})
    pkg = _package(personal, "pa", {"my-a": "MINE-A"}, deps=[str(child)])
    _run(a, "profile", "save", "mine", str(pkg))
    _run(a, "profile", "apply", "mine")
    names = [path.rsplit("/", 1)[1] for path in _deployed_skill_dirs(a.project)]
    assert (a.project / ".claude" / "skills" / "my-c2" / "SKILL.md").is_file()
    assert sorted(set(names)) == ["my-a", "my-c1", "my-c2"]
    assert names.count("my-c1") == names.count("my-a") > 1


def test_a_child_skills_list_naming_no_skill_refuses_like_a_team_install(
    lifecycle_world: World,
) -> None:
    """A child `skills:` entry that matches nothing refuses before any write, as install does."""
    a, b, personal = _two_checkouts(lifecycle_world)
    child = _package(personal, "child", {"my-c1": "C1"})
    pkg = _package(
        personal, "pa", {"my-a": "MINE-A"}, deps=[{"path": str(child), "skills": ["my-typo"]}]
    )
    _run(a, "profile", "save", "mine", str(pkg))
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine", ok=False)
    assert refused.returncode != 0
    assert "matches no skill" in refused.stdout + refused.stderr
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}
    manifest = yaml.safe_load((b.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"].append(str(pkg))
    (b.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    team = _run(b, "install", ok=False)
    assert team.returncode != 0


def test_the_printed_remedy_for_an_unknown_profile_runs(lifecycle_world: World) -> None:
    """The printed remedy, its <source> slot filled with a real source, saves the profile,
    and the command that was refused then succeeds."""
    import re
    import shlex

    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    refused = _run(a, "profile", "apply", "never-saved", ok=False)
    assert refused.returncode != 0
    output = refused.stdout + refused.stderr
    printed = re.findall(r"'(apm [^']+)'", output)
    assert printed == ["apm profile save never-saved <source>..."], output
    command = printed[0].replace("<source>...", shlex.quote(str(pkg)))
    saved = _run(a, *shlex.split(command)[1:], ok=False)
    assert saved.returncode == 0, (command, saved.stdout, saved.stderr)
    applied = _run(a, "profile", "apply", "never-saved", ok=False)
    assert applied.returncode == 0, (applied.stdout, applied.stderr)
    assert (a.project / ".claude" / "skills" / "my-a" / "SKILL.md").is_file()


# -- T8: audit verdict and output never depend on personal state (#6490) ----------

_HIDDEN = ("hidden" + chr(0xE0061) + "\n").encode("utf-8")


def _audits(world: World) -> list[tuple[int, str, str]]:
    """``(rc, stdout, stderr)`` of plain ``apm audit`` and ``apm audit --ci``."""
    runs = (_run(world, "audit", ok=False), _run(world, "audit", "--ci", ok=False))
    return [(r.returncode, r.stdout, r.stderr) for r in runs]


def test_audit_output_is_identical_with_and_without_personal_state(
    lifecycle_world: World,
) -> None:
    """Plain and --ci audit: exit code, stdout and stderr byte-identical after an apply,
    even when a personal copy was edited afterwards to carry a hidden character."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    without = _audits(a)
    _run(a, "profile", "save", "mine", str(pkg))
    _run(a, "profile", "apply", "mine")
    copy = a.project / ".claude" / "skills" / "my-a" / "SKILL.md"
    copy.write_bytes(copy.read_bytes() + _HIDDEN)
    assert _audits(a) == without
    plain = _run(a, "audit", ok=False)
    assert (plain.returncode, plain.stdout, plain.stderr) == without[0]


def test_audit_still_scans_a_hand_authored_file_beside_a_personal_copy(
    lifecycle_world: World,
) -> None:
    """Only the exact recorded personal paths leave the scan: a file next to them stays."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine", str(pkg))
    _run(a, "profile", "apply", "mine")
    authored = a.project / ".claude" / "skills" / "my-hand" / "SKILL.md"
    authored.parent.mkdir()
    authored.write_bytes(_skill("my-hand", "HAND") + _HIDDEN)
    flagged = _run(a, "audit", ok=False)
    assert flagged.returncode != 0
    assert ".claude/skills/my-hand/SKILL.md" in flagged.stdout + flagged.stderr


def test_an_unreadable_personal_record_excludes_nothing_from_audit(
    lifecycle_world: World,
) -> None:
    """A record audit cannot read never hides a file: the edited personal copy is flagged."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    _run(a, "profile", "save", "mine", str(pkg))
    _run(a, "profile", "apply", "mine")
    copy = a.project / ".claude" / "skills" / "my-a" / "SKILL.md"
    copy.write_bytes(copy.read_bytes() + _HIDDEN)
    record = _git_dir(a, a.project) / "apm" / "personal-skills.json"
    record.write_text("{not json", encoding="ascii")
    flagged = _run(a, "audit", ok=False)
    output = flagged.stdout + flagged.stderr
    assert flagged.returncode == 1
    assert ".claude/skills/my-a/SKILL.md" in output  # the personal copy IS scanned
    assert "Traceback" not in output
    assert "personal" not in output.lower()  # the scanner says nothing about the record


def _deployed_bytes(checkout: Path) -> dict[str, bytes]:
    """Every personal-named deployed skill file, by POSIX path."""
    return {
        p.relative_to(checkout).as_posix(): p.read_bytes()
        for p in checkout.glob("*/skills/my-*/**/*")
        if p.is_file()
    }


def _apply_and_team_install(a: World, b: World, pkg: Path) -> None:
    _run(a, "profile", "save", "mine", str(pkg))
    _run(a, "profile", "apply", "mine")
    manifest = yaml.safe_load((b.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"].append(str(pkg))
    (b.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    _run(b, "install")


def test_a_path_selector_picks_the_same_bundle_member_as_a_team_install(
    lifecycle_world: World,
) -> None:
    """A walked bundle shipping two `my-review` skills: a path selector deploys the one it
    names, byte for byte the copy a team install of the same manifest deploys."""
    a, b, personal = _two_checkouts(lifecycle_world)
    bundle = personal / "bundle"
    for where, text in (("skills/my-review", "DEFAULT"), (".claude/skills/my-review", "PICKED")):
        (bundle / where).mkdir(parents=True)
        (bundle / where / "SKILL.md").write_bytes(_skill("my-review", text))
    pkg = _package(
        personal,
        "pa",
        {"my-a": "MINE-A"},
        deps=[{"path": str(bundle), "skills": [".claude/skills/my-review"]}],
    )
    _apply_and_team_install(a, b, pkg)
    review = ".claude/skills/my-review/SKILL.md"
    assert b"PICKED" in (a.project / review).read_bytes()
    assert b"PICKED" in _deployed_bytes(b.project)[review]
    assert _deployed_bytes(a.project) == _deployed_bytes(b.project)


def test_two_selected_members_sharing_a_name_refuse_like_a_team_install(
    lifecycle_world: World,
) -> None:
    """Selecting two bundle members that deploy under one name never drops one silently:
    personal apply refuses before any write, naming both paths, as a team install does."""
    a, b, personal = _two_checkouts(lifecycle_world)
    bundle = personal / "bundle"
    paths = ("skills/my-review", ".claude/skills/my-review")
    for where in paths:
        (bundle / where).mkdir(parents=True)
        (bundle / where / "SKILL.md").write_bytes(_skill("my-review", where))
    pkg = _package(
        personal, "pa", {"my-a": "MINE-A"}, deps=[{"path": str(bundle), "skills": list(paths)}]
    )
    _run(a, "profile", "save", "mine", str(pkg))
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine", ok=False)
    output = refused.stdout + refused.stderr
    assert refused.returncode != 0
    assert "more than one skill that deploys under one name" in output
    assert all(path in output for path in paths)
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}
    manifest = yaml.safe_load((b.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"].append(str(pkg))
    (b.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    team = _run(b, "install", ok=False)
    assert team.returncode != 0
    assert "installs under one name" in team.stdout + team.stderr


def test_a_native_child_selected_with_every_skill_applies_like_a_team_install(
    lifecycle_world: World,
) -> None:
    """A child that is one native skill (a root SKILL.md) with `skills: ["*"]` deploys."""
    a, b, personal = _two_checkouts(lifecycle_world)
    native = personal / "my-native"
    native.mkdir()
    (native / "SKILL.md").write_bytes(_skill("my-native", "NATIVE"))
    pkg = _package(
        personal, "pa", {"my-a": "MINE-A"}, deps=[{"path": str(native), "skills": ["*"]}]
    )
    _apply_and_team_install(a, b, pkg)
    assert (a.project / ".claude" / "skills" / "my-native" / "SKILL.md").is_file()
    assert _deployed_bytes(a.project) == _deployed_bytes(b.project)


@pytest.mark.parametrize(
    ("relative", "named"),
    [
        (".apm/agents/helper.agent.md", "agent"),
        (".apm/prompts/do.prompt.md", "prompt"),
        (".apm/instructions/style.instructions.md", "instruction"),
        (".apm/hooks/pre.json", "hook"),
        (None, "MCP server"),
    ],
    ids=["agent", "prompt", "instruction", "hook", "mcp"],
)
def test_a_non_skill_item_in_a_selection_refuses_before_any_write(
    lifecycle_world: World, relative: str | None, named: str
) -> None:
    """Personal profiles are skills only (1.0): another primitive or an MCP server refuses."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    if relative is None:
        manifest = yaml.safe_load((pkg / "apm.yml").read_text(encoding="utf-8"))
        manifest["dependencies"] = {"mcp": ["io.github.acme/helper"]}
        (pkg / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    else:
        (pkg / relative).parent.mkdir(parents=True)
        (pkg / relative).write_text("---\ndescription: x\n---\nx\n", encoding="ascii")
    _run(a, "profile", "save", "mine", str(pkg))
    before = _tree(a.project)
    refused = _run(a, "profile", "apply", "mine", ok=False)
    assert refused.returncode == 1
    lines = (refused.stdout + refused.stderr).splitlines()
    # One [x] line names the profile; its detail names the refused package.
    assert "[x] Refused to apply profile 'mine'; nothing was written:" in lines, lines
    assert f"  - {pkg}: ships {named}; personal profiles deploy skills only" in lines, lines
    assert _tree(a.project) == before and _personal_state(a, a.project) == {}


def test_reset_names_every_file_it_removes(lifecycle_world: World) -> None:
    """A mutating command names its writes (O6): each removed copy has its own output line."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A", "my-a2": "MINE-A2"})
    _run(a, "profile", "save", "mine", str(pkg))
    _run(a, "profile", "apply", "mine")
    before = _tree(a.project)
    reset = _run(_offline(a), "profile", "reset", "mine")
    removed = sorted(set(before) - set(_tree(a.project)))
    lines = [line.strip() for line in reset.stdout.splitlines()]
    assert removed == [".claude/skills/my-a/SKILL.md", ".claude/skills/my-a2/SKILL.md"]
    assert [line for line in lines if line in removed] == removed
    assert f"removed {len(removed)} file(s), kept 0." in reset.stdout


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows forbids control characters in file names"
)
@pytest.mark.parametrize("edited", [False, True], ids=["removed", "kept"])
def test_reset_prints_each_removed_path_on_one_printable_line(
    lifecycle_world: World, edited: bool
) -> None:
    """A package-controlled file name never forges an output line: a newline or an ANSI
    escape in a removed (or, once edited, kept) path prints escaped on its one line; a
    plain path prints verbatim."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    folder = pkg / ".apm" / "skills" / "my-a"
    hostile = ("a\n[x] forged.md", "b\x1b[31mred.md")
    for name in hostile:
        (folder / name).write_bytes(b"x\n")
    _run(a, "profile", "save", "mine", str(pkg))
    _run(a, "profile", "apply", "mine")
    for name in hostile if edited else ():
        (a.project / ".claude" / "skills" / "my-a" / name).write_bytes(b"my edit\n")
    reset = _run(_offline(a), "profile", "reset", "mine")
    lines = reset.stdout.splitlines()
    assert "  .claude/skills/my-a/SKILL.md" in lines  # control: plain path verbatim
    assert not any(line.lstrip().startswith("[x] forged") for line in lines)
    assert "\x1b[31m" not in reset.stdout + reset.stderr
    assert sum("Kept" in line for line in lines) == (2 if edited else 0)
    assert sum("forged" in line for line in lines) == 1
    assert sum("red.md" in line for line in lines) == 1


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows forbids control characters in file names"
)
def test_reapply_prints_a_kept_hostile_name_on_one_printable_line(lifecycle_world: World) -> None:
    """apply's kept notes escape package-controlled names: an edited copy whose name holds a
    newline or an ANSI escape, kept in a retired target, prints on one printable line."""
    a, _b, personal = _two_checkouts(
        lifecycle_world,
        targets=("claude", "copilot"),
        extra_ignore=".github/skills/my-*/\n.agents/skills/my-*/\n",
    )
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    hostile = ("a\n[x] forged.md", "b\x1b[31mred.md")
    for name in hostile:
        (pkg / ".apm" / "skills" / "my-a" / name).write_bytes(b"x\n")
    _run(a, "profile", "save", "mine-a", str(pkg))
    _run(a, "profile", "apply", "mine-a")
    retired = next(
        p.parent for p in a.project.glob("*/skills/my-a/SKILL.md") if p.parts[-4] != ".claude"
    )
    for name in hostile:
        (retired / name).write_bytes(b"my edit\n")
    manifest = yaml.safe_load((a.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    (a.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    _run(a, "install")
    again = _run(a, "profile", "apply", "mine-a")
    lines = again.stdout.splitlines()
    assert sum("Kept" in line for line in lines) == 2
    assert not any(line.lstrip().startswith("[x] forged") for line in lines)
    assert "\x1b[31m" not in again.stdout + again.stderr
    assert sum("forged" in line for line in lines) == 1


def test_reset_prints_a_non_ascii_removed_name_as_printable_ascii(lifecycle_world: World) -> None:
    """On every OS (Windows allows it): a non-ASCII package file name prints as printable
    ASCII on its one line, never raw."""
    a, _b, personal = _two_checkouts(lifecycle_world)
    pkg = _package(personal, "pa", {"my-a": "MINE-A"})
    (pkg / ".apm" / "skills" / "my-a" / "caf\u00e9-\u00fc.md").write_bytes(b"x\n")
    _run(a, "profile", "save", "mine", str(pkg))
    _run(a, "profile", "apply", "mine")
    reset = _run(_offline(a), "profile", "reset", "mine")
    lines = [line.strip() for line in reset.stdout.splitlines()]
    assert ".claude/skills/my-a/caf?-?.md" in lines
    assert ".claude/skills/my-a/SKILL.md" in lines  # control: plain path verbatim
    assert reset.stdout.isascii()
