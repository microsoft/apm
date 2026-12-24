"""Canvas extension integration for APM packages (experimental, Copilot-only).

A *canvas* is a GitHub Copilot CLI extension: a directory bundle whose
entry file is ``extension.mjs`` (executable Node.js) plus optional sibling
assets.  Authors place a canvas under ``.apm/extensions/<name>/`` and
``apm install`` deploys it verbatim to ``.github/extensions/<name>/`` so
Copilot CLI can discover it in the session.

Two independent gates protect this surface:

* The ``canvas`` experimental feature flag turns the primitive ON at all
  (feature availability -- NOT a security gate).
* A trust gate enforced via ``allowExecutables`` in ``apm.yml``: a canvas
  shipped by a *dependency* is blocked by default and requires the
  operator to declare it in the ``allowExecutables`` block (using
  ``apm approve <pkg>``).  The author's own first-party (root/local)
  ``.apm/extensions/`` deploys freely once the experimental flag is on.

The integrator is Copilot-only.  At **project scope** a canvas deploys to
``.github/extensions/<name>/``.  At **user scope** (``apm install --global``)
a *dependency-provided* canvas deploys to ``~/.copilot/extensions/<name>/`` so
it is available in every Copilot session; the canvas ``PrimitiveMapping`` lives
solely on the ``copilot`` target.  Global canvas install is intentionally
limited for the MVP: only dependency-provided canvases are supported (so the
dependency lockfile tracks them and uninstall can prune them), the operator
must approve the package via ``allowExecutables`` (the blast radius is the
whole account), and only the default ``~/.copilot`` location is honored (a
custom ``$COPILOT_HOME`` is refused).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.experimental import is_enabled
from apm_cli.core.remediation import CANVAS_EXTENSIONS_BLOCKED, LOCAL_FILE_UNMANAGED
from apm_cli.install.cache_pin import MARKER_FILENAME
from apm_cli.install.deployed_paths import user_link_relpath
from apm_cli.integration import write_seam
from apm_cli.integration.base_integrator import BaseIntegrator, IntegrationResult
from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    validate_path_segments,
)
from apm_cli.utils.paths import portable_relpath

if TYPE_CHECKING:
    from apm_cli.integration.cleanup import DeploymentEvidence
    from apm_cli.integration.targets import TargetProfile

#: Entry file that marks a directory under ``.apm/extensions/`` as a canvas.
CANVAS_MARKER = "extension.mjs"

#: Permitted characters in a canvas directory name. The name becomes a
#: filesystem path segment and a Copilot extension id, so it is kept to a
#: conservative portable set.
_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")

#: Windows reserved device names (case-insensitive). A canvas directory may
#: not use one because the name becomes a path segment.
_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


def _deploy_relpath(path: Path, project_root: Path) -> str:
    """Return *path* relative to *project_root*, preserving followed user-link spelling."""
    return user_link_relpath(path, project_root) or portable_relpath(path, project_root)


def is_canvas_bundle_path(rel: str) -> bool:
    """Return True when a bundle-relative path belongs to a canvas extension.

    Used by the offline / local-bundle install and ``apm unpack`` code
    paths -- which copy bundle files verbatim and do NOT route through
    :class:`CanvasIntegrator` -- to detect executable canvas content so the
    trust gate can be enforced there too.  Without this a vendored bundle
    could smuggle an executable ``extension.mjs`` past the dependency trust
    gate.

    A path is a canvas path when an ``extensions`` segment appears either as
    the first path component (plugin-format bundle, e.g.
    ``extensions/<name>/extension.mjs``) or immediately under a client root
    dot-directory (legacy / direct deploy paths, e.g.
    ``.github/extensions/<name>/extension.mjs``).
    """
    parts = [seg for seg in rel.replace("\\", "/").split("/") if seg]
    for idx, seg in enumerate(parts):
        if seg.lower() != "extensions":
            continue
        if idx == 0:
            return True
        if parts[idx - 1].startswith("."):
            return True
    return False


class CanvasIntegrator(BaseIntegrator):
    """Deploys Copilot canvas extension bundles into ``.github/extensions/``."""

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    @staticmethod
    def find_canvas_bundles(package_path: Path) -> list[Path]:
        """Return canvas bundle directories under ``.apm/extensions/``.

        A bundle is an *immediate* subdirectory of ``.apm/extensions/`` that
        contains an ``extension.mjs`` entry file.  Symlinked bundle
        directories and the base ``extensions/`` directory itself are
        rejected for safety; resolved paths must stay within *package_path*.
        """
        base = package_path / ".apm" / "extensions"
        if not base.is_dir() or base.is_symlink():
            return []
        resolved_root = package_path.resolve()
        bundles: list[Path] = []
        for child in sorted(base.iterdir()):
            if child.is_symlink() or not child.is_dir():
                continue
            if not child.resolve().is_relative_to(resolved_root):
                continue
            marker = child / CANVAS_MARKER
            if marker.is_file() and not marker.is_symlink():
                bundles.append(child)
        return bundles

    # ------------------------------------------------------------------
    # Name validation
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_canvas_name(name: str) -> None:
        """Raise ``PathTraversalError`` / ``ValueError`` for unsafe names."""
        validate_path_segments(name, context="canvas name")
        if not _NAME_RE.match(name):
            raise ValueError(
                f"Invalid canvas name '{name}': only letters, digits, '.', '_' and '-' are allowed"
            )
        if name.startswith(".") or name.endswith("."):
            raise ValueError(f"Invalid canvas name '{name}': must not start or end with '.'")
        if name.lower() in _RESERVED_NAMES:
            raise ValueError(f"Invalid canvas name '{name}': reserved device name")

    # ------------------------------------------------------------------
    # Target-driven API
    # ------------------------------------------------------------------

    def integrate_canvases_for_target(
        self,
        target: TargetProfile,
        package_info,
        project_root: Path,
        *,
        force: bool = False,
        managed_files: set[str] | None = None,
        diagnostics=None,
        scope=None,
        trust_canvas: bool = False,
        is_first_party: bool = False,
        package_name: str = "",
        source_plan=None,
    ) -> IntegrationResult:
        """Deploy canvas bundles for a single *target* (copilot only).

        Returns an empty result (no-op) when the experimental flag is off, the
        target is not copilot, or the mapping is absent.

        Trust model:

        * **Project scope** -- a dependency-provided canvas requires
          *trust_canvas* (resolved via ``allowExecutables`` in the calling
          service); a first-party (root/local) canvas deploys freely once the
          flag is on.
        * **User scope** (``--global``) -- only *dependency-provided* canvases
          deploy, and they ALWAYS require *trust_canvas*. First-party
          user-scope canvases are refused because the user-scope lockfile
          pipeline does not track them, so uninstall could not prune the
          executable bundle. A non-default ``$COPILOT_HOME`` is also refused
          (APM deploys global canvases to ``~/.copilot`` only).
        """
        empty = IntegrationResult(0, 0, 0, [])

        if not is_enabled("canvas"):
            return empty

        mapping = target.primitives.get("canvas")
        if mapping is None or target.name != "copilot":
            return empty

        bundles = self.find_canvas_bundles(Path(package_info.install_path))
        if not bundles:
            return empty

        from apm_cli.core.scope import InstallScope

        is_user = scope is InstallScope.USER
        if is_user:
            if self._copilot_home_is_nondefault():
                self._warn(
                    diagnostics,
                    "Skipping global canvas install: APM deploys global canvases to "
                    "~/.copilot/extensions only, but a non-default $COPILOT_HOME is set. "
                    "Install the canvas at project scope, or unset $COPILOT_HOME.",
                    package_name,
                )
                return empty
            if is_first_party:
                self._warn(
                    diagnostics,
                    "Skipping global canvas install for first-party '.apm/extensions/': "
                    "global (user-scope) canvases are only supported when provided by a "
                    "dependency package so APM can track and later remove them. Package "
                    "the canvas and install it as a dependency with --global.",
                    package_name,
                )
                return empty

        # Trust gate: a canvas is arbitrary executable Node code. At user scope
        # every canvas is dependency-provided (first-party is refused above) and
        # the blast radius is the whole account, so trust is always required. At
        # project scope a first-party canvas is the author's own and deploys
        # freely.
        needs_trust = is_user or not is_first_party
        if needs_trust and not trust_canvas:
            self._emit_trust_block(
                bundles, package_name, project_root, mapping, target, diagnostics
            )
            return empty

        managed = self.normalize_managed_files(managed_files) or set()
        effective_root = mapping.deploy_root or target.root_dir
        extensions_dir = project_root / effective_root / mapping.subdir
        prior_members = self._prior_members_by_bundle(extensions_dir, project_root, managed)

        files_integrated = 0
        files_skipped = 0
        files_adopted = 0
        target_paths: list[Path] = []

        for bundle in bundles:
            outcome = self._deploy_bundle(
                bundle,
                extensions_dir,
                project_root,
                managed=managed,
                force=force,
                diagnostics=diagnostics,
                package_name=package_name,
                target_paths=target_paths,
                source_plan=source_plan,
                prior_members=prior_members.get(bundle.name, ()),
            )
            if outcome == "integrated":
                files_integrated += 1
            elif outcome == "adopted":
                files_adopted += 1
            elif outcome == "skipped":
                files_skipped += 1

        return IntegrationResult(
            files_integrated=files_integrated,
            files_updated=0,
            files_skipped=files_skipped,
            target_paths=target_paths,
            links_resolved=0,
            files_adopted=files_adopted,
        )

    def sync_for_target(
        self,
        target: TargetProfile,
        apm_package,
        project_root: Path,
        managed_files: set[str] | None = None,
        evidence: DeploymentEvidence | None = None,
    ) -> dict[str, int]:
        """Remove APM-managed canvas files for a single *target*.

        Not gated by the experimental flag: uninstall must always be able
        to remove previously-deployed canvases even after the flag is off.
        """
        mapping = target.primitives.get("canvas")
        if mapping is None:
            return {"files_removed": 0, "errors": 0}

        effective_root = mapping.deploy_root or target.root_dir
        prefix = f"{effective_root}/{mapping.subdir}/"
        stats = self.sync_remove_files(
            project_root,
            managed_files,
            prefix=prefix,
            targets=[target],
            evidence=evidence,
        )
        # Remove the now-empty .github/extensions/<name>/ directories left
        # behind once their files are gone.
        if managed_files:
            removed_paths = [
                project_root / rel
                for rel in managed_files
                if rel.replace("\\", "/").startswith(prefix)
                and BaseIntegrator.validate_deploy_path(rel, project_root, targets=[target])
            ]
            BaseIntegrator.cleanup_empty_parents(
                removed_paths, stop_at=project_root / effective_root
            )
        return stats

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _deploy_bundle(
        self,
        bundle: Path,
        extensions_dir: Path,
        project_root: Path,
        *,
        managed: set[str],
        force: bool,
        diagnostics,
        package_name: str,
        target_paths: list[Path],
        source_plan=None,
        prior_members: tuple[str, ...] | list[str] = (),
    ) -> str:
        """Deploy one canvas bundle atomically.

        Returns one of ``"integrated"``, ``"adopted"`` or ``"skipped"``.
        The bundle is treated as a unit: all source files are planned and
        validated first, and any unmanaged collision skips the *whole*
        bundle (unless *force*) so a half-new/half-old executable extension
        is never produced.
        """
        name = bundle.name
        try:
            self._validate_canvas_name(name)
        except (PathTraversalError, ValueError) as exc:
            self._warn(diagnostics, f"Skipping canvas '{name}': {exc}", package_name)
            return "skipped"

        canvas_root = extensions_dir / name
        try:
            ensure_path_within(canvas_root.parent.resolve() / name, extensions_dir.resolve())
        except PathTraversalError as exc:
            self._warn(
                diagnostics, f"Rejected canvas target path for '{name}': {exc}", package_name
            )
            return "skipped"

        planned = self._plan_bundle_files(
            bundle,
            canvas_root,
            project_root,
            diagnostics,
            name,
            package_name,
            source_plan=source_plan,
        )
        if planned is None:
            return "skipped"
        if not planned:
            # Bundle had only the marker filtered out / no copyable content.
            return "skipped"

        # A planned destination that already exists as a directory (or other
        # non-regular file) cannot be overwritten by ``shutil.copyfile`` --
        # even under ``--force``.  Treat it as an unsafe collision and skip
        # the whole bundle so we never crash mid-deploy and leave a
        # half-written executable extension behind.
        non_file = next(
            (rel for _src, dest, rel in planned if dest.exists() and not dest.is_file()),
            None,
        )
        if non_file is not None:
            self._warn(
                diagnostics,
                f"Skipping canvas '{name}' -- a directory exists at {non_file} "
                "where a file is expected; cannot overwrite safely.",
                package_name,
            )
            return "skipped"

        # The one same-name claim gate (#6693): a bundle another package already claims
        # is skipped whole, even under --force, so the lock records the bytes on disk.
        lost = [
            rel
            for src, dest, rel in planned
            if self._lost_same_name_claim(
                dest,
                rel,
                diagnostics,
                contested=not (dest.is_file() and self.is_content_identical_to_source(dest, src)),
            )
        ]
        if lost:
            return "skipped"

        # Atomic collision pre-pass: a single symlink refusal or unmanaged
        # collision skips the entire bundle before anything is written.
        for _src, dest, rel in planned:
            verdict = BaseIntegrator.collision_verdict(dest, rel, managed, force)
            if verdict == "refuse":
                self._warn(
                    diagnostics,
                    f"Skipping canvas '{name}' -- destination {rel} is a symlink.",
                    package_name,
                )
                return "skipped"
            if verdict == "skip":
                self._warn(
                    diagnostics,
                    f"Skipping canvas '{name}' -- local file exists at {rel} "
                    f"(not managed by APM). {LOCAL_FILE_UNMANAGED.sentence()}",
                    package_name,
                )
                return "skipped"

        # A kept member (planned or dropped) leaves the whole bundle as it is.
        dropped = self._dropped_members(planned, project_root, prior_members)
        if self._keeps_edited_bundle(planned, dropped, force, diagnostics, target_paths):
            return "skipped"

        # Adopt when every planned file already exists byte-identical: keep
        # tracking the files in deployed_files without rewriting them.
        if all(self.is_content_identical_to_source(dest, src) for src, dest, _rel in planned):
            for _src, dest, _rel in planned:
                target_paths.append(dest)
            return "adopted"

        for src, dest, _rel in planned:
            write_seam.mkdir(dest.parent, parents=True, exist_ok=True)
            # Guard: reject dest if it is a symlink (TOCTOU defence --
            # a symlink could redirect shutil.copyfile to an arbitrary
            # location outside the project root).
            if dest.exists() and dest.is_symlink():
                self._warn(
                    diagnostics,
                    f"Skipping canvas '{name}' -- destination {_rel} is a symlink.",
                    package_name,
                )
                return "skipped"
            write_seam.copyfile(src, dest)
            self.note_rendered_write(dest)
            target_paths.append(dest)
        return "integrated"

    def _keeps_edited_bundle(
        self,
        planned: list[tuple[Path, Path, str]],
        dropped: list[tuple[Path, str]],
        force: bool,
        diagnostics,
        target_paths: list[Path],
    ) -> bool:
        """Leave a bundle whole when any member is an edit install must keep (#4626).

        Each member goes through the shared overwrite gate, which names a kept
        member and carries its prior lock entry; the bundle's other deployed
        members stay as they are, so a half-updated extension never runs. A
        kept edit that holds back other new content (a changed, new or
        dropped member) blocks the install. A member the new version drops is
        judged too (its own bytes are its render) and is retained with its
        prior claim whenever the bundle is kept.
        """
        if self._overwrite_gate is None:
            return False
        held_back = bool(dropped) or any(
            self._brings_new_content(dest, src, rel) for src, dest, rel in planned
        )
        kept_dropped = [
            path
            for path, rel in dropped
            if not force
            and self.keeps_unproven_file(
                path, path, rel, force, diagnostics, target_paths, held_back=True
            )
        ]
        kept = [
            dest
            for src, dest, rel in planned
            if self.keeps_edited_output(
                dest, src, rel, force, diagnostics, target_paths, held_back=held_back
            )
        ]
        if not kept and not kept_dropped:
            return False
        target_paths.extend(
            dest for _src, dest, _rel in planned if dest not in kept and dest.is_file()
        )
        target_paths.extend(path for path, _rel in dropped if path not in kept_dropped)
        return True

    def _brings_new_content(self, dest: Path, src: Path, rel: str) -> bool:
        """Whether *src* differs from what APM last deployed at *dest*.

        The deployed bytes are this checkout's receipt, else a pre-0.37 lock's
        recorded hash (#4398), else the bytes on disk.
        """
        if not dest.is_file():
            return True
        gate = self._overwrite_gate
        legacy = gate.session.legacy_recorded_hash(rel) if gate and gate.session else None
        baseline = self._receipted_hash(dest) or legacy or self._file_hash(dest)
        return baseline != self._file_hash(src)

    @staticmethod
    def _prior_members_by_bundle(
        extensions_dir: Path, project_root: Path, managed: set[str]
    ) -> dict[str, list[str]]:
        """Partition the managed canvas claims by bundle name once per call."""
        prefix = _deploy_relpath(extensions_dir, project_root) + "/"
        members: dict[str, list[str]] = {}
        for rel in managed:
            if rel.startswith(prefix):
                name = rel[len(prefix) :].split("/", 1)[0]
                members.setdefault(name, []).append(rel)
        return members

    @staticmethod
    def _dropped_members(
        planned: list[tuple[Path, Path, str]],
        project_root: Path,
        prior_members: tuple[str, ...] | list[str],
    ) -> list[tuple[Path, str]]:
        """This bundle's managed members on disk that the new version no longer ships."""
        shipped = {rel for _src, _dest, rel in planned}
        return [
            (project_root / rel, rel)
            for rel in sorted(prior_members)
            if rel not in shipped and (project_root / rel).is_file()
        ]

    def _plan_bundle_files(
        self,
        bundle: Path,
        canvas_root: Path,
        project_root: Path,
        diagnostics,
        name: str,
        package_name: str = "",
        source_plan=None,
    ) -> list[tuple[Path, Path, str]] | None:
        """Walk *bundle* and return ``(src, dest, rel)`` triples to copy.

        Returns ``None`` when a containment / safety check fails (the whole
        bundle is then skipped by the caller).  Symlinks and the
        ``.apm-pin`` cache marker are excluded, mirroring
        ``security.gate.ignore_non_content``.
        """
        planned: list[tuple[Path, Path, str]] = []
        for src in sorted(bundle.rglob("*")):
            if src.is_symlink():
                continue
            if src.name == MARKER_FILENAME:
                continue
            if not src.is_file():
                continue
            if source_plan is not None and not source_plan.includes(
                portable_relpath(src, source_plan.source_root)
            ):
                continue
            rel_within = src.relative_to(bundle)
            dest = canvas_root / rel_within
            try:
                ensure_path_within(dest, canvas_root)
            except PathTraversalError as exc:
                self._warn(
                    diagnostics,
                    f"Rejected canvas file path in '{name}': {exc}",
                    "",
                )
                return None
            rel = _deploy_relpath(dest, project_root)
            planned.append((src, dest, rel))
        return planned

    def _emit_trust_block(
        self,
        bundles: list[Path],
        package_name: str,
        project_root: Path,
        mapping,
        target: TargetProfile,
        diagnostics,
    ) -> None:
        """Record a diagnostic explaining why dependency canvases were blocked."""
        if diagnostics is None:
            return
        effective_root = mapping.deploy_root or target.root_dir
        names = ", ".join(sorted(b.name for b in bundles))
        deploy_dir = f"{effective_root}/{mapping.subdir}/"
        pkg = package_name or "dependency"
        diagnostics.warn(
            message=(
                f"Blocked {len(bundles)} canvas extension(s) ({names}) from '{pkg}': "
                f"canvas extensions are executable {CANVAS_MARKER} code and are not "
                "trusted by default. "
                f"{CANVAS_EXTENSIONS_BLOCKED.bind(package=pkg, deploy_dir=deploy_dir).sentence()}"
            ),
            package=package_name or "",
        )

    @staticmethod
    def _copilot_home_is_nondefault() -> bool:
        """Return True when ``$COPILOT_HOME`` points somewhere other than ~/.copilot.

        APM deploys global canvases to ``~/.copilot/extensions`` (home-relative
        so the lockfile records a clean, prunable path).  A custom
        ``$COPILOT_HOME`` would make Copilot scan a different directory and
        would also break the home-relative lockfile encoding, so global canvas
        install is refused in that case for the MVP.  An unset (or empty)
        ``$COPILOT_HOME`` resolves to the default and is allowed.
        """
        from apm_cli.integration.targets import user_root_is_default

        return not user_root_is_default("copilot")

    @staticmethod
    def _warn(diagnostics, message: str, package_name: str) -> None:
        """Emit a warning through diagnostics when available, else console."""
        if diagnostics is not None:
            diagnostics.warn(message=message, package=package_name or "")
        else:
            from apm_cli.utils.console import _rich_warning

            _rich_warning(message)
