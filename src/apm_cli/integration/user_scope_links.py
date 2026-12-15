"""User-scope link policy over the target registry's harness roots (#5578, #5587)."""

from __future__ import annotations

import posixpath
from contextlib import AbstractContextManager
from pathlib import Path

from apm_cli.integration.targets import (
    KNOWN_TARGETS,
    TargetProfile,
    configured_user_root,
    scoped_profile_or_none,
)
from apm_cli.utils.path_security import PathTraversalError


def enter_user_scope_link_policy(user_scope: bool) -> AbstractContextManager[None]:
    """Enter the declared scope's link policy for one command (#5578, #5587).

    At user scope (``-g``) the links a user owns at or below each harness root
    (a dotfiles-managed ``~/.claude``, ``~/.cursor``, or a link inside one)
    are written through and kept. A harness root that is HOME itself
    (``CLAUDE_CONFIG_DIR=$HOME``) contributes only its deployment
    destinations, never HOME as a whole, so package sources under HOME keep
    their link refusal. Project scope, including a project rooted at HOME,
    keeps refusing every link.
    """
    import os
    from contextlib import nullcontext, suppress

    from apm_cli.utils.path_security import following_user_links

    if not user_scope:
        return nullcontext()
    home = Path.home()
    roots = []
    for profile in KNOWN_TARGETS.values():
        scoped = None
        if profile.user_supported and profile.user_root_resolver is None:
            try:
                scoped = scoped_profile_or_none(profile, user_scope=True)
            except PathTraversalError:
                scoped = None
        if scoped is not None:
            roots.extend(_user_link_roots(home, scoped))
            # A linked CODEX_HOME/COPILOT_HOME is followed as configured, by
            # install and cleanup alike, under the same owner check (#5578).
            with suppress(PathTraversalError):
                configured = configured_user_root(profile.name)
                configured = Path(os.path.normpath(configured)) if configured else None
                if configured is not None and not home.is_relative_to(configured):
                    roots.append(configured)
    roots.extend(_user_files_outside_roots())
    return following_user_links(roots)


def _user_files_outside_roots() -> list[Path]:
    """Harness configs no harness root holds (``~/.claude.json``); APM's own state never (R105)."""
    from contextlib import suppress

    from apm_cli.adapters.client.claude import ClaudeClientAdapter

    files: list[Path] = []
    with suppress(PathTraversalError):
        files.append(ClaudeClientAdapter.resolve_user_claude_unresolved_path())
    return files


def _user_link_roots(home: Path, scoped: TargetProfile) -> list[Path]:
    """The deployment destinations of *scoped* whose user links ``-g`` writes through."""
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    root = home / scoped.root_dir
    if Path(posixpath.normpath(root.as_posix())) != home:
        return [root]
    names = {mapping.subdir.split("/")[0] for mapping in scoped.primitives.values()}
    names |= {"hooks"}
    merged = _MERGE_HOOK_TARGETS.get(scoped.name)
    if merged is not None:
        names.add(merged.config_filename)
    return [home / name for name in sorted(names) if name and name != "."]
