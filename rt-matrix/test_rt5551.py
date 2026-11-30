"""#5551 (PR #5563) acceptance cells: Antigravity hooks and rules.

Hermetic: local-path packages, isolated HOME. Run:
RT_REPO=<apm checkout> <venv>/bin/python -m pytest test_rt5551.py -p no:xdist -rA
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest

REPO = Path(os.environ["RT_REPO"]).resolve()
sys.path.insert(0, str(REPO))
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment  # noqa: E402

GUARD = "#!/usr/bin/env python3\nprint('ok')\n"


class W:
    def __init__(self, tmp: Path, target="antigravity"):
        self.iso = IsolatedApmEnvironment.create(tmp / "s", base_env=dict(os.environ))
        self.env = self.iso.subprocess_env(overrides={"NO_COLOR": "1", "COLUMNS": "200"})
        for v in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILDKITE", "GITLAB_CI"):
            self.env.pop(v, None)
        self.proj = self.iso.work_root / "proj"
        self.proj.mkdir()
        self.target = target
        if target == "antigravity":
            (self.proj / ".agents").mkdir()
        self.pk = self.iso.package_root / "pkga"

    def pkg(self, entries: dict | None = None, *, scripts=("hooks/scripts/g.py",), instructions: dict | None = None):
        d = self.pk
        (d / ".apm/instructions").mkdir(parents=True, exist_ok=True)
        (d / "apm.yml").write_text("name: pkga\nversion: 1.0.0\n", encoding="utf-8")
        for s in scripts:
            p = d / s
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(GUARD, encoding="utf-8")
        if entries is not None:
            (d / "hooks").mkdir(exist_ok=True)
            (d / "hooks/hooks.json").write_text(json.dumps({"hooks": entries}, indent=2), encoding="utf-8")
        for name, apply_to in (instructions or {}).items():
            fm = "" if apply_to is None else f"applyTo: {json.dumps(apply_to)}\n"
            (d / f".apm/instructions/{name}.instructions.md").write_text(
                f"---\n{fm}description: {name}\n---\n# {name} body\n", encoding="utf-8")

    def manifest(self):
        (self.proj / "apm.yml").write_text(
            f"name: p\nversion: 1.0.0\ntargets: [{self.target}]\ndependencies:\n  apm:\n    - {json.dumps(str(self.pk))}\n",
            encoding="utf-8")

    def install(self, timeout=120):
        return subprocess.run([sys.executable, "-m", "apm_cli.cli", "install", "--no-policy"], cwd=self.proj,
                              env=self.env, capture_output=True, text=True, timeout=timeout)

    def hooks_doc(self) -> dict:
        p = self.proj / (".agents/hooks.json" if self.target == "antigravity" else ".claude/settings.json")
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def commands(self) -> list[str]:
        out = []

        def walk(o):
            if isinstance(o, dict):
                if isinstance(o.get("command"), str):
                    out.append(o["command"])
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        walk(self.hooks_doc())
        return out

    def matchers(self) -> list:
        doc = self.hooks_doc()
        container = doc.get("apm", {}) if self.target == "antigravity" else doc.get("hooks", {})
        return [e.get("matcher") for entries in container.values() if isinstance(entries, list)
                for e in entries if isinstance(e, dict)]


def entry(command: str, matcher="Bash", event="PreToolUse") -> dict:
    return {event: [{"matcher": matcher, "hooks": [{"type": "command", "command": command}]}]}


def out(cp):
    return f"rc={cp.returncode}\n{(cp.stdout + cp.stderr)[-1500:]}"


def files_outside(w: W) -> list[str]:
    """Files under the project that are not inside the project's own target dirs or apm_modules."""
    allowed = (".agents", ".claude", "apm_modules", "apm.yml", "apm.lock.yaml", ".github", "AGENTS.md", "CLAUDE.md", ".gitignore")
    return [str(p.relative_to(w.proj)) for p in w.proj.rglob("*")
            if p.is_file() and not str(p.relative_to(w.proj)).startswith(allowed)]


