#!/bin/bash
# Cloud D safe_rm shim for B2's run-portable.sh (Regent r0.3.6).
#   cloudd-safe_rm.sh new --owner <id> --dir      -> mktemp -d under ${TMPDIR:-/tmp}, writes <dir>/.safe_rm_owner = <id>, prints dir
#   cloudd-safe_rm.sh rm  --owner <id> <abs path> -> deletes only if every guard passes (see below)
# Guards on rm: absolute; no glob char or '..'; not a symlink; exists; realpath == realpath(dirname)/basename;
# strictly inside /tmp or $TMPDIR; carries a marker whose content == <id> == this seat's id. Never selects by glob.
set -eu
SEAT=99c53f2c-e814-4ee6-b741-47510d84208c
LEDGER=${CLOUDD_LEDGER:-}
log(){ [ -n "$LEDGER" ] && printf '%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$1" "$2" >> "$LEDGER" || true; }
die(){ echo "safe_rm REFUSE: $*" >&2; exit 2; }
cmd=${1:-}; shift || true
[ "${1:-}" = "--owner" ] || die "need --owner"; owner=${2:-}; shift 2
[ "$owner" = "$SEAT" ] || die "owner is not this seat"
case "$cmd" in
new)
  [ "${1:-}" = "--dir" ] || die "need --dir"
  d=$(mktemp -d "${TMPDIR:-/tmp}/cloudD-b2run.XXXXXX"); chmod 700 "$d"
  printf '%s\n' "$owner" > "$d/.safe_rm_owner"; log created "$d"; echo "$d" ;;
rm)
  p=${1:-}; [ $# -eq 1 ] || die "exactly one path"
  case "$p" in /*) ;; *) die "not absolute";; esac
  case "$p" in *[\*\?\[\]]*) die "glob char";; esac
  case "$p" in *..*) die "contains ..";; esac
  [ -L "$p" ] && die "symlink"; [ -e "$p" ] || die "does not exist"
  rp=$(realpath -e -- "$p"); exp="$(realpath -e -- "$(dirname -- "$p")")/$(basename -- "$p")"
  [ "$rp" = "$exp" ] || die "realpath mismatch"
  ok=0; for root in /tmp ${TMPDIR:+"$TMPDIR"}; do r=$(realpath -e -- "$root") || continue; case "$rp" in "$r"/?*) ok=1;; esac; done
  [ $ok = 1 ] || die "not strictly inside /tmp or TMPDIR"
  [ -f "$rp/.safe_rm_owner" ] && [ ! -L "$rp/.safe_rm_owner" ] || die "no marker"
  [ "$(cat -- "$rp/.safe_rm_owner")" = "$owner" ] || die "marker not ours"
  rm -rf --one-file-system -- "$rp"; log removed "$rp"; echo "safe_rm removed $rp" ;;
*) die "usage: new|rm" ;;
esac
