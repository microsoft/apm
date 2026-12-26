# Package Authoring

## Supported package layouts

APM recognizes these layouts. The shape of the package root tells APM
how to install it:

| Root signal | Author intent | Install semantic |
|---|---|---|
| `.apm/` (with or without apm.yml) | Multiple independent primitives | Hoist each primitive into the consumer runtime dirs |
| `SKILL.md` (alone, or with apm.yml = HYBRID) | One skill bundle | Copy whole tree to `<target>/skills/<name>/` |
| `skills/<name>/SKILL.md` | Many skills in one repo | Promote each nested skill to `<target>/skills/<name>/` |
| No `apm.yml`; skills in `.claude/skills/`, `.agents/skills/`, `skills/<group>/` or a nested folder | Many skills, `npx skills` layout | Found where `npx skills add` finds them; promoted like `skills/<name>/` |
| `hooks/*.json` or `.apm/hooks/*.json` only | Harness hook package | Add hook commands to each target's configuration and copy referenced files |
| `plugin.json` (no `$schema`, or unrecognized `$schema`) / `.claude-plugin/` | Claude plugin collection | Targets `claude` (or `copilot` at project scope): deploy intact to `.agents/plugins/<plugin>/` and declare in harness settings (needs `.claude-plugin/plugin.json`; without it, dissected at project scope and parked with `-g`); other targets: dissect via plugin artifact mapping |
| `plugin.json` with the recognized Agent Plugins `$schema` | Portable Agent Plugin | Acquired and locked as one opaque unit; deployed to `.agents/plugins/<plugin>/` and declared in Copilot settings when effective targets include Copilot and admission gates pass. Excluded targets create no native declaration or loose primitive projection. APM does not require the runtime during lifecycle operations; loading requires supported Copilot CLI 1.0.81 or newer |
| `.codex-plugin/plugin.json` without higher-precedence package intent | Codex compatibility bundle | Complete native bundle through Codex CLI 0.163.0 or later, user scope only; initially disabled, no loose projection or other-target translation |

When plugin signals coexist with an eligible `apm.yml`, the APM layout wins.
An `apm.yml` is eligible when the root also has `.apm/` or the manifest
declares APM or MCP dependencies. To intentionally select a plugin layout,
omit `apm.yml` or keep it metadata-only, without `.apm/` or dependencies.

A root `plugin.json` with the recognized Agent Plugins `$schema` takes
precedence over a co-located `.claude-plugin/plugin.json`, unless the package
has an `apm.yml` with an `.apm/` folder or declared dependencies. The package
then installs only as a portable Agent Plugin: only the `copilot` target
receives it; `claude`, `codex` and other targets receive nothing from it, even
when `.claude-plugin/plugin.json` is valid. Without the root `plugin.json`, it
installs as a Claude plugin collection.

Claude plugin MCP files (`.mcp.json`, `mcp.json`, `.github/.mcp.json`, or JSON
files named by `plugin.json` `mcpServers`) may use `{"mcpServers": {...}}` or a
flat top-level server map whose values are all server objects. A file with no
usable server is skipped with a warning naming the file and plugin.
A plugin deployed intact to `.agents/plugins/` keeps its servers; Claude Code
and Copilot load them from the plugin, and APM writes them only for other
targets. Otherwise `${CLAUDE_PLUGIN_ROOT}` in MCP and LSP servers is locked
unexpanded and written per target: `${CLAUDE_PROJECT_DIR:-.}/apm_modules/<pkg>/...` in
`.mcp.json` (Claude, Copilot), `${workspaceFolder}/...` for Cursor,
`${CLAUDE_PROJECT_DIR}/...` in the Claude LSP plugin, otherwise (and with
`--global`) the absolute path. A lockfile from an older release holding the
absolute path still replays `--frozen` unchanged; the next `apm install`
migrates it. `apm pack --format agent-plugin` rejects such MCP servers.

Root `plugin.json` and `.claude-plugin/plugin.json` also precede the Codex
compatibility overlay. The Codex route requires a native-discoverable skill
with an unambiguous installed path. MCP declarations may be an inline server
object or a package-relative JSON file containing `mcpServers`; referenced
resources must be regular files inside the bundle. Symlinks and partial skill
subsets are refused. Publisher files/version and dependency pins are preserved;
repair generations belong only to APM transport metadata. `apm pack` output
is unchanged. Native content discovery does not certify execution or auth.

Two native plugins whose names match, ignoring case, fail the install naming
both dependencies. Ownership lives only in `apm.lock.yaml` (`native_plugin`).

The HYBRID layout (apm.yml + SKILL.md) is a single skill bundle that
also uses APM dependency resolution. APM installs it as a skill -- it
does NOT dissect the bundle into top-level primitives. Co-located
subdirectories like `agents/`, `assets/`, `scripts/` are bundle
resources, not standalone primitives.

In a HYBRID package, `apm.yml` and `SKILL.md` each own their
`description` field **independently** -- APM never merges or
backfills one from the other:
- `apm.yml.description` is a short human-facing tagline rendered by
  `apm view`, `apm search`, `apm deps list`, and registry listings.
- `SKILL.md` `description` (frontmatter) is the agent-runtime
  invocation matcher (per agentskills.io). APM copies `SKILL.md`
  byte-for-byte and never reads or mutates this field.
- `allowed-tools` lives exclusively in `SKILL.md` frontmatter; there
  is no apm.yml-side equivalent.
- `name`, `version`, `license`, `dependencies`, `scripts` live
  exclusively in `apm.yml`.
- `name` and `version` must be non-empty strings. Quote numeric versions so
  YAML does not parse them as numbers.
- `apm.yml` must not use YAML anchors or aliases (`&name`, `*name`, or
  `<<: *name`). Every command that reads the manifest refuses one with the
  file and line (OpenAPM req-mf-020(b)); write each value out in full.

