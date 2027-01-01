---
title: Common Errors
description: Catalog of the most-hit APM errors with one-line cause and fix per entry.
sidebar:
  order: 1
---

Each entry shows the error string APM prints, its cause, and the shortest fix, grouped by surface: install, compile, audit, run, and auth/network.

## Install

### `No apm.yml found`

```
[x] No apm.yml found
[i] Run 'apm init --yes' to create apm.yml, or 'apm install <org/repo>' to create apm.yml with that package.
```

Cause: APM was invoked in a directory with no manifest, or the manifest has a different name.

Fix: run `apm init` to scaffold a manifest, or `cd` into the project that owns the `apm.yml`.

See also: [`apm init` reference](../../reference/cli/init/)

### `[!] apm.yml uses the deprecated 'target:' key`

```
[!] apm.yml uses the deprecated 'target:' key; 'target:' will be removed in v2.0.0 or later (not before 2027-02-17) in favor of 'targets:'. Replace 'target: claude,copilot' with 'targets: [claude, copilot]'.
```

Cause: the project `apm.yml` (or `~/.apm/apm.yml`) declares the singular `target:` key. It still works, prints once per run on stderr, and does not change the exit code.

Fix: make the replacement the warning prints and commit it. It deploys the same files. If the warning says `targets:` has no exact equivalent (for example `target: intellij`), write a `targets:` list of the targets you use and pass `--target intellij` to `apm install`.

