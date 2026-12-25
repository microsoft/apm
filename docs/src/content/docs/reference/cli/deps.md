---
title: apm deps
description: Inspect, update, and clean installed APM dependencies.
sidebar:
  order: 23
---

Inspect, update, and clean dependencies that `apm install` placed under `apm_modules/`. `apm deps` is a command group; every action lives in a subcommand.

## Synopsis

```bash
apm deps SUBCOMMAND [OPTIONS]
```

## Description

`apm deps` is the read-and-maintenance counterpart to [`apm install`](../install/). It reads `apm.lock.yaml` and the `apm_modules/` tree to show what is installed, refresh git refs, or remove the tree entirely. It does not add new packages -- use `apm install <package>` for that.

All subcommands operate on the project scope (`./apm_modules/`) by default. Pass `-g` / `--global` where supported to operate on `$APM_HOME/apm_modules/` (default `~/.apm/apm_modules/`). Target files do not move; see the [`APM_HOME` path contract](../../environment-variables/#apm_home-path-contract).

## Subcommands

| Subcommand | Purpose |
|---|---|
| `list` | List installed dependencies with per-primitive counts. |
| `tree` | Render the dependency graph as a tree. |
| `info PACKAGE` | Show detailed metadata for one installed package. |
| `why PACKAGE` | Explain why a transitive dependency is installed (analogue of `npm why`). |
| `update [PACKAGES...]` | Re-resolve git refs and reinstall. |
| `clean` | Remove the entire `apm_modules/` directory. |

### `apm deps list`

List every installed dependency recorded by the manifest or lockfile and the
primitive counts each one contributes. Manifests embedded anywhere inside an
installed package's source tree are parent-owned content, not separate
dependencies. Real lockfile-resolved dependencies install at their own package
roots and remain visible regardless of graph depth.

Packages on a non-default host are listed by their host-qualified key, such as
`gitlab.example.com/org/repo`, the key `apm deps tree` shows and
`apm uninstall` accepts. The Source column follows the declared or locked host
type, so a self-hosted GitLab declared with `type: gitlab` shows `gitlab`, and a
host APM does not recognize as GitHub, GitLab or Azure DevOps shows `git`.

Orphan status uses the same selection as [`apm prune`](../prune/). Skills
bundled inside a declared package, such as a whole-repository skill bundle,
belong to that package and are not orphans, including after a GitHub
owner/repository casing change. A real package installed above a declared
subdirectory dependency is still reported, although `apm prune` keeps it
because it contains that dependency.

Declared or locked aliases are found at `apm_modules/<alias>` and displayed
under their logical dependency identity. The selected project or user store
remains authoritative; listing does not search another store to fill a gap.

Local dependencies are shown as portable `_local/<name>` keys rather than
machine-specific absolute paths. For a direct local declaration with matching
`apm.lock.yaml` metadata, copy that key into `apm uninstall` (with `-g` for user
scope). Without a lockfile, use the exact path from the manifest. Transitive
local dependencies are removed through their declaring parent. If more than one
declared local path has the same name, `apm uninstall` reports an ambiguity and
changes nothing; use one exact path already declared in `apm.yml`.

```bash
apm deps list [OPTIONS]
```

| Option | Description |
|---|---|
| `-g, --global` | List user-scope dependencies under `$APM_HOME` (default `~/.apm`) instead of the project. |
| `--all` | Show both project and user-scope dependencies. |
| `--insecure` | Show only dependencies locked to `http://` sources. Adds an `Origin` column distinguishing `direct` declarations from `via <parent>` transitive pulls. |
| `-f, --format [text\|json]` | Output format. Default `text`. `json` writes one versioned document to stdout; see [JSON output](#json-output). |

The listing also reports what each package declares and where it was deployed.
It never fetches registries, connects to servers or runs package content, and
neither column says whether a server is healthy or authenticated.

| Column | Meaning |
|---|---|
| `MCPs` | Number of MCP servers the package declares, read the way install reads them: its `apm.yml` (for a Claude or marketplace plugin, the manifest install generates from `mcpServers` / `.mcp.json`), or a native Agent Plugin's MCP resource. `0` means none; `?` means the package could not be inspected. The count is per package, not per target. |
| `Targets` | The targets recorded for the package in the listed scope's `apm.lock.yaml`, such as `claude, codex`. A project and a user install of one package can differ. |

`Targets` comes only from what `apm.lock.yaml` records, never from the
configured targets or from directory names: the recorded deployments, and for
a package installed whole as a native plugin, the targets its `native_plugin`
record says APM enabled it in (the plugin carries its own MCP and LSP servers,
so they count for those targets). MCP servers are recorded for the whole scope;
a server counts for the package `mcp_config_provenance` names as its declarer,
when exactly one dependency has that name.

| Value | Meaning |
|---|---|
| `claude, codex` | Every recorded deployment names a target. |
| `claude, codex*` | Some deployments cannot be attributed to a target: legacy records, MCP or LSP servers without package-owned deployment records, or MCP definitions that could not be read. |
| `ambiguous` | Deployments are recorded, but none names a target (legacy records). |
| `unknown` | Nothing can be attributed: an older lockfile with no recorded deployments, a package missing from the lockfile, or deployable content with no attributable record. An MCP-only package shows `unknown` when no record or provenance names it. |
| `-` | Nothing to deploy and nothing recorded. |

Under the table, one line names the causes behind the `*` cells, and each
`unknown` or `ambiguous` row gets its own line saying why, for example
`Targets for acme/servers are unknown: MCP servers recorded for the whole scope.`

A deployment shared by several packages is credited to each. A directory shared
by several targets, such as `.agents/skills` (Codex, agent-skills and
Antigravity), is never read as a target: a row counts only for the target
recorded on it, and a shared-directory row recorded without a target stays
unattributed.

#### JSON output

`apm deps list --format json` writes one document to stdout, with the same
envelope as `apm list -f json` (`schema_version` `1`, `command` `deps list`,
`apm_version`, `ok`) and the inventory under `data`. Warnings stay on stderr.
`--all` reports both scopes in one document, each under its own `scope`.

```json
{
  "schema_version": 1, "command": "deps list", "apm_version": "1.0.0", "ok": true,
  "data": {
    "filters": {"insecure": false},
    "complete": true,
    "scopes": [{
      "scope": "project",
      "installed": true,
      "packages": [{
        "name": "acme/tools", "version": "1.0.0", "source": "github",
        "orphaned": false, "insecure": false, "insecure_via": null,
        "primitives": {"prompts": 0, "instructions": 1, "agents": 0, "skills": 2, "hooks": 0},
        "mcp_servers": 0,
        "targets": {"evidence": "known", "names": ["claude"], "notes": []}
      }],
      "orphaned": [],
      "uninspected": []
    }]
  }
}
```

`name` is the key `apm uninstall` accepts. `version` is `null` when the package
manifest declares none. `installed` is `false` when `apm_modules/` does not
exist. `mcp_servers` is `null` where the table shows `?`. `targets.evidence`
is `known`, `partial` (the `*` cells, with `notes` naming the causes),
`ambiguous` or `unavailable` (`unknown` in the table, with `notes` naming why). `uninspected` lists
packages that could not be read, and `complete` is `false` when any scope has
one. Installed paths are not reported. A handled failure prints a document with
`ok: false` and an `errors` list, and exits `1`.

### `apm deps tree`

Render the complete dependency graph as a hierarchical tree, following
`resolved_by` relationships at every lockfile depth. When sibling
subdirectory packages from one repository share a `resolved_by` value, each
child is placed under the sibling whose installed `apm.yml` declares it; a
child that no single parent declares is listed as `could not place in tree`.
When no lockfile is
present, the command falls back to a scan of `apm_modules/` and ignores
parent-owned manifests embedded inside an installed package. Circular
relationships are marked `(circular)` at the repeated ancestor and do not
prevent other branches from rendering.

```bash
apm deps tree [OPTIONS]
```

| Option | Description |
|---|---|
| `-g, --global` | Show the user-scope tree under `$APM_HOME` (default `~/.apm`). |

### `apm deps info`

Show detailed information about one installed package: manifest metadata, primitive inventory, and source. Equivalent to [`apm view PACKAGE`](../view/) for installed packages; prefer `apm view` in new scripts.

```bash
apm deps info PACKAGE
```

| Argument | Description |
|---|---|
| `PACKAGE` | Name of an installed package under `apm_modules/`. Required. |

### `apm deps why`

Explain why a transitive dependency is installed, by walking the lockfile's `resolved_by` chain from the queried package back to the user's direct declaration in `apm.yml`. Subdirectory packages appear by their full path. The walk uses the lockfile alone, so it does not consult installed manifests to tell same-repository siblings apart. The APM analogue of `npm why` / `yarn why` / `cargo tree -i`.

```bash
apm deps why PACKAGE [OPTIONS]
```

| Argument | Description |
|---|---|
| `PACKAGE` | The installed package to explain. Accepts the lockfile key (`owner/repo`, or `host/owner/repo` for non-GitHub hosts) or the bare repo name when unambiguous. URLs are not normalized. |

| Option | Description |
|---|---|
| `-g, --global` | Read `$APM_HOME/apm.lock.yaml` (default `~/.apm/apm.lock.yaml`) instead of the project lockfile. |
| `--json` | Emit a machine-readable JSON document to stdout. All logs and error payloads are routed to stderr so `apm deps why pkg --json \| jq` is safe. The document and each error payload carry `schema_version` (`1`). `version` is the package version, else the lockfile ref (a credential-shaped `key=value` ref prints as `key=********`; read `apm.lock.yaml` for the exact ref), else the commit. |

Exit codes: `0` on success, `1` when the package is not installed or the query matches multiple packages, `2` when no lockfile exists.

### `apm deps update`

:::caution[Deprecated]
`apm deps update` is deprecated in favor of [`apm update`](../update/), which supports `-g/--global`, `[PACKAGES...]`, `--force`, `--parallel-downloads`, `--target`, and `--legacy-skill-paths` (or `APM_LEGACY_SKILL_PATHS`), plus an interactive plan, `--dry-run`, and `--yes`. `apm deps update` keeps working for one release and is removed in the next breaking release.
:::

Re-resolve git references for installed dependencies (direct and transitive), download updated content, re-integrate primitives, and regenerate `apm.lock.yaml`.

```bash
apm deps update [PACKAGES...] [OPTIONS]
```

| Argument | Description |
|---|---|
| `PACKAGES...` | Optional. One or more packages to update. Omit to update everything. |

| Option | Description |
|---|---|
| `-v, --verbose` | Show detailed update information. |
| `--force` | Overwrite locally-authored files on collision. |
| `-t, --target` | Force deployment to specific targets. Comma-separated. Values: `agent-skills`, `all`, `antigravity`, `claude`, `codex`, `copilot`, `cursor`, `gemini`, `grok-bot`, `grok-build`, `hermes`, `intellij`, `kiro`, `opencode`, `pi`, `windsurf`. Aliases: `agy` for `antigravity`; `vscode` is a deprecated alias of `copilot` and warns. `--target agents` was removed in v1.0.0; use `copilot`. Experimental targets (`copilot-app`, `copilot-cowork`, `grok-cloud`, `openclaw`) are also accepted when their feature flags are enabled. `all` excludes `agent-skills`, `antigravity`, `grok-bot`, `hermes`, experimental targets, and `intellij`. |
| `--parallel-downloads N` | Max concurrent downloads. Default `4`. `0` disables parallelism. |
| `-g, --global` | Update user-scope dependencies under `$APM_HOME` (default `~/.apm`). |
| `--legacy-skill-paths` | Deploy skill files to per-client paths (`.cursor/skills/`, etc.) instead of the shared `.agents/skills/` directory. Env: `APM_LEGACY_SKILL_PATHS=1`. |

`apm deps update` runs the install pipeline and is gated by org `apm-policy.yml`. There is no `--no-policy` flag; the only escape hatch is `APM_POLICY_DISABLE=1` for the shell session.

Like `apm update`, it refuses an unsupported lockfile format before changing anything and says how to upgrade; see [Compatibility](../../compatibility/).

### `apm deps clean`

Remove the entire project `apm_modules/` directory. Does not touch `apm.yml` or `apm.lock.yaml`.

If `apm_modules` is a symlink, the command exits with status 1 before prompting.
It shows where the link points and prints a command to remove only the link, leaving its target untouched.

```bash
apm deps clean [OPTIONS]
```

| Option | Description |
|---|---|
| `--dry-run` | Show what would be removed without removing. |
| `-y, --yes` | Skip the confirmation prompt (for CI and scripts). |

## Examples

List project dependencies:

```bash
apm deps list
```

Sample output:

```
 Package             Version  Source  Prompts  Instructions  Agents  Skills  Hooks
 compliance-rules    1.0.0    github  2        1             -       1       -
 design-guidelines   1.0.0    github  -        1             1       -       -
 _local/review-kit   0.4.0    local   1        2             -       -       -
```

Show only insecure (HTTP-locked) dependencies and their origin:

```bash
apm deps list --insecure
```

Render the tree:

```bash
apm deps tree
```

```
my-project (local)
+-- compliance-rules@1.0.0
|   +-- 1 instruction, 1 skill
+-- design-guidelines@1.0.0
    +-- 1 instruction, 1 agent
```

Inspect one installed package:

```bash
apm deps info compliance-rules
```

Update everything:

```bash
apm deps update
```

Update specific packages with verbose output:

```bash
apm deps update org/pkg-a org/pkg-b --verbose
```

Preview a clean, then run it non-interactively:

```bash
apm deps clean --dry-run
apm deps clean --yes
```

## Related

- [`apm install`](../install/) -- add packages and run the install pipeline.
- [`apm uninstall`](../uninstall/) -- remove a single package and its deployed files.
- [`apm outdated`](../outdated/) -- check remotes for newer versions without modifying anything.
- [Lockfile spec](../../lockfile-spec/) -- structure of `apm.lock.yaml` that `apm deps` reads.
