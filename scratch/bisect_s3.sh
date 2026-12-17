#!/bin/bash
# Binary search over first-parent pretag steps for SUSPECT 3 (rerun never restores).
cd /tmp/apm-main
mapfile -t L < <(git log --first-parent --format='%H' cd966c075c46d84bf22157df0b0029888fc32d6a | head -60 | tac)
test_at() {
  git checkout -q --force "$1" 2>/dev/null || return 2
  uv sync --extra dev -q >/dev/null 2>&1
  out=$(timeout 600 uv run --extra dev pytest tests/lifecycle/journeys/test_zz_scratch_g3.py -n 0 -p no:cacheprovider -q -s 2>&1 | grep "AFTER RERUN RULE EXISTS")
  echo "$(git log -1 --format='%h %s' "$1" | cut -c1-110) => $out" >> /tmp/bisect_s3.log
  [[ "$out" == *True* ]] && return 0
  [[ "$out" == *False* ]] && return 1
  return 2
}
: > /tmp/bisect_s3.log
lo=0; hi=$(( ${#L[@]} - 1 ))
test_at "${L[$lo]}"; echo "lo rc=$?" >> /tmp/bisect_s3.log
test_at "${L[$hi]}"; echo "hi rc=$?" >> /tmp/bisect_s3.log
while (( hi - lo > 1 )); do
  mid=$(( (lo + hi) / 2 ))
  test_at "${L[$mid]}"; rc=$?
  if (( rc == 0 )); then lo=$mid; elif (( rc == 1 )); then hi=$mid; else echo "skip/err at $mid" >> /tmp/bisect_s3.log; break; fi
done
echo "FIRST BAD: $(git log -1 --format='%h %s' ${L[$hi]})" >> /tmp/bisect_s3.log
git checkout -q --force db36bd5bca160f7d0388196443e85bbf66dd4548
