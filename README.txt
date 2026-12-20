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
