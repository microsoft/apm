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

Check the release bar on merged main, then tag `{tag}` to trigger the release workflow. The GitHub Release body is the approved `[{version}]` block verbatim.

```
python .apm/skills/cut-release/scripts/changelog_fragments.py release-check --version {version} --approved-sha256 {approved_sha256}
git tag {tag}
git push origin {tag}
```

- Security: reports routed to the Microsoft Security Response Center through `SECURITY.md` follow MSRC's own response timeline and are not counted by the scorecard's "oldest untriaged repository advisory" line.
