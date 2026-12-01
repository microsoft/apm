"""Network worlds of the AX rows: HOST x RESP x OP x REFMOVE x ENV (GEN brief, G2).

The executor (``tests/lifecycle/generator/axes_exec.py``) imports four names:

- ``net_world(host, tmp_root)``: build the shared world of one HOST
  (``world.py``); the executor caches one per HOST per session;
- ``net_prepare(row, ctx)``: the row's ``Contribution``: env (proxy, CA,
  sentinels, the ENV-spelled host variable), the dependency, GIVEN steps,
  ``arrange`` (a new upstream revision before ``update``), ``arm``/``disarm``
  (the RESP and REFMOVE fault, around the measured command only) and the
  ``Expected`` outcome taken from the rulings below;
- ``net_check(row, ctx, before, after, result)``: the network oracles
  (``oracles.py``);
- ``net_cache_path(row, ctx)``: the git cache entry of the dependency.

Keyed MIRROR variants (QL R160b): with ``AX_NET_VARIANT=mirror-throttle`` or
``mirror-401`` in the environment, an eligible row (github, install, throttle
RESP on resolve, ENV=bare) runs with a ``url.insteadOf`` rewrite of
github.com; ``oracles.mirror_check`` judges credential placement. Other rows
are N/A under a variant.

Expectations (QL rulings, never observed output):

- the RESP channel is the row's PHASE: download (contents/raw) for
  PHASE=download, else resolve (commits);
- R78: a content 5xx fails closed (exit 1, no row) on every host; a GitHub-family
  content throttle takes the sparse git fallback (exit 0);
- ``update`` resolves and fetches over git only: a faulted listing or fetch is
  LAW (R2: an existing good row is preserved, or the command exits non-zero);
- R63-D-a: on an API host (github, ghe.com, ghes, gitlab) a commits answer of
  429, 5xx or reset, and on a GitHub-family host a throttle 403, falls back to
  one same-host listing that locks the commit: exit 0;
- R81 + the S-REDIR design: ``3xx-cross-origin`` on every channel fails at
  resolve, exit 1, full state unchanged;
- R107: every ENV spelling of the host variable succeeds with the bare
  identity;
- LAW (R107 LAW clause): ADO and generic faults, any ``200-non-sha`` and
  GitLab 403s have no ruled exit: exit 0 must satisfy D1 and content
  identity, a failure must leave state unchanged and name the dependency.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from apm_cli.cache.paths import get_git_db_path
from apm_cli.cache.url_normalize import cache_shard_key
from apm_cli.models.dependency.reference import DependencyReference
from tests.lifecycle.generator.axes_exec import Contribution, Expected
from tests.lifecycle.generator.network import oracles
from tests.lifecycle.generator.network.faults import MIRROR_VARIANTS, THROTTLES, channel_for
from tests.lifecycle.generator.network.hosts import HOSTS, HostSpec
from tests.lifecycle.generator.network.world import NetWorld, build_world

_RECOVERED = frozenset({"429", "5xx", "reset"})
_GITHUB_403 = frozenset({"403-remaining0", "403-body-only"})


def net_world(host: str, tmp_root: Path) -> NetWorld:
    return build_world(host, Path(tmp_root) / "world")


def expected_for(spec: HostSpec, cell: dict[str, str]) -> Expected:
    op, resp = cell["OP"], cell["RESP"]
    if op in ("uninstall", "compile") or resp == "200-sha":
        return Expected(ruling="R107") if cell["ENV"] != "bare" else Expected()
    if resp == "3xx-cross-origin":
        return Expected(fails_at="resolve", exit=1, verdict="refused", ruling="R81")
    channel = channel_for(resp, cell["PHASE"], op)
    if channel in ("listing", "fetch"):
        # No ruling fixes the exit of a faulted git listing or fetch: R2/D1 LAW
        # (exit 0 keeps a committed row, else state unchanged).
        return Expected(exit=None, verdict="law", ruling="R107-LAW")
    if channel == "download":
        if resp == "5xx":
            return Expected(fails_at="download", exit=1, verdict="refused", ruling="R78")
        if resp in THROTTLES and spec.github_family:
            return Expected(verdict="recovered", ruling="R78")
        return Expected(exit=None, verdict="law", ruling="R107-LAW")
    if (resp in _RECOVERED and spec.api_host) or (resp in _GITHUB_403 and spec.github_family):
        return Expected(verdict="recovered", ruling="R63-D-a")
    if resp in THROTTLES or resp in _RECOVERED or resp == "200-non-sha":
        return Expected(exit=None, verdict="law", ruling="R107-LAW")
    raise ValueError(f"no expectation for RESP={resp} on HOST={spec.name}")


def _uninstall_name(spec: HostSpec) -> str:
    dependency = spec.dependency()
    if isinstance(dependency, str):
        return dependency
    return DependencyReference.parse_from_dict(dependency).to_canonical()


def _declare(manifest: Path, dependency: str | dict[str, str]) -> None:
    document = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    dependencies = document.setdefault("dependencies", {}) or {}
    document["dependencies"] = dependencies
    declared = dependencies.get("apm") or []
    if dependency not in declared:
        dependencies["apm"] = [*declared, dependency]
    manifest.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def net_prepare(row: Any, ctx: Any) -> Contribution:
    cell = row.cell
    spec = HOSTS[cell["HOST"]]
    if cell["ENV"] != "bare" and spec.host_variable is None:
        return Contribution(na=f"HOST={spec.name} has no host variable to spell (ENV)")
    world: NetWorld = ctx.net_world
    world.reset()
    op = cell["OP"]
    variant = os.environ.get("AX_NET_VARIANT", "").strip() or None
    if variant is not None:
        if variant not in MIRROR_VARIANTS:
            raise ValueError(f"AX_NET_VARIANT={variant!r}; known: {MIRROR_VARIANTS}")
        # mirror-401 needs the throttled REST resolve of an install; mirror-throttle
        # needs a git listing, which update always makes (G1 run 46561854967:
        # a throttled install resolve never reached git).
        ops = ("install",) if variant == "mirror-401" else ("install", "update")
        eligible = (
            spec.name == "github"
            and op in ops
            and cell["RESP"] in THROTTLES
            and cell["ENV"] == "bare"
            and (op == "update" or channel_for(cell["RESP"], cell["PHASE"], op) == "resolve")
        )
        if not eligible:
            return Contribution(
                na=f"AX_NET_VARIANT={variant} needs HOST=github, OP in {ops}, a throttle "
                "RESP (resolve channel for install) and ENV=bare"
            )
        # No ruling fixes the exit code; the variant oracles in oracles.py decide
        # (R160b: non-zero, dependency named, credential placement).
        expected = Expected(exit=None, verdict="law", ruling="R160b")
    else:
        expected = expected_for(spec, cell)
    world.expected = expected

    def arrange(_ctx: Any) -> None:
        if op == "update":
            world.publish(1)

    def arm(arm_ctx: Any) -> None:
        if op == "install":
            # Declared only now: no GIVEN or arrange install (either world's) may
            # resolve it before the fault is armed.
            _declare(arm_ctx.manifest, spec.dependency())
        world.arm(
            cell["RESP"],
            cell["REFMOVE"],
            next_revision=2 if op == "update" else 1,
            channel=channel_for(cell["RESP"], cell["PHASE"], op),
            prior=tuple(str(r.get("resolved_commit")) for r in oracles.lock_rows(arm_ctx.lockfile)),
            mirror=variant,
        )

    def disarm(_ctx: Any) -> None:
        world.disarm()

    env = world.environment(cell["ENV"])
    if variant is not None:
        env["GIT_CONFIG_GLOBAL"] = str(world.mirror_gitconfig(variant))
    return Contribution(
        expected=expected,
        env=env,
        deps=() if op == "install" else (spec.dependency(),),
        given=() if op == "install" else (("install",),),
        # The prior install is setup: canonical host; only the measured command
        # carries the ENV spelling (G3/QL 23:55).
        given_env=world.environment("bare"),
        when_args=(_uninstall_name(spec),) if op == "uninstall" else (),
        arrange=arrange,
        arm=arm,
        disarm=disarm,
        # A rerun update after the branch moved legitimately takes the newer head.
        i2=not (op == "update" and cell["REFMOVE"] == "advance-between-resolve-and-fetch"),
    )


def net_check(
    row: Any, ctx: Any, before: Any, after: Any, result: Any, effective: Any = None
) -> list[str]:
    del before, after  # the executor's R93/I2 oracles own the full-state diff
    return oracles.check(row, ctx, result, effective)


def net_cache_path(row: Any, ctx: Any) -> Path | None:
    spec = HOSTS[row.cell["HOST"]]
    return get_git_db_path(Path(ctx.cache)) / cache_shard_key(spec.repo_url)


__all__ = ["expected_for", "net_cache_path", "net_check", "net_prepare", "net_world"]
