---
title: apm lock
description: Resolve all dependencies and write apm.lock.yaml without deploying or deleting files in agent targets.
sidebar:
  order: 5
---

Resolve all dependencies declared in `apm.yml` and write `apm.lock.yaml` with pinned commit SHAs -- without copying or deleting any files in agent targets.

## Synopsis

```bash
apm lock [OPTIONS]
apm lock export [OPTIONS]
```

## Description

`apm lock` runs the full resolver and downloader so every dependency SHA is pinned, then writes `apm.lock.yaml`. It skips the targets, cleanup, post-deps-local, and audit phases. The integrate phase still runs but deploys nothing because the target set is empty in lockfile-only mode -- no files are copied to or deleted from `.github/`, `.agents/`, or any other harness directory.

If a prior install already deployed files and you later narrow `targets:`, `apm lock` keeps the existing `deployed_files`, `deployed_file_hashes`, and deployment-ledger rows for any bytes still on disk. It also keeps each row's recorded `exec_status`, since it runs no approval gate. The next normal `apm install` performs the physical prune through the usual safety gates.

Use `apm lock` to:

- **Bootstrap a lockfile** before the first `apm install` run in a new project or CI environment.
- **Refresh the lockfile** after editing `apm.yml` without triggering a full deployment, so you can review the new lockfile before applying it.
- **Verify that `apm.yml` resolves cleanly** (useful in PR checks).

This mirrors the ergonomics of `cargo generate-lockfile` and `pnpm lock`.

## Options

