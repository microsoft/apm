#!/bin/bash
# H1c token canary: GITHUB_APM_PAT/GITHUB_TOKEN set to a unique fake; grep every output and written file.
cd /tmp
APM=${APM:-/tmp/h1c-p/.venv/bin/apm}
B=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); [ -n "$B" ] && [ -f "$B/.safe_rm_owner" ] || { echo "SAFE_RM NEW FAILED ($0)"; exit 9; }; echo "$B" >> ${H1C_LEDGER:-/dev/null}
CAN="ghp_VERCANARY$(head -c 64 /dev/urandom | tr -dc 'A-Za-z0-9' | head -c 30)"
echo "canary length ${#CAN} (value not printed)"
GOOD="name: org\nversion: '1'\nenforcement: block\ncompilation:\n  target:\n    allow: [claude]\n"
mkproj() { local p=$1; mkdir -p $p/.apm/instructions; printf -- "---\napplyTo: '**'\ndescription: r\n---\n# rule\n" > $p/.apm/instructions/rule.instructions.md; printf "name: proj\nversion: 1.0.0\ntargets: [claude]\n" > $p/apm.yml; }
run() { local name=$1; shift; local W=$B/$name; mkdir -p $W/home; mkproj $W/proj; printf "$GOOD" > $W/pol.yml
  [ -n "$DEP" ] && printf "dependencies:\n  apm:\n    - git: $DEP\n" >> $W/proj/apm.yml
  (cd $W/proj && env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1 GIT_TERMINAL_PROMPT=0 \
     GITHUB_APM_PAT=$CAN GITHUB_TOKEN=$CAN APM_POLICY_SOURCE=$W/pol.yml $APM "$@" > $W/stdout 2> $W/stderr; echo "rc=$?" > $W/rc)
  local files=$(find $W -type f | wc -l)
  local hits=$(grep -rlF -- "$CAN" $W 2>/dev/null | sed "s#$W/##")
  local partial=$(grep -rlF -- "${CAN:0:20}" $W 2>/dev/null | wc -l)
  echo "== $name :: apm $* ${DEP:+dep=$DEP} :: $(cat $W/rc) :: files=$files hits=$(echo -n "$hits" | grep -c .) prefix20-hits=$partial"
  [ -n "$hits" ] && echo "   HIT FILES: $hits"
  grep -hE "^\[x\]|^\[\*\]|^\[!\]" $W/stdout $W/stderr | head -4 | cut -c1-220 | sed 's/^/   /'
  TOTAL=$((TOTAL+files)); }
TOTAL=0
DEP='' run C1-passing-install install
DEP='' run C2-policy-blocked install --target copilot
DEP='https://127.0.0.1:9/canary-org/canary-repo.git' run C3a-unreachable-https-dep install
DEP='https://github.com/apm-canary-nonexistent-zz9/none-zz9.git' run C3b-github-nonexistent-dep install
echo "TOTAL files scanned: $TOTAL"
/tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$B"
