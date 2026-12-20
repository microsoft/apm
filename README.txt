Cloud F (VER seat, repo pytest 2) harness, forked from ver/harness-cloud-d (S133). Seat scripts only: no venvs, results, builds or CONF.
Seat-F changes vs Cloud D:
  vernew/verrm/build.sh  owner marker = seat F id, dirs /tmp/cloudF-*, ledger in seat F session files.
  asver                  cd /tmp before sudo (a root-only cwd made `ver` git fail).
  build.sh               repo path read from files/repo.txt; DISK GUARD refuses a build below 6 GB free;
                         merge runs with -c user.name=ver-cloud-f -c user.email=ver-cloud-f@local (was: identity error).
  dropbuild (new)        dropbuild <build dir>: verrm + `git worktree prune` in the seat clone + df.
  vrun (new)             vrun <build dir> <test file> [n]: pytest as ver with that build's apm, log in the build dir,
                         prints per-test outcome, summary and the FIRST E-line of every failure.
                         VRUN_UMASK=022 runs pytest under that umask (useradd's usergroups give `ver` 0002;
                         tests/unit/install/test_deploy_snapshot.py fails closed on a group-writable APM_HOME at 0002).
  build.sh               fetches only shas missing locally, so a local commit-tree composition (e.g. merge-tree
                         --merge-base) can be built.
  count budgets:         run as Lifecycle Smoke: umask 022, `uv sync --frozen --extra dev --no-editable`,
                         `uv run --no-editable`, APM_E2E_TESTS=1 APM_REQUIRE_COUNT_BUDGETS=1
                         (APM_PERF_COUNT_BUDGETS_MEASURE=1 dumps every counter).
  binbuild.sh (new)      binbuild.sh <build dir>: PyInstaller release binary in <dir>/t/dist/apm-linux-x86_64/apm,
                         as the nightly binary driver builds it (uv sync --extra dev --extra build +
                         scripts/build-binary.sh); about 35 s warm.
  xver.sh (new)          xver.sh <build dir> <old apm> <new apm> [steps.json]: cross-version legs (#7352 prep).
                         Copies xver/test_xver_cloudf.py into tests/lifecycle/scenarios/ and runs it as `ver`,
                         umask 022, APM_LIFECYCLE_DRIVER=binary, one hermetic lifecycle_world per leg, policy
                         "allow" ON. Legs up (old writes install/approve/install, new reads) and down (reverse)
                         x project/user scope. Each step goes through Scenario.run (before/after observation,
                         exit contract, I1-I9 + Law C via check_cross_cutting) with APM_BINARY_PATH switched.
                         rc/stdout/stderr/changed paths per step in <build>/xver.jsonl. Every printed
                         "Run 'apm ...'" / "run 'apm ...' again" hint runs VERBATIM (shlex only, same cwd, no
                         added flag) under the same oracles. steps.json overrides the legs.
                         v1.0.0 Linux: gh release download v1.0.0 -p apm-linux-x86_64.tar.gz(+.sha256);
                         sha256 19e4091189cbd644d55b9371a9b5f6b55a627b974d7ca3c59d1176e979e7a50d (tarball).
  xver/test_xver7352_cloudf.py  #7352/#7389 legs X1 (v1.0.0 writes, RC reads), X2 (RC writes, v1.0.0 reads) and
                         X3 (v1.0.0 restores on the RC cache), on the PR fixture (tree-10 + 0o755 script),
                         policy ON, CI=1, APM_INSTALL_FAST_PATH=trace, umask 0022|0002; copy into
                         tests/integration/ of the RC worktree; env XVER_OLD XVER_NEW XVER_LOG.
                         Printed hints (Run '...' and "Approve for everyone: apm ...") run verbatim after
                         the leg, without CI (under CI the install is --frozen).
  vrun                   VRUN_BASETEMP=<dir> passes --basetemp (keep it inside a vernew marker dir).
  mutations:             patch the worktree, then `uv pip install --reinstall --no-deps ./t` into the build venv so apm carries it;
                         restore with `git checkout [HEAD] -- <file>` (never stash) and reinstall.
  cloudd-run-b2.sh, cloudd-safe_rm.sh: inherited unchanged from Cloud D, not used by seat F.
Seat setup: useradd -m ver; install -m 755 bin/{vernew,verrm,asver,build.sh,dropbuild,vrun} /usr/local/bin;
  RD=$(vernew repo); asver "git clone --filter=blob:none --no-checkout https://github.com/microsoft/apm.git $RD/src"; echo $RD/src > <files>/repo.txt

--- Cloud D README (inherited) ---
Cloud D (VER seat) harness: seat scripts only (Regent S133). No venvs, results, builds or CONF content.
bin/vernew, bin/verrm   r0.3.6 temp-dir create / guarded delete (owner marker .safe_rm_owner = seat id).
bin/asver               run a command as the non-root user `ver` with the TLS env passed through.
bin/build.sh            build.sh <label> <base_sha> [merge_sha] [tests_sha]: worktree, optional `merge --no-ff`, optional
                        tests/ overlay, non-editable venv (uv pip install) + `uv sync --extra dev`; prints the build dir.
bin/cloudd-safe_rm.sh   safe_rm shim with the `new --owner <id> --dir` / `rm --owner <id> <path>` interface run-portable.sh uses.
bin/cloudd-run-b2.sh    cloudd-run-b2.sh <sha> [CELLS]: B2's run-portable.sh as `ver` (OLD = a v1.0.0 venv built from tag v1.0.0, 0bed940a).
                        Ledger: CLOUDD_LEDGER=<file> makes the safe_rm shim log every created/removed run dir.
HARNESS-MANIFEST.txt    B2's harness files by name + sha256 (CONF marked); their content is NOT here.
Test convention: APM_BINARY_PATH=<build venv>/bin/apm uv run --extra dev pytest <file> -n 1 -q -rA, as `ver`.
Prerequisite: the harness driver runs on the system python3 as `ver` and imports yaml: apt-get install python3-yaml (6.0.1 here).
