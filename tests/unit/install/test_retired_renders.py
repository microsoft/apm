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


def test_captured_inputs_survive_the_live_render_mutating_them(tmp_path) -> None:
    """The live alias merge extends a hook list it was handed (#6382 review)."""
    retired_renders.begin_capture(tmp_path)
    hooks = {"PreToolUse": [], "preToolUse": [{"hooks": [{"type": "command", "command": "a"}]}]}
    target = tmp_path / ".github" / "hooks" / "kit-events.json"

    retired_renders.note_render_inputs(
        "copilot", "hooks", target, payload={"hooks": hooks}, hooks=hooks, event_map={}
    )
    hooks["PreToolUse"].append({"type": "command", "command": "a"})

    captured = retired_renders._CAPTURES.pop(str(tmp_path))[str(target)]
    assert captured.values["hooks"]["PreToolUse"] == []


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


def test_an_unreadable_drifted_file_stays_drift_in_audit(tmp_path, monkeypatch) -> None:
    """The optional stale proof never aborts the report (#6504 review)."""
    from apm_cli.install.drift import DriftFinding

    scratch, live = tmp_path / "scratch", tmp_path / "live"
    rel = ".github/hooks/kit-events.json"
    (live / rel).parent.mkdir(parents=True)
    (live / rel).write_text("{}\n")
    retired_renders.begin_capture(scratch.resolve())
    retired_renders._CAPTURES[str(scratch.resolve())][str(scratch.resolve() / rel)] = RenderInputs(
        "copilot", "hooks", _SAMPLES[("copilot", "hooks")]
    )
    lock = LockFile.from_yaml(_LOCK.format(rel=rel))
    _unreadable(monkeypatch, live / rel)
    finding = DriftFinding(path=rel, kind="modified", inline_diff="(read error: denied)")

    try:
        marked = retired_renders.mark_stale([finding], scratch, live, lock=lock)
    finally:
        retired_renders._CAPTURES.pop(str(scratch.resolve()), None)

    assert marked == [finding]


def test_an_unreadable_file_is_not_kept_by_a_frozen_install(tmp_path, monkeypatch) -> None:
    """The frozen keep declines; the install's own checks then report the file."""
    root = tmp_path.resolve()
    target = root / ".github" / "hooks" / "kit-events.json"
    target.parent.mkdir(parents=True)
    target.write_text("{}\n")
    scope = retired_renders._FrozenScope(root, lock=object(), hashes={})
    retired_renders._FROZEN.append(scope)
    retired_renders._CAPTURES[str(root)] = {
        str(target): RenderInputs("copilot", "hooks", _SAMPLES[("copilot", "hooks")])
    }
    _unreadable(monkeypatch, target)

    try:
        kept = retired_renders.keeps_stale_render(target, "rendered\n")
    finally:
        retired_renders._FROZEN.remove(scope)
        retired_renders._CAPTURES.pop(str(root), None)

    assert kept is False
    assert scope.kept == []


def test_any_owning_render_can_prove_a_retired_file(tmp_path) -> None:
    """Every captured candidate render is tried, not only the first (#6504 review)."""
    rel = ".github/hooks/kit-events.json"
    other = dict(_SAMPLES[("copilot", "hooks")], payload={"hooks": {}, "description": "other"})
    deployed = tmp_path / "live" / rel
    deployed.parent.mkdir(parents=True)
    # Bytes, not write_text: the raw sha256 below must equal the LF-normalized lock hash on Windows.
    deployed.write_bytes(RETIRED_RENDERS[0].render(_SAMPLES[("copilot", "hooks")]).encode())
    lock = LockFile.from_yaml(
        "lockfile_version: '4'\ndeployments:\n- kind: project-relative\n  target: copilot\n"
        f"  value: {rel}\n  scope: project\n  owners: [a]\n  active_owner: a\n"
        f"  content_hash: sha256:{hashlib.sha256(deployed.read_bytes()).hexdigest()}\n"
    )
    first, second = tmp_path / "a", tmp_path / "b"
    renders = [first / rel, second / rel]
    for root, values in ((first, other), (second, _SAMPLES[("copilot", "hooks")])):
        retired_renders.begin_capture(root)
        retired_renders.note_render_inputs("copilot", "hooks", root / rel, **values)
    try:
        owned = retired_renders.retired_render_owned(renders, deployed, lock, rel)
    finally:
        for root in (first, second):
            retired_renders._CAPTURES.pop(str(root), None)

    assert owned is True


