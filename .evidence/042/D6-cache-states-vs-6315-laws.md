# D6: harness plugin cache states vs the 16 forward-tracked `apm list` laws

Evidence unit D6 for #6315 / #5767. Desk reading only.

- Source pin: microsoft/apm `743c2170736225e626225f2b04869e7342b3a547`
  (`git rev-parse origin/main` returned this SHA at 2026-12-14T20:14Z).
- All `src/...` paths are relative to `src/apm_cli/` unless they start with
  `tests/`. Line numbers were re-read at the pin; supplied pointers were
  corrected where they drifted.
- Every "emits today" statement is a PREDICTION from static reading. No
  command, test or binary was run.
- No enforcement proposal and no new law wording. Gaps are evidence for
  Intake only.

## 0. Where the 16 laws are defined

Each law is one JSON file under
`tests/fixtures/lifecycle_bug_ledger/property_catalog/list.<id>.json`
(7 lines each; the `law` text is line 5, `forward` is line 6, value `#5745`
at the pin). PR #6316 (head `a12c141569eeab46debfe0a5e482678257c0ce01`)
changes only line 6 of each file (`#5745` -> `#6315`) plus
`tests/quality/known_cell_issue_states.json`; the law text is unchanged
(`gh pr diff 6316`, hunks at diff lines 9-175).

| # | Law id | Law text (catalog line 5, abridged only by quoting) | Mutation row (`tests/lifecycle/mutations/list.yaml`) | Tests citing the promise |
|---|---|---|---|---|
| L1 | list.reflects_lifecycle_state | "every APM copy apm list shows has the status its lock row and the bytes on disk give (locked, modified, missing) ... an untracked copy is never claimed or changed" | 231-237 (live) | tests/lifecycle/scenarios/test_list_engine.py:9-10,44 |
| L2 | list.json_contract | "one document carrying schema_version, command, apm_version and ok that validates against the published schema, and summary.items counts logical items" | 175-181 | test_list_laws.py:36,310-335; test_list_conformance.py:42 |
| L3 | list.exit_contract | "exits 0 whenever it renders, whatever the item states ... never on item state" | 154-160 | test_list_laws.py:34,164-187 |
| L4 | list.one_row_per_copy | "Every copy in the scanned roots appears exactly once, under its folder heading, with its own path" | 238-244 (live) | test_list_engine.py:46,230 |
| L5 | list.text_json_agree | "parsed text summary equals the JSON summary, and the parsed text rows equal the JSON items collapsed by the published rule" | 182-188 | test_list_laws.py:37,336-352 |
| L6 | list.honesty_vocabulary | "No APM-written list text, JSON key or enum value uses loaded, active, allowed, blocked, enforced, effective, safe, verified, healthy, trusted or wins, and no list output claims which harness reads or loads a copy" | 189-195 | test_list_laws.py:44-58,354-389 |
| L7 | list.nondisclosure | "No MCP command, argument, env, header or URL ... no file body and no undocumented settings key appears in list output" | 196-202 | tests/unit/lens/test_compare_copies.py:26 (unit marker only) |
| L8 | list.extra_files | "A file added anywhere inside an APM-installed folder makes the item modified, and a partial walk is unverifiable, never ok" | 224-230 | test_list_laws.py:39,164 |
| L9 | list.copy_compare_raw_bytes | "labels a copy the same as another only on raw-byte equality, never as proof of origin ... no content digest is published" | 245-251 (live) | (mutation row only) |
| L10 | list.audit_is_the_gate | "With a tampered deployed file, apm list shows it modified and exits 0, while apm audit --ci exits 1" | 161-167 | test_list_laws.py:35,188-220 |
| L11 | list.scripts_transition | "apm run --list prints the previous apm list scripts output byte for byte ..." | 168-174 | tests/unit/commands/test_list_command.py:28 |
| L12 | list.read_only | "changes no file, starts no process, opens no socket, runs no update check and never creates the APM home" | 147-153 | test_list_laws.py:33,86-162; tests/lifecycle/machines/_list_observation.py:3,122-129 |
| L13 | list.target_is_filter | "apm list -t HARNESS shows exactly the rows of apm list whose copies sit under that harness's folders, and reads no path that apm list without -t does not read" | 252-258 (live) | test_list_engine.py:45; tests/integration/test_targets_native_storage.py:19 |
| L14 | list.ci_isolation | "In CI ... apm list reads no personal-profile state, and no APM home path without -g" | 203-209 | - |
| L15 | list.confinement | "A recorded path outside its root causes no filesystem call on the outside target and is shown unverifiable" | 217-223 | - |
| L16 | list.hostile_input | "Hostile files (FIFO, oversized frontmatter, alias bomb, symlink loop, huge roots ...) never hang or crash list ... marks the affected sources unreadable or truncated" | 210-216 | - |

