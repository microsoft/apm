Cut release {version}.

- Bump `pyproject.toml` to {version} (and `uv.lock`).
- Assemble the `changelog.d/` fragments and `[Unreleased]` into `[{version}] - {date}` in `CHANGELOG.md`, re-sanitized so each change merged since {prev_version} has one line in one section, plus 2-4 Highlights.

## Why {bump_kind} ({version}), not {alt_bump_kind} ({alt_version})

{bump_rationale}

Approved changelog sha256: {approved_sha256}

{breaking_summary_block}

## Validation

Lint mirror green locally (ruff check + format, pylint R0801, auth-signals). See `.apm/instructions/linting.instructions.md` for the contract this mirrors.

## Post-merge

On merged main, one chained command checks the release bar, creates the annotated tag `{tag}` carrying the approved digest, and pushes it; any failure stops the chain. The tag run re-checks the bar, refuses a tag whose message lacks the approved digest, and publishes the approved `[{version}]` block (without its heading) as the GitHub Release body.

```
python3 .apm/skills/cut-release/scripts/changelog_fragments.py release-check --version {version} --approved-sha256 {approved_sha256} && git tag -a {tag} -m "approved-sha256: {approved_sha256}" && git push origin {tag}
```

- Security: reports routed to the Microsoft Security Response Center through `SECURITY.md` follow MSRC's own response timeline and are not counted by the scorecard's "oldest untriaged repository advisory" line.
