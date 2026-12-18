#!/usr/bin/env bash
# Run the blocking legs of .github/workflows/pilot.yml on this machine:
# a registry:3 container on localhost:5000, the pinned tools, the seed, and the
# checks for both agents. Needs docker, python3, jq, openssl, curl and apm.
set -euo pipefail
KIT=$(cd "$(dirname "$0")/.." && pwd)
export WORK=${WORK:-${RUNNER_TEMP:-/tmp}/pilot-kit-work}
docker rm -f pilot-registry >/dev/null 2>&1 || true
docker run -d --name pilot-registry --network host \
  registry:3@sha256:5899cc96578f6bebce9d7cf8a910ced5f15b42ca5914544d2552ba8e89cfb92a >/dev/null
trap 'docker rm -f pilot-registry >/dev/null 2>&1 || true' EXIT
for _ in $(seq 1 50); do curl -sf --max-time 2 http://localhost:5000/v2/ >/dev/null && break; sleep 0.2; done
"$KIT/scripts/install-tools.sh"
"$KIT/scripts/seed.sh"
status=0
for agent in copilot claude; do
  AGENT=$agent "$KIT/scripts/checks.sh" || status=1
done
exit $status