Each law text is mirrored verbatim in `tests/quality/promise-catalog.json`
(e.g. :67-70) as promise `P-LAW-list.<id>`. L9, L14, L15, L16 have no
`P-LAW` test marker outside the catalog, the mutation table and the promise
catalog (grep over `tests/`).

Forward rule enforced by `tests/quality/test_lifecycle_bug_ledger.py:104-109`
(a forward law may not be referenced by a bug row; referenced = all minus
forward).

## 1. What `apm list` reads for plugin caches at the pin

### 1.1 Reader records (harness side)

| Harness | Reader source | Format | Cite |
|---|---|---|---|
| Claude | user `${CLAUDE_CONFIG_DIR:-~/.claude}/plugins/installed_plugins.json` | `plugin-json` (keys of the `plugins` object only) | lens/readers/records.py:317-324 |
| Codex | user `~/.codex/plugins/cache` | `record-dirs`, depth 2 (each `<market>/<plugin>` dir is one item) | lens/readers/records.py:396-404 |
| Copilot | user `${COPILOT_HOME:-~/.copilot}/installed-plugins` | `record-dirs`, depth 2 | lens/readers/records.py:500-508 |
| Claude, Copilot | `enabledPlugins` key in each harness `settings.json` (project + user) | settings key; activation evidence, not an item | lens/readers/records.py:28-29,58-66; lens/readers/sources.py:405-420 |

- `plugin-json` parsing: `lens/readers/sources.py:425-450`. Only the key
  name is kept; `path` is the JSON file itself, `entry` is
  `plugins.<id>`, `present` defaults to `"yes"` (`sources.py:95-117`, field
  default at :116). `installPath` is never read; the unit test
  `tests/unit/lens/readers/test_reader_sources.py:235-250` asserts an
  `installPath` canary never appears in the observations.
- `record-dirs` walking: `lens/readers/sources.py:576-600`; one observation
  per directory at depth 2, `entry=None`, `present="yes"`, `plugin_id`
  from `_record_dir_id` (`sources.py:453-458`). Pinned by
  `tests/unit/lens/readers/test_reader_sources.py:214-232`.
- Activation join: `lens/readers/__init__.py:250-277`. A settings
  `enabledPlugins` entry sets `configured`/`evidence_source` on every
  install observation with the same plugin id; an entry naming no install
  observation stays as its own plugin item with `present: "no"`
  (`sources.py:415-416`, `__init__.py:256-257,273-275`). Pinned by
  `tests/unit/lens/readers/test_reader_scan.py:246-271`.
- Item construction: `lens/readers/__init__.py:282-315`. Every harness
  plugin item gets `declared="n/a"`, `content="not-checked"`
  (`__init__.py:298-305`), layer `harness-plugin`, owner `you`
  (`__init__.py:52,284-287`), tier `reads` (`__init__.py:44-50`).

### 1.2 APM side (lock record)

- APM's only ownership evidence for a native plugin is the lock row's
  `native_plugin` record: `name`, `root` (`.agents/plugins/<name>`),
  `fingerprint` (`sha256:` root digest), `marketplace {name, path}`
  (`native_plugins/record.py:1-10,34-85`). The fingerprint covers the
  APM-deployed root, not a harness cache
  (`claude_plugins/admission.py:104-121`).
- The lens never reads that record: `grep native_plugin src/apm_cli/lens/`
  has zero hits at the pin. APM items come only from the deployment ledger
  (`lens/apm_layers.py:1-15,137-148`); a whole native plugin has no
  `deployed_files` rows (`bundle/plugin_exporter.py:942-945`), and no reader
  record names `.agents/plugins` (`grep agents/plugins
  lens/readers/records.py` = 0 hits).
