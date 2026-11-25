"""RT2 v0.39 red team: hostile lifecycle cells (scratch only, never merged).

Each cell asserts the invariant a user relies on; a red cell is a finding.
The same module runs on the RC and on v0.38.1 to classify regressions.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import unicodedata
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, deployed_files, lock_bytes

pytestmark = [pytest.mark.integration, pytest.mark.requires_apm_binary]

_NFC = unicodedata.normalize("NFC", "caf\u00e9")
_NFD = unicodedata.normalize("NFD", "caf\u00e9")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _pkg(root: Path, name: str, deps: tuple[str, ...] = (), body: str = "", files: int = 1) -> None:
    manifest = f"name: {name}\nversion: 1.0.0\n"
    if deps:
        manifest += "dependencies:\n  apm:\n" + "".join(f"    - {d}\n" for d in deps)
    _write(root / "apm.yml", manifest)
    _write(
        root / f".apm/skills/{name}-skill/SKILL.md",
        f"---\nname: {name}-skill\ndescription: Skill of {name}\n---\n# {name}\n{body}\n",
    )
    for i in range(1, files):
        _write(root / f".apm/skills/{name}-skill/ref/r{i}.md", f"# {name} ref {i}\n" + "x" * 4000)


def _manifest(project: Path, deps: list[str]) -> None:
    dump_yaml(
        {"name": "proj", "version": "1.0.0", "targets": ["claude"], "dependencies": {"apm": deps}},
        project / "apm.yml",
    )


def _world(tmp_path: Path, apm_binary_path: Path) -> ReplayWorld:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    (world.project / ".claude").mkdir()
    return world


def _cmd(world: ReplayWorld) -> tuple[str, ...]:
    return world.runner._command


def _skill(project: Path, name: str) -> Path:
    return project / f".claude/skills/{name}-skill/SKILL.md"


def _record(cell: str, **facts) -> None:
    print("RT2 " + json.dumps({"cell": cell, **facts}, sort_keys=True, default=str))


def _out(result) -> str:
    return " ".join((result.stdout + result.stderr).split())[-1500:]


def _tree(root: Path, *, skip=("apm_modules", ".git")) -> dict[str, bytes]:
    files = {}
    for path in root.rglob("*"):
        rel = path.relative_to(root).as_posix()
        if any(rel == s or rel.startswith(s + "/") for s in skip):
            continue
        if path.is_file() and not path.is_symlink():
            files[rel] = path.read_bytes()
    return files


def _rows(project: Path) -> list:
    path = project / "apm.lock.yaml"
    if not path.exists():
        return []
    return [r.get("name") for r in (load_yaml(path) or {}).get("dependencies") or []]


def _distinct_dirs(tmp_path: Path, a: str, b: str) -> bool:
    probe = tmp_path / "probe"
    (probe / a).mkdir(parents=True)
    return not (probe / b).exists()


# -- C1/C2: two distinct directories whose names fold (Linux keeps both) -------


@pytest.mark.parametrize(
    ("first", "second", "op"),
    [
        ("Pkg", "pkg", "uninstall"),
        ("Pkg", "pkg", "prune"),
        (_NFC, _NFD, "uninstall"),
        (_NFC, _NFD, "prune"),
    ],
    ids=["case-uninstall", "case-prune", "nfc-nfd-uninstall", "nfc-nfd-prune"],
)
def test_removing_one_of_two_folding_directories_keeps_the_other(
    tmp_path: Path, apm_binary_path: Path, first: str, second: str, op: str
) -> None:
    if not _distinct_dirs(tmp_path, first, second):
        pytest.skip("this filesystem folds the two names into one directory")
    world = _world(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _pkg(vendor / first, "upper")
    _pkg(vendor / second, "lower")
    _manifest(world.project, [f"./vendor/{first}", f"./vendor/{second}"])
    install = world.apm("install", expect=None)
    _record(
        "fold-install",
        first=first,
        op=op,
        rc=install.returncode,
        rows=_rows(world.project),
        upper=_skill(world.project, "upper").exists(),
        lower=_skill(world.project, "lower").exists(),
        out=_out(install),
    )
    assert install.returncode == 0, _out(install)
    assert _skill(world.project, "upper").is_file() and _skill(world.project, "lower").is_file()
    if op == "uninstall":
        result = world.apm("uninstall", f"./vendor/{first}", expect=None)
    else:
        _manifest(world.project, [f"./vendor/{second}"])
        result = world.apm("prune", expect=None)
    rows = _rows(world.project)
    _record(
        f"fold-{op}",
        first=first,
        rc=result.returncode,
        rows=rows,
        upper=_skill(world.project, "upper").exists(),
        lower=_skill(world.project, "lower").exists(),
        sources=sorted(p.name for p in vendor.iterdir()),
        out=_out(result),
    )
    assert result.returncode == 0, _out(result)
    assert _skill(world.project, "lower").is_file(), "the other directory's files were removed"
    assert "lower" in rows, f"the other directory's lock row was removed: {rows}"
    assert not _skill(world.project, "upper").exists(), "the removed package's files stayed"
    assert (vendor / first / "apm.yml").is_file() and (vendor / second / "apm.yml").is_file()
    world.apm("install", "--frozen")


# -- C3: a symlinked dependency directory retargeted to new content ------------


def test_retargeted_symlink_dependency_redeploys_and_uninstall_keeps_sources(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _pkg(vendor / "real1", "s", body="VERSION-ONE")
    _pkg(vendor / "real2", "s", body="VERSION-TWO")
    os.symlink("real1", vendor / "link", target_is_directory=True)
    _manifest(world.project, ["./vendor/link"])
    first = world.apm("install", expect=None)
    _record("symlink-first", rc=first.returncode, out=_out(first))
    (vendor / "link").unlink()
    os.symlink("real2", vendor / "link", target_is_directory=True)
    second = world.apm("install", expect=None)
    skill = _skill(world.project, "s")
    _record(
        "symlink-retarget",
        rc=second.returncode,
        content=skill.read_text(encoding="utf-8") if skill.exists() else None,
        out=_out(second),
    )
    if first.returncode == 0:
        assert second.returncode == 0, _out(second)
        assert "VERSION-TWO" in skill.read_text(encoding="utf-8"), "stale content after retarget"
    gone = world.apm("uninstall", "./vendor/link", expect=None)
    _record("symlink-uninstall", rc=gone.returncode, out=_out(gone))
    for real in ("real1", "real2"):
        assert (vendor / real / ".apm/skills/s-skill/SKILL.md").is_file(), f"{real} source deleted"


# -- C4/C5: diamond and stacked local graphs ---------------------------------


def test_diamond_local_dependency_survives_until_its_last_parent_goes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _pkg(vendor / "c", "c")
    _pkg(vendor / "a", "a", ("../c",))
    _pkg(vendor / "b", "b", ("../c",))
    _manifest(world.project, ["./vendor/a", "./vendor/b"])
    world.apm("install")
    first = world.apm("uninstall", "./vendor/a", expect=None)
    _record(
        "diamond-first",
        rc=first.returncode,
        c=_skill(world.project, "c").exists(),
        rows=_rows(world.project),
        out=_out(first),
    )
    assert first.returncode == 0, _out(first)
    assert _skill(world.project, "c").is_file(), "shared dependency removed while b still needs it"
    world.apm("install", "--frozen")
    second = world.apm("uninstall", "./vendor/b", expect=None)
    _record(
        "diamond-second",
        rc=second.returncode,
        c=_skill(world.project, "c").exists(),
        rows=_rows(world.project),
        out=_out(second),
    )
    assert second.returncode == 0, _out(second)
    assert not _skill(world.project, "c").exists(), "orphaned shared dependency left deployed"
    assert deployed_files(world.project) == set(), deployed_files(world.project)


def test_stacked_local_chain_uninstalls_completely(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _pkg(vendor / "deep/c", "c")
    _pkg(vendor / "mid/b", "b", ("../../deep/c",))
    _pkg(vendor / "a", "a", ("../mid/b",))
    _manifest(world.project, ["./vendor/a"])
    first = world.apm("install", expect=None)
    _record(
        "stacked-install",
        rc=first.returncode,
        skills=[n for n in "abc" if _skill(world.project, n).exists()],
        out=_out(first),
    )
    assert first.returncode == 0, _out(first)
    assert all(_skill(world.project, n).is_file() for n in "abc")
    result = world.apm("uninstall", "./vendor/a", expect=None)
    left = {n for n in "abc" if _skill(world.project, n).exists()}
    _record("stacked-uninstall", rc=result.returncode, left=sorted(left), out=_out(result))
    assert result.returncode == 0, _out(result)
    assert left == set(), f"stacked deps left deployed: {left}"
    assert all((vendor / p / "apm.yml").is_file() for p in ("a", "mid/b", "deep/c"))


# -- C6: symlinked project root -------------------------------------------------


def test_install_through_a_symlinked_project_path_then_uninstall_by_real_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a")
    _manifest(world.project, [])
    alias = world.project.parent / "proj-alias"
    os.symlink(world.project, alias, target_is_directory=True)
    add = world.apm("install", "./vendor/a", cwd=alias, expect=None)
    deps = (load_yaml(world.project / "apm.yml") or {}).get("dependencies", {}).get("apm")
    _record("symlink-root-install", rc=add.returncode, deps=deps, out=_out(add))
    assert add.returncode == 0, _out(add)
    assert deps == ["./vendor/a"], deps
    gone = world.apm("uninstall", "./vendor/a", expect=None)
    _record("symlink-root-uninstall", rc=gone.returncode, rows=_rows(world.project), out=_out(gone))
    assert gone.returncode == 0, _out(gone)
    assert not _skill(world.project, "a").exists()
    assert deployed_files(world.project) == set()


# -- C7-C10: subdirectory invocation (#4576) -----------------------------------


def test_subdirectory_install_with_a_relative_path_lands_at_the_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a")
    _manifest(world.project, [])
    sub = world.project / "docs/guide"
    sub.mkdir(parents=True)
    result = world.apm("install", "../../vendor/a", cwd=sub, expect=None)
    deps = (load_yaml(world.project / "apm.yml") or {}).get("dependencies", {}).get("apm")
    stray = sorted(p.relative_to(sub).as_posix() for p in sub.rglob("*"))
    _record("subdir-relative", rc=result.returncode, deps=deps, stray=stray, out=_out(result))
    assert stray == [], f"files written in the invoking subdirectory: {stray}"
    if result.returncode == 0:
        assert deps == ["./vendor/a"], deps
        assert _skill(world.project, "a").is_file()


@pytest.mark.parametrize("op", ["uninstall", "prune", "update", "compile", "audit"])
def test_other_commands_from_a_subdirectory_never_write_there(
    tmp_path: Path, apm_binary_path: Path, op: str
) -> None:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a")
    _manifest(world.project, ["./vendor/a"])
    world.apm("install")
    before = _tree(world.project)
    sub = world.project / "src"
    sub.mkdir()
    args = {
        "uninstall": ("uninstall", "../vendor/a"),
        "prune": ("prune",),
        "update": ("update", "-y"),
        "compile": ("compile",),
        "audit": ("audit",),
    }[op]
    result = world.apm(*args, cwd=sub, expect=None)
    stray = sorted(p.relative_to(sub).as_posix() for p in sub.rglob("*"))
    after = _tree(world.project)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    _record(f"subdir-{op}", rc=result.returncode, stray=stray, changed=changed, out=_out(result))
    assert stray == [], f"apm {op} from a subdirectory wrote there: {stray}"


def test_subdirectory_with_a_stray_lock_under_ci(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a")
    _pkg(world.project / "vendor/b", "b")
    _manifest(world.project, ["./vendor/a"])
    world.apm("install")
    root_lock = lock_bytes(world.project)
    sub = world.project / "tools"
    sub.mkdir()
    stray = root_lock.replace(b"./vendor/a", b"./vendor/b")
    (sub / "apm.lock.yaml").write_bytes(stray)
    env = dict(world.env, CI="true")
    result = world.runner.run(("install",), cwd=sub, env=env)
    _record(
        "subdir-stray-lock-ci",
        rc=result.returncode,
        root_lock_same=lock_bytes(world.project) == root_lock,
        stray_same=(sub / "apm.lock.yaml").read_bytes() == stray,
        b_deployed=_skill(world.project, "b").exists(),
        sub_files=sorted(p.name for p in sub.iterdir()),
        out=_out(result),
    )
    assert (sub / "apm.lock.yaml").read_bytes() == stray, "the stray lock was rewritten"
    assert not _skill(world.project, "b").exists(), "the stray lock's package was deployed"
    assert sorted(p.name for p in sub.iterdir()) == ["apm.lock.yaml"]
    if result.returncode == 0:
        assert lock_bytes(world.project) == root_lock, "root lock changed by a converged install"


def test_subdirectory_install_never_adopts_the_home_manifest(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A stray ~/apm.yml must not turn a new folder under HOME into the HOME project."""
    world = _world(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    _pkg(home / "src/pkgs/a", "a")
    _manifest(home, [])
    (home / ".claude").mkdir(exist_ok=True)
    home_before = (home / "apm.yml").read_bytes()
    newproj = home / "work/newproj"
    newproj.mkdir(parents=True)
    (newproj / ".claude").mkdir()
    result = world.apm("install", "../../src/pkgs/a", cwd=newproj, expect=None)
    _record(
        "home-ancestor",
        rc=result.returncode,
        home_manifest_changed=(home / "apm.yml").read_bytes() != home_before,
        home_skill=_skill(home, "a").exists(),
        newproj_manifest=(newproj / "apm.yml").exists(),
        newproj_skill=_skill(newproj, "a").exists(),
        out=_out(result),
    )
    assert (home / "apm.yml").read_bytes() == home_before, "install edited ~/apm.yml"
    assert not _skill(home, "a").exists(), "a project-scope install deployed into ~/.claude"


# -- C11/C12: interrupted commands, then recovery ------------------------------


def _many(world: ReplayWorld, count: int = 6) -> list[str]:
    deps = []
    for i in range(count):
        _pkg(world.project / f"vendor/p{i}", f"p{i}", files=40)
        deps.append(f"./vendor/p{i}")
    _manifest(world.project, deps)
    return deps


def _interrupt(world: ReplayWorld, args: tuple[str, ...], delay: float, sig: int) -> int:
    proc = subprocess.Popen(
        (*_cmd(world), *args),
        cwd=world.project,
        env=world.env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    time.sleep(delay)
    if proc.poll() is None:
        os.killpg(proc.pid, sig)
    try:
        return proc.wait(timeout=60)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        return -999


def _converged(world: ReplayWorld, label: str) -> None:
    again = world.apm("install", expect=None)
    leftovers = sorted(
        p.relative_to(world.project).as_posix()
        for p in world.project.rglob("*")
        if any(t in p.name for t in (".tmp", ".partial", ".staging", ".apm-stage"))
        and "apm_modules" not in p.parts
    )
    frozen = world.apm("install", "--frozen", expect=None)
    audit = world.apm("audit", "--ci", "--no-policy", expect=None)
    skills = sorted(p.parent.name for p in (world.project / ".claude/skills").glob("*/SKILL.md"))
    _record(
        label,
        rerun=again.returncode,
        frozen=frozen.returncode,
        audit=audit.returncode,
        leftovers=leftovers,
        skills=skills,
        out=_out(again) + " | " + _out(audit),
    )
    assert again.returncode == 0, _out(again)
    assert frozen.returncode == 0, _out(frozen)
    assert audit.returncode == 0, _out(audit)
    assert leftovers == [], leftovers


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM], ids=["SIGINT", "SIGTERM"])
@pytest.mark.parametrize("delay", [0.4, 0.8, 1.2, 1.8, 2.6, 3.5])
def test_interrupted_install_recovers_on_the_next_install(
    tmp_path: Path, apm_binary_path: Path, sig: int, delay: float
) -> None:
    world = _world(tmp_path, apm_binary_path)
    _many(world)
    rc = _interrupt(world, ("install",), delay, sig)
    _record("interrupt-install", sig=int(sig), delay=delay, rc=rc)
    _converged(world, f"interrupt-install-{int(sig)}-{delay}")


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM], ids=["SIGINT", "SIGTERM"])
@pytest.mark.parametrize("delay", [0.4, 0.9, 1.6])
def test_interrupted_uninstall_converges(
    tmp_path: Path, apm_binary_path: Path, sig: int, delay: float
) -> None:
    world = _world(tmp_path, apm_binary_path)
    deps = _many(world)
    world.apm("install")
    rc = _interrupt(world, ("uninstall", deps[0], deps[1]), delay, sig)
    manifest = (load_yaml(world.project / "apm.yml") or {}).get("dependencies", {}).get("apm")
    _record("interrupt-uninstall", sig=int(sig), delay=delay, rc=rc, manifest=manifest)
    _converged(world, f"interrupt-uninstall-{int(sig)}-{delay}")
    kept = sorted(p.parent.name for p in (world.project / ".claude/skills").glob("*/SKILL.md"))
    expected = sorted(f"{Path(d).name}-skill" for d in manifest)
    assert kept == expected, f"deployed {kept} but manifest declares {expected}"


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM], ids=["SIGINT", "SIGTERM"])
def test_interrupted_pre_install_script_is_reaped_and_install_recovers(
    tmp_path: Path, apm_binary_path: Path, sig: int
) -> None:
    world = _world(tmp_path, apm_binary_path)
    _many(world, 2)
    manifest = load_yaml(world.project / "apm.yml")
    manifest["lifecycle"] = {
        "pre-install": [
            {
                "type": "command",
                "bash": "echo started > started.txt; sleep 6; echo done > finished.txt",
                "timeoutSec": 60,
            }
        ]
    }
    dump_yaml(manifest, world.project / "apm.yml")
    trust = world.apm("lifecycle", "trust", expect=None)
    if trust.returncode != 0:
        pytest.skip("no lifecycle trust on this tree: " + _out(trust))
    proc = subprocess.Popen(
        (*_cmd(world), "install"),
        cwd=world.project,
        env=world.env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.monotonic() + 120
    while not (world.project / "started.txt").exists():
        if proc.poll() is not None or time.monotonic() > deadline:
            pytest.skip("pre-install script did not start")
        time.sleep(0.02)
    os.killpg(proc.pid, sig)
    proc.wait(timeout=60)
    time.sleep(8)
    finished = (world.project / "finished.txt").exists()
    _record("interrupt-pre-install", sig=int(sig), rc=proc.returncode, finished=finished)
    assert not finished, "the pre-install script outlived the interrupted install"
    (world.project / "started.txt").unlink()
    _converged(world, f"interrupt-pre-install-{int(sig)}")


# -- round 2 ---------------------------------------------------------------------


def test_bare_install_in_a_new_folder_under_home(tmp_path: Path, apm_binary_path: Path) -> None:
    """`apm install` with no args in a fresh folder under HOME that holds ~/apm.yml."""
    world = _world(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    _pkg(home / "src/pkgs/a", "a")
    _manifest(home, ["./src/pkgs/a"])
    (home / ".claude").mkdir(exist_ok=True)
    newproj = home / "work/fresh"
    newproj.mkdir(parents=True)
    result = world.apm("install", cwd=newproj, expect=None)
    _record(
        "home-bare-install",
        rc=result.returncode,
        home_skill=_skill(home, "a").exists(),
        home_lock=(home / "apm.lock.yaml").exists(),
        newproj=sorted(p.name for p in newproj.iterdir()),
        out=_out(result),
    )
    assert not _skill(home, "a").exists(), "bare install in a new folder deployed into ~/.claude"
    assert not (home / "apm.lock.yaml").exists(), "bare install in a new folder wrote ~/apm.lock.yaml"


def test_home_project_install_collides_with_user_scope(tmp_path: Path, apm_binary_path: Path) -> None:
    """A project-scope install adopted at HOME writes the same files user scope owns."""
    world = _world(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    _pkg(home / "src/pkgs/a", "a", body="USER")
    user = world.apm("install", "-g", str(home / "src/pkgs/a"), cwd=home / "src", expect=None)
    _manifest(home, [])
    newproj = home / "work/p"
    newproj.mkdir(parents=True)
    proj = world.apm("install", "../../src/pkgs/a", cwd=newproj, expect=None)
    _record(
        "home-vs-user-scope",
        user_rc=user.returncode,
        proj_rc=proj.returncode,
        user_lock=sorted(p.as_posix() for p in (home / ".apm").glob("*.lock*")),
        home_lock=(home / "apm.lock.yaml").exists(),
        out=_out(user) + " | " + _out(proj),
    )
    assert not (home / "apm.lock.yaml").exists(), "project lock written at HOME"


def _timed_install(world: ReplayWorld) -> float:
    start = time.monotonic()
    world.apm("install")
    return time.monotonic() - start


def _reset(world: ReplayWorld) -> None:
    import shutil

    for name in ("apm.lock.yaml",):
        (world.project / name).unlink(missing_ok=True)
    for name in ("apm_modules", ".claude"):
        shutil.rmtree(world.project / name, ignore_errors=True)
    (world.project / ".claude").mkdir()


@pytest.mark.parametrize(
    "sig", [signal.SIGINT, signal.SIGTERM, signal.SIGKILL], ids=["SIGINT", "SIGTERM", "SIGKILL"]
)
@pytest.mark.parametrize("fraction", [0.15, 0.35, 0.55, 0.75, 0.9])
def test_install_killed_at_a_fraction_of_its_runtime_recovers(
    tmp_path: Path, apm_binary_path: Path, sig: int, fraction: float
) -> None:
    world = _world(tmp_path, apm_binary_path)
    _many(world, 8)
    duration = _timed_install(world)
    _reset(world)
    rc = _interrupt(world, ("install",), duration * fraction, sig)
    _record("kill-install", sig=int(sig), fraction=fraction, duration=round(duration, 2), rc=rc)
    _converged(world, f"kill-install-{int(sig)}-{fraction}")


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGKILL], ids=["SIGTERM", "SIGKILL"])
@pytest.mark.parametrize("fraction", [0.3, 0.6, 0.9])
def test_update_killed_midway_after_sources_change_recovers(
    tmp_path: Path, apm_binary_path: Path, sig: int, fraction: float
) -> None:
    world = _world(tmp_path, apm_binary_path)
    deps = _many(world, 6)
    world.apm("install")
    for dep in deps:
        skill = world.project / dep / f".apm/skills/{Path(dep).name}-skill/SKILL.md"
        skill.write_text(skill.read_text(encoding="utf-8") + "\nCHANGED\n", encoding="utf-8")
    start = time.monotonic()
    probe = world.apm("update", "-y", "--dry-run", expect=None)
    duration = max(time.monotonic() - start, 1.0)
    rc = _interrupt(world, ("update", "-y"), duration * fraction, sig)
    _record("kill-update", sig=int(sig), fraction=fraction, rc=rc, probe=probe.returncode)
    _converged(world, f"kill-update-{int(sig)}-{fraction}")
    stale = [
        Path(d).name
        for d in deps
        if "CHANGED" not in _skill(world.project, Path(d).name).read_text(encoding="utf-8")
    ]
    assert stale == [], f"converged install left stale content for {stale}"


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGKILL], ids=["SIGTERM", "SIGKILL"])
@pytest.mark.parametrize("fraction", [0.3, 0.6])
def test_prune_killed_midway_converges(
    tmp_path: Path, apm_binary_path: Path, sig: int, fraction: float
) -> None:
    world = _world(tmp_path, apm_binary_path)
    deps = _many(world, 6)
    world.apm("install")
    _manifest(world.project, deps[:2])
    start = time.monotonic()
    world.apm("prune", "--dry-run", expect=None)
    duration = max(time.monotonic() - start, 1.0)
    rc = _interrupt(world, ("prune",), duration * fraction, sig)
    _record("kill-prune", sig=int(sig), fraction=fraction, rc=rc)
    again = world.apm("prune", expect=None)
    _converged(world, f"kill-prune-{int(sig)}-{fraction}")
    kept = sorted(p.parent.name for p in (world.project / ".claude/skills").glob("*/SKILL.md"))
    assert again.returncode == 0, _out(again)
    assert kept == ["p0-skill", "p1-skill"], kept