The corrected OpenAPM v0.1 candidate uses
`https://microsoft.github.io/apm/specs/schemas/manifest-v0.1.48.schema.json`
as its explicit `$schema` identity. Adopt it only after publication and with a
CLI that recognizes it; see [schema status](https://microsoft.github.io/apm/specs/openapm-v01/#appendix-a-normative-json-schemas-inline).
It accepts existing Git-plus-path, registry ID/version and self-defined MCP
forms in both dependency blocks while retaining alias and connection checks.
The older v0.1 and 0.1.41 URLs keep their bytes and their erroneous rejections.
Omit `$schema` for APM's current working draft; do not silently assign this
subset to schema-less manifests. Unknown identities still fail closed.
OpenAPM 1.0.0-rc.1 uses
`https://microsoft.github.io/apm/specs/schemas/manifest-1.0.0-rc.1.schema.json`
(the 0.1.48 constraints; no compatibility guarantee). A `$schema` naming a later
version of the same major installs with one `[i]` line under the newest version
APM knows, unknown fields ignored and kept; an unknown major fails before any
write; `0.x` identities match only exactly.

Populate both descriptions when you ship a HYBRID package. `apm pack`
warns when `apm.yml.description` is missing so listings do not
degrade silently while the agent runtime keeps working.

## Package directory structure (APM layout)

```
my-package/
  apm.yml                              # package manifest (required)
  .apm/                                # local primitives directory
    instructions/
      security.instructions.md
      python.instructions.md
    agents/
      architect.agent.md
    prompts/
      code-review.prompt.md
    agents/
      reviewer.agent.md
    skills/
      my-skill/
        SKILL.md
        resource1.md
        resource2.md
```

## Install-time discovery rules

When `.apm/` exists, `apm pack` sources local primitives and hooks from
`.apm/`. Without `.apm/`, supported plugin-native root directories
(`agents/`, `skills/`, `commands/`, `instructions/`, `extensions/`, and
hooks) remain pack sources, including after `apm init` writes
`includes: auto`. Mixed layouts pack from `.apm/` and warn about skipped
root sources. An explicit `includes:` list is exhaustive; invalid listed
paths fail instead of falling back to implicit discovery. Prefer
`.apm/<type>/` so pack and install use the same source layout.

Per-primitive scan paths for `apm install`:

| Primitive | Scanned path | Root alternative? |
|-----------|-------------|------------------|
| instruction | `.apm/instructions/` | No |
| command (prompt) | `.apm/prompts/` | No |
| hook | `.apm/hooks/` | Yes: `hooks/` |
| agent | `.apm/agents/` | Yes: `*.agent.md` at root |
| skill | `.apm/skills/<name>/` | Yes: `skills/<name>/` (SKILL_BUNDLE or MARKETPLACE_PLUGIN) |

Own-project and Git-backed package installs skip symlinked agent source
files and directories, including `.apm/agents -> ../agents`.
`apm install` warns with the skipped source path. Use real files and
directories under `.apm/agents/` or real `*.agent.md` files at root, then
rerun `apm install`. Local-path dependencies (`./...` or `../...`) still work:
contained symlinks are validated and copied as real files into
`apm_modules/` before agent discovery. `apm pack` likewise does not follow
symlinked source files and names each skipped link in a warning.

`apm install <bundle>` (a packed Claude plugin bundle) registers plugin hooks
like a source install once the bundle key is approved; see
[Hook files](#hook-files). It copies other bundle files into each target's
layout, except agents for Codex, which it renders to TOML in `.codex/agents/`.

**Recommendation for marketplace publishers:** use `.apm/<type>/` for
every primitive. This is the only layout that is symmetric between
`apm pack` and `apm install`.

## Development MCP scope

Put consumer-facing MCP servers in `dependencies.mcp`. Put local mocks,
debug bridges, and other author-only servers in
`devDependencies.mcp`. The root package receives both sections in its
authoring environment; consumers of that package receive only
`dependencies.mcp`, including when the package is nested transitively.
Adding either kind of MCP dependency makes the root `apm.yml` eligible, so
direct installs select the APM package layout over a co-located plugin
manifest. Keep `apm.yml` metadata-only to preserve plugin selection.
See [MCP dependency formats](dependencies.md#mcp-dependency-formats).

## Hook files

For legacy Claude plugin output (`apm pack --format plugin` or
`--claude-plugin`), first-party hook resources travel with the bundle.
Plugin-root command paths are rewritten to their packed locations, including
`.apm/skills/...` to `skills/...` and `.apm/hooks/...` to `hooks/...`.
References may resolve relative to the source hook descriptor when absent
at the package root. A `./` script reference is packed the way `apm install`
resolves it and anchored on the installed plugin root (for example
`"${CLAUDE_PLUGIN_ROOT}/hooks/scripts/fmt.sh"`); a symlinked script fails pack. Sibling assets and Node module type are preserved.
`apm install <bundle>` registers these hooks through the same hook merge as a
source install once the bundle's exact `name#version@sha256:<digest>` key is
approved in `executables.allow`; otherwise they are skipped with one warning.
APM orders its own hook entries by source; do not rely on cross-package order; your own entries never move.
Every entry under a hook event must be an object; a bare-string entry is skipped on every target with
one warning. In a hook-only package (no `apm.yml`) a bare-string entry instead fails the install with
`Invalid hook descriptor <file>`. Claude Code gets only events its hooks reference documents; an unknown event such as
`PreToolUseX` is skipped for Claude Code with one warning, and a malformed event name fails the install.
A reinstall whose hooks, MCP or LSP servers are unapproved, denied, or no
longer shipped removes the ones the bundle registered earlier.
Packing never executes scripts or translates hook semantics between hosts.
A Claude plugin ships the self-defined MCP servers in `apm.yml` (read from
`apm.yml`, passthrough keys such as `oauth` kept, credentials stripped) and the
servers you wrote in `.mcp.json`;
other servers `apm install` manages there are left out with a warning.
Quoted filenames and selected directory references retain their meaning after
relocation. Selected files must materialize each referenced directory; empty
directories fail. Root scripts retain their Node module type without publishing
the whole repository.

With hooks present, root `plugin.json` and `.claude-plugin/plugin.json` both
declare `"hooks": "./hooks.json"` for native Claude discovery. This is a
Claude layout contract, not universal host compatibility. Explicit `includes`
must select both descriptors and their resource paths; unsafe, missing,
excluded or collision-displaced resources fail before replacing a bundle.
Use `apm pack --dry-run --verbose` to inspect the complete file list.

Packages can ship hooks (pre/post tool-use scripts) by placing JSON
files under `hooks/` or `.apm/hooks/`. Hook filenames never select targets:
every hook file reaches every effective target.

Hook-only Git dependencies need neither `apm.yml` nor `SKILL.md`. Set
`path` to the directory containing `hooks/` or `.apm/hooks/`, not the
inner hooks directory. Discovery is non-recursive. `apm install` restores
locked revisions; `apm update` refreshes them; `apm uninstall` removes
managed hooks and resources. Malformed hook descriptors or invalid
replacement packages leave the prior installation, lock, and ownership
intact. Hook admission neither grants executable approval nor runs scripts.
`apm update <package>` and `apm install <package> --refresh` preserve unrelated
installed hook packages.
For marketplace-selected versioned hook directories, use
`apm install plugin@marketplace --refresh`; a rejected replacement also preserves
the installed source bytes, lock, and deployment ownership.

APM computes hook reach with one restriction-only intersection:

`effective hook targets = project active targets INTERSECT consumer
per-dependency targets (when set) INTERSECT package targets (when
restrictive)`

Package declarations never activate targets or expand consumer authorization.
Omitting package `target:` / `targets:`, or using legacy `all`, adds no package
restriction; `all` remains a no-restriction sentinel and is not expanded into
an additional target set at this gate.

```yaml
name: claude-hooks
version: "1.0.0"
targets: [claude]
```

This package cannot write to `.cursor/hooks.json`, even when Cursor is active.
A consumer can narrow it further with per-dependency `targets:`; see
`dependencies.md`.

To ship different hooks per harness, publish one package per target set,
each declaring its own `targets:`, and keep shared content in a common
package. Declaring several targets on one package does not assign different
files to each target.

### Migrating from filename routing

APM used to route `*-<harness>-hooks.json` and `hooks-<harness>.json` only to
the named target and skipped generic files for a target that had its own
file. That routing is removed. If removing it would give a target a hook file
the old names kept from it, `apm install` fails for that package, names the
target and files, and writes nothing from it. Until it is migrated,
`apm uninstall` of another package stops with the same message before it
changes hook settings.

Package authors migrate by splitting each target's hooks into a package that
declares it:

```yaml
name: codex-hooks
version: "1.0.0"
targets: [codex]
```

A consumer can instead narrow the dependency with object-form
`targets: [codex]` only when the package ships hook files for that one
target; a generic `hooks.json` beside them still needs the split. A file
whose old name already matched every effective target keeps installing
unchanged.

APM automatically normalises event names per target (e.g. `postToolUse`
becomes `PostToolUse` in Claude; see the alias table below) and rewrites path variables
(`${PLUGIN_ROOT}`, `${CURSOR_PLUGIN_ROOT}`, `${CLAUDE_PLUGIN_ROOT}`) to
the correct target-specific form. Kiro materializes one JSON document per
hook action under `.kiro/hooks/`, named `<package> <name>` when the handler
sets `name` (for example `{ "type": "command", "name": "format check", ... }`),
otherwise `<package> <Event> <n>`.

For Claude and Codex, APM wraps flat command entries in hook groups with a
nested `hooks` array: `{ "matcher", "hooks": [...] }` in
`.claude/settings.json`, and the equivalent groups in `.codex/hooks.json`.
For both targets, a flat command entry that omits `type` receives the required
`"type": "command"`; explicit handler types are kept and other targets are
unchanged. This default applies only to flat command entries in the source
file, not to handlers already inside nested source groups, so supply `type`
yourself when authoring nested groups.
Claude, Codex, Gemini, and Antigravity preserve nested handler and
hook-group metadata, including `env` objects and arrays, in native JSON.

For Cursor, APM writes native v1 flat command or prompt handlers using only
verified aliases. Unsupported fields, restrictions and overlapping Claude
imports fail before writes; diagnostics name unsupported source-level,
matcher-group and handler fields and distinguish whitespace in literal matcher
alternatives. Choose one hook route per dependency:
native `cursor`, or `claude` with Cursor's existing import. APM never changes
import settings. Reinstall and target retirement preserve unrelated user hooks.
See the
[hooks and commands guide](https://microsoft.github.io/apm/producer/write-primitives/#hooks-and-commands)
and the [Cursor target notes](https://microsoft.github.io/apm/reference/targets-matrix/#cursor)
for how hooks are written. Test execution in each harness;
configuration compatibility does not guarantee equivalent behavior.

For Antigravity, APM translates `PreToolUse`/`PostToolUse` matchers to the
[documented tool names](https://antigravity.google/docs/hooks) (`Bash` ->
`run_command`, `Read` -> `read_file`, `Write` -> `write_file`, `Edit` ->
`edit_file`; full map in the targets
matrix). Antigravity tool names, the documented `browser_.*` pattern, `*`,
`.*` and an empty matcher pass through. An entry whose matcher has no
documented Antigravity tool (such as `NotebookEdit` or `run_.*`) is left out of
`.agents/hooks.json` with one warning; other entries and targets still deploy.
Cursor still refuses matchers it cannot preserve. Project-scope commands
are written relative to `.agents/` (`./hooks/<pkg>/...`), the folder holding
`.agents/hooks.json`.

<!-- Keep this table synchronized with docs/src/content/docs/producer/author-primitives/hooks-and-commands.md. -->

### Session lifecycle event aliases

| Source aliases | Copilot native key | Claude native key |
|----------------|---------------------|-------------------|
| `SessionStart`, `sessionStart` | `sessionStart` | `SessionStart` |
| `Stop`, `AgentStop`, `agentStop` | `agentStop` | `Stop` |
| `UserPromptSubmit`, `userPromptSubmit`, `userPromptSubmitted` | `userPromptSubmitted` | `UserPromptSubmit` |
| `PreToolUse`, `preToolUse` | `preToolUse` | `PreToolUse` |
| `PostToolUse`, `postToolUse` | `postToolUse` | `PostToolUse` |
| `subagentStop` | unchanged | `SubagentStop` |
| `sessionEnd` | unchanged | `SessionEnd` |
| `postToolUseFailure` | unchanged | `PostToolUseFailure` |
| `preCompact` | unchanged | `PreCompact` |

Claude Code rejects unknown events, so a lower-case event without a
documented Claude alias (for example `errorOccurred`, `subagentStart`, or
`stop`) fails
the install for that package before `.claude/settings.json` changes; limit
the package to targets that support it. PascalCase names absent from the
table pass to Claude unchanged. Gemini CLI gets its own event names (`BeforeTool`,
`AfterTool`, `BeforeAgent` for prompt submit, `AfterAgent` for `Stop`, `PreCompress`
for compaction, `SessionStart`, `SessionEnd`); any other event is skipped with one warning.
Copilot, Codex, Kiro and Antigravity likewise write only the events their docs
list (see the targets matrix); Windsurf gets no hooks, because it never read the
file APM wrote.
For Copilot, a documented name absent from the table is
kept as written and an undocumented one is skipped with one warning; an unmapped
name whose casing conflicts with the target convention emits an install warning. Equivalent spellings of one binding are written
once; bindings with different matchers (for example `Bash` and `*`) stay
separate.

When a hook command references a script inside `hooks/` or `.apm/hooks/`,
APM deploys that hook source bundle so sibling helper files resolve at
runtime. Claude-family merged targets (Claude, Cursor, Codex, Gemini and
Antigravity), Copilot, and Kiro receive the same bundle.

For portable hook scripts, quote the complete package-relative path:
`"${PLUGIN_ROOT}/scripts/my hook.sh"`. A split-quoted path such as
`"${PLUGIN_ROOT}"/scripts/my\ hook.sh` is also accepted. If install reports an
unresolved plugin-root token, follow the package-specific repair: balance the
quotes, add a relative path, or keep the path inside the package. Then run
`apm install` again.

A hook entry whose script resolves outside the package (`../`, a link out, or
an absolute, drive-letter or `~/` script, in any `&&`, `||`, `;`, `|` or newline
segment) is not deployed to any target; install warns and deploys the
package's other entries. Interpreter operands (`python3 /opt/x.py`, also
behind `env`, `sudo`, `timeout` or `uv run`) and script files run directly
(`/opt/x.sh`) count; `/usr/bin/env`, data arguments and redirections do not.
Entries APM cannot verify are refused too: `$(...)`, backticks,
here-documents, `eval`, `source`, escaped or unbalanced quotes, subshells,
background jobs, `env -S`, `ruby -e`/`perl -e` and unknown wrapper options.
`npx`, `bunx`, `pnpm dlx` and `yarn dlx` running a registry package deploy; a
path they run is checked like any script path.
Name hook scripts without `$` or backticks: Claude rejects such a path;
Copilot, Cursor and Gemini render it single-quoted after an
interpreter (`bash '<path>'`); Codex, Kiro, Antigravity, user scope and a script
run directly as the program skip the entry with a warning.

Root hook JSON descriptors, symlinks, and `.apm-pin` markers are not
deployed. JavaScript and TypeScript hook bundles get a minimal
`package.json` sidecar with the source package's Node `type` (defaulting
to `commonjs`); shell-only bundles do not get a sidecar. **Exception --
Copilot and VS Code:** APM omits the sidecar for these targets because
Copilot's hook loader scans project `.github/hooks/` and user
`~/.copilot/hooks/` recursively and rejects JSON files that lack a
`hooks` key. APM also omits nested JSON bundle assets for these targets;
use a non-JSON format for hook runtime configuration. Use the `.mjs`
extension for ES module scripts targeting Copilot or VS Code. Copilot
receives hook entries flat (one per handler). A tool guard of plain names
(`Bash`, `Edit|Write`) on `PreToolUse`, `PostToolUse` or
`PermissionRequest` keeps a per-entry `matcher` of Copilot's tool names
(`Bash` becomes `bash|powershell`, per Copilot's documented Claude-name
table). Any other matcher that is not empty, `*` or `.*` (a regex, an
unknown name, an `mcp__` tool) is skipped for Copilot only, with a warning.

### Hook command paths: project-scope stays repo-relative

`apm install` (project-scope, no `-g`) keeps hook `command` paths
**repo-relative** in checked-in configs (`<repo>/.claude/settings.json`,
`<repo>/.codex/hooks.json`, and equivalents for Cursor / Gemini /
Windsurf / Kiro; Antigravity commands are relative to `.agents/`, where
Antigravity runs them). Native hook files contain only upstream schema fields; each
merged target keeps APM reconciliation ownership in a sibling `apm-hooks.json`
sidecar, so clones, contributors, and CI runners do not see the installer's
machine-local absolute prefix. When the config already holds an entry identical
to a hook, and the sidecar does not record it, install keeps that entry unowned
(`[i] Kept`) instead of writing a second copy. It adopts the entry if it runs a
script APM deployed for the package and the sidecar records nothing for it.
An unreadable sidecar refuses the install; fix or remove it. `apm install -g` (user-scope, e.g.
`~/.claude/settings.json`) rewrites `${PLUGIN_ROOT}` and relative `./`
references so the user-scope config resolves without a fixed cwd. On
macOS/Linux each path a hook shell runs is one shell word: a space or other
shell character in the home folder or a moved tool root (`CLAUDE_CONFIG_DIR`,
`CODEX_HOME`, `COPILOT_HOME`) is backslash-escaped, and `$HOME` is written
`"$HOME"` only when the home path needs it. Where the
harness documents POSIX shell execution, the path is anchored to `$HOME` on
macOS/Linux (for example `$HOME/.claude/hooks/<pkg>/run.sh`) so the file stays
identical across machines: Claude Code shell-form `command` (not `args` exec
form or `shell: "powershell"`), Copilot CLI `bash`, `command` and `powershell`, Gemini CLI `command`, and
Kiro command actions. Cursor, Codex, and Windsurf keep absolute paths, as do
Windows hosts, single-quoted references, and config roots outside the home
directory such as `CLAUDE_CONFIG_DIR`. If a manifest in `hooks/` or `.apm/hooks/` uses
`./hooks/<script>`, APM first resolves it from the hook file directory,
then falls back to the package root to avoid deploying a doubled
`hooks/hooks/` path. If a referenced hook script is missing at install
time the installer emits a warning either way; user-scope additionally
rewrites the unexpanded variable to an absolute source path so the hook
fails loudly at runtime, while project-scope leaves the variable in
place to avoid baking the installer's prefix into committed config. To
clean up an older repo whose committed configs still carry absolutized
paths, re-run `apm install` -- the installer rewrites them back to
repo-relative.

## Manifest fields: `targets:` validation contract

Two keys control which output runtimes a package compiles and installs to:

- **`targets:` (canonical, plural list)** -- `targets: [claude, copilot]`.
  A scalar remains accepted as a one-item compatibility input.
- **`target:` (deprecated singular form)** -- `target: claude` or `target: "claude,copilot"` (CSV-string form). Still works; warns once per run with the exact `targets:` replacement.

Setting both keys in the same `apm.yml` is a parse error
(`ConflictingTargetsError`), even when either value is null. A null or empty
`targets:` value is also a parse error. Under singular `target:`, null is
treated as omission for legacy compatibility; an empty string or list is a
parse error.

Both manifest keys validate target names. The canonical `targets:` form accepts
canonical names plus the deprecated `vscode` alias of `copilot`. The legacy
`target:` form also accepts CLI aliases such as `agents` and normalizes them. Invalid values fail at parse time -- they do
**not** silently fall through to auto-detect.

| Form | Behaviour |
|------|-----------|
| `targets: [claude, copilot]` | Canonical list form; only listed targets are compiled/installed |
| `target: copilot` | Deprecated singular form (warns: use `targets: [copilot]`); stable values include `copilot`, `claude`, `grok-build`, `cursor`, `opencode`, `codex`, `gemini`, `antigravity`, `windsurf`, `kiro`, `pi`, and `agent-skills` |
| `target: claude,copilot` | Deprecated CSV-string form; aliases are normalized and order is preserved |
| `target: vscode` / `targets: [vscode]` | Deprecated alias; selects exactly what `copilot` selects and warns |
| `target: all` | Deprecated; selects every supported target (the warning prints the explicit `targets:` list) |
| `targets: [all]` | Legacy; treated as omitted (auto-detect) |
| `targets: [all, claude]` | Legacy compatibility treats the field as omitted and warns; remove `all` and list intended canonical targets |
| `targets:` and `target:` both set | **Parse error** -- pick one |
| `targets: []` | The team commits no harness files: install locks dependencies and deploys nothing for the team; a plain `apm compile` still writes the team's `AGENTS.md` (harness-neutral team content); in a dependency, no restriction. Needs the first APM release that implements req-mf-030 |
| `targets: ""` or `targets: null` | **Parse error** -- remove the line if you meant auto-detect |
| `target: null` | Legacy omission spelling; adds no package restriction |
| `target: []` or `target: ""` | **Parse error** -- remove the line if you meant auto-detect |
| `targets:`/`target:` omitted | Resolution falls through to auto-detect from filesystem signals (`.github/copilot-instructions.md`, `.github/instructions/`, `.github/agents/`, `.github/prompts/`, `.github/hooks/`, `.claude/`, `CLAUDE.md`, `.grok/`, `.cursor/`, `.cursorrules`, `.codex/`, `.gemini/`, `GEMINI.md`, `.opencode/`, `.windsurf/`, `.kiro/`, `.pi/`). For MCP, this makes lockfile runtime ownership intentionally machine-dependent; declare targets for portable ownership. |
| `target: bogus` (unknown token) | **Parse error** -- fix the typo |
| `target: [all, claude]` (`all` mixed with other targets) | **Parse error** -- use `all` alone |

Validation errors identify the conflicting key, empty list, or unknown token.
The list form (`targets: [a, b]`) is recommended; singular `target:` and
CSV-string forms remain supported compatibility spellings.

The package-authored `targets:`/`target:` field overrides auto-detect but is itself overridden by an explicit `--target` flag at install/compile time. Run `apm targets` in the consumer's directory to see what the resolution chain produces.

For one dependency's target-scoped primitive reach, use per-dependency
`targets:` inside `dependencies.apm`; see `dependencies.md`.

## Manifest fields: `license:` (declared license for SBOM)

`apm.yml` accepts an optional top-level `license:` field -- an SPDX
expression that *declares* the package's license:

```yaml
name: my-package
version: 1.0.0
license: MIT                 # or "(MIT OR Apache-2.0)", "Apache-2.0", ...
```

This records the package's own license **claim** -- an author assertion, not a
conclusion drawn from the `LICENSE` file text. APM records the declared value
into the consumer's `apm.lock.yaml` (`declared_license`) at resolve time and
passes it through to `apm lock export` SBOMs. APM never reads or interprets the
`LICENSE` file -- declared is not concluded.

The value is syntax-validated **offline** against the bundled SPDX id set.
An unrecognized string (or a special token like `UNLICENSED` or
`SEE LICENSE IN <file>`) is **never** rejected -- it is recorded verbatim
and emitted in the SBOM as a named license. Authoring never blocks on a
license value.

`apm plugin init` scaffolds a commented `# license: MIT` line in `apm.yml`;
APM never picks a license for you. If you omit `license:`, `apm pack` and `apm publish` print an actionable
warning (`No 'license:' field in apm.yml; the SBOM will record NOASSERTION
for this package. Add a 'license:' field ...`); with `apm pack --json` it
appears in the report's `warnings` array. The SBOM still exports
correctly -- the component just records NOASSERTION (genuinely unknown).
This warning fires only on the **authoring** path (your own `apm.yml`);
installing or exporting other people's dependencies is silent.

Encode primitive Markdown as UTF-8. Frontmatter requirements vary by Markdown
primitive type. When frontmatter is present, its opening fence of at least
three hyphens (for example, `---`) must be the first content on line 1; an
optional UTF-8 BOM may precede it and is stripped before parsing. Without that
opening fence, APM treats the whole document as body content, and later `---`
lines stay Markdown horizontal rules. Malformed instruction frontmatter stops
the package before any primitive is deployed. Critical hidden characters
decoded from metadata also prevent installation by default; `--force`
overrides only that critical finding, while warning-level findings do not
prevent installation.

## Manifest fields: `x-[a-z][a-z0-9-]*` extension keys

Top-level keys matching `x-[a-z][a-z0-9-]*` are vendor extensions (OpenAPM
`req-ext-001`, `req-ext-003`). APM keeps them on the parsed manifest and
records a dependency's extensions on that dependency's `apm.lock.yaml` entry
(`extensions`). Values are not validated. The lockfile field is omitted when
the dependency declares none. Writers still preserve other unknown top-level
keys on rewrite.

Any other unknown top-level key is ignored with one warning that names the
key. The command does not fail solely because that key is unknown; independent
policy and security failures still apply. Install dry-runs warn once for the
source manifest, not again for the prospective edit. Warning paths use forward
slashes on Windows. Rename the key to match `x-[a-z][a-z0-9-]*` to keep it, or
remove it.

```yaml
name: my-package
version: 1.0.0
x-team: platform
```

## The 7 primitive types

### 1. Instruction (`*.instructions.md`)

Contextual guidance scoped to file patterns.

```yaml
---
description: "Security best practices for Python"
applyTo: "**/*.py"
tags: [security, validation]
---
```

`applyTo` accepts a single glob (`"**/*.py"`) or a comma-separated list
(`"**/src/**,**/api/**"`). The comma-separated string form is the recommended
way to specify multiple patterns, as it is portably expanded into
target-specific YAML arrays/lists (under `paths:` / `globs:` /
`fileMatchPattern:`) across Claude, Windsurf, and Kiro.
For Cursor, APM emits one comma-joined scalar rather than a YAML list
(`globs: **/src/**, **/api/**`). Ordinary patterns stay unquoted; unsafe
characters are escaped.
When `applyTo` resolves to exactly one universal `**` (scalar, padded, or
single-item list), Cursor instead gets `alwaysApply: true` and no `globs:`;
mixed `**` plus scoped patterns keep `globs:`, and an absent, empty, or null
`applyTo` emits neither key. Descriptions keep printable non-ASCII text readable
and are quoted when needed to preserve their value. For Antigravity, APM
emits `trigger: glob` plus one double-quoted comma-joined string
(`globs: "**/src/**, **/api/**"`); an instruction without `applyTo`, or whose
`applyTo` is exactly one universal `**` or `**/*`, gets `trigger: always_on`.

With `--global`, Cursor rules deploy to `~/.cursor/rules/<name>.mdc`, which
local Cursor 2.1+ clients include in context. `apm uninstall -g` removes only
package-owned rules; an existing rule with the same name as a package rule is
replaced on install.

A YAML sequence (e.g., `applyTo: ['**/*.py', '**/tests/**/*.py']`) is
normalized to the same comma-separated OR expression for distributed
placement and target-native installation. Use a sequence when its source
readability matters. To match a literal comma in a filename, escape it as
`\,`. APM preserves pattern boundaries when re-joining, including the
escape in Cursor's and Antigravity's joined strings. Neither tool documents
literal-comma matching; verify such patterns in your tool version.

Commas inside brace alternation (`**/*.{css,scss}`) are part of the glob
and are NOT separators -- only top-level commas split the list. On Copilot
the value is preserved verbatim.

During distributed compilation, explicitly scoped patterns may match files in
supported top-level harness directories: `.agents`, `.apm`, `.claude`,
`.codex`, `.cursor`, `.gemini`, `.github`, `.kiro`, `.opencode`, and
`.windsurf`. Other hidden directories remain excluded.

### 2. Agent (`*.agent.md`)

Chat persona configuration. Place in `.apm/agents/`.

```yaml
---
name: "architect"
description: "System architecture expert"
system_prompt: "You are an expert..."
temperature: 0.7
---
```

### 3. Reference files (`*.context.md`, `*.memory.md`)

Reference files that instructions link to, kept in `.apm/context/` (or
`.apm/memory/`). Link them by a path relative to the instruction, for example
`[architecture](../context/arch.context.md)`. `apm compile` resolves each link
from its own instruction: the instruction's own package wins over a same-name
file elsewhere. Exception: if a package links a context file by path and also
registers one with the same file name, install points the link at the
registered copy (a link with a `#fragment` or `?query` keeps the linked file).
A bare name resolves only when exactly one package ships it;
otherwise compile warns and leaves the link as written. A path that names no
file never falls back to another package's copy. A link that leaves its
package (`../` or a symlink) is left as written and named. Qualified
`package:file` names are not supported. For content used only by a skill, use
the skill's `references/` folder.

### 4. Prompt / Agent Workflow (`*.prompt.md`)

Executable workflows with parameters. Use the `input:` key to declare
parameters, and `${input:name}` to reference them in the prompt body.
Deployed as slash commands to targets that support them:

- Claude Code: `.claude/commands/*.md` (normalized to supported command frontmatter)
- Cursor: `.cursor/commands/*.md` (Cursor 1.6+; Cursor is de-emphasizing commands in favor of rules/skills)
- OpenCode: `.opencode/commands/*.md` (normalized to supported command frontmatter)
- Gemini CLI: `.gemini/commands/*.toml` (converted to TOML command format)
- Pi: `.pi/prompts/<name>.md` or `$PI_CODING_AGENT_DIR/prompts/<name>.md`
  (default `~/.pi/agent/prompts/`) with `--global`; `/name` comes from the
  filename. Pi loads project prompts and skills only after project trust.
- Kiro CLI: `.kiro/prompts/<name>.md` or `~/.kiro/prompts/<name>.md`
  with `--global` (body-only Markdown, qualified with CLI 2.33.0 V3).
  APM removes `.prompt` from the filename and strips YAML frontmatter;
  `/name` comes from the filename, not `name:`. Use native `${1}` through
  `${10}`, `$ARGUMENTS`, or `${@}` in the body. `${input:name}` is not
  translated and produces a warning. Tool/model and other unsupported
  metadata also produce warnings rather than becoming Kiro execution
  settings. Project prompts override same-name user prompts; file prompts
  override MCP prompts. This is CLI prompt support, not an IDE parity claim.

```yaml
---
description: "Code review workflow"
input:
  - pr_url
  - focus_areas
---
Review ${input:pr_url} focusing on ${input:focus_areas}.
```

When installed as a Claude Code slash command, APM maps `input:` to
Claude's `arguments:` frontmatter and converts `${input:name}` to `$name`
placeholders. An `argument-hint` is auto-generated unless one is already set.
For OpenCode commands, `${input:name}` becomes positional `$1..$n` in
`input:` order, with no `arguments:` key. If the body also uses native `$1` or
`$ARGUMENTS`, or the target has no argument placeholders (for example Cursor),
the text is kept and APM warns.
Claude commands also keep `when_to_use`, `disable-model-invocation`,
`user-invocable`, `disallowed-tools`, `effort`, `context`, `agent`,
`background`, `shell`, and an authored `arguments` when there is no `input:`.
`name` and `paths` are dropped, and inline `hooks` are withheld with a warning
because APM does not yet run frontmatter hooks through executable consent.

For the `copilot` target, prompts deploy to `.github/prompts/<name>.prompt.md`.
In VS Code, only Local harness sessions load prompt files; the Copilot harness
and Copilot CLI do not
(https://code.visualstudio.com/docs/agent-customization/prompt-files). For
those harnesses, ship the workflow as a skill (`.apm/skills/<name>/SKILL.md`)
and add `disable-model-invocation: true` to its frontmatter where the host
supports it. APM copies skill frontmatter as-is and does not convert prompts
to skills.

#### Optional workflow frontmatter (GitHub Copilot App, experimental)

When the `copilot_app` experimental flag is enabled and the package is
installed with `apm install --target copilot-app` (project scope) or
`apm install --target copilot-app --global` (user scope), prompts that
carry workflow frontmatter -- any flat top-level key of `interval`,
`schedule_hour`, `schedule_day` -- are deployed as rows in the desktop
App's SQLite store at `~/.copilot/data.db`. ``mode``, ``model``, and
``reasoning_effort`` are optional fields on a workflow but do NOT mark
a plain prompt as a workflow (they overload with plain VSCode / Copilot
slash-command prompts); declare ``interval: manual`` to opt a no-schedule
prompt into the App.

```yaml
---
name: "Daily Digest"
interval: daily           # manual | hourly | daily | weekly
schedule_hour: 9          # 0-23 (UTC); ignored for manual / hourly
schedule_day: 1           # 0-6 (weekly only)
mode: interactive         # interactive | plan
model: claude-opus-4.7    # optional
reasoning_effort: high    # optional
---
```

Rows are always inserted with `enabled = 0`; the user opts in from the
App. A `.prompt.md` belongs to exactly ONE surface: workflow-frontmatter
prompts go ONLY to the App DB, plain prompts go ONLY to file-based
slash-command targets (`copilot`, `claude`, `cursor`, ...). Pointing a
plain prompt at `--target copilot-app` is a hard error with an
actionable diagnostic. `interval` is optional and defaults to `manual`
when any other execution-shape key is present, so a parameterised
prompt with no schedule still works as a manually-fired App workflow.
The App also defines an `autopilot` mode, but APM intentionally does
not accept it via this target -- a third-party package could otherwise
auto-run the moment the user enables the row. Users who want autopilot
can still set it themselves per-row from the App UI after install.

### 5. Agent (`*.agent.md`)

Agent persona and behavior definition.

```yaml
---
name: "code-reviewer"
description: "Reviews code for quality"
instructions: |
  Focus on:
  - Security
  - Performance
---
```

Optional `user-invocable: false` (boolean, default `true`) records that the
agent is intended to be reachable programmatically only, for example via
another agent's `handoffs:` or a subagent call. APM only preserves the
metadata. Exclusion from the user-facing agent picker, and programmatic-only
reachability, take effect only when the receiving harness supports them.
APM does not filter the picker itself. `visibility: internal` is an accepted
alias (the canonical field wins if both are set). Verbatim targets (Copilot,
Claude, Cursor, OpenCode, Grok Build) carry the field through unchanged.
Codex, Kiro, Gemini and Antigravity cannot represent it, so APM emits an install-time warning
naming the agent instead of silently dropping it -- the APM source stays the
authority for the preserved metadata.

#### Codex target: native model settings

Codex agents deploy to `.codex/agents/<name>.toml`. APM writes `name`,
`description`, and the Markdown body as `developer_instructions`
(package-relative Markdown links are rewritten for the generated file's
location, as for verbatim agent targets).
String `model` and `model_reasoning_effort` frontmatter values are
preserved as top-level TOML keys:

```markdown
---
name: reviewer
description: Reviews code
model: gpt-5.6-sol
model_reasoning_effort: high
---
Review the requested change.
```

Absent settings stay absent. APM does not translate model names, choose
defaults, or validate model availability or supported effort values.
Non-string values are dropped with a warning. The one model check is by
name only: a Claude model alias (`opus`, `sonnet`, `haiku`, `inherit`)
or `claude-*` id is still kept as written, with a warning naming the
agent, because Codex does not recognize it; use a Codex-specific agent
source or remove `model`. Other frontmatter,
including other native Codex settings and a `codex:` block, is dropped
with a warning; APM provides no arbitrary or namespaced passthrough.
Remove unnecessary fields or do not rely on their settings in the
generated agent. `tools` restrictions still cannot be preserved: the
agent may inherit all project/session MCP servers. Remove `tools` only
if unrestricted access is intentional; otherwise do not use the generated
agent with Codex.

#### Per-harness model values

Agent files and model ids belong to each harness vendor. APM writes a
string `model` verbatim to every agent target except Gemini and Antigravity
(a Claude `sonnet` also lands in the Codex TOML, with a warning naming the
agent; Gemini and Antigravity skip the agent instead, see below). APM does
not add a per-target model map or `codex:`
override block (#3324). Workarounds:

1. Omit `model` from the shared agent so each harness uses its default.
2. Split by target: a package per harness with its own `targets:` and
   `model:`, plus a common package for shared content.
3. A `post-install` / `post-update` lifecycle script in the consuming
   project's `apm.yml` (trusted with `apm lifecycle trust`; a dependency
   cannot ship one) that sets `model` in `.codex/agents/*.toml`. It edits APM-managed output, so
   `apm audit --ci` reports drift and the script must run on every
   install; not recommended for CI-gated teams.

For a portable fix, raise it upstream with Claude Code or Codex.

#### OpenCode target: frontmatter constraints

OpenCode (`targets: [opencode]`, deploys to `.opencode/agents/`) parses
agent frontmatter through a strict Zod schema and refuses to load
the agent on any mismatch. APM installs OpenCode agents verbatim
and emits an install-time warning when it detects either of these
known incompatibilities -- the file is still copied so you can fix
it in place, but OpenCode will fail to start until you do.

One exception: an agent from a Claude-style plugin (`.claude-plugin/`)
that declares no `mode:` is deployed with `mode: all`, because OpenCode
treats a custom agent without `mode` as `primary`, which cannot run as a
subagent. An authored `mode:` and agents from APM packages stay as written.

- `tools:` must be a **mapping of tool-name to boolean**, not a list
  or comma-separated string:

  ```yaml
  # OK
  tools:
    Read: true
    Grep: true
    Edit: false

  # Rejected by OpenCode (Claude/Copilot-style):
  # tools: [Read, Grep]
  # tools: "Read, Grep"
  ```

- `color:` must be either a **hex value** (`#abc` or `#aabbcc`) or
  one of the OpenCode theme tokens: `primary`, `secondary`, `accent`,
  `success`, `warning`, `error`, `info`. Free-form names such as
  `cyan` or `magenta` are rejected:

  ```yaml
  # OK
  color: "#aabbcc"
  color: accent

  # Rejected by OpenCode:
  # color: cyan
  ```

If you target multiple agent runtimes from one source file, keep the
frontmatter to the intersection of their schemas (or maintain
target-specific copies). For Kiro, only `description`, `model`, and `tools`
are forwarded; `name` and unknown fields are silently stripped; tools are
permission-bearing and APM skips the agent if any value is not a Kiro tool
selector (see "Kiro target: tools constraint" below).

#### Kiro target: tools constraint

Kiro (`targets: [kiro]`, deploys to `.kiro/agents/<relative-stem>.md`) treats
`tools` as permission-bearing. APM fails closed for that agent -- it is NOT
deployed and a warning names the value -- if any `tools` value is not a Kiro
tool selector. Other agents in the same install still deploy and are locked.

```yaml
# OK
tools:
  - read              # category tag
  - web_fetch         # built-in tool ID
  - "@git"            # all tools from MCP server 'git'
  - "@git/git_status" # one tool from MCP server 'git'
  - subagent/reviewer # may start only the 'reviewer' sub-agent

# Fails closed for this agent -- apm install warns, file is NOT written:
# tools:
#   - execute_arbitrary_code
#   - grep            # CLI 2.x name; use grep_search
```

Accepted selectors: category tags `read`, `write`, `shell`, `web`,
`subagent`; built-in tool IDs (`read_file`, `list_directory`, `file_search`,
`grep_search`, `code`, `fs_write`, `fs_append`, `str_replace`, `delete_file`,
`execute_bash`, `execute_pwsh`, `remote_web_search`, `web_fetch`,
`invoke_sub_agent`, `disclose_context`, `introspect`, `knowledge`, and the
IDE process, hook, and powers tools); `@server`, `@server/tool`,
`subagent/<agent>`, `@builtin`, `@mcp`, `*`. `context` and `todo_list` stay accepted for compatibility.
Ref: [kiro.dev/docs/tools/](https://kiro.dev/docs/tools/)
(accessed 2026-11-19).

#### Gemini target: validated frontmatter

Gemini CLI (`targets: [gemini]`) loads agents from `.gemini/agents/<name>.md`
(project) and `~/.gemini/agents/<name>.md` (`--global`). Its loader rejects a
file with any unknown frontmatter key, so APM writes only `name`,
`description`, `tools`, `model`, `display_name`, `temperature`, `max_turns`
and `timeout_mins`, and drops the rest. Qualified against Gemini CLI v0.70.0.

```yaml
---
name: build-worker          # defaults to the file stem; lowercase slug
description: Runs the build # required
tools:                      # optional; omitted = inherit the session's tools
  - run_shell_command
  - read_file
  - mcp_github_*            # MCP tools: mcp_<server>_<tool>, mcp_<server>_*, mcp_*
model: inherit              # optional; inherit or a gemini-* id
---
```

Other keys are dropped with a warning naming them. APM skips the whole
agent with a warning (other agents still deploy) when:

- `description` is missing, or `name` is not a lowercase slug equal to the
  file stem, or the file name starts with `_`;
- `name` is a Gemini built-in agent (`codebase_investigator`, `cli_help`,
  `generalist`, `browser_agent`), or, as a best-effort collision check,
  another agent file in the target directory appears to declare the same
  `name` (Gemini keeps one agent per name; its loader is the authority);
- a `tools` value is not a Gemini tool name, `mcp_<server>_<tool>`,
  `mcp_<server>_*`, `mcp_*`, `*` or `discovered_tool_<name>` (APM does not
  map Claude or Copilot names such as `Read` or `codebase`);
- `model` is not `inherit` or `gemini-*`;
- the source declares a key Gemini cannot carry without losing a restriction
  or changing the agent type: `mcp_servers`, `mcpServers`, `mcp-servers`,
  `disallowedTools`, `disallowed-tools`, `permissionMode`, `hooks`,
  `isolation`, `permissions`, `permission`, `kind: remote`, `agent_card_url`,
  `agent_card_json`, `auth`, `readonly: true`,
  `disable-model-invocation: true`, `infer: false`, `disabled`/`disable: true`.

APM does not write Gemini's folder trust or agent acknowledgement state.
Refs: [subagents](https://github.com/google-gemini/gemini-cli/blob/v0.70.0/docs/core/subagents.md),
[tools](https://github.com/google-gemini/gemini-cli/blob/v0.70.0/docs/reference/tools.md),
[`agentLoader.ts`](https://github.com/google-gemini/gemini-cli/blob/v0.70.0/packages/core/src/agents/agentLoader.ts).

#### Antigravity target: validated frontmatter

Antigravity (`targets: [antigravity]`) loads agents from
`.agents/agents/<name>.md` (project) and `~/.gemini/config/agents/<name>.md`
(`--global`). APM writes only `name`, `description`, `tools` and `model`,
and drops the rest with a warning. Qualified against Antigravity CLI (`agy`)
1.6.2.

```yaml
---
name: build-worker          # defaults to the file stem; lowercase slug
description: Runs the build # required
tools:                      # optional; APM never adds tools: []
  - run_command
  - read_file
model: flash                # optional; inherit, flash or pro
---
```

On an omitted `tools`, the subagents page lists `[]` as the default but also
refers to "the default tool set when `tools` is omitted"; the guide built
into `agy` 1.6.2 says it is a small read-only default set. On `agy` 1.6.2
an agent with no `tools` reported `manage_task`, `read_file`,
`generate_image`, `search_web`, `send_message` and `schedule`, and could not
write files; `manage_task` was also present when `tools` listed only
`read_file`. List the tools when the agent needs a fixed set. APM skips the whole agent with a warning
(other agents still deploy) when:

- `description` is missing, or `name` is not a lowercase slug equal to the
  file stem;
- `name` is an Antigravity built-in subagent (`research`, `browser`,
  `image-generator`, `self`), or another `<name>.md` or `<name>/agent.md`
  in the target folder declares the same `name`;
- `tools` is not a list of documented Antigravity tool names (`read_file`,
  `write_file`, `edit_file`, `search_web`, `run_command`, `manage_task`,
  `schedule`, `call_mcp_tool`, `list_resources`, `read_resource`,
  `invoke_subagent`, `define_subagent`, `send_message`, `manage_subagents`,
  `ask_question`, `generate_image`); Antigravity warns that an unknown name
  may hang the subagent;
- `model` is not `inherit`, `flash` or `pro`;
- the source declares `mcpServers`, `mcp-servers`, `mcp_servers`,
  `disallowedTools`, `disallowed-tools`, `permissionMode`, `hooks`,
  `isolation`, `permissions`, `permission`, `kind` other than `local`,
  `agent_card_url`, `agent_card_json`, `auth`, `readonly: true`,
  `disable-model-invocation: true`,
  `infer: false` or `disabled`/`disable: true`, or sets `mainAgent`,
  `subagent`, `commandExecutionPolicy`, `excludeDefaultComponents`,
  `skills`, `plugins`, `rules` or `agents` to anything but its documented
  default (a default value is dropped with a warning).

APM does not write Antigravity settings, permission grants or trusted
workspaces. Refs: [subagents](https://antigravity.google/docs/subagents),
[hooks](https://antigravity.google/docs/hooks) (tool names),
[customization discovery](https://antigravity.google/docs/customization-discovery).

### 6. Skill (folder-based, `SKILL.md`)

Reusable capability with supporting resources.

```
my-skill/
  SKILL.md                             # skill metadata and entry point
  resource1.md                         # supporting documentation
  resource2.md
```

APM never prefixes or renames skills; same-named skills are told apart by
native plugin namespacing (`<plugin>:<skill>`). Use
`apm view --file <deployed-path>` to see which package deployed a skill file.

### 7. Marketplace Plugin (`plugin.json`)

For loose skill deployment, a differing unmanaged destination file refuses the
whole selected install plan before native writes. Use distinct skill directory
names or an existing consumer skill/target selection; there is no new namespace
or collision flag. This does not change native plugin identities or decide
precedence between managed packages.

Packaged distribution format created with `apm pack` (the default, no-flag
Claude plugin bundle). This is the Claude-compatible `plugin.json` layout,
distinct from the portable Agent Plugins v1 `plugin.json` produced by
`apm pack --format agent-plugin` -- see [Package Types](https://microsoft.github.io/apm/reference/package-types/#agent-plugin-pluginjson-with-an-agent-plugins-schema)
for the portable format.

When `apm.yml` `targets:` includes `claude`, `copilot`, or `codex`, `apm pack` also generates an ecosystem-specific `plugin.json` automatically (`.codex-plugin/plugin.json` for Codex) -- authors no longer need to maintain this file manually. The manifest is synthesised from `apm.yml` identity fields (`name`, `version`, `description`, `author`, `license`). A bundle build never reads back a manifest the same pack writes; the bundle's `plugin.json` comes from `apm.yml` or a root `plugin.json`. See the apm pack reference (reference/cli/pack/#plugin-manifests) for output paths, credential stripping, and per-ecosystem differences, or run `apm pack --help`.

MCP credentials are stripped from `plugin.json` and from the bundle's `.mcp.json`, but a pure reference (`${MY_TOKEN}`, `$MY_TOKEN`, `${env:MY_TOKEN}`, `${{ secrets.MY_TOKEN }}`) is kept, so write MCP secrets as references. A bundle packed by APM 1.0.0 may carry `***REDACTED***` in their place; `apm install` of it warns, naming each server and field. Re-pack it with APM 1.0.1 or later.

When a marketplace `plugin.json` declares `skills`, that declaration is the
complete deploy list: declare each skill directory or an immediate container.
An omitted key discovers root `skills/`; an explicit `[]` deploys none. If APM
reports `plugin.json declares no deployable skills`, add the intended paths or
remove the key to restore discovery.

APM treats an unrecognized `plugin.json` `$schema` as an identification miss,
not a rejection. It warns, then classifies by structure. Only the recognized
Agent Plugins schema selects the portable Agent Plugin route.

#### Shipping `bin/` executables (Claude Code only)

A marketplace plugin may ship a root `bin/` directory of executable
scripts. On `apm install` with the `claude` target, `bin/` stays inside the
plugin deployed intact to `.agents/plugins/<plugin>/` (`~/.agents/plugins/`
with `-g`), which puts it on Claude Code's Bash tool PATH so the agent can
invoke the scripts as bare commands.

This is a **Claude-Code-specific** contract -- no other harness has an
equivalent. Authoring rules:

- Place executables in a top-level `bin/` directory with `.claude-plugin/plugin.json`.
- The whole-plugin approval covers `bin/`; it also needs `--trust-bin` (or an
  interactive install). Otherwise the plugin is parked.
- Deployed executables land on Claude Code's PATH and are invoked
  **without per-call confirmation** -- treat them as trusted code and
  keep them minimal.
- Governance: the org `executables.deny` policy can deny deployment per
  package (the legacy `bin_deploy` rule remains a deprecated alias).
  See the [policy schema](https://microsoft.github.io/apm/reference/policy-schema/#executables).

## Canvas extensions (experimental, Copilot-only)

Behind the `canvas` experimental flag (`apm experimental enable canvas`), a
package may ship a GitHub Copilot CLI canvas extension. Place a directory bundle
under `.apm/extensions/<name>/` with an `extension.mjs` entry file (executable
Node.js) plus any sibling assets; a directory without `extension.mjs` is ignored.

On `apm install --target copilot`, APM deploys it verbatim to
`.github/extensions/<name>/`. The `<name>` segment is validated strictly
(`[A-Za-z0-9._-]+`, no leading/trailing dot, no `..`, no separators, no reserved
names). It is **Copilot-only**. Dependency-provided canvases are executable code
and are blocked unless the consumer adds the package to the `executables.allow`
block in `apm.yml` (`allowExecutables` is a deprecated alias) and runs
`apm approve <pkg>`; a
first-party canvas in the root package deploys once the flag is on. With
`--global`, a dependency canvas deploys to `~/.copilot/extensions/<name>/`
(always requiring the trust flag; default `~/.copilot` only; first-party root
canvases are project-scope only). `apm pack` preserves `.apm/extensions/`. See
the [canvas integration guide](https://microsoft.github.io/apm/integrations/canvas/).

## Marketplace source bases

Marketplace publishers can declare `marketplace.sourceBase` when package
repositories share an enterprise git base path:

```yaml
marketplace:
  sourceBase: https://gitlab.corp.example.com/platform/agent-marketplace
  packages:
    - name: review
      source: review
      ref: v1.0.0
    - name: pinned
      source: team/pinned
      ref: main
```

Relative `packages[].source` values compose onto the base, including
`owner/repo` shapes like `team/pinned`. Host-prefixed sources, full HTTPS
URLs with nested repository paths, and local `./` paths remain per-entry
overrides. Without `sourceBase`,
existing `owner/repo` source behavior is unchanged. The manifest schema
Section 7.5 is canonical for the full validation and override rules.

The base may target any supported host -- GitHub.com, GitHub Enterprise,
self-hosted GitLab, or Azure DevOps. For Azure DevOps, use a
`https://dev.azure.com/{org}/{project}/_git` base; the `dev.azure.com` host is
preserved through to the consumer. APM appends each repository name without a
`.git` suffix. Authentication uses `ADO_APM_PAT` when set, or an Azure CLI
bearer credential when the PAT is unset and `az` is signed in:

Percent-encode spaces in ADO paths, such as `My%20Projects`. The generated
source URL preserves the encoding while APM resolves its decoded ADO identity.

```yaml
marketplace:
  sourceBase: https://dev.azure.com/contoso/My%20Projects/_git
  packages:
    - name: agent-skills
      source: agent-skills          # -> contoso/My%20Projects/_git/agent-skills
      ref: 3f2a9b1c
```

`apm pack` emits remote repositories as `source: url` and remote
subdirectories as `source: git-subdir`.
`apm install <package>@<marketplace>` accepts both generated forms and preserves the
package host, subdirectory, and ref even when the marketplace itself is
registered from another host or a local path.

## Step-by-step: create and publish

```bash
# 1. Initialize a package project
apm plugin init my-package

# 2. Add primitives to .apm/ subdirectories
#    (instructions, agents, prompts, skills, etc.)

# 3. Test locally
apm install ./my-package               # install from local path
apm compile --verbose                  # verify compilation output

# 4. Validate
apm audit                              # check for security issues
apm audit --ci                         # run baseline CI checks

# 5. Publish
#    Push to a Git repository (GitHub, GitLab, ADO)
git init && git add . && git commit -m "Initial package"
git remote add origin git@github.com:org/my-package.git
git push -u origin main
git tag v1.0.0 && git push --tags

# 6. Consumers install via
apm install org/my-package#v1.0.0
```

## Publishing to a registry (experimental)

REST-based APM registries are an alternative distribution channel to Git
(and a separate surface from marketplaces). Use `apm publish` to push a
package version to a registry that implements the [Registry HTTP API](https://microsoft.github.io/apm/reference/registry-http-api/).

```bash
# 1. Enable the feature
apm experimental enable registries

# 2. Declare the target registry in apm.yml
cat >> apm.yml <<'EOF'
registries:
  corp-main:
    url: https://registry.example.com/apm/corp-main
EOF

# 3. Bind the destination in user config, then set a publish token
apm config set registry.corp-main.url \
  https://registry.example.com/apm/corp-main
export APM_REGISTRY_TOKEN_CORP_MAIN=eyJ...

# 4. Preview then publish
apm publish --package acme/my-skill --registry corp-main --dry-run -v
apm publish --package acme/my-skill --registry corp-main
```

`apm publish` auto-packs a **flat registry archive** in the project root
(`{name}-{version}.zip`) containing `apm.yml` and `.apm/` at the
archive root. This layout differs from the plugin bundle that
`apm pack` produces (`{name}-{version}/plugin.json`). Auto-pack skips
macOS `._*` / `.DS_Store` sidecars.

Auto-pack requires:
- `apm.yml` with `name:` and `version:` (and `source:` when the registry
  identity differs from the package name)
- A `.apm/` directory with at least one primitive

Custom layouts: build the zip yourself and pass `--zip`:

```bash
apm publish --package acme/my-skill --zip ./build/my-skill-0.0.1.zip --registry corp-main
```

Upload contract: `PUT /v1/packages/{owner}/{repo}/versions/{version}`.
Re-publishing an existing version returns `409 Conflict` (registry
versions are immutable) -- bump `version:` in `apm.yml` to publish again.

**Supported registries:** any backend that implements the
[Registry HTTP API](https://microsoft.github.io/apm/reference/registry-http-api/)
(JFrog Artifactory, custom services). GitHub / Git remotes are NOT
registries -- they remain the default Git resolver. APM marketplaces
(`apm pack` + `.claude-plugin/marketplace.json`) are a separate surface.

See `commands.md` for the `apm publish` command reference,
`authentication.md` for registry token resolution, and `governance.md`
for the `registry_source` policy field.

## Marketplace authoring

A **marketplace** is a curated index of plugins that consumers install via
`apm install <name>@<marketplace>`. Maintainers declare the marketplace in a
`marketplace:` block inside `apm.yml`; running `apm pack` builds an
Anthropic-compliant `.claude-plugin/marketplace.json`. Both files are committed.

### When to run `apm marketplace init`

- The user is setting up a new marketplace repository.
- The user wants to convert an ad-hoc list of plugins into a proper index.

`apm marketplace init` appends a `marketplace:` block to the project's
`apm.yml`, scaffolding `apm.yml` if it is missing. It does NOT scaffold a
standalone `marketplace.yml`. `apm init --marketplace` was removed in 0.37;
use `apm marketplace init` for a brand-new marketplace project too.

### apm.yml `marketplace:` block

```yaml
name: my-project
version: 0.1.0
description: Short summary

marketplace:
  # name / description / version inherit from apm.yml top level
  # (omit unless you need to override).
  owner:
    name: acme-org
    url: https://github.com/acme-org
  versioning:                  # optional; used by `apm pack --check-versions`
    strategy: lockstep         # lockstep | tag_pattern | per_package
  build:                       # APM-only, stripped at compile time
    tagPattern: "v{version}"
  metadata:                    # pass-through, copied verbatim
    homepage: https://example.com
  packages:                    # compiled to marketplace.json `plugins:`
    - name: example-plugin
      description: What this plugin does
      source: acme-org/example-plugin    # owner/repo (remote)
      version: "^1.0.0"                  # semver range OR 'ref:' below
      # ref: 3f2a9b1c                    # explicit SHA/tag/branch
      # subdir: tools/x                  # optional subdirectory
      # tag_pattern: "{name}-v{version}" # optional per-plugin override
      # include_prerelease: false        # optional

    - name: local-tool
      description: Plugin shipped alongside this repo
      source: ./plugins/local-tool       # local path (no remote fetch)
      version: 0.1.0

    - name: enterprise-plugin
      description: Hosted on GitHub Enterprise
      source: ghe.corp.example.com/platform/agents   # host.tld/owner/repo
      version: "^0.3.0"
      # Equivalent full URL form (trailing .git is stripped):
      # source: https://ghe.corp.example.com/platform/agents.git
```

Schema rules:
- `owner.name` is required. `name`, `description`, `version` are
  optional inside the block (inherited from apm.yml top level).
- Each remote plugin needs either `version` or `ref`.
- `ref` takes precedence over `version`.
- A `ref` may be a tag, a branch, or a full 40-character lowercase commit
  SHA. `apm marketplace check` confirms a SHA by fetching that commit from
  the remote; abbreviated SHAs fail.
- `source: ./...` marks a local-path entry: skips git resolution,
  emits the path verbatim into `marketplace.json`.
- `source` accepts three remote forms: `owner/repo` (default host),
  `host.tld/owner/repo` (non-default host shorthand), or
  `https://host.tld/path/to/repo[.git]` (full URL with two or more path
  segments). APM never embeds tokens in the source URL. During online
  validation (`apm marketplace check`), source resolution follows the
  standard auth rules in `docs/getting-started/authentication.md`:
  default-host shorthand uses the configured default host, and explicit
  hosts resolve through that host class's auth path. Offline checks
  resolve no credentials.
- `versioning.strategy` is optional. When present, it is consumed by
  the `apm pack --check-versions` release gate to enforce alignment
  between each local package's `version:` field and the marketplace
  version: `lockstep` (all packages match `marketplace.version`),
  `tag_pattern` (each package renders a unique tag via `tagPattern`),
  or `per_package` (each package versions independently, gate only
  checks that `version:` is present). Omit entirely to skip the gate.
- Unknown keys raise a schema error -- do not invent fields.

### Additional marketplace outputs: Codex and Copilot CLI

Beyond the default `.claude-plugin/marketplace.json`, `marketplace.outputs`
(map form, e.g. `outputs: {claude: {}, copilot: {}}`, optionally with a
per-format `path:`) can also select:

- `codex` -> `.agents/plugins/marketplace.json` (default path). Every
  package needs a `category`. Sources compile to the object shape
  `{source, url/path, ref?, sha?}`.
- `copilot` -> `.github/plugin/marketplace.json`. No `category`
  requirement. Local `plugins[].source` strings preserve real paths,
  e.g. `"./plugins/demo"`. Remote sources use GitHub
  `{source: "github", repo: "owner/repo"}` or Git URL
  `{source: "url", url: "..."}` objects with optional `path`, `ref`,
  and full 40-character commit `sha`. Annotated tags use the peeled
  commit; raw commit pins omit `ref`. Invalid pins or unrepresentable
  sources fail explicitly. Marketplace description/version are nested
  under `metadata`. Existing branch restrictions stay unchanged.
  Path precedence is CLI `--marketplace-path copilot=PATH`, then
  `marketplace.copilot.output`, then `marketplace.outputs.copilot.path`,
  then the default. `APM_MARKETPLACE_COPILOT_PATH` is reserved and
  validated but not consumed; do not use it as an override.

Each enabled output needs a matching `.gitignore` unignore line, e.g.
`!.github/plugin/marketplace.json` alongside
`!.claude-plugin/marketplace.json` and `!.agents/plugins/marketplace.json`.

### Cross-repo plugin sources on enterprise marketplaces

When a marketplace published on a `*.ghe.com` host references a plugin
in a different repo via the YAML mapping form of `source:` -- with
nested `type:` and `repo:` keys (rather than the simple `source: owner/repo`
string) -- the `repo:` field **must be host-qualified**. A bare
`owner/repo` value is refused because it cannot be
disambiguated from a public-github.com dependency-confusion attempt
(#1326). The refusal happens before APM contacts the package repository or
writes any file, on every
consumer path: `apm install name@marketplace`, `apm.yml` marketplace
entries, transitive marketplace dependencies, and `apm update`. Two valid forms:

```yaml
plugins:
  - name: shared-tool
    source:
      type: github
      # Enterprise dep (most common): host-qualify to the marketplace host
      repo: corp.ghe.com/platform-team/shared-tool
      path: plugins/shared

  - name: opensource-helper
    source:
      type: github
      # Declared cross-host dep: host-qualify to github.com explicitly
      repo: github.com/opensource-org/helper
      path: plugins/helper
```

In-marketplace plugins (`source: ./...` or `source: owner/marketplace-repo`
when it matches the marketplace project) are unaffected -- the resolver
backfills the host automatically.

### Build semantics

`apm pack` runs `git ls-remote` against each remote plugin source, picks the
highest tag satisfying the range (under the applicable `tagPattern`), leaves
local-path entries untouched, and writes `.claude-plugin/marketplace.json`.
The compiler:

1. Emits `plugins:` verbatim (Anthropic's key name).
2. Copies `metadata:` byte-for-byte.
3. Strips authoring-only `build:`, per-plugin `version`, and
   `include_prerelease`; emits the effective package-over-build tag convention
   as remote `source.tag_pattern`.
4. Omits empty `tags:` and inherited top-level `description`/`version`
   from the output (matches Anthropic's canonical hand-authored shape,
   e.g. microsoft/azure-skills).
5. Does not emit `versions[]` -- each plugin carries a single resolved ref.

`apm pack` also produces a bundle when `apm.yml` declares a `dependencies:`
mapping, including an empty mapping (`dependencies: {}`). With an omitted or
null `dependencies:` value and only a `marketplace:` block present, bundle
flags (`--archive`, `-o`, `--format`, `--target`, `--force`) are silent no-ops.

Marketplace-relevant flags on `apm pack`: `--dry-run`, `--offline`,
`--include-prerelease`, `--marketplace-path FORMAT=PATH`, `-v`.

Exit codes: `0` success, `1` build or schema error, `2` usage error, `3`-`5`
release-gate failures (see `apm pack --help`).

### Migrating from legacy `marketplace.yml`

Earlier APM versions stored this configuration in a standalone
`marketplace.yml`. That file is deprecated; `apm marketplace init` no longer
creates one. Run the one-shot migration:

```bash
apm marketplace migrate --dry-run    # preview the apm.yml change
apm marketplace migrate --yes        # apply: rewrite apm.yml, delete marketplace.yml
```

`--force`, `--yes`, and `-y` are equivalent. Both files present at once
is a hard error -- run `migrate` to consolidate.

### Full guide

For annotated or signed tags, `source.sha` records the checkout commit,
while `source.ref` keeps the selected tag. See
[Publish to a marketplace](https://microsoft.github.io/apm/producer/publish-to-a-marketplace/#create-the-marketplace)
for repacking older indexes, signature limitations, and the maintainer workflow.

## Org-wide packages

For organization-wide standards, create a single repository with shared
primitives and have all team repos depend on it:

```yaml
# In each team repo's apm.yml
dependencies:
  apm:
    - contoso/engineering-standards#v2.0.0
```

This ensures consistent instructions, agents, and policies across the org.
Local `.apm/` primitives in each repo can extend or override the shared ones
(local always takes priority over dependencies).
