#!/bin/bash
# FINAL evidence run (D4). All cells, full output (no truncation). Run once:
#   nice -n 19 bash run_final.sh > run_final.out 2>&1; shasum -a 256 run_final.out > run_final.sha256
# Every apm-like invocation: env -i, scratch HOME, PATH=/usr/bin:/bin, /usr/bin/python3 (3.9 stdlib).
# Network: in-script allowlist (nvcr.io, layers.nvcr.io, loopback where stated). OCSP cell: 1 request to ocsp.ndis.nvidia.com.
set -u
F=/Users/danielmeppiel/.copilot/session-state/fa9bc39f-05c1-4800-91cd-5aaea2b556fe/files
W=$(mktemp -d); echo "WORK=$W"; echo "START $(date '+%Y-%m-%d %H:%M:%S %Z')"
echo "PROTOTYPE sha256 $(shasum -a 256 $F/oci_spike.py | cut -c1-64)  fake_registry sha256 $(shasum -a 256 $F/fake_registry.py | cut -c1-64)"
ROOT=$F/nv-agent-root-cert.pem; RSHA=fc15d9749a8933482b896e2b204fa59dc7bd86aac48e508d159a8c6dd14420fc
D=sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81
NAME=nvidia/skills/openfold3-nim
REF="oci://nvcr.io/$NAME:0.1.0@$D"
MOVED="oci://nvcr.io/$NAME:9.9.9"
OSSL=/usr/bin/openssl
PIDS=""
trap 'for p in $PIDS; do kill $p 2>/dev/null; done' EXIT
run() { # ID HOME args...
  local id=$1 home=$2; shift 2; echo "RUN $id"
  ( cd "$W" && env -i HOME="$home" PATH=/usr/bin:/bin /usr/bin/python3 "$F/oci_spike.py" "$@" --cache "$home/.cache/apm-oci" --trust-root "$ROOT" --trust-root-sha256 "$RSHA" ) 2>&1
  echo "EXIT $id ${PIPESTATUS[0]:-$?}"; }
tree() { local n; n=$(cd "$1" 2>/dev/null && find . -mindepth 1 | wc -l | tr -d ' '); echo "    [tree $1: $n entries]"; (cd "$1" 2>/dev/null && find . -mindepth 1 -maxdepth 3 | sort | sed 's/^/    /'); }
fp() { (cd "$1" && find . -type f -exec shasum -a 256 {} + | sort | shasum -a 256 | cut -c1-16); }
hcopy() { mkdir -p "$2"; cp -R "$1/." "$2/"; }
serve() { # port root ; sets LASTPID
  env -i PATH=/usr/bin:/bin /usr/bin/python3 $F/fake_registry.py serve --root $2 --port $1 >>$W/registry-$1.log 2>&1 & LASTPID=$!; PIDS="$PIDS $LASTPID"
  for i in 1 2 3 4 5 6 7 8 9 10 11 12; do /usr/bin/curl -s -o /dev/null http://127.0.0.1:$1/v2/ && break; sleep 0.25; done; }
freeport() { /usr/bin/python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])'; }
FR="env -i PATH=/usr/bin:/bin /usr/bin/python3 $F/fake_registry.py"
mkdir -p $W/h1 $W/p1

