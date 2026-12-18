"""An install's pre-gate overlay-state writes wait for its commit (#6980, QL (b)).

The harnesses named as hints and the pruned promoted claims used to be written to
.git/apm/harness-overlay.json while the install was still planning, so an install the
policy then refused had changed APM's state (Law C). They are queued now and written
once the install commits, with the same bytes as before.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / ".git").mkdir(parents=True)  # a checkout: its state lives under .git/apm
    return root


def _state(root: Path) -> Path:
    return root / ".git" / "apm" / "harness-overlay.json"


def _bytes(root: Path) -> bytes | None:
    return _state(root).read_bytes() if _state(root).is_file() else None


def test_an_install_records_its_harness_hints_only_once_it_commits(tmp_path: Path) -> None:
    from apm_cli.install.harness_overlay import PersonalChoice, publish_personal
    from apm_cli.install.overlay_hints import new_harness_hints

    root = _repo(tmp_path)
    detected = PersonalChoice(("cursor",), "a .cursor folder")
    new_harness_hints(root, (), ("claude",), detected)  # no install: written at once
    direct = _bytes(root)
    assert direct is not None
    _state(root).unlink()

    ctx = SimpleNamespace(project_root=root, personal_publish=[])
    hints = new_harness_hints(root, (), ("claude",), detected, ctx=ctx)

    assert len(hints) == 1  # named now
    assert _bytes(root) is None  # nothing written while the install may still be refused
    publish_personal(ctx)  # the install commits
    assert _bytes(root) == direct


def test_an_install_prunes_promoted_claims_only_once_it_commits(tmp_path: Path) -> None:
    from apm_cli.install.overlay_state import promoted_claims, stash_promoted

    root = _repo(tmp_path)
    stash_promoted(
        root,
        {"a.md": ("o/p", "sha256:1", (), 0), "b.md": ("o/q", "sha256:2", (), 0)},
        {"a.md": "claude", "b.md": "cursor"},
    )
    stashed = _bytes(root)
    assert stashed is not None
    promoted_claims(root, ["claude"])  # no install: pruned at once
    direct = _bytes(root)
    assert direct != stashed
    _state(root).write_bytes(stashed)

    queued: list = []
    claims = promoted_claims(root, ["claude"], defer=queued.append)

    assert set(claims) == {"a.md"}
    assert _bytes(root) == stashed  # nothing written while the install may still be refused
    for action in queued:  # the install commits
        action()
    assert _bytes(root) == direct


def test_a_refused_install_never_writes_its_pending_hint_or_prune(tmp_path: Path) -> None:
    """Law C (QL (d)): queued in post_deps_local, the hint and the promoted-claim prune
    wait for the release gate; when unmanaged_files: deny refuses, neither is written."""
    from apm_cli.install.frozen_withdrawal import held_until_released
    from apm_cli.install.harness_overlay import PersonalChoice, _after_commit, publish_personal
    from apm_cli.install.overlay_hints import new_harness_hints
    from apm_cli.install.overlay_state import promoted_claims, stash_promoted

    root = _repo(tmp_path)
    stash_promoted(root, {"b.md": ("o/q", "sha256:2", (), 0)}, {"b.md": "cursor"})
    before = _bytes(root)
    ctx = SimpleNamespace(project_root=root, personal_publish=[])

    with pytest.raises(RuntimeError, match="refused"), held_until_released():
        hints = new_harness_hints(
            root, (), ("claude",), PersonalChoice(("cursor",), "a .cursor folder"), ctx=ctx
        )
        promoted_claims(root, ["claude"], defer=lambda action: _after_commit(ctx, action))
        publish_personal(ctx)  # post_deps_local publishes the run's personal state
        raise RuntimeError("refused by unmanaged_files: deny")  # check_before_release

    assert len(hints) == 1  # named to the developer, never recorded
    assert _bytes(root) == before
