#!/bin/bash
cd /tmp; APM=${APM:?}; TAG=${TAG:?}
B=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); [ -n "$B" ] && [ -f "$B/.safe_rm_owner" ] || { echo "SAFE_RM NEW FAILED ($0)"; exit 9; }; echo "$B" >> ${H1C_LEDGER:-/dev/null}
inst() { mkdir -p $1/.apm/instructions; printf -- "---\napplyTo: '**'\ndescription: r\n---\n# rule\n" > $1/.apm/instructions/rule.instructions.md; }
world() { local W=$B/$1 kind=$2 ent=$3 oact=${4:-deny}; mkdir -p $W/home $W/p/docs $W/outside; inst $W/p
  printf "name: proj\nversion: 1.0.0\ntargets: [copilot]\n" > $W/p/apm.yml
  if [ "$kind" = link ]; then printf "x\n" > $W/outside/x.md; ln -s $W/outside $W/p/.claude; else mkdir -p $W/p/.claude/rules; printf "# rogue\n" > $W/p/.claude/rules/rogue.md; fi
  printf "name: enterprise\nversion: '1'\nenforcement: block\nunmanaged_files:\n  action: warn\n" > $W/enterprise.yml; chmod 644 $W/enterprise.yml
  local ext=""; [ "$ent" = extends ] && ext="extends: $W/enterprise.yml\n"
  printf "name: org\nversion: '1'\n${ext}enforcement: block\nunmanaged_files:\n  action: $oact\n" > $W/org.yml
  printf "name: child\nversion: '1'\nextends: $W/org.yml\nunmanaged_files:\n  directories: [docs]\n" > $W/child.yml; }
run() { local name=$1 mode=$2 seam=$3; shift 3; local W=$B/$name; local E=(env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1)
  [ "$seam" = seam ] && E+=(APM_TEST_ADMIN_POLICY_FILE=$W/enterprise.yml)
  if [ $mode = flag ]; then (cd $W/p && "${E[@]}" $APM "$@" --policy $W/child.yml > $W/o 2>&1; echo "rc=$?" >> $W/o); else (cd $W/p && "${E[@]}" APM_POLICY_SOURCE=$W/child.yml $APM "$@" > $W/o 2>&1; echo "rc=$?" >> $W/o); fi
  echo "== [$TAG] $name [$mode] :: apm $* :: $(tail -1 $W/o)"; grep -iE "\.claude|unmanaged|link|symlink|\[x\]" $W/o | grep -v "Added apm_modules" | sed "s#$W#W#g" | cut -c1-230 | head -4 | sed 's/^/   /'; }
for m in env flag; do
  for c in "D1:link:extends:no" "D1ctl:link:none:no" "D2:file:extends:no" "D1seam:link:none:seam" "W:link:extends:no:warn"; do IFS=: read n k e s oa <<< "$c"; n=$n-$m; world $n $k $e $oa; run $n $m $s audit --ci; run $n $m $s install; done
done
/tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$B"
