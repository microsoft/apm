#!/usr/bin/env bash
# Print one signed status record entry in APM's provisional test format.
#
#   status_record.sh <private key PEM> <operator|publisher> <sha256:digest> \
#                    <active|deprecated|withdrawn> <sequence> [issued_at] [max_age]
#
# The payload is the exact JSON the signature covers; the signature is DER
# ECDSA (SHA-256 for a P-256 key) over those bytes. Wrap entries with
#   jq -s '{records: .}'
# to make the envelope a status source serves. This format is APM's test
# input to the CNCF group, not a standard.
set -euo pipefail
key=$1 authority=$2 subject=$3 status=$4 sequence=$5
issued_at=${6:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}
max_age=${7:-86400}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
printf '{"authority":"%s","issued_at":"%s","max_age":%s,"sequence":%s,"status":"%s","subject":"%s"}' \
  "$authority" "$issued_at" "$max_age" "$sequence" "$status" "$subject" > "$tmp/payload"
openssl dgst -sha256 -sign "$key" -out "$tmp/sig" "$tmp/payload"
jq -cn --arg p "$(base64 -w0 "$tmp/payload")" --arg s "$(base64 -w0 "$tmp/sig")" \
  --arg a "$authority" '{payload: $p, signature: $s, authority: $a}'
