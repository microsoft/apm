---
title: apm deny
description: Block executable primitives from dependency packages.
sidebar:
  order: 26
---

## Synopsis

```bash
apm deny [OPTIONS] PACKAGES...
```

## Description

`apm deny` blocks executable primitives from one or more dependency packages.
By default, it writes the decision to the project's committed
`apm.yml` under `executables.deny`. Pass `--user` to write a machine-local
decision to `$APM_HOME/config.json` (default `~/.apm/config.json`) instead. Without `--user`, run
the command from an APM project. `--user` also works outside a project and
reads the packages `apm install -g` installed.

A deny takes precedence over an allow. For the full precedence model and the
executable types covered by the gate, see
[`apm approve` -- Precedence](../approve/#precedence-deny-wins-first-match-wins).

## Arguments and options

| Argument or flag | Description |
|---|---|
| `PACKAGES...` | One or more installed packages, by identity (`owner/repo`), install spec (`plugin@marketplace`) or local path. Required. |
| `--user` | Record the deny in `$APM_HOME/config.json` (default `~/.apm/config.json`) instead of `apm.yml`. |
| `-g`, `--global` | Deny packages `apm install -g` installed, from any directory. |

Every reference resolves to the installed package's identity, the key the
deny is recorded under. A reference that matches no installed package exits 1
and writes nothing. For an installed package that declares executable types,
APM records those types; one that declares none yet gets all supported
executable types blocked. Writing a deny also removes a matching allow from the
selected store. To lift a deny, run `apm approve <pkg>` against the same store
(add `--user` for a `--user` deny).

The next `apm install` or `apm update` stops deploying the denied package's
hooks and removes its hooks from each harness config. An unedited hook APM
finds but cannot prove it wrote stays and still runs: APM names it and gives the
step to remove it. Removing an approval while the gate is on has the same effect.
Hook files and the package's MCP entries are removed this way even when
`apm.lock.yaml` is missing: APM finds what it deployed from this machine's
deployment records. Edited files and entries stay, and `apm audit --ci`
reports them, with one exception: APM can remove or replace an edited entry
that still has an `_apm_source` key. Keep a copy of such an edit before you run
APM. For a [local bundle](../approve/#local-bundles), edited hook files, and
edited entries that run its scripts, move to APM's `disabled-hooks` folder
instead. Until the next `apm install` or `apm update` runs, `apm audit --ci`
reports the denied package's still-deployed hooks as drift.
`apm install --frozen` also removes them, but cannot update `apm.lock.yaml`,
so it exits `1` naming each retired file and the decision that retired it,
or the package whose recorded decision changed. Run `apm install` without
`--frozen` and commit `apm.lock.yaml`.
`apm install --dry-run` previews the retirement without removing anything.

## Examples

Block a package for everyone using the project:

```bash
apm deny owner/repo
```

Block multiple packages:

```bash
apm deny owner/first owner/second
```

Block a package only on the current machine:

```bash
apm deny --user owner/repo
```

## Related

- [`apm approve` -- Precedence](../approve/#precedence-deny-wins-first-match-wins)
  -- manage executable trust and inspect the deny-wins precedence model.
- [`apm policy`](../policy/) -- explain the effective trust decision for an
  installed package.
- [`apm install`](../install/) -- install dependencies while enforcing the
  executable gate.
