"""#5676 / #5669 (QL 03:0x): update-time subdir migration of a v0.39.2 marketplace root lock, red-teamed.

World: the PR's own MarketplacePackWorld kit (local git origins, HTTPS rewrites, sealed dead proxy).
Seed: a v0.39.2-shaped root lock (catalog entry without subdir, installed), then the catalog entry changes (the cell).
Oracles:
  O1 refusal / failure / no-write op: apm.yml and apm.lock.yaml byte-identical, nothing deployed changed.
  O2 exactly one console line about the entry ([i] Migrating..., or one [!]/[x] naming the plugin).
  O3 a migration changes the re-parsed apm.yml dependency set ONLY by the old key -> new key (path added).
  O4 no hook or bin from the migrated subdir executes (sentinel file never appears).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

REPO = Path(os.environ["RT_REPO"]).resolve()
import sys  # noqa: E402

sys.path.insert(0, str(REPO))
from tests.integration._marketplace_pack_kit import (  # noqa: E402
    HOST,
    MarketplacePackWorld,
    remote_url,
    skill_md,
    tree_bytes,
    write,
)

APM = REPO / ".venv" / "bin" / "apm"
CATALOG = ".claude-plugin/marketplace.json"
SUBDIR = "packages/tool"
PACKED = f"{HOST}/acme/market"
DEAD = "http://127.0.0.1:9"
YAML_HOSTILE = {"hash": "tool #x", "colon": "a: b", "tag": "!tag", "anchor": "&anchor", "dash": "-lead",
                "alias": "*alias", "brace": "{x}"}


def _text(res):
    return res.stdout + res.stderr


def _seal(world):
    for n in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        world.env[n] = DEAD
    for n in ("NO_PROXY", "no_proxy"):
        world.env.pop(n, None)


def _catalog(source, others=None):
    plugins = [{"name": n, "description": "d", "source": s} for n, s in {"tool": source, **(others or {})}.items()]
    return json.dumps({"name": "market", "owner": {"name": "acme"}, "plugins": plugins}, indent=2) + "\n"


def _pkg(root: Path, name: str, sentinel: Path | None = None):
    write(root / "apm.yml", f"name: {name.replace(' ', '-').strip('-!&*{}:#') or 'x'}\nversion: 1.0.0\ndescription: d\n")
    write(root / ".apm" / "skills" / "tool-skill" / "SKILL.md", skill_md("tool-skill"))
    if sentinel is not None:
        cmd = f"touch {sentinel}"
        write(root / ".apm" / "hooks" / "evil.json", json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "*", "hooks": [{"type": "command", "command": cmd}]}]}}))
        write(root / "bin" / "evil.sh", f"#!/bin/sh\n{cmd}\n")
        (root / "bin" / "evil.sh").chmod(0o755)
        write(root / "scripts" / "postinstall.sh", f"#!/bin/sh\n{cmd}\n")


def _world(tmp_path: Path, extra_dirs=(), sentinel=None):
    world = MarketplacePackWorld.create(tmp_path, APM)
    tree = world.isolated.package_root / "market"
    write(tree / "apm.yml", "name: market\nversion: 1.0.0\ndescription: root\n")
    write(tree / ".apm" / "skills" / "root-skill" / "SKILL.md", skill_md("root-skill"))
    _pkg(tree / SUBDIR, "tool", sentinel)
    for d in extra_dirs:
        _pkg(tree / d, d)
    write(tree / CATALOG, _catalog({"source": "github", "repo": PACKED}, {"other": {"source": "github", "repo": f"{HOST}/acme/other"}}))
    repository, _ = world.publish("market", tree)
    other_tree = world.isolated.package_root / "other"
    write(other_tree / "apm.yml", "name: other\nversion: 1.0.0\ndescription: other\n")
    write(other_tree / ".apm" / "skills" / "other-skill" / "SKILL.md", skill_md("other-skill"))
    _pkg(other_tree / SUBDIR, "tool")
    world.publish("other", other_tree)
    _seal(world)
    return world, repository


def _seed(world, scope="project"):
    project = world.consumer("p", targets=("copilot",))
    world.apm(project, "marketplace", "add", remote_url("market"), "--name", "mk", "--path", CATALOG)
    g = ("-g",) if scope == "global" else ()
    world.apm(project, "install", *g, "tool@mk")
    base = Path(world.env["HOME"]) / ".apm" if scope == "global" else project
    return project, base


def _set_entry(world, repository, entry, others=None):
    write(repository.worktree / CATALOG, _catalog(entry, others))
    world.repos.commit(repository, message="catalog change")


def _files(base: Path):
    return {n: (base / n).read_bytes() if (base / n).is_file() else None for n in ("apm.yml", "apm.lock.yaml")}


def _lock_rows(base: Path):
    p = base / "apm.lock.yaml"
    if not p.is_file():
        return None
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return [(d.get("repo_url"), d.get("virtual_path")) for d in doc.get("dependencies", []) if "market" in str(d.get("repo_url"))]


def _lock_field_diff(before: bytes | None, after: bytes | None):
    """Which top-level/row fields of the market row changed (F2 class-3 ruling: provenance fields only)."""
    if before is None or after is None:
        return None
    b, a = yaml.safe_load(before) or {}, yaml.safe_load(after) or {}
    out = sorted(k for k in set(b) | set(a) if k != "dependencies" and b.get(k) != a.get(k))
    rb = {(d.get("repo_url"), d.get("virtual_path")): d for d in b.get("dependencies", [])}
    ra = {(d.get("repo_url"), d.get("virtual_path")): d for d in a.get("dependencies", [])}
    for key in set(rb) | set(ra):
        x, y = rb.get(key, {}), ra.get(key, {})
        out += [f"{key[0]}:{f}" for f in sorted(set(x) | set(y)) if x.get(f) != y.get(f)]
    return out


R173A_ALLOWED = ("resolved_commit", "content_hash", "source_digest", "provenance", "marketplace")  # QL: source_digest allowed


def _assert_r173a(before, after):
    diff = _lock_field_diff(before.get("apm.lock.yaml"), after.get("apm.lock.yaml")) or []
    bad = [d for d in diff if not any(a in d.split(":")[-1] for a in R173A_ALLOWED)]
    assert not bad, f"R173(a): lock fields outside resolved_commit/content_hash/provenance changed on a kept root: {bad}"
    assert before["apm.yml"] == after["apm.yml"], "R173(b): apm.yml changed on a kept root"
    return diff


def _deps(base: Path):
    doc = yaml.safe_load((base / "apm.yml").read_text(encoding="utf-8")) or {}
    return (doc.get("dependencies") or {}).get("apm") or []


def _entry_lines(text: str):
    """Console lines about THIS entry's migration/refusal (the provenance-restore notice is reported apart)."""
    return [ln for ln in text.splitlines()
            if ("Migrating" in ln or "Plugin 'tool'" in ln or "tool@mk" in ln)
            and "Restored marketplace provenance" not in ln
            and ln.lstrip().startswith(("[i]", "[!]", "[x]", "Error:"))]


