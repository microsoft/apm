# APM 1.0 journey research (S8 D1): who uses APM and which combinations they run

Author: [VER] Lead, Research and Journey Catalog (session 61c91a23). Started 21:15 CET, 17 Dec 2026.
Reports to: VER (56227bea); criteria owner QL (d5c4bcea).
Scope: research only. No test or journey code.
Baseline tree: train `ops-v3/train-t5a` at e01e0c8d (#6928). It is main db36bd5b plus the
empty-team, overlay and journey work that the hold is about. Where I cite `file:line` without a ref, it
is that tree. Docs paths are relative to `docs/src/content/docs/`.
Evidence dossier (raw, every URL): `adopter-evidence.md` beside this file (Sections A-F).
"(inferred)" marks my inference. Counts of reporters are lower bounds: I counted only the threads
we read, not search hits.

## 1. Answer first

APM's real users are **platform and enablement teams in large enterprises**. They roll one set of agent
skills, MCP servers and an org policy out to many repositories and teams that use different harnesses.
They gate it in CI, often behind an Artifactory proxy, and mixed Windows/Linux fleets are common.
Solo developers matter mainly as the power users of `-g` user scope.

Three findings should shape the journey catalog:

1. **The empty team (`targets: []`) is the shape of our best adopter. It is not an edge case.** iFood
   (production, ADOPTERS.md:17) keeps repos "harness-agnostic across multiple business units". Today
   it declares no `targets:`, each developer passes `--target`, and CI runs `audit --ci` under a
   company -> BU -> team policy chain
   ([#3115 comment](https://github.com/microsoft/apm/issues/3115#issuecomment-7815042087),
   [#5992](https://github.com/microsoft/apm/issues/5992)). The 1.0 migration takes this persona to
   `targets: []` plus a personal harness. So R2 has to be tested **composed with org policy, compile
   and CI**, not on its own.
2. **Multiple actors are the norm, not a test luxury.** One org commits the lockfile and the deployed
   files in 69 repos ([#5343](https://github.com/microsoft/apm/issues/5343)). Renovate and Dependabot
   bots run `apm update` and commit between developers' steps (6 reporters, dossier B13). `git pull`
   orphans deployed files ([#3188](https://github.com/microsoft/apm/issues/3188)). `post-checkout`
   git hooks run `apm install` unattended while the developer works
   ([#5955](https://github.com/microsoft/apm/issues/5955)). So "teammate B commits between steps" and
   "the user saves a file while a command runs" (R9) are likely in real use. Our engines do not model
   either (hold-criteria.md "Diagnosis" 2).
3. **The org-policy x CI gate combination has the most evidence (10+ reporters).** Next come
   registry/proxy (11), multi-harness (10+) and cross-OS frozen replay (8, mostly Windows). Trust and
   consent has thin direct evidence: no external thread names `apm approve` or `apm deny` (dossier F).
   It still ranks high because a break there is a security failure, and iFood hit the trust prompt
   ([#6802](https://github.com/microsoft/apm/issues/6802)).

What this means for D2 (the catalog): rank by evidence x impact. Compose every WEAK-rock journey with the
features its persona really combines (policy, CI, bots, `git pull`). Give the multi-actor and fault points
to the journeys that iFood, the 69-repo org and the `-g` power users would actually run.

## 2. Sources and method

| Source | What it gave | Where |
|---|---|---|
| ADOPTERS.md (11 orgs) | Who runs APM in production, in their own words | ADOPTERS.md:13-23 |
| Adopter issues and discussions | Real command sequences, feature combinations, pain points (about 60 external logins) | dossier Sections A, B, E |
| 1.0 epics #6272, #5955, #6609, #6314 | What 1.0 promises and whom it serves; none of the four has an external commenter | dossier C |
| cncf/toc#2377 | NVIDIA's NGC position and the OCI/registry direction | dossier D |
| Docs workflows | The command sequences we tell each persona to run | section 4 citations |
| Lifecycle engine on t5a | What we already test: 33 journeys, about 90 scenario modules, 11 kill points, generator factors | section 6 |
| Bug ledger (751 rows on t5a) | Where bugs actually cluster, by feature | section 6.4 |
| microsoft/apm-action README | How CI-only consumers call APM | https://github.com/microsoft/apm-action (README:43-128) |

Evidence limits:
- Reaction counts are useless: the largest external issue has 2 reactions (dossier "Method caveats").
- External use of `apm approve`/`apm deny`, `apm-action`, EMU and admin machine policy is thin or
  absent (dossier F). Ranking for those rows rests on impact and docs, and is marked.
- NVIDIA does not say it adopts APM. It offers to coordinate client testing with the NGC skills pilot
  ([cncf/toc#2377 comment](https://github.com/cncf/toc/issues/2377#issuecomment-7816973583)). Treat it
  as a future persona (OCI registry consumer), not a current one.

## 3. The adopter landscape

| Tier | Who | Evidence |
|---|---|---|
| Production orgs (public) | ENCAMINA (Azure DevOps + GitHub), EPAM, GitHub (gh-aw, internal skills), Grupo Universal, iFood, Lloyds Banking Group, oh-my-agent, PRODYNA, Sopra Steria, Supermodular, WTW | ADOPTERS.md:13-23 |
| Production orgs (self-identified in threads) | Netcracker (vlsi: shared packages repo, cross-OS lockfiles) | [#3270](https://github.com/microsoft/apm/issues/3270), [#1485](https://github.com/microsoft/apm/issues/1485) |
| Unnamed orgs at scale | "69 repositories commit an `apm.lock.yaml`" (shajz); "~40 repos"; GHES "across many orgs" (MartinWitt); WSL2 with about 970 projects (dmschlot); a monorepo with about 159k directories (sekosen) | [#5343](https://github.com/microsoft/apm/issues/5343), [#1342 comment](https://github.com/microsoft/apm/issues/1342#issuecomment-5109757949), [disc. 3159](https://github.com/microsoft/apm/discussions/3159), [#6595](https://github.com/microsoft/apm/issues/6595), [#2969](https://github.com/microsoft/apm/issues/2969) |
| Evaluators | "We're evaluating APM for broader adoption"; iFood "discovery phase", offering to test every pre-release | [disc. 3631](https://github.com/microsoft/apm/discussions/3631#discussioncomment-19860457), [disc. 3631 (iFood)](https://github.com/microsoft/apm/discussions/3631#discussioncomment-20428108) |
| Future | NVIDIA NGC (OCI agent artifacts); AWS ProServe (Kyverno/Sigstore admission) on the CNCF initiative | dossier D |

## 4. Personas: who they are, what they run, what they combine

Each persona lists the real sequence with its evidence. "1.0 features" names the new surfaces it
composes. R-numbers are the rocks in the board's rock-strength file (R2 empty team, R4 trust, R9 crash
and concurrent edits).

### P1 Enterprise platform team: org policy chain, CI gate, executables (the most evidence)
- **Who:** iFood (7+ threads), MartinWitt (GHES, many orgs), benfreudenau (multi-host allow lists),
  rrazvd and lourenco00 (GitLab, ADO), sopelt and timjansenortec (ADO). 10+ reporters on policy x CI
  (dossier B1), 9 on policy outside GitHub (B2).
- **Sequence (docs + threads):** publish `apm-policy.yml` with an `extends:` chain (company -> BU ->
  team; [#5992](https://github.com/microsoft/apm/issues/5992), enterprise/apm-policy.mdx:263-275) ->
  `apm policy status --check --json` (enterprise/apm-policy.mdx:65) -> `apm audit --ci --policy org`
  with warn, then block (enterprise/enforce-in-ci.mdx:40-41) -> a developer runs `apm install`, which
  is refused before any write when a dependency is denied (enterprise/apm-policy.mdx:122) -> executables
  `require` or `allow` (enterprise/control-executables.mdx:41-51) -> `apm approve --pending` /
  `apm approve` / `apm deny` (consumer/approve-executables.mdx:47-160) -> `apm policy explain <pkg>` ->
  optional admin machine policy `/etc/apm/policy.yml`, `%ProgramData%\apm\policy.yml`
  (enterprise/apm-policy.mdx:235-260) and `policy-source` for `-g` (enterprise/apm-policy.mdx:181-193).
- **1.0 features:** policy layers (admin, org, project, `-g`), `compilation.target.allow` and
  `target.enforce`, `manifest.require_explicit_targets` (which accepts `targets: []`,
  reference/policy-schema.md:250-263), executables gate with pinned approvals, SARIF.
- **Pain points:** install and audit disagree on transitive `require`
  ([#5991](https://github.com/microsoft/apm/issues/5991)); the policy chain replaces instead of
  composing ([#5992](https://github.com/microsoft/apm/issues/5992)); the MCP gate blocks installs
  ([#5964](https://github.com/microsoft/apm/issues/5964)); false violations on `update` and
  `audit --ci` ([#6321](https://github.com/microsoft/apm/issues/6321),
  [#6611](https://github.com/microsoft/apm/issues/6611)); the TUI hides the trust prompt
  ([#6802](https://github.com/microsoft/apm/issues/6802)).
- **Rocks:** R4, R8 (`-g` policy and admin layer), R2 (through `require_explicit_targets` and
  `target.allow`).
- **Weak evidence:** only one external ask for admin machine policy (Ryan-Platt
  [#2504](https://github.com/microsoft/apm/issues/2504), closed as not planned). Docs
  (enterprise/apm-policy.mdx:235) and tonight's PRs (#6924 admin-policy user deny, #6918) still ship
  it for 1.0.

### P2 Harness-agnostic team: `targets: []` plus each developer's own harness (the R2 persona)
- **Who:** iFood: "Our org uses APM without harness lock-in. We do not declare `targets:`... Each
  developer passes `--target <harness>`"
  ([#3115 comment](https://github.com/microsoft/apm/issues/3115#issuecomment-7815042087)). jankrloz
  ([#5955](https://github.com/microsoft/apm/issues/5955): "No harness detected" on a fresh worktree
  breaks `post-checkout` hooks). Epic [#6609](https://github.com/microsoft/apm/issues/6609) ("the
  lockfile is the team's, your harness is yours"; "CI decides nothing"; it includes a spec amendment
  that allows `targets: []`).
- **Sequence today (iFood):** `apm install -t <harness>`, `apm compile -t <harness>`, a committed
  `AGENTS.md`, `apm audit --ci` in CI.
- **Sequence in 1.0 (docs on t5a):** `apm.yml` has `targets: []`, so the team commits no harness
  files. `apm install` locks the graph and deploys a personal harness kept out of git. CI and a fresh
  clone print `Targets: none, the team commits no harness files`. An older lock is migrated by
  `apm targets remove <last harness>`. A hand edit to `[]` changes no file (reference/manifest-schema.md,
  t5a diff; reference/cli/targets.md "Removing the last team harness writes `targets: []`").
- **1.0 features combined:** empty team, personal overlay (auto-detected or `--local`), lockfile
  migration, compile with no team harness (the `AGENTS.md` determinism iFood raises), policy
  `require_explicit_targets`, `audit --ci`.
- **Multi-actor:** every developer has a different harness, and CI has none. A bot (Renovate) runs
  `apm update` (inferred from P7 below).
- **Rocks:** R2 (core), R1 overlay, R9 (the `targets remove` migration is the step D and E seed
  class).
- **Known late bugs tonight:** seeds 5-7 (late-bug-seeds.md: a concurrent save overwritten, false
  success lines, legacy `target: null` rewritten to `[]`).

### P3 Team with declared targets and committed deployed files (the 69-repo shape)
- **Who:** shajz (`targets: [claude, copilot]`, 69 repos commit the lockfile and the deployed files,
  install only, `audit --ci`; [#5343](https://github.com/microsoft/apm/issues/5343),
  [#2392](https://github.com/microsoft/apm/issues/2392)). rcollette ("we checkin installed APM
  packages", [#1342 comment](https://github.com/microsoft/apm/issues/1342#issuecomment-5078868788)).
  qjustfeelitp (`targets: [claude, codex]`, [#5901](https://github.com/microsoft/apm/issues/5901)).
  The maintainer confirms committed deployments are intentional, "for cloud agents and teammates who
  do not run APM locally" ([#1342](https://github.com/microsoft/apm/issues/1342#issuecomment-5671569706)).
- **Sequence:** `apm init --target claude,copilot` (consumer/choose-harnesses.mdx:14-30) ->
  `apm install` -> `git add .claude .github apm.lock.yaml` -> CI `apm install --frozen && apm audit --ci`
  (consumer/run-in-ci.mdx:12-13) -> `apm update` (often by a bot) -> `apm targets add/remove` when the
  team switches a harness (reference/cli/targets.md).
- **1.0 features:** `apm targets add/remove`, a teammate's personal harness beside the team set, D1
  sharing of `.agents/skills`.
- **Risk (inferred):** `apm targets remove` of the last harness migrates the lock and deletes every
  committed team file it can prove is unchanged (t5a reference/cli/targets.md). On a 69-repo fleet
  that is a large PR. A wrong ownership call there (seed 3, t5a #6886 class) deletes tracked files.
  Law A territory.
- **Rocks:** R1, R2, R9.

### P4 Developer with a personal harness on a team repo (the overlay persona)
- **Who:** seven reporters asked for personal or local skills on a team repo: Code-by-AB and olejsc
  ([disc. 1565](https://github.com/microsoft/apm/discussions/1565)), barra-jmreifenberg
  ([disc. 3025](https://github.com/microsoft/apm/discussions/3025)), srid, BarakDeveloper, Guria,
  rcollette (dossier B10). Epics [#6609](https://github.com/microsoft/apm/issues/6609) (harness
  overlay) and [#6314](https://github.com/microsoft/apm/issues/6314) (personal profiles, skills only).
- **Sequence (docs):** `apm targets add cursor --local` -> `apm install` (team set plus personal, on one
  `Targets:` line) -> edit a personal file -> `git pull` brings a teammate's commit at the same path
  (git overwrites excluded files) -> `apm install` names the edit or the replaced copy ->
  `apm targets remove cursor --local` (reference/cli/targets.md "Personal harnesses") ->
  `apm profile save|apply|reset` (J28; [disc. 3631](https://github.com/microsoft/apm/discussions/3631#discussioncomment-20445518)).
- **Gaps:** `apm uninstall` with a personal harness has scenario cells but no journey;
  `apm prune` with a personal harness has no cell at all (section 5 rows 9-10). `git pull` orphans are a reported bug class
  ([#3188](https://github.com/microsoft/apm/issues/3188): "audit, install and prune all miss them").
- **Rocks:** R1 (ADEQUATE, but overlay x uninstall and overlay x prune have no journey) and R9 (pull
  between steps).

### P5 Power user across harnesses and user scope (`-g`)
- **Who:** jankrloz (48+ guild skills, 26 core skills, MCP and LSP, Claude, Grok and Antigravity,
  `~/.agents/skills`; [#5955](https://github.com/microsoft/apm/issues/5955)). lkshrk
  (`apm install -g --only mcp` across claude and codex; sequential per-target runs delete each other's
  servers; [#2606](https://github.com/microsoft/apm/issues/2606),
  [#5883](https://github.com/microsoft/apm/issues/5883)). algu1984 (`-g --target opencode`, 14 local
  plugins; [#5838](https://github.com/microsoft/apm/issues/5838)). dmschlot (WSL2 with about 970
  projects; [#6595](https://github.com/microsoft/apm/issues/6595)). vlsi (`apm install -g <pkg> --target
  claude`; [#1485](https://github.com/microsoft/apm/issues/1485)). Six reporters on MCP x `-g`
  (dossier B8).
- **Sequence (docs plus J10):** `apm install -g <pkg> --target claude` ->
  `apm install -g --mcp <srv> -- <cmd>` -> edit `~/.apm/apm.yml` `targets:` (add codex, drop claude)
  -> `apm install -g` / `apm compile -g` -> `apm uninstall -g <pkg>` ->
  `apm config set policy-source <url>` (consumer/choose-harnesses.mdx:135-155,
  enterprise/apm-policy.mdx:181-193).
- **Fact:** `apm targets add/remove` has no `-g` or `--global` option
  (src/apm_cli/commands/targets.py:264,276 on t5a). A user-scope target change is a hand edit of
  `~/.apm/apm.yml` or `--target`, and `targets: []` in `~/.apm/apm.yml` is a parse error (t5a
  manifest-schema diff). The "-g x targets add/remove" cell is therefore: a user-manifest target change
  followed by `install -g`, `compile -g` and `uninstall -g`, plus proof that a project
  `apm targets add/remove` never touches user scope (P-INV-I5 scope isolation).
- **Rocks:** R8, R3 (MCP entry ownership), R9 (a background `post-checkout` install, inferred).

### P6 Registry-only, proxy or air-gapped enterprise
- **Who:** pfteter (Artifactory APM registry, dev container, URL marketplace,
  [#5995](https://github.com/microsoft/apm/issues/5995)), pearlatvg ("adopted proxy-only mode
  specifically so that people without GitHub licences could use APM",
  [#5988](https://github.com/microsoft/apm/issues/5988)), gocarlos
  ([#3110](https://github.com/microsoft/apm/issues/3110)), jakeatoms
  ([#2538](https://github.com/microsoft/apm/issues/2538)), chkp-roniz (air-gapped
  [#1231](https://github.com/microsoft/apm/issues/1231)), yogurtearl, jdoylei, Ryan-Platt. That is 11
  reporters (dossier B3); 3 also combine it with org policy, 3 with lockfile replay.
- **Sequence:** `PROXY_REGISTRY_URL=... PROXY_REGISTRY_ONLY=1 apm install` -> `apm install --mcp` ->
  `apm marketplace add` -> `apm update --yes` -> offline `apm install --frozen` -> bundle carry
  (`apm pack` on a connected machine, `apm install ./bundle.zip` offline) -> `apm audit --ci --policy
  ./vendor/apm-policy.yml` (enterprise/registry-proxy.md:36-141; journey E03).
- **Facts:** in registry-only mode, policy fetch is still a direct exception
  ([#5988](https://github.com/microsoft/apm/issues/5988)). Semver ranges cannot resolve through
  Artifactory ([#3756 comment](https://github.com/microsoft/apm/issues/3756#issuecomment-6952529827)).
- **Rocks:** R6 (ADEQUATE per the board), R8. A weak-rock link is inferred only: an empty team behind
  a proxy behaves like any install.

### P7 CI-only consumer and update bots
- **Who:** shajz and iFood (`apm audit --ci`), vlsi (`apm install && apm compile && git diff
  --exit-code`, [#1882](https://github.com/microsoft/apm/issues/1882)), Renovate and Dependabot users
  (MPV [#3207](https://github.com/microsoft/apm/issues/3207), mattridley
  [disc. 5979](https://github.com/microsoft/apm/discussions/5979), milkshakeuk), GitHub gh-aw
  (ADOPTERS.md:15). `microsoft/apm-action` runs `apm install` by default, honours the lockfile, and has
  `isolated`, `pack` and `audit-report` modes (apm-action README:43-128). No external thread shows the
  action in production (dossier F).
- **Sequence:** `apm install --frozen` -> `apm audit --ci [-f sarif]` (consumer/run-in-ci.mdx:12-53)
  -> the bot runs `apm update --yes` and commits -> a consumer clone runs `apm install --frozen` (J26).
- **1.0 facts:** CI detects no personal harness. With an empty team it prints "Targets: none" and
  verifies the graph only (t5a test_team_empty.py:261). The epic says "CI decides nothing" (#6609).
  `apm audit --ci` ignores personal approvals for MCP (consumer/approve-executables.mdx:165).
  Non-interactive runs park executables and never prompt (consumer/approve-executables.mdx:40-41).
- **Rocks:** R2 (bot `update` on an empty team), R4 (parked versus deployed executables in CI), R9
  (Law C: a refused CI run writes nothing).

### P8 Package producer and marketplace maintainer
- **Who:** 10+ reporters (dossier B11): rcollette (internal marketplace), kkadete (plugins in
  subfolders), jdoylei (an Artifactory-hosted `marketplace.json`), yogurtearl ("many teams that publish
  independent APM marketplaces", [#3006](https://github.com/microsoft/apm/issues/3006)), vlsi
  (`apm pack` silently drops metadata, [#2524](https://github.com/microsoft/apm/issues/2524)),
  oh-my-agent (ADOPTERS.md:19).
- **Sequence:** `apm init` / `apm plugin init` -> author `.apm/skills`, hooks and `bin/` ->
  `apm install` locally -> `apm compile --validate` -> `apm pack --check-versions --check-clean` ->
  tag and push -> `apm marketplace init/package add/check` -> consumer `apm marketplace add` and
  `apm install pkg@market` (P01-P04; producer/*.mdx).
- **1.0 links:** a producer ships executables (hooks, MCP, `bin/`), and the consumer's consent must
  cover exactly what ships (R4: forged `.plugin-skill-sources.json`, symlinked `.apm/skills`, seeds
  12-13). A dependency that declares `targets: []` installs like an undeclared one
  (t5a test_team_empty.py:293).
- **Rocks:** R4, R2 (dependency-side `targets: []`).

### P9 Monorepo or subdirectory team
- **Who:** sproott (several packages in one repo, stale nested mirrors pass audit,
  [#2167](https://github.com/microsoft/apm/issues/2167)), sekosen (about 159k directories,
  [#2969](https://github.com/microsoft/apm/issues/2969)), jiteshjadav-rogers (transitive git and path
  packages, [#3071](https://github.com/microsoft/apm/issues/3071)), olejsc ("huge monorepository",
  [disc. 1546](https://github.com/microsoft/apm/discussions/1546)), huynhducduy (subdirectory
  discovery, [#5990](https://github.com/microsoft/apm/issues/5990)). PR #6932 (open) discovers the
  project root for a bare `apm install`.
- **Sequence:** `apm install ./packages/a` (local path deps) -> run from a subfolder -> `apm compile`
  (directory `AGENTS.md`) -> `apm audit --ci`.
- **Rocks:** R5/R1 adjacent. The link to weak rocks is inferred: a personal overlay `.git/info/exclude`
  block in a worktree or monorepo (test_team_overlay.py:919-950 covers worktrees).

### P10 Windows developer (cross-cutting)
- **Who:** 20+ reporters (dossier E). Cross-OS frozen hashes: vlsi/Netcracker
  [#3270](https://github.com/microsoft/apm/issues/3270), sheilagithub
  [#2971](https://github.com/microsoft/apm/issues/2971), milkshakeuk
  [#3457](https://github.com/microsoft/apm/issues/3457). WinError 5/32 at the staged rename in a git
  worktree: [#3386](https://github.com/microsoft/apm/issues/3386). Long paths:
  [#2896](https://github.com/microsoft/apm/issues/2896). Non-admin symlinks:
  [#3137](https://github.com/microsoft/apm/issues/3137). GCM dialogs under a proxy:
  [#5988](https://github.com/microsoft/apm/issues/5988).
- **Facts that shape the tests:** the kill seam is POSIX only (tests/lifecycle/crash/test_kill_points.py:26
  `skipif(os.name == "nt")`). Journeys run on Linux, Windows and macOS (.github/workflows/lifecycle-journeys.yml:3-5),
  but the full scenario suite runs on Linux only (lifecycle-journeys.yml:181-190). On Windows a file the
  editor holds open behaves differently (#3386), so the **concurrent-edit** half of R9 needs a Windows
  cell even though SIGKILL cannot run there (inferred).
- **Rocks:** R9 (Windows file semantics), and R2 and R4 on 3 OS through journeys.

## 5. Feature-combination matrix (evidence x current coverage)

Columns: E = external evidence (reporters, dossier B), C = what covers it on t5a. "none" means no journey.

| # | Combination | E | Personas | C (t5a) | Rock |
|---|---|---|---|---|---|
| 1 | Org policy + `audit --ci` + install refusal | 10+ | P1, P7 | E01 (golden), test_policy_pairs.py, security/test_admin_policy_*.py | R8 |
| 2 | Registry-only/proxy + frozen + policy | 11 (3 with policy) | P6 | E03, E06, test_network_offline.py | R6 |
| 3 | Multi-harness declared team + committed deploys + `audit --ci` | 10+ | P3, P7 | J01-J03, J09, test_team_targets_cli.py | R1 |
| 4 | Cross-OS `--frozen` replay (Windows) | 8 | P10, P7 | journeys on 3 OS; test_platform.py | - |
| 5 | Team lock + bot `update` + consumer frozen | 6 | P7, P3 | J26, J27 | R2 when empty (none) |
| 6 | **Empty team + personal harness + compile + `audit --ci` + policy** | iFood + #5955 + #6609 | P2, P1 | scenarios only: test_team_empty.py (29 functions), test_team_ci.py; **no journey** | **R2** |
| 7 | **Empty team x `apm update`** (dev or bot) | inferred from 5+6 | P2, P7 | test_team_empty.py:163 (outside git only); **no journey** | **R2** |
| 8 | Personal overlay + `git pull` of a teammate commit | 7 (+ #3188) | P4 | J15 steps 10-15, test_team_overlay.py, test_tracked_team_orphan_rollback.py | R1, R9 |
| 9 | **Personal overlay x `apm uninstall`** | inferred (#1483, #3188) | P4 | scenario cells: test_team_overlay.py:1745 (retires personal files, keeps an edited one), :2406 (targets-remove/uninstall), test_personal_overlay_safety_matrix.py:53-55 (OPS incl. uninstall x {declared, inferred, emptied}); **no journey, no teammate pull between steps** | R1, Law A |
| 10 | **Personal overlay x `apm prune`** | #3188 ("prune misses them"), #3015 | P4 | **none** (no scenario or journey runs `apm prune` with a personal harness deployed; grep of test_team_*.py and the safety matrix on t5a) | R1, Law A |
| 11 | **`-g` x user target change** (+ MCP) | 6 (MCP x `-g`) + #5955 | P5 | test_user_scope.py:236-255 (target change), J10, J31; **no targets journey** | R8, R3 |
| 12 | **Org/admin policy x `targets add/remove`** (`target.allow`/`enforce`, `require_explicit_targets`) | iFood chain + #1882 (4) | P1, P2 | test_personal_overlay_safety_matrix.py:362-385 (denied target refused); **no journey** | R8, R2, Law C |
| 13 | **Executables gate + approve/deny + update changes the content** (consent covers deploy) | 3 + docs | P1, P8, P7 | E02 (nightly), unit test_executables.py, test_user_scope.py:137-199 | **R4** |
| 14 | **User edits apm.yml, a kept file, MCP config or consent while a command runs** | post-checkout hooks (#5955), agents running apm (inferred) | P2, P4, P5 | test_concurrency.py covers only APM vs APM (lifecycle lock), not user vs APM | **R9** |
| 15 | **Kill at a journaled phase** for targets remove, uninstall, update, approve | #6383/#6664 class | all | 11 kill points over 4 scenarios (crash/kill_points.py:39-48); J32 | **R9** |
| 16 | Monorepo + local path deps + subfolder run | 7 | P9 | test_engine_parity_subdirectory.py, J30 | - |
| 17 | Producer ships `bin/`/hooks + consumer marketplace install | 10+ producers | P8 | P03, P04, J05, test_pack_parked_executables.py | R4 |
| 18 | `-g` + policy-source + admin machine policy | 1 external (#2504) + docs | P1, P5 | J10 steps 16-17, security/test_admin_policy_file.py | R8 |

Bold rows are the 5 known empty cells plus the R2, R4 and R9 compositions. D2 turns them into
journeys.

## 6. What the engines cover today (honest baseline, t5a)

### 6.1 Journeys (tests/lifecycle/journeys/index.yaml, 33 entries)
- Consumer J01-J15, J26-J33. Producer P01-P04. Enterprise E01-E06. Golden: J01, J02, J03, J05, J06,
  J07, J26, J27, P01, E01 (partly). Every journey runs on 3 OS
  (lifecycle-journeys.yml:3-5).
- New on t5a: J28 (personal profile), J30 (local graph repair), J31 (MCP argument at user scope), J32
  (interrupted install, with kill), J33 (JSON update preview). J09 steps 6-8 (team hooks and
  `targets remove`), J15 steps 10-15 (teammate clone, `--local`).
- Correction to the board's rock-strength file: it maps R1 overlay to "J28, J02, J27". J28 is the
  personal **profile** journey (#6314), not the harness overlay. Overlay journey coverage is J15
  steps 10-15 only.
- **No journey declares `targets: []`.** No journey runs `apm targets remove` on the last harness. No
  journey runs `uninstall` or `prune` with a personal harness deployed. No journey changes user-scope
  targets. No journey composes policy with `targets add/remove`.

### 6.2 Scenarios (tests/lifecycle/scenarios/, Linux)
Empty team: test_team_empty.py (29 test functions, some parametrized, including failed commit, interrupted migration, hand edit,
native plugin, hooks). Overlay: test_team_overlay.py (about 30), test_team_ci.py (14),
test_team_lock.py (11), test_personal_overlay_safety_matrix.py (6, including denied personal target).
User scope: test_user_scope.py. Policy: test_policy_pairs.py (19). Failure: test_failed_install_transaction.py.
Concurrency: test_concurrency.py (two APM writers on the lifecycle lock, test_concurrency.py:1-30).
**None of these modules has a step where a second actor, teammate or user, writes while a command
runs.** team_world.py has developers but runs them one after another (team_world.py:1-16).

### 6.3 Fault and generator engines
- Kill points: 10 rows at crash/kill_points.py:39-48 (QL counts 11 seams; the 11th may be registered elsewhere) across 4 scenarios: install, install-package,
  install-fails-after-deploy, update-revision-pin (crash/kill_points.py:39-48). They are POSIX only.
  None covers `targets remove`, `uninstall`, `approve`, overlay retire or personal compile.
- Generator factors: OP has 12 values (generator/factors.py:17-30) and no `targets add/remove`,
  `profile` or `init`. SCOPE is project or user. TGT is single or multi x unchanged, widened or
  narrowed (factors.py:52-58). It has **no empty shape**, no ownership axis, no consent-identity axis
  and no actor (hold-criteria.md "Diagnosis").

### 6.4 Where bugs cluster (bug ledger, 751 rows on t5a; keyword tally over summary and why_missed)
MCP 111, crash/interrupt/concurrent 104, frozen/CI 99, trust/approve/deny 86, uninstall 86, `-g`/user
scope 82, policy 63, update 63, marketplace 54, registry/proxy 48, prune 28, Windows 17, monorepo 17.
Overlay (8) and empty team (1) have few rows only because they are new: tonight's 17 late seeds are
mostly theirs (late-bug-seeds.md). Most-cited properties: outcome.status_matches_state 407,
ownership.preserve_unowned 171, transaction.failed_command_preserves_state 165. So **ownership and
failed-command state are the two most broken laws in APM's history**, which supports Laws A and B as
the cross-cutting oracles.

## 7. Implications for the D2 catalog (inputs, not yet the ranking)

1. The composed R2 journey must be the iFood shape: an org policy with `require_explicit_targets`
   (and a `target.allow` list) plus `targets: []` plus personal harnesses on two developers plus a
   CI clone with `audit --ci` plus compile (the `AGENTS.md` question) plus a bot `update`. One
   journey then covers R2a and the empty-team x update cell, and touches policy.
2. Give the multi-actor step ("teammate B commits, A pulls") to the overlay x uninstall and overlay x
   prune journeys, because #3188 is exactly the pull-orphan class.
3. The `-g` x targets journey must also check that a project `apm targets add/remove` leaves user
   scope untouched (I5), because the CLI has no `-g` on targets.
4. Policy x targets must check Law C on every refusal (`targets add` of a disallowed harness,
   `--local` of a denied harness, a refused install): byte-identical project, user and APM_HOME state.
5. The R4 journey must use a real git fixture with a hook, an MCP server, a plugin `bin/` and a skill
   `bin/`, and judge "deployed is within disclosed and approved" after every install step. That
   includes an `update` that changes content under an existing approval, a versioned alias, and a
   teammate's approval arriving through `git pull`.
6. R9 needs two instruments, because a SIGKILL cannot run on Windows but a concurrent save can:
   (a) a scenario-level edit seam where the actor saves apm.yml, a kept file, an MCP config or consent
   at each journaled phase of install, update, uninstall, `targets remove` and approve (Linux, macOS
   and Windows); (b) kill points for the missing commands (POSIX).
7. Every journey above runs on 3 OS where the instrument allows it. The scenarios carry the fault
   points; the yaml journeys carry the user-visible transcript and the printed-hint execution.
