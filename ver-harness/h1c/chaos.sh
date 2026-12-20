#!/bin/bash
# H1c H5 policy chaos (project scope). APM env var selects the binary.
APM=${APM:-/tmp/h1c-p/.venv/bin/apm}
BASE=$(/tmp/h1c-safe_rm.sh new --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} --dir); [ -n "$BASE" ] && [ -f "$BASE/.safe_rm_owner" ] || { echo "SAFE_RM NEW FAILED ($0)"; exit 9; }; echo "$BASE" >> ${H1C_LEDGER:-/dev/null}
GOOD="name: org\nversion: '1'\nenforcement: block\ncompilation:\n  target:\n    allow: [claude]\n"
mkproj() { local p=$1; mkdir -p $p/.apm/instructions; printf -- "---\napplyTo: '**'\ndescription: r\n---\n# rule\n" > $p/.apm/instructions/rule.instructions.md; printf "name: proj\nversion: 1.0.0\ntargets: [claude]\n" > $p/apm.yml; }
run() { local name=$1; shift; local envs=(); while [ "$1" != "--" ]; do envs+=("$1"); shift; done; shift
  local W=$BASE/$name; mkdir -p $W/home; mkproj $W/proj
  [ -n "$SETUP" ] && (cd $W && eval "$SETUP")
  (cd $W/proj && env -i PATH=/usr/bin:/bin HOME=$W/home APM_HOME=$W/home/.apm APM_NON_INTERACTIVE=1 "${envs[@]//@W@/$W}" $APM "$@" > $W/out 2>&1; echo "rc=$?" >> $W/out)
  echo "===== $name :: apm $* :: ${envs[*]//@W@/W}"
  grep -vE "^\s*$" $W/out | sed "s#$W#W#g" | cut -c1-400 | head -12
  echo "-- $(tail -1 $W/out) .claude=$(find $W/proj/.claude -type f 2>/dev/null | wc -l) .github=$(find $W/proj/.github -type f 2>/dev/null | wc -l) lock=$([ -f $W/proj/apm.lock.yaml ] && echo y || echo n)"; }
SETUP='printf "'"$GOOD"'" > pol.yml'
run S01-good-source APM_POLICY_SOURCE=@W@/pol.yml -- install
run S02-good-source-violating APM_POLICY_SOURCE=@W@/pol.yml -- install --target copilot
SETUP='printf "name: org\nenforcement: [block\n  : : bad\n" > pol.yml'
run S03-malformed-source APM_POLICY_SOURCE=@W@/pol.yml -- install
SETUP='printf "name: org\nversion: 1\nenforcement: blok\ncompilation: 7\n" > pol.yml'
run S04-schema-invalid-source APM_POLICY_SOURCE=@W@/pol.yml -- install
SETUP=''
run S05-missing-source-file APM_POLICY_SOURCE=@W@/nope.yml -- install
SETUP='printf "'"$GOOD"'" > pol.yml; chmod 000 pol.yml'
run S06-unreadable-source APM_POLICY_SOURCE=@W@/pol.yml -- install
SETUP=''
run S07-offline-https-source APM_POLICY_SOURCE=https://127.0.0.1:9/apm-policy.yml -- install
SETUP='printf "'"$GOOD"'" > pol.yml'
run S08-disable-no-required APM_POLICY_SOURCE=@W@/pol.yml APM_POLICY_DISABLE=1 -- install --target copilot
run S09-no-policy-with-source APM_POLICY_SOURCE=@W@/pol.yml -- install --no-policy
SETUP='printf "name: admin\nversion: 1\nrequired: true\nenforcement: block\ncompilation:\n  target:\n    allow: [claude]\n" > admin.yml; chmod 644 admin.yml'
run A01-admin-required-ok APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml -- install
run A02-admin-required-violate APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml -- install --target copilot
run A03-admin-required-DISABLE APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml APM_POLICY_DISABLE=1 -- install --target copilot
run A04-admin-required-no-policy APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml -- install --target copilot --no-policy
run A05-admin-required-status APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml -- policy status
SETUP='printf "name: admin\nrequired: true\nenforcement: [block\n" > admin.yml; chmod 644 admin.yml'
run A06-admin-required-malformed APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml -- install
run A07-admin-required-malformed-DISABLE APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml APM_POLICY_DISABLE=1 -- install
SETUP='printf "name: admin\nversion: 1\nrequired: true\nextends: ./parent-missing.yml\n" > admin.yml; chmod 644 admin.yml'
run A08-admin-required-extends-missing APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml -- install
SETUP='printf "name: admin\nversion: 1\nrequired: true\nextends: https://127.0.0.1:9/p.yml\n" > admin.yml; chmod 644 admin.yml'
run A09-admin-extends-url APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml -- install
SETUP='printf "name: admin\nversion: 1\nrequired: true\n" > admin.yml; chmod 666 admin.yml'
run A10-admin-world-writable APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml -- install
SETUP='printf "name: admin\nversion: 1\nrequired: true\n" > admin.yml; chmod 000 admin.yml'
run A11-admin-unreadable APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml -- install
run A12-admin-unreadable-DISABLE APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml APM_POLICY_DISABLE=1 -- install
SETUP='printf "name: admin\nversion: 1\nrequired: true\n" > real.yml; ln -s real.yml admin.yml'
run A13-admin-symlink APM_TEST_ADMIN_POLICY_FILE=@W@/admin.yml -- install
SETUP=''
run A14-admin-path-missing APM_TEST_ADMIN_POLICY_FILE=@W@/absent.yml -- install
/tmp/h1c-safe_rm.sh rm --owner ${H1C_ID:-ce938747683c429eacbb67bfdb0cf066} "$BASE"
