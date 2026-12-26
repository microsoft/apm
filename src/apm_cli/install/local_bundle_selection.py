"""The one rule for whether ``apm uninstall <name>`` selects a local bundle by name (#7277).

Uninstall's selector, its refusal for a replaced bundle path, its retry step and
install's line for a source it could not keep all ask :func:`name_selects`, so a
printed name step is printed only where that command selects the bundle; each
prints it through :func:`name_step`.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from pathlib import Path

from ..bundle.local_bundle import looks_like_local_bundle
from ..models.apm_package import DependencyReference


def is_bundle_path(package: str) -> bool:
    """Any existing bundle-shaped path, with or without ``./``, as install probes it."""
    path = Path(package)
    return path.exists() and looks_like_local_bundle(path)


def is_bare_name(package: str) -> bool:
    return not DependencyReference.is_local_path(package) and not any(
        sep in package for sep in ("/", "@", ":")
    )


def selects_once_moved(name: str, installed: Collection[str]) -> bool:
    """Whether ``apm uninstall <name>`` selects local bundle *name*, one of the
    *installed* slugs of its scope, once no bundle-shaped ``./<name>`` is here."""
    return is_bare_name(name) and name in installed


def name_selects(name: str, installed: Collection[str]) -> bool:
    """Whether ``apm uninstall <name>`` selects local bundle *name* here: a
    bundle-shaped path of that name is selected as a path first. apm.yml and the
    lockfile are never read here."""
    return selects_once_moved(name, installed) and not is_bundle_path(name)


def name_step(names: Sequence[str], *, user_scope: bool) -> str:
    """The printed ``apm uninstall`` step that selects *names* by name: ``-g`` at user
    scope, then ``--`` when a name starts with ``-`` (``--as=-g`` is a valid slot), so
    click reads every name as a package, never as ``-g`` or ``--help``."""
    from ..core.remediation import LOCAL_BUNDLE_UNINSTALL_BY_NAME as by_name

    command = by_name.for_scope(user_scope=user_scope).command.removesuffix(" <installed-name>")
    end = " --" if any(name.startswith("-") for name in names) else ""
    return f"{command}{end} {' '.join(names)}"
