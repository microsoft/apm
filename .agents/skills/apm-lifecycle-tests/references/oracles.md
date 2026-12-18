# Oracles: what to assert and how

Load at Step 4 when writing assertions. Every assertion observes
durable state or user-visible output, never implementation calls.

## Snapshot pair

```python
before = LifecycleStateSnapshot.capture(project, targets=(target,))
result = runner.run(args, cwd=project, env=env)
after = LifecycleStateSnapshot.capture(project, targets=(target,))
```

User scope: pass `external_roots=` (see `_apm_home_root` in
`tests/integration/test_required_lifecycle_state_machine.py`). Write
sets across roots: `ArtifactSnapshotSet.capture({"project": ..., "home": ...})`
before and after (`tests/utils/artifact_snapshot.py`).

## Cross-cutting invariants (after every mutating step)

| Id | Assert | Typical code |
|---|---|---|
| I1 lock matches deployed | every recorded deployment exists on disk with a matching hash; no APM-owned file lacks a record | for each `record` in `after.deployment_records`, `(root / record.locator.value).exists()`; compare lockfile `deployed_file_hashes` to sha256 of the files. `audit --ci` is a second opinion, not a substitute |
| I2 idempotence | rerunning the converged command leaves lockfile and deployed bytes unchanged | `_assert_same_state(after, after_rerun)` or snapshot equality; compare `lockfile_bytes` and `files`, not only `semantic_bytes` |
| I3 frozen equals audit | `install --frozen` exits 0 iff `audit --ci` exits 0 on the same state, and both name the same remediation | run both; compare exit codes and the remediation line (`_install_audit_replay_kit.py` worlds) |
| I4 gate monotonicity | after a deny, revoke or stricter policy the deployed set is a subset of the previous one; after the next mutating command the disallowed items are gone, announced; a failed mutating command deploys nothing the gate disallows; a verdict (approve, deny) defers to the next install | snapshot-absence on hook, bin, MCP config entry and LSP config (`assert_paths_absent`) |
| I5 write set and scope | only the declared paths changed; project commands never touch user scope and vice versa | `assert_snapshot_changes_within(...)` / `assert_only_snapshot_paths_changed(...)` per root id |
| I6 ASCII | stdout and stderr are ASCII | `result.stdout.isascii() and result.stderr.isascii()` |
| I7 no silent success | every skip, park or fallback is announced with a reason; a failed command leaves state unchanged | assert the announcement line; `_assert_same_state(before, after)` on failure |
| I8 exit contract | the documented codes hold: 0 success, 1 error, 2 usage; `apm pack` also documents 3, 4, 5 in `apm pack --help` | `assert result.returncode == expected_exit`, never just `!= 0` |
| I9 no noise | each status line (`[+]`, `[!]`, `[x]`, `[i]`, `[*]`, `[>]`) appears once per cause; no tracebacks; no warnings for absent features | count status lines per stream (table borders may repeat) |

Target strength. When `tests/lifecycle/` is present, its oracles are
currently weaker than this table: I3 compares exit codes only, not
remediation yet; I7 announcements are checked only through a row's
`announce` field; I9 checks consecutive duplicate lines, duplicate
integrated lines and tracebacks, with no per-cause count; I8 uses the
family's exit contracts (audit 0-3, pack 0-5, default 0-2). Add the
missing strength in your test when the promise depends on it.

Route every `CommandResult` through one helper that applies I6 and I9
(see `_assert_output_oracles` in `assets/templates.md`), so a new
command cannot skip them.

## Strength ladder

From strongest to weakest: e2e-snapshot (installed CLI + before/after
snapshot); e2e (installed CLI + user-visible assertion); cli
(CliRunner or engine); component (real fs or git, at most one mock);
unit.

Floors:

- lifecycle promises and I1-I9: e2e-snapshot;
- owner decisions: table-driven test at the owner symbol (owner not
  patched) plus one E2E in the family;
- spec requirements: exercise the implementation, not the spec text;
- gate monotonicity and egress: e2e plus snapshot-absence or an
  egress log (`requests_to`, `hosts_receiving` on the scripted proxy).

## Decisive assertion

The assertion that fails before the fix is a state fact: file present
or absent, bytes equal, snapshot equivalence or bounded diff, lockfile
row present or absent (parse YAML, do not grep text), egress log
contains or lacks a host, exact exit code. Output text proves I6, I8,
I9 and announcements; it is never the only proof of a durable promise.

## Diagnostic oracles: exact message or structured field

A diagnostic (a warning, refusal or skip line) is asserted as the exact
product message, matched per line, ideally built from the owner's
message constant or template; or as a structured field (`--json`, parsed
YAML or TOML). Before trusting any regex, list what else in the output it
can match: paths (`.agents/skills` contains `agents`), target lists
(`Targets: claude, codex`), echoed input, file names. If anything else
can match, the oracle is loose.

Read the stream the owner writes to (stdout or stderr, not a merged
blob), with CRLF normalized to LF, and match per line.

Prove it with a mutation at the EMIT SITE: drop the line, or change one
word where the product emits it, and rerun. The cell must go red and no
receipt may be issued. Editing a shared message constant is NOT a proof,
because it changes the product and the oracle together. Record it in
the PR evidence row as `diagnostic-mutation: <file:line edit> -> <red
assertion line>`.

Scope: this applies to every new or edited diagnostic oracle. The
existing `output_matches=` sites are reviewed in a separate sweep
(S137), not rewritten opportunistically.

## Anti-oracles (do not write; flag when found)

- A string or ledger-field compare as the only assertion in a
  lifecycle file: a unit test relocated into a lifecycle file, worse
  than nothing because the filename implies a guarantee.
- An assertion that pins current wrong behavior (for example a
  non-ASCII table or a duplicated line expected in output). It must
  change together with the fix.
- `mock.assert_called*()` as the only proof of a user-visible message.
- A loose regex or substring over combined or flattened output as
  the proof of a diagnostic, for example `\[!\].*\b{name}\b` or
  `re.escape(target)` in `output_matches`: it also matches paths,
  target lists and echoed input (S137: `.agents/skills` satisfied an
  `agents` warning the product never printed).
- A refusal (exit 2 on an unsupported flag combination) used as
  evidence for the success case.
- A test that patches the owner it claims to verify.

## Negative control

Before claiming coverage, delete or invert the decisive assertion (or
the oracle call) and rerun: the test must stop detecting the defect.
Restore it and record the command and result.

A new journey oracle also registers a seeded fault in
`tests/lifecycle/journeys/controls.py` (a clean and a faulted step). The
PR-tier gate `test_negative_controls.py` fails when an oracle the journeys
credit has no control or a control stays green, and prints the adequacy rate
per oracle. An oracle that cannot kill its fault yet is a named known survivor
and earns no journey credit.

## Receipts (TARGET family, when present)

When `tests/lifecycle/receipts.py` is present, credit is issued only
through `receipts.emit` from the oracles (any other caller raises
`ReceiptForgeryError`), never by the test body or a marker. A receipt records
node and parameters, pre-state digest, argv and scope, post-state
evidence (snapshot digest, egress log or transcript), oracle id,
outcome and CI lane. Its parameters also record the observed `world`, `scope`
and `served` (fast path) of the step; a cell id that claims one of them
(`SCOPE=user`, a G1 scope field, `WORLD=`, `SERVED=`) is credited only when
the step observed that value. Skips, early returns, labels, markers and
Hypothesis events earn nothing. Do not write receipts by hand.
