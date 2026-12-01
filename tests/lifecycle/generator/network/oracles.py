"""Oracles of the network rows (G2): D1 content identity, egress and credential origin.

``net_check`` runs after the executor's own exit, R93, D1 and I2 oracles and
adds what only the network world can see:

- content identity (P-LAW-source.ref_cache_coherent, #5583 sharpened): on exit
  0 the dependency's lock entry names a commit the world actually served
  while armed, and every deployed copy carries that commit's content marker;
- R107: an ENV-spelled host variable locks the same identity as bare;
- egress: requests go only to the HOST's own origins;
- P-OWN-credential-origin-scope: each sentinel reaches only its family's
  origins and is never printed;
- R63-REUSE: after a throttle answered without a credential, no later
  request carries one;
- a failed command names the dependency.

Each check prints one EVIDENCE line (fault hits, egress, rows) so a dispute is
settled from the CI log alone.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from tests.lifecycle.generator.network.faults import (
    MIRROR,
    MIRROR_PATH,
    THROTTLES,
    in_channel,
)
from tests.lifecycle.generator.network.hosts import HOSTS, MARKER_PREFIX, REPO, SENTINELS
from tests.lifecycle.generator.network.world import NetWorld, request_auth

_MARKER = re.compile(re.escape(MARKER_PREFIX) + r"\d+")


def lock_rows(lockfile: Path) -> list[Mapping[str, Any]]:
    """The lock entries of the world's dependency."""
    if not lockfile.is_file():
        return []
    try:
        data = yaml.safe_load(lockfile.read_text(encoding="utf-8", errors="replace"))
    except (OSError, yaml.YAMLError):
        return []
    if not isinstance(data, Mapping):
        return []
    return [
        entry
        for entry in (
            data.get("dependencies") if isinstance(data.get("dependencies"), list) else ()
        )
        if isinstance(entry, Mapping)
        and str(entry.get("repo_url") or "").lower().removesuffix(".git").endswith(REPO)
    ]


