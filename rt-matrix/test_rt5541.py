"""#5541 red-team cells: a package manager owns what it wrote. Hermetic (local-path packages, isolated HOME).

Run: RT_REPO=<apm checkout> <venv>/bin/python -m pytest test_rt5541.py -p no:xdist -rA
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

GUARD = "#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n"


def hook_doc(events: dict[str, list[tuple[str, str]]]) -> dict:
    """events: {Event: [(matcher, script_rel), ...]} -> Claude-format hooks.json."""
    out = {}
    for ev, items in events.items():
        out[ev] = [
            {"matcher": m, "hooks": [{"type": "command", "command": f"python3 ${{CLAUDE_PLUGIN_ROOT}}/{s}"}]}
            for m, s in items
        ]
    return {"hooks": out}


class P:
    def __init__(self, tmp: Path):
        self.iso = IsolatedApmEnvironment.create(tmp / "s", base_env=dict(os.environ))
        self.env = self.iso.subprocess_env(overrides={"NO_COLOR": "1", "COLUMNS": "200"})
        for ci_var in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILDKITE", "GITLAB_CI"):
            self.env.pop(ci_var, None)  # a CI runner would switch install to implicit --frozen
        self.pk = self.iso.package_root
        self.proj = self.iso.work_root / "proj"
        self.proj.mkdir()

    def pkg(self, name: str, events: dict | None, *, version="1.0.0", filename="hooks-claude.json",
            skill=True, raw: dict | None = None) -> Path:
        d = self.pk / name
        (d / ".apm/skills/s1").mkdir(parents=True, exist_ok=True)
        (d / "apm.yml").write_text(f"name: {name}\nversion: {version}\n", encoding="utf-8")
        if skill:
            (d / ".apm/skills/s1/SKILL.md").write_text(f"---\nname: s1\ndescription: {name} skill\n---\nbody\n", encoding="utf-8")
        hooks = d / "hooks"
        if hooks.exists():
            import shutil

            shutil.rmtree(hooks)
        if events is not None or raw is not None:
            doc = raw if raw is not None else hook_doc(events)
            (hooks / "scripts").mkdir(parents=True)
            (hooks / filename).write_text(json.dumps(doc, indent=2), encoding="utf-8")
            for ev in (events or {}).values():
                for _, s in ev:
                    sp = d / s
                    sp.parent.mkdir(parents=True, exist_ok=True)
                    sp.write_text(GUARD, encoding="utf-8")
        return d

    def manifest(self, deps: list[str], targets=("claude",), root: Path | None = None):
        root = root or self.proj
        lines = ["name: proj", "version: 1.0.0", "targets: [" + ", ".join(targets) + "]", "dependencies:"]
        lines += ["  apm:"] + [f"    - {json.dumps(d)}" for d in deps] if deps else ["  apm: []"]
        root.mkdir(parents=True, exist_ok=True)
        (root / "apm.yml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def apm(self, *args, cwd: Path | None = None, timeout=180) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "apm_cli.cli", *args], cwd=cwd or self.proj,
                              env=self.env, capture_output=True, text=True, timeout=timeout)

    def install(self, *extra, cwd=None):
        cp = self.apm("install", "--no-policy", *extra, cwd=cwd)
        return cp

    @staticmethod
    def entries(path: Path) -> list[dict]:
        """Flatten every hook entry (any container) in a JSON config."""
        if not path.exists():
            return []
        doc = json.loads(path.read_text(encoding="utf-8"))
        out = []

        def walk(o):
            if isinstance(o, dict):
                if "hooks" in o and isinstance(o["hooks"], list) and ("matcher" in o or "type" not in o):
                    out.append(o)
                elif "command" in o or "bash" in o:
                    out.append(o)
                else:
                    for v in o.values():
                        walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(doc.get("hooks", doc.get("apm", doc)))
        return out

    @staticmethod
    def text(path: Path) -> str:
        return path.read_text(encoding="utf-8") if path.exists() else ""


def refs(text: str, needle: str) -> int:
    return text.count(needle)


def out(cp):
    return f"rc={cp.returncode}\n{(cp.stdout + cp.stderr)[-1800:]}"


# ------------------------------------------------------------------ claude core

def test_H01_hooks_dropped_entirely(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    cp = p.install(); assert cp.returncode == 0, out(cp)
    st = p.proj / ".claude/settings.json"; sc = p.proj / ".claude/apm-hooks.json"
    assert refs(p.text(st), "guard.py") == 1, p.text(st)
    p.pkg("pkga", None, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    cp2 = p.install(); assert cp2.returncode == 0, out(cp2)
    assert refs(p.text(st), "guard.py") == 0, "stale entry in settings.json\n" + p.text(st)
    assert refs(p.text(sc), "pkga") == 0, "stale entry in apm-hooks.json\n" + p.text(sc)
    assert (p.proj / ".claude/skills/s1/SKILL.md").exists(), "unrelated primitive removed"


def test_H02_cleanup_is_idempotent(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    p.pkg("pkga", None, version="1.1.0")
    p.install()
    st = p.proj / ".claude/settings.json"
    a = p.text(st)
    cp = p.install(); assert cp.returncode == 0, out(cp)
    assert p.text(st) == a, "second install changed settings.json"
    assert refs(a, "guard.py") == 0, "stale entry survives (see H01)"


def test_H03_one_event_dropped(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/pre.py")], "PostToolUse": [("Bash", "hooks/scripts/post.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    st = p.proj / ".claude/settings.json"
    assert refs(p.text(st), "pre.py") == 1 and refs(p.text(st), "post.py") == 1, p.text(st)
    p.pkg("pkga", {"PostToolUse": [("Bash", "hooks/scripts/post.py")]}, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    t = p.text(st)
    assert refs(t, "post.py") == 1, "kept event lost\n" + t
    assert refs(t, "pre.py") == 0, "dropped event leaks\n" + t
    assert "PreToolUse" not in json.loads(t).get("hooks", {}) or not json.loads(t)["hooks"]["PreToolUse"], t


def test_H04_matcher_changed(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    p.pkg("pkga", {"PreToolUse": [("Write|Edit", "hooks/scripts/guard.py")]}, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    ents = P.entries(p.proj / ".claude/settings.json")
    assert [e.get("matcher") for e in ents] == ["Write|Edit"], ents


def test_H05_script_renamed(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/old.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/new.py")]}, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    t = p.text(p.proj / ".claude/settings.json")
    assert refs(t, "old.py") == 0 and refs(t, "new.py") == 1, t


def test_H06_package_removed_control(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    p.manifest([])
    cp = p.install(); assert cp.returncode == 0, out(cp)
    assert refs(p.text(p.proj / ".claude/settings.json"), "guard.py") == 0


def test_H07_replaced_by_package_with_same_hook(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.pkg("pkgb", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    p.manifest(["../../packages/pkgb"])
    cp = p.install(); assert cp.returncode == 0, out(cp)
    t = p.text(p.proj / ".claude/settings.json"); sc = p.text(p.proj / ".claude/apm-hooks.json")
    assert refs(t, "guard.py") == 1, t
    assert "pkgb/hooks" in t and "pkga/hooks" not in t, t
    assert "pkga" not in sc, sc


def _seed_user_settings(p: P):
    st = p.proj / ".claude/settings.json"
    st.parent.mkdir(parents=True, exist_ok=True)
    user = {
        "permissions": {"allow": ["Bash(ls:*)"]},
        "env": {"FOO": "bar"},
        "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user-own"}]}],
                  "Stop": [{"hooks": [{"type": "command", "command": "echo user-stop"}]}]},
    }
    st.write_text(json.dumps(user, indent=2), encoding="utf-8")
    return st, user


def test_H08_user_entries_untouched(tmp_path):
    p = P(tmp_path)
    st, user = _seed_user_settings(p)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    p.pkg("pkga", None, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    doc = json.loads(p.text(st))
    assert doc["permissions"] == user["permissions"] and doc["env"] == user["env"], doc
    assert "user-own" in p.text(st) and "user-stop" in p.text(st), p.text(st)
    assert refs(p.text(st), "guard.py") == 0, "stale APM entry\n" + p.text(st)


def test_H09_user_entry_identical_to_apm_entry_survives(tmp_path):
    """User later copies the APM command verbatim as their own. Never delete what APM did not write."""
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    st = p.proj / ".claude/settings.json"
    doc = json.loads(p.text(st))
    apm_entry = doc["hooks"]["PreToolUse"][0]
    user_copy = json.loads(json.dumps(apm_entry))
    user_copy["hooks"][0]["command"] = user_copy["hooks"][0]["command"].replace("guard.py", "guard.py  ")
    doc["hooks"]["PreToolUse"].append(user_copy)
    st.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    p.pkg("pkga", None, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    assert refs(p.text(st), "guard.py  ") == 1, "user-authored entry deleted\n" + p.text(st)


def test_H10_hand_edited_apm_entry(tmp_path):
    """User edits APM's entry (adds timeout), then the package drops hooks.
    R5: the edited entry is NEVER deleted, and a warning names the file."""
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    st = p.proj / ".claude/settings.json"
    doc = json.loads(p.text(st))
    doc["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 30
    st.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    p.pkg("pkga", None, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    t = p.text(st)
    assert refs(t, "guard.py") == 1 and '"timeout": 30' in t, "user-edited entry deleted or altered\n" + t
    o = cp.stdout + cp.stderr
    assert "edited" in o.lower() and "settings.json" in o, "no warning naming the file for a kept edited entry\n" + out(cp)

def test_H11_shared_event_other_package_kept(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/a.py")]})
    p.pkg("pkgb", {"PreToolUse": [("Bash", "hooks/scripts/b.py")]})
    p.manifest(["../../packages/pkga", "../../packages/pkgb"])
    assert p.install().returncode == 0
    p.pkg("pkga", None, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    t = p.text(p.proj / ".claude/settings.json")
    assert refs(t, "b.py") == 1, "other package's entry lost\n" + t
    assert refs(t, "/a.py") == 0, "stale entry\n" + t


def test_H12_global_scope(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    apm_home = p.iso.config_root
    dep = str(p.pk / "pkga")
    p.manifest([dep], root=apm_home)
    cp = p.install("-g", cwd=p.iso.home); assert cp.returncode == 0, out(cp)
    st = p.iso.home / ".claude/settings.json"
    assert refs(p.text(st), "guard.py") == 1, p.text(st) + out(cp)
    p.pkg("pkga", None, version="1.1.0")
    cp = p.install("-g", cwd=p.iso.home); assert cp.returncode == 0, out(cp)
    assert refs(p.text(st), "guard.py") == 0, "stale global entry\n" + p.text(st)
    assert refs(p.text(p.iso.home / ".claude/apm-hooks.json"), "pkga") == 0


@pytest.mark.parametrize("target,root,fname", [
    ("cursor", ".cursor", "hooks.json"),
    ("codex", ".codex", "hooks.json"),
    ("gemini", ".gemini", "settings.json"),
    ("antigravity", ".agents", "hooks.json"),
    ("windsurf", ".windsurf", "hooks.json"),
])
def test_H13_other_merged_targets(tmp_path, target, root, fname):
    p = P(tmp_path)
    (p.proj / root).mkdir(parents=True)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]}, filename="hooks.json")
    p.manifest(["../../packages/pkga"], targets=(target,))
    cp = p.install(); assert cp.returncode == 0, out(cp)
    cfg = p.proj / root / fname
    if refs(p.text(cfg), "guard.py") == 0:
        pytest.skip(f"LIMITATION: {target} did not deploy the fixture hook (format/event); first install: {out(cp)[-400:]}")
    p.pkg("pkga", None, version="1.1.0", filename="hooks.json")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    assert refs(p.text(cfg), "guard.py") == 0, f"stale {target} entry\n" + p.text(cfg)
    assert refs(p.text(p.proj / root / "apm-hooks.json"), "pkga") == 0


def test_H14_copilot_file_hooks_control(tmp_path):
    p = P(tmp_path)
    (p.proj / ".github").mkdir()
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]}, filename="hooks.json")
    p.manifest(["../../packages/pkga"], targets=("copilot",))
    cp = p.install(); assert cp.returncode == 0, out(cp)
    before = [x for x in (p.proj / ".github").rglob("*") if x.is_file() and "guard" in x.read_text(errors="ignore")]
    if not before:
        pytest.skip("LIMITATION: copilot did not deploy fixture hook")
    p.pkg("pkga", None, version="1.1.0", filename="hooks.json")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    after = [x for x in (p.proj / ".github").rglob("*") if x.is_file() and "guard" in x.read_text(errors="ignore")]
    assert not after, f"stale copilot hook files: {after}"


def test_H15_uninstall_control(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    cp = p.apm("uninstall", "../../packages/pkga"); assert cp.returncode == 0, out(cp)
    assert refs(p.text(p.proj / ".claude/settings.json"), "guard.py") == 0


def test_H16_uninstall_after_hooks_dropped(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    p.pkg("pkga", None, version="1.1.0")
    p.install()
    cp = p.apm("uninstall", "../../packages/pkga"); assert cp.returncode == 0, out(cp)
    assert refs(p.text(p.proj / ".claude/settings.json"), "guard.py") == 0, p.text(p.proj / ".claude/settings.json")
    assert refs(p.text(p.proj / ".claude/apm-hooks.json"), "pkga") == 0


# ------------------------------------------------------------ special files and input classes

def test_H18_fifo_settings_no_hang(tmp_path):
    """FIFO at .claude/settings.json: fail closed, no hang. On a hang, dump the blocking stack
    (faulthandler) so the reader that blocked is named."""
    import signal
    import tempfile

    p = P(tmp_path)
    (p.proj / ".claude").mkdir()
    os.mkfifo(p.proj / ".claude/settings.json")
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    env = dict(p.env, PYTHONFAULTHANDLER="1")
    with tempfile.TemporaryFile("w+") as o:
        proc = subprocess.Popen([sys.executable, "-m", "apm_cli.cli", "install", "--no-policy"], cwd=p.proj,
                                env=env, stdout=o, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True)
        try:
            rc = proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.send_signal(signal.SIGABRT)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill(); proc.wait()
            o.seek(0)
            frames = [ln.strip() for ln in o.read().splitlines() if "apm_cli" in ln and "File" in ln]
            pytest.fail("install hangs on FIFO settings.json; blocking apm_cli frames (innermost first):\n" + "\n".join(frames[:12]))
    assert rc != 0 or (p.proj / ".claude/settings.json").is_fifo() is False
def test_H19_malformed_json_fail_closed(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    st = p.proj / ".claude/settings.json"
    bad = p.text(st).rstrip()[:-1] + ',"userKey": 1,}'  # trailing comma -> invalid JSON
    st.write_text(bad, encoding="utf-8")
    p.pkg("pkga", None, version="1.1.0")
    cp = p.install()
    assert p.text(st) == bad or cp.returncode != 0 and "userKey" in p.text(st), "malformed settings.json overwritten / data lost\n" + p.text(st)[:600] + out(cp)
    assert "userKey" in p.text(st), "user data lost"


def test_H20_case_folded_claude_dir(tmp_path):
    p = P(tmp_path)
    (p.proj / ".Claude").mkdir()
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    p.pkg("pkga", None, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    t = p.text(p.proj / ".claude/settings.json")
    assert refs(t, "guard.py") == 0, "stale entry (case-folded dir)\n" + t


def test_H21_sidecar_deleted_by_user(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    (p.proj / ".claude/apm-hooks.json").unlink()
    p.pkg("pkga", None, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    t = p.text(p.proj / ".claude/settings.json")
    assert refs(t, "guard.py") == 0 or "apm-hooks" in (cp.stdout + cp.stderr), "silent stale entry after sidecar loss\n" + t


def test_H22_whitespace_script_name(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/my guard.py")]})
    p.manifest(["../../packages/pkga"])
    cp = p.install(); assert cp.returncode == 0, out(cp)
    p.pkg("pkga", None, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    assert refs(p.text(p.proj / ".claude/settings.json"), "guard.py") == 0, p.text(p.proj / ".claude/settings.json")


def test_H23_nfd_package_dir_name(tmp_path):
    p = P(tmp_path)
    nfd = unicodedata.normalize("NFD", "caf\u00e9pkg")
    p.pkg(nfd, {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    nfc = unicodedata.normalize("NFC", "caf\u00e9pkg")
    p.manifest([f"../../packages/{nfc}"])
    cp = p.install()
    if cp.returncode != 0:
        pytest.skip("LIMITATION: NFC path to NFD dir not installable: " + out(cp)[-300:])
    p.pkg(nfd, None, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    assert refs(p.text(p.proj / ".claude/settings.json"), "guard.py") == 0, p.text(p.proj / ".claude/settings.json")


def test_H24_parent_dir_hooks_not_adopted(tmp_path):
    """Class 2: package drops hooks/, a sibling hooks/ in the PARENT dir must not be picked up."""
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    p.pkg("pkga", None, version="1.1.0")
    (p.pk / "hooks/scripts").mkdir(parents=True)
    (p.pk / "hooks/hooks-claude.json").write_text(json.dumps(hook_doc({"PreToolUse": [("Bash", "hooks/scripts/parent.py")]})))
    (p.pk / "hooks/scripts/parent.py").write_text(GUARD)
    cp = p.install(); assert cp.returncode == 0, out(cp)
    t = p.text(p.proj / ".claude/settings.json")
    assert "parent.py" not in t, "parent hooks adopted\n" + t
    assert refs(t, "guard.py") == 0, "stale entry\n" + t


def test_H26_frozen_after_drop(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest(["../../packages/pkga"])
    assert p.install().returncode == 0
    p.pkg("pkga", None, version="1.1.0")
    assert p.install().returncode == 0
    cp = p.install("--frozen")
    t = p.text(p.proj / ".claude/settings.json")
    assert refs(t, "guard.py") == 0, "stale entry after frozen replay\n" + t + out(cp)


def test_H03b_one_event_dropped_shared_with_other_package(tmp_path):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/pre.py")], "PostToolUse": [("Bash", "hooks/scripts/post.py")]})
    p.pkg("pkgb", {"PreToolUse": [("Bash", "hooks/scripts/b.py")]})
    p.manifest(["../../packages/pkga", "../../packages/pkgb"])
    assert p.install().returncode == 0
    p.pkg("pkga", {"PostToolUse": [("Bash", "hooks/scripts/post.py")]}, version="1.1.0")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    t = p.text(p.proj / ".claude/settings.json")
    assert refs(t, "post.py") == 1 and refs(t, "b.py") == 1, t
    assert refs(t, "pre.py") == 0, "dropped event leaks\n" + t


def test_H03c_one_event_dropped_cursor(tmp_path):
    p = P(tmp_path)
    (p.proj / ".cursor").mkdir(parents=True)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/pre.py")], "PostToolUse": [("Bash", "hooks/scripts/post.py")]}, filename="hooks.json")
    p.manifest(["../../packages/pkga"], targets=("cursor",))
    assert p.install().returncode == 0
    p.pkg("pkga", {"PostToolUse": [("Bash", "hooks/scripts/post.py")]}, version="1.1.0", filename="hooks.json")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    t = p.text(p.proj / ".cursor/hooks.json")
    assert refs(t, "pre.py") == 0, "dropped event leaks\n" + t


@pytest.mark.parametrize("target,root,fname", [
    ("claude", ".claude", "settings.json"),
    ("cursor", ".cursor", "hooks.json"),
    ("codex", ".codex", "hooks.json"),
    ("gemini", ".gemini", "settings.json"),
    ("antigravity", ".agents", "hooks.json"),
    ("windsurf", ".windsurf", "hooks.json"),
])
def test_H27_entry_vs_script_after_drop(tmp_path, target, root, fname):
    """Separates the two outcomes per target: the config ENTRY (blocker if it survives) and the
    deployed SCRIPT file (an orphan file is a residual). Reported in the assertion text."""
    p = P(tmp_path)
    if target != "claude":
        (p.proj / root).mkdir(parents=True)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]},
          filename="hooks-claude.json" if target == "claude" else "hooks.json")
    p.manifest(["../../packages/pkga"], targets=(target,))
    cp = p.install(); assert cp.returncode == 0, out(cp)
    cfg = p.proj / root / fname
    if refs(p.text(cfg), "guard.py") == 0:
        pytest.skip(f"LIMITATION: {target} did not deploy the fixture hook")
    scripts_before = [x for x in p.proj.rglob("guard.py")]
    p.pkg("pkga", None, version="1.1.0", filename="hooks-claude.json" if target == "claude" else "hooks.json")
    cp = p.install(); assert cp.returncode == 0, out(cp)
    entry_left = refs(p.text(cfg), "guard.py")
    scripts_left = [str(x.relative_to(p.proj)) for x in p.proj.rglob("guard.py")]
    assert entry_left == 0, f"ENTRY survives in {root}/{fname} (blocker); scripts_left={scripts_left}"
    assert not scripts_left, f"entry retired; ORPHAN script file(s) remain (residual): {scripts_left} (before: {len(scripts_before)})"


@pytest.mark.parametrize("target,root,fname", [("claude", ".claude", "settings.json"), ("cursor", ".cursor", "hooks.json")])
@pytest.mark.parametrize("layout", ["dir_link", "file_link"])
def test_H28_global_stow_layout(tmp_path, target, root, fname, layout):
    """R34: -g with ~/<root> a symlinked DIR, or ~/<root>/<fname> a symlinked FILE (dotfile managers).
    Hooks merge through the user's own link and retire when the package drops them; exit 0; the link stays a link."""
    p = P(tmp_path)
    dot = p.iso.root / "dotfiles" / root.lstrip(".")
    dot.mkdir(parents=True)
    home_root = p.iso.home / root
    if layout == "dir_link":
        os.symlink(dot, home_root)
    else:
        home_root.mkdir()
        (dot / fname).write_text("{}\n", encoding="utf-8")
        os.symlink(dot / fname, home_root / fname)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]},
          filename="hooks-claude.json" if target == "claude" else "hooks.json")
    p.manifest([str(p.pk / "pkga")], targets=(target,), root=p.iso.config_root)
    cp = p.install("-g", cwd=p.iso.home)
    real = dot / fname
    link = home_root if layout == "dir_link" else home_root / fname
    home_cfg = home_root / fname
    print("EVIDENCE " + json.dumps({"cell": f"H28-{layout}-{target}", "exit": cp.returncode,
          "link_still_link": link.is_symlink(),
          "hook_in_dotfiles_target": refs(p.text(real), "guard.py") == 1,
          "home_cfg_is_regular_file": home_cfg.exists() and not home_cfg.is_symlink() and layout == "file_link",
          "hook_in_home_cfg": refs(p.text(home_cfg), "guard.py") == 1,
          "err": [ln for ln in (cp.stdout + cp.stderr).splitlines() if "[x]" in ln][:2]}))
    assert cp.returncode == 0, out(cp)
    assert refs(p.text(real), "guard.py") == 1, f"hook not merged through the user's link ({layout})\n" + p.text(real) + out(cp)
    p.pkg("pkga", None, version="1.1.0", filename="hooks-claude.json" if target == "claude" else "hooks.json")
    cp = p.install("-g", cwd=p.iso.home); assert cp.returncode == 0, out(cp)
    assert refs(p.text(real), "guard.py") == 0, f"stale entry not retired through the user's link ({layout})\n" + p.text(real) + out(cp)
    assert link.is_symlink(), "the user's link was replaced"


