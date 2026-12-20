#!/bin/bash
# H1c #7084: warn variants of bypass (1)(2) + over-block control (org's own exclude allows the planned write).
cd /tmp
APM=${APM:-/tmp/h1c-p/.venv/bin/apm}
B=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); [ -n "$B" ] && [ -f "$B/.safe_rm_owner" ] || { echo "SAFE_RM NEW FAILED ($0)"; exit 9; }; echo "$B" >> ${H1C_LEDGER:-/dev/null}
inst() { mkdir -p $1/.apm/instructions; printf -- "---\napplyTo: '**'\ndescription: r\n---\n# rule\n" > $1/.apm/instructions/rule.instructions.md; }
run() { local name=$1 src=$2 mode=$3; shift 3; local envs=(); while [ "$1" != "--" ]; do envs+=("$1"); shift; done; shift
  local W=$B/$name; local E=(env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1 "${envs[@]//@W@/$W}")
  if [ "$mode" = flag ]; then (cd $W/p && "${E[@]}" $APM "$@" --policy $W/$src.yml > $W/out 2>&1; echo "rc=$?" >> $W/out)
  else (cd $W/p && "${E[@]}" APM_POLICY_SOURCE=$W/$src.yml $APM "$@" > $W/out 2>&1; echo "rc=$?" >> $W/out); fi
  echo "== $name [$src/$mode] :: apm $* :: $(tail -1 $W/out)"
  grep -E "^\s*\[x\]|unmanaged file|Configured|parent policy" $W/out | sed "s#$W#W#g" | cut -c1-200 | head -3 | sed 's/^/   /'; }
c1() { local W=$B/$1 a=$2; mkdir -p $W/home $W/p/secrets; inst $W/p; printf "name: proj\nversion: 1.0.0\ntargets: [claude]\n" > $W/p/apm.yml; printf "TOP\n" > $W/p/secrets/key.txt
  printf "name: base\nversion: '1'\nenforcement: block\ncompilation:\n  target:\n    allow: [claude, copilot]\n" > $W/base.yml; chmod 644 $W/base.yml
  printf "name: org\nversion: '1'\nenforcement: block\nunmanaged_files:\n  action: $a\n  directories: [secrets]\n" > $W/org.yml
  printf "name: child\nversion: '1'\nextends: $W/org.yml\nunmanaged_files:\n  exclude: ['secrets/**']\n" > $W/child.yml; }
c2() { local W=$B/$1 a=$2 orgex=$3; mkdir -p $W/home $W/p/.github; inst $W/p
  printf "name: proj\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  lsp:\n    - name: root-lsp\n      command: /bin/true\n      args: ['--stdio']\n      extensionToLanguage: {'.fixture': fixture}\n" > $W/p/apm.yml
  printf "name: org\nversion: '1'\nenforcement: block\nunmanaged_files:\n  action: $a\n  directories: [.github]\n$orgex" > $W/org.yml
  printf "name: child\nversion: '1'\nextends: $W/org.yml\nunmanaged_files:\n  exclude: ['.github/lsp.json']\n" > $W/child.yml; }
for m in env flag; do
  for s in org child; do n=W1-$s-$m; c1 $n warn; run $n $s $m APM_TEST_ADMIN_POLICY_FILE=@W@/base.yml -- install; echo "   secrets named: $(grep -c 'secrets/key.txt' $B/$n/out)"; done
  for s in org child; do n=W2-$s-$m; c2 $n warn ""; run $n $s $m -- install --target copilot; echo "   lsp.json named: $(grep -c 'lsp.json -- not tracked' $B/$n/out); file: $([ -e $B/$n/p/.github/lsp.json ] && echo present || echo absent)"; done
  for s in org child; do n=O2-$s-$m; c2 $n deny "  exclude: ['.github/lsp.json']\n"; run $n $s $m -- install --target copilot; echo "   file: $([ -e $B/$n/p/.github/lsp.json ] && echo present || echo absent)"; done
done
/tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$B"
