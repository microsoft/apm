"""File worlds of the AX family: FTYPE x PROV x SCOPE x PHASE x OP over hook targets.

A row's world is a real prior install of one local-path package that ships a hook
for TGT (and a skill and an instruction), shaped into the PROV state, then an
obstacle of type FTYPE planted on the path PHASE names:

* resolve, download -> the cache entry of the network dependency;
* lock-build, lock-write -> ``apm.lock.yaml`` at the manifest root;
* integrate, cleanup -> the deployed hook file of TGT (OP=compile: the root
  context file compile generated).

Every expectation cites a ruling (QL rulings R81-R106, the regent link matrix).
Paths are found by scanning for the package's marker after a real command, so no
target path or target name is written here; TGT comes from ``KNOWN_TARGETS``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from apm_cli.compilation import user_root_context as _user_root
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.lifecycle.generator.axes_exec import AxContext, Contribution, Expected, run_apm
from tests.utils.durable_tree import durable_tree
from tests.utils.local_package import LocalPackage, LocalPackageFactory

FTYPES = ("regular", "link-in", "link-out", "link-loop", "fifo", "dir", "read-only")
PROVS = ("none", "created", "adopted", "user-edited", "sidecar-missing", "corrupt")
LINKS = frozenset({"link-in", "link-out"})
SPECIALS = frozenset({"link-loop", "fifo", "dir"})
UNPROVABLE = frozenset({"user-edited", "sidecar-missing", "corrupt"})
SIDECAR = "apm-hooks.json"
LOCK = "apm.lock.yaml"
PKG = "g3fw-pkg"
MARK = "g3fw-hook"
INSTR_MARK = "g3fw-instruction"
USER_KEY = "g3fwUserKey"
USER_CMD = "echo g3fw-user"
USER_MATCHER = "g3fwUserMatcher"
OUTSIDE_BYTES = b"g3fw outside target\n"

# A real bundle (QL bundle ruling, RT-HK recipe): the package packed with
# `apm pack --archive`, then `apm install <zip>`. The executor maps this OP to install.
BUNDLE_OP = "bundle-install"
WRITE_OPS = frozenset({"install", "update", BUNDLE_OP})
_CACHE_PHASES = frozenset({"resolve", "download"})
_LOCK_PHASES = frozenset({"lock-build", "lock-write"})
# Directories that are never a deployed hook or compiled file.
_SCAN_SKIP = frozenset({"apm_modules", ".git", ".apm", "cache", "g3fw-src", "g3fw-outside"})


def _hook_command(version: int) -> str:
    return f"echo {MARK}-v{version}"


def _hook_document(version: int) -> dict[str, object]:
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": _hook_command(version)}],
                }
            ]
        }
    }


def user_scope_deploys_hooks(target: str) -> bool:
    """True when TGT's user-scope profile keeps the hooks primitive."""
    profile = KNOWN_TARGETS[target]
    if profile.user_root_resolver is not None:
        return False
    scoped = profile.for_scope(user_scope=True)
    return scoped is not None and "hooks" in scoped.primitives


def merged_config(target: str) -> bool:
    """True when TGT merges hooks into one shared config file (a sidecar sits beside it)."""
    return KNOWN_TARGETS[target].hooks_config_display is not None


def user_scope_compiles_root(target: str) -> bool:
    """True when ``apm compile -g`` writes a root context file for TGT.

    Derived from user_root_context: a user-scope profile, a root-file family that
    is not native-only, and not the claude family (it omits instructions already
    deployed as native rules, so the compiled root may legitimately stay empty).
    """
    profile = KNOWN_TARGETS[target]
    if profile.user_root_resolver is not None:
        return False
    scoped = profile.for_scope(user_scope=True)
    family = None if scoped is None else scoped.compile_family
    roots = getattr(_user_root, "_ROOT_FILENAME", {})
    return family in roots and family not in _native_only_families() and family != "claude"


def _dedup_rules_dir(target: str) -> str | None:
    """The native rules folder TGT keeps instructions in instead of the root file.

    QL G4 (#1984): antigravity reads .agents/rules, so compile dedups the deployed
    instructions out of AGENTS.md (src/apm_cli/core/target_detection.py
    get_dedup_rules_dir). Older code refs without the helper dedup nothing.
    """
    try:
        from apm_cli.core.target_detection import get_dedup_rules_dir
    except ImportError:
        return None
    found = get_dedup_rules_dir(target)
    return None if found is None else found[0]


def _native_only_families() -> frozenset[str]:
    # Older code refs (lane heads, baselines) predate the native-only set; the
    # copilot family has never written a root context there either.
    return getattr(_user_root, "_NATIVE_ONLY_USER_ROOT_FAMILIES", frozenset({"vscode"}))


def obstacle_kind(phase: str, op: str) -> str:
    if phase in _CACHE_PHASES:
        return "cache"
    if phase in _LOCK_PHASES:
        return "lock"
    return "compile" if op == "compile" else "hook"


# ---------------------------------------------------------------- expectations


def _refused(phase: str, verdict: str, ruling: str) -> Expected:
    return Expected(fails_at=phase, exit=1, verdict=verdict, ruling=ruling)


# (OP family, PROV class, drop?) -> the hook-state outcome when no obstacle refuses.
_PROV_OUTCOMES: Mapping[tuple[str, str, bool], tuple[int, str, str]] = {
    ("uninstall", "unprovable", False): (1, "uninstall-refused-edited-or-unprovable", "R94b"),
    ("uninstall", "none", False): (0, "uninstall-entry-deleted-by-user-silent", "R94-S3"),
    ("uninstall", "proven", False): (0, "uninstall-removes-proven-entry", "R94-S1"),
    ("write", "unprovable", True): (0, "drop-keeps-unprovable-named-once", "R94b"),
    ("write", "unprovable", False): (0, "merge-keeps-unprovable-named-once", "R106-3a"),
    ("write", "proven", True): (0, "drop-removes-proven-entry", "R94-S1"),
    ("write", "proven", False): (0, "merge-writes-new-command", "R94-S1"),
}


# Provenance lost with the sidecar of a merged hook config (R133/R132).
SIDECAR_PROVS = frozenset({"sidecar-missing", "corrupt"})