def _external_copilot_world(tmp_path, deployed: bytes):
    """User scope with COPILOT_HOME outside HOME: one replayed, locked Copilot hook (#6449)."""
    from apm_cli.install.audit_target_roots import external_replay_root
    from apm_cli.integration.targets import KNOWN_TARGETS

    scratch, home = (tmp_path / "scratch").resolve(), (tmp_path / "home").resolve()
    copilot_home = (tmp_path / "profiles" / "copilot-home").resolve()
    target = replace(KNOWN_TARGETS["copilot"], resolved_deploy_root=copilot_home)
    rel = "hooks/kit-events.json"
    live = copilot_home / rel
    live.parent.mkdir(parents=True)
    live.write_bytes(deployed)
    lock = LockFile.from_yaml(
        "lockfile_version: '4'\ndeployments:\n- kind: target-relative\n  target: copilot\n"
        f"  value: {rel}\n  scope: user\n  owners: [a]\n  active_owner: a\n"
        f"  content_hash: sha256:{hashlib.sha256(live.read_bytes()).hexdigest()}\n"
    )
    replay_root = external_replay_root(scratch, target)
    retired_renders.begin_capture(scratch)
    retired_renders.note_render_inputs(
        "copilot", "hooks", replay_root / rel, **_SAMPLES[("copilot", "hooks")]
    )
    return scratch, home, lock, target, live


@pytest.mark.parametrize(
    ("edit", "kind"), [(b"", "stale"), (b" ", "modified")], ids=["untouched", "edited"]
)
def test_an_external_copilot_home_retired_render_is_stale_only_when_untouched(
    tmp_path, edit, kind
) -> None:
    """The finding names the absolute live path; the capture sits under the replay root (#6449)."""
    from apm_cli.install.drift import DriftFinding

    retired = RETIRED_RENDERS[0].render(_SAMPLES[("copilot", "hooks")]).encode()
    scratch, home, lock, target, live = _external_copilot_world(tmp_path, retired + edit)
    finding = DriftFinding(path=str(live), kind="modified", inline_diff="diff")

    try:
        marked = retired_renders.mark_stale([finding], scratch, home, lock, [target])
    finally:
        retired_renders._CAPTURES.pop(str(scratch), None)

    assert [(f.path, f.kind) for f in marked] == [(str(live), kind)]


@pytest.mark.parametrize("text", ["# No link here.\n", "Read [the guide](../guide.md).\n"])
def test_a_frozen_user_scope_markdown_write_hashes_nothing_more(
    tmp_path, monkeypatch, text
) -> None:
    """#7410 cost: under a frozen user-scope install, writing a Markdown file the lock
    records with the same bytes costs no hash beyond the writer's own, with or without
    links, and writes it as before."""
    import hashlib

    from apm_cli.integration import write_seam

    home, apm_home = tmp_path / "home", tmp_path / "home" / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(apm_home))
    lock = LockFile()
    lock.local_deployed_files = ["plain.md", "frozen.md"]
    recorded = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    lock.local_deployed_file_hashes = {"plain.md": recorded, "frozen.md": recorded}
    lock.write(apm_home / "apm.lock.yaml")
    made: list[str] = []
    real = hashlib.sha256
    monkeypatch.setattr(hashlib, "sha256", lambda *a, **k: (made.append("x"), real(*a, **k))[1])

    def hashes_for(path) -> int:
        made.clear()
        write_seam.write_text_lf(path, text)
        assert path.read_text(encoding="utf-8") == text
        return len(made)

    plain = hashes_for(home / "plain.md")
    with retired_renders.frozen_scope(apm_home / "apm.lock.yaml"):
        assert retired_renders.frozen_user_scope()
        frozen = hashes_for(home / "frozen.md")
    assert frozen == plain


def test_an_extra_parent_segment_is_not_an_unrewritten_parenthesised_link() -> None:
    """#7707 review: only the exact source text is trusted, so an extra
    ``../`` pointing at a different file is refused."""
    source_links = ["../../context/manual(v2).context.md"]
    assert retired_renders._unrewritten_parenthesised(
        "../../context/manual(v2).context.md", source_links, 0, 1
    )
    assert not retired_renders._unrewritten_parenthesised(
        "../../../context/manual(v2).context.md", source_links, 0, 1
    )


