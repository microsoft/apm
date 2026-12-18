#!/usr/bin/env bash
# Download the pinned oras, cosign and notation releases into $TOOLS and check
# each file against the sha256 published in the release checksum files.
set -euo pipefail
TOOLS=${TOOLS:-${WORK:-${RUNNER_TEMP:-/tmp}/pilot-kit-work}/tools}
mkdir -p "$TOOLS" && cd "$TOOLS"

fetch() {  # url file sha256
  [ -f "$2" ] && echo "$3  $2" | sha256sum -c --quiet - 2>/dev/null && return 0
  curl -sSfL -o "$2" "$1"
  echo "$3  $2" | sha256sum -c --quiet -
}

fetch https://github.com/oras-project/oras/releases/download/v1.5.0/oras_1.5.0_linux_amd64.tar.gz \
  oras.tar.gz a3f9600ede822fa0eacc1160cb27243c1253f62cf2ddada7bebe203c551e6bb6
fetch https://github.com/sigstore/cosign/releases/download/v3.1.7/cosign-linux-amd64 \
  cosign 51c91de4d1a42872db0067b48518175e8cb08f6c1d53c21bdc8cb1c552f53afe
fetch https://github.com/notaryproject/notation/releases/download/v1.3.2/notation_1.3.2_linux_amd64.tar.gz \
  notation.tar.gz e1a0f060308086bf8020b2d31defb7c5348f133ca0dba6a1a7820ef3cbb6dfe5
tar xzf oras.tar.gz oras
tar xzf notation.tar.gz notation
chmod +x oras cosign notation
echo "tools ready in $TOOLS: oras 1.5.0, cosign 3.1.7, notation 1.3.2"
