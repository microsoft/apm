#!/usr/bin/env bash
# The live NGC leg: install the kit's apm.yml (nvcr.io openfold3-nim, pinned by
# digest) with --frozen from a clean copy, exactly as the README quickstart does,
# and judge it on oci-outcomes.json. Needs network access to nvcr.io.
#
#   AGENT=copilot|claude scripts/ngc-live.sh
#
# NGC publishes no manifest signature yet, so this leg trusts the WEAKER
# content-only profile (--evidence oms-payload: NVIDIA's OpenSSF Model Signing
# bundle inside the payload, checked in memory after the layer is downloaded).
set -uo pipefail
KIT=$(cd "$(dirname "$0")/.." && pwd)
AGENT=${AGENT:?set AGENT to copilot or claude}
WORK=${WORK:-${RUNNER_TEMP:-/tmp}/pilot-kit-work}
ROOT_FP=sha256:6f1bb875b77aea3fc878a7a3237497235c53657601375c0ef4bdcde69e843782
case $AGENT in copilot) SKILLS=.agents/skills ;; claude) SKILLS=.claude/skills ;; *) exit 2 ;; esac
D=$WORK/ngc/$AGENT
rm -rf "$D" && mkdir -p "$D/home/.apm" "$D/project" "$WORK/results/$AGENT"
cp "$KIT/apm.yml" "$KIT/apm.lock.yaml" "$D/project/"
export HOME=$D/home APM_HOME=$D/home/.apm APM_NON_INTERACTIVE=1
cd "$D/project" || exit 1
apm trust add 'nvcr.io/nvidia/skills/*' --evidence oms-payload \
  --root "$KIT/trust/nv-agent-root-cert.pem" --fingerprint "$ROOT_FP" --scope user
apm install --frozen; EXIT=$?
doc=.apm-local/oci-outcomes.json
jq -n --arg agent "$AGENT" --argjson exit "$EXIT" --slurpfile doc <(cat "$doc" 2>/dev/null || echo null) \
  '{client: "apm", agent: $agent, check: "ngc-live", cell: "ngc-openfold3-nim",
    expected: {pilot_code: ["unknown"], decision: "allow", exit: 0},
    observed: {exit: $exit, outcomes: $doc[0]}}' > "$WORK/results/$AGENT/ngc-live.json"
pilot=$(jq -r '.dependencies[0].pilot_code // "null"' "$doc" 2>/dev/null)
decision=$(jq -r '.dependencies[0].decision // "none"' "$doc" 2>/dev/null)
echo "ngc-live $AGENT: pilot_code=$pilot decision=$decision exit=$EXIT"
# NGC publishes no status record: a genuine unknown, which the default policy (warn) allows.
[ "$EXIT" = 0 ] && [ "$pilot" = unknown ] && [ "$decision" = allow ] \
  && [ -f "$SKILLS/openfold3-nim/SKILL.md" ] && echo "file check: $SKILLS/openfold3-nim/SKILL.md present"
