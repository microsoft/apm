#!/bin/bash
# D2 scenarios under env -i with scratch HOMEs. Network allowlist enforced in-script (nvcr.io, layers.nvcr.io).
set -u
F=/Users/danielmeppiel/.copilot/session-state/fa9bc39f-05c1-4800-91cd-5aaea2b556fe/files
W=$(mktemp -d); echo "WORK=$W"
ROOT=$F/nv-agent-root-cert.pem; RSHA=fc15d9749a8933482b896e2b204fa59dc7bd86aac48e508d159a8c6dd14420fc
D=sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81
REF="oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@$D"
MOVED="oci://nvcr.io/nvidia/skills/openfold3-nim:9.9.9"
OSSL=/usr/bin/openssl
run() { local home=$1; shift; ( cd "$W" && /usr/bin/time -p env -i HOME="$home" PATH=/usr/bin:/bin /usr/bin/python3 "$F/oci_spike.py" "$@" --cache "$home/.cache/apm-oci" --trust-root "$ROOT" --trust-root-sha256 "$RSHA" ) 2>&1 | grep -v -E '^(user|sys) ' | cut -c1-420; echo "exit=${PIPESTATUS[0]}"; }
tree() { local n; n=$(cd "$1" 2>/dev/null && find . -mindepth 1 | wc -l | tr -d ' '); [ "$n" = 0 ] && echo "    (empty: 0 entries)"; (cd "$1" 2>/dev/null && find . -mindepth 1 -maxdepth 3 | sort | sed 's/^/    /'); }
fp() { (cd "$1" && find . -type f -exec shasum -a 256 {} + | sort | shasum -a 256 | cut -c1-16); }
mkdir -p $W/h1 $W/h2 $W/p1 $W/p3 $W/p4 $W/p5
echo "=== S1 cold install by tag+digest (HOME h1, project p1)"; run $W/h1 "$REF" --project $W/p1
echo "--- p1 tree (depth 3)"; tree $W/p1 ; echo "--- p1 lockfile"; cat $W/p1/apm.lock.yaml
echo "=== S2 frozen, tag MOVED (ref says :9.9.9, a tag that does not exist), warm cache h1"; run $W/h1 "$MOVED" --project $W/p1 --frozen
echo "=== S3 frozen, tag 9.9.9, COLD cache h2, project p2 = copy of p1 lockfile only"; mkdir -p $W/p2 && cp $W/p1/apm.lock.yaml $W/p2/; run $W/h2 "$MOVED" --project $W/p2 --frozen
echo "=== S4 TAMPER: flip one byte of the cached layer blob in a COPY of h1 (h1t), frozen --offline into p3 (lock only)"; cp $W/p1/apm.lock.yaml $W/p3/; cp -R $W/h1 $W/h1t
L=$W/h1t/.cache/apm-oci/blobs/sha256/d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402
/usr/bin/python3 -c "import sys;p=sys.argv[1];b=bytearray(open(p,'rb').read());b[5000]^=1;open(p,'wb').write(b)" $L
echo "--- p3 before"; tree $W/p3; run $W/h1t "$MOVED" --project $W/p3 --frozen --offline; echo "--- p3 after"; tree $W/p3
echo "=== S5 UNTRUSTED ROOT: a different self-signed P-384 root pinned (fresh project p4, warm cache h2, offline)"
$OSSL req -x509 -newkey ec -pkeyopt ec_paramgen_curve:secp384r1 -nodes -keyout $W/evil.key -out $W/evil.pem -subj /CN=Evil-CA -days 2 >/dev/null 2>&1
ESHA=$(shasum -a 256 $W/evil.pem | cut -d' ' -f1)
( cd $W && env -i HOME=$W/h2 PATH=/usr/bin:/bin /usr/bin/python3 $F/oci_spike.py "$REF" --project $W/p4 --cache $W/h2/.cache/apm-oci --trust-root $W/evil.pem --trust-root-sha256 $ESHA --offline 2>&1 | cut -c1-260; echo "exit=${PIPESTATUS[0]}" ); echo "--- p4 after"; tree $W/p4
echo "=== S6 WRONG PIN :0.1.0@sha256:1111... (tag-moved warns, pinned digest wins, registry has no such manifest), p5, h2"
run $W/h2 "oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@sha256:1111111111111111111111111111111111111111111111111111111111111111" --project $W/p5; echo "--- p5 after"; tree $W/p5
echo "=== S7 NETWORK ALLOWLIST without the CDN host layers.nvcr.io, cold HOME h3"; mkdir -p $W/h3 $W/p6
run $W/h3 "$REF" --project $W/p6 --allow-host nvcr.io; echo "--- p6 after"; tree $W/p6

