# H1c verification harness (public scaffolding)

Black-box gate runner used by the VER H1c seat. Product commands, tests and
cleanup run as the unprivileged `vscode` user in throwaway worlds (see Standing
rules: no root shell for test, inspection or cleanup work).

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

## Seat move notes (Cloud A fallback/primary)

- Paths: `F=` in each runner points at the seat's session `files/h5`; adjust it once.
- Disk guards (VER 16:50Z): start 6.6G (6758M), watchdog 6.3G (6451M), hard stop 6.0G. These heavy-job
  guards apply to run_final, the CONF fence and anything multi-module.
- Light-job guards (VER 22:31Z ruling), one-module pytest chains with a peak <= 0.6G only:
  start 6.0G (6144M), watchdog 5.6G (5734M), stop 5.4G; `LIGHT=1 pyt3.sh ...`.
  Each build is released via `safe_rm.sh` as soon as it is scored.
- Needs: `uv`, `git`, Python 3.12, a `vscode` user, `/tmp/h1c-rel/apm-linux-x86_64/apm` (v1.0.0 release binary) for controls.
- Staging: runners copy `$F/d9` -> `/tmp/h1c-d9` and `$F/d9q` -> `/tmp/h1c-d9q`; `safe_rm.sh` -> `/tmp/h1c-safe_rm.sh`; `build.sh`/`pyt2.sh` -> `/tmp/h1c-*.sh`.
- Typical: `MERGEBASE=<main> run_final.sh <pr-head>` (~15 min), fence: `ENGINE=1 OVERLAY="<sha>:<path>" OUTF=<file> pyt2.sh <sha> <sha> fence <tests...> -n 2 -rA`.
- Byte-equality legs compare the candidate against the MAIN CONTROL, so pass the current main as the 2nd arg: `MERGEBASE=<main> run_final.sh <pr-head> <main>`.

## Standing rules

- S138 (Regent, 2026-12-20 22:18Z): NO ROOT SHELL for test, inspection or
  cleanup work. Everything runs as the non-root test user (`vscode`). Root is
  used only for an explicitly needed system step (package install, user
  creation, mknod, or exporting sources from a root-only checkout), as one
  reviewed command, never with inline redirects or cleanup fragments.
- Every removal goes through `safe_rm.sh` only, even single temp files; temp
  files are created with `mktemp` inside a `safe_rm.sh new --dir` directory so
  they stay removable (VER 21:03Z). No bare `rm`, no `rm -f`.
- Migration of these runners: the root parts (`git archive`, `chown`) move to a
  single reviewed export step (`git archive <sha> -o <vscode-owned dir>/src.tar`);
  build, test, inspection and cleanup then run entirely under `su vscode`.
- `pyt3.sh` (root: one `git archive -o` into a vscode-owned safe_rm dir, one cp of the result) +
  `pyt3v.sh` (vscode: build, pytest with --basetemp in the marked dir, watchdog, safe_rm cleanup).
  Before the migrated harness gives a binding verdict, a parity control on main reproduces the
  pre-migration verdicts exactly (VER 22:19Z).
- S140 (Regent, 2026-12-20): a finding is "verified in vX" (v1.0.0, main, a head) ONLY with a
  black-box repro on that version's binary, reported with the exact command and its output.
  A finding from reading code or tests is labelled "suspected".
- Refusal oracle, NET writes (VER 22:57Z): excluded exactly the Law C bookkeeping set
  (basenames `.apm-lifecycle.lock`, `last_version_check`, `device-id`; anything under
  `~/.apm-local/` or `<project>/.apm-local/`; a parent dir only when everything new beneath it is
  bookkeeping). Any other write on a refusal is a FAIL; the strict count is reported alongside.
