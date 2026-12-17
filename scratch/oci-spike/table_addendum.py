#!/usr/bin/env python3
"""Per-cell table from run_addendum.out (pure read), D5 JSON contract columns."""
import json, sys
cur, order, dep, res, ex = None, [], {}, {}, {}
for line in open(sys.argv[1]):
    if line.startswith("RUN "):
        cur = line.split()[1]; order.append(cur)
    elif line.startswith("DEP ") and cur:
        dep[cur] = json.loads(line[4:])
    elif line.startswith("RESULT ") and cur:
        res[cur] = json.loads(line[7:])
    elif line.startswith("EXIT ") and cur:
        ex[cur] = line.split()[2]
print(f"{'cell':8} {'exit':4} {'decision':8} {'outcome':19} {'pilot_code':17} {'status.result/problem':34} {'authenticity':24} {'codes':38} {'req':>3} {'ms':>7}")
for c in order:
    d, r = dep.get(c) or {}, res.get(c) or {}
    s = d.get("status") or {}
    au = d.get("authenticity") or {}
    print(f"{c:8} {ex.get(c, '?'):4} {str(d.get('decision')):8} {str(d.get('outcome')):19} {str(d.get('pilot_code')):17} "
          f"{str(s.get('result')) + '/' + str(s.get('problem')):34} {str(au.get('result')) + '/' + str(au.get('evidence')):24} "
          f"{','.join(d.get('codes', [])):38} {str(r.get('http_requests', '-')):>3} {str(r.get('total_ms', '-')):>7}")
