"""Repro: under CI=1 the follow-up `apm install` that `apm approve` prints fails (--frozen)."""
import os, re, shlex, shutil, subprocess, sys, json
from pathlib import Path
sys.path.insert(0, os.getcwd())
from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline

apm, base = sys.argv[1], Path(sys.argv[2])
POLICY = ("name: org\nversion: '1.0'\nenforcement: block\n"
          "dependencies:\n  deny:\n    - contoso/forbidden\n"
          "mcp:\n  trust_transitive: true\n")
tree = build_tree(TREE_RECIPES["tree-10"], base / "fixture")
with serve_offline(tree, base / "world") as world:
    policy = base / "org-policy.yml"; policy.write_text(POLICY, encoding="ascii")
    project = base / "project"; shutil.copytree(tree.project, project)
    env = {**{k: v for k, v in world.env.items() if k != "CI"}, "APM_POLICY_SOURCE": str(policy), **({"CI": "1"} if os.environ.get("REPRO_CI") == "1" else {})}
    def red(s): return s.replace(str(base), "<tmp>")
    print("== binary:", subprocess.run([apm, "--version"], capture_output=True, text=True).stdout.strip().splitlines()[-1])
    print("== cwd:", red(str(project)))
    keys = ("HOME", "APM_HOME", "APM_CACHE_DIR", "XDG_CONFIG_HOME", "APM_POLICY_SOURCE", "CI", "GIT_CONFIG_GLOBAL")
    print("== env:", json.dumps({k: red(env[k]) for k in keys if k in env}))
    print("== env keys set by the world:", sorted(k for k in world.env if k not in os.environ or os.environ[k] != world.env[k]))
    print("== apm.yml:\n" + (project / "apm.yml").read_text())
    def run(argv, label):
        cp = subprocess.run([apm, *argv], cwd=project, env=env, capture_output=True, text=True, timeout=600)
        print(f"== {label}: apm {' '.join(argv)}\n-- rc={cp.returncode}\n-- stdout:\n{red(cp.stdout)}-- stderr:\n{red(cp.stderr)}")
        return cp
    first = run(["install"], "step 1")
    m = re.search(r"Approve for everyone: (apm .+?)(?=\s{2,}\||\s*$)", first.stdout, re.M)
    print("== printed approve line:", repr(m.group(0).strip()) if m else None)
    second = run(shlex.split(m.group(1))[1:], "step 2 (printed hint, verbatim)")
    n = re.search(r"Run '(apm [^']+)'", second.stdout + second.stderr)
    print("== printed follow-up:", repr(n.group(0)) if n else None)
    third = run(shlex.split(n.group(1))[1:], "step 3 (printed follow-up, verbatim)")
    print("== RESULT rc:", first.returncode, second.returncode, third.returncode)
