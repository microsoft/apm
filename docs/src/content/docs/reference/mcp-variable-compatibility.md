---
title: MCP variable compatibility
description: How each supported harness reads environment references in MCP configuration, what APM writes for it, and the gaps that remain.
sidebar:
  order: 7
---

`apm.yml` can reference environment variables in MCP `env`, `args`, `command`,
`url` and `headers` (see [Variable references](../manifest-schema/#424-variable-references-in-headers-and-env)).
Every harness reads references differently, so APM renders them per harness.
This page records, for each supported harness, the native contract, what APM
writes, and the gaps that remain.

The results were checked on 2026-10-24 with the change for
[#3252](https://github.com/microsoft/apm/issues/3252); the Codex CLI rows were
updated on 2026-11-12 for [#3393](https://github.com/microsoft/apm/issues/3393),
and the Gemini CLI and Codex CLI rows on 2026-12-02 for
[#5773](https://github.com/microsoft/apm/issues/5773).
Evidence is marked as:

- **client**: checked against the native client.
- **docs**: taken from the harness's official documentation only.
- **unverified**: the documentation does not say and no client was available.

A harness that is only documented or unverified is not counted as passing.

## Native contract

| Harness (client checked) | APM writes to | Native syntax and fields | `${VAR:-default}` | Unset, no default | Approval before servers run | Evidence |
|---|---|---|---|---|---|---|
| Claude Code (2.1.310) | `.mcp.json` (project), `~/.claude.json` (user) | `${VAR}` in `command`, `args`, `env`, `url`, `headers` | Supported | Left as literal text; `claude mcp list` warns | Project servers need workspace trust and approval; user servers do not | client |
| GitHub Copilot CLI (1.0.44) | `.mcp.json` (project, shared with Claude Code), `~/.copilot/mcp-config.json` (user) | `${NAME}` in `command`, `args`, `env`, header values (portable format) | Supported (portable format) | Not documented | Project servers load only after folder trust | docs; client for file locations |
| Cursor | `.cursor/mcp.json` (project), `~/.cursor/mcp.json` (user) | `${env:NAME}` in `command`, `args`, `env`, `url`, `headers` | Not documented | Not documented | Tool calls ask for approval by default | docs |
| Codex CLI | `.codex/config.toml` (project), `~/.codex/config.toml` (user) | No interpolation. `env_vars` forwards variables; `bearer_token_env_var` and `env_http_headers` name variables for HTTP | Not applicable | Not applicable | Project config only in trusted projects | docs |
| Gemini CLI | `.gemini/settings.json` (project), `~/.gemini/settings.json` (user) | `$VAR` or `${VAR}` in any settings string value | Supported | Empty string | stdio servers connect only in trusted folders | docs |
| Antigravity | `.agents/mcp_config.json` (project), `~/.gemini/config/mcp_config.json` (user) | No interpolation documented; `env` is literal | Not documented | Not documented | Tool calls run in Ask mode by default | docs |
| Hermes Agent | `~/.hermes/config.yaml` (user) | `${VAR}` documented for catalog entries (`command`, `args`, `url`, `headers`); `config.yaml` entries not documented | Not documented | Not documented | `enabled: false` skips a server | unverified |
| OpenCode | `opencode.json` (project), `~/.config/opencode/opencode.json` (user) | `{env:VAR}` in config values | Not documented | Empty string | Not documented | docs |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` (user) | `${env:VAR}` in `command`, `args`, `env`, `serverUrl`, `url`, `headers` | Not documented | Empty string | Team allowlists only | docs (Cascade documentation) |
| Kiro | `.kiro/settings/mcp.json` (project), `~/.kiro/settings/mcp.json` (user) | `${VAR}` (documented in `env` and `headers`) | Not documented | Not documented | Only variables listed in "Mcp Approved Env Vars" are expanded | docs |
| JetBrains Copilot | `$XDG_CONFIG_HOME/github-copilot/intellij/mcp.json` (user) | Not documented | Not documented | Not documented | Not documented | unverified |

## What APM writes

For one self-defined stdio server and one self-defined HTTP server that use a
set variable (`${DEMO_TOKEN}`), a defaulted one (`${DEMO_UNSET:-fallback}`),
an unset one (`${DEMO_MISSING}`) and a static value (`debug`):

| Harness, scope | Set reference | Defaulted reference | Static value | Value written to the file? |
|---|---|---|---|---|
| Claude Code, project | `${DEMO_TOKEN}` in every field | Kept | Kept | No |
| Claude Code, user | `${DEMO_TOKEN}` in every field | Kept | Kept | No |
| Copilot, project | `${DEMO_TOKEN}` in every field (the same `.mcp.json` entry as Claude Code) | Kept | Kept | No |
| Copilot CLI, user | `${DEMO_TOKEN}` | `env`: replaced by `${KEY}`; other fields kept | `env`: replaced by `${KEY}` | No |
| Cursor, project and user | `${env:DEMO_TOKEN}` in `env`, `args`, `headers`; `command` and `url` copied | Kept | Kept | No |
| Codex CLI, project and user | `env` written as `KEY: ${KEY}`: `env_vars = ["KEY"]`; any other `env` reference: server skipped for Codex with a warning; `Authorization`: `bearer_token_env_var` | Kept | Kept | No |
| Gemini CLI, project and user | `${DEMO_TOKEN}` in every field | Kept | Kept | No |
| Antigravity, project and user | Resolved at install time | Kept | Kept | Yes |
| Hermes Agent, user | Resolved at install time | Kept | Kept | Yes |
| OpenCode, project and user | `{env:DEMO_TOKEN}` in `env`, `command`, `headers`; `url` copied | Kept as `${...}` | Kept | No |
| Windsurf, user | Resolved at install time | Kept | Kept | Yes |
| Kiro, project and user | `${DEMO_TOKEN}` | `env`: replaced by `${KEY}` | `env`: replaced by `${KEY}` | No |
| JetBrains Copilot, user | `${env:DEMO_TOKEN}` | `env`: replaced by `${env:KEY}` | `env`: replaced by `${env:KEY}` | No |

## Known gaps

These existed before #3252 and are recorded here rather than changed by it:

- **Antigravity, Hermes Agent and Windsurf** write the resolved value into
  their configuration.
- **Targets that resolve at install time** (Antigravity, Hermes Agent,
  Windsurf) resolve `env` and `headers`
  but copy references in `command`, `args` and `url` unchanged, including
  spellings such as `${env:VAR}` that the harness may not read. Exception:
  Antigravity at user scope also resolves `${VAR}`, `${env:VAR}` and `<VAR>`
  in `args`; if the variable is not set, install fails for Antigravity and
  names the variable.
- **Cursor and OpenCode** copy references in `url` (and Cursor in `command`)
  unchanged.
- **Copilot CLI user scope, Kiro and JetBrains Copilot** replace static `env` values and
  defaulted `env` references with a reference named after the key.
- **Cursor, OpenCode, Codex, Antigravity, Hermes Agent and
  Windsurf** copy `${VAR:-default}` unchanged, although their documented syntax
  has no defaults.
- **Every harness**: an MCP `url` must start with a literal `http://` or
  `https://`, so the scheme itself cannot be a reference.

## Upgrading Claude Code user scope

Claude Code user scope (`apm install -g`, `~/.claude.json`) now writes
`${VAR}` references like project scope. Earlier releases wrote the resolved
values there.

1. After upgrading, run `apm install -g` once. It rewrites the MCP entries APM
   manages in `~/.claude.json` to `${VAR}` references, and their recorded state
   with them. Keys you added by hand are kept.
2. Set each variable in the environment Claude Code starts in. An app
   launcher does not see variables exported in a shell profile.
3. If `~/.claude.json` was synced, backed up or committed, rotate the affected
   tokens: the rewrite does not remove old copies.

## Values a dependency declares

An MCP server that a dependency (not your own `apm.yml`) declares with an
`env`, header or argument value starting with `!` is not configured on any
harness: some harnesses run such a value as a command. `apm install` names the
server and field once. The same value in your own `apm.yml` is written as
before.

## Registry argument variables

A registry server's argument variable (`{FOO}` in `packageArguments` or
`runtimeArguments`) that is marked secret, or whose value `apm install` reads
from the environment variable of the same name, is written at project scope as
the harness's reference (`${FOO}`, `${env:FOO}` or `{env:FOO}`), never as the
value. Codex CLI and Pi expand no reference in a project file's `args`, so the
server is skipped for them with one warning that names the config file (an
entry an earlier release wrote there is removed). Declare the server in
`apm.yml` with `registry: false` and the argument as a literal, or follow the
warning's user-scope step as printed: it names the variable to set, then prints
`apm install -g --mcp <server> --target <harness>` (with the declaration's
`registry:`, `transport:` and `version:` as flags) on its own line. A
declaration with any other setting, such as `package:`, is copied into the
user manifest first, and the command is `apm install -g --target <harness>`. Only the launcher the harness uses counts: an unused
package alternative never skips the server. On other harnesses, an entry an
earlier release wrote with the value is rewritten to the reference on the next
install, whatever the variable holds now. A required variable that is not set
is written as the reference too (Gemini CLI writes it empty, as before);
references resolve when the harness launches. One `[!]` line per server names
the config file and any variable to set. At every scope, a server's arguments
use only the variables that server declares, never a value collected for
another server. Otherwise user scope, Hermes Agent and Windsurf write the value
as before.

## How this was checked

- APM's output: the same declarations were installed for every harness and
  scope with the installed CLI in an isolated home, using synthetic values,
  and each generated file and the CLI output were searched for those values.
- Claude Code: a project `.mcp.json` and a user `~/.claude.json` using
  `${VAR}`, `${VAR:-default}` and an unset variable in every field were loaded
  by Claude Code 2.1.310 in an isolated configuration directory. A recording
  stdio command and a local HTTP endpoint captured the expanded values.
- Copilot CLI: `copilot mcp list` (1.0.44) in an isolated home showed which
  project files it reads.
