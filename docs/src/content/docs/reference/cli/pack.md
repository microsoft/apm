---
title: apm pack
description: Pack distributable artifacts (plugin bundle, APM bundle, or marketplace artifacts) from your APM project.
sidebar:
  order: 17
---

## Synopsis

```bash
apm pack [OPTIONS]
```

## Description

`apm pack` produces distributable artifacts from the current APM project. It reads `apm.yml` to decide what to emit:

- `dependencies:` mapping present -> a bundle (directory by default, or archive with `--archive`; see `--archive-format`). An explicit empty mapping (`dependencies: {}`) produces a bundle of the package's local content; an omitted or null `dependencies:` value does not.
- `marketplace:` block present -> selected marketplace artifacts.
- `targets:` (or deprecated singular `target:`) field containing `claude`, `copilot`, or `codex` -> ecosystem-specific `plugin.json` files.
- Both blocks present -> bundle plus selected marketplace artifacts in a single run.

The bundle is built from `apm.lock.yaml`. An enriched copy of the lockfile (per-file SHA-256 in `bundle_files`, plus `pack:` metadata) is embedded inside the bundle so `apm install <bundle>` can verify integrity at install time. A project that declares dependencies needs `apm.lock.yaml`: without it, pack exits 1 with `apm.lock.yaml not found -- run 'apm install' ...` and writes nothing. With nothing to resolve (for example `dependencies: {}` with only local primitives, or a fresh `apm plugin init` scaffold), the Claude plugin and `agent-plugin` formats pack without a lock, embedding one with an empty dependency list and the full `bundle_files` manifest. The Claude plugin format packs MCP and LSP servers declared in `apm.yml` directly, so only APM package dependencies need the lock there. `--format apm` always requires the project lockfile. A lock that lacks a dependency `apm.yml` declares still packs; pack names each omitted dependency in one `[!]` line with the `apm install` that adds it.

Bundles are target-agnostic. The consumer's project decides where files land at install time -- the bundle carries no harness binding. Flags whose scope does not match the detected outputs are silent no-ops, not errors, so the same `apm pack` invocation works in CI across projects that produce only a bundle, only a marketplace, or both.

An explicit `--marketplace=<formats>` also writes each local marketplace entry's native plugin files into its folder; see [Local entry publication](#local-entry-publication). Bare `apm pack` never does.

## Options

