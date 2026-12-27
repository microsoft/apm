---
title: "Install failures"
description: "Diagnose and recover from apm install failures: auth, network, lockfile, cache, partial installs, Windows Defender false positives, and known Windows hook issues."
sidebar:
  order: 2
---

When `apm install` fails, work through these sections in order. Most failures fall into one of five buckets: auth, network/TLS, lockfile, cache, or a partial install left behind by a previous crash.

For TLS-specific failures see [SSL / TLS issues](../ssl-issues/). For the full flag reference see [`apm install`](../../reference/cli/install/). For env-var precedence see [Environment variables](../../reference/environment-variables/).

## Git works in the terminal, but APM cannot find it

Symptom: `git --version` works in your terminal, but `apm doctor` reports
`git not found on PATH`. An install may instead report
`not accessible or doesn't exist`; check the `git` row in `apm doctor`
before treating that message as an authentication problem.

If the network row says `git not found; cannot test network`, the check
could not run: it does not establish a network failure.

To recover a project install, stay in your project directory: changing it
changes which `apm.yml` APM installs and where it deploys. Move Git, or the
`PATH` entry that finds it, outside the project's exclusion root instead,
rerun `apm doctor`, and retry once its `git` row passes. For `apm doctor`
itself and for global (`--global`) installs, you can instead run from another
working directory, but APM recomputes the exclusion root there: pick one whose
own exclusion root contains neither Git's `PATH` directory nor its resolved
executable. For example, moving from `/home/example` to `/home` makes `/home`
the root, which still excludes `/home/example/tools/bin/git`. Network access,
authentication, or later installation steps may still need attention.

