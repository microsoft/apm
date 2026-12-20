"""judge.py <final-evidence.txt> <full-sha> : classify every <<FAIL line against expected.tsv.
A listed cell is FAIL only when its fixing PR is in <sha>'s history (subject carries '(#N)' or 'Merge pull request #N')."""
import os, re, subprocess, sys

REPO = "/root/.copilot/workspaces/microsoft/apm" if os.geteuid() == 0 else "/opt/ver/repo"  # S138
ev, sha = sys.argv[1], sys.argv[2]
exp = {}
for line in open("/opt/ver/expected.tsv"):
    if line.strip() and not line.startswith("#"):
        parts = line.rstrip("\n").split("\t")
        cell, pr = parts[0], parts[1]
        mode = parts[2] if len(parts) > 3 and parts[2] == "pre" else "expected"
        exp[cell] = (pr, parts[-1], mode)
log = subprocess.run(["git", "-C", REPO, "log", "--format=%s", sha], capture_output=True, text=True, check=True).stdout


def landed(pr):
    """The PR's CURRENT head (or, once merged, its merge commit) is an ancestor of sha. An earlier head that a train
    row took does not count: the cell flips only when the final head is in (VER 18:32)."""
    import json
    info = json.loads(subprocess.run(["gh", "pr", "view", pr, "-R", "microsoft/apm", "--json", "headRefOid,mergeCommit,state"],
                                     capture_output=True, text=True, check=True).stdout)
    subprocess.run(["git", "-C", REPO, "fetch", "-q", "origin", f"refs/pull/{pr}/head"], capture_output=True)
    cands = [info["headRefOid"]] + ([info["mergeCommit"]["oid"]] if info.get("mergeCommit") else [])
    return any(subprocess.run(["git", "-C", REPO, "merge-base", "--is-ancestor", c, sha], capture_output=True).returncode == 0
               for c in cands)


fails = pre = 0
for line in open(ev):
    if "<<FAIL" not in line:
        continue
    cell = line.split()[0]
    if cell in exp:
        pr, note, mode = exp[cell]
        if landed(pr):
            fails += 1
            print(f"FAIL     {cell}: #{pr} IS in {sha[:8]} and the cell is still RED -- {note}")
        elif mode == "pre":
            pre += 1
            print(f"FAIL-PRE {cell}: #{pr} not in {sha[:8]} yet (pre-existing) -- {note}")
        else:
            print(f"EXPECTED {cell}: #{pr} not in {sha[:8]} -- {note}")
    elif re.search(r" main=RED\(", line):
        pre += 1
        print(f"FAIL-PRE {cell}: also RED on the main control (pre-existing, not a train regression) -- {line.strip()[:200]}")
    else:
        fails += 1
        print(f"FAIL     {cell}: not in expected.tsv -- {line.strip()[:200]}")
print(f"judge: {fails} train FAIL line(s), {pre} pre-existing-on-main FAIL line(s)")
sys.exit(1 if fails or pre else 0)
