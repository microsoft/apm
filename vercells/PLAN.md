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