# R132r-b: where v0.39.2 exits non-zero on a corrupt sidecar, that exit is the
# settled behaviour (evidence: v0.39.2 7c7f7993, lifecycle-axes run 46541823196):
# uninstall ("Preserved managed hook path ... cleanup incomplete", every target)
# and the Cursor hook writer ("cannot read hook configuration apm-hooks.json").
SHIPPED_CORRUPT_REFUSAL_TARGETS = frozenset({"cursor"})
assert set(KNOWN_TARGETS) >= SHIPPED_CORRUPT_REFUSAL_TARGETS


def _shipped_corrupt_refusal(cell: Mapping[str, str]) -> bool:
    return cell["OP"] == "uninstall" or cell["TGT"] in SHIPPED_CORRUPT_REFUSAL_TARGETS


def _sidecar_expect(cell: Mapping[str, str]) -> Expected | None:
    """R133 + R132r-a: exit 0 either way; the config file is named only with evidence.

    A corrupt sidecar is evidence. A missing sidecar is evidence only while the
    lock claims hook deployment to that config file, which the check reads from
    the before snapshot. Evidence => exactly one [!] naming the config file
    (R132r-a, the shipped v0.39.2 behaviour); no evidence => silent (R133).
    """
    if cell["PROV"] not in SIDECAR_PROVS or not merged_config(cell["TGT"]):
        return None
    if cell["PROV"] == "corrupt" and _shipped_corrupt_refusal(cell):
        phase = "cleanup" if cell["OP"] == "uninstall" else "integrate"
        refused = _refused(phase, "sidecar-corrupt-shipped-refusal", "R132r-b")
        if cell["OP"] != "uninstall":
            return refused
        # R93s: the shipped partial uninstall is accepted for 0.39.3 (#5663) and
        # pinned so it cannot get worse; a clean refusal (R93) is still better.
        partial = Expected(
            phase, 1, "shipped-partial-uninstall-pinned", ruling="R93s", partial=True
        )
        return dataclasses.replace(refused, alt=(partial,))
    if cell["PROV"] == "corrupt":
        return Expected(None, 0, "sidecar-corrupt-config-named-once", ruling="R132r-a")
    return Expected(None, 0, "sidecar-missing-named-iff-lock-claim", ruling="R133")


# QL 01:30 (R115 extended to bundle-install, classed by the v0.39.2 column): v0.39.2
# keeps the edited per-file hook silently on a bundle install (exit 0, run
# 46541823196, ax-3d5c9c8b9d), so the ruled outcome is class 3: exit 0, the
# edited file byte-unchanged and named once by a [!] diagnostic with a remedy.
BUNDLE_KEPT_RULING = "R132r-b/class3"


def _kept_bundle_file(cell: Mapping[str, str]) -> bool:
    return (
        cell["OP"] == BUNDLE_OP
        and cell["PROV"] == "user-edited"
        and cell["PHASE"] != "cleanup"
        and not merged_config(cell["TGT"])
    )


def _kept_file_update(cell: Mapping[str, str]) -> bool:
    """R115: a local package UPDATED while its per-file hook file was user-edited."""
    return (
        cell["OP"] in ("install", "update")
        and cell["PROV"] == "user-edited"
        and cell["PHASE"] != "cleanup"
        and not merged_config(cell["TGT"])
    )


def _prov_expect(cell: Mapping[str, str]) -> Expected:
    """The hook-state outcome when no obstacle refuses (R94/R94b/R94c/R106-3/R106-6)."""
    op, prov = cell["OP"], cell["PROV"]
    if cell["SCOPE"] == "user" and not user_scope_deploys_hooks(cell["TGT"]):
        return Expected(None, 0, "user-scope-deploys-no-hooks", ruling="R106-4")
    if op == "compile":
        return Expected(None, 0, "compile-hook-state-unchanged", ruling="R106-6(v)")
    if _kept_file_update(cell):
        return Expected("integrate", 1, "update-keeps-edited-file", ruling="R115", partial=True)
    if _kept_bundle_file(cell):
        return Expected(None, 0, "bundle-keeps-edited-file-named-once", ruling=BUNDLE_KEPT_RULING)
    family = "uninstall" if op == "uninstall" else "write"
    klass = "unprovable" if prov in UNPROVABLE else "proven"
    if family == "uninstall" and prov == "none":
        klass = "none"
    drop = family == "write" and cell["PHASE"] == "cleanup"
    sidecar = _sidecar_expect(cell)
    if sidecar is not None:
        return sidecar
    code, verdict, ruling = _PROV_OUTCOMES[(family, klass, drop)]
    if code:
        return _refused("cleanup", verdict, ruling)
    return Expected(None, 0, verdict, ruling=ruling)


def _link_expect(kind: str, scope: str, phase: str, base: Expected) -> Expected:
    if kind == "compile" and scope == "user":
        # QL G7: since aaae9777e0 (#5598) a -g write through a link the user owns at
        # or below a harness root lands in the link's target, the link kept
        # (docs/src/content/docs/reference/cli/install.md, "Dotfiles-managed links").
        return Expected(None, 0, "compile-link-write-through", ruling="R104/#5598")
    if kind == "compile":
        return Expected(None, 0, "compile-retains-link-named", ruling="R106-6(i)")
    if kind == "cache":
        return _cache_expect(phase)
    if kind == "lock":
        # APM's own files are never written through a link, at any scope.
        return _refused(phase, "lock-link-refused-by-name", "R111")
    if scope == "user":
        return Expected(
            base.fails_at,
            base.exit,
            f"{base.verdict}+write-through",
            ruling="R104",
            alt=base.alt,
        )
    return _refused(phase, "hook-link-refused-by-name", "R83/R101")


def _special_expect(kind: str, phase: str) -> Expected:
    if kind == "compile":
        return Expected(
            None,
            0,
            "compile-retains-special-named",
            ruling="R106-6(iii)",
            alt=(_refused(phase, "compile-refuses-special-named", "R106-6(iii)"),),
        )
    if kind == "cache":
        return _cache_expect(phase)
    return _refused(phase, f"{kind}-special-refused-by-name", "R81/R101")


def _cache_expect(phase: str) -> Expected:
    return Expected(
        None,
        0,
        "cache-obstacle-refetched",
        ruling="R106-2",
        alt=(_refused(phase, "cache-obstacle-refused-by-name", "R106-2"),),
    )


