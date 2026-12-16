---
description: "Lint contract: run BEFORE pushing or producing artifacts that claim green CI. Mirrors the CI Lint job."
---

# Linting (canonical contract)

The CI `Lint` job is a hard gate. Mirror it locally before `git push`
and before producing any artifact (PR body, release note, audit
report) that claims CI is green.

## CI-mirror commands

The `Lint` job runs (see `.github/workflows/ci.yml`):

1. `uv run --extra dev ruff check src/ tests/ \
   scripts/lint_architecture_boundaries.py scripts/architecture_linter/`
2. `uv run --extra dev ruff format --check src/ tests/ \
   scripts/lint_architecture_boundaries.py scripts/architecture_linter/`
3. YAML I/O safety guard (rejects raw `yaml.dump(..., handle)` outside
   `utils/yaml_io.py`; mark approved exceptions with `# yaml-io-exempt`).
4. File length guardrail (no covered Python file may exceed **2100 lines**).
5. No raw `str(path.relative_to(...))` patterns -- use
   `portable_relpath()` from `apm_cli.utils.paths`.
6. **Code duplication guardrail (pylint R0801):**
   `uv run --extra dev python -m pylint --disable=all --enable=R0801 \
   --min-similarity-lines=10 --fail-on=R0801 src/apm_cli/ \
   scripts/lint_architecture_boundaries.py scripts/architecture_linter/`
7. Auth-protocol boundary check: `bash scripts/lint-auth-signals.sh`
8. **Complexity ratchet (Stage 2 limits):**
   `uv run --extra dev python scripts/check_complexity_ratchet.py \
   --base-ref origin/main` (CI passes `--base-ref <base sha>`; without
   it the baseline-growth check is skipped). New and changed functions must stay
   within max-statements 120, max-branches 40, max-complexity 35,
   max-args 12 and max-returns 8. Existing violators are grandfathered in
   `tests/quality/complexity_baseline.json`, keyed by file and function
   qualname (no line numbers); `# noqa` does not exempt a function.
9. uv.lock source guard: `python3 scripts/check_uv_lock_sources.py`
   (every registry is `https://pypi.org/simple`, every file is on
   `files.pythonhosted.org`; re-lock with `UV_NO_CONFIG=1` if a private
   index leaked in).
10. Restored-backup guard (S89): `python3 scripts/check_restored_backup.py`
    (no tracked `src/` or `tests/` file may be a byte copy of another
    tracked file; empty files, test fixture trees and generated mirror
    directories are exempt; an intended copy goes in `_ALLOWED_COPIES`).

All ten must succeed. CI evaluates these on the **PR merge commit**
(HEAD merged with current `main`), so duplication introduced by a
recent main commit can fail your PR even if your own diff is clean.
Always merge `main` locally before running the mirror.

## Local workflow

- **Auto-fix style+imports:** `uv run --extra dev ruff check src/ tests/ \
  scripts/lint_architecture_boundaries.py scripts/architecture_linter/ --fix`
- **Apply formatter:** `uv run --extra dev ruff format src/ tests/ \
  scripts/lint_architecture_boundaries.py scripts/architecture_linter/`
- **Verify the full Lint job (must all be silent / exit 0):**
  ```bash
  uv run --extra dev ruff check src/ tests/ \
       scripts/lint_architecture_boundaries.py scripts/architecture_linter/ \
    && uv run --extra dev ruff format --check src/ tests/ \
       scripts/lint_architecture_boundaries.py scripts/architecture_linter/ \
    && uv run --extra dev python -m pylint --disable=all --enable=R0801 \
       --min-similarity-lines=10 --fail-on=R0801 src/apm_cli/ \
       scripts/lint_architecture_boundaries.py scripts/architecture_linter/ \
    && bash scripts/lint-auth-signals.sh \
    && uv run --extra dev python scripts/check_complexity_ratchet.py \
       --base-ref origin/main \
    && python3 scripts/check_restored_backup.py \
    && uv run --extra dev python -m tests.quality.taxonomy --changed
  ```
  The last step is the fast local form of the test-module taxonomy gate
  (tm006): it reads only the test modules changed against the merge base
  with `origin/main` (AST only, well under 5 seconds) and prints the same
  failure, with the `pytestmark` line to add.
  (The YAML, file-length, and `relative_to` guards are pure-grep one-liners
  from `ci.yml`; run them directly if you have touched those surfaces.)

Always run the verify chain before `git push` -- the CI Lint job
fails on any remaining diagnostic.

## Common surprises

- `RUF043` -- use `match=r"..."` for `pytest.raises` patterns with
  regex metacharacters (`(`, `)`, `[`, etc.).
- `UP006` / `UP045` -- use `list` / `dict` / `X | None` instead of
  `List` / `Dict` / `Optional`.
- `RUF100` -- drop stale `# noqa` directives.
- `F401` / `F841` -- remove unused imports / unused locals.
- `SIM103` -- inline negated returns where the body is one line.
- `I001` -- import sort order (auto-fixable).
- `R0801` -- 10+ identical lines across two files. Extract the shared
  block into a base class / helper module instead of disabling.
- `new complexity violation` -- a function outside the baseline exceeds
  a Stage 2 limit. Split it; never add it to the baseline (CI rejects
  baseline growth against the base branch). Renaming a grandfathered
  function, or moving it to another file or class, makes it new code
  unless the move is declared: append `{"from": "path::qualname", "to":
  "path::qualname"}` to `tests/quality/complexity_moves.json` (append-only)
  and run `uv run --extra dev python scripts/check_complexity_ratchet.py
  --base-ref origin/main --apply-moves`, the only way baseline keys
  change. The ratchet proves each declared move against the base ref: the
  old key was grandfathered and is gone, the new key was not, the Ruff
  metrics and the `ast.dump` of the def (body, docstring, decorators) are
  identical, only the name may differ. Anything else is new code. AST
  identity is the ratchet's proof only; behaviour drift from the new
  module context (globals, imports) stays the job of CI and the
  integration suites. After fixing a grandfathered
  function, prune its entry with
  `uv run --extra dev python scripts/check_complexity_ratchet.py --update-baseline`
  (the check fails while a fixed entry stays listed).

## Lifecycle binding

This is the canonical lint contract for the repo. Skills that
produce artifacts asserting green CI -- notably `pr-description-skill`
(whose "Validation evidence" row covers CI checks) -- inherit this
gate transitively. Do NOT redefine ruff or pylint commands inside
individual skills; honor this instruction before invoking them.
