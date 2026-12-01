"""ALIAS-WIDENING audit (regent, QL 10:1x): one dependency, two marker forms (canonical + legacy leaf) for identical
content, plus a user's byte-identical twin. Install / drop-hooks / uninstall / prune must keep the twin byte-identical,
retire exactly one entry, rc 0. Hermetic: local git origins (org/pkg) or a local-path package."""

from __future__ import annotations

import copy
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(os.environ["RT_REPO"]).resolve()
sys.path.insert(0, str(REPO))
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, remote_url, write  # noqa: E402

APM = REPO / ".venv" / "bin" / "apm"
GUARD = "#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n"
HOOKS = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
    {"type": "command", "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/guard.py"}]}]}}


def _pkg(tree: Path, version: str, hooks: bool):
    if tree.exists():
        for child in tree.iterdir():
            if child.name != ".git":
                shutil.rmtree(child) if child.is_dir() else child.unlink()
    write(tree / "apm.yml", f"name: pkg\nversion: {version}\ndescription: d\n")
    write(tree / ".apm" / "skills" / "s1" / "SKILL.md", "---\nname: s1\ndescription: s\n---\nbody\n")
    if hooks:
        write(tree / "hooks" / "hooks-claude.json", json.dumps(HOOKS, indent=2))
        write(tree / "hooks" / "scripts" / "guard.py", GUARD)


def _guard_entries(settings: Path):
    doc = json.loads(settings.read_text(encoding="utf-8"))
    return [e for e in doc.get("hooks", {}).get("PreToolUse", []) if "guard.py" in json.dumps(e)]


class _World(MarketplacePackWorld):
    def apm(self, cwd, *args, expect=0, sid="mp"):
        for ci in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILDKITE", "GITLAB_CI"):
            self.env.pop(ci, None)  # a CI runner makes install implicitly --frozen
        return super().apm(cwd, *args, expect=expect, sid=sid)


def _setup(tmp_path, kind):
    world = _World.create(tmp_path, APM)
    tree = world.isolated.package_root / "pkg"
    _pkg(tree, "1.0.0", hooks=True)
    project = world.consumer("p", targets=("claude",))
    if kind == "remote":
        repository, _ = world.publish("pkg", tree)
        dep = {"git": remote_url("pkg").removesuffix(".git")}
    else:
        repository = None
        dep = os.path.relpath(tree, project)
    doc = yaml.safe_load((project / "apm.yml").read_text())
    doc["dependencies"] = {"apm": [dep]}
    (project / "apm.yml").write_text(yaml.safe_dump(doc, sort_keys=False))
    first = world.apm(project, "install", "--no-policy", expect=None)
    return world, tree, repository, project, dep, first


def _forge(project: Path, form: str):
    """Sidecar: add the alias record(s); settings: append the user's byte-identical twin."""
    sidecar_p = project / ".claude" / "apm-hooks.json"
    settings = project / ".claude" / "settings.json"
    sidecar = json.loads(sidecar_p.read_text())
    recs = sidecar["PreToolUse"]
    canon = recs[0]["_apm_source"]
    leaf = canon.rstrip("/").rsplit("/", 1)[-1]
    if form in ("canon_plus_leaf", "leaf_plus_canon"):
        alias = copy.deepcopy(recs[0])
        alias["_apm_source"] = leaf
        recs[:] = [recs[0], alias] if form == "canon_plus_leaf" else [alias, recs[0]]
    elif form == "leaf_only":
        recs[0]["_apm_source"] = leaf
    sidecar_p.write_text(json.dumps(sidecar, indent=2))
    doc = json.loads(settings.read_text())
    twin = copy.deepcopy(_guard_entries(settings)[0])
    doc["hooks"]["PreToolUse"].append(twin)
    settings.write_text(json.dumps(doc, indent=2))
    return canon, leaf, json.dumps(twin, sort_keys=True), sidecar


