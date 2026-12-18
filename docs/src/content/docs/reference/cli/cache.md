---
title: apm cache
description: Inspect and manage the local APM package cache
sidebar:
  order: 9
---

Inspect and maintain the local cache APM uses to avoid redundant
network I/O during dependency installs and MCP registry lookups.

## Synopsis

```bash
apm cache info
apm cache clean [--force | --yes]
apm cache prune [--days N]
```

## Description

`apm cache` groups three subcommands that operate on the local cache
root. The cache holds three independent stores:

- **Git cache** -- bare repository databases plus per-SHA worktree
  checkouts, keyed by resolved commit.
- **HTTP cache** -- conditional-GET responses for MCP registry
  endpoints.
- **Deploy store** -- the exact bytes of every file a successful install
  deployed, keyed by the file's `deployed_file_hashes` digest in
  `apm.lock.yaml`. Every read re-hashes the entry, and a mismatch counts
  as a miss. A refused or failed install stores nothing. Entries above
  4 MiB are not stored, and when the store passes 256 MiB the least
  recently used entries are evicted down to 80% of that.
- **OCI blobs** -- manifests, configs, layers and signature objects of
  verified `oci://` dependencies, keyed by their sha256 digest, with the
  evidence discovery seen when each digest last verified. Every read
  re-hashes the entry; only a fully verified artifact is stored. Entries
  above 64 MiB are not stored; past 1 GiB the least recently used are evicted.

A fresh, integrity-verified HTTP cache hit updates only the entry
directory's `mtime`. This recency marker drives LRU eviction; it does
not rewrite stored metadata or extend the response TTL. If the
`mtime` update fails, APM logs the failure at debug level and returns
the verified cached response. Stores and successful 304 refreshes
also update the directory `mtime`.

The cache is purely a performance optimization. Removing it never
breaks correctness; the next dependency install or MCP registry
lookup re-fetches whatever it needs.

Plain and frozen installs can reuse locked SHAs when upstream is unavailable.
Commands that require current state -- `apm install --update` (deprecated), `apm install
--refresh`, `apm update` (including `--force`), `apm lock --update`, and `apm
outdated` -- resolve upstream first. Update may reuse content for the resolved
SHA; `--refresh` bypasses it.

After a current-state install or update successfully obtains a named ref's
checkout, the Git cache remembers that ref's resolved SHA. A later unpinned
install can reuse this observation instead of an older bare-repository ref.
Replaying an older lock pin does not overwrite the observation or change
another project's selected commit.

## Subcommands

### `apm cache info`

Show the resolved cache root, per-store entry counts, and a size
breakdown.

```bash
apm cache info
```

Output:

```
[i] Cache root: /Users/you/Library/Caches/apm

[#]   Git repositories (db):    12
[#]   Git checkouts:            34
[#]   HTTP cache entries:       87
[#]   Deployed file entries:    56

[#]   Total size:               143.8 MB
[#]     Git:                    138.1 MB
[#]     HTTP:                   4.2 MB
[#]     Deployed files:         1.5 MB
```

### `apm cache clean`

Remove every entry from the git cache, the HTTP cache, the deploy store and the OCI blobs. Prompts for
confirmation unless a skip flag is passed.

```bash
apm cache clean              # interactive prompt
apm cache clean --force      # non-interactive
apm cache clean --yes        # alias for --force
```

| Flag | Description |
|---|---|
| `--force`, `-f` | Skip the confirmation prompt. Does not suppress deletion failures or make the command succeed. |
| `--yes`, `-y` | Alias for `--force`. Use in CI scripts so the command never blocks on stdin. |

If an entry can't be deleted -- a locked file, a permissions error --
`clean` still removes every other entry, then reports the incomplete
cleanup with the affected paths and exits non-zero. Successful
removals are not rolled back. Close the process holding the lock or
fix permissions, then retry.

:::caution
`clean` removes every cached commit and every cached HTTP response.
The next dependency install or MCP registry lookup will re-fetch the
required data from the network.
Use `prune` when you only want to reclaim space from stale entries.
:::

### `apm cache prune`

Remove Git-cache SHA groups whose shared `mtime` is older than `--days N`.
Reusing a full or sparse variant refreshes the group timestamp; pruning removes
all variants. The default is 30 days. The HTTP cache is not touched.

