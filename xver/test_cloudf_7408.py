"""Cloud F black-box #7408 legs (seat harness, not committed). The cell's own world; every APM
run goes to a named binary via driver.run(entry_point=...); every run logged to CF_LOG (jsonl)
with argv, rc, full stdout/stderr and the count of bytes > 0x7E. Non-asserting: records only.

  moved[head|main]  install/approve/install, carry ~/.apm to another HOME, then install and
                    install --frozen there; the printed remedy run verbatim; --frozen after.
  xver              v1.0.0 writes the state; the head runs install -g --frozen on it.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.scenarios._sources import from_source
from tests.lifecycle.scenarios.test_user_scope import _MOVED_REMEDY, _home, _said
from tests.lifecycle.world.builder import seed_home_harnesses_once

BINS = {"head": os.environ["CF_HEAD"], "main": os.environ["CF_MAIN"], "v100": os.environ["CF_V100"]}
LOG = Path(os.environ["CF_LOG"])


def _log(**rec):
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")


def _tree(top: Path) -> dict:
    out = {}
    for p in sorted(top.rglob("*")):
        rel = p.relative_to(top).as_posix()
        if p.is_file() and not p.is_symlink() and not rel.startswith(".cache/"):
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    return out


def _diff(a, b):
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def _run(world, leg, label, binary, argv, top):
    before = _tree(top)
    err = None
    try:
        r = driver.run(world, argv, scope="user", entry_point=(BINS[binary],))
    except Exception as exc:  # a lifecycle law raised after the run: keep the record
        err = f"{type(exc).__name__}: {str(exc)[:600]}"
        r = getattr(exc, "result", None)
    after = _tree(top)
    out = (r.stdout + r.stderr) if r is not None else ""
    _log(leg=leg, label=label, binary=binary, argv=["apm", *driver.command_args(argv, scope="user")],
         rc=None if r is None else r.returncode, stdout=None if r is None else r.stdout,
         stderr=None if r is None else r.stderr, non_ascii_bytes=sum(1 for b in out.encode() if b > 0x7E),
         changed=_diff(before, after), harness_exception=err)
    return r


def _write_state(world, leg, binary):
    scenario, name = from_source(world, "native-plugin", scope="user")
    spec = scenario.specs[name]
    for argv in (("install", spec), ("approve", spec), ("install",)):
        _run(world, leg, "write", binary, argv, world.home)
    return name


@pytest.mark.parametrize("binary", ["head", "main"])
def test_moved(lifecycle_world, binary):
    world = lifecycle_world
    leg = f"moved[{binary}]"
    name = _write_state(world, leg, binary)
    written = (world.apm_home / "apm.lock.yaml").read_bytes()
    other = world.root / "elsewhere" / "home"
    (other / ".apm").mkdir(parents=True)
    seed_home_harnesses_once(other)
    for carried in world.apm_home.iterdir():
        if carried.is_file():
            shutil.copy2(carried, other / ".apm" / carried.name)
    remedies = {}
    with _home(world, other):
        for argv in (("install",), ("install", "--frozen")):
            r = _run(world, leg, "moved-refuse", binary, argv, other)
            for found in _MOVED_REMEDY.findall(_said(r)) if r is not None else ():
                remedies.setdefault(found, []).append(" ".join(argv))
        _log(leg=leg, label="remedies", remedies=[[list(k), v] for k, v in remedies.items()])
        if len(remedies) == 1:
            ((lockfile, kept, command),) = remedies
            lock = Path(lockfile.replace("~", str(other), 1))
            aside = Path(kept.replace("~", str(other), 1))
            lock.rename(aside)
            _log(leg=leg, label="step-move-aside", moved=str(lock), to=str(aside))
            _run(world, leg, "step-run-printed", binary, tuple(shlex.split(command)[1:]), other)
            rewritten = lock.read_bytes() if lock.exists() else None
            _run(world, leg, "frozen-after", binary, ("install", "--frozen"), other)
            _log(leg=leg, label="result", lock_unchanged_by_frozen=lock.read_bytes() == rewritten,
                 aside_equals_written=aside.read_bytes() == written,
                 plugin_json=(other / ".agents/plugins" / name / ".claude-plugin/plugin.json").is_file(),
                 enabled=json.loads((other / ".claude/settings.json").read_text()).get("enabledPlugins"))
    r = _run(world, leg, "origin-frozen", binary, ("install", "--frozen"), world.home)
    _log(leg=leg, label="origin", lock_still_written=(world.apm_home / "apm.lock.yaml").read_bytes() == written)


def test_xver(lifecycle_world):
    world = lifecycle_world
    leg = "xver[v100->head]"
    _write_state(world, leg, "v100")
    written = (world.apm_home / "apm.lock.yaml").read_bytes()
    _run(world, leg, "head-frozen", "head", ("install", "--frozen"), world.home)
    _log(leg=leg, label="result", lock_unchanged=(world.apm_home / "apm.lock.yaml").read_bytes() == written)


@pytest.mark.parametrize("binary", ["head", "main"])
def test_moved_dir(lifecycle_world, binary):
    """INT's form: the whole HOME (with APM_HOME inside it) is MOVED to a new path."""
    world = lifecycle_world
    leg = f"moved-dir[{binary}]"
    name = _write_state(world, leg, binary)
    written = (world.apm_home / "apm.lock.yaml").read_bytes()
    other = world.root / "elsewhere" / "home"
    other.parent.mkdir(parents=True)
    shutil.move(str(world.home), str(other))
    world.home.mkdir()  # the old path exists, empty (the lifecycle roots need it)
    _log(leg=leg, label="moved-dir", frm=str(world.home), to=str(other))
    remedies = {}
    with _home(world, other):
        for argv in (("install",), ("install", "--frozen")):
            r = _run(world, leg, "moved-refuse", binary, argv, other)
            for found in _MOVED_REMEDY.findall(_said(r)) if r is not None else ():
                remedies.setdefault(found, []).append(" ".join(argv))
        _log(leg=leg, label="remedies", remedies=[[list(k), v] for k, v in remedies.items()])
        if len(remedies) == 1:
            ((lockfile, kept, command),) = remedies
            lock = Path(lockfile.replace("~", str(other), 1))
            aside = Path(kept.replace("~", str(other), 1))
            lock.rename(aside)
            _run(world, leg, "step-run-printed", binary, tuple(shlex.split(command)[1:]), other)
            rewritten = lock.read_bytes() if lock.exists() else None
            _run(world, leg, "frozen-after", binary, ("install", "--frozen"), other)
            _log(leg=leg, label="result", lock_unchanged_by_frozen=lock.read_bytes() == rewritten,
                 aside_equals_written=aside.read_bytes() == written,
                 plugin_json=(other / ".agents/plugins" / name / ".claude-plugin/plugin.json").is_file(),
                 enabled=json.loads((other / ".claude/settings.json").read_text()).get("enabledPlugins"))