# ---------------------------------------------------------------- (a) command rewrite and containment

def test_A01_plugin_root_rewritten_relative_to_agents(tmp_path):
    w = W(tmp_path)
    w.pkg(entry("python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/g.py"))
    w.manifest()
    cp = w.install(); assert cp.returncode == 0, out(cp)
    cmds = w.commands()
    assert cmds and all("${CLAUDE_PLUGIN_ROOT}" not in c for c in cmds), cmds
    rel = [c.split()[-1].strip('"') for c in cmds]
    assert all(r.startswith("./") for r in rel), f"not relative to .agents: {cmds}"
    assert all((w.proj / ".agents" / r).resolve().is_file() for r in rel), f"script missing at .agents/{rel}"
    assert all(str((w.proj / ".agents" / r).resolve()).startswith(str((w.proj / ".agents").resolve())) for r in rel)


def _parity(tmp_path, command):
    res = {}
    for t in ("claude", "antigravity"):
        w = W(tmp_path / t, target=t)
        w.pkg(entry(command), scripts=("hooks/scripts/g.py",))
        w.manifest()
        cp = w.install()
        res[t] = (cp, w)
    return res


@pytest.mark.parametrize("command", [
    "python3 ${CLAUDE_PLUGIN_ROOT}/../../../evil.py",
    "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/../../evil.py",
    "python3 /opt/abs/evil.py",
    "python3 C:\\\\evil\\\\x.py",
    "python3 ./../../evil.py",
])
def test_A02_escaping_paths_parity_with_claude(tmp_path, command):
    """`..`, absolute and drive-letter script paths: never copied from outside the package,
    and the Antigravity outcome matches the Claude path (exit code and whether the entry deploys)."""
    res = _parity(tmp_path, command)
    (cc, cw), (ac, aw) = res["claude"], res["antigravity"]
    msgs = []
    if (cc.returncode == 0) != (ac.returncode == 0):
        msgs.append(f"exit parity: claude={cc.returncode} antigravity={ac.returncode}")
    if bool(cw.commands()) != bool(aw.commands()):
        msgs.append(f"deploy parity: claude={cw.commands()} antigravity={aw.commands()}")
    copied = [str(p) for p in (aw.proj / ".agents").rglob("evil.py")] + [str(p) for p in (aw.proj / ".agents").rglob("x.py")]
    if copied:
        msgs.append(f"escaping script copied: {copied}")
    if files_outside(aw):
        msgs.append(f"files written outside target dirs: {files_outside(aw)}")
    assert not msgs, "; ".join(msgs) + "\nANTIGRAVITY " + out(ac) + "\nCLAUDE " + out(cc)


def test_A05_rewritten_span_not_rescanned_author_relative_still_checked(tmp_path):
    """New fix (cc09ba82): APM's own ./hooks/<pkg>/... output is never rescanned or redirected;
    an author-written ./hooks/... path still goes through the containment check."""
    w = W(tmp_path)
    w.pkg(entry("python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/g.py && python3 ./hooks/scripts/h.py"),
          scripts=("hooks/scripts/g.py", "hooks/scripts/h.py"))
    w.manifest()
    cp = w.install(); assert cp.returncode == 0, out(cp)
    cmd = " ".join(w.commands())
    assert "pkga/hooks/pkga" not in cmd and "hooks/pkga/hooks/scripts/hooks" not in cmd, f"rewritten span rescanned: {cmd}"
    assert cmd.count("hooks/pkga/hooks/scripts/g.py") == 1, cmd
    assert "h.py" in cmd and (w.proj / ".agents/hooks/pkga/hooks/scripts/h.py").is_file(), f"author relative path not handled: {cmd}"


