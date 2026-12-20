#!/bin/bash
# mcp_targets.sh <apm> <label>: INT probe. A producer declares srv-claude (targets: [claude]) and srv-any; pack
# --format claude-plugin with the same build; install the bundle into a consumer with targets [claude, cursor, copilot];
# report which MCP config holds each server, dry and real. Non-root, hermetic, safe_rm.
APM=$1; LAB=$2
B=$(/opt/vercells/bin/safe_rm.sh new --dir --prefix vercell-mcptg-); H=$B/home; mkdir -p $H/.apm $H/.cache/apm $B/src/.apm/skills/s $B/proj; touch $H/.cache/apm/last_version_check
E="env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=$H NO_COLOR=1 COLUMNS=300 APM_CACHE_DIR=$B/c HTTPS_PROXY=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9"
printf -- '---\nname: s\ndescription: d\n---\nx\n' > $B/src/.apm/skills/s/SKILL.md
cat > $B/src/apm.yml <<'Y'
name: mt-pack
version: 1.0.0
license: MIT
description: d
targets: [claude]
dependencies:
  apm: []
  mcp:
    - {"name": "srv-claude", "registry": false, "transport": "stdio", "command": "node", "args": ["--claude"], "targets": ["claude"]}
    - {"name": "srv-any", "registry": false, "transport": "stdio", "command": "node", "args": ["--any"]}
Y
echo "===== [$LAB] pack"
(cd $B/src && $E $APM install --no-policy > $B/pack.log 2>&1; echo "producer install rc=$?"; $E $APM pack --format claude-plugin -o $B/src/dist >> $B/pack.log 2>&1; echo "pack rc=$?")
grep -E "\[x\]|\[!\]" $B/pack.log | sed "s#$B#<BASE>#g" | head -5
BD=$(ls -d $B/src/dist/*/ 2>/dev/null | head -1); echo "bundle: ${BD#$B/}"
for f in .mcp.json plugin.json .claude-plugin/plugin.json; do [ -f "$BD/$f" ] && echo "  bundle $f servers: $(python3 -c "import json,sys;d=json.load(open('$BD/$f'));m=d.get('mcpServers') or {};print(sorted(m) if isinstance(m,dict) else m)")"; done
cd $B/proj; printf "name: proj\nversion: 1.0.0\ntargets: [claude, cursor, copilot]\n" > apm.yml; mkdir -p .cursor .vscode .github
for mode in dry real; do
  rm -f $B/out.txt; if [ $mode = dry ]; then $E $APM install $BD --dry-run > $B/out.txt 2>&1; else $E $APM install $BD > $B/out.txt 2>&1; fi; rc=$?
  echo "----- [$LAB] $mode install rc=$rc"
  grep -E "\[x\]|\[!\]|srv-|Would write|mcp.json|mcp-config" $B/out.txt | grep -v "Skipped packed bundle path" | sed "s#$B#<BASE>#g" | head -14
  if [ $mode = real ]; then
    for f in .mcp.json .cursor/mcp.json .vscode/mcp.json .github/mcp.json $H/.copilot/mcp-config.json; do p=$f; [ -f "$p" ] || continue
      echo "  $(echo $p | sed "s#$B#<BASE>#g"): $(python3 -c "import json;d=json.load(open('$p'));m=d.get('mcpServers') or d.get('servers') or {};print(sorted(m))")"; done
  fi
done
/opt/vercells/bin/safe_rm.sh rm $B
