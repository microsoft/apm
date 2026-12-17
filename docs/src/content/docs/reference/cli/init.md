---
title: apm init
description: Create an APM project or discover existing local packages.
sidebar:
  order: 1
---

## Synopsis

```bash
apm init [PROJECT_NAME] [OPTIONS]
apm init --discover [OPTIONS]
```

## Description

Creates a minimal `apm.yml` in the current directory or in a new
`PROJECT_NAME` subdirectory. Auto-detects name, author, and description
so you can start running `apm install` immediately. With `--yes`,
`--name`, `--description`, `--version`, and `--author` set those `apm.yml`
fields without prompts.

With `--discover`, inventories existing skill and package
directories in recognized layouts, and the plugins and MCP servers that
Claude Code and GitHub Copilot settings already declare. It
does not copy, translate, or execute their content. It reads each target's
skills where `apm install` places them, at either scope (for example
`agent-data/workflows/` for grok-bot, and with `--global` `~/.pi/agent/skills`
or `~/.hermes/skills`). Add `--apply` (or `--write`)
to merge missing local package references, plugins, and MCP servers into `apm.yml`;
`--apply` implies `--discover`. At project scope it also pins each accepted skill
folder in place in `apm.lock.yaml` (its `local_path`), deploying nothing. The skill
is declared, not installed: `apm install --frozen` and `apm audit --ci` ask for
`apm install` until one has run.

To scaffold a plugin, use [`apm plugin init`](../plugin/); to add a
marketplace authoring block, use [`apm marketplace init`](../marketplace/).

## Arguments

| Argument | Description |
|---|---|
| `PROJECT_NAME` | Optional. Name of a new directory to create and `cd` into. Pass `.` to initialize in the current directory (same as omitting). Must be non-blank (not empty or whitespace-only), must not contain `/` or `\`, and must not be `..`. |

## Options

| Flag | Default | Description |
|---|---|---|
| `-y`, `--yes` | off | Skip interactive prompts. Plain `apm init --yes` keeps its existing behavior and overwrites an existing `apm.yml`; with `--discover --apply`, it consents to a merge instead. |
| `--discover` | off | Report admissible existing skill and package directories, plus the plugins and MCP servers harness settings declare, without changing files. Unsupported loose native rules, hooks, and similar files are reported but not translated. Discovery checks root files and known target directories (for example `.claude/`, including their subdirectories); it does not search the rest of the project tree, so a file such as `sub/CLAUDE.md` is not listed. |
| `--format text\|json\|yaml` | `text` | Select discovery report format. Used with `--discover`. In CI, every format shows an absolute local path as `[local-path] <folder name> #<short hash>` (the home folder as `[local-path]`), never the full path; `--apply` still writes the real path to `apm.yml`. |
| `--apply`, `--write` | off | Run discovery, then create or merge the consumer `apm.yml` with missing `dependencies.apm` local path references and plugins, `dependencies.mcp` servers, and `marketplaces` entries, and pin accepted skill folders in place in `apm.lock.yaml` (project scope). Implies `--discover`. Requires consent unless `--yes` is set. When `CI` is set and `apm.lock.yaml` exists, it refuses and writes nothing rather than change the lockfile. |
| `-g`, `--global` | off | Discover user-scope packages. Applied local references use installer-compatible absolute or home-rooted paths, not project-relative paths. |
| `--target` | (prompt) | Comma-separated target list for normal initialization. It cannot be combined with `--discover`; select deployment targets on the later `apm install`. Stable manifest targets include `copilot`, `claude`, `grok-build`, `cursor`, `opencode`, `codex`, `gemini`, `antigravity`, `windsurf`, `kiro`, `agent-skills`, and the explicit-only `hermes` and `grok-bot`; `all` expands the default stable set. |
| `--name` | directory name | Project name written to `apm.yml` for in-place init. Same rules as `PROJECT_NAME`. Ignored, with a warning, when `PROJECT_NAME` is given. |
| `--description` | auto-detected | Project description written to `apm.yml`. |
| `--version` | `1.0.0` | Project version written to `apm.yml`. Must not be empty. |
| `--author` | `git config user.name` | Project author written to `apm.yml`. |
| `-v`, `--verbose` | off | Show detailed output. |

Metadata flags set their field directly with `--yes` or when no terminal is
attached (piped, non-TTY input): `init` then runs unattended and never
prompts. On a terminal without `--yes`, they become the prompt defaults, so an
empty answer keeps the flag value. Values are trimmed like prompt answers.
They cannot be combined with `--discover`.

