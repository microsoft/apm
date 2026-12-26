---
title: apm targets
description: Show and inspect resolved deployment targets for the current project
sidebar:
  order: 15
---

Show which agent harnesses APM will deploy to from the current project,
and why.

## Synopsis

```bash
apm targets [OPTIONS]
```

## Description

`apm targets` prints the canonical target table for the current
directory: every supported harness, whether APM considers it active,
the filesystem signal that activated it, and where compiled output
will land.

Resolution order matches `apm compile`:

1. `--target` / `--all` on the command line (not applicable to
   `apm targets` itself, but reflected by `compile` and `install`).
2. `targets:` field in `apm.yml`.
3. Auto-detection via filesystem signals (see [Detection signals](#detection-signals)).
4. When nothing is detected, the targets `apm.lock.yaml` recorded (source
   `apm.lock.yaml recorded targets`), for example on a clone whose harness
   folders are gitignored.

Use this command before `apm compile` or `apm install` to confirm
what auto-detection resolves to. If APM lists a target you do not
intend (for example, `CLAUDE.md` is project documentation, not a
Claude Code config), pin `targets:` explicitly in `apm.yml`.

## Subcommands

Invoking `apm targets` without a subcommand prints the resolved-target
table. Two subcommands edit the team's harnesses, the `targets:` list in
`apm.yml`:

```bash
apm targets add cursor copilot   # add to apm.yml targets:
apm targets remove copilot       # remove from apm.yml targets:
```

- The edit keeps the file's comments and key order; a singular `target:`
  is folded into the list.
- A name already in (or absent from) the list is reported with one `[i]`
  line and leaves `apm.yml` unchanged for it.
- An unknown name is refused with the known names listed (exit 2), and so
  is a bare `apm targets add` with no names. An experimental harness is
  accepted once its flag is enabled; until then the refusal prints the
  `apm experimental enable <flag>` command.
- Removing the last team harness writes `targets: []`: the team commits no
  harness files. It also migrates the lockfile: each team file APM can prove
  it deployed unchanged is deleted, each edited file is kept and named once,
  and `apm.lock.yaml` keeps the dependencies with no harness output. The
  harness's root file `apm compile` wrote (such as `CLAUDE.md`) is deleted
  while APM's header and Build ID still match; an edited or hand-written one
  is kept and named. The `.gitattributes` block follows the lockfile, so APM's
  marking goes too. Editing `apm.yml` to `targets: []` by hand changes no file
  until you run this. `AGENTS.md` is not a harness file: under `targets: []`,
  a plain `apm compile` still writes the team's `AGENTS.md` (and no
  `CLAUDE.md`, `GEMINI.md` or Copilot file); `apm compile --target <harness>`
  writes only your personal file.
- With no `targets:` declared there is nothing to remove (exit 2).
- The first `apm targets add` on a git checkout with no `targets:` writes only
  the harnesses you name. If the team set inferred from git (below) has
  others, one `[!]` line names them before `apm.yml` is written: the next
  install no longer targets them and removes their files. To keep them, run
  `apm targets add <harness>` for each, then `apm install`, and commit
  `apm.yml` and `apm.lock.yaml`.

### Team targets and `--target`

`targets:` in `apm.yml` is the team set: every developer's install deploys
it and `apm.lock.yaml` records only it. In a git checkout, a `--target`
naming a harness outside that set deploys it as a personal harness (see
below): it never enters the shared lockfile. Outside a git checkout there
are no personal harnesses, and `--target` behaves as it did before team
targets. CI and `--frozen` installs detect no personal harness: only a
harness named with `--target` deploys for you, `apm.yml` and
`apm.lock.yaml` stay unchanged, and the next install without that
`--target` removes its files.

Without `targets:`, a git checkout's team set is inferred: the harnesses
`apm.lock.yaml` records (the committed lock; until one is committed, the
one in your clone) plus harness folders git tracks, such as `.claude/` or
`CLAUDE.md`. Every other harness you use is personal, so a checkout with
neither installs only your personal harnesses. In a new project (no
`apm.lock.yaml` yet), a harness folder you have not committed stays yours,
and one `[i]` line says how to share it: `apm targets add <harness>`, then
`apm install`, and commit `apm.yml` and `apm.lock.yaml`. If the lock or git cannot be
read, one `[!]` line says so and no personal file is written. Declare the
team with `apm targets add <harness>`.

### Personal harnesses (`--local`)

A harness you use but the team does not is a personal harness. `--local`
saves it for this clone only; `apm.yml` is not touched:

```bash
apm targets add cursor --local      # saved for this clone
apm targets remove cursor --local   # removes its deployed files
```

- The next `apm install` deploys the team set plus your personal harnesses
  and names each source on one `Targets:` line. When saved personal harnesses
  are re-applied (including alongside `--target <harness>`), one `[i]` line
  names the re-applied harnesses and the `apm targets remove <harness> --local`
  remedy. Personal files are kept out of git by an APM-managed block in
  `.git/info/exclude` and are never recorded in `apm.lock.yaml`.
- With no saved choice, install picks a personal harness from your
  `apm config` target, the harness you run in, a harness installed in your
  home folder, or an untracked harness folder in the project. A harness it
  finds is saved for this clone; your `apm config` target is not, so
  changing it re-targets the next install.
- `--local` accepts an experimental harness once `apm experimental enable
  <flag>` has turned it on, and a saved one stays removable after the flag is
  off. `x-<vendor>-<name>` team entries cannot be personal targets, and a
  user-scope-only harness (`copilot-cowork`) is refused: install it with
  `apm install --target copilot-cowork --global --only=apm` (your user
  manifest's packages) or `apm install <package> --target copilot-cowork
  --global --only=apm`. A harness that deploys
  outside the project tree (`copilot-app`) is refused too: declare it in
  `apm.yml` `targets:` as a team harness.
- With no saved choice, a `--local` edit saves only the eligible harnesses of
  your configured default target; one it leaves out is named once.
- `remove --local` deletes the files APM deployed for that harness. A file
  you edited is kept and named.
- Git treats excluded files as expendable: a teammate commit at the same
  path overwrites your copy on pull. So each install names a personal file
  you edited with one `[!]` line, telling you to edit its source package
  instead, and names once a personal copy a pull already replaced. Run an
  install after editing: when no install runs between your edit and the
  pull, git leaves no trace of the edit, so APM cannot name it.
- Editing one file of a personal skill keeps the skill's other files: an
  install removes only files the package no longer ships.
- A personal harness never fails the team install. If its copy would replace
  a team file at the same path (for example in `.agents/skills/`), that
  harness is not deployed and one `[!]` line names the path and
  `apm targets add <harness>`. Under `unmanaged_files: deny` the install
  fails instead; the team file is never changed.
- A detected or saved personal harness that a blocking org policy
  `compilation.target` rule does not allow is not deployed: one `[!]` line
  names it and the rule, its files from earlier installs are kept, and the
  team install proceeds. A harness you name with `--target` or `--runtime`
  is judged with the team set, so the same policy refuses the install.
- A team harness may also read another harness's folder (a team copilot or
  cursor reads `.claude/skills`). A personal skill there is written only when
  org policy allows it for every team harness that reads the folder; one `[i]`
  line names the skill and those harnesses, and the file stays out of git and
  `apm.lock.yaml`. If policy refuses it, one `[!]` names the folder, the rule
  and the remedy; under `enforcement: warn` the skill is written and a `[!]`
  names the rule. Other personal content in such a folder (agents, commands,
  instructions) is withheld with one `[!]` naming the reading harness. A
  personal MCP server is never written where a team harness reads it.
- Outside a git checkout there are no personal harnesses, and
  `--dry-run` previews never save a choice.
- If this clone's record (`<git-dir>/apm/harness-overlay.json`) cannot be
  read, one `[!]` line names it, no personal file is written and the team
  install runs; move it aside with the `mv` command that line prints, then rerun.

### Personal instructions

`apm compile` also gives a personal harness the team's instructions, but
only in a file that harness documents as personal and uncommitted. Compile
decides which harnesses are the team's exactly as install does (declared
`targets:`, or the inferred team set above). For now that file is Claude
Code's `CLAUDE.local.md`:

- APM writes between its own markers; your lines outside them are kept. A
  `CLAUDE.local.md` without APM's markers is never overwritten: it is kept
  and named.
- The path is kept out of git by the same `.git/info/exclude` block, and
  the file is written only once that block is in place. If the exclude
  file cannot be found or updated, a repository `.gitignore` un-ignores
  the file, or git cannot report what it tracks, nothing is written and
  one warning says why.
  `apm.lock.yaml` and every team file stay byte-identical.
- The section is rendered as the team compile renders it: pre-compile
  scripts run first, links resolve from each instruction's own file, and
  `--no-links`, `compilation.resolve_links`, `local_only` and `exclude`
  apply, and the constitution leads the section unless `--no-constitution`.
  When nothing is left to render, the section is taken out.
- The record follows the project, not its path. After moving or renaming a
  subproject, run `apm install` (or `apm compile`) once so git ignores its
  personal files at the new path; the old line goes.
- With an empty inferred team, `apm compile --single-agents` leaves
  `CLAUDE.local.md` untouched unless you pass `--target claude`.
- It is not written when git tracks `CLAUDE.local.md`, or when the
  repository has an `AGENTS.md` but tracks no `CLAUDE.md` (Claude Code
  stops reading `AGENTS.md` once `CLAUDE.local.md` exists). One `[i]` line
  says why.
- Any other personal harness has no such file. Compile prints one `[i]`
  line and writes nothing. CI, `--dry-run` and a folder outside git write
  nothing; there, every `--target` compiles as a team target.
- `--watch` with a `--target` outside the team's `targets:` is refused.
- `apm targets remove claude --local` removes only APM's section. A section
  you edited, or a file that is no longer UTF-8, is kept and named. A file
  that still holds your own lines stays excluded from git.

## Options

| Flag | Description |
|------|-------------|
| `--json` | Emit machine-readable JSON instead of the table. One object per canonical target with `target`, `status`, `source`, `deploy_dir`, `needs`. |
| `--all` | In `--json` mode, include the stable explicit-only target rows (`agent-skills`, `antigravity`, `grok-bot`, `hermes`; excluded by default). No effect on table output. |

The `agent-skills` meta-target is a multi-harness fan-out for shared
`.agents/skills/` output. It is not a harness and is excluded from the
default table.

An enabled experimental target declared in `apm.yml` (see
[`apm experimental`](../experimental/)) is listed as active, with its source,
in every view. A disabled one is not a valid target. A target that writes to
native storage shows where it writes: `copilot-app` its `~/.copilot/` store
(`data.db`) and `copilot-cowork` its Cowork skills folder, or `n/a` when that
store is not on this machine.

## Examples

Show the resolved target table:

```bash
apm targets
```

Sample output in a project with `CLAUDE.md` and `.cursor/`:

```
  TARGET       STATUS     SOURCE                                   DEPLOY DIR
  ------------ ---------- ---------------------------------------- ----------
  claude       active     CLAUDE.md                                .claude/
  copilot      inactive   needs .github/copilot-instructions.md    .github/
  cursor       active     .cursor/                                 .cursor/
  codex        inactive   needs .codex/                            .codex/
  gemini       inactive   needs GEMINI.md                          .gemini/
  grok-build   inactive   needs .grok/                             .grok/
  opencode     inactive   needs .opencode/                         .opencode/
  windsurf     inactive   needs .windsurf/                         .windsurf/
  kiro         inactive   needs .kiro/                             .kiro/
  pi           inactive   needs .pi/                               .pi/
```

When `targets:` is declared in `apm.yml`, each declared target shows
`apm.yml` as its source. A harness that is yours in this clone (saved with
`--local`, or with files a personal install deployed) shows status `personal`
and source `yours, in this clone (not in apm.yml)`, also under `targets: []`.
Removing a team harness you had before the team adopted it makes it yours
again: the next install deploys it for you.

Machine-readable form:

```bash
apm targets --json
apm targets --json --all
```

## Detection signals

Auto-detection walks the project root for these markers. The first
match per target is enough to activate it. When markers for several targets
are present, APM deploys to each of them and names the markers it found, for
example `Targets: claude, cursor  (source: auto-detect from claude (.claude/), cursor (.cursor/))`.
Harnesses installed only in your home directory never add a team target.

| Target | Signal(s) APM looks for | Deploy directory |
|--------|-------------------------|------------------|
| `copilot` | `.github/copilot-instructions.md` or `.github/mcp.json` file, or `.github/instructions/`, `.github/agents/`, `.github/prompts/`, or `.github/hooks/` directory | `.github/` |
| `claude` | `.claude/` directory, or `CLAUDE.md` file | `.claude/` |
| `grok-build` | `.grok/` directory | `.grok/` |
| `cursor` | `.cursor/` directory, or `.cursorrules` file (legacy) | `.cursor/` |
| `codex` | `.codex/` directory | `.codex/` |
| `gemini` | `.gemini/` directory, or `GEMINI.md` file | `.gemini/` |
| `opencode` | `.opencode/` directory | `.opencode/` |
| `windsurf` | `.windsurf/` directory | `.windsurf/` |
| `kiro` | `.kiro/` directory | `.kiro/` |
| `pi` | `.pi/` directory | `.pi/` (skills in `.agents/skills/`) |
| `agent-skills` | Meta-target; never auto-detected. Opt in via `targets:` in `apm.yml` or `--target agent-skills` on `apm install` / `apm update` (compile is a no-op for this target). | `.agents/` |

Notes:

- Detection is filesystem-only. APM does not inspect file contents to
  decide whether a marker is "real".
- A `CLAUDE.md` written as documentation will still activate the
  `claude` target. Pin `targets:` in `apm.yml` to override.
- A root `.mcp.json` is not a signal: Claude Code and Copilot both read it.
- `vscode` is a deprecated alias of `copilot` and has no row of its own.
  `intellij` is an IDE, not a target: APM never records it in `targets:`;
  use `copilot` for GitHub Copilot in JetBrains IDEs.
- If no signals are found and `apm.yml` declares no `targets:`,
  `apm targets` prints the full table with every row inactive and an
  info hint to create a harness config or declare `targets:`
  explicitly.

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | Table or JSON printed (including the all-inactive case). |
| 1 | `apm targets add` / `remove`: no `apm.yml` in the current directory. |
| 2 | `apm targets add` / `remove`: an unknown or missing harness name, or `remove` with no `targets:` declared in `apm.yml`. |

## Related

- [`apm install`](../install/) -- uses the same target resolution to decide which harness configs to wire.
- [`apm compile`](../compile/) -- compiles primitives for the targets shown here.
- [Targets matrix](../../targets-matrix/) -- per-target output layout and feature support.
- [Concepts: primitives and targets](../../targets-matrix/)
