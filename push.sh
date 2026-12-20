#!/bin/bash
# push.sh "<message>" : S133 -- screen the staged tree (CONF markers, secrets, non-ASCII), commit, push ver/harness-cloud-e.
set -e
cd /opt/ver
G() { git -c safe.directory=/opt/ver -c user.name=ver-cloud-e -c user.email=ver-cloud-e@local -c credential.helper= -c 'credential.helper=!gh auth git-credential' "$@"; }
G add -A
[ -s conf/screen.txt ] || { echo "push.sh: conf/screen.txt (local CONF pattern list) missing"; exit 3; }
if G grep --cached -n -F -f conf/screen.txt \
   || G grep --cached -n -I -E 'gh[pousr]_[A-Za-z0-9]{20,}|github_pat_|AKIA[0-9A-Z]{16}|BEGIN [A-Z ]*PRIVATE KEY|xox[bp]-' -- ':(exclude)push.sh' \
   || G grep --cached -n -I -P '[^\x00-\x7F]'; then echo "push.sh: screen hit, not pushing"; G reset -q; exit 3; fi
G diff --cached --quiet && { echo "nothing to commit"; exit 0; }
G commit -q -m "$1" -m "Co-authored-by: copilot-swe-agent[bot] <198982749+Copilot@users.noreply.github.com>"
G push -q https://github.com/microsoft/apm.git HEAD:refs/heads/ver/harness-cloud-e
G rev-parse HEAD
