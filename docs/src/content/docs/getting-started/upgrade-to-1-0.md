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

- `apm targets add` and `apm targets remove` edit the team's harnesses in `apm.yml`; `--local`
  keeps a harness for you only. See [`apm targets`](../../reference/cli/targets/).
- `targets: []` declares a team that commits no harness files; each developer's harness stays
  personal. See [Manifest schema](../../reference/manifest-schema/).
- `apm config set policy-source <file-or-url>` makes `apm install -g`, `apm update -g` and
  `apm uninstall -g` enforce your org policy. See
  [Govern user-scope installs](../../enterprise/apm-policy/#govern-user-scope-installs).
- `apm update` and `apm update --dry-run` list the primitives each updated dependency adds,
  removes or changes. See [`apm update`](../../reference/cli/update/).
- `-g` commands that change your user lockfile keep the previous `apm.yml` and lockfile in
  `~/.apm/previous/`. See
  [Roll back a user-scope update](../../reference/cli/update/#roll-back-a-user-scope-update).

## Singular `target:` still works

The `target:` key in `apm.yml` still works and warns, naming the `targets:` value to write when
it can. It will be removed in v2.0.0 or later, not before 2027-02-17. See
[Compatibility guarantees](../../reference/compatibility-guarantees/).
