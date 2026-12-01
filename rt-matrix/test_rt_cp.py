"""#5706 (B2a) review threads, one behavioural row each (QL 08:3x). Head-only; offline local git origins."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest
import yaml
from test_rt_sm import (
    APM,
    CATALOG,
    HOST,
    PACKED,
    SUBDIR,
    _catalog,
    _deps,
    _files,
    _lock_rows,
    _seed,
    _set_entry,
    _text,
    _world,
)
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    remote_url,
    skill_md,
    write,
)

REPLACE_SCHEMA = "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"


def _ev(cell, **kw):
    print("EVIDENCE " + json.dumps({"cell": cell, **kw}, default=str))


def _add_rewrite(world, repo_name: str, remote: str):
    repository = next(r for r, url in world.rewrites if url == remote_url(repo_name))
    n = int(world.env.get("GIT_CONFIG_COUNT", "0"))
    world.env[f"GIT_CONFIG_KEY_{n}"] = f"url.{repository.file_url}/.insteadOf"
    world.env[f"GIT_CONFIG_VALUE_{n}"] = remote
    world.env["GIT_CONFIG_COUNT"] = str(n + 1)


def _inject(world, tmp_path: Path, mode: str):
    """sitecustomize: LockFile.write raises once apm.yml names the migrated subdirectory (after consent)."""
    d = tmp_path / "inject"
    d.mkdir(exist_ok=True)
    prior = [p for p in world.env.get("PYTHONPATH", "").split(os.pathsep) if p]
    chain = "".join(
        f"_p = {str(Path(p) / 'sitecustomize.py')!r}\n"
        "import os as _o\n"
        "if _o.path.isfile(_p):\n"
        "    exec(compile(open(_p).read(), _p, 'exec'), {'__name__': 'sitecustomize_chain'})\n"
        for p in prior)
    (d / "sitecustomize.py").write_text(chain + f'''
import os, pathlib
import apm_cli.deps.lockfile as _lf
_orig = _lf.LockFile.write
def _w(self, *a, **k):
    try:
        txt = pathlib.Path("apm.yml").read_text(encoding="utf-8")
    except OSError:
        txt = ""
    if {SUBDIR!r} in txt:
        if {mode!r} == "systemexit":
            raise SystemExit(1)
        raise OSError(28, "No space left on device (injected)")
    return _orig(self, *a, **k)
_lf.LockFile.write = _w
''', encoding="utf-8")
    world.env["PYTHONPATH"] = os.pathsep.join([str(d), *prior])


# ---------------------------------------------------------------- 1. retired root vs replacement-bound descendant

@pytest.mark.parametrize("named", [True, False])
def test_CP1_retired_root_replacement_bound_descendant(tmp_path, named):
    world = MarketplacePackWorld.create(tmp_path, APM)
    dep = world.isolated.package_root / "dep"
    write(dep / "apm.yml", "name: dep\nversion: 1.0.0\ndescription: d\n")
    write(dep / ".apm" / "skills" / "dep-skill" / "SKILL.md", skill_md("dep-skill"))
    world.publish("dep", dep)
    tree = world.isolated.package_root / "market"
    write(tree / "apm.yml", f"name: market\nversion: 1.0.0\ndescription: root\ndependencies:\n  apm:\n    - git: {remote_url('dep')}\n")
    write(tree / ".apm" / "skills" / "root-skill" / "SKILL.md", skill_md("root-skill"))
    write(tree / SUBDIR / "apm.yml", "name: tool\nversion: 1.0.0\ndescription: d\n")
    write(tree / SUBDIR / ".apm" / "skills" / "tool-skill" / "SKILL.md", skill_md("tool-skill"))
    write(tree / CATALOG, _catalog({"source": "github", "repo": PACKED}))
    repository, _ = world.publish("market", tree)
    local = world.isolated.package_root / "dep-local"
    write(local / "apm.yml", "name: dep\nversion: 1.0.0\ndescription: local\n")
    write(local / ".apm" / "skills" / "dep-local-skill" / "SKILL.md", skill_md("dep-local-skill"))
    for n in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        world.env[n] = "http://127.0.0.1:9"
    project = world.consumer("p", targets=("copilot",))
    doc = yaml.safe_load((project / "apm.yml").read_text())
    doc = {"$schema": REPLACE_SCHEMA, **doc,
           "replace": [{"for": {"git": remote_url("dep")}, "with": {"path": str(local)}}]}
    (project / "apm.yml").write_text(yaml.safe_dump(doc, sort_keys=False))
    world.apm(project, "marketplace", "add", remote_url("market"), "--name", "mk", "--path", CATALOG)
    seed = world.apm(project, "install", "tool@mk", expect=None)
    lock0 = yaml.safe_load((project / "apm.lock.yaml").read_text()) if (project / "apm.lock.yaml").exists() else {}
    rows0 = {d.get("repo_url"): d for d in (lock0 or {}).get("dependencies", [])}
    has_repl = any(d.get("replacement") for d in rows0.values())
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR})
    res = world.apm(project, "update", "--yes", *(["tool@mk"] if named else []), expect=None)
    if named and "not found in apm.yml" in _text(res):
        res = world.apm(project, "update", "--yes", "acme/market", expect=None)
    lock1 = yaml.safe_load((project / "apm.lock.yaml").read_text()) or {}
    rows = lock1.get("dependencies", [])
    keys = {(d.get("repo_url"), d.get("virtual_path")) for d in rows}
    idents = [str(d.get("repo_url")) + (f"/{d['virtual_path']}" if d.get("virtual_path") else "") for d in rows]
    dangling = [(d.get("repo_url"), d.get("resolved_by")) for d in rows
                if d.get("resolved_by") and not any(str(d["resolved_by"]).rstrip("/").removesuffix(".git").endswith(i)
                                                    for i in idents)]
    _ev(f"CP1-replacement-descendant-{'named' if named else 'full'}",
        seed_rows=[{k: d.get(k) for k in ("repo_url", "virtual_path", "resolved_by", "depth")} for d in rows0.values()],
        seed_exit=seed.returncode, seed_has_replacement=has_repl, exit=res.returncode,
        lock_keys=sorted(map(str, keys)),
        rows=[{k: d.get(k) for k in ("repo_url", "virtual_path", "resolved_by", "depth")} for d in rows],
        dangling=dangling, migrating="Migrating tool@mk" in _text(res), tail=_text(res).strip().splitlines()[-2:],
        errors=[ln.strip()[:400] for ln in _text(res).splitlines() if ln.lstrip().startswith(("[x]", "+-", "Error"))][:6])
    if seed.returncode != 0 or not has_repl:
        pytest.skip("LIMITATION: could not seed a replacement-bound descendant: " + _text(seed)[-300:])
    assert not dangling, f"REAL: child row(s) left pointing at a removed parent: {dangling}"
    assert "absent from the lockfile" not in _text(res), "REAL: the retired root was dropped under a replacement-bound child (lock generation refused)"
    assert res.returncode == 0, "update failed: " + _text(res)[-500:]


# ---------------------------------------------------------------- 2. scalar ssh entry migrated to https

def test_CP2_scalar_ssh_entry_keeps_transport(tmp_path):
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    ssh = f"ssh://alice@{HOST}/acme/market"
    for form in (ssh, ssh + ".git"):
        _add_rewrite(world, "market", form)
    text = (base / "apm.yml").read_text()
    new = []
    for line in text.splitlines(keepends=True):
        if "git:" in line and "acme/market" in line:
            new.append(line[: line.index("-")] + f"- {ssh}#main\n")
        else:
            new.append(line)
    (base / "apm.yml").write_text("".join(new))
    pre = world.apm(project, "install", expect=None)
    before = (base / "apm.yml").read_bytes()
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR})
    res = world.apm(project, "update", "--yes", expect=None)
    after = (base / "apm.yml").read_bytes()
    nxt = world.apm(project, "install", "--verbose", expect=None)
    urls = sorted({w for w in _text(nxt).split() if "://" in w and HOST in w})[:6]
    entry = [ln for ln in after.decode().splitlines() if "acme/market" in ln or "path:" in ln or "ref:" in ln]
    _ev("CP2-ssh-scalar", pre_exit=pre.returncode, exit=res.returncode, before=before.decode(), entry_after=entry,
        next_exit=nxt.returncode, next_urls=urls, migrating="Migrating tool@mk" in _text(res),
        tail=_text(res).strip().splitlines()[-2:])
    assert b"ssh://alice@" in before, "pre-install rewrote the scalar: " + before.decode()
    assert res.returncode == 0 and after != before, "NO-MIGRATION (evidence): " + _text(res)[-900:] + " || pre: " + _text(pre)[-400:]
    assert b"ssh://alice@" in after, f"REAL: the migrated entry dropped the ssh transport and user: {entry}"


# ---------------------------------------------------------------- 3. path '.' accepted as root?

@pytest.mark.parametrize("key,source", [
    ("path_dot", {"path": "."}), ("subdir_dot", {"subdir": "."}),
    ("path_pct2e", {"path": "%2e"}), ("path_inner_dot", {"path": "packages/./tool"}),
])
def test_CP3_dot_path(tmp_path, key, source):
    world, repository = _world(tmp_path)
    project = world.consumer("p", targets=("copilot",))
    _set_entry(world, repository, {"source": "github", "repo": PACKED, **source})
    world.apm(project, "marketplace", "add", remote_url("market"), "--name", "mk", "--path", CATALOG)
    res = world.apm(project, "install", "tool@mk", expect=None)
    skills = sorted({p.parent.name for p in project.rglob("SKILL.md") if "apm_modules" not in p.parts})
    lines = [ln.strip()[:220] for ln in _text(res).splitlines() if ln.lstrip().startswith(("[x]", "[!]", "+-"))
             and ("tool" in ln or "path" in ln.lower())]
    _ev(f"CP3-{key}", exit=res.returncode, skills=skills, lock_rows=_lock_rows(project), lines=lines[:3])
    if key in ("path_pct2e", "path_inner_dot"):
        assert res.returncode != 0, f"control: {source} was accepted"
    else:
        assert res.returncode != 0, f"REAL: {source} accepted as the repository root (skills {skills})"


# ---------------------------------------------------------------- 4. crash after consent, before lock commit

@pytest.mark.parametrize("mode", ["systemexit", "oserror", "sigkill"])
def test_CP4_crash_after_consent_before_lock(tmp_path, mode):
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    before = _files(base)
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR})
    if mode == "sigkill":
        p = subprocess.Popen([str(APM), "update", "--yes"], cwd=project, env=world.env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        sent = False
        t0 = time.time()
        while p.poll() is None and time.time() - t0 < 180:
            if (base / "apm.yml").read_bytes() != before["apm.yml"]:
                p.send_signal(signal.SIGKILL)
                sent = True
                break
            time.sleep(0.002)
        out, _ = p.communicate(timeout=60)
        rc = p.returncode
    else:
        _inject(world, tmp_path, mode)
        res = world.apm(project, "update", "--yes", expect=None)
        rc, out, sent = res.returncode, _text(res), True
    after = _files(base)
    yml_migrated = SUBDIR.encode() in after["apm.yml"]
    rows = _lock_rows(base)
    lock_root = any(tuple(r) == ("acme/market", None) for r in rows or [])
    _ev(f"CP4-{mode}", exit=rc, sent=sent, apm_yml_migrated=yml_migrated, lock_rows=rows,
        lock_unchanged=after["apm.lock.yaml"] == before["apm.lock.yaml"], tail=out.strip().splitlines()[-2:])
    if not sent:
        pytest.skip("LIMITATION: apm.yml never changed")
    assert rc != 0
    if mode == "sigkill":
        for ci_var in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILDKITE", "GITLAB_CI"):
            world.env.pop(ci_var, None)  # a CI runner makes a bare install --frozen
        nxt = world.apm(project, "install", expect=None)
        y2 = SUBDIR.encode() in (base / "apm.yml").read_bytes()
        rows2 = _lock_rows(base) or []
        sub2 = any(r[1] == SUBDIR for r in rows2)
        root2 = any(tuple(r) == ("acme/market", None) for r in rows2)
        _ev(f"CP4-{mode}-recovery", exit=nxt.returncode, apm_yml_migrated=y2, lock_rows=rows2,
            tail=_text(nxt).strip().splitlines()[-2:])
        assert nxt.returncode == 0, "next command did not recover: " + _text(nxt)[-400:]
        assert (y2 and sub2 and not root2) or (not y2 and root2 and not sub2), \
            f"REAL: inconsistent after the next command: apm.yml migrated={y2}, lock={rows2}"
        return
    assert not (yml_migrated and lock_root), "REAL: apm.yml names the subdirectory while the lock names the root"


# ---------------------------------------------------------------- 5. symlinked apm.yml + failure after consent

@pytest.mark.parametrize("mode", ["oserror", "systemexit"])
def test_CP5_symlinked_manifest_restore(tmp_path, mode):
    world, repository = _world(tmp_path)
    project, base = _seed(world)
    real = tmp_path / "real-manifest"
    real.mkdir()
    target = real / "apm.yml"
    target.write_bytes((project / "apm.yml").read_bytes())
    (project / "apm.yml").unlink()
    (project / "apm.yml").symlink_to(target)
    original = target.read_bytes()
    _set_entry(world, repository, {"source": "github", "repo": PACKED, "subdir": SUBDIR})
    _inject(world, tmp_path, mode)
    res = world.apm(project, "update", "--yes", expect=None)
    link = project / "apm.yml"
    _ev(f"CP5-{mode}", exit=res.returncode, still_link=link.is_symlink(),
        referent_identical=target.read_bytes() == original, referent_migrated=SUBDIR.encode() in target.read_bytes(),
        project_file_migrated=(not link.is_symlink()) and SUBDIR.encode() in link.read_bytes(),
        tail=_text(res).strip().splitlines()[-2:])
    assert res.returncode != 0
    assert link.is_symlink(), "REAL: the symlinked apm.yml was replaced by a regular file"
    assert target.read_bytes() == original, "REAL: the referent was left migrated"


# ---------------------------------------------------------------- 6. scalar https entry with a port

@pytest.mark.parametrize("decl", ["scalar", "mapping_control", "noport_url_control"])
def test_CP6_scalar_with_port(tmp_path, decl):
    world, repository = _world(tmp_path)
    ported = f"https://{HOST}:8443/acme/market" if decl != "noport_url_control" else remote_url("market").removesuffix(".git")
    if decl != "noport_url_control":
        for form in (ported, ported + ".git"):
            _add_rewrite(world, "market", form)
    _set_entry(world, repository, {"source": "url", "url": ported + ".git"})
    project = world.consumer("p", targets=("copilot",))
    world.apm(project, "marketplace", "add", remote_url("market"), "--name", "mk", "--path", CATALOG)
    seed = world.apm(project, "install", "tool@mk", expect=None)
    text = (project / "apm.yml").read_text()
    new = [(ln[: ln.index("-")] + f"- {ported}\n") if ("git:" in ln and "acme/market" in ln) else ln
           for ln in text.splitlines(keepends=True)]
    if decl in ("scalar",):
        (project / "apm.yml").write_text("".join(new))
    before = _files(project)
    _set_entry(world, repository, {"source": "url", "url": ported + ".git", "subdir": SUBDIR})
    res = world.apm(project, "update", "--yes", expect=None)
    after = _files(project)
    out = _text(res)
    _ev(f"CP6-port-{decl}", decl_before=before["apm.yml"].decode(), entry_lines=[ln for ln in out.splitlines() if "tool@mk" in ln][:3], seed_exit=seed.returncode, seed_rows=_lock_rows(project), exit=res.returncode,
        found0="found 0" in out, migrating="Migrating tool@mk" in out, apm_yml_changed=after["apm.yml"] != before["apm.yml"],
        deps_after=_deps(project), tail=out.strip().splitlines()[-3:])
    if seed.returncode != 0:
        pytest.skip("LIMITATION: could not seed a ported root: " + _text(seed)[-300:])
    assert "found 0" not in out, "REAL: the ported scalar root aborted the update with 0 matching entries"
    named = [ln for ln in out.splitlines() if "tool@mk" in ln and "Restored marketplace provenance" not in ln
             and ln.lstrip().startswith(("[i]", "[!]", "[x]"))]
    assert "Migrating tool@mk" in out or named, "the ported root was neither migrated nor named"


@pytest.mark.parametrize("value", ["ssh://alice@git.example.invalid/acme/market#main",
                                   "ssh://alice@git.example.invalid:2222/acme/market.git#main",
                                   "git@git.example.invalid:acme/market.git"])
def test_CP2u_writer_scalar_transport(value):
    """Writer-level row (the SSH clone cannot be faked offline through the kit): what the migration writes for an
    SSH scalar root, and the URL the next resolve would use."""
    from apm_cli.marketplace.subdir_migration import SubdirMigration, rewrite_manifest_text
    from apm_cli.models.dependency.reference import DependencyReference
    text = f"name: p\nversion: 0.1.0\ndependencies:\n  apm:\n    - {value}\n"
    old_key = DependencyReference.parse(value).get_unique_key()
    try:
        out = rewrite_manifest_text(text, [SubdirMigration(old_key, "packages/tool", "tool", "mk", None)])
        err = None
    except Exception as e:  # noqa: BLE001
        out, err = text, repr(e)[:300]
    doc = yaml.safe_load(out)
    entry = doc["dependencies"]["apm"][0]
    git = entry.get("git") if isinstance(entry, dict) else entry
    nxt = DependencyReference.parse(git) if isinstance(entry, dict) else None
    _ev(f"CP2u-{value.split('@')[0][:6]}", value=value, old_key=old_key, error=err, written=out.splitlines()[4:],
        next_scheme=(str(git).split("://")[0] if "://" in str(git) else "scp"),
        next_user_kept="alice@" in str(git) or str(git).startswith("git@"),
        next_port=getattr(nxt, "port", None), next_ref=entry.get("ref") if isinstance(entry, dict) else None)
    assert err is None, err
    assert ("alice@" in str(git)) or str(git).startswith("git@"), f"REAL: user/transport dropped: {value} -> {git}"
    assert not str(git).startswith("https://"), f"REAL: SSH scalar rewritten to HTTPS: {value} -> {git}"