def _markers(path: Path) -> set[str]:
    try:
        return set(_MARKER.findall(path.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return set()


def _copies(ctx: Any, entry: Mapping[str, Any]) -> list[Path]:
    roots = {ctx.cwd, ctx.home, ctx.manifest.parent}
    found = [
        root / relative
        for relative in entry.get("deployed_files") or ()
        for root in roots
        if (root / relative).is_file()
    ]
    modules = ctx.manifest.parent / "apm_modules"
    if modules.is_dir():
        found.extend(path for path in modules.rglob("net.instructions.md") if path.is_file())
    return found


def content_identity(world: NetWorld, ctx: Any, rows: list[Mapping[str, Any]]) -> list[str]:
    """Exit 0: the lock names a served commit and deployed bytes come from it."""
    problems = []
    served = {world.armed_head, world.faults.advanced_to} - {None}
    if world.faults.hits:
        # R2: a faulted command may keep the row it found.
        served |= set(world.prior_commits)
    for entry in rows:
        commit = entry.get("resolved_commit")
        if commit not in served:
            problems.append(
                f"lock resolved_commit {commit!r} is not a commit the world served "
                f"({sorted(served)})"
            )
            continue
        blob = world.blob(str(commit)) or b""
        wanted = set(_MARKER.findall(blob.decode("utf-8", errors="replace")))
        for copy in _copies(ctx, entry):
            markers = _markers(copy)
            if markers and markers != wanted:
                problems.append(
                    f"P-LAW-source.ref_cache_coherent: {copy} carries {sorted(markers)}, "
                    f"the blob at {commit} carries {sorted(wanted)}"
                )
    return problems


def egress(world: NetWorld, resp: str) -> list[str]:
    via_mirror = resp == "3xx-cross-origin" or world.faults.mirror == "mirror-throttle"
    allowed = set(world.spec.origins) | ({MIRROR} if via_mirror else set())
    hosts = {observation.host for observation in world.observations}
    extra = sorted(hosts - allowed)
    return [f"egress to hosts outside HOST={world.spec.name}: {extra}"] if extra else []


def credential_origin(world: NetWorld, output: str) -> list[str]:
    problems = []
    observations = world.observations
    for variable, sentinel in SENTINELS.items():
        reached = {o.host for o in observations if any(sentinel in v for v in o.header_values())}
        outside = sorted(reached - world.spec.credential_origins(variable))
        if outside:
            problems.append(
                f"P-OWN-credential-origin-scope: the {variable} sentinel reached {outside}"
            )
        if sentinel in output:
            problems.append(f"the {variable} sentinel was printed")
    return problems


def _carries_sentinel(observation: Any) -> bool:
    return any(s in v for s in SENTINELS.values() for v in observation.header_values())


def throttle_reuse(world: NetWorld) -> list[str]:
    """R63-REUSE: a throttle answered anonymously is never followed by a credential.

    Judged on the measured command's requests only (the I2 rerun is unfaulted).
    """
    observations = list(world.observations[: world.when_requests])
    first = next(
        (
            index
            for index, o in enumerate(observations)
            if in_channel(world.faults.channel, o) and o.status in (403, 429)
        ),
        None,
    )
    if first is None or _carries_sentinel(observations[first]):
        return []
    later = [o for o in observations[first + 1 :] if _carries_sentinel(o)]
    if not later:
        return []
    shown = sorted({(o.host, o.method, o.path) for o in later})[:5]
    return [f"R63-REUSE: a credential followed an anonymous throttle: {shown}"]


def mirror_check(world: NetWorld, result: Any, output: str) -> list[str]:
    """mirror-throttle (R177a): refused up front, no request, one named [x] line.
    mirror-401 (R160b, R160/E3): exactly one credentialed request, on the mirror
    path only, carrying GITHUB_APM_PAT."""
    measured = list(world.observations[: world.when_requests])
    credentialed = [o for o in measured if request_auth(o) != "anon"]
    mirror_hits = [
        o
        for o in measured
        if (o.host == MIRROR and world.faults.mirror == "mirror-throttle")
        or (o.host == "github.com" and o.path.startswith(MIRROR_PATH))
    ]
    problems = []
    shown = sorted({(o.host, o.path, request_auth(o)) for o in credentialed})[:6]
    if world.faults.mirror == "mirror-throttle":
        # R177a: the cross-host rewrite is refused up front: non-zero, no request
        # to any host, and exactly one [x] line naming the dependency, the rewrite
        # rule and a remedy.
        if result.returncode == 0:
            problems.append("R177a: a cross-host insteadOf rewrite exited 0")
        if measured:
            hosts = sorted({o.host for o in measured})
            problems.append(f"R177a: {len(measured)} requests despite the refusal: {hosts}")
        refusals = [
            line.strip()
            for line in output.splitlines()
            if line.strip().startswith("[x]") and REPO in line
        ]
        rule = ("insteadof", MIRROR, "rewrite")
        remedy = ("git config", "unset", "remove", "--unset")
        if len(refusals) != 1:
            problems.append(f"R177a: {len(refusals)} [x] lines name {REPO}, expected 1")
        elif not any(token in refusals[0].lower() for token in rule):
            problems.append(f"R177a: the [x] line does not name the rewrite rule: {refusals[0]!r}")
        elif not any(token in refusals[0].lower() for token in remedy):
            problems.append(f"R177a: the [x] line carries no remedy: {refusals[0]!r}")
        return problems
    if not mirror_hits:
        problems.append("R160b: not decisive, no request reached the mirror")
    off_mirror = [
        o for o in credentialed if not (o.host == "github.com" and o.path.startswith(MIRROR_PATH))
    ]
    if off_mirror:
        problems.append(f"R160b: a credential reached a throttled path: {shown}")
    if len(credentialed) != 1:
        problems.append(f"R160b: {len(credentialed)} credentialed requests, expected 1: {shown}")
    # R160/E3: the credential is the github.com origin's own (GITHUB_APM_PAT).
    wrong = sorted({request_auth(o) for o in credentialed} - {"sentinel:GITHUB_APM_PAT"})
    if wrong:
        problems.append(f"R160/E3: the mirror credential is not GITHUB_APM_PAT: {wrong}")
    return problems


def identity(world: NetWorld, rows: list[Mapping[str, Any]]) -> list[str]:
    """R107: every ENV spelling locks the bare host."""
    problems = []
    for entry in rows:
        host = str(entry.get("host") or "github.com").lower()
        if host != world.spec.git_host:
            problems.append(f"R107: lock host {host!r} != {world.spec.git_host!r}")
    return problems


def check(row: Any, ctx: Any, result: Any, effective: Any = None) -> list[str]:
    cell = row.cell
    world: NetWorld = ctx.net_world
    resp, op = cell["RESP"], cell["OP"]
    output = f"{result.stdout}\n{result.stderr}"
    # A failed GIVEN step reaches here before arm: judge egress and credentials only.
    measured = world.armed_head is not None
    rows = lock_rows(ctx.lockfile)
    problems = egress(world, resp)
    if world.faults.mirror:
        problems += mirror_check(world, result, output)
    elif resp != "3xx-cross-origin":
        problems += credential_origin(world, output)
        if resp in THROTTLES:
            problems += throttle_reuse(world)
    if measured and result.returncode == 0:
        if op in ("install", "update"):
            if not rows:
                problems.append(f"exit 0 but no lock entry for {REPO}")
            problems += content_identity(world, ctx, rows)
        if op == "uninstall" and rows:
            problems.append(f"uninstall exit 0 left {REPO} in the lock")
        if cell["ENV"] != "bare":
            problems += identity(world, rows)
    elif (
        measured
        and world.faults.hits
        and (effective is None or effective == world.expected)
        and REPO not in output
    ):
        # Only a failure the network fault caused (the network's expectation
        # decided the row) must name the dependency.
        problems.append(f"exit {result.returncode} does not name the dependency {REPO}")
    evidence = {
        "row": row.id,
        "phase": "when" if measured else "given",
        "host": cell["HOST"],
        "op": op,
        "env": cell["ENV"],
        "exit": result.returncode,
        **world.faults.evidence(),
        "ssh_invocations": len(world.ssh_invocations()),
        "egress": sorted({o.host for o in world.observations}),
        "rows": [(r.get("repo_url"), r.get("resolved_commit")) for r in rows],
        "problems": len(problems),
        "stderr_tail": result.stderr[-400:],
    }
    print("EVIDENCE " + json.dumps(evidence, sort_keys=True))
    return problems


__all__ = ["HOSTS", "check", "lock_rows"]