@pytest.mark.parametrize("op", ["reinstall", "drop_hooks", "uninstall", "prune", "drop_then_install", "drop_then_uninstall", "drop_then_prune"])
@pytest.mark.parametrize("form", ["canon_plus_leaf", "leaf_plus_canon", "leaf_only", "canon_only_control"])
@pytest.mark.parametrize("kind", ["remote", "local"])
def test_AL_alias_markers_never_adopt_user_twin(tmp_path, kind, form, op):
    world, tree, repository, project, dep, first = _setup(tmp_path, kind)
    assert first.returncode == 0, first.stdout + first.stderr
    settings = project / ".claude" / "settings.json"
    canon, leaf, twin_key, sidecar0 = _forge(project, form)
    before = _guard_entries(settings)
    scripts0: dict = {}
    if op == "reinstall":
        res = world.apm(project, "install", "--no-policy", expect=None)
        expected = 2
    elif op.startswith("drop"):
        if kind == "remote":
            _pkg(repository.worktree, "1.1.0", hooks=False)
            world.repos.commit(repository, message="drop hooks")
            res = world.apm(project, "update", "--yes", expect=None)
        else:
            _pkg(tree, "1.1.0", hooks=False)
            res = world.apm(project, "install", "--no-policy", expect=None)
        expected = 1
        if op != "drop_hooks":
            assert res.returncode == 0, res.stdout + res.stderr
            if op == "drop_then_install":
                res = world.apm(project, "install", "--no-policy", expect=None)
            elif op == "drop_then_uninstall":
                scripts0.update({str(x): x.read_bytes() for x in (project / ".claude").rglob("*.py") if x.is_file()})
                res = world.apm(project, "uninstall", dep["git"] if isinstance(dep, dict) else dep, expect=None)
            else:
                doc = yaml.safe_load((project / "apm.yml").read_text())
                doc["dependencies"] = {"apm": []}
                (project / "apm.yml").write_text(yaml.safe_dump(doc, sort_keys=False))
                res = world.apm(project, "prune", expect=None)
    elif op == "uninstall":
        spec = dep["git"] if isinstance(dep, dict) else dep
        res = world.apm(project, "uninstall", spec, expect=None)
        expected = 1
    else:
        doc = yaml.safe_load((project / "apm.yml").read_text())
        doc["dependencies"] = {"apm": []}
        (project / "apm.yml").write_text(yaml.safe_dump(doc, sort_keys=False))
        res = world.apm(project, "prune", expect=None)
        expected = 1
    after = _guard_entries(settings) if settings.exists() else []
    twin_alive = sum(1 for e in after if json.dumps(e, sort_keys=True) == twin_key)
    sidecar_p = project / ".claude" / "apm-hooks.json"
    side_after = json.loads(sidecar_p.read_text()).get("PreToolUse", []) if sidecar_p.exists() else []
    text = res.stdout + res.stderr
    print("EVIDENCE " + json.dumps({
        "cell": f"AL-{kind}-{form}-{op}", "exit": res.returncode, "canon": canon, "leaf": leaf,
        "entries_before": len(before), "entries_after": len(after), "expected_after": expected,
        "twin_alive": twin_alive, "sidecar_markers_after": [r.get("_apm_source") for r in side_after],
        "lines": [ln.strip()[:200] for ln in text.splitlines() if ln.lstrip().startswith(("[x]", "[!]"))][:3]}))
    assert "Traceback" not in text, text[-800:]
    assert res.returncode == 0, text[-800:]
    assert twin_alive >= 1, f"USER TWIN DELETED ({kind}/{form}/{op}): entries {len(before)} -> {len(after)}"
    assert len(after) == expected, f"expected {expected} guard entries after {op}, got {len(after)}"
    if op == "drop_then_uninstall":
        # QL ruling: a sidecar APM deleted itself is not lost evidence: keep the twin, name it once, rc 0.
        named = [ln for ln in text.splitlines() if ln.lstrip().startswith("[!]") and "guard.py" in ln]
        assert len(named) == 1, f"expected the kept twin named once, got {len(named)}: {named}"
        # N4 residual pin: the kept entry's script still exists, byte-identical (no dangling script).
        for e in after:
            for h in e.get("hooks", []):
                cmd = h.get("command", "")
                path = cmd.split('"')[1] if '"' in cmd else cmd.split()[-1]
                path = Path(path.replace("${CLAUDE_PROJECT_DIR}", str(project)))
                print("EVIDENCE " + json.dumps({"cell": f"AL-{kind}-{form}-residual", "script": str(path.relative_to(project)) if project in path.parents else str(path),
                                                "exists": path.exists(), "identical": path.exists() and path.read_bytes() == scripts0.get(str(path))}))
                assert path.exists(), f"kept entry runs a missing script: {path}"
                assert path.read_bytes() == scripts0.get(str(path)), "kept entry's script changed"
    if op.startswith("drop") or op in ("uninstall", "prune"):
        assert not side_after, f"stale ownership record(s) left after the hooks were retired: {[r.get('_apm_source') for r in side_after]}"


