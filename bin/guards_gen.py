"""guards_gen.py <logdir> <base_sha>: write <logdir>/run.sh that runs every `run:` step of
.github/actions/lint-chain/action.yml verbatim (cwd = repo worktree), one log per step."""
import os
import sys

import yaml

logdir, base = sys.argv[1], sys.argv[2]
action = yaml.safe_load(open(".github/actions/lint-chain/action.yml", encoding="utf-8"))
steps = [s for s in action["runs"]["steps"] if "run" in s]
lines = ["#!/bin/bash", f"export BASE_SHA={base}"]
for i, step in enumerate(steps, 1):
    path = os.path.join(logdir, f"step{i:02d}.sh")
    with open(path, "w", encoding="utf-8") as fh:
        # --depth=1 into a shared full clone marks the base as a shallow boundary and cuts
        # its history for every later merge-base; fetch the base without it (same tree).
        fh.write("set -e\n" + step["run"].replace("--depth=1 ", "") + "\n")
    name = str(step.get("name", "")).replace('"', "'")
    log = os.path.join(logdir, f"step{i:02d}.log")
    lines.append(f'( bash {path} > {log} 2>&1 ); echo "{i:02d} rc=$? {name}"')
with open(os.path.join(logdir, "run.sh"), "w", encoding="utf-8") as fh:
    fh.write("\n".join(lines) + "\n")
print(len(steps), "steps")
