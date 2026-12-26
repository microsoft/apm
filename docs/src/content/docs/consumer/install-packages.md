---
title: Add and remove packages
description: Add a package from a repo, tag, subfolder, single file or local bundle, see why it is installed, and remove it cleanly.
---

Use this page to bring a skill, agent or set of instructions from another
repository into your project, at a version the whole team shares. A
**package** is any git repository or folder APM can install, with or without
its own `apm.yml`.

## Add a package

```bash frame="terminal"
apm install microsoft/apm-sample-package#v1.0.0
```

APM adds the entry to `apm.yml`, downloads the package and its dependencies
into `apm_modules/`, and writes files where each harness (the agent tool that
reads them) looks: `.github/` for GitHub Copilot, `.claude/` for Claude Code.
It records the commit and file hashes in `apm.lock.yaml`. A failed or killed
install leaves `apm.yml` unchanged.

You can also edit the manifest and run a bare `apm install`:

```diff title="apm.yml"
 dependencies:
   apm:
     - microsoft/apm-sample-package#v1.0.0
+    - contoso/review-skills#v1.1.0
```

## Reference formats

`apm install` and `dependencies.apm` accept these forms:

| Form | Example | Use it for |
|---|---|---|
| Shorthand | `contoso/review-skills` | A GitHub repo at its default branch |
| Tag, branch or commit | `contoso/review-skills#v1.1.0`, `#main`, `#<40-char SHA>` | A fixed (tag, SHA) or moving (branch) version |
| Semver range | `contoso/review-skills#^1.1.0` | The highest matching release tag |
| Subfolder | `github/awesome-copilot/skills/review-and-refactor` | One skill or folder from a larger repo |
| Single file | `contoso/standards/prompts/review.prompt.md` | One primitive file |
| Other host | `gitlab.com/acme/standards#v2.0`, `dev.azure.com/org/project/repo` | GitLab, GitHub Enterprise, Azure DevOps |
| Git URL | `https://...git`, `git@host:org/repo.git` | An explicit transport |
| Web URL (CLI) | `https://github.com/o/r/tree/main/skills/x`, `https://gitlab.com/g/sub/r/-/tree/v1/x`, `https://dev.azure.com/org/proj/_git/repo?path=/x&version=GBmain` | The folder and ref a browser shows; saved as `git:` + `path:` + `ref:`. Not accepted as an `apm.yml` string |
| Local path | `./packages/shared-skills`, `./ai/agents/reviewer.agent.md` | A folder, or one `.agent.md`, `.instructions.md` or `.prompt.md` |
| Marketplace | `review-kit@contoso` (CLI) | A plugin listed in a [marketplace](../installing-from-marketplaces/) |

Shorthand resolves against `github.com` unless `apm.yml` sets `default_host:`.
For nested GitLab groups or aliases, use the
[object form](../../reference/manifest-schema/#412-object-form) (`git:`,
`path:`, `ref:`, `alias:`). Private hosts need
[credentials](../../getting-started/authentication/).

### Pin a semver range

A range (`^1.2.0`, `~1.4`, `>=2.0 <3`, `1.5.x`) resolves against the
repository's tags (`v1.2.3`, `review-skills-v1.2.3` or
`review-skills--v1.2.3`) and locks the highest match. Clones replay that tag;
[`apm update`](../update-and-refresh/) or an edit to the range moves it.

When two packages require the same dependency through ranges, APM keeps the
release the shallowest declaration selects if it satisfies every range.
Otherwise it takes the highest release that satisfies them all (`^1.2` beside
`~1.4.0` picks `v1.4.2`, not `v1.9.0`). A range found deeper that excludes a
release already selected makes APM select that package again, only ever lower
(a locked release that a new range excludes is selected fresh once, which can be
higher).
If no release satisfies every range (`^1.0.0` beside `^2.0.0`), `apm install`
fails and names each range with its chain. `apm install --frozen` keeps the
locked release and fails if a declared range misses it. Align the ranges, then
run `apm install`.

## Install one skill from a collection

When a repository ships many skills under `skills/<name>/`, take the ones you
need:

```bash frame="terminal"
apm install contoso/review-skills --skill security-review
```

APM saves the selection as a `skills:` list on the entry, so a bare
`apm install` deploys the same subset. A later `--skill` adds to the list;
`--skill '*'` resets it to every skill. To drop one, edit the `skills:` list
and run `apm install`. `apm install contoso/review-skills#v2` on that entry
changes only its `ref`; `skills:`, `targets:` and `alias:` stay.

## Keep a collection except some skills

To take every skill a package ships except a few, name the ones to leave out:

```yaml
dependencies:
  apm:
    - git: https://github.com/contoso/review-skills.git
      ref: v2
      skills:
        exclude: [lint]
```

Skills the package adds later deploy on the next `apm update`; the ones you
excluded stay out. An excluded name the package no longer ships fails the
install and names the available skills, so a rename upstream never goes
unnoticed. `exclude: []` excludes nothing, and excluding every skill installs
none of them on purpose.