@pytest.mark.parametrize("kind", ["remote", "local"])
def test_AL_neg_lock_claims_hooks_sidecar_hand_deleted(tmp_path, kind):
    """Negative control (QL ruling): the lock still claims hooks and the user deleted the sidecar: uninstall refuses
    (R133), names the entry once, and changes nothing."""
    world, tree, repository, project, dep, first = _setup(tmp_path, kind)
    assert first.returncode == 0, first.stdout + first.stderr
    settings = project / ".claude" / "settings.json"
    _forge(project, "canon_only_control")
    (project / ".claude" / "apm-hooks.json").unlink()
    before = {n: (project / n).read_bytes() for n in ("apm.yml", "apm.lock.yaml", ".claude/settings.json")}
    res = world.apm(project, "uninstall", dep["git"] if isinstance(dep, dict) else dep, expect=None)
    after = {n: (project / n).read_bytes() if (project / n).exists() else None for n in before}
    text = res.stdout + res.stderr
    named = [ln for ln in text.splitlines() if ln.lstrip().startswith("[!]") and "guard.py" in ln]
    print("EVIDENCE " + json.dumps({"cell": f"AL-neg-{kind}", "exit": res.returncode, "named": len(named),
                                    "unchanged": after == before, "entries_after": len(_guard_entries(settings)),
                                    "lines": [ln.strip()[:200] for ln in text.splitlines() if ln.lstrip().startswith(("[x]", "[!]"))][:4]}))
    assert "Traceback" not in text, text[-800:]
    assert res.returncode != 0, "uninstall proceeded although the lock still claims hooks and the sidecar is gone"
    assert len(named) == 1, f"expected the entry named once, got {len(named)}"
    assert after == before, "state changed on a refusal"


def _publish_as(world, local: str, url: str, tree: Path):
    repository = world.repos.create(local, source_tree=tree)
    world.repos.commit(repository, message=f"seed {local}")
    world.rewrites.append((repository, url))
    world.env = world.repos.url_rewrite_subprocess_env_many(world.rewrites)
    return repository


@pytest.mark.parametrize("same_content", [True, False])
def test_AL_E4_shared_leaf_uninstall_both(tmp_path, same_content):
    """E4: org1/x and org2/x share the leaf marker 'x'. Uninstalling both in one command leaves no APM entry running
    a deleted script; retire both preferred; any entry kept is named exactly once; rc 0."""
    world = _World.create(tmp_path, APM)
    urls = {}
    for org in ("org1", "org2"):
        tree = world.isolated.package_root / f"{org}-x"
        write(tree / "apm.yml", "name: x\nversion: 1.0.0\ndescription: d\n")
        write(tree / ".apm" / "skills" / "s1" / "SKILL.md", "---\nname: s1\ndescription: s\n---\nbody\n")
        doc = copy.deepcopy(HOOKS)
        if not same_content:
            doc["hooks"]["PreToolUse"][0]["matcher"] = f"Bash|{org}"
        write(tree / "hooks" / "hooks-claude.json", json.dumps(doc, indent=2))
        write(tree / "hooks" / "scripts" / "guard.py", GUARD)
        urls[org] = f"https://git.example.invalid/{org}/x"
        _publish_as(world, f"{org}-x", urls[org], tree)
    project = world.consumer("p", targets=("claude",))
    doc = yaml.safe_load((project / "apm.yml").read_text())
    doc["dependencies"] = {"apm": [{"git": urls["org1"]}, {"git": urls["org2"]}]}
    (project / "apm.yml").write_text(yaml.safe_dump(doc, sort_keys=False))
    first = world.apm(project, "install", "--no-policy", expect=None)
    settings = project / ".claude" / "settings.json"
    sidecar_p = project / ".claude" / "apm-hooks.json"
    side0 = json.loads(sidecar_p.read_text()).get("PreToolUse", []) if sidecar_p.exists() else []
    before = _guard_entries(settings) if settings.exists() else []
    res = world.apm(project, "uninstall", urls["org1"], urls["org2"], expect=None)
    text = res.stdout + res.stderr
    after = _guard_entries(settings) if settings.exists() else []
    dangling = []
    for e in after:
        for h in e.get("hooks", []):
            cmd = h.get("command", "")
            path = cmd.split('"')[1] if '"' in cmd else cmd.split()[-1]
            path = path.replace("${CLAUDE_PROJECT_DIR}", str(project))
            if not Path(path).exists():
                dangling.append(cmd[:160])
    named = [ln.strip()[:220] for ln in text.splitlines() if ln.lstrip().startswith("[!]") and "guard.py" in ln]
    print("EVIDENCE " + json.dumps({"cell": f"AL-E4-{'same' if same_content else 'diff'}", "install_exit": first.returncode,
                                    "sidecar_markers": [r.get("_apm_source") for r in side0], "exit": res.returncode,
                                    "entries_before": len(before), "entries_after": len(after), "dangling": dangling,
                                    "named": named[:4]}))
    assert first.returncode == 0, first.stdout + first.stderr
    assert "Traceback" not in text, text[-800:]
    assert res.returncode == 0, text[-800:]
    kept_unnamed = [d for d in dangling if not any(d[:60] in n for n in named)]
    assert not dangling or len(named) == len(after), f"entries running a deleted script: {dangling}; named: {named}"
    assert not kept_unnamed or named, f"unnamed dangling entries: {kept_unnamed}"
    assert len(named) <= max(1, len(after)), f"named more than once: {named}"
    if after:
        assert any(w in " ".join(named) for w in ("Remove", "Run ", "delete", "remove")), f"leftover named without a remedy: {named}"
    lock_p = project / "apm.lock.yaml"
    rows = (yaml.safe_load(lock_p.read_text()) or {}).get("dependencies", []) if lock_p.exists() else []
    on_disk = sorted(str(p.relative_to(project)) for p in (project / "apm_modules").rglob("apm.yml")) if (project / "apm_modules").exists() else []
    print("EVIDENCE " + json.dumps({"cell": "AL-E4-lock", "lock_rows": [r.get("repo_url") for r in rows], "modules": on_disk}))
    assert not rows and not on_disk, f"lock/disk mismatch after uninstall-both: rows={[r.get('repo_url') for r in rows]} modules={on_disk}"


