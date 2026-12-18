"""Root declaration checks the resolver runs before fetching any package.

A repository declared beside its own subdirectory package (#3699) and two
marketplace declarations sharing one Git source (#6406) refuse the install.
When the root declarations pass, an ``apm install`` that held its
``pre-install`` script until now runs it, before the first fetch (#6448).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ..models.dependency.materialization import (
    nested_materialization_pairs,
    nested_root_declaration_message,
)

if TYPE_CHECKING:
    from ..models.apm_package import DependencyReference
    from .dependency_graph import DependencyTree


def dev_root_kept(dep_ref: DependencyReference, selected_keys: set[str]) -> bool:
    """Production wins (#6448): a dev root is kept only while no root already selected
    holds its resolution key; a kept root's key joins *selected_keys*.

    The one rule for both the resolver's root queue and the pre-write nesting check,
    so the check never refuses a dev root the resolver would skip.
    """
    key = dep_ref.get_resolution_key()
    if key in selected_keys:
        return False
    selected_keys.add(key)
    return True


def root_declarations_refused(
    tree: DependencyTree, root_refs: list[DependencyReference], modules_dir: Path
) -> bool:
    """Record nesting roots (#3699) and stop on a shared source (#6406); else release.

    Returns whether the install refuses: also when a root declaration already
    failed to resolve (a root catalog), so no package is fetched before that
    error is reported. Otherwise a ``pre-install`` held by ``apm install`` runs now.
    """
    nested = nested_materialization_pairs(root_refs, modules_dir)
    for outer, inner in nested:
        tree.add_declaration_error(nested_root_declaration_message(outer, inner))
    if nested or tree.shared_marketplace_source or tree.resolution_errors:
        return True  # the held pre-install stays held
    from ..core.lifecycle_scripts import release_pre_install_after_root_checks

    release_pre_install_after_root_checks()
    return False
