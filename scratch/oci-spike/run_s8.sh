#!/bin/bash
# S8: second registry (throwaway stdlib distribution-spec registry on 127.0.0.1), mirror map, frozen replay.
set -u
F=/Users/danielmeppiel/.copilot/session-state/fa9bc39f-05c1-4800-91cd-5aaea2b556fe/files
W=$(mktemp -d); echo "WORK=$W"
ROOT=$F/nv-agent-root-cert.pem; RSHA=fc15d9749a8933482b896e2b204fa59dc7bd86aac48e508d159a8c6dd14420fc
D=sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81
NGC="oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@$D"
PY="env -i PATH=/usr/bin:/bin /usr/bin/python3"
run() { local home=$1; shift; ( cd "$W" && /usr/bin/time -p env -i HOME="$home" PATH=/usr/bin:/bin /usr/bin/python3 "$F/oci_spike.py" "$@" --cache "$home/.cache/apm-oci" --trust-root "$ROOT" --trust-root-sha256 "$RSHA" ) 2>&1 | grep -v -E '^(user|sys) ' | cut -c1-400; echo "exit=${PIPESTATUS[0]}"; }
tree() { local n; n=$(cd "$1" 2>/dev/null && find . -mindepth 1 | wc -l | tr -d ' '); [ "$n" = 0 ] && echo "    (empty: 0 entries)"; (cd "$1" 2>/dev/null && find . -mindepth 1 -maxdepth 3 | sort | sed 's/^/    /'); }
lockf() { /usr/bin/python3 -c "import json,sys;d=json.load(open(sys.argv[1]))['dependencies'][0];print('    '+' '.join(f'{k}={d.get(k)}' for k in ('repo_url','resolved_url','resolved_hash','content_hash')))" $1; }
mkdir -p $W/h0 $W/p0 $W/hA $W/pA $W/hB/.apm $W/pB $W/hC/.apm $W/pC $W/hD/.apm $W/pD $W/reg
echo "=== S8.0 NGC origin install (cold HOME h0) to produce the NGC-made lockfile"; run $W/h0 "$NGC" --project $W/p0 | grep -E '^\[\+\] (apm.lock|deployed)|^DEP|exit='
PORT=$(/usr/bin/python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])')
$PY $F/fake_registry.py serve --root $W/reg --port $PORT 2>$W/registry.log & RP=$!
trap 'kill $RP 2>/dev/null' EXIT
for i in 1 2 3 4 5 6 7 8 9 10; do /usr/bin/curl -s -o /dev/null http://127.0.0.1:$PORT/v2/ && break; sleep 0.3; done
echo "=== S8.1 local registry pid=$RP on 127.0.0.1:$PORT; push NGC artifact BY DIGEST from h0 cache (no cosign .sig tag, like oras cp -r)"
$PY $F/fake_registry.py push --cache $W/h0/.cache/apm-oci --manifest $D --to http://127.0.0.1:$PORT/nvidia/skills/openfold3-nim --tag 0.1.0
echo "    mirror tags: $(/usr/bin/curl -s http://127.0.0.1:$PORT/v2/nvidia/skills/openfold3-nim/tags/list)"
echo "    NGC    tags: (0.1.0 + sha256-00a7cce1...sig per earlier probe)"
LOC="oci://127.0.0.1:$PORT/nvidia/skills/openfold3-nim:0.1.0@$D"
echo "=== S8(a) install from the local registry BY THE SAME DIGEST, fresh project pA, cold HOME hA, allowlist 127.0.0.1 only"
run $W/hA "$LOC" --project $W/pA --plain-http 127.0.0.1 --allow-host 127.0.0.1
echo "--- lockfile compare (NGC p0 vs local pA)"; lockf $W/p0/apm.lock.yaml; lockf $W/pA/apm.lock.yaml
echo "--- deployed tree identical? $(cd $W/p0 && find .agents .claude -type f -exec shasum -a 256 {} + | sort | shasum -a 256 | cut -c1-16) vs $(cd $W/pA && find .agents .claude -type f -exec shasum -a 256 {} + | sort | shasum -a 256 | cut -c1-16)"
echo "=== S8(b) --frozen replay of the NGC-made lockfile through a MIRROR MAP in user config (\$HOME/.apm/oci-mirrors.json), apm.yml/lock untouched; allowlist 127.0.0.1 only (nvcr.io unreachable by policy)"
printf '{"mirrors": {"nvcr.io": {"endpoints": ["http://127.0.0.1:%s"], "fallback_to_origin": false}}}\n' $PORT > $W/hB/.apm/oci-mirrors.json; echo "    config: $(cat $W/hB/.apm/oci-mirrors.json)"
cp $W/p0/apm.lock.yaml $W/pB/; run $W/hB "oci://nvcr.io/nvidia/skills/openfold3-nim:9.9.9" --project $W/pB --frozen --allow-host 127.0.0.1
echo "--- lockfile byte-identical to NGC-made one? $(cmp -s $W/p0/apm.lock.yaml $W/pB/apm.lock.yaml && echo YES || echo NO)"; echo "--- ledger"; cat $W/pB/apm_modules/.apm-ledger/receipts.jsonl
echo "=== S8(b-neg) mirror serves TAMPERED layer bytes (one byte flipped in the mirror's blob store), frozen, cold HOME hC"
cp $W/hB/.apm/oci-mirrors.json $W/hC/.apm/; cp $W/p0/apm.lock.yaml $W/pC/
/usr/bin/python3 -c "import sys;p=sys.argv[1];b=bytearray(open(p,'rb').read());b[777]^=1;open(p,'wb').write(b)" $W/reg/blobs/d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402
run $W/hC "oci://nvcr.io/nvidia/skills/openfold3-nim:9.9.9" --project $W/pC --frozen --allow-host 127.0.0.1; echo "--- pC after"; tree $W/pC
echo "=== S8(b-fallback) mirror DOWN (closed port) with fallback_to_origin=true: falls back to nvcr.io, same digest, cold HOME hD"
printf '{"mirrors": {"nvcr.io": {"endpoints": ["http://127.0.0.1:9"], "fallback_to_origin": true}}}\n' > $W/hD/.apm/oci-mirrors.json; cp $W/p0/apm.lock.yaml $W/pD/
run $W/hD "oci://nvcr.io/nvidia/skills/openfold3-nim:9.9.9" --project $W/pD --frozen --allow-host 127.0.0.1 --allow-host nvcr.io --allow-host layers.nvcr.io | grep -E '^\[|^DEP|exit=|real'
kill $RP; wait $RP 2>/dev/null; trap - EXIT
echo "=== registry stopped: pid $RP alive? $(kill -0 $RP 2>/dev/null && echo yes || echo no); port $PORT answering? $(/usr/bin/curl -s -m 2 -o /dev/null -w '%{http_code}' http://127.0.0.1:$PORT/v2/ || true)"
echo "--- registry request log (count by method)"; grep -o -E '"(GET|HEAD|PUT|POST) ' $W/registry.log | sort | uniq -c
echo "WORK=$W"
