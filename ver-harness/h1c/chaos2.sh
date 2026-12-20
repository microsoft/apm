#!/bin/bash
# H1c H5 policy chaos (user scope + status). APM env var selects the binary.
APM=${APM:-/tmp/h1c-p/.venv/bin/apm}
B=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); [ -n "$B" ] && [ -f "$B/.safe_rm_owner" ] || { echo "SAFE_RM NEW FAILED ($0)"; exit 9; }; echo "$B" >> ${H1C_LEDGER:-/dev/null}
pkg() { mkdir -p $1/.apm/instructions; printf "name: gpkg\nversion: 1.0.0\n" > $1/apm.yml; printf -- "---\napplyTo: '**'\ndescription: r\n---\n# g\n" > $1/.apm/instructions/g.instructions.md; }
run() { local name=$1; shift; local envs=(); while [ "$1" != "--" ]; do envs+=("$1"); shift; done; shift
  local W=$B/$name; mkdir -p $W/home/.claude; pkg $W/gpkg; [ -n "$SETUP" ] && (cd $W && eval "$SETUP")
  E=(env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1 "${envs[@]//@W@/$W}")
  [ -n "$PRE" ] && (cd $W && "${E[@]}" $APM ${PRE//@W@/$W} >/dev/null 2>&1)
  (cd $W && "${E[@]}" $APM "${@//@W@/$W}" > $W/out 2>&1; echo "rc=$?" >> $W/out)
  echo "===== $name :: apm $* :: pre='$PRE' ${envs[*]}"; grep -vE "^\s*$" $W/out | sed "s#$W#W#g" | cut -c1-400 | head -${N:-14}
  echo "-- $(tail -1 $W/out) user apm.yml: $([ -f $W/home/.apm/apm.yml ] && echo present || echo absent)"; }
PRE='config set policy-source @W@/nope.yml'
run U01-g-source-missing -- install -g @W@/gpkg
run U02-g-source-missing-DISABLE APM_POLICY_DISABLE=1 -- install -g @W@/gpkg
PRE='config set policy-source https://127.0.0.1:9/p.yml'
run U03-g-source-offline -- install -g @W@/gpkg
SETUP='printf "name: org\nversion: 1\nenforcement: blok\n" > pol.yml'; PRE='config set policy-source @W@/pol.yml'
run U04-g-source-invalid -- install -g @W@/gpkg
SETUP=''; PRE='config set policy-source @W@/nope.yml'
run U05-g-policy-status -- policy status -g
PRE=''
run U06-config-set-bad-value -- config set policy-source "not a url::"
SETUP='printf "name: org\nversion: 1\nenforcement: blok\n" > pol.yml'; PRE=''
run P01-policy-status-invalid-source APM_POLICY_SOURCE=@W@/pol.yml -- policy status
SETUP='printf "name: admin\nversion: 1\nrequired: true\nenforcement: block\n" > admin.yml'; PRE='config set policy-source @W@/nope.yml'
run U07-g-admin-required-plus-missing-source-DISABLE APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml APM_POLICY_DISABLE=1 -- install -g @W@/gpkg
/tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$B"