`skills:` takes either a list of names or an `exclude` object, never both, and
`exclude` cannot be combined with `targets:` on the same dependency yet.
`--skill` refuses a dependency declared with `exclude`; change the mode in
`apm.yml` instead. A package that is one skill or a native plugin bundle cannot
be filtered, so `exclude` on one fails. Exclusion decides what APM deploys; it
is not a tool-use boundary, and the package stays downloaded in `apm_modules/`.

## Install local paths and bundles

A local folder or file installs like any other package. A single file is
copied alone, so use a folder when it needs companion files. Rerun
`apm install` after you edit the source.

A package installed from git may list paths inside its own repository. APM
fetches them at the commit that package resolved at, and refuses one it
cannot pin to a commit, one that leaves the repository, an absolute path, and
any path a registry package lists. The refusal names the path, the package
and a reason code, never a location on your machine, and fails the install
before anything is committed.

A **bundle** is a `.zip` (or legacy `.tar.gz`) or folder that `apm pack`
produced, with `plugin.json` at its root:

```bash frame="terminal"
apm install ./dist/review-skills-1.1.0.zip --target copilot
```

APM checks the files against the hashes `apm pack` recorded in the bundle,
deploys them and records them in `apm.lock.yaml`. Files are copied, except
agents for Codex, which are rendered to TOML in `.codex/agents/`. It does not edit an existing `apm.yml`;
in a project without one it creates the same minimal `apm.yml` that `apm install <pkg>` does, so
`apm audit --ci` can check the install. A reinstall
removes bundle MCP and LSP servers that are no longer shipped, are denied or are not
approved. Bundle MCP servers are recorded in the lockfile, so they pass `apm audit --ci`
and `apm install --frozen` and survive other installs and uninstalls; `apm install -g
<bundle>` records them in `$APM_HOME/apm.lock.yaml`. A `bundle:` entry counts only
when the lockfile also records its deployment, and org MCP policy still applies to
it. Org policy resolves as for a package install; when it cannot be resolved,
`policy.fetch_failure_default` decides. Approved bundle hooks are re-checked on
every install, update and prune, and retired once their approval is removed or
org policy denies them. `apm uninstall <bundle>` (or the bundle name, once the
bundle file is gone) removes the bundle's deployed hooks; its other files stay. With `-g`, bundle executable approvals are read from `~/.apm/apm.yml`, never the
current directory's `apm.yml`. To build one, see
[Build a plugin](../../producer/build-a-plugin/).

## Transport selection

APM picks one transport per dependency and does not silently switch:

| Dependency form | Transport |
|---|---|
| `ssh://...` or `user@host:...` | SSH |
| `https://...` or `http://...` | The scheme you wrote |
| Shorthand with `--ssh`, `APM_GIT_PROTOCOL=ssh` or `apm config set prefer-ssh true` | SSH |
| Any other shorthand | HTTPS |

An Azure DevOps Services shorthand (`dev.azure.com/<org>/<project>/_git/<repo>`)
selected for SSH connects to `git@ssh.dev.azure.com:v3/<org>/<project>/<repo>`.

The three SSH spellings behave the same. Under SSH, APM checks that the
repository exists over SSH (a private github.com repository installs with an
SSH key and no token). `--update` also checks access before it changes
anything: on a non-GitHub host that check runs over SSH; github.com has no
such check.
The persistent cache is filled over the same transport.

Same-host git `insteadOf` rewrites still apply; rewrites that add
credentials, downgrade to `http://` or change host are refused. Use
`--allow-protocol-fallback` for a migration window, no longer. `http://` sources
need `--allow-insecure`.

## Transitive dependencies and the lockfile

APM installs your dependencies' dependencies too. The lockfile records each
package's commit and a SHA-256 hash per file, so `apm install` on another
machine replays the same bytes, even for branches. APM installs one version
per package: if two dependencies pin different commits of one package, install
fails naming both paths. Align the refs in `apm.yml`; never edit the lockfile.

Ask why a package is on disk:

```bash frame="terminal"
apm deps why github/awesome-copilot/skills/review-and-refactor
```

```text frame="none"
[i] github/awesome-copilot@unknown  (transitive)

    microsoft/apm-sample-package   [declared in apm.yml]
    +-- github/awesome-copilot/skills/review-and-refactor
```

The sample pulls this skill without a tag, so APM shows no version
(`@unknown`); the lockfile still pins its commit. `apm deps list` lists installed
packages and `apm deps tree` shows the graph (`apm run --list` lists scripts).

MCP servers that come from a transitive package are held back until you
approve them: see [Approve hooks and MCP servers](../approve-executables/).

## What to commit

