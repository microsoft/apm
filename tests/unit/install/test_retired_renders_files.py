"""Earlier-render proofs that read the file system (#6382, #7410, #7707, #7906).

Split from ``test_retired_renders.py``, whose ``unit`` marker is for file-system-free
logic: these cases write packages and deployed files under ``tmp_path``.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.install import retired_renders
from apm_cli.install.retired_renders import RETIRED_RENDERS, RenderInputs
from tests.unit.install.test_retired_renders import _SAMPLES

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-retired-render-stale")]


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
    assert not target.exists()  # capturing writes nothing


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
    assert (live / rel).read_text() == "{}\n"  # the proof writes nothing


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
    assert target.read_text() == "{}\n"  # the declined keep writes nothing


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
    assert live.read_bytes() == retired + edit  # the proof writes nothing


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
        rendered, deployed, live, parenthesised_only=True, hash_bound=True
    )
    assert live.read_text(encoding="ascii") == "deployed\n"  # the proof writes nothing


def test_the_earlier_render_proof_discovers_no_package_source(tmp_path, monkeypatch) -> None:
    """#7906: the proof is source-free, so two agents of one package, one affected
    link each, are proven in one invocation without discovering any package source
    (counted at the I/O boundary: no ``*.agent.md`` glob at all)."""
    import pathlib

    from apm_cli.core.invocation_memo import invocation_scope

    live, rendered, old = _parenthesised_world(tmp_path, "agent")
    package = tmp_path / "apm_modules" / "org" / "p-linked"
    (package / ".apm" / "agents" / "q-agent.agent.md").write_text(
        f"Read [the manual]({old}).\n", encoding="ascii"
    )
    live_q = live.parent / "q-agent.md"
    live_q.write_text("deployed\n", encoding="ascii")  # same folder: same rendered links
    deployed = f"Read [the manual]({old}).\n".encode("ascii")
    walks: list[pathlib.Path] = []
    real_glob = pathlib.Path.glob

    def counting_glob(self, pattern, *args, **kwargs):
        if pattern == "*.agent.md":
            walks.append(self)
        return real_glob(self, pattern, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "glob", counting_glob)

    with invocation_scope():
        for agent in (live, live_q):
            assert retired_renders.trusts_earlier_spelling(
                rendered, deployed, agent, parenthesised_only=True, hash_bound=True
            )

    assert walks == []
    assert live_q.read_text(encoding="ascii") == "deployed\n"  # the proof writes nothing


@pytest.mark.parametrize(
    "deployed",
    [
        # A user edit beside a genuine old link: not APM's render.
        b"Read [the manual](../../context/manual(v2).context.md), edited.\n",
        # A one-byte near-miss of the old link text names another file.
        b"Read [the manual](../../context/manual(v3).context.md).\n",
    ],
    ids=["user-edited", "one-byte-near-miss"],
)
def test_a_resembling_parenthesised_link_is_not_claimed(tmp_path, deployed) -> None:
    """#7707 adversarial cells: a changed text span or another file is not claimed."""
    live, rendered, _old = _parenthesised_world(tmp_path, "skill")

    assert not retired_renders.trusts_earlier_spelling(
        rendered, deployed, live, parenthesised_only=True, hash_bound=True
    )
    assert live.read_text(encoding="ascii") == "deployed\n"  # the proof writes nothing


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
        rendered, deployed, live, parenthesised_only=True, hash_bound=True
    )
    assert live.read_text(encoding="ascii") == "deployed\n"  # the proof writes nothing


@pytest.mark.parametrize(
    ("pinned_manual", "live_other_file", "kind"),
    [(True, False, "stale"), (False, False, "modified"), (True, True, "stale")],
    ids=[
        "pinned-copy-proves-stale",
        "pinned-copy-missing-shows-drift",
        "live-cache-entry-is-not-read",
    ],
)
def test_audit_proof_on_a_cold_checkout_checks_the_pinned_copy(
    tmp_path, pinned_manual, live_other_file, kind
) -> None:
    """#7707 review: on a CI checkout with no live ``apm_modules`` the proof
    checks the referenced file in the pinned replay copy, so ``audit --ci``
    does not report an unchanged pre-fix deployment as modified. The file is
    also resolved in the copy: a live cache entry that names another file
    does not change the proof (#7928 review)."""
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
    if live_other_file:
        other = manual.with_name("other.md")
        other.parent.mkdir(parents=True)
        other.write_text("# Other\n", encoding="ascii")
        try:
            manual.symlink_to(other)
        except OSError:
            pytest.skip("symlinks are not available")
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
        rendered, deployed, live, parenthesised_only=True, hash_bound=True
    )
    assert live.read_text(encoding="ascii") == "deployed\n"  # the proof writes nothing


