# #6279 release performance budget: method spec (companion to the brief)

## Method (option A)

1. **Set.** These are existing journeys only; populations are the PyPI wheel and the release binary (sha256 checked against the `.sha256` asset). Population tag: "pop: anonymous (gated) + token (reported), github.com offline mirror". Homebrew and WinGet are not claimed. Negative control: `copy-14-plugins`, with its window pre-declared from the calibration runs.
2. **Calibrate.** Run 3 independent same-tag A/A runs (15 pairs each) per cell. T_cell = the largest A/A interval upper end minus 1, rounded up to the next 1%, with a floor of 2%. A cell with T above 15% is reported, not gated. T and its run ids go on the docs page before first use.
3. **Judge.** Use one pre-declared run per release. p50 = the median of the new/previous per-pair CPU ratios (user+sys, including children) over 15 pairs, with the nominal 95% order-statistic interval (96.5% at n=15, assuming independent pairs).
   - FAIL: p50 > 1+T. FAIL takes precedence and is final.
   - PASS: p50 <= 1+T and interval upper <= 1+T+1%.
   - INCONCLUSIVE: anything else. It triggers exactly one whole-matrix rerun at 30 pairs, whose p50 is final; both attempts are published, and no later dispatch replaces them.
4. **Count companion (after #6295).** The two gated rows only, on Linux and pip only (a frozen binary ignores the counter hook): new <= previous + `counter_slack`. The counter log must be non-empty, or the row is unmeasured.
5. **Publish and enforce.**
   - The docs page `docs/src/content/docs/reference/performance-budget.md` states the set, the T values and the rules.
   - `.github/workflows/perf-release-budget.yml` is called from the release pipeline after the assets exist (a `release: published` event raised with GITHUB_TOKEN does not trigger workflows). Manual dispatch is for recorded recovery only.
   - The check uploads the assets to the release. PERF posts the criterion 8 row (ratios, T, verdicts, links, run ids, Windows informational) to the #6272 scorecard.
   - A release counts toward 1.0 only with a PASS on every gated cell.
6. **VOID cell.**
   - A missing requested executable fails the run; the harness never falls back to another `apm`.
   - Each cell needs 15 matched pairs and 15 traced timed samples per side (30 on the rerun). A sample without an `[i] verdict record:` line is VOID.
   - Every `install-noop-replay` sample must show "hit".
   - A harness test proves a `python -m apm_cli.cli` cell prints VOID.