def _unowned_cleanup_obstacle(cell: Mapping[str, str]) -> bool:
    """QL G5: PROV=none on a write OP uninstalls first (_shape_provenance), which drops
    the lock entry and, for a per-file hook target, the hook file; the obstacle planted
    there is then the user's (``FileWorld.squatter``), and the cleanup ships no hook
    to that path, so nothing is refused (P-LAW-ownership.preserve_unowned)."""
    return (
        cell["OP"] in WRITE_OPS
        and cell["PHASE"] == "cleanup"
        and cell["PROV"] == "none"
        and cell["FTYPE"] != "regular"
        and obstacle_kind(cell["PHASE"], cell["OP"]) == "hook"
        and not merged_config(cell["TGT"])
    )


def expect(cell: Mapping[str, str]) -> Expected:
    """The ruled outcome of one AX row's file part."""
    if _unowned_cleanup_obstacle(cell):
        return Expected(
            None, 0, "cleanup-keeps-unowned-obstacle", ruling="P-LAW-ownership.preserve_unowned"
        )
    base = _prov_expect(cell)
    if base.ruling in ("R132r-a", "R132r-b", "R133", BUNDLE_KEPT_RULING):
        # The sidecar ruling decides the hook outcome; an obstacle that refuses
        # first (link, special, read-only, cache) is an alternative.
        shadow = _expect_over(cell, Expected(None, 0, "sidecar-shadow", ruling=base.ruling))
        refusals = tuple(
            dataclasses.replace(option, alt=())
            for option in (shadow, *shadow.alt)
            if option.exit != 0
        )
        return dataclasses.replace(base, alt=(*base.alt, *refusals))
    if not base.partial:
        return _expect_over(cell, base)
    # R115 kept-file update; an obstacle that refuses first is the alternative.
    shadow = _expect_over(cell, Expected(None, 0, "r115-shadow", ruling="R115"))
    refusals = tuple(
        dataclasses.replace(option, alt=()) for option in (shadow, *shadow.alt) if option.exit != 0
    )
    return dataclasses.replace(base, alt=refusals)


def _expect_over(cell: Mapping[str, str], base: Expected) -> Expected:
    ftype, scope, phase, op = cell["FTYPE"], cell["SCOPE"], cell["PHASE"], cell["OP"]
    kind = obstacle_kind(phase, op)
    if base.ruling == "R106-4" and kind == "hook":
        return base
    if kind == "cache" and ftype != "regular":
        return _cache_expect(phase)
    if ftype in LINKS:
        if base.exit != 0 and kind in ("hook", "lock"):
            return base
        return _link_expect(kind, scope, phase, base)
    if ftype in SPECIALS:
        return _special_expect(kind, phase)
    if ftype == "read-only":
        if base.exit != 0:
            return base
        primary = Expected(base.fails_at, base.exit, f"{base.verdict}+mode-kept", ruling="R106-1")
        return Expected(
            primary.fails_at,
            primary.exit,
            primary.verdict,
            ruling=primary.ruling,
            alt=(*base.alt, _refused(phase, f"{kind}-read-only-refused-by-name", "R106-1")),
        )
    return base


def not_applicable(cell: Mapping[str, str]) -> str | None:
    """Why a row's world cannot exist (reported N/A, never PASS)."""
    target, prov, op = cell["TGT"], cell["PROV"], cell["OP"]
    family = KNOWN_TARGETS[target].compile_family
    if op == "compile" and (family == "claude" or family in _native_only_families()):
        return f"{target} deploys instructions natively; compile writes no root context"
    if op == "compile" and cell["SCOPE"] == "user" and not user_scope_compiles_root(target):
        return f"apm compile -g writes no root context file for {target}"
    if op == "compile" and cell["SCOPE"] != "user" and _dedup_rules_dir(target) is not None:
        return (
            f"{target} keeps instructions in {_dedup_rules_dir(target)} (#1984); "
            "compile writes none to the root context file"
        )
    if cell["SCOPE"] == "user" and not user_scope_deploys_hooks(target):
        return None
    if merged_config(target):
        return None
    if prov in ("sidecar-missing", "corrupt"):
        return f"{target} writes one hook file per package; it has no shared-config sidecar"
    if prov == "adopted":
        return f"{target} hook files are per package; no user file pre-exists at that path"
    return None


# ---------------------------------------------------------------- world


@dataclass
class FileWorld:
    """Per-row state shared by arrange and check."""

    row: object
    cell: Mapping[str, str]
    expected: Expected
    package: LocalPackage
    hook_source: Path
    instruction_source: Path
    hook_file: Path | None = None
    compiled: Path | None = None
    obstacle: Path | None = None
    link_target: Path | None = None
    outside: Path | None = None
    before_lstat: tuple | None = None
    mode_before: int | None = None
    outside_before: dict[str, bytes] = field(default_factory=dict)
    hook_bytes_before: dict[str, bytes | None] = field(default_factory=dict)
    user_token: str | None = None
    lock_seed: bytes | None = None
    # What install/uninstall name: the package root, or the packed bundle archive.
    install_target: str = ""
    # An unowned file planted where APM writes or cleans its per-package hook file.
    squatter: bool = False

    @property
    def kind(self) -> str:
        return obstacle_kind(self.cell["PHASE"], self.cell["OP"])


_WORLDS: dict[int, FileWorld] = {}


def _scope_base(cell: Mapping[str, str], ctx: AxContext) -> Path:
    return ctx.project if cell["SCOPE"] == "project" else ctx.home


def _manifest_root(cell: Mapping[str, str], ctx: AxContext) -> Path:
    return {"project": ctx.project, "user": ctx.home / ".apm", "home-root": ctx.home}[cell["SCOPE"]]


def _setup_env(ctx: AxContext) -> dict[str, str]:
    """The row env with the host variable spelled bare.

    ENV is the network world's factor and applies to the measured command only;
    the file world's setup must reach its PHASE on refs that predate the R107
    host normalisation (#5606).
    """
    env = dict(ctx.env)
    try:
        from tests.lifecycle.generator.network.hosts import HOSTS
    except ImportError:
        return env
    spec = HOSTS.get(ctx.row.cell.get("HOST", ""))
    if spec is not None and spec.host_variable is not None:
        env[spec.host_variable] = spec.git_host
    return env


def _apm(ctx: AxContext, *argv: str, step: str) -> None:
    result = run_apm(ctx, (*argv, *ctx.scope_flags), _setup_env(ctx))
    if result.returncode != 0:
        blocked = "BLOCKED-BY-NETWORK " if _NETWORK_FAILURE.search(_output(result)) else ""
        raise AssertionError(
            f"{blocked}arrange step {step!r} failed: exit={result.returncode}\n"
            f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
        )


