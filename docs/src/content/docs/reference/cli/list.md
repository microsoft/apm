---
title: apm list
description: List every copy of agent config on disk, grouped by folder, and the APM package it came from
sidebar:
  order: 6
---

Show every copy of agent config on disk -- skills, agents, instructions, MCP
servers, hooks and plugins -- grouped by folder, and the APM package each one
came from.

## Synopsis

```bash
apm list [NAME | FOLDER] [-t HARNESS] [-g] [-f text|json] [-v]
```

## Description

`apm list` is an offline, read-only inventory of every copy of agent config
on disk: skills, agents, instructions, MCP servers, hooks and plugins, in
this project and in your user folders. Each copy is one row, grouped by the
folder it is in, with the APM package it came from (or `no APM package`).

It never writes a file, starts a process, opens a network connection or runs
the update check. It exits `0` whenever it renders, whatever the states:
use [`apm audit --ci`](../audit/) as the gate.

`apm list` does not say which copy a harness loads. That is up to each
harness: see its docs.

:::note[Scripts moved]
Before 0.40, `apm list` printed the `scripts:` from `apm.yml`. Use
[`apm run --list`](../run/) for that. While `apm.yml` has scripts, bare
`apm list` prints one reminder line on stderr.
:::

## Options

| Option | Description |
|--------|-------------|
| `NAME` | Every copy of one name, compared by content. Also matches a package (`owner/repo` or its short name), a plugin id or a profile (`personal:NAME`). Case-insensitive exact match. |
| `FOLDER` | A path (starts with `~`, `.`, or a path separator, or contains a path separator and names an existing relative directory). Use `./` for a single-component relative directory, such as `./docs`. An exact folder heading shows its copies, each compared with the other copies of its name; any other folder shows everything under it. Unprefixed slash-containing values that are not directories remain available for `owner/repo` package matching. |
| `-t`, `--target HARNESS` | Everything under the harness home folder (for example `~/.copilot`), plus the folders APM deploys to for that harness. The folders come from APM's target registry. With `NAME`, keeps only that harness's folders. |
| `-g`, `--global` | Only your user folders (`~`), not this project. |
| `-f`, `--format text\|json` | Output format (default `text`). `json` prints one document on stdout. |
| `-v`, `--verbose` | Add one `files:` line under each copy: its files compared with the other copies of its name. |

## Scope

- Default: project (the current directory only) + user + system scope.
- `-g`: user + system scope.
- In CI (`CI` set to a true value, or a provider marker such as
  `GITHUB_ACTIONS`), the default reads project scope only and says so.

## Output

```
$ apm list
Agent config for ~/src/billing-api (project scope) and ~ (user scope)
Harnesses: claude, codex, copilot
One harness, e.g.: apm list -t claude   One name, e.g.: apm list pr-review

./.agents/skills (2 copies)
  NAME          KIND   SCOPE    STATUS                           PACKAGE@PIN
  pr-review     skill  project  locked                    review-kit@v2.1.0
  test-writer   skill  project  modified                  review-kit@v2.1.0

./.mcp.json (1 copy)
  NAME    KIND        SCOPE    STATUS                            PACKAGE@PIN
  github  MCP server  project  locked                           this project
    runs: a local program (stdio)

~/.claude/skills (1 copy)
  NAME       KIND   SCOPE  STATUS                                PACKAGE@PIN
  pr-review  skill  user   untracked                          no APM package

[+] 3 copies from APM packages checked: 2 locked, 1 modified, 0 missing.
    1 untracked (no APM package).
[i] Copies with different files (project and user-scope skills): pr-review
[>] One name, e.g.:             apm list pr-review
[>] One folder, e.g.:           apm list ./.agents/skills
[>] One harness, e.g.:          apm list -t claude
[>] Copies compared by content: apm list -v
[>] A ticket:                   apm list -f json
[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible
```

Each row is one copy. `NAME` is the file or folder name, so the folder plus
`NAME` is the exact path; for an MCP server or a plugin in a settings file,
the heading is the file and `NAME` is the key. `PACKAGE@PIN` is
right-aligned at column 80, or on the next line when the row is too long.

`STATUS`:

