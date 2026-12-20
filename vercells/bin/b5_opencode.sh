#!/bin/bash
# b5_opencode.sh <apm> <bundle>: project, --target opencode, no .opencode/; dry, real, hint rerun (verbatim)
B=$(/opt/vercells/bin/safe_rm.sh new --dir --prefix vercell-b5-); H=$B/home; mkdir -p $H/.apm $H/.cache/apm $B/proj; touch $H/.cache/apm/last_version_check
E="env -i PATH=/usr/bin:/bin HOME=$H NO_COLOR=1 COLUMNS=300 APM_CACHE_DIR=$B/c HTTPS_PROXY=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9"
cd $B/proj; printf "name: proj\nversion: 1.0.0\ntargets: [opencode]\n" > apm.yml
s() { sed "s#$B#<BASE>#g;s#$1#<BUNDLE>#g" | grep -v "Skipped packed bundle path\|Bundle was packed for targets"; }
echo "----- dry: apm install --target opencode <bundle> --dry-run"; $E $1 install --target opencode $2 --dry-run 2>&1 | s $2; echo "rc=${PIPESTATUS[0]}"
echo "----- real: apm install --target opencode <bundle>"; $E $1 install --target opencode $2 2>&1 | s $2; echo "rc=${PIPESTATUS[0]}"
echo "files: $(find . -path ./apm_modules -prune -o -type f -print | grep -v 'apm-local\|^./apm.yml\|lock' | sort | tr '\n' ' ')"
echo ".opencode exists: $([ -d .opencode ] && echo yes || echo no); opencode.json: $([ -f opencode.json ] && cat opencode.json | tr -d '\n ' || echo absent)"
echo "----- hint rerun (same command)"; $E $1 install --target opencode $2 2>&1 | s $2 | grep "\[x\]\|\[!\]\|\[\*\]\|\[+\]"; echo "rc=${PIPESTATUS[0]}"
/opt/vercells/bin/safe_rm.sh rm $B
