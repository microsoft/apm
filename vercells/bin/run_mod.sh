#!/usr/bin/env bash
# Usage: run_mod.sh <worktree-label> <test-path> [pytest args...]
# Non-root, umask 022, non-editable venv of /opt/vercells/w/<label>, pytest -n 1,
# --basetemp in an owner-marked dir under /opt/vercells/work (kept for inspection).
set -uo pipefail
umask 022
[ "$(id -u)" != 0 ] || { echo "refusing to run as root"; exit 9; }
L=$1; T=$2; shift 2
W=/opt/vercells/w/$L; cd "$W"
unset APM_BINARY_PATH
export SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
CK=${CHECK:-commands/uninstall/local_bundle.py}
src=$(sha256sum src/apm_cli/$CK | cut -c1-16)
ins=$(sha256sum .venv/lib/python3.12/site-packages/apm_cli/$CK | cut -c1-16)
echo "label=$L head=$(git rev-parse --short=10 HEAD) user=$(id -un) umask=$(umask) $CK src=$src installed=$ins"
[ "$src" = "$ins" ] || { echo "INSTALLED != SOURCE"; exit 8; }
M=$(python3 /opt/vercells/bin/saferm.py new --dir --prefix "bt-$L-" --base /opt/vercells/work)
echo "basetemp=$M/bt"
.venv/bin/python -m pytest "$T" -n 1 --basetemp="$M/bt" -p no:cacheprovider -q -rA "$@" 2>&1
echo "pytest rc=$?"
