#!/bin/bash
# h7368.sh <label> <apm>: user scope, no lockfile; export -> printed 'apm lock...' run verbatim from ~ -> export again.
B=$(/opt/vercells/bin/safe_rm.sh new --dir --prefix vercell-h7368-); H=$B/home; mkdir -p $H/.apm $H/.cache/apm $H/.claude $B/pkg/.apm/skills/s; touch $H/.cache/apm/last_version_check
printf -- "---\nname: s\ndescription: s\n---\n# s\n" > $B/pkg/.apm/skills/s/SKILL.md; printf "name: pkg\nversion: 1.0.0\n" > $B/pkg/apm.yml
printf "name: user\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - $B/pkg\n" > $H/.apm/apm.yml
E="env -i PATH=/usr/bin:/bin HOME=$H NO_COLOR=1 COLUMNS=300 APM_CACHE_DIR=$B/c HTTPS_PROXY=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9"
cd $H; o=$($E $2 lock export -g --format cyclonedx 2>&1); rc=$?; hint=$(printf '%s' "$o" | grep -oE "'apm lock[^']*'" | head -1 | tr -d "'")
echo "[$1] export rc=$rc printed_hint=<$hint> line: $(printf '%s' "$o" | grep -E "Run 'apm lock" | sed "s#$B#<BASE>#g")"
if [ -n "$hint" ]; then eval "set -- $1 $2 $hint"; lab=$1; bin=$2; shift 3; o2=$($E $bin "$@" 2>&1); rc2=$?; echo "[$lab] verbatim '$hint' (cwd ~) rc=$rc2 lockfile=$([ -f $H/.apm/apm.lock.yaml ] && echo present || echo absent) :: $(printf '%s' "$o2" | grep -E '^\[(x|\+|\*)\]' | head -2 | sed "s#$B#<BASE>#g" | tr '\n' ' ')"; o3=$($E $bin lock export -g --format cyclonedx 2>&1 >/dev/null); echo "[$lab] export again rc=$?"; fi
cd /; /opt/vercells/bin/safe_rm.sh rm $B
