---
title: Upgrade to APM 1.0
description: Move a project from APM 0.x to 1.0. What was removed, what behaves differently on your next install, and the one change to make for each.
---

APM 1.0 keeps your `apm.yml` and `apm.lock.yaml` working. A few surfaces were removed and a
few behaviors changed: work through this page, run `apm install`, review `git status`, and commit.

## Before you upgrade

- Upgrade CI, update bots and every teammate's machine together, CI and bots first. An older
  APM refuses lockfile fields it does not know, so its `apm audit --ci` fails on a lockfile
  1.0 wrote. See [Upgrade order](../../reference/compatibility/#upgrade-order).
- Pin CI to the new release:

  ```yaml
  - uses: microsoft/apm-action@v1
    with:
      setup-only: 'true'
      apm-version: '1.0.0'
  ```

- Upgrade the CLI on each machine: [Upgrade APM](../installation/#upgrade-apm).

## Removed in 1.0

- **`--target agents`.** `--target agents`, `--runtime agents` and
  `apm config set target agents` exit 2 and write nothing; a default saved earlier as `agents`
  is refused the same way. Use `--target copilot` for `.github/` or `--target agent-skills`
  for `.agents/skills/`. A singular `target: agents` in `apm.yml` still parses; write
  `copilot` when you move it to `targets:`.
- **`<VAR>` placeholders in MCP server config.** Write `${VAR}`. If an MCP server in your
  `apm.yml` uses `<VAR>` in `env`, `headers`, `args` or `url`, `apm install`, `apm update` and
  `apm install --mcp` exit 1 before writing anything and name the server, the field and the
  `${VAR}` fix. A dependency's server that uses `<VAR>` is held back with one warning and the
  rest installs; ask the package author to write `${VAR}`.
- **Windsurf hooks.** APM no longer writes them. The next `apm install` removes APM's entries
  from `.windsurf/hooks.json` and keeps yours.

## Changed behavior

- **Install deploys to every harness it finds.** With several harness folders at the project
  root, `apm install` deploys to each and names their markers instead of stopping with
  `Multiple harnesses detected`. Declare `targets:` in `apm.yml` to choose.
- **Undeclared harnesses can be personal.** In a git checkout without `targets:`, the team's
  harnesses are the ones in `apm.lock.yaml` plus those whose folders git tracks. Any other
  harness is personal: it gets the files, kept out of git and out of `apm.lock.yaml`. Run
  `apm targets add <harness>` for each harness the team shares.
- **`apm init --yes` records no `targets:`.** Run unattended or without a terminal, `init`
  names the harness folders it finds but does not write them. Pass `--target`, or run
  `apm targets add <harness>` after init.
- **`apm config set target` is deprecated.** It still works and warns once. Use
  `apm targets add <harness> --local` (just you) or `apm targets add <harness>` (the team).
- **`apm audit --policy <source> --no-policy` is a usage error (exit 2).** Pass one of the two.
- **Gemini `Stop` hooks run after every agent turn** (`AfterAgent`), not once at session end.
  The next `apm install` rewrites them; make sure the hook is safe to run each turn.
- **Hooks under an event a harness does not document are skipped** with one warning instead of
  written. Move the hook to a documented event; see the
  [Targets matrix](../../reference/targets-matrix/).

## New in 1.0

- `apm targets add` and `apm targets remove` edit the team's harnesses in `apm.yml`. `--local`
  keeps a harness for you only; `targets: []` means the team commits no harness files.
  See [Adopt APM in a mixed-tool team](../../consumer/mixed-tool-teams/).
- `apm config set policy-source <file-or-url>` makes `apm install -g`, `apm update -g` and
  `apm uninstall -g` enforce your org policy, and an administrator's machine policy sets a floor
  other policies only tighten. See
  [Enforce policy on every developer machine](../../enterprise/govern-every-machine/).
- `-g` commands that change your user lockfile keep the previous `apm.yml` and lockfile in
  `~/.apm/previous/`. See
  [Undo a user-scope change](../../consumer/personal-setup/#undo-a-user-scope-change).
- The `apm audit --ci -f json` report has a published schema, `audit-ci-output-v1`, stable for
  all of 1.x. See
  [Parse the report in your own tooling](../../enterprise/enforce-in-ci/#parse-the-report-in-your-own-tooling).
- `apm update` and `apm update --dry-run` list the primitives each updated dependency adds,
  removes or changes. See [`apm update`](../../reference/cli/update/).

## Singular `target:` still works

The `target:` key in `apm.yml` still works and warns, naming the `targets:` value to write when
it can. It will be removed in v2.0.0 or later, not before 2027-02-17. See
[Compatibility guarantees](../../reference/compatibility-guarantees/).

## Verify the upgrade

After the CLI is on 1.0 everywhere, run in each project:

```bash frame="terminal"
apm install
git status
apm audit --ci
```

`git status` should show only the changes this page names. Commit them. `apm audit --ci` then
ends with `All <n> check(s) passed` and exits 0; CI runs the same gate on the committed tree.

## Older upgrades

If you are on an older 0.x release, read the
[CHANGELOG](https://github.com/microsoft/apm/blob/main/CHANGELOG.md) entries between your
version (`apm --version`) and 1.0. These changes need action, in addition to the 1.0 changes
above:

- **0.37:** Replace the `vscode` target with `copilot`. Copilot project MCP servers move from
  `.github/mcp.json` to root `.mcp.json`, shared with Claude Code; `apm install` moves the
  entries APM wrote, then review static `env:` values. With `default_host:` set, write GitHub
  packages as `github.com/owner/repo`.
- **0.36:** `apm install --frozen` also fails when a deployed file differs from its locked hash.
  Save local edits with `apm export-patch`, move the edited files aside, run `apm install`, and commit.
- **Shared skill folder:** skills for Copilot, Cursor, OpenCode, Codex, Gemini, Windsurf and Pi
  deploy to `.agents/skills/`. Your next `apm install` moves the files APM recorded and
  updates the lockfile; `--legacy-skill-paths` keeps the old per-harness folders.
- **From `awd-cli`:** uninstall it (`pip uninstall awd-cli`), install APM, and rename
  `awd.yml` to `apm.yml`. Then run `apm install` to regenerate the lockfile.

### Claude: instructions move to AGENTS.md (0.38)

Claude projects now get always-on and single-directory instructions through
`AGENTS.md`, which each generated `CLAUDE.md` imports with `@AGENTS.md`.
Path-scoped instructions (for example `applyTo: "**/*.py"`) stay in
`.claude/rules/`.

1. In a project that compiles, run `apm install`. Once a compiled `AGENTS.md`
   carries an always-on or directory instruction, it removes the
   `.claude/rules/<name>.md` file APM wrote for it and names where it moved.
   A rule file you edited is kept with a warning; delete it to finish the move.
2. Run `apm compile` (install prints a reminder). It writes the root
   `AGENTS.md`, a `<dir>/AGENTS.md` for each single-directory instruction, and
   a `CLAUDE.md` next to each that contains `@AGENTS.md`.
3. Commit the new `AGENTS.md` and `CLAUDE.md` files.

A hand-authored root `CLAUDE.md` that does not import `@AGENTS.md` changes
nothing: `apm install` keeps every instruction in `.claude/rules/` and warns
once. To opt in, add a line `@AGENTS.md` to it, then rerun `apm install` and
`apm compile`. A hand-authored root `AGENTS.md` also keeps every instruction in
`.claude/rules/`; to opt in, set `compilation.agents_md.mode: managed_section`
in `apm.yml` and add the `<!-- apm:start -->` and `<!-- apm:end -->` markers to
the file once each. APM never overwrites either file.

The `apm compile` reminder clears once a compile has written each routed
instruction as it is now. Changing an instruction's `applyTo` or body brings
the reminder back until you compile again.

In projects that target Claude plus Copilot or Codex, the shared `AGENTS.md`
keeps the optimizer's placement, so a directory or file-type instruction can
load at the root for Claude. Use Claude-only targets or narrower globs if that
matters. A directory instruction stays in `.claude/rules/` when its directory
does not exist or `compilation.strategy` is `single-file`.

A nested `AGENTS.md` loads when Claude opens a file in that folder, not in
sessions that only run shell commands; put guidance needed there at the root.

Under exactly `targets: [claude]`, instructions stay in `.claude/rules/` and
`AGENTS.md` leaves out each one the committed lock records there, so Claude
reads each instruction once. After upgrading, a committed `AGENTS.md` from an
older compile still carries them, so Claude reads them twice until you run
`apm compile` once (`apm compile --clean` if it names `AGENTS.md` files it no
longer writes) and commit the result.
User scope (`apm install -g`) is unchanged: every instruction stays in
`~/.claude/rules/`. Details: [`apm compile`](../../reference/cli/compile/).

#### Projects that never compile

From 0.39, a project that installs without running `apm compile` keeps the 0.37 layout: `apm install` writes always-on and directory instructions to `.claude/rules/`, as before 0.38. If a 0.38 install removed those files, the next `apm install` restores them. Projects that compile keep `AGENTS.md` and its `CLAUDE.md` import. No action is needed either way.
