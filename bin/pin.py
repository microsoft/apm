import hashlib, subprocess, sys, pathlib
venv, sha = sys.argv[1], sys.argv[2]
S = "/tmp/cloudF-repo.3jHNVs/src"
sp = next(pathlib.Path(venv).glob("lib/python*/site-packages/apm_cli"))
ls = subprocess.run(["git", "-C", S, "ls-tree", "-r", sha, "src/apm_cli"], capture_output=True, text=True, check=True).stdout.splitlines()
tree = {l.split("\t")[1][len("src/apm_cli/"):]: l.split()[2] for l in ls}
def blob(p): d = p.read_bytes(); return hashlib.sha1(b"blob %d\0" % len(d) + d).hexdigest()
inst = {p.relative_to(sp).as_posix(): blob(p) for p in sp.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
miss = [k for k in tree if k not in inst]; diff = [k for k in tree if k in inst and inst[k] != tree[k]]
extra = [k for k in inst if k not in tree]
print(f"PIN {sha[:10]} tree-files={len(tree)} missing={len(miss)} differ={len(diff)} extra-installed={len(extra)}", miss[:3], diff[:3], extra[:3])
