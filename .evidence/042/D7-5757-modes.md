# D7: #5757 personal additions vs `apm list`, `apm audit`, `apm pack` today

Evidence unit D7 for #5757 (open, no scope; #6314 gives direction only).
Desk reading only.

- Source pin: microsoft/apm `743c2170736225e626225f2b04869e7342b3a547`.
- `src/...` paths are relative to `src/apm_cli/`; `tests/...` from repo root.
- "Predicts" marks a static-reading prediction. No command, test or binary
  was run.
- No command syntax or file-format proposal.

## 0. Cases covered

"Privately added" is read as the four shapes #5757 implies at the pin:

| Case | Shape |
|---|---|
| P1 | A skill a user drops into a harness folder APM does not record (e.g. `.claude/skills/mine/SKILL.md`, `.github/skills/mine/`), no lock row. |
| P2 | A file a user drops inside a folder APM deployed (e.g. `.claude/skills/<dep-skill>/notes.md`). |
| P3 | Either of the above, but gitignored. |
| P4 | Intent not in the project `apm.yml`: (a) a skill in `.apm/skills/` the user keeps local; (b) the user-scope manifest `~/.apm/apm.yml`; (c) any per-checkout personal profile or selection file. |

## 1. Profile surface at the pin (none produces data)

- Model has a layer `apm-profile` and a `Source.profile` field
  (`lens/model.py:24-33,61,102`).
- Nothing creates it: APM items get their source only from `_apm_source`,
  which yields `apm-project` (owner `team`) or `apm-user` (owner `you`) and
  never sets `profile` (`lens/apm_layers.py:797-805`). `grep apm-profile
  src/` hits only the model and the renderer.
- `profiles_applied` is a constant empty list in both producers:
  `lens/inventory.py:892` and `commands/list_cmd.py:88`; JSON echoes it at
  `lens/render.py:1322`.
- Renderer branches for profiles exist but are unreachable at the pin:
  source words `personal:<name>` (`render.py:144-146`), NAME match on
  `personal:` (`render.py:356`, `_profile_id` :374-380), package cell
  (`render.py:516-517`), header line from `profiles_applied`
  (`render.py:877`), filtered JSON (`render.py:1395`).
- No profile file, profile directory or selection record exists: `grep
  -rl "personal profile|profile_state|.apm/profiles"` over `src/` returns
  none. The only per-root "never shared" state is `.apm-local`
  (`core/deployment_ledger.py:97-98`), which holds installation receipts,
  not content selections.
- Published JSON schema already allows the layer and the field:
  `tests/lifecycle/list_contract/list.schema.json:93` (layer enum includes
  `apm-profile`), `:51` (`scopes_not_read.reason` enum `ci`).

## 2. `apm list`

Read paths: APM items come only from the lock and deployment ledger
(`lens/apm_layers.py:1-15,137-148,730-775`); everything else comes from
the harness reader records (`lens/readers/records.py`, scanned by
`lens/readers/__init__.py:189-247`). Join: `lens/inventory.py:172-220`.
Writes: none (law L12 `list.read_only`; scenario
`tests/lifecycle/scenarios/test_list_laws.py:86-162`).

| Case | Code path | What list reports (predicts) | Update or write? |
|---|---|---|---|
| P1 | reader scan `lens/readers/sources.py:541-612` (`_read_source`, `skill-dirs`) and `:615-638` (`_skill_observation`), item `lens/readers/__init__.py:282-315` | One row per copy under its folder; status `untracked`; package `no APM package`; JSON `source.layer` `unrecorded` (or `self-reported` when SKILL.md frontmatter carries a registered provenance key set, `sources.py:461-489,632-637`), `owner: "none"`, `tier: "reads"`, evidence `declared: "n/a"`, `content: "not-checked"`, per-copy `origin: "unknown"` (`render.py:534-539,1221-1293`). Counted in `summary.not_apm`. If the scope's lock is unreadable, the row becomes `layer: "not-checked"`, status `not checked` (`inventory.py:145-152,217-218`). | None. |
| P2 | APM folder walk `lens/apm_layers.py:577-615`; join drops any native observation at or under an APM path (`inventory.py:204-213`) | No separate row for the added file. The APM item that owns the folder turns `modified` with reason `files not in the install record` (`apm_layers.py:601-607`; `verdict.folder_content` `lens/verdict.py:49-60`). Hint: `Inspect the edit: apm view --file <path>` (`render.py:264-271`). | None. |
| P3 | No git or ignore lookup anywhere in `lens/` or `commands/list_cmd.py` (grep `gitignore` = 0 hits) | Same as P1/P2; gitignored and committed copies are indistinguishable. | None. |
| P4a | `.apm/` is not a reader root and not a ledger row until install deploys it | Not listed until deployed; after a project install the deployed copy is an APM item of the project's own package (`package_cell` -> `this project`, `render.py:521-522`). | None. |
| P4b | user scope read when not CI or with `-g` (`commands/list_cmd.py:53-59`) | `apm-user` layer, owner `you`, `declared_in` `~/.apm/apm.yml` (`apm_layers.py:783-805`). This is machine-wide, not per checkout. | None. |
| P4c | none (section 1) | Nothing: `profiles_applied: []`; no row ever carries `layer: "apm-profile"` or `source.profile`. | None. |