echo; echo "################ S: NGC origin (live, anonymous)"
echo "=== S1 cold install by tag+digest"; run S1 $W/h1 "$REF" --project $W/p1; tree $W/p1; echo "--- p1 apm.lock.yaml"; cat $W/p1/apm.lock.yaml
echo "=== S2 --frozen, ref tag moved to :9.9.9 (non-existent), warm cache"; run S2 $W/h1 "$MOVED" --project $W/p1 --frozen
echo "=== S3 --frozen, tag 9.9.9, COLD cache, project holds only the lockfile"; mkdir -p $W/p2 && cp $W/p1/apm.lock.yaml $W/p2/; run S3 $W/h2 "$MOVED" --project $W/p2 --frozen; tree $W/p2
echo "=== S4 TAMPER cached layer (1 byte), --frozen --offline, project holds only the lockfile"; hcopy $W/h1 $W/h1t; mkdir -p $W/p3; cp $W/p1/apm.lock.yaml $W/p3/
/usr/bin/python3 -c "import sys;p=sys.argv[1];b=bytearray(open(p,'rb').read());b[5000]^=1;open(p,'wb').write(b)" $W/h1t/.cache/apm-oci/blobs/sha256/d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402
echo "    p3 fingerprint before $(fp $W/p3)"; run S4 $W/h1t "$MOVED" --project $W/p3 --frozen --offline; echo "    p3 fingerprint after  $(fp $W/p3)"
echo "=== S5 UNTRUSTED publisher root pinned (fresh self-signed P-384 CA), offline warm cache"
$OSSL req -x509 -newkey ec -pkeyopt ec_paramgen_curve:secp384r1 -nodes -keyout $W/evil.key -out $W/evil.pem -subj /CN=Evil-CA -days 2 >/dev/null 2>&1
hcopy $W/h1 $W/h5; mkdir -p $W/p4; echo "RUN S5"
( cd $W && env -i HOME=$W/h5 PATH=/usr/bin:/bin /usr/bin/python3 $F/oci_spike.py "$REF" --project $W/p4 --cache $W/h5/.cache/apm-oci --trust-root $W/evil.pem --trust-root-sha256 $(shasum -a 256 $W/evil.pem | cut -c1-64) --offline 2>&1; echo "EXIT S5 $?" ); tree $W/p4
echo "=== S6 WRONG PIN :0.1.0@sha256:1111... (tag-moved warns, pin wins, registry has no such manifest)"; mkdir -p $W/p5; run S6 $W/h2 "oci://nvcr.io/$NAME:0.1.0@sha256:1111111111111111111111111111111111111111111111111111111111111111" --project $W/p5; tree $W/p5
echo "=== S7 allowlist without the CDN host layers.nvcr.io (NGC blobs 307 there), cold HOME"; mkdir -p $W/p6; run S7 $W/h3 "$REF" --project $W/p6 --allow-host nvcr.io; tree $W/p6
echo "=== T1 HTTPS-only: --plain-http nvcr.io is a usage error"; mkdir -p $W/pt1; run T1 $W/ht1 "$REF" --project $W/pt1 --plain-http nvcr.io; tree $W/pt1
echo "=== T2 HTTPS-only: mirror endpoint http://mirror.example.com for nvcr.io refused"; mkdir -p $W/ht2/.apm $W/pt2
echo '{"mirrors": {"nvcr.io": {"endpoints": ["http://mirror.example.com"], "fallback_to_origin": false}}}' > $W/ht2/.apm/oci-mirrors.json; run T2 $W/ht2 "$REF" --project $W/pt2; tree $W/pt2

echo; echo "################ C/W/O: withdrawal status (signed fake source; operator key and publisher key pinned separately)"
$OSSL ecparam -name prime256v1 -genkey -noout -out $W/op.key 2>/dev/null; $OSSL ec -in $W/op.key -pubout -out $W/op.pub 2>/dev/null
$OSSL ecparam -name prime256v1 -genkey -noout -out $W/pub.key 2>/dev/null; $OSSL ec -in $W/pub.key -pubout -out $W/pub.pub 2>/dev/null
mkrec() { # name status seq issued_at authority keyfile
  printf '{"subject":"%s","status":"%s","sequence":%s,"issued_at":"%s","authority":"%s"}' "$D" "$2" "$3" "$4" "$5" > $W/$1.payload
  $OSSL dgst -sha256 -sign $6 -out $W/$1.sig $W/$1.payload
  /usr/bin/python3 -c "import base64,json,sys;w,n=sys.argv[1:3];print(json.dumps({'payload':base64.b64encode(open(w+'/'+n+'.payload','rb').read()).decode(),'sig':base64.b64encode(open(w+'/'+n+'.sig','rb').read()).decode()}))" $W $1 > $W/$1.json
  echo "    record $1 (signed with $(basename $6)): $(cat $W/$1.payload)"; }
NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ); FUT=$(date -u -v+1H +%Y-%m-%dT%H:%M:%SZ)
mkrec wd3 withdrawn 3 $NOW operator $W/op.key
mkrec stale_clear1 active 1 2026-12-01T00:00:00Z operator $W/op.key
mkrec clear2 active 2 $NOW operator $W/op.key
mkrec dep1 deprecated 1 $NOW operator $W/op.key
mkrec conflict3 active 3 $NOW operator $W/op.key
mkrec future1 active 1 $FUT operator $W/op.key
mkrec pubclear4 active 4 $NOW publisher $W/pub.key
mkrec opclear5 active 5 $NOW operator $W/op.key
ST="--status-operator-key $W/op.pub --status-publisher-key $W/pub.pub"
for h in hc1 hc2 hc4 hc4b hc5 hc5o hc6 hc7 hw1 hw2 hw3 hw4 ho3 ho4; do hcopy $W/h1 $W/$h; done
echo "=== C1 [pilot 1] withdrawn, digest PINNED, fresh project"; mkdir -p $W/c1; run C1 $W/hc1 "$REF" --project $W/c1 --offline --status-source $W/wd3.json $ST; tree $W/c1
echo "=== C1F [pilot 1] withdrawn under --frozen, project holding lockfile + deployed skill"; hcopy $W/p1 $W/c1f; echo "    c1f fingerprint before $(fp $W/c1f)"
run C1F $W/hc1 "$MOVED" --project $W/c1f --frozen --offline --status-source $W/wd3.json $ST; echo "    c1f fingerprint after  $(fp $W/c1f)"
echo "=== C2B [pilot 2] status source unreachable (loopback closed port), on_unknown=block"; mkdir -p $W/c2b; run C2B $W/hc2 "$REF" --project $W/c2b --offline --allow-host 127.0.0.1 --status-source "http://127.0.0.1:9/status/{digest}" $ST --on-unknown block; tree $W/c2b
echo "=== C2W [pilot 2] same, on_unknown=warn: installs, code stays unknown"; mkdir -p $W/c2w; run C2W $W/hc2 "$REF" --project $W/c2w --offline --allow-host 127.0.0.1 --status-source "http://127.0.0.1:9/status/{digest}" $ST --on-unknown warn
echo "=== C3 [pilot 3] policy evidence=manifest on NGC (referrers none; .sig keyed): missing-evidence, layer not downloaded, cold HOME"
$OSSL ecparam -name prime256v1 -genkey -noout -out $W/mk.key 2>/dev/null; $OSSL ec -in $W/mk.key -pubout -out $W/mk.pub 2>/dev/null
mkdir -p $W/c3; run C3 $W/hc3 "$REF" --project $W/c3 --evidence manifest --manifest-key $W/mk.pub; tree $W/c3; echo "    hc3 cache blobs:"; ls $W/hc3/.cache/apm-oci/blobs/sha256 | sed 's/^/      /'
echo "=== C4A [pilot 4] --override withdrawn --digest D --reason (client A)"; mkdir -p $W/c4
run C4A $W/hc4 "$REF" --project $W/c4 --offline --status-source $W/wd3.json $ST --override withdrawn --digest $D --reason "pilot: reproduce run 42" --actor dan@contoso
echo "--- c4 ledger"; cat $W/c4/apm_modules/.apm-ledger/receipts.jsonl
echo "=== C4B [pilot 4] client B, same digest, no override"; mkdir -p $W/c4b; run C4B $W/hc4b "$REF" --project $W/c4b --offline --status-source $W/wd3.json $ST; tree $W/c4b
echo "=== C5A [pilot 5] stale CLEAR (issued 2026-12-01, max-age 24h), fresh client, on_unknown=warn"; mkdir -p $W/c5a; run C5A $W/hc5 "$REF" --project $W/c5a --offline --status-source $W/stale_clear1.json $ST --on-unknown warn; tree $W/c5a
echo "=== C5O [pilot 5 + D4.8] stale CLEAR + --override unknown: still blocks (status-invalid is not overridable)"; mkdir -p $W/c5o
run C5O $W/hc5o "$REF" --project $W/c5o --offline --status-source $W/stale_clear1.json $ST --override unknown --digest $D --reason "try to bypass" --actor dan@contoso; tree $W/c5o
echo "=== C5B [pilot 5] rollback: seen withdrawn seq 3, then served a FRESH clear seq 2"; mkdir -p $W/c6 $W/c5b
run C5B-pre $W/hc6 "$REF" --project $W/c6 --offline --status-source $W/wd3.json $ST
run C5B $W/hc6 "$REF" --project $W/c5b --offline --status-source $W/clear2.json $ST; tree $W/c5b
echo "=== C6 deprecated: soft state, installs with warning"; mkdir -p $W/c7; run C6 $W/hc7 "$REF" --project $W/c7 --offline --status-source $W/dep1.json $ST
echo "=== W1 remembered withdrawal: seen withdrawn, then source MISSING, then source UNCONFIGURED -> still withdrawn"; mkdir -p $W/w1a $W/w1b $W/w1c
run W1-pre $W/hw1 "$REF" --project $W/w1a --offline --status-source $W/wd3.json $ST
run W1 $W/hw1 "$REF" --project $W/w1b --offline --status-source $W/does-not-exist.json $ST; tree $W/w1b
run W1U $W/hw1 "$REF" --project $W/w1c --offline $ST; tree $W/w1c
echo "=== W1O remembered (genuine) withdrawal IS overridable with --override withdrawn"; mkdir -p $W/w1o
run W1O $W/hw1 "$REF" --project $W/w1o --offline $ST --override withdrawn --digest $D --reason "remembered withdrawal, pinned for audit" --actor dan@contoso
echo "=== W2 conflict: seen operator withdrawn seq 3, then operator ACTIVE with the SAME seq 3"; mkdir -p $W/w2a $W/w2
run W2-pre $W/hw2 "$REF" --project $W/w2a --offline --status-source $W/wd3.json $ST
run W2 $W/hw2 "$REF" --project $W/w2 --offline --status-source $W/conflict3.json $ST; tree $W/w2
echo "=== W3 future skew: record issued_at now+1h (> 5 min bound), fresh client"; mkdir -p $W/w3; run W3 $W/hw3 "$REF" --project $W/w3 --offline --status-source $W/future1.json $ST; tree $W/w3
echo "=== W4 authority split: operator withdraws (seq 3); PUBLISHER-signed clear seq 4 rejected; OPERATOR clear seq 5 accepted"; mkdir -p $W/w4a $W/w4 $W/w4c
run W4-pre $W/hw4 "$REF" --project $W/w4a --offline --status-source $W/wd3.json $ST
run W4 $W/hw4 "$REF" --project $W/w4 --offline --status-source $W/pubclear4.json $ST; tree $W/w4
run W4C $W/hw4 "$REF" --project $W/w4c --offline --status-source $W/opclear5.json $ST
echo "=== O1 --override missing-evidence: usage error (not overridable in the default profile)"; mkdir -p $W/o1; run O1 $W/ho1 "$REF" --project $W/o1 --override missing-evidence --digest $D --reason x; tree $W/o1
echo "=== O2 --override signer-untrusted: usage error"; mkdir -p $W/o2; run O2 $W/ho2 "$REF" --project $W/o2 --override signer-untrusted --digest $D --reason x; tree $W/o2
echo "=== O3 receipt write FAILS (apm_modules/.apm-ledger is a file): override not applied, nothing deployed"; mkdir -p $W/o3/apm_modules; echo blocker > $W/o3/apm_modules/.apm-ledger
echo "    o3 fingerprint before $(fp $W/o3)"; run O3 $W/ho3 "$REF" --project $W/o3 --offline --status-source $W/wd3.json $ST --override withdrawn --digest $D --reason "pilot" --actor dan@contoso; echo "    o3 fingerprint after  $(fp $W/o3)"; tree $W/o3
echo "=== O4 --override withdrawn for a DIFFERENT digest: does not apply"; mkdir -p $W/o4; run O4 $W/ho4 "$REF" --project $W/o4 --offline --status-source $W/wd3.json $ST --override withdrawn --digest sha256:2222222222222222222222222222222222222222222222222222222222222222 --reason "wrong digest" --actor dan@contoso; tree $W/o4