@pytest.mark.parametrize("source", ["project-local", "package"])
def test_a_project_under_an_ancestor_apm_modules_folder_proves_its_earlier_render(
    tmp_path, source
) -> None:
    """#7906 (Copilot on O7): the checkout sits under a folder named ``apm_modules``.
    A project file is checked live and a package file in the pinned copy, by the live
    ``apm_modules`` of this deployment, never by the first such folder in the path, so
    an unchanged earlier render with a parenthesised link is stale, not drift."""
    import os

    from apm_cli.install.drift import DriftFinding

    live, scratch = tmp_path / "apm_modules" / "proj", tmp_path / "scratch"
    rel = ".agents/skills/p-linked/SKILL.md"
    old = "../../context/manual(v2).context.md"
    if source == "project-local":
        manual = live / ".apm" / "context" / "manual(v2).context.md"
        (scratch / "apm_modules").mkdir(parents=True)
    else:
        for root in (live, scratch):
            copy = root / "apm_modules" / "org" / "p-linked" / ".apm" / "context"
            copy.mkdir(parents=True)
            (copy / "manual(v2).context.md").write_text("# Manual\n", encoding="ascii")
        manual = live / "apm_modules" / "org" / "p-linked" / ".apm" / "context"
        manual = manual / "manual(v2).context.md"
    manual.parent.mkdir(parents=True, exist_ok=True)
    manual.write_text("# Manual\n", encoding="ascii")
    deployed = live / rel
    deployed.parent.mkdir(parents=True)
    deployed.write_bytes(f"Read [the manual]({old}).\n".encode("ascii"))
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

    assert [(f.path, f.kind) for f in marked] == [(rel, "stale")]


def test_a_reaching_link_with_no_locked_hash_is_not_an_earlier_render(tmp_path) -> None:
    """#7928 review: with no locked hash binding the bytes, a differing link is judged
    by where it really leads. A link that still reaches today's target by another
    spelling is not a broken pre-#7705 link, so it is not claimed; a caller that
    bound the bytes to their locked hash keeps the judgment by spelling."""
    import os

    live, rendered, _old = _parenthesised_world(tmp_path, "skill")
    context = tmp_path / "apm_modules" / "org" / "p-linked" / ".apm" / "context"
    try:
        (tmp_path / "context").symlink_to(context, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    spelled = "../../../context/manual(v2).context.md"
    assert os.path.isfile(live.parent / spelled)
    deployed = f"Read [the manual]({spelled}).\n".encode("ascii")
    live.write_bytes(deployed)  # the lock's hash holds: only where the link leads decides
    locked = [f"sha256:{hashlib.sha256(deployed).hexdigest()}"]

    assert not retired_renders.trusts_earlier_spelling(rendered, deployed, live, locked=locked)
    assert retired_renders.trusts_earlier_spelling(rendered, deployed, live, hash_bound=True)
    assert live.read_bytes() == deployed  # the proof writes nothing


def test_an_unbound_parenthesised_proof_needs_the_lock_hash_of_the_file(tmp_path) -> None:
    """#7928 review: with no caller-bound hash, a parenthesised link an APM before #7705
    left proves the file only when its bytes hold the one hash the lock records for it;
    other bytes, or no recorded hash, prove nothing."""
    live, rendered, old = _parenthesised_world(tmp_path, "skill")
    deployed = f"Read [the manual]({old}).\n".encode("ascii")
    live.write_bytes(deployed)

    assert retired_renders.trusts_earlier_spelling(
        rendered, deployed, live, locked=[f"sha256:{hashlib.sha256(deployed).hexdigest()}"]
    )
    assert not retired_renders.trusts_earlier_spelling(
        rendered, deployed, live, locked=["sha256:" + "0" * 64]
    )
    assert not retired_renders.trusts_earlier_spelling(rendered, deployed, live)
    assert live.read_bytes() == deployed  # the proof writes nothing
