import json,sys
for l in open(sys.argv[1]):
    r=json.loads(l); print(r['leg'], r['step'][:38].ljust(38), r['bin'], 'rc', r['rc'], r['decision'], r['records'], 'chg', len(r['changed']), 'viol', len(r['violations']))
