"""One owner decides whether a hook writer reaches its target root (#5488).

Guard ``hooks-integrations-hook-root-rule``: the merged-config hook writer, the
Kiro per-file writer and the read-only user-scope hook plan all ask
``integration/hook_root_rule.hook_writer_reaches``. Any other module reading a
merge target's ``require_dir`` or spelling the per-file opt-in set re-derives
the rule, and a plan could then disagree with the write it predicts.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.mutation_write_shared import (
    GROUP,
    _has_fixed,
    _python_paths,
    _read_required,
    _require,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import source_text, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "mutation_writes.hook_root_rule_owner"
GUARD_ID = "hooks-integrations-hook-root-rule"

_TREE = "src/apm_cli/"
_OWNER = "src/apm_cli/integration/hook_root_rule.py"
_OPT_IN = "_PER_FILE_OPT_IN"


def _may_name_the_rule(text: str) -> bool:
    """Whether *text* may read ``require_dir`` or name the per-file opt-in.

    Python NFKC-normalizes identifiers, so a non-ASCII spelling such as a
    fullwidth letter still names them: such a file is always parsed.
    """
    return not text.isascii() or "require_dir" in text or _OPT_IN in text


def _rule_reads(tree: ast.AST) -> list[int]:
    """Lines reading a hook target's ``require_dir`` or naming the per-file opt-in."""
    return sorted(
        node.lineno
        for node in ast.walk(tree)
        if (isinstance(node, ast.Attribute) and node.attr in ("require_dir", _OPT_IN))
        or (isinstance(node, ast.Name) and node.id == _OPT_IN)
    )


def _check_hook_root_rule_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    """Only the owner reads ``require_dir`` or names the per-file opt-in."""
    paths = tuple(sorted(_python_paths(provider, under=_TREE)))
    facts_by_path, failures = _read_required(provider, RULE_ID, paths)
    findings: list[Violation] = list(failures)
    if failures:
        return tuple(findings)
    owner = facts_by_path.get(_OWNER)
    findings.extend(
        _require(
            owner is not None and _has_fixed(owner, "def hook_writer_reaches("),
            RULE_ID,
            _OWNER,
            "the hook root rule owner hook_writer_reaches is missing",
        )
    )
    for path in paths:
        text = source_text(facts_by_path[path])
        if path == _OWNER or not _may_name_the_rule(text):
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            findings.append(violation(RULE_ID, path, f"unparsable source: {exc.msg}"))
            continue
        message = (
            "re-derives whether a hook writer reaches its root (require_dir or the "
            "per-file opt-in); call hook_root_rule.hook_writer_reaches"
        )
        findings.extend(violation(RULE_ID, path, message, line=line) for line in _rule_reads(tree))
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(GUARD_ID,),
        description="One owner decides whether a hook writer reaches its target root.",
        check=_check_hook_root_rule_owner,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
