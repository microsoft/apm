---
title: Targets matrix
description: Per-harness deployment matrix - detection signals, deploy directories, supported primitives, and file conventions for every APM target.
sidebar:
  order: 6
---

The canonical reference for what APM deploys, where, for every supported
harness. Use this page to choose a target, debug an unexpected deploy
location, or confirm whether a primitive is supported on a given tool.

For background on the target model, see
[How APM works](../../concepts/how-apm-works/#5-harness-and-target). For
the runtime CLI surface, see [`apm targets`](../cli/targets/) and
[`apm compile`](../cli/compile/). For the primitive types themselves,
see [Primitive types](../primitive-types/).

## Summary

| Target          | Deploy root            | instructions | prompts | agents | skills | commands | hooks | mcp |
|-----------------|------------------------|:------------:|:-------:|:------:|:------:|:--------:|:-----:|:---:|
| copilot         | `.github/`             |     [x]      |   [x]   |  [x]   |  [x]   |   [ ]    |  [x]  | [x] |
| claude          | `.claude/`             |     [x]      |   [ ]   |  [x]   |  [x]   |   [x]    |  [x]  | [x] |
| grok-build      | `.grok/`               |     [x]      |   [ ]   |  [x]   |  [x]   |   [x]    |  [ ]  | [ ] |
| cursor          | `.cursor/`             |     [x]      |   [ ]   |  [x]   |  [x]   |   [x]    |  [x]  | [x] |
| codex           | `.codex/` + `.agents/` |     [ ]      |   [ ]   |  [x]   |  [x]   |   [ ]    |  [x]  | [x] |
| gemini          | `.gemini/`             |     [ ]      |   [ ]   |  [x]   |  [x]   |   [x]    |  [x]  | [x] |
| antigravity     | `.agents/`             |     [x]      |   [ ]   |  [x]   |  [x]   |   [ ]    |  [x]  | [x] |
| opencode        | `.opencode/`           |     [ ]      |   [ ]   |  [x]   |  [x]   |   [x]    |  [ ]  | [x] |
| windsurf        | `.windsurf/` + `.agents/` |     [x]      |   [ ]   |  [ ]   |  [x]   |   [x]    |  [ ]  | [x] |
| kiro            | `.kiro/`               |     [x]      |   [x]   |  [x]   |  [x]   |   [ ]    |  [x]  | [x] |
| pi              | `.pi/` + `.agents/` (`~/.pi/agent/` user scope) | [ ] | [ ] | [ ] | [x] | [x] | [ ] | [x] |
| intellij        | user MCP config; files via Copilot |    [x] (*)   | [x] (*) | [x] (*) | [x] (*) |   [ ]    | [x] (*) | [x] |
| agent-skills    | `.agents/`             |     [ ]      |   [ ]   |  [ ]   |  [x]   |   [ ]    |  [ ]  | [ ] |
| hermes          | `.agents/` (`~/.hermes/` user scope) | [ ] | [ ] | [ ] | [x] | [ ] | [ ] | [x] |
| grok-bot        | `agent-data/` (`~/agent-data/` user scope) | [ ] | [ ] | [ ] | [x] | [ ] | [ ] | [ ] |

Skills deploy to `.agents/skills/` for Copilot, Cursor, OpenCode,
Gemini, Antigravity, Codex, Hermes and Pi project scope, and Windsurf by default
(see [Skills convergence](#skills-convergence) below). Claude, Grok Build, Kiro,
and Hermes and Pi user scope keep target-native skill directories.

(*) For `intellij`, file primitives route through the Copilot profile:
instructions, prompts, agents, and hooks use `.github/`, while skills use
`.agents/skills/`. The IntelliJ-specific adapter configures MCP only.

`copilot-cowork` (Microsoft 365 Copilot), `copilot-app` (GitHub Copilot
desktop App), `grok-cloud` (xAI Grok Cloud), and `openclaw` (OpenClaw agent
runtime) are gated behind experimental flags and not listed above. Hermes is
stable but explicit-only. See [Experimental](../experimental/).

## Post-install instruction compilation

After a project install stages dependency instructions, the APM CLI requires a
separate root-context compile for `claude`, `codex`, `gemini`, `opencode`,
`hermes`, `pi`, and `grok-build`. It emits the
[`req-tg-007`](../../specs/openapm-v01/#req-tg-007) reminder for those targets.
All other targets in this matrix either deploy instructions as native per-file
rules, do not support dependency instructions, or have no verified
root-context reader, so they do not trigger that reminder. A target not
classified here does not trigger it by default.

## Detection and resolution

`apm install` and `apm compile` resolve the active target list with this
priority:

1. `--target` / `--all` on the command line.
2. `targets:` in `apm.yml`.
3. `apm install` only: the saved `apm config set target` default (deprecated; use
   `apm targets add <harness> --local`).
4. Auto-detection from filesystem signals (table below).

For MCP installation, the equivalent explicit legacy `--runtime` flag also
has highest priority. MCP machine discovery runs only when `targets:` is
omitted (or legacy `all` is treated as omission). Declared targets therefore produce portable MCP ownership in `apm.lock.yaml`;
omitted targets intentionally make that ownership machine-dependent.
During that discovery, VS Code presence (`code` on `PATH` or a `.vscode/`
directory) selects `copilot` at project scope, and APM falls back to `copilot`
when no MCP runtime is installed.

`apm install` fails closed when no target can be detected. `apm compile`
retains its documented unsignalled fallback because install writes
runtime-specific configuration while compile only generates project output. Use
[`apm targets`](../cli/targets/) to preview the resolved list.

### Detection signal whitelist

| Target   | Signals (any one activates the target)        |
|----------|-----------------------------------------------|
| copilot  | `.github/copilot-instructions.md` or `.github/mcp.json` file, or `.github/instructions/`, `.github/agents/`, `.github/prompts/`, or `.github/hooks/` directory |
| claude   | `.claude/` directory, or `CLAUDE.md` file     |
| grok-build | `.grok/` directory                          |
| cursor   | `.cursor/` directory, or `.cursorrules` file  |
| codex    | `.codex/` directory                           |
| gemini   | `.gemini/` directory, or `GEMINI.md` file     |
| opencode | `.opencode/` directory                        |
| windsurf | `.windsurf/` directory                        |
| kiro     | `.kiro/` directory                            |
| pi       | `.pi/` directory                              |
| intellij | Global `github-copilot/intellij/` config directory (MCP runtime discovery only) |

IntelliJ-specific integration is MCP-only and writes JetBrains Copilot's
user-scope `mcp.json`. That global signal does not auto-select file-primitive
deployment. When `intellij` is selected explicitly, package file primitives use
the Copilot profile. `intellij` does not participate in plain `all` expansion.

`agent-skills`, `antigravity`, `hermes` and `grok-bot` are stable explicit-only
targets: never auto-detected and excluded from `all`. Select them with
`--target` or list them in a project's `apm.yml` `targets:` field so
contributors running plain `apm install` pick them up automatically.

`copilot-cowork`, `copilot-app`, `grok-cloud`, and `openclaw` are
experimental targets that require `apm experimental enable <name>` before use.
They are never auto-detected and are excluded from `all`. While a target's
flag is enabled, select it with `--target` or list it in `apm.yml`
`targets:`. While the flag is disabled, `--target <name>` skips the target
and prints the `apm experimental enable <name>` hint without failing, and an
`apm.yml` `targets:` entry naming it is rejected as an unknown target.
These names are APM CLI experimental values. They are not OpenAPM canonical
target identifiers ([Section 4.2.1](../../specs/openapm-v01/#421-target)) and
not `x-<vendor>-<name>` extensions. Listing one under `targets:` is an APM
extension outside
[`req-tg-008`](../../specs/openapm-v01/#req-tg-008), so a manifest or lockfile
that uses it is not portable, and a conforming consumer rejects it in a
dependency package.

## copilot

GitHub Copilot (CLI and IDE). `vscode` is a deprecated alias that selects
`copilot`; replace it in `apm.yml` and `--target`. VS Code's deprecated Local
mode no longer gets MCP servers; use the Copilot harness.

- **Detection.** `.github/copilot-instructions.md`.
- **Deploy directory.** `.github/` at project scope; `~/.copilot/` at user scope
  (a non-blank `COPILOT_HOME` replaces `~/.copilot/`, including MCP and LSP
  config; skills stay in `~/.agents/skills/` unless `--legacy-skill-paths`).
- **Supported primitives.** instructions, prompts, agents, skills, hooks, mcp.
- **File conventions.**
  - instructions: `.github/instructions/<name>.instructions.md` (project scope),
    `~/.copilot/instructions/<name>.instructions.md` (user scope)
  - prompts: `.github/prompts/<name>.prompt.md`
  - agents: `.github/agents/<name>.agent.md`
  - skills: `.agents/skills/<name>/SKILL.md` at project scope and
    `~/.agents/skills/<name>/SKILL.md` at user scope
  - hooks: `.github/hooks/<name>.json`, as flat entries Copilot CLI runs: one entry per
    handler under its event (`timeout` becomes `timeoutSec`). A hook group whose matcher is
    empty, `*` or `.*` is flattened. On `PreToolUse`, `PostToolUse` and
    `PermissionRequest`, a matcher of plain tool names (`Bash`, `Edit|Write`) keeps its
    guard: each entry gets a `matcher` of Copilot's tool names, from Copilot's
    [Claude-name table](https://docs.github.com/en/copilot/reference/hooks-reference)
    (`Bash` becomes `bash|powershell`). Any other matcher, such as a regex, an unknown
    name or an `mcp__` tool, has no Copilot equivalent, so APM skips the group for Copilot
    only and, when it writes the hook file, prints one warning naming the package, hook
    file, event and matcher. Claude and the other targets keep it. Only events the
    [Copilot hooks reference](https://docs.github.com/en/copilot/reference/hooks-reference)
    documents are written (camelCase or their VS Code compatible PascalCase names);
    `preTaskExecution` and `postTaskExecution` are not, so those hooks are skipped with one warning.
  - mcp: root `.mcp.json` (project, shared with Claude Code, which ignores
    Copilot `tools` allow-lists) or `~/.copilot/mcp-config.json` (user)
  - generated: `.github/copilot-instructions.md` (compile output, project scope only)
- **User scope.** Partial. `prompts` deploy under `~/.copilot/prompts/`;
  `instructions` deploy individually under `~/.copilot/instructions/`, mirroring
  the project-scope layout. User-scope deploys land under `~/.copilot/`, not
  `~/.github/`; hook script commands (`~/.copilot/hooks/`) resolve from any
  working directory (see the per-harness `$HOME` rule in
  [Hooks and commands](../../producer/write-primitives/#hooks-and-commands)).
- **Global compile.** `apm compile -g` writes no Copilot root file: Copilot
  reads user-scope instructions from `~/.copilot/instructions/`, not
  `~/.copilot/AGENTS.md`. `apm compile -g --clean` removes an unchanged
  APM-generated `~/.copilot/AGENTS.md` left by earlier versions; hand-authored
  or edited copies, and a copy whose directory `COPILOT_CUSTOM_INSTRUCTIONS_DIRS`
  lists, are kept.
- **Prompt harness limitation.** In VS Code, only Local harness sessions load
  `.github/prompts/` files; the Copilot harness and Copilot CLI do not. See
  [VS Code prompt files](https://code.visualstudio.com/docs/agent-customization/prompt-files).
  For those harnesses, ship the workflow as a skill, with
  `disable-model-invocation: true` where the host supports it. See
  [Author a prompt](../../producer/write-primitives/#prompts).

## claude

Claude Code.

- **Detection.** `.claude/` directory, or `CLAUDE.md`.
- **Deploy directory.** `.claude/` (project and user scope; user scope honors `CLAUDE_CONFIG_DIR` if set).
- **Supported primitives.** instructions, agents, skills, commands, hooks, mcp. (No `prompts`.)
- **File conventions.**
  - instructions: path-scoped ones (for example `**/*.py`) deployed by
    `apm install` to `.claude/rules/<name>.md`; always-on ones compiled
    into the root `AGENTS.md`; single-directory ones (for example
    `src/test/**`, when that directory exists and the project is not
    single-file) into exactly that directory's `AGENTS.md` for a
    Claude-only target, or wherever the shared `AGENTS.md` places them
    when Claude is combined with other targets
  - agents: `.claude/agents/<name>.md`
  - commands: `.claude/commands/<name>.md`
  - skills: `.claude/skills/<name>/SKILL.md`
  - hooks: merged into `.claude/settings.json`. Only events the [Claude Code hooks reference](https://code.claude.com/docs/en/hooks) documents are written; an unknown PascalCase event (for example `PreToolUseX`) is left out for Claude Code with one warning naming the package and event, and entries the package already deployed under that name stay.
- **Native plugins (project scope).** Declared in `.claude/settings.json`,
  which Claude Code reads only from the directory a session starts in: start
  Claude Code at the project root (or `/cd` there). See
  [Start Claude Code at the project root](../../consumer/install-plugins/#start-claude-code-at-the-project-root).
- **Compile output.** Root and nested `AGENTS.md`, plus a `CLAUDE.md`
  beside each that imports `@AGENTS.md`. With declared `targets:`,
  `AGENTS.md` keeps every instruction; without them, a Claude-only compile
  omits instructions already under `.claude/rules/`. A hand-authored root
  `CLAUDE.md` without `@AGENTS.md` keeps every instruction in
  `.claude/rules/`. User scope keeps every instruction in
  `~/.claude/rules/`. See
  [Claude Code routing](../../consumer/update-and-refresh/#claude-instructions-move-to-agentsmd-038).

## cursor

Cursor.

- **Detection.** `.cursor/` directory, or legacy `.cursorrules` file.
- **Deploy directory.** `.cursor/` (project scope); `~/.cursor/` (user scope).
- **Supported primitives.** instructions, agents, skills, commands, hooks, mcp. (No `prompts`.)
- **File conventions.**
  - instructions: `.cursor/rules/<name>.mdc`
    - exactly one universal `**` (scalar, padded, or single-item list) -> `alwaysApply: true`, no `globs:`
    - other non-empty `applyTo`, including `**` mixed with scoped globs -> one comma-joined `globs:` scalar
    - absent, empty, or null `applyTo` -> neither key
  - agents: `.cursor/agents/<name>.md`
  - commands: `.cursor/commands/<name>.md`
  - skills: `.agents/skills/<name>/SKILL.md` (project) or
    `~/.agents/skills/<name>/SKILL.md` (user)
  - hooks: `.cursor/hooks.json`. Claude tool matchers on `PreToolUse` and
    `PostToolUse` are translated name by name: `Bash` -> `Shell`; `Read`,
    `Grep`, `Task`, `WebFetch` and `WebSearch` keep their names; `Edit`,
    `MultiEdit` and `Write` -> `Write`. Cursor's `Write` covers both creating and
    editing files, so a matcher that names any of the three must name both
    `Edit` and `Write` (`Edit|Write` or `Edit|MultiEdit|Write`). A matcher
    Cursor cannot render without widening it, or with any other tool name, a
    regex or an MCP pattern, fails the install before anything is written, and
    the error names the reason. `*`, `.*` and an empty matcher pass through.
- **User scope.** Supported. Instructions deploy to
  `~/.cursor/rules/<name>.mdc` (same `cursor_rules` transform as project
  scope), and `apm uninstall -g` removes only package-owned rules. As at
  project scope, an existing rule with the same filename as a package rule is
  replaced on install. Local
  Cursor 2.1+ clients include `~/.cursor/rules` in context
  ([changelog](https://cursor.com/changelog/2-1)). APM manages the files;
  other Cursor surfaces, such as cloud agents or remote workspaces, are not
  qualified. Settings UI "User Rules" are separate and not managed by APM.
- **Global compile.** `apm compile -g` can also render global instructions to
  `~/.cursor/AGENTS.md` for root-context readers that honor `AGENTS.md`.
- **Caveat.** Command files use the shared `claude_command` transformer today; Cursor-specific frontmatter keys (`author`, `mcp`, `parameters`, ...) are dropped at install time and surfaced via diagnostics.

## codex

OpenAI Codex CLI.

- **Detection.** `.codex/` directory.
- **Deploy directory.** `.codex/` plus `.agents/` for skills. At user scope, a non-blank `CODEX_HOME` replaces `~/.codex/`; skills stay in `~/.agents/skills/`.
- **Supported primitives.** agents, skills, hooks, mcp. (No `instructions`, `prompts`, or `commands`.)
- **File conventions.**
  - agents: `.codex/agents/<name>.toml`
  - skills: `.agents/skills/<name>/SKILL.md`
  - hooks: `.codex/hooks.json`, only for events the [Codex hooks reference](https://developers.openai.com/codex/hooks) documents; any other event is skipped with one warning
- **Compile output.** `AGENTS.md` only. Per-file instructions are not installed for Codex.
- **Plugin manifest.** For `targets: [codex]`, `apm pack` writes
  `.codex-plugin/plugin.json`; see [`apm pack`](../cli/pack/).

## gemini

Gemini CLI.

- **Detection.** `.gemini/` directory, or `GEMINI.md`.
- **Deploy directory.** `.gemini/` (project and user scope).
- **Supported primitives.** agents, commands, skills, hooks, mcp.
- **File conventions.**
  - agents: `.gemini/agents/<name>.md` (project) or `~/.gemini/agents/<name>.md` (user scope)
  - commands: `.gemini/commands/<name>.toml`
  - skills: `.agents/skills/<name>/SKILL.md`
  - hooks: merged into `.gemini/settings.json` under Gemini CLI's event names, as its own Claude migration maps them: `PreToolUse` to `BeforeTool`, `PostToolUse` to `AfterTool`, `UserPromptSubmit` (and `userPromptSubmitted`) to `BeforeAgent`, `PreCompact` to `PreCompress`, `Stop` to `AfterAgent` (both fire after every agent turn). An event with no [Gemini CLI hook event](https://geminicli.com/docs/hooks/) (for example `SubagentStop`) is skipped with one warning. `BeforeTool` and `AfterTool` matchers are translated name by name, as the same migration translates them: `Bash` -> `run_shell_command`, `Edit` -> `replace`, `Read` -> `read_file`, `Write` -> `write_file`, `Glob` -> `glob`, `Grep` -> `grep`, `LS` -> `ls`, so `Bash|Edit` is written as `run_shell_command|replace`. `*`, an empty matcher and any other name are written as declared.
- **Compile output.** `GEMINI.md`. Gemini CLI does not read per-file rules from `.gemini/rules/`, so `instructions` is compile-only.
- **Agents.** Qualified against Gemini CLI v0.70.0
  [local subagents](https://github.com/google-gemini/gemini-cli/blob/v0.70.0/docs/core/subagents.md).
  - **Written keys.** Gemini rejects an agent file with any key outside its
    schema, so APM writes only `name`, `description`, `tools`, `model`,
    `display_name`, `temperature`, `max_turns` and `timeout_mins`. Every other
    key is dropped with a warning naming it. An omitted `tools` stays omitted;
    Gemini documents that the agent then inherits all tools from the parent
    session.
  - **Accepted values.** `name` defaults to the file stem; if set, it must equal
    the stem and be a lowercase slug, and the file name must not start with
    `_`. `name` must not be a Gemini built-in agent (`codebase_investigator`,
    `cli_help`, `generalist`, `browser_agent`). As a best-effort collision
    check, APM also skips an agent when another agent file in the target
    directory appears to declare the same `name` (Gemini keeps one agent per
    name; its loader is the authority). `description` is required. `tools` must be Gemini tool names
    ([tools reference](https://github.com/google-gemini/gemini-cli/blob/v0.70.0/docs/reference/tools.md)), `mcp_<server>_<tool>`,
    `mcp_<server>_*`, `mcp_*`, `*` or `discovered_tool_<name>`. `model` must be
    `inherit` or a `gemini-*` id. APM does not map other providers' tool or
    model names.
  - **Agents not deployed.** An agent that fails a check above, or that
    declares any of `mcp_servers`, `mcpServers`, `mcp-servers`,
    `disallowedTools`, `disallowed-tools`, `permissionMode`, `hooks`,
    `isolation`, `permissions`, `permission`, `kind: remote`,
    `agent_card_url`, `agent_card_json`, `auth`, `readonly: true`,
    `disable-model-invocation: true`, `infer: false` or `disabled`/`disable:
    true`, is skipped with a warning, because Gemini cannot keep that
    restriction or agent type. Other agents in the package still deploy. Local
    bundle installs (`apm install <bundle>`) skip agents for this target;
    install from source instead.
  - **Trust and acknowledgement.** APM does not write Gemini's trust,
    acknowledgement or `agents.overrides` settings. Gemini registers a project
    agent only after it has been acknowledged for its current content; a new
    or changed agent file is reported for acknowledgement instead. In v0.70.0
    that acknowledgement is the interactive "New Agents Discovered" dialog, so
    headless runs do not use a new or updated project agent until it has been
    accepted once. Gemini also skips project agents in an untrusted folder;
    folder trust (`security.folderTrust.enabled`) defaults to `true`
    ([configuration reference](https://github.com/google-gemini/gemini-cli/blob/v0.70.0/docs/reference/configuration.md)).

## antigravity

Google Antigravity CLI (`agy`), successor to Gemini CLI.

- **Detection.** None -- explicit-only for auto-detection. Antigravity shares the cross-tool `.agents/` root, so there is no unique auto-detect signal. Select it with `--target antigravity` or list it in `apm.yml` `targets:`; it is not part of `--target all`. Project-scope MCP writes are opt-in: `.agents/` must already exist (APM does not create it automatically for MCP).
- **Deploy directory.** `.agents/` (project scope); `~/.gemini/config/` (user scope, skills and agents only, deployed to `~/.gemini/config/skills/` and `~/.gemini/config/agents/` where the Antigravity App, CLI and IDE read them; instructions and hooks are project-scope only; user MCP goes to `~/.gemini/config/mcp_config.json`). Skills an earlier APM release recorded under `~/.gemini/antigravity-cli/skills/` are removed on the next `apm install -g --target antigravity`; files APM did not record there are left untouched.
- **Supported primitives.** instructions, agents, skills, hooks, mcp.
- **File conventions.**
  - agents: `.agents/agents/<name>.md` (project) or `~/.gemini/config/agents/<name>.md` (user scope)
  - instructions: `.agents/rules/<name>.md` (formatted natively with `trigger: glob` and `globs` frontmatter mapped from the package `applyTo` patterns; no `applyTo`, or exactly one universal `**` or `**/*`, renders `trigger: always_on` with no `globs`)
  - skills: `.agents/skills/<name>/SKILL.md`
  - <a id="antigravity-hooks"></a>hooks: `.agents/hooks.json` (Antigravity's native schema: `PreToolUse`/`PostToolUse`/`PreInvocation`/`PostInvocation`/`Stop`). Commands are written relative to `.agents/` (`./hooks/<pkg>/...`), the folder that holds `hooks.json`. `PreToolUse`/`PostToolUse` matchers are translated to [Antigravity tool names](https://antigravity.google/docs/hooks): `Bash` -> `run_command`, `Read` -> `read_file`, `Write` -> `write_file`, `Edit` -> `edit_file`, `MultiEdit` -> `edit_file`, `LS` -> `list_dir`, `Grep` -> `grep_search`, `WebFetch` -> `read_url_content`, `WebSearch` -> `search_web`, `Task` -> `invoke_subagent`. Antigravity matches the tool name verbatim and never fires the retired names `view_file`, `write_to_file` and `replace_file_content`, so APM does not write them. Documented Antigravity tool names, the documented `browser_.*` pattern, `*`, `.*` and an empty matcher pass through. A hook entry whose matcher has no documented Antigravity tool (for example `NotebookEdit`, `Glob`, `mcp__.*` or `run_.*`) is not supported by Antigravity: APM leaves only that entry out of `.agents/hooks.json` and prints one warning naming the package, hook file, event and matcher. The package's other entries and primitives, and every other target, still deploy, and the install succeeds. A hook entry that is a bare string instead of an object is skipped the same way, here and on every other hook target.
  - mcp: `.agents/mcp_config.json` (project; `mcpServers` key) or `~/.gemini/config/mcp_config.json` (user). Antigravity documents no environment variable references in the project file ([MCP](https://antigravity.google/docs/mcp), checked 2026-12-07), so APM does not write a value resolved from the environment there: a server whose `env`, `headers` or `args` value comes from the environment is skipped for antigravity with one warning that names it, and the next `apm install` removes such an entry an earlier release wrote. Literal values are written as authored; a value whose text is itself a reference (such as `${NAME}`) counts as coming from the environment. To use the server anyway, add it in Antigravity's own settings or follow the warning's user-scope step as printed (`apm install -g --mcp <server> --target antigravity` for a registry server; for a `registry: false` server or one with settings no flag carries, copy its declaration into the user manifest, then `apm install -g --target antigravity`).
- **Compile output.** `AGENTS.md`. Supports compilation deduplication: if `.agents/rules/` exists and contains at least one deployed instruction rule file (for the discovered `.apm/instructions/*.instructions.md` set), those instructions are omitted from `AGENTS.md` to avoid duplicate context.
- **Agents.** Qualified against Antigravity CLI (`agy`) 1.6.2 and the
  [subagents](https://antigravity.google/docs/subagents) page (checked
  2026-12-22). APM writes `<name>.md` only; Antigravity also loads
  `<name>/agent.md`, which APM does not write. Gemini CLI agents
  (`.gemini/agents/`) and Antigravity agents are separate folders, and APM
  does not move existing Antigravity user state.
  - **Written keys.** `name`, `description`, `tools` and `model`. Other keys
    are dropped with a warning naming them. An omitted `tools` stays omitted;
    APM does not add `tools: []`. The subagents page lists `[]` as the
    default for `tools`, and on the same page says `excludeDefaultComponents`
    removes "the default tool set when `tools` is omitted"; the guide built
    into `agy` 1.6.2 says an omitted `tools` gets a small read-only default
    set. In a check on `agy` 1.6.2 (2026-12-22), an installed agent with no
    `tools` reported `manage_task`, `read_file`, `generate_image`,
    `search_web`, `send_message` and `schedule`, and could not write a file;
    an agent with `tools: [read_file]` reported `read_file` and
    `manage_task`, and could not write a file either. List the tools
    explicitly when the agent needs a fixed set.
  - **Accepted values.** `name` defaults to the file stem; if set, it must
    equal the stem and be a lowercase slug. `name` must not be an Antigravity
    built-in subagent (`research`, `browser`, `image-generator`, `self`): a
    workspace or user agent of the same name replaces it
    ([customization discovery](https://antigravity.google/docs/customization-discovery)).
    APM also skips an agent when another `<name>.md` or `<name>/agent.md` in
    the target folder declares the same `name`. `description` is required.
    `tools` must be a list of the tool names the
    [hooks page](https://antigravity.google/docs/hooks) documents
    (`read_file`, `write_file`, `edit_file`, `search_web`, `run_command`,
    `manage_task`, `schedule`, `call_mcp_tool`, `list_resources`,
    `read_resource`, `invoke_subagent`, `define_subagent`, `send_message`,
    `manage_subagents`, `ask_question`, `generate_image`); the subagents page
    warns that an unmapped or misspelled name may hang the subagent. `model`
    must be `inherit`, `flash` or `pro`; `agy` 1.6.2 does not load an agent
    whose `model` names a model. APM does not map other providers' tool or
    model names.
  - **Agents not deployed.** An agent that fails a check above is skipped
    with a warning. So is an agent that declares `mcpServers`, `mcp-servers`,
    `mcp_servers`, `disallowedTools`, `disallowed-tools`, `permissionMode`,
    `hooks`, `isolation`, `permissions`, `permission`, `kind` other than
    `local`, `agent_card_url`, `agent_card_json`, `auth`, `readonly: true`,
    `disable-model-invocation: true`, `infer: false` or `disabled`/`disable:
    true`, or that sets `mainAgent`, `subagent`, `commandExecutionPolicy`,
    `excludeDefaultComponents`, `skills`, `plugins`, `rules` or `agents` to
    anything other than its documented default, because APM does not write
    those keys and dropping them would change what the agent may do. A key
    set to its documented default is dropped with a warning. Other agents in
    the package still deploy. Local bundle installs (`apm install <bundle>`)
    skip agents for this target; install from source instead.
  - **Trust and settings.** APM does not write Antigravity's settings,
    permission grants or trusted workspaces. `agy` 1.6.2 loads project agents
    only in a trusted workspace.

## opencode

OpenCode.

- **Detection.** `.opencode/` directory.
- **Deploy directory.** `.opencode/` at project scope; `~/.config/opencode/` at user scope, or `$XDG_CONFIG_HOME/opencode/` when `XDG_CONFIG_HOME` is an absolute path.
- **Supported primitives.** agents, commands, skills, mcp.
- **File conventions.**
  - agents: `.opencode/agents/<name>.md`. An agent from a Claude-style plugin
    that declares no `mode:` gets `mode: all`, so OpenCode can run it as a
    subagent; an authored `mode:` and APM-package agents are copied as written.
  - commands: `.opencode/commands/<name>.md`
  - skills: `.agents/skills/<name>/SKILL.md` (project) or
    `~/.agents/skills/<name>/SKILL.md` (user; OpenCode reads it, so no separate
    `~/.config/opencode/skills/` copy is written)
- **Caveat.** OpenCode has no hooks concept; the `hooks` primitive is silently skipped for this target.
- **Global compile.** `apm compile -g` writes
  `~/.config/opencode/AGENTS.md`. OpenCode also retains `applyTo` sections
  in that generated file; other user-root targets compile only global instructions.

## windsurf

Windsurf / Cascade.

- **Detection.** `.windsurf/` directory.
- **Deploy directory.** Native primitives deploy under `.windsurf/` at project scope and `~/.codeium/windsurf/` at user scope; skills converge on `.agents/skills/` at both scopes (`~/.agents/skills/` at user scope).
- **Supported primitives.** instructions, skills, commands, mcp.
- **File conventions.**
  - instructions: `.windsurf/rules/<name>.md`
  - skills: `.agents/skills/<name>/SKILL.md`
  - commands: `.windsurf/workflows/<name>.md`
  - mcp: `~/.codeium/windsurf/mcp_config.json` under `mcpServers`. Windsurf has no workspace MCP config, so this file is user-wide even at project scope: every Windsurf workspace reads it. A project install that writes it prints one `[!]` line naming the absolute path.
- **Hooks.** Not supported. Windsurf (now Devin Local) reads project hooks only from `.devin/hooks.v1.json` ([Devin hooks](https://docs.devin.ai/cli/extensibility/hooks/overview.md#where-hooks-live), linked from [Windsurf hooks](https://docs.windsurf.com/windsurf/cascade/hooks.md)), never the `.windsurf/hooks.json` earlier APM releases wrote. `apm install` writes no Windsurf hooks, names a package's skipped hooks once, and removes the entries an earlier release wrote there (your own entries stay).
- **Agents.** Not deployed. Cascade auto-invokes any `SKILL.md` by its `description:` frontmatter, so a separate agents primitive would collide with skills on the same path. Ship personas as skills under `.apm/skills/<name>/SKILL.md` instead.
- **User scope.** Partial. `instructions` is excluded at user scope; Windsurf stores global memory in a single `~/.codeium/windsurf/memories/global_rules.md` file with a different format.

## kiro

Kiro IDE and CLI V3 target layout.

- **Detection.** `.kiro/` directory.
- **Deploy directory.** `.kiro/` (project and user scope).
- **Supported primitives.** agents, instructions, prompts, skills, hooks, mcp.
- **File conventions.**
  - agents: `.kiro/agents/<relative-stem>.md` -- identity derives from the
    relative path. Only `description`, `model`, and `tools` frontmatter are
    emitted; `name` and unknown fields are stripped. Tools are
    permission-bearing: APM fails closed for that agent (no partial write,
    a warning names the value) if any tool value is not a Kiro tool
    selector: category tags `read`, `write`, `shell`, `web`, `subagent`;
    built-in tool IDs such as `read_file`, `grep_search`, `web_fetch`,
    `execute_bash`, `invoke_sub_agent`; `@server` or `@server/tool`;
    `subagent/<agent>`; `@builtin`, `@mcp`, `*`. Other agents in the install still deploy.
    Kiro may warn and fall back if the specified `model` is
    unavailable; APM passes model values through without validation.
    Ref: [kiro.dev/docs/tools/](https://kiro.dev/docs/tools/)
    (accessed 2026-11-19).
  - instructions: `.kiro/steering/<name>.md` with `inclusion: always` or `inclusion: fileMatch` frontmatter
  - skills: `.kiro/skills/<name>/SKILL.md`
  - prompts: `.kiro/prompts/<name>.md` (project) or `~/.kiro/prompts/<name>.md` (user).
    Qualified against Kiro CLI 2.33.0's V3 prompt loader, not the IDE.
    APM converts `<name>.prompt.md` into body-only Markdown: the filename
    supplies the slash-command name, and YAML frontmatter is removed.
    Native arguments `${1}` through `${10}`, `$ARGUMENTS`, and `${@}` are
    preserved. `${input:name}` is not translated; APM warns so authors can
    replace it. Tool/model frontmatter is not an execution control in Kiro
    prompts; APM warns when dropping these or other unsupported fields.
    Workflow-only prompts are excluded. Relative body links are resolved
    using the source package, as for other prompt targets.
  - hooks: one JSON file per hook action under `.kiro/hooks/`, only for the [Kiro v1 triggers](https://kiro.dev/docs/ide/whats-new-v1/hooks/) the docs state; any other event is skipped with one warning. Kiro shows each
    hook's `name`: `<package> <name>` when the handler sets `name`, otherwise
    `<package> <Event> <n>`.
  - mcp: `.kiro/settings/mcp.json` (project) or `~/.kiro/settings/mcp.json` (user)
- **MCP shape.** JSON `mcpServers` entries use `command`/`args`/`env` for stdio and `url`/`headers` for remote servers. Kiro resolves `${VAR}` placeholders at runtime, so APM preserves them rather than writing secrets to disk.
- **Scope.** Covers the documented Kiro IDE and CLI v3 layout (unified harness). Ref: [kiro.dev/docs/cli/v3/](https://kiro.dev/docs/cli/v3/) (accessed 2026-08-03).
- **Prompt precedence.** In the qualified CLI loader, project prompts take
  precedence over same-name user prompts; file prompts take precedence over
  same-name MCP prompts. APM does not change native precedence or trust.
  Local user-authored files are preserved unless `--force` is requested;
  uninstall removes only APM-owned prompts. Edited managed prompts are
  retained, and uninstall fails until those edits are resolved. This does not establish IDE
  prompt parity or authenticated model execution.

## pi

[Pi](https://pi.dev) coding agent.

- **Status.** Qualified against Pi 1.6.0: a real Pi CLI lists the skills and
  prompt templates APM deploys, at project and user scope.
- **Detection.** `.pi/` directory. Included in `all`. For
  `apm install -g --mcp` without `--target`, an existing `~/.pi/agent/`
  (or `$PI_CODING_AGENT_DIR`) selects Pi.
- **Deploy directory.** `.pi/` and `.agents/` at project scope;
  `~/.pi/agent/` at user scope, or `$PI_CODING_AGENT_DIR` when set (absolute
  path).
- **Supported primitives.** skills, commands (Pi prompt templates), MCP.
  Instructions compile into `AGENTS.md`. Agents and hooks are not supported
  in this release: `apm install` names a package's skipped agents and hooks
  in a `[!]` line.
- **File conventions.**
  - skills: `.agents/skills/<name>/SKILL.md` (project) or
    `~/.pi/agent/skills/<name>/SKILL.md` (user)
  - commands: `.pi/prompts/<name>.md` (project) or
    `~/.pi/agent/prompts/<name>.md` (user)
  - MCP: `mcpServers` in `.pi/mcp.json` (project, written only when `.pi/`
    exists) or `~/.pi/agent/mcp.json` (user). Env values are written as
    `${VAR}` placeholders; define them in your environment. APM refuses a
    server whose env or header value starts with `!`, whose name has
    characters other than letters, digits, `_` and `-`, that needs SSE, or whose name differs from an existing server's only in `-` and `_` (Pi treats those as one server).
- **Project trust.** Pi loads project skills, prompts and MCP servers only after you trust
  the project (`pi --approve`, or a saved decision). A project install prints
  one `[i]` reminder; APM never writes Pi's `trust.json` or `settings.json`.

## intellij

GitHub Copilot for JetBrains IDEs.

- **Detection.** MCP runtime discovery uses the global
  `github-copilot/intellij/` config directory. It does not auto-select a
  file-primitive target.
- **Deploy directory.** User-scope `mcp.json`; see the
  [JetBrains integration guide](../../consumer/choose-harnesses/)
  for OS-specific paths. macOS and Linux use `$XDG_CONFIG_HOME` (default
  `~/.config`), while Windows uses `%LOCALAPPDATA%`.
- **Older config path.** Install moves an entry APM wrote from the path older
  releases used (`~/Library/Application Support` on macOS, `$XDG_DATA_HOME` on
  Linux) into this file. An entry you edited there is never moved or deleted:
  install, `install --frozen` and `audit --ci` name it, and they refuse while
  the new file lacks that server. Delete the old entry, or keep your edits by
  copying it into the new file under a server name `apm.yml` does not declare,
  then deleting the old entry.
- **Supported primitives.** The IntelliJ-specific adapter supports MCP.
  Instructions, prompts, agents, and hooks deploy through the Copilot profile
  under `.github/`; skills deploy under `.agents/skills/`.
- **Scope.** MCP configuration is user scope only. File primitives use the
  project or user scope selected for the Copilot profile. IntelliJ does not
  participate in plain `all` expansion.
- **Selection.** `--target intellij` writes JetBrains MCP config once
  `apm.yml` exists. `targets:` rejects it, and a command that would create
  `apm.yml` (`apm init --target intellij`, or a first `apm install --target
  intellij`) refuses before writing. Record `copilot` for JetBrains projects.

## agent-skills

Cross-client shared skills directory.

- **Detection.** Never auto-detected. Select with `--target agent-skills`.
- **Deploy directory.** `.agents/`.
- **Supported primitives.** skills only.
- **File conventions.** `.agents/skills/<name>/SKILL.md`.
- **Use case.** Author-time target for shipping a SKILL bundle that any Skills-aware client (Codex, Copilot CLI, Claude Code, etc.) can read without per-tool deployment.

## hermes

Hermes Agent.

- **Detection.** Never auto-detected. Select with `--target hermes` or list it
  in `apm.yml`.
- **Deploy directory.** Project-scope skills use `.agents/skills/`. User-scope
  skills and MCP servers use `$HERMES_HOME` (default `~/.hermes`).
- **Supported primitives.** skills, mcp, and compiled instructions.
- **File conventions.**
  - skills: `.agents/skills/<name>/SKILL.md` (project) or
    `$HERMES_HOME/skills/<name>/SKILL.md` (user)
  - mcp: `$HERMES_HOME/config.yaml` under the `mcp_servers:` block, at project scope too. The file is user-wide: every Hermes workspace reads it, and a project install that writes it prints one `[!]` line naming the absolute path.
  - compiled instructions: `AGENTS.md`
- **Compile behavior.** `apm compile --target hermes` emits `AGENTS.md`.

## grok-bot

Grok Bot agent skills deployment.

- **Detection.** Never auto-detected. Select with `--target grok-bot` or list
  it in `apm.yml`.
- **Deploy directory.** `agent-data/` at project scope; `~/agent-data/` at
  user scope (`--global`).
- **Supported primitives.** skills only.
- **Package `targets:`.** Packages that declare `agent-skills` are also accepted by
  `grok-bot`. With an explicit `--target`, the install fails only when no
  dependency has a compatible target, or when a package named on the command
  line and its whole subtree have none; other filtered dependencies warn.
- **File conventions.** `agent-data/workflows/<name>/SKILL.md` (project) or
  `~/agent-data/workflows/<name>/SKILL.md` (user).
- **Recommended install.** For a live Grok Bot, use
  `apm install --target grok-bot --global`. Grok Bot reads skills from
  `~/agent-data/workflows/`; a project-scope install only lands in
  `./agent-data/workflows/` under the current folder.
- **Use case.** Deploys skill packages so Grok Bot reads them directly from
  `agent-data/workflows/` without a manual copy or symlink from
  `.agents/skills/` or `apm_modules`.
- **Commit posture.** `agent-data/` is a project-visible directory like
  `.claude/` or `.cursor/`, not a cache -- commit it (or `.gitignore` it
  deliberately) the same way you would any other target's deploy root.
- **Security model.** Skill deployment reuses the same `BaseIntegrator`
  collision- and path-containment checks as `hermes` and `agent-skills`;
  deployed files cannot escape the `agent-data/workflows/` subtree.

## grok-build

[Grok Build](https://github.com/xai-org/grok-build) native configuration.

- **Detection.** Auto-detected when `.grok/` exists.
- **Selection.** Included in `all`; no experimental flag is required.
- **Deploy directory.** `.grok/` at project scope; `~/.grok/` at user scope.
- **Supported primitives.** instructions, agents, commands, and skills.
- **File conventions.** `.grok/rules/*.md`,
  `.grok/agents/*.md`, `.grok/commands/*.md`, and
  `.grok/skills/<name>/SKILL.md`.
- **Compile behavior.** Produces `AGENTS.md`.

## grok-cloud (experimental)

xAI Grok Cloud skills deployment.

- **Detection.** Never auto-detected. After enabling the experimental flag,
  selecting `--target grok-cloud` creates the deploy directory when needed.
- **Enable.** `apm experimental enable grok-cloud`.
- **Deploy directory.** `.grok/` at project scope; `~/.grok/` at user scope.
- **Supported primitives.** skills only.
- **File conventions.** `.grok/skills/<name>/SKILL.md`.
- **Compile behavior.** `apm compile --target grok-cloud` is a successful no-op.

## openclaw (experimental)

[OpenClaw](https://github.com/openclaw/openclaw) agent runtime.

- **Detection.** Never auto-detected. Select with `--target openclaw`
  after enabling the experimental flag.
- **Enable.** `apm experimental enable openclaw`.
- **Deploy directory.** `.agents/skills/` at project scope (identical to
  `agent-skills`); `~/.openclaw/skills/` at user scope (`--global`).
- **Supported primitives.** skills only.
- **File conventions.** `.agents/skills/<name>/SKILL.md` (project) or
  `~/.openclaw/skills/<name>/SKILL.md` (user).
- **Note.** At project scope the output is identical to `agent-skills`.
  The `--global` user path is the distinguishing capability, deploying
  skills where OpenClaw reads its managed/local skill directory
  (priority 4 in the OpenClaw loading order).

## Skills convergence

Most targets with a `skills` primitive deploy to
`.agents/skills/<name>/SKILL.md`. Claude, Grok Build, Kiro, and experimental
Grok Cloud keep target-native skill directories; Hermes and Pi do at user scope.

To restore the pre-convergence per-target layout (skills land under each target's own root), use the `--legacy-skill-paths` flag on `apm install` or set `APM_LEGACY_SKILL_PATHS=1`. `apm audit --ci` and `apm uninstall` reuse the layout recorded in `apm.lock.yaml`, so they do not need the flag. Without the flag, `apm install` retires skill copies an earlier layout left under a per-target root (`.github/skills/`, `~/.copilot/skills/`, ...), at project and user scope, even when `apm.lock.yaml` no longer records them. It removes a copy only when every file matches what the package renders; edited files, renamed folders and symlinks stay and are reported. At user scope it never deletes through a link: a legacy skill folder that is a symlink or junction, or sits below one, stays untouched with its target, and one `Kept ...: it is a link to ...` line names the folder and its link target.

### User-scope skill folders

`apm install -g` writes each skill once per deploy folder of the selected
targets. Some harnesses read more than one of those folders (from each
harness's own docs):

| Harness | User skill folders it reads |
|---|---|
| Claude Code | `~/.claude/skills` |
| Codex | `~/.agents/skills` |
| Copilot | `~/.copilot/skills`, `~/.agents/skills` |
| Cursor | `~/.agents/skills`, `~/.cursor/skills`, `~/.claude/skills`, `~/.codex/skills` |
| OpenCode | `~/.config/opencode/skills`, `~/.claude/skills`, `~/.agents/skills` |

When a selected harness reads the same skill from two folders install wrote
(for example Cursor with `claude` and `copilot` selected), install prints one
`[i]` line per run naming each such harness and its folders. A local bundle
install (`apm install -g <bundle>`) prints the same line.

## MCP servers

MCP is not a `TargetProfile` primitive; it is wired by a separate
integrator that writes per-client config files (e.g.
`.mcp.json` for Copilot and Claude, `.cursor/mcp.json`, `.claude.json`, `.kiro/settings/mcp.json`) for every
target in the active set that has an MCP client adapter. Active set
follows the same `--target` > `targets:` > `apm config set target` (deprecated) > inferred team >
auto-detect chain as `apm install`: a runtime with an adapter but outside the active set
is skipped and APM emits an `[i] Skipped MCP config for X  (active
targets: Y)` line so the gate decision is observable. The matrix
above marks `mcp` supported when an adapter exists; whether the
config gets written on a given install is a function of the active
target set, not just adapter availability. See
[Install MCP servers](../../consumer/install-mcp-servers/) for the
gate behavior and [`apm mcp`](../cli/mcp/) for the runtime surface.

LSP servers follow the same active-target gate but are written only for
`claude`, `copilot` and `opencode`; see
[Install LSP servers](../../consumer/install-mcp-servers/#lsp-servers).

## See also

- [`apm targets`](../cli/targets/) - inspect resolved targets at runtime.
- [`apm compile`](../cli/compile/) - target selection and compile flags.
- [Primitive types](../primitive-types/) - what each primitive is.
- [How APM works](../../concepts/how-apm-works/#5-harness-and-target) - conceptual model.