See also: [Manifest schema: targets](../../reference/manifest-schema/#36-target-and-targets)

### `` [!] apm.yml: replace `vscode` with `copilot` ``

```
[!] apm.yml: replace `vscode` with `copilot` in 'targets:'; `vscode` is deprecated and will be removed in a future release.
```

Cause: the project `apm.yml` or `~/.apm/apm.yml` uses `vscode` under `targets:` or a dependency's `targets:` (under `target:`, the `target:` warning above covers it). `--target vscode` and `--runtime vscode` print the same warning prefixed with the flag (`--target: replace ...`). `vscode` selects exactly what `copilot` selects; the exit code does not change.

Fix: replace `vscode` with `copilot`.

### `[!] Kept MCP server '<name>' in .github/mcp.json`

```
[!] Kept MCP server 'my-server' in .github/mcp.json because it was changed after APM wrote it. Copilot now uses the 'my-server' in .mcp.json, which APM writes from apm.yml; put your changes in apm.yml and delete this entry.
```

Cause: Copilot project MCP servers now live in the root `.mcp.json`, which takes precedence over `.github/mcp.json`. On upgrade, `apm install` moves the entries an older APM wrote to `.github/mcp.json` or `.vscode/mcp.json`; entries you edited stay put, but Copilot now uses the `.mcp.json` copy.

Fix: move your changes into the server's declaration in `apm.yml`, run `apm install`, and delete the entry from the named file.

See also: [Install MCP servers: Copilot project file](../../consumer/install-mcp-servers/#how-targets-gates-which-configs-get-written)

### `<path>/apm.yml uses the YAML anchor '&<name>' on line <n>`

```
[x] /home/me/project/apm.yml uses the YAML anchor '&shared' on line 4. apm.yml must not use YAML anchors (&name) or aliases (*name). Write the value out in full wherever it is used, then retry.
```

Cause: `apm.yml` defines a YAML anchor (`&name`) or reuses one with an alias (`*name`), including `<<: *name` merge keys. OpenAPM manifests forbid both, so `apm install`, `apm compile`, `apm audit`, `apm init` and every other command that reads the manifest refuse it before changing any file. The message names the file and the first offending line; the same error reports an alias as `YAML alias '*<name>'`.

Fix: delete the `&name` marker and replace each `*name` with a copy of the value it pointed to, then re-run the command.

See also: [Manifest schema](../../reference/manifest-schema/)

### `'intellij' is an IDE, not a target, so apm.yml cannot record it`

```
[x] 'intellij' is an IDE, not a target, so apm.yml cannot record it. Use '--target copilot' for GitHub Copilot in JetBrains IDEs; once apm.yml exists, '--target intellij' writes JetBrains MCP config.
[i] Nothing was written.
```

Cause: a command that creates or rewrites `apm.yml` (`apm init --target`, or `apm install <pkg> --target` / `apm install -g --mcp NAME --target` with no manifest yet) was given `intellij`. `intellij` selects JetBrains Copilot's user-scope MCP config; it is not a `targets:` value, so APM stops before writing anything.

Fix: use `--target copilot` for GitHub Copilot in JetBrains IDEs. To also write JetBrains MCP config, create `apm.yml` first (`apm init`), then run `apm install --mcp NAME --target intellij`.

See also: [`apm install`](../../reference/cli/install/)

### `lockfile not found at <path>; run 'apm install' to generate it`

```
lockfile not found at apm.lock.yaml; run 'apm install' to generate it
```

Cause: a command that needs a resolved dependency graph (drift check, audit, compile against lockfile) ran before the project had ever been installed.

Fix: run `apm install` once to produce `apm.lock.yaml`, then re-run the original command.

See also: [Install failures](../install-failures/), [Lockfile specification](../../reference/lockfile-spec/)

### `<pkg>: not found in lockfile`

(message similar to)

```
<owner>/<repo>: not found in lockfile
1 ref mismatch -- run 'apm install' to update lockfile
```

Cause: a dependency exists in `apm.yml` but has no entry in `apm.lock.yaml`. Most often hit in CI when the lockfile was not regenerated after editing the manifest.

Fix: run `apm install` locally to refresh `apm.lock.yaml` and commit the result. Do not hand-edit the lockfile. If the lockfile also holds a direct entry `apm.yml` does not declare (for example, a dependency's source was rewritten), the hint names `apm update` instead, which re-resolves every dependency from `apm.yml`.

See also: [Install failures](../install-failures/), [Lockfile specification](../../reference/lockfile-spec/)

### `<pkg>: manifest ref '<ref>' != lockfile ref '<ref>'`

```
<owner>/<repo>: manifest ref 'v2' != lockfile ref 'v1'
N ref mismatches -- run 'apm install' to update lockfile
```

Cause: the version or ref pinned in `apm.yml` was changed without re-running install. The lockfile is stale.

Fix: run `apm install` and commit the updated `apm.lock.yaml`.

See also: [Install failures](../install-failures/)

### `<pkg>: id '<id>' is recorded as '<id>' + path '<path>'`

```
acme/team/skills: id 'acme/team/skills' is recorded as 'acme/team' + path 'skills'
```

Cause: `apm.yml` and `apm.lock.yaml` split a registry id differently. `id: acme/team/skills` and `id: acme/team` with `path: skills` are two different packages, even at the same version. `apm audit --ci` and `apm install --frozen` print this line, in either direction.

Fix: check that `apm.yml` names the package you mean, then run `apm install` (`apm install --no-frozen` in CI) and commit the updated `apm.lock.yaml`.

See also: [Registries](../../reference/registries/)

### `Drift detected: N file(s)`

```
[!] Drift detected: N file(s)
[i] Move the edited files aside, then run 'apm install' to restore the locked content.
```

When some files are missing or unrecorded instead, APM prints `Run 'apm install' to re-sync deployed files with the lockfile.`

Cause: deployed primitive files in the project differ from the content recorded in `apm.lock.yaml`. Either the files were edited locally, or the lockfile was updated without re-running install.

Fix: for missing or unrecorded files, run `apm install`. Plain `apm install` can keep a local edit to a managed file, so for `modified` files move them aside, rerun `apm install`, and commit the result. Files a local bundle deployed (shown as `[local-bundle]`) come back only from the bundle: delete them and rerun `apm install <bundle-path>`. If the local edits were intentional, vendor them into the source package or a local override before re-installing.

For `unmanaged-conflict`, the file is yours, not a managed edit: install skipped
it (or refused the skill plan). Rename the conflicting local file or skill, or
choose a valid existing skill/target selection, first. Audit does not adopt,
overwrite, or delete the local file.

See also: [Install failures](../install-failures/)

### `<path> could not be read` or `<path> could not be listed`

APM could not read a file or list a directory while verifying a package. It stops rather than skipping the path. This does not mean the bytes differ from the commit.

Check the operating system error next to the path, restore access and retry the install. On Windows, verification uses extended-length paths even when staging takes the path past 260 characters.

### `Content hash mismatch for <pkg>: expected <a>, got <b>`

```
[x] Content hash mismatch for <owner>/<repo>: expected <sha>, got <sha>.
The downloaded content differs from the lockfile record. This may
indicate a supply-chain attack. If the package copies changed, run
'apm cache clean --yes' to discard the cached package copies, then retry.
If <project>/apm.lock.yaml changed, restore <project>/apm.lock.yaml from
version control (for example 'git checkout -- <project>/apm.lock.yaml'), then
run 'apm install' to verify the dependency against the committed lockfile.
```

`apm install`, `apm install --frozen`, `apm audit --ci` and `apm update` refuse the same way, so `apm update` with no ref change still fails closed. At user scope the hint names `$APM_HOME/apm.lock.yaml` and `apm install -g`.

Cause: the bytes APM downloaded for a locked dependency do not match the `content_hash` recorded in `apm.lock.yaml`. Usually a force-pushed tag, a mutated branch, or a tampered mirror. Older APM versions on Windows also recorded CRLF hashes when Git's host settings (`core.autocrlf=true`, or `core.eol`, which defaults to CRLF on Windows, for `.gitattributes` `text=auto` files) expanded LF-committed files. Current APM pins `core.autocrlf=false` and `core.eol=lf` on its dependency checkouts and rematerializes older cache shards, but `--frozen` cannot rewrite a lockfile that already stored that CRLF hash.

Fix: a same-commit mismatch means a local copy or the lockfile changed, so restore, never edit: run `apm cache clean --yes` and retry, or restore `apm.lock.yaml` from version control and run `apm install`. APM never asks you to edit or delete lockfile entries. `apm update` does not accept new content for an unchanged commit (see [`apm update`](../../reference/cli/update/)). For a package that depends on its own subfolder (`- path: ./plugins/sub`), the hint instead says to remove that package's folder under `apm_modules/` and run `apm install`: the folder holds both packages, so both are fetched again.

See also: [Install failures](../install-failures/), [Lockfile specification](../../reference/lockfile-spec/)

### `Install blocked by org policy -- see violations above`

```
[x] Install blocked by org policy -- see violations above. Remove or replace the blocked dependencies in apm.yml (run 'apm policy status' to see the active policy), then re-run the install.
```

Cause: an org-level policy (compilation target, dependency allowlist, security baseline) rejected one or more dependencies. The per-violation lines printed above this message identify the offending packages and rules.

Fix: read the violations above the summary line, remove or replace the offending packages, or update org policy if the rule is wrong.

See also: [Policy debugging](../../enterprise/apm-policy/#debug-a-policy-failure)

### `from unapproved host(s): <host>`

(message similar to)

```
[x] Re-run with --allow-insecure-host <host> to allow transitive HTTP dependencies from unapproved host(s): <host>.
```

Cause: a transitive dependency uses an `http://` URL on a host you have not approved for this install.

Fix: switch the dependency to HTTPS, or, if you trust the host, re-run with `--allow-insecure-host <host>` (repeat per host). Do not bypass this check in CI.

See also: [Policy debugging](../../enterprise/apm-policy/#debug-a-policy-failure)

### `Race condition: concurrent checkout failed integrity for <url> @ <sha>`

```
Race condition: concurrent checkout failed integrity for <url> @ <sha>
```

Cause: two `apm install` processes raced on the same cache shard and the loser's integrity check failed. The cache shard lock is per-shard with a 120s default timeout.

Fix: re-run `apm install`. If it reproduces, ensure only one install runs at a time per `APM_CACHE_DIR`. In CI, give each job its own cache directory.

See also: [Install failures](../install-failures/)

### `Refusing to run '<command>' on apm.lock.yaml: it was written by APM <version>`

```
Refusing to run 'apm install' on apm.lock.yaml: it was written by APM 0.39.2, newer than this APM 0.39.1. An older APM can drop or misread what a newer one recorded. Nothing was changed.
```

Cause and fix: APM 0.37.0 to 0.39.1 refuse a lockfile written by any newer APM; upgrade as [Upgrade order](../../reference/compatibility/#upgrade-order) describes.

### `Unsupported lockfile version '<N>'`

```
[x] Unsupported lockfile version '5'; supported versions: 1, 2, 3, 4. Run 'apm self-update' to install an APM release that reads lockfile version '5'.
```

Cause and fix: APM refuses an unsupported lockfile format before changing any file. Upgrade APM and retry; do not move the lockfile aside. See [Unsupported lockfile format](../install-failures/#unsupported-lockfile-format).

### `marketplace '<name>' now points at <origin>, but apm.lock.yaml recorded ...`

```
marketplace 'company' now points at <new-origin>, but apm.lock.yaml recorded 'example-plugin' from <locked-origin>. Nothing was changed. To keep the locked catalog, run: apm marketplace add <locked-origin> --name company ...
```

Cause: the alias was re-registered for a different repository than the one `apm.lock.yaml` recorded. Any command that re-resolves a locked entry through the marketplace (such as `apm update`, `apm install --refresh`, `apm install` after you change the entry in `apm.yml`, or a fresh-checkout install of a package that contributes MCP or LSP servers) refuses to switch marketplaces silently.

Fix: run the `apm marketplace add` command the message prints to restore the locked origin. To switch on purpose, follow the remove, `apm install`, re-add steps it lists. At user scope (`-g`), `~/.apm/apm.lock.yaml` is usually not under version control, so the message offers those same steps (with `~/.apm/apm.yml` and `apm install -g`) if the lockfile changed by mistake.

### `<a> and <b> are different packages that would both install to apm_modules/<path>`

```
github.com/acme/tool and gitlab.example.com/acme/tool are different packages that would both install to apm_modules/acme/tool. Remove one of them, or set 'alias:' on one so it installs to its own directory.
```

Cause: the same `owner/repo` is declared from two hosts, two dependencies share an `alias:`, or two local paths end in the same directory name (`./a/review`, `./b/review`). A transitive declaration is labelled `(required by <pkg>)`. APM stops before downloading either.

Fix: remove one declaration, or set `alias:` on one.

### `refused (dependency-confusion risk #1326): bare repo: ... on enterprise marketplace`

```
refused (dependency-confusion risk #1326): bare `repo: acme/tool` on enterprise marketplace 'corp.ghe.com' is ambiguous. Host-qualify the plugin `repo` field in marketplace.json to one of:
  - 'corp.ghe.com/acme/tool' (enterprise dep on this marketplace)
  - 'github.com/acme/tool' (declared cross-host dep on public github.com)
```

Cause: a plugin on a `*.ghe.com` marketplace declares a bare cross-repo `repo:`, which would otherwise resolve to public `github.com`. APM refuses it whenever it resolves the entry through the marketplace (CLI argument, `apm.yml` entry, transitive dependency, `apm update`), before downloading or probing the plugin repository. Rows replayed from `apm.lock.yaml` skip this check; `apm update` re-resolves them through it.

Fix: the marketplace maintainer host-qualifies `repo:` in `marketplace.json` as the message shows. Or, if the marketplace host is your GitHub host, set `GITHUB_HOST` to it: bare entries then resolve to that host and are admitted. A `default_host:` in `apm.yml` does not admit them.

### `Could not verify that marketplace '<name>' is current`

```
Could not verify that marketplace 'acme' is current: <reason>. The cached catalog was kept and nothing was changed. Retry when the catalog is reachable; a plain 'apm install' still uses the cached catalog.
```

Cause: `apm install --refresh`, `apm update`, and `apm marketplace update` revalidate each marketplace they read and fail rather than use cached data.

Fix: restore network access or credentials for the marketplace and retry.

### `--frozen: dependency selections differ from apm.lock.yaml.`

```
[x] --frozen: dependency selections differ from apm.lock.yaml.
  - selection for <owner>/<repo> changed: the skills and targets its declaring manifests request differ from apm.lock.yaml; run 'apm install' and commit apm.lock.yaml
[i] Tip: Run 'apm install --no-frozen' to record the resolved dependency selections (keeping --root DIR or --global if specified), then commit apm.lock.yaml.
```

Cause: several manifests narrow one dependency with different `skills:` or `targets:`, and `apm.lock.yaml` records another pairing (lockfiles from APM before 0.37 record the cross-product). `--frozen` refuses before deploying anything.

Fix: run `apm install --no-frozen` once and commit `apm.lock.yaml`. Plain `apm install` is frozen when `CI` is set.

### `MCP server '<name>' conflicts with the existing <runtime> connection`

```
[x] MCP server 'synthdb' conflicts with the existing claude connection in <project>/.mcp.json. Preserved that connection. Field args[0] holds a value where APM writes a package path, and APM cannot confirm it wrote it. Restore the package path APM writes (args[0]: ${CLAUDE_PROJECT_DIR:-.}/apm_modules/...) or rename or remove the connection yourself, then retry.
    --force does not take ownership of user connections.
```

Cause: an entry in `.mcp.json` (or another native MCP config) with the same name was not written by APM, or was edited after APM wrote it. `--force` does not take ownership of it. `apm install` stops before writing anything, so no primitive, MCP config or lockfile changes. It still finds the collision only when it writes the MCP config, keeping the writes that reached other targets and exiting 1, for a registry server whose configuration needs environment or runtime values it would prompt for, for a `--frozen` install of a server the lockfile records, and for a lockfile from APM 0.36 or earlier that records Copilot or VS Code servers.

Fix: restore the exact value the message names (keep the `:-.` default), or rename or remove the connection, then re-run the same install. Rotate credentials only when the hint names `apm.yml` environment references.

### `MCP server '<name>' in apm.yml uses '<VAR>'`

```
[x] MCP server 'srv' in apm.yml uses '<TOKEN>' in env.TOK; <VAR> placeholders were removed in v1.0.0. Write '${TOKEN}' instead.
```

Cause: an MCP server in your `apm.yml` still uses the `<VAR>` placeholder syntax, which was removed in v1.0.0. `apm install`, `apm update` and `apm install --mcp` stop before writing anything.

Fix: write `${TOKEN}` (or `${env:TOKEN}`) in the field the message names, then re-run the same command.

A dependency's server that uses `<VAR>` prints `[!] Held back MCP server '<name>' from package '<pkg>' ...` instead: that server is not installed or recorded, and the rest of the install proceeds. Ask the package author to switch to `${VAR}`.

### `LSP server '<name>' conflicts with the existing <runtime> entry`

```
[x] LSP server 'pyright' conflicts with the existing copilot entry in .github/lsp.json. Preserved that entry. Rename or remove the conflicting entry yourself, then retry the same install command. --force does not take ownership of user entries.
```

Cause: an LSP config (for example `.github/lsp.json`) already has a server with that name that APM did not write. APM keeps it, configures the other servers, and exits 1. An entry that already equals the package's server is kept without an error, and APM never records it as its own.

Fix: rename or remove your entry, then re-run the same install.

## Compile

### `Compilation completed but produced no output files`

Printed when compile produces zero output although the project has primitives. A project with no instructions at all prints `No instructions to compile -- nothing written.` instead, and a Claude project served by `.claude/rules/` prints only that `CLAUDE.md` was not needed.

Cause: no primitives in the project (or filtered subset) match the active target's compilation rules. Common causes: wrong `--target`, missing frontmatter, glob filter matched nothing, or org policy stripped everything.

Fix: run `apm compile --dry-run --verbose` to see what was discovered and why each primitive was skipped.

See also: [`apm compile` reference](../../reference/cli/compile/)

Target-resolution errors print with `Error:` or `[x]` in front, depending on the command.

### `No harness detected`

```
[x] No harness detected
```

Cause: the project has no harness markers (`.github/copilot-instructions.md`, `.claude/`, `.cursor/`, ...), no `targets:` block in `apm.yml`, and no targets recorded in `apm.lock.yaml`. APM no longer defaults to copilot.

Fix: run `apm targets add <harness>` to declare the team's harnesses in `apm.yml` (add `--local` for a harness only you use), or pass `--target <harness>` on the command. Run `apm targets` to list supported harnesses.

See also: [`apm targets` reference](../../reference/cli/targets/), [Targets matrix](../../reference/targets-matrix/)

### `Unknown target '<value>'`

```
Error: Unknown target '<value>'

Valid targets: claude, copilot, cursor, ...
```

Cause: the value passed to `--target` (or listed in `apm.yml` `targets:`) is not a known harness.

Fix: run `apm targets` for the canonical list. Check for typos.

See also: [`apm targets` reference](../../reference/cli/targets/), [Targets matrix](../../reference/targets-matrix/)

### `'--target agents' was removed in v1.0.0`

```
Error: '--target agents' was removed in v1.0.0: it meant 'copilot' (.github/), not '.agents/'. Use '--target copilot' for .github/ or '--target agent-skills' for .agents/skills/.
```

Cause: the `agents` alias was removed from `--target`, `--runtime` and `apm config set target`. A default saved with `apm config set target agents` is refused the same way.

Fix: use `--target copilot` for `.github/`, or `--target agent-skills` for `.agents/skills/`. For a saved default, run `apm config set target copilot`.

## Audit

### `Policy violation: <dep> -- <reason>`

```
[x] Policy violation: <owner>/<repo>@<ref> -- <reason>
```

Cause: a dependency failed an org policy check during install or audit. The reason field names the rule.

Fix: see [Policy debugging](../../enterprise/apm-policy/#debug-a-policy-failure) for resolving each rule type. For audit-only reporting, use `apm audit --format sarif` or `--format json` to feed the findings into your code-scanning pipeline.

See also: [Policy debugging](../../enterprise/apm-policy/#debug-a-policy-failure), [`apm audit` reference](../../reference/cli/audit/)

### `Policy hash mismatch from <source>: expected <a>, got <b>`

Cause: the org policy file fetched from the configured source does not match the pinned hash. Either the policy was updated upstream and the pin is stale, or the source was tampered with.

Fix: confirm the upstream change is legitimate, then update `policy.hash` in `apm.yml` to the new hash.

See also: [Policy debugging](../../enterprise/apm-policy/#debug-a-policy-failure)

## Run

### `Script or prompt '<name>' not found.`

```
Script or prompt '<name>' not found.
Available scripts in apm.yml: <list>
```

Cause: `apm run <name>` could not match `<name>` to a script in `apm.yml`, an auto-discovered prompt file, or an installable virtual package.

Fix: check the available scripts list printed under the error, or run `apm run --list` (the error's next step) to see each script and its command. The error also lists where APM looks for prompts. To install a remote prompt, use `apm install <owner>/<repo>/path/to/prompt.prompt.md`.

See also: [`apm run` reference](../../reference/cli/run/)

### `No such command '<x>'`

```
Error: No such command '<x>'.
```

Cause: standard Click error. The subcommand does not exist, or you are on an older APM version that lacks it.

Fix: run `apm --help` for the current command list. Upgrade APM if the command was added in a newer release.

See also: [Reference](../../reference/), [Troubleshooting migration](../../getting-started/coming-from/)

## Auth and network

### `GitHub API throttle for <host> (HTTP <status>)`

```
GitHub API throttle for github.com (HTTP 429)
```

Cause: GitHub conclusively throttled a virtual-file API probe. APM treats this
as unknown rather than claiming the dependency is missing. It makes one sparse
Git attempt; a later `sparse Git transport failed` message identifies a
separate Git connectivity or authorization problem.

Fix: for public repositories, retry after the GitHub quota recovers if the
sparse Git attempt also failed. For private repositories, configure the normal
GitHub credential chain (for example `GITHUB_APM_PAT`) and confirm that the
token can read the repository. A `401`, ordinary `403`, or `404` is not a
throttle and requires fixing authentication, authorization, or the dependency
path instead.

See also: [Install failures](../install-failures/), [Authentication](../../getting-started/authentication/)

### `Authentication failed for <operation> on <host>`

```
Authentication failed for <operation> on <host>.
No token available.
Set GITHUB_APM_PAT or GITHUB_TOKEN, or run 'gh auth login'.
```

Cause: the remote host rejected APM's credentials, or no credentials were available. Token resolution order for GitHub: per-org `GITHUB_APM_PAT_<ORG>`, then `GITHUB_APM_PAT`, then `GITHUB_TOKEN`, then `GH_TOKEN`, then `gh auth token`, then git credential helpers.

Fix: set `GITHUB_APM_PAT` (or run `gh auth login`) with a token that has access to the dependency's repo. For Azure DevOps, set `ADO_APM_PAT`. The diagnostic block printed under the error names the host and the resolution attempts that failed.

See also: [Install failures](../install-failures/)

### `TLS verification failed`

```
TLS verification failed -- APM uses the system trust store by default.
If you're behind a corporate proxy or firewall, make sure your
organisation's CA is installed in the OS trust store, or set
APM_EXTRA_CA_BUNDLE to a readable PEM bundle to add it while retaining
public trust. Use REQUESTS_CA_BUNDLE only to replace the complete
Requests trust set.
```

Cause: Python's TLS stack rejected the server certificate. Almost always a corporate proxy doing TLS interception with a CA that is not in the system trust store.

Fix: install the corporate CA into the OS trust store and retry. For a per-shell additive setting that retains public trust, export `APM_EXTRA_CA_BUNDLE=/path/to/corporate-ca.pem`. Use `REQUESTS_CA_BUNDLE` only when you intend to replace the complete Requests trust set; `SSL_CERT_FILE` alone is not a reliable requests override. Do not disable TLS verification.

If the hint names `APM_DISABLE_TRUSTSTORE`, `REQUESTS_CA_BUNDLE`, or `CURL_CA_BUNDLE` instead, that setting is active; follow the hint's advice for that trust mode.

See also: [SSL issues](../ssl-issues/)

### Network timeout or host unreachable

(no fixed string; surfaces as `requests` / git transport errors after a timeout)

Cause: the host is unreachable, the proxy is down, or DNS is failing.

Fix: confirm `curl -v https://<host>` works from the same shell. Check `HTTPS_PROXY` / `NO_PROXY` are set correctly. Re-run `apm install --verbose` to see which host failed and on which leg (API probe vs git fetch).

See also: [SSL issues](../ssl-issues/), [Install failures](../install-failures/)