- The only code that compares plugin bytes with the lock is outside `list`:
  `claude_plugins/registrar.py:917-950` (`native_deployed_drift`, deployed
  root vs `record.fingerprint`), `claude_plugins/registrar.py:953-991`
  (`verify_claude_native_cache`, audit replay: source and deployed root vs
  fingerprint), `install/native_plugin_admission.py:234-279`
  (`verify_native_plugin_cache`, `apm_modules` unit vs `content_hash`),
  called from audit drift replay at `install/drift.py:764-789`. None of
  these touches `~/.claude/plugins/cache`, `~/.codex/plugins/cache` or
  `~/.copilot/installed-plugins`.
- Copilot loads APM's plugins in place from `.agents/plugins` and creates
  no `installed-plugins` copy: asserted by
  `tests/integration/test_copilot_native_plugin_binary_lifecycle.py:464-469`
  (and the live-edit clause at :471-487).
- Law `lockfile.vendor_cache_matches_lock` named in #5767's agent notes
  does not exist at the pin (no file under `property_catalog/`, no grep
  hit in `tests/` or `src/`).

### 1.3 Rendering

- Status: `lens/render.py:534-539`; any non-APM layer is `untracked`
  regardless of `present`/`content`. Package cell `no APM package`
  (`render.py:513-519`). Source words: `record_kind`, e.g. `claude plugin`
  (`render.py:147-148`).
- JSON item: `render.py:1221-1246` (`_source_json`), `render.py:1249-1279`
  (`_location_json`: `present`, `configured`, `content`,
  `evidence_source`), `render.py:1284-1293` (`_copy_json`: `status`,
  `package` null, `files`, `origin: "unknown"`), coverage cells
  `render.py:1354-1366`.
- Text unreadable notice: only `unreadable` (and recorded `unsupported`)
  coverage cells print `[!] Could not read <source> (<reason>); its items
  are not listed` (`render.py:328-347`); `absent` prints nothing.
- Copy compare: `lens/inventory.py:788-818` (`compare_copies`) groups locations with
  `entry is None` by `(kind, name)`; `record-dirs` plugin rows qualify,
  `plugin-json` rows (entry `plugins.<id>`) do not. Labels in `-v`:
  `render.py:581-622` (`same as <path>` / `different from <path>` / `not
  compared`). This compares cache to cache, never cache to lock.
- Published enums: `tests/lifecycle/list_contract/list.schema.json:132-138`
  (`present` yes/no/unknown; `content`
  matches/modified/missing/unverifiable/not-checked), :171 (per-copy
  `status`), :175 (`origin` apm-lock-record/unknown), :224 (coverage
  `status`).
- Scope: all three caches are user-scope sources. In CI without `-g`,
  list reads project scope only and records `scopes_not_read` user/system
  with reason `ci` (`commands/list_cmd.py:53-59`, `lens/ci_scope.py:34-43`).

## 2. The four states, defined

A "plugin cache referenced by an install record" is the per-plugin copy a
harness load path names: Claude
`installed_plugins.json -> plugins.<id>[].installPath`; Codex
`~/.codex/plugins/cache/<market>/<plugin>/...`; Copilot
`installed-plugins/<market>/<plugin>/` (or, for APM-deployed plugins, the
in-place root `.agents/plugins/<name>`; section 1.2).

| State | Definition | Discriminating observation |
|---|---|---|
| (a) UNAVAILABLE | An install record (harness record or APM `native_plugin` lock row) names the plugin; the cache root it implies is absent or unreadable. | lstat of the cache root fails (ENOENT, EACCES) or the root is not a directory. |
| (b) UNVERIFIED | Cache root present and readable, but no comparable binding to the lock exists (no `native_plugin` row for it, the cache layout differs from the deployed root, or the walk is partial/linked/hostile). Today every harness plugin row is in this state by construction: `content="not-checked"` (`lens/readers/__init__.py:301`). | root readable, comparison not performed or not possible. |
| (c) MATCHES | Cache root present, a binding exists, and its bytes equal what the lock records (`native_plugin.fingerprint`, or `content_hash` for the `apm_modules` unit). | comparison performed and equal. |
| (d) DIFFERS | As (c) but not equal (edited, added or removed member, or a different version directory). | comparison performed and unequal. |

## 3. What `apm list` emits today per state (PREDICTION, static reading)

### (a) UNAVAILABLE