echo; echo "################ S8/M/P: local registries (stdlib distribution-spec subset, loopback only; Docker daemon not running on host)"
P1=$(freeport); serve $P1 $W/r1; R1=$LASTPID; P2=$(freeport); serve $P2 $W/r2; R2=$LASTPID
P3=$(freeport); serve $P3 $W/r3; R3=$LASTPID; P4=$(freeport); serve $P4 $W/r4; R4=$LASTPID
echo "    registries: R1 127.0.0.1:$P1 (pid $R1, origin-local)  R2 :$P2 (pid $R2, unrelated referrers)  R3 :$P3 (pid $R3, promoted WITH -r)  R4 :$P4 (pid $R4, promoted WITHOUT -r)"
$FR push --cache $W/h1/.cache/apm-oci --manifest $D --to http://127.0.0.1:$P1/$NAME --tag 0.1.0
$FR push --cache $W/h1/.cache/apm-oci --manifest $D --to http://127.0.0.1:$P2/$NAME --tag 0.1.0
echo "=== S8A install from R1 by the SAME digest (no cosign .sig tag copied), evidence=oms, cold HOME, allowlist 127.0.0.1"
mkdir -p $W/pA; run S8A $W/hA "oci://127.0.0.1:$P1/$NAME:0.1.0@$D" --project $W/pA --plain-http 127.0.0.1 --allow-host 127.0.0.1
echo "--- lock compare NGC p1 vs R1 pA"; for p in p1 pA; do /usr/bin/python3 -c "import json,sys;d=json.load(open(sys.argv[1]))['dependencies'][0];print('    '+sys.argv[2]+' '+' '.join(k+'='+str(d.get(k)) for k in ('repo_url','resolved_hash','content_hash')))" $W/$p/apm.lock.yaml $p; done
echo "    deployed fingerprint p1 $(cd $W/p1 && find .agents .claude -type f -exec shasum -a 256 {} + | sort | shasum -a 256 | cut -c1-16)  pA $(cd $W/pA && find .agents .claude -type f -exec shasum -a 256 {} + | sort | shasum -a 256 | cut -c1-16)"
echo "=== S8B --frozen replay of the NGC lockfile via mirror map nvcr.io -> R1 (fallback_to_origin=false), allowlist 127.0.0.1 only"
mkdir -p $W/hB/.apm $W/pB; echo "{\"mirrors\": {\"nvcr.io\": {\"endpoints\": [\"http://127.0.0.1:$P1\"], \"fallback_to_origin\": false}}}" > $W/hB/.apm/oci-mirrors.json; cp $W/p1/apm.lock.yaml $W/pB/
run S8B $W/hB "$MOVED" --project $W/pB --frozen --allow-host 127.0.0.1; echo "    lockfile byte-identical to NGC one: $(cmp -s $W/p1/apm.lock.yaml $W/pB/apm.lock.yaml && echo YES || echo NO)"; echo "--- pB ledger"; cat $W/pB/apm_modules/.apm-ledger/receipts.jsonl
echo "=== S8F mirror DOWN (closed port) + fallback_to_origin=true -> nvcr.io, cold HOME"
mkdir -p $W/hF/.apm $W/pF; echo '{"mirrors": {"nvcr.io": {"endpoints": ["http://127.0.0.1:9"], "fallback_to_origin": true}}}' > $W/hF/.apm/oci-mirrors.json; cp $W/p1/apm.lock.yaml $W/pF/
run S8F $W/hF "$MOVED" --project $W/pF --frozen --allow-host 127.0.0.1 --allow-host nvcr.io --allow-host layers.nvcr.io
echo "=== M0 sign on R1: cosign-style OCI 1.1 referrer, subject = $D, throwaway P-256 key mk"
$FR sign --to http://127.0.0.1:$P1/$NAME --subject $D --key $W/mk.key --docker-ref nvcr.io/$NAME
$OSSL ecparam -name prime256v1 -genkey -noout -out $W/uk.key 2>/dev/null
$FR sign --to http://127.0.0.1:$P2/$NAME --subject $D --key $W/mk.key --docker-ref nvcr.io/$NAME --artifact-type application/spdx+json
$FR sign --to http://127.0.0.1:$P2/$NAME --subject $D --key $W/uk.key --docker-ref nvcr.io/$NAME
echo "=== M1 POSITIVE control: install from R1, policy evidence=manifest, pinned key mk -> verified BEFORE layer download"
mkdir -p $W/m1; run M1 $W/hM1 "oci://127.0.0.1:$P1/$NAME:0.1.0@$D" --project $W/m1 --plain-http 127.0.0.1 --allow-host 127.0.0.1 --evidence manifest --manifest-key $W/mk.pub
echo "=== M2 NEGATIVE: R2 has only an spdx referrer (signed by mk) and a cosign sig by UNKNOWN key uk -> missing-evidence, layer not downloaded"
mkdir -p $W/m2; run M2 $W/hM2 "oci://127.0.0.1:$P2/$NAME:0.1.0@$D" --project $W/m2 --plain-http 127.0.0.1 --allow-host 127.0.0.1 --evidence manifest --manifest-key $W/mk.pub; tree $W/m2
echo "    hM2 cache blobs:"; ls $W/hM2/.cache/apm-oci/blobs/sha256 | sed 's/^/      /'
echo "=== P0 promotion: copy R1 -> R3 WITH referrers (-r), R1 -> R4 WITHOUT; then STOP R1 (origin gone)"
$FR copy --from http://127.0.0.1:$P1/$NAME --to http://127.0.0.1:$P3/$NAME --digest $D --tag 0.1.0 --referrers
$FR copy --from http://127.0.0.1:$P1/$NAME --to http://127.0.0.1:$P4/$NAME --digest $D --tag 0.1.0
kill $R1; sleep 0.3; echo "    R1 stopped: answering? $(/usr/bin/curl -s -m 2 -o /dev/null -w '%{http_code}' http://127.0.0.1:$P1/v2/ || true)"
echo "=== P1 install origin ref 127.0.0.1:$P1 via mirror map -> R3 (fallback_to_origin=false), evidence=manifest -> verified"
mkdir -p $W/hP1/.apm $W/pp1; echo "{\"mirrors\": {\"127.0.0.1:$P1\": {\"endpoints\": [\"http://127.0.0.1:$P3\"], \"fallback_to_origin\": false}}}" > $W/hP1/.apm/oci-mirrors.json
run P1 $W/hP1 "oci://127.0.0.1:$P1/$NAME:0.1.0@$D" --project $W/pp1 --plain-http 127.0.0.1 --allow-host 127.0.0.1 --evidence manifest --manifest-key $W/mk.pub
echo "=== P2 same via mirror map -> R4 (copied without -r) -> missing-evidence, zero unpack"
mkdir -p $W/hP2/.apm $W/pp2; echo "{\"mirrors\": {\"127.0.0.1:$P1\": {\"endpoints\": [\"http://127.0.0.1:$P4\"], \"fallback_to_origin\": false}}}" > $W/hP2/.apm/oci-mirrors.json
run P2 $W/hP2 "oci://127.0.0.1:$P1/$NAME:0.1.0@$D" --project $W/pp2 --plain-http 127.0.0.1 --allow-host 127.0.0.1 --evidence manifest --manifest-key $W/mk.pub; tree $W/pp2
echo "    hP2 cache blobs:"; ls $W/hP2/.cache/apm-oci/blobs/sha256 | sed 's/^/      /'
echo "=== S8N mirror R4 serves TAMPERED layer bytes: --frozen NGC lockfile via mirror nvcr.io -> R4"
/usr/bin/python3 -c "import sys;p=sys.argv[1];b=bytearray(open(p,'rb').read());b[777]^=1;open(p,'wb').write(b)" $W/r4/blobs/d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402
mkdir -p $W/hN/.apm $W/pN; echo "{\"mirrors\": {\"nvcr.io\": {\"endpoints\": [\"http://127.0.0.1:$P4\"], \"fallback_to_origin\": false}}}" > $W/hN/.apm/oci-mirrors.json; cp $W/p1/apm.lock.yaml $W/pN/
run S8N $W/hN "$MOVED" --project $W/pN --frozen --allow-host 127.0.0.1; tree $W/pN
for p in $PIDS; do kill $p 2>/dev/null; done; sleep 0.3
echo "    registries stopped: $(for p in $PIDS; do kill -0 $p 2>/dev/null && echo "$p:alive" || echo "$p:gone"; done | tr '\n' ' ')"
echo "--- registry request counts"; cat $W/registry-*.log | grep -o -E '"(GET|HEAD|PUT|POST) ' | sort | uniq -c

