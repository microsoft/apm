"""One Git source per root marketplace declaration: the shared-source refusal owner (#6406).

``apm.lock.yaml`` records one marketplace label per Git source, so two root
declarations that resolve to the same source (``review@acme`` and
``review@mirror`` listing one repository) could install and then never update.
Install refuses that ``apm.yml`` before fetching any package; ``apm update``
names the same cause for a project an earlier apm let into that state.
"""

from __future__ import annotations


def declaration_label(marketplace: str | None, package: str | None) -> str:
    """The ``package@marketplace`` label a user declares and a lock row records."""
    return f"{package}@{marketplace}"


def same_declaration(
    marketplace: str | None, package: str | None, other: str | None, other_package: str | None
) -> bool:
    """Whether two ``package@marketplace`` declarations name the same package.

    Both names compare case-insensitively, as marketplace and plugin lookups
    and the lock's marketplace rows do.
    """
    return (marketplace or "").casefold() == (other or "").casefold() and (
        package or ""
    ).casefold() == (other_package or "").casefold()


def shared_source_message(first: str, second: str, source: str) -> str:
    """Name both declarations, the source they share, and how to recover.

    Keeping one declaration is not enough for a project an earlier apm let in:
    ``apm install`` must record the survivor before ``apm update`` can verify it.
    The recovery names the commands of the scope that was refused (#6483).
    """
    from apm_cli.core.remediation import MARKETPLACE_SHARED_SOURCE

    from .catalog_origin import invocation_user_scope

    if invocation_user_scope():
        remedy = MARKETPLACE_SHARED_SOURCE.with_command("apm install -g").bind(
            manifest="~/.apm/apm.yml", lock="~/.apm/apm.lock.yaml", update="apm update -g"
        )
    else:
        remedy = MARKETPLACE_SHARED_SOURCE.bind(
            manifest="apm.yml", lock="apm.lock.yaml", update="apm update"
        )
    one, other = sorted((first, second))
    return (
        f"{one} and {other} resolve to the same Git source {source}; apm.lock.yaml "
        "records one marketplace per Git source, so the project could not be updated. "
        f"{remedy.sentence()}"
    )
