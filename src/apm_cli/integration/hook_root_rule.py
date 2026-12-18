"""Whether a hook writer reaches its target root: one rule for writers and plans (#5488).

The merged-config writer (``HookIntegrator._integrate_merged_hooks``), the
Kiro per-file writer (``kiro_hook_integrator.integrate_kiro_hooks``) and the
read-only user-scope plan (``install/local_bundle_hooks``) all ask this one
predicate, so a preview can never disagree with the write it predicts.
"""

from __future__ import annotations

from pathlib import Path

# Per-file hook writers that skip a target whose root does not exist yet.
_PER_FILE_OPT_IN = frozenset({"kiro"})


def hook_writer_reaches(target_name: str, target_dir: Path, *, auto_create: bool) -> bool:
    """Whether the hook writer for *target_name* writes into *target_dir*.

    A merge target that requires its directory writes only when it exists (a
    user-owned link counts, as ``exists()`` follows it) or when the target is
    created on demand (``auto_create``); Kiro writes only into an existing
    root; every other writer creates its root.
    """
    from .hook_integrator import _MERGE_HOOK_TARGETS
    from .targets import target_root_selected

    # A root this run selected counts as present: it is created by its first write (#6403).
    present = target_dir.exists() or target_root_selected(target_dir)
    merge = _MERGE_HOOK_TARGETS.get(target_name)
    if merge is not None:
        return not merge.require_dir or auto_create or present
    if target_name in _PER_FILE_OPT_IN:
        return present
    return True
