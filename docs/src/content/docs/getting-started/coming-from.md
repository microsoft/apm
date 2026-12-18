---
title: Coming from another tool
description: Inventory the skills, plugins and MCP servers you already have, then declare them in one manifest and lockfile without starting over.
---

Use this page if your team already has skills, plugins or MCP servers, copied by hand or
installed with another tool. You get the same setup on every machine without starting over.
You keep your harness, the agent tool that reads the files (GitHub
Copilot, Claude Code, Cursor and others). APM adds a manifest (`apm.yml`) and a lockfile
(`apm.lock.yaml`) underneath, so a teammate or CI gets the same files with
`apm install --frozen`.

| You use today | Run instead |
|---|---|
| `npx skills add owner/repo` | `apm install owner/repo` |
| `npx skills add https://github.com/o/r/tree/main/skills/x` | `apm install https://github.com/o/r/tree/main/skills/x` |
| Claude Code `/plugin marketplace add` and `/plugin install` | `apm marketplace add owner/repo`, then `apm install name@marketplace` |
| `gh skill install owner/repo skill --pin v1.2.0` | `apm install owner/repo/skills/skill#v1.2.0` |
| Skills copied into `.github/` or `.claude/` | `apm init --discover`, then `apm init --apply` |
| A hand-edited `.mcp.json` | `apm install --mcp NAME` |

Every command below assumes an `apm.yml` that names your harnesses. If you have none, start with
`apm init -y --target copilot,claude` (name the harnesses your team commits; add one only
you use later with `apm targets add <harness> --local`).

## Start with an inventory

See what APM finds in the project. Discovery only reads; it writes nothing:

```bash frame="terminal"
apm init --discover
```

```text frame="none"
[i] Discovery (project): /work/my-project
[i] supported: .claude/skills/review -- Existing local package; only a dependency will be added.
[i] unsupported: CLAUDE.md -- Native context stays in place and is not adopted as an APM package; it remains valid for its tool. Copies outside known target directories such as .claude/ are not inventoried.
[i] apm.yml dependencies.apm: path: ./.claude/skills/review
[i] Read-only preview. Use --apply to add these dependencies after confirmation.
```

`supported` folders can become dependencies; `unsupported` files stay where they are. Add
`--format json` or `--format yaml` to hand the same report to a script. Add `-g` to inventory
your home folder instead and declare packages in your user manifest (then install with
`apm install -g`).

Declare what discovery found, then install:

```bash frame="terminal"
apm init --apply
apm install
```

`--apply` asks before it edits `apm.yml` (pass `--yes` in a script or CI). It never installs;
`apm install` does that. Then check what changed:

```bash frame="terminal"
git status --short
```

```text frame="none"
 M apm.yml
?? .gitattributes
?? .gitignore
?? apm.lock.yaml
```