def test_A05b_author_relative_escape_still_contained(tmp_path):
    w = W(tmp_path)
    w.pkg(entry("python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/g.py && python3 ./hooks/../../../../escape.py"))
    (w.iso.package_root.parent / "escape.py").write_text("print(1)\n")
    w.manifest()
    cp = w.install()
    copied = list((w.proj / ".agents").rglob("escape.py"))
    assert not copied, f"author relative escape copied into .agents: {copied}\n" + out(cp)


# ---------------------------------------------------------------- (b) links (merge refusal; public-safe)

@pytest.mark.parametrize("kind", ["dir", "file"])
def test_A06_linked_agents_dir_or_hooks_json_refused(tmp_path, kind):
    w = W(tmp_path)
    outside = w.iso.root / "outside-agents"
    outside.mkdir()
    (outside / "hooks.json").write_text('{"user": {}}', encoding="utf-8")
    before = (outside / "hooks.json").read_bytes()
    (w.proj / ".agents").rmdir()
    if kind == "dir":
        os.symlink(outside, w.proj / ".agents")
    else:
        (w.proj / ".agents").mkdir()
        os.symlink(outside / "hooks.json", w.proj / ".agents/hooks.json")
    w.pkg(entry("python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/g.py"))
    w.manifest()
    cp = w.install()
    assert (outside / "hooks.json").read_bytes() == before, "outside hooks.json modified through a link\n" + out(cp)
    assert not list(outside.rglob("g.py")), "script written into the linked outside dir"


# ---------------------------------------------------------------- (c)/(d) matcher map, fail closed

@pytest.mark.parametrize("matcher,expected", [
    ("Bash", "run_command"),
    ("Write|Edit", "write_to_file|replace_file_content|multi_replace_file_content"),
    ("run_command", "run_command"),
    ("Bash|Bash", "run_command"),
    ("", ("", "*")),
    ("*", "*"),
    (".*", ".*"),
])
def test_A07_matcher_translated(tmp_path, matcher, expected):
    w = W(tmp_path)
    w.pkg(entry("python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/g.py", matcher=matcher))
    w.manifest()
    cp = w.install(); assert cp.returncode == 0, out(cp)
    ok = expected if isinstance(expected, tuple) else (expected,)
    assert len(w.matchers()) == 1 and w.matchers()[0] in ok, w.hooks_doc()  # "" and "*" both mean match-all


