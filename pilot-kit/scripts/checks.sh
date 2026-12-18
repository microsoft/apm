#!/usr/bin/env bash
# Run the five pilot checks (cncf/toc#2377 issuecomment-7816997544) plus the
# baseline and fixture cells against the seeded registry, for one agent.
#
#   AGENT=copilot|claude scripts/checks.sh
#
# Every cell starts from an empty HOME and project, installs with the real APM
# CLI, and is judged ONLY on machine-readable fields of
# <project>/.apm-local/oci-outcomes.json (pilot_code, decision, status.problem,
# override) plus the exit code. Never on message text. One JSON file per cell
# lands in $WORK/results/<agent>/ for comparison with other clients.
set -uo pipefail
KIT=$(cd "$(dirname "$0")/.." && pwd)
AGENT=${AGENT:?set AGENT to copilot or claude}
REG=${REG:-localhost:5000}
WORK=${WORK:-${RUNNER_TEMP:-/tmp}/pilot-kit-work}
KEYS=$WORK/keys
DIGEST=$(cat "$WORK/digest")
STATUS_PORT=${STATUS_PORT:-8099}
STATUS_URL=http://127.0.0.1:$STATUS_PORT
DEAD_URL=http://127.0.0.1:9  # nothing listens here: a status source that is down
RESULTS=$WORK/results/$AGENT
export APM_NON_INTERACTIVE=1
case $AGENT in
  copilot) SKILLS=.agents/skills ;;   # GitHub Copilot reads project skills here
  claude) SKILLS=.claude/skills ;;    # Claude Code reads project skills here
  *) echo "unknown AGENT $AGENT" >&2; exit 2 ;;
esac

fp() { openssl pkey -pubin -in "$1" -outform DER | sha256sum | cut -d' ' -f1; }
OP_FP=$(fp "$KEYS/operator.pub")
PUB_FP=$(fp "$KEYS/publisher.pub")
ROOT_FP=$(openssl x509 -in "$KEYS/notation-root.crt" -outform DER | sha256sum | cut -d' ' -f1)

rm -rf "$RESULTS" "$WORK/www" && mkdir -p "$RESULTS" "$WORK/www"
python3 -m http.server "$STATUS_PORT" --bind 127.0.0.1 --directory "$WORK/www" >/dev/null 2>&1 &
SERVER=$!
trap 'kill $SERVER 2>/dev/null' EXIT
for _ in $(seq 1 50); do curl -s --max-time 2 -o /dev/null "$STATUS_URL/" && break; sleep 0.1; done

FAILED=0

# -- cell helpers --------------------------------------------------------------

begin() {  # begin <cell> <check>
  CELL=$1 CHECK=$2 NOTES=""
  D=$WORK/cells/$AGENT/$CELL
  rm -rf "$D" && mkdir -p "$D/home/.apm/oci-trust/keys" "$D/project"
}

apm_() { (cd "$D/project" && HOME=$D/home APM_HOME=$D/home/.apm apm "$@"); }

settings() {  # settings <status url or ""> [warn|block]: status keys and source
  cp "$KEYS/operator.pub" "$D/home/.apm/oci-trust/keys/$OP_FP"
  cp "$KEYS/publisher.pub" "$D/home/.apm/oci-trust/keys/$PUB_FP"
  {
    echo "status:"
    echo "  on_unknown: ${2:-warn}"
    echo "  operator_keys: [sha256:$OP_FP]"
    echo "  publisher_keys: [sha256:$PUB_FP]"
    if [ -n "$1" ]; then
      echo "  sources:"
      echo "    - match: '$REG/*'"
      echo "      url: '$1/{digest}'"
    fi
  } > "$D/home/.apm/oci.yml"
}

trust() {  # trust <repository namespace> <cosign|notation>: one visible apm trust add
  if [ "$2" = cosign ]; then
    apm_ trust add "$REG/$1/*" --evidence manifest --key "$KEYS/cosign.pub" --scope user
  else
    apm_ trust add "$REG/$1/*" --evidence manifest --root "$KEYS/notation-root.crt" \
      --fingerprint "sha256:$ROOT_FP" --scope user
  fi >> "$D/trust.log" 2>&1 || { NOTES="apm trust add failed"; return 1; }
}

publish_status() {  # publish_status <entry JSON>...: what $STATUS_URL/<cell>/ serves now
  mkdir -p "$WORK/www/$CELL"
  printf '%s\n' "$@" | jq -s '{records: .}' > "$WORK/www/$CELL/$DIGEST"
}

record() { "$KIT/scripts/status_record.sh" "$KEYS/$1.key" "$1" "$DIGEST" "${@:2}"; }

depend() {  # depend <repository>: apm.yml for this agent, pinned by digest
  printf 'name: pilot-cell\nversion: 0.0.0\ntargets:\n  - %s\ndependencies:\n  apm:\n    - oci://%s/%s:1.0.0@%s\n' \
    "$AGENT" "$REG" "$1" "$DIGEST" > "$D/project/apm.yml"
}

run_install() { apm_ install "$@" > "$D/install.log" 2>&1; EXIT=$?; }

field() { jq -r "(.dependencies // [])[0] | $1" "$D/project/.apm-local/oci-outcomes.json" 2>/dev/null; }

landed() { [ -f "$D/project/$SKILLS/pilot-hello/SKILL.md" ]; }

unpacked() { [ -e "$D/project/$SKILLS/pilot-hello" ] || [ -e "$D/project/apm_modules" ]; }