@pytest.mark.parametrize("target,marker", [
    ("claude", 123), ("claude", ["x"]), ("claude", {"a": 1}), ("claude", None),
    ("cursor", 123), ("cursor", ["x"]),
])
def test_H29_hookless_package_malformed_marker_survives(tmp_path, target, marker):
    """A hookless package installs while the config/sidecar carries a NON-string ownership marker:
    no TypeError, exit 0, and the entry with the malformed marker survives (APM cannot prove it wrote it)."""
    p = P(tmp_path)
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 /opt/user/keep.py"}]}
    if target == "claude":
        (p.proj / ".claude").mkdir()
        (p.proj / ".claude/settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [entry]}}, indent=2))
        (p.proj / ".claude/apm-hooks.json").write_text(json.dumps({"PreToolUse": [dict(entry, _apm_source=marker)]}))
        cfg = p.proj / ".claude/settings.json"
    else:
        (p.proj / ".cursor").mkdir()
        cur = {"command": "python3 /opt/user/keep.py", "_apm_source": marker}
        (p.proj / ".cursor/hooks.json").write_text(json.dumps({"version": 1, "hooks": {"preToolUse": [cur]}}, indent=2))
        cfg = p.proj / ".cursor/hooks.json"
    p.pkg("pkga", None)
    p.manifest(["../../packages/pkga"], targets=(target,))
    cp = p.install()
    o = cp.stdout + cp.stderr
    assert "TypeError" not in o and "Traceback" not in o, out(cp)
    assert cp.returncode == 0, out(cp)
    assert refs(p.text(cfg), "keep.py") == 1, "entry with a malformed marker was deleted\n" + p.text(cfg)


@pytest.mark.parametrize("cleanup", ["install", "uninstall"])
@pytest.mark.parametrize("layout", ["file_link", "dir_link"])
@pytest.mark.parametrize("target,root,fname", [("claude", ".claude", "settings.json"), ("cursor", ".cursor", "hooks.json")])
def test_H30_cleanup_keeps_user_stow_link(tmp_path, target, root, fname, layout, cleanup):
    """Regent guard: install -g with NO links, THEN the user re-stows (settings file or the whole dir
    becomes a symlink into dotfiles), then the package drops hooks and cleanup runs (install -g or
    uninstall -g). Required: the link is still the same link, the dotfiles target lost only the APM
    entry, user content is preserved, exit 0."""
    import shutil

    p = P(tmp_path)
    home_root = p.iso.home / root
    home_root.mkdir(exist_ok=True)
    dep = str(p.pk / "pkga")
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]},
          filename="hooks-claude.json" if target == "claude" else "hooks.json")
    p.manifest([dep], targets=(target,), root=p.iso.config_root)
    cp = p.install("-g", cwd=p.iso.home); assert cp.returncode == 0, "setup install failed\n" + out(cp)
    cfg = home_root / fname
    assert refs(p.text(cfg), "guard.py") == 1, "setup: hook not deployed\n" + p.text(cfg)
    # user content added next to APM's entry
    doc = json.loads(p.text(cfg))
    doc["userKey"] = {"keep": [1, 2, 3]}
    if target == "claude":
        user_entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user-own"}]}
        doc.setdefault("hooks", {}).setdefault("PreToolUse", []).append(user_entry)
    else:
        user_entry = {"command": "echo user-own"}
        doc.setdefault("hooks", {}).setdefault("preToolUse", []).append(user_entry)
    cfg.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    # re-stow into dotfiles
    dot = p.iso.root / "dotfiles"
    dot.mkdir()
    if layout == "file_link":
        shutil.move(str(cfg), str(dot / fname))
        os.symlink(dot / fname, cfg)
        link, target_file = cfg, dot / fname
    else:
        shutil.move(str(home_root), str(dot / root.lstrip(".")))
        os.symlink(dot / root.lstrip("."), home_root)
        link, target_file = home_root, dot / root.lstrip(".") / fname
    link_target = os.readlink(link)
    # package drops hooks; cleanup
    p.pkg("pkga", None, version="1.1.0", filename="hooks-claude.json" if target == "claude" else "hooks.json")
    if cleanup == "install":
        cp = p.install("-g", cwd=p.iso.home)
    else:
        cp = p.apm("uninstall", "-g", dep, cwd=p.iso.home)
    still_link = os.path.islink(link)
    same_target = still_link and os.readlink(link) == link_target
    tdoc = json.loads(p.text(target_file)) if target_file.exists() else {}
    user_kept = tdoc.get("userKey") == {"keep": [1, 2, 3]} and "echo user-own" in p.text(target_file)
    apm_gone = refs(p.text(target_file), "guard.py") == 0
    print("EVIDENCE " + json.dumps({"cell": f"H30-{target}-{layout}-{cleanup}", "exit": cp.returncode,
          "still_link": still_link, "same_target": same_target, "apm_entry_gone_from_target": apm_gone,
          "user_content_kept": user_kept,
          "err": [ln for ln in (cp.stdout + cp.stderr).splitlines() if "[x]" in ln or "[!]" in ln][:3]}))
    msgs = []
    if not still_link or not same_target:
        msgs.append("(a) the user's link was REPLACED or retargeted")
    if not apm_gone:
        msgs.append("(b) APM entry still in the dotfiles target")
    if not user_kept:
        msgs.append("(b) user content in the dotfiles target changed")
    if cp.returncode != 0:
        msgs.append(f"(c) exit {cp.returncode}")
    assert not msgs, "; ".join(msgs) + "\n" + out(cp)


