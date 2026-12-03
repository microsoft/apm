---
title: apm list
description: List the agent configuration on disk for your harnesses, and where each item came from
sidebar:
  order: 6
---

Show what agent configuration is on disk here -- skills, agents, instructions,
prompts, hooks, MCP servers and plugins -- for every harness you use, and where
each item came from.

## Synopsis

```bash
apm list [NAME] [-t TARGET[,TARGET...]] [-g] [-f text|json] [-v]
```

## Description

`apm list` is an offline, read-only inventory. It lists:

- items APM installed (project scope, user scope and your personal profile),
  with their health state;
- items other tools put in the locations each detected harness documents
  reading (hand-copied skills, harness plugins, MCP entries, local org files).
  APM makes no health claim about them.

It never writes a file, starts a process, opens a network connection or runs
the update check. It exits `0` whenever it renders, whatever the item states:
use [`apm audit --ci`](../audit/) as the gate.

:::note[Scripts moved]
Before 0.40, `apm list` printed the `scripts:` from `apm.yml`. Use
[`apm run --list`](../run/) for that. While `apm.yml` has scripts, bare
`apm list` prints one reminder line on stderr.
:::

## Options

| Option | Description |
|--------|-------------|
| `NAME` | Show one item, package (`owner/repo` or its short name), plugin id or profile (`personal:NAME`). Case-insensitive exact match. |
| `-t`, `--target TARGET[,TARGET...]` | Only show locations these harnesses document reading. With exactly one target, the `ORDER` column replaces `HARNESSES`. |
| `-g`, `--global` | Read user and system scope only, ignoring the current directory. |
| `-f`, `--format text\|json` | Output format (default `text`). `json` prints one document on stdout. |
| `-v`, `--verbose` | Add the evidence for each location, plus the "Sources read" and "Not visible to APM" blocks. |

## Scope

- Default: project (the current directory only) + user + system scope.
- `-g`: user + system scope.
- In CI (`CI` set to a true value, or a provider marker such as
  `GITHUB_ACTIONS`), the default reads project scope only and says so. `-g`
  reads user scope explicitly. Personal-profile state is never read in CI.

## Output

```
$ apm list
Agent config for ~/src/billing-api (project + user + system scope)
Harnesses: claude, codex, copilot; profile: personal:review

  NAME              SCOPE    SOURCE                        HARNESSES       STATE
Skills (3)
  pr-review         project  apm acme-eng/review-kit       all             ok
  pr-review         user     unrecorded: ~/.claude/skills  claude          -
  review-checklist  project  personal:review               all             ok
MCP servers (1)
  github            project  apm (apm.yml)                 claude,copilot  ok

4 items in 6 locations: 3 managed by APM (all ok), 1 not installed by APM
[i] Same name in more than one place: pr-review
[>] Compare copies for one harness: apm list pr-review --target claude
[i] Not visible to APM: claude server-managed settings, codex cloud-managed
    requirements (apm list -v)
```

Columns:

| Column | Meaning |
|--------|---------|
| `NAME` | The item name, or the settings key of an MCP server. |
| `SCOPE` | `project`, `user` or `system`. |
| `SOURCE` | `apm <owner/repo>`, `apm (apm.yml)`, `personal:NAME`, a harness install record (`<harness> plugin`), `org: <root>`, `reported <id>` (provenance the item reports about itself), `unrecorded: <where>`, or `not checked: <where>`. |
| `HARNESSES` | The detected harnesses that document reading the item's location; `all` means every harness in the header. Hidden when only one harness is detected. |
| `ORDER` | With one `--target`: `higher`, `lower` or `coexist` from that harness's documented rule for same-name copies, otherwise `unknown`. |
| `STATE` | `ok`, `modified`, `missing`, `orphaned`, `unverifiable`, or `-` for items APM did not install. |

The last line names what APM cannot see for your harnesses (for example
server-managed settings). `apm list` reports what is on disk, not what a
harness does with it.

## JSON

`apm list -f json` prints one document with `schema_version`, `command`,
`apm_version` and `ok`, then `context`, `summary`, `items`, `duplicates`,
`coverage` and `not_visible`. `-v` has no effect on JSON. MCP entries carry
only key names and counts (`transport`, `arg_count`, `env_keys`,
`url_origin`, `header_keys`), never values. Errors keep the envelope with
`"ok": false` and an `errors` list.

## Exit codes

| Code | Meaning |
|------|---------|
| `0` | Rendered, whatever the item states. |
| `1` | `NAME` was given and nothing matched. |
| `2` | Usage or internal error. |

## Examples

```bash
apm list                          # everything here, for every detected harness
apm list test-writer              # one item: locations, source, content check
apm list acme/team-skills -v      # what one package deployed
apm list --target opencode        # which same-name copy opencode documents first
apm list -g -f json > inventory.json
```

## Related

- [`apm view --file`](../view/) -- full provenance of one APM-managed file.
- [`apm audit --ci`](../audit/) -- gate on drift.
- [`apm deps list`](../deps/#apm-deps-list) -- the installed packages.
- [`apm targets`](../targets/) -- which harnesses APM deploys to.
- [`apm run --list`](../run/) -- the scripts in `apm.yml`.
