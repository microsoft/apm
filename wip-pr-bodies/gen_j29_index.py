"""Regenerate the J29 block of index.yaml from the journey file (dev helper, not committed)."""
import re, shlex, yaml
from pathlib import Path
idx = Path("tests/lifecycle/journeys/index.yaml")
j = yaml.safe_load(Path("tests/lifecycle/journeys/consumer/J29-upgrade-rollback.yaml").read_text())
steps = []
for st in j["steps"]:
    run = st.get("run") or []
    argvs = [shlex.split(line) for line in run]
    if any(a[0] == "apm" for a in argvs):
        kind = "apm"
    elif st.get("edit") and not run:
        kind = "edit"
    else:
        kind = "shell"
    mutating = any(a[0] == "apm" and a[1] in ("install", "update") for a in argvs)
    oracles = ["O5"] + (["O6", "O9"] if mutating else [])
    if kind == "apm":
        oracles = sorted(set(oracles) | {"O3", "O4"}, key=lambda o: int(o[1:]))
    entry = {"n": st["n"], "cmd": " && ".join(run) if run else "edit", "kind": kind}
    if kind == "apm":
        entry["argv"] = [a for a in argvs if a[0] == "apm"]
    entry.update(exit=st.get("exit", 0), key_lines=list(st.get("key_lines") or []),
                 forbidden_lines=list(st.get("forbidden_lines") or []),
                 files=list(st.get("files") or []), oracles=oracles)
    steps.append(entry)
block = {"id": "J29", "persona": "consumer", "title": j["title"], "golden": False,
         "tier": "nightly (real-harness lane)", "docs": j["docs"],
         "fixtures": ["acme/upgrade-plugin tags v1.0.0 (RH_J29_V1), v2.0.0 (RH_J29_V2)",
                      "the pinned Claude Code or Copilot CLI on PATH (rh-session)"],
         "steps": steps}
text = idx.read_text()
text = re.sub(r"\n- id: J29\n.*?(?=\n- id: |\Z)", "", text, flags=re.S).rstrip("\n") + "\n"
dumped = yaml.safe_dump([block], sort_keys=False, width=200, allow_unicode=False)
idx.write_text(text + dumped)
print("ok", len(steps))