```bash
apm cache prune              # default: older than 30 days
apm cache prune --days 7     # tighter window
```

Output counts SHA groups, not checkout variants:

```text
[*] Pruning SHA groups older than 30 days...
[+] Pruned 2 SHA group(s).
```

| Flag | Description |
|---|---|
| `--days N` | Remove SHA groups not accessed within this many days. Default: `30`. |

A recency-only permission error after successful checkout validation is
non-fatal:

```text
[!] Cannot update Git cache recency for <sha-root>: <cause>. Continuing with validated checkout; cache prune may evict it. Check cache permissions or set APM_CACHE_DIR to a writable directory.
```

Other filesystem errors and validation failures remain fatal.

:::note
`--days` accepts a nonnegative integer. Negative values are rejected
before the cache is touched. `0` makes every past entry eligible for
removal.
:::

`prune` counts only successfully deleted SHA groups and continues attempting
other stale entries after removal errors. It reports completed and failed counts
with each failed path and cause, then exits `1` if any failed; successful
deletions are not rolled back, so fix permissions or release locks and rerun the
command.

:::caution[Lockfile-blind]
`prune` does not consult project lockfiles. It can evict every variant for a
locked SHA. If the bare repository cannot rebuild the checkout, the next
install requires remote access. Freshness-required commands resolve upstream
regardless of retained cache entries.
:::

## Cache layout

The cache root resolves in this precedence order (first match wins):

1. `APM_NO_CACHE=1` -- per-invocation temp directory, cleaned at exit.
2. `APM_CACHE_DIR=/path` -- explicit override.
3. Platform default:
   - **macOS:** `~/Library/Caches/apm/`
   - **Linux:** `${XDG_CACHE_HOME:-~/.cache}/apm/`
   - **Windows:** `%LOCALAPPDATA%\apm\Cache\`

Inside the cache root:

```
<cache-root>/
  git/
    db_v1/           # bare repository databases
                     #   <shard>/      -- full bare clone (default)
                     #   <shard>__p/   -- partial bare clone
                     #                    (--filter=blob:none) used
                     #                    for sparse-checkout consumers
    checkouts_v1/    # per-SHA worktree checkouts, variant-keyed
                     #   <shard>/<sha>/full/             -- full tree
                     #   <shard>/<sha>/sparse-<hash>/    -- sparse cone, or a
                     #                                     full tree when a
                     #                                     symlink target lies
                     #                                     outside the cone
                     #                                     (<hash> = first
                     #                                      16 hex of
                     #                                      sha256(paths))
  http_v1/           # conditional-GET response cache
  deploy_v1/         # deployed file bytes: <hex[:2]>/<hex>
  oci_v1/            # OCI blobs by sha256: <hex[:2]>/<hex>; records/ discovery
```

The `full/` and `sparse-<variant>/` subdirs let two consumers of the
same commit share storage when they want the same subdirs, and keep
distinct shards when they do not -- without the variant suffix the
sparse checkout would clobber the full tree for any other consumer
of that SHA. A sparse variant widens to the full tree when a package
symlink targets a tracked file excluded from the sparse cone, so that
variant can consume more disk than its name suggests.

A sparse variant fetches file contents from the remote on demand. If any
tracked file is missing after checkout (for example, an anonymous fetch from a
private repository was rejected), APM discards the shard and retries with
credentials, and rebuilds an incomplete shard left by an earlier version on
its next use.

The cache root is created with mode `0700` and validated to be
absolute with no NUL bytes before use.

## Environment variables

| Variable | Effect |
|---|---|
| `APM_CACHE_DIR` | Override the cache root. Must be an absolute path. |
| `APM_NO_CACHE` | When set to `1`, `true`, or `yes`, route all cache I/O to a temp directory cleaned at process exit. |
| `XDG_CACHE_HOME` | Honored on Linux and (when explicitly set) macOS. |

## Coming from npm?

`apm cache clean` mirrors `npm cache clean`: it nukes the local cache
and forces dependencies and registry responses to be downloaded again
when next needed. There is no `--dry-run` and no per-package targeting;
cleaning is all-or-nothing.

## Related

- [`apm install`](../install/) -- populates the cache during dependency resolution.
- [`apm mcp`](../mcp/) -- resolves MCP servers through registry lookups.
- [Lockfile spec](../../lockfile-spec/) -- what gets pinned and re-fetched.
