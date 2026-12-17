#!/bin/bash
# Runs the D2 scenarios under env -i with scratch HOMEs. Network allowlist enforced in-script (nvcr.io, layers.nvcr.io).
set -u
F=/Users/danielmeppiel/.copilot/session-state/fa9bc39f-05c1-4800-91cd-5aaea2b556fe/files
W=$(mktemp -d); echo "WORK=$W"
ROOT=$F/nv-agent-root-cert.pem; RSHA=fc15d9749a8933482b896e2b204fa59dc7bd86aac48e508d159a8c6dd14420fc
D=sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81
REF="oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@$D"
run() { local home=$1; shift; ( cd "$W" && /usr/bin/time -p env -i HOME="$home" PATH=/usr/bin:/bin /usr/bin/python3 "$F/oci_spike.py" "$@" --cache "$home/.cache/apm-oci" --trust-root "$ROOT" --trust-root-sha256 "$RSHA" ) 2>&1; echo "exit=$?"; }
tree() { local n; n=$(cd "$1" 2>/dev/null && find . -mindepth 1 | wc -l | tr -d ' '); [ "$n" = 0 ] && echo "    (empty: 0 entries)"; (cd "$1" 2>/dev/null && find . -mindepth 1 | sort | sed 's/^/    /'); }
mkdir -p $W/h1 $W/h2 $W/p1 $W/p3 $W/p4 $W/p5
echo "=== S1 cold install by tag+digest (HOME h1, project p1)"; run $W/h1 "$REF" --project $W/p1
echo "--- p1 tree"; tree $W/p1 | grep -v -E 'references/|evals/|config/' ; echo "--- p1 lockfile"; cat $W/p1/apm.lock.yaml
echo "=== S2 frozen, tag MOVED (ref says :9.9.9, a tag that does not exist), warm cache h1"; run $W/h1 "oci://nvcr.io/nvidia/skills/openfold3-nim:9.9.9" --project $W/p1 --frozen
echo "=== S3 frozen, tag 9.9.9, COLD cache h2, project p2 = copy of p1 lockfile only"; mkdir -p $W/p2 && cp $W/p1/apm.lock.yaml $W/p2/; run $W/h2 "oci://nvcr.io/nvidia/skills/openfold3-nim:9.9.9" --project $W/p2 --frozen
echo "--- p2 tree (top)"; tree $W/p2 | grep -E 'SKILL.md|lock'
echo "=== S4 TAMPER: flip one byte of the cached layer blob in h1, frozen install into p3 (lock only)"; cp $W/p1/apm.lock.yaml $W/p3/
L=$W/h1/.cache/apm-oci/blobs/sha256/d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402
/usr/bin/python3 -c "import sys;p=sys.argv[1];b=bytearray(open(p,'rb').read());b[5000]^=1;open(p,'wb').write(b)" $L
echo "--- p3 before"; tree $W/p3; run $W/h1 "oci://nvcr.io/nvidia/skills/openfold3-nim:9.9.9" --project $W/p3 --frozen --offline; echo "--- p3 after"; tree $W/p3
echo "=== S5 UNTRUSTED ROOT: a different self-signed P-384 root pinned (fresh project p4, warm cache h2)"
/usr/bin/openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:secp384r1 -nodes -keyout $W/evil.key -out $W/evil.pem -subj /CN=Evil-CA -days 2 >/dev/null 2>&1
ESHA=$(shasum -a 256 $W/evil.pem | cut -d' ' -f1)
( cd $W && env -i HOME=$W/h2 PATH=/usr/bin:/bin /usr/bin/python3 $F/oci_spike.py "$REF" --project $W/p4 --cache $W/h2/.cache/apm-oci --trust-root $W/evil.pem --trust-root-sha256 $ESHA --offline 2>&1; echo "exit=$?" ) | cut -c1-300; echo "--- p4 after"; tree $W/p4
echo "=== S6 WRONG PIN: tag 0.1.0 with a digest the tag does not point to (tag-moved warns, pinned digest wins, registry has no such manifest) (fresh project p5, h2)"
run $W/h2 "oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@sha256:1111111111111111111111111111111111111111111111111111111111111111" --project $W/p5; echo "--- p5 after"; tree $W/p5
echo "=== S7 NETWORK ALLOWLIST: same ref, allowlist only nvcr.io (CDN layers.nvcr.io refused), cold HOME h3"; mkdir -p $W/h3 $W/p6
run $W/h3 "$REF" --project $W/p6 --allow-host nvcr.io; echo "--- p6 after"; tree $W/p6
echo "WORK=$W"
