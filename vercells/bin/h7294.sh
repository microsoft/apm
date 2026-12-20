#!/bin/bash
# h7294.sh <apm> <plain-mcp-bundle> <label>: #7294 hint executions (VER hint rule) + the targets-[claude] leg.
#  CFGDIR: CODEX_HOME outside HOME, config.toml a folder (user file inside). Real run -> print every [!]/[x];
#          follow the hint: make config.toml a regular file (user's folder moved aside), rerun the ORIGINAL argv.
#  FIFO:   ~/.codex/config.toml a FIFO; follow "Replace it with a regular file or remove it, then retry": remove,
#          retry the ORIGINAL argv.
#  TGT:    a bundle whose only server has targets [claude]; install -g --target codex: dry + real.
APM=$1; BP=$2; LAB=$3
mk() { B=$(/opt/vercells/bin/safe_rm.sh new --dir --prefix vercell-h7294-); H=$B/home; mkdir -p $H/.apm $H/.cache/apm; touch $H/.cache/apm/last_version_check
  printf "name: user\nversion: 1.0.0\ntargets: [codex]\n" > $H/.apm/apm.yml
  E="env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=$H NO_COLOR=1 COLUMNS=300 APM_CACHE_DIR=$B/c HTTPS_PROXY=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9"; }
s() { sed "s#$B#<BASE>#g;s#$BP#<BUNDLE>#g" | grep -v "Skipped packed bundle path\|Bundle was packed"; }
[ -n "$ONLY_TGT" ] || {
echo "######## [$LAB] CFGDIR"; mk; R=$B/elsewhere/codex-root; mkdir -p $R/config.toml; echo mine > $R/config.toml/user.txt; E="$E CODEX_HOME=$R"
ARGV="install -g --target codex $BP"; cd $H
$E $APM $ARGV 2>&1 | s | grep -E "\[x\]|\[!\]"; echo "rc=${PIPESTATUS[0]}"
mv $R/config.toml $B/user-config-folder; : > $R/config.toml
echo "-- hint: config fixed (regular file), rerun the original argv verbatim: apm $ARGV"
$E $APM $ARGV 2>&1 | s | grep -E "\[x\]|\[!\]|wrote|Configured|Installed"; echo "rc=${PIPESTATUS[0]} config.toml has server: $(grep -c nb-hooked-mcp $R/config.toml)"
/opt/vercells/bin/safe_rm.sh rm $B
echo "######## [$LAB] FIFO"; mk; mkdir -p $H/.codex; mkfifo $H/.codex/config.toml; cd $H
timeout 60 $E $APM $ARGV 2>&1 | s | grep -E "\[x\]|\[!\]"; echo "rc=${PIPESTATUS[0]}"
rm $H/.codex/config.toml; echo "-- hint: removed the FIFO, retry the original argv verbatim: apm $ARGV"
timeout 60 $E $APM $ARGV 2>&1 | s | grep -E "\[x\]|\[!\]|wrote|Configured|Installed"; echo "rc=${PIPESTATUS[0]} config.toml: $([ -f $H/.codex/config.toml ] && grep -c nb-hooked-mcp $H/.codex/config.toml || echo absent)"
/opt/vercells/bin/safe_rm.sh rm $B
}
echo "######## [$LAB] TGT (server targets [claude], install -g --target codex)"; mk; S=$B/src; mkdir -p $S/.apm/skills/s
printf -- '---\nname: s\ndescription: d\n---\nx\n' > $S/.apm/skills/s/SKILL.md
printf 'name: tg-pack\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\ndependencies:\n  apm: []\n' > $S/apm.yml
# the PR's own shape: a hand-written .mcp.json keeps targets (a pack drops them from apm.yml servers)
printf '{"mcpServers": {"srv-claude": {"command": "node", "args": ["--claude"], "type": "stdio", "targets": ["claude"]}}}' > $S/.mcp.json
(cd $S && $E $APM install --no-policy >/dev/null 2>&1; $E $APM pack --format claude-plugin -o $S/dist >/dev/null 2>&1); TB=$(ls -d $S/dist/*/ | head -1)
echo "bundle .mcp.json srv-claude: $(python3 -c "import json;print(json.load(open('$TB/.mcp.json'))['mcpServers'].get('srv-claude'))" 2>&1)"
echo "bundle apm.lock.yaml mentions targets: $(grep -c 'targets' $TB/apm.lock.yaml 2>/dev/null)"
cd $H; snap() { (cd $B && find home -path home/.cache -prune -o -type f -print0 | sort -z | xargs -0 sha256sum 2>/dev/null | grep -v lifecycle.lock | sha256sum | cut -c1-12); }
s0=$(snap); $E $APM install -g --target codex $TB --dry-run > $B/d.txt 2>&1; drc=$?; s1=$(snap)
echo "-- dry rc=$drc wrote-nothing=$([ $s0 = $s1 ] && echo yes || echo no) overlap-lines=$(grep -c 'do not overlap active install targets' $B/d.txt)"; grep -E "overlap|\[x\]|\[!\]" $B/d.txt | s
$E $APM install -g --target codex $TB > $B/r.txt 2>&1; rrc=$?
echo "-- real rc=$rrc overlap-lines=$(grep -c 'MCP server targets \[claude\] do not overlap active install targets \[codex\]' $B/r.txt) skills: $(cd $H && ls -d .agents/skills/* 2>/dev/null | tr '\n' ' ') codex-config: $([ -f $H/.codex/config.toml ] && grep -c srv-claude $H/.codex/config.toml || echo absent)"
grep -E "overlap|\[x\]|\[!\]|Installed" $B/r.txt | s
/opt/vercells/bin/safe_rm.sh rm $B