| Flag | Default | Description |
|---|---|---|
| `--claude-plugin` | on (no-flag default) | Select the Claude Code plugin bundle: `plugin.json` plus plugin-native subdirs (`agents/`, `skills/`, `commands/`, `instructions/`, `hooks/`). This is what `apm pack` produces with zero flags. |
| `--format plugin\|agent-plugin\|claude\|claude-plugin\|apm` | `claude-plugin` | Bundle format selector. `agent-plugin` is the sole opt-in for the portable Agent Plugins v1 bundle. `plugin` is a compatibility alias for the Claude Code plugin bundle, not for `agent-plugin`. `claude` and `claude-plugin` also select the Claude Code plugin bundle (the no-flag default). `apm` emits the legacy APM bundle layout, kept for tooling that still consumes it (e.g. `microsoft/apm-action@v1` restore mode). Passing more than one selector (`--claude-plugin`, `--format`) is a usage error. |
| `--archive` | off | Produce a `.zip` archive instead of a directory (previous default: `.tar.gz`; use `--archive-format tar.gz` for legacy CI pipelines). Bundle only. |
| `--archive-format zip\|tar.gz` | `zip` | Archive format when `--archive` is set. `zip` is natively extractable on Windows and matches the format expected by Claude Code and plugin hosts. `tar.gz` is typically smaller for text-heavy bundles and preserves the previous default for pipelines that depend on it. |
| `-o`, `--output PATH` | `./build` | Bundle output directory. Does not affect the `marketplace.json` path. |
| `--force` | off | Allow overwriting on collision. In `plugin` bundle format, last writer wins instead of first; for generated `plugin.json` manifests, overwrites an existing file instead of preserving it. |
| `--dry-run` | off | Print what would be packed without writing anything. |
| `--verbose`, `-v` | off | Show per-file paths and detailed packer output. |
| `--offline` | off | Marketplace: resolve version ranges from cached refs only; skip `git ls-remote`. |
| `--include-prerelease` | off | Marketplace: allow pre-release tags to satisfy version ranges. |
| `-m`, `--marketplace FORMATS` | all configured | Comma-separated list of marketplace formats to build. Sentinels: `all` (every configured format), `none` (skip marketplace entirely). Given on the command line, anything but `none` also writes native plugin files into local entry folders; see [Local entry publication](#local-entry-publication). |
| `--marketplace-path FORMAT=PATH` | manifest default | Override the output path for a specific format. Repeatable. Example: `--marketplace-path codex=./dist/codex.json`. |
| `--json` | off | Emit machine-readable JSON to stdout. All logs move to stderr. Includes `schema_version` (`1`), `metadata_enrichment.certifiable`, per-package outcomes, and `bundle` (`path` and `files` of the built bundle; `null` when no bundle was built). The missing-`license:` warning is reported in `warnings`. |
| `--legacy-skill-paths` | off | Bundle skills under per-client paths (e.g. `.cursor/skills/`) instead of the converged `.agents/skills/`. Compatibility flag. |
| `--check-versions` | off | Release gate: verify per-package versions agree with the configured `marketplace.versioning.strategy` (`lockstep`, `tag_pattern`, or `per_package`). Exits `3` on misalignment. Composes with `--check-clean` and `--dry-run`. |
| `--check-clean` | off | Read-only release gate: regenerate every configured marketplace output in memory and diff against the same effective path used by `apm pack`, including `--marketplace-path` overrides. With an explicit `--marketplace`, it also compares the local plugin files (see [Local entry publication](#local-entry-publication)). Exits `4` for drift or uncertifiable remote Claude metadata. It automatically suppresses normal pack writes. |
| `--strict-metadata` | off | Claude marketplace: fail before writing when remote package metadata cannot be fetched. Use it in publishing CI to require those fetches to succeed. Exits `5` before `--check-clean` runs when both flags are present. |
| `--strict-lock` | off | Marketplace: fail before writing when a remote Git catalog commit differs from `apm.lock.yaml`, or has no single lock row to compare. Local and archive-only entries never fail. Exits `6`; see [Lockfile commit check](#lockfile-commit-check). |
| `--target`, `-t VALUE` | auto-detect | **Deprecated.** Recorded as informational `pack.target` metadata only; ignored by `apm install`. Will be removed in a future release. |

:::caution[Migrating automation from `.tar.gz`?]
`apm pack --archive` now produces `.zip`. If your CI release, checksum, or
upload step still matches `build/*.tar.gz`, add `--archive-format tar.gz` or
update the downstream glob to `.zip`.
:::

### Metadata outcome JSON

The `metadata_enrichment` object has a closed per-package status vocabulary:

| Status | Meaning | Certifiable |
|---|---|---|
| `fetched` | Remote `apm.yml` supplied metadata. | yes |
| `empty` | Remote `apm.yml` was reachable but had no description or version. | yes |
| `manifestless` | Remote `apm.yml` was absent, but `SKILL.md` had valid `name` and `description` frontmatter at the resolved path. | yes |
| `local` | Metadata came from a local package. | yes |
| `explicit` | Fixed description and version came from the marketplace entry. | yes |
| `failed` | The remote manifest could not be fetched. | no |
| `offline` | Fetching was intentionally skipped by `--offline`. | no |

```json
{
  "metadata_enrichment": {
    "certifiable": false,
    "outcomes": [
      {
        "package": "remote-tool",
        "status": "failed",
        "cause": "request timed out"
      }
    ]
  },
  "errors": [
    {
      "code": "marketplace_metadata_uncertifiable",
      "message": "remote metadata unavailable; regeneration is uncertifiable"
    }
  ]
}
```

Default packing reports an uncertifiable result as a warning. `--check-clean`
uses `marketplace_metadata_uncertifiable` and exits `4`; `--strict-metadata`
uses `metadata_incomplete` and exits `5` before writing.

GitHub-hosted packages can inherit description and version from their remote
`apm.yml`. When that file returns `404`, APM verifies `SKILL.md` at the same
resolved repository, ref, and subdirectory. A verified manifestless skill is
certifiable when its frontmatter has non-empty string `name` and `description`
fields. Malformed frontmatter, missing fields, non-string values, and
whitespace-only values remain `failed` and make `--check-clean` exit `4`, as do
a missing repository, ref, or package path.
For private GitHub sources, authenticated fallback checks both files through
the `api.github.com` Contents API.
For GitLab, Azure DevOps, and other hosts, set fixed `description` and `version`
fields on the marketplace package entry so strict checks can certify without a
GitHub metadata request.

## Examples

### Bundle only

```bash
apm pack                              # Claude plugin bundle (default), ./build/
apm pack --archive                    # Claude plugin bundle as .zip (default)
apm pack --archive --archive-format tar.gz  # legacy CI: produce .tar.gz instead
apm pack --format agent-plugin        # explicit Agent Plugin v1 bundle
apm pack --format apm -o ./dist       # legacy APM bundle layout
```

### Marketplace only

```bash
apm pack
apm pack --offline --dry-run

# Build only Claude format, output as JSON for CI:
apm pack --marketplace=claude --json

# Override codex output path:
apm pack --marketplace-path codex=./dist/codex-marketplace.json

# Build all formats, preview paths:
apm pack --marketplace=all --json | jq -r '.marketplace.outputs[].path'

# Also write plugin.json, .mcp.json and hooks.json into local entry folders
# (an explicit --marketplace does this, the --json line above included):
apm pack --marketplace=all
```

### Both artifacts in one run

```bash
apm pack
apm pack --archive --offline
```

### Configure marketplace output paths

```yaml
marketplace:
  outputs:
    claude: {}
    codex:
      path: ./build/codex-marketplace.json
    copilot:
      path: ./build/copilot-marketplace.json
```

### Preview without writing

```bash
apm pack --dry-run
apm pack --archive --dry-run -v
```

## Output format

### Claude plugin bundle (`--claude-plugin`, default)

A Claude Code plugin directory under `--output`. Contains:

- `plugin.json` -- schema-conformant manifest. Convention-dir keys are stripped because Claude Code auto-discovers them. Its `version` always comes from `apm.yml`, matching the bundle directory name, even when an authored `plugin.json` declares another version; `apm pack` warns and names that file but does not edit it. A manifest the same pack writes into the project is never read as its input (see [Overwrite and dry-run](#overwrite-and-dry-run)).
- Plugin-native subdirs populated from local source and installed dependencies: `agents/`, `skills/`, `commands/`, `instructions/`, `hooks/`, `extensions/` (canvas extensions, when the `canvas` experimental flag is enabled).
  - When `.apm/` exists, local primitives and hooks are sourced from `.apm/`. Root convention sources are skipped with actionable warnings, except a root `skills/` when `.apm/skills/` has no skill: `apm install` deploys those skills, so pack ships them too.
  - Symlinked source files are not followed, matching own-project `apm install`; each skipped link is named in a warning. Replace it with a regular file to ship it.
  - Without `.apm/`, supported plugin-native root directories remain pack sources, including after `apm init` writes [`includes: auto`](../../manifest-schema/#39-includes).
  - An explicit `includes:` list is exhaustive. A missing or unpackable listed path stops packing instead of falling back to implicit discovery.
- Installed dependencies are packed exclusively from lockfile-attested `deployed_files`; the `apm_modules` cache is never packed (it has no provenance or integrity guarantee). Each attested file is verified against its `deployed_file_hashes` SHA-256 before inclusion.
  - If the dependency declares `skills:`, only the named skills are included; the cache cannot add extras.
  - If a dependency has cached primitives but no `deployed_files`, `apm pack` fails and tells you to run `apm install`.
  - A canvas extension the executables gate kept from deploying (not approved, denied, or revoked after deploy) is not packed, as parked hooks and LSP servers are not. `apm pack` names it in one `[!]` line, with `apm approve <package>` (or `apm policy explain <package>` for a deny) as the way to include it.
  - A dependency installed whole as a native plugin (under `.agents/plugins/<plugin>/`, recorded as `native_plugin` in `apm.lock.yaml`) is not packed. `apm pack` names it in one `[!]` line; a consumer that needs it declares it as its own dependency.
  - A bundle's `apm.lock.yaml` carries no `native_plugin` record: a bundle never carries a native plugin root, so only loose files a row records in `deployed_files` are packed.
- One rendering per primitive. A multi-target install deploys a primitive once per target, for example `.claude/agents/rv.md` and `.github/agents/rv.agent.md`. The bundle keeps one file per primitive and prints one `[i]` line that names the dropped renderings:
  - Agents and commands keep the Claude plugin rendering (`agents/rv.md`), which Claude Code and Copilot CLI both load, also over another target's `.md` rendering such as a Kiro prompt.
  - Instructions keep the APM rendering (`instructions/py.instructions.md` with `applyTo`) when the install deployed one (a `copilot` or `grok-build` target, which copy instructions under their source name). `apm install <bundle>` converts it to each target's rule format, for example `.claude/rules/py.md` with `paths:`. Without it, each target's rule rendering is kept (for example `py.md` and `py.mdc` from `[claude, cursor]`), because one rule format does not convert to another. Two rule renderings with the same file name (Claude and Kiro `py.md`) are reported as a collision.
  - Renderings are matched by the target that deployed them, so two distinct agents such as `rv.md` and `rv.agent.md` from one Claude install are both kept. Distinct primitives that export to one plugin path (a Claude `rv.agent.md` and a Copilot `rv.agent.md`) are reported as a collision. The bundle's `apm.lock.yaml` records each packed file's deploying extension under `pack.renderings`, and `apm install <bundle>` names the deployed file from it.
  - When a bundle holds several files that deploy to the same target file, install keeps the target's own rendering and prints one `[!]` line naming the skipped files.
- A merged `hooks.json` from the producer's own hooks. When present, root `plugin.json` and `.claude-plugin/plugin.json` declare `"hooks": "./hooks.json"` for native Claude discovery. Dependency hook-configs and MCP-configs are not merged into the bundle; dependencies contribute only their attested `deployed_files` (hook files and scripts recorded there map into `hooks/`). `apm pack` warns, naming the dependency, only for hook or MCP config that no attested file carries into the bundle.
- Referenced first-party hook scripts and selected sibling assets, with plugin-root command paths rewritten to their packed locations. A `./` script reference is resolved as `apm install` resolves it (hook file directory first, then package root) and anchored on the installed plugin root, for example `"${CLAUDE_PLUGIN_ROOT}/hooks/scripts/fmt.sh"`, so it runs from any working directory. Missing, excluded, symlinked, escaping or collision-displaced resources fail before replacing an existing bundle. Packing never executes scripts; see [Hook resources in Claude plugin bundles](../../../producer/build-a-plugin/).
- `apm.lock.yaml` -- enriched copy with `pack:` metadata and a `bundle_files` map of per-file SHA-256 digests, used by `apm install` for install-time integrity verification.
- `devDependencies` are excluded.

### Agent Plugin bundle (`--format agent-plugin`)

An explicit opt-in. `apm pack --format agent-plugin` emits a strict, portable [Agent Plugins v1](https://agent-plugins.org) bundle instead of the Claude-compatible layout above. `--format plugin` does **not** select this bundle -- it is a compatibility alias for the Claude plugin bundle above.

- `plugin.json` -- identifies the pinned Agent Plugins v1 schema (`$schema: "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"`), synthesised from `apm.yml` the same way as the Claude plugin manifest.
- `skills/` -- standard skill bundles. This is the **only** primitive directory the Agent Plugin bundle carries.
- `mcp.json` -- MCP server declarations from `apm.yml`/`apm.lock.yaml` (present even when empty).
- `apm.lock.yaml`, and `README.md`/`LICENSE`/`CHANGELOG.md` when present at the project root.

The portable schema deliberately scopes to `skills/` and MCP config so a bundle can be consumed by any Agent-Plugin-aware host, not just APM. Agents, commands, instructions, extensions, hooks, and LSP configuration stay in the Claude-compatible layout instead. If your source project has any of them, `apm pack --format agent-plugin` **fails before writing anything**:

```text
Cannot pack Agent Plugin: non-portable primitives would be discarded (agents, hooks).
Agent Plugins v1 portable components are limited to root plugin.json, skills/, and
root mcp.json. Use 'apm pack --format claude-plugin' to preserve agents, hooks in the
legacy Claude client format.
```

LSP configuration gets its own guidance in the same error, since neither bundle format carries it: configure LSP servers directly in the target client instead.

:::note[Installing what you packed]
Declare the packed plugin as a dependency in `apm.yml` and run `apm install --target copilot`: APM deploys the whole unit to `.agents/plugins/` and declares it in `.github/copilot/settings.json` without locating or executing Copilot. Stable Copilot CLI 1.0.81 or newer loads it; older clients may create private copies outside APM ownership. Non-Copilot targets remain outside this native route -- use the default Claude plugin bundle (or `--format apm`) for those. See [Native plugins](../../../consumer/install-plugins/#native-plugins).
:::

### APM bundle (`--format apm`)

The legacy APM layout under `--output`. Files are copied preserving their install-time directory structure. Installed dependencies are packed exclusively from lockfile-attested `deployed_files`, and each file is verified against its `deployed_file_hashes` SHA-256 before it is copied (the same integrity gate the Claude plugin format applies) -- a file whose bytes no longer match its recorded hash fails the pack with `... does not match the hash recorded in apm.lock.yaml`. Files with no recorded hash (older lockfiles) pack without verification. The bundle's `apm.lock.yaml` carries the same `pack:` metadata and `bundle_files` digests. The project's own `apm.lock.yaml` is never modified.

Example enriched lockfile fragment:

```yaml
pack:
  format: apm
  packed_at: '2026-03-09T12:00:00+00:00'
  bundle_files:
    .github/agents/architect.md: a1b2c3...
lockfile_version: '1'
dependencies:
  - repo_url: owner/repo
```

### Lockfile commit check

Before writing a catalog, `apm pack` compares each remote Git entry's resolved
commit (the peeled commit for annotated tags) with the one `apm.lock.yaml` row
for the same host, repository and subdirectory. It never fetches, never
rewrites the lockfile and never changes the catalog.

- A different commit prints a `[!]` warning naming the entry and both commits.
  Keep the reviewed commit with `ref: <locked sha>` on the marketplace entry,
  or review the change, point the `apm.yml` dependency at the new commit and
  run `apm install` to record it.
- Entries with nothing to compare are listed once as not verified: local
  paths, listings with no lock row (or no lockfile), several matching rows,
  and rows locked by an archive hash instead of a commit. `--verbose` names
  the reason for each.
- `--strict-lock` turns mismatches and unverifiable remote Git entries into
  exit `6` before any output is written. Local and archive-only entries never
  fail.

With `--json`, `lock_check` (`null` when no marketplace output is built) names
the `lockfile` it read and lists `verified`, `mismatched` and `not_verified`
package names, and `entries` carries each `package`, `status` (`verified`,
`mismatch`, `no_lock_row`, `ambiguous`, `no_lock_commit`, `no_catalog_commit`,
`lock_unreadable`, `local` or `archive_only`), `source`, `catalog_commit` and
`lock_commit`. A `--strict-lock` failure reports `lock_commit_mismatch` or
`lock_commit_unverified` errors.

### Marketplace artifacts

`.claude-plugin/marketplace.json` by default, plus any additional artifact selected by `marketplace.outputs` such as `.agents/plugins/marketplace.json` for Codex or `.github/plugin/marketplace.json` for Copilot CLI. Each remote plugin's version range is resolved against `git ls-remote`; local-path entries pass through verbatim. Files are written atomically, and parent directories are created if absent.

Configure marketplace artifact paths in `apm.yml` with the `marketplace.outputs` map, keyed by format. Use `--marketplace-path FORMAT=PATH` to override per-format output paths at pack time. Each format also declares a reserved `APM_MARKETPLACE_<FORMAT>_PATH` environment variable name (for example `APM_MARKETPLACE_COPILOT_PATH`); it is validated at startup but not yet consumed by `apm pack`.

Copilot output preserves local `plugins[].source` paths as strings. Remote
entries use the [supported GitHub or Git URL source objects](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-plugin-reference#plugin-source-types):
`{source: "github", repo: "owner/repo"}` or `{source: "url", url: "..."}`,
with optional `path`, `ref`, and full 40-character commit `sha`. Annotated
tag pins use their peeled commit, while a raw commit is emitted as `sha`
without `ref`. Unrepresentable inputs fail instead of becoming invented
local paths. Existing branch restrictions still apply. Marketplace
description/version are nested under `metadata`; plugin description/version
remain on each plugin. There is no `category` requirement. The default
remains Claude-only unless another output is selected.

For Copilot path overrides, `--marketplace-path copilot=PATH` wins over
`marketplace.copilot.output`, then `marketplace.outputs.copilot.path`,
then `.github/plugin/marketplace.json`.

Remote Claude entries can inherit `description` and `version` from their own
`apm.yml`. If APM cannot fetch that metadata, normal packing writes the artifact
with an actionable warning so authors can add those fields to the marketplace
entry or retry with network access. Use `--strict-metadata` in publishing CI to
fail before writing with uncertifiable remote metadata. `--check-clean` also fails with exit
`4` rather than certifying a regeneration whose metadata could not be fetched.

### Local entry publication

A marketplace entry whose `source` starts with `./` points harnesses at that folder, and they install it as it is, so the folder must hold the plugin's native files. An explicit `--marketplace=<formats>` (anything but `none`) writes the files `apm pack --format plugin` generates -- `plugin.json`, `.mcp.json` (from `dependencies.mcp`) and `hooks.json` (when the plugin has hooks) -- into each such folder that has an `apm.yml`, with the same bytes. A missing folder, or one without an `apm.yml`, is skipped. Bare `apm pack`, `--marketplace none`, remote entries, `-o`, `--format` and the `<name>-<version>/` bundle are unchanged.

Each file is compared with what pack would generate now:

- Missing: created.
- Same bytes (line endings aside): left alone, so a re-run changes nothing.
- Different bytes: pack refuses the run with exit `1`, names every such file and writes nothing, not even the bundle or the catalogs. It keeps no record of what it wrote, so it cannot tell a hand-written file from a stale one (for example after a version bump). Move the file aside or delete it, then run `apm pack` again.

Pack never deletes a file and never writes through a link or junction. Files are created last, after the bundle and the catalogs.

- **Inputs.** Pack reads the folder as `apm pack --format plugin` does there, so a `plugin.json`, `hooks.json` or `.mcp.json` already in it is read as authored input, and a `description` edited in `apm.yml` later does not reach an existing `plugin.json`; delete the file to regenerate it. A file that differs from what pack would generate is refused, and the comparison is byte-exact apart from line endings, so a final newline counts. An entry that declares APM dependencies needs its own `apm.lock.yaml`; without it pack refuses the run and names the entry. A dependency that lock does not record is named in a warning under the entry's path (in `--json`, in `warnings`), and what it would contribute is missing from the generated files. So is any other warning, such as credentials withheld from an MCP server.
- **Other files.** Pack writes only these three files and relocates nothing: skills, agents, commands and hook scripts must already sit in the folder at their native paths.
- **`--dry-run`.** Lists each file pack would create and writes nothing. A differing file is refused with exit `1`, as in a real run.
- **`--check-clean`.** With an explicit `--marketplace`, compares each existing local plugin file with the regenerated bytes and writes nothing. A differing file is drift and exits `4`; a missing file is noted and never fails. Without an explicit `--marketplace` it ignores local plugin files.
- **`--json`.** A refusal is one `build_error`; a `--check-clean` drift is one `local_plugin_drift` error per file.

### Plugin manifests

Ship one APM package; consumers get a native plugin for their tool of choice. When `apm.yml` declares a [`targets:`](../../manifest-schema/#36-target-and-targets) (or deprecated singular `target:`) field containing `claude`, `copilot`, or `codex`, `apm pack` generates an ecosystem-specific `plugin.json` so the same source tree drops into a Claude Code plugin directory, a Copilot plugin path, or a Codex marketplace entry with no hand-editing.

| Ecosystem | Output path |
|---|---|
| `claude` | `.claude-plugin/plugin.json` |
| `copilot` | `.github/plugin/plugin.json` |
| `codex` | `.codex-plugin/plugin.json` |

The Copilot and Codex manifests are written for every bundle format. The Claude manifest runs for the default Claude plugin build (`--claude-plugin`, or `--format plugin|claude|claude-plugin`, since `plugin` is a compatibility alias for the Claude plugin bundle). Under an
explicit `--format agent-plugin` build, the Claude ecosystem
manifest is skipped -- if `targets:` names only `claude` and the project has no
other agent sources, `apm pack --format agent-plugin` fails and tells you to use
`apm pack --claude-plugin` instead.

Add one line to `apm.yml` and pack:

```yaml
# apm.yml
name: my-plugin
version: 1.0.0
targets: [claude]
```

```bash
apm pack   # writes .claude-plugin/plugin.json
```

Use `targets: [claude, copilot, codex]` instead to emit all three manifests from the one source tree in a single `apm pack`.

`target:` and `targets:` are mutually exclusive: declaring both is a build error (exit `1`). An empty `targets:` list or an unrecognised ecosystem token is likewise rejected before any artifact is written.

The manifest is synthesised from `apm.yml` identity fields (`name`, `version`, `description`, `author`, `license`). Per-ecosystem differences:

- **Claude:** includes `mcpServers` from the self-defined (`registry: false`) MCP servers in `apm.yml` (except those whose `targets:` leave out `claude`) and the servers you wrote in `.mcp.json`, after credential stripping. `apm.yml` servers are read from `apm.yml`, never from the copy `apm install` writes to `.mcp.json`, so the output is the same before and after `apm install`. Their passthrough keys (for example `oauth`, bare or under `extra:`) ship as `apm install` writes them: they fill only fields APM does not set and never replace `type`, `url` or `command`. Other servers `apm install` manages in `.mcp.json` (recorded in `apm.lock.yaml` for a runtime that writes that file, such as a dependency's servers) are left out with a warning.
- **Copilot:** omits `mcpServers`.
- **Codex:** writes the [Codex compatibility manifest](https://developers.openai.com/plugins/deploy/submission#manifest-fields). It adds `"skills": "./skills/"` when a root `skills/` directory exists and `"mcpServers": "./.mcp.json"` when a root `.mcp.json` exists (symlinks are skipped) and holds no server that `apm install` manages. `apm install` writes your `apm.yml` MCP servers to that file, credentials included, so once it holds any of them the file is not referenced, and `apm pack` warns if it also holds servers you wrote. Skills under `.apm/skills/` and MCP servers declared in `apm.yml` are not referenced, so keep Codex-visible content at the package root. Codex reads that file directly, so no MCP server data is copied and no credentials are stripped or rewritten. No `interface` block is generated, and Codex does not derive one from this manifest, so the plugin has no Codex listing presentation metadata (display name, descriptions, developer). Codex expects `version`, `description`, and `author`; `apm pack` warns when `apm.yml` lacks any of them, and when `name` does not start with a letter or digit or uses characters other than letters, digits, `.`, `_` and `-` (`apm install -g --target codex` rejects such names).

#### Credential stripping (Claude `mcpServers`)

`.mcp.json` routinely embeds secrets that an MCP host injects at startup, so they are removed before the manifest is written -- a committed `plugin.json` never leaks them. The same stripping applies to the `.mcp.json` a Claude plugin bundle carries. Stripping is recursive and applies at any nesting depth:

- Credential-bearing keys are dropped: `env`/`environment`/`headers`/`authorization` blocks, plus any key whose name contains `token`, `secret`, `password`, `credential`, `apikey`, or `key`.
- Secret-shaped values are redacted (replaced with `***REDACTED***`) even when the key name is innocuous: `user:pass@host` URL userinfo, inline `--token=...` flags, space-separated `--token value` pairs, shell `ENV=secret` prefixes, `Bearer`/`Basic` auth headers, and bare provider tokens (GitHub, OpenAI, Slack, AWS, Google, GitLab, npm, PyPI, HuggingFace, Stripe, SendGrid, Supabase, Databricks, and other recognised provider token prefixes) passed as positional `args`.
- A pure reference (`${MY_TOKEN}`, `$MY_TOKEN`, `${env:MY_TOKEN}`, `${{ secrets.MY_TOKEN }}`) names a value held elsewhere, so it is kept wherever a redaction would apply: as the value after `--token`, in `--token=${MY_TOKEN}` and `MY_TOKEN=${MY_TOKEN}`, and as the value of a credential-named key. Of an `env` or `headers` block only its pure-reference entries are kept. A reference with a default (`${MY_TOKEN:-value}`) or joined to other text (`Bearer ${MY_TOKEN}`, `${{ secrets.MY_TOKEN }}-suffix`) is not pure and is stripped as before.

A warning lists everything dropped or redacted, led by the consequence (secrets withheld from commit). A bundle packed by APM 1.0.0 may carry `***REDACTED***` in place of a pure reference; `apm install` of such a bundle prints one warning naming each server and field that deploys it.

#### Overwrite and dry-run

If a `plugin.json` already exists at the target path it is **preserved**: `apm pack` warns and skips the write. Re-run with `--force` to overwrite it (the same flag that governs bundle collisions). The `--dry-run` flag prevents any writes -- the manifest content is computed but not persisted.

A bundle build never reads back a manifest the same pack writes (`.claude-plugin/plugin.json` for `claude` in the Claude plugin format, `.github/plugin/plugin.json` for `copilot`): the bundle's `plugin.json` comes from `apm.yml`, or from a root `plugin.json` you write. So an `apm.yml` edit always reaches the next bundle, even while the project copy stays as it was until `--force`. When a kept manifest differs from `apm.yml`, `apm pack` prints `[i] <path> differs from apm.yml; the bundle manifest comes from apm.yml. Move custom fields to a root plugin.json to keep them.`

:::note[Planned]
The generated manifest is intentionally minimal. Enrichment fields (`homepage`, `repository`, `keywords`, `author.url`) are planned for a follow-up release ([#1621](https://github.com/microsoft/apm/issues/1621)).
:::

Plugin manifest generation runs after BUNDLE and MARKETPLACE phases so the generated file is never accidentally included in the bundle export.

## Behavior

- **Lockfile-attested dependencies.** Dependency content is packed exclusively from lockfile `deployed_files` and verified against `deployed_file_hashes`; the `apm_modules` cache is never packed. If a dependency has cached primitives but no `deployed_files`, `apm pack` errors and tells you to run `apm install`.
- **Org dependency deny list.** Before writing anything (including with `--dry-run`), `apm pack` checks the project's declared dependencies and every package in `apm.lock.yaml` against the org policy's `dependencies.deny`. Allow, require and pin rules do not apply to pack. Under `enforcement: block`, a denied package fails the pack with `Pack blocked by org policy: <package>` and exit `1`; nothing is packed. Under `enforcement: warn`, the pack proceeds and prints a `Policy warning: <package> -- ...` line for each denied package (also in the `--json` `warnings` list). A project with no declared or locked packages is not checked. `APM_POLICY_DISABLE=1` skips the check.
- **Unsupported lockfile formats fail closed.** `apm pack` refuses an unsupported lockfile format before writing and tells you how to upgrade. A lockfile written by a newer APM in a supported format prints one warning, and the bundle keeps the fields this APM does not know.
- **Credential files are refused.** In every bundle format, and with `--dry-run`, `apm pack` refuses to pack a file named `.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa` or `id_ed25519`. It names each matching path, writes no bundle and exits `1`. Remove those files from the package sources, then pack again.
- **Hidden-character scan.** Source files are scanned before bundling. Findings are reported as warnings only -- packing is non-blocking. Consumers are protected at install time, where critical findings block.
- **Empty bundle warning.** If no package files match after dependency resolution, `apm pack` emits a warning and exits `0` with an empty bundle. Missing dependency content is an error, not an empty bundle.
- **Share line.** On success, `apm pack` prints the command a consumer runs: `Share with: apm install ./build/<bundle>` for the default Claude plugin bundle, `apm unpack ./build/<bundle>` (deprecated) for `--format apm`, and, for `--format agent-plugin`, adding the bundle path under `dependencies.apm` in the consumer's `apm.yml` and running `apm install --target copilot`.
- **Marketplace fallback.** With no `marketplace:` block in `apm.yml`, a legacy `marketplace.yml` file is read with a deprecation warning. Both files present is a hard error.
- **Marketplace outputs.** Configure via `marketplace.outputs` map (keyed by format). Claude is included by default. The legacy list form (`outputs: [claude]`) still parses; `apm pack` prints a deprecation warning showing the map form, and lists it in `--json` `warnings`. Use `--marketplace=` to filter which formats are built in a given invocation.
- **JSON mode.** `--json` makes `apm pack` machine-friendly: stdout is a single JSON object, all human-readable logs move to stderr. Combine with `--marketplace=` for selective CI matrix builds.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Success. Requested artifacts written, planned with `--dry-run`, or validated without writes by `--check-clean`. |
| `1` | Build or runtime error: invalid or unparseable `apm.yml` (including marketplace config and `target:` / `targets:` conflicts), network failure, ref not found, no tag matches a marketplace range, lockfile read error, a dependency the org policy refuses, a local plugin file pack refuses to overwrite (see [Local entry publication](#local-entry-publication)), or unhandled packer exception. |
| `2` | Usage error: unknown option or conflicting flags (for example two bundle format selectors, or `--archive-format` without `--archive`). |
| `3` | `--check-versions` failed: per-package versions disagree with the configured marketplace versioning strategy. |
| `4` | `--check-clean` failed: marketplace working tree is dirty (regenerated output differs from on-disk file), a local plugin file differs from what pack would generate (with an explicit `--marketplace`), or remote Claude metadata could not be fetched to certify the comparison. |
| `5` | `--strict-metadata` failed: remote marketplace metadata was unavailable, so APM did not write the artifact. |
| `6` | `--strict-lock` failed: a remote Git catalog commit differs from `apm.lock.yaml` or has no single lock row to compare, so APM wrote nothing. |

## Related

- [`apm unpack`](../unpack/) -- inverse, deprecated; prefer `apm install <bundle>`.
- [`apm install`](../install/) -- consumer side; installs a packed bundle directory, `.zip`, or `.tar.gz`.
- [Pack a bundle (producer guide)](../../../producer/build-a-plugin/) -- task-oriented walkthrough.
- [Publish to a marketplace](../../../producer/publish-to-a-marketplace/) -- end-to-end marketplace flow.
- [Lockfile spec](../../lockfile-spec/) -- `pack:` metadata and `bundle_files` schema.