_THREE = __import__("re").compile(
    r"Remove the old entries from the harness settings and ~/\.agents/plugins, move (\S+) aside"
    r"(?: to (\S+))?(?: \(its pins re-resolve\))?, then run '(apm [^']+)'"
)
_OLD = __import__("re").compile(r"declared native plugins under (apm-u-\w+)")


@pytest.mark.parametrize("binary,reading", [("head", "A"), ("head", "B"), ("main", "A")])
def test_moved_dir_remedy(lifecycle_world, binary, reading):
    """The moved-HOME 3-step remedy run as printed. Step 1 names no keys or files: reading A
    removes the old marketplace's keys from ~/.claude/settings.json only; reading B also removes
    the plugin folders and marketplace.json under ~/.agents/plugins."""
    world = lifecycle_world
    leg = f"moved-dir-remedy[{binary}-{reading}]"
    name = _write_state(world, leg, binary)
    written = (world.apm_home / "apm.lock.yaml").read_bytes()
    other = world.root / "elsewhere" / "home"
    other.parent.mkdir(parents=True)
    shutil.move(str(world.home), str(other))
    world.home.mkdir()
    texts = []
    with _home(world, other):
        for argv in (("install",), ("install", "--frozen")):
            r = _run(world, leg, "moved-refuse", binary, argv, other)
            texts.append(_said(r))
        found = {m for t in texts for m in _THREE.findall(t)}
        old = {m for t in texts for m in _OLD.findall(t)}
        _log(leg=leg, label="remedy", same_text_both=len(found) == 1, found=[list(f) for f in found], old=sorted(old))
        if len(found) != 1 or len(old) != 1:
            return
        ((lockfile, kept, command),) = found
        (old_id,) = old
        settings_p = other / ".claude/settings.json"
        settings = json.loads(settings_p.read_text())
        removed = []
        for key in list(settings.get("extraKnownMarketplaces") or {}):
            if key == old_id:
                del settings["extraKnownMarketplaces"][key]; removed.append(f"extraKnownMarketplaces.{key}")
        for key in list(settings.get("enabledPlugins") or {}):
            if key.endswith("@" + old_id):
                del settings["enabledPlugins"][key]; removed.append(f"enabledPlugins.{key}")
        settings_p.write_text(json.dumps(settings, indent=2) + "\n")
        if reading == "B":
            plugins = other / ".agents/plugins"
            for child in sorted(plugins.iterdir()):
                shutil.rmtree(child) if child.is_dir() else child.unlink()
                removed.append(f".agents/plugins/{child.name}")
        lock = Path(lockfile.replace("~", str(other), 1)) if lockfile.startswith("~") else other / ".apm" / lockfile
        aside = Path(kept.replace("~", str(other), 1)) if kept else lock.with_name(lock.name + ".moved")
        lock.rename(aside)
        _log(leg=leg, label="steps-1-2", removed=removed, moved=str(lock), to=str(aside), aside_named_by_output=bool(kept))
        _run(world, leg, "step-3-printed", binary, tuple(shlex.split(command)[1:]), other)
        rewritten = lock.read_bytes() if lock.exists() else None
        _run(world, leg, "frozen-after", binary, ("install", "--frozen"), other)
        _log(leg=leg, label="result", lock_unchanged_by_frozen=lock.exists() and lock.read_bytes() == rewritten,
             aside_equals_written=aside.read_bytes() == written,
             plugin_json=(other / ".agents/plugins" / name / ".claude-plugin/plugin.json").is_file(),
             settings=json.loads(settings_p.read_text()))
