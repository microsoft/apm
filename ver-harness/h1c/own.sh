#!/bin/bash
# H1c over-block check: org deny [.github, .claude], APM's own deployments must not be flagged.
cd /tmp
APM=${APM:?}; TAG=${TAG:?}
B=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); [ -n "$B" ] && [ -f "$B/.safe_rm_owner" ] || { echo "SAFE_RM NEW FAILED ($0)"; exit 9; }; echo "$B" >> ${H1C_LEDGER:-/dev/null}
world() { local W=$B/$1 lsp=$2; mkdir -p $W/home $W/p/pkg/.apm/instructions $W/p/pkg/.apm/skills/demo $W/p/pkg/.apm/agents
  printf -- "---\napplyTo: '**'\ndescription: i\n---\n# instr\n" > $W/p/pkg/.apm/instructions/style.instructions.md
  printf -- "---\nname: demo\ndescription: demo skill\n---\n# demo\n" > $W/p/pkg/.apm/skills/demo/SKILL.md
  printf -- "---\nname: helper\ndescription: helper agent\n---\n# helper\n" > $W/p/pkg/.apm/agents/helper.agent.md
  local L="  lsp:\n    - name: pkg-lsp\n      command: /bin/true\n      args: ['--stdio']\n      extensionToLanguage: {'.fixture': fixture}\n"
  printf "name: pkg\nversion: 1.0.0\n" > $W/p/pkg/apm.yml; [ "$lsp" = pkg ] && printf "dependencies:\n$L" >> $W/p/pkg/apm.yml
  printf "name: proj\nversion: 1.0.0\ntargets: [copilot, claude]\ndependencies:\n  apm:\n    - ./pkg\n" > $W/p/apm.yml; [ "$lsp" = root ] && printf "$L" >> $W/p/apm.yml
  printf "name: org\nversion: '1'\nenforcement: block\nunmanaged_files:\n  action: deny\n  directories: [.github, .claude]\n" > $W/org.yml
  printf "name: child\nversion: '1'\nextends: $W/org.yml\n" > $W/child.yml; }
step() { local W=$B/$1; shift; local E=(env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1)
  if [ "${MODE:-env}" = flag ]; then (cd $W/p && "${E[@]}" $APM "$@" --policy $W/${SRC:-org}.yml > $W/o 2>&1; echo "rc=$?" >> $W/o)
  else (cd $W/p && "${E[@]}" APM_POLICY_SOURCE=$W/${SRC:-org}.yml $APM "$@" > $W/o 2>&1; echo "rc=$?" >> $W/o); fi
  echo "   apm $* :: $(tail -1 $W/o) :: .github=$(find $W/p/.github -type f 2>/dev/null | wc -l) .claude=$(find $W/p/.claude -type f 2>/dev/null | wc -l) lock=$([ -f $W/p/apm.lock.yaml ] && echo y || echo n) lsp.json=$([ -e $W/p/.github/lsp.json ] && echo y || echo n)"
  grep -E "^\s*\[x\]|unmanaged file|Configured" $W/o | sed "s#$W#W#g" | cut -c1-220 | head -3 | sed 's/^/      /'; }
for v in ${VARIANTS:-none pkg root}; do echo "== [$TAG] lsp=$v src=${SRC:-org} mode=${MODE:-env}"; world $v $v; step $v install; step $v install; step $v audit --ci; done
/tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$B"