def _parenthesised_world(tmp_path, layout: str):
    """A package in ``apm_modules`` whose *layout* file links the manual, deployed."""
    import os

    package = tmp_path / "apm_modules" / "org" / "p-linked"
    manual = package / ".apm" / "context" / "manual(v2).context.md"
    manual.parent.mkdir(parents=True)
    manual.write_text("# Manual\n", encoding="ascii")
    layouts = {
        # layout: (source file, deployed file, link text the source wrote)
        "skill": (
            package / ".apm" / "skills" / "p-linked" / "SKILL.md",
            tmp_path / ".agents" / "skills" / "p-linked" / "SKILL.md",
            "../../context/manual(v2).context.md",
        ),
        "agent": (
            package / ".apm" / "agents" / "p-agent.agent.md",
            tmp_path / ".claude" / "agents" / "p-agent.md",
            "../context/manual(v2).context.md",
        ),
        "nested-skill": (
            package / ".apm" / "skills" / "p-linked" / "docs" / "guide.md",
            tmp_path / ".agents" / "skills" / "p-linked" / "docs" / "guide.md",
            "../../../context/manual(v2).context.md",
        ),
        "root-skill": (
            package / "SKILL.md",
            tmp_path / ".agents" / "skills" / "p-linked" / "SKILL.md",
            ".apm/context/manual(v2).context.md",
        ),
        # Renamed outputs: the source keeps its primitive suffix, the
        # deployed file does not (#7707 review).
        "command": (
            package / ".apm" / "prompts" / "p-cmd.prompt.md",
            tmp_path / ".claude" / "commands" / "p-cmd.md",
            "../context/manual(v2).context.md",
        ),
        "rule": (
            package / ".apm" / "instructions" / "p-rule.instructions.md",
            tmp_path / ".cursor" / "rules" / "p-rule.md",
            "../context/manual(v2).context.md",
        ),
        "codex-agent": (
            package / ".apm" / "agents" / "p-agent.agent.md",
            tmp_path / ".codex" / "agents" / "p-agent.md",
            "../context/manual(v2).context.md",
        ),
    }
    source, live, old = layouts[layout]
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(f"Read [the manual]({old}).\n", encoding="ascii")
    live.parent.mkdir(parents=True)
    live.write_text("deployed\n", encoding="ascii")
    new = os.path.relpath(manual, live.parent).replace("\\", "/")
    return live, f"Read [the manual]({new}).\n", old


@pytest.mark.parametrize(
    "layout",
    ["skill", "agent", "nested-skill", "root-skill", "command", "rule", "codex-agent"],
)
def test_a_parenthesised_link_from_every_layout_is_an_earlier_render(tmp_path, layout) -> None:
    """#7707 final review: install rewrites links for every primitive, so the
    upgrade proof rebuilds the source folder from the deployed file's real
    layout -- agent, nested skill member and root ``SKILL.md`` included."""
    live, rendered, old = _parenthesised_world(tmp_path, layout)
    deployed = f"Read [the manual]({old}).\n".encode("ascii")

    assert retired_renders.trusts_earlier_spelling(
        rendered, deployed, live, parenthesised_only=True
    )


def test_two_affected_links_in_one_agent_package_discover_agents_once(
    tmp_path, monkeypatch
) -> None:
    """#7862 review: agent discovery walks the package root once per proof,
    not once per link. Counted at the I/O boundary: the root ``*.agent.md``
    glob."""
    import os
    import pathlib

    live, _rendered, old = _parenthesised_world(tmp_path, "agent")
    package = tmp_path / "apm_modules" / "org" / "p-linked"
    other = package / ".apm" / "context" / "other(v2).context.md"
    other.write_text("# Other\n", encoding="ascii")
    other_old = "../context/other(v2).context.md"
    (package / ".apm" / "agents" / "p-agent.agent.md").write_text(
        f"Read [the manual]({old}) and [the other]({other_old}).\n", encoding="ascii"
    )
    manual = package / ".apm" / "context" / "manual(v2).context.md"
    new = os.path.relpath(manual, live.parent).replace("\\", "/")
    other_new = os.path.relpath(other, live.parent).replace("\\", "/")
    rendered = f"Read [the manual]({new}) and [the other]({other_new}).\n"
    deployed = f"Read [the manual]({old}) and [the other]({other_old}).\n".encode("ascii")
    walks: list[pathlib.Path] = []
    real_glob = pathlib.Path.glob

    def counting_glob(self, pattern, *args, **kwargs):
        if pattern == "*.agent.md":
            walks.append(self)
        return real_glob(self, pattern, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "glob", counting_glob)

    assert retired_renders.trusts_earlier_spelling(
        rendered, deployed, live, parenthesised_only=True
    )
    assert walks == [package]