Target precedence: `--target` flag > existing `apm.yml` targets > interactive
prompt. `targets:` is the team's set, so `init` never guesses it from the
harness folders it finds: the prompt lists them, marked `tracked` or
`not tracked` by git (no mark outside a git repository or when git cannot
answer), with none pre-selected. Unattended (`--yes` or no
terminal), `init` records no `targets:` and prints one line naming the found
folders and where to declare them:

```text
[i] Found harness folders: .claude/ (tracked), .cursor/ (not tracked). No team targets recorded; declare them under 'targets:' in apm.yml
```

`init` writes only manifest-safe stable targets, canonicalizing aliases first.
For example, `--target agents` and `--target vscode` persist `copilot`,
`--target agy` persists `antigravity`, and `--target all` expands to the
default stable set. `--target intellij` names an IDE, not a target: `init`
exits `1` before writing anything (use `copilot` for GitHub Copilot in
JetBrains IDEs).
Experimental selectors such as `grok-cloud` are accepted by the shared CLI
target parser but are not persisted in `apm.yml`; enable them, then select them
with `apm install --target grok-cloud`.

## Examples

Non-interactive scaffold of a new directory:

```bash
$ apm init my-app --yes
[*] Created project directory: my-app
[+] APM project initialized successfully!
Created Files
  * apm.yml  Project configuration
```

Scripted init with explicit metadata, in the current directory:

```bash
$ apm init --yes --name my-app --description "Team agent setup" --version 0.1.0 --author "Jane Dev"
[+] APM project initialized successfully!
Created Files
  * apm.yml  Project configuration
```

Pin targets up front, skip the prompt:

```bash
$ apm init --yes --target copilot,claude,cursor
```

Declare an existing skill as a local package, then use the normal installer:

```text
.claude/skills/review/
|-- SKILL.md
`-- references.md
```

```bash
apm init --discover
apm init --discover --apply
apm install --target copilot
```

The merge adds the missing local reference without moving the source:

```yaml
dependencies:
  apm:
    - path: ./.claude/skills/review
