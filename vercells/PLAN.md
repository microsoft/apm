# Cloud A seat plan: disk guards

Ruling: VER 2026-12-20 21:31Z, applying the Regent rule that the start floor is peak + 2 GB.

| Work class | Start floor | Watchdog | Stop |
|---|---|---|---|
| Light cells (peak <= 0.5G): pytest worlds, black-box cells | >= 2.6G free | 2.2G | 2.0G |
| Heavy (full final.sh, run_final sweep, H1c run_final) | >= 3.5G free | 3.0G | (watchdog aborts) |

- The H1c run_final guard override stays: H1C_START_M=3584 H1C_WATCH_M=3072.
- Never delete under /opt (safe_rm refuses it by design, r0.3.6). No root rm. No workaround.
- Never delete unmarked /tmp dirs (for example /tmp/apm-test-home-*), even if they look stale.
- uv caches: only `uv cache prune` as each cache's owner (never `uv cache clean`). Pruned at 21:32Z: free 3442M -> 3485M.
- Deletes go through /opt/vercells/bin/safe_rm.sh on owner-marked scratch only.

## S138 (Regent, 2026-12-20): no root shell

- Run every test, inspection and cleanup command as the non-root test user (vscode): `sudo -u vscode -H bash -c '...'`.
- Use root only for an explicitly needed system step (package install, user creation, mknod, and on this seat reading git objects from the root-owned repo to export a tree). Each is a single reviewed command, with no inline redirect or cleanup fragments.
- Every removal goes through /opt/vercells/bin/safe_rm.sh (gated, owner-marked scratch only), run as vscode.
- Cause: a stray root `rm` on another seat deleted /dev/null.

## S140 (Regent): verified vs suspected

- A finding may be called "verified in vX" (vX = v1.0.0, main, a PR head) ONLY with a black-box repro on that version's binary, quoting the exact command and its output.
- A finding from reading code or tests, or from a pytest-only red, is labelled "suspected" in every report.

## Cloud A2 (replacement seat, 2026-12-21)

- Seat: non-root user vscode; durable marked root /opt/vercells (owner 1b1a384e-4c39-4a97-91d8-0b5f135ada3d); worlds/basetemps under /opt/vercells/work (saferm root).
- saferm.py (A2): owner id, roots /tmp, $TMPDIR, /opt/vercells/work; also refuses when any visible process has cwd/root/exe/fd inside.
- run_mod.sh: per-worktree non-editable venv (uv sync --frozen --extra dev --no-editable), installed==source sha check, pytest -n 1, marked basetemp.
- gm7393.py: guard mutation -> real linter CLI on a marked scratch export.
- Shared clone /opt/vercells/repo: never run the CI lint chain in it (shallow fetch); use a throwaway clone.

## S142 (QL, 2026-12-21): realistic upstream by default

- In every transport/egress world the DEFAULT upstream is a realistic answer (401/404 from a local HTTP server, as a private or missing repo returns). A refusing proxy (502 / closed port) is only a NAMED variant.
- A2 note: the CONF/link harnesses use a closed-port proxy only to keep the worlds offline. They make no transport claims. Any transport/auth/fallback claim needs the realistic-upstream default first.