Commit `apm.yml`, `apm.lock.yaml` and every file APM deployed: harnesses and
cloud agents read them from the repository without running APM. APM adds its
download folder, `apm_modules/`, to `.gitignore`; never commit it. See
[What to commit](../../concepts/how-apm-works/#what-to-commit) for each file
class.

### Mark deployed files as generated

In a git repository, `apm install`, `apm update`, `apm uninstall` and
`apm prune` keep one block at the top of the repository-root
`.gitattributes` that marks every file `apm.lock.yaml` records as deployed.
APM adds the block when it creates the project's first `apm.lock.yaml`, or on
the first install after `apm init --discover --apply` wrote a lockfile holding
only its pins. A project that already has an installed lockfile gets no block
unless you opt in (see below),
so upgrading APM never leaves new files in `git status`.

```text frame="none"
# BEGIN apm generated files: /
/.claude/skills/review/SKILL.md linguist-generated
# END apm generated files: /
```

GitHub then collapses those files in pull request diffs. This is
presentation only: it is not a trust signal, and committed files do not
replace `apm install`.

- APM owns the block. Edits inside it are replaced. Every line outside the
  block is left as you wrote it. Deleting the block in a project with a
  lockfile turns the marking off until you opt in.
- The block sits at the top, so your own lines win. For example,
  `/.claude/rules/style.md -linguist-generated` below the block keeps that
  file in review.
- A path with a space or a non-ASCII character can't be written as an exact
  pattern, so APM skips it with a warning rather than widen the pattern.
- A lockfile entry that names a directory but none of its files (an older
  lockfile shape) is marked file by file, because git attributes on a
  directory do not reach the files inside it. Every regular file under that
  directory is marked as generated, including files you add there yourself.
  APM never follows a symlink or a Windows junction to find those files.
  An entry naming the project root or passing through any `.git` directory is
  skipped with a warning. `.gitattributes`, `apm.yml`, `apm.lock.yaml` and the
  config files APM merges entries into (such as `.cursor/hooks.json`) are
  never marked. If APM cannot list a claimed directory, it keeps that
  directory's existing lines and `apm audit` reports the marking as not fully
  evaluated.
- A project in a subdirectory writes to the repository-root file, with paths
  from the root (`/packages/app/.claude/...`). Each project in a monorepo
  keeps its own block, named after its path; a new project's block is added at
  the top and the other blocks do not move. `apm install -g` and
  `apm install --frozen` (the default in CI) never write it and never fail on
  it, so a CI checkout stays clean; commit the block from a normal install.
- When a project's last deployed file goes, its block goes too. A
  `.gitattributes` that then holds nothing (it held only APM's block, or was
  empty before the first install) is deleted. A file with any other content,
  even one blank line or one comment, is never deleted.
- The first install that creates a block prints how to opt out.
- `apm audit` reports a stale block, or a missing one after opting in, as one
  `generated-marking` warning; it never changes the exit code.
- If a block marker is damaged or the file has merge conflict markers, a
  normal install stops and changes nothing. Resolve `apm.lock.yaml`, keep
  either block and run `apm install` to regenerate it.

To opt an existing project in, commit this line anywhere outside the block;
the next install adds the block:

```text frame="none"
# apm: generated-marking on
```

To opt out, commit this line instead:

```text frame="none"
# apm: generated-marking off
```

APM then never writes `.gitattributes`; an existing block stays as it is. Use
one of the two lines, once.

## Remove a package

```bash frame="terminal"
apm uninstall contoso/review-skills
```

This removes the `apm.yml` entry, its lockfile row and its deployed files.
`review-kit@contoso` works for marketplace entries. After deleting an entry by
hand, run `apm prune` (preview with `--dry-run`) to remove orphaned packages.

## Verify

```bash frame="terminal"
apm audit
```

```text frame="none"
[+] Replayed 2 package(s)
[+] No drift detected
...
```

`apm audit` rebuilds what the lockfile describes and compares it with disk.

## When things go wrong

- **`No harness detected`.** See
  [Choose your harnesses](../choose-harnesses/).
- **401, 403 or "not accessible" on a private repo.** See
  [Use private sources](../../getting-started/authentication/).
- **Critical hidden-Unicode finding.** Install stops and names the file. Fix
  it upstream; `--force` overrides.
- **Policy violation.** Your organization's policy blocked the dependency
  before any file was written. Run `apm policy status`; see
  [Set an org policy](../../enterprise/apm-policy/).
- **One package in a multi-package install fails.** If a download fails, or a local
  path is not a package, APM integrates nothing from that run. Fix the failing entry
  and rerun.
- **A local file is in the way.** APM does not overwrite files it did not
  write. Move it and rerun.
- **`--frozen` fails with `Content hash mismatch`.** See
  [Common errors](../../troubleshooting/common-errors/#content-hash-mismatch-for-pkg-expected-a-got-b).
- **Lockfile written by a newer APM.** APM warns and continues when it reads
  the lockfile format. It refuses an unsupported lockfile format; upgrade APM.
  See [Install failures](../../troubleshooting/install-failures/#lockfile-written-by-a-newer-apm).

:::tip[Other options]
`--dev` adds to `devDependencies` (left out of `apm pack`). `--dry-run`
previews. `-g` installs for your user account, not the project
([Choose your harnesses](../choose-harnesses/#install-for-your-user-account)).
Every flag: [`apm install`](../../reference/cli/install/).
:::
