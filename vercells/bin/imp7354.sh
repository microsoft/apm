#!/bin/bash
# imp7354.sh <apm>: plain project install (claude / cursor / windsurf target, one stdio MCP server): does user_wide_notice load?
for t in claude cursor windsurf; do
B=$(/opt/vercells/bin/safe_rm.sh new --dir --prefix vercell-imp-); H=$B/home; mkdir -p $H/.apm $H/.cache/apm $B/p/.cursor $H/.codeium/windsurf; touch $H/.cache/apm/last_version_check
printf "name: p\nversion: 1.0.0\ntargets: [$t]\ndependencies:\n  apm: []\n  mcp:\n    - name: srv\n      registry: false\n      transport: stdio\n      command: node\n      args: [--stdio]\n" > $B/p/apm.yml
cd $B/p; env -i PATH=/usr/bin:/bin HOME=$H NO_COLOR=1 APM_CACHE_DIR=$B/c HTTPS_PROXY=http://127.0.0.1:9 PYTHONPROFILEIMPORTTIME=1 $1 install > $B/out 2> $B/err; rc=$?
echo "$t rc=$rc user_wide_notice_imported=$(grep -c 'apm_cli.install.mcp.user_wide_notice' $B/err) user_wide_line=$(grep -c 'user-wide MCP config' $B/out)"
cd /; /opt/vercells/bin/safe_rm.sh rm $B
done
