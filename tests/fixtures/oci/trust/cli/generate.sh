#!/usr/bin/env bash
# Regenerates tests/fixtures/oci/trust/cli/ from real CLIs (see README.md).
set -euo pipefail
REG=localhost:5000
OUT=${OUT:-out}  # then copy $OUT/* over tests/fixtures/oci/trust/cli/
T=${TOOLS:-/tmp/ocitools}
export COSIGN_PASSWORD="" XDG_CONFIG_HOME="$PWD/xdg"
rm -rf "$OUT" xdg && mkdir -p "$OUT" xdg
printf 'name: demo-skill\n' > SKILL.md
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -czf skill.tar.gz SKILL.md

push() {  # push the same artifact to repo $1, print its digest
  "$T/oras" push --plain-http --disable-path-validation "$REG/$1:1.0" \
    --artifact-type application/vnd.agentpackage.skill.v1 \
    skill.tar.gz:application/vnd.agentpackage.skill.layer.v1.tar+gzip \
    --annotation org.opencontainers.image.created=1970-01-01T00:00:00Z >/dev/null
  "$T/oras" resolve --plain-http "$REG/$1:1.0"
}

"$T/cosign2" generate-key-pair --output-key-prefix "$OUT/cosign" >/dev/null 2>&1

D=$(push skills/cosign-simplesigning)
"$T/cosign2" sign --key "$OUT/cosign.key" --tlog-upload=false --allow-http-registry -y \
  "$REG/skills/cosign-simplesigning@$D"

D=$(push skills/cosign-bundle)
"$T/cosign3" sign --key "$OUT/cosign.key" --tlog-upload=false --allow-http-registry -y \
  --use-signing-config=false --new-bundle-format=true "$REG/skills/cosign-bundle@$D"

D=$(push skills/notation-jws)
# Throwaway test CA: EC P-384 root and leaf, 10 years, SKI/AKI, codeSigning leaf.
# ("notation cert generate-test" makes a 1-day self-signed leaf without AKI.)
K=xdg/notation/localkeys && mkdir -p "$K"
cat > ca.cnf <<'CNF'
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
openssl ecparam -name secp384r1 -genkey -noout -out root.key
openssl req -x509 -new -key root.key -sha384 -days 3650 -subj "/C=US/O=APM Fixtures/CN=APM Test Root CA" \
  -config <(printf '[req]\ndistinguished_name=dn\n[dn]\n'; cat ca.cnf) -extensions root \
  -out "$OUT/notation-test-root.crt"
openssl ecparam -name secp384r1 -genkey -noout | openssl pkcs8 -topk8 -nocrypt -out "$K/apm-test.key"
openssl req -new -key "$K/apm-test.key" -subj "/C=US/O=APM Fixtures/CN=APM Test Signer" -out leaf.csr
openssl x509 -req -in leaf.csr -CA "$OUT/notation-test-root.crt" -CAkey root.key -set_serial 2 \
  -sha384 -days 3649 -extfile ca.cnf -extensions leaf -out leaf.crt 2>/dev/null
cat leaf.crt "$OUT/notation-test-root.crt" > "$K/apm-test.crt"
printf '{"default":"apm-test","keys":[{"name":"apm-test","keyPath":"%s","certPath":"%s"}]}\n' \
  "$PWD/$K/apm-test.key" "$PWD/$K/apm-test.crt" > xdg/notation/signingkeys.json
"$T/notation" sign --insecure-registry --signature-format jws "$REG/skills/notation-jws@$D"
rm -f root.key leaf.csr leaf.crt ca.cnf

for repo in cosign-simplesigning cosign-bundle notation-jws; do
  "$T/oras" cp -r --from-plain-http "$REG/skills/$repo@$D" --to-oci-layout "$OUT/$repo:subject" >/dev/null
  tag="sha256-${D#sha256:}.sig"
  if "$T/oras" resolve --plain-http "$REG/skills/$repo:$tag" >/dev/null 2>&1; then
    "$T/oras" cp --from-plain-http "$REG/skills/$repo:$tag" --to-oci-layout "$OUT/$repo:$tag" >/dev/null
  fi
done
rm -f "$OUT/cosign.key"
echo "subject $D"
