"""``apm outdated`` for oci:// dependencies (#6989 step 7b).

The digest is the pin, so an OCI row is compared only when the user asked for a
tag: the label of its apm.yml line (``oci://reg/repo:<tag>@sha256:...``). The
tag is resolved read-only (one HEAD, mirrors first, then origin); when it now
names another digest the row is ``outdated`` and ``latest`` shows the new
digest. A line without a tag label is ``not-comparable``. Nothing is fetched
or trusted here; ``apm install`` verifies any new digest in full.
"""

from __future__ import annotations

from typing import Any

from ..outdated_row import OutdatedRow

SOURCE = "oci tag"


def _short(digest: str | None) -> str:
    return f"{digest[:19]}..." if isinstance(digest, str) and len(digest) > 19 else digest or "-"


def check_oci_locked_dep(dep: Any, declared: Any, *, settings_loader=None) -> OutdatedRow:
    """One ``apm outdated`` row for the locked oci:// dependency *dep*."""
    from .install import resolve_tag
    from .outcomes import OciError
    from .reference import OciReference

    package = dep.get_unique_key()
    locked = getattr(dep, "resolved_hash", None) or getattr(dep, "resolved_ref", None)
    tag = getattr(declared, "oci_tag", None)
    if not tag:
        return OutdatedRow(
            package=package,
            current=_short(locked),
            latest="-",
            status="not-comparable",
            source="oci digest",
            basis="digest",
        )
    current = f"{tag} {_short(locked)}"
    try:
        if settings_loader is None:
            from .config import load_oci_settings as settings_loader
        settings = settings_loader()
        ref = OciReference(
            host=declared.host,
            port=declared.port,
            repository=declared.repo_url,
            tag=tag,
            digest=declared.reference,
        )
        now = resolve_tag(ref, tag, settings)
    except OciError as exc:
        return OutdatedRow(
            package=package,
            current=current,
            latest="-",
            status="unknown",
            source=SOURCE,
            basis="digest",
            error=f"{exc.outcome.value}: {exc.detail}",
        )
    if now == locked:
        return OutdatedRow(
            package=package,
            current=current,
            latest=current,
            status="up-to-date",
            source=SOURCE,
            basis="digest",
        )
    return OutdatedRow(
        package=package,
        current=current,
        latest=f"{tag} {_short(now)}",
        status="outdated",
        source=SOURCE,
        basis="digest",
    )
