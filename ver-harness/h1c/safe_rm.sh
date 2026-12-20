#!/bin/bash
# H1c mirror of Regent r0.3.6 safe_rm.sh (the Regent script is absent on adc-sandbox).
#   new    --owner ID [--dir]                      -> mktemp under $TMPDIR|/tmp, write owner marker, print path
#   rm     --owner ID PATH                         -> delete only if every r0.3.6 check holds
#   scoped --owner ID --dir [--as-home] -- CMD...  -> create, run CMD with SAFE_TMP (and HOME), always remove
set -u
SESSION_FILES_ROOTS="/root/.copilot/session-state/*/files"
die() { echo "safe_rm: REFUSED: $*" >&2; exit 2; }
roots() {
  [ -n "${TMPDIR:-}" ] && [ -d "$TMPDIR" ] && realpath -e "$TMPDIR"
  realpath -e /tmp
  for d in $SESSION_FILES_ROOTS; do [ -d "$d" ] && realpath -e "$d"; done
}
marker_of() { if [ -d "$1" ] && [ ! -L "$1" ]; then echo "$1/.safe_rm_owner"; else echo "$1.safe_rm_owner"; fi; }
cmd=${1:-}; shift || true
owner=""; isdir=0; ashome=0
while [ $# -gt 0 ]; do case $1 in
  --owner) owner=${2:-}; shift 2;;
  --dir) isdir=1; shift;;
  --as-home) ashome=1; shift;;
  --) shift; break;;
  *) break;; esac; done
[ -n "$owner" ] || die "--owner required"
case $owner in *[!A-Za-z0-9-]*) die "bad owner id";; esac
do_new() {
  local base; if [ -n "${TMPDIR:-}" ] && [ -d "$TMPDIR" ]; then base=$TMPDIR; else base=/tmp; fi
  local W
  if [ $isdir = 1 ]; then W=$(mktemp -d "$base/h1c-srm-XXXXXXXX") || exit 1; printf '%s\n' "$owner" > "$W/.safe_rm_owner" || { echo "safe_rm: marker write failed: $W" >&2; rmdir -- "$W"; exit 1; }
  else W=$(mktemp "$base/h1c-srm-XXXXXXXX") || exit 1; printf '%s\n' "$owner" > "$W.safe_rm_owner"; fi
  echo "$W"
}
do_rm() {
  local p=${1:-}; [ $# -eq 1 ] || die "exactly one path"
  case $p in /*) ;; *) die "not absolute: $p";; esac
  case $p in *'*'*|*'?'*|*'['*) die "glob char: $p";; esac
  case "/$p/" in */../*) die "'..' in path: $p";; esac
  [ -L "$p" ] && die "symlink: $p"
  [ -e "$p" ] || die "does not exist: $p"
  local rp dn bn; rp=$(realpath -e -- "$p") || die "realpath failed"; dn=$(realpath -e -- "$(dirname -- "$p")") || die "dirname realpath failed"; bn=$(basename -- "$p")
  [ "$rp" = "$dn/$bn" ] || die "realpath mismatch: $rp != $dn/$bn"
  local inside=0 r; while read -r r; do [ -n "$r" ] || continue; [ "$rp" = "$r" ] && die "is a root: $rp"; case $rp in "$r"/*) inside=1;; esac; done < <(roots)
  [ $inside = 1 ] || die "outside \$TMPDIR, /tmp and session files/: $rp"
  local m; m=$(marker_of "$rp"); [ -f "$m" ] && [ ! -L "$m" ] || die "no owner marker: $m"
  [ "$(head -1 "$m")" = "$owner" ] || die "owner marker names another owner: $m"
  if [ -d "$rp" ]; then rm -rf -- "$rp"; else rm -f -- "$rp" "$m"; fi
}
case $cmd in
  new) do_new;;
  rm) do_rm "$@";;
  scoped)
    [ $isdir = 1 ] || die "scoped needs --dir"; [ $# -ge 1 ] || die "scoped needs -- CMD"
    W=$(do_new); trap 'bash "$0" rm --owner "$owner" "$W"' EXIT
    if [ $ashome = 1 ]; then SAFE_TMP=$W HOME=$W "$@"; else SAFE_TMP=$W "$@"; fi; rc=$?; exit $rc;;
  *) die "usage: safe_rm.sh new|rm|scoped --owner ID ...";;
esac
