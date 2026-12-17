#!/usr/bin/env python3
"""Build the per-cell table from a run_final.out (pure read)."""
import json, re, sys
cur, rows, dep, res = None, {}, {}, {}
order = []
for line in open(sys.argv[1]):
    if line.startswith("RUN "):
        cur = line.split()[1]; order.append(cur); dep[cur] = None; res[cur] = None
    elif line.startswith("DEP ") and cur:
        dep[cur] = json.loads(line[4:])
    elif line.startswith("RESULT ") and cur:
        res[cur] = json.loads(line[7:])
    elif line.startswith("EXIT ") and cur:
        p = line.split(); rows[cur] = (p[2], (p[3].split("=")[1] if len(p) > 3 else None))
print(f"{'cell':8} {'exit':4} {'decision':8} {'codes':42} {'integrity':11} {'authenticity':26} {'withdrawal':10} {'req':>3} {'ms':>7} layer_net")
for c in order:
    d, r = dep.get(c) or {}, res.get(c) or {}
    ex, ms = rows.get(c, ("?", None))
    au = d.get("authenticity") or {}
    auth = f"{au.get('result')}/{au.get('evidence')}" if au else "-"
    print(f"{c:8} {ex:4} {str(d.get('decision')):8} {','.join(d.get('codes', [])):42} {str(d.get('integrity', '-')):11} {auth:26} "
          f"{str(d.get('withdrawal', '-')):10} {str(r.get('http_requests', '-')):>3} {str(r.get('total_ms', ms or '-')):>7} {r.get('layer_fetched_from_network', '-')}")
