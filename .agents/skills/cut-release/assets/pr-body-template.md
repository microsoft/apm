Cut release {version}.

- Bump `pyproject.toml` to {version} (and `uv.lock`).
- Assemble the `changelog.d/` fragments and `[Unreleased]` into `[{version}] - {date}` in `CHANGELOG.md`, re-sanitized so each change merged since {prev_version} has one line in one section, plus 2-4 Highlights.

## Why {bump_kind} ({version}), not {alt_bump_kind} ({alt_version})

{bump_rationale}

{breaking_summary_block}

## Validation

Lint mirror green locally (ruff check + format, pylint R0801, auth-signals). See `.apm/instructions/linting.instructions.md` for the contract this mirrors.

## Post-merge

Tag `{tag}` to trigger the release workflow:

```
git tag {tag}
git push origin {tag}
```

- Security: reports routed to the Microsoft Security Response Center through `SECURITY.md` follow MSRC's own response timeline and are not counted by the scorecard's "oldest untriaged repository advisory" line.
