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
bin/cloudd-rehearsal.sh  full-harness launcher: disk sampler + 4G hard stop + ledger; `set -m` + a SigIgn preflight so a backgrounded driver never runs with SIGINT ignored (VER harness-validity rule).
bin/step2.sh            step2.sh <main> <head> [R|C|both|list]: derive the head changed test files + consumers of changed tests/ helpers
                        (import / from-pkg-import) and of changed data files (+ EXTRAS file), >=5G check before each build,
                        R = main src + head tests/, C = merge --no-ff; pytest -n 1 as ver with --basetemp inside a marked dir; -rA list
                        saved; basetemp and build removed through verrm.
bin/prun.sh             prun.sh <label> <build> <log> <pytest args>: one pytest run as ver with a marked --basetemp, removed after.
GUARDS (Regent S138, 20:58-22:16 incidents):
- verrm refuses unless: absolute, no glob/.., not a symlink, realpath == dirname/basename, strictly inside /tmp, TMPDIR or the
  session files dir, carries this seat owner marker, AND no process has its cwd, root, exe or an open fd inside the target.
- Every pytest gets --basetemp inside a marked vernew dir (VER standing rule); never treat a pytest-of-<user> basetemp as stale.
- No root shell for test, inspection or cleanup: everything runs as ver (asver / sudo -u ver); root only for a single reviewed
  system step (package install, mknod). Removals only through verrm.
UPDATES (S140, 23:xx):
- bin/asver runs every command with umask 022 (CI runners use 022; the seat user default 0002 made test worlds
  group-writable and tripped APM permission refusals, e.g. journeys J32/E08).
- step2.sh / prun.sh pass -o tmp_path_retention_policy=failed (a full smoke basetemp grew to 770M at 15%); note one
  cross-module cached-home test (test_http_credentials) depends on another test tmp dir surviving.
- step2.sh EXCLUDE (default drops test_architecture_owner_rule_mutations and tests/lifecycle/{machines,journeys}: CI-judged).
- S140 (Regent): a finding is "verified in vX" only with a black-box repro on that version binary (exact command +
  output); otherwise it is labelled "suspected".
