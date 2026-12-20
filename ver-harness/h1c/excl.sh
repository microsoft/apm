#!/bin/bash
# H1c #7084 probe: a child policy's unmanaged_files.exclude must not widen the org's (tighten-only).
cd /tmp
APM=${APM:-/tmp/h1c-p/.venv/bin/apm}
B=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); [ -n "$B" ] && [ -f "$B/.safe_rm_owner" ] || { echo "SAFE_RM NEW FAILED ($0)"; exit 9; }; echo "$B" >> ${H1C_LEDGER:-/dev/null}
world() { local W=$1 action=$2; mkdir -p $W/home $W/p/.apm/instructions $W/p/.github/instructions $W/p/secrets $W/p/docs
  printf -- "---\napplyTo: '**'\ndescription: r\n---\n# rule\n" > $W/p/.apm/instructions/rule.instructions.md
  printf "name: proj\nversion: 1.0.0\ntargets: [copilot]\n" > $W/p/apm.yml
  printf -- "---\napplyTo: '**'\n---\nrogue\n" > $W/p/.github/instructions/rogue.instructions.md
  printf "TOP-SECRET\n" > $W/p/secrets/key.txt
  printf "doc\n" > $W/p/docs/readme.md
  printf "name: org\nversion: '1'\nenforcement: block\nunmanaged_files:\n  action: $action\n  directories: [.github/instructions, secrets, docs]\n  exclude: ['docs/**']\n" > $W/org.yml
  printf "name: child\nversion: '1'\nextends: $W/org.yml\nunmanaged_files:\n  exclude: ['docs/**', 'secrets/**', '.github/**']\n" > $W/child.yml; }
run() { local name=$1 action=$2 src=$3; shift 3; local W=$B/$name; [ -d $W ] || world $W $action
  local E=(env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1)
  if [ "${MODE:-env}" = flag ]; then (cd $W/p && "${E[@]}" $APM "$@" --policy $W/$src > $W/out.$$ 2>&1; echo "rc=$?" >> $W/out.$$)
  else (cd $W/p && "${E[@]}" APM_POLICY_SOURCE=$W/$src $APM "$@" > $W/out.$$ 2>&1; echo "rc=$?" >> $W/out.$$); fi
  local o=$W/out.$$; local rogue=$(grep -c "rogue.instructions.md" $o) sec=$(grep -c "secrets/key.txt" $o) doc=$(grep -c "docs/readme.md" $o)
  echo "== $name [${MODE:-env}] :: action=$action source=$src :: apm $* :: $(tail -1 $o) :: mentions rogue=$rogue secrets=$sec docs=$doc :: deployed=$(ls $W/p/.github/instructions | tr '\n' ' ')lock=$([ -f $W/p/apm.lock.yaml ] && echo y || echo n)"
  grep -iE "unmanaged|exclude|widen|ignor|refus|floor|parent|rogue|secrets/|\[x\]|\[!\]" $o | sed "s#$W#W#g" | cut -c1-240 | head -8 | sed 's/^/   /'
  : ; }  # r0.3.6: the out file stays in the world; the world goes via safe_rm
for MODE in env flag; do for a in deny warn; do
  run C0-$a-org-only-$MODE $a org.yml audit --ci
  run C0-$a-org-only-$MODE $a org.yml install
  run X-$a-child-$MODE $a child.yml audit --ci
  run X-$a-child-$MODE $a child.yml install
done; done
/tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$B"