def _run_bounded(p: "P", args, *, cwd, stdin_open=False, timeout=60):
    """Run apm with an optional never-written open stdin; on a hang dump apm_cli frames."""
    import signal
    import tempfile

    env = dict(p.env, PYTHONFAULTHANDLER="1")
    with tempfile.TemporaryFile("w+") as o:
        proc = subprocess.Popen([sys.executable, "-m", "apm_cli.cli", *args], cwd=cwd, env=env, stdout=o,
                                stderr=subprocess.STDOUT, text=True,
                                stdin=subprocess.PIPE if stdin_open else subprocess.DEVNULL)
        try:
            rc = proc.wait(timeout=timeout)
            hung = None
        except subprocess.TimeoutExpired:
            proc.send_signal(signal.SIGABRT)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill(); proc.wait()
            rc = None
        if proc.stdin:
            proc.stdin.close()
        o.seek(0)
        text = o.read()
    if rc is None:
        hung = [ln.strip() for ln in text.splitlines() if "apm_cli" in ln and "File" in ln][:10]
    return rc, text, hung


@pytest.mark.parametrize("phase", ["merge", "cleanup"])
@pytest.mark.parametrize("kind", ["fifo", "dev_stdin", "dangling", "dir", "loop"])
def test_H31_user_link_target_special(tmp_path, kind, phase):
    """User scope: ~/.claude/settings.json is the user's own link to a FIFO, /dev/stdin, a dangling
    path, a directory, or a loop. No hang, exit 0, the link untouched, a warning naming the file."""
    p = P(tmp_path)
    home_root = p.iso.home / ".claude"
    home_root.mkdir()
    cfg = home_root / "settings.json"
    dep = str(p.pk / "pkga")
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    p.manifest([dep], targets=("claude",), root=p.iso.config_root)
    if phase == "cleanup":
        cp = p.install("-g", cwd=p.iso.home); assert cp.returncode == 0, "setup\n" + out(cp)
        cfg.unlink()
        p.pkg("pkga", None, version="1.1.0")
    other = p.iso.root / "elsewhere"
    other.mkdir()
    if kind == "fifo":
        os.mkfifo(other / "fifo"); os.symlink(other / "fifo", cfg)
    elif kind == "dev_stdin":
        os.symlink("/dev/stdin", cfg)
    elif kind == "dangling":
        os.symlink(other / "missing.json", cfg)
    elif kind == "dir":
        os.symlink(other, cfg)
    else:
        os.symlink(home_root / "settings.json", cfg)  # self loop
    before = os.readlink(cfg)
    rc, text, hung = _run_bounded(p, ["install", "-g", "--no-policy"], cwd=p.iso.home, stdin_open=(kind == "dev_stdin"))
    print("EVIDENCE " + json.dumps({"cell": f"H31-{kind}-{phase}", "exit": rc, "hung_frames": hung,
          "still_link": os.path.islink(cfg), "same_target": os.path.islink(cfg) and os.readlink(cfg) == before,
          "warn": [ln for ln in text.splitlines() if "[!]" in ln and "settings.json" in ln][:2]}))
    msgs = []
    if hung is not None:
        msgs.append(f"HANG (blocker under R4): {hung}")
    if not (os.path.islink(cfg) and os.readlink(cfg) == before):
        msgs.append("the user's link was replaced or retargeted")
    if rc not in (0, None):
        msgs.append(f"exit {rc}")
    if hung is None and not any("settings.json" in ln for ln in text.splitlines() if "[!]" in ln or "[x]" in ln):
        msgs.append("no warning naming settings.json")
    assert not msgs, "; ".join(msgs) + "\n" + text[-1500:]