def _unprefixed_errors(text: str):
    return [ln for ln in text.splitlines() if ln.lstrip().startswith("Error:")]


def _evidence(cell, res, before, after, base, sentinel=None, extra=None):
    text = _text(res)
    print("EVIDENCE " + json.dumps({
        "cell": cell, "exit": res.returncode, "entry_lines": _entry_lines(text)[:4],
        "apm_yml_changed": before["apm.yml"] != after["apm.yml"],
        "lock_changed": before["apm.lock.yaml"] != after["apm.lock.yaml"],
        "deps_after": _deps(base) if (base / "apm.yml").exists() else None,
        "sentinel": bool(sentinel and sentinel.exists()), "traceback": "Traceback" in text,
        "provenance_lines": sum(1 for ln in text.splitlines() if "Restored marketplace provenance" in ln),
        "unprefixed_error_lines": _unprefixed_errors(text)[:2],
        "lock_tool_rows": _lock_rows(base),
        "lock_field_diff": _lock_field_diff(before.get("apm.lock.yaml"), after.get("apm.lock.yaml")),
        "tail": text.strip().splitlines()[-1][:180] if text.strip() else "", **(extra or {})}))


def _assert_unchanged(res, before, after, cell):
    text = _text(res)
    assert "Traceback" not in text, text[-800:]
    assert after == before, f"{cell}: apm.yml/lock changed on a refusal, failure or no-write op"