- Claude: the `installed_plugins.json` entry still yields a row with
  `present: "yes"`, `content: "not-checked"`, text status `untracked`,
  because the record is read for key names only and the cache is never
  probed (`sources.py:425-450`, `__init__.py:298-305`, `render.py:534-539`).
  `tests/unit/lens/readers/test_reader_scan.py:274-300` writes
  `{"plugins": {"p@m": []}}` with no cache anywhere and asserts
  `present == "yes"` (:295-300). (a) and (b) are indistinguishable for
  Claude in both text and JSON.
- Codex / Copilot, one plugin directory evicted, root still present: no
  row for it; the root coverage cell is `read`; nothing in text or JSON
  says a plugin went away (`sources.py:576-600`). If a Copilot/Claude
  `enabledPlugins` entry still names it, one row remains with JSON
  `present: "no"`, `configured: enabled|disabled`, path = the settings
  file, entry `enabledPlugins.<id>`; the text row still says `untracked`
  (`__init__.py:271-275`, `render.py:534-539`; pinned for the ghost case by
  `test_reader_scan.py:267-271`).
- Whole root absent: JSON coverage `{status: "absent"}`, no text line
  (`render.py:328-334`). Root unreadable: JSON coverage `unreadable` and
  text `[!] Could not read ...; its items are not listed`
  (`render.py:342-346`; walk statuses `lens/readers/walk.py:101-115,167-192`).
- APM-deployed plugin (`.agents/plugins/<name>`) evicted: nothing; list
  does not read that root or the `native_plugin` record (section 1.2).
  Predicted side effect: the settings `enabledPlugins` entry APM wrote
  (`native_plugins/scopes.py:156-162`) names an id with no harness install
  observation, so it renders as `present: "no"` even while the root is in
  place (prediction; depends on the harness writing no install record for
  in-place plugins, which section 1.2 shows for Copilot).

### (b) UNVERIFIED (today's default for every harness plugin row)

- Text: one row per install observation under its folder heading, status
  `untracked`, package `no APM package` (`render.py:513-539`,
  `folder_tables` :722-749). `-v` adds `files: only copy`, or, for two
  same-name `record-dirs` rows (e.g. Copilot and Codex caches),
  `same as <path>` / `different from <path>` from a raw-byte cache-to-cache
  compare (`inventory.py:776-856`, `render.py:608-622`).
- JSON: `state: "found"`, `source.layer: "harness-plugin"`,
  `source.owner: "you"`, `source.tier: "reads"`, `source.plugin_id`,
  `source.record_kind`, evidence `{declared: "n/a", present: "yes",
  content: "not-checked"}`, per-copy `status: "untracked"`,
  `package: null`, `origin: "unknown"` (`render.py:1221-1293`). Counted in
  `summary.not_apm` (`render.py:170-188`).

### (c) MATCHES and (d) DIFFERS

- Not produced. No code path in `lens/` compares a harness cache, or the
  `.agents/plugins` root, with any lock value (section 1.2). Both render
  exactly as (b). The equal/unequal result exists only in audit/install
  errors (`registrar.py:944-950,983-991`,
  `native_plugin_admission.py:271-279`).

## 4. State x law matrix (4 x 16)

Legend:
- **C** constrains: the law text limits what any rendering of this state
  may emit (enum, count, exit, read set), and today's predicted output is
  inside the limit.
- **W** would-conflict: a plausible wrong rendering of this state violates
  the law as worded (the specific rendering is in section 5).
- **S** silent: the law text does not reach this state.
- `*` applies only to in-place APM roots (`.agents/plugins/<name>`, which
  are APM-installed and deployed), not to harness-made copies.

| State | L1 reflects | L2 json | L3 exit | L4 row/copy | L5 text=json | L6 vocab | L7 nondiscl | L8 extra | L9 raw-bytes | L10 audit gate | L11 scripts | L12 read-only | L13 -t filter | L14 CI | L15 confine | L16 hostile |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| (a) UNAVAILABLE | S | W | W | S | C | W | S | S | S | S | S | W | C | C | W | C |
| (b) UNVERIFIED | S | W | C | C | C | C | S | S | C | S | S | W | C | C | C | C |
| (c) MATCHES | W | C | C | C | C | W | C | W* | W | S | S | C | C | W | C | W |
| (d) DIFFERS | W | W | W | C | C | W | W | C* | C | W* | S | W | C | W | C | C |

Silent counts: L11 is silent for all four states; L10 for (a), (b), (c);
L1, L7, L8 for (a) and (b); L4 and L9 for (a). Totals: (a) 7 S, (b) 5 S,
(c) 2 S, (d) 1 S.

