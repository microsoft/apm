#!/usr/bin/env python3
"""#7526 directory-pattern exclude probe (L1). Dependency `shared`: .apm/instructions/py.instructions.md (DEP-RULE) and
.apm/instructions/drafts/d.instructions.md (DEP-DRAFT). Patterns: none, **/drafts/**, **/drafts, apm_modules/**.
Regular vs outside-linked apm_modules; codex; clean trees; project policy ON. Usage: excl7526.py <label>=<apm> ..."""
import sys, os, shutil, hashlib
sys.path.insert(0, "/opt/vercells/conf/bin"); import linkpre as L
from saferm import rm
R = "---\napplyTo: \"**/*.py\"\ndescription: d\n---\n\n%s body.\n"
for arg in sys.argv[1:]:
    lab, B = arg.split("=", 1)
    for pat in (None, "**/drafts/**", "**/drafts", "apm_modules/**"):
        outs = {}
        for mode in ("regular", "linked"):
            w = L.W(B, 0o022); b = w.base
            try:
                pol = b / "org-policy.yml"; pol.write_text("name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny: ['acme/never-installed']\n"); w.env["APM_POLICY_SOURCE"] = str(pol)
                sh = b / "work/shared"; (sh / ".apm/instructions/drafts").mkdir(parents=True); (sh / "apm.yml").write_text("name: shared\nversion: 0.1.0\n")
                (sh / ".apm/instructions/py.instructions.md").write_text(R % "DEP-RULE"); (sh / ".apm/instructions/drafts/d.instructions.md").write_text(R % "DEP-DRAFT")
                p = b / "work/consumer"; (p / "src").mkdir(parents=True); (p / "src/a.py").write_text("x=1\n"); (p / ".codex").mkdir()
                ex = f"compilation:\n  exclude:\n    - '{pat}'\n" if pat else ""
                (p / "apm.yml").write_text("name: consumer\nversion: 0.1.0\ntargets: [codex]\ndependencies:\n  apm:\n    - ../shared\n" + ex)
                rc0, o0 = w.run([B, "install"], p); blk = "enforcement=block" in o0
                dd = sorted(str(x.relative_to(p)) for x in (p / "apm_modules").rglob("d.instructions.md"))
                if mode == "linked":
                    m = p / "apm_modules"; st = b / "store"; st.mkdir(); shutil.move(str(m), str(st / "apm_modules")); m.symlink_to(st / "apm_modules", target_is_directory=True)
                rc, o = w.run([B, "compile"], p); f = p / "src/AGENTS.md"; data = f.read_bytes() if f.exists() else b""
                dn = data.replace(str(b).encode(), b"<W>"); outs[mode] = dn
                tail = (" | " + " ".join(o.split())[-110:]) if rc else ""
                print(f"{lab} pat={pat!s:15} {mode:7} install={rc0} policy_block={blk} draft_in_modules={dd} compile={rc} AGENTS={f.exists()} "
                      f"DEP-RULE={b'DEP-RULE' in data} DEP-DRAFT={b'DEP-DRAFT' in data} sha={hashlib.sha256(dn).hexdigest()[:12] if data else None}{tail}", flush=True)
            finally: rm(str(b))
        print(f"   -> {lab} pat={pat} linked==regular bytes: {outs.get('regular') == outs.get('linked')}", flush=True)
