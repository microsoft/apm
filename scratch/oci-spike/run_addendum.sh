#!/bin/bash
# ADDENDUM evidence run (D5). Does NOT touch run_final.out. Run once:
#   nice -n 19 bash run_addendum.sh > run_addendum.out 2>&1; shasum -a 256 run_addendum.out > run_addendum.sha256
set -u
F=/Users/danielmeppiel/.copilot/session-state/fa9bc39f-05c1-4800-91cd-5aaea2b556fe/files
W=$(mktemp -d); echo "WORK=$W"; echo "START $(date '+%Y-%m-%d %H:%M:%S %Z')"
echo "PROTOTYPE sha256 $(shasum -a 256 $F/oci_spike.py | cut -c1-64)  fake_registry sha256 $(shasum -a 256 $F/fake_registry.py | cut -c1-64)"
echo "RUN_FINAL (untouched) $(cat $F/run_final.sha256)"
ROOT=$F/nv-agent-root-cert.pem; RSHA=fc15d9749a8933482b896e2b204fa59dc7bd86aac48e508d159a8c6dd14420fc
D=sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81
NAME=nvidia/skills/openfold3-nim
REF="oci://nvcr.io/$NAME:0.1.0@$D"
OSSL=/usr/bin/openssl
PIDS=""
trap 'for p in $PIDS; do kill $p 2>/dev/null; done' EXIT
run() { local id=$1 home=$2; shift 2; echo "RUN $id"
  ( cd "$W" && env -i HOME="$home" PATH=/usr/bin:/bin /usr/bin/python3 "$F/oci_spike.py" "$@" --cache "$home/.cache/apm-oci" --trust-root "$ROOT" --trust-root-sha256 "$RSHA" ) 2>&1
  echo "EXIT $id ${PIPESTATUS[0]:-$?}"; }
tree() { local n; n=$(cd "$1" 2>/dev/null && find . -mindepth 1 | wc -l | tr -d ' '); echo "    [tree $(basename $1): $n entries]"; (cd "$1" 2>/dev/null && find . -mindepth 1 -maxdepth 3 | sort | sed 's/^/    /'); }
serve() { env -i PATH=/usr/bin:/bin /usr/bin/python3 $F/fake_registry.py serve --root $2 --port $1 "${@:3}" >>$W/registry-$1.log 2>&1 & LASTPID=$!; PIDS="$PIDS $LASTPID"
  for i in 1 2 3 4 5 6 7 8 9 10 11 12; do /usr/bin/curl -s -o /dev/null http://127.0.0.1:$1/v2/ && break; sleep 0.25; done; }
freeport() { /usr/bin/python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])'; }
FR="env -i PATH=/usr/bin:/bin /usr/bin/python3 $F/fake_registry.py"
LOC="--plain-http 127.0.0.1 --allow-host 127.0.0.1"
hcopy() { mkdir -p "$2"; cp -R "$1/." "$2/"; }

echo "=== A0 setup: NGC cold install (blob source for the local registries)"; mkdir -p $W/p0; run A0 $W/h0 "$REF" --project $W/p0
$OSSL ecparam -name prime256v1 -genkey -noout -out $W/op.key 2>/dev/null; $OSSL ec -in $W/op.key -pubout -out $W/op.pub 2>/dev/null
$OSSL ecparam -name prime256v1 -genkey -noout -out $W/pub.key 2>/dev/null; $OSSL ec -in $W/pub.key -pubout -out $W/pub.pub 2>/dev/null
$OSSL ecparam -name prime256v1 -genkey -noout -out $W/mk.key 2>/dev/null; $OSSL ec -in $W/mk.key -pubout -out $W/mk.pub 2>/dev/null
mkrec() { printf '{"subject":"%s","status":"%s","sequence":%s,"issued_at":"%s","authority":"%s"}' "$D" "$2" "$3" "$4" "$5" > $W/$1.payload
  $OSSL dgst -sha256 -sign $6 -out $W/$1.sig $W/$1.payload
  /usr/bin/python3 -c "import base64,json,sys;w,n=sys.argv[1:3];print(json.dumps({'payload':base64.b64encode(open(w+'/'+n+'.payload','rb').read()).decode(),'sig':base64.b64encode(open(w+'/'+n+'.sig','rb').read()).decode()}))" $W $1 > $W/$1.json
  echo "    record $1 (signed with $(basename $6)): $(cat $W/$1.payload)"; }
NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ)
mkrec pubactive1 active 1 $NOW publisher $W/pub.key
mkrec opactive1 active 1 $NOW operator $W/op.key
mkrec wd3 withdrawn 3 $NOW operator $W/op.key
/usr/bin/python3 -c "
import base64,json,sys
w=sys.argv[1]; r=json.load(open(w+'/opactive1.json')); s=bytearray(base64.b64decode(r['sig'])); s[10]^=0xff; s[20]^=0xff
r['sig']=base64.b64encode(bytes(s)).decode(); open(w+'/badsig1.json','w').write(json.dumps(r))" $W
echo "    record badsig1 = opactive1 with 2 signature bytes flipped"
ST="--status-operator-key $W/op.pub --status-publisher-key $W/pub.pub"
P1=$(freeport); serve $P1 $W/r1; R1=$LASTPID; P3=$(freeport); serve $P3 $W/r3; R3=$LASTPID; P4=$(freeport); serve $P4 $W/r4; R4=$LASTPID
echo "    R1 127.0.0.1:$P1 origin-local (pid $R1); R3 :$P3 promoted WITH -r (pid $R3); R4 :$P4 promoted WITHOUT -r (pid $R4)"
$FR push --cache $W/h0/.cache/apm-oci --manifest $D --to http://127.0.0.1:$P1/$NAME --tag 0.1.0
$FR sign --to http://127.0.0.1:$P1/$NAME --subject $D --key $W/mk.key --docker-ref nvcr.io/$NAME
$FR copy --from http://127.0.0.1:$P1/$NAME --to http://127.0.0.1:$P3/$NAME --digest $D --tag 0.1.0 --referrers
$FR copy --from http://127.0.0.1:$P1/$NAME --to http://127.0.0.1:$P4/$NAME --digest $D --tag 0.1.0
L1="oci://127.0.0.1:$P1/$NAME:0.1.0@$D"

echo; echo "=== A1 COLD client, PUBLISHER-signed ACTIVE record, no operator record, on_unknown=warn: never clear"
mkdir -p $W/a1; run A1 $W/hA1 "$L1" --project $W/a1 $LOC --status-source $W/pubactive1.json $ST --on-unknown warn
echo "--- A1 state dir (nothing persisted from a publisher non-withdrawal):"; ls $W/hA1/.apm/state 2>/dev/null || echo "    (no state file)"
echo "=== A2 status record with a BAD SIGNATURE"; mkdir -p $W/a2; run A2 $W/hA2 "$L1" --project $W/a2 $LOC --status-source $W/badsig1.json $ST; tree $W/a2
echo "=== A2O same + --override unknown --digest D --reason: still blocks"; mkdir -p $W/a2o
run A2O $W/hA2 "$L1" --project $W/a2o $LOC --status-source $W/badsig1.json $ST --override unknown --digest $D --reason "try to bypass bad signature" --actor dan@contoso; tree $W/a2o
echo "=== A3 CACHE MASKING: warm the cache with manifest evidence from R1, then install via mirror -> R4 (no referrers), origin disabled"
mkdir -p $W/a3w $W/a3 $W/a3r $W/hA3/.apm
run A3-warm $W/hA3 "$L1" --project $W/a3w $LOC --evidence manifest --manifest-key $W/mk.pub
echo "{\"mirrors\": {\"127.0.0.1:$P1\": {\"endpoints\": [\"http://127.0.0.1:$P4\"], \"fallback_to_origin\": false}}}" > $W/hA3/.apm/oci-mirrors.json
run A3 $W/hA3 "$L1" --project $W/a3 $LOC --evidence manifest --manifest-key $W/mk.pub; tree $W/a3
echo "=== A3R control: same warm client via mirror -> R3 (WITH referrers): discovered again per endpoint, crypto result reused"
echo "{\"mirrors\": {\"127.0.0.1:$P1\": {\"endpoints\": [\"http://127.0.0.1:$P3\"], \"fallback_to_origin\": false}}}" > $W/hA3/.apm/oci-mirrors.json
run A3R $W/hA3 "$L1" --project $W/a3r $LOC --evidence manifest --manifest-key $W/mk.pub
echo "=== A4 STRICT FROZEN via mirror R3, origin gone, after an operator withdrawal was seen, status now unreachable, artifact cache WIPED"
mkdir -p $W/a4 $W/a4b
run A4-lock $W/hA4 "$L1" --project $W/a4 $LOC --evidence manifest --manifest-key $W/mk.pub
run A4-seen $W/hA4 "$L1" --project $W/a4b $LOC --evidence manifest --manifest-key $W/mk.pub --status-source $W/wd3.json $ST
kill $R1; sleep 0.3; echo "    R1 (origin) stopped: answering? $(/usr/bin/curl -s -m 2 -o /dev/null -w '%{http_code}' http://127.0.0.1:$P1/v2/ || true)"
rm -rf $W/hA4/.cache; echo "    artifact cache wiped: $(ls $W/hA4/.cache 2>&1 | head -1)"
echo "    state file (outside the cache): $W/hA4/.apm/state/oci-status.json"; sed 's/^/      /' $W/hA4/.apm/state/oci-status.json; echo
mkdir -p $W/hA4/.apm; echo "{\"mirrors\": {\"127.0.0.1:$P1\": {\"endpoints\": [\"http://127.0.0.1:$P3\"], \"fallback_to_origin\": false}}}" > $W/hA4/.apm/oci-mirrors.json
echo "    a4 fingerprint before $(cd $W/a4 && find . -type f -exec shasum -a 256 {} + | sort | shasum -a 256 | cut -c1-16)"
run A4 $W/hA4 "oci://127.0.0.1:$P1/$NAME:9.9.9" --project $W/a4 --frozen $LOC --evidence manifest --manifest-key $W/mk.pub --status-source "http://127.0.0.1:9/status/{digest}" $ST
echo "    a4 fingerprint after  $(cd $W/a4 && find . -type f -exec shasum -a 256 {} + | sort | shasum -a 256 | cut -c1-16)"

