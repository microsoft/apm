#!/usr/bin/env bash
# Seed a local OCI registry ($REG, plain HTTP on loopback) with the pilot fixtures.
#
#   cosign/pilot-hello     the pilot-hello APS skill, signed by the real cosign (key pair)
#   notation/pilot-hello   the same skill, signed by the real notation (throwaway test CA)
#   unsigned/pilot-hello   the same skill, no signature
#   promoted/pilot-hello   copied from cosign/pilot-hello with `oras cp` WITHOUT -r: no referrers
#
# All four share one manifest digest. Keys and the digest go to $WORK/keys and
# $WORK/digest for scripts/checks.sh. Private keys never leave $WORK.
set -euo pipefail
KIT=$(cd "$(dirname "$0")/.." && pwd)
REG=${REG:-localhost:5000}
WORK=${WORK:-${RUNNER_TEMP:-/tmp}/pilot-kit-work}
T=${TOOLS:-$WORK/tools}
KEYS=$WORK/keys
rm -rf "$WORK/build" "$KEYS" "$WORK/xdg" && mkdir -p "$WORK/build" "$KEYS" "$WORK/xdg/notation"
export COSIGN_PASSWORD="" XDG_CONFIG_HOME="$WORK/xdg"

python3 "$KIT/scripts/build_aps_skill.py" "$KIT/skill/pilot-hello" "$WORK/build"

push() {  # push the skill to repository $1 at tag 1.0.0, print its digest
  (cd "$WORK/build" && "$T/oras" push --plain-http --disable-path-validation "$REG/$1:1.0.0" \
    --artifact-type application/vnd.agentpackage.skill.v1 \
    --config config.json:application/vnd.agentpackage.config.v1+json \
    payload.tar.gz:application/vnd.agentpackage.skill.payload.v1.tar+gzip \
    --annotation org.opencontainers.image.created=1970-01-01T00:00:00Z >/dev/null)
  "$T/oras" resolve --plain-http "$REG/$1:1.0.0"
}

D=$(push cosign/pilot-hello)
[ "$(push notation/pilot-hello)" = "$D" ] && [ "$(push unsigned/pilot-hello)" = "$D" ]
echo "$D" > "$WORK/digest"

# cosign: a key pair, a sigstore bundle referrer, no transparency log (offline pilot).
(cd "$KEYS" && "$T/cosign" generate-key-pair --output-key-prefix cosign >/dev/null 2>&1)
"$T/cosign" sign --key "$KEYS/cosign.key" --tlog-upload=false --allow-http-registry -y \
  --use-signing-config=false --new-bundle-format=true "$REG/cosign/pilot-hello@$D" 2>/dev/null

# notation: a throwaway EC P-384 root and a codeSigning leaf, JWS envelope.
cat > "$WORK/ca.cnf" <<'CNF'
[root]
basicConstraints = critical,CA:TRUE
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
[leaf]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = codeSigning
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
CNF
NK="$WORK/xdg/notation/localkeys" && mkdir -p "$NK"
openssl ecparam -name secp384r1 -genkey -noout -out "$KEYS/notation-root.key" 2>/dev/null
openssl req -x509 -new -key "$KEYS/notation-root.key" -sha384 -days 30 \
  -subj "/O=CNCF Agent Artifacts Pilot/CN=Pilot Test Root CA" \
  -config <(printf '[req]\ndistinguished_name=dn\n[dn]\n'; cat "$WORK/ca.cnf") -extensions root \
  -out "$KEYS/notation-root.crt"
openssl ecparam -name secp384r1 -genkey -noout | openssl pkcs8 -topk8 -nocrypt -out "$NK/pilot.key"
openssl req -new -key "$NK/pilot.key" -subj "/O=CNCF Agent Artifacts Pilot/CN=Pilot Test Signer" \
  -out "$WORK/leaf.csr"
openssl x509 -req -in "$WORK/leaf.csr" -CA "$KEYS/notation-root.crt" -CAkey "$KEYS/notation-root.key" \
  -set_serial 2 -sha384 -days 29 -extfile "$WORK/ca.cnf" -extensions leaf -out "$WORK/leaf.crt" 2>/dev/null
cat "$WORK/leaf.crt" "$KEYS/notation-root.crt" > "$NK/pilot.crt"
printf '{"default":"pilot","keys":[{"name":"pilot","keyPath":"%s","certPath":"%s"}]}\n' \
  "$NK/pilot.key" "$NK/pilot.crt" > "$WORK/xdg/notation/signingkeys.json"
"$T/notation" sign --insecure-registry --signature-format jws "$REG/notation/pilot-hello@$D" >/dev/null

# Promotion that loses the signatures: copy the artifact, not its referrers.
"$T/oras" cp --from-plain-http --to-plain-http "$REG/cosign/pilot-hello:1.0.0" "$REG/promoted/pilot-hello:1.0.0" >/dev/null

# Status signing keys (P-256): the registry operator and the publisher.
for who in operator publisher; do
  openssl ecparam -name prime256v1 -genkey -noout -out "$KEYS/$who.key" 2>/dev/null
  openssl pkey -in "$KEYS/$who.key" -pubout -out "$KEYS/$who.pub"
done
rm -f "$WORK/ca.cnf" "$WORK/leaf.csr" "$WORK/leaf.crt" "$KEYS/notation-root.key"
echo "seeded $REG with $D (cosign/pilot-hello, notation/pilot-hello, unsigned/pilot-hello, promoted/pilot-hello)"
