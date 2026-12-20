#!/bin/bash
# #7192 cells (QL P-a..P-d + extras). Run as vscode. APM=<bin> TAG=<label>.
# Modes: S silent/blackhole proxy (accepts, never answers); P dead proxy :9 (closed port) (+strace); U unshare -rn (+strace); X logging proxy answering 502 (counts CONNECT lines); N real network.
cd /tmp; APM=${APM:?}; TAG=${TAG:?}; F=/root/.copilot/session-state/ce938747683c429eacbb67bfdb0cf066/files/h5
B=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); [ -n "$B" ] && [ -f "$B/.safe_rm_owner" ] || { echo "SAFE_RM NEW FAILED ($0)"; exit 9; }; echo "$B" >> ${H1C_LEDGER:-/dev/null}; cp /tmp/h1c-proxy502.py $B/proxy502.py  # runner stages files/h5/proxy502.py there
ORG_ABSENT=h1c-noorg-$(head -c 32 /dev/urandom | tr -dc a-z0-9 | head -c 10)
URL_DEAD=https://h1c-unreachable.invalid/org-policy.yml
URL_LIVE=https://raw.githubusercontent.com/microsoft/apm/970ee2ed896ad6d6be10c56eb10e29237c20dafe/tests/fixtures/policy/apm-policy-target-allow.yml
world() { local W=$B/$1 ffd=${2:-} org=${3:-$ORG_ABSENT}; mkdir -p $W/home $W/p/.apm/instructions $W/p/.claude/rules
  printf -- "---\napplyTo: '**'\ndescription: r\n---\n# rule\n" > $W/p/.apm/instructions/rule.instructions.md
  printf "name: proj\nversion: 1.0.0\ntargets: [claude]\n" > $W/p/apm.yml
  [ -n "$ffd" ] && printf "policy:\n  fetch_failure_default: $ffd\n" >> $W/p/apm.yml
  printf "# rogue\n" > $W/p/.claude/rules/rogue.md
  (cd $W/p && git init -q && git remote add origin ${REMOTE:-https://github.com/$org/proj.git})
  printf "name: org\nversion: '1'\nenforcement: block\nunmanaged_files:\n  action: deny\n  directories: [.claude]\n" > $W/org.yml
  local EXT=$W/org.yml; [ -n "$REL" ] && EXT=./org.yml
  printf "name: child\nversion: '1'\nextends: $EXT\nenforcement: block\n" > $W/child.yml
  [ "${1:0:1}" != K ] && mkdir -p $W/home/.cache/apm && touch $W/home/.cache/apm/last_version_check  # pre-warm daily update check (non-policy contact)
  printf "name: lenient\nversion: '1'\nenforcement: warn\nunmanaged_files:\n  action: warn\n" > $W/lenient.yml; }
# run - <mode P|U|X|N> <label> <ffd unset|block> <env...> -- <apm args...>  (fresh world per run; @W@ = world dir)
run() { local nm=$2 lbl=$3 ffd=$4; [ -n "$ONLY" ] && [[ ! "$lbl-$nm" =~ $ONLY ]] && return; local W=$B/$lbl-$nm-$ffd; world $lbl-$nm-$ffd $([ "$ffd" = block ] && echo block); shift 4; local ev=(); while [ "$1" != "--" ]; do ev+=("${1//@W@/$W}"); shift; done; shift; set -- "${@//@W@/$W}"
  if [ "${lbl:0:1}" = Q ] || [ "${lbl:0:2}" = Tq ] || [ "${lbl:0:2}" = Tu ]; then mkdir -p $W/p/pkg/.apm/instructions; printf -- "---\napplyTo: '**'\ndescription: q\n---\n# q\n" > $W/p/pkg/.apm/instructions/q.instructions.md
    printf "name: pkg\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: h1c-dep-mcp\n      registry: false\n      transport: stdio\n      command: /bin/true\n" > $W/p/pkg/apm.yml
    printf "dependencies:\n  apm:\n    - ./pkg\n" >> $W/p/apm.yml
    (cd $W/p && env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1 GIT_TERMINAL_PROMPT=0 APM_POLICY_DISABLE=1 $APM install --trust-transitive-mcp > $W/o.preinstall 2>&1); echo "   [Q preinstall] rc=$? lock-mcp=$(grep -c h1c-dep-mcp $W/p/apm.lock.yaml 2>/dev/null) mcpjson=$(grep -c h1c-dep-mcp $W/p/.mcp.json 2>/dev/null)"; fi
  if [ "${lbl:0:1}" = M ]; then printf "dependencies:\n  mcp:\n    - io.github.github/github-mcp-server\n    - name: h1c-local\n      registry: false\n      transport: stdio\n      command: /bin/true\n" >> $W/p/apm.yml
    (cd $W/p && env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1 GIT_TERMINAL_PROMPT=0 APM_POLICY_DISABLE=1 $APM install > $W/o.preinstall 2>&1); echo "   [M preinstall] rc=$? lock-mcp=$(grep -c -A3 mcp_servers $W/p/apm.lock.yaml 2>/dev/null) mcpjson=$(ls $W/p/.mcp.json 2>/dev/null | wc -l)"; fi
  if [ "${lbl:0:1}" = G ]; then printf "dependencies:\n  apm:\n    - microsoft/apm-sample-package#v1.0.0\n" >> $W/p/apm.yml
    (cd $W/p && env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1 GIT_TERMINAL_PROMPT=0 APM_POLICY_DISABLE=1 $APM install > $W/o.preinstall 2>&1) || { echo "   PREINSTALL FAILED: $(tail -2 $W/o.preinstall | tr '\n' ' ')"; }
    echo "   [G preinstall] lock=$([ -f $W/p/apm.lock.yaml ] && echo y || echo n) modules=$(ls $W/p/apm_modules 2>/dev/null | tr '\n' ' ')"; fi
  local E=(env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1 GIT_TERMINAL_PROMPT=0 "${ev[@]}") pre=() px=""
  local plog=$W/proxy.$lbl; : > $plog
  if [ $nm = P ]; then px=http://127.0.0.1:9; fi
  if [ $nm = X ] || [ $nm = S ]; then : > $W/port; python3 $B/proxy502.py $plog $W/port $([ $nm = S ] && echo silent) & local ppid=$!; for i in $(seq 50); do [ -s $W/port ] && break; sleep 0.1; done; px=http://127.0.0.1:$(cat $W/port); fi
  [ -n "$px" ] && E+=(HTTPS_PROXY=$px https_proxy=$px HTTP_PROXY=$px http_proxy=$px ALL_PROXY=$px)
  [ $nm = U ] && pre=(unshare -rn)
  local tr=$W/trace.$lbl t0=$(date +%s.%N)
  (cd $W/p && timeout 180 "${pre[@]}" strace -f -qq -e trace=connect -o $tr "${E[@]}" $APM "$@" > $W/o.$lbl 2>&1; echo "rc=$?" >> $W/o.$lbl)
  local dt=$(awk -v a=$t0 -v b=$(date +%s.%N) 'BEGIN{printf "%.1f", b-a}')
  [ -n "$KEEP" ] && { echo "DBG port=$(cat $W/port) px=$px"; grep AF_INET $tr | head -3; cat $plog; }
  { [ $nm = X ] || [ $nm = S ]; } && { kill $ppid 2>/dev/null; wait $ppid 2>/dev/null; }
  local inet=$(grep -cE 'AF_INET6?' $tr) dns=$(grep -cE 'htons\(53\)' $tr) h443=$(grep -cE 'htons\(443\)' $tr)
  local nonlocal=$(grep -E 'AF_INET6?' $tr | grep -vcE 'inet_addr\("127\.|inet_pton\(AF_INET6, "::1"|htons\(53\)')
  local conn=$(grep -c . $plog) hosts=$(sed -E 's/^CONNECT ([^ ]+).*/\1/; s/^([A-Z]+) https?:\/\/([^/]+).*/\2/' $plog | sort | uniq -c | awk '{printf "%s%sx%s", (NR>1?",":""), $2, $1}')
  echo "== [$TAG] $lbl [$nm] :: apm $* :: $(tail -1 $W/o.$lbl) :: wall=${dt}s$(awk -v d=$dt "BEGIN{if (d>25) print \" OVER-BUDGET-25s\"}") :: connect()=$inet (dns:53=$dns direct:443=$h443 nonlocal-nondns=$nonlocal) proxy-requests=$conn ${hosts:+[$hosts]}"
  grep -E "^\s*\[x\]|^\s*\[!\]|Policy violation|could not be loaded|cached" $W/o.$lbl | sed "s#$W#W#g; s#$ORG_ABSENT#ORG#g" | cut -c1-190 | head -3 | sed 's/^/   /'; }
for nm in P U X; do
  echo "-- P-a: audit --ci --policy <local> [$nm]"
  run - $nm Pa1-audit-policy-singlefile unset -- audit --ci --policy @W@/org.yml
  run - $nm Pa2-audit-policy-extendschain unset -- audit --ci --policy @W@/child.yml
  echo "-- P-b: install --policy <local> [$nm]"
  run - $nm Pb1-install-policy-chain unset -- install --policy @W@/child.yml
  run - $nm Pb2-install-envorgdeny+lenientflag unset APM_POLICY_SOURCE=@W@/org.yml -- install --policy @W@/lenient.yml
  echo "-- P-d: APM_POLICY_SOURCE=<local> [$nm]"
  run - $nm Pd1-audit-envsrc-chain unset APM_POLICY_SOURCE=@W@/child.yml -- audit --ci
  run - $nm Pd2-install-envsrc-chain unset APM_POLICY_SOURCE=@W@/child.yml -- install
done
echo "-- G: git dep + lockfile pre-installed [$nm]"
for nm in P U X; do
  run - $nm Ga-audit-policy-chain-gitdep unset -- audit --ci --policy @W@/child.yml
  run - $nm Gd-audit-envsrc-chain-gitdep unset APM_POLICY_SOURCE=@W@/child.yml -- audit --ci
  run - $nm Gb-install-policy-chain-gitdep unset -- install --policy @W@/child.yml
  run - $nm Ge-install-envsrc-chain-gitdep unset APM_POLICY_SOURCE=@W@/child.yml -- install
  run - $nm Gn-audit-nopolicy-gitdep unset -- audit --ci
done
echo "-- M: MCP servers declared in apm.yml (no install beforehand)"
for nm in X U; do
  run - $nm Ma-audit-policy-chain-mcp unset -- audit --ci --policy @W@/child.yml
  run - $nm Md-audit-envsrc-chain-mcp unset APM_POLICY_SOURCE=@W@/child.yml -- audit --ci
  run - $nm Mn-audit-nopolicy-mcp unset -- audit --ci
  run - $nm Mb-install-policy-chain-mcp unset -- install --policy @W@/child.yml
done
echo "-- Q: local-path dependency that declares a stdio MCP server (L3207 world); child extends ${REL:+./org.yml}"
for nm in X U; do
  run - $nm Qa-audit-policy-chain-depmcp unset -- audit --ci --policy @W@/child.yml
  run - $nm Qd-audit-envsrc-chain-depmcp unset APM_POLICY_SOURCE=@W@/child.yml -- audit --ci
  run - $nm Qn-audit-nopolicy-depmcp unset -- audit --ci
  run - $nm Qb-install-policy-chain-depmcp unset -- install --policy @W@/child.yml
  run - $nm Qe-install-envsrc-chain-depmcp unset APM_POLICY_SOURCE=@W@/child.yml -- install
done
echo "-- QU: update --policy in the dep-MCP world"
for nm in X U; do run - $nm Qu-update-policy-chain-depmcp unset -- update --policy @W@/child.yml; done
echo "-- T: timing budget (2*POLICY_FETCH_TIMEOUT+5 = 25s): closed port (P) and blackhole (S); ffd unset/block"
for nm in P S; do for ffd in unset block; do
  run - $nm Tc1-install-nopolicy $ffd -- install
  run - $nm Tc2-audit-ci-nopolicy $ffd -- audit --ci
  run - $nm Tq-install-policy-chain-depmcp $ffd -- install --policy @W@/child.yml
  run - $nm Tu-update-policy-chain-depmcp $ffd -- update --policy @W@/child.yml
  run - $nm Tr-audit-flag-deadurl $ffd -- audit --ci --policy $URL_DEAD
done; done
echo "-- K: cold HOME (update check NOT pre-warmed): all non-policy contacts of an air-gapped run"
for nm in X U; do
  run - $nm Ka-audit-policy-chain-cold unset -- audit --ci --policy @W@/child.yml
  run - $nm Kd-audit-envsrc-chain-cold unset APM_POLICY_SOURCE=@W@/child.yml -- audit --ci
  run - $nm Kb-install-policy-chain-cold unset -- install --policy @W@/child.yml
done
echo "-- P-c: discovery host unreachable (P/U/X) vs reachable-but-absent (N); ffd unset and block"
for ffd in unset block; do for nm in N P U X; do
  run - $nm Pc1-install-nopolicy $ffd -- install
  run - $nm Pc2-audit-ci-nopolicy $ffd -- audit --ci
  run - $nm Pc3-install-policy-chain $ffd -- install --policy @W@/child.yml
done; done
echo "-- extras: explicit unreachable https source (fails closed), cached https source offline"
for nm in P U X; do
  run - $nm R1-audit-env-deadurl block APM_POLICY_SOURCE=$URL_DEAD -- audit --ci
  run - $nm R2-audit-flag-deadurl block -- audit --ci --policy $URL_DEAD
  run - $nm R3-install-env-deadurl block APM_POLICY_SOURCE=$URL_DEAD -- install
done
# cached: one world seeded live, then reused offline
cached() { local W=$B/C; world C block; mkdir -p $W/home/.cache/apm; touch $W/home/.cache/apm/last_version_check; local E=(env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1 GIT_TERMINAL_PROMPT=0 APM_POLICY_SOURCE=$URL_LIVE)
  for c in "N C0-seed-audit-live audit --ci" "P C1-audit-cached-deadproxy audit --ci" "U C2-audit-cached-unshare audit --ci" "U C3-install-cached-unshare install"; do set -- $c; local nm=$1 lbl=$2; shift 2
    local pre=() px=""; [ $nm = P ] && px=http://127.0.0.1:9; [ $nm = U ] && pre=(unshare -rn)
    local E2=("${E[@]}"); [ -n "$px" ] && E2+=(HTTPS_PROXY=$px https_proxy=$px)
    (cd $W/p && timeout 180 "${pre[@]}" strace -f -qq -e trace=connect -o $W/tr.$lbl "${E2[@]}" $APM "$@" > $W/o.$lbl 2>&1; echo "rc=$?" >> $W/o.$lbl)
    echo "== [$TAG] $lbl [$nm] :: apm $* :: $(tail -1 $W/o.$lbl) :: connect()=$(grep -cE 'AF_INET6?' $W/tr.$lbl) nonlocal-nondns=$(grep -E 'AF_INET6?' $W/tr.$lbl | grep -vcE 'inet_addr\("127\.|htons\(53\)')"
    grep -E "cached|Policy violation" $W/o.$lbl | cut -c1-190 | head -2 | sed 's/^/   /'; done; }
[ -z "$ONLY" ] && cached
/tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$B"