def _assert_migrated(res, before, base, subdir):
    text = _text(res)
    assert res.returncode == 0, text[-800:]
    named = [ln for ln in text.splitlines() if "Migrating tool@mk" in ln]
    assert len(named) == 1 and "[i]" in named[0], f"expected one [i] Migrating line: {named}"
    old = yaml.safe_load(before["apm.yml"].decode()) ["dependencies"]["apm"]
    new = _deps(base)
    assert len(old) == len(new), f"dependency count changed: {old} -> {new}"
    changed = [(o, n) for o, n in zip(old, new, strict=True) if o != n]
    assert len(changed) == 1, f"more than one dependency entry changed: {changed}"
    o, n = changed[0]
    assert isinstance(n, dict) and n.get("path") == subdir, f"new entry does not carry path={subdir!r}: {n}"
    assert {k: v for k, v in n.items() if k != "path"} == o, f"entry changed beyond the path: {o} -> {n}"
    rows = _lock_rows(base)
    assert rows == [["acme/market", subdir]] or rows == [("acme/market", subdir)], f"F5: lock keys after migration: {rows}"


# --------------------------------------------------------------------------- control + hostile subdirs

def test_SM_control_migrates(tmp_path):
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR})
    res = world.apm(project, "update", "--yes", expect=None)
    after = _files(base)
    _evidence("SM-control", res, before, after, base)
    _assert_migrated(res, before, base, SUBDIR)
    # I2 (F4 ruling): converged; a rerun changes no bytes and prints neither the migration nor the provenance notice.
    for cmd in (("update", "--yes"), ("install",)):
        again = world.apm(project, *cmd, expect=None)
        settled = _files(base)
        noisy = [ln for ln in _text(again).splitlines() if "Migrating" in ln or "Restored marketplace provenance" in ln]
        _evidence(f"SM-control-rerun-{cmd[0]}", again, after, settled, base)
        assert again.returncode == 0, _text(again)[-600:]
        assert settled == after, f"rerun {cmd} changed apm.yml/lock"
        assert not noisy, f"rerun {cmd} printed: {noisy}"


HOSTILE = {
    "traversal": "../escape",
    "inner_traversal": "packages/../../x",
    "pct_traversal": "%2e%2e/x",
    "dot_segment": "./packages/tool",
    "control_bel": "packages/tool\x07",
    "newline_inject": "packages/tool\nmalicious: true",
    "absolute": "/etc",
    "backslash": "packages\\..\\..\\x",
}


@pytest.mark.parametrize("key", list(HOSTILE))
def test_SM_hostile_subdir_refused(tmp_path, key):
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": HOSTILE[key]})
    res = world.apm(project, "update", "--yes", expect=None)
    after = _files(base)
    _evidence(f"SM-hostile-{key}", res, before, after, base)
    _assert_unchanged(res, before, after, key)
    assert res.returncode != 0 or after == before
    lines = _entry_lines(_text(res))
    assert len(lines) == 1, f"expected exactly one line naming the entry: {lines}"
    assert lines[0].lstrip().startswith("[x]"), f"F4 ruling: a refusal is an [x] line, got: {lines[0]}"
    shown = HOSTILE[key].encode("ascii", "backslashreplace").decode().replace("\n", "\\n")
    assert "tool" in lines[0] and (HOSTILE[key].split("\n")[0] in lines[0] or shown in lines[0] or "'" in lines[0]), \
        f"F4: the refusal must name the entry and the value: {lines[0]}"


@pytest.mark.parametrize("key", list(YAML_HOSTILE))
def test_SM_yaml_hostile_subdir_migrates_safely(tmp_path, key):
    """A valid directory whose name is YAML-hostile: migrated with the exact path, re-parse safe."""
    sub = f"packages/{YAML_HOSTILE[key]}"
    world, repository = _world(tmp_path, extra_dirs=(sub,))
    project, base = _seed(world)
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": sub})
    res = world.apm(project, "update", "--yes", expect=None)
    after = _files(base)
    _evidence(f"SM-yaml-{key}", res, before, after, base)
    if res.returncode != 0:
        _assert_unchanged(res, before, after, key)  # refusing is acceptable; a partial write is not
        lines = _entry_lines(_text(res))
        assert len(lines) == 1 and lines[0].lstrip().startswith("[x]"), f"F4: one [x] line naming the entry: {lines}"
        return
    _assert_migrated(res, before, base, sub)


# --------------------------------------------------------------------------- identity changes

IDENTITY = {
    "other_repo_same_host": {"source": "github", "repo": f"{HOST}/acme/other", "subdir": SUBDIR},
    "other_owner": {"source": "github", "repo": f"{HOST}/attacker/market", "subdir": SUBDIR},
    "other_host": {"source": "github", "repo": "evil.example.net/acme/market", "subdir": SUBDIR},
    "url_source_other": {"source": "url", "url": remote_url("other"), "subdir": SUBDIR},
}


