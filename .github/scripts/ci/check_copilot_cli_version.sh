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
# The pin must be a whole whitespace-delimited token: an optional leading v,
# an optional sentence-final period (so 1.0.122-rc.1, 1.0.122.1, 2.0.0-1.0.122
# or x1.0.122 never pass).
if ! grep -qE "(^|[[:space:]])v?${pin_re}[.]?([[:space:]]|\$)" <<<"$output"; then
    echo "Copilot CLI reports '$output', expected version $pin" >&2
    exit 1
fi