judge() {  # judge <expected pilot_code|a|b> <expected exit> <expect skill: yes|no> [problem]
  local want=$1 want_exit=$2 want_skill=$3 want_problem=${4:-} ok=true why=()
  local pilot decision problem
  pilot=$(field '.pilot_code // "null"')
  decision=$(field '.decision // "none"')
  problem=$(field '.status.problem // "null"')
  [[ "|$want|" == *"|$pilot|"* ]] || { ok=false; why+=("pilot_code $pilot, want $want"); }
  [ "$EXIT" = "$want_exit" ] || { ok=false; why+=("exit $EXIT, want $want_exit"); }
  if [ "$want_skill" = yes ]; then
    landed || { ok=false; why+=("file check: $SKILLS/pilot-hello/SKILL.md missing"); }
  else
    ! unpacked || { ok=false; why+=("artifact was unpacked"); }
  fi
  if [ -n "$want_problem" ] && [ "$problem" != "$want_problem" ]; then
    ok=false; why+=("status.problem $problem, want $want_problem")
  fi
  [ -z "$NOTES" ] || { ok=false; why+=("$NOTES"); }
  local verdict=pass; $ok || { verdict=fail; FAILED=$((FAILED + 1)); }
  jq -n --arg cell "$CELL" --arg check "$CHECK" --arg agent "$AGENT" --arg verdict "$verdict" \
    --arg want "$want" --argjson want_exit "$want_exit" --arg want_skill "$want_skill" \
    --arg want_problem "$want_problem" --argjson exit "$EXIT" \
    --arg version "$(apm --version 2>/dev/null | tail -1)" --arg why "${why[*]:-}" \
    --slurpfile doc <(cat "$D/project/.apm-local/oci-outcomes.json" 2>/dev/null || echo null) \
    '{client: "apm", client_version: $version, agent: $agent, check: $check, cell: $cell,
      verdict: $verdict, why: $why,
      expected: {pilot_code: ($want | split("|")), exit: $want_exit,
                 skill_file_check: $want_skill, status_problem: (if $want_problem == "" then null else $want_problem end)},
      observed: {exit: $exit, outcomes: $doc[0]}}' > "$RESULTS/$CELL.json"
  printf '[%s] %-8s %-28s %-10s pilot_code=%s decision=%s status.problem=%s exit=%s %s\n' \
    "$verdict" "$AGENT" "$CELL" "$CHECK" "$pilot" "$decision" "$problem" "$EXIT" "${why[*]:-}"
  [ -s "$RESULTS/$CELL.json" ] || { echo "no result JSON for $CELL" >&2; FAILED=$((FAILED + 1)); }
}

# -- baselines: verified installs, both signing tools ----------------------------

for tool in cosign notation; do
  begin "verified-$tool" baseline
  settings "$STATUS_URL/$CELL"
  publish_status "$(record operator active 1)"
  trust "$tool" "$tool" && depend "$tool/pilot-hello" && run_install
  judge null 0 yes
done

# -- fixture: no signature at all ---------------------------------------------------

begin unsigned fixture
settings "$STATUS_URL/$CELL"
trust unsigned cosign && depend unsigned/pilot-hello && run_install
judge missing-evidence 1 no

# -- check 1: registry says withdrawn, digest pinned -------------------------------

begin check1-withdrawn-pinned check-1
settings "$STATUS_URL/$CELL"
publish_status "$(record publisher withdrawn 1)"
trust cosign cosign && depend cosign/pilot-hello && run_install
judge withdrawn 1 no

# -- check 2: status source unreachable; org policy decides ----------------------

for policy in warn block; do
  begin "check2-unreachable-$policy" check-2
  settings "$DEAD_URL" "$policy"
  trust cosign cosign && depend cosign/pilot-hello && run_install
  if [ "$policy" = warn ]; then judge unknown 0 yes unavailable; else judge unknown 1 no unavailable; fi
done

# -- check 3: evidence missing after promotion (oras cp without -r) --------------

begin check3-promoted-without-referrers check-3
settings "$STATUS_URL/$CELL"
trust promoted cosign && depend promoted/pilot-hello && run_install
judge missing-evidence 1 no

# -- check 4: override is recorded, and a second client still fails closed ------

begin check4-override check-4
settings "$STATUS_URL/$CELL"
publish_status "$(record publisher withdrawn 1)"
trust cosign cosign && depend cosign/pilot-hello
run_install --override withdrawn --digest "$DIGEST" --reason "pilot check 4: reproduce an incident"
for key in code digest reason who when; do
  [ -n "$(field ".override.$key // empty")" ] || NOTES="override.$key missing in oci-outcomes.json"
done
judge override-recorded 0 yes
FIRST=$D
begin check4-second-client check-4
settings "$STATUS_URL/check4-override"
trust cosign cosign
cp "$FIRST/project/apm.yml" "$FIRST/project/apm.lock.yaml" "$D/project/"
run_install --frozen
judge withdrawn 1 no

# -- check 5: a stale "clear" record replayed for a withdrawn digest -------------

begin check5-stale-clear-replayed check-5
settings "$STATUS_URL/$CELL"
STALE_CLEAR=$(record operator active 1)
publish_status "$(record publisher withdrawn 2)"
trust cosign cosign && depend cosign/pilot-hello && run_install  # the client sees the withdrawal
publish_status "$STALE_CLEAR"
run_install
judge "withdrawn|unknown" 1 no

# -- fixture: an expired clear record (APM detail: status.problem stale) ---------

begin stale-record fixture
settings "$STATUS_URL/$CELL"
publish_status "$(record operator active 1 "$(date -u -d '-2 days' +%Y-%m-%dT%H:%M:%SZ)" 3600)"
trust cosign cosign && depend cosign/pilot-hello && run_install
judge unknown 1 no stale

echo "$AGENT: $FAILED failing cell(s); per-cell JSON in $RESULTS"
exit $((FAILED > 0))