That is success: `apm.yml` declares the skill, `apm.lock.yaml` pins it, and the skill folder
itself shows no change. If `apm.yml` names more than one harness, the copies for the others
show up too. Commit the result. For what discovery adopts and skips, see
[From folders copied by hand](#from-folders-copied-by-hand).

## From npx skills

`apm install` finds skills where `npx skills add` finds them, so the same repository installs
with either:

```bash frame="terminal"
apm install vercel-labs/agent-skills#<tag-or-sha>
apm install vercel-labs/agent-skills --skill deploy-to-vercel
apm install arktypeio/arktype
```

The URLs `npx skills add` accepts for one folder work the same way: a GitHub
`.../tree/<ref>/<path>` page, a GitLab `.../-/tree/<ref>/<path>` page (any subgroup depth) and an
Azure Repos `..._git/<repo>?path=/<path>&version=GB<branch>` page (`GT<tag>` and
`GC<full SHA>` also work). APM installs that folder at that ref and writes it to `apm.yml` as
`git:` + `path:` + `ref:` (write that form, not the URL, when editing `apm.yml` by hand). When a branch name may contain `/`, APM lists the repository's
branches and tags once to find where the ref ends. The `github:` and `gitlab:` prefixes are
not supported; use `owner/repo` or the URL.

`--skill` installs one skill from a collection; repeat it for more, or pass `--skill '*'` to
return to all of them. APM writes the selection to `apm.yml`, so a bare `apm install` on
another machine installs the same subset. Without a `#` ref, APM tracks the default branch and
warns `1 dependency unpinned`. The lockfile still pins the resolved commit; to
track releases on `apm update`, add a semver range such as `#^1.0.0` (a tag like `#v1.0.0` stays put). Skill lookup on
[skills.sh](https://skills.sh) keeps working: find there, install with APM.

APM looks in this order and stops at the first step that finds a skill:

1. A `SKILL.md` at the repository root: the repository is one skill.
2. The repository's top-level folders; then `skills/` (and its `.curated`, `.experimental`
   and `.system` folders), agent folders such as `.claude/skills/` and `.agents/skills/`, and
   the folders a root `skills.sh.json` names, up to three levels deep; then the folders a
   `.claude-plugin/` manifest names.
3. Any other folder up to five levels deep, hidden ones included.

Without `--skill`, a repository with a root `SKILL.md` or `skills/<name>/` folders installs
exactly those, as earlier APM releases did; APM names the skills it found elsewhere and prints
the `--skill` command that adds one and keeps the rest. Other repositories install every skill
found. A repository with an `apm.yml` or an `.apm/` entry keeps APM's own layout. From agent folders APM installs only
skills, never their settings, hooks or agents. A skill marked `metadata.internal: true`
outside `skills/<name>/` installs only when you name it with `--skill`.

### Where APM differs from npx skills

| Case | npx skills | APM |
|---|---|---|
| A skill folder inside another skill, e.g. `pkg/outer/examples/inner/SKILL.md` | Installs both | Installs `outer` with `examples/inner/` inside it. Install the inner one on its own with `apm install owner/repo/pkg/outer/examples/inner` |
| A ref with `=` in its name, e.g. `#release=2` | Installs it | Installs it. A ref is a git name, written as given to `apm.yml` and `apm.lock.yaml`; console output masks the value of a secret-shaped `key=value` ref. A ref git cannot name (for example one with `?`, `:` or a leading `-`) is refused before any network call |
| A repository with `skills/<name>/` folders and skills elsewhere | Installs all of them | Installs the `skills/<name>/` folders and names the others; `--skill <path>` installs them |
| Two skills with the same name in one folder tree | Keeps the first | Installs neither and prints an `apm install <package> --skill ...` command that adds one and keeps the installed skills |
| Two skill folders whose `SKILL.md` files share a frontmatter `name` | Keeps the first | Installs both, each under its folder name, and warns once naming both folders |
| A root `SKILL.md`, or one in `skills/<name>/`, without a `description` | Skips it | Installs it, as APM always has. Skills found in other folders need both `name` and `description`; APM names each skipped `SKILL.md` and its missing field |
| A repository with an `.apm/` entry and no `apm.yml` | Walks into `.apm/skills/` | Keeps APM's layout (`skills/<name>/` and `.apm/skills/`) and isn't searched npx-style. To install a skill from another folder, name its path: `apm install owner/repo/<path-to-skill-folder>` |
| The folder a skill deploys to | Its frontmatter `name` | Its source folder name, which stays stable and keys the lockfile. A `SKILL.md` with `name: alpha` in `folder-a/` deploys to `.claude/skills/folder-a/`. `--skill` takes the folder name, path, or frontmatter name |
| What `--skill` accepts | The frontmatter `name` only | The frontmatter `name`, the skill's folder name or its path. Same skill, same bytes. Folder names and paths match exactly, with case |
| Case in a `--skill` name | Ignored (`--skill Code-Review` installs `code-review`) | Ignored for ASCII names, and `apm.yml` records the folder. A name with non-ASCII letters must match exactly. Two skills whose names differ only in case are refused, and so is a selector that is one skill's folder and another's name in a different case (`review` against `name: Review`); pick one by its path |
| How skills land in agent folders | Symlinks by default | Copies, with per-file hashes in `apm.lock.yaml` |
| A skill folder name longer than 64 characters | Deploys it under its full name | Caps the deployed name at 64 characters (the Agent Skills limit) and trims a trailing hyphen left by the cut. File contents are identical |

## From Claude Code plugin marketplaces

Register the same marketplace with APM, then install plugins by the same `name@marketplace`:

```bash frame="terminal"
apm marketplace add anthropics/claude-code --ref v2.1.328
apm install commit-commands@claude-code-plugins
```

```text frame="none"
[+] Marketplace 'claude-code-plugins' registered (12 plugins)
...
  [+] github.com/anthropics/claude-plugins-official/plugins/commit-commands #main @1a2c79d4
...
[!] APM did not list marketplace 'apm-p-<id>' for Claude Code: Claude Code does not trust <PROJECT> yet. Open the folder in Claude and accept the trust prompt, then run 'apm install' to list the project's marketplace for Claude Code.
1 native plugin(s) deployed to .agents/plugins/ and declared in .claude/settings.json (Claude Code) and .github/copilot/settings.json (GitHub Copilot). Start a new session, or run /reload-plugins in Claude, to load them.
...
  [!] [anthropics/claude-plugins-official/plugins/commit-commands] installed as a native plugin. Native plugins are reported not to load in git worktrees, in non-interactive claude -p runs (including claude-code-action) and in Copilot CLI 1.0.106.
[*] Installed 1 APM dependency in 2.3s.
```

APM uses the name the marketplace declares, so `name@marketplace` matches what you typed in
Claude Code. It records the plugin's git source in `apm.yml` and its commit in the lockfile,
copies the plugin whole to `.agents/plugins/commit-commands/`, and declares it in
`.claude/settings.json` and `.github/copilot/settings.json`, so Claude Code loads the
publisher's plugin as is. `--ref` pins the marketplace to a tag (`owner/repo#tag` works
too); without one, APM warns that the default branch can move. Details:
[Install plugins](../../consumer/install-plugins/) and
[Install from a marketplace](../../consumer/installing-from-marketplaces/).

