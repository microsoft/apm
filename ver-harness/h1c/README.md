# H1c verification harness (public scaffolding)

Black-box gate runner used by the VER H1c seat. Root runs the runners; product
commands run as the unprivileged `vscode` user in throwaway worlds.

- `run_final.sh <sha> [main]` -- one-command sweep: start guard (6.9G free),
  watchdog (6.3G), `run_rc.sh` on the candidate (or `MERGEBASE=<base>` merge
  tree), red-first controls on main and v1.0.0, labelled SUMMARY.
- `run_rc.sh <sha> [base]` -- fresh build + provenance diff, `run_101.sh`,
  `net7192.sh`, `t2.sh`, then private cell legs if present.
- `run_101.sh <apm> <tag>` -- policy chaos/H5, #7084, over-block, #7099, token canary.
- `build.sh`, `pyt2.sh`, `train.sh` -- build helpers and a pytest runner
  (`ENGINE=1`, `OVERLAY="sha:path"`, `OUTF=`).
- `safe_rm.sh` -- mirror of Regent r0.3.6 (`new` / `rm` / `scoped`); every
  world, build and output dir is created and deleted through it.

Private cell payloads (`d9/`, `d9q/`, `expected_red.txt`) are intentionally
absent: they reproduce embargoed credential findings and are held privately.
