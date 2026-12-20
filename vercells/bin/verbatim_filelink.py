#!/usr/bin/env python3
"""Verbatim stdout/stderr of dry and real install -g for the linked-destination-file world (one target)."""
import shutil, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for
bundle, t, b = sys.argv[1], sys.argv[2], sys.argv[3]
VAR = {"claude": ("CLAUDE_CONFIG_DIR", "hooks/nb-hooked/scripts/start.sh"), "copilot": ("COPILOT_HOME", "hooks/scripts/nb-hooked/scripts/start.sh"), "codex": ("CODEX_HOME", "hooks/nb-hooked/scripts/start.sh")}[t]
for mode in ("dry", "real"):
    base = Path(saferm.new("vercell-verb-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        (home / ".apm" / "apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [{t}]\n")
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        root = base / "elsewhere" / f"{t}-root"; root.mkdir(parents=True)
        dst = root / VAR[1]; dst.parent.mkdir(parents=True)
        df = home / "dotfiles" / "start.sh"; df.parent.mkdir(parents=True); df.write_text("#!/bin/sh\necho mine\n")
        dst.symlink_to(df)
        pkg = base / "pkg" / "nb-hooked-1.0.0"; shutil.copytree(bundle, pkg, symlinks=True)
        env = env_for(base, home, VAR[0], root)
        args = [b, "install", "-g", "--target", t, str(pkg)] + (["--dry-run"] if mode == "dry" else [])
        p = subprocess.run(args, cwd=home, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        print(f"########## {mode.upper()}: cd <HOME> && {VAR[0]}=<W>/elsewhere/{t}-root apm install -g --target {t} <W>/pkg/nb-hooked-1.0.0{' --dry-run' if mode == 'dry' else ''}")
        print(f"(world W={base}; HOME=W/home; link {dst} -> {df})")
        print(f"rc={p.returncode}\n----- STDOUT -----\n{p.stdout}----- STDERR -----\n{p.stderr}----- END -----")
    finally:
        saferm.rm(base)