echo; echo "################ PILOT CHECKS (cncf/toc#2377 issuecomment-7816997544) with a local fake status source"
# Status authority = registry operator key (P-256), distinct from the publisher's signing root.
$OSSL ecparam -name prime256v1 -genkey -noout -out $W/status.key 2>/dev/null; $OSSL ec -in $W/status.key -pubout -out $W/status.pub 2>/dev/null
mkrec() { # name status seq issued_at
  printf '{"subject":"%s","status":"%s","sequence":%s,"issued_at":"%s","authority":"registry-operator"}' "$D" "$2" "$3" "$4" > $W/$1.payload
  $OSSL dgst -sha256 -sign $W/status.key -out $W/$1.sig $W/$1.payload
  /usr/bin/python3 -c "import base64,json,sys;w=sys.argv[1];n=sys.argv[2];print(json.dumps({'payload':base64.b64encode(open(f'{w}/{n}.payload','rb').read()).decode(),'sig':base64.b64encode(open(f'{w}/{n}.sig','rb').read()).decode()}))" $W $1 > $W/$1.json
  echo "    record $1: $(cat $W/$1.payload)"; }
NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ)
mkrec withdrawn withdrawn 3 $NOW
mkrec stale_clear active 1 2026-12-01T00:00:00Z
mkrec fresh_old_seq_clear active 2 $NOW
mkrec deprecated deprecated 1 $NOW
ST="--status-key $W/status.pub"
for d in c1 c1f c2b c2w c3 c4 c4b c5a c5b c6; do mkdir -p $W/$d; done
cp -R $W/h1 $W/hc1; cp -R $W/h1 $W/hc2; cp -R $W/h1 $W/hc4; cp -R $W/h1 $W/hc4b; cp -R $W/h1 $W/hc5; cp -R $W/h1 $W/hc6
echo "=== C1 withdrawn, digest PINNED, fresh project c1 (offline, warm cache copy hc1)"; run $W/hc1 "$REF" --project $W/c1 --offline --status-source $W/withdrawn.json $ST; echo "--- c1 after"; tree $W/c1
echo "=== C1-frozen withdrawn under --frozen in project c1f holding a lockfile + previously deployed skill (p1 copy)"; cp -R $W/p1/. $W/c1f/; B=$(fp $W/c1f)
run $W/hc1 "$MOVED" --project $W/c1f --frozen --offline --status-source $W/withdrawn.json $ST; echo "--- c1f content fingerprint before=$B after=$(fp $W/c1f)"
echo "=== C2 status source UNREACHABLE (http://127.0.0.1:9 closed port), policy on_unknown=block"; run $W/hc2 "$REF" --project $W/c2b --offline --allow-host 127.0.0.1 --status-source "http://127.0.0.1:9/status/{digest}" $ST --on-unknown block; echo "--- c2b after"; tree $W/c2b
echo "=== C2 same, policy on_unknown=warn (installs, outcome code stays unknown, never clear)"; run $W/hc2 "$REF" --project $W/c2w --offline --allow-host 127.0.0.1 --status-source "http://127.0.0.1:9/status/{digest}" $ST --on-unknown warn | grep -E '^\[|^DEP|exit=|real' | cut -c1-200
echo "=== C3 evidence missing: policy requires a manifest-level (referrers) signature; NGC has none, .sig is keyed+unverifiable (network, cold HOME hc3)"; mkdir -p $W/hc3; run $W/hc3 "$REF" --project $W/c3 --evidence referrers; echo "--- c3 after"; tree $W/c3; echo "--- hc3 cache (no layer blob = not downloaded, not unpacked)"; ls $W/hc3/.cache/apm-oci/blobs/sha256 2>/dev/null | sed 's/^/    /'
echo "=== C4 override: withdrawn + --allow withdrawn --reason, client A (project c4)"; run $W/hc4 "$REF" --project $W/c4 --offline --status-source $W/withdrawn.json $ST --allow withdrawn --reason "pilot: pinned for reproduction of run 42" --actor dan@contoso | grep -E '^\[|^DEP|exit=|real' | cut -c1-330
echo "--- c4 ledger receipt"; cat $W/c4/apm_modules/.apm-ledger/receipts.jsonl
echo "=== C4 second client B (project c4b, own HOME), same digest, NO override"; run $W/hc4b "$REF" --project $W/c4b --offline --status-source $W/withdrawn.json $ST; echo "--- c4b after"; tree $W/c4b
echo "=== C5a stale CLEAR record (issued 2026-12-01, max-age 24h) for the withdrawn digest, fresh client, on_unknown=warn"; run $W/hc5 "$REF" --project $W/c5a --offline --status-source $W/stale_clear.json $ST --on-unknown warn; echo "--- c5a after"; tree $W/c5a
echo "=== C5b rollback: client hc6 first sees withdrawn seq 3 (blocked), then is served a FRESH clear record with seq 2"
run $W/hc6 "$REF" --project $W/c6 --offline --status-source $W/withdrawn.json $ST | grep -E '^\[x\]|exit='
run $W/hc6 "$REF" --project $W/c5b --offline --status-source $W/fresh_old_seq_clear.json $ST --on-unknown warn; echo "--- c5b after"; tree $W/c5b
echo "=== C6 deprecated (soft state): installs with a warning"; mkdir -p $W/c7 $W/hc7; cp -R $W/h1/. $W/hc7/; run $W/hc7 "$REF" --project $W/c7 --offline --status-source $W/deprecated.json $ST | grep -E '^\[|^DEP|exit=' | cut -c1-200
echo "WORK=$W"
