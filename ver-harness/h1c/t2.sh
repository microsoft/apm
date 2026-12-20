#!/bin/bash
# T2 two-origin memo cells. Run as vscode. APM=<bin> TAG=<label>. Update stamp pre-warmed; fresh world per cell.
cd /tmp; APM=${APM:?}; TAG=${TAG:?}; B=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); [ -n "$B" ] && [ -f "$B/.safe_rm_owner" ] || { echo "SAFE_RM NEW FAILED ($0)"; exit 9; }; echo "$B" >> ${H1C_LEDGER:-/dev/null}; cp /tmp/h1c-proxysel.py $B/proxysel.py
FIX=microsoft/apm/970ee2ed896ad6d6be10c56eb10e29237c20dafe/tests/fixtures/policy/apm-policy-target-allow.yml
LIVE=https://raw.githubusercontent.com/$FIX; PORT8443=https://raw.githubusercontent.com:8443/$FIX
cell() { local lbl=$1 silent=$2; shift 2; local W=$B/$lbl; local ev=(); while [ "$1" != "--" ]; do ev+=("$1"); shift; done; shift
  mkdir -p $W/home/.cache/apm $W/p/.apm/instructions; touch $W/home/.cache/apm/last_version_check
  printf -- "---\napplyTo: '**'\ndescription: r\n---\n# rule\n" > $W/p/.apm/instructions/rule.instructions.md
  printf "name: proj\nversion: 1.0.0\ntargets: [claude]\n" > $W/p/apm.yml
  (cd $W/p && git init -q && git remote add origin ${REMOTE:-https://github.com/h1c-noorg-t2x9q/proj.git})
  python3 $B/proxysel.py $W/plog $W/port "$silent" & local pp=$!; for i in $(seq 50); do [ -s $W/port ] && break; sleep 0.1; done; local px=http://127.0.0.1:$(cat $W/port)
  local t0=$(date +%s.%N)
  (cd $W/p && timeout 180 env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1 GIT_TERMINAL_PROMPT=0 HTTPS_PROXY=$px https_proxy=$px HTTP_PROXY=$px http_proxy=$px "${ev[@]}" $APM "$@" > $W/o 2>&1; echo "rc=$?" >> $W/o)
  local dt=$(awk -v a=$t0 -v b=$(date +%s.%N) 'BEGIN{printf "%.1f", b-a}'); kill $pp 2>/dev/null; wait $pp 2>/dev/null
  echo "== [$TAG] $lbl :: apm $* :: $(tail -1 $W/o) :: wall=${dt}s :: silent=[$silent]"
  sed 's/^/   proxy: /' $W/plog | sed -E 's#/microsoft/apm/[^ ]+##' | sort | uniq -c
  grep -E "^\s*\[x\]|^\s*\[!\]|violation|Timeout|did not answer|cached" $W/o | sed "s#$W#W#g" | cut -c1-200 | head -4 | sed 's/^/   /'; }
# T2a: discovery host (api.github.com:443) silent + answering explicit --policy on raw.githubusercontent.com:443
cell T2a-install-discsilent+livepolicy api.github.com:443 -- install --policy $LIVE
cell T2a-update-discsilent+livepolicy api.github.com:443 -- update --policy $LIVE
# T2b: same host, different port: env source raw:8443 silent + --policy raw:443 answering
cell T2b-install-sameh-8443silent+443live raw.githubusercontent.com:8443 APM_POLICY_SOURCE=$PORT8443 -- install --policy $LIVE
# T2c: control - only the answering explicit policy, discovery answering too (nothing silent)
# T2e: same host, different port, in ONE command: discovery against a remote on raw.githubusercontent.com goes to raw:443 (silent),
#   then --policy https://raw.githubusercontent.com:8443/... (the proxy tunnels :8443 to the real :443, so that origin answers).
REMOTE=https://raw.githubusercontent.com/h1c-org/proj.git cell T2e-install-disc443silent+8443live raw.githubusercontent.com:443 -- install --policy $PORT8443
cell T2c-install-nothing-silent none:0 -- install --policy $LIVE
# T2d: the answering host silent on its own port (memo must time it out once)
cell T2d-install-livepolicy-silent raw.githubusercontent.com:443 -- install --policy $LIVE
/tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$B"