def _marker_files(base: Path, needle: str) -> dict[Path, bytes]:
    """Regular files under *base* holding *needle* (links not followed; sidecar, lock out)."""
    hits: dict[Path, bytes] = {}
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in _SCAN_SKIP]
        for name in filenames:
            path = Path(dirpath, name)
            if name in (SIDECAR, LOCK) or path.is_symlink() or not path.is_file():
                continue
            data = path.read_bytes()
            if needle.encode() in data:
                hits[path] = data
    return hits


def _one(hits: list[Path], what: str) -> Path | None:
    if len(hits) > 1:
        raise AssertionError(f"arrange: {what} found in more than one file: {hits}")
    return hits[0] if hits else None


def _find_hook_file(base: Path, target: str) -> Path | None:
    """The deployed hook file of TGT: the merged config when the profile names one."""
    hits = list(_marker_files(base, MARK))
    display = KNOWN_TARGETS[target].hooks_config_display
    if display is not None:
        hits = [p for p in hits if p.name == Path(display).name]
    return _one(hits, "the hook marker")


def _rewrite_json(path: Path, edit) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))
    edit(document)
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def _marked_entries(node: object):
    """Innermost dicts holding a string value with the hook marker (any target's key)."""
    if isinstance(node, dict):
        if any(isinstance(v, str) and MARK in v for v in node.values()):
            yield node
        for value in node.values():
            yield from _marked_entries(value)
    elif isinstance(node, list):
        for value in node:
            yield from _marked_entries(value)


def _edit_apm_entry(document: dict) -> None:
    edited = list(_marked_entries(document))
    assert edited, "no APM hook entry to edit"
    edited[0]["timeout"] = 30


def _drop_apm_entries(node: object) -> object:
    """Remove every list item that carries the marker (the user deleted APM's entry)."""
    if isinstance(node, list):
        return [_drop_apm_entries(item) for item in node if MARK not in json.dumps(item)]
    if isinstance(node, dict):
        return {key: _drop_apm_entries(value) for key, value in node.items()}
    return node


def _matcher_holders(node: object, chain: tuple[dict, ...] = ()):
    """(marked entry, nearest ancestor-or-self dict with a matcher, or None)."""
    if isinstance(node, dict):
        chain = (*chain, node)
        if any(isinstance(v, str) and MARK in v for v in node.values()):
            yield node, next((d for d in reversed(chain) if "matcher" in d), None)
        for value in node.values():
            yield from _matcher_holders(value, chain)
    elif isinstance(node, list):
        for value in node:
            yield from _matcher_holders(value, chain)


def _user_variant(document: dict) -> dict | None:
    """APM's entries turned into user-owned ones in the target's own format.

    The user entry gets its own command and matcher, so it is no candidate of P
    under R94c (marker, event+matcher or event+recorded command). A format with
    no matcher cannot express such an entry on the same event: None.
    """
    copy = json.loads(json.dumps(document))
    pairs = list(_matcher_holders(copy))
    if not pairs or any(holder is None for _, holder in pairs):
        return None
    for entry, holder in pairs:
        for key, value in list(entry.items()):
            if isinstance(value, str) and MARK in value:
                entry[key] = USER_CMD
        entry.pop("_apm_source", None)
        holder["matcher"] = USER_MATCHER
    return copy


def _seed_user_content(world: FileWorld, path: Path, deployed: dict | None) -> None:
    """Write user-owned content APM must preserve: a user hook entry, else a user key."""
    variant = None if deployed is None else _user_variant(deployed)
    path.parent.mkdir(parents=True, exist_ok=True)
    if variant is not None:
        path.write_text(json.dumps(variant, indent=2) + "\n", encoding="utf-8")
        world.user_token = USER_CMD
        return
    base = _drop_apm_entries(deployed) if deployed is not None else {}
    base[USER_KEY] = 1
    path.write_text(json.dumps(base, indent=2) + "\n", encoding="utf-8")
    world.user_token = USER_KEY


def _uninstall_keep_manifest(world: FileWorld, ctx: AxContext, step: str) -> None:
    """Remove the package's deployed state but keep its declaration for the measured OP."""
    manifest = _manifest_root(world.cell, ctx) / "apm.yml"
    declared = manifest.read_bytes()
    _apm(ctx, "uninstall", world.install_target, step=step)
    manifest.write_bytes(declared)


def _shape_provenance(world: FileWorld, ctx: AxContext, install: tuple[str, ...]) -> None:
    cell, hook = world.cell, world.hook_file
    prov, op, merged = cell["PROV"], cell["OP"], merged_config(cell["TGT"])
    assert hook is not None
    deployed = json.loads(hook.read_text(encoding="utf-8")) if merged else None
    if prov == "none" and op in WRITE_OPS:
        _uninstall_keep_manifest(world, ctx, "probe-uninstall")
        if merged:
            _seed_user_content(world, hook, deployed)
    elif prov == "none":
        if merged:
            _seed_user_content(world, hook, deployed)
        else:
            hook.unlink()
    elif prov == "adopted":
        _uninstall_keep_manifest(world, ctx, "adopt-uninstall")
        _seed_user_content(world, hook, deployed)
        _apm(ctx, *install, step="adopt-install")
    elif prov == "user-edited":
        _rewrite_json(hook, _edit_apm_entry)
    elif prov == "sidecar-missing":
        (hook.parent / SIDECAR).unlink()
    elif prov == "corrupt":
        (hook.parent / SIDECAR).write_text("{not json", encoding="utf-8")


