#!/bin/bash
# fifo_leg.sh <apm> <mcp-bundle>: ~/.codex/config.toml is a FIFO; timeout 60 apm install -g --target codex <bundle>
B=$(/opt/vercells/bin/safe_rm.sh new --dir --prefix vercell-fifo-); H=$B/home; mkdir -p $H/.apm $H/.cache/apm $H/.codex; touch $H/.cache/apm/last_version_check
printf "name: user\nversion: 1.0.0\ntargets: [codex]\n" > $H/.apm/apm.yml; mkfifo $H/.codex/config.toml
E="env -i PATH=/usr/bin:/bin HOME=$H NO_COLOR=1 COLUMNS=300 APM_CACHE_DIR=$B/c HTTPS_PROXY=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9"
cd $H; touch $B/stamp
d0=$(date +%s.%N); $E setsid timeout -k 5 60 $1 install -g --target codex $2 --dry-run > $B/dry.txt 2>&1; drc=$?; d1=$(date +%s.%N)
echo "DRY rc=$drc duration=$(python3 -c "print(round($d1-$d0,1))")s would-fail-lines=$(grep -c '\[!\] Would fail' $B/dry.txt)"; grep "Would fail\|\[x\]" $B/dry.txt | sed "s#$B#<BASE>#g"
snap0=$(cd $B && find home -path home/.cache -prune -o \( -type f -o -type p -o -type l \) -print0 | sort -z | xargs -0 -I{} sh -c 'printf "%s " "{}"; [ -p "{}" ] && echo fifo || sha256sum "{}" | cut -c1-16' | grep -v lifecycle.lock | sha256sum | cut -c1-16)
t0=$(date +%s.%N)
$E setsid timeout -k 5 60 $1 install -g --target codex $2 > $B/out.txt 2>&1; rc=$?; t1=$(date +%s.%N)
echo "rc=$rc duration=$(python3 -c "print(round($t1-$t0,1))")s"; echo "last line: $(grep -v '^\s*$' $B/out.txt | tail -1 | sed "s#$B#<BASE>#g")"
echo "--- output:"; sed "s#$B#<BASE>#g;s#$2#<BUNDLE>#g" $B/out.txt | grep -v "Skipped packed\|Bundle was packed" | tail -15
echo "--- written (newer than start, excl. cache/bookkeeping):"; find $B -newer $B/stamp \( -type f -o -type p \) | grep -v "/c/\|out.txt\|lifecycle.lock\|\.cache" | sed "s#$B#<BASE>#g"
snap1=$(cd $B && find home -path home/.cache -prune -o \( -type f -o -type p -o -type l \) -print0 | sort -z | xargs -0 -I{} sh -c 'printf "%s " "{}"; [ -p "{}" ] && echo fifo || sha256sum "{}" | cut -c1-16' | grep -v lifecycle.lock | sha256sum | cut -c1-16)
echo "HOME byte-identical across the real run (excl. lifecycle.lock): $([ $snap0 = $snap1 ] && echo yes || echo no)"
echo "receipts claiming created: $(grep -rl '"origin": "created"' $H/.apm/deployment-receipts 2>/dev/null | wc -l)"
echo "config.toml type: $(stat -c %F $H/.codex/config.toml)"
left=$(pgrep -f "$B" | tr '\n' ' '); echo "leftover processes: [${left}]"; [ -n "$left" ] && kill $left
rm $H/.codex/config.toml
/opt/vercells/bin/safe_rm.sh rm $B