## 5. Cell notes (why each W and each notable S)

- L1 (a)(b) S: the law covers "every APM copy"; harness plugin rows are
  never APM copies (`lens/model.py:61`; `lens/inventory.py:204-219` keeps native rows non-APM: only the ledger makes an APM claim). `present: yes`
  for an evicted Claude cache (section 3a) is outside L1's text.
  L1 (c)(d) W: rendering a harness cache with an APM status word
  (`locked`/`modified`) or an `apm-*` layer claims a copy no lock row
  records; L1 says "an untracked copy is never claimed".
- L2 (a) W: a new `present`/`content` word such as `unavailable` fails the
  schema enum (`list.schema.json:135-137`); `present: "no"|"unknown"` is
  schema-valid. (b) W: #5767's word `unknown` is not in the `content`
  enum (enum has `not-checked`, `unverifiable`). (c) C: `matches` is in
  the enum. (d) W: #5767's word `differs` is not in the enum (enum has
  `modified`).
- L3 (a)(d) W: exiting nonzero because a cache is missing or differs
  violates "never on item state" (`commands/list_cmd.py:237-245,274-278` derive the exit only from NAME/FOLDER match; law
  test `test_list_laws.py:167-187`).
- L4 (a) S: an evicted cache is not "a copy in the scanned roots", so
  L4 does not require a row for it (see G2).
- L5 all C: today text status and JSON per-copy status agree (both
  `untracked`); JSON-only `present: "no"` (section 3a) is not a status
  field, so the collapse rule is not broken as worded. Flagged for Intake:
  the text view has no column carrying `present`.
- L6 (a) W: "not loaded" / "inactive" or "Claude will not load it" uses a
  banned word or claims what a harness loads. (b) C: the law test
  tokenizes on non-alphanumerics (`test_list_laws.py:357-365`), so the
  single token `unverified` passes but "not verified" fails. (c) W:
  `verified`, `healthy`, `trusted`. (d) W: "the harness runs something
  other than what you locked" (wording in #5767 "Why") claims what a
  harness loads.
- L7 (a)(b) S: install-record paths are not in the law's list; the
  `installPath` canary test (`test_reader_sources.py:235-250`) is
  stricter than the law text. (d) W: printing differing file bodies or
  diffs.
- L8 (c)* W: a truncated or partial walk of an in-place APM root rendered
  as matches violates "never ok". Harness-made copies are not
  "APM-installed" folders, so S for them.
- L9 (c) W: equating a cache with the lock is not copy-to-copy equality;
  calling it "same as <package>" would be "proof of origin", and printing
  `native_plugin.fingerprint` (a `sha256:` digest, `record.py:22,48`)
  publishes a content digest. (d) C: a size mismatch must read 0 bytes;
  links, FIFOs, caps, truncated walks are "not compared".
- L10 (d)* W: for an in-place APM root, audit already fails on drift
  (`registrar.py:917-950,953-991` via `drift.py:764-789`), but list shows
  no row for `.agents/plugins/<name>` at all (section 1.2), so "apm list
  shows it modified" is unmet IF native plugin roots count as "deployed
  files". The law's only scenario test uses a deployed skill
  (`test_list_laws.py:61-68,191-220`).
- L12 (a)(d) W: re-fetching, repairing or deleting a cache. (b) W:
  starting a vendor CLI (`claude plugin list`, Codex app-server) to learn
  cache state starts a process.
- L13 all C: `-t` keeps copies under the harness folders
  (`render.py:933-938,988-1001`); `.agents/plugins` sits under no harness
  folder, so an in-place comparison row would drop out of `-t claude`.
  W would be `-t claude` reading an `installPath` bare list does not read.
- L14 (c)(d) W: comparing a user-scope cache with the user lock reads
  `~/.apm/apm.lock.yaml`, an APM home path; in CI without `-g` user scope
  is not read at all (`list_cmd.py:53-59`). (a)(b) C: same narrowing.
- L15 (a) W: deciding availability by lstat of a recorded `installPath`
  outside `~/.claude/plugins/cache` is a filesystem call on an outside
  target. The law's mechanism is the lock-row confinement in
  `apm_layers.py:9-11,225-238`; whether a harness record's path is a
  "recorded path" is not stated (open question for Intake).