## From gh skill

`gh skill` pins one skill to a tag or commit. APM pins the same way, with the skill's path
after the repository, and records it in a lockfile that covers every dependency:

```bash frame="terminal"
apm install github/awesome-copilot/skills/documentation-writer#<tag-or-sha>
```

Remove the copy `gh skill` installed before you install with APM; APM does not overwrite a
file it did not write.

## From folders copied by hand

If skills already live in your repository, for example `.claude/skills/review/SKILL.md`, adopt
them in place with the [inventory](#start-with-an-inventory) above.

The source stays where it is: APM does not copy, translate or run it, and reruns do not
duplicate the entry. `--apply` also pins the skill in place in `apm.lock.yaml`. Other harnesses get a copy, such as `.agents/skills/review/` for Copilot.
Where the folder already is the harness's own (`.claude/skills/` for Claude Code), APM keeps
your file in place and reports it as `(files unchanged)`. Loose rules, hooks and MCP config are listed in the
report but not adopted.

Discovery checks root files and known target directories (for example `.claude/`, including
their subdirectories); it does not search the rest of the project tree, so a file such as
`demo-repo/CLAUDE.md` is not listed. A root `CLAUDE.md`, `AGENTS.md` or `GEMINI.md` is reported
as `unsupported`: it is not adopted as an APM package, but it is not invalid for its tool and
stays in place untouched.

Keep your native instructions, declare and install supported packages next to them, and let
`apm compile` handle only APM content (`.apm/` primitives and installed dependencies). If a
project has only native files, `apm compile` reports `No APM content found to compile` and
exits `1` without modifying them.

Authoring APM copies of native files is optional. If you author them manually, you have two
sources of truth to keep in sync.

To share these skills with other repositories, move them into a package of their own:
[Create a package](../../producer/create-a-package/).

## From hand-edited MCP config

Declare each server in `apm.yml` and let APM write the config each harness reads:

```bash frame="terminal"
apm install --mcp io.github.github/github-mcp-server
apm install --mcp filesystem -- npx -y @modelcontextprotocol/server-filesystem /workspace
apm install --mcp linear --transport http --url https://mcp.linear.app/sse
```

The first form resolves a server from the MCP registry; in the other two you define it
yourself. Before you install, delete your hand-written entry with the same name: APM keeps a
differing entry it did not write and reports a conflict. Compare the generated config with your old one for custom `env` values.
See [Add MCP and LSP servers](../../consumer/install-mcp-servers/).

## From an older APM version

Read the [CHANGELOG](https://github.com/microsoft/apm/blob/main/CHANGELOG.md) entries between
your version (`apm --version`) and the new one, upgrade the CLI
([Install APM](../installation/#upgrade-apm)), run `apm install`, review `git status`, and
commit. Changes that need action:

- **0.37:** replace singular `target:` with `targets:`; the warning prints the exact value.
  Replace the `vscode` target with `copilot`. Copilot project MCP servers move from
  `.github/mcp.json` to root `.mcp.json`, shared with Claude Code; `apm install` moves the
  entries APM wrote, then review static `env:` values. With `default_host:` set, write GitHub
  packages as `github.com/owner/repo`.
- **0.36:** `apm install --frozen` also fails when a deployed file differs from its locked hash.
  Save local edits with `apm export-patch`, move the edited files aside, run `apm install`, and commit.
- **Shared skill folder:** skills for Copilot, Cursor, OpenCode, Codex, Gemini and Windsurf
  deploy to `.agents/skills/`. Your next `apm install` moves the files APM recorded and
  updates the lockfile; `--legacy-skill-paths` keeps the old per-harness folders.
- **From `awd-cli`:** uninstall it (`pip uninstall awd-cli`), install APM, and rename
  `awd.yml` to `apm.yml`. Then run `apm install` to regenerate the lockfile.


## Undo the move

APM writes alongside your existing files and does not move them. To back out, run
`apm uninstall <package>` for each package to remove the files APM wrote, then delete
`apm.yml` and `apm.lock.yaml`.