@pytest.mark.parametrize(
    ("deployed", "mixed_layout"),
    [
        # A user edit beside a genuine old link: not APM's render.
        (b"Read [the manual](../../context/manual(v2).context.md), edited.\n", False),
        # A one-byte near-miss of the old link text.
        (b"Read [the manual](../../context/manual(v3).context.md).\n", False),
        # The root-skill spelling, from a package with no root SKILL.md.
        (b"Read [the manual](.apm/context/manual(v2).context.md).\n", False),
        # A genuine old link, but the package also has a root SKILL.md, so
        # more than one candidate source folder exists: claim nothing.
        (b"Read [the manual](../../context/manual(v2).context.md).\n", True),
    ],
    ids=["user-edited", "one-byte-near-miss", "wrong-layout", "mixed-layout"],
)
def test_a_resembling_parenthesised_link_is_not_claimed(tmp_path, deployed, mixed_layout) -> None:
    """#7707 adversarial cells: only the exact earlier render is claimed."""
    live, rendered, _old = _parenthesised_world(tmp_path, "skill")
    if mixed_layout:
        package = tmp_path / "apm_modules" / "org" / "p-linked"
        (package / "SKILL.md").write_text("# Root\n", encoding="ascii")

    assert not retired_renders.trusts_earlier_spelling(
        rendered, deployed, live, parenthesised_only=True
    )


@pytest.mark.parametrize(
    ("old", "claimed"),
    [
        # The source links the manual by bare name, resolved through the
        # context registry: that exact text is the earlier render.
        ("manual(v2).context.md", True),
        # The computed relative path the source never wrote is not claimed,
        # even though it names the same file.
        ("../../context/manual(v2).context.md", False),
    ],
    ids=["bare-name-claimed", "computed-not-claimed"],
)
def test_a_parenthesised_link_is_claimed_only_as_the_source_wrote_it(
    tmp_path, old, claimed
) -> None:
    """#7707 final review: the proof reads the actual source file and claims
    only a link target verbatim in it, never a computed spelling."""
    live, rendered, _old = _parenthesised_world(tmp_path, "skill")
    package = tmp_path / "apm_modules" / "org" / "p-linked"
    source = package / ".apm" / "skills" / "p-linked" / "SKILL.md"
    source.write_text("Read [the manual](manual(v2).context.md).\n", encoding="ascii")
    deployed = f"Read [the manual]({old}).\n".encode("ascii")

    assert (
        retired_renders.trusts_earlier_spelling(rendered, deployed, live, parenthesised_only=True)
        is claimed
    )


def test_a_parenthesised_link_with_no_candidate_layout_is_not_claimed(tmp_path) -> None:
    """#7707 review: no candidate source folder on disk means an unknown
    layout, not a missing source -- claim nothing, as for a mixed layout."""
    import shutil

    live, rendered, old = _parenthesised_world(tmp_path, "skill")
    package = tmp_path / "apm_modules" / "org" / "p-linked"
    shutil.rmtree(package / ".apm" / "skills")
    deployed = f"Read [the manual]({old}).\n".encode("ascii")

    assert not retired_renders.trusts_earlier_spelling(
        rendered, deployed, live, parenthesised_only=True
    )