```

The ordinary install routes the shared skill to
`.agents/skills/review/`. APM does not convert the skill to another standard;
the author and target harness remain responsible for compliance.

## Behavior

- **Plain init files created:** `apm.yml` only.
- **Auto-detected fields:**
  - `name` -- from `PROJECT_NAME` or the current directory name. Falls back
    to `my-project` if the derived name is invalid (filesystem roots and
    other edge cases).
  - `author` -- from `git config user.name`, fallback `Developer`.
  - `description` -- generated from project name.
  - `version` -- `1.0.0`.
- **Plain init with existing `apm.yml`:** prints `[!] apm.yml already exists`
  and prompts to overwrite. With `--yes`, overwrites without asking. With no
  terminal and no `--yes`, it never prompts: it leaves the file untouched and
  exits `1`, naming `--yes`.
- **Discovery:** reports existing admissible skill or package directories.
  Loose native rules, hooks, and other unsupported content
  remain unsupported; discovery never translates or executes content.
- **Harness plugins and MCP servers:** discovery reads the settings and MCP
  files `apm list` reads, through the same readers: Claude Code
  `enabledPlugins` with `extraKnownMarketplaces` (`.claude/settings.json`),
  Agent Plugins in `.github/copilot/settings.json`, and each harness's MCP
  config (`.mcp.json`, `.github/mcp.json`; with `-g`, `~/.claude.json` and
  `~/.copilot/mcp-config.json`). An enabled plugin is reported with its
  marketplace source and ref and recorded as a `name` plus `marketplace`
  dependency, with a `marketplaces:` entry. A plugin whose marketplace is not declared with a git
  source is `unresolvable`: it is reported with the reason and never recorded,
  and the run still exits `0`. An MCP server is recorded as a self-defined
  `dependencies.mcp` entry; `env` and `headers` values are recorded by name
  only, as `${NAME}` references, and an existing `${VAR}` reference is kept as
  written. An item whose URL, arguments or marketplace source holds a literal
  credential (userinfo, a secret query value, a `--token` value) is reported
  as `unsupported` by name and never recorded or printed. Native settings files
  are never edited.
  A following `apm install` leaves an adopted MCP entry that matches the
  declaration (a Claude entry without `type` runs over stdio; a `copilot mcp
  add` entry with `env: {}` matches at user scope) in place and does not take
  it over: the entry stays yours,
  `apm list` shows it as `declared and locked; the entry stays yours`, and
  removing the declaration never deletes it. An entry that differs (for
  example a literal secret where `apm.yml` now names `${NAME}`) is preserved
  and reported as a conflict.
  `unsupported` means the file is not adopted as an APM package, not that it
  is invalid for its tool: a root `CLAUDE.md`, `AGENTS.md`, or `GEMINI.md`
  stays in place untouched. Discovery checks root files and known target
  directories (for example `.claude/`, including their subdirectories); it does
  not search the rest of the project tree, so a file such as `sub/CLAUDE.md` is
  not listed. A target root that an environment variable places outside the
  home folder (for example `HERMES_HOME` or `CODEX_HOME`) is read within that
  root: only the target's known skills layout, never its other folders, and a
  link out of it is `unsafe`. A root that is not a real directory (a link or
  junction) or holds the home folder is named once as `unsupported` with the
  reason and not scanned; one inside the project is named once and left to the
  project scan. Copilot Cowork with more than one OneDrive
  folder is named with its `APM_COPILOT_COWORK_SKILLS_DIR` remedy.
- **Structured reports:** JSON and YAML reports include `scope`, `root`,
  `manifest`, `findings`, `additions`, and `applied`; JSON also carries
  `schema_version` (`1`). Each finding includes its
  path, kind, status, reason, and proposed dependency when applicable; plugin
  and MCP findings also carry `name`, `harness`, `source`, and `ref`. Status
  values are `supported`, `already-declared`, `managed`, `unsupported`,
  `unresolvable`, and `unsafe`. Reports also list `mcp_additions` and
  `marketplace_additions`.
- **Discovery apply:** creates or merges the consumer `apm.yml`, adding only
  missing `dependencies.apm` local path references and plugins,
  `dependencies.mcp` servers, and `marketplaces` entries; a following
  `apm install` locks them. It leaves source content in
  place and creates no `.apm/` copies. Reruns do not duplicate references or overwrite source files.
  Noninteractive apply requires `--yes`.
  Later installs still use the normal collision policy.
- **Sharing local references:** project-relative sources must exist at the same
  path for teammates who run `apm install`. Global references use absolute or
  home-rooted paths accepted by the installer.
- **Target seeding on re-init:** when `apm.yml` exists, the prompt
  pre-checks targets read from its existing `targets:` list, or from the
  legacy `target:` field rewritten to an equivalent `targets:` list (for
  example, `agents` becomes `copilot` and `agy` becomes `antigravity`). A
  legacy target with no `targets:`
  equivalent (such as `intellij`) is not carried over: `--yes` and
  non-interactive runs exit `1` before writing; pass `--target` to choose
  targets explicitly. The rewritten manifest is parsed back before it is
  written.
- **Codex hint:** if `.codex/` is present, suggests
  `--target agent-skills` to also deploy skills to `.agents/skills/`.
- **Existing plugin sources:** when plugin-native directories such as
  `skills/`, `agents/`, or `commands/` exist at the project root and `.apm/`
  does not, warns that they remain packable. `apm init` does not create
  `.apm/` automatically.
- **agentrc suggestion:** when `agentrc` is in PATH and no agent instruction
  files are found (`.github/copilot-instructions.md`, `AGENTS.md`,
  `.github/instructions/`), the Next Steps panel adds
  `Generate agent instructions: agentrc init` after the install step.
  Otherwise there is no mention.
- **Exit codes:** `0` on success or a declined plain-init prompt; `1` on invalid
  project name, empty `--version`, refused discovery apply, declined discovery consent,
  an existing legacy target with no `targets:` equivalent on a non-interactive re-init,
  or unhandled error. Discovery consent refusal leaves files unchanged.
  Invalid option combinations, including `--discover --target` and
  `--discover` with a metadata flag, exit `2`.

## Removed flags

`apm init --plugin` and `apm init --marketplace` were removed in 0.37.
Both exit `2` without writing anything and name the replacement:

- [`apm plugin init`](../plugin/) replaces `apm init --plugin`, including
  `--name`, `--version`, `--author` and `--description`.
- [`apm marketplace init`](../marketplace/) replaces
  `apm init --marketplace`. Run it inside the project directory.

The refusal prints the full replacement command, keeping your project name,
`--yes`, `--target` and metadata flags.

## Related

- [`apm plugin init`](../plugin/) -- scaffold a publishable plugin.
- [`apm marketplace init`](../marketplace/) -- scaffold a marketplace
  authoring block.
- [`apm install`](../install/) -- next step: install dependencies and
  deploy to targets.
- [Quickstart](../../../quickstart/) -- guided first project.
- [Concepts: package anatomy](../../../producer/create-a-package/) --
  what goes in `apm.yml`.