Further list facts relevant to #5757:

- CI: with any CI marker and no `-g`, only project scope is read and
  `context.scopes_not_read` lists `user` and `system` with reason `ci`
  (`commands/list_cmd.py:53-59`, `lens/ci_scope.py:34-43`). P1/P2 copies
  in project folders are still listed in CI.
- No-manifest hint: when `apm.yml` is absent and some items are not APM's,
  list prints `Preview adopting these into apm.yml: apm init --discover`
  (`render.py:303-305`), i.e. today's only suggested path for an untracked
  copy points at the team manifest.
- Ownership words available today: `owner` enum `team | you | org | none`
  (`lens/model.py:35`); `you` is used for `apm-user` and harness plugin
  records (`apm_layers.py:800`, `lens/readers/__init__.py:52`).

Public tests asserting the above:

- `tests/lifecycle/scenarios/test_list_engine.py:102-125`: a planted
  user-scope skill is shown `untracked` before and after the lifecycle
  steps and its bytes never change.
- `tests/lifecycle/machines/_list_observation.py:111-154` (INV-L3): after
  every machine step a planted skill in the most-shared user skills root
  is never claimed by an APM row and never changes.
- `tests/lifecycle/scenarios/test_list_laws.py:175-184`: an added file at
  depth 1, 2 and 3 inside an APM folder makes it `modified`.
- `tests/unit/lens/readers/test_reader_scan.py:69-95`: unrecorded project
  skills are `found`, layer `unrecorded`, listed once.
- No public test constructs an `apm-profile` item, a non-empty
  `profiles_applied`, or a gitignored copy for `apm list` (grep over
  `tests/` for `apm-profile`, `profiles_applied`, `gitignore` in list tests
  returns only the schema enum).

## 3. `apm audit`

Two modes matter: the content scan (default) and the `--ci` gate.

| Case | Code path | What audit reports (predicts unless a test is cited) | Update or write? |
|---|---|---|---|
| P1 | Default scan: `commands/audit.py:1311-1341` -> `security/file_scanner.py:653-696`; `include_deployed_trees` walks every recognized primitive surface with `tracked=False` (`file_scanner.py:328-360`); ownership label `untracked` (`file_scanner.py:57-62`). | Hidden-Unicode findings in a private copy are reported like any other file. `--ci` content check: an untracked `.claude/rules/dirty.md` with bidi makes `apm audit --ci` exit 1, and the text output carries `Discovered/untracked:` (`tests/integration/test_audit_primitive_contract.py:532-545`). | `--strip` rewrites files in `findings_by_file` (`audit.py:1369-1400`, `_apply_strip` :400-436). `strippable` does not depend on `tracked` (`file_scanner.py:297-303`), so a project-scope private file with findings is predicted to be rewritten. |
| P1 (drift) | `--ci` drift replay compares lock-recorded outputs only. | A hand-authored file in a governed folder is not drift: `tests/integration/test_drift_check.py:604-623`. | `--ci` makes no working-tree write: `test_drift_check.py:625-640`. |
| P1 (policy) | `unmanaged-files` check `policy/policy_checks.py:1183-1295`; default action `ignore` when no policy sets one (`policy/schema.py:131-138`). | With policy `warn`: passes and lists each file; with `deny`: fails (`policy_checks.py:1279-1295`). Only `.claude/settings.local.json` is exempt as a harness per-user file (`policy/unmanaged_scan.py:20-23,193`). | None. |
| P2 | Default scan covers files inside deployed folders; `--ci` drift is per recorded file. | Predicts: the added file is scanned for hidden characters; drift does not name it unless an `unmanaged-files` policy is on (folder prefixes in `deployed_files` exempt every child, `policy_checks.py:1219-1249`). | `--strip` as P1. |
| P3 | `deployed-files-present` filters gitignored MISSING paths via `git check-ignore` (`policy/ci_checks.py:226-270,313-338`). The unmanaged scan has no ignore lookup (`unmanaged_scan.py`, grep `gitignore` = 0). | A gitignored private copy is scanned and, under an unmanaged policy, flagged exactly like a committed one. | As P1. |
| P4a | `.apm/` user-authored files are ignored by the drift diff: `tests/integration/test_deps_models_validation.py:1543-1557` (`findings == []`). | Not drift. | None. |
| P4b | Project audit builds MCP consent from `apm.yml` and policy only, "never from the lockfile or personal config" (`policy/ci_checks.py:710-730`, `include_user=False` at :728-730). | User-scope intent does not change the project verdict. | None. |
| P4c | none | Nothing. | None. |