| Status | Meaning |
|--------|---------|
| `locked` | From an APM package; the files match APM's lock record. |
| `personal` | From an APM package for a personal harness (one outside the team's `targets:`); the files match this clone's own record, never the lock. In `-f json` every such item also carries `"personal": true`, whatever its status. |
| `modified` | Edited since install. |
| `missing` | In `apm.yml`, not on disk. |
| `orphaned` | Recorded by APM, no longer declared. |
| `edits not tracked` | From an APM package, but APM did not record its files, so it cannot tell if they changed. A Claude plugin APM enabled in `.claude/settings.json` shows this with its package, and so does a skill `apm init --discover --apply` recorded in place, until `apm install` records its files. |
| `untracked` | No APM package for this path; who put it there is unknown. A plugin you enabled yourself stays `untracked`. |
| `kept` | A personal file you edited, kept when its package was removed. It is yours now: the PACKAGE column shows `- (was NAME)`, it is not counted as an APM copy, and it stays excluded from git until you delete it. |

`runs:` says what an MCP server or hook runs (a remote host, or a local
program) without printing commands, arguments or values.

## Comparing copies

`apm list NAME`, `apm list FOLDER` and `-v` compare the copies of one name by
content: `as installed`, `same as <package>@<pin>`, `different from ...`,
`only copy`, or `not compared`. "Same" means identical bytes; it is not proof
of origin. APM compares file lists and sizes first and reads bytes only when
they match. It never follows a link inside a copy, and a copy that is too
large (over 2000 entries, 1 MiB per file or 8 MiB per copy) is `not compared`.

```
$ apm list pr-review
pr-review (skill): 2 copies, 2 different sets of files

  NAME       KIND   SCOPE    STATUS     FILES
    PATH                                                             PACKAGE@PIN
  pr-review  skill  project  locked     as installed
    ./.agents/skills/pr-review                                 review-kit@v2.1.0
    from acme-eng/review-kit, in ./apm.yml
  pr-review  skill  user     untracked  different from review-kit@v2.1.0
    ~/.claude/skills/pr-review                                    no APM package
    who put it there is unknown

[i] Which copy a harness loads is up to that harness: see its docs
[>] Only one harness's folders, e.g.: apm list pr-review -t claude
[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible
```

## Native plugin roots

When `apm list NAME` or `apm list FOLDER` shows a plugin that APM deployed
whole (Claude Code or GitHub Copilot CLI), a separate note compares its
plugin root with the fingerprint in `apm.lock.yaml`. The note is not a copy
row and is not counted in the totals; JSON and bare `apm list` do not show it.

```
Native plugin roots, compared with apm.lock.yaml (not counted above):
  review (claude, user scope): matches
    ~/.agents/plugins/review
  review (copilot cache, user scope): unverifiable: a cached copy, not compared
    ~/.copilot/installed-plugins/apm-u-1a2b3c4d/review
```

| Word | Meaning |
|------|---------|
| `matches` | The root's files equal the lock fingerprint. |
| `modified` | They differ: a file was added, removed or changed. At user scope a changed exec bit counts; at project scope only paths and bytes do. |
| `unverifiable` | Not compared; the reason follows. |

APM reads a root only when exactly one entry in the harness's settings binds
the plugin name, the marketplace name and the marketplace path the lock
records. A root that is missing, reached through a link or junction, a link
or a special file inside it, an unreadable file or marketplace record, a root
over 2000 entries or 64 MiB, no binding or more than one, or a lock record
without a fingerprint is `unverifiable`. A lock record, settings entry or
Claude Code marketplace record that points at another folder, such as another
checkout, is `unverifiable` and names that folder without reading it. A
plugin APM records but that has no other copy still gets its line when `NAME`
otherwise finds nothing. A copy in a harness's plugin cache is always
`unverifiable` and never read. The note does not say which copy a harness
loads. In CI without `-g` it covers project scope only.

## JSON

`apm list -f json` prints one document with `schema_version` (`1`),
`command`, `apm_version` and `ok`, then `context`, `summary`, `items`,
`duplicates`, `different_files`, `coverage` and `not_visible`. `-v` has no
effect on JSON.

- Each location carries `status`, `package`, `files` (the comparison label,
  never a content digest), `lock_target` (the targets APM's lockfile recorded
  for it, or `null`) and `origin` (`apm-lock-record` or `unknown`).
- `summary.copies` counts copies and equals the text footer numbers. Its
  `personal` key counts personal-harness copies (`0` without a personal
  harness); it is an additive key, so `schema_version` stays `1`. Its `kept`
  key counts edited personal copies kept from a removed package (status
  `kept`); they are counted in `summary.not_apm`, never as APM's. Also
  additive.
- MCP entries carry only key names and counts (`transport`, `arg_count`,
  `env_keys`, `url_origin`, `header_keys`), never values.
- Errors keep the envelope with `"ok": false` and an `errors` list.

:::caution[Deprecated: `harnesses`]
The per-location `harnesses` field (which harnesses document reading a path)
is a reader claim. It stays in schema 1 for compatibility and is removed in
schema 2. Do not build on it.
:::

With `-t`, the JSON keeps the schema 1 selection (the locations the named
harnesses document reading), so existing scripts keep working.

## Exit codes

| Code | Meaning |
|------|---------|
| `0` | Rendered, whatever the states. |
| `1` | `NAME` or `FOLDER` was given and nothing matched. |
| `2` | Usage or internal error. |

## Examples

```bash
apm list                          # every copy, grouped by folder
apm list genesis                  # every copy of one name, compared by content
apm list ~/.copilot/skills        # one folder, with the other copies of each
apm list ~/.copilot               # everything under a folder
apm list docs/src/content/docs    # an existing relative folder
apm list -t copilot               # ~/.copilot plus the folders APM deploys to
apm list genesis -t copilot       # one name, only copilot's folders
apm list -g -f json > inventory.json
```

## Related

- [`apm view --file`](../view/) -- full provenance of one APM-managed file.
- [`apm audit --ci`](../audit/) -- gate on drift.
- [`apm deps list`](../deps/#apm-deps-list) -- the installed packages.
- [`apm targets`](../targets/) -- which harnesses APM deploys to.
- [`apm run --list`](../run/) -- the scripts in `apm.yml`.