echo; echo "################ Q: OCSP for the NGC leaf (1 read-only request to ocsp.ndis.nvidia.com)"
/usr/bin/python3 - "$W" <<'PYQ'
import base64, gzip, io, json, os, subprocess, sys, tarfile
w = sys.argv[1]
layer = open(os.path.join(w, "h1/.cache/apm-oci/blobs/sha256/d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402"), "rb").read()
tf = tarfile.open(fileobj=io.BytesIO(gzip.decompress(layer)))
b = json.load(tf.extractfile("payload/skill.oms.sig"))
for i, c in enumerate(b["verificationMaterial"]["x509CertificateChain"]["certificates"]):
    der = base64.b64decode(c["rawBytes"])
    pem = subprocess.run(["/usr/bin/openssl", "x509", "-inform", "DER", "-outform", "PEM"], input=der, capture_output=True).stdout
    open(os.path.join(w, f"q{i}.pem"), "wb").write(pem)
PYQ
cat $W/q1.pem $F/nv-agent-root-cert.pem > $W/qchain.pem
echo "    leaf: $($OSSL x509 -in $W/q0.pem -noout -subject -serial)"; echo "    leaf AIA: $($OSSL x509 -in $W/q0.pem -noout -ocsp_uri)"
echo "RUN Q1"; START=$(/usr/bin/python3 -c 'import time;print(time.time())')
env -i PATH=/usr/bin:/bin $OSSL ocsp -issuer $W/q1.pem -cert $W/q0.pem -url http://ocsp.ndis.nvidia.com -CAfile $W/qchain.pem -resp_text 2>&1 | grep -v -E '^ +[0-9a-f]{2}:' | head -60
echo "EXIT Q1 ${PIPESTATUS[0]} ms=$(/usr/bin/python3 -c "import time;print(int((time.time()-$START)*1000))")"
echo "END $(date '+%Y-%m-%d %H:%M:%S %Z')"