| Flag | Default | Description |
| --- | --- | --- |
| `--verbose`, `-v` | off | Show per-dependency resolution details. |
| `--global`, `-g` | off | Operate on `$APM_HOME/apm.yml` (default `~/.apm/apm.yml`) and write the lockfile beside it instead of using the current project (mirrors `apm install -g`). `apm lock` never deploys files; see the [`APM_HOME` path contract](../../environment-variables/#apm_home-path-contract). |
| `--update` | off | Re-resolve deps to their latest matching SHAs from upstream before writing the lockfile. Stale local bare-repository refs are not accepted. |
| `--no-policy` | off | Skip policy enforcement during resolution. |
| `--target TARGET`, `-t TARGET` | none | Agent target for policy enforcement during resolution. No files are deployed or deleted regardless of this value. Accepts a single target (`claude`, `copilot`, etc.) or comma-separated list. |
| `--parallel-downloads N` | `4` | Max concurrent package downloads. `0` disables parallelism. |

## Examples

Resolve from `apm.yml` and write the lockfile:

```bash
apm lock
```

Re-resolve to the latest SHAs and update the lockfile:

```bash
apm lock --update
```

Resolve and write the lockfile for user-scope dependencies:

```bash
apm lock -g
```

Show resolution details while writing the lockfile:

```bash
apm lock --verbose
```

## Behavior

- **Project root.** From a subfolder, `apm lock` uses the nearest parent `apm.yml`. It never uses one in or above your home directory from a folder below it: it exits 1 naming that file and writes nothing. To fix it, run `apm init --yes` to start a project in this folder, `apm install -g <org/repo>` and then `apm lock -g` for the user scope, or run `apm lock` from that file's directory. `apm lock export` and `apm update` follow the same rule.
- **Resolve and download.** Every dependency in `apm.yml` is resolved and, if not already cached, downloaded. Fresh downloads pin the commit SHA and compute a content hash.
- **Freshness under `--update`.** Mutable Git refs must resolve from upstream. If that check fails, lock generation fails instead of substituting a stale local bare-repository ref.
- **Write `apm.lock.yaml`.** The lockfile records every pinned ref, resolved commit, and content hash. Fresh lock-only runs add no deployed files, and existing deployed-file rows, hashes, and deployment-ledger entries stay recorded while those bytes remain on disk.
- **No files deployed or deleted.** The targets, cleanup, post-deps-local, and audit phases are skipped. The integrate phase runs but deploys nothing because the target set is empty. Running `apm lock` is safe to run before you are ready to install.
- **Idempotent.** If the lockfile already matches the resolution result, it is overwritten with the same content.
- **Conflicted lockfiles fail closed.** If `apm.lock.yaml` still contains git merge conflict markers, `apm lock` reports the conflict and exits without modifying the file. See the [lockfile specification](../../lockfile-spec/#versioning).
- **Unsupported lockfile formats fail closed.** If your APM does not read the `lockfile_version` of `apm.lock.yaml`, `apm lock` refuses before changing anything and tells you how to upgrade. A lockfile written by a newer APM in a supported format prints one warning, and fields this APM does not know are kept. See [Compatibility](../../compatibility/).
- **Bots and lock-only output.** `apm lock` keeps the previous deployed-file rows, so in CI that runs `apm install --frozen` a lock-only commit can be refused. Update bots should run `apm install --no-frozen` instead; see [Update bots](../../../consumer/update-and-refresh/#update-bots).

## Export (SBOM inventory)

`apm lock export` serializes the existing lockfile into an SBOM document. It is an **inventory** export, not a security attestation: `apm.lock.yaml` takes precedence, with legacy `apm.lock` read in place when the current filename is absent. Export never migrates or rewrites the lockfile, re-resolves dependencies, re-hashes content, or uses the network. `--output` writes only the exported document.

```bash
apm lock export [OPTIONS]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--format FORMAT`, `-f FORMAT` | `cyclonedx` | SBOM output format: `cyclonedx` (1.5) or `spdx` (2.3). |
| `--output FILE`, `-o FILE` | stdout | Write the SBOM to a file instead of stdout. |
| `--global`, `-g` | off | Read `$APM_HOME/apm.lock.yaml` (default `~/.apm/apm.lock.yaml`) instead of the current project lockfile. |
| `--timestamp TS` | auto | Pin the SBOM timestamp for reproducible output. The value must be ISO 8601 with a timezone (e.g. `2024-06-01T00:00:00+00:00`); malformed or timezone-naive values fail. Defaults to `SOURCE_DATE_EPOCH`, then the lockfile's legacy `generated_at`, then the Unix epoch. |

Component identity is a Package URL: `pkg:github/<owner>/<repo>@<commit>` for public GitHub deps (also `pkg:gitlab` for `gitlab.com` and `pkg:bitbucket` for `bitbucket.org`; self-hosted instances of those forges keep their type when the lockfile records it, with `?repository_url=https:%2F%2F<host>` including `:<port>` when non-default; unknown hosts and untyped self-hosted entries use `pkg:generic/<name>@<commit>?vcs_url=git%2Bhttps:%2F%2F<host>%2F<path>`, with qualifier values percent-encoded per the Package URL spec; host-less entries without a canonical domain fall back to `pkg:generic/<namespace>/<name>@<commit>`), with a `#<subpath>` for a package inside a repository, `pkg:oci/<name>@<digest>` for registry deps, and `pkg:generic/<name>@<content_hash>` for local primitives. Each component carries the lockfile's SHA-256 `content_hash` (CycloneDX `hashes`, SPDX `checksums`). That value is APM's package tree hash, labelled `apm-package-tree-sha256`, not an archive digest: verify it with `apm audit`, and the declared license is passed through verbatim (or `NOASSERTION` when undeclared). Output is deterministic -- components sorted by purl (with a SHA-256 digest of each entry's lockfile key breaking ties and disambiguating colliding CycloneDX `bom-ref` values without exposing local paths) with a pinned timestamp -- so two runs are byte-identical. Credentials in recorded URLs are scrubbed. Diagnostics and update notifications route to stderr from process startup, so `apm lock export | jq` stays clean. See [Inventory export (SBOM)](../../../enterprise/security/#inventory-export-sbom) for the full model.

Export a CycloneDX SBOM to a file:

```bash
apm lock export --format cyclonedx -o sbom.json
```

Stream an SPDX SBOM to a tool:

```bash
apm lock export --format spdx | jq '.packages | length'
```

## CI integration

Add `apm lock` to your CI workflow to keep the lockfile in sync with `apm.yml`:

```yaml
- name: Refresh APM lockfile
  run: apm lock
  env:
    GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}

- name: Commit updated lockfile
  run: |
    git config user.name "github-actions[bot]"
    git config user.email "github-actions[bot]@users.noreply.github.com"
    git add apm.lock.yaml
    git diff --cached --quiet || git commit -m "chore: update apm lockfile"
```

To verify the lockfile is up to date in a PR check (and fail if it drifts), use [`apm install --frozen`](../install/) instead. If that check runs on commits the refresh job makes, the job should run `apm install --no-frozen` and commit the deployed files it changed, not `apm lock`.

## Related

- [`apm install`](../install/) -- install dependencies and deploy files to agent targets.
- [`apm install --frozen`](../install/) -- reproduce the lockfile exactly; fails on drift. Use this in CI.
- [`apm update`](../update/) -- re-resolve, show a plan, prompt for consent, then install.
- [`apm outdated`](../outdated/) -- report which dependencies have newer refs available.
- [Inventory export (SBOM)](../../../enterprise/security/#inventory-export-sbom) -- the SBOM/declared-license model behind `apm lock export`.