## 4. `apm pack`

Default format is the legacy Claude plugin bundle (`commands/pack.py:53-57`,
help :186-194); `--format apm` uses `bundle/packer.py`.

| Case | Code path | What pack includes (predicts unless a test is cited) | Update or write? |
|---|---|---|---|
| P1 | Dependencies: only lock `deployed_files` (plugin: `bundle/plugin_exporter.py:1283-1329`, `_collect_deployed_components` :853-916; apm: `packer.py:216-235`). Own content: `.apm/` (`plugin_exporter.py:1335-1355`, `_collect_apm_components` :157-197) or `package.includes`. | A private copy in a harness folder with no lock row is not packed. | Writes only the bundle output dir (`packer.py:331-376`). |
| P2 | Directory entries in `deployed_files` are expanded with `rglob` (`plugin_exporter.py:883-900`; `packer.py:352-376`); each child is checked with `verify_attested_file`, which packs a file with no recorded hash after a debug log only (`bundle/attest.py:50-56`; `_verify_attested_hash` `plugin_exporter.py:800-820`). | Predicts: a private file added inside a deployed skill folder is packed into the bundle with no warning. Tampered recorded files fail: `tests/integration/test_pack_apm_provenance_e2e.py:140-203`; no test found adds an unrecorded child (`test_pack_apm_provenance_e2e.py:123-265`). | Bundle output only. |
| P3 | No ignore lookup in `bundle/` (grep `gitignore` = 0 hits). `_collect_recursive` takes every regular non-symlink file (`plugin_exporter.py:359-377`). | Predicts: a gitignored `.apm/skills/mine/` is packed as an own component in the default and `agent-plugin` formats (`bundle/agent_plugin_exporter.py:421`). | Bundle output only. |
| P4a | as P3 | Packed if under `.apm/` (or under root `skills/` when `.apm/skills/` authors none, `plugin_exporter.py:173-178,200-221`). | Bundle output only. |
| P4b/P4c | Pack reads the project lock and project files only; no user-scope or profile read in `bundle/` (no `~/.apm` read found). | Not packed. | None. |

Related public tests: unattested cache content refused
(`tests/integration/test_plugin_skill_subset_pack_e2e.py:182`, and
`plugin_exporter.py:919-939,1305-1314`).

## 5. What is NOT observable today

Each item below has no producer, no record and no test at the pin.

1. A successful apply that creates an owned personal copy: no command,
   no write path, no `apm-profile` item (section 1).
2. An owner record for a personal copy: the lock and ledger record only
   dependency owners and `.`/`local-bundle`
   (`lens/apm_layers.py:656-685`, `_locked` and `_package`); no per-checkout personal ledger file
   exists (`.apm-local` holds receipts only,
   `core/deployment_ledger.py:97-98`).
3. Retirement or reset of a personal copy: no code path removes a copy
   by personal ownership; `apm list` never writes.
4. `apm list` telling a saved preference from an applied copy:
   `profiles_applied` is hard-coded `[]` (`inventory.py:892`,
   `list_cmd.py:88`).
5. Distinguishing a personal copy from any other untracked copy: both
   are `unrecorded`/`untracked`, owner `none` (section 2, P1).
6. Second-checkout isolation: no per-checkout state exists to compare.
7. Pack exclusion of personal metadata: there is no personal metadata to
   exclude; pack's current exclusion of P1 follows from reading only lock
   rows and `.apm/`, while P2/P3/P4a are predicted to be packed.
8. CI isolation of profile state: `list.ci_isolation` (catalog
   `tests/fixtures/lifecycle_bug_ledger/property_catalog/list.ci_isolation.json:5`)
   forbids reading "personal-profile state" in CI, but there is no such
   state to read and no test exercises it (mutation row
   `tests/lifecycle/mutations/list.yaml:203-209`, status `planned`).

## 6. Not verified

- No run of `apm list`, `apm audit` or `apm pack`; every "predicts" row is
  static reading.
- Whether install records skill folders as directory entries (trailing
  `/`) in every target, which decides how P2 reaches pack, is inferred
  from `packer.py:269` and `plugin_exporter.py:883` handling both forms,
  not traced through install.