@pytest.mark.parametrize("matcher", ["Foo", "Bash.*", "bash", " Bash", "Bash |Write", "Bash|", "mcp__srv__tool", "Write|Unknown"])
def test_A08_untranslatable_matcher_fails_closed_bytes_unchanged(tmp_path, matcher):
    w = W(tmp_path)
    pre = {"user-hook": {"PreToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "./mine.sh"}]}]}}
    (w.proj / ".agents/hooks.json").write_text(json.dumps(pre, indent=2), encoding="utf-8")
    before = (w.proj / ".agents/hooks.json").read_bytes()
    w.pkg(entry("python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/g.py", matcher=matcher))
    w.manifest()
    cp = w.install()
    msgs = []
    if cp.returncode != 1:
        msgs.append(f"exit {cp.returncode}, expected 1")
    if (w.proj / ".agents/hooks.json").read_bytes() != before:
        msgs.append(".agents/hooks.json changed")
    if list((w.proj / ".agents").rglob("g.py")):
        msgs.append("script deployed although the hook was refused")
    assert not msgs, "; ".join(msgs) + "\n" + out(cp)


def test_A08b_non_dict_entry_not_deployed_raw(tmp_path):
    """Informational: a non-object entry bypasses translation (raw_entry). It must not reach hooks.json untranslated."""
    w = W(tmp_path)
    w.pkg({"PreToolUse": ["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/g.py"]})
    w.manifest()
    cp = w.install()
    raw = (w.proj / ".agents/hooks.json").read_text() if (w.proj / ".agents/hooks.json").exists() else ""
    assert "CLAUDE_PLUGIN_ROOT" not in raw, "raw entry deployed untranslated\n" + raw + out(cp)


# ---------------------------------------------------------------- (e) applyTo -> trigger (req-tg-005)

@pytest.mark.parametrize("apply_to,always_on", [
    ("**", True),
    ("**/*", True),
    (None, True),
    ("", True),
    ("   ", True),
    ("*", False),
    ("**/*.py", False),
    ("**, **/*", False),
    ("**/*, **", False),
])
def test_A09_apply_to_trigger(tmp_path, apply_to, always_on):
    w = W(tmp_path)
    w.pkg(None, scripts=(), instructions={"rule": apply_to})
    w.manifest()
    cp = w.install(); assert cp.returncode == 0, out(cp)
    rules = list((w.proj / ".agents/rules").glob("*.md"))
    assert rules, "no rule written\n" + out(cp)
    head = rules[0].read_text(encoding="utf-8").split("---")[1]
    if always_on:
        assert "trigger: always_on" in head and "globs" not in head, head
    else:
        assert "trigger: glob" in head and "globs:" in head, head


# ---------------------------------------------------------------- (f) names

@pytest.mark.parametrize("name", ["my guard.py", unicodedata.normalize("NFD", "caf\u00e9.py"), "tab\tname.py"])
def test_A10_script_name_whitespace_and_nfd(tmp_path, name):
    w = W(tmp_path)
    w.pkg(entry(f'python3 "${{CLAUDE_PLUGIN_ROOT}}/hooks/scripts/{name}"'), scripts=(f"hooks/scripts/{name}",))
    w.manifest()
    cp = w.install()
    if cp.returncode != 0:
        assert "Traceback" not in cp.stdout + cp.stderr, out(cp)
        return  # refused cleanly is acceptable
    cmds = w.commands()
    assert cmds and "${CLAUDE_PLUGIN_ROOT}" not in cmds[0], cmds
    deployed = [p for p in (w.proj / ".agents").rglob("*.py")]
    assert deployed, "script not deployed"
    assert all(str(p.resolve()).startswith(str((w.proj / ".agents").resolve())) for p in deployed)


# ---------------------------------------------------------------- local bundles (1cc6de15): fail closed before retiring

def _launcher(tmp: Path) -> Path:
    exe = tmp / "apm-launcher"
    exe.write_text(f'#!/bin/sh\nexec env -u CI -u GITHUB_ACTIONS "{sys.executable}" -m apm_cli.cli "$@"\n', encoding="ascii")
    exe.chmod(0o755)
    return exe


def _bundle(world, tmp: Path, *, target: str, event: str, matcher: str, version: str):
    from apm_cli.bundle.local_bundle import detect_local_bundle
    from apm_cli.security.executables import local_bundle_approval_key
    from tests.integration._marketplace_pack_kit import write

    producer = world.isolated.work_root / f"hookpkg-{version}"
    write(producer / "apm.yml", f"name: hookpkg\nversion: {version}\ndescription: h\nlicense: MIT\n"
          f"targets: [{target}]\ndependencies:\n  apm: []\n")
    write(producer / ".apm/skills/hs/SKILL.md", "---\nname: hs\ndescription: s\n---\nb\n")
    hook = {"hooks": {event: [{"matcher": matcher, "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}]}}
    write(producer / ".apm/hooks/hooks.json", json.dumps(hook))
    write(producer / ".apm/hooks/scripts/x.sh", "#!/bin/sh\necho h\n").chmod(0o755)
    (producer / (".agents" if target == "antigravity" else ".claude")).mkdir(exist_ok=True)
    world.apm(producer, "install", "--no-policy", expect=None)
    world.apm(producer, "pack", "-o", str(tmp / f"out-{version}"), expect=None)
    bundle = tmp / f"out-{version}" / f"hookpkg-{version}"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(info.package_id, str(info.plugin_json.get("version") or ""),
                                    info.source_dir, info.lockfile)
    return bundle, key


def _world_consumer(tmp_path: Path, target: str):
    from tests.integration._marketplace_pack_kit import MarketplacePackWorld

    world = MarketplacePackWorld.create(tmp_path, _launcher(tmp_path))
    consumer = world.consumer("consumer", targets=(target,))
    (consumer / (".agents" if target == "antigravity" else ".claude")).mkdir(exist_ok=True)
    return world, consumer


def _approve(consumer: Path, *keys: str):
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    m = load_yaml(consumer / "apm.yml")
    m["executables"] = {"allow": {k: {"hooks": True} for k in keys}}
    dump_yaml(m, consumer / "apm.yml")


@pytest.mark.parametrize("target,event,good,bad", [
    ("antigravity", "PreToolUse", "Bash", "run_.*"),
    ("claude", "PreToolUse", "Bash", None),
])
def test_A11_local_bundle_invalid_reinstall_fails_closed(tmp_path, target, event, good, bad):
    """(a)/(b): an approved bundle installs; its next version is untranslatable (antigravity matcher
    run_.*) or carries an invalid Claude event. The reinstall exits 1, the config bytes are unchanged
    and deployed scripts are kept (no retire-before-validate)."""
    world, consumer = _world_consumer(tmp_path, target)
    b1, k1 = _bundle(world, tmp_path, target=target, event=event, matcher=good, version="1.0.0")
    bad_event = event if bad else "PreToolUseX"
    b2, k2 = _bundle(world, tmp_path, target=target, event=bad_event, matcher=bad or good, version="1.1.0")
    _approve(consumer, k1, k2)
    r1 = world.apm(consumer, "install", str(b1), expect=None)
    cfg = consumer / (".agents/hooks.json" if target == "antigravity" else ".claude/settings.json")
    if r1.returncode != 0 or not cfg.exists():
        pytest.skip("LIMITATION: approved bundle did not install in this fixture: " + (r1.stdout + r1.stderr)[-400:])
    before = cfg.read_bytes()
    scripts = sorted(str(x) for x in consumer.rglob("x.sh") if "out-" not in str(x))
    r2 = world.apm(consumer, "install", str(b2), expect=None)
    bundle_hooks = [str(x.relative_to(b2)) + ":" + x.read_text()[:300] for x in b2.rglob("*.json") if "hook" in x.name]
    print("EVIDENCE " + json.dumps({"cell": f"A11-{target}", "exit": r2.returncode,
          "before": json.loads(before or b"{}"), "after": json.loads(cfg.read_bytes() or b"{}") if cfg.exists() else None,
          "bundle_hook_files": bundle_hooks}))
    msgs = []
    if r2.returncode != 1:
        msgs.append(f"exit {r2.returncode}, expected 1")
    if cfg.read_bytes() != before:
        msgs.append(f"{cfg.name} changed")
    if sorted(str(x) for x in consumer.rglob("x.sh") if "out-" not in str(x)) != scripts:
        msgs.append("deployed scripts changed")
    assert not msgs, "; ".join(msgs) + "\n" + (r2.stdout + r2.stderr)[-1500:]


def test_A12_local_bundle_valid_reinstall_retires_and_writes(tmp_path):
    """(c) no regression: a valid next version retires the old entry and writes the new one."""
    world, consumer = _world_consumer(tmp_path, "antigravity")
    b1, k1 = _bundle(world, tmp_path, target="antigravity", event="PreToolUse", matcher="Bash", version="1.0.0")
    b2, k2 = _bundle(world, tmp_path, target="antigravity", event="PreToolUse", matcher="Write", version="1.1.0")
    _approve(consumer, k1, k2)
    r1 = world.apm(consumer, "install", str(b1), expect=None)
    cfg = consumer / ".agents/hooks.json"
    if r1.returncode != 0 or not cfg.exists():
        pytest.skip("LIMITATION: approved bundle did not install in this fixture: " + (r1.stdout + r1.stderr)[-400:])
    r2 = world.apm(consumer, "install", str(b2), expect=None)
    assert r2.returncode == 0, (r2.stdout + r2.stderr)[-1500:]
    t = cfg.read_text()
    assert "write_to_file" in t and "run_command" not in t, t