# -- round 3 ---------------------------------------------------------------------


def _same_skill_pkg(root: Path, name: str, body: str) -> None:
    _write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    _write(
        root / ".apm/skills/shared-skill/SKILL.md",
        f"---\nname: shared-skill\ndescription: from {name}\n---\n# {body}\n",
    )


def test_two_packages_shipping_the_same_skill_name(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path)
    _same_skill_pkg(world.project / "vendor/x", "x", "FROM-X")
    _same_skill_pkg(world.project / "vendor/y", "y", "FROM-Y")
    _manifest(world.project, ["./vendor/x", "./vendor/y"])
    install = world.apm("install", expect=None)
    skill = world.project / ".claude/skills/shared-skill/SKILL.md"
    content = skill.read_text(encoding="utf-8") if skill.exists() else None
    _record("collision-install", rc=install.returncode, content=content, out=_out(install))
    if install.returncode != 0:
        return
    gone = world.apm("uninstall", "./vendor/x", expect=None)
    after = skill.read_text(encoding="utf-8") if skill.exists() else None
    _record("collision-uninstall", rc=gone.returncode, content=after, rows=_rows(world.project), out=_out(gone))
    assert gone.returncode == 0, _out(gone)
    assert after is not None and "FROM-Y" in after, f"y's skill lost after uninstalling x: {after!r}"
    world.apm("install", "--frozen")