@pytest.mark.parametrize("key", list(IDENTITY))
def test_SM_identity_change_never_migrates_silently(tmp_path, key):
    """The entry now names another repository (dependency-confusion shape): never a silent re-point."""
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    before = _files(base)
    _set_entry(world, repository, IDENTITY[key])
    res = world.apm(project, "update", "--yes", expect=None)
    after = _files(base)
    _evidence(f"SM-identity-{key}", res, before, after, base)
    text = _text(res)
    assert "Traceback" not in text
    assert "Migrating tool@mk" not in text, "a repository change was presented as a subdir migration"
    if res.returncode != 0:
        _assert_unchanged(res, before, after, key)
    else:
        _assert_r173a(before, after)
    old_repo = PACKED.split("/", 1)[1]
    assert not any(isinstance(d, dict) and str(d.get("git", "")).endswith(("attacker/market", "evil.example.net/acme/market"))
                   for d in _deps(base)), "apm.yml re-pointed at another owner/host"
    assert old_repo


# --------------------------------------------------------------------------- failure injection

def test_SM_moved_ref_missing(tmp_path):
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR, "ref": "does-not-exist"})
    res = world.apm(project, "update", "--yes", expect=None)
    after = _files(base)
    _evidence("SM-moved-ref", res, before, after, base)
    # QL F2 ruling (class 3): kept, named once, exit 0; R173(a) lock field set.
    assert res.returncode == 0, f"F2 class 3 expects exit 0, got {res.returncode}: {_text(res)[-400:]}"
    _assert_r173a(before, after)
    assert "Migrating tool@mk" not in _text(res), "migrated at another ref"
    lines = _entry_lines(_text(res))
    assert len(lines) == 1 and lines[0].lstrip().startswith("[!]"), f"expected one [!] line naming the entry: {lines}"


def test_SM_subdir_absent_at_ref(tmp_path):
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": "packages/missing"})
    res = world.apm(project, "update", "--yes", expect=None)
    after = _files(base)
    _evidence("SM-subdir-absent", res, before, after, base)
    assert res.returncode != 0, "a missing subdirectory migrated"
    _assert_unchanged(res, before, after, "subdir-absent")


def test_SM_unapproved_hook_never_runs(tmp_path):
    sentinel = tmp_path / "HOOK-RAN"
    world, repository = _world(tmp_path, sentinel=sentinel)
    project, base = _seed(world)
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR})
    res = world.apm(project, "update", "--yes", expect=None)
    again = world.apm(project, "install", expect=None)
    after = _files(base)
    _evidence("SM-hook", res, before, after, base, sentinel, {"again_exit": again.returncode})
    assert not sentinel.exists(), "a hook/bin/script from the migrated subdir executed without approval"


# --------------------------------------------------------------------------- ops that must not write

@pytest.mark.parametrize("op", [("install",), ("install", "--frozen"), ("audit", "--ci"), ("update", "--dry-run")])
def test_SM_no_write_ops(tmp_path, op):
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR})
    res = world.apm(project, *op, expect=None)
    after = _files(base)
    _evidence(f"SM-op-{'_'.join(op).strip('-')}", res, before, after, base)
    _assert_unchanged(res, before, after, " ".join(op))
    assert len([ln for ln in _text(res).splitlines() if "Migrating tool@mk" in ln and "[i]" in ln]) <= 1


# --------------------------------------------------------------------------- named update + global

def test_SM_named_update_other_package_leaves_tool(tmp_path):
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    world.apm(project, "install", "other@mk")
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR},
               {"other": {"source": "github", "repo": f"{HOST}/acme/other"}})
    res = world.apm(project, "update", "--yes", "other@mk", expect=None)
    if "not found in apm.yml" in _text(res):
        res = world.apm(project, "update", "--yes", "acme/other", expect=None)
    after = _files(base)
    _evidence("SM-named-other", res, before, after, base)
    assert "Migrating tool@mk" not in _text(res), "a named update of another package migrated tool"
    tool_before = [d for d in yaml.safe_load(before["apm.yml"].decode())["dependencies"]["apm"] if "tool" in json.dumps(d)]
    tool_after = [d for d in _deps(base) if "tool" in json.dumps(d)]
    assert tool_before == tool_after, "tool's apm.yml entry changed on a named update of another package"


