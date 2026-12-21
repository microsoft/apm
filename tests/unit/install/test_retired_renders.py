"""The retired render table is add-only (#6382).

A released :data:`RETIRED_RENDERS` entry is pinned here by its fields and by
the digest of what it renders from a fixed input. Editing, removing or
reordering a pinned entry fails; a new shape is appended to the table and
pinned here in the same change.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from pathlib import Path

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


def _claude_outside_home(tmp_path, monkeypatch) -> tuple[Path, str, str]:
    """~/.claude linked to a dotfiles folder outside HOME, one agent deployed in it:
    ``(live agent, today's render, the earlier rule's render)`` (#7597)."""
    home = tmp_path / "home"
    guide = home / ".apm" / "apm_modules" / "p" / "docs" / "guide.md"
    guide.parent.mkdir(parents=True)
    guide.write_text("# Guide\n", encoding="ascii")
    dots = tmp_path / "dotfiles" / "claude"
    (dots / "agents").mkdir(parents=True)
    (home / ".claude").symlink_to(dots, target_is_directory=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    live = home / ".claude" / "agents" / "helper.md"
    today = "Read [the guide](../../../home/.apm/apm_modules/p/docs/guide.md) first.\n"
    earlier = "Read [the guide](../../.apm/apm_modules/p/docs/guide.md) first.\n"
    return live, today, earlier


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory links")
def test_an_earlier_render_checked_out_with_crlf_is_still_proven(tmp_path, monkeypatch) -> None:
    """#7597 (review): the earlier spelling is proven whatever the checkout's line
    endings, as the hash and the final comparison already ignore them."""
    live, today, earlier = _claude_outside_home(tmp_path, monkeypatch)
    crlf = (earlier + "More.\n").replace("\n", "\r\n").encode("ascii")
    live.write_bytes(crlf)

    assert retired_renders.trusts_earlier_spelling(today + "More.\n", crlf, live)


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory links")
def test_a_render_folding_a_link_through_dot_dot_proves_nothing(tmp_path, monkeypatch) -> None:
    """#7597 (review): today's link is read as written, never path-normalized, so a
    ``link/..`` that a symbolic link would send elsewhere is no proof."""
    live, today, earlier = _claude_outside_home(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere" / "deep"
    elsewhere.mkdir(parents=True)
    (tmp_path / "home" / "lnk").symlink_to(elsewhere, target_is_directory=True)
    detour = today.replace("../home/.apm/", "../home/lnk/../.apm/")
    live.write_bytes(earlier.encode("ascii"))

    assert retired_renders.trusts_earlier_spelling(today, earlier.encode("ascii"), live)
    assert not retired_renders.trusts_earlier_spelling(detour, earlier.encode("ascii"), live)