def test_local_dependency_cycle_terminates(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a", ("../b",))
    _pkg(world.project / "vendor/b", "b", ("../a",))
    _manifest(world.project, ["./vendor/a"])
    start = time.monotonic()
    result = world.apm("install", expect=None)
    _record("cycle", rc=result.returncode, seconds=round(time.monotonic() - start, 1), rows=_rows(world.project), out=_out(result))
    assert time.monotonic() - start < 120


@pytest.mark.parametrize(
    "spellings",
    [("./vendor/a", "./vendor/a/"), ("./vendor/a", "./vendor/./a"), ("./vendor/a", "vendor/../vendor/a")],
    ids=["trailing-slash", "dot", "dotdot"],
)
def test_one_directory_spelled_two_ways_is_one_package(
    tmp_path: Path, apm_binary_path: Path, spellings: tuple[str, str]
) -> None:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a")
    _manifest(world.project, list(spellings))
    install = world.apm("install", expect=None)
    rows = _rows(world.project)
    _record("spellings-install", spellings=spellings, rc=install.returncode, rows=rows, out=_out(install))
    if install.returncode != 0:
        return
    assert rows.count("a") <= 1, f"one directory got {rows.count('a')} lock rows: {rows}"
    gone = world.apm("uninstall", spellings[1], expect=None)
    manifest = (load_yaml(world.project / "apm.yml") or {}).get("dependencies", {}).get("apm")
    _record("spellings-uninstall", rc=gone.returncode, manifest=manifest, rows=_rows(world.project),
            skill=_skill(world.project, "a").exists(), out=_out(gone))
    assert gone.returncode == 0, _out(gone)
    frozen = world.apm("install", "--frozen", expect=None)
    _record("spellings-frozen", rc=frozen.returncode, out=_out(frozen))
    assert frozen.returncode == 0, _out(frozen)


def test_subdirectory_dry_run_writes_nothing_anywhere(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a")
    _manifest(world.project, [])
    sub = world.project / "src"
    sub.mkdir()
    before = _tree(world.project)
    result = world.apm("install", "../vendor/a", "--dry-run", cwd=sub, expect=None)
    after = _tree(world.project)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    _record("subdir-dry-run", rc=result.returncode, changed=changed, out=_out(result))
    assert changed == [], f"--dry-run from a subdirectory wrote {changed}"


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGKILL], ids=["SIGTERM", "SIGKILL"])
@pytest.mark.parametrize("fraction", [0.2, 0.5, 0.8])
def test_killed_install_of_a_new_package_leaves_manifest_and_lock_consistent(
    tmp_path: Path, apm_binary_path: Path, sig: int, fraction: float
) -> None:
    world = _world(tmp_path, apm_binary_path)
    deps = _many(world, 4)
    _pkg(world.project / "vendor/new", "new", files=60)
    world.apm("install")
    manifest_before = (world.project / "apm.yml").read_bytes()
    start = time.monotonic()
    world.apm("install", "./vendor/new", "--dry-run", expect=None)
    duration = max(time.monotonic() - start, 1.0) * 1.5
    rc = _interrupt(world, ("install", "./vendor/new"), duration * fraction, sig)
    declared = (load_yaml(world.project / "apm.yml") or {}).get("dependencies", {}).get("apm")
    rows = _rows(world.project)
    frozen = world.apm("install", "--frozen", expect=None)
    _record("kill-add", sig=int(sig), fraction=fraction, rc=rc, declared=declared, rows=rows,
            manifest_same=(world.project / "apm.yml").read_bytes() == manifest_before,
            frozen=frozen.returncode, out=_out(frozen))
    if "./vendor/new" in (declared or []) and "new" not in rows:
        pytest.fail(f"apm.yml declares ./vendor/new but the lock has no row (rc={rc}): frozen={frozen.returncode}")
    _converged(world, f"kill-add-{int(sig)}-{fraction}")
    assert len(deps) == 4


