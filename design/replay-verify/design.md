# R-REPLAY-VERIFY: verify-on-read at near-uv speed

Status: design and measurements only. No product PR. Base: main `743c2170`.
Scratch prototype: branch `scratch/replay-verify-proto` @ `837cdde` (local only),
diff in `prototype.patch`.

## Invariant

A tampered or truncated deployed file, or a tampered `apm_modules` package copy,
is never silently replayed. Every hit must either prove the bytes are the locked
bytes or fall through to the full engine.

## TL;DR

1. Hashing is not the cost. sha256 over every deployed byte and package byte on
   tree-50 is **2.3 ms** (SHA-NI). Open+read+sha256 of all 1,434 files is 9.4 ms.
   The hit spends its time in imports, a YAML parse of the lock, and Python
   per-file overhead (pathlib, three tree walks) around the hash.
2. Recommended design, in order:
   - **P1 lean verifier, full hash (no trust change):** one no-follow scandir
     walk per package that yields the framed digest and the `hash_blind` and
     listing answers; `os.open`/`fstat`/`os.read`; one cached lstat per deployed
     parent dir. 66-80 ms -> 13 ms. Invariant unchanged.
   - **P2 HMAC-bound JSON lock projection:** the hit reads the lock fields it
     needs from JSON bound to the HMAC of the live lock bytes; YAML only on a
     projection miss. 52-64 ms -> 0.3 ms. Invariant unchanged (lock bytes are
     still read and MAC'd first).
   - **P3 hit-path import diet:** lazy `apm_cli.__version__` and lazy
     `apm_cli.utils` re-exports (keep `rich`, `click`, `importlib.metadata`,
     `yaml` off the hit), direct `fcntl.flock`/`msvcrt` lock, inline constants.
     About 100 ms of imports. No trust change.
   - **P4 stat pre-filter (scaling tier, guarded):** per-file
     `(dev, ino, size, mtime_ns, ctime_ns, mode)` recorded in the MAC'd record;
     a match outside the racy window skips the read; any mismatch hashes that
     file (never a blind miss). Only on allowlisted local POSIX filesystems;
     full lean hash everywhere else. Guards G1-G10 below are mandatory.
   - Reject (b) faster hash and (c) changed-bytes-only as primary mechanisms.
3. Numbers (tree-50, wheel install, release build stamp, interleaved, n=21):
   **current p50 291 ms -> prototype p50 162 ms.** In-process `replay()`
   180 ms -> 93 ms. The prototype implements P2, P4 and part of P3; P1 and the
   rest of P3 are measured as components. Projected full design: **about 50-75 ms**
   wall. Under 100 ms is reachable but **not yet measured end to end**.

## Fixture and method

- `tests/benchmarks/journeys.py` fixture `tree-50`: 50 packages, 667 deployed
  files (1.25 MB), 717 package files plus 50 `.apm-pin` (1.26 MB), 1,951 stat rows.
  Files are 84 B to 2.7 KB (p50 1.9 KB), so per-call overhead dominates.
- Box: 2 vCPU Xeon 8573C, Linux 6.12, Python 3.12.3, project on ext4 `/tmp`.
  Two agents ran concurrently, so load was 1.5-6. All comparisons are
  interleaved base/proto samples to cancel load drift.
- **Harness trap 1:** this sandbox exports `SSL_CERT_DIR`, which is in
  `verdict_record._NO_HIT_ENV`. With it set the record never hits, and
  `install-noop-replay` measures the full engine (p50 6.47 s, `replay: ""`).
  Every number below has it unset.
- **Harness trap 2:** the harness runs the editable `.venv` install, whose
  build identity reads and hashes all 784 `apm_cli` source files on every hit
  (490-795 ms on this repo's FUSE mount). Wheel and frozen users pay 0.1 ms.
  Numbers below use non-editable wheel installs.
- **Harness trap 3:** `SHLVL` and `_` sit in the recorded `run_env`; a different
  shell nesting level misses (`inputs changed: env:SHLVL, env:_`). That costs
  hit rate in real use; it is outside this unit.
- Reproduce: `bench.py` (interleaved wall), `phases.py` (in-process phase split),
  `wall.py` (startup/import/hit split), `tamper.py` (tamper cases), `probe.py`
  (fixture and record setup). Each side uses its own `APM_HOME`, because the
  APM home tree is a verdict input.

## Where a hit spends its time today (wheel, in-process, ms, p50 of 7)

| Phase | Current | Prototype |
|---|---|---|
| Interpreter start | 12 | 12 |
| `import apm_cli` + verdict_record | 82 (no stamp) / ~45 (stamped) | 11 |
| Lock YAML parse (347 KB, CSafeLoader) | 64 | 0.3 (projection hit) |
| `_inputs` HMAC | 16 | 17 |
| `_deployed_intact` | 72 | 33 (stat rows; lean walk not done) |
| `replay()` total, lazy imports included | 180 | 93 |
| **Wall `apm install` hit, p50 n=21** | **291** (stamped), 308 (unstamped) | **162** |

The `_deployed_intact` split (perf expert, cProfile): package walk 24-28 ms
(`rglob`, `relative_to`, `is_symlink`), package read+hash about 10, pathlib
`has_linked_parent` 12-16, deployed reads 11-13, deployed sha256 3.1-3.6,
`hash_blind` walk 4.2-5.3, marker 1.7-2.2.

Syscalls on one current hit (strace, whole process): 4,496 openat, 5,499
newfstatat, 8,443 fstat, 5,091 read, 3,814 getdents64, 2,533 ioctl (an `isatty`
per buffered open).

## Cost line per package

About 13.3 deployed files, 15.3 package files, about 10 dirs, about 50 KB per package.

| Option | Syscalls per package | Bytes hashed | ms per package | Invariant |
|---|---|---|---|---|
| Current | ~65 openat (32 dir), ~79 stat, ~76 getdents, + fstat/ioctl/read x2/close per file | 50 KB (package files framed: per-file + outer) | 1.3-1.6 | holds |
| P1 lean, full hash | 10 dir opens, 29 x (open, fstat, read, close), ~4 cached parent lstats | 50 KB | **0.26** | holds, unchanged |
| (a)/P4 stat pre-filter, all rows match | 29 lstat + ~10 scandir, 0 file opens | 0 | **0.07-0.09** | holds under G1-G10 (residual below) |
| (a) with one file changed | above + 1 open/fstat/read/close | that file | +0.01 | holds (hash decides) |
| (b) BLAKE3 instead of sha256 | same as P1 | 50 KB | 0.26-0.27 (blake3 per small file 2.66 ms vs sha256 2.28 ms for all 1,434) | holds; adds a native dep; lock pins sha256 |
| (b) xxh3_128 | same as P1 | 50 KB | ~0.24 | **broken**: not second-preimage resistant, attacker knows the plaintext |
| (c) changed bytes only | needs a change signal = (a), or a watcher daemon | changed only | >= (a) | reduces to (a) |
| (d) dir mtime only | ~10 | 0 | ~0.01 | **broken**: in-place rewrite does not touch dir mtime |

At tree-50 scale, P4 over P1 saves about 9 ms in total. Its value is scaling:
full hashing costs about 0.7 ms/MB (I/O + sha256 at about 1.4 GB/s warm), more on a
cold page cache, so a 100 MB `apm_modules` costs about 70+ ms with P1 and about 5 ms with P4.

## Option (a) analysis: the same-size, same-mtime tamper

Experiments (security expert, ext4/tmpfs/overlayfs/vfat on this box; and the
prototype's `tamper.py` against real hits):

- Same-size edit + `os.utime` restoring mtime: only **ctime** changes. Caught by
  the prototype (miss -> engine re-judges, prints "Kept ... modified").
- `touch -d` / `utimensat` always set ctime to now. User space cannot set ctime.
  Forging it needs `CAP_SYS_TIME` (rewind the clock), raw block writes
  (`debugfs`), XFS invisible I/O (`CAP_SYS_ADMIN`), or a FUSE server you control.
  All are root-equivalent. Docker's default caps do not include `CAP_SYS_TIME`;
  this sandbox does.
- Delete + recreate: ext4 reuses the inode number at once. ctime still differs.
- Rename-over of a crafted file, `cp -p` / `rsync -a` / `tar -x` restore: new
  inode and ctime. Caught; on benign restores this only costs a hash.
- Write through a hardlink: shared inode ctime changes. Caught.
- **Racy tick:** ext4 here reports ns but moves in 4 ms steps. Two same-size
  writes in one tick leave an identical tuple. Needs git's racy-clean rule.
- **mmap:** a `MAP_SHARED` page already dirty when the tuple was taken can be
  rewritten with no timestamp change, even after msync. A read lease
  (`F_SETLEASE F_RDLCK`) fails with EAGAIN while any writer or writable mapping
  exists, so it detects this at record time on Linux.
- **vfat/exfat:** 2 s mtime, ctime mirrors mtime: a same-size edit changes
  nothing. **FUSE** (this repo's own mount, `fuse.sv3`) synthesizes ctime from
  mtime. NFS attribute caching hides another client's writes for up to 60 s.
- **Windows:** Python's `st_ctime` is creation time before 3.12, and NTFS
  ChangeTime is settable by the same user. No timestamp is trustworthy; only the
  USN journal (`FSCTL_READ_FILE_USN_DATA`) is.
- **Git checkout/stash/rebase, editors, formatters:** new inode or ctime, so a
  hash, so still a hit if the bytes match. Never a false hit.

Same-user attacker context: `~/.apm/verdict.key` is 0600 and owned by the same
user. An unsandboxed same-user process can already read it and forge a whole
record today. A ctime check therefore adds nothing for that actor and removes
nothing. It matters for benign tools, sandboxed agents confined to the workspace,
cloned repos and restored caches.

## Mandatory guards for P4 (from the red-team)

- **G1** Tuple `(dev, ino, size, mtime_ns, ctime_ns, mode)` inside the MAC;
  exact equality; `lstat` + `S_ISREG`; keep the no-follow and linked-parent rules.
- **G2** Writer binds each tuple to verified bytes: `O_NOFOLLOW` open, `fstat` a,
  read, `fstat` b, `a == b`, `lstat(path)` has the same `(dev, ino)`, digest ==
  lock hash; only then record `a`. Costs one hash per record write, never per hit.
- **G3** Filesystem allowlist per `st_dev`, re-checked every hit: ext4, xfs,
  btrfs, tmpfs, overlayfs, zfs, f2fs (Linux, via one `/proc/self/mountinfo`
  read); APFS (macOS `statfs`). Everything else (FUSE, NFS, CIFS, 9p/drvfs,
  vfat/exfat, HFS+, unknown) gets the P1 full hash.
- **G4** Racy rule: trust a tuple only if `ctime_ns <= T - margin` and not in the
  future, where `T` is taken after the read. Margin >= 2 x coarse tick (50 ms is
  enough; the prototype uses 2 s). Racy entries are always hashed until a later
  write re-records them.
- **G5** Linux: take and drop a read lease on the G2 fd. Failure means "always
  hash" for that file (closes the pre-existing writable mmap gap).
- **G6** Mismatch means hash, never a blind miss. Correctness rests on the hash.
- **G7** Compare each package directory's full listing, not just per-file tuples
  (an added file must change the verdict).
- **G8** Never use mtime without ctime (`_reflink_copy_file` preserves source mtime).
- **G9** Windows: full P1 hash. A later USN-based tier is the only sound pre-filter there.
- **G10** Bound trust where leases do not exist (macOS): trust tuples for at most N
  minutes after issue, or full-hash every K-th hit. Optional defence in depth on Linux.

The prototype implements G1 (in an HMAC sidecar bound to the record MAC), G4
(2 s), G6 and G7. It does not yet implement G2 (it lstats before an unbound
read), G3, G5, G9 (it only checks `os.name == "posix"`) or G10.

## Prototype verification (tamper.py, real `apm install` hits)

| Case | Result |
|---|---|
| Deployed file: same-size edit, mtime restored with utime | caught (ctime) -> miss, engine re-judged |
| Deployed file: truncate | caught (size) |
| Package file: same-size edit, mtime restored | caught (ctime) |
| Package dir: file added | caught (modules listing input) |
| Deployed file: `cp -p` tampered copy renamed over | caught (ino/ctime) |

Converge behaviour: the first hit after a record hashes all 1,951 rows and writes
the stat sidecar; later hits report `stat trusted=1951 hashed=0`.

## Residual risk of the recommended design

With P1-P3 alone, the invariant is exactly today's: every deployed and package
byte is re-hashed against the MAC'd lock on every hit, at about 13 ms for tree-50.
With P4 and G1-G10, a tampered or truncated file can be silently replayed only in
three cases:

- **Root-equivalent actors.** An actor who can forge ctime (`CAP_SYS_TIME`,
  raw block writes, XFS invisible I/O, a hostile FUSE server outside the
  allowlist) can also read the per-user key and forge the whole record today, so
  the bar does not move. Root containers with `CAP_SYS_TIME` do raise exposure.
- **macOS without leases.** A process holding a writable shared mapping from
  before the record can tamper with no timestamp change until G10's cap expires.
- **Allowlist mistakes.** A kernel or filesystem bug, or a wrong allowlist entry,
  that fails to update ctime on write.

Benign tools, backups, git and editors only ever cost an extra hash, never a
false hit. Same-user unsandboxed attackers are unaffected either way, because the
key is readable by them.

**Is it under 100 ms?** Measured: no. The prototype is 162 ms wall (from 291 ms).
Projected with P1 and the rest of P3 (filelock, path_security, cache.paths,
deployment_ledger and skill_discovery imports off the hit path; `Digest.tags` built
only on a mismatch): about 50-75 ms wall on this box. Do not claim the 100 ms
target until a full P1+P3 build measures it.

## Recommended order

1. P1 + P2 + P3. These need no trust change and close most of the gap.
2. P4, gated on a tree-200 or larger measurement showing the hash dominating, and
   shipped only with G1-G10, a racy-tick test, a tamper matrix test (cases above
   plus hardlink, inode reuse, vfat/FUSE fallback), and an import-budget test
   asserting no `rich`, `click`, `filelock` or `yaml` on the hit path.
3. Reject (b) and (c): BLAKE3 is not faster on small files and adds a native
   dependency; xxh3 is not a security hash; (c) reduces to (a) without a daemon.