def _uninstall_refuse_check(world, project, dep, cell):
    settings = project / ".claude" / "settings.json"
    names = ("apm.yml", "apm.lock.yaml", ".claude/settings.json")
    before = {n: (project / n).read_bytes() if (project / n).exists() else None for n in names}
    res = world.apm(project, "uninstall", dep["git"] if isinstance(dep, dict) else dep, expect=None)
    after = {n: (project / n).read_bytes() if (project / n).exists() else None for n in names}
    text = res.stdout + res.stderr
    named = [ln for ln in text.splitlines() if ln.lstrip().startswith("[!]") and "guard.py" in ln]
    print("EVIDENCE " + json.dumps({"cell": cell, "exit": res.returncode, "named": len(named), "unchanged": after == before,
                                    "entries_after": len(_guard_entries(settings)) if settings.exists() else None,
                                    "lines": [ln.strip()[:220] for ln in text.splitlines() if ln.lstrip().startswith(("[x]", "[!]"))][:4]}))
    assert "Traceback" not in text, text[-800:]
    assert res.returncode == 1, f"expected a refusal (rc 1), got rc {res.returncode}\n" + text[-600:]
    assert len(named) == 1, f"expected the entry named once, got {len(named)}"
    assert after == before, "state changed on a refusal"


@pytest.mark.parametrize("kind", ["remote", "local"])
def test_AL_legacy_row_no_exec_status_refuses(tmp_path, kind):
    """A legacy lock row (no exec_status) whose package still ships hooks; the sidecar is gone: uninstall refuses."""
    world, tree, repository, project, dep, first = _setup(tmp_path, kind)
    assert first.returncode == 0, first.stdout + first.stderr
    lock_p = project / "apm.lock.yaml"
    doc = yaml.safe_load(lock_p.read_text())
    had = [r.pop("exec_status", "<absent>") for r in doc.get("dependencies", [])]
    lock_p.write_text(yaml.safe_dump(doc, sort_keys=False))
    (project / ".claude" / "apm-hooks.json").unlink()
    print("EVIDENCE " + json.dumps({"cell": f"AL-legacy-{kind}-seed", "exec_status_removed": had}))
    _uninstall_refuse_check(world, project, dep, f"AL-legacy-{kind}")


@pytest.mark.parametrize("kind", ["remote", "local"])
def test_AL_dropped_copy_deleted_refuses(tmp_path, kind):
    """The package dropped its hooks (APM removed the sidecar), then its installed copy was deleted from apm_modules:
    a missing copy counts as still shipping hooks, so uninstall refuses."""
    world, tree, repository, project, dep, first = _setup(tmp_path, kind)
    assert first.returncode == 0, first.stdout + first.stderr
    _forge(project, "canon_only_control")
    if kind == "remote":
        _pkg(repository.worktree, "1.1.0", hooks=False)
        world.repos.commit(repository, message="drop hooks")
        drop = world.apm(project, "update", "--yes", expect=None)
    else:
        _pkg(tree, "1.1.0", hooks=False)
        drop = world.apm(project, "install", "--no-policy", expect=None)
    assert drop.returncode == 0, drop.stdout + drop.stderr
    copies = [p for p in (project / "apm_modules").rglob("apm.yml") if "pkg" in str(p.parent)]
    for c in copies:
        shutil.rmtree(c.parent)
    print("EVIDENCE " + json.dumps({"cell": f"AL-dropcopy-{kind}-seed", "copies_deleted": [str(c.parent.relative_to(project)) for c in copies],
                                    "sidecar_exists": (project / ".claude" / "apm-hooks.json").exists()}))
    assert copies, "LIMITATION: no installed copy found"
    _uninstall_refuse_check(world, project, dep, f"AL-dropcopy-{kind}")
