---
title: apm profile
description: Add your own skills to one checkout without changing the team's files (pilot)
sidebar:
  order: 6
---

Save a private set of skill packages, preview it, apply it to one checkout and
reset it. Your team's `apm.yml`, `apm.lock.yaml` and ignore rules never change.

:::caution[Pilot]
Personal profiles are a pilot for one checkout and skills only. MCP servers,
hooks, settings and other primitives are never applied. Command names and
file formats may change.
:::

## Synopsis

```bash
apm profile save NAME SOURCE...
apm profile apply NAME [--dry-run] [-v]
apm profile reset [NAME]
apm profile delete NAME
```

## Example

```bash
# Once, anywhere: save a selection. No project changes.
apm profile save review ~/skills/my-review acme/review-skills#v1.2.0

# In one checkout, after `apm install`:
apm profile apply review --dry-run   # preview, writes nothing
apm profile apply review             # writes only ignored skill folders
apm list                             # copies show "personal:review"

# Later, even offline or after `apm profile delete review`:
apm profile reset review
```

## apm profile save

`apm profile save NAME SOURCE...` saves (or replaces) the selection `NAME`
under `~/.apm/profiles/NAME.yml` (`APM_HOME` moves it). A `SOURCE` is a local
package path (saved as an absolute path) or a Git package with a pinned
`#tag` or `#commit`. Saving touches no project.

## apm profile apply

`apm profile apply NAME` copies the skills of every package in the selection,
and of their dependencies, into the skill folders of the targets this
checkout's team install deploys to (for example `.claude/skills/<skill>/`).

Before it writes anything it checks the whole selection and refuses it,
naming every problem, when:

- this checkout has no current team install (run `apm install` first);
- a Git package, direct or transitive, is not pinned to a `#ref`;
- the project's policy denies any package in the selection's dependency tree;
- two packages provide the same skill name, or one repository is asked for
  at two refs, in any order;
- a skill has the name of a skill the team deploys;
- a destination is not ignored by Git, holds files Git tracks, crosses a
  link, or already exists and is not this profile's unchanged copy;
- a source skill contains a link, ships `.gitignore`, `.gitattributes`,
  `.gitmodules` or a nested `.git` (any letter case), cannot be read in
  full, or fails the hidden-character content scan;
- the personal record of this checkout cannot be read or sits behind a link.

Skills only: a skill's top-level `bin/` and a `.git` at the skill root are
never deployed, and each is named in the output.

A package you name is applied whole: every skill it installs by default goes
to every skill target of this checkout. Its own `apm.yml` dependencies keep
their `skills:` and `targets:` selections, exactly as `apm install` honours
them for the team: in this example the personal package deploys only
`review` from `shared-skills`, and only to Claude.

```yaml
# apm.yml of a personal package
dependencies:
  apm:
    - git: acme/shared-skills
      ref: v1.2.0
      skills: [review]
      targets: [claude]
```

A `skills:` entry that matches no skill of its package refuses the apply, and
so does a selection that picks two skills that deploy under one name.

Profiles carry skills only. A package in the selection that ships an agent,
prompt, instruction, hook or any other primitive, or declares an MCP server,
refuses the apply before anything is written.
Credentials in a source URL are never stored or shown: `save` strips them,
and `apm list` hides any a record from an earlier build still holds. Use
`apm auth` for private hosts.

A project policy in `warn` mode reports its findings the way `apm install`
does and the apply continues; in `block` mode the apply is refused.

APM never writes ignore rules. Ignore the destinations yourself, for example
in `.git/info/exclude` or your global excludes file:

```gitignore
.claude/skills/my-*/
```

Remote packages are fetched to a temporary folder, never to `apm_modules/`.
An apply that is interrupted is finished by the next `apply` and fully undone
by `reset`.

| Option | Description |
|--------|-------------|
| `--dry-run` | List the folders an apply would write; write nothing. |
| `-v`, `--verbose` | Show detailed output. |

## apm profile reset

`apm profile reset [NAME]` removes the copies this checkout received from
`NAME` (all profiles without `NAME`). It reads only this checkout's record,
so it works offline and after the saved selection is deleted. It removes a
file only if its bytes are unchanged and no team install or other profile
claims it. It prints each file it removes; edited files, and files you added,
are kept and named. Running it again changes nothing.

## apm profile delete

`apm profile delete NAME` deletes the saved selection. Copies already applied
stay until `apm profile reset NAME`.

## Where state lives

| What | Where | Read by |
|------|-------|---------|
| Saved selection | `~/.apm/profiles/NAME.yml` | `apm profile apply` |
| What a checkout received | `<git-dir>/apm/personal-skills.json`, inside the checkout's own Git directory (`.git/worktrees/<name>/` for a linked worktree) | `apm profile reset`, `apm list` |

Each checkout has its own record, so applying or resetting in one worktree
never touches another. A record copied to another checkout is ignored.
`apm install`, `apm pack` and CI never read either file: an ordinary
`apm install` leaves personal copies in place without fetching or refreshing
them, and a bundle never contains a personal skill or its metadata. The
verdict and output of `apm audit` (with or without `--ci`) never depend on
personal state: it reads this checkout's record only to leave out exactly the
personal copies the team lock does not record, and still scans every other
file, hand-authored ones included. Personal copies are content-scanned when
they are applied. The one exception: if the record or the checkout's Git
folder cannot be read, audit excludes nothing and scans the personal copies
like any other file (an unreadable Git folder also prints one warning).

## Related

- [`apm list`](../list/) shows each personal copy with `personal:NAME`.
- [`apm install`](../install/) is the team install `apply` requires.
- See also: [Use your own skills alongside the team's](../../../consumer/personal-setup/), the walkthrough.