echo; echo "=== A5a TRANSPORT: registry 307-redirects blobs to http://example.invalid (non-HTTPS, non-loopback): refused before connecting"
P5=$(freeport); serve $P5 $W/r5 --redirect-blobs-to http://example.invalid; R5=$LASTPID
$FR push --cache $W/h0/.cache/apm-oci --manifest $D --to http://127.0.0.1:$P5/$NAME --tag 0.1.0
mkdir -p $W/a5a; run A5a $W/hA5a "oci://127.0.0.1:$P5/$NAME:0.1.0@$D" --project $W/a5a $LOC --allow-host example.invalid; tree $W/a5a
echo "=== A5b TRANSPORT: token-protected registry R6 redirects blobs to the SAME host on a DIFFERENT port (R7): token never forwarded"
P7=$(freeport); serve $P7 $W/r7; R7=$LASTPID; P6=$(freeport); serve $P6 $W/r6 --require-token --redirect-blobs-to http://127.0.0.1:$P7; R6=$LASTPID
$FR push --cache $W/h0/.cache/apm-oci --manifest $D --to http://127.0.0.1:$P7/$NAME --tag 0.1.0
$FR push --cache $W/h0/.cache/apm-oci --manifest $D --to http://127.0.0.1:$P6/$NAME --tag 0.1.0
: > $W/registry-$P6.log; : > $W/registry-$P7.log
mkdir -p $W/a5b; run A5b $W/hA5b "oci://127.0.0.1:$P6/$NAME:0.1.0@$D" --project $W/a5b $LOC
echo "--- R6 (127.0.0.1:$P6, token origin) server-side audit:"; grep '^req ' $W/registry-$P6.log | sed 's/^/    /'
echo "--- R7 (127.0.0.1:$P7, same host, other port) server-side audit:"; grep '^req ' $W/registry-$P7.log | sed 's/^/    /'
echo "    R7 requests carrying Authorization: $(grep -c 'auth=yes' $W/registry-$P7.log)"

echo; echo "=== A6 genuine --offline, status source configured, nothing remembered: 0 requests"
hcopy $W/h0 $W/hA6; mkdir -p $W/a6; run A6 $W/hA6 "$REF" --project $W/a6 --offline --allow-host 127.0.0.1 --status-source "http://127.0.0.1:9/status/{digest}" $ST --on-unknown warn
echo "=== A7 (= T2 under the exit rule) mirror endpoint http://mirror.example.com: invalid config -> exit 2"
mkdir -p $W/hA7/.apm $W/a7; echo '{"mirrors": {"nvcr.io": {"endpoints": ["http://mirror.example.com"], "fallback_to_origin": false}}}' > $W/hA7/.apm/oci-mirrors.json
run A7 $W/hA7 "$REF" --project $W/a7; tree $W/a7
for p in $PIDS; do kill $p 2>/dev/null; done; sleep 0.3
echo "    registries stopped: $(for p in $PIDS; do kill -0 $p 2>/dev/null && echo "$p:alive" || echo "$p:gone"; done | tr '\n' ' ')"
echo "END $(date '+%Y-%m-%d %H:%M:%S %Z')"