def test_a_source_changed_after_its_seal_is_refused_not_unclaimed(tmp_path) -> None:
    """#7707 review: a sealed source edited after its seal is an integrity
    refusal that propagates, never a quiet claim-nothing."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils.sealed_files import SealedImageChangedError, seal_image

    live, rendered, old = _parenthesised_world(tmp_path, "skill")
    package = tmp_path / "apm_modules" / "org" / "p-linked"
    rel = ".apm/skills/p-linked/SKILL.md"
    source = package / rel
    deployed = f"Read [the manual]({old}).\n".encode("ascii")

    with invocation_scope():
        seal_image(
            package,
            {},
            {rel: hashlib.sha256(source.read_bytes()).hexdigest()},
            owner="p-linked",
        )
        source.write_text(f"Read [the manual]({old}), edited.\n", encoding="ascii")

        with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
            retired_renders.trusts_earlier_spelling(
                rendered, deployed, live, parenthesised_only=True
            )


def test_swapped_parenthesised_links_are_not_claimed(tmp_path) -> None:
    """#7707 review: each old link must match the source's link at the same
    position, so two genuine source links swapped in the deployed file --
    both present in the source -- are not APM's render."""
    import os

    live, _rendered, old = _parenthesised_world(tmp_path, "skill")
    package = tmp_path / "apm_modules" / "org" / "p-linked"
    other = package / ".apm" / "context" / "other(v2).context.md"
    other.write_text("# Other\n", encoding="ascii")
    other_old = "../../context/other(v2).context.md"
    source = package / ".apm" / "skills" / "p-linked" / "SKILL.md"
    source.write_text(f"Read [the manual]({old}) and [the other]({other_old}).\n", encoding="ascii")
    manual = package / ".apm" / "context" / "manual(v2).context.md"
    new = os.path.relpath(manual, live.parent).replace("\\", "/")
    other_new = os.path.relpath(other, live.parent).replace("\\", "/")
    rendered = f"Read [the manual]({new}) and [the other]({other_new}).\n"
    deployed = f"Read [the manual]({other_old}) and [the other]({old}).\n".encode("ascii")

    assert not retired_renders.trusts_earlier_spelling(
        rendered, deployed, live, parenthesised_only=True
    )


@pytest.mark.parametrize(
    ("live_link", "pinned_link", "kind"),
    [
        # The edited live cache forges the proof; the pinned copy the
        # replay verified wrote a bare name, so the drift still shows.
        ("../../context/manual(v2).context.md", "manual(v2).context.md", "modified"),
        # The pinned copy wrote the old link and the live cache was
        # edited away from it: the genuine stale render still proves.
        ("manual(v2).context.md", "../../context/manual(v2).context.md", "stale"),
    ],
    ids=["edited-live-cache-shows-drift", "pinned-copy-proves-stale"],
)
def test_audit_proof_reads_the_pinned_replay_copy_not_the_live_cache(
    tmp_path, live_link, pinned_link, kind
) -> None:
    """#7707 review: when audit replays a pinned copy in scratch because
    the live ``apm_modules`` was rejected, the stale-render proof reads
    the source from that pinned copy, never the unverified live file."""
    import os

    from apm_cli.install.drift import DriftFinding

    live, scratch = tmp_path / "live", tmp_path / "scratch"
    rel = ".agents/skills/p-linked/SKILL.md"
    old = "../../context/manual(v2).context.md"
    for root, link in ((live, live_link), (scratch, pinned_link)):
        package = root / "apm_modules" / "org" / "p-linked"
        manual = package / ".apm" / "context" / "manual(v2).context.md"
        manual.parent.mkdir(parents=True)
        manual.write_text("# Manual\n", encoding="ascii")
        source = package / ".apm" / "skills" / "p-linked" / "SKILL.md"
        source.parent.mkdir(parents=True)
        source.write_text(f"Read [the manual]({link}).\n", encoding="ascii")
    deployed = live / rel
    deployed.parent.mkdir(parents=True)
    deployed.write_bytes(f"Read [the manual]({old}).\n".encode("ascii"))
    manual = (
        live / "apm_modules" / "org" / "p-linked" / ".apm" / "context" / "manual(v2).context.md"
    )
    new = os.path.relpath(manual, deployed.parent).replace("\\", "/")
    replayed = scratch / rel
    replayed.parent.mkdir(parents=True)
    replayed.write_text(f"Read [the manual]({new}).\n", encoding="ascii")
    lock = LockFile.from_yaml(
        "lockfile_version: '4'\ndeployments:\n- kind: project-relative\n  target: copilot\n"
        f"  value: {rel}\n  scope: project\n  owners: [a]\n  active_owner: a\n"
        f"  content_hash: sha256:{hashlib.sha256(deployed.read_bytes()).hexdigest()}\n"
    )
    finding = DriftFinding(path=rel, kind="modified", inline_diff="diff")

    marked = retired_renders.mark_stale(
        [finding], scratch, live, lock=lock, pinned_modules=scratch / "apm_modules"
    )

    assert [(f.path, f.kind) for f in marked] == [(rel, kind)]


