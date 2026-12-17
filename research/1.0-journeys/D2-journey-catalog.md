# APM 1.0 journey catalog and tag-gating subset (S8 D2 + D3)

Author: [VER] Lead, Research and Journey Catalog (session 61c91a23). Written 21:32-21:37 CET, 17 Dec 2026.
Input: D1 research (`D1-journey-research.md`, SHA 5e88af29) and the adopter dossier (`adopter-evidence.md`).
Criteria: QL hold-criteria.md; seeds: QL late-bug-seeds.md; rocks: board 2026-12-17-2110-rock-strength.md.
Baseline tree: train t5a e01e0c8d (#6928). "(inferred)" marks inference. RESEARCH ONLY: no code until the
catalog is accepted.

## 0. Answer first

- **Tag-gating subset: 10 journeys** (section 3). It holds the 5 required empty cells, QL's R2a, one
  CONSENT-COVERS-DEPLOY journey (R4), and two R9 instruments (concurrent-edit seams and kill points).
  The tenth slot is a recommended declared-team harness switch with teammates (the 69-repo shape).
  If QL wants 9, drop G10 first.
- **Rough cost** (CI-calibrated from run 50122936477, section 5): about +6 min Linux, +8 min macOS and
  +12 min Windows of journey time on the nightly 3-OS job. Add about 4 min Linux (PR smoke subset)
  and about 25 min Linux nightly for the seam and kill matrices.
- **Every journey composes what its persona really combines** (D1 section 5): policy with the empty
  team, a teammate's commit or `git pull` between steps, bots running `update`, and CI clones. It is
  judged by the cross-cutting oracles, plus Laws A, B and C and CONSENT-COVERS-DEPLOY once S1, S2, S3
  and S5 land.
- **The catalog has 24 new journeys and maps all 33 existing ones.** The 14 that are not gating
  form the ranked 1.0.x backlog (section 4), each with a proposed owner.

## 1. Scoring and vocabulary

- **Likelihood:** H (3) means a named production adopter or 6+ external reporters run it. M (2)
  means 2-5 reporters, or docs-led with a clear population. L (1) means docs only.
- **Impact if broken:** 3 = data loss (user, team or tracked bytes) or security (an executable runs
  without consent, a policy is bypassed). 2 = wrong outcome (a wrong lock, a false success, a false
  remedy). 1 = UX (noise, wording).
- **Score = likelihood x impact** (1-9). Ties are broken by a WEAK rock (R2, R4, R9) first.
- **Promises:** I1-I9 are P-INV-I1..I9. P-LAW-* ids come from tests/quality/promise-catalog.json.
  **Law A** (ownership), **Law B** (a concurrent edit survives), **Law C** (a refusal writes nothing)
  and **CCD** (CONSENT-COVERS-DEPLOY) are QL's hold laws (hold-criteria.md), not yet catalog ids.
  `team.noop_edit_keeps_declaration` and `transaction.failed_command_keeps_concurrent_user_edit` are
  named in late-bug-seeds.md (rows 5 and 7). Neither id is in property_catalog/ on t5a (`git grep`
  is empty); S1 and S2 should register them.
- **Oracles:** O1-O13 are the journey oracles (index.yaml:9-80): O5 EXIT, O6 ANNOUNCED (I7), O8a
  REMEDIATION-TRUTH, O9 FS-DELTA, O4 UNIQUE-QUIET and so on. Scenario oracles are
  `check_cross_cutting` (oracles.py) plus the team oracles (team_oracles.py).
- **Instrument,** per the apm-lifecycle-tests skill, Step 3:
  - **Y:** a journey yaml plus index row. It runs on 3 OS and executes every printed hint. Add a
    golden only when the transcript is the product.
  - **S:** a scenario on a `_kit.py` or TeamWorld world, for history, ownership, concurrency and
    several actors with their own HOME. It is Linux in lifecycle-full, plus macOS and Windows when
    marked `windows_compat` or `platform_sensitive`.
  - **K:** a kill point in crash/kill_points.py (POSIX only).
  - **T:** a security table (trust, policy, egress).
  - **M:** a state-machine rule.
- **Actors:** A is the primary developer. B is a teammate with their own clone and HOME. BOT is a
  Renovate or Dependabot clone (CI=true, no harness). CI is a fresh clone with `--frozen` and
  `audit --ci`. U is the user writing a file while a command runs (Law B seam). KILL is SIGKILL at a
  named journaled phase.
- **Journey-yaml limit (inferred from J15:10-14 and J26:2):** a yaml journey shares one HOME across
  `chdir` clones. Actors who need different harnesses in different HOMEs therefore go into an S
  companion on TeamWorld (team_world.py:1-16). The Y journey keeps the single-HOME transcript.

## 2. Ranked catalog: new journeys (NEW-n)

Rank, id and gating flag, persona, scenario, command sequence, actors and faults, promises and laws,
OS, score (L x I), rock, existing coverage, instrument.

### Rank 1. NEW-1, GATING G1. The R2a composed empty-team lifecycle, in the iFood shape
- **Persona:** P2 harness-agnostic team, with P1 policy and P7 CI. Evidence: iFood
  ([#3115 comment](https://github.com/microsoft/apm/issues/3115#issuecomment-7815042087), ADOPTERS.md:17),
  [#6609](https://github.com/microsoft/apm/issues/6609).
- **World:** an org policy repo with `manifest.require_explicit_targets: true` and
  `compilation.target.allow: [copilot, claude, cursor, codex]` (reference/policy-schema.md:250-263). A
  git-fixture package `acme/skills` (v1, v2) carrying one skill and one `applyTo: "**"` instruction.
  A's HOME has a Claude harness.
- **Sequence (Y, one HOME):**
  1. `apm init -y`: unattended, it records no targets (P-LAW-outcome.init_asks_never_guesses).
  2. `apm install acme/skills#v1 --target claude`: the pre-1.0 iFood way.
  3. `apm targets add claude`, `apm install`, commit. The team has declared claude and committed
     `.claude/`.
  4. Rewrite apm.yml with the singular `target: claude` (legacy). `apm targets add copilot` folds it
     into a list (reference/cli/targets.md "Subcommands"). `apm targets remove copilot`.
  5. Edit one committed `.claude/` skill file. `apm targets remove claude` writes `targets: []`: it
     deletes the unchanged team files, keeps the edited one and names it once, and the lock keeps the
     dependency. Commit. (Seeds 5, 6, 7 class.)
  6. Clone `../bob` and run `apm install` there. The personal claude deploy is named on the
     `Targets:` line, the `.git/info/exclude` block is written, and the lock bytes are unchanged
     (P-LAW-team.lock_follows_team_intent_only).
  7. `apm compile`, run twice from two clones. `AGENTS.md` bytes are identical whoever compiled
     (iFood #3115 problem 1; P-LAW-idempotency.byte_stable).
  8. The BOT clone (CI=true) runs `apm update --yes acme/skills`. The lock moves to v2, it prints
     `Targets: none, the team commits no harness files`, and writes no harness file. Commit.
  9. A runs `git pull` and `apm install`. The personal copies move to v2, and a personal file A edited
     is kept and named.
  10. The CI clone runs `apm install --frozen && apm audit --ci --policy org -f sarif`, green.
      `require_explicit_targets` accepts `[]`.
  11. Legacy null: in a scratch repo whose apm.yml has `target: null`, `apm targets remove claude`
      exits 2 and leaves apm.yml byte-identical (seed 7; Law C).
  12. `apm uninstall acme/skills`. The personal outputs and the lock entry go. B's next
      `apm install` retires B's copies.
  13. `apm audit --ci`, green.
- **Scope additions (VER, 21:50):**
  - Three AGENTS.md asserts from a DevX review of #3115: `AGENTS.md` is byte-identical whoever
    compiles; it is committable under `targets: []`; CI catches a stale one.
  - Daniel's hand-written `AGENTS.md` ownership variant, run in two worlds: with no markers, and with
    `managed_section` markers. No actor or command ever rewrites or removes the hand-written text
    (Law A). The managed block is deterministic whoever compiles. The stale check flags only
    APM-owned content.
- **Actors and faults:** A, B, BOT and CI as clones. The S companion (TeamWorld) runs B with a cursor
  HOME and the BOT with an empty HOME. U saves apm.yml during step 5 (seed 5, Law B, from NEW-8).
  KILL in step 5's migration (from NEW-9; test_team_empty.py:677 already covers an interrupted
  migration).
- **Promises:** I1, I3, I5, I7, I8, I9. P-LAW-team.lock_follows_team_intent_only,
  team.harness_receives, routing.authorized_targets_only, ownership.preserve_unowned (Law A),
  outcome.status_matches_state (seed 6 false success), outcome.init_asks_never_guesses,
  idempotency.byte_stable, team.noop_edit_keeps_declaration (seed 7). Law C.
- **Oracles:** O5, O6, O8a (every printed hint), O9, O4, O3. Team oracles on the S companion.
- **OS:** Linux, macOS, Windows. **Score:** 3 x 3 = 9. **Rock:** R2 (also R1, R8, R9).
- **Existing coverage:** 29 scenario functions in test_team_empty.py, plus test_team_ci.py and
  test_team_lock.py:121. No journey.
- **Instrument:** Y (new consumer journey J34) plus an S companion for the B, BOT and CI HOMEs.

### Rank 2. NEW-8, GATING G2. R9 concurrent-edit seams across commands (Law B)
- **Persona:** every persona. Evidence: real bugs #6664 and #6613 step D (seeds 5 and 9).
  `post-checkout` hooks run `apm install` unattended ([#5955](https://github.com/microsoft/apm/issues/5955)).
  Coding agents run `apm` while the developer edits (inferred).
- **Matrix (S, using S2's seam API):**
  - command: install `<pkg>`, `update`, `uninstall`, `targets remove` (team), `targets remove --local`,
    `approve`, `deny`
  - phase: after resolve, after the deploy write, before the deferred lock commit, after the lock
    commit and before the manifest publish
  - actor write U: an apm.yml save (a dependency added, a comment edited), a kept edited file, a
    user-added MCP entry (`.mcp.json`, `~/.claude.json`), a consent change (an approval removed from
    apm.yml)
  - outcome: success, or an injected failure (`APM_TEST_FAIL_PHASE`, seam.py:12-14)
- **Run size:** pairwise (covering array) for the PR smoke, about 36 cells. The full product, about
  224 cells, runs nightly.
- **Promises:** Law B (I7 reference = before + actor writes), P-LAW-transaction.failed_command_preserves_state,
  transaction.failed_command_keeps_concurrent_user_edit, Law A on MCP entries (#6655), I1 and I7.
- **Seeds red:** #6664, #6613 step D, #6840 (with Law C).
- **OS:** Linux, macOS, Windows. Windows needs no SIGKILL, and editor file locks differ there
  ([#3386](https://github.com/microsoft/apm/issues/3386)). **Score:** 3 x 3 = 9. **Rock:** R9.
- **Existing coverage:** test_concurrency.py covers APM vs APM only (lifecycle lock), and
  test_team_empty.py:612-629 covers failed commits. No user-vs-APM cell.
- **Instrument:** S (seam matrix), plus one Y step in NEW-1 that runs the printed recovery after a
  conflicting save.

### Rank 3. NEW-2, GATING G3. Empty team x `apm update` (developer, bot and preview)
- **Persona:** P2 with P7. Evidence: 6 bot reporters (dossier B13), the J26 and J33 shapes, and the
  t5a step F seed (row 8, update JSON preview widening).
- **Sequence:**
  1. The committed team (`targets: []`, lock at v1) runs `apm outdated`.
  2. The BOT clone (CI=true) runs `apm update --dry-run --format json acme/skills`. The preview
     selects only acme/skills (seed 8).
  3. BOT: `apm update --yes acme/skills`. The lock moves and apm.yml is unchanged. "Targets: none".
     No harness file. Commit.
  4. A (personal claude) runs `git pull` and `apm install`. The v2 personal copies land, A's edited
     personal file is kept and named, and the lock is byte-identical.
  5. A runs `apm update --yes` with the personal harness active. The lock never records claude
     (P-LAW-team.lock_follows_team_intent_only), and only team intent changes it.
  6. B drops `acme/notes` from apm.yml and commits. A runs `git pull` and `apm update --yes`. A's
     personal notes outputs retire, and the edited one is kept.
  7. A dependency that itself declares `targets: []` updates like an undeclared one
     (test_team_empty.py:293).
  8. CI: `apm install --frozen && apm audit --ci`.
- **Actors and faults:** A, B, BOT and CI. U saves apm.yml during step 5, and KILL in step 5 (both
  from NEW-8 and NEW-9).
- **Promises:** I1, I2, I3, I5, I7. P-LAW-team.lock_follows_team_intent_only,
  routing.authorized_targets_only, ownership.preserve_unowned, outcome.status_matches_state,
  outcome.printed_remedy_converges.
- **OS:** 3 OS. **Score:** 3 x 3 = 9. **Rock:** R2.
- **Existing coverage:** test_team_empty.py:163 (an update outside git only); J26 and J33 cover a
  declared team only.
- **Instrument:** Y (J35) plus an S companion for A, B and BOT HOMEs.

### Rank 4. NEW-3, GATING G4. Personal overlay x `apm uninstall`, with a teammate pull
- **Persona:** P4. Evidence: 7 overlay askers (D1 P4), the uninstall leftovers ask
  ([#1483](https://github.com/microsoft/apm/issues/1483)), and seeds 3, 4 and 14 (Law A class).
- **Sequence:**
  1. The team declares `targets: [copilot]` with `acme/review` and `acme/notes`.
  2. A runs `apm targets add claude --local` and `apm install`. The personal claude copies land.
  3. A edits a personal file, `.claude/skills/review/SKILL.md`.
  4. B runs `apm uninstall acme/notes`, commits and pushes.
  5. A runs `git pull` and `apm install`. A's personal notes outputs retire. The team copies of
     notes were already removed by the pull, and nothing tracked is touched.
  6. A runs `apm uninstall acme/review`. This removes the team copilot outputs (as a git change) and
     the personal claude outputs, keeps the edited one and names it once, shrinks the exclude block
     and drops the lock entry.
  7. A shared root: a team on `agent-skills` with a personal `pi` that both read `.agents/skills`.
     Uninstall never deletes the team-tracked shared file (seeds 3 and 4).
  8. CI: `apm audit --ci`. `apm list` shows no personal rows.
- **Actors and faults:** A, B and CI. KILL in step 6 (NEW-9). U edits the kept file during step 6
  (NEW-8).
- **Promises:** Law A (P-LAW-ownership.preserve_unowned), I1, I5, I7, I9.
  P-LAW-marking.claims_mark_exact_files, outcome.status_matches_state.
- **OS:** 3 OS. **Score:** 3 x 3 = 9 (likelihood inferred: everyone with an overlay eventually
  uninstalls). **Rock:** R1 (overlay x uninstall cell), with Law A.
- **Existing coverage:** scenarios test_team_overlay.py:1745 and :2406, and
  test_personal_overlay_safety_matrix.py:53-55 (uninstall x {declared, inferred, emptied}). No
  journey, no pull.
- **Instrument:** Y (J36) plus a TeamWorld S for B.

### Rank 5. NEW-7, GATING G5. CONSENT-COVERS-DEPLOY: executables from a real git fixture (R4)
- **Persona:** P1 with P8 and P7. Evidence: iFood trust prompt
  ([#6802](https://github.com/microsoft/apm/issues/6802)), mattridley
  ([disc. 5979](https://github.com/microsoft/apm/discussions/5979)), the docs workflow
  (consumer/approve-executables.mdx:47-170), and seeds 11, 12 and 13 (all security).
- **World:** the git fixture `acme/agent-kit` at v1.0 ships a hook file, a stdio MCP server, a Claude
  plugin `bin/` and a skill with `bin/`. A variant has `.apm/skills` as a symlink. The project
  declares `executables: {}`, `targets: [claude, copilot]`.
- **Sequence:**
  1. Non-interactive `apm install acme/agent-kit#v1.0` parks all four kinds and prints the approve
     command. CCD: deployed executables are none; disclosed covers all four.
  2. `apm approve --pending` lists exactly the disclosed set, skill `bin/` included (seeds 12 and 13),
     and writes nothing.
  3. `apm approve acme/agent-kit` pins the fingerprints in apm.yml. `apm install` deploys. CCD:
     deployed is within disclosed and approved.
  4. Upstream v1.1 changes the hook script and adds an MCP server. `apm update --yes` re-parks the
     changed hook and the new server and keeps the unchanged ones.
  5. Declare the package through two marketplace aliases (the J07:8 shape). `apm deny` under one alias
     removes its executables under every alias. Re-approving the other alias never resurrects the
     denied pin (seed 11).
  6. B approves in apm.yml and pushes. A runs `git pull` and `apm install`, which deploys exactly B's
     approved set.
  7. `apm approve --user` for the MCP server, then `apm audit --ci`: audit ignores the personal
     approval (consumer/approve-executables.mdx:165) and fails.
  8. Plant a forged `.plugin-skill-sources.json`. `apm install` still discloses and parks the skill
     `bin/` (seed 12).
  9. `apm deny acme/agent-kit` and `apm install --frozen`: the deployed executables are removed.
  10. `apm policy explain acme/agent-kit` names the deciding layer.
- **Actors and faults:** A, B and CI. The S2 actor changes consent while the question is open: an
  approval is removed from apm.yml between the prompt and the answer (hold-criteria R4 (b)). The
  interactive TTY prompt variant is not driveable from yaml (#6940 one interactivity owner) and goes
  in the T table.
- **Promises:** CCD (every deployed executable is in disclosed AND approved, judged after every
  install step). P-OWN-executable-item-admission, executable-trust-fingerprint, trust-policy-outcome.
  P-LAW-transaction.refusal_runs_no_user_script. I4 (gate monotonicity), I7. Law C on refused
  installs.
- **OS:** 3 OS (the plugin `bin/` is Claude-only, reference/policy-schema.md:629-633).
  **Score:** 2 x 3 = 6, ranked up because R4 is WEAK and the impact is security. **Rock:** R4.
- **Existing coverage:** E02 (nightly; steps declare, approve, deny, policy explain; no update, alias,
  pull or forged receipt), unit test_executables.py, test_user_scope.py:137-199.
- **Instrument:** T (a CCD table over CONSENT_IDENTITY {plain, versioned alias, content-bound}) plus
  Y (extend E02 to E07, or a new E07; E02 stays untouched).

### Rank 6. NEW-5, GATING G6. User scope (`-g`) x a user target change, with MCP, and project isolation
- **Persona:** P5. Evidence: jankrloz ([#5955](https://github.com/microsoft/apm/issues/5955)), lkshrk
  (servers deleting each other across claude and codex,
  [#2606](https://github.com/microsoft/apm/issues/2606)), 6 MCP x `-g` reporters (dossier B8).
- **Fact:** `apm targets add/remove` has no `-g` option (src/apm_cli/commands/targets.py:264,276 on
  t5a). A user-scope target change is an edit of `~/.apm/apm.yml` followed by `install -g`.
- **Sequence:**
  1. Write `~/.apm/apm.yml` with `targets: [claude]`. `apm install -g acme/skills`.
  2. `apm install -g --mcp fetch -- npx -y @modelcontextprotocol/server-fetch` (J10:2 shape).
  3. The user adds their own entry `my-srv` to `~/.claude.json`.
  4. Add codex to the user targets. `apm install -g` deploys the codex skills and the codex MCP
     entry, and the claude bytes are unchanged.
  5. Edit one `~/.claude/skills` file. Remove claude from the user targets and run `apm install -g`.
     The claude files retire, the edited one is kept and named, APM's claude MCP entry is removed and
     `my-srv` is kept (Law A on MCP, #6655 class).
  6. `apm compile -g` converges.
  7. In a project, `apm targets add cursor` and `apm targets remove cursor`. User scope is
     byte-identical (I5).
  8. `targets: []` in `~/.apm/apm.yml` is a parse error and writes nothing (t5a manifest-schema; Law
     C).
  9. `apm uninstall -g acme/skills`, then `apm deps list -g`.
- **Actors and faults:** A only. U edits `~/.claude.json` during step 5 (NEW-8). KILL in step 5
  (NEW-9).
- **Promises:** I5, I1, I7. P-LAW-ownership.preserve_unowned, transaction.previous_user_state_kept,
  routing.authorized_targets_only. Law A (MCP entries) and Law C.
- **OS:** 3 OS. **Score:** 2 x 3 = 6. **Rock:** R8 (with R3).
- **Existing coverage:** test_user_scope.py:236-255 (a target change at user scope), J10, J31. No
  journey changes user targets or checks isolation from a project `targets` edit.
- **Instrument:** Y (J37).

### Rank 7. NEW-6, GATING G7. Org policy and admin policy x `targets add/remove`: refusals write nothing
- **Persona:** P1 with P2. Evidence: iFood's policy chain ([#5992](https://github.com/microsoft/apm/issues/5992)),
  explicit-targets governance (4 reporters, dossier B5), admin policy docs
  (enterprise/apm-policy.mdx:235-260).
- **World:** the org policy has `compilation.target.allow: [copilot, claude]`,
  `compilation.target.enforce: copilot` and `manifest.require_explicit_targets: true`. An admin
  machine policy with `required: true` sits at the OS path (Windows `%ProgramData%\apm\policy.yml`).
- **Sequence:**
  1. `apm policy status --check --json`.
  2. `apm targets add cursor` SUCCEEDS: it edits apm.yml, or saves the personal choice with `--local`.
     The docs make no refusal claim (J4 verified at 22:02). The next install or `audit --ci` is the
     gate, and Law C applies to that refused install.
     SUSPECT 3 (sent to QL): when `enforce` is set, `allow` is never checked
     (policy_checks.py:954, `if enforce ... elif allow`), so a disallowed cursor deploys under
     `block` and `audit --ci` passes. It reproduces on v0.42.0, main and the train.
  3. `apm targets add cursor --local` is refused like a team target
     (test_personal_overlay_safety_matrix.py:385), and no personal choice is saved.
  4. `apm install --target cursor` is refused before any write.
  5. `apm targets add claude`, then `apm install`. claude deploys.
  6. `apm targets remove copilot` while `target.enforce: copilot` is set. The outcome must be the
     documented one at install and in `audit --ci` (OPEN QUESTION for W-SPEC: the docs do not state
     how `enforce` meets an empty team, reference/policy-schema.md:251).
  7. `apm targets remove claude` (the last harness) writes `targets: []`. The documented outcome of
     `enforce` with `[]` must hold, without a crash or a silent pass (same open question).
  8. `apm audit --ci --policy org -f sarif`.
  9. `apm install --no-policy` is refused under the admin `required: true` and names the file.
  10. `apm policy explain`.
- **Actors and faults:** A and CI. Policy fetch failure (`fetch_failure: block`, the E01:6 shape) during
  step 5.
- **Promises:** Law C, I4, I7, I8. P-LAW-outcome.local_refusal_before_network,
  routing.authorized_targets_only, P-OWN-policy-outcome-routing, effective-install-target-selection.
- **OS:** 3 OS (the admin policy path differs per OS). **Score:** 2 x 3 = 6. **Rock:** R8 (with R2;
  Law C feeds R9 (c)).
- **Existing coverage:** test_personal_overlay_safety_matrix.py:362-385 (denied targets refused),
  security/test_admin_policy_file.py, test_admin_policy_layers.py. E01 has no targets step.
- **Instrument:** Y (E08) plus T rows for the refusal snapshot.

### Rank 8. NEW-9, GATING G8. R9 kill points for the commands that have none
- **Persona:** every persona. Evidence: J32 and #6383 (the commit-point class), and 104 ledger rows on
  crash, interrupt or concurrency (D1 section 6.4).
- **New kill scenarios** (crash/kill_points.py, today 10 rows over 4 scenarios at :39-48):
  - `targets-remove-last` (the empty-team migration): DeployJournal and ManifestJournal phases
  - `uninstall-with-overlay`: personal retire plus team retire
  - `update-with-overlay`
  - `approve` (an apm.yml write)
  - `targets-add-local` (the overlay record, harness-overlay.json)
  - each gets a pre-commit and a post-commit seam
- **Oracle:** a rerun converges to the control world (seam.py:1-15).
  P-LAW-transaction.committed_command_finishes, transaction.failed_command_preserves_state, I1, I7.
- **OS:** Linux and macOS (POSIX only, test_kill_points.py:26). **Score:** 2 x 3 = 6. **Rock:** R9.
- **Existing coverage:** J32 (install only), test_team_empty.py:677 (an interrupted migration, one
  cell).
- **Instrument:** K, plus J32 gaining one `targets remove` kill step (Y).

### Rank 9. NEW-4, GATING G9. Personal overlay x `apm prune` after a teammate removes a dependency
- **Persona:** P4. Evidence: [#3188](https://github.com/microsoft/apm/issues/3188) (rrazvd: files of
  a dependency removed upstream are orphaned after `git pull`, and audit, install and prune all miss
  them), [#3015](https://github.com/microsoft/apm/issues/3015), [#2067](https://github.com/microsoft/apm/issues/2067).
- **Sequence:**
  1. The team declares `targets: [claude]` with `acme/review` and `acme/notes`.
  2. A runs `apm targets add cursor --local` and `apm install`, then edits a personal notes file.
  3. B removes `acme/notes` from apm.yml by hand (no `apm uninstall`), runs `apm install`, commits and
     pushes.
  4. A runs `git pull` (no install).
  5. `apm prune --dry-run` names the apm_modules entry and the personal notes outputs, and writes
     nothing.
  6. `apm prune` removes them, keeps the edited personal file and names it once, and never deletes a
     file git tracks.
  7. `apm install` converges and writes nothing (I2).
  8. `apm audit --ci`, green.
- **Actors and faults:** A, B and CI. U edits the personal file during step 6 (NEW-8).
- **Promises:** Law A, I1, I2, I5, I7. P-LAW-ownership.preserve_unowned, outcome.status_matches_state.
- **OS:** 3 OS. **Score:** 2 x 3 = 6. **Rock:** R1 (overlay x prune cell).
- **Existing coverage:** none. No cell runs prune with a personal harness (D1 section 5 row 10).
- **Instrument:** Y (J38) plus a TeamWorld S.

### Rank 10. NEW-11, GATING G10 (recommended; first to drop). A declared team switches harnesses, with teammates
- **Persona:** P3. Evidence: shajz (69 repos commit deployed files,
  [#5343](https://github.com/microsoft/apm/issues/5343)), rcollette, qjustfeelitp. This is the
  most-repeated declared-team shape.
- **Sequence:**
  1. The team declares `targets: [claude, copilot]` and commits the deployed files.
  2. B edits a committed `.claude/` skill file and commits it (a team-owned edit).
  3. A runs `apm targets add cursor`: a one-line apm.yml diff. `apm install` deploys cursor.
  4. A runs `apm targets remove claude`. The unchanged claude files are deleted as a git change, B's
     committed edit is kept and named, and the merge hooks are disabled (J09:6-8 shape).
  5. B runs `git pull` and `apm install`. Nothing is re-created, and B's personal cursor (if any)
     moves to team-owned without duplicate writes.
  6. CI: `apm install --frozen && apm audit --ci`. The PR diff contains only the expected paths (O9).
- **Actors and faults:** A, B and CI. KILL and U in step 4 (shared with NEW-8 and NEW-9).
- **Promises:** Law A, I1, I3, I7. P-LAW-ownership.preserve_unowned, team.lock_follows_team_intent_only,
  outcome.status_matches_state.
- **OS:** 3 OS. **Score:** 3 x 3 = 9 (a WEAK rock only by adjacency, so it ranks below the required
  cells). **Rock:** R1 (with R2, because it is the same `targets remove` code path as the empty-team
  migration).
- **Existing coverage:** J09:2-8 (it edits `targets:` by hand except in step 7),
  test_team_targets_cli.py:63-145. No teammate edit, no pull.
- **Instrument:** Y (extend J09 with steps 9-13; no new id).

### Backlog (ranks 11-24): see section 4.

## 3. TAG-GATING SUBSET (ACCEPTED by Daniel as the 1.0 tag gate on 3 OS; VER 23:45)

Daniel also decided the stale-AGENTS.md question (T12, #6981): `apm compile --check` runs inside
`apm audit --ci` and judges only APM-owned content. A stale managed block fails, with a
converging compile remedy; a hand edit outside the block never fails. G1 asserts both.

| G | Journey | Required by | Rock | Instrument | OS | New cost (CI, rough) | Proposed owner (plan S6/S8) |
|---|---|---|---|---|---|---|---|
| G1 | NEW-1 R2a composed empty-team lifecycle (J34) | QL R2(a), VER | R2 | Y + S | 3 | Y 13 steps: Lin 35s, mac 50s, Win 85s; S about 60s Lin | J (fd935838) |
| G2 | NEW-8 concurrent-edit seams (Law B) | QL R9(a)(b) | R9 | S matrix | 3 | PR pairwise about 36 cells x 5s = 3 min Lin; nightly 224 cells about 19 min Lin, x2 per extra OS on the windows_compat subset | E2 (bc0f9e00, owns S2) |
| G3 | NEW-2 empty team x update (J35) | empty cell 1 | R2 | Y + S | 3 | Y 8 steps: Lin 20s, mac 30s, Win 50s; S 30s | J |
| G4 | NEW-3 overlay x uninstall (J36) | empty cell 2 | R1, Law A | Y + S | 3 | Y 8 steps: Lin 20s, mac 30s, Win 50s; S 30s | L3207 |
| G5 | NEW-7 CONSENT-COVERS-DEPLOY (T + E07) | QL R4(a) | R4 | T + Y | 3 | T about 3 identities x 4 kinds = 12 rows x 4s = 50s Lin; Y 10 steps: Lin 25s, mac 35s, Win 60s | C2 (ba7e58cc, owns S5) |
| G6 | NEW-5 `-g` x user targets (J37) | empty cell 4 | R8, R3 | Y | 3 | 9 steps: Lin 20s, mac 30s, Win 50s | F1b |
| G7 | NEW-6 policy/admin x targets (E08) | empty cell 5 | R8, R2, Law C | Y + T | 3 | 10 steps: Lin 25s, mac 35s, Win 60s; T 6 refusal rows 25s | W-SPEC |
| G8 | NEW-9 kill points for targets remove, uninstall, update, approve, add --local | QL R9(a) | R9 | K (+ 1 Y step in J32) | Linux, macOS | 5 scenarios x about 3 phases x 2 sides = 30 cells x 8s = 4 min Lin (nightly); PR smoke 4 cells about 30s | E3 or N1 (PGM seats) |
| G9 | NEW-4 overlay x prune (J38) | empty cell 3 | R1, Law A | Y + S | 3 | 8 steps: Lin 20s, mac 30s, Win 50s; S 30s | P |
| G10 | NEW-11 declared team harness switch (J09 + steps 9-13) | recommended | R1, R2 | Y | 3 | +5 steps: Lin 12s, mac 18s, Win 30s | F3 or e3d50ba6 |

**Cost basis:** run 50122936477 (lifecycle-journeys.yml, 18:11Z). J10 ran 17 steps in 19.6s on Linux,
46.7s on Windows and 27.1s on macOS, which is about 1.2, 2.7 and 1.6 s per step. J03 took 29.7s,
46.3s and 53.7s; its audit steps are heavier. I used about 2.5s, 3.5s and 6s per step, plus git clone
overhead for the team journeys. Totals for Y work, over all 10 rows: about 3 min Linux, 4.5 min macOS
and 7.5 min Windows. These journeys run in parallel at `-n 2`, so the job wall time grows by about
half of that. S, K and T total about 5 min Linux on the PR smoke and about 25 min Linux nightly. All
figures are (inferred) estimates for the step-4 SHA to replace with measured `--durations`.

**What this subset proves, per QL criterion:**
- R2 (a): G1. R2 (b), the generator TEAM_SHAPE axis, is S4 and not a journey. G1 and G3 give it
  composed witnesses. R2 (c), seeds 5, 6 and 7: G1 steps 5 and 11 go red at the pre-fix SHAs from
  the journey alone (to confirm in S7).
- R4 (a): G5, judged after every install step. R4 (b), the CONSENT_IDENTITY axis, is in G5's T table.
  The actor in R4 (b) is S2's seam. R4 (c), seeds 11, 12 and 13: G5 steps 5, 8 and the symlinked
  variant.
- R9 (a): G2 (seams) and G8 (kills). R9 (b): G2's I7 reference. R9 (c), Law C: the refusal steps of
  G1 (11), G6 (8), G7 (2, 3, 4, 9) and G5 (7). R9 (d), seeds #6664, #6613 and #6840: G2.
- The five empty cells: G3, G4, G9, G6 and G7.
- New R9 seed (21:36, from the TS engineer d42679dd, generator team-shape axis at
  ver/team-shape-axis 5f44bb8f): an explicit team runs `apm uninstall ./packages/lint` and its
  lockfile commit fails (ENOSPC). The command exits 1 but leaves apm.yml edited and
  `.agents/skills/lint/SKILL.md` deleted. That breaks
  P-LAW-transaction.failed_command_preserves_state. It reproduces on main db36bd5b and on the train
  at 1dec6299. Filed as #6966, which also covers `prune` (repro on v0.42.0). TS rows ts-56655252dd and ts-82d5f3b379 are bound by a strict KnownFailure #6966, and G9 should hit it too. G2 (FAULT=lock-write
  x uninstall) and G8 (an `uninstall` kill scenario) must both go red on it, so add it to S7 as a
  seed row.

**Gaps the subset leaves open (stated, not hidden):**
- The admin machine policy needs root-owned files on the CI runner. (inferred) It may need a
  `platform_sensitive` cell and not Y on hosted Windows. W-SPEC to check before step 3.
- RESOLVED 21:59 (QL ruling B): a declared `[]` FAILS `enforce` in `audit --ci` and in install
  under `block`, naming `apm targets add <enforced>`. An undeclared selection passes. A personal
  harness is judged by `allow` only. G7 steps 6 and 7 pin outcome B under a strict KnownFailure until
  the fix (policy_checks.py:946, overlay_services.py:99) lands. W-SPEC adds one sentence at
  policy-schema.md:251.
- A yaml journey cannot give each actor its own HOME (section 1), so every multi-HOME assertion lives
  in the S companions.

## 4. Ranked 1.0.x backlog (not tag-gating)

| Rank | Id | Persona | Scenario (command sequence, short) | Actors/faults | Promises | OS | Score | Rock | Existing | Instr. | Owner (proposed) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 11 | NEW-10 | P1 + P2 + P7 | Enterprise composed day: policy `extends` chain (company -> BU -> team, [#5992](https://github.com/microsoft/apm/issues/5992)) + `executables` require + `targets: []` + `audit --ci -f sarif` + `policy explain` | A, B, CI | Law C, CCD, I4, I7 | 3 | 3x3=9 | R2, R4, R8 | E01 + E02 in parts | Y | W-SPEC |
| 12 | NEW-18 | P2 | Upgrade from 0.42 (no `targets:`, per-developer `--target`, committed AGENTS.md) to 1.0 `targets: []` with the old binary's lock and receipts (#6609 T13 seamless upgrade) | A, B on mixed versions | P-LAW-upgrade.previous_release_state_accepted, Law A | 3 | 3x3=9 | R2 | tests/lifecycle/upgrade, J15:7-9 | S (upgrade harness) | J |
| 13 | NEW-24 | P2 + P7 | Mixed-version team: B on 0.42 meets `targets: []` and refuses before writing anything (t5a manifest-schema: "older releases refuse it before writing anything") | B old, A new | Law C, I8 | 3 | 3x2=6 | R2 | J27 (declared only) | S (upgrade) | J |
| 14 | NEW-13 | P10 + P7 | Cross-OS frozen: a lock written by a Windows developer (CRLF, `core.autocrlf=true`) with a personal harness; Linux CI `--frozen` + `audit --ci`; macOS teammate ([#3270](https://github.com/microsoft/apm/issues/3270), [#2971](https://github.com/microsoft/apm/issues/2971)) | A Win, CI Lin | I3, P-LAW-portability.byte_deterministic | 3 | 3x2=6 | - | test_platform.py, 3-OS journeys | S | F3 |
| 15 | NEW-15 | P4 + P3 | MCP team + personal harness + user-added entries: `--mcp` to a non-team harness is refused or personal; `targets remove` and `uninstall` keep user entries ([#6655](https://github.com/microsoft/apm/issues/6655) class) | A, U | Law A on MCP, I7 | 3 | 2x3=6 | R3 | J06, test_team_overlay_mcp.py, collision tests | Y | f0c6b741 |
| 16 | NEW-17 | P8 -> P1 | A producer ships hooks + `bin/` via `apm plugin init`, `apm pack`, `apm marketplace` publish; the consumer installs from the marketplace: parked, approve, update re-parks (seeds 12 and 13 on the producer side) | producer, consumer | CCD | 3 | 2x3=6 | R4 | P03, P04, test_pack_parked_executables.py | Y | C2 |
| 17 | NEW-20 | P5 + P1 | `-g` governed: `apm config set policy-source`; a `-g` MCP install denied by admin and org policy writes nothing under HOME or APM_HOME (#6924 shape) | A | Law C, I5 | 3 | 2x3=6 | R8 | J10:16-17, security/test_admin_policy_*.py | Y | F1b |
| 18 | NEW-21 | P2 + P10 | Unattended bootstrap: a `post-checkout` hook runs `apm install` in a fresh worktree with only AGENTS.md and a HOME harness ([#5955](https://github.com/microsoft/apm/issues/5955)), on Windows | hook, U | outcome.unattended_commands_never_prompt, Law B | 3 | 2x2=4 | R2, R9 | test_team_overlay.py:919-950 (worktrees) | Y | L3207 |
| 19 | NEW-12 | P6 | Registry-only + empty team + bundle air-gap: `PROXY_REGISTRY_ONLY=1` install, update, offline `--frozen`; policy fetch still direct ([#5988](https://github.com/microsoft/apm/issues/5988)) | A, CI | I4 (egress O12) | 3 | 2x2=4 | R6 | E03, E06 | Y | N1 |
| 20 | NEW-16 | P9 | Monorepo: run from a subfolder (#6932), local path packages, directory `AGENTS.md`, overlay exclude in a worktree | A | I1, I5 | 3 | 2x2=4 | - | test_engine_parity_subdirectory.py, J30 | Y | e3d50ba6 |
| 21 | NEW-23 | P7 + P8 | apm-action / gh-aw: `apm pack --target copilot` in CI on a `targets: []` repo (apm-action README:115-128) | CI | routing.authorized_targets_only | 3 | 2x2=4 | R2 | test_team_ci.py:312 (pack never ships personal) | S | N3 |
| 22 | NEW-14 | P4 | Personal profile x team update and uninstall (J28 + update): a team bump of a skill the profile shadows | A | Law A, I7 | 3 | 1x2=2 | R1 | J28 | Y | P |
| 23 | NEW-22 | P3 | Hooks-heavy team: a user-edited merged `settings.json` + `targets remove` + reinstall (J09:6-8, test_team_empty.py:490-534) | A, U | Law A, Law B | 3 | 2x2=4 | R2 | J09:6-8 | extend J09 | J |
| 24 | NEW-19 | P10 | Windows: the editor holds a skill file open (WinError 32) during update ([#3386](https://github.com/microsoft/apm/issues/3386)); fold into G2 on Windows | U | Law B | Win | 2x2=4 | R9 | none | S (fold into G2) | E2 |

**Cheap multiplier (proposal, for S4 or 1.0.x):** journeys already replay per harness through
`harness_variants` (test_journeys.py:114-115, :2720). A `team_shape_variants` block with the values
{declared, `[]`, omitted, legacy `target:`} would replay J02, J03, J07 and J26 against every team
shape for little authoring cost. That is the yaml twin of the generator's TEAM_SHAPE axis
(hold-criteria R2 (b)). (inferred) The cost is about +4 journeys x 3 shapes per OS, nightly only.

## 5. Every existing journey: persona, rocks, gaps (t5a index.yaml, 33)

| Id | Title | Persona | 1.0 features it touches | Rocks | Gap flag for 1.0 (-> new id) |
|---|---|---|---|---|---|
| J01 | First run | P1/P3 | init targets, install | R1 | no empty-team variant (-> team_shape_variants) |
| J02 | Team onboarding from a committed lock | P3, P7 | frozen, audit | R1 | no personal harness, no `[]` (-> NEW-1, variants) |
| J03 | CI gate | P7 | frozen, audit --ci, remediation | R2 by variant | no `[]`, no policy `require_explicit_targets` (-> NEW-1 step 10) |
| J04 | Skill from a bundle | P5 | --skill select | - | - |
| J05 | Marketplace plugin | P8 consumer | marketplace, plugin | R4 adj. | no executables consent (-> NEW-17) |
| J06 | MCP server | P3 | MCP | R3 | no personal harness, no user entries (-> NEW-15) |
| J07 | Update and upgrade | P3, P5 | update, `-g` aliases | R2 adj. | no `[]` update (-> NEW-2) |
| J08 | Uninstall and cleanup | P3 | uninstall, prune | R1 | no overlay (-> NEW-3, NEW-4) |
| J09 | Switch or add a harness | P3 | targets edit, `targets remove`, hooks | R1, R2 | hand edits; no teammate (-> NEW-11) |
| J10 | Global setup | P5 | `-g`, MCP, policy-source, compile -g | R8 | no user target change (-> NEW-5) |
| J11 | Deploy a bundle | P6, P7 | bundle | R6 | - |
| J12 | Local edit, drift, recovery | P3 | audit, export-patch, profile | R1 | - |
| J13 | Run scripts | - | experimental | - | - |
| J14 | Diagnose and inspect | all | doctor, deps, list | - | - |
| J15 | Adopt and migrate | P2, P4 | init --discover, legacy lock, `--local` | R1, R2 | no `[]` migration (-> NEW-1, NEW-18) |
| J26 | Update bot on a newer lockfile | P7 | update, bot clones | R2 adj. | no `[]` (-> NEW-2) |
| J27 | Mixed-version team | P3 | compat | R2 adj. | no `[]` refusal (-> NEW-24) |
| J28 | Personal skill selection (profile) | P4 | profile save, apply, reset | R1 | no team update (-> NEW-14). NOT the harness overlay (board correction) |
| J29 | Upgrade and roll back | P3 | update, rollback | R9 adj. | - |
| J30 | Local graph repair | P9 | local deps | - | - |
| J31 | MCP argument at user scope | P5 | `-g` MCP | R3, R8 | - |
| J32 | Interrupted install | all | kill, journal | R9 | install only (-> NEW-9 adds `targets remove`) |
| J33 | JSON update preview | P7 | update JSON | R2 adj. | no `[]` (-> NEW-2 step 2) |
| P01 | Create and release | P8 | init, pack | - | - |
| P02 | Pack and release from CI | P8, P7 | pack gates | - | - |
| P03 | Plugin and marketplace | P8 | plugin, marketplace | R4 adj. | (-> NEW-17) |
| P04 | Hooks and lifecycle scripts | P8 | lifecycle trust | R4 | - |
| E01 | Org policy rollout | P1 | policy, audit --ci | R8 | no targets x policy (-> NEW-6) |
| E02 | Executables approvals | P1 | approve, deny | R4 | no CCD oracle, no update, alias or pull (-> NEW-7) |
| E03 | Proxy-only, air-gapped | P6 | registry-only | R6 | (-> NEW-12) |
| E04 | Private hosts | P1, P6 | GHE, ADO, GitLab | - | - |
| E05 | Audit evidence, SBOM | P1 | SARIF, SBOM | - | - |
| E06 | Private registry | P6 | registries (experimental) | R6 | - |

**Rock coverage after the subset (proposed):** R2 goes from no journey to G1 + G3 (+ G7, G10). R4
goes from E02 only to G5. R9 goes from J32 install-only to G2 + G8. R1 overlay fills its uninstall
and prune cells (G4, G9). R8 gets `-g` x targets and policy x targets (G6, G7).

## 6. Decisions I took (defaults; VER or QL can overrule)

1. **10 gating journeys, not 12.** NEW-10 (the enterprise composed day) and NEW-18 (upgrade from
   0.42) are high scores, but they compose pieces that G1, G5 and G7 already prove. They are the
   first two backlog rows. If QL wants upgrade coverage on R2 before the tag, swap NEW-18 for G10.
2. **R2a and empty team x update are separate journeys** (G1, G3), matching plan S6 (J owns both).
   G1 has one update step; G3 has the update matrix.
3. **New Y ids continue the index:** J34-J38, E07 and E08. J09 and J32 are extended, not
   re-numbered. E02 stays as it is.
4. **The multi-HOME actors live in S companions,** because a yaml journey shares one HOME (inferred
   from J15:10-14). VL to confirm when signing.
5. **The seams run on 3 OS and the kills on POSIX.** Windows is covered for R9 through G2, not G8.