APM skips any `git` found at or below an **exclusion root**: the nearest
directory containing `.git`, else the nearest containing `apm.yml`, else the
working directory itself. The full rules are in
[Git and gh executable discovery](../../enterprise/security/#git-and-gh-executable-discovery).
`--global` does not change them, so keep it when retrying a global install.
Moving to a subdirectory will not help if an ancestor `.git` or `apm.yml` keeps
Git inside the excluded directory.

### Example: Git installed under your home directory

Suppose Git is installed in `tools/bin` inside your home directory, and
`work` is a sibling of `tools`. These paths are illustrative, not
recommended installation locations:

| OS | Home directory | Git executable |
|---|---|---|
| Windows | `C:\Users\example` | `C:\Users\example\tools\bin\git.exe` |
| Linux | `/home/example` | `/home/example/tools/bin/git` |
| macOS | `/Users/example` | `/Users/example/tools/bin/git` |

Git's `bin` directory is on `PATH`, with no other Git installation or
symlink redirection. Neither working directory nor any parent contains
`.git` or `apm.yml`.

Run `apm doctor` from each directory without changing Git or `PATH`:

| Working directory | Exclusion root | Git discovery |
|---|---|---|
| Home directory | Home directory | Fails: `tools/bin` is a subdirectory of the home directory, so APM skips it. |
| `work` | `work` | Succeeds: both `tools/bin` and Git's resolved executable are outside the root. |

## 1. Authentication failures

Symptom: `403`, `401`, "authentication required", or "Repository not found" on a repo you can clone manually with `git`.

The error names the host and the credential source APM tried (for example `credential tried: GITHUB_APM_PAT_ACME`, or the sources it checked when none held a token), never the token value. A host that answers "not found" is reported as `Repository <owner/repo> not found on <host>`, not as a network error: check the name, or that the credential can read a private repository. For a dependency declared in `apm.yml`, the error ends with `Run 'apm uninstall <owner/repo>'` to drop it.

### GitHub precedence chain

APM resolves a token per host class. For `github.com`, GHE Cloud, and GHES the order is:

```text
GITHUB_APM_PAT_<ORG>   ->   GITHUB_APM_PAT   ->   GITHUB_TOKEN   ->   GH_TOKEN   ->   gh auth token   ->   git credential helper
```

`<ORG>` is the package owner uppercased with non-alphanumeric chars replaced by `_` (so `my-org/pkg` -> `GITHUB_APM_PAT_MY_ORG`). Per-org PATs win over the global `GITHUB_APM_PAT`. See [Environment variables](../../reference/environment-variables/) for the full table.

Common fixes:

- [+] Set a fine-grained PAT with `Contents: Read` on the org/repo:
  ```bash
  export GITHUB_APM_PAT=ghp_xxx
  ```
- [+] For multi-org installs, scope per org:
  ```bash
  export GITHUB_APM_PAT_ACME=ghp_acme_xxx
  export GITHUB_APM_PAT_CONTOSO=ghp_contoso_xxx
  ```
- [!] `gh auth token` is consulted only after the env vars. If the wrong identity is logged in via `gh`, set `GITHUB_APM_PAT` explicitly to override.

### GHES (GitHub Enterprise Server)

Set `GITHUB_HOST` for a GHES instance:

```bash
export GITHUB_HOST=ghe.example.com
export GITHUB_APM_PAT=ghp_ghes_xxx
```

APM applies the GitHub precedence chain and composes API and clone URLs for
that host. Azure DevOps Server uses the separate host configuration below.

### GitLab (SaaS and self-managed)

```text
GITLAB_APM_PAT   ->   GITLAB_TOKEN   ->   git credential helper
```

For self-managed:

```bash
export GITLAB_HOST=gitlab.example.com
export GITLAB_APM_PAT=glpat-xxx
```

If you operate multiple GitLab instances, list them in `APM_GITLAB_HOSTS` (comma-separated) so APM classifies them as GitLab-class.

### Azure DevOps

Azure DevOps Services hosts (`dev.azure.com` and `*.visualstudio.com`) use:

```text
ADO_APM_PAT   ->   AAD bearer (via az cli)   ->   git credential fill
```

```bash
export ADO_APM_PAT=ado_pat_xxx
```

If `ADO_APM_PAT` is set and `az` is logged in but the request still fails,
APM emits a hint that the PAT was rejected and the bearer was tried. Unset
the PAT to test bearer auth alone:

```bash
unset ADO_APM_PAT
az login
apm install
```

Azure DevOps Server uses PAT then git credential fill:

```text
ADO_APM_PAT   ->   git credential fill
```

```bash
export ADO_HOST=ado.example.com
export ADO_APM_PAT=ado_pat_xxx
```

Use `APM_ADO_HOSTS` for multiple Server instances. A configured ADO host wins
when `GITHUB_HOST` names the same host. Host variables accept FQDNs only,
without a scheme, port, or path; put a non-default HTTPS port in the
dependency URL. Use a root-hosted collection path. APM rejects `/tfs/`
prefixes. If the PAT is rejected, APM retries path-scoped `git credential fill`
(Git Credential Manager). Azure CLI bearer auth does not apply to Server.
If fill also fails, rotate the PAT or store a repository credential in GCM.

### Test your token

Bypass APM and probe the host directly:

```bash
# GitHub / GHE / GHES
curl -H "Authorization: Bearer $GITHUB_APM_PAT" \
     "https://${GITHUB_HOST:-api.github.com}/repos/<owner>/<repo>"

# GitLab
curl -H "PRIVATE-TOKEN: $GITLAB_APM_PAT" \
     "https://${GITLAB_HOST:-gitlab.com}/api/v4/projects/<owner>%2F<repo>"

# Azure DevOps Services (PAT)
curl -u ":${ADO_APM_PAT}" \
     "https://dev.azure.com/<org>/<project>/_apis/git/repositories/<repo>?api-version=7.0"

# Azure DevOps Server (remove :8443 when using default HTTPS)
curl -u ":${ADO_APM_PAT}" \
     "https://${ADO_HOST}:8443/DefaultCollection/<project>/_apis/git/repositories/<repo>?api-version=7.0"
```

A `200` confirms the credential works. If `apm install` still fails, run
`apm install --verbose` to see which source APM picked. For Server, confirm
the hostname is registered through `ADO_HOST` or `APM_ADO_HOSTS`.

For end-to-end auth setup see [Authentication](../../getting-started/authentication/).

## 2. Network and TLS

### TLS verification

```text
[!] TLS verification failed
```

APM verifies HTTPS against the OS trust store by default. Behind a corporate proxy, install your org's CA into the OS trust store; for a per-shell additive setting that retains public trust, set `APM_EXTRA_CA_BUNDLE` to a readable PEM bundle. Use `REQUESTS_CA_BUNDLE` only when you intend to replace the complete Requests trust set. Full walkthrough: [SSL / TLS issues](../ssl-issues/).

### Timeouts and proxies

APM honours the standard `HTTP_PROXY`, `HTTPS_PROXY`, and `NO_PROXY` env vars. If clones hang:

- [>] Confirm `git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=10 ls-remote <url>` succeeds.
- [>] Set `GIT_SSH_COMMAND` to add verbose diagnostics for SSH transports:
  ```bash
  export GIT_SSH_COMMAND="ssh -vvv"
  ```
  APM preserves your value when composing its own SSH env.

### Air-gapped and proxied registries

Route all package downloads through an enterprise proxy:

```bash
export PROXY_REGISTRY_URL=https://artifactory.example.com/apm
export PROXY_REGISTRY_TOKEN=xxx
```

See [Registry proxy](../../enterprise/registry-proxy/) for setup, including `PROXY_REGISTRY_ALLOW_HTTP` for development environments.

## 3. Lockfile mismatches

### Manifest changed but lockfile didn't

If you edited `apm.yml` but `apm.lock.yaml` still pins the old refs, run a plain install to regenerate the lockfile:

```bash
apm install
```

This re-resolves and rewrites `apm.lock.yaml`. Commit the result.

### Merge conflict markers in the lockfile

After a git merge that touched `apm.lock.yaml`, the file may still contain `<<<<<<<` / `>>>>>>>` markers. Commands that require the lockfile then report `apm.lock.yaml contains unresolved git merge conflict markers` instead of a YAML scanner error.

Resolve the conflict in the named file, or restore a known-good lockfile.
Review the repaired file against the merged `apm.yml`, then retry your original
command with the same options, including `--global`, `--frozen`, or `--dry-run`.
This applies even when the markers were copied or committed and no Git merge
is in progress.

APM leaves the conflicted bytes untouched; it does not discard or regenerate
the file. Choosing one side during manual repair retains only that side's
records. Changed or missing dependencies may resolve again on a later install,
so review the resulting pins before committing. Preview, best-effort readers,
and lockfiles invalid for other reasons keep their existing behavior.

### Lockfile written by a newer APM

`apm.lock.yaml` records the APM version that wrote it in `apm_version`. From
APM 0.39.2, a lockfile written by a newer APM in a format your APM reads
(`lockfile_version`) is not an error: every command prints one warning on
stderr and runs, and a rewrite keeps the fields your APM does not know.

```text
[!] apm.lock.yaml was written by APM 0.40.0, newer than this APM 0.39.2. Its format (lockfile_version 4) is supported, so APM continues and keeps fields it does not know. Upgrade when convenient: apm self-update
```

`apm audit --ci` is the exception: it fails with exit 1 when the newer APM
wrote fields your APM does not know, and names them. Upgrade APM in CI.

APM 0.37.0 to 0.39.1 refuse any lockfile written by a newer APM; upgrade
them as [Upgrade order](../../reference/compatibility/#upgrade-order)
describes. A lockfile whose `apm_version` or `lockfile_version`
appears twice is refused: restore it from version control. From 0.39.2, an
`apm_version` that is not a valid APM version only warns; the next rewrite
stamps the running APM. See [Compatibility](../../reference/compatibility/).

`apm install <bundle>` warns, but still installs, when the bundle's embedded
`apm.lock.yaml` was written by a newer APM; the warning names both versions.

### Unsupported lockfile format

APM refuses an unsupported lockfile format, an unknown deployment `kind`, or
an unknown value in a known field before it changes any file, and exits 1:

```text
[x] Unsupported lockfile version '5'; supported versions: 1, 2, 3, 4. Run 'apm self-update' to install an APM release that reads lockfile version '5'.
```

Upgrade APM and retry. Do not move the lockfile aside: it holds data a newer
APM recorded.

APM 0.36 and earlier also refuse a lockfile that APM 0.37 promoted to
`lockfile_version: "4"` (hash framing hardening):

```text
Unsupported lockfile version '4'; supported versions: ...
```

Upgrade APM to 0.37 or later everywhere that lockfile is installed, CI included.

### Drifted refs

To force re-resolution to the latest version or Git ref allowed by `apm.yml`:

```bash
apm update
```

`apm update` (or `apm install --refresh`) moves pins forward; a bare `apm install` keeps existing pins where they are still satisfiable.

### Detecting drift in CI

The CI gate compares the deployed tree against what the lockfile says should be there:

```bash
apm audit --ci
```

A non-zero exit means the working tree has diverged from `apm.lock.yaml` -- either re-run `apm install` to restore parity, or commit the new lockfile if the drift was intentional.

A fresh project clone can run `apm audit --ci` without `apm_modules/` when its
manifest, lockfile, and local dependency sources are available. Replay stays
in scratch space; missing or modified managed files still fail their checks.
Windows long and native 8.3 paths to the same project are equivalent. A
missing sibling local source is not a global installation: restore that
source at its declared path. The `apm install --global` recovery instruction
applies when auditing the actual user metadata workspace with missing modules.

For the full flag list see [`apm install`](../../reference/cli/install/).

## 4. Cache problems

APM uses a content-addressed cache for git clones and HTTP downloads. Corrupt or stale entries usually surface as checksum mismatches or "object not found" errors mid-install.

### Diagnose

```bash
apm cache info
```

Reports the cache root, git-repo count, checkout count, HTTP entry count, and total size on disk.

### Recover

Bypass the cache and re-resolve refs for a single run:

```bash
apm install --refresh
```

This re-fetches every dependency from upstream and rewrites cache entries. It also revalidates each marketplace it reads and fails, rather than using cached marketplace data, when one is unreachable; a plain `apm install` keeps using the cache.

Disable the cache entirely (read and write) for one invocation:

```bash
APM_NO_CACHE=1 apm install
```

Wipe the cache when entries are demonstrably corrupt:

```bash
apm cache clean
```

Or drop only stale entries:

```bash
apm cache prune --days 30
```

See [`apm cache`](../../reference/cli/cache/) for the full subcommand reference.

## 5. Partial install recovery

`apm install` is designed to be re-run safely. If a previous invocation died mid-flight (Ctrl-C, OOM, network drop), run it again unless it reported incomplete recovery; in that case, inspect the retained paths as described below first:

```bash
apm install
```

The cache short-circuits already-downloaded packages and the integrate phase overwrites partially-deployed files.

A failed install does not remove files it already deployed to harness directories such as `.claude/agents/`, and `apm.lock.yaml` does not track them. APM lists those paths in the failure output. Remove them, or re-run `apm install` (`apm install -g` for user scope); add `--force` if the re-run skips them as not managed by APM.

Ctrl+C or a SIGTERM (for example a cancelled CI job) that arrives before `apm.lock.yaml` is written rolls back `apm.yml` and `apm_modules/` staging and stops running lifecycle scripts before APM exits. Once the lockfile is written, neither rolls anything back: APM finishes the install so `apm.yml`, the lockfile and the deployed files agree, starts no further post-install script, and then exits as interrupted. A second Ctrl+C or SIGTERM stops it immediately.

After an install is killed, every other command that reads the project exits
without changing anything until you finish that install; `apm audit` reports it and
exits 1. The message names the command that finishes it: the interrupted
`apm install <package>` or `apm update`, or `apm install` (`apm install -g` for
user scope). If the kill left a record APM cannot read, that `apm install` sets
it aside (kept, never deleted) and finishes.

If resolution rejects a cyclic dependency graph, fix the package manifests and run `apm install` again. APM rolls back only the package snapshots staged by the rejected resolution, so no manual `apm_modules/` deletion is required.

If an MCP command names `.apm-resolution-staging`, upgrade to a release that
contains the staging-path fix and retry the same `apm install` command once. If
the reference or refusal repeats, stop and report the redacted error plus the
named MCP entry. Do not edit package files, delete the lockfile, or use
`--refresh` or `--force` solely to repair this path; those actions can move pins
or bypass unrelated protections.

If files in `apm_modules/` or under target harness directories look corrupt, force a fresh deploy by combining cache bypass with overwrite:

```bash
apm install --refresh --force
```

`--force` overwrites locally-authored files on collision **and** bypasses the security scan's critical-finding block -- use it only after you've inspected the diff. See [`apm install`](../../reference/cli/install/#policy-and-trust).

To wipe everything and start clean, first save any user changes and recovery
backups you need. Do not use this reset when APM reports an incomplete rollback:

```bash
rm -rf apm_modules/
apm cache clean
apm install
```

### Roll back a user-scope change

Your user manifest is usually not in git, so each `apm install -g`, `apm update -g` or `apm uninstall -g` that changes the
user lockfile keeps the `apm.yml` and `apm.lock.yaml` it started from in
`~/.apm/previous/` (under `$APM_HOME` when set). To undo the last change:

```bash
cp ~/.apm/previous/apm.yml ~/.apm/previous/apm.lock.yaml ~/.apm/
apm install -g
```

APM keeps one previous pair, and only from a command that succeeded.

### Windows file locks and incomplete recovery

`WinError 5` (access denied) or `WinError 32` (sharing violation) during
activation does not mean the destination parent is missing. APM downloads and
validates a candidate before replacing the installed package. Activation and
its restore are retried with a short bounded backoff (about 3 seconds), so a
brief hold by a scanner or indexer clears without failing the install. If the
denial persists, APM attempts to restore the prior package and manifest without
changing the locked dependency pins.

Close editors, terminals, or other programs holding the named paths, then retry
the same command. Do not elevate APM, change ACLs, disable security controls, or
use `--force` to bypass an OS denial. A persistent denial still fails.

If restoration or cleanup also fails, APM reports those errors and retained
recovery paths alongside the original failure. The prior package may be in
`.apm-resolution-staging/<session>/backups/`, **not active at its usual path**.
Recovery of overlapping parent and child packages is deferred after an
obstruction so their backups remain recoverable; unrelated packages can still
be restored.
Preserve that directory, inspect its contents, and recover needed prior data
before retrying. Do not delete the entire staging directory: unknown, legacy,
active, and prior-backup roots can belong to another install or contain the
only recoverable copy. Include the original and recovery errors when reporting
an unresolved failure.

Cleanup after a committed install is different: a warning about committed
staging leaves the validated new package active; it does not roll back to a
partially deleted backup.

## 6. Verbose diagnostics

When the above doesn't pinpoint the failure, raise the noise floor:

```bash
apm install --verbose
```

Shows per-file paths, the auth source picked for each host, cache hits and misses, and full error context in the diagnostic summary.

For low-level download, file-op, and clone-cache traces:

```bash
APM_DEBUG=1 apm install --verbose
```

Combine the two to capture the maximum signal in a single run. Pipe to a file before sharing:

```bash
APM_DEBUG=1 apm install --verbose 2>&1 | tee install.log
```

If you file an issue, attach `install.log`, the relevant `apm.yml` and `apm.lock.yaml`, and the output of `apm cache info`.

## 7. Windows Defender flags the APM binary

**Symptom:** Windows Defender (or another enterprise AV) quarantines or removes
the APM executable with a detection such as `Trojan:Script/Wacatac.H!ml` or a
similar generic ML-based heuristic name.

**Why it happens:** PyInstaller-packed binaries use a self-extracting-archive
bootloader pattern that triggers ML-based AV heuristics, particularly on
unsigned executables. This is a false positive -- the APM binary contains no
malicious code.

**Long-term fix:** Recent APM releases ship with Authenticode code signatures.
Signed binaries carry a trusted publisher identity and do not trigger these
heuristics. Upgrade to the latest release.

**Workarounds for older releases or enterprise policies that block new
downloads:**

1. **Add a Defender exclusion for the install directory** (PowerShell, admin):

   ```powershell
   Add-MpPreference -ExclusionPath "$env:LOCALAPPDATA\Programs\apm"
   ```

   Remove the exclusion once you have upgraded to a signed release:

   ```powershell
   Remove-MpPreference -ExclusionPath "$env:LOCALAPPDATA\Programs\apm"
   ```

2. **Install via pip** -- the PyPI package (`apm-cli`) is a pure Python wheel
   and is not affected by PE-level AV heuristics:

   ```bash
   pip install apm-cli
   apm --version
   ```

   Requires Python 3.11+. See [pip install](../../getting-started/installation/#install-the-cli).

3. **Submit the binary to Microsoft** if your organisation needs the detection
   cleared for an older release: use the
   [Microsoft Security Intelligence submission portal](https://www.microsoft.com/en-us/wdsi/filesubmission)
   and select "Incorrect detection (False positive)" with the quarantined file.

## 8. Known issues on Windows

### A package hook does not run after `apm install -g`

**Symptom:** after `apm install -g`, a hook from a package never runs. Under
Git Bash it can fail with status 127. In PowerShell it can fail when your home
folder name contains a space, such as `C:\Users\John Doe`.

**Why it happens:** at user scope APM writes the hook's script path as a full
Windows path under your home folder. If the package's hook command leaves that
path unquoted, Git Bash can drop its backslashes and PowerShell can split it at
the space.

**Workaround:** the package author quotes the script path in the hook command,
as described in [Hooks and commands](../../producer/write-primitives/#hooks-and-commands),
and publishes the package again. Then run `apm update -g` to take the new
version; if your user `apm.yml` pins the package to a ref without the fix,
raise that pin first.

Until the package is fixed, you can edit the hook APM wrote. In `~/.copilot/hooks/<package>-hooks.json` (GitHub Copilot) or `~/.claude/settings.json` (Claude Code, the entry with `"shell": "powershell"`), change the command so it starts with the call operator and a quoted path, for example `& "C:\Users\John Doe\.copilot\hooks\scripts\my-hooks\check.ps1"` (Claude Code: `& "C:\Users\John Doe\.claude\hooks\my-hooks\check.ps1"`). APM keeps your edit. Undo it before you run `apm update -g` for the fixed package. If you don't, for GitHub Copilot the update stops with an error, and for Claude Code APM keeps your edited entry, adds the package's entry next to it and prints a warning, so both run until you remove your edited entry.

### `apm uninstall -g` of a local bundle stops because of a hook of your own

**Symptom:** `apm uninstall -g <bundle>`, for a bundle installed from a path,
stops with "could not all be removed", exits `1` and changes nothing. A hook of your own in the same hook
file runs a command with a backslash path, such as `C:\tools\lint.exe`.

**Workaround:** write that path with forward slashes (`C:/tools/lint.exe`),
which Windows accepts, then run `apm uninstall -g <bundle>` again.