def test_two_concurrent_installs_leave_one_consistent_state(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path)
    _many(world, 6)
    procs = [
        subprocess.Popen((*_cmd(world), "install"), cwd=world.project, env=world.env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(2)
    ]
    outs = [p.communicate(timeout=240)[0] for p in procs]
    _record("concurrent", rcs=[p.returncode for p in procs], outs=[" ".join(o.split())[-400:] for o in outs])
    _converged(world, "concurrent-converged")


def test_uninstall_after_the_source_directory_was_deleted(tmp_path: Path, apm_binary_path: Path) -> None:
    import shutil

    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a")
    _pkg(world.project / "vendor/b", "b")
    _manifest(world.project, ["./vendor/a", "./vendor/b"])
    world.apm("install")
    shutil.rmtree(world.project / "vendor/a")
    gone = world.apm("uninstall", "./vendor/a", expect=None)
    _record("deleted-source-uninstall", rc=gone.returncode, a=_skill(world.project, "a").exists(),
            b=_skill(world.project, "b").exists(), rows=_rows(world.project), out=_out(gone))
    assert gone.returncode == 0, _out(gone)
    assert not _skill(world.project, "a").exists(), "deployed files of a deleted source were kept"
    assert _skill(world.project, "b").exists()
    world.apm("install", "--frozen")


def test_install_after_the_source_directory_was_deleted_keeps_state(tmp_path: Path, apm_binary_path: Path) -> None:
    import shutil

    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a")
    _pkg(world.project / "vendor/b", "b")
    _manifest(world.project, ["./vendor/a", "./vendor/b"])
    world.apm("install")
    lock = lock_bytes(world.project)
    shutil.rmtree(world.project / "vendor/a")
    result = world.apm("install", expect=None)
    _record("deleted-source-install", rc=result.returncode, a=_skill(world.project, "a").exists(),
            b=_skill(world.project, "b").exists(), lock_same=lock_bytes(world.project) == lock, out=_out(result))
    assert result.returncode != 0 or _skill(world.project, "a").exists(), "a failed source silently vanished"
    if result.returncode != 0:
        assert lock_bytes(world.project) == lock, "a failed install changed the lock"
        assert _skill(world.project, "a").exists() and _skill(world.project, "b").exists(), "a failed install removed files"


# -- round 4: the converged-install fast path (#5383) and link-free proof (#5382)


def _converged_world(tmp_path: Path, apm_binary_path: Path) -> ReplayWorld:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a", body="ORIGINAL", files=3)
    _pkg(world.project / "vendor/b", "b", body="ORIGINAL-B")
    _manifest(world.project, ["./vendor/a", "./vendor/b"])
    world.apm("install")
    world.apm("install")  # second converged install records the attested state
    return world


@pytest.mark.parametrize("mutation", ["edit-deployed", "delete-deployed", "delete-dir", "edit-source", "add-source-file"])
def test_next_install_after_a_converged_install_sees_the_change(
    tmp_path: Path, apm_binary_path: Path, mutation: str
) -> None:
    world = _converged_world(tmp_path, apm_binary_path)
    skill = _skill(world.project, "a")
    src = world.project / "vendor/a/.apm/skills/a-skill"
    if mutation == "edit-deployed":
        skill.write_text("HAND EDITED\n", encoding="utf-8")
    elif mutation == "delete-deployed":
        skill.unlink()
    elif mutation == "delete-dir":
        import shutil

        shutil.rmtree(skill.parent)
    elif mutation == "edit-source":
        (src / "SKILL.md").write_text((src / "SKILL.md").read_text(encoding="utf-8").replace("ORIGINAL", "UPDATED"), encoding="utf-8")
    else:
        _write(src / "ref/new.md", "# brand new\n")
    result = world.apm("install", expect=None)
    content = skill.read_text(encoding="utf-8") if skill.exists() else None
    new_ref = (skill.parent / "ref/new.md").exists()
    audit = world.apm("audit", "--ci", "--no-policy", expect=None)
    _record(f"replay-{mutation}", rc=result.returncode, content=content, new_ref=new_ref, audit=audit.returncode,
            out=_out(result) + " | " + _out(audit)[-300:])
    assert result.returncode == 0, _out(result)
    if mutation == "edit-deployed":
        # A hand edit is user content: kept and reported, or restored; never silently "up to date" with audit green.
        assert content == "HAND EDITED\n" and audit.returncode != 0 or content != "HAND EDITED\n", "edit hidden"
    elif mutation in ("delete-deployed", "delete-dir"):
        assert content is not None and "ORIGINAL" in content, "deleted deployed file not restored"
    elif mutation == "edit-source":
        assert content is not None and "UPDATED" in content, "changed local source not redeployed"
    else:
        assert new_ref, "new file in local source not deployed"


def test_converged_install_after_target_dir_swapped_for_outside_symlink(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    import shutil

    world = _converged_world(tmp_path, apm_binary_path)
    outside = world.project.parent / "outside"
    outside.mkdir()
    skills = world.project / ".claude/skills"
    shutil.move(str(skills), str(outside / "skills"))
    os.symlink(outside / "skills", skills, target_is_directory=True)
    src = world.project / "vendor/a/.apm/skills/a-skill/SKILL.md"
    src.write_text(src.read_text(encoding="utf-8").replace("ORIGINAL", "UPDATED"), encoding="utf-8")
    before = _tree(outside)
    result = world.apm("install", expect=None)
    after = _tree(outside)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    _record("symlink-swap-install", rc=result.returncode, outside_changed=changed, out=_out(result))
    assert changed == [], f"install wrote outside the project through a swapped symlink: {changed}"


def test_uninstall_after_target_dir_swapped_for_outside_symlink(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    import shutil

    world = _converged_world(tmp_path, apm_binary_path)
    outside = world.project.parent / "outside"
    outside.mkdir()
    skills = world.project / ".claude/skills"
    shutil.copytree(skills, outside / "skills")
    shutil.rmtree(skills)
    os.symlink(outside / "skills", skills, target_is_directory=True)
    before = _tree(outside)
    result = world.apm("uninstall", "./vendor/a", expect=None)
    after = _tree(outside)
    removed = sorted(set(before) - set(after))
    _record("symlink-swap-uninstall", rc=result.returncode, outside_removed=removed, out=_out(result))
    assert removed == [], f"uninstall deleted files outside the project through a symlink: {removed}"


def test_prune_after_deployed_file_replaced_by_symlink_to_user_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _converged_world(tmp_path, apm_binary_path)
    precious = world.project.parent / "precious.md"
    precious.write_text("USER DATA\n", encoding="utf-8")
    skill = _skill(world.project, "b")
    skill.unlink()
    os.symlink(precious, skill)
    _manifest(world.project, ["./vendor/a"])
    result = world.apm("prune", expect=None)
    _record("symlink-file-prune", rc=result.returncode, precious=precious.exists(), out=_out(result))
    assert precious.read_text(encoding="utf-8") == "USER DATA\n", "prune followed a symlink and deleted user data"


# -- round 5 ---------------------------------------------------------------------


def test_uninstalling_a_direct_dependency_that_is_also_transitive_keeps_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/c", "c")
    _pkg(world.project / "vendor/a", "a", ("../c",))
    _manifest(world.project, ["./vendor/a", "./vendor/c"])
    world.apm("install")
    result = world.apm("uninstall", "./vendor/c", expect=None)
    _record("direct-and-transitive", rc=result.returncode, c=_skill(world.project, "c").exists(),
            rows=_rows(world.project), out=_out(result))
    assert result.returncode == 0, _out(result)
    assert _skill(world.project, "c").is_file(), "c removed while a still depends on it"
    frozen = world.apm("install", "--frozen", expect=None)
    audit = world.apm("audit", "--ci", "--no-policy", expect=None)
    _record("direct-and-transitive-after", frozen=frozen.returncode, audit=audit.returncode, out=_out(audit)[-300:])
    assert frozen.returncode == 0 and audit.returncode == 0


def test_parent_retargets_its_transitive_to_another_directory(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/c1", "c", body="FROM-C1")
    _pkg(world.project / "vendor/c2", "c", body="FROM-C2")
    _pkg(world.project / "vendor/a", "a", ("../c1",))
    _manifest(world.project, ["./vendor/a"])
    world.apm("install")
    _pkg(world.project / "vendor/a", "a", ("../c2",))
    result = world.apm("install", expect=None)
    content = _skill(world.project, "c").read_text(encoding="utf-8") if _skill(world.project, "c").exists() else None
    rows = _rows(world.project)
    audit = world.apm("audit", "--ci", "--no-policy", expect=None)
    _record("retarget-transitive", rc=result.returncode, content=content, rows=rows, audit=audit.returncode,
            out=_out(result) + " | " + _out(audit)[-300:])
    assert result.returncode == 0, _out(result)
    assert content is not None and "FROM-C2" in content, f"stale transitive content: {content!r}"
    assert rows.count("c") == 1, rows
    assert audit.returncode == 0, _out(audit)


def test_frozen_install_after_a_local_source_edit(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a", body="ORIGINAL")
    _manifest(world.project, ["./vendor/a"])
    world.apm("install")
    lock = lock_bytes(world.project)
    src = world.project / "vendor/a/.apm/skills/a-skill/SKILL.md"
    src.write_text(src.read_text(encoding="utf-8").replace("ORIGINAL", "EDITED"), encoding="utf-8")
    frozen = world.apm("install", "--frozen", expect=None)
    content = _skill(world.project, "a").read_text(encoding="utf-8")
    _record("frozen-local-edit", rc=frozen.returncode, lock_same=lock_bytes(world.project) == lock,
            content_has_edit="EDITED" in content, out=_out(frozen))
    assert lock_bytes(world.project) == lock, "--frozen rewrote the lockfile"


def test_local_version_bump_through_outdated_and_update(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path)
    _pkg(world.project / "vendor/a", "a", body="V1")
    _manifest(world.project, ["./vendor/a"])
    world.apm("install")
    manifest = world.project / "vendor/a/apm.yml"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("1.0.0", "2.0.0"), encoding="utf-8")
    src = world.project / "vendor/a/.apm/skills/a-skill/SKILL.md"
    src.write_text(src.read_text(encoding="utf-8").replace("V1", "V2"), encoding="utf-8")
    outdated = world.apm("outdated", expect=None)
    update = world.apm("update", "-y", expect=None)
    lock = load_yaml(world.project / "apm.lock.yaml") or {}
    row = next((r for r in lock.get("dependencies") or [] if r.get("name") == "a"), {})
    content = _skill(world.project, "a").read_text(encoding="utf-8")
    _record("local-bump", outdated=outdated.returncode, update=update.returncode, version=row.get("version"),
            v2="V2" in content, out=_out(outdated)[-300:] + " | " + _out(update)[-300:])
    assert update.returncode == 0, _out(update)
    assert "V2" in content, "update left the old local content deployed"
    world.apm("install", "--frozen")