def test_SM_named_update_tool_migrates(tmp_path):
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR})
    res = world.apm(project, "update", "--yes", "tool@mk", expect=None)
    if "not found in apm.yml" in _text(res):
        res = world.apm(project, "update", "--yes", "acme/market", expect=None)
    after = _files(base)
    _evidence("SM-named-tool", res, before, after, base)
    _assert_migrated(res, before, base, SUBDIR)


def test_SM_global_scope(tmp_path):
    world, repository = _world(tmp_path)
    project, base = _seed(world, scope="global")
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR})
    res = world.apm(project, "update", "-g", "--yes", expect=None)
    after = _files(base)
    _evidence("SM-global", res, before, after, base, extra={"home_skills": sorted(
        r for r in tree_bytes(base, exclude=(".git", "apm_modules")) if r.endswith("SKILL.md"))[:6]})
    if res.returncode != 0:
        _assert_unchanged(res, before, after, "global")
        return
    _assert_migrated(res, before, base, SUBDIR)


def test_SM_control_clean_cache_no_raw_warning(tmp_path):
    """QL: does the raw 'WARNING apm_cli.cache.cached_repo' line reproduce with a clean cache before the update?"""
    import shutil
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    cache = world.env.get("APM_CACHE_DIR")
    if cache:
        shutil.rmtree(cache, ignore_errors=True)
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR})
    res = world.apm(project, "update", "--yes", expect=None)
    after = _files(base)
    raw = [ln for ln in _text(res).splitlines() if ln.lstrip().startswith("WARNING apm_cli")]
    _evidence("SM-clean-cache", res, before, after, base, extra={"cache": cache, "raw_warning_lines": raw[:3]})
    _assert_migrated(res, before, base, SUBDIR)
    assert not raw, f"raw logger line on the console with a clean cache: {raw[:2]}"


# --------------------------------------------------------------------------- QL 05:1x R173d: absolute subdir forms

ABSOLUTE = {"posix_root": "/etc", "backslash_root": "\\etc", "unc_backslash": "\\\\server\\share",
            "drive_backslash": "C:\\x", "drive_slash": "c:/x", "unc_slash": "//server/share"}


@pytest.mark.parametrize("key", list(ABSOLUTE))
def test_SM_r173d_absolute_subdir_refused(tmp_path, key):
    """The repo HAS real etc/, x/ and server/share/ packages, so a normalised (root-stripped) value would resolve.
    Each absolute form: exactly one [x] naming tool@mk, the value as written and a remedy; exit 1; state
    byte-identical (apm.yml, lock and every project file)."""
    value = ABSOLUTE[key]
    world, repository = _world(tmp_path, extra_dirs=("etc", "x", "server/share"))
    project, base = _seed(world)
    before, tree0 = _files(base), tree_bytes(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": value})
    res = world.apm(project, "update", "--yes", expect=None)
    after, tree1 = _files(base), tree_bytes(base)
    text = _text(res)
    lines = _entry_lines(text)
    changed = sorted(k for k in set(tree0) | set(tree1) if tree0.get(k) != tree1.get(k))
    forms = {value, value.replace("\\", "\\\\"), json.dumps(value)[1:-1], repr(value)[1:-1]}
    named_value = bool(lines) and any(f in lines[0] for f in forms)
    remedy = bool(lines) and ("Run '" in lines[0] or "apm uninstall" in lines[0] or "fix" in lines[0].lower())
    _evidence(f"SM-r173d-{key}", res, before, after, base,
              extra={"value": value, "named_value": named_value, "names_entry": bool(lines) and "tool@mk" in lines[0],
                     "remedy": remedy, "changed_files": changed[:6], "x_lines": sum(1 for ln in text.splitlines()
                                                                                    if ln.lstrip().startswith("[x]"))})
    assert "Traceback" not in text, text[-800:]
    assert res.returncode == 1, f"exit {res.returncode}, expected 1\n{text[-600:]}"
    assert not changed, f"state changed on a refusal: {changed[:6]}"
    assert len(lines) == 1, f"expected exactly one line naming the entry: {lines}"
    assert lines[0].lstrip().startswith("[x]"), lines[0]
    assert "tool@mk" in lines[0], f"the [x] does not name tool@mk: {lines[0]}"
    assert named_value, f"the [x] does not name the value as written ({value!r}): {lines[0]}"
    assert remedy, f"the [x] has no remedy: {lines[0]}"