def _bump_package(world: FileWorld) -> None:
    """Make the measured OP write: a new hook command, or (cleanup) no hook at all."""
    cell = world.cell
    manifest = world.package.manifest_path
    data = load_yaml(manifest)
    data["version"] = "0.2.0"
    dump_yaml(data, manifest)
    if cell["OP"] == "compile":
        text = world.instruction_source.read_text(encoding="utf-8")
        world.instruction_source.write_text(text + f"{INSTR_MARK}-v2\n", encoding="utf-8")
    elif cell["OP"] in WRITE_OPS:
        if cell["PHASE"] == "cleanup":
            world.hook_source.unlink()
        else:
            world.hook_source.write_text(
                json.dumps(_hook_document(2), indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )


def bundle_archive(ctx: AxContext, version: int) -> Path:
    return ctx.tmp / f"g3fw-bundle-v{version}.zip"


def _pack(world: FileWorld, ctx: AxContext, version: int) -> Path:
    """Pack the package itself as a Claude-plugin archive at a fixed path (RT-HK recipe)."""
    manifest = world.package.manifest_path
    data = load_yaml(manifest)
    data.update(license="MIT", dependencies={})
    dump_yaml(data, manifest)
    out = ctx.tmp / f"g3fw-pack-v{version}"
    result = ctx.runner.run(
        ("pack", "--archive", "--output", str(out)),
        scenario_id=f"{ctx.row.id}-pack",
        cwd=world.package.root,
        env=_setup_env(ctx),
    )
    archives = sorted(out.rglob("*.zip")) if out.is_dir() else []
    if result.returncode != 0 or len(archives) != 1:
        raise AssertionError(
            f"arrange: pack v{version} exit={result.returncode} archives={archives}\n"
            f"stdout={result.stdout[-800:]!r}\nstderr={result.stderr[-800:]!r}"
        )
    target = bundle_archive(ctx, version)
    os.replace(archives[0], target)
    return target


def _cache_entry(world: FileWorld, ctx: AxContext) -> Path:
    try:
        from tests.lifecycle.generator.network import net_cache_path
    except ImportError:
        return ctx.cache / "git"
    found = net_cache_path(world.row, ctx)
    return found if found is not None else ctx.cache / "git"


def _obstacle_path(world: FileWorld, ctx: AxContext) -> Path | None:
    kind = world.kind
    if kind == "cache":
        return _cache_entry(world, ctx)
    if kind == "lock":
        return _manifest_root(world.cell, ctx) / LOCK
    if kind == "compile":
        return world.compiled
    return world.hook_file


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file() or stat.S_ISFIFO(os.lstat(path).st_mode):
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _absent_content(world: FileWorld) -> bytes:
    """Bytes for an obstacle whose path is absent: a real lock for a lock, else a user file."""
    return world.lock_seed if world.kind == "lock" and world.lock_seed else OUTSIDE_BYTES


def _plant(world: FileWorld, ctx: AxContext, path: Path) -> None:
    ftype = world.cell["FTYPE"]
    outside = ctx.tmp / "g3fw-outside"
    outside.mkdir(exist_ok=True)
    world.outside = outside
    exists = os.path.lexists(path)
    world.squatter = not exists and world.kind == "hook" and ftype != "regular"
    if ftype in LINKS:
        inside_root = _scope_base(world.cell, ctx) / ".g3fw-real"
        holder = outside if ftype == "link-out" else inside_root
        holder.mkdir(parents=True, exist_ok=True)
        real = holder / path.name
        if exists:
            os.replace(path, real)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            real.write_bytes(_absent_content(world))
        os.symlink(real, path)
        world.link_target = real
    elif ftype == "link-loop":
        if exists:
            _remove(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(outside / "loop-b", path)
        os.symlink(path, outside / "loop-b")
    elif ftype == "fifo":
        if exists:
            _remove(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(path)
    elif ftype == "dir":
        if exists:
            _remove(path)
        path.mkdir(parents=True)
    elif ftype == "read-only":
        if not exists:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_absent_content(world))
        path.chmod(0o555 if path.is_dir() else 0o444)
        world.mode_before = stat.S_IMODE(path.stat().st_mode)


def _lstat_key(path: Path) -> tuple:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return ("absent",)
    link = os.readlink(path) if stat.S_ISLNK(info.st_mode) else None
    return (stat.S_IFMT(info.st_mode), info.st_ino, link)


def _hook_state_paths(world: FileWorld, ctx: AxContext) -> list[Path]:
    paths = [_manifest_root(world.cell, ctx) / LOCK]
    if world.hook_file is not None:
        paths += [world.hook_file, world.hook_file.parent / SIDECAR]
    return paths


def _read_regular(path: Path) -> bytes | None:
    try:
        if stat.S_ISREG(os.stat(path).st_mode):
            return path.read_bytes()
    except OSError:
        return None
    return None


def _arrange(world: FileWorld, ctx: AxContext) -> None:
    cell = world.cell
    world.install_target = str(world.package.root)
    install: tuple[str, ...] = ("install", "--parallel-downloads", "0")
    if cell["OP"] == BUNDLE_OP:
        world.install_target = str(_pack(world, ctx, 1))
        # A local-bundle install is an imperative deploy: it takes no download flags.
        install = ("install", world.install_target)
    _apm(ctx, *install, step="prior-install")
    lock = _manifest_root(cell, ctx) / LOCK
    world.lock_seed = lock.read_bytes() if lock.is_file() else None
    base = _scope_base(cell, ctx)
    world.hook_file = _find_hook_file(base, cell["TGT"])
    no_user_hooks = world.expected.ruling == "R106-4" or (
        cell["SCOPE"] == "user" and not user_scope_deploys_hooks(cell["TGT"])
    )
    if world.hook_file is None and not no_user_hooks:
        raise AssertionError("arrange: the prior install deployed no hook file for TGT")
    if cell["OP"] == "compile":
        deployed = _marker_files(base, INSTR_MARK)
        _apm(ctx, "compile", step="prior-compile")
        compiled = _marker_files(base, INSTR_MARK)
        world.compiled = _one(
            [p for p, data in compiled.items() if deployed.get(p) != data], "compiled output"
        )
        if world.compiled is None:
            raise AssertionError(
                "arrange: compile generated no file holding the instruction; "
                f"files with it: {sorted(map(str, compiled))}"
            )
    if world.hook_file is not None:
        _shape_provenance(world, ctx, install)
    _bump_package(world)
    if cell["OP"] == BUNDLE_OP:
        _pack(world, ctx, 2)
    path = _obstacle_path(world, ctx)
    if path is not None:
        world.obstacle = path
        _plant(world, ctx, path)
        world.before_lstat = _lstat_key(path)
    if world.outside is not None:
        world.outside_before = durable_tree(world.outside)
    world.hook_bytes_before = {
        str(p): _read_regular(p) for p in _hook_state_paths(world, ctx) if p != path
    }


def _when_args(cell: Mapping[str, str], package: LocalPackage) -> tuple[str, ...]:
    if cell["OP"] == "uninstall":
        return (str(package.root),)
    # update asks for confirmation; a row is non-interactive.
    return ("--yes",) if cell["OP"] == "update" else ()


def file_prepare(row, ctx: AxContext) -> Contribution:
    """Author the hook carrier package and return this row's file contribution."""
    cell = row.cell
    reason = not_applicable(cell)
    if reason is not None:
        return Contribution(expected=None, na=reason)
    factory = LocalPackageFactory(ctx.tmp / "g3fw-src")
    package = factory.create(PKG, targets=(cell["TGT"],))
    hook_source = factory.add_hook(package, "gate", _hook_document(1))
    factory.add_skill(package, "g3fw", "---\nname: g3fw\ndescription: g3fw skill\n---\n# g3fw\n")
    instruction = factory.add_instruction(
        package, "g3fw", f"---\ndescription: g3fw global instruction\n---\n{INSTR_MARK}-v1\n"
    )
    world = FileWorld(row, cell, expect(cell), package, hook_source, instruction)
    _WORLDS[id(ctx)] = world
    bundle = cell["OP"] == BUNDLE_OP
    return Contribution(
        expected=world.expected,
        deps=() if bundle else ({"path": str(package.root)},),
        when_args=(str(bundle_archive(ctx, 2)),) if bundle else _when_args(cell, package),
        arrange=lambda c: _arrange(world, c),
    )


# ---------------------------------------------------------------- checks


def _output(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _warn_lines(result, needle: str) -> list[str]:
    """Diagnostic lines naming *needle*: [!]/[x] lines and the '+-' items listed under them."""
    return [
        line
        for line in _output(result).splitlines()
        if ("[!]" in line or "[x]" in line or line.lstrip().startswith("+- ")) and needle in line
    ]


def _is_mine(world: FileWorld, effective: Expected | None) -> bool:
    """True when the outcome that applied is this file part's own expectation."""
    if effective is None:
        return True
    if effective == world.expected or effective in world.expected.alt:
        return True
    # QL G8: merge() collapses an all-success row to a bare Expected(), dropping this
    # part's ruling; a success this part also expected is still its own outcome.
    return (
        effective == Expected()
        and world.expected.exit == 0
        and world.expected.ruling == BUNDLE_KEPT_RULING
    )


# Failures of the network dependency that stop a command before it reaches the
# file PHASE (resolve, fetch, host parse, lock commit). Matched on the command's
# own output; a row whose output names its file obstacle is never excused.
_NETWORK_FAILURE = re.compile(
    r"Failed to clone|Failed to download|Invalid Git host|GITHUB_HOST is set to"
    r"|CONNECT tunnel failed|Connection reset|kex_exchange_identification"
    r"|returned error: \d{3}|HTTP \d{3}|Authentication failed|throttle"
    r"|has no resolved commit|rev-parse"
    # #5620 (src/apm_cli/deps/git_remote_ops.py not_git_endpoint_message)
    r"|returned no commits for|returned no Git refs for",
    re.IGNORECASE,
)


def _network_failed_first(world: FileWorld, result) -> bool:
    """True when a non-zero exit came from the network dependency, not the file obstacle."""
    if result.returncode == 0 or _names_a_cause(world, result):
        return False
    return bool(_NETWORK_FAILURE.search(_output(result)))


def _names_a_cause(world: FileWorld, result) -> bool:
    """A refusal names one of the row's refusal causes: the obstacle or the unprovable hook file.

    When both apply (e.g. a linked lock and an unprovable entry on uninstall), the
    first preflight that refuses names its own path; either is truthful.
    """
    out, names = _output(result), []
    if world.obstacle is not None and world.cell["FTYPE"] != "regular":
        names.append(world.obstacle.name)
    if world.hook_file is not None and world.cell["PROV"] in UNPROVABLE:
        names.append(world.hook_file.name)
    return any(name in out for name in names)


def _check_obstacle(world: FileWorld, result, effective: Expected | None) -> list[str]:
    path, problems, ftype = world.obstacle, [], world.cell["FTYPE"]
    if path is None or ftype == "regular":
        return problems
    identity_promised = ftype in LINKS or ftype in SPECIALS
    if identity_promised and world.kind != "cache" and _lstat_key(path) != world.before_lstat:
        problems.append(f"obstacle object changed: {world.before_lstat} -> {_lstat_key(path)}")
    # R104: a user-scope hook link is written through, so its target changes by design.
    wrote_through = result.returncode == 0 and (
        "write-through" in world.expected.verdict
        or (world.cell["SCOPE"] == "user" and ftype in LINKS and world.kind == "hook")
    )
    if (
        world.outside is not None
        and not wrote_through
        and durable_tree(world.outside) != world.outside_before
    ):
        problems.append("bytes outside every APM root changed (link target or loop peer)")
    if world.link_target is not None and not world.link_target.exists():
        problems.append(f"link target deleted: {world.link_target}")
    if world.mode_before is not None and path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode != world.mode_before:
            problems.append(f"read-only mode changed {oct(world.mode_before)} -> {oct(mode)}")
    refused_here = (
        result.returncode != 0
        and _is_mine(world, effective)
        and not _network_failed_first(world, result)
    )
    if refused_here and world.expected.exit == 0 and not world.expected.alt:
        return problems
    if refused_here and not _names_a_cause(world, result):
        problems.append(f"refusal does not name {path.name}")
    if world.kind == "compile" and "write-through" in world.expected.verdict:
        # The link stays (identity above) and its target holds the compiled root:
        # compile -g reads and writes through it (an unchanged root is not rewritten).
        landed = _read_regular(world.link_target) if world.link_target is not None else None
        if result.returncode == 0 and (landed is None or INSTR_MARK.encode() not in landed):
            problems.append(f"R104/#5598: {path.name}'s link target lost the compiled root")
    elif world.kind == "compile" and result.returncode == 0 and ftype != "read-only":
        if not _warn_lines(result, path.name):
            problems.append(f"compile retained {path.name} silently (R106-6)")
    return problems


def _hook_text(world: FileWorld) -> str | None:
    if world.hook_file is None:
        return None
    data = _read_regular(world.hook_file)
    return None if data is None else data.decode("utf-8", "replace")


def _check_merge(world: FileWorld, result, text: str) -> list[str]:
    prov, problems = world.cell["PROV"], []
    if prov in UNPROVABLE:
        old, new = text.count(_hook_command(1)), text.count(_hook_command(2))
        if old != 1 or new != 1:
            problems.append(
                f"R106-3a: the unprovable entry must stay exactly once and the new command "
                f"deploy exactly once; found old x{old}, new x{new}"
            )
        if len(_warn_lines(result, world.hook_file.name)) != 1:
            problems.append("R106-3a: the kept entry is not named exactly once")
    elif _hook_command(2) not in text or _hook_command(1) in text:
        problems.append("merge did not replace the APM entry with the new command")
    return problems


def _check_drop(world: FileWorld, result, text: str) -> list[str]:
    if world.cell["PROV"] in UNPROVABLE:
        problems = []
        if MARK not in text:
            problems.append("R94b: the edited/unprovable entry was removed")
        if len(_warn_lines(result, world.hook_file.name)) != 1:
            problems.append("R94b: the kept entry is not named exactly once")
        return problems
    return ["R94-S1: the proven entry was not removed"] if MARK in text else []


def _check_squatter(world: FileWorld) -> list[str]:
    """P-LAW-ownership.preserve_unowned: cleanup never removes or rewrites a squatter."""
    cleans = world.cell["OP"] == "uninstall" or world.cell["PHASE"] == "cleanup"
    if not world.squatter or not cleans or world.cell["FTYPE"] in SPECIALS:
        return []
    if _read_regular(world.obstacle) != OUTSIDE_BYTES:
        return [f"cleanup removed or rewrote the unowned file at {world.obstacle.name}"]
    return []


def _check_hook_state(world: FileWorld, ctx: AxContext, result) -> list[str]:
    cell, problems = world.cell, []
    if cell["OP"] == "compile":
        after = {str(p): _read_regular(p) for p in _hook_state_paths(world, ctx)}
        changed = [p for p, b in world.hook_bytes_before.items() if after.get(p) != b]
        return [f"R106-6(v): compile changed hook state {changed}"] if changed else []
    text = _hook_text(world)
    if _sidecar_row(world):
        # R133/R132r-a judge exit and naming (_check_r133); here R93 on APM's entry
        # and the user's content: nothing is lost.
        if result.returncode == 0 and text is not None:
            if MARK not in text:
                problems.append("R133: the unprovable entry was removed")
            if world.user_token is not None and world.user_token not in text:
                problems.append(f"user content lost ({world.user_token})")
        return problems
    if result.returncode != 0:
        refused = cell["OP"] == "uninstall" and cell["PROV"] in UNPROVABLE
        if refused and not _names_a_cause(world, result):
            problems.append(f"R94b: the refused uninstall does not name {world.hook_file.name}")
        return problems
    if text is None:
        return problems
    if world.user_token is not None and world.user_token not in text:
        problems.append(f"user content lost ({world.user_token})")
    if cell["OP"] == "uninstall":
        if cell["PROV"] == "none" and any("edited" in w for w in _warn_lines(result, "")):
            problems.append("R94-S3: an edited warning for an entry the user deleted")
        elif cell["PROV"] != "none" and MARK in text:
            problems.append("R94-S1: uninstall left the proven entry")
        return problems
    if cell["PHASE"] == "cleanup":
        return problems + _check_drop(world, result, text)
    return problems + _check_merge(world, result, text)


def _state_root(world: FileWorld, ctx: AxContext) -> tuple[str, str]:
    """(snapshot root name, manifest-root prefix) of the row's scope in the executor trees."""
    scope = world.cell["SCOPE"]
    if scope == "project":
        return "project", ""
    return "home", ".apm/" if scope == "user" else ""


def _lock_entry(raw: bytes | None, kept: str) -> Mapping | None:
    """The lock entry that records a deployed file named *kept*."""
    if raw is None:
        return None
    data = yaml.safe_load(raw) or {}
    entries = data.get("dependencies") if isinstance(data, Mapping) else None
    for entry in entries or ():
        hashes = entry.get("deployed_file_hashes") if isinstance(entry, Mapping) else None
        if isinstance(hashes, Mapping) and any(Path(k).name == kept for k in hashes):
            return entry
    return None


def _check_r115(world: FileWorld, ctx: AxContext, before, after, result) -> list[str]:
    """R115: an update with a kept user-edited file (only valid with a non-zero exit)."""
    root, prefix = _state_root(world, ctx)
    old, new = before[root], after[root]
    kept = world.hook_file.name
    if old == new and len(world.expected.alt) and _names_a_cause(world, result):
        return []  # an obstacle refused first: nothing changed, R93 holds
    problems = []
    named = _warn_lines(result, kept)
    if len(named) != 1:
        problems.append(
            f"R115b: {kept} must be named by exactly one [!]/[x] diagnostic or its child "
            f"line ([i] lines do not count); found: {[m.strip()[:120] for m in named]}"
        )
    if old.get(f"{prefix}apm.yml") != new.get(f"{prefix}apm.yml"):
        problems.append("R115: apm.yml changed")
    entry_old = _lock_entry(old.get(f"{prefix}{LOCK}"), kept)
    entry_new = _lock_entry(new.get(f"{prefix}{LOCK}"), kept)
    if entry_old is None or entry_new is None:
        return [*problems, "R115: no lock entry records the kept file before and after"]
    base = _scope_base(world.cell, ctx)
    for rel, digest in entry_new["deployed_file_hashes"].items():
        if Path(rel).name == kept:
            if digest != entry_old["deployed_file_hashes"].get(rel):
                problems.append(f"R115: the kept file's lock hash changed ({rel})")
        elif digest != compute_file_hash(base / rel):
            problems.append(f"R115: lock hash of {rel} is not its on-disk bytes")
    return problems


def _sidecar_row(world: FileWorld) -> bool:
    cell = world.cell
    return (
        world.hook_file is not None
        and cell["OP"] != "compile"
        and cell["PROV"] in SIDECAR_PROVS
        and merged_config(cell["TGT"])
    )


def _lock_claims(raw: bytes | None, name: str) -> bool:
    """True when a lock entry records a deployed file named *name*."""
    if raw is None:
        return False
    try:
        data = yaml.safe_load(raw) or {}
    except yaml.YAMLError:
        return False
    entries = data.get("dependencies") if isinstance(data, Mapping) else None
    for entry in entries or ():
        if not isinstance(entry, Mapping):
            continue
        hashes = entry.get("deployed_file_hashes")
        paths = [
            *(entry.get("deployed_files") or ()),
            *(hashes if isinstance(hashes, Mapping) else ()),
        ]
        if any(Path(str(path)).name == name for path in paths):
            return True
    return False


INCOMPLETE_CLEANUP = "managed hook cleanup is incomplete"


def _check_kept_bundle_file(world: FileWorld, ctx: AxContext, before, after, result) -> list[str]:
    """Class 3: the edited per-file hook is byte-unchanged and named once by [!]."""
    root, _ = _state_root(world, ctx)
    base = ctx.project if root == "project" else ctx.home
    rel = world.hook_file.relative_to(base).as_posix()
    problems = []
    if before[root].get(rel) != after[root].get(rel):
        problems.append(f"class 3: the edited hook file {rel} changed")
    # QL ruling (20 Dec, G8): the naming is one line that names the kept file and
    # carries the remedy; the [!] prefix is not required (a format nit under the bar).
    name = world.hook_file.name
    named = [line for line in _output(result).splitlines() if name in line]
    if len(named) != 1 or not _KEPT_REMEDY.search(named[0]):
        problems.append(
            f"class 3: {name} must be named by exactly one line carrying the remedy "
            f"('apm install'), found {[line.strip()[:120] for line in named]}"
        )
    return problems


# The remedy of the kept local file (core/remediation.py LOCAL_FILE_UNMANAGED).
_KEPT_REMEDY = re.compile(r"\bapm install\b")


def _check_r93s(world: FileWorld, ctx: AxContext, before, after, result) -> list[str]:
    """R93s pin: exit 1, config bytes preserved, the incomplete-cleanup line once."""
    root, _ = _state_root(world, ctx)
    base = ctx.project if root == "project" else ctx.home
    rel = world.hook_file.relative_to(base).as_posix()
    problems = []
    if before[root].get(rel) != after[root].get(rel):
        problems.append(f"R93s: the hook config {rel} changed")
    lines = [line for line in _output(result).splitlines() if INCOMPLETE_CLEANUP in line]
    if len(lines) != 1:
        problems.append(
            f"R93s: '{INCOMPLETE_CLEANUP}' must appear exactly once, found {len(lines)}"
        )
    return problems


def _check_r133(
    world: FileWorld, ctx: AxContext, before, after, result, effective: Expected | None
) -> list[str]:
    """R133 + R132r-a (standing): exit 0; name the config file once iff there is evidence.

    R132r-b rows (a shipped non-zero exit) are judged by exit + R93 in the executor.
    """
    if not _sidecar_row(world) or _network_failed_first(world, result):
        return []
    if effective is not None and effective.ruling == "R93s":
        return _check_r93s(world, ctx, before, after, result)
    if not _is_mine(world, effective) or world.expected.ruling == "R132r-b":
        return []  # the network part's own expectation decided, or a ruled refusal
    out = _output(result)
    obstacle = world.obstacle
    if (
        result.returncode != 0
        and obstacle is not None
        and world.cell["FTYPE"] != "regular"
        and obstacle.name in out
    ):
        return []  # an obstacle refused first and named itself
    name = world.hook_file.name
    root, prefix = _state_root(world, ctx)
    claimed = _lock_claims(before[root].get(f"{prefix}{LOCK}"), name)
    corrupt = world.cell["PROV"] == "corrupt"
    if result.returncode != 0:
        return [
            f"R132r-a/R133: provenance lost with the sidecar of {name}: exit 0 expected "
            f"(named once with evidence, silent without), got exit {result.returncode}"
        ]
    if corrupt or claimed:
        why = "the sidecar is corrupt" if corrupt else f"the lock claims hook deployment to {name}"
        named = _warn_lines(result, name)
        if len(named) != 1:
            return [
                f"R132r-a: {why}; {name} must be named by exactly one [!] diagnostic "
                f"(children counted), found {[line.strip()[:120] for line in named]}"
            ]
        return []
    return []


def _check_no_user_hooks(world: FileWorld, ctx: AxContext) -> list[str]:
    found = sorted(_marker_files(ctx.home, MARK))
    return [f"R106-4: a hook marker was written at user scope: {found}"] if found else []


def file_check(
    row, ctx: AxContext, before, after, result, effective: Expected | None = None
) -> list[str]:
    """Problems with the file part of one AX row (empty = pass).

    *effective* is the merged expectation that applied (net or file); naming
    checks run only when it is this file part's own refusal.
    """
    world = _WORLDS[id(ctx)]
    problems = []
    if "Traceback (most recent call last)" in _output(result):
        problems.append("traceback in output")
    if not _output(result).isascii():
        problems.append("non-ASCII output")
    problems += _check_obstacle(world, result, effective)
    if world.hook_file is None:
        return problems + _check_no_user_hooks(world, ctx)
    problems += _check_squatter(world)
    partial_matched = effective is None or effective.partial
    if world.expected.partial and _network_failed_first(world, result):
        # R115 condition 4: any other failure leaves nothing behind (the executor
        # skipped R93 because the partial primary matched).
        root, _ = _state_root(world, ctx)
        if before[root] != after[root]:
            problems.append("R115(4): a network failure before integrate changed state")
    elif world.expected.partial and result.returncode != 0 and partial_matched:
        problems += _check_r115(world, ctx, before, after, result)
    elif (
        world.expected.ruling == BUNDLE_KEPT_RULING
        and result.returncode == 0
        and _is_mine(world, effective)
    ):
        problems += _check_kept_bundle_file(world, ctx, before, after, result)
    elif not world.squatter:
        problems += _check_hook_state(world, ctx, result)
        problems += _check_r133(world, ctx, before, after, result, effective)
    _evidence(world, result, problems)
    return problems


def _evidence(world: FileWorld, result, problems: list[str]) -> None:
    """One machine-readable line per row (pytest -rA shows it for every outcome)."""
    text = _hook_text(world)
    record = {
        "row": getattr(world.row, "id", None),
        "world": "file",
        "exit": result.returncode,
        "expected": world.expected.verdict,
        "obstacle": None if world.obstacle is None else str(world.obstacle),
        "hook_file": None if world.hook_file is None else str(world.hook_file),
        "hook_entries": None if text is None else text.count(MARK),
        "hook_text": None if text is None else text[-1200:],
        "warnings": _warn_lines(result, "")[:8],
        "stdout_tail": result.stdout[-1500:],
        "stderr_tail": result.stderr[-1500:],
        "problems": problems,
    }
    print("EVIDENCE " + json.dumps(record, sort_keys=True))
