# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.0.2] - 2026-12-26

1.0.2 is a fixes-only update to 1.0.1. If an install that failed or was interrupted printed a retry command containing a credential, see Security below.

Thanks to @zhaozhan110527-commits, @inverteum, @YuvrajVerma09arch, @DarkRiddle1212, @bodapatisaikrishna, @titas-mahato, @amkkoussay, @tatsat3mutee, @badrisatyam1-ctrl, @AndresDvst, @fatihuzuntas, @sergio-sisternes-epam, @akysil, @kamalmosadegh, @nadav-y, @Shizoqua, @saaga112, @ADAMAMZAR, @hoodies-gent, @ahmadmustafa02, @kishorekaarthik, @aksbhaskar, @Lambert-Jin, @samuelkahessay, @mwill0, @Hung1510, @cemyildizcy, @Vidit-lab, @Adityaada0 and @cyber-nexus-75 for contributions to this release. Thanks also to @avesh-pathak, @Spacexcx, @leduc2404, @merterbak, @v0ropaev, @anish1314313, @Abhishek-M-2004 and @simon-vasconcelos-lee for tests, CI and docs work.

### Highlights

- A local bundle install that fails now puts everything back, and repeat installs of unchanged bundles rewrite nothing.
- Installs work when your home or tool folders link to dotfiles, and `--ssh` stays on SSH end to end.

### Fixed

- Local bundles and approvals: a failed install restores skills, hooks, MCP config, receipts and the lockfile; unchanged repeat installs rewrite nothing and keep file modes; `--frozen` and `apm audit --ci` refuse a denied bundle alike and name a repacked lockfile; `--dry-run` writes nothing (by @amkkoussay); project installs into `APM_HOME` are refused before writing (by @badrisatyam1-ctrl); a packed Claude bundle without hooks installs at user scope (by @zhaozhan110527-commits); an MCP-only or hook-only dependency installs beside an excluded plugin; approved executables deploy; `apm approve` and `apm uninstall` print steps that work, including a missing lockfile and unmatched `_local/` keys (by @sergio-sisternes-epam, @ADAMAMZAR, @ahmadmustafa02, @mwill0, @aksbhaskar, @akysil). (#7164, #7294, #7389, #7393, #7529, #7566, #7570, #7573, #7595, #7608, #7619, #7631, #7666, #7721, #7769, #7782, #7823, #7850, #7872, #7913, #7951)
- Hooks, skills and linked folders: `apm install -g` works when `HOME`, `~/.claude`, `~/.agents` or `~/.copilot` link elsewhere, and hooks run from paths with spaces (re-run `apm install -g`) (by @bodapatisaikrishna); a refused install leaves edited Kiro and Copilot hook files and the lockfile untouched (by @ADAMAMZAR); edited or moved hooks, damaged records and odd `apm-hooks.json` files are named instead of crashing or duplicating (by @inverteum, @kamalmosadegh, @samuelkahessay, @tatsat3mutee, @Vidit-lab); `apm uninstall` and `apm prune` stop before losing another package's hooks (by @akysil) and refuse a Windows junction; your own skill files stay; submodule and `--separate-git-dir` checkouts no longer warn about a moved worktree (by @AndresDvst); Windows keeps edited hook copies (by @aksbhaskar); `--legacy-skill-paths` and personal-target notices are clearer (by @Shizoqua); skill selection and casing checks are quieter and stricter (by @kamalmosadegh, @Adityaada0). (#7195, #7488, #7581, #7629, #7722, #7723, #7736, #7753, #7755, #7770, #7774, #7792, #7794, #7820, #7825, #7867, #7885, #7910, #7918, #7920, #7922, #7938, #7947, #7976, #7977)
- Registries, auth and policy: registry dependencies with `path:` install only that path, so run `apm update` once to remove extra files an earlier install added; a default registry supplies the declared version, and `apm install <id>#<version>` keeps a declared `id:` (by @nadav-y); `apm audit --ci` and `apm install --frozen` refuse when `apm.yml` names a registry id that `apm.lock.yaml` records as a different package, so run `apm install`; strict `--ssh` gives only SSH advice and the cache and GitLab, generic Git and Azure DevOps Server shorthands stay on SSH (by @Hung1510); `insteadOf` mirrors and `GIT_CONFIG_COUNT` rewrites are honoured (by @bodapatisaikrishna); a failed policy source names the setting that chose it (by @fatihuzuntas). In `apm-policy.yml`, a `deny` on a repository such as `acme/team` also covers packages taken from a path inside that repository, while an `allow` matches the exact path only; to cover a registry id such as `acme/team/skills`, list `acme/team/**` as well. (#7479, #7546, #7613, #7622, #7671, #7727, #7729, #7834, #7916)
- Plugins, targets, compile and pack: `--target` writes MCP config only for listed targets; `apm update -g` no longer writes a parked plugin's MCP server; a Claude-only project names Copilot's settings file as turned off; `apm deps list` shows recorded targets; `apm install -g` restores missing Codex plugins from pinned content, so a first `--frozen` install for Codex 0.163.0 succeeds (by @Lambert-Jin); `apm audit --ci` reports no false Antigravity or parenthesised-link drift; `apm pack` refuses dependencies missing from the lockfile; `apm compile` handles parenthesised links and bad frontmatter, skips folders it cannot read with one line each, leaves `CLAUDE.local.md` alone and `--watch` survives editor saves and a moved `apm.yml` (by @akysil, @kamalmosadegh, @saaga112, @kishorekaarthik, @titas-mahato); the `apm-cli` page on PyPI shows APM's real summary and project links (by @cyber-nexus-75). (#7301, #7425, #7447, #7466, #7547, #7558, #7611, #7706, #7707, #7713, #7763, #7797, #7826, #7928, #7963, #8006)
- Messages and printed commands: printed commands stay on one line in narrow terminals (by @hoodies-gent), quote paths for the running shell, keep `--root` (by @tatsat3mutee) and never expand `$NAME` or `%NAME%` on Windows (by @cemyildizcy); refusals and remedies go to stderr with the right `[!]` prefix (by @DarkRiddle1212, @titas-mahato); `apm install` names pipes, sockets and devices it cannot use (by @tatsat3mutee); `apm deps clean` names and refuses a linked `apm_modules` on every platform (by @sergio-sisternes-epam). (#7409, #7494, #7536, #7773, #7779, #7871, #7883, #7887, #7984, #7985)
- `apm uninstall <path>` refuses, naming the bundle that replaced it from another path, instead of removing its hooks. Narrow cases remain where it still removes them (a replacing install that failed to record its source, or a relinked `.apm-local`); tracked in #8032 and #8050. (#7277)

### Security

- The retry an interrupted install prints, and its `~/.apm/install-snapshots/` record, now hide credentials in package arguments (a few spellings remain, #8046). A completed `apm install` retires records; rotate exposed credentials. Secrets in package paths stay in `apm.yml` and `apm.lock.yaml` once installed: rotate them. (#7901, #8024)
- A private raw policy URL refused for lack of credentials now names the remedy instead of a bare HTTP status (by @YuvrajVerma09arch). (#7402)

## [1.0.1] - 2026-12-23

1.0.1 is a fixes-only update to 1.0. `apm audit --ci`, and `apm install --frozen` even when nothing changed, can now fail when `apm.lock.yaml` lacks a dependency's deployed file or skill folder: run `apm install --no-frozen`, keeping `-g`/`--root`.

Thanks to @Shizoqua, @bodapatisaikrishna, @badrisatyam1-ctrl, @Shashankcodelover, @treflebonbon, @azevedo-luis, @takeaship, @7471ashish, @kamalmosadegh, @ayushdwivedi-stack, @sortakool, @MohammedAlkindi, @nadav-y, @yogeek, @jieyuexing, @stemlaur, @JUVOJustin and @ayushkumarbiswal for contributions to this release.

### Fixed

- `apm uninstall` and `apm prune` clean up in one run, stop before unsafe removals, keeping `apm.lock.yaml` consistent; interrupted bundle installs and prunes recover on rerun; `--frozen` matches the last install or update, including fresh clones using `managed_section` compilation (by @badrisatyam1-ctrl, thanks @JUVOJustin); on macOS and Linux, an out-of-HOME user root or one symlinked HOME, `~/.apm` or harness folder works. (#6655, #6900, #7120, #7136, #7145, #7150, #7151, #7223, #7235, #7242, #7248, #7250, #7259, #7262, #7263, #7274, #7276, #7279, #7281, #7282, #7283, #7284, #7285, #7289, #7296, #7299, #7303, #7321, #7326, #7334, #7342, #7388, #7396, #7410, #7449, #7473, #7480, #7489, #7507, #7512, #7514, #7527, #7532, #7533, #7545, #7564, #7572, #7594)
- Messages and `apm audit --ci` remedies are clearer and more accurate, including reload hints (by @badrisatyam1-ctrl, @bodapatisaikrishna), `-g` commands suggesting `-g` fixes at user scope, block-policy dry runs reporting refusal, `apm compile --dry-run` exit codes, and install no longer calling unwritten MCP servers up to date; docs are corrected. (#7073, #7115, #7140, #7149, #7181, #7183, #7185, #7199, #7204, #7212, #7224, #7230, #7234, #7247, #7297, #7323, #7328, #7353, #7354, #7365, #7368, #7394, #7400, #7401, #7408, #7421, #7426, #7433, #7436, #7449, #7453, #7471, #7525, #7585, #7600, #7614)
- Installs skip repeated work under umask 0002 and wait less on unresponsive policy hosts, `apm audit --ci --policy <file>` fetches no remote policy, custom ports, `--ssh` and Azure DevOps hosts (also over SSH, by @Shashankcodelover) work correctly, and repeated `--target` flags combine, and a symlinked personal harness folder is skipped with a warning instead of failing the team install (both by @kamalmosadegh; thanks @jieyuexing). (#7128, #7155, #7196, #7216, #7231, #7236, #7253, #7264, #7269, #7271, #7288, #7302, #7304, #7307, #7351, #7363, #7374, #7383, #7405, #7411, #7430, #7454, #7469, #7486, #7517, #7633, #7663)
- A relative `extends:` resolves next to its policy file, unmanaged-files findings name the right action and parent policy (by @bodapatisaikrishna, @badrisatyam1-ctrl), `dependencies.deny` matches local bundles by name and path at both scopes, and `apm policy status` lists enforced compilation rules (by @bodapatisaikrishna). (#7179, #7198, #7200, #7202, #7254, #7341, #7346, #7463, #7475)
- `apm compile` and `apm install` handle context links correctly, including `#fragment`/`?query` links, very long ones and dangling user context files (compile: by @Shashankcodelover; install: thanks @bodapatisaikrishna); `apm install <pkg>#<version>` keeps an existing `id:` entry's alias, skills and targets (thanks @nadav-y); `--skill <name>` installs keep a declared entry's alias and targets; `apm compile` now avoids writing `AGENTS.md` or `CLAUDE.md` into git-ignored folders without tracked files (thanks @stemlaur). (#7158, #7172, #7211, #7213, #7220, #7228, #7249, #7322, #7327, #7446, #7478, #7644, #7652, #7664)
- Local bundles create missing target folders, keep MCP server target limits, refuse name clashes and accept `COPILOT_HOME` or `CODEX_HOME` outside home; Kiro and Gemini hooks fire correctly and Cursor `Edit|MultiEdit|Write` hooks install (by @Shizoqua); bundles handle MCP `${VAR}` correctly; user installs under different `APM_HOME`s no longer remove each other's hooks. (#7135, #7229, #7237, #7251, #7267, #7268, #7270, #7275, #7295, #7305, #7314, #7318, #7319, #7332, #7333, #7335, #7340, #7345, #7348, #7356, #7364, #7497, #7578, #7623)
- `apm audit --ci` flags legacy `<VAR>` placeholders, agrees with install through a separate `CLAUDE_CONFIG_DIR` and, on macOS and Linux, through dotfiles-linked folders or a linked `apm_modules`, no longer reports `--trust-bin` files as orphaned (thanks @treflebonbon) or an Agent Plugin's selected skills as missing (thanks @yogeek), and no longer hangs on named pipes; a package depending on its own subfolder no longer fails later installs or audits with a hash mismatch. (#7176, #7226, #7286, #7298, #7330, #7349, #7381, #7384, #7481, #7490, #7506, #7511, #7523, #7528, #7544, #7552, #7678)

### Security

- An enterprise `warn` no longer masks an org `deny` for the same folder; the executables gate covers hooks in skill frontmatter and, when turned on, checks packages already deployed; uninstalling, or the next install after a withdrawn approval, clears more hooks for some tools, naming unedited ones it finds but cannot prove it wrote; a deny holds under every package name and for installed bundles; `apm compile` refuses policy-blocked targets. (#7104, #7197, #7438, #7439, #7441, #7468, #7520, #7615, #7616)
- Subdirectory installs refuse colliding archive entries; a local bundle declared in `apm.yml` now gets admission checks, as `apm install <path>` does; `apm audit --ci` applies `require_hashes` to local bundles, no longer claims unread MCP configs match, and lists unrun checks in its JSON. (#7180, #7358, #7604, #7607, #7618)
- With the experimental `registries` feature and a default registry (no `default_host:`), `apm install <owner>/<repo>#<range> --skill <name>` resolves from that registry, or the registry its existing `id:` entry names, instead of Git (by @nadav-y); existing `git:` entries are kept, so delete any meant for the registry and rerun the `--skill` install. (#7630, #7632, #7645)

## [1.0.0] - 2026-12-18

### Highlights

- **1.0.0:** OpenAPM 1.0.0 is published with a compatibility guarantee (#7061); `--target agents` and `<VAR>` MCP placeholders are removed (see Breaking changes).
- **Team and personal harnesses:** `targets:` declares the team; `apm targets add|remove` and `--target` give each developer personal harnesses that never enter the lock (#6608, #6616).
- **Safer installs:** interrupted installs finish with one named command, and repeat installs replay verified records (#6649, #6578).
- **Policy everywhere:** machine admin policy, `apm policy status` layers, and `apm audit --ci` judging the same team as install (#6724, #6734, #7021).

### Breaking changes

- **BREAKING:** `--target agents` and `apm config set target agents` are removed; use `copilot` (`.github/`) or `agent-skills` (`.agents/skills/`). (#6633)
- **BREAKING:** `<VAR>` placeholders in `apm.yml` MCP config are removed: `apm install` refuses them before any write and names the `${VAR}` fix. A dependency's `<VAR>` server is held back with one warning. (closes #6297, #6660)
- **BREAKING:** APM no longer writes Windsurf hooks, which Windsurf never read; the next `apm install` removes APM's entries from `.windsurf/hooks.json` and keeps yours. (#6698)
- **BREAKING:** `apm audit --policy <source> --no-policy` now fails as a usage error (exit 2), as `apm install` does; pass only one of the two flags. (#6724)

### Upgrade notes

- `apm init --yes`, or without a terminal, records no `targets:` from the harness folders it finds; declare them under `targets:` in `apm.yml`. (#6663)
- A `*.visualstudio.com` package path naming another organization, or not exactly one project before `_git`, is now refused; write `<host>/<project>/_git/<repo>` (#7005)
- `apm audit --ci --policy` can now fail where it passed before: without `targets:`, it judges the team inferred from git, as `apm install` does; declare `targets:` or adjust the policy's `compilation.target` rule. (#7021)
- `apm compile --watch` only watches the team's targets; use `apm compile --target <harness>` for a personal harness. (#7042)
- A repository or `--policy` source's `unmanaged_files.exclude` no longer suppresses a parent policy's unmanaged-files check: move any exclusion a child policy needs into the parent policy. (#7088)

### Added

- `apm list NAME` and `apm list FOLDER` compare in-place Claude Code and Copilot CLI plugin roots with the lock: `matches`, `modified` or `unverifiable`. (#6342)
- `apm audit --ci` also warns, without failing, when a shared user-wide MCP entry your project found already installed and relied on is removed. (#6408, #6433)
- Each stable release gets a performance budget check: fresh and no-op `apm install` benched against the previous release, numbers attached to the release. (#6468)
- `apm targets add` and `apm targets remove` edit the team's harnesses in apm.yml; in a git checkout a `--target` outside them deploys a personal harness that never enters apm.lock.yaml, also under CI and `--frozen` (#6608, #6602)
- `targets: []` in `apm.yml` declares a team that commits no harness files: `apm install` locks dependencies and deploys nothing for the team. (#6613)
- In a git checkout without `targets:`, `apm install` infers the team from `apm.lock.yaml` and git-tracked harness folders; other harnesses stay personal (#6616)
- Org policy `mcp.require_pinned_version` can require an exact version on every registry MCP server in the root `apm.yml`. (#6627)
- `apm-policy.yml` can pin its OpenAPM policy contract in `$schema` and require that minor with `schema_required`; unknown nested keys now warn. (closes #6626, #6636)
- `apm update` and `--dry-run` now list the skills, agents, instructions, prompts, hooks and MCP servers each updated dependency adds, removes or changes. (closes #6331, #6653)
- `apm install` reads an `apm.yml` whose `$schema` names a newer OpenAPM 1.x version, noting it once; an unknown major fails before any write. (#6656)
- `apm init --discover --apply` also pins each accepted skill in place in `apm.lock.yaml`, and `apm install <package>` integrates a pinned local the lock has not claimed. (#6658)
- `apm config set policy-source <file|https-url>` selects the org policy that `apm install`, `update` and `uninstall` with `-g` enforce. (#3703, #6659)
- `apm install -g`, `update -g` and `uninstall -g` keep the previous user-scope `apm.yml` and lockfile in `~/.apm/previous/` for a rollback. (#6717)
- An administrator can place a machine policy file (for example `/etc/apm/policy.yml`) that applies at user and project scope; `required: true` refuses every bypass. (#6724)
- The admin policy file sits beneath every policy, which only tightens it; `apm policy status` lists each layer (#6734)
- The published policy schema revision `policy-v0.1.92` documents `$schema` and `schema_required` for `apm-policy.yml`. (#6741)
- `apm-policy.yml` `$schema` is read through the shared OpenAPM schema-id grammar; every `policy-v0.1.x` revision, such as `policy-v0.1.92`, reads as 0.1. (#6742)
- `apm compile` writes the team's instructions for a personal Claude Code into an APM section of `CLAUDE.local.md`, kept out of git; `apm targets remove claude --local` removes only that section. (closes #6672, #6761)
- `apm audit --ci` JSON reports now have a published JSON Schema, `audit-ci-output-v1.schema.json`, that CI consumers can validate against. (#6767)
- Policies can pin `$schema` to the OpenAPM `policy-1.0.0-rc.2` release-candidate schema; APM enforces it exactly as an unpinned policy. (#6769)
- `apm install` prints one `[i]` line for each local package the lockfile records by an absolute path, with a label in CI. (refs #2818, #6781)
- `apm install` warns before a pull can overwrite an edited personal harness file, and names once a personal copy a pull replaced (#6840)
- `apm audit --ci` fails when the APM-owned `AGENTS.md` content is out of date with its sources, and `apm compile --check` reports the same verdict without writing; a hand-written `AGENTS.md` is never judged (#7001)
- OpenAPM 1.0.0 is published at `/spec/v1.0.0` with a compatibility guarantee; the CONFORMANCE statement still attests v0.1, and its 1.0.0 retarget follows in 1.0.1. (#7061)

### Changed

- The OpenAPM editor's draft 0.1.93 restates `req-mf-016` for sibling local paths anchored on the declaring package; v0.1 is unchanged. (refs #2818, #4660)
- `apm install` now runs `pre-install` after the manifest and root catalog checks, still before any package fetch, so an install those checks refuse runs no script. (#6541)
- Docs: the manifest schema lists `pi`, the targets matrix allows enabled experimental targets in `apm.yml`, and What to commit names `.gitattributes`. (#6548)
- A refused deploy through a symlinked directory now names where the link points, as `<link> -> <target>`. (#6561)
- `apm install` deploys to every harness found at the project root and names their markers, instead of stopping with `Multiple harnesses detected`. (#6607)
- `apm list` shows a personal harness's copy as STATUS `personal`, never `locked`; `-f json` adds a `personal` field and count (`schema_version` stays 1). (#6608)
- Context files (`*.context.md`, `*.memory.md`) are supported reference files linked from instructions; `apm install` and `apm compile` no longer warn about them. (#6652)
- The OpenAPM editor's draft records errata 0.1.91: a shared skill file goes to the first-declared direct dependency, then lockfile order, per req-pr-003. (#6667)
- Gemini `Stop` hooks (and the `AgentStop` and `agentStop` aliases) now fire after every agent turn (`AfterAgent`), not once at session end; the next `apm install` applies this, nothing to run (#6688)
- Copilot, Codex, Kiro and Antigravity hooks under an event the harness does not document are skipped with one warning instead of written; this applies on the next install (#6698)
- `apm update --format json` outside a project now names a runnable preview: `apm update --dry-run --format json` inside a project, or `--global` (#6727)
- Credential values APM resolves are now masked in diagnostics whatever their format, including the encoded forms APM sends (#6770)
- An `apm install` that refuses an unsafe `path:` declared by a remote package now fails without committing anything. (refs #2818, #6781)
- A refused policy `$schema` now names published schema URLs to pin, upgrade first for an unknown major, and the newer-version notice names one. (#6782)
- A detected personal harness your org target policy refuses is skipped with one warning; the team install proceeds instead of failing. (#6862)
- A Copilot-only team's `AGENTS.md` now carries its `.apm/` instructions even after install copies them, so every teammate compiles the same file; `--force-instructions` is unchanged. (closes #6975, #7001)

### Deprecated

- `apm config set target` is deprecated: it still works and warns once; use `apm targets add <harness> --local` (just you) or `apm targets add <harness>` (the team). (#6612)
- The singular `target:` key in `apm.yml` is now removed in v2.0.0 or later (not before 2027-02-17), not v0.43.0 (#6921)

### Fixed

#### Install, update and uninstall

- Interrupted installs keep `apm.yml`, name the finishing command, and leave no stale backups or empty folders. (#6467, #6649, #7004, #7012)
- Install no longer deletes adopted or linked source folders, writes through unchecked links, or reads a reused package's hook files unverified. (#6529, #6571, #6817, #7030)
- Same-name skills, agents, prompts and instructions resolve identically: shallower, then first declared. (#6523, #6662, #6693)
- A no-op install keeps local packages, and `APM_INSTALL_FAST_PATH=decide` sees a stale `.gitattributes` block. (#6704, #6748)
- SHA-256 repositories, same-name local dependencies (set `alias:` on one) and usage errors fail early and clearly. (closes #6447, #6525, #6531, #6564, #6736)
- Interactive installs no longer exit 1 with a traceback after a prompt (since v0.40.3). (#6811)
- `--frozen` keeps compiled `.claude/rules/` and committed files, and quotes `--root` correctly. (#6713, #7008, #7023)
- Install names hook sidecars, MCP configs and edited leftovers it writes or keeps, and the right `compile -g` target. (#6588, #6760, #6923, #6973)
- Receipt-less installs update committed registry skills, `apm.yml` keeps its BOM, and update reports match the lock. (#6639, #6774, #7037)
- `apm uninstall` no longer claims success on a failed lock write (run `apm install` to restore the removed files) or calls survivors' files unmanaged. (#6970, #6997)

#### Versions and resolution

- Partial ranges such as `^2.0` resolve; the highest release all ranges admit wins; a pin beside a range holds. (#6709, #6803, #6908)
- `apm outdated` reports newer tags when the highest is a pre-release. (closes #6646, #6684)
- A same-repository `path:` installs at its package's commit; `--frozen` refuses a mismatch. (refs #2818, #6781, #6818)

#### Performance

- Repeat installs replay faster without project writes; local `install -g` copies skills once; cache keys compute once. (#6578, #6824, #6828, #6849, #7002)
- Global MCP installs stay fast with many Codex projects; the Claude registry is read once. (closes #6595, #6689, #6779)

#### Trust and hooks

- The trust question stays visible, deploys approvals in the same run, and never asks into pipes or CI; reported by @azevedo-luis. (#6807, #6825, #6940, #7015)
- Bundle installs warn once, `apm lifecycle untrust` fails fast in scripts, and `-g --dry-run` names hook scripts. (closes #6469, #6460, #6629, #6927)
- `apm run --list` and `apm preview` show plain words and Windows paths instead of `[REDACTED]`. (#6444, #6955)

#### Policy and audit

- `apm audit --ci` judges marketplace dependencies as install does, catches hash-mirror drift, honours `COPILOT_HOME`, and names CI-safe remedies. (closes #6449, #6546, #6635, #6640, #6686, #6930)
- Policy is re-checked when a policy file changes; `compilation.target.allow` applies alongside `enforce`. (closes #6475, #6657, #6994)
- `dependencies.deny` covers subpaths, `marketplace.allow` applies before fetching, and MCP-only installs show warnings. (#6942, #7005, #7010)

#### Compile

- `apm compile` resolves each context link from its own instruction and places scoped instructions at a subfolder-only common ancestor. (#6652, closes #7039, #7041)

#### Harnesses and MCP

- Gemini runs `UserPromptSubmit` and `PreCompact` hooks; OpenCode commands get positional inputs. Thanks @lisarium (#6688, #6937)
- Codex agents and Cursor rules get a derived description -- by @Shizoqua (#6783, #6794)
- Claude Code fork clones load team plugins; marketplace warnings and `apm list` name the right owner. (#6642, #6755, #6766)
- Optional MCP variables (`"isRequired": false`) stay optional; skip and proxy refusals print runnable remedies. (#6673, #6685, #6750)

#### Init, list and profile

- `apm init --discover` finds skills where each harness keeps them (`--global` where `install -g` puts them, `HERMES_HOME`) and hides home paths. (#6785, #6795, #6838, #6941)
- `apm profile apply` honours child `skills:` and `targets:`; `profile reset` names removed files safely. (closes #6490, #6666, #6719, #6731)

#### Pack and marketplace

- In-repository links install through `PROXY_REGISTRY_URL` as copies -- reported by @gocarlos (closes #3110, #6944)
- `apm pack --archive` drops a stale bundle, `marketplace package remove` keeps comments, and alias catalog moves update. (closes #6478, #6556, #6632, #6993)

#### Authentication

- `apm auth --export` works on Windows consoles; `--check` accepts GitLab tokens that cannot read `/user`. (closes #6757, #6762, #6776)
- GitLab tokens are fully masked, timed-out credential helpers stop, and a case-variant home is never a project. (#6765, #6947, #6949)

#### Runtime setup and Windows

- `apm runtime setup` installs the requested `--version`, retries Windows downloads, and names a fix when the runtime cannot run. (#6540, #6580, #6585, #6729, #6888)
- On Intel Macs, upstream Copilot CLI 1.0.128 crashes; run `apm runtime setup copilot --version 1.0.122`. (#6883)
- On Windows with long paths disabled, installs copy cache paths past 260 characters or name the fix. (#7060)
- Interrupted-install replay keeps a rewritten lock. (#6739)

### Security

- A policy path that could be a repository reference is read as a file only with a `./` prefix, and ambiguous `--policy` values are refused. (#6657)
- Prompts, instructions, agents, hooks, commands and canvas files from a cached local package are read through its verified seal, so a copy edited during install is refused (#6704)
- A child policy's `unmanaged_files.exclude` no longer hides files its parent policy's unmanaged-files check flags; each file gets the strictest action among the policies that flag it. (#7088)

### Known issues

- If `apm uninstall`, `apm prune` or the empty-team cleanup cannot write your personal record (for example a read-only or full disk), the team cleanup stops with a non-zero exit and a remedy; nothing is deleted. A fix follows in 1.0.1. (#7029)
- `apm audit --ci` does not yet flag the removed `<VAR>` MCP placeholders; `apm install` refuses them with the fix to use `${VAR}`. (#7082)
- A `dependencies.apm:` or `mcp:` value written as a single string instead of a list is ignored without an error; write it as a list. (#7081)
- When you first record team targets with `apm targets add`, list every harness the team uses; harnesses left out are cleaned on the next install. (#7080)
- Two packages that ship skills whose names differ only by letter case deploy only the first; rename one until 1.0.1 warns about the collision. (#7083)
- When a registry dependency selects a subdirectory (`path:`), an archive entry outside that subdirectory that duplicates another entry's path is not yet refused as OpenAPM 1.0.0 req-sc-004 requires; nothing outside the package is written. A fix follows in 1.0.1. (#7078)
- A relative `extends:` path in a policy selected with `APM_POLICY_SOURCE` is not resolved next to the policy file; use an absolute path. (#7087)
- Packed Claude plugin bundles with MCP servers or hooks are not yet installed through the native plugin route; a fix follows in 1.0.1. (#6823)
- An MCP server APM wrote can stay in a harness config on another machine after its runtime is deselected; a fix follows in 1.0.1. (#4864)
- In a 3-layer policy chain, a refusal repeated across layers keeps the first layer's action, so an enterprise `warn` can mask an org `deny` for the same path (never weaker than 0.42). Fix in 1.0.1 (#7099).
- If apm.yml still uses the deprecated `target: agents`, `apm uninstall` of a package that declares MCP servers can leave its server configured and still exit 0. Switch to `targets: [copilot]` and run `apm install` before uninstalling. Fix in 1.0.1 (#7111).
- Release performance budget (#6279): the 1.0.0 run collected linux and macOS measurements, but budget thresholds are not calibrated yet, so no pass/fail verdict was issued; the pypi lane's replay measurement is invalid (#7114).

## [0.42.0] - 2026-12-15

### Highlights

- Gemini CLI agents, personal skill profiles, and JSON reports for `apm outdated`, `apm deps list` and `apm update`. (#4593, #6358, #6357, #6369)
- Policy authors get `APM_POLICY_SOURCE`, per-rule attribution and `manifest.require_explicit_targets`. (#6344, #6343, #6565)
- Unchanged `apm install` runs take the fast no-op path for more project shapes, and still verify every deployed file. (#6359, #6370, #6376)
- Switching `targets:`, interrupting an install and upgrading from 0.39.x no longer lose or block your files. (#6553, #6398, #6446)

### Upgrade notes

- `apm audit --ci` SARIF now includes `enforcement: warn` checks at level warning; Code Scanning may show new warning alerts after upgrading -- filter by level if needed. (#6532, #6671)

### Added

- `apm install` deploys agents to Gemini CLI (`.gemini/agents/`, `~/.gemini/agents/`), skipping with a warning any agent whose tools, model or access restrictions Gemini cannot keep. -- by @mohitmishra786 (#4593)
- Kiro hooks are named after the handler's `name` when a hook sets one, instead of `<package> <Event> <n>`. -- by @kaiserabliz (#5989)
- `apm audit --ci` JSON adds `policy_attribution` to each policy violation, naming the rule and its authors' positions in `policy.chain`. (closes #6000, #6388, #6343)
- `APM_POLICY_SOURCE` names a local policy file or `https://` URL that replaces Git-remote policy discovery for project install, update, audit and policy status. (#6344)
- New projects get a managed `.gitattributes` block marking deployed files `linguist-generated`; existing projects opt in with `# apm: generated-marking on`. (#6355, #6509, #6621)
- `apm outdated`, `apm deps list` and `apm update` take `--format json` for one versioned JSON report; `apm update` never prompts in JSON mode. (#6357, #6369)
- Personal skill profiles (pilot): `apm profile save`, `apply` (with `--dry-run`) and `reset` add your own skills to one checkout without changing team files. (#6358, #6507)
- `apm pack` warns when a remote marketplace entry commit differs from `apm.lock.yaml`; opt-in `--strict-lock` fails with exit 6 before writing. (closes #5763, #6362)
- Org policy can set `manifest.require_explicit_targets: true` so `apm audit --ci` fails when `apm.yml` does not declare its targets. (closes #1882, #6565)

### Changed

- Docs now make committing deployed files the default, with per-file-class guidance and the cost of gitignoring deployed primitives instead. (#6356)
- An unchanged `apm install` replays faster: no YAML lockfile parse, no console or HTTP library load, one hash pass; every deployed file is still verified. (#6359, #6365, #6379)
- A repeat `apm install` takes the no-op fast path for repository subdirectory packages, native plugins, and marketplace plugins on non-native targets. (#6360, #6370, #6376)
- An address with an unencoded '/', '?' or '#' before its last '@' is now refused; percent-encode the character. (#6524)
- Project-scope MCP configs render environment-sourced registry arguments as references; Codex CLI and Pi skip such servers with a warning and remove their earlier entries. (#6557)

### Fixed

- `apm install` drops a lockfile claim only when evidence shows APM never wrote the file (OpenAPM amendment 0.1.86), and leaves the file untouched. (#6142, #6375)
- A dangling symlink at an MCP config path no longer makes APM forget its write receipt or report the entry as stale. (#6265)
- `apm update` with nothing to update judges a marketplace dependency under `dependencies.allow` by its verified source, as `apm install` does, instead of failing falsely. (#6336)
- A repeat `apm install` from a nested shell or script replays again: `SHLVL`, `_` and other shell bookkeeping variables are no longer replay inputs. (#6363)
- A repeat `apm install` after `apm config set target` changes the target, with no `targets:` in `apm.yml`, now re-targets instead of replaying. (#6370)
- A killed `apm install` keeps its lockfile matching its deployed files and `apm.yml` its mode; `apm audit --ci` then stops, naming the rerun. (#6398)
- `apm install` refuses a FIFO, socket or device in an installed package copy by name instead of hanging, and changes nothing. (#6405)
- A Codex MCP entry keeps its install record while `mcp_servers` in `config.toml` is not a table, so APM still manages it once fixed. (#6407)
- `apm update` runs `pre-update` and `pre-install` scripts only after you approve the update, so a refused or declined run executes neither. (#6424)
- `apm install` refuses two marketplace entries that resolve to one Git source, naming both; `apm update` names the same cause for affected projects. (#6430)
- `apm install` and `apm audit` warn when Claude Code managed settings (`strictKnownMarketplaces`) block APM's local plugin marketplace, instead of plugins silently not loading. (#6436)
- `apm install -g <bundle>` now names a harness that reads a skill from two folders, and retires an identical earlier `~/.config/opencode/skills` copy. (#6437)
- `apm prune` keeps `apm.lock.yaml` stable for the next install: kept dependencies get their recorded depth, declared packages stay direct, and deep chains no longer crash. (#6445, #6551)
- After upgrading from 0.39.x, `apm install --frozen` and `apm audit --ci` pass with one notice on older-rendered Copilot hooks; the next local `apm install` re-renders them. (#6446, #6504)
- `apm install` and `apm audit` say which checkout Claude Code loads when another checkout owns the project's marketplace entry, with a remedy. (#6450)
- `apm install` notes once that Claude Code loads project plugins only in sessions started at the project root, on the install that first registers them. (#6451)
- `apm install` now rolls back on one SIGTERM even when the signal lands during garbage collection, instead of finishing the install. (#6465)
- `apm audit --ci` calls the always-warn shared MCP entry check advisory, and following its remedy no longer deselects IntelliJ or removes its healthy MCP entry. (#6473, #6481)
- `apm audit --ci` reports a symlink loop or unreadable shared MCP config folder as unreadable, instead of crashing or treating it as absent. (#6526)
- `apm audit --format json` prints a JSON error document for every error, such as an unreadable lockfile or unloadable `--policy`. (#6527)
- With `APM_NON_INTERACTIVE` set, Git Credential Manager no longer opens a sign-in prompt, even on a terminal without `CI`. (closes #6459, #6533)
- Copilot now runs package hook guards on plain tool names such as `Bash`, mapping them to Copilot tool names instead of dropping the hook. (#6534)
- In CI, `apm outdated`, `apm install` and `apm update` text output shows an absolute local replacement path as `[local-path] <folder> #<hash>`, not the full path. (#6535)
- Switching `apm.yml` `targets:` no longer deletes a local dependency that lives inside a harness folder, such as `./.claude/skills/<name>`. (#6553)
- Proxy-registry error text now masks a URL user-info part whole, including one holding '@' or a space. (#6566)
- `apm view --registry` now reports an unreadable `apm.yml` and its fix instead of saying the registry is not configured. (#6569)
- Pressing Ctrl+C right after `apm install` writes `apm.lock.yaml` now finishes the install instead of rolling `apm.yml` back under the new lockfile. (#6574)
- On Windows, a copied, moved, restored or re-cloned project whose APM-written files are unchanged keeps installing instead of refusing its receipts. (#6594)
- `apm audit --ci --policy org` fails closed when it replaces `APM_POLICY_SOURCE` and resolves no org policy. (#6678)
- `apm audit` and a frozen `apm install` give the restore remedy for a lock-matching managed file that is not a known earlier rendering. (#6680)

### Security

- Policy fetches from a raw `https://` URL no longer send ambient credentials such as `.netrc` entries; only credentials in the URL are used. (#6344)
- Git errors no longer print part of a password containing '@' and a space or scp-style punctuation; rotate it if older output was saved. (#6387)

## [0.41.0] - 2026-12-15

### Highlights

- `apm install` keeps marketplace pins even when the project has no `apm.lock.yaml`. (#6285)
- `apm audit --ci` tells policy warnings apart from clean passes, keeps fail-closed checks failing, and can tighten the policy with `--policy-add`. (#6323, #6335, #6354)
- A published release and deprecation policy: `*.context.md` files keep working, and singular `target:` is removed in v0.43.0 or later. (#6303, #6308, #6351)
- Long Windows checkout paths verify correctly, and unreadable files are named. (#6322)

### Added

- The compatibility page states the release policy: patch releases carry fixes only, and a breaking change needs two minor releases of deprecation warning first. It lists the guarantee for every frozen surface. (#6301, #6303)
- `apm policy`, `apm deps why`, `apm pack`, `apm audit` and `apm init --discover` JSON objects now carry `"schema_version": 1`. (#6350)
- `apm audit --ci --policy-add REF` (repeatable) tightens the discovered or `--policy` base policy in order; every named source must load. (#6354)

### Deprecated

- Singular `target:` in `apm.yml` will be removed in v0.43.0 or later (not before 2027-02-17). Use `targets:` or delete an empty key. (#6308)
- `*.context.md` and `*.memory.md` files still work. Removal is postponed until a migration preserves relative links. (#6351)

### Fixed

- `apm audit --ci` warns, without failing, when a shared user-wide config lacks an MCP entry your install wrote, or cannot be read. (#6087)
- A package you declare now wins a same-name skill over a deeper transitive one in every skill folder; equal-depth collisions keep last-writer and warn. (#6165)
- Repeated `apm install -g <local dirs>`: a stray file or link at the listing probe's scratch path no longer stops the re-pass record. (#6269)
- `apm install` preserves marketplace pins without `apm.lock.yaml`. Use `apm update`, `--update` or `--refresh` to update, or `--accept-ref-change` for this install. (#6285)
- Repeated `apm install -g` of unchanged local plugins replays reliably: opening the git cache no longer rewrites its folder permissions on every run. (#6294)
- `apm compile`: a single `*` in `applyTo` now stays within one folder, so `src/*.py` no longer lands in `src/api/AGENTS.md`; `**` crosses folders. (#6319)
- `apm install` verifies long Windows staging paths and reports unreadable files or directories instead of a commit mismatch. (#6322)
- `apm audit --ci` JSON identifies policy warnings and counts them in `summary.warned` without changing whether the check passes. (#6323)
- `apm audit --ci` evaluates `dependency-content-hashes` before fail-fast stops, so a missing content hash still fails the audit under `enforcement: warn`. (#6335)
- When a failed update cannot restore the previous copy, the error now says to confirm the restore before deleting the named staging folder. (#6347)
- Git error messages no longer print the password of an scp-style remote or the part after a space in an https password. (#6348)
- `apm install --target <t>`, when every target is a disabled experimental one, prints the enable hint and writes no lockfile or `apm_modules/`. (closes #6328, #6353)
- `apm install` prints the warning about required MCP environment variables without a value once per install, also when it updates an existing server entry. (#6373)
- MCP server entries are now rendered only from values declared in the manifest. (#6374)
- A repeat `apm install` with nothing to change no longer creates an empty `.vscode/` directory in a project without one. (closes #6366, #6381)
- `apm audit --ci` now says to run `apm install` and commit for re-rendered files; teammates then need APM 0.40.3+ for `apm install --frozen`. (#6384)

## [0.40.3] - 2026-12-14

### Highlights

- Two security fixes, each with what to do: proxy credentials on a non-default port, and hook approval prompts. (#6102, #6256)
- MCP and hook entries you edited are kept, not overwritten or deleted. (#6038, #6070, #6175)
- Hooks of packages a pull drops are now retired. (#4701, #6263)
- Repeated `apm install -g <local dirs>` runs about 10x faster. (#6053)

### Changed

- Local plugin re-passes no longer hash each cached copy twice. If a local plugin's cached copy in `apm_modules` changes while `apm install` runs, install stops with "The cached copy of <plugin> changed while it was being installed (<file>); nothing was recorded." and deploys nothing; re-run `apm install` to reinstall the plugin from its source. (#5877)
- Repeated `apm install -g <local dirs>` on Linux and macOS replays about 10x faster; the first re-run after a change costs about 5% more, an unrelated new file at the top of your home keeps the fast path, and a replay re-installs whenever its record cannot prove nothing changed. (#6053, #6088, #6092, #6181)
- `apm uninstall` of the last dependency now keeps an empty `apm.lock.yaml` so teammates' installs clean up the removed files (#6077)
- `apm approve`, `apm run --list` and `apm install --verbose` show hook and script commands in outline only, other arguments as `[REDACTED]`; read the listed file. `apm approve` names each hook file's event, hook `env` values print only as exact references (`$NAME`, `${NAME}`, `${{ secrets.NAME }}`), and every command and source string APM prints goes through the same redaction. (#6100)
- `apm marketplace add` accepts `claude-marketplace.json` URLs and fetches a GitHub repository URL whose name ends in `marketplace.json` as a hosted file (append `.git` for git); output hides catalog URL queries and `token=VALUE` lockfile refs, naming such patches `<package>@token.patch`. (#6136)

### Deprecated

- `*.context.md` and `*.memory.md` context files are deprecated: `apm compile` and `apm install` warn once per run; they work unchanged in this version and stop working in v0.41.0. To migrate, move their text into a skill's `references/` folder. (#6129)

### Fixed

- After a pull drops a package, `apm install` or `apm prune` removes its unedited receipted files and `apm audit --ci` reports them. `apm install --frozen` now fails like `apm audit --ci` while such a file is on disk, deleting nothing: run `apm install` once to remove it. (#4701)
- `apm install -g --target opencode` now writes to `$XDG_CONFIG_HOME/opencode` when `XDG_CONFIG_HOME` is an absolute path, and `apm uninstall -g` removes a package from each user root you installed it under (`XDG_CONFIG_HOME`, `CODEX_HOME`), whatever the order of their paths. After changing `XDG_CONFIG_HOME`, see environment variables (harness home variables) to fully remove packages installed under the earlier value. (#5928)
- `apm list` now treats an existing relative folder such as `docs/skills` as a folder, the same as `./docs/skills`; a name that is not a folder still matches by name. (#6036)
- Removing, deselecting or uninstalling an MCP server keeps a config entry you edited (or a VS Code entry named only by its short name) and reports it; `apm uninstall` prints the step: remove the entry from the named file, then run `apm install`. A registry MCP server installed by APM 0.25-0.34 is kept, with a warning, on first removal; delete it by hand if unwanted. (#6038, #6175)
- `apm install` retires an MCP entry a refused deselection left behind once you restore APM's entry, and `apm install --frozen` refuses, like `apm audit --ci`, an entry kept for a deselected runtime: remove each named entry from its file, then run `apm install`. (#6043, #6091)
- Re-declaring or reinstalling an MCP server keeps a JetBrains Copilot entry you edited, including a copy in the obsolete config file, and reports it; APM no longer overwrites or adopts a same-name entry it did not write, or moves an edited one out of the obsolete file: rename, move or remove it, then rerun. (#6070)
- User-scope installs no longer deploy primitive files from the top level of the home directory, or hook files in a top-level `hooks/` folder: keep them in `~/.apm/` (hooks in `~/.apm/hooks/`). (closes #6054, #6055)
- `apm update` and `apm lock` now name a refused home directory as `~`, so the remedy stays runnable when its path is not ASCII (#6060)
- `apm update --dry-run` no longer runs `pre-update` or `pre-install` lifecycle scripts; a dry run now runs none. (#6062)
- `apm install` now names each hook entry it retires from a merged config (file, event, matcher) and no longer reports "No changes" after one. (#6063)
- `apm install` keeps MCP configs that store resolved values owner-only, removing group and other permissions before the value is written; an unchanged file owned by another user is only named. (#6066)
- A non-UTF-8 agent file is now named once, with the remedy to re-save it as UTF-8 instead of fixing permissions. (#6067)
- Standalone binaries now replay an unchanged `apm install` from its verified-state record, as pip installs already did: the binary runs the same entry. The records live in `$APM_HOME/verdicts` (default `~/.apm/verdicts`); delete that directory to clear them. (#6069)
- `apm install --dry-run` now lists the merged hook entries the real install would retire, for the project's own hooks and every package on disk, following the same approval and target decisions, and names each package it cannot preview with the remedy (#6079)
- `apm update` installs a virtual package's newly added children and removes dropped ones in one update, based on #5896 by @ChaitanyaRangu (#6097)
- Cursor rules derived from an instruction's first line keep dotted names and numbers, such as `package.json` or `3.12`, in their description. (#6098)
- Under `unmanaged_files: deny`, installs judge config writes through a linked governed directory at their real path, count configs under target roots a bundle creates, and can refuse writes that pass today to `.github/lsp.json`, `opencode.json` or `.claude/skills/apm-lsp/.claude-plugin/plugin.json`: list them in `unmanaged_files.exclude` or set `action: warn`. Parking a Claude hook update for approval now succeeds. (#6099, #6116, #6174)
- With your home directory reached through a symbolic link, user-scope installs now handle stale MCP entries the same way for Claude Code, Cursor and Codex; a config folder that is itself a link below home (for example `~/.cursor`) is never accepted as proof, so its entry is now kept with a note where earlier releases removed it. (#6101)
- A proxy archive refused for a symbolic link now keeps the previously installed package and names the link member, relative to the package. (#6103)
- `apm install` and `apm update` without `--skill` keep the skill set of a `skills/` folder as in 0.40.1; newly discovered skill folders are installed only when named with `--skill`. (#6105)
- `apm pack` builds the bundle manifest from `apm.yml`, never from a `plugin.json` an earlier pack wrote; keep custom fields in a root `plugin.json`. (closes #5737, #6107)
- `apm targets` lists an enabled experimental target declared in `apm.yml` as active, as `apm install` deploys it. (#6109)
- Repeated `apm install` calls in one long-running process read the current `apm.yml`, so added dependencies deploy and plugin versions reach the lock (#6110)
- Gemini, Antigravity and Codex MCP launcher arguments no longer carry an unset `{name}` or unexpanded `${VAR}` as text, and existing entries heal on the next install; arguments using `${input:ID}` are skipped, with a warning, on every target. An unset `${VAR}` in Antigravity or Codex user-scope arguments now fails install for that target until you set it and rerun `apm install`. (#6065, #6115)
- `apm install` names each `.apm/skills` skill of a dependency that its root `skills/` folder keeps from deploying, instead of dropping it silently. (#6128)
- `apm prune` re-keys a survivor now declared directly or reached through a symlink, and prunes former parents nothing needs (#6133)
- MCP error messages name the setting without its value, and command output masks the values of APM credential environment variables. (#6135)
- After `apm lock` re-keys local identities, a local Claude plugin without `apm.yml` keeps its MCP omission, so `apm audit --ci` passes without re-selecting (#6147)
- `apm install` writes Copilot hook files as flat entries Copilot CLI runs; a hook group with a specific matcher is skipped for Copilot with a warning. (#6162)
- `apm install -g` writes OpenCode skills once to `~/.agents/skills`, and names any harness that reads a skill from two folders (not yet for local bundles; #6254). (#6166)
- Diagnostic summaries show control characters in package names, messages and details as visible `\xNN` escapes instead of sending them to the terminal. (#6198)
- `apm install --dry-run`, also with a package or `--mcp`, now fails on an unreadable or newer-format lockfile, like the real install. (#6227)
- After a pull drops a hook package from `apm.lock.yaml`, `apm install` now retires its merged hook entry instead of leaving it running. (#6263)
- A targeted `apm update <pkg>` no longer fails with "Available semver tags: []" when another dependency uses a range on package-scoped tags (#6282)
- On Windows, `apm install` treats directory junctions in local packages like symlinks: one pointing outside the package stops the install and is named. (#6283)
- `apm preview` now ends with a runnable `apm run` hint that names each `--param` with a `<value>` placeholder instead of a masked value (#6287)

### Security

- A registry proxy configured on a non-default port (`PROXY_REGISTRY_URL`, or the deprecated `ARTIFACTORY_BASE_URL`) could have its credential (`PROXY_REGISTRY_TOKEN` or `ARTIFACTORY_APM_TOKEN`) sent to the same host's default port. Affects v0.8.2 through v0.40.2. If you use such a proxy, upgrade every client, then revoke and replace the proxy credential. (#6102)
- `apm approve` and the `apm install` trust prompt list every command a hook file runs, masked, and name the file on disk; earlier versions could show only the first. If you approved hook packages on 0.40.2 or earlier, run `apm approve --list`, read those packages' hook files, and run `apm deny <package>` for any you no longer trust (add `-g` for packages installed with `apm install -g`). (#6256)

## [0.40.2] - 2026-12-13

### Highlights

- `apm install owner/repo` finds skills where `npx skills add` does, and `--skill` also matches a skill's frontmatter name. (#6005, #6013, #6017)
- `apm install` accepts GitHub, GitLab and Azure Repos folder URLs. (#6010)
- Credentials in dependency sources are masked in all output, and version-control metadata no longer deploys. (#6010, #6016, #6021)

### Added

- `apm install owner/repo` finds skills where `npx skills add` does, including agent folders, `skills/<group>/` and nested folders in repositories without `apm.yml`, and names each skipped `SKILL.md` and its missing field; installed packages keep their locked skills until `apm update`; nested skills add a `skill_paths` lock field, so run `apm audit --ci` with 0.40.2 or later. (closes #5990, #6005, #6007)
- `apm install PKG --skill NAME` also matches the `name` in a skill's SKILL.md frontmatter, ignoring ASCII case, as `npx skills add` does; names differing only in case are refused. (#6013, #6017)
- `apm install` accepts GitHub and GitLab `tree/<ref>/<path>` URLs and Azure Repos `?path=&version=` URLs, installing the named folder at the named ref; such URL strings in `apm.yml` now fail, so write them as `git:` + `path:` + `ref:`. (#6010)
- `apm plugin init --name` sets the plugin name for an in-place scaffold, replacing the removed `apm init --plugin --name`. -- by @AndresDvst (closes #4075, #5742)

### Fixed

- `apm install` without a terminal no longer prompts for or aborts on MCP environment variables; in CI it fills the GitHub MCP server's token from your APM token. (#5826)
- Org policy `dependencies.require` is met by a transitive copy of the package, and `apm audit --ci`, `--frozen` and `apm install --mcp` check required packages' lock rows against what is installed; on a fresh checkout, run `apm install` before `apm audit --ci`. (#6011, #6018)
- GitHub Enterprise Server paths keep their case, so their lockfiles load with or without `GITHUB_HOST`, and policy `allow`/`require` match that case exactly; run `apm install` once and commit `apm.lock.yaml`. (#5980)
- Skill shadowing matches deployed names and survives a native plugin installed first; conflicting ranges below a selected release are checked again. (#5978)
- `apm install` in registry-only mode finds a github.com or `*.ghe.com` package however its owner/repo is capitalised; other hosts keep the path as written. -- by @pearlatvg (closes #5984, #5986)
- `apm view <name>` shows that package's own ref and commit, and asks for the full name when the short name matches several dependencies. (#6002)
- `apm list` reads YAML settings and skill frontmatter through the shared bounded YAML loader, as the rest of APM does. -- reported by @YuvrajVerma09arch (closes #5994, #6008)
- An exact pin of a pre-release version, such as `owner/repo#4.0.1-rc.1`, now resolves for git and marketplace dependencies. (#6012)
- On macOS, pinned commits from repositories with branch or tag names differing only in case now install; failed checks show git's error. (#6022)
- A skill folder name longer than 64 characters no longer deploys under a name ending in a hyphen; names that were already valid keep their folder. (#6023)
- Gemini and Antigravity no longer write an npm MCP package twice when its runtime arguments already name it. -- reported by @Shizoqua (#5938)
- `apm install` prints one `[!]` line per target naming each primitive kind it cannot deploy, and skips an agent file that is not valid UTF-8 with a warning. (#5931)
- A changed `APM_HOME` now applies to user config reads and writes, and a config cached for another APM home is never served. -- by @MohammedAlkindi (closes #5420, #5425)
- `apm install` refuses an `apm.yml` naming one local dependency directory twice, such as `./vendor/a` and `./vendor/a/`, before writing anything. -- by @Yshuro (#5466)
- `apm install --mcp` no longer reports a registry required in `apm.yml` or `apm config` as unconfigured, and MCP-only manifests no longer block on it. (#5935)
- Native plugin settings writers keep non-ASCII characters when updating Claude and Copilot settings files. (#5948)
- A subdirectory dependency without a ref no longer clones the whole repository to find its default branch; `apm update` reads it with one `git ls-remote`. (#6024)
- `apm update` and `apm lock` run below your home directory no longer adopt a stray `~/apm.yml`; they exit 1 and write nothing. (#6027)
- Policy discovery reports a git remote it cannot read as `remote_unreadable` instead of no remote; scripts reading `apm policy status --json` should handle it. (#6037)

### Security

- Credentials in a package source are masked in all console output; they were never written to `apm.yml`, the lockfile, deployed files or the cache. If CI logs from an earlier version that used such a source are shared, rotate the token. (#6010, #6021)
- Local copies, bundles, registry archives and `apm unpack` no longer deploy version-control metadata such as `.git`. Run `apm install --no-frozen` (add `--global` or `--root DIR` if you installed there) to remove any already deployed, and `apm cache clean` to drop copies cached by earlier versions. If such a folder was committed, rotate any credential in its `config`. (#6016)
- Sources percent-encoded too deeply to check, refs git cannot name, and git URLs redirecting to another host are refused; install such a dependency at the final URL the error names. (#6021, #6024)
- `apm install` hides every typed MCP environment value without a registry default, and Gemini CLI config references secret variables as `${NAME}`; set them in the environment Gemini starts from. (#5826, #5938)

## [0.40.1] - 2026-12-10

### Fixed

- Antigravity hooks on `Read`, `Write` and `Edit` now fire: APM writes the `read_file`, `write_file` and `edit_file` tool names agy matches. -- reported by @AS-prog (closes #5922, #5967)
- `apm compile` places an instruction whose sole `applyTo` pattern contains an escaped comma, as it does when that pattern is listed. -- by @Shizoqua (closes #5939, #5970)
- `apm install <pkg> --skill X` filters only the named package, so a dependency without `X` no longer fails the install. -- reported by @desaiuditd, proposed by @rohitkrchandoliya (closes #5961, #5974)
- `apm outdated` checks a dependency declared with an SSH URL over SSH, so dedicated SSH hosts no longer hang or report unknown. -- reported by @dmar-spec (closes #5954, #5968)
- Install now fails, naming both requiring chains, when the release it selects for a package misses a version range another dependency declares, such as `^1.0.0` beside `^2.0.0`; reconcile the ranges. Some conflicts between dependencies at the same depth still resolve to the first range. -- reported by @mjrousos (closes #5959, #5969)
- `apm install <pkg>`, `apm install --mcp` and installs that add an MCP server no longer report a declared `dependencies.require` package as missing. -- reported by @yogeek (closes #5964, #5971)
- `apm install` resolves a version range from a marketplace that ships the `copilot` output, which now records the resolved plugin `version`. -- reported by @yogeek (closes #5963, #5973)
- A project skill with the same name as a dependency's skill now replays with `apm install --frozen` and on other machines; the dependency's copy is not deployed. -- reported by @yogeek (closes #5962, #5972)
- Installing with `sudo sh install.sh --prefix` leaves the APM bundle directory readable by every user, so non-root users can run `apm`. -- reported by @galzcommit (closes #5966, #5975)

### Security

- Requires filelock 4.3.3, which fixes the security advisories reported against earlier filelock releases. (#5947)

## [0.40.0] - 2026-12-07

### Highlights

- `apm list` is now an offline inventory of your agent config: every skill, agent, instruction, hook, plugin and MCP server on disk for each detected harness, at project and user scope, grouped by folder with package, pin and lock state; `-f json` gives a versioned document. (#5812, #5916)
- New `pi` target for the Pi coding agent: skills in `.agents/skills/`, prompts in `.pi/prompts/`, instructions in `AGENTS.md` and MCP servers in `.pi/mcp.json` (user scope under `~/.pi/agent/` or `$PI_CODING_AGENT_DIR`); auto-detected and part of `--target all`. (closes #2908, #5771, #5785, #5906)
- `apm install` is faster, most of all with many local plugins: fewer modules at start-up, one walk per package, copy-on-write clones, and reuse of verified local plugin copies and stored records for the `apm compile -g` hint. (#5839, #5840, #5841, #5842, #5843, #5849, #5852, #5858, #5866, #5870, #5876)

### Breaking changes and upgrade notes

- Bare `apm list` no longer prints `apm.yml` scripts; use the new `apm run --list`, which prints them without running anything. In `apm list -f json`, `harnesses` is deprecated in favour of `lock_target` and is removed in schema 2. (#5806, #5812, #5916)
- Non-interactive installs no longer fill a required registry MCP variable from other environment variables; it stays unset and is named in a warning. Set it where the harness starts; GitHub's own MCP server keeps its documented token variable.
- An Antigravity project `.agents/mcp_config.json` never receives values resolved from the environment: such servers are skipped with a warning, and the next `apm install` removes old entries. Rotate any secret that was in a committed `.agents/mcp_config.json`. (#5915)
- Claude Code user scope now writes `${VAR}` MCP references instead of values; set them where Claude Code starts and run `apm install -g` once to rewrite `~/.claude.json`. Rotate any token that was in a synced or committed `~/.claude.json`. (#5919)

### Changed

- Copilot user-scope hooks anchor `command` and `powershell` script paths to `$HOME` on macOS and Linux, so they survive a home move. (#5933)
- On Antigravity user scope, Hermes and Windsurf, a hand edit that changes only an MCP value is no longer reported on install, and `apm uninstall` removes that server's entry. (#5915)

### Fixed

- `apm compile --target all` describes `.grok/` and places `applyTo` instructions there like other harness roots. (#5743)
- `apm uninstall` removes empty shared deploy roots (`.agents/`, `agent-data/`); `apm init` offers `kiro` and `grok-build`; unsupported-primitive warnings print once. (#5771)
- `apm install --dry-run` shows an Agent Plugins dependency the selected targets exclude as skipped, with the real install's diagnostic. (#5784)
- MCP header values given as a mapping are checked like list-form headers, and `--frozen` skips registry servers a normal install skips. (#5814)
- Enabled experimental targets work in `apm.yml` `targets:` like `--target`, and are retired by the next `apm install` when removed. (#5816)
- `apm install` removes skill copies an earlier APM layout left in per-client folders, only when their bytes match. (#5836)
- `apm install` and `apm update` remove `__pycache__` folders from deployed skills, as `apm uninstall` already did. (#5837)
- Local plugin reuse refuses any path that points into the staging area. (#5850)
- The apm-usage skill's documentation links resolve after install. -- by @SihanUdayaratna03 (closes #5848, #5884)
- `apm install` deploys skill files with consecutive dots in their names, such as Astro's `[...slug].astro`. -- by @sergio-sisternes-epam (closes #5889, #5890)
- `apm update` previews and removes the final dependency dropped from `apm.yml`, preserving edited deployments and configured services. -- by @dcaayushd (closes #5892, #5893)
- Explicit marketplace refreshes succeed for catalogs that list a source type APM cannot install, naming each skipped plugin once. (#5910)
- Commit-pinned HTTPS dependencies authenticate again when Git config resets the credential helper list and then adds a helper. (#5913)
- `apm audit --ci` no longer fails intermittently with "Directory not empty" after a read-only commit reachability check. -- reported by @hcoona (closes #5888, #5917)
- `apm update <key>` always updates the dependency with that exact key, even when a virtual package of the same repository is declared first. (#5925)
- `apm update` moves a marketplace plugin to the subdirectory its catalog now names. (#5926)
- Claude-style plugin agents deployed to OpenCode without `mode:` get `mode: all`, so OpenCode can run them as subagents. (#5932)


## [0.39.4] - 2026-12-02

### Highlights

- Links to a sibling skill, from skills, instructions, prompts and commands, now point at the deployed skill copy, not gitignored `apm_modules/`. (#5539, #5741)
- `apm pack` keeps MCP passthrough keys such as `oauth`, and after `apm prune` it leaves out dependencies that are now dev-only. (#5735, #5780)

### Breaking changes and upgrade notes

- Run `apm install` once after upgrading so sibling-skill links are re-rendered; until then `apm audit` reports them as drift. (#5539, #5741)
- Gemini and Codex MCP configurations now reference environment variables by name, so define those variables in the environment where you start the harness. (#5777)
- A Codex MCP server whose environment entry references a differently named variable, or embeds one in text, is skipped with a warning; rename the key to match the variable. (#5777)

### Changed

- Native Claude install admits plugins with documented inert `plugin.json` fields such as `types`; only effect-bearing and unknown keys park. -- reported by @dangnhdev (closes #5732, #5734)

### Fixed

- Links to a sibling skill deployed in the same harness folder, from skills, instructions, prompts and commands, point at the deployed copy, not `apm_modules/`. -- by @Yshuro (closes #5531, #5539); reported by @tterazak-te (closes #5733, #5741)
- `apm pack` keeps MCP passthrough keys such as `oauth` from `apm.yml` servers in the plugin bundle, as `apm install` does; secrets stay stripped. -- reported by @danbuchal-mom (closes #5730, #5735)
- `apm pack` right after `apm prune` no longer ships a dependency now reachable only through dev dependencies; prune records it as dev-only. (closes #5776, #5780)
- MCP: environment variables are written as references in the form each harness documents (Gemini, Codex) instead of resolved values; a Codex server whose env names a different variable is skipped with a warning; dependency values a harness would execute as a command are refused. (#5777)

Full list of changes: https://github.com/microsoft/apm/compare/v0.39.3...v0.39.4

## [0.39.3] - 2026-12-01

### Highlights

- Installs resolve a dependency's commit through `git ls-remote` when the commits API is rate-limited or failing, on every host, so the lockfile never holds a dependency without its commit. (#5566, #5591)
- Hook configs shared by a home-rooted project and `-g` keep each scope's entries, `-g` writes through dotfiles links you own and `uninstall -g` removes through them only what it wrote, and the hook entries you wrote or edited are kept. (#5598, #5645, #5677, #5684, #5720)
- Git credentials stay on the host they were configured for, and a GitHub rate limit never sends one. (#5631, #5643)

Before you upgrade, skim the upgrade notes: some commands now stop with a named fix instead of continuing.

### Upgrade notes

- Use `-g` for dotfiles-managed hook configs: a home-rooted project refuses a linked hook config at install, uninstall and prune (exit 1), and `-g` refuses a link another user owns; at project scope, uninstall and prune refuse a link below the deploy root by name before any change. (#5598, #5720)
- Add new MCP or hook config paths to `unmanaged_files.exclude`, or use `warn`: `unmanaged_files: deny` counts the configs an install writes, except `.claude/settings.local.json`. (closes #5472, #5453, #5482)
- Set `COPILOT_CUSTOM_INSTRUCTIONS_DIRS` if you used `~/.copilot/AGENTS.md`: `apm compile -g` no longer writes it. (#5558)
- On GHE.com, allow `https://api.<subdomain>.ghe.com` through your proxy or firewall: API requests go there instead of `/api/v3`. (#5581)
- Set `GITHUB_URL` to a full `https://` URL; mixed-case hosts keep working. (#5606)
- Run `apm approve <package>` again after reinstalling a package: `apm uninstall` removes its `executables.allow` approval, and `apm.yml` rewrites are atomic. (#5699)
- Run `apm approve` once for MCP servers of a local package outside the project: it is now locked by relative path. (closes #5418, #5485)
- Prefer `path` in marketplace sources: `github` sources honour `subdir` and `apm update` migrates a v0.39.2 root lock, while an invalid catalog subdirectory, traversal, `%2e` or a control character is refused by name. (#5638, #5676, #5615)

### Changed

- Repeat installs do less work: outside CI the first `apm install --frozen` after `apm install` takes the verified fast path, and each repository's refs are listed at most once per run. (#5423, #5605)
- Failures name their exact fix: helper tools such as az and npm name the skipped project path, and upgrade failures name a full commit SHA, `mcp.trust_transitive: true`, a lockfile regeneration or the policy refusal. (#5481, #5484)

### Fixed

- Commit resolution: a rate-limited or failing commits API now falls back to `git ls-remote` on the same host, and unpinned virtual files follow the default branch; only if both fail does install stop, naming the dependency, instead of locking it without a commit. Artifactory is unchanged. (#5566, #5573, #5591, #5603)
- Local bundles: withdrawing a bundle's approval no longer deletes a hook config or entry you edited; APM moves it, inactive and restorable, to `.apm/disabled-hooks/` (`$APM_HOME/disabled-hooks/` with `-g`), also on `apm install <bundle>`. (#5677, #5686, #5695)
- Hook entries: uninstall keeps your own, byte-identical and shared entries and the scripts they run, and stops without changes on an edited, unrecorded or linked hook config; install removes entries a package no longer ships; a bare-string entry or undocumented event is skipped with one warning. (#5569, #5602, #5656, #5684, #5690, #5647, #5712, #5604, closes #5570, #5660, #5685)
- Hook scopes: a home-rooted project and `-g` keep each other's entries through install, uninstall and prune, `apm install -g` no longer deploys `~/.apm/` twice (run `apm install` in `~` to restore it), and `apm audit --ci` checks only project entries. (#5645, #5648, #5654, #5674, closes #5658, #5688, #5662)
- Hook commands: only commands that stay inside the package and use no shell expansion (`$(...)`, backticks, `eval`, here-docs, subshells) are deployed; rewrite others and rerun `apm install`. (#5600)
- Config and lock files: a hook config that is not valid JSON is no longer overwritten, a leading BOM is kept, a FIFO or other non-regular lockfile, hook config or context file no longer hangs, and a crashed install's `apm.yml` is restored; the command names the file. (#5609, #5678, closes #5619, #5626, #5627, #5652, #5599, #5622, #5454, #5487)
- Local packages and update: local packages install from read-only sources such as the Nix store, `apm update` redeploys a changed one, case-variant diamond paths install, and `apm install <pkg>` configures only the MCP servers it adds. (closes #5544, #5564, #5463, #5489, #5457, #5492, #5562, #5618)
- Windows and user paths: `apm uninstall` retries a briefly held file on Windows and removes a symlink in a read-only `apm_modules` without following it; `apm install -g` keeps an unchanged recreated home's receipts, and `compile -g` explains a kept user root. (closes #5495, #5568, #5601, #5616, #5634, #5653, #5589)
- Antigravity: `applyTo: "**"` rules render as always-on, hook commands are relative to `.agents/`, a hook whose matcher names no Antigravity tool (use names such as `run_command`) is skipped with a warning while the rest deploy, and uninstall removes its entries and scripts. (#5563, #5590, #5580, #5665)
- Plugins, skills and git: native Claude plugins with displayName, documentation, support, privacy or terms URLs or a contained icon install, an agent's skill link points at the deployed copy, a warm partial git cache is reused, and an HTML ref listing fails with a named error. (#5715, #5535, #5623, closes #5687, #5689, #5640)

### Security

- Git credentials are scoped to the configured host; a redirect to a different host stops with a named error. (#5631)
- Git commands APM starts never answer a credential prompt; a GitHub rate limit sends no credential, and anonymous-first requests read none until challenged. (#5643, #5679)

Full list of changes: https://github.com/microsoft/apm/compare/v0.39.2...v0.39.3

## [0.39.2] - 2026-11-30

### Breaking changes and upgrade notes

- APM 0.37.0 to 0.39.1 refuse a lockfile that 0.39.2 rewrites; move CI and update-bot APM bundles to 0.39.2 first. (#5554)

### Fixed

- A lockfile from a newer APM in a supported format now warns instead of refusing and keeps unknown fields; clean checkouts install to its recorded targets. (closes #5549, #5554)

## [0.39.1] - 2026-11-26

### Fixed

- Marketplace plugins whose tag pin and new catalog SHA name one commit now install and re-pin; `--accept-ref-change` on `apm install` accepts a real change (closes #5526, #5528)
- An agent's link to a sibling skill the same install deploys now points at the committed deployed skill, not gitignored `apm_modules/`, so fresh clones keep working links (#5529)
- Self-listed prompt and agent files of a remote plugin now lock at the plugin's commit, with no `cache-pin` warning per file (closes #5525, #5530)

## [0.39.0] - 2026-11-25

### Highlights

- Faster everyday commands: a fresh `apm install` is 2-2.4x faster than v0.38.1, re-running it with nothing to change is 3-7x faster, and `apm audit` uses up to 44% less CPU. (#5330, #5353, #4993, #5383, #5018)
- `apm uninstall` adds `--trust-lockfile`, re-anchors still-needed local dependencies, and cleans up bundles, orphaned MCP servers and emptied settings. (#4650, #4964, #4679, #4900, #4955)
- Interrupted installs recover on the next run, keeping and reporting paths you edited or that fail permission checks; cache, extraction and deploy paths are hardened. (#4982, #5016, #4891, #4976, #5146)
- Upgrade notes: stricter org policy, exact dependency refs, and helper tools that resolve only from PATH outside the project. (#4920, #4827, #4853, #4970, #5006)

### Breaking changes and upgrade notes

- Plain `apm audit` exits 1 on drift when a required org policy cannot be resolved, naming the cause; restore access to the org policy. (#4920)
- Any non-empty org policy now requires an `mcp.allow` entry per transitive MCP server unless it sets `mcp.trust_transitive: true`; add entries or opt in. (#4827)
- A self-defined transitive MCP server you trusted in 0.38 with `--trust-transitive-mcp` is parked and removed on your first plain 0.39 install. To keep it, run `apm approve <pkg>` and then `apm install` again; if your org policy blocks transitive servers not listed in `mcp.allow`, the policy owner must also add it there.
- **BREAKING:** Under a blocking org policy, `apm install` now refuses `manifest.scripts: deny`, `unmanaged_files.action: deny` and `dependencies.max_depth` violations; fix the named field. (#4853)
- **BREAKING:** A dependency `ref` must exactly name an origin branch or tag (prefix `refs/heads/` or `refs/tags/` if both exist), and pinned commits must be reachable; Artifactory pins are exempt. (#4970)
- Commit verdicts are recorded anew after upgrading: run each install online once before relying on offline or locked replays. (#5173)
- APM's helper tools (git, az, npm and others) and the setup scripts it runs resolve programs only from PATH outside the project; install them there. Your scripts are unaffected. (#5006, #5059)
- `apm.lock.yaml` is now parsed with libyaml; a hand-edited lockfile with nonstandard YAML may be rejected, so regenerate it with `apm install`. (#4893)
- MCP and LSP servers named or keyed `__proto__`, `constructor` or `prototype` (any case) are now refused; rename them before installing again. (#4990)
- An older or side-by-side apm sharing `APM_HOME` refuses config writes until you remove `APM_HOME/deployment-receipts/config-files`, which drops deletion protection for emptied user-created MCP and hook configs. (closes #5037, #5060)
- `apm install` keeps a journal left by an earlier apm's interrupted install and exits non-zero; restore the paths its `journal.jsonl` lists by hand. (#5117)
- Claude instructions: install-only projects keep the 0.37 `.claude/rules/` layout; compiled `AGENTS.md` keeps working. (#5394)
- Org policy still does not govern `-g` (user-scope) installs, updates and uninstalls; tracked in #3703. (#5041)

### Added

- `apm uninstall --trust-lockfile` deletes a file lacking deployment evidence only when its bytes match `apm.lock.yaml` and no receipt or render exists. (closes #4295, #4650)
- `apm deps list` shows declared MCP server counts and recorded deployment targets for installed packages. -- by @xtong629 (closes #2976, #3747)
- Installs keep a verified copy of each deployed file in the machine cache, keyed by its lockfile hash, for faster reinstalls. (#4846)

### Changed

- `apm pack --format plugin` ships one rendering per primitive and names the dropped ones; bundle installs convert packed instructions to each target's rule format. (closes #3686, #4693)
- `apm outdated` and other ref listings for public github.com dependencies run about 2x faster, with no git process per dependency. (#4960)
- Cold `apm install` fetches pinned github.com commits in-process, including token, monorepo and Windows installs, up to 2x faster; proxied or customized git setups still use git. (#5330, #5351, #5353, #5376, #5377)
- Authenticated and non-github.com installs spawn about half as many git processes and write checkouts straight from the git pack. (#5341, #5366)
- `apm install` and `apm update` reuse git config and origin ref lists within one command and verify cached checkouts without a git process per package. (#5283, #5318, #5410)
- Repeat `apm install` on an unchanged project replays the verified no-op, also on GitLab and Azure DevOps, about 3x faster at 10 packages and 6-7x at 50 than v0.38.1. (#4893, #4993, #5331, #5383)
- `apm install` uses less CPU on large projects through fewer lockfile parses and path resolutions, byte-identical libyaml lockfile writes and lighter journaling. (#4888, #5132, #5204, #5325, #5333, #5354, #5361, #5367, #5372, #5374, #5382)
- `apm audit` replays byte-copy packages from verified install records, using up to 44% less CPU on large projects; `APM_AUDIT_RECORDS=0` disables it. (#5018)

### Fixed

- Helper tools such as git installed under your home directory are now found when apm runs outside a project. (#5470)
- `apm install` now deletes a `.mcp.json` or `.claude/settings.json` it created once its last entry leaves, and omits an empty `mcp_target_servers`. (#4862)
- `apm install` and `apm uninstall` keep an empty `.mcp.json` or hook config you created, drop hook entries of undeclared dependencies, and merge hooks in full-install order. (closes #4867; #4959, #5122, #5298)
- `apm install` removes a whole Claude plugin's `enabledPlugins` entry from a harness `targets:` no longer declares; the remaining harness keeps it. (#4895)
- `apm audit --ci` now fails with `native-mcp-drift`, naming the server and config file, when you edit an MCP entry APM recorded writing. (closes #4757, #4905)
- Without `apm.lock.yaml`, `apm install` and `apm audit --ci` report MCP entries a dropped runtime target left; a re-cloned project sets old MCP write evidence aside once. (closes #4784; #4953, #5403)
- A failed `apm install` that keeps an edited MCP entry now records the new MCP entries it wrote in `apm.lock.yaml`. (#4847)
- A blocked LSP server update no longer deletes the server's OpenCode entry when the new config moves it to a socket transport. (#4885)
- `apm install --only apm --frozen` replays recorded MCP omissions without enabling MCP. -- reported by @Melivo (#5416)
- `apm install --mcp` and local-bundle installs apply a plain install's policy warnings and previews; a refused `--root` install removes directories it created. (#4991, #5094)
- `apm install --root` now checks `unmanaged_files` against the destination's org policy, also for `--mcp` installs. (closes #4983, #4985)
- Under `fetch_failure_default=warn`, `apm install` prints a one-time notice when org policy is unavailable and lifecycle scripts will run; the posture is unchanged. (closes #4913)
- `apm install --target claude` keeps Claude Code command frontmatter such as `disable-model-invocation` and `effort`; inline `hooks` stay withheld with a warning. -- by @abhishekacharya200 (closes #3067, #3748, #4910, #4932)
- A command prompt with a non-string frontmatter key (such as `1:`) is skipped with a warning naming it; the other commands still install. (#4971)
- Frontmatter errors name the key or line instead of crashing, and `apm install` prints a resolution error once and names a malformed hook event. (#5160, #5220, #5284, #5306)
- `apm init --discover` and `apm compile` explain that a root `CLAUDE.md`, `AGENTS.md` or `GEMINI.md` stays in place and is not APM content. -- by @AndresDvst (closes #3228, #3737)
- `apm install` and `apm compile` refuse to write through a symlinked, dangling or looping directory link or onto a special file, naming the link and next step. (#5174, #5186, #5295, #5306)
- After an interrupted install, `apm install` restores hook, MCP, sidecar and bundle files it changed, keeping and reporting paths you edited or failing permission checks. (closes #5009, #5038, #5039, #5051; #4982, #5016, #5042, #5053, #5098, #5110, #5153)
- Crash recovery keeps an MCP config directory whose mode you changed and a staging file you edited, restores cleaned configs and killed skill writes, and ignores other workspaces' journals. (#5115, #5131, #5401, #5409, #5440)
- An interrupted `apm compile` or install stops its lifecycle command script even when Ctrl+C or SIGTERM lands while the script is starting. (#5412)
- `apm install`, `apm approve` and other trust readers report a rejected org policy inheritance chain as a named error, not a traceback. (#4947)
- `apm approve` refuses, before writing, a package an org deny, other-store deny or dependency policy blocks, including key-only bundles and aliased `replace:` dependencies. (#4928, #5407, #5419)
- Local bundle Markdown declaring `hooks` waits for bundle key approval, and denying or revoking that approval retires its hooks in every target. (#5252, #5304)
- `apm audit`, `apm install` and `apm uninstall` keep hooks, bundle Markdown and Claude registrations consistent across relocated roots and refusals. (closes #5189, #5246, #5312, #5308)
- `skills: ["*"]` installs every skill a dependency ships, through the loose route, as documented; `["*"]` cannot be mixed with names. (#5000)
- `apm install` warns for each dependency installed as a native plugin, and a trusted Claude Code folder's first session loads its native plugin skills and hooks. (#5014, #5230)
- A parked native Claude replacement keeps and names the loose files it would replace, also under `CLAUDE_CONFIG_DIR`, and leaves no stale lock claims. (#5044, #5118, #5120, #5152)
- `apm install` warns when a Claude agent's `tools` list names no Claude Code tool, instead of silently deploying a zero-tool agent. (#5357)
- `apm install` on a fresh clone no longer fails with an empty local package path when the lockfile records a project-owned `.claude/rules` file. (#5337)
- A converged `apm install` of a project without packages no longer leaves an empty `apm_modules` directory behind. (#5175)
- `apm pack` names a native plugin installed whole as not packed, instead of refusing with a looping `apm install` hint. (#5266)
- Marketplace catalogs are read only from their registered origin; ref pins belong to the catalog, and rebinding an alias needs confirmation. (closes #5177; #4970, #5090, #5243)
- `apm install` resolves an object-form marketplace declaration under `registries.default`, and `apm update`'s alias-rebind advice runs as printed. (#5267, #5269)
- `apm install <pkg>#<ref>` changes only an object-form dependency's `ref`, and `dependencies.max_depth` accepts a dependency declared directly under another ref. (#5168, #5413)
- A branch or tag dependency installs the commit it was admitted at, even if the ref moves mid-install. (#5195)
- GHE Cloud and GitHub Enterprise Server installs keep your Git `http.sslBackend`, `sslCAInfo` and `sslCAPath`, so corporate TLS setups work on Windows. (#5391)
- `apm uninstall` keeps a file a local bundle still owns, and exits non-zero when it reports a package failure. (closes #4703, #4715)
- `apm uninstall` no longer keeps an MCP server alive for a package `apm.yml` no longer declares and nothing still needs. (#4900)
- `apm uninstall` names canvas extensions among retired kinds only when the lock records them as deployed, so a Claude-only install says hooks. (#4839)
- `apm uninstall -g` now deletes an emptied Claude `settings.json` APM created under a `CLAUDE_CONFIG_DIR` outside HOME instead of leaving `{}`. (#4955)
- `apm uninstall --trust-lockfile` fails when a safety check keeps a file and names every kept member; uninstall keeps tracking hook files it could not remove. (#4844, #4866, #4952, #5047)
- `apm uninstall` of a local dependency another package still needs re-anchors it under that package, so later installs and `--frozen` change nothing. (closes #4999, #5091, #5102; #4964, #5011, #5143, #5148, #5163, #5170)
- `apm uninstall` re-anchoring keeps a copy that links or compiled `AGENTS.md` name, restores receipts after interruption, and names stale copies or unrecorded replace rules. (closes #5058, #5097, #5133; #5141, #5142, #5149, #5198, #5217, #5228)
- `apm uninstall <bundle>` removes a local bundle's hooks, scripts and lock claims, reaches partly retired or aliased bundles, and finishes interrupted record updates. (closes #3700, #4987, #5003; #4679, #4903, #4992, #5099)
- `apm uninstall <bundle>` keeps scripts a user hook still runs, including `./x.sh`, `cd <dir> &&` and `cwd` forms, and refuses malformed `hook_files` records. (#5166, #5208, #5212, #5296)
- `apm prune` removes orphaned transitive local dependencies and their LSP entries, refuses before changing anything when it cannot finish, and keeps lockfile rows stable. (#4994, #5183, #5239, #5262, #5390)
- `apm uninstall` and `apm prune` keep an LSP server entry you edited after install, with a warning naming it. (#5350)
- `apm audit` no longer fails a JavaScript hook on the module-type `package.json` that `apm install` deploys with it. (closes #4921, #4929)
- `apm audit --ci` now checks deployed transitive Codex native plugins against `mcp.allow` under `mcp.trust_transitive: false`. (closes #4937, #4938)
- `apm audit --ci` passes after `apm install -g` when a user-root Claude hook runs only an inline command. (closes #4837, #4883)
- `apm audit --ci` allow-list advice names a runnable next step and a selector that works under `default_host`, and follows uninstall's hook-link rule. (closes #4570, #5007, #5008, #5035; #4596, #5015, #5101, #5214)
- `apm audit` prints each drifted file on one line with escaped names, names edited local bundle hooks, and replays nested and mixed-layout skills. (#5171, #5191, #5294)
- `apm uninstall` reports a failed survivor rebuild as an error and exits non-zero instead of printing `Uninstall complete`. (closes #4954, #5422)
- `apm uninstall` and `apm prune` treat case or Unicode variants of one local directory as one package; `apm install` merges older duplicate lock rows. (#5426)
- `apm prune` keeps and names a dropped local package while a remote dependency it brought in is still recorded under it. (closes #5238, #5449)
- A narrowed install that skips a runtime no longer blocks a later MCP removal from retiring the new entry after a refused edit. (#5436)
- `apm install` updates an LSP server entry whose `${CLAUDE_PLUGIN_ROOT}` package moved, instead of keeping it as a user edit. (closes #4872, #5437)
- APM keeps an emptied hook settings file it has no creation record for, and warns, instead of deleting it. (#5445)
- Two apm processes sharing `APM_HOME` no longer drop each other's config file records, so your files keep their deletion protection. (closes #5270, #5444)
- After restoring an older `apm.lock.yaml`, one `apm install` records a local skill's own deployed file instead of skipping it as unmanaged. (#5452)
- `apm install` migrates a legacy `approvals.yml` only during a full install, not while checking whether the fast path applies. (#5429)
- `apm plugin init <name>` rejects an invalid plugin name before creating the project directory, leaving nothing on disk. (closes #5404, #5464)
- `apm marketplace init --name X` with an existing `apm.yml` writes `name: X` in the `marketplace:` block instead of ignoring the flag. (closes #5405, #5465)

### Security

- Harden the package cache: `apm install` rebuilds or refuses checkouts that do not match their commit or APM-written config, and `apm audit --ci` reports a modified cache. (#4891, #4902, #5175)
- Pinned org policies are re-verified on cached reads, and a cached policy stays fresh for at most 24 hours. (#4961)
- Harden bundle and archive extraction so entry names resolve the same way on every OS and size limits are enforced. (#4976, #4978, #4979, #5017)
- Align Codex and Hermes MCP config writes with the safeguards the other MCP clients already apply. (#4986)
- Harden deploy path prefix checks; `apm install -g` deploys skills when `CLAUDE_CONFIG_DIR` is `$HOME` itself. (#5146)
- Harden link handling in hook record writes, tree copies and removal, rollback, deploy, replay and no-op installs; Windows directory junctions count as links. (#5042, #5066, #5209, #5308, #5442, #5450)
- Harden crash-recovery replay and `APM_HOME` permission checks; replayed files honor your umask, and on Windows and macOS a path with an ACL is kept and reported. (#5194, #5364, #5385, #5388, #5439)
- `pip install apm-cli` now requires GitPython 3.1.41 or later, which carries the upstream Windows fixes for CVE-2023-40590 and CVE-2024-22190. (#5010)

## [0.38.1] - 2026-11-23

### Highlights

- `apm install` now enforces org policy `manifest.content_types.allow` on the primitive kinds each package ships. (#4838)
- `apm install -g` fixes for user-root primitives, shared skill directories, context links, dropped Claude targets and `CLAUDE_CONFIG_DIR` hooks. (#4684, #4868, #4880, #4751, #4795)
- Upgrade notes: content-type policy, native plugin `.gitattributes`, merged hook entries, kept MCP entries and kept edited hooks can now fail installs or `apm audit --ci`. (#4838, #4842, #4798, #4818, #4678)

### Breaking changes and upgrade notes

- `apm install` now enforces policy `manifest.content_types.allow` against each package's primitive kinds and refuses under `block`; widen the allow list or remove the package. (#4838)
- `apm install` refuses native plugins when `.agents/plugins/.gitattributes` lets git convert their bytes; end that file with `* -text` or delete it. (#4842)
- `apm audit --ci` fails, and `apm install` warns, on merged hook entries matching a denied or unapproved package's hook with no valid ownership evidence; remove entries you did not add. (#4798)
- Without a lockfile, `apm install` retires undeclared local bundle MCP entries it can prove unchanged, and `apm audit --ci` fails on kept ones; remove or redeclare them. (closes #4801, #4818)
- `apm install` keeps edited hook files, hook scripts, canvas extensions and LSP entries, exiting 1 when one blocks new content; move it aside and rerun. (closes #4626, #4678)

### Changed

- `apm install`, `apm update` and `apm lock` parse `apm.lock.yaml` once instead of twice when nothing changed. (closes #4742, #4835)

### Fixed

- `apm install -g` records files from user-root primitives (`~/.apm/agents`) in the user lockfile, so later installs deploy source edits. (closes #3772, #4684)
- `apm install -g` retires a Claude plugin's `bin/`, plugin root and Claude registration after `claude` is dropped from `targets:`. (closes #4744, #4751)
- `apm install -g` deploys scripted hooks under an absolute `CLAUDE_CONFIG_DIR` outside HOME instead of refusing them; paths leaving that root are still refused. (closes #4772, #4795)
- The first `apm install -g` after upgrading updates an edited user-root skill when switching between targets sharing `~/.agents/skills` (Copilot, Codex). (closes #4813, #4868)
- `apm audit --ci` no longer reports drift after a clean `apm install -g` of a user-root agent that links to a context file. (closes #4832, #4880)
- `apm install --mcp` refuses a name that collides with your own `.mcp.json` entry before writing, leaving `apm.yml` and `.github/` unchanged. (#4803)
- A plain `apm install` keeps an edited output of the project's own `.apm/` primitives and exits 0, as it already does for dependency outputs. (closes #4873, #4892)
- `apm install --frozen` names the locked package it could not re-download, and why, instead of a misleading MCP-declarations error. (#4912)
- `apm uninstall` names the executable kinds it retires from a no-longer-allowed survivor, such as LSP servers or canvas extensions, instead of always saying hooks. (closes #4567, #4662)
- When `apm uninstall` keeps a dependency another package needs, every lock entry it reaches, including virtual subdirectory packages, matches what `apm install` records. (#4811, #4848, #4870)
- `apm uninstall` refuses, before changing anything, to remove a local dependency another installed package still needs, and names that package. (#4890)
- `apm install <bundle>`, `apm install --mcp` and `apm mcp install` also warn about kept MCP entries, and kept-entry warnings are accurate. (#4908)
- `apm approve` refuses a local bundle key another trust layer still denies before writing, leaving `apm.yml` and the user store unchanged. (#4934)
- `apm prune --dry-run` lists native plugins a real prune would retire, and `apm prune` exits 1 when it cannot check their approvals and policy. (#4845)
- `apm pack` in a Claude project refuses, naming `apm install`, when a shipped dependency's installed copy is missing, unless that package excludes Claude in `targets:`. (closes #4850, #4824, #4858)
- The policy docs no longer say user-scope org policy ships in 0.38; `apm install -g` still skips org policy until 0.39. (#4806)

## [0.38.0] - 2026-11-22

### Highlights

- `apm install` runs up to 3x faster on large projects and recognises its own earlier writes after a branch round trip. (#4735, #4730)
- Project-scope installs deploy Claude-format plugins whole and declare them in Claude Code and GitHub Copilot settings. (#4559)
- `--policy` enforces an explicit policy, failing closed, and org dependency policy now also gates `apm compile`, `apm run`, `apm preview`, `apm pack` and local bundles. (#4001, #4724, #4734, #4645, #4769)
- Upgrade notes: Claude instructions move to `AGENTS.md`, hook packages need `apm approve` once, and non-dotted IPv4 `http://` registry hosts are no longer private. (#4005, #4688, #4521)

### Breaking changes and upgrade notes

- Hook approvals now pin every file deployed with the hook; existing hook approvals show as changed once, so run `apm approve <pkg>` again. (#4688)
- Claude `**` and directory instructions move from `.claude/rules/` to `AGENTS.md`, imported by `CLAUDE.md`: run `apm install` then `apm compile`; hand-authored `CLAUDE.md` needs `@AGENTS.md`. (closes #3939, #4787, #4005, #4805)
- Under a blocking `dependencies.allow`, `apm install <bundle>` refuses bundles recording a disallowed package or none; install an allowed package or update the policy. (closes #4646, #4769)
- `http://` registry URLs with an integer, hex or leading-zero IPv4 host (`http://167772161/apm`) are no longer private; use `http://10.0.0.1/apm` or set `insecure: true`. (#4521)

### Added

- `apm install --policy` and `apm update --policy` enforce a local, URL or `owner/repo` policy, tighten-only with discovered policy, failing closed if it cannot load. (closes #1925, #4001)
- `APM_STRICT_HOST_CREDENTIALS=1` keeps GitHub token variables on the configured host; other `github.com` and `*.ghe.com` hosts need their own sign-in. (closes #4324, #4615)
- Root `apm.yml` `marketplaces:` resolve without registration and win over same-named registrations and stale locks; policy `marketplace.allow` restricts their origins. (closes #2903, #4006)
- `apm install <bundle>` renders bundle agents to Codex TOML in `.codex/agents/`, deriving missing descriptions and skipping agents with an empty name or body. (closes #3714, #4007, #4613)
- Private hosted `marketplace.json` catalogs added with `--name` authenticate via `APM_MARKETPLACE_TOKEN_<NAME>` (Bearer) or `APM_MARKETPLACE_USER_<NAME>` and `APM_MARKETPLACE_PASS_<NAME>` (Basic). (closes #3300, #4020)
- The CLI reference lists every deprecation with its replacement, deprecating version and removal horizon; warning text is unchanged. (closes #4019, #4035)
- The registries reference documents the enterprise publish, install and cold-CI `--frozen` workflow, verified end to end on every PR. (#4015)
- `apm compile` and `apm audit` warn when a deployed file links to a missing `apm_modules/` target, naming the file and `apm install` as the fix. (closes #3143, #4676)
- Project-scope `apm install` deploys Claude-format plugins whole to `.agents/plugins/` and declares them in Claude Code and GitHub Copilot settings. (closes #3921, #4559)
- After switching branches and back without reinstalling, `apm install` deploys a source edit to a skill directly instead of asking to move it aside. (closes #4428, #4730)

### Changed

- `apm install` and `apm update` run up to 3x faster on large projects: a no-op install of 200 packages drops from 133 to 44 seconds. (closes #4733, #4735, #4761, #4766, #4771)
- A failed or interrupted (Ctrl-C, SIGTERM) `apm install` restores every file it wrote and keeps `apm.lock.yaml` unchanged, with or without the install-time audit. (closes #4282, #4612)
- `apm install` refuses before writing anything when a managed file it would replace lacks deployment evidence, naming every such file. (closes #4381, #4652)
- `apm install` refuses a self-defined or registry MCP server that collides with a native connection or a lockfile record before writing any file. (closes #4268, #4741, #4745, #4763)
- OpenAPM native plugin activation profile Part C records a cited verdict for every catalog target; none of the 15 newly surveyed targets qualifies yet. (closes #3922, #3999)

### Fixed

- `apm install` (including `--frozen`) replays a registry package from its new registry URL when the locked hash matches; mismatches fail before extraction. (closes #4013, #4022)
- The first `apm install` after a dependency moves from git to a registry removes its stale `.apm-pin`; repeat installs change no bytes. (closes #4572, #4597)
- `apm install` with a native Claude plugin and MCP or LSP servers writes `apm.lock.yaml` once instead of committing it before MCP/LSP reconciliation. (closes #4329, #4579)
- `apm install` keeps a same-name LSP server entry you wrote, configures the other servers and exits 1, as with MCP conflicts. (closes #4628, #4654)
- `apm install` deploys an approved package that declares both hooks and LSP servers instead of failing. (closes #4658, #4680)
- `apm install --target` narrowed to fewer runtimes keeps still-declared MCP servers on the other runtimes instead of removing them. (closes #4562, #4666)
- `apm install` retires the hook files a denied package deployed even when `apm.lock.yaml` is missing; edited files stay and `apm audit --ci` reports them. (#4644)
- Without `apm.lock.yaml`, `apm install` removes an MCP entry it provably wrote and no longer deploys; unproven entries stay and `apm audit --ci` reports them. (closes #4737, #4760)
- `apm install` warns, and `apm audit --ci` fails, naming any unrecorded file at a denied or unapproved package's hook path; nothing is deleted. (#4767)
- A failed MCP or LSP configuration write during `apm install` restores the deployed files, configs and `apm.lock.yaml`; connection collisions are unchanged. (closes #4594, #4681)
- A failed lockfile write after `apm update` or `apm deps update` restores the deployed files and leaves `apm.lock.yaml` unchanged. (closes #4664, #4686)
- `apm install` replaces each deployed file atomically, so a running hook or script never reads a partially written file. (closes #4691, #4712)
- A converged `apm install` no longer rewrites identical `apm_modules/*/.apm-pin` cache markers, so a no-op install writes nothing. (closes #4790, #4794)
- `apm install` in a github.com org without a policy repository makes 4 policy requests instead of 24, saving seconds per run. (closes #4782, #4786)
- A refused `apm install --frozen` on a widened target set no longer leaves merged hook configuration (`.claude/`, `.gemini/`) on disk. (closes #4638, #4682)
- `apm install` narrowed by `--target` names each stale skill copy it keeps in an inactive target, with the command that refreshes it. (closes #4692, #4708)
- A failed `apm install` on a same-name user LSP entry leaves `apm.lock.yaml` unchanged when no other LSP server was written. (closes #4697, #4705)
- A refused native plugin registration no longer adds an empty `mcp_target_servers` field to `apm.lock.yaml`. (closes #4685, #4689)
- On macOS and Linux, backslash local paths (`.\pkg`, `..\pkg`, `~\pkg`) install like their `/` forms instead of failing with a traversal error. (closes #4699, #4707)
- `apm install` tells you to set `GITHUB_HOST` when a positional argument names an unrecognised GitHub Enterprise Server host. (closes #2775, #4665)
- `apm install --frozen` and `apm audit --ci` accept a plugin installed from a local marketplace directory or `marketplace.json` file. (closes #4639, #4655)
- `apm install --frozen` and `apm audit --ci` accept a monorepo library referenced as `./packages/lib` from the root and `../lib` from a sibling. (closes #4731, #4739)
- `apm uninstall` refuses before any change when a shared bundle's shrinking skill selection would delete an edited or unproven file. (closes #4313, #4620)
- `apm uninstall` keeps a skill-directory file another installed package still deploys, rechecking each file right before removing it. (closes #4750, #4752)
- `apm uninstall` keeps a dependency another installed package still needs, so `apm install --frozen` keeps passing. (closes #4749, #4765)
- `apm uninstall` no longer writes `apm.yml` or `.apm/` into a surviving local dependency's source directory; it validates a staged copy. (closes #4566, #4649)
- `apm uninstall` after a target change no longer deploys unrecorded files to the new target; it says to run `apm install` instead. (closes #4636, #4663)
- `apm unpack` into a project leaves `apm.lock.yaml` unchanged when it already records the unpacked files with the same content. (closes #4556, #4580)
- `apm install <bundle>` and `apm pack` apply org `dependencies.deny`, and a local bundle's canvas follows the executables gate like its hooks. (#4645)
- Reinstalling a local bundle after `apm.lock.yaml` is lost no longer leaves MCP lock state that `apm audit --ci` and `apm install --frozen` reject. (closes #4634, #4657)
- `apm pack` ships a package's root `skills/` when `.apm/` authors no skill, so the bundle carries the skills a path install deploys. (closes #4709, #4713)
- `apm pack` omits a canvas dependency the executables gate parks, naming `apm approve` or `apm policy explain`, instead of failing. (closes #4714, #4729)
- Claude hook bundles keep a nested `package.json`, so a nested ES module hook runs with its own module type. (closes #2950, #4672)
- `apm compile` checks a relative Markdown link's file path without its `#fragment` or `?query`, ending false `Referenced file not found` warnings. -- by @bodapatisaikrishna (closes #3255, #3713)
- `apm compile`, `apm run` and `apm preview` apply the org dependency policy to installed packages and prompts; under `enforcement: block` they refuse, naming blocked packages. (#4724, #4734)
- `apm audit --ci` and `apm install` accept required packages declared as explicit registry-proxy URLs (`<proxy-host>/owner/repo`) under `required-packages-deployed`. (closes #4037, #4067)
- `apm outdated` lists refs separately for dependencies that share a host and path but use different providers. (closes #4560, #4622)
- `apm marketplace list` no longer creates `~/.apm/marketplaces.json` when no marketplace is registered; only registration changes write it. (closes #4600, #4616)
- `apm pack`, `apm marketplace check` and `apm outdated` print `marketplace.outputs` list-form and output-path conflict warnings, once each. (closes #4046, #4062)
- Marketplace entries routed to a package registry install by name and replay with `apm install --frozen` from the lockfile, without a commit or the catalog. (closes #4009, #4017)
- A rebound marketplace refusal under `apm install -g` prints runnable re-record steps instead of telling you to restore `~/.apm/apm.lock.yaml` from version control. (#4555)
- The marketplace docs explain that a bare `owner/repo` plugin on a `*.ghe.com` marketplace needs `GITHUB_HOST` set to that host; `default_host:` does not admit it. (closes #3970, #4656)
- On Windows, a policy cache write that overlaps a concurrent cache read no longer leaves the cached org policy unusable. (closes #4601, #4643)
- Git credential-helper tokens up to 16384 characters, such as enterprise IdP tokens from Git Credential Manager, now authenticate instead of failing as "no credential". (closes #4391, #4587)
- `apm runtime setup codex` retries transient GitHub API failures instead of failing on the first one. (#4573)
- An HTTP lifecycle script that finishes late logs to the `scripts.log` of the APM home it fired under, not a later one. (closes #4706, #4717)

### Security

- Release CI refuses to publish a `v*` tag whose commit is not on `main` or a `release/*` branch, and fails closed when it cannot check. (closes #3778, #4568)

## [0.37.0] - 2026-11-21

### Highlights

- 0.37 writes lockfile version 4 (security hardening). APM 0.36.1 and older refuse v4 lockfiles, so upgrade every machine and CI runner together. (#4026)
- **BREAKING:** Copilot project MCP servers move to a root `.mcp.json` shared with Claude Code. (#3875)
- `apm approve` pins each package's hooks, MCP servers and native plugins to their content. (#3918)
- Marketplace installs replay from the lockfile and fail closed on rebound aliases and cross-repo `*.ghe.com` sources. (#3915, #3917, #3923)
- `apm install -g --target claude` installs Claude plugins natively, with MCP, LSP and `bin/` under one approval; non-interactive runs also need `--trust-bin`. (#3290)

### Breaking changes and upgrade notes

- **BREAKING:** `copilot` project MCP servers move to root `.mcp.json`, shared with Claude Code (which ignores `tools` allow-lists); run `apm install`, review static `env:`, commit. (#3875)
- **BREAKING:** `apm audit --ci` fails MCP servers the lockfile admits but `apm.yml` does not approve; replace `--trust-transitive-mcp` with `apm approve <pkg>` and commit `apm.yml`. (#3918)
- **BREAKING:** Hostless `dependencies.require` entries match only the default host; host-qualify others, or `enforcement: block` fails `apm install` and `apm audit --ci`. (closes #3993, #4008)
- `apm install` writes `lockfile_version: "4"`, which older APM refuses; move CI to APM 0.37 before committing it. (closes #4000, #4026)
- Replace the deprecated `vscode` target with `copilot`; VS Code Local mode no longer gets MCP servers, and `vscode` lockfiles still install. (#3875)
- Replace singular `target:` with the `targets:` value its warning prints, and delete the ignored `compilation.target`. (#3801, #3875)
- Remove the deprecated `auto-integrate` config key; it never had an effect. (#3865)
- With `default_host:` in `apm.yml`, shorthand dependencies resolve against it; write `github.com/owner/repo` for GitHub packages. (#3865)
- Diamond dependencies deploy each skill only to its own declaration's harnesses; older lockfiles fail `--frozen` until you run `apm install` and commit. (#3769)
- `mcp.transport.allow` checks the transport APM writes; registry servers on a disallowed or unresolvable transport are blocked, so set `transport:` or update the policy. (#3788)
- Non-default-port dependencies are keyed `host:8443/owner/repo` and no longer merge with the default port; re-approve their executables with `apm approve`. (#3932)
- Pinned approvals in `apm.yml` need APM 0.37 or later on every machine; older clients reject them and fail closed. (#3918)
- `hooks: true` and `mcp: true` approvals still deploy but warn; run `apm approve <pkg>` to pin them to content. (#3918)
- `apm lifecycle test --execute` fires only what an install would; run `apm lifecycle trust` for project scripts. `APM_NO_SCRIPTS` and org `deny_all` apply. (#3988)
- After `apm install -g --target claude` moves to native Claude plugins, reinstall older loose Claude hooks after `apm uninstall -g <package>`. (closes #3181, #3191, #3290)
- `apm install --frozen` fails before deploying on any edited deployed file; delete the files, rerun `apm install`, commit. (closes #3994, #4004)
- `PROXY_REGISTRY_ONLY=1` also refuses MCP registries and marketplace catalogs the proxy cannot serve; set `MCP_REGISTRY_URL` to a proxied registry. (closes #3994, #4004)
- Cleanup deletes only files a receipt or the locked render proves APM wrote; others, such as old hook `package.json` sidecars, are named for you to delete. (closes #3701, #4049)
- After upgrading, `apm uninstall` needs deployment evidence per file; without it, it changes nothing and names each file (see the uninstall reference if the source is unreachable). (#3701)
- `apm install` keeps a managed file it cannot prove it deployed, names it and exits 1. (#4382)
- In CI, `apm install` with a committed lockfile verifies it like `--frozen`; pass `--no-frozen` to opt out. (#4509)
- **Coming in 0.38:** CLI contract changes to exit codes, stderr routing and locally-authored files at a dependency's path; details in the 0.38 notes. (#3983)

### Added

- Codex installs `targets: [codex]` packages at their real version with root `skills/` and `.mcp.json`; `apm pack` writes `.codex-plugin/plugin.json`. (closes #3077, #3906)
- OpenAPM v0.1 adds the native plugin activation profile (`req-na-001`-`007`). (closes #3919, #3929)
- `apm approve` lists what each package runs and pins MCP servers, hook files and native plugins to their content; changed content waits for re-approval. (#3918)
- `targets:` on `dependencies.mcp` entries limits which targets get each server. (closes #2606, #3989)

### Changed

- Azure DevOps installs report success or HTTP 401 to your Git credential helper; `ADO_APM_PAT` and `az` tokens are never reported. (#3765, #3818)
- OpenAPM v0.1 adopts amendments 0.1.61-0.1.63 (`vscode` alias, `hermes` and `grok-bot` targets, stricter-wins `fetch_failure`, per-file `.mcp.json` ownership). (#3851, #3865, #3875, #3888, #3905)
- Docs are rebuilt around the agent supply chain, old URLs redirect, and they state which hosts receive `GITHUB_APM_PAT`. (#3996, #4092, #4371)
- `apm install --refresh`, `apm update`, `apm marketplace update`, `apm deps update` and `apm lock --update` revalidate marketplace catalogs and fail rather than use stale data. (#3910, #3988)
- `apm install` upgrades pre-0.37 projects automatically: unedited files re-render once, edited files are kept and named, and a blocked upgrade exits 1. (#4398, #4504)
- `apm unpack` applies org policy and integrity checks like `apm install <bundle>` and records deployed files in an APM project. (closes #4080, #4157)
- User-scope (`-g`) policy comes from `$APM_HOME/apm.yml`, never from a git remote; `apm policy status -g` shows the source. (#4158)
- Remedies never suggest `--force`, `--no-policy`, `APM_POLICY_DISABLE` or editing `apm.lock.yaml`; policy refusals say nothing changed and point to `apm policy status`. (#4424, #4500)
- `apm audit --format json` adds a structured `remediation` to failing CI checks, and a failed install replay is reported once under `drift`. (#4143, #4424)
- Each command writes `apm.lock.yaml` at most once, and `apm compile` refuses a lockfile from a newer APM before changing files. (closes #4086, #4255)
- `apm lock export` identifies GitHub packages as `pkg:github/<owner>/<repo>@<commit>`, with subpaths and labelled lock hashes. (closes #3994, #4004)
- `apm init --apply` implies `--discover`, and `apm plugin init` scaffolds a commented `license:` line. (closes #3994, #4004)
- ASCII tables and panels, full names in `apm marketplace browse`, clearer `--frozen` help, no `apm run` in `apm --help`, and a semver-range hint for unpinned dependencies. (closes #3994, #4004)
- Faster CLI startup: commands and GitPython load only when needed (`apm --help` imports 332 modules instead of 767). (closes #4118, #4150)

### Removed

- **BREAKING:** `apm init --plugin` and `apm init --marketplace` exit 2 and print the replacement: `apm plugin init` (now with `--version`, `--author`, `--description`) or `apm marketplace init`. (closes #4073, #4074)
- The unused `marketplace-authoring` experimental flag; marketplace authoring has been GA since 0.11. (closes #3994, #4004)

### Fixed

- Install, lockfile and manifests: 24 fixes, including a failed multi-package install integrating nothing, a symlinked `apm.lock.yaml` refused before deploying, and 0.36-era edits staying proven. (#3989, #4255, #4424)
- Audit and `--frozen`: 23 fixes, including one verdict on locked content hashes, blocked or interrupted installs restoring deployed files, and stale `apm_modules` copies no longer failing a lock. (#3989, #4255, #4271)
- Local bundles and `apm pack`: 32 fixes, including pack refusing credential files and packing `.agents/skills/`, and `apm approve --pending` listing parked bundle executables with their key. (#4217, #4283, #4339)
- Marketplace: 20 fixes, including locked dependencies replaying without the catalog, refusing a plugin whose ref changed since install, and `apm update` re-verifying recorded provenance. (#3915, #4338, #4416)
- MCP and LSP: 36 fixes, including the `.mcp.json` move never stranding APM entries, config rewrites keeping their formatting, and repeated warnings printing once. (#3909, #4405, #4530)
- Executables, `apm approve` and `apm deny`: 24 fixes, including `replace:` dependencies (by @MohammedAlkindi), org-denied hooks reported as denied, and `--frozen` agreeing with `audit --ci` on hook pins. (#3742, #4055, #4272)
- Org policy and proxy: 26 fixes, including denied dependencies refused before any fetch, cached policy verified and applied offline, and exact release tags in `require_pinned_constraint` (by @MohammedAlkindi). (#3775, #4315, #4464, #4534)
- Uninstall, prune and cleanup: 17 fixes, including uninstall keeping your own files in a removed skill directory and every command listing each path it deletes. (#4217, #4255)
- Targets and compile: 20 fixes, including Kiro agents with current tool IDs, `targets: [vscode]` dependencies in `copilot` projects, and `--target antigravity` skill paths. (#3864, #3947, #3992)
- Auth and credentials: 5 fixes, including inaccessible-repository errors naming the host and credential sources tried, never their values, and redacted registry tokens. (#4217, #4240)
- Windows and terminal output: 13 fixes, including `apm self-update` under PowerShell 7, deep project paths, and non-ASCII paths printed as ASCII escapes. (#3931, #4425, #4487)

### Security

- For dependencies resolved through a registry proxy, prefer pinning to a full commit SHA over a movable tag. (#3777)
- `apm install -g`, `apm install -g <bundle>` and global `apm uninstall` apply `executables` approvals only from `~/.apm/apm.yml`. (#3986, #3989)
- `apm install`, `apm update` and `apm audit --ci` retire or report executables once `apm deny` or a removed approval gates them, including those recorded while the gate was off. (closes #3944, #3958, #3990, #3991, #3988, #3989)
- `apm approve` and `apm deny` match package names exactly and refuse ambiguous names. (#3988)
- `*.ghe.com` marketplaces refuse bare cross-repo sources, rebound aliases fail closed, and cold installs keep the locked commit. (closes #3912, #3913, #3917, #3923, #3937, #3942, #3945, #3952, #3959, #3961, #3988, #3989)
- `apm pack` builds plugin MCP servers from authored sources only, so packs carry no install-resolved credentials. (closes #3966, #3988)
- Local bundles drop revoked, denied or repacked MCP servers on reinstall, and `apm audit --ci` applies org MCP policy to every locked server. (closes #3956, #3988, #3989)
- Trust and integrity consistency hardening. (#4051, #4061)

The full list of 0.37.0 fixes is in the [closed 0.37.0 milestone issues](https://github.com/microsoft/apm/milestone/19?closed=1) and the closing references of [#4424](https://github.com/microsoft/apm/pull/4424).

## [0.36.1] - 2026-11-18

### Highlights

- Azure DevOps installs fall back to your Git credential helper on every path. (#3790)
- Remote MCP servers keep their native transport per harness, and older APM-written entries heal on the next install. (#3789, #3807)
- `COPILOT_HOME` now applies to all Copilot CLI user files. (#3782)

### Breaking changes and upgrade notes

- Lockfiles from 0.36.0 with diamond `skills:`/`targets:` selections fail `apm install --frozen` until you run `apm install` and commit `apm.lock.yaml`. (#3786)

### Changed

- `apm init --plugin` and `apm plugin init` no longer default the license to MIT. (#3799)

### Fixed

- Azure DevOps installs, clones, downloads, org policy and marketplace reads use one chain: `ADO_APM_PAT`, `az`, then your Git credential helper; `az` errors show the real reason. Not yet verified against a live Azure DevOps organization. (closes #3752, #3753, #3758, #3790)
- GitHub org policy discovery uses `GITHUB_APM_PAT_<ORG>` and the same fallback chain as installs. (#3790)
- Diamond dependencies with different `skills:` or `targets:` deploy and lock the union of every declaration. -- by @azevedo-luis (#3786)
- Repository names ending in `g`, `i`, `t` or `.`, such as `git/git`, install again. -- by @goranai (#3767)
- `apm install -g --target copilot` honors `COPILOT_HOME`; relative `COPILOT_HOME`, `CODEX_HOME`, `CLAUDE_CONFIG_DIR` and `HERMES_HOME` values fail clearly. (#3782)
- `apm uninstall` keeps a surviving package's `skills:` selection instead of redeploying all its skills. (#3784)
- `apm install --target opencode` writes LSP servers to `opencode.json`, and installs stop before writing when no target supports LSP. -- by @gideruette (#3730)
- Registry installs and `apm publish` follow redirects only within the configured registry origin. -- reported by @ashky23 (closes #3726, #3785)
- Remote MCP transports render per harness (SSE stays SSE; unsupported SSE is skipped with a warning), and `apm mcp show` prints the real transport. (#3789)
- `compilation.target` policy checks the targets a project actually selects, including `targets:`, CSV values and aliases. -- tests from #3739 by @MohammedAlkindi (#3774)
- `apm audit --ci` from `~/.apm` no longer fails after `apm update -g` when the user manifest has no packages. (#3797)
- `apm audit --ci` and `apm uninstall` respect the recorded `--legacy-skill-paths` layout. (#3793)
- `apm install` rejects `target: intellij` and `target: copilot-app` before writing anything. (#3791)
- `apm install -g` adopts APM's own converted agents instead of reporting them as skipped. -- by @MohammedAlkindi (closes #3722, #3743)
- Hermes MCP config keeps `cwd`, `transport: sse` and extra keys such as `timeout`. -- with @Parth-Vasave (#3807)

## [0.36.0] - 2026-11-17

### Highlights

- `apm export-patch` turns your local edits to managed files into upstream patches. -- by @edenfunf (#2162)
- `apm install --frozen` verifies every deployed file against its locked hash. (#3672)
- Marketplaces can be declared in the user manifest, served per audience, or registered from a local `apm.yml`. (#3610, #3628, #3367)
- Dependency policy can match hosts, and GitLab policies inherit from ancestor groups. (#3606, #2933)

### Breaking changes and upgrade notes

- **BREAKING:** Python 3.11+ is required for pip, pipx and uv installs; standalone binaries are unaffected. (closes #3562, #3589)
- **BREAKING:** `apm install --frozen` fails when a deployed file differs from its locked hash; export edits with `apm export-patch`, then run `apm install` and commit. (closes #3654, #3672)
- **BREAKING:** Hook filenames no longer route hooks to targets; declare the target in a package `apm.yml` or narrow with `targets:`. (#3613)
- **BREAKING:** Policy patterns whose first segment has a dot are hosts; rewrite `my.group/**` as `gitlab.com/my.group/**`. (#3606)
- Transitive MCP servers with their own registry or overlays need `--trust-transitive-mcp` on each run. (#3716)
- `ARTIFACTORY_APM_TOKEN` is sent only with `PROXY_REGISTRY_URL`; set `PROXY_REGISTRY_URL` and `PROXY_REGISTRY_TOKEN`. (#3716)

### Added

- `apm export-patch` writes one `git apply`-ready patch per package. -- by @edenfunf (#2162)
- `apm view --file PATH` shows which package deployed a file and whether it still matches. (#3608)
- Marketplaces listed in the user manifest are registered by `apm install -g` on every machine. (#3610)
- `apm marketplace add --path` registers a catalog stored anywhere in a marketplace repository. (#3628)
- `apm marketplace add ./apm.yml` registers a local manifest as a live marketplace. -- by @Nadeesha-D-Shalom (#3367)
- `apm marketplace package add/set --category` sets a package's category. -- by @WilliamK112 (#2637)
- Dependency policy patterns can name a host, such as `github.com/example-org/**`. (#3606)
- GitLab policy discovery merges `apm-policy` from every ancestor group. -- by @rrazvd (#2933)
- Subdirectory installs carry the repository's licence files, recorded under `carried_licenses`. (#3646)
- `apm compile` fires a `pre-compile` lifecycle event. -- by @Ryangr0 (#3596)
- `apm init --yes` accepts `--name`, `--description`, `--version` and `--author`. -- by @atulya-singh (#2231)
- `github.com` installs work behind TLS-inspecting proxies, with `--auth-first` to skip the anonymous attempt. -- by @rgarciapariente (#2999)
- OpenCode targets use the OpenCode 2 `mcp.servers` layout when `opencode.json` already does. -- by @RamsesJM (#3414)

### Changed

- Copilot hook events with a Claude equivalent are written to `.claude/settings.json` under the Claude name. (#3613)
- Linux binaries need glibc 2.28 instead of 2.38 (RHEL 8, Debian 10, Ubuntu 20.04 and newer). -- by @eraow (#3553, #3708)
- Cursor rules use `alwaysApply: true` for `applyTo: **`. -- by @WilliamK112 (#2030)
- `apm mcp install --help` lists its forwarded install options. (#3633)
- `apm compile` places scoped instructions about 41x faster on large projects. -- by @sekosen (#3379)
- Public `github.com` subdirectory packages validate through `raw.githubusercontent.com`, saving REST quota. -- by @ShaoLOWu (#3348)
- `apm install --mcp NAME` without a match names the searched registry and how to choose another. -- by @VedanthB (#2803)
- `apm install` fails when a same-name MCP server differs in a JSON-config target, keeping your entry. (#3709)
- `apm install <bundle>` without `--target` deploys only to the targets declared in `apm.yml`. (#3709)
- `apm uninstall` without `apm.lock.yaml` no longer removes skill directories. (#3716)
- `APM_POLICY_DISABLE` accepts only `1`. (#3716)
- The README and quickstart show how to teach your agent APM with `apm-guide`. (#3776)

### Removed

- The unpublished Dev Container Feature; the install guide shows installer and pip recipes instead. (#3642)

### Fixed

- `APM_HOME` is the single root for all APM user state. -- by @WilliamK112 (#3614, #3707)
- `content_hash` matches on every OS for packages with symlinks or `.gitattributes` line endings, so `--frozen` works across platforms. -- reported by @vlsi (#3545, #3599, #3603, #3673)
- Git output no longer crashes APM on non-UTF-8 Windows locales. -- thanks @Bortlesboat (#3626)
- Fresh clones and CI runners keep or update committed skills that match the locked version. (#3564, #3638)
- Local package dependencies and re-pinned Git children resolve in the same run. -- by @adityaanikam (#3571)
- Private monorepo `git:` + `path:` dependencies work again on Git older than 2.36. -- thanks @jiteshjadav-rogers (#3602)
- SSH dependencies on non-GitHub hosts fill the Git cache over SSH. (#3640)
- Rejected registry proxy archives are reported instead of a later 404. -- by @MohammedAlkindi (#3375)
- Stable semver ranges no longer resolve to pre-releases. -- approach from #3469 by @xubenqiang (#3601)
- `require_pinned_constraint` judges the constraint as declared in `apm.yml`. -- by @Kaustubh1235 (#3652)
- Marketplace `sha` pins win over `ref`, and malformed SHAs are rejected. -- by @abhishekacharya200 (#3534)
- `apm install DIR` installs an APM package with a root `plugin.json` as a local dependency. -- approach from #3447 by @xubenqiang (#3604)
- Re-downloaded Claude marketplace plugins record a matching `content_hash`. -- by @McNultyyy (#2627)
- Failed installs list untracked harness files and how to recover. (#3641)
- Auto-created `apm.yml` no longer copies your Git `user.name` as `author`. (#3630)
- `apm install --target claude` keeps `${VAR}` references in `.mcp.json`. -- by @Aaryan-Dadu (#3377)
- `apm install -g` writes POSIX hook commands as `$HOME/...`. -- by @Bronyal-lzx (#2944)
- Codex hooks are written as typed `command` handlers. -- by @Parth-Vasave (#3385)
- Codex agents' package-relative links point at the installed files. -- reported by @hcoona (#3611)
- Codex warns when an agent's `model` is a Claude alias. -- from #3481 by @xubenqiang (#3650)
- `CODEX_HOME` is honored for Codex `AGENTS.md`, agents and hooks. -- by @xubenqiang (#3491, #3653)
- `apm install -g` for Cursor deploys instructions as `~/.cursor/rules/*.mdc`. -- by @yahavi (#2506)
- `apm deps tree`, `apm deps list` and `apm prune` handle subdirectory packages from one repository correctly. -- reproduction by @maro114510 (#3537, #3612)
- `apm audit --ci` reports no false drift on Claude hook files when root `.apm/` holds only hooks. -- by @nefayran (#3600)
- `apm pack` writes the `apm.yml` version into every `plugin.json`. -- by @abhishekacharya200 (#3408)
- TLS failure hints match the selected trust mode. -- by @aryansk (#2602)
- HTTP lifecycle scripts keep the direct connection when only `NO_PROXY` is set. -- by @bodapatisaikrishna (#3575)
- `apm --help` no longer truncates command summaries at 80 columns. (#3643, #3651)
- `apm export-patch` works for subdirectory and Claude plugin packages, and `apm view --file` accepts paths through symlinked directories. (#3672)
- A symlinked `apm.lock.yaml` is refused, and `--frozen` keeps rows for removed dependencies and replays proxy-only lockfiles offline. (#3672)
- Stale cleanup deletes only hash-matching files, removed MCP servers and hooks are cleaned from shared configs, and `apm compile` keeps hand-authored nested `AGENTS.md`. (#3672)
- Targeted installs, `apm prune` and `apm uninstall` keep dependencies another package still needs. (#3672)
- `apm audit --ci` replays local packages like install, removing false drift. (#3672)
- `apm mcp install` exits non-zero on failure, and `apm pack` bundles referenced hook scripts. (#3672)
- The policy docs state that org policy governs project installs only. (#3672)
- `apm install` no longer rewrites a JSONC MCP config from scratch, which dropped your servers; MCP configs are written atomically. (#3709)
- `apm install` no longer overwrites a same-name user rule, and `apm uninstall` without a lockfile keeps user files. (#3709)
- `apm uninstall X` removes every declaration of `X`, and `apm install --dev X` moves it instead of duplicating it. (#3709)
- SIGTERM rolls back an install like Ctrl+C. (#3709)
- `apm approve` takes effect for `github.com` dependencies and keeps `apm.yml` comments and order. (#3709)
- `apm view -g --file` works for every target, and errors name an obstructed path instead of raw errno text. (#3709)
- Bundle installs for Codex, Gemini and OpenCode pass `apm audit --ci`, and Markdown agents are skipped for Codex with a warning. (closes #3705, #3706, #3717)

### Security

- Credentials are sent only to their configured origin and dropped on cross-origin redirects. (#3716)
- Deployment refuses symlinked primitive directories, destination files and config files. (#3716)
- `apm install <bundle>` deploys only under target primitive directories, and bundle hooks follow the executables gate. (#3716)
- The executables gate covers package-declared MCP and LSP servers in any identity spelling. (#3716)
- A full-SHA manifest pin wins over the commit recorded in `apm.lock.yaml`. (#3716)
- Copilot-family MCP configs outside the project are written owner-only. (#3716)
- `executables.deny_all` suppresses lifecycle scripts as documented; `pre-compile` lifecycle blocks need fresh trust. -- by @Ryangr0 (#3596)

## [0.35.1] - 2026-11-11

### Changed

- APM-owned software, agent primitives, code examples and OpenAPM are now licensed under Apache-2.0, with general documentation under CC-BY-4.0; historical MIT and third-party notices are preserved. Redistributors should review the new terms and retain notices when updating; earlier MIT releases are unchanged. (#3487)
- `MAINTAINERS.md` now lists the project maintainers, replacing the duplicate `AUTHORS` file; contributor credit moves to `CONTRIBUTING.md` and governance approval remits are unchanged. (#3489)

### Fixed

- `apm install` now stops before stale-file cleanup and lockfile replacement when missing local receipts block a skill deployment, so cold `--frozen` replay with overlapping dependencies keeps the refused files and the prior lock contents. Move conflicting files aside before retrying, or use `--force` only to overwrite them intentionally. -- with credit to @TyceHerrman (#3440, #3490)
- `apm install` deploys a skill into a pre-existing empty (or nested-empty) skill directory and records it in `apm.lock.yaml`, instead of reporting success while skipping it; directories holding any file or symlink are still treated as unmanaged content. -- by @MohammedAlkindi (#3449)
- `apm install` refuses an unmatched `skills:` selection before writing any of that dependency's primitives, so the failed install no longer rewrites its instructions or other deployed files. (#3538)
- `apm install PKG` and `apm install -g PKG` now remove dependencies the named package no longer declares, and nothing else installed needs, from `apm.lock.yaml`, `apm_modules/` and deployed files; unrelated packages' lock entries are untouched and shared dependencies are kept. (#3528)
- `apm install --frozen` now deploys the locked release for Git-semver dependencies already in `apm_modules` (such as `owner/repo/packages/pkg#^1.0.0`), and repeat installs keep `constraint`, `resolved_tag` and `resolved_ref` instead of recording the raw range. (#3527)
- Unchanged `apm install` no longer rewrites `generated_at` in a committed v2 or v3 `apm.lock.yaml` when a SHA-pinned dependency carries `resolved_tag`; changed refs still update the lock. (#3536)
- `apm lock`, `apm install` and other lockfile writers now fail with an error naming the link and its target when `apm.lock.yaml` is a symlink, instead of silently replacing the link with a regular file; the link and target are left unchanged. (#3532)
- `apm install` and `apm compile` create a new `apm.lock.yaml` and compiled outputs such as `AGENTS.md` with umask-derived permissions (`-rw-r--r--` under umask 022) instead of owner-only `0600`; existing files keep their mode and secret-bearing configs stay `0600`. (#3547)
- `apm install -g` into one Claude profile (`CLAUDE_CONFIG_DIR`) or Hermes home (`HERMES_HOME`) no longer deletes files deployed to another profile through the shared user lockfile; stale-file cleanup is limited to the selected root. -- by @xronos-i-am (#3424)
- `apm uninstall -g` under a Claude profile (`CLAUDE_CONFIG_DIR`) removes the package's files and lockfile rows only from that profile instead of deleting the default profile's files; a package another profile still uses stays in `~/.apm/apm.yml` until it is uninstalled from every profile. (#3555)
- `apm install` and `apm install -g` no longer fail with "installation binding does not match" after a reboot or remount changes only the root's device number on Linux (btrfs subvolumes) and macOS; the receipt is rebound when inode, path, installation identity and recorded creation time still match, and recreated roots stay rejected. -- by @TyceHerrman (#3439)
- Antigravity rules now follow Antigravity's documented schema: multi-pattern `applyTo` becomes one quoted comma-separated `globs` string instead of a list Antigravity rejects, and instructions without `applyTo` get `trigger: always_on` so Antigravity no longer discards them. Affected `.agents/rules/*.md` files and their lockfile hashes update on the next non-frozen `apm install`; OpenAPM `req-tg-005` is amended to match. (#3546)
- A timed-out HTTP lifecycle hook whose response arrives during the post-abort grace window now closes that response instead of leaking its connection; the deadline error log is unchanged. (#3548)
- `apm mcp search` and `apm mcp show` now display the server version from MCP Registry v0.1 records (top-level `server.version`) instead of `--` / `Unknown`; legacy `version_detail` records render as before. (#3549)
- A warm-cache `apm install --frozen` keeps a Codex compatibility dependency's locked full commit as its source pin instead of the `cached` sentinel that native admission rejected; caches without a full locked commit still fail closed. -- by @abhishekacharya200 (#3407)
- `apm deps tree` places transitive dependencies under the declaring package when sibling subdirectory packages from one repository share a parent, instead of listing them as `could not place in tree`; `apm deps why` names subdirectory parents by their full path. (#3537)
- MCP Registry OCI packages whose `runtimeArguments` carry only Docker options now render `docker run -i --rm <options> <image> <args>` for Codex, Copilot, Gemini and VS Code instead of an argv Docker rejects or an empty VS Code entry; explicit `run` and empty arguments render unchanged. -- by @abhishekacharya200 (#3405)
- `apm lock`, `apm install` and other lockfile writers now fail with an error naming the link and its target when `apm.lock.yaml` is a symlink, instead of silently replacing the link with a regular file; the link and target are left unchanged. (#3532)
- Unchanged `apm install` no longer rewrites `generated_at` in a committed v2 or v3 `apm.lock.yaml` when a SHA-pinned dependency carries `resolved_tag`; changed refs still update the lock. (#3536)
- `apm install` deploys a skill into a pre-existing empty (or nested-empty) skill directory and records it in `apm.lock.yaml`, instead of reporting success while skipping it; directories holding any file or symlink are still treated as unmanaged content. -- by @MohammedAlkindi (#3449)
- `apm audit --ci` cold replay now fetches `git@` and `ssh://` dependencies over SSH, matching `apm install`, so private SSH-only packages no longer need `APM_GIT_PROTOCOL=ssh` for audit. HTTPS and shorthand selection and the strict no-fallback default are unchanged. (#PR)
- `apm audit --ci` cold replay now fetches `git@` and `ssh://` dependencies over SSH, matching `apm install`, so private SSH-only packages no longer need `APM_GIT_PROTOCOL=ssh` for audit. HTTPS and shorthand selection and the strict no-fallback default are unchanged. (#3531)
- A zero or negative lifecycle script `timeoutSec` or `timeout` now falls back to the per-type default (30s command, 10s http) with a warning naming the script, so both spellings behave the same. (#3544)
- `install.ps1` now prints the full output of a failed staged-binary `--version` check, so Windows PowerShell 5.1 users see the whole Python traceback instead of only its first line. (#3533)
- `apm install PKG` and `apm install -g PKG` now remove dependencies the named package no longer declares, and nothing else installed needs, from `apm.lock.yaml`, `apm_modules/` and deployed files; unrelated packages' lock entries are untouched and shared dependencies are kept. (#3528)
- `apm install` refuses an unmatched `skills:` selection before writing any of that dependency's primitives, so the failed install no longer rewrites its instructions or other deployed files. (#3538)
- `apm install --frozen` now deploys the locked release for Git-semver dependencies already in `apm_modules` (such as `owner/repo/packages/pkg#^1.0.0`), and repeat installs keep `constraint`, `resolved_tag` and `resolved_ref` instead of recording the raw range. (#3527)
- On Windows, `apm install` and `apm update` no longer fail when a scanner or indexer briefly holds a staged package during activation (`WinError 5`/`32`): the activation rename and its restore now retry with bounded backoff, while persistent denials still fail with the original error and recovery data preserved. (#3530)
- The uncached Git fallback pins `core.autocrlf=false` on both its working-tree clone and the checkout that follows, so a host whose gitconfig sets `core.autocrlf=true` no longer materializes CRLF bytes and then fails `apm install` with "Your local changes would be overwritten by checkout" when the locked commit differs from the branch head. -- by @abhishekacharya200 (#3409)
- Registry-only mode (`PROXY_REGISTRY_ONLY`) no longer contacts the upstream host to enumerate refs or versions, while exact tags and locked resolutions still install through the proxy. Semver ranges and `apm view <pkg> versions` now fail with an actionable error, and `apm outdated` reports git dependencies as unknown with the remedy. -- by @pearlatvg (#3471)
- Repeated `apm compile` runs on unchanged sources now keep the same placement: `AGENTS.md`, `CLAUDE.md` and `GEMINI.md` files written by an earlier compile (marked as APM-generated) no longer count as `applyTo` matches. Previously, sparse subtrees could switch to root-inline placement and show a permanent orphan warning for the compiler's own output. (#3539)
- `apm audit --ci` cold replay now fetches `git@` and `ssh://` dependencies over SSH, matching `apm install`, so private SSH-only packages no longer need `APM_GIT_PROTOCOL=ssh` for audit. HTTPS and shorthand selection and the strict no-fallback default are unchanged. (#3531)
- `apm audit` recognizes GitHub Copilot's documented `sessionStart` prompt hook (`"type": "prompt"`) and scans its `prompt` text instead of failing with incomplete coverage; prompt handlers on other Copilot events, unknown handler types and non-string prompts still fail closed. (#3542)
- Self-defined MCP servers whose names contain a slash, such as `com.example/server`, now keep their declared name as the config key in every target instead of colliding on the final segment; registry, `@scope/name` and plain names are unchanged. An older truncated entry is replaced only when APM's ownership records prove it wrote it; otherwise it is left in place. -- by @bodapatisaikrishna (#3493)
- Claude plugin `.mcp.json` files in the flat top-level server-map shape (as in `linear`, `github` and `playwright` from `anthropics/claude-plugins-official`) now install their MCP servers like the `{"mcpServers": {...}}` shape; a plugin MCP file with no usable server now warns, naming the file, instead of being silently ignored. (#3541)
- MCP servers declared by a Claude plugin installed from a local path (`.mcp.json` or `plugin.json` `mcpServers`) now deploy to the selected targets like the same plugin installed from git, with the same policy, lockfile ownership and uninstall cleanup. APM warns instead of silently dropping them when the plugin's synthesized manifest is missing. (#3540)
- MCP Registry OCI packages whose `runtimeArguments` carry only Docker options now render `docker run -i --rm <options> <image> <args>` for Codex, Copilot, Gemini and VS Code instead of an argv Docker rejects or an empty VS Code entry; explicit `run` and empty arguments render unchanged. -- by @abhishekacharya200 (#3405)
- `apm mcp search` and `apm mcp show` now display the server version from MCP Registry v0.1 records (top-level `server.version`) instead of `--` / `Unknown`; legacy `version_detail` records render as before. (#3549)
- Codex compatibility bundles install again with current Codex releases: native registration now requires Codex CLI 0.163.0 or later instead of exactly 0.163.0. Older or unrecognized versions are refused with the minimum named, and unexpected app-server responses still fail before any native write. (#3529)
- Codex project-scope stdio MCP `env` values declared as `KEY: ${KEY}` or `KEY: ${env:KEY}` are written as `env_vars` in `.codex/config.toml` instead of resolved secrets, with a names-only warning for other references -- by @abhishekacharya200 (#3406)
- A warm-cache `apm install --frozen` keeps a Codex compatibility dependency's locked full commit as its source pin instead of the `cached` sentinel that native admission rejected; caches without a full locked commit still fail closed. -- by @abhishekacharya200 (#3407)
- `apm marketplace check` accepts a `ref` that is a full 40-character commit SHA when the remote serves that commit, matching `apm pack`, instead of failing with `Ref '<sha>' not found`; unreachable commits and abbreviated SHAs fail with an actionable message, and tag and branch refs are unchanged. (#3543)
- A zero or negative lifecycle script `timeoutSec` or `timeout` now falls back to the per-type default (30s command, 10s http) with a warning naming the script, so both spellings behave the same. (#3544)
- A timed-out HTTP lifecycle hook whose response arrives during the post-abort grace window now closes that response instead of leaking its connection; the deadline error log is unchanged. (#3548)
- `install.ps1` now prints the full output of a failed staged-binary `--version` check, so Windows PowerShell 5.1 users see the whole Python traceback instead of only its first line. (#3533)
- Scoop install instructions in the README, docs and `apm-usage` skill now use Scoop's default `main` bucket instead of the dead `microsoft/scoop-apm` bucket. (#3517)
- Prompt authoring, `copilot` target and packaged `apm-usage` docs now state that `.github/prompts/` files load only in VS Code Local harness sessions, not the Copilot harness or Copilot CLI, and show the skill alternative with `disable-model-invocation: true`; prompt deployment is unchanged. (#3550)
- The devcontainer README no longer advertises the `ghcr.io/microsoft/apm/apm-cli` feature, which is not published to GHCR, and points to the supported ways to use APM in a dev container. (#3526)
- The lockfile spec now shows `deployed_file_hashes` and `local_deployed_file_hashes` values in the `sha256:<hex>` form APM writes instead of bare hex. (#3519)

## [0.35.0] - 2026-10-22

### Added

- Root `replace` rules can substitute a local checkout or explicit-ref fork throughout the dependency graph while preserving the original dependency's ownership. This opt-in capability requires the candidate schema selector; its manifest and lock-v3 contracts remain unratified, and older clients may ignore replacement intent. (#3309)
- The opt-in `manifest-v0.1.48.schema.json` candidate accepts supported Git/subpath, registry and MCP declarations rejected by older schemas. Earlier schema resources remain unchanged, and the correction remains a proposal rather than a ratified OpenAPM amendment. (#3308)

### Fixed

- `apm install` accepts local `.agent.md`, `.instructions.md` and `.prompt.md` dependencies, with copied snapshots, frozen verification and audit replay matching remote single-file packages. (#3310)
- Kiro CLI prompt installs now use `.kiro/prompts/<stem>.md` at project scope and the corresponding user directory, preserving the command name and prompt body instead of copying unsupported frontmatter. -- by @DBVamsi (#3263)
- Codex compatibility bundles retain their complete plugin tree, resources and MCP declarations through native user-scope install, restore, update, audit and removal. The native route is qualified for Codex CLI 0.163.0 at user scope; existing disabled settings and unrelated user state are preserved. (#3294)
- `apm install` preserves separately owned assets when dependencies share a skill directory and records only files it successfully deploys, preventing reinstall from deleting another package's resources. (#3313)
- `apm install` checks the complete selected skill plan for differing unmanaged files before deploying any dependency, avoiding partial native deployment on a collision. Audit now distinguishes ownership conflicts from managed drift and offers nondestructive recovery. (#3314)
- Ordinary `apm install` retires obsolete claims for already-absent skill files after complete reintegration, so audit no longer demands files the dependency stopped supplying. Present content, other owners, unprocessed targets and frozen protections remain unchanged. (#3315)
- Skill installs retain trustworthy local evidence of successfully rendered files, allowing updates after a lockfile checkout and cold frozen replay to replace untouched old content while preserving user edits and foreign ownership. (#3344)
- `apm install --frozen` verifies direct and transitive local dependency snapshots before deployment, refusing changed content or missing trustworthy hashes without modifying managed files or the lockfile. Run an ordinary install to accept a changed local snapshot and record its baseline. -- by @dajiaohuang (#3236)
- Cold `apm install --frozen` restores pinned remote plugins without a preliminary ordinary install and verifies their actual MCP declarations before activation. (#3305)
- `apm install --frozen` preserves lockfile bytes through late MCP/LSP integration and MCP-only installs, while checking recorded native-service ownership and ignoring inactive orphan lock rows. (#3307)
- `apm install --dry-run` includes locally known required indirect dependencies instead of falsely previewing their files as orphan removals; unavailable subtrees produce an explicit incomplete-preview warning. (#3302)
- The first ordinary install after a branch switch records the version from the acquired package snapshot rather than stale metadata at the same installation path. (#3311)
- Repeating an unchanged positional `apm install` preserves `apm.yml` bytes, pinned refs and metadata instead of treating serialization as an update request; genuine dependency changes still apply. (#3346)
- `apm install` persists changed, cleared or removed root replacement rules even after the final dependency is removed, without fetching dormant sources or cleaning deployed files. (#3328)
- Unchanged marketplace reinstalls preserve the existing `resolved_at` timestamp, keeping otherwise identical lockfile replay byte-stable. (#3325)
- Windows install failures retain both the original error and any recovery failures while preserving recoverable prior package data and manifest snapshots. Active staging directories are protected from concurrent cleanup. (#3318)
- Lockfile conflict diagnostics name the affected file and explain how to resolve or restore it before retrying the original command, without modifying conflicted bytes. Automatic recovery remains deferred. -- by @lachieh (#3028)
- Git marketplace installs accept versioned plugin directories while rejecting file, symlink and submodule responses during directory validation. -- by @Pybsama (#3156)
- Object-form marketplace dependencies now use locked provenance and selected-version evidence consistently across install, frozen replay and audit, avoiding false ref-consistency failures without fetching today's catalog during audit. -- by @Fire162 (#3221)
- Private GitHub single-file downloads can recover through authenticated Git after API throttling, without letting the earlier API error suppress an independent Git credential retry. (#3278)
- `apm --version` reports a Git revision only when it belongs to the loaded APM checkout, rather than borrowing an unrelated parent repository's SHA, and succeeds without Git installed. (#3280)
- `apm audit` correctly replays native Copilot Agent Plugins, including plugins without `apm.yml`, instead of reporting false configuration inconsistencies. -- by @bodapatisaikrishna (#3257)
- `apm audit` preserves recorded Grok Cloud target identity despite unrelated GitHub workflows and verifies retained historical files after target changes instead of falsely reporting them missing. (#3289)
- `apm audit` recognizes Windows short-path spellings of a project checkout, avoiding a false refusal that asks for `apm install --global`. (#3316)
- `apm audit` accepts intentionally omitted dependency MCP from `apm install --only apm` or default refusal of transitive self-defined servers, while continuing to detect drift in root and admitted services. (#3304)
- Claude and Codex self-defined MCP installs preserve conflicting native user connections and report incomplete configuration instead of claiming success; verified APM-owned updates remain supported. (#3317)
- MCP cleanup removes only the exact connections whose ownership is verified, preserving similarly named personal connections and retaining managed ownership across partial installs, registry writes and later conflicts. (#3329)
- OpenCode MCP references use native `{env:VAR}` syntax without saving resolved values; authored literals and registry overlays are preserved. Export referenced variables when launching OpenCode. -- by @leninworld (#3303)
- Codex MCP entries no longer emit the unsupported `id` setting; reinstalling repairs recorded APM-owned entries while preserving registry identity, user settings and ownership safeguards. -- by @Pybsama (#3157)
- Legacy Claude plugin packing preserves hook scripts and sibling assets, rewrites commands to packed paths and declares hooks in the native manifest; unsafe or excluded resources fail before replacing an existing bundle. (#3301)
- Hook-only Git-path packages using `hooks/*.json` or `.apm/hooks/*.json` install without a placeholder manifest or skill, and invalid updates preserve the installed source, lockfile and deployment ownership. (#3282)
- `apm install` and `apm update` no longer fail with `Object of type mappingproxy is not JSON serializable` when hooks carry nested metadata such as `env`; Claude, Codex, Gemini and Antigravity keep that metadata as plain JSON. -- by @abhishekacharya200, with regression coverage from @MohammedAlkindi (#3211)
- `apm install` writes untyped flat command hooks as Claude `"type": "command"` handlers, including alongside Claude-shaped hook files. Explicit types and other targets are unchanged; reinstall to refresh existing entries. -- by @Parth-Vasave (#3153)
- The README's starter manifest now declares `targets: [copilot]`, so the documented install works in a fresh project without existing harness markers. -- by @venkatayedidavs (#3086)

### Security

- `apm audit --ci --policy <path|url|owner/repo>` exits 1 when the explicitly selected policy cannot be loaded, rather than passing without enforcement, and JSON/SARIF reports whether a policy was enforced. Correct the named source and retry; auto-discovery and `--policy org` retain their warn default, and proposed `req-pl-021` remains unratified. (#3230)

## [0.34.0] - 2026-10-16

### Added

- `APM_EXTRA_CA_BUNDLE` adds corporate PEM certificates to APM's package-management HTTPS while retaining default trust roots, so private registries and TLS-inspecting proxies work without replacing the machine trust store. (by @TameTheGame, closes #2034, #2741)
- Agent primitives (`*.agent.md`) accept an optional `user-invocable: false` frontmatter field (alias `visibility: internal`) to mark an agent as reachable only through handoffs or subagent calls on harnesses that support it. Verbatim-copy targets preserve the field; Codex and Kiro warn instead of silently dropping it. (by @richard-fowles-epam, closes #3132, #3133)
- `apm pack` can emit a GitHub Copilot CLI marketplace via `marketplace.outputs: {copilot: {}}`, preserving local paths, remote subdirectories, tag refs, and full commit pins; Claude and Codex defaults are unchanged. (by @aryansk, #2600)
- New `grok-bot` install target deploys skill packages to `agent-data/workflows/<skill-name>/` at project and user (`--global`) scope. An explicit `--target grok-bot` fails only when nothing in the install is compatible; other incompatible dependencies warn. (by @sergio-sisternes-epam, closes #3083, #3106)
- `apm audit --external-args` now accepts SkillSpector's `--baseline`, so reviewed suppression baselines inside the scan directory work through APM. (by @MohammedAlkindi, closes #2331, #2936)

### Changed

- **BREAKING:** `apm install --frozen` no longer writes `apm.lock.yaml`; a frozen install whose lockfile does not record every deployed file now fails and names the missing paths instead of silently repairing the lockfile. If CI starts failing on `--frozen` after upgrading, run `apm install` locally and commit the updated `apm.lock.yaml`. (by @salpers, closes #2379, #2384)
- Cursor hooks are now written as native v1 events with flat handlers, and a dependency that would activate the same hooks through both native Cursor output and Claude imports fails explicitly. Choose one hook route per dependency; see the [supported mappings](docs/src/content/docs/producer/author-primitives/hooks-and-commands.md#cursor-native-hooks-and-claude-import). (#3149)

### Fixed

- `apm install` fails instead of deleting a dependency's skills when its persisted `skills:` selection no longer matches any available skill, preserving prior files and ownership. (by @dajiaohuang, closes #3204, #3235)
- `apm install` now reconciles renamed or deleted project-local skills and removed targets under shared `.agents/` roots using recorded ownership, preserving shared claims and user edits. (by @tillig, #3190)
- `apm install plugin@marketplace` for an in-repository plugin of a `github.com` marketplace registered over SSH now pre-flights over SSH, so private marketplaces install with an SSH key and no GitHub token. (by @MohammedAlkindi, closes #3164, #3200)
- `apm install -g` (including `--mcp`) configures MCP servers for Cursor (`~/.cursor/mcp.json`) and OpenCode (`~/.config/opencode/opencode.json`), and `apm uninstall -g` removes them; configs APM cannot parse, such as OpenCode JSONC, are left untouched. (by @alvedder, #3100)
- Claude user-scope MCP stale cleanup honors `CLAUDE_CONFIG_DIR` instead of always editing `~/.claude.json`. (by @bodapatisaikrishna, closes #3127, #3148)
- `apm.yml` keys matching `x-[a-z][a-z0-9-]*` are preserved in the parsed manifest and lockfile dependency entry; other unknown keys warn without failing (proposed `req-ext-003`). (by @sergio-sisternes-epam, #3222)
- Codex agent conversion preserves native `model` and `model_reasoning_effort` settings and warns about dropped metadata instead of silently losing it (proposed `req-tg-015`). (closes #3126, #3150)
- `apm compile --target copilot` omits a global instruction from `.github/copilot-instructions.md` when its matching native rule is deployed under `.github/instructions/`, avoiding duplicate context; hand-authored root files are never removed. (by @dajiaohuang, closes #3099, #3113)
- `apm pack` records the commit an annotated or signed tag points to as `source.sha` instead of the tag object, so plugin installers that check out the tag accept the pin. (by @nefayran, closes #3048, #3161)
- `apm pack --check-clean` certifies GitHub-hosted manifestless skills whose `SKILL.md` has valid frontmatter at the resolved ref; invalid metadata and missing repositories, refs, or paths still fail closed. (by @yfoel, #3064)
- `apm audit` no longer reports a root `skills/` folder alongside `.apm/` content as `unintegrated` after a clean install; replay now interprets project-local content the same way install does. (by @adityaanikam, closes #3151, #3209)
- `apm audit --ci` validates selected skill subsets against its prepared lock-pinned dependency tree, so a clean committed checkout passes without a prior `apm install`. (closes #3136, #3147)
- `apm audit` drift checks ignore JSON key order and formatting in hook ownership sidecars while still reporting meaningful and invalid content changes. (by @Pybsama, #3155)
- `apm prune` keeps an installed GitHub dependency when only its owner/repo casing changes in `apm.yml`; genuinely duplicate paths stop with a path-specific error. (closes #3034, #3241)
- Azure DevOps Git operations retry repository-scoped `git credential fill` (Git Credential Manager) after `ADO_APM_PAT` and `az` bearer tokens are rejected, so Windows GCM-backed marketplace and package installs succeed without a PAT. (by @mheeaxa, #2610)
- APM's Git subprocesses keep a repository's effective `core.symlinks` value instead of letting an inherited global or system setting override it, so per-checkout symlink detection (for example on non-admin Windows) is respected. (#3145)
- `apm runtime setup llm` succeeds when re-run over an existing LLM environment instead of failing in `ensurepip`, and now reports the underlying pip bootstrap error if setup fails. (#3251, #3253, #3262)
- Stale-file cleanup messages now read `Cleaned N stale deployed files for DEPENDENCY` instead of implying the dependency key is the deletion location. (by @Dansatch, closes #3026, #3120)
- Docs: the bundled `apm-usage` guide no longer claims package content must be ASCII-only, and corrects `apm run` stability and LSP discoverability guidance. (by @MohammedAlkindi, closes #2315, #2647)

### Performance

- `apm install` fetches independent MCP registry server details concurrently (up to 4 at a time), shortening installs that declare several registry MCP servers. (by @sergio-sisternes-epam, closes #2981, #2983)

## [0.33.0] - 2026-10-02

### Added

- `apm auth HOST` checks for a usable token for GitHub, GHES, or GitLab and walks you through creating one if none is found; `--check` and `--export` support scripted use. (by @jonioliveira and @sergio-sisternes-epam, closes #2788, #3134)

### Fixed

- `apm install` reports the original resolution error for a dependency whose git ref cannot be resolved, and repeat installs keep MCP servers from custom (`registry:`) registries instead of reconfiguring them. (#3142)
- `apm audit` bounds its hidden-Unicode walk of deployed files to primitive directories and discovers target-native prompts without treating executable commands as prompt text; unreadable or unsupported formats now report incomplete coverage. (by @lkshrk, #2962)
- Cursor MCP configuration keeps native `${env:NAME}` references and authored static values instead of resolving secrets into `.cursor/mcp.json`. (by @icecold009, #3116)
- GitHub MCP authentication preserves explicit `Authorization` headers and writes an environment-variable reference on runtime-capable targets instead of a resolved credential. (by @dajiaohuang, #3103)
- OpenCode MCP installs preserve an explicitly supplied `enabled` value; omitted values still default to `true`. (by @dajiaohuang, #3102)
- Codex MCP headers sourced from environment variables now use Codex's native runtime fields instead of literal placeholders. (by @edenfunf, #3042)
- Claude MCP server redeclarations drop stale transport fields from the previous transport while preserving unmanaged configuration. (by @edenfunf, #3041)
- Codex hooks are now written in Codex's native nested-group shape, so Codex actually runs them. (by @uurien, #3060)
- Cursor rules now use comma-joined `globs` and readable descriptions in `.mdc` frontmatter. (by @YGuyomar, #3011)
- Copilot user-scope installs restore modular `~/.copilot/instructions/**/*.instructions.md` deployment instead of a single concatenated `copilot-instructions.md`. (by @kilianpaquier, #2317)
- `apm compile -g` omits global Claude instructions from `CLAUDE.md` only when a matching native user rule is installed, avoiding duplicate context without dropping unmatched instructions. (#3119)
- `apm compile --target claude` imports dependency `CLAUDE.md` files at any installed depth, including ADO and nested GitLab paths. (by @vyrnsynx, #2952)
- `apm compile --target claude` now resolves relative context links in folded instructions, so links in `CLAUDE.md` work regardless of where the source instruction lived. (by @pavelvodrazka-etnetera, #2918)
- Global skill installs work through `HOME`/`APM_HOME` directory aliases without relaxing destination safety; frozen installs reject ref, pin, provider, and transport drift. (by @DaveMeadAdjust, #2876)
- `apm install` now explains skipped symlinked agent sources, naming the path and how to fix it. (#2932)
- Marketplace version constraints (`pkg@marketplace#1.0.1`) resolve tags from the package's own repository instead of the marketplace catalog. (by @modelpath-dev, #3044)
- On Windows, APM now finds `git.exe` and `gh.exe` in trusted directories by honoring `PATHEXT`. (by @rwinkelman, #3092)
- `apm runtime setup codex` on Unix rejects HTTP error responses and bounds download retries instead of failing on a checksum mismatch. (#3111)
- Docs: `apm install --global` deploys local `~/.apm/` primitives at user scope (previously documented as skipped). (by @tillig, #2769)
- Docs: security guidance now correctly states that `apm-policy.yml` cannot forbid `allow_insecure: true`, and documents the manifest plus CLI gates instead. (by @WilliamK112, #2910)

## [0.32.0] - 2026-09-25

### Changed

- `apm --help`, `apm doctor --help`, and `apm config get` no longer import heavyweight command modules; those load only when the matching command runs. (by @sergio-sisternes-epam, #3001)

### Fixed

- `apm prune` removes orphaned manifestless skills while retaining bundles and roots containing needed nested packages. Keep personal files outside `apm_modules/` and preview with `--dry-run`, since personal files inside removable package roots are also deleted. (by @fangkangmi, #3057)
- `apm install` now rejects incompatible immutable dependency requirements, including inconsistent frozen replay and short SHA pins, instead of silently keeping one version; equivalent tag/SHA pins remain valid. Align root/parent refs, then run `apm install` without `--frozen` to regenerate the lockfile. (#3061)
- `apm marketplace check` now authenticates bare `owner/repo` sources through the configured default host and standard token chain, so private GitHub and GHES checks honor `GITHUB_APM_PAT`. (by @yfoel, #2917)
- Copilot hooks declared as `UserPromptSubmit` or `userPromptSubmit` now deploy as `userPromptSubmitted`, so Copilot CLI actually runs them. (by @sheilagithub, #3030)
- Partial dependency updates preserve deployment targets for refreshed and untouched packages, including `.agents/skills/`, instead of demoting them to `legacy`. (by @Wanming08, #2924)
- The Unix installer now checks the prebuilt Linux glibc 2.38 minimum and routes older systems to the existing eligible Python/pip fallback before downloading an incompatible binary. (#2931)
- `apm install` shortens dependency-staging paths by 68 characters to avoid Windows `MAX_PATH` failures in deep checkouts. This does not guarantee arbitrary long-path support. (by @MohammedAlkindi, closes #2896, #2941)
- Dependency updates preserve marketplace provenance so `plugin@marketplace` uninstall aliases keep working in project and global scope. (by @mfroembgen, #2949)
- `apm audit` drift replay now discovers root-local primitives with the same source scope as a normal install, rather than treating the scratch deployment directory as the project root. (#3021)

### Security

- **BREAKING:** `apm install` rejects bare `.`/`..` aliases and unsafe symlink destinations, and records optional lockfile aliases for replay without changing `lockfile_version`. Replace rejected aliases with a safe name and reinstall; opting into the 0.1.41 manifest schema requires a supporting client (see [migration](https://microsoft.github.io/apm/troubleshooting/migration/#rejected-dependency-aliases)). (by @Danvs60, #2901)
- The locked build toolchain now uses setuptools 83.0.0 to address Unicode filename mismatches that could bypass `MANIFEST.in` exclusions during source-distribution creation on macOS. (#2893)

## [0.31.0] - 2026-09-15

### Added

- `apm init --discover` previews existing agent content; consented `--apply` declares supported local packages without changing source files, ready for a separate `apm install`. Builds on discovery work by @chkp-roniz. (#2937)
- Windows installation guidance now includes `winget install --id Microsoft.APM --exact --source winget` and updates through `winget upgrade` instead of `apm self-update`. (by @Gijsreyn, #2520)

### Changed

- **BREAKING:** Non-dry-run `apm install` now exits `1` when Agent Plugins v1 target exclusion leaves no package deployed; mixed installs that deploy another package still succeed. Install a direct skill subpath for the desired target or select `--target copilot` for native registration. (#2806)
- **BREAKING:** Re-vendored shared gh-aw APM imports require a concrete `target`; set the engine's target and recompile, with optional read-only `token-source: github-token` for same-repository private packages (`cascade` and APM 0.28.0 remain defaults). Dependency-policy matching now follows canonical repository casing, closing mixed-case deny bypasses; keep lowercase workarounds until all runners use APM 0.31.0 or later. (#2706)

### Fixed

- Git-subpath cache checkouts now preserve committed LF content regardless of host `core.autocrlf` settings; older unpinned cache shards rematerialize on the next install. (by @sergio-sisternes-epam, #2982)
- `apm uninstall` now preserves unmanaged Claude and Kiro skills when removing an MCP-only package whose lockfile has no deployed files. (by @mfroembgen, #2947)
- Private Git dependencies rewritten from HTTPS to SSH no longer fail the HTTP-header safety probe; that probe now runs only for HTTP(S) effective URLs. (by @arnaudoisel, #2906)
- GitLab `path:` dependencies now preserve the selected SSH transport, username, and port instead of silently using HTTPS; REST fallback requires an executed same-origin HTTPS attempt admitted by the transport policy. (#2939)
- Exact registry version selectors now prefer the matching published build, preventing selection of a different build with the same semantic version but different build metadata. (by @nadav-y, #2894)
- `apm install` again accepts `skills:` subsets from Git collections with nested `skills/<name>/SKILL.md` files but no root manifest or skill, without a `path:` workaround. (#2891)
- Registry `apm outdated` now separates installed `Current`, constraint-bound `Wanted`, and published `Latest`, so exact pins no longer hide newer releases. It leaves legacy lockfiles unchanged, while `apm update` continues respecting manifest constraints. (#2874)

### Security

- The shared gh-aw APM pack job now declares `contents: read` (previously `permissions: {}`), the minimum the explicit built-in-token path needs. No write scope is added, and the token is not forwarded to restore or agent jobs. (#2706)
- Dependency policy `allow`, `deny`, and exact `require` matching now follows canonical owner/repository casing, fixing mixed-case blocks and deny fail-open behavior while retaining lazy shared required-package lookup. APM 0.30.0 and earlier match patterns byte-exactly against the lowercased identity; lowercase patterns keep matching in every release, so drop workaround duplicates only after every runner uses a release carrying this fix. (#2706)
- File-lock retry diagnostics no longer include paths or exception text that may contain secrets, while retaining retry counts and delays. (#2742)

## [0.30.0] - 2026-09-07

### Security

- **BREAKING:** Unix binary installs now require matching original publisher SHA-256 sidecars before extraction or execution, with no pip fallback after integrity failures. For historical releases or mirrors, select a release with sidecars or update the mirrored installer and publish the original publisher sidecars alongside its archives. (#2842)

### Changed

- **BREAKING:** Fresh Unix native installs default to `~/.local`, add `install.sh --prefix PATH`, and configure eligible bash/zsh/fish profiles without implicit `sudo`; set `APM_NO_MODIFY_PATH=1` to opt out of shell setup. Existing destinations are preserved, and root-owned or package-managed installs require their original administrator or package manager to update or uninstall before [migration](https://microsoft.github.io/apm/getting-started/installation/#unix-install-ownership-and-migration). (#2844)
- macOS onboarding now recommends Homebrew core (`brew install apm`, no tap) for existing Homebrew users, with `brew upgrade apm` for updates and visible standalone alternatives. (#2846)

### Fixed

- Public CLI release discovery can recover from a rejected environment token: one anonymous retry after a selected token's 401/non-rate-limit 403 only for canonical public APM metadata; metadata redirects require `APM_RELEASE_METADATA_URL` at the final JSON endpoint or a `VERSION` pin. (#2843)
- `apm cache prune` now counts only successfully deleted SHA groups, continues after removal errors, and exits `1` with failed paths and causes when pruning is incomplete. Fix permissions or release file locks, then rerun the command. (#2865)
- `apm prune` now exits `1` when orphan deletion fails, continues processing remaining packages, and retains failed packages' lockfile entries. Resolve the reported deletion errors and rerun `apm prune`. (#2863)
- `apm cache prune --days` now rejects negative ages before touching the cache, preventing accidental eviction from invalid input. (#2862)
- `apm cache prune` now retains recently reused Git checkouts by refreshing shared SHA-group recency when either a full or sparse variant is reused. (#2861)
- `apm uninstall` now preserves declarations and deployed ownership after package deletion failures, keeping retry and reinstall recovery available after partial removal. (#2860)
- Successful HTTP cache hits now refresh LRU recency without extending response freshness, retaining frequently used MCP registry responses. (#2859)
- `apm cache clean` now continues removing other entries after deletion errors, reports affected paths, and exits non-zero instead of claiming complete cleanup. Resolve permissions or file locks and retry; `--force` only skips confirmation. (#2864)

### Performance

- Dependency policy checks now reuse canonical dependency names across required-package and executable checks, avoiding repeated name computation without changing policy results. (by @aryansk, #2588)
- `apm compile` now reuses the resolved project base path during instruction matching and placement, avoiding repeated filesystem path resolution. (by @aryansk, #2587)

## [0.29.1] - 2026-09-06

### Security

- `apm install` and registry access now bind credentials to user-configured
  HTTPS destinations and reject redirects, insecure credential transport, and
  lockfile-altered endpoints. Inherited policy restrictions are preserved,
  executable approvals bind to canonical dependency identities, symlinked
  project deployment roots are rejected, and `git`/`gh` resolve outside the
  project tree. (#2810)

### Changed

- Hermes is now a stable explicit-only target, and state-mutating APM commands
  share one per-user cross-process lock to prevent concurrent updates from
  losing state. Global audit and cleanup now preserve same-named user
  configuration outside recorded runtime ownership. (by @lkshrk, #2655)
- Plain `apm install` now uses the repository-pinned `copilot` target for
  deterministic contributor installs. (by @tillig, #2771)

### Fixed

- `apm install` now keeps transitive plugin MCP launchers usable after publication and cached replay by resolving plugin-root placeholders from the published package directory. Lockfiles and MCP configurations reject remaining resolution-staging paths without echoing configuration values. (by @lkshrk, #2827)
- Git dependency downloads retry one narrowly classified HTTPS connection failure without changing credentials or transport. (#2839)
- `apm install` now preserves SSH transport for semver discovery, keeps
  inactive hooks when targets are not declared in the manifest, and honors
  explicitly configured HTTP registries during MCP integration. (#2814)
- Abandoned install transactions now release their state-update lock without
  releasing locks still owned by other operations. (#2817)
- `apm install` now fails before state writes when a host-qualified package
  path uses an unknown platform host, and routes all host/reference coordinate
  parsing through one canonical parser. (#2800)
- Release-blocking regressions in global compile, root context protection,
  lockfile unions, hooks, and deployed-file manifests are fixed. (#2804)
- `apm install` now performs a hash-verified cached APM 0.28
  marketplace-plugin upgrade before stale cleanup, preserving prior Claude and
  Codex deployments instead of deleting them. (#2787)
- `apm install` launched from Git hooks now isolates dependency Git operations
  from the invoking repository, preventing installs from detaching or mutating
  the caller's branch. Credential-bearing, insecure, and cross-host network
  rewrites now fail before network use. (#2759)
- Install, lock, and update commands now report authoritative outcomes instead
  of returning success after skipped or failed deployment work. (#2799)
- Primitive classification now consistently honors declaration-first package
  semantics across local bundles, plugins, and integrations. (#2797)
- Inactive experimental targets no longer influence manifest reconciliation or
  lockfile target unions. (#2791)
- `apm compile` now protects every target catalog's hand-authored root context
  file, including `GEMINI.md`, from replacement. (#2790)
- Windows users no longer get repeated line-ending churn when APM rewrites
  `apm.yml`; rewrites now produce deterministic LF output. (by @McNultyyy,
  #2675)
- `apm compile` now preserves hand-authored root context files, including
  `--root` destinations, instead of replacing them. (#2779)
- `apm uninstall` now removes MCP servers only from recorded owning runtimes,
  accepts JetBrains Copilot JSONC, and reports target cleanup failures after
  attempting every owner. (by @aryansk, #2591)
- `apm uninstall --global` now removes managed Copilot hook files from
  `~/.copilot/hooks/` while preserving user-authored hooks. (by @aryansk,
  #2559)
- `apm install --dry-run -g` no longer creates `~/.apm` when the user
  manifest is absent; preview state now stays temporary. (by @aryansk, #2592)
- Install dry runs now include LSP dependencies in their deployment previews.
  (by @aryansk, #2580)
- Install dry runs now include positional packages in their deployment
  previews. (#2664)
- `apm install` now preserves previously deployed skills when package
  integration is skipped instead of treating them as stale cleanup candidates.
  (#2758)
- `apm compile -g` now honors `target:` and `targets:` in `~/.apm/apm.yml`,
  limiting output to declared harnesses and avoiding stray `$HOME` directories
  when targets are configured. (by @tillig, #2772)
- Distributed `apm compile` now reconciles existing managed-section
  `AGENTS.md` files without overwriting hand-authored content, generates new
  placements safely, and never discovers, writes, or cleans content across
  nested Git repository or linked-worktree boundaries. (by @aryansk, #2578)
- Claude project LSP servers now load from a discoverable APM-managed plugin
  manifest instead of a path Claude Code ignored. Upgrade users can rerun
  `apm install --target claude`. (#2733)
- Repositories that publish plugin metadata alongside an eligible root
  `apm.yml` now install as APM packages; metadata-only manifests continue to
  select the plugin layout. (#2776)
- Legacy lockfile synthesis now leaves shared `.agents/` deployment paths
  unattributed instead of assigning them to Copilot's `.github/` target. (#2774)
- Packed Claude plugin commands now install as native Copilot
  `.github/prompts/*.prompt.md` files instead of `.github/commands/*.md`.
  (#2778)
- `apm install` no longer silently drops instruction Markdown whose
  unfenced bodies contain `---` horizontal rules. It now stops the whole package
  before deploying any primitive when instruction frontmatter is invalid YAML or
  decodes critical hidden characters. (by @manideep-malyala, #2666)
- OpenCode MCP generation now preserves safe passthrough fields while preventing
  custom fields from injecting the modeled `environment` alias. (by @aryansk,
  #2593)
- Generic marketplace Git now prevents platform tokens from reaching native
  credential-helper subprocesses while preserving HTTPS helper access. HTTP and
  HTTPS-to-HTTP rewrites suppress credentials. (by @aryansk, #2594)
- `apm install` now resolves `dependencies.mcp` entries against the registry
  selected by the shared registry precedence chain. (by @edenfunf, #2745)
- `apm pack --check-clean` is now read-only and detects marketplace drift
  without overwriting artifacts. Release pipelines that produce artifacts must
  run `apm pack` separately. (#2730)
- `apm update` now retains full-SHA pins without an eligible stable annotated
  semver tag while continuing unrelated updates. (#2667)
- `apm install --frozen` no longer reports repo-root Claude skills as
  lockfile drift in projects that also carry MCP state. (by @cffnpwr, #2446)
- `apm pack` now reports unavailable remote package metadata, exposes
  certifiability in JSON, prevents `--check-clean` from certifying degraded
  regeneration, and lets `--strict-metadata` fail before writes. (#2693)
- `apm install -g --mcp NAME` now creates or updates the user manifest and
  deploys only to global-capable runtimes instead of rejecting `--global`.
  Registry identities are validated before user-state writes. (#2734)
- Windows admin lifecycle policies now resolve from `%ProgramData%` instead of
  assuming `C:\ProgramData`, while retaining the historical fallback.
  (by @lukiod, #2686)
- Marketplace installs now materialize catalog-only LSP and MCP metadata
  without requiring a package manifest in the downloaded source. (by @lkshrk,
  #2709)
- Private `github.com` packages now populate the persistent Git cache through
  repository-scoped credential fallback without storing credentials in cache
  keys or remote URLs. (#2722)
- Plugin refreshes now keep the existing package and its registered hooks live
  while replacement content downloads and validates. Failed refreshes retain
  the prior package instead of accepting stale content. (#2723)
- Successful installs now safely clean up temporary backups left by interrupted
  lock-aware runs and inactive resolution staging directories. (#2720)
- `apm doctor` now reports malformed project executable-trust configuration
  under either `executables` or the deprecated `allowExecutables` key as an
  actionable informational warning instead of omitting the check. (#2719)
- Newly generated `apm.lock.yaml` files no longer include volatile
  `generated_at` metadata, preventing timestamp-only merge conflicts. (by
  @lachieh, #2616)
- Fully qualified `ssh://` marketplace URLs now retain their SSH username,
  host, and custom port through registration and Git fetching. (#2760)
- Explicit GitLab URLs now accept deep repository namespaces whose names match
  APM primitive directories, while an unambiguous `.git` repository boundary
  followed by a primitive path still fails before writes. (by @aryansk, #2581)
- Frozen Artifactory installs now fall back to commit archives when the primary
  archive endpoint is unavailable. (by @aryansk, #2582)
- Dot-prefixed marketplace paths are now classified as local sources instead of
  remote package coordinates. (by @mikemikimike, #2766)
- Plugin `.lsp.json` intake now accepts Copilot-dialect `fileExtensions` and
  `warmupTimeoutMs` aliases, preserving C# LSP setup from dotnet/skills.
  (by @normandev92, #2513)
- Git subdirectory dependencies with symlinks to files elsewhere in the same
  repository now install successfully where Git materializes symlinks; APM
  widens the checkout only when needed. (by @MohammedAlkindi, #2710)
- Manifestless hook packages now participate in audit MCP configuration views.
  (#2732)
- Generated managed-section footers now describe only content that APM actually
  owns. (#2731)
- UTF-8 BOMs no longer hide Markdown frontmatter fences during package parsing.
  (by @lukiod, #2685)

## [0.29.0] - 2026-08-30

### Added

- `apm install --target copilot` now registers portable Agent Plugins 1.0
  packages natively while keeping each plugin intact under `apm_modules/`.
  Copilot CLI `1.0.81` or newer can load the installed plugin without copies or
  `--plugin-dir`. (closes #2703, #2705)
- `apm install` now accepts `--trust-bin` and `--no-trust-bin` for
  per-invocation consent over marketplace-plugin executables. Non-interactive
  installs default to no deployment unless consent or policy permits it.
  (closes #1620, #2508)
- `apm pack --format agent-plugin` and
  `apm plugin init --format agent-plugin` now emit strict, portable Agent
  Plugins 1.0 bundles while preserving the existing Claude-compatible default.
  (closes #2522, #2654)
- The lifecycle scripts guide now documents the Windows admin-tier policy path
  alongside the Linux and macOS path. (by @WilliamK112, closes #2621, #2640)

### Changed

- **BREAKING:** A plugin `skills` declaration now exclusively controls which
  skills deploy. Declare every intended skill or remove the key to retain
  conventional `skills/` discovery; conventional containers deploy at the
  expected depth, while `"skills": []` deploys no skills.
  (by @edenfunf, closes #2530, #2537, #2540)

### Fixed

- Agent Plugin inventory on Windows now compares physical file bytes without
  CRLF translation, preventing valid assets from being rejected as changed
  during inventory. (#2694)
- GitLab organization-policy discovery now uses the valid `apm-policy` project
  convention and treats a missing policy project as no policy. (#2662)
- `apm audit` now compares only APM-owned entries in shared native hook configs,
  preserving user-authored hooks while still detecting altered APM hooks.
  (closes #2641, #2682)
- `apm install` and surviving-package reintegration now scan only deployable
  package content, preventing false-positive security blocks from source-only
  files. (by @aryansk, #2598)
- Root-declared plugin components no longer copy a plugin into its own staging
  tree, preventing recursive writes during `apm install`.
  (by @YoraiLevi, closes #2556, #2557)
- OpenCode global installs now deploy user-scope skills to its native config
  root, and `apm compile -g` retains scoped package instructions in the user
  `AGENTS.md`. (by @aryansk, #2596)
- Marketplace `sourceBase` and full HTTPS repository paths now preserve safe
  percent-encoded segments, enabling Azure DevOps project names such as
  `My%20Projects`. (by @aryansk, fixes #2554, #2584)
- `apm install --frozen` now hydrates git-sourced `apm_package` dependencies
  that declare MCP servers on a cold cache. (by @sergio-sisternes-epam,
  closes #2456, #2502)
- `apm install` now resolves virtual-subdirectory git semver ranges before
  literal-ref preflight while preserving registry version validation.
  (by @aryansk, closes #2514, #2590)
- `apm lock export --timestamp` now rejects malformed or timezone-naive values
  before they enter CycloneDX or SPDX metadata. (by @manideep-malyala, fixes
  #2659, #2660)
- Generated bundle and plugin metadata now uses deterministic LF line endings,
  keeping generated metadata byte-stable across operating systems.
  (by @WilliamK112, #2638)
- Lockfiles generated on Windows for marketplace-plugin / skill-subset git
  dependencies now pass `apm install --frozen` on Linux, and vice versa, by
  hashing synthetic manifests with deterministic LF line endings.
  (by @McNultyyy, closes #2619, #2620)
- Codex MCP configuration now accepts plain HTTP for loopback endpoints while
  retaining HTTPS for every non-loopback host.
  (by @normandev92, #2468)
- Azure DevOps organization-policy discovery now reads repository `_apm` from
  project `apm`, keeping direct and inherited policy coordinates consistent.
  (closes #2429, #2450)
- Hook commands such as `"${CLAUDE_PLUGIN_ROOT}"/hooks/probe.py` now rewrite to
  `"${CLAUDE_PLUGIN_ROOT}/hooks/probe.py"` and warn when a supported plugin-root
  placeholder remains unresolved instead of silently deploying a dead hook.
  (by @MohammedAlkindi, closes #2639, #2645)
- `apm audit --ci` now accepts valid local Claude-skill dependencies without an
  `apm.yml` while retaining strict package-shape validation.
  (by @lukiod, closes #2611, #2643)
- Copilot CLI and VS Code MCP configurations now route through separate adapter
  paths, preventing one target's configuration from being written for the
  other. (#2669)
- Private-repository installs no longer skip credential retry when Git emits
  localized diagnostics. (by @Naofel-eal, closes #2533, #2534)
- `compilation.source_attribution: false` now suppresses cosmetic annotations
  on distributed `AGENTS.md` targets as it already did for `CLAUDE.md`.
  (by @MohammedAlkindi, closes #2634, #2646)
- `apm uninstall --global` now cleans removed-only target files before deleting
  their ownership state while preserving files owned by surviving packages.
  (#2658)
- `apm pack --dry-run` now honors the same existing `plugin.json` overwrite
  policy as a real non-force pack, avoiding misleading write previews.
  (by @aryansk, #2583)
- `apm marketplace validate` now reports malformed plugin structure by JSON path
  and exits 1 instead of emitting misleading success output. (#2474)
- CLI help for compile, dependency updates, and MCP install now follows the
  target catalog and exposes the forwarded target and trust options.
  (by @sergio-sisternes-epam, #2499)
- `deployed-files-present` no longer false-positives on gitignored deploy
  paths (e.g. `.agents/`), enabling `apm audit --ci` to pass on a fresh
  checkout when deployed outputs are intentionally not committed.
  (by @sergio-sisternes-epam, closes #2452, #2496)
- YAML expansion guard no longer rejects large anchor-free lockfiles (150K+
  entries) with a false-positive "billion-laughs" error.
  (#2518)
- SSH-based installs now fail promptly with a useful error when a key needs an
  unavailable passphrase instead of hanging until timeout.
  (by @sergio-sisternes-epam, fixes #1976, #2360)

### Performance

- The contributor dashboard now refreshes GitHub every 15 minutes by default,
  backs off for at least one hour after rate limits, and caches unchanged PR
  enrichment, reducing scheduled GraphQL list traffic from 240 to 8 queries per
  hour. (by @sergio-sisternes-epam, #2679)
- `apm compile` now scopes literal `applyTo` walks to their roots, reducing
  matching work in large repositories without changing placement.
  (by @aryansk, #2595)
- Multi-target `apm compile` now reuses project placement analysis across
  targets, scaling like a single-target run without changing generated output.
  (closes #2482, #2486)

### Security

- Windows release binaries are now Authenticode-signed, preventing the Windows
  Defender false positive caused by unsigned PyInstaller bundles.
  (by @sergio-sisternes-epam, closes #2435, #2497)

### Removed

- Retired the credential-dependent roadmap project sync. Release commitments
  now live solely in the active milestone. (#2672)

## [0.28.0] - 2026-08-04

### Added

- New xAI Grok targets: `grok-build` deploys native `.grok/` rules, agents,
  commands, and skills alongside compiled `AGENTS.md` context, and the
  explicit-only experimental `grok-cloud` target deploys skills to project or
  user `.grok/skills/`. (closes #2419, #2420)
- Kiro IDE/CLI v3 now receives agents from `.apm/agents/` as Markdown files
  under `.kiro/agents/<relative-stem>.md`, forwarding only `description`,
  `model`, and `tools` frontmatter. Tools are permission-bearing, so APM fails
  closed with no partial write when a tool value falls outside Kiro's approved
  capability set. (closes #2089, #2440)
- Registry object-form dependencies (`- id: owner/repo`) now support `skills:`
  and `targets:` subset installs, matching git-longhand parity -- no need to
  switch to verbose git-longhand form just to narrow what gets deployed.
  Registry deps also serialize back to `apm.yml` as object-form entries instead
  of collapsing to a plain git string. (by @nadav-y, #2166)
- `apm pack --check-versions` now reads `plugin.json` for local Plugin
  collections without `apm.yml`; when present, `apm.yml` remains authoritative.
  (#2454)

### Fixed

- `apm install` now re-downloads an aliased dependency after its `ref:` changes
  in `apm.yml`. Previously the pinned-ref and already-resolved cache-reuse
  shortcuts skipped the fetch, so `apm_modules/<alias>/` and every primitive
  deployed from it stayed on the old revision. (#2484)
- `apm install --target all` no longer aborts on targets that have no MCP
  client, such as `grok-build`. Non-MCP targets are skipped with a note instead
  of raising `Unsupported client type`. (#2484)
- `apm outdated` no longer exits 1 when the Rich progress renderer fails. The
  command now owns its own `Console` instead of borrowing Rich's process-global
  singleton, and falls back to plain-text progress if rendering still raises.
  (#2507)
- `apm init` and install-time auto-bootstrap now reject empty or
  whitespace-only project names, falling back to `my-project` at a filesystem
  root. APM no longer writes an `apm.yml` that every later install, lock, or
  compile command rejects. (by @nadav-y, #2200)
- `apm pack` now treats `dependencies: {}` as a declared mapping and emits the
  local bundle; omitted or null `dependencies:` still produce no bundle.
  (closes #2431, #2458)
- `apm compile --clean` preserves APM-generated `AGENTS.md` files tracked by
  nested Git worktrees. (#2473)
- Required MCP runtime defaults are now overrideable prompts, while secret
  defaults remain hidden and VS Code OCI launchers resolve every runtime
  placeholder without writing secret values to `mcp.json`. (#2455)
- `apm marketplace audit --strict` now fails when a local marketplace source
  is skipped, so CI cannot report success after an incomplete local audit.
  (#2460)
- Claude project hooks now run reliably when Claude launches them outside the
  repository while keeping generated settings portable across clones.
  (closes #2408, #2442)
- Marketplace package sources now accept full HTTPS repository URLs with nested
  paths while retaining strict shorthand validation. (#2439)
- YAML-list `applyTo` entries now preserve every pattern during compilation
  and target-native instruction conversion, including explicitly targeted
  supported hidden tool roots. (#2441)
- `apm pack --check-clean` now honors `--marketplace-path` overrides.
  (closes #2427, #2461)
- `apm marketplace validate` now reports malformed plugin structures without
  rewriting the registered marketplace or its source manifest. (#2445)
- Azure DevOps policy discovery now uses the valid `apm` project and
  `apm-policy` repository for organization policy files, with a 404-only
  compatibility fallback for legacy `_apm/_apm` locations. (#2450)
- Release publication now excludes opt-in live ADO PAT tests and credentials; those tests fail closed in the Auth Acceptance workflow instead. (#2426)
- Release promotions now run marker-bounded lifecycle integration on macOS Intel
  while retaining the full corpus on macOS ARM and Linux, preventing Intel
  runner capacity timeouts. (#2423)
- Public `github.com` dependency installs now preserve caller-owned Git URL
  rewrites and transport policy across anonymous and authenticated retries;
  policy cache metadata and diagnostics also omit credentials embedded in
  direct policy URLs. (#2422)

### Performance

- Policy discovery now performs one remote lookup per discovery, compilation
  uses one project traversal plus in-memory directory indexes, and uninstall
  pre-indexes lockfile entries for marketplace lookup. (#2472)

## [0.27.0] - 2026-07-31

### Added

- `apm.lock.yaml` can now record `materialization_repo_url` separately from
  canonical dependency identity, preserving source casing in `apm_modules/` and
  generated links while safely migrating stale case-only paths. Reported by
  @rcollette. (#2409)

### Fixed

- `apm self-update` now downloads GitHub and GHES installers from the selected
  release tag and passes that same normalized version to the installer.
  Configured installer mirrors remain authoritative. (by @fallintoplace, #2026)
- `apm install --dry-run` no longer lists self-managed `includes: auto` files
  as removals, matching the real install behavior. (by @mia106dev, #2069)
- Repeated `apm install` runs now preserve unchanged MCP target mappings,
  deployment ownership, and lockfile timestamps instead of rewriting
  `apm.lock.yaml`. (#2306)
- Declared `apm.yml` targets now determine MCP lockfile ownership before local
  harness detection, so teammates no longer rewrite each other's target state.
  Reported by @rrazvd. (#2307)
- `apm lock` now defers disk deletion for dropped dependencies, preserving
  deployed files until normal install reconciliation can remove them safely.
  (by @atulya-singh, #2312)
- `apm audit --ci` can now hydrate a cold cache from trusted lockfile pins
  without mutating project state, closing false failures and false-green audit
  results. (by @hugoguitton-lucca, #2329)
- Consuming projects no longer inherit a dependency author's
  `devDependencies.mcp`; direct and transitive runtime MCP dependencies still
  propagate normally. (by @sergio-sisternes-epam, #2361)
- Package-declared targets now restrict primitive deployment without expanding
  project authorization, preventing target-specific hooks from leaking into
  sibling harnesses and cleaning stale owned entries on update.
  (by @sergio-sisternes-epam, #2362)
- Copilot and VS Code hook deployment now excludes generated `package.json` and
  nested JSON sidecars that recursive hook loaders could mistake for
  descriptors. (by @sergio-sisternes-epam, #2363)
- `apm update` and `apm update --force` now resolve mutable Git refs from the
  authenticated remote even when the local bare-repository cache is stale;
  normal installs retain cache reuse. (by @sergio-sisternes-epam, #2364)
- Marketplace semver resolution now honors the producer's `tagPattern` instead
  of assuming `{name}--v{version}`, while manifests without a pattern retain
  the legacy convention. (by @sergio-sisternes-epam, #2366)
- `apm audit` now reports deployed files that no lockfile entry claims as
  `unrecorded` drift; shared hook merge targets remain exempt.
  (by @salpers, #2380)
- MCP Registry v0.1 `oci` packages now render Docker launchers and follow the
  documented adapter package-selection order instead of falling through to
  npm or PyPI launchers. (by @edenfunf, #2385)
- VS Code container launchers now preserve MCP Registry v0.1 runtime arguments,
  including collected bind mounts, instead of falling back to a bare Docker
  command. (by @edenfunf, #2387)
- MCP-only projects now create `apm.lock.yaml` during normal install and audit
  cleanly on the first run; frozen install still fails without writing when
  state is missing or stale. (by @edenfunf, #2390)
- Copilot hooks now normalize lifecycle aliases to the documented
  `sessionStart` and `agentStop` keys while preserving Claude's native event
  names. Reported by @SaulMoro. (#2405)
- Public `github.com` dependencies now try anonymous HTTPS before credential
  resolution, avoiding repeated credential prompts while retaining private
  repository fallback. Reported by @RuiRomano. (#2406)
- Non-container npm, PyPI, and generic MCP launchers now preserve typed Registry
  v0.1 arguments while retaining legacy `value_hint` compatibility. (#2407)
- `apm install --target intellij` now writes MCP servers to the JetBrains
  Copilot plugin-read path, migrating only APM-owned entries and preserving user
  configuration. Reported by @xalvarez. (#2410)
- `apm uninstall` now accepts the portable `_local/<name>` key printed by
  `apm deps list` and rejects missing or ambiguous batches before writing.
  Reported by @sproott. (#2412)
- Saved targets from `apm config set target` now drive package, MCP, and LSP
  phases in `apm install` and `apm update`; failed required service writes exit
  nonzero with a next step instead of silently succeeding. Reported by
  @ryodocx. (#2414)

### Security

- On-prem Azure DevOps Server hosts are no longer misclassified as GitHub
  Enterprise Server when host settings overlap, keeping ADO credentials isolated
  end to end. (by @sergio-sisternes-epam, #2365)
- `apm audit` now scans every governed deploy-tree file for hidden Unicode,
  including files omitted from `apm.lock.yaml`; `--package` remains
  lockfile-scoped. (by @salpers, #2381)
- Corporate git security settings -- SSL CA pins (`http.sslCAInfo`), bare-repo
  protection, and inherited `GIT_CONFIG_*` hardening -- are now preserved when
  APM injects authorization headers for Git operations.
  (by @edenfunf, #2382)

## [0.26.0] - 2026-07-18

### Added

- APM now verifies Python HTTPS traffic against the operating-system trust store
  by default, with `APM_DISABLE_TRUSTSTORE=1` available for certifi-only
  behavior. Explicit `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE` settings still
  take precedence. (by @fangkangmi, closes #2004, #2005)

### Changed

- **BREAKING:** Object-form Git dependencies now reject unsupported keys instead
  of silently ignoring them. Migration: rename `version` to `ref` and remove
  inert `name` fields under `git:`; `apm audit --ci` also rejects altered
  full-SHA `resolved_commit` values. (#2209)

### Fixed

- Transient GitHub preflight failures no longer reject packages that the
  authoritative download can still retrieve; authentication, permission, TLS,
  and not-found failures remain closed. (#2313)
- `apm install` target contraction no longer reintroduces an inactive target's
  removed deployment path, so a fresh checkout converges to an audit-clean
  lockfile in one run. (#2310)
- Selective `apm update <package>` plans no longer report unselected direct or
  transitive dependencies as removed; true removals from the complete
  post-update graph remain visible. Reported by @IldarMinaev. (closes #2291, #2305)
- `apm audit --ci` now reports trusted manifest-driven `ref-consistency`
  remediation before deployment-ledger repair when source identity is
  tampered, avoiding guidance that could entrench the altered lockfile. (#2300)
- Project-scope Gemini, Codex, OpenCode, and experimental Hermes installs now
  prompt for `apm compile` when dependency instructions require root-context
  compilation. Contributed by @sergio-sisternes-epam. (closes #2057, #2293)
- Narrowing project targets now removes unchanged, APM-owned instruction files
  for dropped targets while preserving active-target and user-edited files.
  (#2295)
- `apm prune` now removes departed deployment ownership while preserving shared
  deployments, surviving owners, user-edited files, and failed-cleanup state;
  `apm audit` flags owners absent from the lockfile. (#2292)
- Bare `apm install` now reports a stale persisted `skills:` subset that
  matches no available skill, naming the package plus requested and available
  names while retaining successful install status. Contributed by
  @sergio-sisternes-epam. (#2294)
- Narrowing active targets now removes shared-root skill copies owned only by a
  dropped target while preserving user edits and surviving ownership. (#2299)
- `apm install <pkg>` now works at a filesystem root (e.g. Docker containers
  with `WORKDIR /`) by falling back to `my-project` as the manifest name;
  explicit empty or whitespace-only names are rejected early with a clear error
  -- by @nadav-y (#2200).
- Installing packages that share `.agents/skills` no longer leaves duplicate
  lockfile state or drops prior integrity information when APM must keep a file
  for a later retry. (#2283)
- Virtual-file installs now recover from confirmed GitHub throttling with one
  credential-safe sparse Git attempt while keeping authentication, permission,
  and missing-content failures closed. (#2284)
- Copilot hooks installed with `apm install -g` now resolve from any working
  directory by writing absolute user-scope script commands, while project-scope
  hooks remain repo-relative for portability. Reported by @sproott.
  (closes #2232, #2236)
- `apm uninstall` no longer deletes a shared transitive dependency that a
  surviving direct dependency still needs; uncertain reachability now preserves
  the package until its true last parent is removed. (#2269)
- Release binaries no longer crash with missing Rich Unicode modules when
  `apm deps list` renders non-ASCII package names, and repeated
  `apm runtime setup llm` no longer recurses through TLS setup. (#2264)
- SSH clone failures caused by passphrase prompts or public-key denial now
  include key, deploy-key, and token-backed HTTPS guidance without echoing
  captured SSH output. (#2244)
- Legacy manifests that declared `targets: [all]` are no longer hard-rejected;
  APM treats the field as omitted with a deprecation warning, restoring
  installability for older packages. (by @kotalab, closes #2271, #2272)
- `apm uninstall` and `apm prune` no longer wipe still-installed dependencies'
  merged hooks from harnesses dropped from the project's target list. The wipe
  now matches the target set rebuilt afterward. (closes #2250, #2252)
- `apm prune` and `apm uninstall` now rebuild merged hooks from every surviving
  lockfile package, including transitive dependencies. (by @Shaurya2k06,
  closes #2254, #2256)
- Packages with per-target hook files (for example separate Claude and Codex
  hooks) no longer cross-contaminate sibling tool configs when a dependency
  `targets:` list is set. (by @srobroek, closes #2258, #2259)
- `apm prune` no longer leaves stale, executable hook entries behind for a
  removed package; sibling and manually authored entries remain intact.
  (closes #2245, #2249)
- Narrowing project `targets:` now removes the dropped target's merged hooks and
  ownership sidecar during `apm install`, `apm compile`, or `apm update` while
  preserving hand-authored and still-declared entries. (closes #2253, #2275)
- Windows JSON reports, path diagnostics, Git subprocess resolution, and
  WebSocket shutdown no longer fail on platform-specific path, newline, or
  thread behavior. (closes #2233, #2237)
- `apm update` now automatically repairs a locked dependency whose
  materialized `apm_modules` cache is wholly absent -- including local
  filesystem dependencies -- without prompting for ref-change consent or
  changing any resolved refs. (#2240)
- Azure DevOps dependencies now report real latest versions in `apm outdated`
  and resolve correctly during bounded `apm update`. (closes #2197, #2226)
- Govern policy cache freshness now honors the effective policy's `cache.ttl`;
  malformed refreshes retain the last good policy bytes. (#2235)
- Git-source semver ranges now honor explicit SSH and `prefer-ssh` during tag
  enumeration instead of invoking HTTPS. (closes #2184, #2229)
- HTTPS Git dependency shorthand with custom ports now reparses after APM writes
  it to `apm.yml`. (by @atulya-singh, closes #2203, #2211)
- Codex agent generation now warns when `.agent.md` `tools` restrictions cannot
  be preserved instead of silently widening effective MCP access.
  (by @jstar0, #2186)
- `apm audit --ci` now accepts valid manifestless virtual Claude skills while
  continuing to reject malformed package shapes and real MCP drift.
  (by @hugoguitton-lucca, closes #2207, #2213, #2214)
- Marketplace packages emitted as remote URL or subdirectory sources now
  preserve the package host, path, and ref through `apm install`, fixing
  cross-host enterprise validation and self-hosted GitLab monorepo installs.
  (closes #2190, #2216, #2228)
- HTTP git dependency URLs now preserve custom ports when persisted to
  `apm.yml`, so later commands reconnect to the exact endpoint the user
  specified. (by @atulya-singh, closes #2202, #2210)
- Virtual Claude Skill subpath dependencies now keep `SKILL.md`-derived names
  and unversioned metadata stable across install, frozen cache replay, and
  update, avoiding spurious lockfile rewrites. (#2217)
- Synthetic virtual-package manifests now use canonical LF bytes before hashing,
  so equivalent Windows and Unix installs converge on one lock hash. (#2223)
- Changing a literal Git ref in `apm.yml` no longer silently keeps old bytes;
  `apm install` re-resolves the new ref and preserves the last good deployment
  when the new ref is invalid. (#2219)
- `apm pack` and local-bundle install now have a real binary parity contract,
  and `apm audit --ci` no longer reports clean bundle deployments as orphaned. (#2215)
- Warm policy-cache reads now preserve every enforceable field and strict denial;
  inherited stale policies no longer appear fresh or bypass status and
  executable-approval checks. (#2193)
- `apm install` now keeps complete nested GitLab project paths in its shared
  and persistent clone-cache identities, preventing sibling projects under a
  common group prefix from reusing the wrong repository.
  (by @lidorcg, closes #2191, #2192)
- `apm pack` now emits the `category` field in the Claude marketplace output
  when a package sets it, matching the existing Codex output.
  (by @mbeacom, closes #2188, #2189)
- `apm pack` now matches source-relative skill selectors such as
  `productivity/grill-me` against flattened deployed skill names.
  (closes #2171, #2176)
- `apm update` no longer reports or reinstalls semver dependencies already at
  their locked tag. (by @srobroek, #2165)
- `apm update` no longer produces a plan for branch dependencies already at the
  locked tip, while real tip advances remain visible. (#2212)
- `apm audit` no longer reports drift for skills intentionally excluded by a
  dependency's `skills:` subset filter. (#2177)
- `apm audit --ci` no longer reports false drift for package-relative links in
  nested local dependency skills. (closes #2154, #2179)
- The Windows installer now exposes a version-stable `apm.exe` path for Git Bash
  and direct process launch while preserving the `apm.cmd` shell launcher.
  (closes #2076, #2094)
- `apm update` now re-checks transitive dependencies' own semver ranges at any
  depth, so newly published matching versions are no longer ignored.
  (by @nadav-y, #2053)

### Performance

- Best-effort commits API lookups now fall through promptly to Git when
  rate-limited, avoiding multi-minute dependency-resolution stalls. (#2238)

## [0.25.0] - 2026-07-12

### Added

- The Contributor Dashboard now includes triaged-issue views, inline comments,
  bulk pull-request actions, and direct navigation to active Copilot sessions.
  (by @sergio-sisternes-epam, #2043)
- GitHub policy discovery now checks `.github-private` before `.github`, so
  organizations can keep `apm-policy.yml` private without changing existing
  fallbacks. (by @sergio-sisternes-epam, #2058)

### Changed

- `apm compile --target`, compile help and errors, and `apm init --target`
  now use one canonical target catalog, so every advertised target is accepted
  consistently. (closes #2138, #2147; #2155)
- Generated hooks now use canonical upstream contracts: Claude matcher/hooks
  nesting, Kiro v1 schema, Copilot's required top-level version, and provenance
  outside vendor payloads. (closes #2062, #2071, #2128, #2157; #2155)
- Homebrew formula updates now use the tap's daily poller instead of an obsolete
  PAT-backed dispatch, restoring release propagation without cross-repository
  credentials. (#2088)

### Fixed

- `apm install` now fails before commit when declared plugin components or a
  requested `--skill` are missing, and total positional-URL failure exits `1`.
  (closes #2103, #2116, #2126; #2155)
- Failed global Claude installs now clean up bootstrap state, corrected cyclic
  dependency graphs resume without deleting `apm_modules`, and exception output
  routes through the command logger. (closes #2129, #2140, #2161; #2155)
- `apm audit --ci` now detects both changed and removed MCP declarations from
  local-path sub-packages. (closes #2127, #2136; #2155)
- Contracting the target set now reconciles `deployed_files`, removes
  APM-managed MCP servers from dropped targets, and safely adopts exact matches
  from legacy lockfiles. (closes #2139, #2149, #2158; #2155)
- Manifest and policy parsers now reject invalid identity values and unknown
  policy keys. Migration: quote numeric manifest versions and use the declared
  mapping/list types for policy blocks. (closes #2137; #2155)
- `apm compile --clean` now removes the stale context artifact when the final
  primitive is removed. (closes #2130; #2155)
- `apm uninstall` now transfers shared deployed-file ownership to a surviving
  package and persists deployment state atomically. (closes #2148, #2160; #2155)
- Semver install and update now preserve Azure DevOps bearer authentication and
  retry a stale PAT `401` with the Azure CLI bearer. (closes #2150, #2156; #2155)
- `apm prune` and `apm deps list` now treat nested `apm.yml` files as part of
  their installed parent package instead of exposing or deleting them as
  top-level orphans. (#2092)
- `apm pack` now selects `.apm/` as the authoritative source only when it exists,
  preserves root plugin directories after `apm init`, and fails closed on invalid
  explicit `includes:` paths. (#2122)
- Azure DevOps marketplace checks now preserve suffix-free `/_git/<repo>` URLs
  and pass Azure CLI bearer authentication through to `git ls-remote`.
  (closes #2119, #2121)
- `apm install` now removes stale deployment records for inactive targets, so
  fresh checkouts can return `apm audit --ci` to green. (by @edenfunf, closes
  #2059, #2114)
- `apm install --target intellij` now configures JetBrains Copilot MCP support
  while routing package file primitives through the Copilot profile.
  (by @sergio-sisternes-epam; closes #1957) (#2041)
- The Windows installer now exposes a version-stable `current\apm.exe` on
  `PATH` (via a junction to the active release bundle) alongside the existing
  `bin\apm.cmd` shim, so Git Bash and Python `subprocess.run(["apm", ...])`
  resolve `apm` without `cmd.exe` PATHEXT expansion. (closes #2076) (#2094)

### Performance

- Deployment-ledger reconciliation now uses indexed mutation paths, avoiding
  quadratic scans as deployment history grows. (closes #2159; #2155)
- Dependency lookup, HTTP cache enforcement, marketplace ref selection, and
  host classification now use indexed or cached paths, avoiding repeated linear
  scans at scale. (by @sergio-sisternes-epam, #2124)

## [0.24.1] - 2026-07-10

### Fixed

- Skill ownership tracking now keys on the full `owner/repo` identity, so
  packages with the same leaf name no longer suppress collision warnings or
  claim the same deployed files. (by @nadav-y, #2052)
- Repeated `apm install` runs now preserve existing LSP server and config state
  before lockfile comparison, avoiding no-op rewrites caused only by
  `generated_at`. (by @paul-ww, closes #2078, #2079)
- OpenAPM v0.1 now defines deterministic Antigravity glob frontmatter and
  limits `AGENTS.md` deduplication to resolved instruction files, preventing
  unrelated rule files from suppressing instructions. (#2087)
- Codex MCP installs and stale-server cleanup now preserve literal Windows
  path keys in `config.toml` instead of rejecting or corrupting per-project
  preferences. (closes #2075, #2100)
- `apm audit --ci` no longer reports transitive MCP servers from local-path
  sub-packages as orphaned configs. (by @edenfunf, closes #2081, #2084)
- In-repository plugins from SSH-registered GitLab and generic git
  marketplaces now preserve SSH transport in generated `git:` and `path:`
  dependencies. (#2091)
- GitHub and package-registry dependency identities are now case-insensitive,
  preventing duplicate lock, cache, and install paths while preserving
  case-sensitive paths for unknown git hosts. (closes #2073, #2098)
- `apm deps tree` no longer repeats same-repository virtual packages, keeping
  large monorepo dependency trees accurate and scannable. (#2093)
- Claude user-scope MCP installs now honor `CLAUDE_CONFIG_DIR`, with
  `~/.claude.json` retained as the fallback. (closes #2060, #2096)
- Dev dependencies now survive `apm prune`, pass `apm audit --ci`, and remain
  represented in lockfile and MCP config checks. (by @sergio-sisternes-epam,
  closes #2033, #2102; supersedes #2042)
- `apm deps list` now matches local transitive dependencies by their canonical
  install path instead of incorrectly reporting valid packages as orphaned.
  (closes #2068, #2099)
- Failed installs from unrecognized self-hosted GitLab hosts now suggest
  `GITLAB_HOST`, `APM_GITLAB_HOSTS`, or an explicit `git:` plus `path:` entry.
  (by @rrazvd, closes #2066, #2074)
- `apm update` now reconciles MCP and LSP servers after an accepted plan,
  removing stale runtime config and recording newly declared servers.
  (by @cffnpwr, closes #2077, #2085)

## [0.24.0] - 2026-07-05

### Added

- `apm install` and `apm compile` now emit Antigravity-native `trigger: glob`
  and `globs` frontmatter in `.agents/rules/*.md`, and `apm compile` omits
  instructions from `AGENTS.md` when they already exist in `.agents/rules/`
  (compile-time dedup). (by @okamiconcept, #1984)
- `apm config list` is now available as a discoverable alias for `apm config
  get` with no key, listing all resolved configuration values. (by @WilliamK112,
  #1991)

### Security

- Artifactory registry-proxy ZIP installs now use the shared safe-extraction
  path with traversal, symlink, and zip-bomb guards instead of direct ZIP
  extraction. (by @fallintoplace, #1948)
- `apm runtime setup codex` now verifies GitHub Releases SHA-256 asset digests
  before extracting downloaded archives. (by @fallintoplace, #1949)
- Marketplace plugin `bin/` executables now deploy with user-only `0o700`
  permissions (group/other bits cleared) and legacy `bin_deploy.deny` GitHub
  forms are normalized before matching. (by @WilliamK112, #1971, #2024)

### Performance

- `apm install` with a committed lockfile no longer re-resolves branch-pinned
  and tagless locked dependencies over the network -- the tiered ref resolver's
  L0 cache is seeded from the lockfile before resolution runs (2 commits-API
  calls -> 0 on a 1-direct + 1-transitive branch-pinned install), skipped under
  `--update`/`--refresh`. (by @srobroek, #1973)
- `apm install` and `apm outdated` now issue a single `git ls-remote` per
  repository when resolving multiple semver git dependencies that share one
  upstream, cutting network round-trips for monorepos with many shared-origin
  deps. (by @srobroek, #1975)
- Repeated `git config` subprocess calls during cache operations were collapsed
  from 3 to 1 per repository, and promisor config is now applied on the clone,
  cutting process-spawn overhead on `apm install` and `apm update`. (by
  @srobroek, #1974)
- `apm compile` fast-paths universal (`**`) `applyTo` matching by reusing the
  built directory-analysis cache, speeding up compilation for repos with many
  universal instructions. (by @WilliamK112, #1993)

### Fixed

- `apm install` no longer aborts with a false "package not accessible" error
  when GitHub's API rate limit (primary 60/hr or secondary concurrency) throttles
  the pre-flight probe; a throttled response is now treated as indeterminate and
  the download step confirms the package. Genuine 404s and permission 403s still
  fail closed. (#2032)
- Generated `CLAUDE.md` now uses a single H1 title with nested H2/H3 sections,
  fixing duplicate top-level headings in Claude Code. (by @WilliamK112, #2016)
- `apm install` now deploys hook script directories as self-contained bundles
  for Claude-family targets, Copilot, and Kiro so sibling helper modules resolve
  at runtime, and JS/TS hook bundles get a minimal module-type `package.json`
  sidecar so a consumer repo's `type: module` no longer breaks CommonJS hooks.
  (closes #2023, #2025)
- Combined hook manifests such as `claude-codex-hooks.json` now deploy to every
  named target instead of only the last suffix target, so one deprecated
  filename-routed manifest still reaches both Claude Code and Codex. (by @garyj,
  closes #2020, #2021)
- Copilot hooks declared with Claude-shape event names (`PreToolUse`,
  `PostToolUse`) are now renamed to Copilot's camelCase during merge, fixing a
  casing mismatch that left the hooks inert. (closes #1977, #1979)
- `apm audit --help` now describes the command's full scope -- hidden-Unicode
  scanning, drift detection, and lockfile/policy checks -- instead of naming
  only Unicode scanning. (by @WilliamK112, #2017)
- `apm mcp install --help` now surfaces the forwarded `apm install` options
  inside the command description under a clearer "Forwarded install options"
  heading. (by @WilliamK112, #2018)
- `apm pack` now packs dependency content exclusively from lockfile-attested
  `deployed_files`, verifying each against its recorded SHA-256 before bundling,
  so tampered or unattested content fails the pack instead of shipping silently.
  This closes a supply-chain provenance hole in both `--format apm` and `--format
  plugin`; unattested dependency hooks/MCP config is no longer packed and
  directory entries are walked with per-child symlink containment. (closes #1999,
  #2013)
- `apm install --frozen` no longer spuriously rejects private Git dependencies
  on non-default hosts (Bitbucket Server, GitLab, GitHub Enterprise); lockfile
  matching now uses the same host-qualified identity as `apm install`. (closes
  #1996, #2011)
- Self-hosted Git hosts such as GitBucket that serve smart-HTTP only at the
  `.git` path now install over anonymous HTTPS -- `apm install` no longer drops
  the `.git` suffix. (by @mia106dev, closes #1995, #1997)
- `apm install` and `apm uninstall` no longer strip comments from `apm.yml` when
  updating dependency entries, so inline annotations and section notes survive.
  (closes #2000, #2012)
- `apm pack` now emits a `marketplace.json` the Copilot App accepts when the
  manifest `name` contains dots or underscores: the `name` is normalized to
  kebab-case with a warning naming the original and emitted values, while
  internal resolution keeps the original name. (by @sergio-sisternes-epam, #2008)
- `targets:`, `skills:`, and `alias:` on a `path:` dependency entry are no longer
  silently ignored during `apm install`, and now round-trip on serialization.
  (by @sergio-sisternes-epam, closes #1982, #1987)
- Self-defined stdio MCP env `${VAR}` placeholders now resolve from the
  install-process environment for Claude Code and Codex instead of being written
  verbatim. (closes #1963, #1966)
- `apm audit --ci` no longer reports phantom drift for root-local hook files when
  audit replay writes into a scratch project root. (closes #1978, #1980)

## [0.23.1] - 2026-06-29

### Fixed

- `apm audit --ci` no longer reports a false `content-integrity` hash-drift
  failure when a deployed text file is checked out with Windows (`\r\n`) line
  endings on one platform and POSIX (`\n`) line endings on another. Per-
  deployed-file hashes are now computed over canonical content (UTF-8 text
  normalized `\r\n` -> `\n` with a lone `\r` preserved so the carriage-return
  smuggling vector is still caught, binary hashed raw), so they match across
  platforms; lockfiles recorded on Windows before this fix re-record once on
  the next `apm install`. (#1952, #1959)

- `apm install <bundle> --skill X` is now properly additive: a later
  `apm install <bundle> --skill Y` adds `Y` on top of the existing pin instead
  of silently removing the previously deployed `X` from disk. Reset the pin to
  the full bundle with `--skill '*'`, or drop a single skill by editing the
  `skills:` list in `apm.yml` and re-running `apm install`. (#1955)

## [0.23.0] - 2026-06-28

### Added

- Added a general-purpose lifecycle hooks framework: embed shell-command or
  HTTPS-webhook scripts in `apm.yml` under a `lifecycle:` key that fire at
  `pre`/`post` install/update/uninstall events, gated behind `apm lifecycle trust`
  so nothing runs without explicit consent. The new `apm lifecycle` command
  (`init`/`validate`/`test`/`trust`/`untrust`) manages and dry-runs them, with
  cross-platform Windows support. (by @sergio-sisternes-epam) (#1798, #1947)
- `apm view <package> versions` now routes plain shorthands (e.g.
  `acme/web-skills`) to the configured default registry, matching `apm install`
  routing. Added `--registry [NAME]` for explicit control: bare `--registry` uses
  the lockfile entry or configured default, `--registry NAME` forces a named
  registry, and a full git URL forces the git path. (by @nadav-y) (#1938)

### Removed

- **BREAKING:** Removed the legacy `.chatmode.md` primitive format and
  `chatmodes/` directory support across discovery, integration, the watcher, and
  extension maps. Use `.agent.md` files in `.apm/agents/` instead. (closes #840)
  (#1931)

### Fixed

- Fixed startup version-check hint to reference `apm self-update` instead
  of the deprecated `apm update` command. (by @syf2211; closes #1939) (#1943)
- Fixed GFM table rendering in the documentation site by enabling `markdown.gfm` in the Astro
  config, restoring pipe tables, strikethrough, and task-list support for all `.mdx` content.
  (by @syf2211; closes #1940) (#1944)
- `apm outdated` tag-pattern matching for monorepo virtual subdirectory
  dependencies now derives the `{name}` segment from the `virtual_path`
  basename (e.g., `packages/my-pkg` -> `my-pkg`), aligning with `apm update`
  behavior. (by @kevinbeier-enbw; closes #1893) (#1893)
- Skipped startup update checks for unknown `apm` commands and bare help
  invocations so invalid CLI input fails without update-check latency. (by
  @maro114510) (#1541)
- Fixed `apm install` lockfile pruning when all `apm.yml` dependencies are
  removed, so stale `apm.lock.yaml` entries no longer survive. (by @nadav-y)
  (#1926)
- Fixed `apm update` final summary counts so unchanged re-materialized
  dependencies are not reported as updated. (by @nadav-y) (#1927)
- Fixed spurious version-range diffs for cached transitive registry
  dependencies during `apm update`. (by @nadav-y) (#1921)
- Fixed `apm install -g --mcp NAME` ignoring the package `targets:` field and
  `--target` flag at user scope; previously user-scope MCP install wrote to all
  detected runtimes unconditionally, creating unintended folders (e.g. `~/.kiro/`)
  when a package targets only a subset. (by @sergio-sisternes-epam) (#1941)
- Applied six `--help` and flag-naming consistency fixes from the CLI Consistency
  Report: surfaced the `apm deps update` deprecation and `apm install --runtime`
  legacy-alias status in help text, dropped the misleading `vscode` runtime value,
  and promoted `apm compile --force-instructions` as the primary flag (`--no-dedup`
  kept as a hidden alias). (by @sergio-sisternes-epam; closes #1928) (#1929)
- Fixed `apm preview <script>` crashing with `ValueError: too many values to
  unpack` by unpacking all three values returned by the auto-compile step. (by
  @fmferrari) (#1721)
- Fixed two false-positive `unintegrated` drift reports in `apm audit --ci` by
  honoring per-dependency `targets:` and the plural `targets:` key during drift
  replay. (by @sergio-sisternes-epam) (#1930)

### Security

- Bumped `llm` to `>=0.28` (resolved to 0.31) to clear the Critical code-injection
  advisory GHSA-g76p-4vg5-f4qh (Dependabot #62) affecting `llm <= 0.27.1`, and
  raised the `llm-github-models` floor to `>=0.18.0`. Forced patched transitive
  `vite` (`>=7.3.5`) and `esbuild` (`>=0.28.1`) in the `docs/` site via
  `package.json` overrides to clear GHSA-fx2h-pf6j-xcff, GHSA-v6wh-96g9-6wx3,
  and GHSA-g7r4-m6w7-qqqr (Dependabot #68, #69, #65). (#1936)

## [0.22.0] - 2026-06-26

### Added

- Per-dependency `targets:` scopes a dependency's target-specific primitives
  to selected harnesses (for example `targets: [copilot, claude]`), preventing
  hooks from leaking across tools. Filename-suffix hook routing
  (`*-<harness>-hooks.json`) is deprecated. (#1902)
- Executable Trust Governance v1 (#1875): executable trust is now one concept
  with one resolver and deny-wins precedence. Organizations can now declare an
  `executables:` block in `apm-policy.yml` (`deny_all`, `deny`, `require`,
  `recommend`) that is carried through policy inheritance, closing the
  GRANT/MANDATE asymmetry where projects could allow executables but orgs
  could not deny them. Org `deny` patterns support `fnmatch` globs (e.g.
  `evil/*`) so an admin can block a whole publisher fleet-wide; the GRANT
  side (`allow`/`recommend`/`require`) is exact-match in v1. A single deny-wins precedence resolver
  (`resolve_exec_decision`) is now shared by both the install gate and the
  `apm audit` policy checks, so the gate and the audit can never disagree.
  Precedence (first match wins): org `deny_all`/`deny` > user deny > project
  deny > project allow > user allow > org `recommend` > default-deny. The lockfile records a
  per-dependency `exec_status` (`deployed`, `gated_pending_approval`,
  `denied`, `absent`). No cryptographic signing or `enforce`-mandate
  execution is introduced in v1 (an unverified `enforce` rung fail-safe
  degrades to `recommend`). (by @sergio-sisternes-epam; closes #1873) (#1875)
- `apm policy explain <pkg>` prints the effective executable-trust decision
  for a package: whether it is allowed, the deciding policy layer, and any
  layers it shadows. `apm doctor` adds a fleet-level executable-trust drift
  check that flags packages allowed locally but denied by org policy. (#1875)
- `apm approve --recommended` bulk-accepts an organization's `recommend`
  set, and `apm approve --list` shows the effective trust state of every
  installed package with executables. (#1875)
- The shared gh-aw workflow `.github/workflows/shared/apm.md` exposes an optional `apm-version` import input that pins the apm CLI version for both the pack and restore `microsoft/apm-action` steps (so the two cannot skew), surviving `gh aw update` without hand-editing the vendored file. Omitting it falls through to the action's pinned default via a gh-aw schema default, so non-opting consumers stay reproducible instead of floating to `latest`. (#1842)
- `apm config set target <env>` configures a default install target so a bare
  `apm install` deploys to it -- set the target once, then install everywhere
  without repeating `--target`. Precedence is `--target` > `apm.yml` `target:` >
  config default > auto-detect, and `apm config get/unset target` inspect and
  clear it. (#1881)
- Org-wide policy discovery now cascades through candidate repo names
  (`.github`, then `.apm`, then `_apm`) and speaks the Azure DevOps Items
  API, so Azure DevOps organizations -- which forbid repo names that begin
  or end with `.` -- can host an APM governance policy repo for the first
  time. (by @sergio-sisternes-epam; closes #1813) (#1830)
- `apm compile -g` / `--global` compiles global (apply_to-less) instructions
  into user-scope root context files (`~/.claude/CLAUDE.md`,
  `~/.codex/AGENTS.md`, ...). `apm install -g` now prints a read-only hint
  pointing at it; no root context file is written on install. (closes #1485)
  (#1632)
- Each `apm.lock.yaml` dependency entry now records the installed package's own
  `name` and `version` -- for direct and transitive deps across git, local,
  registry, and cached sources -- so dependency inventory and upgrade planning
  are answerable straight from the lockfile. (closes #1888) (#1904)
- `apm config` gains `self-update.channel` and `self-update.install-dir` keys
  so `apm self-update` reads persisted non-secret installer defaults;
  credentials, tokens, and mirror URLs stay out of persisted config. (closes
  #667) (#1915)

### Changed

- **BREAKING:** Windsurf (Devin Desktop) skills now deploy to the cross-tool
  `.agents/skills/<name>/SKILL.md` path instead of `.windsurf/skills/`, joining
  the other five harnesses. Existing `.windsurf/skills/` deployments are
  orphaned (not auto-migrated) on next `apm install`; opt out with
  `--legacy-skill-paths`. (refs #1520) (#1802)
- Azure DevOps marketplace metadata now resolves through the Azure DevOps
  Items API instead of cloning the whole repo, with transparent fallback to
  the existing git path when REST is unavailable. (by @Aaryan-Dadu; closes
  #1808) (#1852)
- Executable-trust vocabulary is unified onto one noun, `executables`.
  `apm approve` / `apm deny` now default to the project `apm.yml`
  `executables: {allow, deny}` block (the committed, team-wide admin
  decision); pass `--user` to write personal consent to
  `~/.apm/config.json` (the lowest-authority, machine-local override that
  can only narrow). (#1875)
- The `required-packages-deployed` audit check now asserts package
  PRESENCE in the lockfile rather than materialized `deployed_files`, so an
  install SUCCEEDS when a required package is present-but-parked (its
  executables gated pending approval) and prints a one-command remedy
  instead of hard-failing. A separate `required-executable-untrusted`
  signal hard-fails CI when a required package's executables are untrusted.
  (#1875)

### Deprecated

- The project `allowExecutables:` block is deprecated in favor of
  `executables.allow`. It remains a read alias for one minor cycle and is
  migrated to `executables.allow` on the next `apm approve`/`apm deny`
  write. The org `bin_deploy` deny policy is folded into
  `executables.deny[bin]` as a deprecated alias. (#1875)
- The org `executables.enforce` tier (the v2 mandate rung) is accepted but
  INERT in v1: writing it emits a validation warning and the resolver
  degrades it to `recommend` (no force-execute; a user deny still
  overrides). (#1875)

### Removed

- **Breaking (security):** executable dependencies -- including MCP servers and
  canvas extensions -- now require explicit, persistent approval via `apm approve`,
  closing the gap where canvas extensions were trusted per-run. The
  `--trust-canvas-extensions` flag is removed as a consequence; canvas extensions
  are now governed by the executable-trust gate like every other executable
  surface. (by @sergio-sisternes-epam) (#1865)

  ```diff
  - apm install --trust-canvas-extensions   # before: per-run trust flag
  + apm approve <pkg>                        # after: one-time, persistent approval
  ```

  CI / non-interactive pipelines that previously passed the flag should
  instead pre-seed approvals before `apm install`, e.g.
  `apm approve <pkg>`, so the gate finds the package already trusted and
  never prompts.
- The standalone `~/.apm/approvals.yml` personal-consent file is removed;
  its contents are migrated into `~/.apm/config.json` under
  `executables: {allow, deny}` on first read (net-new control-surface
  files = 0). (#1875)

### Fixed

- Reinstalling on Windows no longer falsely re-reports unchanged files as
  freshly installed. A dependency whose source carries CRLF line endings
  (text-mode checkout or `core.autocrlf`) now adopts the already-deployed LF
  file, so no-op installs report `(files unchanged)` as they do on
  Linux/macOS. (#1916)
- `apm update` on a registry semver dependency now re-resolves and re-downloads
  when a newer matching version exists, instead of leaving the old version in
  place; registry deps are now first-class across install, update, and every
  display surface. (by @nadav-y) (#1908)
- APM-written deployed text files now use LF line endings on every platform,
  so identical content no longer produces different
  `local_deployed_file_hashes` / `deployed_file_hashes` between Windows and
  Linux (which previously churned the lockfile across machines and CI).
  (#1913)
- `apm install <pkg>@<marketplace>` now preserves GitLab and other
  non-GitHub hosts from url-type marketplace plugin sources, so auth
  resolution no longer falls back to `github.com` for those installs.
  (by @sergio-sisternes-epam; closes #1848) (#1853)
- `apm pack` no longer drops the per-plugin `version` field for INTERNAL or
  private `github.com` marketplace repos; all GitHub host types now resolve
  metadata through the REST Contents API instead of the raw CDN, which
  returned 404 for private repos. (by @sergio-sisternes-epam) (#1854)
- `apm audit --ci` no longer flags pinned remote dependencies declared by
  local-path sub-packages as orphaned when they are resolved transitively.
  (by @sergio-sisternes-epam; closes #1846) (#1855)
- `apm update` stale-file cleanup no longer deletes a file when another
  installed package also deploys one at the same path; a cross-package
  ownership guard now excludes shared paths from the stale set.
  (by @sergio-sisternes-epam; closes #1831) (#1856)
- `apm install -g --target codex` now honors `CODEX_HOME` for user-scope
  Codex MCP config writes, falling back to `~/.codex/config.toml` when unset.
  (closes #1861) (#1863)
- Windows installer staging now honors `APM_TEMP_DIR` and reports actionable
  guidance when the temporary staging root is not writable. (closes #1874)
  (#1876)
- Windows pip fallback no longer terminates early when native pip writes stderr
  under `$ErrorActionPreference = "Stop"`. (closes #1874) (#1876)
- `apm install plugin@marketplace` now correctly fetches from the
  marketplace's registered `--ref` branch instead of silently falling back
  to the repository's default branch. Root cause: `resolve_marketplace_plugin`
  did not propagate `source.ref` to downstream resolution calls. Covers both
  GitHub-family hosts (ref appended to canonical as `#ref`) and GitLab-hosted
  marketplaces (ref injected into `DependencyReference`). Guards prevent
  double-injection when a plugin's own dict source already carries an explicit
  `ref`, and skip `main`/`HEAD` as implicit defaults. (by @chkp-roniz,
  #1880; mirrors #1824)
- GitLab archive URLs with slash-containing branch names (e.g.
  `feat/my-feature`) now produce correctly-formed Artifactory-proxyable
  filenames. The slash is preserved in the path segment (as the GitLab
  archive API expects) but replaced with `-` in the archive filename,
  matching GitLab's own naming convention. Previously,
  `PROXY_REGISTRY_ONLY=1` installs from such branches returned HTTP 404
  from the proxy because the generated filename contained a literal slash.
  (by @chkp-roniz, #1880; fixes the proxy scenario not covered by #1824)
- `apm install <pkg> --target X` in a directory with no `apm.yml` now persists
  the selected harness(es) into the auto-created manifest's `targets:`, so a
  later bare `apm update` redeploys to the same targets without re-specifying
  `--target`. (closes #1743) (#1901)
- `apm update` / self-update on macOS no longer prints `-e` literally before
  each colored line (caused by invoking `install.sh` under `/bin/sh`), and now
  shows a progress bar during binary download. (by @nadav-y) (#1872)

### Security

- The `allowExecutables` default-deny gate now enforces `mcp` server writes and
  `canvas` extensions in addition to `hooks` and `bin`, bringing all four executable
  surfaces under one approval model. `apm approve` decisions are also stored
  user-local in `~/.apm/approvals.yml` instead of the committed project `apm.yml`,
  so cloning a repository no longer silently inherits another developer's executable
  approvals. (by @sergio-sisternes-epam) (#1865)

## [0.21.0] - 2026-06-19

### Added

- `apm audit` now surfaces unmanaged files in governance directories as a single enriched report: each finding states a factual reason (`not tracked in apm.lock.yaml`), a lazy primitive-type tag (`[type: skill|agent|instruction|mcp]`), and a deny-conflict note (`matches deny rule (<pattern>)`) when the path matches the policy's own `dependencies.deny` / `mcp.deny`. A new `unmanaged_files.exclude` policy key suppresses known harness-managed paths, and a symlink guard prevents following links out of the workspace. This is drift / divergence visibility, not supply-chain-attack prevention. (closes #1775) (#1793)
- Azure DevOps is now documented as a first-class marketplace authoring host: a `marketplace.sourceBase` of `https://dev.azure.com/{org}/{project}/_git` composes relative package sources and preserves the `dev.azure.com` host through to the consumer (authenticated with `ADO_APM_PAT`). The end-to-end authoring -> consume path is pinned by a hermetic test. (closes #1010) (#1810)
- `apm install --target antigravity` and `apm compile -t antigravity` add
  Google Antigravity CLI (`agy`, successor to Gemini CLI) as a new target.
  Instructions deploy as rules to `.agents/rules/<name>.md`, skills to
  `.agents/skills/<name>/SKILL.md`, hooks merge into a single
  `.agents/hooks.json` using Antigravity's native schema
  (`PreToolUse`/`PostToolUse`/`PreInvocation`/`PostInvocation`/`Stop`), and
  MCP servers write to a dedicated `.agents/mcp_config.json` (project) or
  `~/.gemini/config/mcp_config.json` (`--global`). `compile` emits `AGENTS.md`.
  Antigravity shares the cross-tool `.agents/` root, so it is explicit-only:
  select it with `--target antigravity` or in `apm.yml` `targets:`; it is
  never auto-detected and is not part of `--target all`. (by @sergio-sisternes-epam;
  closes #1650) (#1770)
- Two additive, default-off policy keys under the existing `security:` namespace: `security.integrity.require_hashes` makes `apm install` fail closed when any non-local lockfile entry lacks a content hash, and `security.audit.fail_on_drift` makes `apm audit` exit non-zero when the workspace drifts from the lockfile. Both only tighten through policy inheritance. (#1794)
- MCP dependencies can now carry harness-specific passthrough keys (for example Claude Code's remote-MCP `oauth` block with `clientId`/`callbackPort`); previously any key outside the modeled set was silently dropped on render. Passthrough keys round-trip into the generated config for every installed harness and cannot shadow a modeled field (`command`/`url`/`headers`/`env`/...), which are rejected with a warning. A future fail-closed tightening to an explicit `extra:` block is tracked in #1806. (closes #1670) (#1765)
- `apm install owner/repo#ref` now routes to the configured default registry (project `registries.default` or `registry.<name>.default true` in `~/.apm/config.json`) instead of probing GitHub. A version selector (`#<ref>`) is required; omitting it exits `1`. Non-semver selectors (`stable`, `main`, a branch name, or any opaque string) are exact-matched against the registry's published version list. Use the `git:` URL form in `apm.yml` to force the GitHub path. (#1816)
- `apm lock export --format cyclonedx|spdx` emits a standard SBOM inventory of installed packages, and a new declared-license recorder stores each package's manifest-declared license (`apm.yml` `license:` / `plugin.json`) in the lockfile after offline SPDX-id validation. APM records what a package declares -- it does not scan LICENSE text or gate installs on a license. (closes #1777) (#1820)
- `apm install` / `apm pack` can now deploy an experimental Copilot-only `canvas` primitive: a package declaring `.apm/extensions/<name>/` ships verbatim to `.github/extensions/<name>/` (or `~/.copilot/extensions/<name>/` with `--global`), where Copilot CLI discovers it in-session. The surface is gated twice -- `apm experimental enable canvas` plus `--trust-canvas-extensions` for dependency-provided canvases -- and is fail-closed when the flag is off. (#1689)
- `apm install` now blocks dependency-provided executables (hooks and `bin/`) by default, mirroring npm v12's default-deny model. A dependency's hooks or binaries deploy only after explicit approval in an `allowExecutables` block of `apm.yml`, managed via `apm approve` / `apm deny`; root-authored content and text-only primitives are unaffected. (#1723)
- `apm compile --global` / `-g` compiles user-scope root context files such as
  `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, and `~/.gemini/GEMINI.md` from
  globally installed instructions. Compilation stays explicit; `apm install -g`
  prints a one-line hint pointing at `apm compile -g` when global instructions
  land on a root-context-only target, but writes no root context file. (#1632)

### Changed

- Windsurf skills now deploy to the cross-tool `.agents/skills/<name>/SKILL.md` path (was `.windsurf/skills/`), converging with Copilot, Cursor, Codex, Gemini, and OpenCode. Pass `--legacy-skill-paths` or set `APM_LEGACY_SKILL_PATHS=1` to restore the per-client `.windsurf/skills/` layout. The lockfile pack-time cross-target skill map for Windsurf is swept separately in #1805. (closes #1520) (#1802)

### Removed

- `apm marketplace publish` command and consumer-repo fan-out workflow; consumers should run `apm install --update` instead. (#1134)
- `apm marketplace doctor` subcommand alias (deprecated); use `apm doctor` instead. (#1134)

### Fixed

- Registry deps with non-semver version selectors (e.g. `stable`, `main`) no longer report perpetual `outdated`. The drift check now uses literal equality for non-semver registry pins rather than range comparison, which always returned `True` against a semver range. (#1816)
- Non-semver registry version selectors are now exact-matched against the registry's published version list at install time. Previously they were rejected with "not a valid semver range". (#1816)
- Cursor hook integration: emit required top-level `version: 1` in `.cursor/hooks.json`.
  Affected versions: v0.14.1-v0.20.0. Hooks were silently ignored by Cursor on those
  versions. Run `apm install` (or `apm install --target cursor`) to repair existing
  installations. (closes #1823) (#1840)
- `apm update --target` help text now lists `kiro` as a valid example
  target, matching `apm install`. (#1821)
- `apm marketplace check` no longer fails with exit 128 for entries on
  non-default hosts, including relative entries composed onto
  `marketplace.sourceBase` (self-managed GitLab / GHES / Azure DevOps). It now
  resolves each entry against its effective host and per-org token, matching
  `apm pack`; local `./` packages skip the network.
  (closes #1762, follows up #1736)
- Policy inheritance no longer drops `fetch_failure`, `registry_source`, and `bin_deploy` when a policy `extends` another; these fields now carry and tighten through the merge like sibling sections. (closes #1778) (#1791)
- `apm install` no longer silently ignores MCP servers declared in `devDependencies.mcp`; dev MCP configs and lockfile entries now stay in sync on fresh installs. (closes #1780) (#1787)
- `apm compile` now honors `managed_section` mode on distributed root
  `AGENTS.md` and `--single-agents` writes, preserving hand-authored
  content outside the APM markers. (closes #1764) (#1768)
- `apm install` now removes orphaned skill directories when a package is uninstalled or its skills are renamed. Previously, individual files were deleted but the skill folder remained with a "Refused to remove directory entry" warning. (closes #1483) (#1767)
- `apm install --skill <name>` now merges additively with skills already pinned for the same package in `apm.yml` instead of overwriting them, so installing a second skill subset no longer drops the first. (#1786)
- `apm publish` and the registry resolver no longer emit stale `tar.gz` / `--tarball` references after the switch to zip-by-default; help text, docs, and extractor paths now match the actual artifact format. (#1779)
- `apm marketplace` now propagates `--ref` to relative plugin sources, so pinning a marketplace ref resolves nested relative packages at that ref instead of the default branch. (closes #1811) (#1824)
- `apm pack` now substitutes the `{name}` placeholder during marketplace version resolution; previously the literal `{name}` was left unresolved, breaking version lookups for templated entries. (closes #1822) (#1841)
- `apm outdated` now degrades gracefully when a single dependency check fails, reporting the error for that entry instead of crashing the whole command. (#1836)

## [0.20.0] - 2026-06-11

### Added

- `apm install --target kiro` deploys Kiro IDE steering, skills, hooks,
  and MCP config to the documented `.kiro/` layout. (by @TibRib; closes #702) (#1741)
- APM now catches accidental subpath embeds in git URLs (for example, `org/repo/skills/name.git`) and points at the supported `path:` key form. (#1740)
- SHA-pinned dependencies now stay current automatically: `apm update` resolves the newest annotated release tag, rewrites the pin, and `apm outdated` reports drift. (#1738)
- `apm install --target hermes` and `apm compile -t hermes` add the Hermes
  agent (Nous Research) as a new experimental target (opt in via
  `apm experimental enable hermes`). Skills deploy to `.agents/skills/<name>/SKILL.md`
  (project) or `~/.hermes/skills/<name>/SKILL.md` (`--global`), `compile`
  emits `AGENTS.md`, and MCP servers are written to the `mcp_servers:` block
  of `~/.hermes/config.yaml` (written atomically with `0o600` perms, preserving
  unrelated config keys and refusing to overwrite a malformed file). `HERMES_HOME`
  overrides the Hermes home directory. See the [Hermes integration guide](https://microsoft.github.io/apm/integrations/hermes/). (#1726)
- Enterprise marketplace authors can stop repeating shared git base paths by
  setting `sourceBase` (one line replaces repeated URLs), while host-prefixed,
  full-URL, and local entries remain per-entry overrides. (#1736)
- `apm marketplace add` now accepts git URLs with `#ref`, local file paths,
  and hosted `marketplace.json` URLs -- so teams can consume private,
  offline, or hosted catalogs without publishing a GitHub repo (closes
  #676). (#1739)
- Enterprise bootstrap mirror mode (`APM_RELEASE_METADATA_URL`, `APM_RELEASE_BASE_URL`, `APM_INSTALLER_BASE_URL`, `APM_PYPI_INDEX_URL`, `APM_NO_DIRECT_FALLBACK`) routes `install.sh`, `install.ps1`, and `apm self-update` through internal mirrors with fail-closed public fallback; closes #1680. (#1733)
- `apm pack --archive-format [zip|tar.gz]` escape hatch (default `zip`) lets
  CI pipelines that depended on the previous `.tar.gz` default opt back in without
  changing the project default. Passing `--archive-format` without `--archive` is
  now a `UsageError`. (#1720)

### Changed

- **BREAKING:** `apm pack --archive` now produces `.zip` by default instead of `.tar.gz`, matching the format produced by `apm publish` and expected by Claude Code and plugin hosts while staying natively extractable on Windows without WSL or a tar binary. Note: ZIP archives are typically 30-130% larger than `.tar.gz` for text-heavy skill bundles due to per-file compression; use `--archive-format tar.gz` if archive size is a priority. (#1720)

### Fixed

- `apm pack` now fills local-path marketplace package `description` and `version` from each package's own `apm.yml` when the root `marketplace.packages[]` entry omits them, so monorepo marketplaces no longer show empty browse columns -- matching the existing remote-source fallback. (closes #1725) (#1755)
- `apm install --target` with a comma-separated list containing `copilot` (or the `vscode`/`agents` aliases) no longer silently drops the Copilot target. (by @Addono, closes #1746, #1749)
- `apm install` now resolves relative `path:` deps declared by remote monorepo packages when they stay inside the same remote repo, while still rejecting absolute, escaping, or cross-repo paths; closes #1571. (#1732)
- Optional-auth MCP registry servers now install without token prompts when values are unset; `apm install` also omits empty runtime config entries and preserves user-edited optional values on reinstall; refs #20. (#1734)
- Dependencies with the same path on different git hosts no longer collide in `apm.lock.yaml`; `apm install` keeps GitHub/GitLab PATs off generic-host file downloads, routes bespoke GitLab hosts through `type: gitlab`, and surfaces non-404 download failures with host and endpoint context. Reading private files from a generic non-default host now requires a whole-repo git dependency or explicit backend signal; see the dependency and lockfile docs (closes #773). (#1735)
- GitLab `path:` files now just work on self-hosted instances where the REST API is disabled or restricted -- APM fetches via git transport automatically. `GITLAB_APM_PAT` / `GITLAB_TOKEN` remain available as a thin REST API fallback; closes #1014. (#1740)
- `apm compile --clean --target claude` now removes a stale APM-generated
  `CLAUDE.md` when instructions have already been deployed to `.claude/rules/`
  (the dedup path introduced in #1138), so the duplicate-context problem #1138
  set out to eliminate is fully resolved even for projects that compiled before
  `.claude/rules/` existed. Hand-authored `CLAUDE.md` files (those lacking the
  `<!-- Generated by APM CLI -->` marker) are never deleted; a warning is
  emitted instead. Plain `apm compile` (without `--clean`) remains
  non-destructive. (closes #1729, follow-up to #1138)
- `apm compile --target copilot` no longer writes empty `AGENTS.md`
  shell files when `.github/instructions/` already holds deployed
  instructions; `--clean` also removes stale APM-generated shells while
  preserving hand-authored files. Use `--no-dedup` / `--force-instructions`
  to write full `AGENTS.md` files anyway. (by @tillig; closes #1730, related:
  #1138, #1550) (#1742)

## [0.19.0] - 2026-06-09

### Added

- `apm install <package> --target openclaw` adds OpenClaw as a new experimental
  skills consumer target (opt in via `apm experimental enable openclaw`). Skills
  deploy to `.agents/skills/<name>/SKILL.md` (project) or
  `~/.openclaw/skills/<name>/SKILL.md` (global). (by @sergio-sisternes-epam, #1677)
- `apm publish` auto-pack now includes `README.md`, `CHANGELOG.md`, and `LICENSE` / `LICENCE` (case-insensitive, symlinks excluded) in the flat registry archive, matching npm's behaviour of bundling standard root-level documentation files alongside the package source. (by @nadav-y, #1695)
- `apm install` now surfaces per-event hook action summaries as it integrates
  hook primitives, with the fully rewritten hook JSON shown under `--verbose`,
  so you can audit exactly what each hook runs at install time. The summary is
  built from the post-rewrite data actually written to disk and executed -- it
  faithfully reflects on-disk content across Copilot, Claude, and Gemini
  targets (including OS-specific `windows`/`linux`/`osx` hook keys). (by
  @harshitlarl, closes #316, #1700)
- Experimental, Copilot-only `canvas` primitive: `.apm/extensions/<name>/extension.mjs` deploys to `.github/extensions/<name>/` on `apm install`/`apm pack`, gated by `apm experimental enable canvas` + `--trust-canvas-extensions` for dependencies. (by @sergio-sisternes-epam, #1689)
- Experimental canvas: `apm install --global --trust-canvas-extensions` deploys dependency canvases to `~/.copilot/extensions/<name>/`; `apm uninstall --global` prunes them. (by @sergio-sisternes-epam, #1689)
- Experimental canvas: package validation recognises canvas extensions (canvas-only packages valid, gated-executable warning); `apm audit` (text) lists deployed canvas bundles. (by @sergio-sisternes-epam, #1689)

### Changed

- **BREAKING:** `apm publish` auto-pack now produces a `.zip` archive (ZIP\_DEFLATED) instead of `.tar.gz`, aligning with the de facto standard used by Anthropic Claude, OpenAI, and Google Gemini agent platforms. The `--tarball` option is renamed to `--zip`. Output filename: `{name}-{version}.zip`. (by @nadav-y, #1695)
- `MCPDependency.from_dict()` now emits a `[!]` warning naming every unknown
  key dropped during parsing (e.g. harness-specific fields like `oauth`) instead
  of discarding them silently, making forward-compat config mismatches
  diagnosable. (#1674)
- Auth credential cascade now emits debug-level logs for every fallback step,
  making token misconfiguration diagnosable without adding noise to normal output.
  Enable with ``apm --verbose`` or ``APM_LOG_LEVEL=DEBUG``.
  (by @danielmeppiel, closes #935, #1664)

### Fixed

- `apm audit` now detects drift and tampering in committed deployed skill
  bundles under `.agents/skills/**`. The lockfile integrity manifest is now
  target-complete (per-file `deployed_files` + `deployed_file_hashes` for every
  committed file-based deploy target, not just one), the drift differ walks each
  primitive's `deploy_root`, and the `apm-self-check` CI job runs the drift gate
  (dropped `--no-drift`). Previously a multi-target deploy left the manifest
  single-target, so deployed skill content could silently diverge from its
  `packages/**` / `.apm/**` source with every gate staying green. (by
  @danielmeppiel, closes #1716, #1718)
- `apm install` now falls back to an AAD bearer token (via `az login`) when no
  `ADO_APM_PAT` is configured for Azure DevOps file downloads, and fail-closes
  when ADO returns an interactive HTML sign-in page with HTTP 200 instead of
  writing corrupt HTML to disk. (by @danielmeppiel, closes #1671, #1675)
- `apm install` now splits FQDN monorepo subpath shorthand on GitHub
  Enterprise Server hosts. With `GITHUB_HOST` set, a dependency string like
  `ghe.example.com/org/repo/packages/skill` resolves to `git: org/repo` plus
  `path: packages/skill` instead of embedding the whole subpath into the clone
  URL. (by @sergio-sisternes-epam, closes #1673, #1684)
- `apm compile` now keeps instruction content in `AGENTS.md` for non-Copilot
  targets (Codex, OpenCode, Windsurf) instead of suppressing it whenever
  `.github/instructions/` contains `.md` files, so those targets no longer lose
  their instructions. (by @sergio-sisternes-epam, closes #1678, #1685)
- `apm install` now unwraps the `{ "lspServers": { ... } }` envelope in plugin
  `.lsp.json` files instead of silently skipping them with a misleading
  validation error. (by @sergio-sisternes-epam, closes #1683, #1686)
- `apm install` now preserves transitive dependencies declared in `apm.yml`
  when installing dual-format packages (those colocating `plugin.json` with
  `apm.yml`) from the marketplace or a remote subdirectory, instead of silently
  dropping them when the synthesized manifest overwrote the file. A malformed
  existing `apm.yml` now also surfaces a warning instead of failing silently.
  (by @sergio-sisternes-epam, closes #1666, #1687)
- `apm audit` external skill-scanner UX is clearer, with improved messaging and
  error handling around external scanners. (by @sergio-sisternes-epam, #1692)
- `install.sh` now validates `APM_LIB_DIR` before running `rm -rf`, preventing
  data loss when the override points at a directory holding unrelated
  application data. (by @dohwi, closes #1690, #1694)
- `apm install` now preserves scoped MCP package config keys such as
  `@playwright/mcp` across Claude, Codex, and Copilot harness configs instead
  of truncating them to `mcp`. (#1699)
- `apm install` now accepts marketplace git-subdir refs with package-version
  tags such as `package@v1.0.1` inside the `#ref` fragment while still
  rejecting retired string-form `@alias` shorthand. (closes #1696, #1698)
- `apm install` now keeps format-transformed rule files (`.claude/rules`,
  `.cursor/rules`, `.windsurf/rules`) tracked in `managed_files` and rewrites
  them when the source instruction changes, instead of mis-classifying them as
  user-authored collisions and skipping them; also fixes a mislabeled
  `windsurf_rules` entry in install output. (by @srid, closes #1662, #1665)
- `apm install <local-path>` now dereferences in-package symlinks into regular
  files so that local and remote installs produce consistent output. Symlinks
  whose resolved target escapes the package root hard-fail with a
  `PathTraversalError`; circular directory-symlink chains and unreadable
  package directories are detected deterministically. Previously, in-package
  symlinks were silently dropped by the downstream deploy filter. (by
  @danielmeppiel, closes #1668, #1676)
- `apm install --skill <name>` is now honored for non-package skill-collection
  installs (plugin-manifest collections), promoting only the selected skills
  instead of the entire set; both leaf names and nested manifest paths are
  accepted. (by @danielmeppiel, closes #1707, #1709)
- `apm install` no longer rewrites `apm.lock.yaml` when a project combines a
  remote APM dependency with unchanged local `.apm/instructions` content.
  (by @danielmeppiel, closes #1702, #1710)

## [0.18.0] - 2026-06-04

### Added

- `apm marketplace audit`: new command that flags dependencies bypassing
  marketplace pinning, so you can catch unpinned or non-marketplace deps before
  they ship. (by @edenfunf, #881)
- Marketplace dependency object entries in `apm.yml` and `plugin.json` now
  resolve to concrete git refs during install, support optional semver-style
  `version` constraints, and fail closed when resolution errors occur. (by
  @stbenjam, #1422)
- LSP server management: declare language servers in `apm.yml` and `apm install`
  wires them into Claude Code and GitHub Copilot CLI automatically. (by
  @stbenjam, #1424)
- `apm outdated` now recognizes monorepo `{name}-v{version}` tag naming, so
  per-package version checks work in repositories that publish multiple packages
  under subpath tags. (by @kevinbeier-enbw, #1504)

### Changed

- **BREAKING:** `apm` now rejects string-form `@alias` dependency shorthand at
  parse time with a migration error; use the object form with `alias:` instead.
  (#1655)

### Fixed

- `apm compile` now matches `applyTo` globs without following symlinks into
  `node_modules`, avoiding spurious matches and slow traversals in projects with
  symlinked dependencies. (by @srid, #1576)
- `apm install` now rewrites outbound relative links inside skill bundles so the
  links keep resolving after a skill is materialized into an agent target.
  (closes #1625, #1657)
- Git-source semver ranges for virtual subdirectory dependencies now match
  per-package `{name}-v{version}` tags, derive `{name}` from the subpath, and
  reject malformed range-like refs with an actionable manifest error. (closes
  #1633, #1658)
- `apm install` now preserves env-var placeholders (e.g. `${VAR}`) when writing
  IntelliJ `mcp.json`, so configured environment references survive install
  instead of being expanded or dropped. (closes #1656, #1659)

## [0.17.0] - 2026-06-03

### Added

- `apm lock`: new command that resolves all dependencies and writes
  `apm.lock.yaml` **without** deploying any files to agent targets. Mirrors
  the lockfile-only ergonomics of `cargo generate-lockfile` and `pnpm lock`;
  accepts `--update`, `--verbose`, `--global`, `--no-policy`, `--target`, and
  `--parallel-downloads`. (#1639)
- `apm find <file>`: trace a materialized file back to its contributing
  package(s) via a reverse index over `apm.lock.yaml`. Supports `--source` and
  `--path`; untracked paths exit 1 (a missing or corrupt lockfile exits 2),
  each with an ASCII `[x]` message, and the command performs zero network or
  write operations. (#1631)
- `apm update` now accepts `-g/--global`, positional `[PACKAGES]...`,
  `--force`, and `--parallel-downloads`, making it a strict superset of
  `apm deps update` -- one verb covering project and user scope, per-package
  refresh, and collision overwrite. (closes #1525, #1574)
- `apm config set mcp-registry-url <url>` / `get` / `unset` persistently
  configures a private MCP registry endpoint in `~/.apm/config.json`, sitting
  between the `MCP_REGISTRY_URL` env var and the built-in default in the
  resolution chain (CLI flag > env > config > default). Accepts `http://` or
  `https://` only; `apm mcp search` prints a `Registry (config): <url>`
  diagnostic when active. (closes #818, #1637)
- `apm init` now suggests creating an `agentrc` in its Next Steps output when no
  instructions exist, guiding new projects toward a first primitive. (#1611)
- `apm self-update` and the version checker now respect air-gapped env vars
  (`GITHUB_URL`, `APM_REPO`, `VERSION`), so self-update and update checks work
  behind a mirror without reaching public GitHub. (#1615)
- Target-aware hook event diagnostics: `apm install` now reports hook wiring
  per target so misconfigured or unsupported hook events surface clearly
  instead of failing silently. (#1635)
- JetBrains users (IntelliJ IDEA, PyCharm, GoLand, WebStorm, and other IDEs)
  can now install MCP servers with `apm install --mcp --runtime intellij
  <package>` -- no manual `mcp.json` editing required. Auto-detected when the
  OS-specific Copilot-for-JetBrains config directory exists; runtime `${VAR}`
  env substitution is not supported for this target, so `--env` values are
  written verbatim (avoid plaintext secrets). (#1636)
- `apm install` and `apm compile` now accept `--root DIR` to redirect every
  generated artifact (`apm_modules/`, `apm.lock.yaml`, `.gitignore`, and
  harness/`AGENTS.md`/per-target files) under `DIR`, while `apm.yml`, `.apm/`,
  and local-path dependencies still resolve from `$PWD` -- mirroring
  `pip install --target` and `npm install --prefix`. `--root` is rejected with
  `--global` (install) and `--watch` (compile). Thanks to @srid (juspay) for
  the original implementation. (closes #888, #1628)
- `apm pack` now generates an ecosystem-specific `plugin.json` when
  `target:`/`targets:` includes `claude` or `copilot`, synthesised from
  `apm.yml` identity fields so one source tree drops into a Claude Code or
  Copilot plugin path with zero hand-editing. Claude manifests embed
  `mcpServers` from `.mcp.json` with credential-bearing keys and secret-shaped
  values stripped recursively; Copilot manifests omit `mcpServers`. An existing
  `plugin.json` is preserved unless `--force` is passed. (#1623)
- `apm pack` also synthesises `homepage`, `repository`, `keywords`, and a
  structured `author` (`{name, email?, url?}`) from `apm.yml` into
  `plugin.json`. All fields are additive and `author` still accepts a plain
  string (backward-compatible). (closes #1621, #1624)
- `apm install -g` now deploys `bin/` executables from `marketplace_plugin`
  packages into `~/.claude/skills/<name>/bin/` and makes them executable,
  giving Claude Code direct access to plugin-provided binaries. The
  `bin_deploy` policy field lets administrators opt out globally
  (`deny_all: true`) or per-package. (#1591)
- `apm compile` with `compilation.agents_md.mode: managed_section` updates only
  the APM-owned block between configurable markers, so teams with existing
  `AGENTS.md` content can adopt `apm compile` without losing hand-written
  rules. Missing or duplicate markers raise a loud error so no content is
  silently lost. (closes #1540, #1589)
- `apm compile --no-dedup` (alias `--force-instructions`) forces the
  instructions section into `CLAUDE.md` even when `.claude/rules/` is already
  populated. Claude target only; Copilot deduplication is always on. (closes
  #1463, #1616)
- `apm publish` auto-pack now includes `README.md`, `CHANGELOG.md`, and
  `LICENSE`/`LICENCE` (case-insensitive, symlinks excluded) in the flat
  registry archive, matching npm's bundling of standard root-level docs.
  (#1562)
- `install.sh` and `apm self-update` now send a conditional `Authorization`
  header on GitHub release-lookup API calls when `GITHUB_APM_PAT`,
  `GITHUB_TOKEN`, or `GH_TOKEN` is set, improving reliability on shared IPs and
  corporate NAT. Anonymous fallback is preserved when no token is configured.
  (closes #1582, #1588)
- **Experimental (`external-scanners`):** `apm audit` can now ingest findings
  from external SARIF 2.1.0 scanners (e.g. NVIDIA SkillSpector) via `--external
  <name>` and `--external-sarif <file>`, merging them into APM's own report and
  exit codes. APM's native content scan always runs; external findings are
  purely additive. Enable with `apm experimental enable external-scanners`.
  (#1579)
- **Experimental (`external-scanners`):** `apm install` can run an optional
  content audit over freshly deployed files (native hidden-character scan plus
  any policy-required external scanners). Off by default; opt in with
  `apm install --audit warn|block` (or `--no-audit`), set a default via
  `apm config set audit-on-install`, or mandate it org-wide via `apm-policy.yml`
  `security.audit.on_install`. Policy is a floor: it can raise the mode but
  never relax an org `block` (`--no-policy` opts out per-invocation), and a
  policy-required scanner missing at install time fails closed. (#1579)
- **Experimental (`external-scanners`):** `apm audit` exposes a configuration
  surface for external scanners -- `--external-llm/--no-external-llm` toggles a
  scanner's LLM analysis and `--external-args TEXT` passes shlex-split extra
  flags validated against a per-adapter allowlist (non-allowlisted,
  secret-looking, or out-of-cwd args are rejected fail-closed). Persist
  defaults with `apm config set external.<name>.{llm,args}`; orgs can restrict
  via `security.audit.scanners.<name>.allow_args: false`. LLM mode prints an
  egress banner, forwards `OPENAI_API_KEY`/`NVIDIA_INFERENCE_KEY` only for that
  run, and secret-redacts scanner stderr. (#1647)

### Changed

- `apm compile` no longer emits cosmetic debug comments (APM version,
  source-file headers, footer) in generated `CLAUDE.md` and
  `copilot-instructions.md` by default: `compilation.source_attribution` now
  defaults to `false` (was `true`), cutting token overhead in every LLM context
  that reads these files. Load-bearing markers are always emitted; set
  `compilation: source_attribution: true` to restore. (closes #1341, #1584)
- `apm pack` bundle export now strips credential-bearing keys and secret-shaped
  values from `.mcp.json` recursively before writing the bundle's merged
  `.mcp.json`. If consumers rely on those keys, replace them with `$ENV_VAR`
  references and inject values at MCP-host startup. (#1623)

### Deprecated

- `apm deps update` is deprecated in favor of `apm update`, which now exposes
  every flag it had. It prints a one-line banner and keeps working for one
  release; it will be removed in the next breaking release. (closes #1525,
  #1574)

### Removed

- **BREAKING:** `apm pack --marketplace-output PATH` has been removed.
  Deprecated in v0.14 with a stderr warning and auto-translated to
  `--marketplace-path claude=PATH`; use `--marketplace-path claude=PATH` to
  override the Claude output path. (closes #1318, #1585)

### Fixed

- `apm pack --check-clean` now emits a copy-pasteable recovery recipe
  (`git commit --amend --no-edit` + `git push --force-with-lease`, or a
  follow-up commit variant) when `marketplace.json` drifts from source, so
  producers get the right command at the point of failure. (closes #1381,
  #1610)
- `apm mcp install --help` epilog now references `apm install --help` instead
  of the invalid `apm install --mcp --help` combination that always raised a
  UsageError. (closes #1586, #1604)
- Custom-port credential errors now include a ready-to-run `git credential fill`
  verification command and a link to the auth troubleshooting docs. (closes
  #799, #1608)
- `apm install` now shows a recovery hint (`apm install --no-policy`) when the
  `required-packages-deployed` policy check fails, so users know how to unblock.
  (closes #1314, #1617)
- `apm install -g` now deploys `instructions` primitives for the Copilot target
  by concatenating each package's `*.instructions.md` into
  `~/.copilot/copilot-instructions.md` (the single file Copilot CLI reads at
  user scope); previously this primitive type was silently skipped for global
  installs. Each contribution is wrapped in an HTML provenance comment for
  auditability. (closes #650, #1619)
- `apm compile` with `managed_section` mode now raises a clear error when the
  target file does not exist instead of a confusing "markers not found"; create
  the file with markers first, or use `mode: full` for the initial generation.
  (closes #1593, #1606)
- `apm compile --target copilot` (and `agents`) no longer writes instructions
  into `AGENTS.md` when `apm install` already deployed them to
  `.github/instructions/`, eliminating duplicate context Copilot would read from
  both locations. Mirrors the existing Claude-path dedup. (closes #1550, #1590)
- `apm install` skips the `.gitignore` update for global-scope installs, so
  user-scope installs no longer touch a project `.gitignore`. (#1587)
- The primitive parser now normalizes list-valued `applyTo` and parses
  `handoffs` in agent frontmatter, so multi-glob `applyTo` and agent handoff
  declarations are honored instead of silently dropped. (#1629)
- `apm compile` managed-section error messages were polished for clarity when
  markers are missing or malformed. (#1609)
- `apm install` now always writes `apm.lock.yaml` when resolution succeeds,
  closing a gap where the lockfile could be skipped in some local-dependency
  flows. (#1652)
- **Experimental (`external-scanners`):** external SARIF ingestion now strips
  ANSI escape codes from scanner message text and passes `--no-llm` to
  SkillSpector by default while tolerating non-JSON stdout, hardening the
  experimental scanner path. (#1644, #1645)

### Security

- `apm install -g` now deploys `marketplace_plugin` `bin/` executables with
  user-only execute (owner +x; group and other execute bits cleared).
  Previously-deployed files are hardened in place on reinstall, so upgrading APM
  tightens permissions left by older versions. (#1626)

### Performance

- `apm install --update` no longer re-downloads a dependency when the in-flight
  resolution callback already fetched it at the correct SHA, eliminating a
  redundant network round-trip per up-to-date dependency. (closes #551, #1612)

## [0.16.1] - 2026-06-01

### Added

- `apm doctor` is now a top-level command (promoted from `marketplace doctor`) that diagnoses environment problems such as runtime setup, PATH wiring, and configuration, so users can health-check an install without remembering the `marketplace` namespace. (#1539)

### Fixed

- `apm install -g` (USER scope) no longer writes `apm_modules/` to the working-directory `.gitignore`; only project-scope installs update it. (closes #1577)
- `apm install -g --target copilot` now deploys prompt primitives to `~/.copilot/prompts/` while continuing to filter unsupported user-scope instructions. (closes #1482, #1570)
- Linux standalone `apm` binaries no longer fail git shared-cache clones with shared-library symbol lookup errors caused by PyInstaller dynamic-library paths leaking into child processes. (closes #1534)
- Avoid 13-minute `apm install` hangs in large local projects by limiting synthetic `_local` discovery to `.apm/` and `.github/`, while preserving package metadata discovery. (closes #1507) -- by @ioannispoulios
- `apm install -g <package>#<ref>` now updates an existing unpinned global dependency entry instead of leaving the manifest floating. (#1559)
- `apm install` no longer rewrites `apm.lock.yaml` when MCP dependencies are unchanged, keeping no-op installs byte-stable. (#1568)
- `apm install` now honors manifest `targets:` without falling back to the legacy Copilot target when singular `target:` is absent. (#1560)
- `apm install` now preserves executable permission bits when materializing package files through the reflink copy fast path and Artifactory ZIP extraction, so installed executables stay runnable. (closes #1563, #1566)
- `apm install` summary now reflects actual file mutations: a re-install with identical deployed files reports `No changes -- install state already up to date` instead of falsely claiming `Installed 1 APM dependency`. (closes #1557, #1569)
- `apm install --update <pkg>` no longer falls through to all manifest dependencies when the positional request already validates as present; lockfile serialization also de-duplicates `deployed_files` paths. (closes #1558, #1567)
- `apm install` no longer fails on a second run with a false-positive `Content hash mismatch ... supply-chain attack` error for unpinned git or virtual-file dependencies; the redundant re-download is skipped when the on-disk hash matches the lockfile. (closes #1548, #1553)
- `apm uninstall <pkg>` now scans `devDependencies.apm`, so packages added with `apm install --dev` can be removed instead of leaking in `apm.yml`. (closes #1549, #1552)

### Performance

- `apm install` is substantially faster on large projects and monorepos: primitive discovery is memoized across (integrator, target) pairs, the per-file `Path.resolve()` call is dropped, and skipped directories are expanded (up to 30-40x faster in the worst cases). (closes #1533, #1538)

### Documentation

- Surface the `compilation.strategy: distributed` default in the
  concepts ramp and `apm compile` reference so users understand why
  `apm compile` may add `AGENTS.md` / `CLAUDE.md` files in
  subdirectories driven by `applyTo:` scopes. Adds a new "Where
  compiled context files land" section to the primitives-and-targets
  page and a distributed-layout example in the compile reference.
  Default behavior is unchanged. (closes #1447) -- by @tillig

## [0.16.0] - 2026-05-28

### Added

- OpenAPM v0.1 normative spec at `docs/src/content/docs/specs/openapm-v0.1.md` with JSON Schemas for manifest/lockfile/policy and conformance fixtures under `tests/fixtures/spec-conformance/`, so third-party integrators can build conformant tools without reading the rest of the APM docs. (closes #1502, #1517)
- `ref:` on git-source dependencies now accepts semver ranges (`^1.2.0`, `~1.4`, `>=2.0 <3`, `1.5.x`). `apm install` resolves the highest matching remote tag and pins the resolved tag, SHA, and constraint in `apm.lock.yaml`; subsequent installs replay offline, `apm install --update` re-resolves. (closes #1488, #1496)
- `apm deps why <package>` explains why a transitive dependency was installed by walking the lockfile back to your direct declaration in `apm.yml`. Supports `--global` and `--json`; analogue of `npm why` / `yarn why`. (#1495)
- `policy.dependencies.require_pinned_constraint: true` bans unbounded version ranges across `apm.yml`, blocking accidental drift in governed environments. (#1494)
- Deterministic Artifactory boundary probe at install time, so nested GitLab group/subgroup repos behind a JFrog proxy install correctly via the bare-shorthand form (previously failed with HTTP 404). Auth errors (401/403) are now distinguishable from missing-repo errors, and bearer tokens cannot leak cross-host via redirect. (#1472)

### Changed

- **BREAKING:** `apm install` now exits `1` whenever the diagnostic summary reports `Installation failed with N error(s)`. Previously it exited `0` even after reporting errors, so CI could not detect failure. `--force` continues to bypass only the security scan's critical-finding block; it does not suppress general install errors (matches `npm` / `pip` / `cargo`). Callers that asserted `exit_code == 0` while errors were reported must update. (#1496)
- Artifactory parse-time boundary detection no longer relies on directory-name heuristics (`skills/`, `prompts/`, `agents/`, `collections/`, `instructions/`); the install-time HEAD probe is now authoritative for the `(owner, repo, virtual_path)` split. Explicit FQDN refs use a shallow `owner/repo` split; bare shorthand under `PROXY_REGISTRY_ONLY` uses a structural file-extension rule. (#1472)

### Fixed

- `install.ps1` on Windows now works on accounts whose profile path contains non-ASCII characters (e.g. an accented username): the generated `apm.cmd` shim embeds the literal `%LOCALAPPDATA%` token instead of a baked, code-page-mangled path. Previously `apm --version` reported `The system cannot find the path specified.` (closes #1509, #1512)
- `apm.cmd` Windows shim is now written as ASCII so `cmd.exe` parses it correctly when invoked via `PATH`. A previous attempt to write the shim as UTF-16LE broke fresh installs with garbled output and exit code 1. (#1522)
- `install.ps1` is now strict ASCII, so `apm self-update` on `cp1252` Windows consoles no longer crashes with `UnicodeEncodeError: 'charmap' codec can't encode characters`. (#1523)
- `apm install --target opencode` now warns at install time when an agent's frontmatter has shapes OpenCode's Zod schema rejects (`tools:` as list/string, non-hex/non-theme `color:`), so users learn why OpenCode refuses the agent instead of hitting only a runtime crash. (Phase 1 of #581, #1513)
- `apm compile --target claude` now honors `compilation.strategy: single-file` and `--single-agents`, collapsing into one root `CLAUDE.md` instead of silently emitting per-subdirectory files. (closes #1445, #1514)
- `apm install git@gitlab.com:owner/repo.git#ref` now succeeds for users with an SSH key and no `GITLAB_APM_PAT` / `GITLAB_TOKEN`: the validator honors the explicit SSH transport instead of demanding an HTTPS-token probe. GitLab SSH-key users get parity with GitHub SSH users. (closes #1501, #1515)
- `apm install -g` now correctly integrates hook JSON files authored in the "naked" Claude settings-slice format (event names at top-level, no outer `hooks:` wrap). Previously the file parsed cleanly but merged nothing while the summary still reported `1 hook(s) integrated`; the counter now reflects actual contributions and malformed shapes fail closed with a warning. (closes #1499, #1516)
- `apm install --update` now re-resolves direct git-source semver dependencies even when the dependency's install path already exists; previously the BFS resolver short-circuited and `--update` was a silent no-op for git-semver refs. (#1496)
- `policy.dependencies.require_pinned_constraint: true` no longer misclassifies the npm/cargo explicit-equality form `=1.2.3` as `BARE_BRANCH`. Both `1.2.3` and `=1.2.3` are pinned; pip-style `==1.2.3` is still rejected. (follow-up to #1494, #1506)
- `apm uninstall` now fully cleans `.windsurf/skills/<pkg>/` directories on the `windsurf` target. (by @yoelabril, #1486)
- `apm unpack` deprecation banner softened from "will be removed in v0.14" to "will be removed in a future release"; the previous wording shipped past v0.14.0 and contradicted reality. (#1511)

## [0.15.0] - 2026-05-27

### Security

- **BREAKING:** `apm install` against a `*.ghe.com` marketplace now refuses bare cross-repo `repo:` fields in `marketplace.json` before any network request runs, closing a dependency-confusion attack vector where `repo: owner/repo` could silently resolve to an attacker-controlled namespace on public `github.com`. Qualify with `corp.ghe.com/owner/repo` for same-host enterprise deps or `github.com/owner/repo` for declared cross-host deps. (closes #1326) -- by @edenfunf (#1459)

### Added

- `apm config set prefer-ssh true` / `apm config set allow-protocol-fallback true` persist transport preferences to `~/.apm/config.json` so SSH-only and corporate GHES users stop re-passing `--ssh` / `--allow-protocol-fallback` on every `apm install`. Resolution order: CLI flag > env var > `apm config` > default. (closes #1243, #1308)
- Experimental package registry resolver and `apm-policy.yml` source-mandate enforcement -- controlled sources, locked versions, byte-level SHA-256 verification. Git-based dependencies unchanged. Enable with `apm experimental enable registries`; configure per-registry credentials via `apm config set registry.<name>.{url,token}`; mandate via `registry_source: {require: [...], allow_non_registry: false}`. Package signing, SBOM, and SLSA provenance are out of scope for v1. (#1471)
- `marketplace.packages[].source` in `apm.yml` accepts non-default git hosts via the `host.tld/owner/repo` shorthand or the full `https://host.tld/owner/repo[.git]` URL for `apm pack`, unlocking GitHub Enterprise and self-hosted GitLab as first-class marketplace package sources. (#1288)
- `apm marketplace add` now accepts local filesystem paths, `file://` URIs, SSH URLs, and HTTPS URLs to any git host (Azure DevOps via `ADO_APM_PAT`, GitLab, Gitea, Bitbucket Server, self-hosted). Generic-git registrations fetch `marketplace.json` via `GitCache` and never forward APM tokens; local marketplaces read the manifest directly. Same change hardens `GitCache` against malicious upstreams: every clone/fetch/checkout sets `core.hooksPath=/dev/null` and skips submodule recursion. (#1476)

### Changed

- `apm compile` internals: deduplicated compilation config and registry-cursor refactor; no user-visible behaviour change but reduces drift between paths. (#1367)
- `triage-panel` skill: replace invalid `difc:` block with `tools.github.min-integrity` so the gh-aw workflow lints clean and integrity gating actually applies. (#1487)
- `triage-panel` skill: DIFC read-integrity exemption for external issues so triage can read community-reported issue bodies without the gate blocking. (#1462)
- CodeQL integration tests now assert on parsed URL components instead of substrings, removing a class of false-positive matches and matching the repo test convention. (#1492)

### Performance

- Scaling guards on variant-key and cache-lookup paths, wired into the CI integration gate so per-dep resolution regressions fail PRs instead of slipping to main. (#1439)

### Fixed

- `apm install` re-resolves a dependency when its ref pin changes in `apm.yml` and `--refresh` actually re-resolves all pins (previously accepted but no-op) -- by @sergio-sisternes-epam (#1473)
- Copilot, Codex, Cursor, Claude, Windsurf, OpenCode, and Gemini adapters handle MCP v0.1 `runtimeArguments`/`packageArguments` with `variables` (no `type` key), matching the VS Code fix from #1444. (#1461, closes #1452, thanks @sergio-sisternes-epam)
- `apm compile --target claude` omits the "Project Standards" section from `CLAUDE.md` when instructions are already deployed to `.claude/rules/` by `apm install`, avoiding duplicate content in Claude Code's context window. `CLAUDE.md` is still generated for constitution and dependency imports. (closes #1138, #1146)
- `apm compile --watch` now live-reloads `apm.yml` edits instead of caching the initial snapshot, and warns when combined with `--clean` so a watch session does not silently wipe state on every change. (#1403)
- Windows: `_local_path_from_source` handles `file://` URI shapes (drive-letter, UNC) so local marketplaces on Windows resolve correctly, and preserves POSIX separators on plain POSIX-shaped inputs (`Path().expanduser()` was rewriting `/home/user` to `\home\user`); local-path pass-through is now cross-platform. (#1484)
- `apm install` rewrites skill-shipped MCP `command` paths for the Claude target so portable installs resolve relative to `.claude/` instead of the source skill's checkout. (#1465)
- Unstuck 3 flaky integration tests that were intermittently blocking the merge queue. (#1477)

## [0.14.2] - 2026-05-22

### Added

- **Experimental:** `copilot-app` target scopes workflows to a real project row via loopback WS IPC (App running) or direct SQLite (App closed); `--global` workflow installs emit a one-time CWD-pivot warning. (#1431)
- `apm pack --marketplace=FORMATS` filters which marketplace formats build in a single run; accepts comma-separated names and `all`/`none` sentinels. (#1324)
- `apm pack --marketplace-path FORMAT=PATH` overrides the output path for a specific marketplace format at invocation time. (#1324)
- `apm pack --json` emits a stable JSON contract to stdout (`{ok, dry_run, warnings, errors, marketplace: {outputs: [...]}}`); all logs move to stderr so downstream tooling can `jq` the output. (#1324)
- `marketplace.outputs` in `apm.yml` accepts a map form keyed by format name (`outputs: {claude: {}, codex: {path: ...}}`), replacing the deprecated list form; the list form still parses with a one-cycle deprecation warning. `apm marketplace init` now scaffolds the explicit map form. (#1324)

### Changed

- PR-time CI shards unit tests, moves the 80% coverage gate off the critical path, and parallelises the PyInstaller build for faster contributor signal. (#1437)
- Unit coverage raised to 88% (gate 80%); integration coverage raised to 71% (gate 55%). (#1402)
- Replace logic-replay tests for #763 with real-flow coverage to catch real regressions. (#1340)

### Performance

- Cold `apm install` for subdirectory git deps is ~30x-75x faster on large monorepos via partial bare clones plus sparse-cone materialization; transparent fallback when servers reject `--filter=blob:none`. (#1436, closes #1433)

### Fixed

- Windows: GitCache sparse-cone consumer clone no longer fails with `Filename too long`; `git clone`/`checkout` pass `-c core.longpaths=true` on Windows so the nested `checkouts_v1/<shard>/<sha>/<variant>.incomplete.<pid>.<ns>/` layout stays within the Win32 path limit. (#1454)
- Windows: `copilot-app` WS handshake no longer rejects `~/.copilot/run/ws.token` because Windows synthesises group/other bits from the read-only flag; the POSIX-only mode check now short-circuits to accept on Windows. (#1454)
- `apm install` honours per-dependency `registry:` URLs in MCP deps instead of warning and ignoring them. (#1443, closes #1393)
- VS Code adapter handles MCP v0.1 `runtimeArguments` with `variables`, unblocking Docker MCP servers that need workspace mounts. (#1444, closes #1391)
- `apm install --skill <name>` persists the skill filter to `apm.yml` so subsequent runs honour the selection. (#1442, closes #1395)
- `apm audit` no longer false-flags non-skill primitives as orphaned drift on `auto_create=False` targets. (#1441, closes #1411)
- Copilot harness auto-detection recognises `.github/instructions/`, `agents/`, `prompts/`, and `hooks/` as valid markers. (#1440, closes #1435)
- `apm install` (project-scope) keeps hook `command` paths repo-relative so committed configs stay portable across clones and CI. (#1396, closes #1394)
- PyInstaller binary restores `optimize=2`, shrinking the Windows Defender ML false-positive surface. (#1450)
- Comma-separated `applyTo` globs emit proper YAML lists in Claude, Cursor, and Windsurf instruction outputs (brace-aware split). (#1387, #1449, closes #1366)
- `GitCache` no longer crashes on Windows `file://` URLs where `urllib.parse.port` raises `ValueError`. (#1446)
- `apm compile` discovers local-bundle instructions inside `apm_modules/` again. (#1388)
- `apm install --target copilot-app` warns instead of failing when the App schema is newer than expected. (#1434)
- Plugin packaging no longer destroys pre-positioned `.apm/` content during artifact mapping. (#1416)
- `apm update` against private ADO deps no longer fails on Windows with a misleading "az not logged in" -- `az.cmd` is now resolved via `shutil.which`; ADO preflight preserves `GIT_*` env so GCM can fall back. (#1432, closes #1430)
- Windows unit-test job is green again (Codex CLI path quoting + ADO subprocess env). (#1427)
- Root `.apm` hooks no longer duplicate after directory renames or worktrees; hook source-ids derive from `apm.yml` `name` and self-heal stale entries. (#1392, closes #1329)
- Codex and Gemini stdio MCP configs expand `${env:VAR}` placeholders in self-defined env vars. (#1277, closes #1266)
- Codex CLI now supports Streamable HTTP MCP servers, matching the other harnesses. (#1262, closes #1260)
- `apm install` preflight uses ssh (not https) on ssh-based dependency URLs. (#1303, closes #1293)

## [0.14.1] - 2026-05-20

### Added

- **Experimental:** `copilot-app` target deploys prompts (with optional workflow frontmatter) directly into the GitHub Copilot desktop App's `~/.copilot/data.db` workflows table; shape-dispatched `.prompt.md` (workflow keys `interval` / `schedule_hour` / `schedule_day` route to the App, plain prompts route to slash-command targets) so each prompt lands on exactly one surface. Gated behind `apm experimental enable copilot-app`; works in project (`apm install --target copilot-app`) and user (`--global`) scope; workflows install disabled, user opts in from the App. See [Copilot App integration](https://microsoft.github.io/apm/integrations/copilot-app/). (#1405)

### Fixed

- `apm install` honors the SSH user portion of dependency URLs (`ssh://user@host/...` and scp shorthand `user@host:org/repo`) instead of hardcoding `git@`; unblocks EMU accounts and other non-`git` SSH identities. (#1385, closes #1383)
- Windows installer and `apm self-update` detect Windows Defender / antivirus blocks (HRESULT `0x800700E1`, PUA messages) and surface three actionable recovery options (`Add-MpPreference -ExclusionPath`, `pip --user`, false-positive submission URL) instead of falling through to a generic "failed to run" and a pip fallback that itself dies on unsupported Python. (#1408)
- Windows installer and `apm self-update` survive AppLocker / App Control for Business (WDAC) policies by staging the release into the allow-listed per-user install root before running the `apm.exe --version` smoke test, and emit AppLocker-specific guidance on `0x80070005` Access Denied instead of silently falling back to pip. (#1390, closes #1389)
- `apm uninstall <local-path>` on Windows no longer rejects absolute paths (`C:\...\my-pkg`) as "Invalid package format" and silently leaves deployed copilot-app workflow DB rows behind. Local paths are now detected on every platform, so install/uninstall round-trips cleanly. (#1413)

### Changed

- `apm compile --watch` picks up mid-session edits to `apm.yml`'s `target:` / `targets:` on the next file event instead of caching the resolved target until the watcher is restarted; previously the value resolved at startup was reused on every recompile. Follow-up to #1349. (#1403)
- `apm compile --watch --clean` prints an explicit `[!]` warning that `--clean` is ignored in watch mode and continues; previously the flag was silently dropped. Run `apm compile --clean` separately between watch sessions to remove orphaned outputs. (#1403)

## [0.14.0] - 2026-05-18

### Breaking

- **MCP Registry v0.1**: self-hosted registries must serve `/v0.1/` paths (legacy `/v0/`-only registries return 404). `api.mcp.github.com` and `registry.modelcontextprotocol.io` are unaffected. Python API: `get_server_info(uuid)` -> `get_server(server_name, version)`; old name remains one minor as `DeprecationWarning`. Thanks @fassmus for the report. (#1337, closes #1210)

### Added

- `apm plugin init` is the canonical noun-verb command for scaffolding a plugin project; composes with `apm marketplace init` so single-plugin, aggregator, and hybrid repo shapes emerge from verb composition (no `--shape` flag). New docs: [Repo shapes](https://microsoft.github.io/apm/producer/repo-shapes/), [Releasing from any CI](https://microsoft.github.io/apm/producer/releasing-from-any-ci/), [Versioning strategies](https://microsoft.github.io/apm/producer/versioning-strategies/). (#1370)
- `apm init` prints a "Next steps" panel surfacing both `apm plugin init` and `apm marketplace init` alongside consumer commands, teaching the noun-verb taxonomy at zero migration cost. (#1370)
- `apm pack --check-versions` validates per-package versions against `marketplace.versioning.strategy` (`lockstep` / `tag_pattern` / `per_package`); exits `3` on misalignment. (#1365)
- `apm pack --check-clean` regenerates each `marketplace.json` into a temp dir and diffs against the committed copy; exits `4` on drift. Never writes to the working tree. (#1365)
- `apm.yml` schema: new optional `marketplace.versioning: { strategy: ... }` block (default `lockstep`); existing manifests unaffected. (#1365)
- `apm marketplace doctor` adds `format coverage` and `version alignment` rows surfacing missing supported outputs and per-package drift. (#1362, #1365)
- `apm pack --marketplace=FORMATS` filters which marketplace formats build in a run; accepts comma-separated names and sentinels `all`/`none`. (#1317)
- `apm pack --marketplace-path FORMAT=PATH` overrides the output path for a specific format at invocation time. (#1317)
- `apm pack --json` emits a stable JSON contract on stdout; all logs move to stderr so tooling can `jq` the output safely. (#1317)
- `marketplace.outputs` in `apm.yml` accepts map form `outputs: {claude: {}, codex: {path: ...}}` (the deprecated list form still parses with warning). (#1317)
- `apm uninstall` accepts marketplace notation (`my-plugin@official`), symmetric with `apm install`; offline-first via lockfile with registry fallback guarded against canonical injection. (#1325)
- `apm update` adds `--target/-t` to scope refresh to a single agent. (#1358)
- `install.ps1` accepts air-gapped / GHES env vars (`VERSION`, `GITHUB_URL`, `APM_REPO`, `APM_INSTALL_DIR`, `APM_SKIP_CHECKSUM`) for Windows pinned installs, matching `install.sh`. (#1246)
- Prefer APM-managed runtime binaries over system PATH; warn at setup time on Codex >= v0.116 + GitHub Models incompatibility instead of failing silently later. (#1356)

### Changed

- **`apm update` is roughly two orders of magnitude faster on multi-dep manifests**: a four-tier resolver (in-memory cache -> GitHub commits API -> bare `rev-parse` -> legacy clone) collapses redundant `git clone --depth=1` calls. Same wiring benefits install, outdated, and publish. (#1376, closes #1369)
- `shared/apm.md` gh-aw workflow no longer fails with `no apm bundles found` for form-2 (single-app) and form-3 (`apps[]`) consumers: GitHub Actions was silently stripping the private-key PEM from the `apm-prep` job's matrix output as a secret leak. (#1373)
- `apm pack` appends a vendor-neutral catalog after per-output success listing each marketplace artifact and a single docs anchor; never names a vendor CLI surface. (#1362)
- `apm marketplace init` scaffolds map-form `outputs: {claude: {}}` with a single-line `# codex: {}` commented toggle; flip one line to enable Codex output. (#1362)
- `apm install` from `*.ghe.com` (GHE Cloud) marketplaces routes auth at the registered enterprise host instead of silently defaulting to `github.com` and 401'ing; the resulting `apm.yml` records the correct enterprise `git:` URL. (#1292)
- `apm install` from `*.ghe.com` marketplaces surfaces a warning-level hint when a bare-`repo` cross-repo plugin source fails validation, naming the enterprise host and the host-qualified `repo` value to set. (#1319)
- `extends: org` correctly layers `dependencies.require` / `dependencies.deny` and `unmanaged_files` when the child omits the block entirely (`None` = transparent, `[]` = explicit override). (#1290, #1248)
- `--marketplace-output PATH` is hidden from `--help` and emits a stderr deprecation warning; auto-translates to `--marketplace-path claude=PATH`. (#1317)
- `apm view --help` and the `view` row in `apm --help` render in release binaries again; PyInstaller `optimize=2` was stripping `__doc__` from every Click command. (#1307)

### Deprecated

- `apm init --plugin` and `apm init --marketplace` are deprecated in favor of `apm plugin init` and `apm marketplace init`; legacy flags still work and print a one-line stderr warning, **removal in v0.16**. (#1370)

### Fixed

- `apm compile --watch` honors `targets: [...]` on every recompile instead of silently regenerating all-target outputs. (#1349, closes #1345)
- `apm install` no longer permanently blocks installs gated by `required-packages-deployed` after a degraded `deployed_files=[]` lockfile: non-skill integrators silently adopt byte-identical pre-existing files. (#1313)
- `apm audit` drift check returns skip-with-info (`passed=True`) when the install cache is cold, instead of failing the audit; CI pipelines that have not yet run `apm install` are not incorrectly red-marked. (#1289)
- `apm pack` no longer prints a misleading "No plugin.json found" warning for marketplace-publishing projects. (#1362)
- `apm marketplace init` scaffolds the snake_case `tag_pattern: "{name}-v{version}"` example instead of the schema-invalid camelCase `tagPattern`. (#1362)
- `apm install` respects the `targets:` whitelist for MCP servers exactly like skills, dropping non-listed runtimes even when their on-disk signal exists; greenfield projects (no `targets:`, no `--target`, no signals) now error consistently between `apm install` and MCP-only invocations. (#1336, closes #1335)
- Gemini CLI: `apm install -g --mcp NAME` writes to `~/.gemini/settings.json` (user scope); project-scope writes land at `<project_root>/.gemini/settings.json` instead of `cwd`. (#1306, closes #1299)
- Claude target: hook commands with relative paths now resolve to absolute paths in `settings.json`. (#1354, closes #1310)
- Claude target: hook ownership metadata is stored in a `.claude/apm-hooks.json` sidecar so APM can track owned hooks without violating the Claude `additionalProperties` schema. (#1359, closes #1279)
- Claude target: `apm install` preserves self-defined stdio MCP `env` values from `apm.yml` and stringifies non-string values like `PORT: 3000` for MCP compatibility. (#1224, closes #1222)
- Direct GitHub API and ADO/GHES `git ls-remote` calls now respect `PROXY_REGISTRY_ONLY` mode; all four validation paths skip outbound network probes. (#1357, closes #615)
- Target propagation no longer drops mid-pipeline at the intermediate `CompilationConfig` stage. (#1355, closes #765)
- `apm pack` and `apm install` now warn when `apm.yml` is missing but APM artifacts exist on disk. (#1255, closes #1056)
- `apm install` accepts Bitbucket Data Center / Server personal-repo URLs containing `~` (e.g. `https://example.com/scm/~user/repo.git`); the path-component whitelist on non-ADO hosts now includes `~` (RFC 3986 unreserved). Sourcehut `~user` paths are incidentally unblocked too. (#1377, closes #1375)

## [0.13.0] - 2026-05-11

### Breaking Changes

- The CLI self-updater moved from `apm update` to `apm self-update`. Inside an `apm.yml` project the bare `apm update` verb now refreshes project dependencies (matching `npm update`, `uv lock --upgrade`, `cargo update`); outside a project it forwards to `apm self-update` with a deprecation banner for one release. CI scripts that called `apm update` to refresh the binary should migrate now: `sed -i 's/apm update/apm self-update/g' your_scripts`. (#1244)

### Added

- `apm update` refreshes project dependencies the way npm/pip/cargo users expect: resolves `apm.yml` against latest refs, shows an added/updated/removed/unchanged plan, and prompts before mutating anything (`--yes` skips, `--dry-run` previews). (#1244)
- `apm self-update` updates the APM CLI binary itself (or shows distributor guidance when self-update is disabled at build time); `--check` only checks for a newer version. (#1244)
- `apm install --frozen` performs a CI-safe, read-only install that fails fast (exit 1) when `apm.lock.yaml` is missing or out of sync with `apm.yml`; mutually exclusive with `--update`. (#1244)
- Zero-config private-package auth on github.com, `*.ghe.com`, and GHES when the `gh` CLI is logged in: APM uses `gh auth token --hostname <host>` before falling back to `git credential fill`. (#630)
- GitLab marketplace and install support: `gitlab.com` and self-managed instances (via `GITLAB_HOST` / `APM_GITLAB_HOSTS`) use GitLab REST v4 for `marketplace.json` and raw file reads; nested group paths are disambiguated via object-form `git:` + `path:`. (#1149)
- **Windows installer parity:** CI and GHES/air-gapped runners can **pin `VERSION`**, set **`GITHUB_URL`** (https only) and **`APM_REPO`**, and use **`APM_INSTALL_DIR`** like `install.sh`. Pinned installs verify the release **`.sha256`** unless **`APM_SKIP_CHECKSUM=1`** or **`-SkipChecksum`** (emergency only); `GITHUB_URL` drives GitHub.com (`api.github.com`) vs GHES (`{host}/api/v3`) for latest discovery. (#668)
- Virtual subdirectory and raw-file packages now resolve from self-hosted Git services (Gitea, Gogs) via raw URL with API v1/v3 fallback. (#587)
- `git: parent` lets packages in a git monorepo reference sibling paths via `{ git: parent, path: ... }` without repeating the full `git:` URL; the lockfile stores expanded host, repo, and resolved ref like every other virtual git dependency. (#1149)
- `shared/apm.md` gh-aw workflow exposes a `target:` import input (default `all`) so consumer workflows can ship slim, single-harness bundles. (#1184)

### Changed

- `apm marketplace browse/search/add/update` route through the registry proxy when `PROXY_REGISTRY_URL` is set; `PROXY_REGISTRY_ONLY=1` blocks direct GitHub and GitLab host fallbacks; a plaintext-bearer warning fires on `http://` proxies unless `PROXY_REGISTRY_ALLOW_HTTP=1` is set. (#1149)
- `apm install --force` help text now states the flag does NOT refresh refs; the no-op nudge now reads "Lockfile already satisfied -- run `apm update` to resolve latest refs"; a one-time CI banner fires when `apm update` runs under `CI`/`GITHUB_ACTIONS` so pipelines see the dependency-refresh shift. (#1244)
- Tier-2 smoke job runs `tests/integration/test_core_smoke.py` against the built binary, exercising `init` / `install` / `compile` / `audit` / `policy status` to fail fast on the README promises; replaces `test_runtime_smoke.py`. (#1251)
- Integration tests now use marker-driven discovery: `requires_*` markers replace 21 `pytestmark = pytest.mark.skipif(...)` chains, `scripts/test-integration.sh` is a thin orchestrator, and new test files dropped into `tests/integration/` are picked up automatically. (#1167, #1247, #1249)
- Integration test apm-binary resolution prefers the local build (`./dist/apm-<os>-<arch>/apm`) over a system-wide `apm` on `PATH`, so contributors validating the binary under test are not silently shadowed by a global install. (#1167)
- Integration Tests merge-queue job is now sharded 4-way via pytest-split with `-n 2` xdist per shard, cutting wall-clock from ~30 min to ~6 min while keeping HOME-mutating tests race-safe. (#1263)

### Fixed

- `apm install` no longer silently overwrites pre-existing governance files; `check_collision()` now treats `managed_files=None` (first install, no lockfile) as an empty set so hand-rolled files in `.github/instructions/` are detected and protected. (#1256)
- Policy inheritance now fails closed: child policies that omit `unmanaged_files` inherit the parent's action instead of silently defaulting to `ignore`. (#1253)
- MCP server token injection now requires both an allowlisted server name and a verified HTTPS GitHub hostname, preventing PAT exfiltration via poisoned registry entries. (#1239)
- `apm install --target cursor` now emits Cursor-native MCP schema (`type: stdio` / `type: http`) instead of Copilot-only fields that Cursor silently discards; `.cursor/mcp.json` is gitignored to prevent accidental token commits. (#1240)
- `apm install` accepts full ADO HTTPS URLs with sub-path virtual packages (e.g. `https://dev.azure.com/org/proj/_git/repo/sub/path`) instead of rejecting them. (#1254)
- `apm install` no longer crashes with exit 128 when a mono-repo package depends on a sibling pinned to a non-HEAD commit; multiple SHA-pinned refs to the same repository now share a single cached clone. (#1258, #1259)
- `apm install --update` falls back from a stale `ADO_APM_PAT` to an `az login` AAD bearer in the preflight auth probe, matching the behavior of `apm install`; per-host stale-PAT warnings are lock-guarded so parallel installs emit one warning instead of one-per-thread. (#1212, #1214)
- `apm install` rejects unsupported flat-format `dependencies` (e.g. `dependencies: [owner/repo]`) with a clear error and structured-format hint instead of silently ignoring them. (#1189)
- `apm install` accepts the YAML list form under `target:` (e.g. `target: [copilot, claude]`); previously crashed with a garbled `Unknown target` error. (#1197)
- `apm install --target all` no longer enumerates the experimental `copilot-cowork` target, which was crashing project-scope installs and making `gh aw` workflows that pin `target: all` unusable. (#1191)
- `apm install --global <abs-local-path>` no longer rejects absolute local paths at user scope (regression from #1149); restores the post-#937 contract that only relative local paths are ambiguous at user scope. (#1247)
- `apm install` against a `--global` scope now writes MCP entries to the scope-resolved lockfile path instead of the project lockfile. (#1236)
- `apm install <git+https://...>` direct refs now apply the same manifest-driven credential validation as `apm.yml`-declared dependencies, closing a silent auth-fallback gap. (#1242)
- Dependency references no longer treat `:443`/`:80`/`:22` as distinct from default-scheme ports, so two manifest entries that differ only by an explicit default port resolve to the same package. (#1237)
- The experimental `cowork` config key is hidden from `apm config` output, and the verbose target-resolution log no longer leaks internal cowork plumbing. (#1241)
- Multi-account Git Credential Manager users: APM selects the right GitHub account automatically per repository (no account-picker prompt) when `credential.useHttpPath = true` is set. (#1226)
- `apm install` target-agnostic local bundles: `apm pack` no longer hardcodes `pack.target` into bundles; `apm install <bundle>` resolves the consumer target from project context and wires `.mcp.json` servers per target. (#1207, #1217)
- `Unknown target` error suggestions no longer advertise the `agent-skills` meta-target (which `apm targets` intentionally omits); the canonical set still accepts `agent-skills` via `--target` and `apm.yml`. (#1208, #1215)
- `apm outdated --help` now renders the missing one-line description. (#1216)
- `shared/apm.md` no longer wraps the `target` input in a `|| 'all'` fallback that broke gh-aw's expression-substitution regex and silently dropped consumer-supplied `target:` values. (#1185, #1186)
- GitLab monorepo marketplaces: `apm install plugin@marketplace` resolves plugins whose sources live in a subdirectory of the marketplace repository on GitLab-class hosts. (#1149)
- Protocol-fallback port warnings are deduplicated across parallel download workers via a threading lock, so each (host, repo, port) triple warns exactly once. (#1238)
- `apm marketplace add` accepts GitLab-class hosts; unsupported generic hosts now show separate recovery hints for GHES (`GITHUB_HOST`) and self-managed GitLab instead of only `GITHUB_HOST`. (#1149)
- Realigned the integration suite with current product contracts: copilot-target detection requires `.github/copilot-instructions.md` (post-#1154), `apm marketplace build` is removed in favor of `apm pack`, ADO virtual collections use the SUBDIRECTORY layout (post-#1094), and the `repo:` apm.yml key is replaced by `git:`. (#1257, #1261, #1264)
- `triage-panel` scheduled sweep now paginates oldest-first via GitHub MCP `search_issues` with `-label:status/triaged sort:created-asc`, so daily runs drain the untriaged backlog instead of processing one issue per cron tick. (#1193, #1194)
- **Policy `unmanaged_files`:** Child policies that omit the block (or use an empty mapping) under `extends:` inherit the parent org settings transparently, fixing silent downgrades such as losing `action: deny`; values that are not YAML mappings (lists or scalars) are rejected with a recovery hint. (#1198, #1248)

## [0.12.4] - 2026-05-07

### Fixed

- `apm install` now removes deployed files when a package is removed from `apm.yml`. Three sequential early-returns previously short-circuited the cleanup phase when the manifest was emptied; the orphan-cleanup logic itself was correct. (#1173)
- `apm audit --ci` no longer reports false drift on self-package primitives that link to repo-root files (`[..](../../FILE.md)`). The replay's in-package asset rewriter now re-anchors `target_location` onto `package_root` when the candidate sits outside the scratch tree, mirroring real-install output. (#1182)

## [0.12.3] - 2026-05-06

### Security

- `apm install --target copilot` no longer bakes secret values into `~/.copilot/mcp-config.json`: env-var placeholders (`${env:VAR}`, `${VAR}`, legacy `<VAR>`) are translated to Copilot's native `${VAR}` runtime form so secrets never touch disk. Rotate any previously-baked secrets and re-run install. (#1169, closes #1152)

### Changed

- Explicit, auditable target resolution: `apm install` / `apm compile` follow a strict `--target` > `apm.yml target:` > auto-detect chain, print a `[i] Targets: ... (source: ...)` provenance line, and exit 2 on empty repos instead of silently defaulting to `copilot`. Adds `apm targets` discovery command and `apm compile --all` (deprecates `--target all`). (#1165, closes #1154, #1122, #1130, #518, #888, #891, #650, #1056)
- `apm init` opens an interactive numbered-toggle target checklist pre-seeded from filesystem signals so users land in Tier 2 (`apm.yml target:`) by default; adds `--target` for scripted use. (#1165)
- `apm install` honours `policy.fetch_failure_default: block` for `no_git_remote` / `absent` / `empty`, matching the audit behaviour. (#1164)

### Fixed

- `apm audit --ci` no longer silently passes when no org policy is resolved: auto-discovery warns on stderr and honours `policy.fetch_failure_default: block` to fail closed (exit 1); JSON/SARIF on stdout stays clean. (#1164, closes #1159)
- SCP-shorthand SSH URLs from non-`git` users -- `<user>@github.com:owner/repo` (EMU) and `<user>@ssh.dev.azure.com:v3/<org>/<project>/<repo>` (ADO) -- now parse correctly in dependency parsing and policy auto-discovery. (#1164)
- `apm install` against a branch ref re-downloads when upstream advances past the lockfile-recorded SHA, and self-heals lockfiles produced by APM <= 0.12.2 on next install. (#1158)
- In-package relative markdown links are rewritten to their `apm_modules/` location at install time so sibling references survive the `.agents/.github` deploy split. (#1160, closes #1147)
- `.apm-pin` cache marker no longer leaks into skill deploy targets on subsequent installs. (#1153)

## [0.12.2] - 2026-05-05

### Added

- **`apm audit` now catches forgotten installs and hand-edits by default.** No more shipping stale `.github/instructions/` because someone forgot to re-run `apm install`, no more silent hand-edits to regenerated content. Opt out with `--no-drift`. See the [Drift Detection guide](https://danielmeppiel.github.io/awd-cli/guides/drift-detection/). (#1137, closes #1071, supersedes scope of #898)

### Fixed

- **Parallel subdir install race.** `apm install` no longer intermittently fails with `RuntimeError: Subdirectory '<path>' not found in repository` when multiple dependencies (including ADO sub-path deps) resolve to different subdirectories of the same `repo@ref`. The shared clone cache now stores subdir-agnostic bare clones and each consumer materializes its own working tree (mirrors the WS3 `GitCache` pattern). (#1135, fixes #1126, fixes #1140)
- **Re-installing the same package no longer rmtree's it.** `compute_package_hash` now excludes the `.apm-pin` cache marker (introduced by #1137) so the supply-chain content-hash check sees a stable hash across installs instead of falsely tripping and deleting `apm_modules/<owner>/<pkg>/`. (#1142, regression from #1137)

### Changed

- **Docs: `first-package` guide accuracy.** Clarifies how `includes: auto` actually behaves and corrects the skill deployment paths so a newcomer's first package matches what `apm install` writes to disk. (#1129)
- **Docs: APM's role for skills, plugins-as-packages, ADO sub-paths.** Six user-surfaced doc gaps closed in one pass -- unifies the "plugin == package" framing, adds ADO sub-path install examples, and states the current stability posture so users stop guessing from release notes. (#1127)

## [0.12.1] - 2026-05-03

### Added

- **Cursor slash command support (Cursor 1.6+).** `apm install` deploys package `.prompt.md` files to `.cursor/commands/*.md` when a `.cursor/` directory is present, completing cross-tool slash-command parity with Claude Code, OpenCode, and Gemini CLI. (#1046)
- **`apm install` performance + UX overhaul:** WS3 persistent two-tier cache for git + HTTP (with rev-parse HEAD verification on cache hits), parallel level-batched BFS dependency resolution, parallel MCP registry batch lookups with ETag-revalidated HTTP cache, in-install repo clone dedup for subdirectory deps, reflink-aware file copies with write-dedup for cache checkouts, live progress UI for parallel resolution and download, per-phase timing in `--verbose`, elapsed time on every exit path, and ASCII-only progress bar. (#1116)

### Fixed

- **gh-aw lock workflows: bump `microsoft/apm-action` v1.5.0 -> v1.6.0** so packed bundles use the legacy `--format apm` layout that `apm unpack` accepts after the v0.12.0 default flip to plugin format. (#1121)
- **Windows CI: explicit UTF-8 encoding** in the `_make_package` test helper to unblock Windows runners. (#1124)

## [0.12.0] - 2026-05-03

### Added

- **`--target agent-skills` deploys skills to `.agents/skills/` (cross-client shared directory).** The new target writes `SKILL.md` files to the [agentskills.io](https://agentskills.io) standard location without tying them to a single client. Excluded from `--target all` (explicit opt-in only); combine with `--target all,agent-skills` for both. Deduplicates with Codex when both targets resolve to the same path. User-scope (`-g`) deploys to `~/.agents/skills/`. (closes #737)
- **Claude Code as MCP install target.** `apm install --runtime claude` (and auto-detection when `.claude/` exists or the `claude` binary is on PATH) writes MCP server entries to project-scope `.mcp.json` and user-scope `~/.claude.json` per the [Claude Code MCP schema](https://code.claude.com/docs/en/mcp). Project writes are opt-in (gated on the presence of `.claude/`, mirroring Cursor/OpenCode) and user writes are atomic with `0o600` permissions on first creation so concurrent Claude Code sessions cannot truncate the shared config or leak embedded OAuth state. Stdio entries are emitted with explicit `type: "stdio"` so `claude mcp list` renders them identically to entries installed via `claude mcp add --transport stdio`. Schema fidelity is regression-locked by golden fixtures captured live from the upstream `claude` CLI (see `tests/integration/test_claude_mcp_schema_fidelity.py`). Stale-cleanup defaults conservatively when the install scope is unspecified -- only the project file is touched without an explicit `-g/--global` opt-in. Note: Claude Code's third LOCAL scope (per-project private under `~/.claude.json -> projects.<path>.mcpServers`) is intentionally not implemented, since APM packages target reproducible team installs (PROJECT/USER), not per-user-per-project private state. (#1104, closes #643) -- by @dmartinol
- **`apm install <local-bundle-path>` deploys a previously packed bundle (directory or `.tar.gz`) air-gapped, with sha256 integrity verification against the bundle's embedded `apm.lock.yaml`.** Honours `--target`, `--global`, `--force`, `--dry-run`, plus a new `--as ALIAS` log/display label flag. Local installs record written paths in the project lockfile (`local_deployed_files` / `local_deployed_file_hashes`) and never mutate `apm.yml`. `apm unpack` is now `[Deprecated]` and points at this entrypoint. (#1098)
- **`apm pack` now embeds `apm.lock.yaml` inside the bundle** with two new `pack:` fields (`target`, `bundle_files`: a `path -> sha256` manifest) so installs can verify integrity and detect target mismatches before writing any file. (#1098)
- **`apm compile -t copilot` now emits `.github/copilot-instructions.md` with zero user configuration** -- APM's first Copilot-native compile target. Global instructions in `.apm/instructions/` are assembled into the file VS Code and GitHub Copilot read automatically; switching targets cleans it up. APM dogfoods this target. (#1048)
- **`apm marketplace add` accepts full HTTPS URLs and nested HOST/group/sub/.../REPO shorthands.** You can now paste a repository URL straight from the browser (e.g., `apm marketplace add https://github.com/acme/plugin-marketplace`) and register marketplaces hosted under nested sub-paths on GitHub Enterprise (`ghes.corp.example.com/org/team/repo`). Path-traversal sequences in the parsed segments are rejected via `validate_path_segments`. Non-GitHub hosts (GitLab, Bitbucket, etc.) are explicitly rejected at registration time with an actionable error -- this avoids forwarding GitHub credentials to unintended hosts and the silent fetch-time 404 that previously resulted; native non-GitHub support is tracked separately. (#1034, closes #1027)
- Regression tests for `apm compile` placement of narrow `applyTo` patterns: instructions whose matches all live deep inside one subtree are now pinned to the deepest covering directory instead of being hoisted to the project root, across both selective and single-point placement strategies. Also covers the file-walk cache that skips repeated filesystem scans for the same glob. (#871)
- **`apm marketplace audit <name>`** -- detect supply-chain risk in a marketplace with one command. It fetches each plugin's own `apm.yml` at its pinned ref and warns when transitive `dependencies.apm` entries bypass marketplace pinning. Default run is informational and exits 0; `--strict` exits non-zero on bypass warnings or unverifiable plugins, for use in CI. Complements the existing `apm marketplace doctor` environment diagnostics. (#881)
- **`apm pack` marketplace builder hardening.** Local source paths are now emitted relative to `metadata.pluginRoot` (fixes double-prefix bug). New pass-through fields: `author`, `license`, `repository`, `keywords` (alias for `tags`). Curator-wins override semantics for `description`/`version` on remote entries. Security guards reject path traversal and absolute paths post-subtraction. (#1061)
- **Plugin manifest schema-conformance tests.** `tests/unit/test_plugin_exporter_schema.py` validates every shape of `plugin.json` produced by `apm pack` (synthesized, authored, and authored-with-stale-keys) against the vendored official schema. Companion marketplace conformance lives in `tests/unit/marketplace/test_schema_conformance.py`. (#1061)
- **APM now compiles and integrates to Windsurf/Cascade.** New first-class `--target windsurf` support: instructions deploy as `.windsurf/rules/` with trigger frontmatter, agents deploy as `.windsurf/skills/<name>/SKILL.md`, commands as `.windsurf/workflows/`, hooks merge into `.windsurf/hooks.json`, and MCP servers configure via `~/.codeium/windsurf/mcp_config.json`. Auto-detection, user-scope deployment, and `apm pack` all support the new target. (#1066)
- Slash commands installed from APM packages now surface argument hints in Claude Code -- `apm install` automatically maps prompt `input:` to Claude's `arguments:` front-matter, rewrites `${input:name}` references to `$name`, and auto-generates `argument-hint`. Argument names are validated against an allowlist to prevent YAML injection from third-party packages, and the mapping is reported at install time. (#1039)

### Changed

- **Skills for Copilot, Cursor, OpenCode, and Codex now deploy to `.agents/skills/` by default (skill routing convergence).** The four clients whose documentation lists `.agents/` as a skill discovery path now share a single deployment directory, eliminating up to 4 redundant copies per skill when `--target all` is used. Claude retains its native per-client routing (`.claude/skills/`); Gemini joins the convergence in the entry below. Pass `--legacy-skill-paths` (or set `APM_LEGACY_SKILL_PATHS=1`) to restore the previous per-client layout. (closes #1103)
- **Gemini CLI joins the `.agents/skills/` convergence by default.** Gemini CLI docs list `.agents/skills/` as the preferred alias over `.gemini/skills/`, so Gemini now shares the converged deployment directory with Copilot, Cursor, OpenCode, and Codex (5 clients total). Claude remains on its native `.claude/skills/` routing. (#737)
- **Auto-migration**: `apm install` now migrates legacy per-client skill deployments (`.github/skills/`, `.cursor/skills/`, `.opencode/skills/`, `.gemini/skills/`) recorded in `apm.lock.yaml` to `.agents/skills/`. Foreign / hand-authored skills outside the lockfile are left untouched. Use `--legacy-skill-paths` to opt out. (#737)
- **Renamed `NOTICE.md` -> `NOTICE`** to follow the Apache / CNCF convention used by upstream third-party-attribution files (e.g. `kubernetes-sigs/kro`, `kubernetes-sigs/headlamp`). The generator (`scripts/generate-notice.py`), `make notice` target, and `NOTICE Drift Check` workflow now operate on the extension-less path. (#1073)
- **NOTICE: added "Submitted on behalf of a third-party" section** crediting five contributors whose pull requests landed before the `microsoft-github-policy-service` CLA bot recorded a signature on file -- in keeping with the section-7 wording adopted by CNCF NOTICE files. Driven by a new `_third_party_submissions` block in `scripts/notice-metadata.yaml`. (#1073)
- **BREAKING: `apm pack` now produces a Claude Code plugin directory by default — zero extra flags, schema-validated `plugin.json`, convention dirs auto-discovered.** The legacy APM bundle layout is preserved under `--format apm`. Migration: CI workflows and scripts that consume the legacy bundle must add `--format apm` (the [`microsoft/apm-action`](https://github.com/microsoft/apm-action) wrapper has been updated accordingly). (#1061)
- **Plugin manifest schema conformance.** The synthesized/written `plugin.json` no longer emits `agents`/`skills`/`commands`/`instructions` keys pointing at the convention directories — these are auto-discovered by Claude Code, and per the [official schema](https://json.schemastore.org/claude-code-plugin.json) those array entries must be `./*.md` paths to *additional* files. The convention dirs themselves are still copied to disk. When stripping such keys from an authored `plugin.json`, `apm pack` now emits a warning so authors can clean up their source. (#1061)

### Deprecated

- **`--target agents` is deprecated** -- it maps to `copilot` (`.github/`), not `.agents/`. Use `--target copilot` or `--target agent-skills`. Removal in v1.0. (closes #627, #640, #664)

### Removed

- **BREAKING: dropped support for `.collection.yml` / `.collection.yaml` virtual packages.** Dependencies whose paths end in `.collection.yml` or `.collection.yaml` now raise a `ValueError` at parse time with a migration message. Convert any such entry to a regular `apm.yml` with a `dependencies:` section under the same subdirectory, then reference the directory itself as a subdirectory virtual package (no extension). The internal `VirtualPackageType.COLLECTION` enum value, the `download_collection_package` codepath, the `is_virtual_collection()` reference helper, and the `META_PACKAGE` package-type label have been removed -- none were persisted to the lockfile, so existing locks are unaffected. (#1097, closes #1094) Thanks @edenfunf for the original PR.

### Fixed

- **`apm install` now anchors transitive `local_path` deps on the declaring package's directory (npm/pip/cargo parity).** Sibling/monorepo layouts (e.g. `../base` declared inside `packages/specialized/apm.yml`) now resolve relative to the declaring package, not the consumer's project root. **Security tightening:** remote-cloned packages can no longer declare `local_path` deps -- both relative and absolute paths are rejected at `ERROR` severity at resolve time. (#1111, closes #857) Thanks @JahanzaibTayyab.
- `apm compile` no longer silently drops instructions without an `applyTo` pattern from generated `AGENTS.md` and `CLAUDE.md`; globals now render under a `## Global Instructions` section, matching the optimizer's existing `(global)` placement (#1088, closes #1072)
- `apm install` no longer masks local-bundle install failures with `UnboundLocalError`. (#1108)
- **`apm install <pkg>@<marketplace>` no longer fails for all marketplace packages.** The install resolver now accepts both legacy and current marketplace key names: `repository`/`repo` for github sources, `url`/`repo` for git-subdir sources, and `type`/`source` as the source-type discriminator. A scheme guard rejects full URLs passed through the `url` fallback. (#1106, closes #1105)
- **`apm install --update` no longer fails for GHES/generic hosts** that rely on git credential helpers (e.g., `git-credential-manager`) for authentication. The preflight auth probe was blocking credential helpers by setting `GIT_CONFIG_GLOBAL=/dev/null`; it now uses the same relaxed environment as the clone fallback path for non-GitHub/non-ADO hosts. (#1082)
- `apm compile --dry-run -t copilot` now faithfully simulates the hand-authored file guard: a `.github/copilot-instructions.md` lacking the APM marker is reported as `skipped=1` (matching the real run) instead of as `generated=1`. Previously dry-run would claim a write that a real run would refuse, giving CI preview gates a false signal. (#1048)
- `apm compile -t claude,copilot` (and any multi-target list including `copilot`) now correctly generates `.github/copilot-instructions.md`; previously it was silently skipped on the multi-target code path. (#1048)
- `apm compile` no longer overwrites a hand-authored `.github/copilot-instructions.md`; if the file lacks the APM-generated marker, regeneration is skipped with a warning that names the literal marker line (`<!-- Generated by APM CLI from .apm/ primitives -->`) so users can self-serve recovery. **Migration:** to adopt APM management of an existing file, either delete or rename it and re-run `apm compile`, or prepend the marker line to the top of the file and re-run `apm compile`. (#1048)
- Generated footer in `.github/copilot-instructions.md` now reads `apm compile` (was `specify apm compile`). (#1048)
- `apm compile --targets claude` no longer lists `@apm_modules/{owner}/{package}/CLAUDE.md` dependencies for packages that don't have a `CLAUDE.md` file on disk (#1047)
- **`apm prune` no longer flags directories it put there itself** -- skills installed from a subdirectory path (e.g., `owner/repo/.apm/skills/skill-name`) no longer cause the parent `owner/repo/` clone to appear as an orphan. Fixes spurious removal prompts in multi-skill and monorepo-style setups. The same fix applies to `apm deps list` and `apm compile`. A genuinely orphaned `owner/repo` package is still flagged even when a sibling subdirectory dep shares the same `owner/repo` root. No changes to `apm.yml` or the lockfile are required to benefit from this fix. (#1050)

## [0.11.0] - 2026-04-29

### Added

- **`apm pack` is now the single command for marketplace builds** -- with an `apm.yml` `marketplace:` block it emits `.claude-plugin/marketplace.json` directly. New flags: `--offline`, `--include-prerelease`, `--marketplace-output PATH`. (#722)
- **Author marketplaces from `apm.yml`.** New top-level `marketplace:` block, `apm marketplace migrate` to consolidate legacy `marketplace.yml`, `apm init --marketplace` to scaffold, and first-class `source: ./local/path` package sources. (#1038)
- **Codex CLI installs are now project-scoped.** MCP config lands in `.codex/config.toml` for project installs (no more polluting the user-global file); user-scope primitive deployment is also supported. (#803)
- **Cross-org private packages in `shared/apm.md`** via a new `apps:` array (one GitHub App per credential group, matrix fan-out). The single-app shorthand (`app-id` / `private-key` / `owner` / `repositories`) is preserved. (#982)

### Changed

- **`apm marketplace add` preserves the upstream alias** -- now defaults to the `name` declared in the fetched `marketplace.json` instead of the repo name, so install instructions in third-party READMEs work verbatim. (#1032)
- **`--policy` / `--policy-source` help is unified** across CLI and docs, with lockstep tests pinning all surfaces against drift. (#1000, closes #998 #994)
- **BREAKING: invalid `target:` values now fail loud.** CSV strings (`target: a,b,c`), unknown tokens, empty values, and `all` mixed with other targets used to silently no-op `apm install` / `apm compile`; they now raise a parse error. Omitting `target:` still auto-detects. (#820)
- Rename `DownloadStrategyManager` -> `DownloadDelegate` and fix double-checked-locking bug in marketplace registry `_load()`. (#918)

### Removed

- **BREAKING: `apm marketplace build` removed** -- `apm pack` is the replacement; the old verb exits 2 with a migration hint. The `marketplace_authoring` experimental flag is also gone (authoring is GA). (#722)

### Deprecated

- Standalone `marketplace.yml` -- still loaded with a deprecation warning, removal slated for v0.13. (#1038)

### Fixed

- **`apm install` works with your existing credential chain (SSO, EMU, GHES tokens).** Validation now uses the same credentials as the actual clone (PAT header-injected, then git credential helper, then SSH for explicit `#ref` pins) -- enterprise users whose env-var PAT has narrower SSO/EMU access than their `gh auth setup-git` / OS keychain are no longer false-rejected by the installer's API probe. Validation logic is now a separate module (`github_downloader_validation.py`), laying groundwork for future credential-provider extensibility. (#941)
- **`shared/apm.md` single-credential-group runs no longer fail validation** with a spurious `missing APM bundles: apm-default` -- a normalisation step recreates the per-group subdir layout that `actions/download-artifact@v5+` flattens away. (#1051)
- **`apm pack` works against GitHub Enterprise and other Git hosts** -- honors `GITHUB_HOST` for GHES auth and accepts GitHub / GHES / GitLab / Bitbucket / ADO / SSH URL forms. (#1008)
- **ADO Entra ID auth no longer silently fails.** Bearer tokens from `az account get-access-token` are plumbed through, errors are typed + actionable (4-case diagnostic), and `apm install --update` pre-flights auth before touching files. (#1015)
- `apm marketplace add` now uses the `name` field from the fetched `marketplace.json` as the default local alias, falling back to the repo name only when the manifest omits it or declares an invalid value. This restores parity with Claude Code install instructions (e.g. `addyosmani/agent-skills` registers as `addy-agent-skills` as that repo's README documents). Existing marketplace entries are unaffected; use `--name` to override explicitly. (#1032)
- `GEMINI.md` is now only created when explicitly targeted. (#1019)
- Windows-friendly: auto-discovery CLI output uses POSIX paths so `apm install` / `apm compile` output is readable on Windows. (#1018)
- Generated-file footer no longer prints stray `specify` before `apm compile`. (#996)
- CodeQL `clear-text-storage` false-positive resolved (variable rename). (#1002)

## [0.10.0] - 2026-04-27

### Added

- **Microsoft 365 Copilot Cowork** target works end-to-end: `apm install --target cowork --global` deploys skills to OneDrive (behind `apm experimental enable cowork`). (#926)
- **[Experimental] `apm marketplace` authoring CLI**: maintainers can scaffold, build, validate, and publish Anthropic-compliant marketplaces from the CLI (`init` -> `package add` -> `build` -> `publish`). (#790)
- README "Coming from `npx skills add`?" 30-second migration table for users arriving from the agentskills.io ecosystem. (#980)
- `NullCommandLogger` class (`src/apm_cli/core/null_logger.py`) -- null-object pattern for logger injection, eliminating 32 conditional logger forks in `MCPIntegrator`. (#918)
- Thread-safety infrastructure: `_get_console()` double-checked locking singleton, marketplace registry cache `threading.Lock`. (#918)
- 40 characterisation tests for `MCPIntegrator` methods (`install()`, `remove_stale()`, `collect_transitive()`). (#918)
- `_build_children_index()` helper in uninstall engine for O(n) reverse-dependency lookups. (#918)
- Performance benchmarks and scaling guards for complexity audit refactors (`tests/benchmarks/test_audit_benchmarks.py`, `test_scaling_guards.py`): 16 benchmark tests covering dependency parsing, children index, primitive discovery, registry cache, console singleton, and NullCommandLogger; 3 scaling-ratio guards run in the default test suite to catch O(n^2) regressions. (#918)
- Expanded performance benchmark suite with P0 and P1 hot-path coverage: `compute_package_hash`, `get_all_dependencies`, `is_semantically_equivalent`, `flatten_dependencies`, `to_yaml`, `compute_deployed_hashes`, `optimize_instruction_placement`, `_rewrite_markdown_links`, `partition_managed_files`, LockFile round-trip, and `register_contexts` -- 52 new benchmark tests plus 2 additional scaling guards. (#918)
- Iteration 2 benchmark coverage: `_match_double_star` recursive glob matcher, `ContentScanner.scan_text` and `strip_dangerous` security scanning, `build_dependency_tree` BFS resolver, `_parse_ls_remote_output` and `_sort_remote_refs` git ref parsing, `analyze_directory_structure` compiler analysis, and `collect_transitive` MCP integration -- 77 new benchmark tests plus 1 additional scaling guard. (#918)

### Changed

- [Experimental] `apm marketplace plugin` renamed to `apm marketplace package` (npm/pip/cargo familiarity); `--help` grouped into Consumer / Authoring sections. (#722)
- `MCPIntegrator` logger handling: methods default to `NullCommandLogger` instead of `None`, removing 32 `if logger:` / `elif logger:` conditional forks (net -91 production lines). (#918)
- Install pipeline lockfile reads reduced from 2x to 1x by caching early lockfile on `InstallContext`. (#918)
- `APMPackage.from_apm_yml()`: deduplicated dependency parsing via `_parse_dependency_dict()` classmethod. (#918)
- Uninstall engine BFS orphan detection: O(n^2) full-scan replaced with O(n) reverse-dep index. (#918)
- Primitive discovery scanning: 9+ `glob.glob()` calls replaced with single `os.walk` + `fnmatch` pass. (#918)
- MCP registry config reads: O(servers x runtimes) reduced to O(runtimes) via function-scoped cache. (#918)
- `_get_console()`: returns thread-safe singleton instead of creating new `Console()` per call. (#918)
- Marketplace registry cache: `_load()`, `_save()`, `_invalidate_cache()` protected with `threading.Lock`. (#918)
- Complexity audit -- decomposed god functions in `reference.py`, `audit.py`, `deps/cli.py`, and `script_runner.py` into focused single-responsibility helpers (largest: `audit()` 290 lines split into thin dispatcher + `_audit_ci_gate` + `_audit_content_scan` with shared `_AuditConfig` dataclass). (#918)
- Decomposed `github_downloader.py` into three modules: `git_remote_ops.py` (ref parsing), `download_strategies.py` (backend downloads), and a slimmed orchestrator. (#918)
- Decomposed `install()` god function (555 lines) into focused helpers with `InstallContext` parameter bundle. (#918)

### Fixed

- Docs site auto-deploys again after bot-cut releases (now triggered on tag push). (#981)
- Bare `except:` clauses in `formatters.py` (5) and `script_formatters.py` (2) now catch `Exception` instead of `BaseException`, allowing `KeyboardInterrupt` and `SystemExit` to propagate correctly. (#918)
- Silent auth fallback in `discovery.py:_get_token_for_host()` now logs `logger.debug()` when the token manager fails, making credential resolution failures visible with `--verbose`. (#918)
- Silent `except Exception: pass` handlers in `agents_compiler.py` (3) now emit `_logger.debug()` traces for config loading and constitution injection failures. (#918)
- Double `iterdir()` walk in `script_runner.py:_resolve_prompt_file()` collapsed to a single pass. (#918)

### Documentation

- Clarify `NullCommandLogger` partial interface and visible-output semantics in docstring. (#918)

### Maintainer tooling

- `pr-description-skill` ships an evals suite so PR-description quality regressions are caught in CI without an LLM API key. (#985)
- `pr-description-skill` mermaid guidance hardened with `assets/mermaid-conventions.md` (diagram-type-by-intent + GitHub-renderer gotchas `mmdc` misses). (#984)
- Cowork tests mock `sys.platform` so the macOS auto-detection paths don't false-fail on Windows CI. (#989)

## [0.9.4] - 2026-04-27

### Added

- **Day-0 install parity with `npx skills add`**: every public repo that installs cleanly with `npx skills add owner/repo` now installs with `apm install owner/repo`. APM recognises bare `skills/<name>/SKILL.md` (vercel-labs/agent-skills, xixu-me/skills, larksuite/cli, the agentskills.io ecosystem) as a first-class shape (`SKILL_BUNDLE`); `apm.yml` is optional. `--skill <NAME>` (repeatable) selects a subset and **persists** it to `apm.yml` + `apm.lock.yaml`, so bare `apm install` is reproducible across machines. `--skill '*'` resets; `apm audit --ci` flags drift. (#974)
- `curl | sh` install works in air-gapped, GHE, and internal-mirror setups: `install.sh` now reads `APM_INSTALL_DIR`, `GITHUB_URL`, `APM_REPO`, and `VERSION` (or `@vX.Y.Z` arg) -- pinning a version skips the GitHub API entirely, so corporate runners without api.github.com egress can bootstrap APM. (#660)

### Changed

- `apm marketplace` authoring commands (init, build, check, outdated, doctor, publish, package) ring-fenced behind `apm experimental enable marketplace-authoring` feature flag (default: disabled) (#790)
### Fixed

- `apm install` no longer fails behind corporate TLS-intercepting proxies: validation now honours `REQUESTS_CA_BUNDLE` instead of misreporting CA failures as auth errors. (#911)
- `apm experimental <subcommand> --help` now shows the subcommand's own help; CLI help text and short flags aligned from the 2026-04-24 audit. (#910, #903)

### Maintainer tooling

- Untriaged issues are auto-triaged by the `apm-triage-panel` skill on a daily oldest-first sweep (max 10/run) plus `status/needs-triage` for on-demand. Decisions are agentic proposals; any maintainer label edit wins. (#954)
- Docs site auto-deploys again after bot-cut releases (workaround for GitHub's `GITHUB_TOKEN`-suppressed `release: published` event). Silently broken since v0.9.3. (#953)
- Triage-panel themed issues now reach the PGS project board (dispatches `project-sync` directly; same `GITHUB_TOKEN` event-suppression class as #953). (#971)
- Issue templates use canonical APM labels; `python-architect` agent documents the mermaid `classDiagram :::cssClass` GitHub-render trap. (#958, #970)

## [0.9.3] - 2026-04-26

### Added

- **Gemini CLI** as a supported APM target (`--target gemini`): auto-detects `.gemini/`, writes MCP config to `.gemini/settings.json`, and adds `apm runtime setup|remove gemini`. (#917)
- Experimental `cowork` target for Microsoft 365 Copilot Cowork custom-skill deployment via OneDrive (`apm experimental enable cowork`; `apm install --target cowork --global`; persisted via `apm config set cowork-skills-dir`). (#913)
- `apm experimental` command group (`list` / `enable` / `disable` / `reset`) lets you opt into new behaviour before it graduates to default. Ships with the `verbose-version` flag. (#849)
- `apm audit --ci` now verifies hash integrity of locally deployed `.apm/` files so hand-edits and config drift fail CI instead of slipping through. (#887)
- `includes:` manifest field (`auto` or list) gives you explicit control over which local `.apm/` files are deployed; pair with `policy.manifest.require_explicit_includes` to block silent expansion. Audit raises an `includes-consent` advisory while you migrate. (#887)
- `apm-triage-panel` skill: three-persona issue triage panel (DevX UX, Supply Chain Security, APM CEO) emitting a single labelled-decision comment, mirroring `apm-review-panel`. (#915)
- `apm-primitives-architect` persona for designing and critiquing `.apm/` skill bundles, plus a `pr-description-skill` that enforces self-sufficient PR bodies (TL;DR/Problem/Approach/Implementation/Diagrams/Trade-offs/Benefits/Validation/How-to-test) with anchored citations and validated mermaid. (#882, #884)
- New docs guide [`dev-only-primitives`](https://danielmeppiel.github.io/awd-cli/guides/dev-only-primitives/): canonical pattern for maintainer-only primitives that must not ride into your published bundle. (#949)
- Maintainer tooling: PGS project-board sync workflow keeps issues in lockstep with labels/milestones; `APM Self-Check` CI job dogfoods `apm audit --ci` and regeneration-drift gates. (#919, #885)

### Changed

- HYBRID-skill review pipeline: `apm-review-panel` now produces a single CEO-synthesized verdict per run (no per-persona spam), with Hybrid E auth-expert routing and `python-architect`'s mandatory three-artifact contract. PRs get one high-signal comment. (#882, #905, #907, #908)
- Faster primitive discovery on large repos: `compilation.exclude` patterns now prune traversal at the directory level instead of post-filtering. (#870)
- `apm-action` bumped to `v1.4.2` (used by `shared/apm.md` workflows): fixes restore-mode workspace pollution that was overwriting your tracked `apm.lock.yaml` / `apm.yml` / `apm_modules`. (#904)
- CI release-binary smoke (Linux x64/arm64, Windows) only runs on tag/schedule/dispatch instead of every push, cutting ~15 redundant codex downloads/day; release-time gating unchanged. (#878)
- Branch-protection docs: clarify the required check-run name is `gate` (not the workflow display string `Merge Gate / gate`). (#874)

### Fixed

- HYBRID packages (apm.yml + SKILL.md, no `.apm/`) and CLAUDE_SKILL packages with sibling `agents/`/`assets/`/`scripts/` dirs now install correctly via the skill-bundle path; previously `apm install` rejected them silently and looked like a hang. Direct-dependency integration failures now print `[x]` and exit 1 instead of failing silently. (#946)
- `apm update` no longer breaks on Debian trixie arm64, Fedora 43, and similar distros where the bundled PyInstaller `LD_LIBRARY_PATH` was leaking into system `curl`/`tar` and triggering `libssl.so.3: version 'OPENSSL_3.2.0' not found`. Closes #894 (#899)
- `apm install` at user scope no longer recursive-globs your entire home directory: scan is scoped to `~/.apm/`. Fixes #830 (#850)
- `apm audit --ci` now also catches drift / missing / tampered files for locally-authored `.apm/` content (not just installed packages); `apm pack` strips local-content fields so they can't leak into bundled lockfiles. (#887)
- `apm install` for ADO orgs that disable PAT creation: error messages on generic git hosts now surface the custom port too. Custom transport types in MCP-server config are validated up front (defaulting to `http` when missing) instead of writing garbage. Closes #791 (#812)
- Windows: `apm install` no longer false-positives `PathTraversalError` on policy cache dirs that don't yet exist (8.3 short-name resolution mismatch). (#895)
- macOS: long inline policy YAML strings (>1023 bytes) no longer crash with `OSError [Errno 63] File name too long`; they fall back to string-mode parsing. Closes #848 (#860)
- Merge queue: `gate` check now reports inside the queue (added `merge_group` trigger), unblocking PRs that were stuck on "Expected -- Waiting for status to be reported". (#921)
- `apm-review-panel` workflow only runs on PRs labelled `panel-review`, eliminating spurious panel runs on every PR. (#948)

### Removed

- Deleted dead `ci-integration-pr-stub.yml` workflow stubs left over from the pre-merge-gate model. No user impact; reduces CI noise. (#875)

## [0.9.2] - 2026-04-23

### Added

- `apm install` supports Azure DevOps AAD bearer-token auth via `az account get-access-token`, with PAT-first fallback for orgs that disable PAT creation. Closes #852 (#856)
- New `enterprise/governance-guide.md`: flagship governance reference for CISO / VPE / Platform Tech Lead audiences; trims duplication across `governance.md`, `apm-policy.md`, `integrations/github-rulesets.md`; adds `templates/apm-policy-starter.yml`. (#851)
- Enterprise docs IA refactor: hub page + merged team guides, deduped governance content. (#858)
- Landing page rewritten around the three-pillar spine. (#855)
- First-package tutorial rewritten end-to-end; fixes `.apm/` anatomy hallucinations. (#866)
- `apm install --ssh` / `--https` flags and `APM_GIT_PROTOCOL=ssh|https` env to pick the initial transport for shorthand dependencies (#778)
- `apm install --allow-protocol-fallback` flag and `APM_ALLOW_PROTOCOL_FALLBACK=1` env as the migration escape hatch for cross-protocol fallback (#778)
- Add APM Review Panel skill (`.github/skills/apm-review-panel/`) and four new specialist personas (`devx-ux-expert`, `supply-chain-security-expert`, `apm-ceo`, `oss-growth-hacker`) with auto-activating per-persona skills. Routes specialist findings through an APM CEO arbiter for strategic / breaking-change calls, with the OSS growth hacker side-channeling adoption insights via `WIP/growth-strategy.md`. Instrumentation per Handbook Ch. 9 (`The Instrumented Codebase`); PROSE-compliant (thin SKILL.md routers, persona detail lazy-loaded via markdown links, explicit boundaries per persona).
- `apm view plugin@marketplace` displays marketplace plugin metadata (name, version, source, description) (#514)
- `apm outdated` checks marketplace plugin refs and shows a "Source" column distinguishing marketplace vs git updates (#514)
- `apm marketplace validate` command with schema validation and duplicate name detection (#514)
- Ref immutability advisory: caches plugin-to-ref pins and warns when a previously pinned plugin's ref changes (#514)
- Multi-marketplace shadow detection: warns when the same plugin name appears in multiple registered marketplaces (#514)

### Changed

- gh-aw workflows now use `imports:` for shared APM context instead of the deprecated `dependencies:` field. (#864)
- CI: `merge-gate.yml` orchestrator turns dropped `pull_request` webhook deliveries into clear red checks instead of stuck `Expected -- Waiting for status to be reported`. (#865)
- CI: `Merge Gate / gate` aggregates all PR-time required checks (`Build & Test (Linux)` + 4 stubs) into a single verdict; branch protection requires only this one check, decoupling the ruleset from CI workflow topology (Tide / bors pattern). (#867, #868)
- CI: `merge-gate.yml` simplified to a single `pull_request` trigger with `workflow_dispatch` for manual recovery; the dual-trigger redundancy attempt was poisoning the branch-protection rollup with `CANCELLED` check-runs. (#868)

### Fixed

- `apm install` surfaces the custom port in clone / `ls-remote` error messages for generic git hosts. (#804)

## [0.9.1] - 2026-04-22

### Added

- `apm install` enforces org `apm-policy.yml` at install time (deps deny/allow/require, MCP deny/transport/trust-transitive, `compilation.target.allow`, `extends:` chains, `policy.fetch_failure` knob, `policy.hash` pin); `--no-policy` / `APM_POLICY_DISABLE=1` escape hatch; `--dry-run` previews verdicts; failed package installs roll back `apm.yml`. New `apm policy status` diagnostic (table / `--json`, exit-0 by default, `--check` for CI). `apm audit --ci` auto-discovers org policy. **Migration**: orgs publishing `enforcement: block` may see installs that previously succeeded now fail -- preview with `apm install --dry-run`. Closes #827, #829, #831, #834 (#832)
- `pr-review-panel` gh-aw workflow: runs the `apm-review-panel` skill on PRs labelled `panel-review` and posts a synthesized verdict (#824)

### Changed

- Docs site publishes only on stable APM releases, not on every push to `main`. Closes #641 (#822)
- Dogfood APM: authored skills, agents, and instructions live in `.apm/`; `.github/{skills,agents,instructions}/` are regenerated by `apm install --target copilot` and committed (#823)

### Fixed

- `pr-review-panel` workflow now runs on PRs from forks: switched to `pull_request_target` with label-only triggering and a workflow-dispatch path (#826, #836, #837)
- Lowercase the host axis of the `_fallback_port_warned` dedup key so deps that differ only in hostname casing collapse to one cross-protocol fallback warning, matching the `AuthResolver._cache` convention (RFC 4343). Closes #800 (#815)

## [0.9.0] - 2026-04-21

### Changed (BREAKING)

- Strict-by-default git transport selection: explicit `ssh://`/`https://` URLs no longer silently cross-fall back; shorthand defaults to HTTPS (consults `url.<base>.insteadOf`). Opt back into the legacy chain with `--allow-protocol-fallback` or `APM_ALLOW_PROTOCOL_FALLBACK=1`. Adds `--ssh` / `--https` / `APM_GIT_PROTOCOL` for explicit shorthand selection. Closes #328 (#778)
- MCP entry validation hardened: names must match `^[a-zA-Z0-9@_][a-zA-Z0-9._@/:=-]{0,127}$`, URLs limited to `http`/`https`, headers reject CR/LF, stdio commands reject `..`. Error messages now include a valid positive example. (#807)
- Stdio MCP entries with whitespace in `command` and no `args` are rejected at parse time with a fix-it error pointing at the canonical `command: <binary>, args: [...]` shape. Closes #806 (#809)

### Added

- `apm install --mcp NAME` (and `apm mcp install` alias) for declaratively adding MCP servers to `apm.yml`, with `--transport` / `--url` / `--env` / `--header` / `--mcp-version` / `--registry` flags and stdio passthrough. TTY prompts on replace, `--force` required in CI. Includes `--registry URL` and `MCP_REGISTRY_URL` env for custom (enterprise) MCP registries. Closes #807 (#810)
- HTTP dependency support via `--allow-insecure` + `allow_insecure: true` dual opt-in; `--allow-insecure-host` for transitive HTTP from new hosts; credential-helper suppression on HTTP attempts to prevent token leakage; new `apm deps list --insecure` view with `Origin` column. Threat model in `enterprise/security.md`. Thanks @arika0093! (#700)
- Multi-target support: `apm.yml` `target` accepts a list (`[claude, copilot]`) and CLI `--target` accepts comma-separated values; only specified targets are compiled/installed/packed. Single-string form remains backward compatible. (#628)
- Marketplace UX overhaul: `apm view plugin@marketplace`, `apm outdated` Source column, `apm marketplace validate`, ref-immutability advisory, multi-marketplace shadow detection. (#514)
- New **MCP Servers** guide (`docs/guides/mcp-servers.md`) consolidating stdio / registry / remote shapes, flag reference, validation rules, and the conflict matrix in one page; assorted MCP doc drift fixes (#808)
- Build-time `update_policy` module so package-manager distributions (conda-forge, brew, pixi) can disable `apm update` and show custom guidance. Thanks @joostsijm! (#675)
- APM Review Panel skill (`.github/skills/apm-review-panel/`) plus four specialist personas (devx-ux, supply-chain-security, apm-ceo, oss-growth-hacker) routing through an APM CEO arbiter (#777)

### Fixed

- Preserve custom git ports across protocols: non-default ports on `ssh://` / `https://` dependency URLs (e.g. Bitbucket Datacenter SSH 7999, self-hosted GitLab HTTPS 8443) are captured as `DependencyReference.port` and reused on HTTPS fallback. Closes #661, #731 (#665)
- Token resolution now discriminates by port, fixing credential collisions across multiple self-hosted Git instances on the same host. Thanks @edenfunf! Closes #785 (#788)
- Detect port-like first path segment in SCP shorthand (`git@host:7999/path`) and raise an actionable error suggesting the `ssh://` form. Closes #784 (#787)
- `--allow-protocol-fallback` emits a one-shot `[!]` warning when a dependency's custom port is about to be tried across both SSH and HTTPS, recommending pinning the scheme. Closes #786 (#789)
- `apm install --global` now installs MCP servers to global-capable runtimes (Copilot CLI, Codex CLI) instead of skipping all MCP at user scope; `--trust-transitive-mcp` no longer ignored under `--global`. Lockfile-path behavior at `--global` tracked in #794 (#638)
- `apm install` no longer silently drops skills/agents/commands when a Claude Code plugin also ships `hooks/*.json`: detection cascade now classifies plugin-shaped packages as `MARKETPLACE_PLUGIN` first; emits a `[!]` warning when a hook-only classification disagrees with package contents (#780)
- `apm mcp search` / `list` / `show` now honour `MCP_REGISTRY_URL` (previously hardcoded to the public registry), print a `Registry: <url>` diagnostic when set, and surface the configured URL in network-error messages (#813)
- VS Code adapter defaults to `http` transport when `transport_type` is missing from remote registry data, matching Copilot adapter behavior (#654)
- `apm init` no longer prompts to overwrite three times on Windows CP950 terminals. Closes #602 (#647)
- `apm init` Next Steps panel surfaces install/marketplace/plugin workflows instead of the dead-end `apm run start` reference. Closes #603 (#649)

### Security

- `MCP_REGISTRY_URL` validated at startup (schemeless / unsupported schemes rejected; `http://` rejected by default, opt in via `MCP_REGISTRY_ALLOW_HTTP=1`); APM fails closed when a custom registry is unreachable during install pre-flight, instead of silently approving every MCP dep. Default registry keeps assume-valid for transient errors. (#814)
- `apm install --mcp` defense-in-depth: rejects embedded `..` in dep names with a valid positive example, redacts URL credentials in diagnostic output (`https://user:token@host/` -> `https://host/`), warns on `--registry` / `MCP_REGISTRY_URL` pointing at loopback / link-local / RFC1918 / cloud-metadata hosts (including decimal-encoded loopback). (#810)
- `SimpleRegistryClient` applies a `(connect=10s, read=30s)` timeout on every registry HTTP call, removing the unbounded-hang failure mode. Tunable via `MCP_REGISTRY_CONNECT_TIMEOUT` / `MCP_REGISTRY_READ_TIMEOUT`. (#810)

## [0.8.12] - 2026-04-19

### Added

- `apm install` now automatically discovers and deploys local `.apm/` primitives (skills, instructions, agents, prompts, hooks, commands) to target directories, with local content taking priority over dependencies on collision (#626, #644)
- Deploy primitives from the project root's own `.apm/` directory alongside declared dependencies, so single-package projects no longer need a sub-package stub to install their own content (#715)
- Add `temp-dir` configuration key (`apm config set temp-dir PATH`) to override the system temporary directory, resolving `[WinError 5] Access is denied` in corporate Windows environments (#629)

### Changed

- Refactor `apm install` into a modular engine package (`apm_cli/install/`) with discrete phases and apply Strategy / Template Method / Application Service patterns; public CLI behaviour and the `#762` cleanup chokepoint unchanged (#764)
- `apm marketplace browse/search/add/update` now route through the registry proxy when `PROXY_REGISTRY_URL` is set; `PROXY_REGISTRY_ONLY=1` blocks direct GitHub API calls (#506, #617)
- CI: adopt GitHub Merge Queue with tiered CI (Tier 1 unit + binary on `pull_request` + `merge_group`; Tier 2 integration + release-validation on `merge_group` only) plus an inert `pull_request_target` stub workflow for required-check satisfaction. CODEOWNERS now requires Lead Maintainer review for any change to `.github/workflows/**` (#770, #771)
- Bump `pytest` from 8.4.2 to 9.0.3 (#698)
- Bump `dompurify` from 3.3.2 to 3.4.0 in `/docs` (#730)
- Bump `lodash-es` and `langium` in `/docs` (#761)
- Add `.editorconfig` to standardize charset, line endings, indentation, and trailing whitespace across contributions (#671)
- Add `@sergio-sisternes-epam` as maintainer (#623)
- Close install/uninstall/update CLI integration coverage gaps surfaced by the `#764` review (#767)
- Add 55 unit tests for `commands/deps/_utils.py` and `commands/view.py` to address Test Improver backlog items #4 and #5 (#682)

### Fixed

- Harden `apm install` stale-file cleanup to prevent unsafe lockfile deletions, preserve user-edited files via per-file SHA-256 provenance, and improve cleanup reporting during install and `--dry-run` (#666, #750, #762)
- Local `.apm/` stale-cleanup now uses pre-install content hashes for provenance verification. Previously the lockfile was re-read after regeneration, which always yielded empty hashes, causing the user-edit safety gate to be silently skipped for project-local files (#764)
- Fix `apm install --target claude` not creating `.claude/` when the directory does not already exist (`auto_create=False` targets now get their root directory created when explicitly requested) (#763)
- Fix content hash mismatch on re-install when `.git/` is absent from installed packages by falling back to content-hash verification before re-downloading (#763)
- Make `apm install` idempotent for hook entries: upsert by `_apm_source` ownership marker instead of unconditionally appending, so re-running install no longer duplicates per-event hook commands (#709)
- Rewrite Windows backslash paths in hook commands' `windows` key during integration; previously only Unix-style `./` references were rewritten, leaving `windows` script paths unresolved at runtime (#609)
- Add explicit `encoding="utf-8"` to `.prompt.md` `open()` calls in `script_runner` to prevent `UnicodeDecodeError` on Windows non-UTF-8 locales (CP950/CP936/CP932) (#607)
- Validate the `project_name` argument to `apm init` and reject `/` and `\` to prevent confusing `[WinError 3]` and silent path-traversal behaviour (#724)
- Use `yaml.safe_dump` when generating `apm.yml` for virtual-file and collection packages, so `description` values containing `:` no longer break `apm install` with a YAML parse error (#707)
- `_count_package_files` in `apm deps list` now reads the canonical `.apm/context/` (singular) directory; previously it scanned `.apm/contexts/` and always reported `0 context files` per package (#748)
- `apm pack --format plugin` no longer emits duplicated `skills/skills/` nesting for bare-skill dependencies referenced through virtual paths like `skills/<name>` (#738)
- Provide an ADO-specific authentication error message for `dev.azure.com` remotes so users get actionable guidance instead of a generic GitHub-flavored hint (#742)
- Fix `apm compile --target codex` (and `opencode`, `minimal`) being a silent no-op; `AgentsCompiler.compile()` now routes these through the AGENTS.md compiler instead of returning an empty success result that left stale `AGENTS.md` files (#766)
- Support `codeload.github.com`-style archive URLs in Artifactory archive URL generation, unblocking JFrog Artifactory proxies configured against `codeload.github.com` (#712)
- `_parse_artifactory_base_url()` now reads `PROXY_REGISTRY_URL` first (with `ARTIFACTORY_BASE_URL` fallback + `DeprecationWarning`), and the virtual-subdirectory download path checks `dep_ref.is_artifactory()` before falling back to env-var detection, fixing lockfile reinstall failures when proxy config is only on the lockfile entry (#616)
- Fall back to SSH URLs when validating git remotes for generic / self-hosted hosts so `apm install` no longer fails the pre-install validation step against private SSH-only servers (#584)
- Suppress internal config keys (e.g. `default_client`) from `apm config get` output, removing the get/set asymmetry that confused users and was flagged as a Medium security issue (#571)
- Include dependency instructions stored in `.github/instructions/` (not only `.apm/instructions/`) when running `apm compile --target claude` without `--local-only` (#631, #642)
- Fix `apm marketplace add` silently failing for private repos by using credentials when probing `marketplace.json` (#701)
- Harden marketplace plugin normalization to enforce that manifest-declared `agents`/`skills`/`commands`/`hooks` paths resolve inside the plugin root (#760)
- Pin codex setup to `rust-v0.118.0` for security and reproducibility; update config to `wire_api = "responses"` (#663)
- Propagate headers and environment variables through OpenCode MCP adapter with defensive copies to prevent mutation (#622)
- Fix `apm install` hanging indefinitely when corporate firewalls silently drop SSH packets by setting `GIT_SSH_COMMAND` with `ConnectTimeout=30` (#652, #653)
- Stop `test_auto_detect_through_proxy` from making real `api.github.com` calls by passing a mock `auth_resolver`, fixing flaky macOS CI rate-limit failures (#759)
- Fix the Daily Test Improver workflow creating duplicate monthly activity issues; Task 7 now finds and updates the existing month's issue instead of opening a new one each run (#681)

## [0.8.11] - 2026-04-06

### Added

- Artifactory archive entry download for virtual file packages (#525)
- `apm view <package> [field]` command for viewing package metadata and remote refs (#613)
- `apm view <package> versions` field selector lists remote tags and branches via `git ls-remote` (#613)
- `apm outdated` command compares locked dependencies against remote refs (#613)
- `--parallel-checks` (`-j`) option on `apm outdated` for concurrent remote checks (default: 4) (#613)
- Rich progress feedback during `apm outdated` dependency checking (#613)
- `--global` flag on `apm view` for inspecting user-scope packages (#613)

### Changed

- Rename `apm info` to `apm view` for npm convention alignment; `apm info` kept as hidden alias (#613)
- Scope resolution now happens once via `TargetProfile.for_scope()` and `resolve_targets()` -- integrators no longer need scope-aware parameters (#562)
- Unified integration dispatch table in `dispatch.py` -- both install and uninstall import from one source of truth (#562)
- Hook merge logic deduplicated: three copy-pasted JSON-merge methods replaced with `_integrate_merged_hooks()` + config dict (#562)
- `apm outdated` uses SHA comparison for branch-pinned deps instead of reporting them as `unknown` (#613)

### Fixed

- Reject symlinked primitive files in all discovery and resolution paths to prevent symlink-based traversal attacks (#596)
- `apm install -g` now deploys hooks to the scope-resolved target directory instead of hardcoding `.github/hooks/` (#565, #566)
- Hook sync/cleanup derives prefixes dynamically from `KNOWN_TARGETS` instead of hardcoded paths (#565)
- `auto_create=False` targets no longer get directories unconditionally created during install (#576)
- `apm deps update -g` now correctly passes scope, preventing user-scope updates from silently using project-scope paths (#562)
- Subprocess encoding failures on Windows non-UTF-8 consoles (CP950/CP936) -- all subprocess calls now use explicit UTF-8 encoding (#591)
- PowerShell 5.1 compatibility: replace multi-argument `Join-Path` calls with nested two-argument calls (#593)
- `apm marketplace add` now respects `GITHUB_HOST` environment variable for GitHub Enterprise users (#589)
- `compilation.exclude` patterns now filter primitive discovery, preventing excluded files from leaking into compiled output (#477)
- Runtime detection in script runner now uses anchored patterns to prevent false positives when runtime keywords appear in flag values (#563)
- `apm compile` now warns when instructions are missing `applyTo` across all compilation modes (#449)
- Detect remote default branch instead of hardcoding `main` (#574)
- Warn when two packages deploy a native skill with the same name (#545)

## [0.8.10] - 2026-04-03

### Fixed

- Hook integrator now processes the `windows` property in hook JSON files, copying referenced scripts and rewriting paths during install/compile (#311)
- Standardized `--target` choices, replaced Unicode with ASCII for cp1252 compatibility, and documented missing CLI flags (#519)
- `apm install -g` now correctly deploys to user-scope directories, skips unsupported primitives, and cleans up on uninstall -- including multi-level paths like `~/.config/opencode/` (#542)
- `apm deps update` now correctly re-resolves transitive dependencies instead of reusing stale locked SHAs (#548)

### Added

- `apm install` now deploys `.instructions.md` files to `.claude/rules/*.md` for Claude Code, converting `applyTo:` frontmatter to Claude's `paths:` format (#516)

### Changed

- Artifactory virtual file downloads now use the Archive Entry Download API to fetch individual files without downloading the full archive; falls back to full-archive extraction when the entry API is unavailable (#525)

## [0.8.9] - 2026-03-31

### Fixed

- `apm install NAME@MARKETPLACE` now respects `metadata.pluginRoot` from marketplace manifests, fixing resolution of bare-name plugins in marketplaces like `awesome-copilot` (#512)
- Windows unit test assertion tolerates Rich console line-wrapping on long temp paths (#510)
- Release validation scripts match updated `apm deps list` scope output (#510)

## [0.8.8] - 2026-03-31

### Added

- `apm install -g/--global` for user-scope package installation with per-target support matrix and `apm uninstall -g` lifecycle (#452)
- Marketplace integration: `apm install NAME@MARKETPLACE` syntax, `apm marketplace add/list/browse/update/remove`, `apm search` across registered marketplaces (#503)
- Codex as integration target: skills to `.agents/skills/`, agents to `.codex/agents/*.toml`, hooks to `.codex/hooks.json`, `--target codex` on install/compile/pack (#504)
- Lockfile-driven reproducible installs for registry proxies with `content_hash` verification and `RegistryConfig` -- by @chkp-roniz (#401)

### Changed

- `apm deps update` skips download when resolved SHA matches lockfile SHA, making the common "nothing changed" case near-instant (#500)

### Fixed

- `apm install -g ./local-pkg` rejects local path dependencies at user scope with a clear error (#452)
- Orphan documentation pages (`ci-policy-setup`, `policy-reference`) added to sidebar navigation; stale GitHub Rulesets content updated (#505, #507)

## [0.8.7] - 2026-03-30

### Fixed

- `--target opencode` no longer writes prompts/agents to `.github/`; dispatch loop now only fires primitives declared by the selected target (#488, #494)
- `--target cursor` now correctly deploys skills to `.cursor/skills/` instead of `.github/skills/` -- `SkillIntegrator` respects the explicit target list end-to-end (#482, #494)
- Misleading "transitive dep" error message for direct dependency download failures (#478)
- Sparse checkout using global token instead of per-org token from `GITHUB_APM_PAT_<ORG>` (#478)
- Duplicate error count when a dependency fails during both resolution and install phases (#478)
- Windows Defender false-positive (`Trojan:Win32/Bearfoos.B!ml`) mitigation: embed PE version info in Windows binary and disable UPX compression on Windows builds -- by @sergio-sisternes-epam (#490)
- `apm deps update` was a no-op -- rewrote to delegate to the install engine so lockfile, deployed files, and integration state are all refreshed correctly -- by @webmaxru (#493)

### Changed

- Integration dispatch is now data-driven: `KNOWN_TARGETS` defines each target's primitives and directory layout; adding a target requires zero code changes (#494)
- `partition_managed_files()` uses O(1) component-based path routing instead of linear prefix scan (#494)
- Uninstall sync uses pre-partitioned buckets via `partition_bucket_key()` instead of re-scanning the full managed-files set (#494)

### Security

- Bump `pygments` from 2.19.2 to 2.20.0 (#495)

## [0.8.6] - 2026-03-27

### Added

- `apm install --target` flag to force deployment to a specific target (copilot, claude, cursor, opencode, all) (#456)
- Global `apm install --global` / `-g` and `apm uninstall --global` flags for user-scope package installation, backed by `InstallScope`-based scope resolution in `core/scope.py`; deploys primitives to `~/.copilot/`, `~/.claude/`, `~/.cursor/`, `~/.config/opencode/` and tracks metadata under `~/.apm/` (#452)

### Fixed

- Windows antivirus file-lock errors (`WinError 32`) during `apm install` with `file_ops` retry utility (#440)
- Installer fallback to pip in devcontainers, target registry, and lockfile idempotency fixes (#456)
- Reject path traversal sequences in SSH-style Git URLs — by @thakoreh (#458)
- Exclude bundled OpenSSL libs from Linux binary to prevent ABI conflicts (#466)
- Allow spaces in ADO repository names when parsing URLs (#437)
- Gate `.claude/commands/` deployment behind `integrate_claude` flag (#443)
- Sort instruction discovery order for deterministic Build IDs across platforms (#468)
- Share `AuthResolver` across install to prevent duplicate auth popups (#424)

### Changed

- Consolidated path-segment traversal checks into `validate_path_segments()` in `path_security.py` (#458)

## [0.8.5] - 2026-03-24

### Added

- `apm audit --ci` org-level policy engine -- experimental Phase 1 for enterprise governance over agents in the SDLC; GitHub / GitHub Enterprise only (#365)
- `-v` shorthand for `--verbose`, `show_default` on boolean options, `deps clean --dry-run`/`--yes` flags (#303)
- `--verbose` on `apm install` now shows auth source diagnostics for virtual package validation failures (#414)
- Nightly runtime inference tests decoupled from release pipeline via `ci-runtime.yml` (#407)

### Changed

- CI pipeline optimization: merged test+build jobs, macOS as root nodes, native `setup-uv` caching, removed unnecessary `setup-node` steps (#407)
- Encoding instructions enforce ASCII-only source and CLI output with bracket status symbols (#282)

### Fixed

- Windows path hardening: `portable_relpath()` utility, ~23 `relative_to()` call-site migrations, CI lint guard (#411, #422)
- Centralized YAML I/O with UTF-8 encoding via `yaml_io` helpers, preventing Windows cp1252 mojibake, based on prior work by @alopezsanchez (#433, #388)
- SSL certificate verification in PyInstaller binary via `certifi` runtime hook (#429)
- `apm pack --target claude` cross-target path mapping for skills/agents installed under `.github/` (#426)
- `ARTIFACTORY_ONLY` enforcement for virtual package types (files, collections, subdirectories) (#418)
- Local path install: descriptive failure messages and Windows drive-letter path recognition (#431, #435)
- Windows test fixes in config command and agents compiler (#410)
- Removed stale WIP folder from tracking, strengthened `.gitignore` (#420)

## [0.8.4] - 2026-03-22

### Added

- Centralized `AuthResolver` with per-(host, org) token resolution, cached and thread-safe — replaces 4 scattered auth implementations (#394)
- `CommandLogger` and `InstallLogger` base classes for structured CLI output with validation, resolution, and download phases (#394)
- `--verbose` flag on `uninstall`, `pack`, and `unpack` commands (#394)
- Verbose output: dependency tree resolution, auth source/type per download, lockfile SHA, package type, inline per-package diagnostics (#394)
- Parent chain breadcrumb in transitive dependency error messages — "root-pkg > mid-pkg > failing-dep" (#394)
- `DiagnosticCollector.count_for_package()` for inline per-package verbose hints (#394)
- Auth flow diagram and package source behavior matrix in authentication docs (#394)
- Documented `${input:...}` variable support in `headers` and `env` MCP server fields (#349)

### Changed

- All CLI output now uses ASCII symbols (`[+]`, `[x]`, `[!]`) instead of Unicode characters (#394)
- Migrated `_rich_*` calls to `CommandLogger` across install, compile, uninstall, audit, pack, and bundle modules (#394)
- Verbose ref display uses clean `#tag @sha` format instead of nested parentheses (#394)
- Integration tree lines (`└─`) no longer have `[i]` prefix — clean visual hierarchy (#394)
- Global env vars (`GITHUB_APM_PAT`, `GITHUB_TOKEN`, `GH_TOKEN`) apply to all hosts — HTTPS is the security boundary, not host-gating (#394)
- Credential-fill timeout increased from 5s to 60s (configurable via `APM_GIT_CREDENTIAL_TIMEOUT`, max 180s) — fixes Windows credential picker timeouts (#394)

### Fixed

- Bundle lockfile includes non-target `deployed_files` causing `apm unpack` verification failure when packing with `--target` (#394)
- Verbose lockfile iteration crashed with `'str' object has no attribute 'resolved_commit'` (#394)
- CodeQL incomplete URL substring sanitization in test assertions (#394)

### Security

- Bumped `h3` from 1.15.6 to 1.15.9 in docs (#400)

### Removed

- Unused image files: `copilot-banner.png`, `copilot-cli-screenshot.png` (#391)

## [0.8.3] - 2026-03-20

### Added

- Plugin authoring — `apm pack --format plugin` exports APM packages as standalone plugin directories (`plugin.json`, agents, skills, commands) consumable by Copilot CLI, Claude Code, and Cursor without APM installed (#379)
- `apm init --plugin` scaffolds a hybrid project with both `apm.yml` and `plugin.json`, including a `devDependencies` section (#379)
- `devDependencies` in `apm.yml` — dev deps install normally but are excluded from `apm pack` output; `apm install --dev` writes to the dev section (#379)
- VS Code runtime detection now falls back to `.vscode/` directory presence when the `code` binary is not on PATH — by @sergio-sisternes-epam (#359)

### Security

- Content integrity hashing — SHA-256 `content_hash` per dependency in `apm.lock.yaml`, verified on subsequent installs to detect tampering or force-pushed commits (#315, #379)
- `apm audit --strip` now preserves a leading BOM while stripping suspicious mid-file BOMs, preventing false negatives — by @dadavidtseng (#372)

### Changed

- Install URLs now use short `aka.ms/apm-unix` and `aka.ms/apm-windows` redirects across README, docs, and CLI output (#384)
- README highlights link to relevant docs pages; plugin authoring featured as a key value proposition (#385)

### Fixed

- `DependencyReference` preserved through the download pipeline so lockfile records the original ref, not an empty object — by @sergio-sisternes-epam (#383)
- Refactor command and model modules for readability and maintainability — by @sergio-sisternes-epam (#232)
- CLI docs align `compile --target opencode`, `audit --dry-run`, and planned `audit --drift` with current behavior (#373)

## [0.8.2] - 2026-03-19

### Added

- JFrog Artifactory VCS repository support — explicit FQDN, transparent proxy via `ARTIFACTORY_BASE_URL`, and air-gapped `ARTIFACTORY_ONLY` mode (#354)
- GH-AW compatibility gate in release pipeline — `gh-aw-compat` job tests tokenless install + pack before publishing (#356)
- Release validation now includes `test_ghaw_compat` scenario (#356)

### Fixed

- Credential fill returning garbage token in tokenless CI environments — broke `apm install` for public repos in GitHub Actions (#356)

### Security

- Harden dependency path validation — reject invalid path segments at parse time, enforce install-path containment, safe deletion wrappers across `uninstall`, `prune`, and `install` (#364)

## [0.8.1] - 2026-03-17

### Added

- Audit hardening — `apm unpack` content scanning, SARIF/JSON/Markdown `--format`/`--output` for CI capture, `SecurityGate` policy engine, non-zero exits on critical findings (#330)
- Install output now shows resolved git ref alongside package name (e.g. `✓ owner/repo#main (a1b2c3d4)`) (#340)
- `${input:...}` variable resolution for self-defined MCP server headers and env values — by @sergio-sisternes-epam (#344)

### Changed

- Pinning hint moved from inline tip to `── Diagnostics ──` section with aggregated count (#347)
- Install ref display uses `#` separator instead of `@` for consistency with dependency syntax (#340)
- Shorthand `@alias` syntax removed from dependency strings — use the dict format `alias:` field instead (#340)

### Fixed

- File-level downloads from private repos now use OS credential helpers (macOS Keychain, `gh auth login`, Windows Credential Manager) (#332)
- Lockfile now preserves the host for GitHub Enterprise custom domains so subsequent `apm install` clones from the correct server (#338)
- MCP registry validation no longer fails on transient network errors (#337)

## [0.8.0] - 2026-03-16

### Added

- Native Cursor IDE integration — `apm install` deploys instructions→rules (`.mdc`), agents, skills, hooks (`hooks.json`), and MCP (`mcp.json`) to `.cursor/` (#301)
- Native OpenCode integration — `apm install` deploys agents, commands, skills, and MCP (`opencode.json`) to `.opencode/` — inspired by @timvw (#306)
- Content security scanning with `apm audit` command — `--file`, `--strip`, `--dry-run`; install-time pre-deployment gate blocks critical hidden Unicode characters (#313)
- Detect variation selectors (Glassworm attack vector), invisible math operators, bidi marks, annotation markers, and deprecated formatting in content scanning — by @raye-deng (#321, #320)
- Context-aware ZWJ detection — emoji joiners preserved by `--strip`; `--strip --dry-run` preview mode (#321)
- `TargetProfile` data layer for scalable multi-target architecture (#301)
- `CursorClientAdapter` for MCP server management in `.cursor/mcp.json` (#301)
- `OpenCodeClientAdapter` for MCP server management in `opencode.json` (#306)
- Private packages guide and enhanced authentication documentation (#314)

### Changed

- Updated docs landing page to include Cursor and OpenCode (#310)
- Updated all doc pages to reflect full Cursor native support (#304)
- Added OpenCode to README headline and compile description (#308)

### Fixed

- GitHub API rate-limit 403 responses no longer misdiagnosed as authentication failures — unauthenticated users now see actionable "rate limit exceeded" guidance instead of misleading "private repository" errors

## [0.7.9] - 2026-03-13

### Added

- Local filesystem path dependencies — install packages from relative/absolute paths with `apm install ./my-package` (#270)
- Windows native support (Phase 1 & 2) — cross-platform runtime management, PowerShell helpers, and CI parity — by @sergio-sisternes-epam (#227)
- CLI logging UX agent skill for consistent CLI output conventions (#289)

### Fixed

- Resolve `UnboundLocalError` in `apm prune` crashing all prune operations (#283)
- Restore CWD before `TemporaryDirectory` cleanup on Windows — by @sergio-sisternes-epam (#281)
- Fix Codex runtime download 404 on Windows — asset naming uses `.exe.tar.gz` — by @sergio-sisternes-epam (#287)
- Fix `UnicodeEncodeError` on Windows cp1252 consoles via UTF-8 codepage configuration — by @sergio-sisternes-epam (#287)
- Fix `WinError 2` when resolving `.cmd`/`.ps1` shell wrappers via `shutil.which()` — by @sergio-sisternes-epam (#287)
- Fix `GIT_CONFIG_GLOBAL=NUL` failure on some Windows git versions — by @sergio-sisternes-epam (#287)
- Improve sub-skill overwrite UX with content skip and collision protection (#289)

### Changed

- Lockfile renamed from `apm.lock` to `apm.lock.yaml` for IDE syntax highlighting; existing `apm.lock` files are automatically migrated on the next `apm install` (#280)
- Add Windows as first-class install option across documentation site (#278)
- Clarify that `.github/` deployed files should be committed (#290)

## [0.7.8] - 2026-03-13

### Added

- Diff-aware `apm install` — manifest as source of truth: removed packages, ref/version changes, and MCP config drift in `apm.yml` all self-correct on the next `apm install` without `--update` or `--force`; introduces `drift.py` with pure helper functions (#260)
- `DiagnosticCollector` for structured install diagnostics (#267)
- Detailed file-level logging to `apm unpack` command (#252)
- Astro Starlight documentation site with narrative redesign (#243)

### Fixed

- Resolve WinError 32 during sparse-checkout fallback on Windows — by @JanDeDobbeleer (#235)
- CLI consistency: docs alignment, emoji removal, `show_default` flags (#266)

### Changed

- Minimum Python version bumped to 3.10; Black upgraded to 26.3.1 (#269)
- Refactor `cli.py` and `apm_package.py` into focused modules — by @sergio-sisternes-epam (#224)
- Revamp README as storefront for documentation site (#251, #256, #258)
- Remove duplicated content from CLI reference page (#261)
- Bump devalue 5.6.3 → 5.6.4 in docs (#263)
- Primitives models coverage 78% → 100%; add discovery and parser coverage tests (#240, #254)

## [0.7.7] - 2026-03-10

### Added

- `copilot` as the primary user-facing target name for GitHub Copilot / Cursor / Codex / Gemini output format; `vscode` and `agents` remain as aliases (#228)

### Changed

- Consolidate pack/unpack documentation into cli-reference, rename Key Commands section

## [0.7.6] - 2026-03-10

### Added

- `apm pack` and `apm unpack` commands for portable bundle creation and extraction with target filtering, archive support, and verification (#218)
- Plugin MCP Server installation — extract, convert, and deploy MCP servers defined in plugin packages (#217)

### Fixed

- Plugin agents not deployed due to directory nesting in custom agent paths (#214)
- Skip already-configured self-defined MCP servers on re-install (#191)
- CLI consistency: remove emojis from help strings, fix `apm config` bare invocation, update descriptions (#212)

### Changed

- Extract `MCPIntegrator` from `cli.py` — move MCP lifecycle orchestration (~760 lines) into standalone module with hardened error handling (#215)

## [0.7.5] - 2026-03-09

### Added

- Plugin management system with CLI commands for installing and managing plugins from marketplaces (#83)
- Generic git URL support for GitLab, Bitbucket, and any self-hosted git provider (#150)
- InstructionIntegrator for `apm install` — deploy `.instructions.md` files alongside existing integrators (#162)
- Transitive MCP dependency propagation (#123)
- MCP dependency config overlays, transitive trust flag, and related bug fixes (#166)
- Display build commit SHA in CLI version output (#176)
- Documentation: apm.yml manifest schema reference for integrators (#186)

### Fixed

- Handle multiple brace groups in `applyTo` glob patterns (#155)
- Replace substring matching with path-component matching in directory exclusions (#159)
- Handle commit SHA refs in subdirectory package clones (#178)
- Infer `registry_name` when MCP registry API returns empty values (#181)
- Resolve `set()` shadowing and sparse checkout ref issues (#184)
- CLI consistency — align help text with docs (#188)
- `--update` flag now bypasses lockfile SHA to fetch latest content (#192)
- Clean stale MCP servers on install/update/uninstall and prevent `.claude` folder creation (#201)
- Harden plugin security, validation, tests, and docs (#208)
- Use `CREATE_PR_PAT` for agentic workflows in Microsoft org (#144)

### Changed

- Unified `deployed_files` manifest for safe integration lifecycle (#163)
- Exclude `apm_modules` from compilation scanning and cache `Set[Path]` for performance (#157)
- Performance optimization for deep dependency trees (#173)
- Upgrade GitHub Agentic Workflows to v0.52.1 (#141)
- Fix CLI reference drift from consistency reports (#160, #161)
- Replace CHANGELOG link with roadmap discussion in docs index (#196)
- Update documentation for features from 2026-03-07 (#195)

## [0.7.4] - 2025-03-03

### Added

- Support hooks as an agent primitive with install-time integration and dependency display (hooks execute at agent runtime, not during `apm install`) (#97)
- Deploy agents to `.claude/agents/` during `apm install` (#95)
- Promote sub-skills inside packages to top-level `.github/skills/` entries (#102)

### Fixed

- Fix skill integration bugs, transitive dep cleanup, and simplification (#107)
- Fix transitive dependency handling in compile and orphan detection (#111)
- Fix virtual subdirectory deps marked as orphaned, skipping instruction processing (#100)
- Improve multi-host error guidance when `GITHUB_HOST` is set (#113, #130)
- Support spaces in Azure DevOps project names (#92)
- Fix GitHub Actions workflow permissions, integration test skip-propagation, and test corrections (#87, #106, #109)

### Changed

- Migrated to Microsoft OSS organization (#85, #105)
- Added CODEOWNERS, simplified PR/issue templates, triage labels, and updated CONTRIBUTING.md (#115, #118)
- Added missing `version` field in the apm.yml README example (#108)
- Slim PR pipelines to Linux-only, auto-approve integration tests, added agentic workflows for maintenance (#98, #103, #104, #119)

## [0.7.3] - 2025-02-15

### Added

- **SUPPORT.md**: Added Microsoft repo-template support file directing users to GitHub Issues and Discussions for community support

### Changed

- **README Rewording**: Clarified APM as "an open-source, community-driven dependency manager" to set correct expectations under Microsoft GitHub org
- **Microsoft Open Source Compliance**: Updated LICENSE, SECURITY.md, CODE_OF_CONDUCT.md, CONTRIBUTING.md, and added Trademark Notice to README
- **Source Integrity**: Fixed source integrity for all integrators and restructured README

### Fixed

- **Install Script**: Use `grep -o` for single-line JSON extraction in install.sh
- **CI**: Fixed integration test script to handle existing venv from CI workflow

### Security

- Bumped `azure-core` 1.35.1 → 1.38.0, `aiohttp` 3.12.15 → 3.13.3, `pip` 25.2 → 26.0, `urllib3` 2.5.0 → 2.6.3

## [0.7.2] - 2025-01-23

### Added

- **Transitive Dependencies**: Full dependency resolution with `apm.lock` lockfile generation

### Fixed

- **Install Script and `apm update`**: Repaired corrupted header in install.sh. Use awk instead of sed for shell subprocess compatibility. Directed shell output to terminal for password input during update process.

## [0.7.1] - 2025-01-22

### Fixed

- **Collection Extension Handling**: Prevent double `.collection.yml` extension when user specifies full path
- **SKILL.md Parsing**: Parse SKILL.md directly without requiring apm.yml generation
- **Git Host Errors**: Actionable error messages for unsupported Git hosts

## [0.7.0] - 2024-12-19

### Changed

- **Native Skills Support**: Skills now install to `.github/skills/` as the primary target (per [agentskills.io](https://agentskills.io/) standard)
- **Skills ≠ Agents**: Removed skill → agent transformation; skills and agents are now separate primitives
- **Explicit Package Types**: Added `type` field to apm.yml (`instructions`, `skill`, `hybrid`, `prompts`) for routing control
- **Skill Name Validation**: Validates and normalizes skill names per agentskills.io spec (lowercase, hyphens, 1-64 chars)
- **Claude Compatibility**: Skills also copy to `.claude/skills/` when `.claude/` folder exists

### Added

- Auto-creates `.github/` directory on install if neither `.github/` nor `.claude/` exists

## [0.6.3] - 2025-12-09

### Fixed

- **Selective Package Install**: `apm install <package>` now only installs the specified package instead of all packages from apm.yml. Previously, installing a single package would also install unrelated packages. `apm install` (no args) continues to install all packages from the manifest.

## [0.6.2] - 2025-12-09

### Fixed

- **Claude Skills Integration**: Virtual subdirectory packages (like `ComposioHQ/awesome-claude-skills/mcp-builder`) now correctly trigger skill generation. Previously all virtual packages were skipped, but only virtual files and collections should be skipped—subdirectory packages are complete skill packages.

## [0.6.1] - 2025-12-08

### Added

- **SKILL.md as first-class primitive**: meta-description of what an APM Package does for agents to read
- **Claude Skills Installation**: Install Claude Skills directly as APM Packages
- **Bidirectional Format Support**:
  - APM packages → SKILL.md (for Claude target)
  - Claude Skills → .agent.md (for VSCode target)
- **Skills Documentation**: New `docs/skills.md` guide

## [0.6.0] - 2025-12-08

### Added

- **Claude Integration**: First-class support for Claude Code and Claude Desktop
  - `CLAUDE.md` generation alongside `AGENTS.md`
  - `.claude/commands/` auto-integration from installed packages
  - `SKILL.md` generation for Claude Skills format
  - Commands get `-apm` suffix (same pattern as VSCode prompts)

- **Target Auto-Detection**: Smart compilation based on project structure
  - `.github/` only → generates `AGENTS.md` + VSCode integration
  - `.claude/` only → generates `CLAUDE.md` + Claude integration
  - Both folders → generates all formats
  - Neither folder → generates `AGENTS.md` only (universal format)

- **`target` field in apm.yml**: Persistent target configuration
  ```yaml
  target: vscode  # or claude, or all
  ```
  Applies to both `apm compile` and `apm install`

- **`--target` flag**: Override auto-detection
  ```bash
  apm compile --target claude
  apm compile --target vscode
  apm compile --target all
  ```

### Fixed

- Virtual package uninstall sync: `apm uninstall` now correctly removes only the specific virtual package's integrated files (uses `get_unique_key()` for proper path matching)

### Changed

- `apm compile` default: Changed from `--target all` to auto-detect
- README refactored with npm-style zero-friction onboarding
- Documentation reorganized with Claude integration guide

## [0.5.9] - 2025-12-04

### Fixed

- **ADO Package Commands**: `compile`, `prune`, and `deps list` now work correctly with Azure DevOps packages

## [0.5.8] - 2025-12-02

### Fixed

- **ADO Path Structure**: Azure DevOps packages now use correct 3-level paths (`org/project/repo`) throughout install, discovery, update, prune, and uninstall commands
- **Virtual Packages**: ADO collections and individual files install to correct 3-level paths
- **Prune Command**: Fixed undefined variable bug in directory cleanup

## [0.5.7] - 2025-12-01

### Added

- **Azure DevOps Support**: Install packages from Azure DevOps Services and Server
  - New `ADO_APM_PAT` environment variable for ADO authentication (separate from GitHub tokens)
  - Supports `dev.azure.com/org/project/_git/repo` URL format
  - Works alongside GitHub and GitHub Enterprise in mixed-source projects
- **Debug Mode**: Set `APM_DEBUG=1` to see detailed authentication and URL resolution output

### Fixed

- **GitHub Enterprise Private Repos**: Fixed authentication for `git ls-remote` validation on non-github.com hosts
- **Token Selection**: Correct token now used per-platform (GitHub vs ADO) in mixed-source installations

## [0.5.6] - 2025-12-01

### Fixed

- Enterprise GitHub host support: fallback clone now respects `GITHUB_HOST` env var instead of hardcoding github.com
- Version validation crash when YAML parses version as numeric type (e.g., `1.0` vs `"1.0"`)

### Changed

- CI/CD: Updated runner from macos-13 and macos-14 to macos-15 for both x86_64 and ARM64 builds

## [0.5.5] - 2025-11-17

### Added
- **Context Link Resolution**: Automatic markdown link resolution for `.context.md` files across installation and compilation
  - Links in prompts/agents automatically resolve to actual source locations (`apm_modules/` or `.apm/context/`)
  - Works everywhere: IDE, GitHub, all coding agents supporting AGENTS.md
  - No file copying needed—links point directly to source files

## [0.5.4] - 2025-11-17

### Added
- **Agent Integration**: Automatic sync of `.agent.md` files to `.github/agents/` with `-apm` suffix (same pattern as prompt integration)

### Fixed
- `sync_integration` URL normalization bug that caused ALL integrated files to be removed during uninstall instead of only the uninstalled package's files
  - Root cause: Metadata stored full URLs (`https://github.com/owner/repo`) while dependency list used short form (`owner/repo`)
  - Impact: Uninstalling one package would incorrectly remove prompts/agents from ALL other packages
  - Fix: Normalize both URL formats to `owner/repo` before comparison
  - Added comprehensive test coverage for multi-package scenarios
- Uninstall command now correctly removes only `apm_modules/owner/repo/` directory (not `apm_modules/owner/`)

## [0.5.3] - 2025-11-16

### Changed
- **Prompt Naming Pattern**: Migrated from `@` prefix to `-apm` suffix for integrated prompts
- **GitIgnore Pattern**: Updated from `.github/prompts/@*.prompt.md` to `.github/prompts/*-apm.prompt.md`

### Migration Notes
- **Existing Users**: Old `@`-prefixed files will not be automatically removed
- **Action Required**: Manually delete old `@*.prompt.md` files from `.github/prompts/` after upgrading

## [0.5.2] - 2025-11-14

### Added
- **Prompt Integration with GitHub** - Automatically sync downloaded prompts to `.github/prompts/` for GitHub Copilot

### Changed
- Improved installer UX and console output

## [0.5.1] - 2025-11-09

### Added
- Package FQDN support - install from any Git host using fully qualified domain names (thanks @richgo for PR #25)

### Fixed
- **Security**: CWE-20 URL validation vulnerability - proper hostname validation using `urllib.parse` prevents malicious URL bypass attacks
- Package validation HTTPS URL construction for git ls-remote checks
- Virtual package orphan detection in `apm deps list` command

### Changed
- GitHub Enterprise support via `GITHUB_HOST` environment variable (thanks @richgo for PR #25)
- Build pipeline updates for macOS compatibility

## [0.5.0] - 2025-10-30

### Added - Virtual Packages
- **Virtual Package Support**: Install individual files directly from any repository without requiring full APM package structure
  - Individual file packages: `apm install owner/repo/path/to/file.prompt.md`
- **Collection Support**: Install curated collections of primitives from [Awesome Copilot](https://github.com/github/awesome-copilot): `apm install github/awesome-copilot/collections/collection-name`
  - Collection manifest parser for `.collection.yml` format
  - Batch download of collection items into organized `.apm/` structure
  - Integration with github/awesome-copilot collections

### Added - Runnable Prompts
- **Auto-Discovery of Prompts**: Run installed prompts without manual script configuration
  - `apm run <prompt-name>` automatically discovers and executes prompts without having to wire a script in `apm.yml`
  - Search priority: local root → .apm/prompts → .github/prompts → dependencies
  - Qualified path support: `apm run owner/repo/prompt-name` for disambiguation
  - Collision detection with helpful error messages when multiple prompts found
  - Explicit scripts in apm.yml always take precedence over auto-discovery
- **Automatic Runtime Detection**: Detects installed runtime (copilot > codex) and generates proper commands
- **Zero-Configuration Execution**: Install and run prompts immediately without apm.yml scripts section

### Changed
- Enhanced dependency resolution to support virtual package unique keys
- Improved GitHub downloader with virtual file and collection package support
- Extended `DependencyReference.parse()` to detect and validate virtual packages (3+ path segments)
- Script runner now falls back to prompt discovery when script not found in apm.yml

### Developer Experience
- Streamlined workflow: `apm install <file>` → `apm run <name>` works immediately
- No manual script configuration needed for simple use cases
- Power users retain full control via explicit scripts in apm.yml
- Better error messages for ambiguous prompt names with disambiguation guidance

## [0.4.3] - 2025-10-29

### Added
- Auto-bootstrap `apm.yml` when running `apm install <package>` without existing config
- GitHub Enterprise Server and Data Residency Cloud support via `GITHUB_HOST` environment variable
- ARM64 Linux support

### Changed
- Refactored `apm init` to initialize projects minimally without templated prompts and instructions
- Improved next steps formatting in project initialization output

### Fixed
- GitHub token fallback handling for Codex runtime setup
- Environment variable passing to subprocess in smoke tests and runtime setup

## [0.4.2] - 2025-09-25

- Copilot CLI Support

## [0.4.1] - 2025-09-18

### Fixed
- Fix prompt file resolution for dependencies in org/repo directory structure
- APM dependency prompt files now correctly resolve from `apm_modules/org/repo/` paths
- `apm run` commands can now find and execute prompt files from installed dependencies
- Updated unit tests to match org/repo directory structure for dependency resolution

## [0.4.0] - 2025-09-18

- Context Packaging
- Context Dependencies
- Context Compilation
- GitHub MCP Registry integration
- Codex CLI Support
