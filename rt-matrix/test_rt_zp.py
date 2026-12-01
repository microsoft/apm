"""QL (#5718 zp release gate): a hooked local bundle's entry sits in a project .claude/settings.json that the user
links into dotfiles. Bar: approval withdrawn -> prune rc 1, "Prune stopped" == 1, every digest equal;
approval intact -> rc 1; a skill-only bundle's no-op prune stays rc 0. Adversarial extras: dry-run, relative
link, unreadable sidecar (fail closed), missing sidecar, dangling link, linked parent dir: never a write-through."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

import pytest
import yaml
from test_rt5541 import P, out

SCRIPT = "#!/bin/sh\nexit 0\n"
REFUSE = "Refusing to rewrite a linked hook config: .claude/settings.json"


INLINE_CMD = "echo zp-inline-hook"


def _bundle(base: Path, hooked: bool | str) -> Path:
    """hooked: True (script hook), False (skill-only), "inline-file" (hooks.json, inline command, no script),
    "inline-plugin" (hooks object inline in plugin.json, inline command)."""
    bundle = base / "bundle"
    plugin = {"name": "Zp Bundle", "id": "zp-bundle"}
    files = {"skills/zp/SKILL.md": "---\nname: zp\ndescription: Zp.\n---\n\nZp.\n"}
    inline = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": INLINE_CMD}]}]}}
    if hooked == "inline-file":
        plugin["hooks"] = "./hooks.json"
        files["hooks.json"] = json.dumps(inline)
    elif hooked == "inline-plugin":
        plugin["hooks"] = inline["hooks"]
    elif hooked:
        plugin["hooks"] = "./hooks.json"
        entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/hooks/x.sh"}]}
        files["hooks.json"] = json.dumps({"hooks": {"PreToolUse": [entry]}})
        files["hooks/x.sh"] = SCRIPT
    files["plugin.json"] = json.dumps(plugin)
    for rel, content in files.items():
        (bundle / rel).parent.mkdir(parents=True, exist_ok=True)
        (bundle / rel).write_bytes(content.encode("ascii"))
    hashes = {rel: hashlib.sha256(c.encode("ascii")).hexdigest() for rel, c in files.items()}
    lock = {
        "pack": {"format": "plugin", "target": "all", "bundle_files": hashes},
        "dependencies": [{"repo_url": "owner/zp-bundle", "resolved_commit": "abc123",
                          "deployed_files": sorted(files), "deployed_file_hashes": hashes}],
    }
    (bundle / "apm.lock.yaml").write_text(yaml.safe_dump(lock), encoding="ascii")
    return bundle


def _key(bundle: Path) -> str:
    from apm_cli.bundle.local_bundle import detect_local_bundle
    from apm_cli.security.executables import local_bundle_approval_key

    info = detect_local_bundle(bundle)
    version = str(info.plugin_json.get("version") or "")
    return local_bundle_approval_key(info.package_id, version, info.source_dir, info.lockfile)


def _digest(root: Path, extra: list[Path]) -> dict[str, bytes]:
    d = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            d[rel] = b"link:" + os.readlink(path).encode()
        elif path.is_file():
            try:
                d[rel] = path.read_bytes()
            except PermissionError:
                d[rel] = b"mode:" + oct(stat.S_IMODE(path.stat().st_mode)).encode()
    for e in extra:
        d[f"EXTRA:{e}"] = e.read_bytes() if e.exists() else b"<absent>"
    return d


class _Zp:
    def __init__(self, tmp: Path, *, hooked: bool | str = True, with_package: bool = False,
                 targets: tuple = ("claude",)):
        self.p = P(tmp)
        self.proj = self.p.proj
        for t in targets:
            (self.proj / f".{t}").mkdir(parents=True, exist_ok=True)
        self.bundle = _bundle(tmp / "b", hooked)
        self.manifest = {"name": "consumer", "version": "1.0.0", "targets": list(targets),
                         "executables": {"allow": {_key(self.bundle): {"hooks": True}}}}
        if with_package:
            pkg = self.p.pkg("hooked", {"PreToolUse": [("Edit", "hooks/scripts/guard.py")]})
            self.manifest["dependencies"] = {"apm": [str(pkg)]}
            self.manifest["executables"]["allow"][str(pkg)] = {"hooks": True}
        self._write()
        if with_package:
            cp = self.p.apm("install")
            assert cp.returncode == 0, out(cp)
        cp = self.p.apm("install", str(self.bundle)) if len(targets) > 1 else \
            self.p.apm("install", str(self.bundle), "--target", targets[0])
        assert cp.returncode == 0, out(cp)
        self.install_out = out(cp)
        self.config = self.proj / ".claude" / "settings.json"
        self.sidecar = self.proj / ".claude" / "apm-hooks.json"
        self.dot = self.p.iso.root / "dotfiles"
        self.dot.mkdir()
        self.outside = self.dot / "settings.json"
        if hooked is True:
            assert "x.sh" in self.config.read_text(encoding="utf-8"), out(cp)

    def _write(self):
        manifest = dict(self.manifest)
        # The bundle install records itself; keep whatever apm.yml gained, only swap executables.
        path = self.proj / "apm.yml"
        if path.exists():
            current = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            current["executables"] = manifest["executables"]
            manifest = current
        path.write_text(yaml.safe_dump(manifest), encoding="utf-8")

    def use_config(self, rel: str):
        self.config = self.proj / rel
        self.sidecar = self.config.parent / "apm-hooks.json"
        self.outside = self.dot / rel.replace("/", "_")

    def link(self, relative: bool = False):
        self.outside.write_bytes(self.config.read_bytes())
        self.config.unlink()
        if relative:
            self.config.symlink_to(os.path.relpath(self.outside, self.config.parent))
        else:
            self.config.symlink_to(self.outside)

    def withdraw(self):
        self.manifest["executables"] = {"allow": {k: v for k, v in self.manifest["executables"]["allow"].items()
                                                  if k != _key(self.bundle)}}
        self._write()

    def snap(self):
        return _digest(self.proj, [self.outside])

    def prune(self, *extra):
        cp = self.p.apm("prune", *extra)
        return cp, " ".join((cp.stdout + cp.stderr).split())


def _changed(before, after):
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))[:8]


def _ev(cell, cp, text, **kw):
    print("EVIDENCE " + json.dumps({"cell": cell, "exit": cp.returncode, **kw, "tail": text[-600:]}))


pytestmark = pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")


@pytest.mark.parametrize("withdrawn", [True, False])
def test_ZP_linked_config_holding_bundle_entry(tmp_path, withdrawn):
    z = _Zp(tmp_path)
    z.link()
    if withdrawn:
        z.withdraw()
    before = z.snap()
    cp, text = z.prune()
    after = z.snap()
    _ev(f"ZP-{'withdrawn' if withdrawn else 'bundle_intact'}", cp, text, stopped=text.count("Prune stopped"),
        named=text.count(REFUSE), digests_equal=after == before, changed=_changed(before, after))
    assert "Traceback" not in text, out(cp)
    assert cp.returncode == 1, out(cp)
    assert text.count("Prune stopped") == 1, text
    assert text.count(REFUSE) == 1, text
    assert after == before, [k for k in set(before) | set(after) if before.get(k) != after.get(k)]


def test_ZP_skill_only_bundle_no_op(tmp_path):
    z = _Zp(tmp_path, hooked=False, with_package=True)
    z.link()
    before = z.snap()
    cp, text = z.prune()
    after = z.snap()
    _ev("ZP-skill_only", cp, text, named=text.count(REFUSE), digests_equal=after == before)
    assert "Traceback" not in text, out(cp)
    assert cp.returncode == 0, out(cp)
    assert REFUSE not in text and "Prune stopped" not in text, text
    assert after == before, [k for k in set(before) | set(after) if before.get(k) != after.get(k)]


def test_ZP_withdrawn_dry_run(tmp_path):
    z = _Zp(tmp_path)
    z.link()
    z.withdraw()
    before = z.snap()
    cp, text = z.prune("--dry-run")
    after = z.snap()
    _ev("ZP-withdrawn-dry_run", cp, text, stopped=text.count("Prune stopped"), named=text.count(REFUSE),
        digests_equal=after == before)
    assert "Traceback" not in text, out(cp)
    assert cp.returncode == 1, out(cp)
    assert text.count(REFUSE) == 1, text
    assert after == before


def test_ZP_withdrawn_relative_link(tmp_path):
    z = _Zp(tmp_path)
    z.link(relative=True)
    z.withdraw()
    before = z.snap()
    cp, text = z.prune()
    after = z.snap()
    _ev("ZP-withdrawn-relative_link", cp, text, stopped=text.count("Prune stopped"), named=text.count(REFUSE),
        digests_equal=after == before)
    assert "Traceback" not in text, out(cp)
    assert cp.returncode == 1 and text.count("Prune stopped") == 1 and text.count(REFUSE) == 1, out(cp)
    assert after == before


def test_ZP_withdrawn_unreadable_sidecar_fails_closed(tmp_path):
    z = _Zp(tmp_path)
    z.link()
    z.withdraw()
    z.sidecar.chmod(0)
    try:
        before = z.snap()
        cp, text = z.prune()
        after = z.snap()
    finally:
        z.sidecar.chmod(0o644)
    _ev("ZP-withdrawn-unreadable_sidecar", cp, text, stopped=text.count("Prune stopped"),
        named=text.count(REFUSE), digests_equal=after == before)
    assert "Traceback" not in text, out(cp)
    assert cp.returncode == 1, out(cp)
    assert text.count("Prune stopped") == 1, text
    assert after == before


def test_ZP_withdrawn_missing_sidecar_never_writes_through(tmp_path):
    """No sidecar: no record of the entry. Bar: never a write through the link, rc defined, no Traceback;
    the rc and wording are evidence (a withdrawn entry left running silently is reported, not asserted)."""
    z = _Zp(tmp_path)
    z.link()
    z.withdraw()
    z.sidecar.unlink()
    outside_before = z.outside.read_bytes()
    cp, text = z.prune()
    _ev("ZP-withdrawn-missing_sidecar", cp, text, stopped=text.count("Prune stopped"), named=text.count(REFUSE),
        outside_equal=z.outside.read_bytes() == outside_before, still_link=z.config.is_symlink())
    assert "Traceback" not in text, out(cp)
    assert cp.returncode in (0, 1), out(cp)
    assert z.config.is_symlink() and z.outside.read_bytes() == outside_before, out(cp)


def test_ZP_withdrawn_dangling_link(tmp_path):
    z = _Zp(tmp_path)
    z.link()
    z.withdraw()
    z.outside.unlink()
    before = z.snap()
    cp, text = z.prune()
    after = z.snap()
    _ev("ZP-withdrawn-dangling_link", cp, text, stopped=text.count("Prune stopped"), named=text.count(REFUSE),
        target_created=z.outside.exists(), digests_equal=after == before)
    assert "Traceback" not in text, out(cp)
    assert cp.returncode in (0, 1), out(cp)
    assert not z.outside.exists(), "prune created the dangling link's target"
    assert z.config.is_symlink()
    if cp.returncode == 1:
        assert text.count("Prune stopped") == 1, text
        assert after == before


def test_ZP_withdrawn_linked_parent_dir(tmp_path):
    """.claude itself is a link into dotfiles: the config is a regular file under a linked dir."""
    z = _Zp(tmp_path)
    z.withdraw()
    real = z.dot / "claude"
    (z.proj / ".claude").rename(real)
    (z.proj / ".claude").symlink_to(real)
    cfg_before = (real / "settings.json").read_bytes()
    before = _digest(real, [])
    cp, text = z.prune()
    changed = (real / "settings.json").read_bytes() != cfg_before
    _ev("ZP-withdrawn-linked_parent_dir", cp, text, stopped=text.count("Prune stopped"),
        outside_changed=changed, digests_equal=_digest(real, []) == before)
    assert "Traceback" not in text, out(cp)
    assert cp.returncode in (0, 1), out(cp)
    assert (z.proj / ".claude").is_symlink()
    assert not changed or cp.returncode == 0, "a refused prune still wrote through the linked dir"


def test_ZP_T1_codex_dropped_from_targets_linked_withdrawn(tmp_path):
    """Copilot T1 (#5718 prune.py:323): bundle hooks installed in Codex, codex then dropped from targets (only
    Claude left), .codex/hooks.json replaced by a link, approval withdrawn: prune rc 1, the codex link named once."""
    z = _Zp(tmp_path, targets=("claude", "codex"))
    codex = z.proj / ".codex" / "hooks.json"
    if not codex.is_file() or "x.sh" not in codex.read_text(encoding="utf-8"):
        pytest.skip("LIMITATION: the bundle did not deploy a codex hook: " + z.install_out[-400:])
    z.use_config(".codex/hooks.json")
    z.link()
    z.withdraw()
    z.manifest = yaml.safe_load((z.proj / "apm.yml").read_text(encoding="utf-8"))
    z.manifest["targets"] = ["claude"]
    (z.proj / "apm.yml").write_text(yaml.safe_dump(z.manifest), encoding="utf-8")
    before = z.snap()
    cp, text = z.prune()
    after = z.snap()
    refuse = "Refusing to rewrite a linked hook config: .codex/hooks.json"
    _ev("ZP-T1-codex_dropped", cp, text, stopped=text.count("Prune stopped"), named=text.count(refuse),
        digests_equal=after == before, changed=_changed(before, after))
    assert "Traceback" not in text, out(cp)
    assert cp.returncode == 1, out(cp)
    assert "permission" not in text.lower(), "T1 refused through the re-check failure, not the link refusal: " + text
    assert text.count(refuse) == 1 and text.count("Prune stopped") == 1, text
    assert after == before, [k for k in set(before) | set(after) if before.get(k) != after.get(k)]


@pytest.mark.parametrize("withdrawn", [True, False])
@pytest.mark.parametrize("shape", ["inline-file", "inline-plugin"])
def test_ZP_T2_inline_only_bundle_linked(tmp_path, shape, withdrawn):
    """Copilot T2 (#5718 prune.py:348): a hooks-only bundle with an inline command (no file claim), its config
    linked: prune rc 1, named once, every digest equal."""
    z = _Zp(tmp_path, hooked=shape)
    if INLINE_CMD not in (z.config.read_text(encoding="utf-8") if z.config.is_file() else ""):
        pytest.skip(f"LIMITATION: {shape} bundle did not deploy its inline hook: " + z.install_out[-400:])
    z.link()
    if withdrawn:
        z.withdraw()
    before = z.snap()
    cp, text = z.prune()
    after = z.snap()
    _ev(f"ZP-T2-{shape}-{'withdrawn' if withdrawn else 'intact'}", cp, text, stopped=text.count("Prune stopped"),
        named=text.count(REFUSE), digests_equal=after == before)
    assert "Traceback" not in text, out(cp)
    assert cp.returncode == 1, out(cp)
    assert text.count(REFUSE) == 1 and text.count("Prune stopped") == 1, text
    assert after == before, [k for k in set(before) | set(after) if before.get(k) != after.get(k)]
