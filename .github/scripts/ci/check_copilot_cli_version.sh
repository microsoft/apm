#!/usr/bin/env bash
# Usage: check_copilot_cli_version.sh <pinned-version> <copilot --version output>
# Exits 0 only when the output reports exactly the pinned version. Any other
# version (for example a newer build the launcher re-execs from its cache),
# no version, or a missing platform package exits 1 with the reason on stderr.
set -euo pipefail

pin=${1:?pinned version required}
output=${2-}

if grep -qi 'no platform package' <<<"$output"; then
    echo "Copilot CLI has no platform package: $output" >&2
    exit 1
fi
pin_re=${pin//./\\.}
if ! grep -qE "(^|[^0-9.])${pin_re}([^0-9]|\$)" <<<"$output"; then
    echo "Copilot CLI reports '$output', expected version $pin" >&2
    exit 1
fi
