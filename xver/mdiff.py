import re,json,sys
def load(p):
    out={}
    for m in re.finditer(r'MEASURED (\{.*?\})\s*$', open(p).read(), re.M): out.update(json.loads(m.group(1)))
    return out
C=load(sys.argv[1]); T=load(sys.argv[2]); print('journeys', len(C), len(T))
for j in sorted(set(C)|set(T)):
    for k in sorted(set(C.get(j,{}))|set(T.get(j,{}))):
        a,b=T.get(j,{}).get(k),C.get(j,{}).get(k)
        if a!=b and isinstance(a,(int,float)) and isinstance(b,(int,float)) and (k in ('fs.stat_calls','fs.lstat_calls','import.modules') or abs(b-a)>max(8,0.01*a)):
            print(f"{j:40s} {k:22s} T5={a} C={b} ({b-a:+d})")
