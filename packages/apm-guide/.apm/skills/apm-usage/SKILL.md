---
name: apm-usage
description: >
  Activate when the user asks about APM (Agent Package Manager): installing,
  configuring, authoring, or troubleshooting AI-agent packages, dependencies,
  compilation, MCP servers, policy, or any `apm` CLI command.
---

# APM Usage

APM (Agent Package Manager) is the open-source package manager for AI coding
agents. It lets teams install, share, and govern reusable instructions, prompts,
agents, skills, and MCP server configurations across projects.

## When to activate

- User mentions `apm` or "Agent Package Manager"
- Questions about installing or managing AI-agent packages
- Setting up instructions, prompts, agents, skills, or chatmodes
- Configuring MCP or LSP servers through apm.yml
- Authentication for private repos (GitHub, ADO, GHES, Artifactory)
- Policy enforcement or `apm audit`
- Package authoring or publishing
- Compiling agent context (`apm compile`)
- Troubleshooting apm errors

## Key rules

- **Commit these files:** apm.yml, apm.lock.yaml, .gitignore (plus .apm/ if you author primitives) and every file APM deploys (.github/, .claude/, .agents/, .mcp.json, AGENTS.md, plugins and settings). Harnesses and cloud agents read them without running APM, like `go generate` output. Gitignoring deployed skills, agents, instructions or prompts loses drift coverage in review and needs `apm install --frozen` in CI and every cloud agent (for Copilot, in `.github/workflows/copilot-setup-steps.yml`)
- **Never commit:** apm_modules/ (add to .gitignore)
- **Generated marking:** in a git repo, install/update/uninstall/prune keep an APM-owned block at the top of the root .gitattributes marking each deployed file `linguist-generated` (user lines below it win; `--frozen`/CI installs never write it); APM adds the block only when it creates the project's first lockfile, so an existing project opts in with the committed line `# apm: generated-marking on`; deleting the block in a locked project opts out until the opt-in line is committed; opt out with `# apm: generated-marking off`; `apm audit` warns (`generated-marking`, exit code unchanged) on a stale block or a missing one after opting in
- **Team sync:** after `git clone`, run `apm install` to restore dependencies
- **Update deps:** `apm update` refreshes to latest refs (`apm install --update` is deprecated)
- **Pin versions:** use tags (`#v1.0.0`) in production, branches for development
- **Prefer ASCII:** keep CLI output and scripts to printable ASCII for portability; package content itself may be UTF-8

## Reference

For detailed guidance, see the following resources:

- [Installation](./installation.md) -- install and update APM
- [Workflow](./workflow.md) -- core workflow, apm.yml format, what to commit
- [Commands](./commands.md) -- full CLI command reference
- [Dependencies](./dependencies.md) -- all dependency formats, including MCP and LSP servers, and version pinning
- [Authentication](./authentication.md) -- token setup for private repos
- [Governance](./governance.md) -- policy engine and audit checks
- [Package Authoring](./package-authoring.md) -- creating APM packages
- [Troubleshooting](./troubleshooting.md) -- common errors and fixes

### Retain local package edits

Run `apm export-patch --keep` to register eligible source edits in the consumer's root manifest. Keep the generated patch alongside `apm.yml`. A failed hunk stops installation before deployment. Review any requested executable approval with `apm approve --retained-patch <package>` before retrying.

Compatible `apm update` runs keep the patch registered. A supported text patch can set `allow_unused: true` in its root registration to accept verified upstream content on an ordinary preimage mismatch after validating the entire patch. All partial changes are discarded. For clean project instruction, skill, agent, prompt, and command deployments, remove the patch registration and run `apm install` to restore upstream content. The artifact remains on disk.
