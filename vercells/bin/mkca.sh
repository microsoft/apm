#!/usr/bin/env bash
# Local CA + one leaf cert for every fake host. Idempotent.
set -euo pipefail
d=/opt/vercells/art/ca; mkdir -p $d; cd $d
[ -f bundle.pem ] && exit 0
openssl req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.pem -days 30 -subj "/CN=VER cells CA" 2>/dev/null
cat > leaf.ext <<X
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:api.github.com,DNS:github.com,DNS:raw.githubusercontent.com,DNS:git.acme.test,DNS:policy.example.test,DNS:*.test,DNS:localhost,IP:127.0.0.1
X
openssl req -newkey rsa:2048 -nodes -keyout leaf.key -out leaf.csr -subj "/CN=ver-fake" 2>/dev/null
openssl x509 -req -in leaf.csr -CA ca.pem -CAkey ca.key -CAcreateserial -out leaf.pem -days 30 -extfile leaf.ext 2>/dev/null
cat /etc/ssl/certs/ca-certificates.crt ca.pem > bundle.pem
chmod a+r *
