# #7186 B perf gate (QL gate 7) - prepared invocation
Composed NEW: if C2 head X lacks current origin/main:
  git fetch origin main X; worktree at X; git -c rerere.enabled=false merge --no-ff origin/main (list conflicts)
  push as w-spec/7186-perf-compose (danielmeppiel identity + trailer); NEW=that sha. BASE=origin/main sha used.
Dispatch (harness from main):
  gh workflow run perf-bench.yml -R microsoft/apm --ref main \
    -f base=$BASE -f new=$NEW -f install=sha -f fixtures=tree-10 \
    -f journeys=install-cold,install-noop,install-bundle,copy-14-plugins \
    -f rtt=30 -f pairs=5 -f os=linux -f control=copy-14-plugins -f window=0.98,1.02
  (or scripts/perf/bench_ci.sh request ... then fetch <branch>)
Gate: install-cold & install-noop p50<=1.02, band upper<=1.03; control in window; counts rows equal.
Bundle cost line: install-bundle counts delta (apm-format archive); claude-plugin root plugin.json bundle -> local count-hook A/B on the PR world if no journey covers it.
