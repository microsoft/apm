"""The retired render table is add-only (#6382).

A released :data:`RETIRED_RENDERS` entry is pinned here by its fields and by
the digest of what it renders from a fixed input. Editing, removing or
reordering a pinned entry fails; a new shape is appended to the table and
pinned here in the same change.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.install import retired_renders
from apm_cli.install.retired_renders import RETIRED_RENDERS, RenderInputs, RetiredRender

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-retired-render-stale")]

# One fixed input every renderer of a (target, primitive) is pinned against.
_SAMPLES = {
    ("copilot", "hooks"): {
        "payload": {"hooks": {}, "description": "sample"},
        "hooks": {
            "PreToolUse": [
                {
                    "hooks": [{"type": "command", "command": "a", "timeout": 5}],
                    "matcher": "Bash",
                }
            ],
            "preToolUse": [{"hooks": [{"type": "command", "command": "b"}]}],
            "SessionStart": [{"hooks": [{"type": "command", "command": "c"}]}],
        },
        "event_map": {"PreToolUse": "preToolUse", "SessionStart": "sessionStart"},
    },
    ("*", "skills"): {
        "rendered": "Read [the guide](../../../.apm/m/docs/guide.md) and [notes](n.md#top).\n",
        "links": {"../../../.apm/m/docs/guide.md": "../../../../real/.apm/m/docs/guide.md"},
    },
}

# Released entries, in table order: (id, target, primitive, retired_in, retired_by, digest).
_RELEASED = (
    (
        "copilot-hooks-nested-groups",
        "copilot",
        "hooks",
        "0.41.0",
        "#6162",
        "d671f3b1ddfd4ce3e61bfdce37dac49696b048276307b0f67fe3aefe48608629",
    ),
    (
        "pre-7410-link-spelling",
        "*",
        "skills",
        "1.0.1",
        "#7410",
        "0ce27210cbf57dced6570c4b0b7658f53361ec909610fe216e88d8e110e66a45",
    ),
    (
        "pre-7705-parenthesised-link",
        "*",
        "skills",
        "1.0.2",
        "#7707",
        "0ce27210cbf57dced6570c4b0b7658f53361ec909610fe216e88d8e110e66a45",
    ),
)


def _pin(entry: RetiredRender) -> tuple[str, ...]:
    sample = _SAMPLES[(entry.target, entry.primitive)]
    rendered = entry.render(RenderInputs(entry.target, entry.primitive, sample).values)
    digest = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
    return (entry.id, entry.target, entry.primitive, entry.retired_in, entry.retired_by, digest)


def _ratchet(table: tuple[RetiredRender, ...]) -> list[str]:
    """Why *table* breaks the add-only rule against :data:`_RELEASED`."""
    problems = [
        f"released entry {released[0]!r} was edited, removed or moved"
        for index, released in enumerate(_RELEASED)
        if index >= len(table) or _pin(table[index]) != released
    ]
    problems += [
        f"new entry {entry.id!r} is not pinned in _RELEASED" for entry in table[len(_RELEASED) :]
    ]
    if len({entry.id for entry in table}) != len(table):
        problems.append("entry ids must be unique")
    return problems


def test_the_table_keeps_every_released_entry_unchanged() -> None:
    assert _ratchet(RETIRED_RENDERS) == []


def _edited_render(table):
    first = table[0]
    return (replace(first, render=lambda values: first.render(values) + " "), *table[1:])


@pytest.mark.parametrize(
    "mutate",
    [
        lambda table: (replace(table[0], retired_in="0.40.0"), *table[1:]),
        _edited_render,
        lambda table: table[1:],
        lambda table: (*table, replace(table[0], id="unpinned-shape")),
    ],
    ids=["edited-field", "edited-render", "removed", "unpinned-addition"],
)
def test_the_ratchet_rejects_an_edit_removal_or_unpinned_addition(mutate) -> None:
    assert _ratchet(mutate(RETIRED_RENDERS))


def test_a_passing_run_names_advisory_stale_and_policy_warnings_on_separate_lines(
    monkeypatch,
) -> None:
    """generated-marking (#3207), stale-render (#6382) and warn-mode policy keep their lines."""
    from apm_cli.commands import audit
    from apm_cli.policy.models import CheckResult, CIAuditResult

    lines: list[str] = []
    monkeypatch.setattr(audit, "_rich_success", lambda text, **_: lines.append(f"ok:{text}"))
    monkeypatch.setattr(audit, "_rich_warning", lambda text, **_: lines.append(f"warn:{text}"))
    checks = [
        CheckResult(name="generated-marking", passed=True, warned=True, advisory=True, message="m"),
        retired_renders.stale_check(["a.json", "b.json"]),
        CheckResult(name="dependency-allowlist", passed=True, warned=True, message="p"),
    ]

    audit._report_passed(CIAuditResult(checks=checks), 3)

    assert lines == [
        "warn:1 advisory warning(s); they never fail the audit.",
        "warn:3 check(s) passed; 2 stale file(s) from an older apm.",
        "warn:3 check(s) passed; 1 reports violations under 'enforcement: warn' and fail "
        "once the policy switches to block.",
    ]


# One package deploying one Copilot hook file with one locked hash.
_LOCK = """\
lockfile_version: '4'
dependencies:
- repo_url: _local/kit
  name: kit
  source: local
  local_path: ../kit
  deployed_files:
  - {rel}
  deployed_file_hashes:
    {rel}: sha256:{digest}
deployments:
- kind: project-relative
  target: copilot
  value: {rel}
  scope: project
  owners:
  - ../kit
  active_owner: ../kit
  content_hash: sha256:{digest}
""".replace("{digest}", "0" * 64)


def _unreadable(monkeypatch, target) -> None:
    """Every read of *target* fails as an unreadable file does."""
    from pathlib import Path

    real = Path.read_bytes

    def read_bytes(self):
        if self == target:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(
        "apm_cli.utils.content_hash.compute_file_hash",
        lambda path, *a, **k: (_ for _ in ()).throw(PermissionError(13, "denied", str(path))),
    )


_FOLDER = "/p/.agents/skills/p-linked"
_FOUND = "/p/apm_modules/org/p-linked/.apm/context/manual(v2).context.md"
_NEW = "../../../apm_modules/org/p-linked/.apm/context/manual(v2).context.md"


@pytest.mark.parametrize(
    "old",
    [
        "../../context/manual(v2).context.md",
        "../context/manual(v2).context.md",
        ".apm/context/manual(v2).context.md",
        "manual(v2).context.md",
    ],
    ids=["skill-depth", "rule-depth", "root-layout", "bare-name"],
)
def test_a_broken_parenthesised_link_naming_the_target_is_proven(old) -> None:
    """#7906 source-free rule: balanced parentheses, ``("../")*k + tail`` whose
    components end the real target, and a path from the deployed folder that does
    not reach it (the link the pre-#7705 patterns left as written)."""
    assert retired_renders._unrewritten_parenthesised(old, _NEW, _FOUND, _FOLDER)


@pytest.mark.parametrize(
    "old",
    [
        _NEW,  # unchanged
        "../../context/manual.context.md",  # no parenthesis
        "../../context/manual(v2.context.md",  # unbalanced
        "../../context/../context/manual(v2).context.md",  # '..' inside the tail
        "../../context/./manual(v2).context.md",  # '.' inside the tail
        "../../context/other(v2).context.md",  # the tail names another file
        "../../other/manual(v2).context.md",  # the tail names another folder
        "../../../apm_modules/org/p-linked/.apm/context/../context/manual(v2).context.md",
    ],
    ids=[
        "unchanged",
        "no-parenthesis",
        "unbalanced",
        "dotdot-in-tail",
        "dot-in-tail",
        "other-file",
        "other-folder",
        "dotdot-mid-path",
    ],
)
def test_a_link_outside_the_source_free_rule_is_not_proven(old) -> None:
    assert not retired_renders._unrewritten_parenthesised(old, _NEW, _FOUND, _FOLDER)


def test_an_old_link_that_reaches_the_real_target_is_left_to_the_spelling_proof() -> None:
    """Condition (3): today's link names the target through a linked folder; an old
    link spelled from the deployed folder to its REAL path reaches it, so it is not
    a broken pre-#7705 link (only the #7410 spelling proof may claim it)."""
    found = "/store/p-linked/.apm/context/manual(v2).context.md"
    old = "../../../../store/p-linked/.apm/context/manual(v2).context.md"
    assert old != _NEW
    assert not retired_renders._unrewritten_parenthesised(old, _NEW, found, _FOLDER)


def test_two_spellings_of_one_target_render_by_position() -> None:
    """#7906: links are replaced per position, so one target linked twice keeps
    each occurrence's own earlier spelling (a new -> old mapping cannot)."""
    rendered = f"Read [a]({_NEW}) and [b]({_NEW}).\n"
    olds = ["../../context/manual(v2).context.md", _NEW]

    text = retired_renders.PARENTHESISED_LINK.render({"rendered": rendered, "links": olds})

    assert text == f"Read [a]({olds[0]}) and [b]({_NEW}).\n"
