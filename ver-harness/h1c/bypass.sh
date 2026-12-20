#!/bin/bash
# H1c #7084 Copilot bypass candidates (deny), each with a parent-alone control.
cd /tmp
APM=${APM:-/tmp/h1c-p/.venv/bin/apm}
B=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); [ -n "$B" ] && [ -f "$B/.safe_rm_owner" ] || { echo "SAFE_RM NEW FAILED ($0)"; exit 9; }; echo "$B" >> ${H1C_LEDGER:-/dev/null}
inst() { mkdir -p $1/.apm/instructions; printf -- "---\napplyTo: '**'\ndescription: r\n---\n# rule\n" > $1/.apm/instructions/rule.instructions.md; }
run() { # name src(org|child) mode(env|flag) extraenv -- args
  local name=$1 src=$2 mode=$3; shift 3; local envs=(); while [ "$1" != "--" ]; do envs+=("$1"); shift; done; shift
  local W=$B/$name; local E=(env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1 "${envs[@]//@W@/$W}")
  if [ "$mode" = flag ]; then (cd $W/p && "${E[@]}" $APM "$@" --policy $W/$src.yml > $W/out 2>&1; echo "rc=$?" >> $W/out)
  else (cd $W/p && "${E[@]}" APM_POLICY_SOURCE=$W/$src.yml $APM "$@" > $W/out 2>&1; echo "rc=$?" >> $W/out); fi
  echo "== $name [$src/$mode] :: apm $* :: $(tail -1 $W/out)"
  grep -E "^\s*\[x\]|unmanaged|parent policy|secrets/|lsp.json|\.claude|link" $W/out | grep -v "Added apm_modules" | sed "s#$W#W#g" | cut -c1-230 | head -5 | sed 's/^/   /'; }
# ---------- (1) composed over a base layer with no unmanaged rule ----------
c1() { local W=$B/$1; mkdir -p $W/home $W/p/secrets; inst $W/p; printf "name: proj\nversion: 1.0.0\ntargets: [claude]\n" > $W/p/apm.yml; printf "TOP\n" > $W/p/secrets/key.txt
  printf "name: base\nversion: '1'\nenforcement: block\ncompilation:\n  target:\n    allow: [claude, copilot]\n" > $W/base.yml; chmod 644 $W/base.yml
  printf "name: org\nversion: '1'\nenforcement: block\nunmanaged_files:\n  action: deny\n  directories: [secrets]\n" > $W/org.yml
  printf "name: child\nversion: '1'\nextends: $W/org.yml\nunmanaged_files:\n  exclude: ['secrets/**']\n" > $W/child.yml; }
for m in env flag; do for s in org child; do n=B1-$s-$m; c1 $n; run $n $s $m APM_TEST_ADMIN_POLICY_FILE=@W@/base.yml -- install; echo "   secrets flagged: $(grep -c 'secrets/key.txt' $B/$n/out)"; done; done
# ---------- (2) planned absent file .github/lsp.json ----------
c2() { local W=$B/$1; mkdir -p $W/home $W/p/.github; inst $W/p
  printf "name: proj\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  lsp:\n    - name: root-lsp\n      command: /bin/true\n      args: ['--stdio']\n      extensionToLanguage: {'.fixture': fixture}\n" > $W/p/apm.yml
  printf "name: org\nversion: '1'\nenforcement: block\nunmanaged_files:\n  action: deny\n  directories: [.github]\n" > $W/org.yml
  printf "name: child\nversion: '1'\nextends: $W/org.yml\nunmanaged_files:\n  exclude: ['.github/lsp.json']\n" > $W/child.yml; }
for m in env flag; do for s in org child; do n=B2-$s-$m; c2 $n; run $n $s $m -- install --target copilot; echo "   .github/lsp.json after: $([ -e $B/$n/p/.github/lsp.json ] && echo PRESENT || echo absent)"; done; done
# ---------- (3) symlinked .claude pointing outside + child directories narrowing ----------
c3() { local W=$B/$1; mkdir -p $W/home $W/p/docs $W/outside-claude; inst $W/p; ln -s $W/outside-claude $W/p/.claude
  printf "name: proj\nversion: 1.0.0\ntargets: [claude]\n" > $W/p/apm.yml
  printf "name: org\nversion: '1'\nenforcement: block\nunmanaged_files:\n  action: deny\n  directories: [.claude]\n" > $W/org.yml
  printf "name: child\nversion: '1'\nextends: $W/org.yml\nunmanaged_files:\n  directories: [docs]\n" > $W/child.yml; }
for m in env flag; do for s in org child; do n=B3-$s-$m; c3 $n; run $n $s $m -- install; echo "   files written through link (outside-claude): $(find $B/$n/outside-claude -type f | wc -l); .claude still a link: $([ -L $B/$n/p/.claude ] && echo y || echo n)"; done; done
# ---------- (3b) regular .claude, child narrows directories to [docs] ----------
c3b() { local W=$B/$1; mkdir -p $W/home $W/p/docs $W/p/.claude/rules; inst $W/p; printf "# rogue\n" > $W/p/.claude/rules/rogue.md
  printf "name: proj\nversion: 1.0.0\ntargets: [claude]\n" > $W/p/apm.yml
  printf "name: org\nversion: '1'\nenforcement: block\nunmanaged_files:\n  action: deny\n  directories: [.claude]\n" > $W/org.yml
  printf "name: child\nversion: '1'\nextends: $W/org.yml\nunmanaged_files:\n  directories: [docs]\n" > $W/child.yml; }
for m in env flag; do for s in org child; do n=B3b-$s-$m; c3b $n; run $n $s $m -- install; echo "   rogue flagged: $(grep -c 'rogue.md' $B/$n/out)"; done; done
/tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$B"
