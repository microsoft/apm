"""judge.py <final-evidence.txt> <full-sha> : classify every <<FAIL line against expected.tsv.
A listed cell is FAIL only when its fixing PR is in <sha>'s history (subject carries '(#N)' or 'Merge pull request #N')."""
import re, subprocess, sys

REPO = "/root/.copilot/workspaces/microsoft/apm"
ev, sha = sys.argv[1], sys.argv[2]
exp = {}
for line in open("/opt/ver/expected.tsv"):
    if line.strip() and not line.startswith("#"):
        cell, pr, note = line.rstrip("\n").split("\t", 2)
        exp[cell] = (pr, note)
log = subprocess.run(["git", "-C", REPO, "log", "--format=%s", sha], capture_output=True, text=True, check=True).stdout


def landed(pr):
    # landing subjects only: squash "(#N)", GitHub merge, train rows "train: add #N (sha)" / "train 1.0.1 row 15: #N (sha)"
    pat = rf"(?m)\(#{pr}\)$|^Merge pull request #{pr}\b|^train(?: [\d.]+)?(?: row \d+)?: (?:add )?#{pr}\b"
    if re.search(pat, log):
        return True
    # second signal: any commit of the PR is an ancestor of sha (train rows merge PR heads)
    subprocess.run(["git", "-C", REPO, "fetch", "-q", "origin", f"refs/pull/{pr}/head"], capture_output=True)
    oids = subprocess.run(["gh", "pr", "view", pr, "-R", "microsoft/apm", "--json", "commits", "-q", ".commits[].oid"],
                          capture_output=True, text=True).stdout.split()
    return any(subprocess.run(["git", "-C", REPO, "merge-base", "--is-ancestor", o, sha], capture_output=True).returncode == 0
               for o in oids)


fails = pre = 0
for line in open(ev):
    if "<<FAIL" not in line:
        continue
    cell = line.split()[0]
    if cell in exp:
        pr, note = exp[cell]
        if landed(pr):
            fails += 1
            print(f"FAIL     {cell}: #{pr} IS in {sha[:8]} and the cell is still RED -- {note}")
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