@pytest.mark.parametrize(
    ("pinned_manual", "kind"),
    [(True, "stale"), (False, "modified")],
    ids=["pinned-copy-proves-stale", "pinned-copy-missing-shows-drift"],
)
def test_audit_proof_on_a_cold_checkout_checks_the_pinned_copy(
    tmp_path, pinned_manual, kind
) -> None:
    """#7707 review: on a CI checkout with no live ``apm_modules`` the proof
    checks the referenced file in the pinned replay copy, so ``audit --ci``
    does not report an unchanged pre-fix deployment as modified."""
    import os

    from apm_cli.install.drift import DriftFinding

    live, scratch = tmp_path / "live", tmp_path / "scratch"
    rel = ".agents/skills/p-linked/SKILL.md"
    old = "../../context/manual(v2).context.md"
    package = scratch / "apm_modules" / "org" / "p-linked"
    if pinned_manual:
        manual = package / ".apm" / "context" / "manual(v2).context.md"
        manual.parent.mkdir(parents=True)
        manual.write_text("# Manual\n", encoding="ascii")
    source = package / ".apm" / "skills" / "p-linked" / "SKILL.md"
    source.parent.mkdir(parents=True)
    source.write_text(f"Read [the manual]({old}).\n", encoding="ascii")
    deployed = live / rel
    deployed.parent.mkdir(parents=True)
    deployed.write_bytes(f"Read [the manual]({old}).\n".encode("ascii"))
    manual = (
        live / "apm_modules" / "org" / "p-linked" / ".apm" / "context" / "manual(v2).context.md"
    )
    new = os.path.relpath(manual, deployed.parent).replace("\\", "/")
    replayed = scratch / rel
    replayed.parent.mkdir(parents=True)
    replayed.write_text(f"Read [the manual]({new}).\n", encoding="ascii")
    lock = LockFile.from_yaml(
        "lockfile_version: '4'\ndeployments:\n- kind: project-relative\n  target: copilot\n"
        f"  value: {rel}\n  scope: project\n  owners: [a]\n  active_owner: a\n"
        f"  content_hash: sha256:{hashlib.sha256(deployed.read_bytes()).hexdigest()}\n"
    )
    finding = DriftFinding(path=rel, kind="modified", inline_diff="diff")

    marked = retired_renders.mark_stale(
        [finding], scratch, live, lock=lock, pinned_modules=scratch / "apm_modules"
    )

    assert [(f.path, f.kind) for f in marked] == [(rel, kind)]


def test_audit_proof_reads_a_project_local_source_in_place_on_a_cold_checkout(
    tmp_path,
) -> None:
    """#7707 review: audit supplies a pinned modules root even when the
    deployment is the project's own ``.apm/`` primitive; only package
    sources come from the pinned copy, so an unchanged pre-fix local
    deployment still proves stale instead of failing ``audit --ci``."""
    import os

    from apm_cli.install.drift import DriftFinding

    live, scratch = tmp_path / "live", tmp_path / "scratch"
    rel = ".agents/skills/p-local/SKILL.md"
    old = "../../context/manual(v2).context.md"
    manual = live / ".apm" / "context" / "manual(v2).context.md"
    manual.parent.mkdir(parents=True)
    manual.write_text("# Manual\n", encoding="ascii")
    source = live / ".apm" / "skills" / "p-local" / "SKILL.md"
    source.parent.mkdir(parents=True)
    source.write_text(f"Read [the manual]({old}).\n", encoding="ascii")
    deployed = live / rel
    deployed.parent.mkdir(parents=True)
    deployed.write_bytes(f"Read [the manual]({old}).\n".encode("ascii"))
    new = os.path.relpath(manual, deployed.parent).replace("\\", "/")
    replayed = scratch / rel
    replayed.parent.mkdir(parents=True)
    replayed.write_text(f"Read [the manual]({new}).\n", encoding="ascii")
    (scratch / "apm_modules").mkdir()
    lock = LockFile.from_yaml(
        "lockfile_version: '4'\ndeployments:\n- kind: project-relative\n  target: copilot\n"
        f"  value: {rel}\n  scope: project\n  owners: [a]\n  active_owner: a\n"
        f"  content_hash: sha256:{hashlib.sha256(deployed.read_bytes()).hexdigest()}\n"
    )
    finding = DriftFinding(path=rel, kind="modified", inline_diff="diff")

    marked = retired_renders.mark_stale(
        [finding], scratch, live, lock=lock, pinned_modules=scratch / "apm_modules"
    )

    assert [(f.path, f.kind) for f in marked] == [(rel, "stale")]


