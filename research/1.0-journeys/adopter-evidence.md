# APM adopter evidence dossier (microsoft/apm), read-only research

Collected 2026-12-17 via gh CLI (issues, discussions GraphQL, cncf/toc). All claims carry a URL.
Quotes are verbatim, <= 25 words, ASCII only. "(inferred)" marks my inference.
Only public GitHub logins and company names that the author or ADOPTERS.md states publicly are recorded.

Method caveats (read first):
- `gh search issues` is lexical and noisy (substring hits in bodies). Distinct-reporter counts in Section B are built
  from threads I opened and read (named below), not from raw search hit counts. Treat counts as LOWER BOUNDS.
- Reactions are tiny across the repo. The maintainer called #1882 "the strongest open outside ask (3 thumbs-up)"
  (https://github.com/microsoft/apm/issues/1882#issuecomment-7700011686). Distinct reporters and thread depth are the usable signal.
- I read 1000 most recent issues' metadata for reactions; top external issue had 2 reactions (#5995). No issue has double-digit reactions.
- Epics #6272 #5955 #6609 #6314 have ZERO external commenters (only danielmeppiel/bot).

---------------------------------------------------------------------------------------------------
## Section A: per-adopter table

### A0. Publicly listed adopters (ADOPTERS.md on main, 11 rows)
Source: https://github.com/microsoft/apm/blob/main/ADOPTERS.md (history: `git log -- ADOPTERS.md`; PRs #3578, #3607, #3647, #3729, #3755, #3757, #3892, #3934, #3935, #3936, #3943, #6138).
ENCAMINA (Azure DevOps + GitHub; skills/instructions/agents/MCP governance), EPAM (contributor), GitHub (gh-aw uses APM
packages: https://github.github.com/gh-aw/reference/dependencies/), Grupo Universal (skills, prompts, MCP configs across internal agent DevOps),
iFood, Lloyds Banking Group (skills distribution dev tool), oh-my-agent (publishes a harness as an APM package), PRODYNA SE,
Sopra Steria ("Uses APM."), Supermodular (contributed `apm auth`), WTW ("Uses APM.").
Only iFood self-reported through the issue form (#6009). Netcracker is NOT in ADOPTERS.md but self-identifies in threads (see below).

### A1. Named external adopters/reporters

| login | org (as stated) | threads | commands | features combined | pain points |
|---|---|---|---|---|---|
| azevedo-luis | iFood (stated: https://github.com/microsoft/apm/issues/6009 "Production", "End-User Organization") | #6009 adopter; #3115 comment https://github.com/microsoft/apm/issues/3115#issuecomment-7815042087 ; #6638 ; #5999 ; #5992 ; #6000 ; #5991 ; #6305 ; #3993 ; #3735 ; #6039 ; #6802 ; discussions 3631, 6034 | `apm audit --ci` (JSON), `apm install -t <harness>`, `apm compile -t`, `apm install` (tiered pkgs, executables trust) | org policy (company -> BU -> team chain), `apm-policy.yml` `dependencies.require`, `apm audit --ci` as CI gate, tiered/transitive packages, no `targets:` (per-dev `--target`), committed AGENTS.md, non-default git host (GitLab-style) | "Our org uses APM without harness lock-in."; audit JSON collapses warn into pass (#6305); install vs audit disagree on transitive `require` (#5991); policy replaces rather than composes (#5992); no per-rule attribution (#6000); no JSON schema (#5999); trust prompt hidden by TUI (#6802); dedup drops skill subsets (#3735). Says in https://github.com/microsoft/apm/discussions/3631#discussioncomment-20428108 : "this is a discovery phase for us" and offers to test every minor pre-release. |
| vlsi | Netcracker (stated: "Netcracker/qubership-integration-platform hit this twice" https://github.com/microsoft/apm/issues/3270) | #3270, #2524, #2374, #1882, #1807, #1781, #1485, #1343, #1342, #1341, #1156, #879 (all authored); comments in #3939 | `apm install -g <pkg> --target claude`, `apm install --frozen`, `apm compile`, `apm pack` (marketplace), `apm install && apm compile && git diff --exit-code` in CI | lockfile/frozen across Windows+Linux+macOS, explicit targets (CI fail on missing), package authoring (shared packages repo Netcracker/qubership-ai-packages), user scope `-g`, OCI/Artifactory/Nexus/Harbor mirror indirection, Claude rules vs CLAUDE.md/AGENTS.md placement | `text=auto` CRLF hash mismatch on Windows breaks `--frozen` (#3270); silent autodetect of targets (#1882); `-g` installs instructions no harness loads (#1485); `apm pack` silently drops metadata, exit 0 (#2524); wants gitignored deployed files (#1342, rejected: https://github.com/microsoft/apm/issues/1342#issuecomment-5671569706). Quote #1882: "In CI this is the wrong default." |
| pfteter | not stated | #5995 https://github.com/microsoft/apm/issues/5995 ; comment "ping - gitlab" in #1925 https://github.com/microsoft/apm/issues/1925#issuecomment-5490094941 | `apm search <word>@<marketplace>`, `apm marketplace add`, `PROXY_REGISTRY_URL`, `PROXY_REGISTRY_ONLY=1` | internal Artifactory APM registry + Artifactory remote fronting github.com, URL marketplace served by internal service, dev container, registry-only mode, GitLab remote | registry-only mode refuses every URL marketplace, so org must choose proxy-all or marketplace; quote: "we ship agent skills to developers in a dev container." Maintainer: "working as documented", relabelled feature (https://github.com/microsoft/apm/issues/5995#issuecomment-7622259273). Open, needs-design. |
| pearlatvg | not stated (org "adopted proxy-only mode") | #3448, #3756, #5982, #5984, #5988 | `apm install myorg/pkg#^1.34.0`, `apm lock`, `apm view <pkg> versions`, `PROXY_REGISTRY_ONLY=1` | Artifactory proxy, registry-only, exact pins + lockfile replay, semver ranges, org-policy auto-fetch, Windows + Git Credential Manager | version enumeration bypassed proxy (https://github.com/microsoft/apm/issues/3448); ranges unresolvable in registry-only (https://github.com/microsoft/apm/issues/3756); policy fetch opens GCM sign-in for non-GitHub users (https://github.com/microsoft/apm/issues/5988): "adopted proxy-only mode specifically so that people without GitHub licences could use APM" |
| shajz | not stated ("our organization") | #5343 https://github.com/microsoft/apm/issues/5343 ; #2392 ; #2452 ; #5336 ; comment https://github.com/microsoft/apm/issues/1342#issuecomment-5109757949 | `apm install` (no compile), `apm compile` (1 repo), `apm audit --ci` | `targets: [claude, copilot]`, committed `apm.lock.yaml` in 69 repos, committed deployed files, audit --ci drift check | Quote #5343: "In our organization, 69 repositories commit an `apm.lock.yaml`". 0.38 routed 115 of 435 rules to AGENTS.md and `apm install` deleted `.claude/rules/` files. Audit cannot fail on committed-deployment repos (#2392). #1342: "We run apm across ~40 repos". |
| jankrloz | not stated ("enterprise adoption") | #5955 https://github.com/microsoft/apm/issues/5955 (the epic's origin) | `apm install -g`, `apm install`, `apm config set target`, `apm update` | multi-harness dev machines (Claude, Grok, Antigravity, `~/.agents/skills`), user + project scope, MCP + LSP servers, git `post-checkout` hook sync, Linux CI | Quote: "48+ guild skills, 26 core skills, prompts, agents, hooks, MCP & LSP servers across multi-harness developer machines". "Error: No harness detected" on fresh worktree. |
| rcollette | not stated ("internal marketplace") | #1342 comment https://github.com/microsoft/apm/issues/1342#issuecomment-5078868788 ; #1483 ; #1058 ; #1027 ; #757 ; discussion 1332 | `apm install`, `apm update`, `apm pack` | internal marketplace, check-in installed packages for local override, internal mono-repo marketplace release | Quote: "we checkin installed APM packages with our repo." Wants delete of skill folders for removed packages (#1483). |
| yogeek | not stated | #5964, #6321, #6271, #6611 | `apm install`, `apm update`, `apm audit --ci` | org policy `dependencies.require` + MCP servers + marketplace deps | MCP gate runs policy preflight with empty apm deps, blocks installs (https://github.com/microsoft/apm/issues/5964); false violations on `update` and `audit --ci` for marketplace deps (#6321, #6611) |
| MartinWitt | not stated | discussions 3159, 3160 | `apm install`, `apm audit --ci --policy` | GHES across many orgs, central policy URL, host-restricted allow/deny | Quote: "We run APM against GitHub Enterprise Server across many orgs." https://github.com/microsoft/apm/discussions/3159 ; resulting features: `--policy` on install (disc. 3159 reply), host-qualified patterns v0.36.0 (https://github.com/microsoft/apm/discussions/3160#discussioncomment-19751999) |
| mattridley | not stated | discussion 5979 https://github.com/microsoft/apm/discussions/5979 | `apm install --trust-transitive-mcp`, Renovate | Renovate + internal shared packages + MCP trust fingerprints + `apm-policy.yml` | Quote: "We use Renovate to update shared APM packages across multiple repositories." Wants publisher-level MCP trust grant; maintainer: no agreed identity check today. |
| lkshrk | not stated | #2606, #5883, #2824, #2821, #2961, #3422 | `apm install -g --only mcp`, `--target` | global MCP fleet scoping across claude+codex, hooks user scope, audit --ci | per-dependency MCP `targets` missing (sequential per-target runs delete each other's servers); user-scope Claude writes resolved secrets to `~/.claude.json` (https://github.com/microsoft/apm/issues/5883) |
| gocarlos | not stated | #3110 https://github.com/microsoft/apm/issues/3110 (20 comments, p1) | `apm install` with `PROXY_REGISTRY_URL` | Artifactory generic remote for github.com | proxy path rejects repos with in-repo symlinks, reported as misleading 404 |
| jakeatoms | not stated | #2538 | `apm install --frozen` | Artifactory remote + `PROXY_REGISTRY_ONLY` + lockfile | frozen replay by commit SHA 404s (only branch/tag archive URLs tried) |
| Ryan-Platt | not stated | #2504 https://github.com/microsoft/apm/issues/2504 | n/a | machine-level, root-owned registry-only enforcement | closed "not planned": https://github.com/microsoft/apm/issues/2504#issuecomment-6823734326 |
| chkp-roniz | not stated | #615, #1231, #1498, #710 | `apm install`, `apm update` | Artifactory + GitLab subgroups + air-gapped env vars | proxy bypassed by validation probes; `apm update` ignores air-gapped vars (https://github.com/microsoft/apm/issues/1231) |
| jdoylei | not stated | #5950 | `apm marketplace add <url> --path` | JFrog Artifactory Agent Plugins hosted marketplace.json | cannot name catalog file |
| yogurtearl | not stated | #3006, #2885, #2884, #2775, #1680, #1701, #1535-1540 | `apm marketplace add`, `apm search`, `apm install -g`, `APM_HOME` | enterprise-wide marketplace directories, Artifactory CLI bootstrap mirror, mixed-host installs, global exact reconcile | Quote (#3006): "Large organizations can have many teams that publish independent APM marketplaces." |
| rrazvd | not stated | #2753, #2566, #3188, #2690, #2297, comment on #1925 | `apm audit --ci`, `apm install` | self-managed GitLab, subgroup-scoped org policy, project-level CLI version pinning, git pull + deployed-file orphans | discovery anchored at top-level group only (#2753); orphaned deployed files after `git pull` (#3188) |
| Leon4ever2802 | not stated | #5547 | `apm install` | self-managed GitLab where git host != API host, policy source | wants configurable policy source replacing git-remote discovery (accepted/closed) |
| lourenco00 | not stated | #1925 | `apm install --policy`, `apm audit --ci --policy` | GitLab/ADO/plain git remotes, policy at install time | "zero enforcement at install time" gap on non-GitHub remotes (closed; `--policy` shipped on install per disc. 3159 reply) |
| sopelt, timjansenortec | not stated | #3758 (ADO policy discovery 302), #1813 (ADO forbids `.github` repo) | `apm policy status`, `apm install` | Azure DevOps + org policy | credential fallback not used by policy discovery; `.github` name not allowed in ADO |
| benfreudenau | not stated | #3509 | `apm audit --ci`, `apm install` | multi-host enterprise allow/deny incl. one github.com org | Quote: "We need a central APM policy that allows packages from our approved enterprise hosts" (closed, shipped v0.36.0) |
| Mirmansoorahmed | not stated | #5542 | policy | org policy `mcp.require_pinned_version` | MCP servers can float to newest release without review (closed/accepted) |
| sproott | not stated | #2167, #2067 | `apm install`, `apm audit --ci` | monorepo of several APM packages, git-tracked deployed mirrors | audit passes while nested package mirrors are stale; `--recursive` asked (deferred) |
| sekosen | not stated | #2969 | `apm compile` | huge monorepo | Quote: "internal monorepo with roughly 159,000 directories and 294,000 files" |
| jiteshjadav-rogers | not stated | #3071; discussion 3631 comment https://github.com/microsoft/apm/discussions/3631#discussioncomment-19860457 | `apm install` | transitive git+path packages in one monorepo | regression 0.29.1+; says "We're evaluating APM for broader adoption" |
| olejsc | not stated | discussion 1546 https://github.com/microsoft/apm/discussions/1546 ; 1565 | `apm install` | huge multi-language monorepo, personal/local skills | Quote: "huge monorepository" ... "50+ unique, projects"; maintainer: APM only deploys where harnesses expect files |
| barra-jmreifenberg, Code-by-AB, srid, BarakDeveloper, Guria | not stated | discussions 3025, 1565, 595, 2090, 3505 | n/a | personal/local overlay on a team repo | see Section B row 10 |
| sheilagithub | not stated | #2971, #3386, #2076 | `apm install`, `apm update`, `--frozen` | Windows 11 Enterprise, git worktrees, lockfile portability | CRLF hashes, WinError 5/32 on update in new worktree, only apm.cmd on PATH |
| milkshakeuk | not stated | #3457, #5329, #4995, #3207 | `apm install --frozen` | Windows + symlink packages; Dependabot/Renovate lockfile | hash differs on Windows for symlinked packages (https://github.com/microsoft/apm/issues/3457) |
| MPV | not stated | #639, #3207 | Renovate | automated dependency PRs, deployed files as generated | wants Renovate support for apm.yml |
| algu1984 | not stated | #5838, #5844 | `apm install -g --target opencode` (14 local plugin dirs) | OpenCode user scope, Linux CI runners | ~17x slower than copy; XDG_CONFIG_HOME ignored |
| dmschlot | not stated | #6595 | global MCP install/uninstall | WSL2 + Windows + Codex with ~970 projects | Quote: "Installing one MCP server took 12 minutes on WSL2 with about 970 projects" |
| qjustfeelitp | not stated | #5901 | `apm install`, `apm audit --ci` | `targets: [claude, codex]` | "183 files in each folder" duplicate skills |
| kkadete, siegenthalerroger, cteyton, Antonin-Rouxel-LaPoste-BGPN, vicente-pastor-epam, sergio-sisternes-epam | stated only where noted (EPAM per ADOPTERS.md) | #2432, #2729, #1008, #641 ; #3076, #3077, #3067 ; #3428 ; #722, #6775 ; #2625, #676 ; #2903, #668, #667, #151 | `apm pack --marketplace`, `apm marketplace add/browse`, `apm search` | package producers/marketplace authors, GHES marketplace | marketplace generation, codex plugin manifest, displayName, JSON output |

---------------------------------------------------------------------------------------------------
## Section B: feature-combination evidence (distinct external reporters, LOWER BOUNDS from threads I read)

1. Org policy (`apm-policy.yml`) + CI gate (`apm audit --ci`): 10 reporters.
   azevedo-luis (https://github.com/microsoft/apm/issues/6638 , #5991, #5992, #6305, #6000, #5999), shajz (https://github.com/microsoft/apm/issues/2392),
   vlsi (https://github.com/microsoft/apm/issues/1882), sproott (https://github.com/microsoft/apm/issues/2167), yogeek (https://github.com/microsoft/apm/issues/6611),
   hcoona (https://github.com/microsoft/apm/issues/5888), lkshrk (https://github.com/microsoft/apm/issues/2961), MartinWitt (https://github.com/microsoft/apm/discussions/3159),
   lourenco00 (https://github.com/microsoft/apm/issues/1925), rrazvd (https://github.com/microsoft/apm/issues/3188).
   Strongest single-org depth: iFood (7+ threads, CI-consumer framing in https://github.com/microsoft/apm/discussions/3631#discussioncomment-20395437).

2. Org policy on NON-GitHub hosts (GitLab / ADO / GHES / non-default host): 9 reporters.
   MartinWitt (GHES, disc. 3159/3160), lourenco00 (#1925), rrazvd (#2753, #2566), Leon4ever2802 (#5547), sopelt (#3758), timjansenortec (#1813),
   benfreudenau (#3509), azevedo-luis (#3993 https://github.com/microsoft/apm/issues/3993), pfteter ("ping - gitlab" https://github.com/microsoft/apm/issues/1925#issuecomment-5490094941).

3. Private registry / Artifactory / proxy / registry-only: 11 reporters.
   pfteter (#5995), pearlatvg (#3448, #3756, #5982, #5984), gocarlos (#3110), jakeatoms (#2538), Ryan-Platt (#2504), chkp-roniz (#615, #1231, #1498),
   jdoylei (#5950), yogurtearl (#1680), vlsi (#879 https://github.com/microsoft/apm/issues/879), ss7548 (#5779), Roemer (#2877/registry transitive deps).
   Registry-only + org policy together: pearlatvg (https://github.com/microsoft/apm/issues/5988), ss7548 (https://github.com/microsoft/apm/issues/5779), Ryan-Platt (#2504) = 3.
   Registry-only + lockfile/frozen: jakeatoms (#2538), pearlatvg (#3756 "exact pins plus lockfile replay"), gocarlos (#3110) = 3.
   Registry-only + URL marketplace + dev container: pfteter only (1) (#5995).

4. Multiple agent harnesses at once (targets / --target / autodetect): 10+ reporters.
   shajz (`targets: [claude, copilot]`, 69 repos, #5343), azevedo-luis (no `targets:`, per-dev `--target`, #3115 comment), jankrloz (#5955), qjustfeelitp (claude+codex, #5901),
   vlsi (#1882, #1807), algu1984 (opencode -g, #5838), chillmanAU (#3047 wants pi/cline/aider/openhands), abhishekbiyala (#2908 Pi), Mateusz54 (#3129, #3130 cursor/claude hooks),
   Shizoqua (#5881 gemini/antigravity, #6292 vscode, #6031 cursor), AS-prog (#5551 antigravity), Alpha200 (#3112 opencode MCP).
   Maintainer response: epic #6609 ("Teams with mixed harnesses: the lockfile is the team's, your harness is yours").

5. Explicit `targets:` governance in CI (fail when undeclared): 3 reporters: vlsi (#1882), azevedo-luis (3115 comment), venkatayedidavs (https://github.com/microsoft/apm/issues/1882#issuecomment-5858112718 "No harness detected" on README sample); plus jankrloz (#5955 fresh-worktree failure) = 4.
   Maintainer decision: opt-in `manifest.require_explicit_targets` audit check, shipped in 0.42 (https://github.com/microsoft/apm/discussions/3631#discussioncomment-20445518).

6. Committed lockfile + committed deployed files + audit drift: 6 reporters.
   shajz (#5343, #2392, #2452), rcollette (https://github.com/microsoft/apm/issues/1342#issuecomment-5078868788), vlsi (#1342 wanted opposite), sproott (#2167), rrazvd (#3188), MPV (#3207 generated-file marking).
   Maintainer stance: committed deployments are intentional "for cloud agents and teammates who do not run APM locally" (https://github.com/microsoft/apm/issues/1342#issuecomment-5671569706 , paraphrased from 4458137957).

7. Lockfile `--frozen` replay across OS (Windows vs Linux/macOS): 8 reporters.
   vlsi (#3270), sheilagithub (#2971), milkshakeuk (#3457), mia106dev (#3368), McNultyyy (#2619, #2624), hugoguitton-lucca (#1952), aleguilloux (#1889), JamBalaya56562 (#2187).

8. MCP + org policy: 4 reporters. yogeek (#5964 https://github.com/microsoft/apm/issues/5964), Mirmansoorahmed (#5542), mattridley (disc. 5979), lkshrk (#2606 labelled pillar/govern).
   MCP + `-g` user scope: 6 reporters: lkshrk (#5883, #2606), dmschlot (#6595), sergio-sisternes-epam (#793), conmilo (#6654), rchristensen (#5036 plugin/-g), algu1984 (#5838, skills not MCP).
   MCP + multiple targets: 6 reporters: Shizoqua (#5881, #6292, #6634), DimashOne (#3711), Alpha200 (#3112), lkshrk (#2606), danbuchal-mom (#5730 pack drops MCP keys), martinschewczuk-poi (#3252 plaintext secrets in `.mcp.json`).
   MCP + Renovate/automation: mattridley only (1).

9. Monorepo / subdirectory: 7 reporters.
   jiteshjadav-rogers (#3071), sekosen (#2969), sproott (#2167), olejsc (disc. 1546), rcollette (disc. 1332), huynhducduy (#5990 subdirectory discovery), kkadete (#2432 plugins in subdirs).
   Note: asks split into (a) many packages in one repo (producers) and (b) scoping consumption to a subfolder of a monorepo; (b) answered "APM can't make the editor ignore repository-wide configuration" (https://github.com/microsoft/apm/discussions/1546#discussioncomment-20391132).

10. Personal / local overlay on a team repo: 7 reporters.
    Code-by-AB (https://github.com/microsoft/apm/discussions/1565), olejsc (1565 "Also wondering about this."), barra-jmreifenberg (https://github.com/microsoft/apm/discussions/3025),
    srid (disc. 595), BarakDeveloper (disc. 2090), Guria (disc. 3505), rcollette (#1342 local overrides). Maintainer parked the epic "until there is more outside demand"
    citing 3 upvotes and 1 upvote (https://github.com/microsoft/apm/issues/6314#issuecomment-7700015682), then re-prioritised for 1.0 (https://github.com/microsoft/apm/discussions/3631).

11. Package producers / marketplace: 10+ reporters. rcollette, kkadete, jdoylei, Antonin-Rouxel-LaPoste-BGPN (#722), siegenthalerroger (#3076, #3077), cteyton (#3428), vicente-pastor-epam (#2625), sergio-sisternes-epam (#2903), yogurtearl (#3006), vlsi (#2524, #1343), ScottGuymer (#1342 comment, #1273), oh-my-agent (ADOPTERS.md row).

12. Executable-primitive trust (`executables.allow`, hooks approve/deny): 3 reporters. azevedo-luis (#6802), Ives7 (#1894 per-package `--no-hooks`), mattridley (disc. 5979 `--trust-transitive-mcp`).

13. Dependency automation (Renovate/Dependabot) + lockfile: 6 reporters. MPV (#639, #3207), mattridley (disc. 5979), milkshakeuk (disc. 5329 Dependabot lockfile v4), Gary-H9 (disc. 725), petemounce (#1209), azevedo-luis (#6638 outdated/freshness).

14. Tiered / transitive package model ("standards tiers"): 2-3 reporters: azevedo-luis (#5991 base -> engineering -> BU/team tiers; #3735), RudsonCarvalho (disc. 1722, "scope-based skill resolution and organizational inheritance" proposal), vlsi (shared packages repo, #1485).

---------------------------------------------------------------------------------------------------
## Section C: the 1.0 epics

- #6272 "[EPIC] APM 1.0: stable contracts you can verify, before we pick a date" (https://github.com/microsoft/apm/issues/6272). Opened 2026-12-14.
  Promise: "There is no 1.0 date yet." Date announced only after three consecutive minors meet nine criteria. Patches fixes only; breaking changes need a warning
  in 2 earlier minors. Frozen surface: `apm.yml`, lockfile, documented commands/flags/exit codes, versioned JSON output, primitive formats, paths written for supported agents, `apm-policy.yml`.
  Nine criteria: published rule + enforcing test per surface; no breaking change in patches; 2-minor warning window; upgrade tests; real-agent checks per release; no rollback of frozen-surface change; security triage <= 14 days;
  install-time budgets; planned breaking items landed or moved past 1.0. Its "Why" frames the audience as CI pinners ("You pin APM in CI, commit `apm.yml` and `apm.lock.yaml`") and cites an evaluator comment
  (https://github.com/microsoft/apm/discussions/3631#discussioncomment-19860457). Scorecards for 0.41.0 and 0.42.0 are posted as comments. External commenters: none.
- #5955 "Seamless harness auto-detection and automatic cross-harness sync by default" (https://github.com/microsoft/apm/issues/5955), author jankrloz, priority/p0, status/accepted.
  Five gaps from "real enterprise adoption": `explicit_only` shared `.agents/skills` + antigravity never autodetected; project scope fails closed ("No harness detected");
  static `apm config set target` drifts; user vs project target lists cannot match; unrelated `$HOME` harness dirs roll back whole install. Maintainer folded it into #6609 and scoped it to the detection half
  (https://github.com/microsoft/apm/issues/5955#issuecomment-7740588807).
- #6609 "[EPIC] Teams with mixed harnesses: the lockfile is the team's, your harness is yours" (https://github.com/microsoft/apm/issues/6609), status/accepted, p0.
  Model: team decides what (`apm.yml`, `apm.lock.yaml`, policy) and optionally team harness set (`targets:`); each developer's harness is personal, never edits shared files; "CI decides nothing."
  Promises T1-T13 (install never rewrites team lockfile; first install works with no flags; several harnesses never an ambiguity error; per-run line naming each target and source; CI deterministic and harness-free; drop harness removes only unedited files;
  `apm init` asks, `apm install` never prompts; policy covers both layers; seamless upgrade). Commands: `apm targets`, `apm targets add <h> [--local]`, `apm config set target` demoted. Personal files go to `.git/info/exclude`, not `.gitignore`.
  1.0-blocking slices include team transcript output, `--mcp` to non-team harness routing, clone-independent marketplace naming, and a spec amendment allowing `targets: []`. Prior art cited: uv, cargo, npm, mise.
  Directly answers adopter pain from jankrloz (#5955), azevedo-luis (#3115 comment cites #5955/#6609 "team set vs personal harness"), vlsi (#1882), shajz (#5343).
- #6314 "[EPIC] Personal profiles: add your own skills to one checkout without changing the team project" (https://github.com/microsoft/apm/issues/6314), status/accepted, p2.
  Personal profile = private named set of extra dependencies, skills only; save separately from apply; apply checks full tree against project policy; reset removes only unchanged copies; CI and `apm pack` never read it.
  Team groups (#2341) may follow 1.0. Evidence cited: Discussions 1565 and 3025. First maintainer note parked it "until there is more outside demand"
  (https://github.com/microsoft/apm/issues/6314#issuecomment-7700015682); later decision: skills-only for 1.0 (https://github.com/microsoft/apm/issues/6314#issuecomment-7747053706). Pilot shipped in 0.42: `apm profile save|apply|reset`
  (https://github.com/microsoft/apm/discussions/3631#discussioncomment-20445518).

---------------------------------------------------------------------------------------------------
## Section D: cncf/toc#2377 (an issue, state OPEN)

URL: https://github.com/cncf/toc/issues/2377 "[Initiative]: Agent Artifacts the Cloud Native Way: Packaging, Distribution, and Trust". Opened 2026-11-26 by lasomethingsomething; responsible group TAG Developer Experience; closes 2027-05-15.
Goal: OCI-compliant packaging/distribution/trust for agent artifacts (skills, bundles, plugins, MCP servers); first deliverable is an agentic artifact guiding users to package/distribute; OCI annotation update from cncf/toc#1740.
Contacts listed: Pavel Anni (@pavelanni), Lauri Apple, others, "Daniel Meppiel (client side/APM)", and NVIDIA people (@jasonnvidia, @major-security, @agarwal-anuj, @nv-kpulijala) for packaging spec + registry.
Participants in comments (34): eshaanjain26 (independent researcher; trust = provenance/integrity/behaviour), avneetbansal-aws (stated: AWS Professional Services; Kyverno/Sigstore admission, ECR tests), lasomethingsomething, danieloh30, danielmeppiel, jasonnvidia.
NVIDIA (https://github.com/cncf/toc/issues/2377#issuecomment-7816973583): maintains NVIDIA/agent-package-spec and "we use it for the agentic artifacts in the NGC registry/catalog"; media types `application/vnd.agentpackage.skill.v1` and `.plugin.v1`;
example `nvcr.io/nvidia/skills/openfold3-nim:0.1.0`; proposes moving to `application/vnd.cncf.agent.*`. About APM they say only: "we're happy to coordinate with you on client testing, starting with the provisional skill type."
FINDING: NVIDIA does NOT say it wants to use APM; it offers to coordinate on APM as a test client. What they want is a common OCI artifact/media-type spec and registry-side trust (withdrawal status, evaluation attestations).
APM side: maintainer says APM resolves via an experimental registry API that could sit over OCI (https://github.com/cncf/toc/issues/2377#issuecomment-7738553775), wants a "withdrawn" state clients fail closed on even for pinned digest
(https://github.com/cncf/toc/issues/2377#issuecomment-7746883457), and plans to test the January pilot "as an independent client: two harnesses, installing by digest"
(https://github.com/cncf/toc/issues/2377#issuecomment-7808245522). That comment says APM "just accepted read-only install from OCI registries (by digest, signature checked before unpacking)"; the matching scope record
reopened vlsi's OCI issue: https://github.com/microsoft/apm/issues/879#issuecomment-7785316223 (so the Netcracker ask from April 2026 became CNCF-driven scope in Dec 2026; (inferred) causal link is the CNCF work, as that record states).

---------------------------------------------------------------------------------------------------
## Section E: Windows and air-gapped / proxy evidence

Windows (>= 20 distinct external reporters across threads read):
- Cross-OS lockfile hashes: vlsi https://github.com/microsoft/apm/issues/3270 (Netcracker; `text=auto`), sheilagithub https://github.com/microsoft/apm/issues/2971 (system `core.autocrlf=true`), milkshakeuk https://github.com/microsoft/apm/issues/3457 (symlinks, `--frozen`),
  mia106dev #3368, McNultyyy #2619/#2624, hugoguitton-lucca #1952, aleguilloux #1889, JamBalaya56562 #2187.
- Install/update mechanics: sheilagithub #3386 (WinError 5/32, "Windows 11 Enterprise", new git worktree), rohancragg #3293, ryanfk #90, miguelxdomingues #2896 (WinError 206 path too long), tkyggit #3137 (symlinks for non-admin),
  utillity #6096, markheath #624, richard-lai #438 (corporate env), topconnmakinen #2977 (shutil.which), CheneyDu0129 #3056 (gbk codec), Melivo #2927 (audit unintegrated on Windows), Antonin-Rouxel-LaPoste-BGPN #6775 (`apm auth --export` in PowerShell), johnwilliams-12 #5904 (hook paths), Endorocket #2408.
- Enterprise Windows + proxy: pearlatvg #5988 (Git Credential Manager dialog, non-engineer users). dmschlot #6595 (WSL2 and Windows, global MCP). 
- Cross-OS CI teams are the ones who hit lockfile problems: vlsi's Netcracker had lockfiles "written on Windows" fail "on Linux" (https://github.com/microsoft/apm/issues/3270). (inferred: mixed Windows/Linux developer + CI fleets.)

Air-gapped / proxy / offline (>= 11 reporters; see Section B row 3):
- Artifactory remote for github.com + `PROXY_REGISTRY_ONLY=1`: pfteter, pearlatvg, gocarlos, jakeatoms, chkp-roniz (#615, #1498, #710, #1231), Ryan-Platt, yogurtearl (#1680 CLI bootstrap mirror).
- Air-gapped installer/update: chkp-roniz #1231 ("make `apm update` respect air-gapped environment variables"), sergio-sisternes-epam #668 (install.ps1 air-gapped/GHE), amichne #1690, fangkangmi/FangkangLBG #2002/#2004 (corporate CA / TLS-inspecting proxy; FangkangLBG login suggests LBG (inferred, not stated); Lloyds Banking Group is in ADOPTERS.md).
- Known limit: Artifactory semver listing not supported; supported routes are exact pins + lockfile replay or a server implementing the Registry HTTP API (https://github.com/microsoft/apm/issues/3756#issuecomment-6952529827).
- Policy still fetches directly from api.github.com in registry-only mode (POLICY_FETCH is a DIRECT exception), per https://github.com/microsoft/apm/issues/5988 .
- Maintainer closed a root-owned machine-level registry enforcement: "not planned" (https://github.com/microsoft/apm/issues/2504#issuecomment-6823734326).

---------------------------------------------------------------------------------------------------
## Section F: gaps (looked for, found NO or thin evidence)

- Admin/machine-level policy layer demanded by multiple external users: only Ryan-Platt (#2504), closed not planned. #3703 (user-scope `-g` org policy) is maintainer-authored; no external reporter found asking for it.
- NVIDIA or any CNCF participant saying they use APM or want to adopt it: none. NVIDIA only offers client-test coordination (Section D).
- External reporters using `apm approve` / `apm deny` commands: no thread uses these command names (search "apm approve"/"apm deny" only hit unrelated issues). Related external signals are `executables.allow` trust (azevedo-luis #6802) and `--trust-transitive-mcp` (mattridley).
- `apm uninstall` / `apm prune` heavy workflows: only dgardina #3015 (prune does not delete from apm_modules), sproott #2067 (orphan pruned). No org-level evidence.
- EMU specifically: search "EMU" returned only 2 loosely related issues (#2190 lovato, #710 chkp-roniz); no explicit Enterprise Managed Users thread found.
- `apm-action` (GitHub Action) external usage: search hits are noisy; I found no thread by an external user running the official action in production. CI usage found is plain CLI (`apm audit --ci`, `apm install --frozen`).
- Org policy + `-g` + MCP all combined: none.
- Org policy + registry-only + Windows non-GitHub users: only pearlatvg (1 reporter, #5988).
- Netcracker is not in ADOPTERS.md; I only know its use via vlsi's own statements (#3270, #1485). No Netcracker adopter-form issue exists (`[ADOPTER]` title search returned only #6009 iFood).
- I did not read PR threads, EPAM/ENCAMINA/PRODYNA/Grupo Universal/WTW/Sopra Steria issue histories in depth (ADOPTERS.md rows only), nor the 1000+ older issues beyond keyword searches.
- Reaction-based ranking is uninformative (max 2 reactions on any external issue in the latest 1000).
