"""Release docs builds read main HEAD and every Pages deploy shares one queue (S131).

Pure logic over docs.yml: each test evaluates the workflow's own ``${{ }}``
expressions for one event and checks the resolved value.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.workflow_contracts import load_workflow, workflow_job, workflow_step

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-DOC-published-docs-never-roll-back")]

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "docs.yml"


def _workflow() -> dict:
    return load_workflow(WORKFLOW)


def _evaluate(expression: object, *, event: str, ref: str, ref_type: str) -> object:
    """Evaluate a docs.yml `${{ }}` expression for one event (and/or, ==, format)."""
    if not isinstance(expression, str):
        return expression
    text = expression.strip()
    if not (text.startswith("${{") and text.endswith("}}")):
        return text
    body = text[3:-2].strip()
    for token, name in (
        ("github.event_name", "event_name"),
        ("github.ref_type", "ref_type"),
        ("github.ref", "ref"),
    ):
        body = body.replace(token, name)
    body = body.replace("&&", " and ").replace("||", " or ")
    names = {"event_name": event, "ref": ref, "ref_type": ref_type}
    return _eval_node(ast.parse(body, mode="eval").body, names)


def _eval_node(node: ast.AST, names: dict[str, str]) -> object:
    """Walk the small expression subset docs.yml uses; anything else fails."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and node.id in names:
        return names[node.id]
    if isinstance(node, ast.BoolOp):
        value: object = None
        for operand in node.values:
            value = _eval_node(operand, names)
            if isinstance(node.op, ast.And) and not value:
                return value
            if isinstance(node.op, ast.Or) and value:
                return value
        return value
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq):
        return _eval_node(node.left, names) == _eval_node(node.comparators[0], names)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "format":
        template, *args = (_eval_node(arg, names) for arg in node.args)
        return str(template).format(*args)
    raise AssertionError(f"unsupported docs.yml expression node: {ast.dump(node)}")


_EVENTS = {
    "tag-release": ("push", "refs/tags/v1.0.1", "tag"),
    "release-published": ("release", "refs/tags/v1.0.1", "tag"),
    "manual": ("workflow_dispatch", "refs/heads/main", "branch"),
    "pull-request": ("pull_request", "refs/pull/7/merge", "branch"),
}


@pytest.mark.parametrize(
    ("case", "expected"),
    (
        ("tag-release", "main"),
        ("release-published", "main"),
        ("manual", ""),
        ("pull-request", ""),
    ),
)
def test_release_docs_build_main_head_not_the_tag(case: str, expected: str) -> None:
    """A release build never rolls the site back past a docs fix on main (S131)."""
    event, ref, ref_type = _EVENTS[case]
    checkout = workflow_step(workflow_job(_workflow(), "build"), "Checkout repository")
    resolved = _evaluate(
        (checkout.get("with") or {}).get("ref", ""), event=event, ref=ref, ref_type=ref_type
    )

    assert resolved == expected


def test_every_pages_deploy_shares_one_queue() -> None:
    """A tag deploy and a manual main deploy serialize; PR builds stay separate."""
    concurrency = _workflow()["concurrency"]
    group = concurrency["group"]
    deploy_groups = {
        _evaluate(group, event=event, ref=ref, ref_type=ref_type)
        for case, (event, ref, ref_type) in _EVENTS.items()
        if case != "pull-request"
    }
    pr_group = _evaluate(group, event="pull_request", ref="refs/pull/7/merge", ref_type="branch")

    assert len(deploy_groups) == 1
    assert pr_group not in deploy_groups
    assert concurrency["cancel-in-progress"] is False
    assert concurrency.get("queue") == "max"