def test_audit_proof_finds_a_subpath_package_in_the_pinned_copy_on_a_cold_checkout(
    tmp_path,
) -> None:
    """#7707 review: a package installed under a subpath (or an Azure
    DevOps org/project/repo) keeps its full path inside the pinned copy,
    so the proof finds its source instead of truncating the root to the
    first two folders below ``apm_modules``."""
    import os

    from apm_cli.install.drift import DriftFinding

    live, scratch = tmp_path / "live", tmp_path / "scratch"
    rel = ".agents/skills/p-child/SKILL.md"
    old = "../../context/manual(v2).context.md"
    package = scratch / "apm_modules" / "org" / "repo" / "packages" / "child"
    manual = package / ".apm" / "context" / "manual(v2).context.md"
    manual.parent.mkdir(parents=True)
    manual.write_text("# Manual\n", encoding="ascii")
    source = package / ".apm" / "skills" / "p-child" / "SKILL.md"
    source.parent.mkdir(parents=True)
    source.write_text(f"Read [the manual]({old}).\n", encoding="ascii")
    deployed = live / rel
    deployed.parent.mkdir(parents=True)
    deployed.write_bytes(f"Read [the manual]({old}).\n".encode("ascii"))
    live_manual = (
        live
        / "apm_modules"
        / "org"
        / "repo"
        / "packages"
        / "child"
        / ".apm"
        / "context"
        / "manual(v2).context.md"
    )
    new = os.path.relpath(live_manual, deployed.parent).replace("\\", "/")
    replayed = scratch / rel
    replayed.parent.mkdir(parents=True)
    replayed.write_text(f"Read [the manual]({new}).\n", encoding="ascii")
    lock = LockFile.from_yaml(
        "lockfile_version: '4'\ndeployments:\n- kind: project-relative\n  target: copilot\n"
        f"  value: {rel}\n  scope: project\n  owners: [a]\n  active_owner: a\n"
        f"  content_hash: sha256:{hashlib.sha256(deployed.read_bytes()).hexdigest()}\n"
    )
    finding = DriftFinding(path=rel, kind="modified", inline_diff="diff")

    marked = retired_renders.mark_stale(
        [finding], scratch, live, lock=lock, pinned_modules=scratch / "apm_modules"
    )

    assert [(f.path, f.kind) for f in marked] == [(rel, "stale")]


def test_a_primitive_named_ancestor_folder_does_not_pick_the_layout(tmp_path) -> None:
    """#7707 review: the source layout comes from the path below the
    deployment root, so a project under a folder named ``agents`` still
    deploys its command from ``.apm/prompts``."""
    import os

    project = tmp_path / "agents" / "project"
    package = project / "apm_modules" / "org" / "p-linked"
    manual = package / ".apm" / "context" / "manual(v2).context.md"
    manual.parent.mkdir(parents=True)
    manual.write_text("# Manual\n", encoding="ascii")
    old = "../context/manual(v2).context.md"
    source = package / ".apm" / "prompts" / "p-cmd.prompt.md"
    source.parent.mkdir(parents=True)
    source.write_text(f"Read [the manual]({old}).\n", encoding="ascii")
    live = project / ".claude" / "commands" / "p-cmd.md"
    live.parent.mkdir(parents=True)
    live.write_text("deployed\n", encoding="ascii")
    new = os.path.relpath(manual, live.parent).replace("\\", "/")
    rendered = f"Read [the manual]({new}).\n"
    deployed = f"Read [the manual]({old}).\n".encode("ascii")

    assert retired_renders.trusts_earlier_spelling(
        rendered, deployed, live, parenthesised_only=True
    )