- L16 (c) W: a cache with a symlink loop, FIFO or a huge tree rendered as
  matches. Other states C: the walk already reports `unreadable` /
  `truncated` (`walk.py:167-192`).

## 6. Gaps (state x law combinations with no covering law, or a law with no test reaching the state)

Which state has no covering law: every state is touched by some generic
law (L2, L3, L12, L13 constrain all four), so none is wholly uncovered.
What no law covers is the distinction itself: nothing requires (a) to be
told apart from (b), and nothing requires (c)/(d) to exist or forbids a
harness row from showing `present: "yes"` for a cache that is gone
(G1-G4). State (a) is the least covered (7 of 16 laws silent).

Each gap lists the minimal discriminating fixture (setup only; no
assertion wording proposed).

| # | Gap | Evidence | Minimal discriminating fixture |
|---|---|---|---|
| G1 | (a) vs (b) for Claude: no law forbids `present: "yes"` for an install record whose cache is gone; a unit test pins that output. | L1 scope is APM copies; L6 bans words, not values; `test_reader_scan.py:274-300` asserts `present == "yes"` with no cache. | `~/.claude/plugins/installed_plugins.json` = `{"version":2,"plugins":{"p@m":[{"installPath":"<home>/.claude/plugins/cache/m/p/1.0.0"}]}}`, and that directory absent; same file with the directory present as the control. |
| G2 | (a) for Codex/Copilot: one evicted plugin directory under a readable root vanishes silently; no law requires a signal. | L4 covers copies that exist; root cell stays `read` (`sources.py:576-600`). | `~/.codex/plugins/cache/m/p/` present in run 1, removed in run 2, root kept; compare JSON `items` and `coverage`. |
| G3 | (a)/(b) for APM in-place roots: list reads neither `.agents/plugins/<name>` nor the `native_plugin` record. | zero `native_plugin` hits in `lens/`; `plugin_exporter.py:942-945`; Copilot in-place `test_copilot_native_plugin_binary_lifecycle.py:464-487`. | project with a lock row carrying `native_plugin {name: p, root: .agents/plugins/p, fingerprint, marketplace}` and no `deployed_files`; run with `.agents/plugins/p` present vs absent. |
| G4 | Predicted `present: "no"` for an APM-owned, in-place plugin that is actually present, from the `enabledPlugins` join. | `__init__.py:271-275`, `scopes.py:156-162`, section 3a. | G3 fixture plus `.github/copilot/settings.json` `{"enabledPlugins":{"p@<apm-marketplace>":true}}`, `~/.copilot/installed-plugins` absent. |
| G5 | (c)/(d) vocabulary: #5767 names `matches` / `differs` / `unknown`; the published `content` enum has `matches` / `modified` / `unverifiable` / `not-checked`. L2 would reject two of the three words. | `list.schema.json:137`; #5767 body. | any (d) fixture rendered with `-f json`, validated against `list.schema.json`. |
| G6 | (d) for in-place APM roots: audit fails, list shows nothing; L10 is only exercised with a skill. | `drift.py:764-789`, `registrar.py:917-950`; `test_list_laws.py:191-220`. | G3 fixture with one byte appended to `.agents/plugins/p/<file>`; run `apm list` and `apm audit --ci`. |
| G7 | No lifecycle law scenario contains a harness-plugin row: the law scenes install one skill at project scope. | `test_list_laws.py:61-68`; `_list_observation.py:63-82,138-145` (INV-L1 reads only `deployed_files`); `list_oracle.py:142-160` (`apm_*` views filter `apm-` layers). | the `test_reader_scan.py:30-55` `world` (Claude `installed_plugins.json` + Gemini extension dir) driven through the lifecycle `scene` for L2, L5, L6, L12, L13. |
| G8 | L15 scope: no law says whether harness install-record paths (`installPath`) are "recorded paths". | `apm_layers.py:9-11`; catalog line 5. | G1 fixture with `installPath` = `/tmp/outside/p` (outside home), with a filesystem-call tracer. |

Gap count: **8**.

## 7. Not observed / not verified

- No run of `apm list`, any test, or any harness binary.
- Claude's own behavior for directory-marketplace plugins (whether it
  writes `installed_plugins.json` / a cache entry for `.agents/plugins`
  roots) is vendor behavior; #5767 notes say local-path marketplace
  plugins "load in place". Not verified here.
- Other `record-dirs` harnesses at `records.py:765,1000,1169` are out of
  this unit's scope.
