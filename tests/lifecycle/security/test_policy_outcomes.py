"""Policy discovery outcomes: the owner table and one routing E2E per decision site (#4108).

PROMISE: P-OWN-trust-policy-outcome -- every discovery outcome routes through
one owner that announces it and fails closed per ``policy.fetch_failure_default``
(source: .apm/architecture/owners/install-deployment.json, id
``trust-policy-outcome``; owner ``src/apm_cli/policy/outcome_routing.py``).

This module is a framework of two tables; a row is data, never code:

* ``OWNER_ROWS`` -- one row per ``P|owner|<class>`` obligation. The owner
  test feeds real ``PolicyFetchResult`` / ``ApmPolicy`` inputs and a real
  project ``apm.yml`` to ``route_discovery_outcome`` and
  ``resolve_trust_policy`` (never patched), across enforcement off / warn /
  block and the dry-run preview, and discharges the row at ``unit`` strength.
* ``SITE_SLICES`` -- one slice per decision site (a caller of the owner):
  how to arrange the world, the command line, and per-class expectations.
  ``CLASS_SETUPS`` turns a class into a world input (policy variant, project
  knob, git remote, cache). The site test runs the command through
  ``RowReplay`` (driver + ``check_cross_cutting`` I1-I9 per step) and
  discharges ``P|<site>|<class>`` at ``e2e`` strength.

Add a site: add one ``SiteSlice`` to ``SITE_SLICES``. Add a class: add its
setup to ``CLASS_SETUPS`` and an ``Expect`` to each slice that covers it.
A row whose CLI behavior is wrong today carries ``xfail=KnownFailure(...)``
(``tests/lifecycle/known.py``: open issue, neutral text, failure signature)
and becomes a strict expected failure.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml

from apm_cli.install.errors import PolicyViolationError
from apm_cli.policy.discovery import PolicyFetchResult
from apm_cli.policy.outcome_routing import resolve_trust_policy, route_discovery_outcome
from apm_cli.policy.schema import ApmPolicy
from tests.lifecycle import driver, oracles, rows
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.obligation_space import security_obligations
from tests.lifecycle.rows import Row, RowReplay
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.packages import INERT_COMMAND as INERT_SERVER
from tests.lifecycle.world.services import API_HOST, ORG, REGISTRY_SERVER
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-OWN-trust-policy-outcome",
        "P-INV-I4",
        "P-INV-I7",
        "P-INV-I8",
        "P-LAW-outcome.status_matches_state",
    ),
]

# == Tier 1: the owner table ======================================================

ENFORCEMENTS = ("off", "warn", "block")
SOURCE = "org:lifecycle-org/.github"
MISS, RESOLVED, PREVIEW = "miss", "resolved", "preview"
_PREVIEW_LINE = "Would be blocked by policy"


@dataclass(frozen=True)
class OwnerRow:
    """One owner class: the inputs and the decision the owner must make.

    ``knob`` is the project ``fetch_failure_default`` and ``cached`` the
    cached policy's own ``fetch_failure``; the knob that must not decide a
    class is set to the value that would flip it if the owner consulted it.
    """

    outcome: str
    knob: str
    cached: str
    blocks: bool
    returns_policy: bool
    announces: tuple[str, ...]  # logger calls in order
    carries_policy: bool = False  # discovery attaches the (merged) policy


OWNER_ROWS: Mapping[str, OwnerRow] = {
    "P|owner|found": OwnerRow("found", "block", "block", False, True, (RESOLVED,), True),
    "P|owner|disabled": OwnerRow("disabled", "block", "block", False, False, ()),
    "P|owner|absent/block": OwnerRow("absent", "block", "warn", True, False, (MISS,)),
    "P|owner|absent/warn": OwnerRow("absent", "warn", "block", False, False, (MISS,)),
    "P|owner|empty/block": OwnerRow("empty", "block", "warn", True, False, (MISS,), True),
    "P|owner|empty/warn": OwnerRow("empty", "warn", "block", False, False, (MISS,), True),
    "P|owner|no_git_remote/block": OwnerRow("no_git_remote", "block", "warn", True, False, (MISS,)),
    "P|owner|no_git_remote/warn": OwnerRow("no_git_remote", "warn", "block", False, False, (MISS,)),
    "P|owner|malformed/block": OwnerRow("malformed", "block", "warn", True, False, (MISS,)),
    "P|owner|malformed/warn": OwnerRow("malformed", "warn", "block", False, False, (MISS,)),
    "P|owner|cache_miss_fetch_fail/block": OwnerRow(
        "cache_miss_fetch_fail", "block", "warn", True, False, (MISS,)
    ),
    "P|owner|cache_miss_fetch_fail/warn": OwnerRow(
        "cache_miss_fetch_fail", "warn", "block", False, False, (MISS,)
    ),
    "P|owner|garbage_response/block": OwnerRow(
        "garbage_response", "block", "warn", True, False, (MISS,)
    ),
    "P|owner|garbage_response/warn": OwnerRow(
        "garbage_response", "warn", "block", False, False, (MISS,)
    ),
    "P|owner|incomplete_chain": OwnerRow(
        "incomplete_chain", "warn", "warn", True, False, (MISS,), True
    ),
    "P|owner|hash_mismatch": OwnerRow("hash_mismatch", "warn", "warn", True, False, (MISS,)),
    "P|owner|cached_stale/org-block": OwnerRow(
        "cached_stale", "warn", "block", True, True, (RESOLVED, MISS), True
    ),
    "P|owner|cached_stale/warn": OwnerRow(
        "cached_stale", "block", "warn", False, True, (RESOLVED, MISS), True
    ),
}


class RecordingLogger:
    """Records the announcement calls the owner makes, and a dry run's preview."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def policy_resolved(self, **kwargs) -> None:
        self.calls.append((RESOLVED, kwargs))

    def policy_discovery_miss(self, **kwargs) -> None:
        self.calls.append((MISS, kwargs))

    def warning(self, message: str, **_kwargs) -> None:
        # A dry run previews the block the real command applies (#4455).
        self.calls.append((PREVIEW, {"message": message}))


def _fetch_result(row: OwnerRow, enforcement: str) -> PolicyFetchResult:
    policy = None
    if row.carries_policy:
        policy = ApmPolicy(name="table", enforcement=enforcement, fetch_failure=row.cached)
    return PolicyFetchResult(
        policy=policy,
        source=SOURCE,
        cached=row.outcome == "cached_stale",
        cache_stale=row.outcome == "cached_stale",
        outcome=row.outcome,
        error=f"{row.outcome} detail" if row.announces == (MISS,) else None,
    )


def _route(result: PolicyFetchResult, row: OwnerRow, *, preview: bool) -> tuple:
    """What ``route_discovery_outcome`` decided and announced, as plain values."""
    log = RecordingLogger()
    try:
        returned = route_discovery_outcome(
            result, logger=log, fetch_failure_default=row.knob, raise_blocking_errors=not preview
        )
        decision = (
            "policy" if returned is not None and returned is result.policy else repr(returned)
        )
    except PolicyViolationError as exc:
        decision = "blocked:" + str(exc).split(":", 1)[0]
    announced = tuple((kind, _announced_value(kind, kwargs)) for kind, kwargs in log.calls)
    return decision, announced


def _announced_value(kind: str, kwargs: dict) -> str | None:
    if kind == MISS:
        return kwargs.get("outcome")
    if kind == PREVIEW:
        return kwargs["message"].split(":", 1)[0]
    return kwargs.get("enforcement")


def _trust(result: PolicyFetchResult, row: OwnerRow, project: Path) -> tuple:
    """What ``resolve_trust_policy`` decided and reported for a trust reader."""
    (project / "apm.yml").write_text(
        yaml.safe_dump({"name": "table", "policy": {"fetch_failure_default": row.knob}}),
        encoding="utf-8",
    )
    log = RecordingLogger()
    try:
        returned = resolve_trust_policy(project, logger=log, fetch_result=result)
        decision = (
            "policy" if returned is not None and returned is result.policy else repr(returned)
        )
    except PolicyViolationError as exc:
        decision = "blocked:" + str(exc).split(":", 1)[0]
    return decision, tuple(kind for kind, _ in log.calls)


def _expected_owner(row: OwnerRow, enforcement: str) -> dict:
    kept = "policy" if row.returns_policy else "None"
    announced = tuple(
        (kind, row.outcome if kind == MISS else enforcement) for kind in row.announces
    )
    misses = tuple(kind for kind in row.announces if kind == MISS)
    # A fetch_failure_default block raises; the exception is its only report,
    # so the route announces no miss that would claim it proceeds (#4180).
    route_announced = () if row.blocks and row.knob == "block" else announced
    return {
        "route": ("blocked:Install blocked" if row.blocks else kept, route_announced),
        # A dry run never fails closed; it previews the block instead (#4455).
        "preview": (kept, announced + (((PREVIEW, _PREVIEW_LINE),) if row.blocks else ())),
        # A trust reader never re-announces a resolved policy; a block is reported
        # only by its exception.
        "trust": ("blocked:Blocked by org policy", ()) if row.blocks else (kept, misses),
    }


@pytest.mark.parametrize("cell_id", list(OWNER_ROWS))
def test_owner_routes_each_outcome(tmp_path: Path, cell_id: str) -> None:
    row = OWNER_ROWS[cell_id]
    expected, observed = {}, {}
    for enforcement in ENFORCEMENTS:
        result = _fetch_result(row, enforcement)
        expected[enforcement] = _expected_owner(row, enforcement)
        observed[enforcement] = {
            "route": _route(result, row, preview=False),
            "preview": _route(result, row, preview=True),
            "trust": _trust(result, row, tmp_path),
        }
    oracles.check_obligation(
        cell_id, strength="unit", evidence=oracles.Evidence(expected=expected, observed=observed)
    )


# == Tier 2: one routing E2E per decision site =====================================

POLICY_CONTENTS = "/contents/apm-policy.yml"
SERVED_POLICY_CONTENTS = "/.github/contents/apm-policy.yml"
SCRIPT_MARKER = ".lifecycle-script-ran"
# Documented script log (reference/cli/lifecycle.md): $APM_HOME/logs/scripts.log.
SCRIPT_LOG = (".apm/logs",)
MCP_SERVER = "p-exec-mcp"


@dataclass(frozen=True)
class Expect:
    """What one site does for one class."""

    exit: int
    output: tuple[str, ...] = ()  # regexes the combined output must match
    forbids: tuple[str, ...] = ()  # regexes it must not match
    absent: tuple[str, ...] = ()  # project paths absent after the command
    present: tuple[str, ...] = ()  # project paths present after the command
    unchanged: tuple[str, ...] = ()  # project path prefixes byte-identical
    # True: the command requested the org policy file; False: it did not fetch the
    # served policy repository (a warm cache may still probe ``.github-private``).
    policy_fetch: bool | None = None
    xfail: KnownFailure | None = None  # strict expected failure
    smoke: bool = False
    # Overrides CLASS_SETUPS[cls] when the site needs another input for the class.
    setup: Callable[[World, RowReplay], None] | None = None
    # HOME paths the command may write besides receipts and bookkeeping.
    home_writes: tuple[str, ...] = ()
    # Overrides the slice command when the class needs another command line.
    command: Callable[[World], str] | None = None


@dataclass(frozen=True)
class SiteSlice:
    """One decision site: arrange the world, the command line, per-class expectations."""

    arrange: Callable[[World, RowReplay], None]
    command: Callable[[World], str]
    classes: Mapping[str, Expect] = field(default_factory=dict)


# -- class setups: turn a class into world inputs -----------------------------------


def _set_knob(world: World, knob: str) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["policy"] = {**(data.get("policy") or {}), "fetch_failure_default": knob}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _variant(variant: str, knob: str) -> Callable[[World, RowReplay], None]:
    def setup(world: World, replay: RowReplay) -> None:
        del replay
        use_policy(world, variant)
        _set_knob(world, knob)

    return setup


def _absent(knob: str) -> Callable[[World, RowReplay], None]:
    """The project remote names an org that publishes no policy repository."""

    def setup(world: World, replay: RowReplay) -> None:
        del replay
        use_policy(world, "allow")
        remote = f"https://github.com/{ORG}/consumer.git"
        git = ("git", "-C", str(world.project), "remote", "set-url", "origin", remote)
        subprocess.run(git, env=world.env, check=True)
        _set_knob(world, knob)

    return setup


def _no_git_remote(knob: str) -> Callable[[World, RowReplay], None]:
    def setup(world: World, replay: RowReplay) -> None:
        del replay
        shutil.rmtree(world.project / ".git", ignore_errors=True)
        _set_knob(world, knob)

    return setup


def _disabled(world: World, replay: RowReplay) -> None:
    """``APM_POLICY_DISABLE=1`` over a policy that would deny."""
    del replay
    use_policy(world, "deny-pkg")
    _set_knob(world, "block")
    world.env["APM_POLICY_DISABLE"] = "1"


def _warmed(variant: str) -> Callable[[World, RowReplay], None]:
    """A found policy already in the cache, fetched moments ago."""

    def setup(world: World, replay: RowReplay) -> None:
        del replay
        use_policy(world, variant)
        result = driver.run(world, ["policy", "status"])
        assert result.returncode == 0, result.stdout + result.stderr

    return setup


_warm = _warmed("deny-pkg")


def _aged(seconds: int, variant: str = "deny-pkg") -> Callable[[World, RowReplay], None]:
    """A found policy cached *seconds* ago, and every refresh now fails to connect."""

    def setup(world: World, replay: RowReplay) -> None:
        _warmed(variant)(world, replay)
        _set_knob(world, "warn")
        _age_cache(world, seconds)
        for key in [key for key in world.env if key.lower() in _PROXY_KEYS]:
            world.env[key] = _DEAD_PROXY

    return setup


def _serve_policy(world: World, org: str, document: bytes) -> None:
    """Serve *document* as ``<org>/.github`` for this test (``WorldServices.serve``)."""
    root = world.root / "t7b-policies" / org
    tree = root / f"src{len(list(root.glob('src*')))}" if root.exists() else root / "src0"
    tree.mkdir(parents=True)
    (tree / "apm-policy.yml").write_bytes(document)
    bare = tree.with_suffix(".git")
    git = ("git", "-c", "user.name=lifecycle", "-c", "user.email=lifecycle@example.invalid")
    for args in (
        ("-C", str(tree), "init", "-q", "--initial-branch=main"),
        ("-C", str(tree), "add", "-A"),
        ("-C", str(tree), "commit", "-qm", "policy"),
        ("clone", "-q", "--bare", str(tree), str(bare)),
    ):
        subprocess.run((*git, *args), env=world.env, check=True, capture_output=True)
    world.services.serve(f"{org}/.github", bare)


def _point_remote(world: World, org: str) -> None:
    git = ("git", "-C", str(world.project))
    if not (world.project / ".git").exists():
        subprocess.run((*git, "init", "-q", "--initial-branch=main"), env=world.env, check=True)
    remote = f"https://github.com/{org}/consumer.git"
    existing = subprocess.run(
        (*git, "remote"), env=world.env, capture_output=True, text=True, check=True
    ).stdout.split()
    verb = "set-url" if "origin" in existing else "add"
    subprocess.run((*git, "remote", verb, "origin", remote), env=world.env, check=True)


def _document(**fields: object) -> bytes:
    return yaml.safe_dump(
        {"name": "t7b", "version": "1.0", "enforcement": "block", **fields}
    ).encode()


# Test-local policy documents (the world serves none of these outcomes).
MALFORMED_POLICY = b"name: t7b\nversion: '1.0'\nenforcement: sometimes\n"
GARBAGE_POLICY = b"- not\n- a mapping\n"
DENY_EXEC = {"dependencies": {"deny": ["**/p-exec", f"{ORG}/p-exec"]}}
MISSING_PARENT = "policy-t7b-missing/.github"


def _local(org: str, document: bytes, knob: str) -> Callable[[World, RowReplay], None]:
    def setup(world: World, replay: RowReplay) -> None:
        del replay
        _serve_policy(world, org, document)
        _point_remote(world, org)
        _set_knob(world, knob)

    return setup


def _cached_stale(fetch_failure: str, knob: str) -> Callable[[World, RowReplay], None]:
    """A cached deny policy past its TTL whose refresh now returns a non-mapping body."""
    org = f"policy-t7b-stale-{fetch_failure}"

    def setup(world: World, replay: RowReplay) -> None:
        del replay
        _serve_policy(world, org, _document(fetch_failure=fetch_failure, **DENY_EXEC))
        _point_remote(world, org)
        warmed = driver.run(world, ["policy", "status"])
        assert warmed.returncode == 0, warmed.stdout + warmed.stderr
        _age_cache(world, 2 * _HOUR)
        _serve_policy(world, org, GARBAGE_POLICY)
        _set_knob(world, knob)

    return setup


def _age_cache(world: World, seconds: int) -> None:
    metas = [path for path in world.root.rglob("*.meta.json") if "cached_at" in path.read_text()]
    assert metas, "no policy cache entry to age"
    for meta in metas:
        data = json.loads(meta.read_text(encoding="utf-8"))
        data["cached_at"] = time.time() - seconds
        meta.write_text(json.dumps(data), encoding="utf-8")


_PROXY_KEYS = ("https_proxy", "http_proxy", "all_proxy")
_DEAD_PROXY = "http://127.0.0.1:9"
_HOUR, _DAY = 3600, 24 * 3600

CLASS_SETUPS: Mapping[str, Callable[[World, RowReplay], None]] = {
    "malformed/block": _local("policy-t7b-malformed", MALFORMED_POLICY, "block"),
    "malformed/warn": _local("policy-t7b-malformed", MALFORMED_POLICY, "warn"),
    "garbage_response/block": _local("policy-t7b-garbage", GARBAGE_POLICY, "block"),
    "garbage_response/warn": _local("policy-t7b-garbage", GARBAGE_POLICY, "warn"),
    "incomplete_chain": _local("policy-t7b-chain", _document(extends=MISSING_PARENT), "warn"),
    "cached_stale/warn": _cached_stale("warn", "block"),
    "cached_stale/org-block": _cached_stale("block", "warn"),
    "cache=stale<7d": _aged(2 * _HOUR),
    "cache=stale>7d-or-expired": _aged(8 * _DAY),
    "found": _variant("deny-pkg", "block"),
    "cache=cold": _variant("deny-pkg", "block"),
    "cache=warm-fresh": _warm,
    "disabled": _disabled,
    "hash_mismatch": _variant("hash-mismatch", "warn"),
    "cache_miss_fetch_fail/block": _variant("unreachable", "block"),
    "cache_miss_fetch_fail/warn": _variant("unreachable", "warn"),
    "empty/block": _variant("allow", "block"),
    "empty/warn": _variant("allow", "warn"),
    "absent/block": _absent("block"),
    "absent/warn": _absent("warn"),
    "no_git_remote/block": _no_git_remote("block"),
    "no_git_remote/warn": _no_git_remote("warn"),
}


# -- arrangements shared by slices ----------------------------------------------------


def _nothing(world: World, replay: RowReplay) -> None:
    del world, replay


def _installed_parked_exec(world: World, replay: RowReplay) -> None:
    """p-skill deployed and p-exec declared with its executables parked, under ``allow``."""
    use_policy(world, "allow")
    replay.step("apm install p-skill p-exec")


def _trusted_script(world: World, replay: RowReplay) -> None:
    """p-skill deployed and a trusted pre-compile script that writes a marker."""
    use_policy(world, "allow")
    replay.step("apm install p-skill")
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["lifecycle"] = {"pre-compile": [{"run": f"touch {world.project / SCRIPT_MARKER}"}]}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    trusted = driver.run(world, ["lifecycle", "trust"])
    assert trusted.returncode == 0, trusted.stdout + trusted.stderr


def _spec(key: str) -> Callable[[World], str]:
    return lambda world: world.packages[key].spec


# Output patterns of the owner's announcements and decisions.
KNOB_BLOCK = r"policy\.fetch_failure_default=block"
UNREACHABLE = r"Could not fetch org policy"
HASH = r"(?i)policy hash mismatch"
EMPTY = r"present but empty"
DENIED = r"denied by pattern"
TRUST_BLOCK = r"Blocked by org policy: "
# A stale cached policy that declares fetch_failure=block blocks audit as it blocks install.
_STALE_BLOCK = TRUST_BLOCK + r"org policy refresh failed and the cached policy"
# Every policy reader routes an unresolved outcome under the block knob the same way (#4259).
_CHAIN_BLOCK = TRUST_BLOCK + r"org policy inheritance chain is incomplete"


def _routed_block(outcome: str) -> tuple[str, ...]:
    """The shared routing line of an unresolved *outcome* under ``fetch_failure_default=block``."""
    return (TRUST_BLOCK, rf"\(outcome={outcome}\)", KNOB_BLOCK)


SKILL = ".agents/skills/p-skill/SKILL.md"
HOOK = ".github/hooks/p-exec-session.json"

_CHECK_FAILED = r"check\(s\) failed"
_UNAVAILABLE = r"Org policy unavailable \("
_CONSENT_OK = r"config-consistency\s*\|\s*MCP declarations agree with apm\.lock\.yaml"
_POLICY_DENY_PKG = r"Policy: org:policy-deny-pkg/\.github -- enforcement=block"
# The org dependency deny list names a local bundle as ``_local/<name>``.
_BUNDLE_DENIED = r"_local/p-exec -- denied by pattern: \*\*/p-exec"
_DENY_ALL_SUPPRESSED = r"Lifecycle scripts suppressed by org policy \(executables\.deny_all\)"


def _unavailable(outcome: str) -> str:
    return rf"Org policy unavailable \({outcome}\); consent was evaluated without org deny"


def _not_applied(outcome: str) -> str:
    return rf"Org policy not applied \(outcome={outcome},"


# A required org policy that cannot be resolved fails bare audit closed once drift fails.
_FAIL_ON_DRIFT_UNRESOLVED = (
    r"\[x\] Org policy could not be resolved; fail_on_drift could not be applied: "
)


def _replay_blocked(reason: str) -> Expect:
    return Expect(
        1,
        (
            r"drift check could not run: drift replay blocked: Blocked by org policy: " + reason,
            _FAIL_ON_DRIFT_UNRESOLVED,
        ),
        unchanged=("*",),
    )


def _replay_ran() -> Expect:
    return Expect(0, forbids=(r"drift replay blocked",), unchanged=("*",))


def _local_mcp(world: World) -> str:
    del world
    return f"apm install --mcp t7b-local -- {INERT_SERVER} --stdio"


# The decision sites, keyed by the obligation site name.
SITE_SLICES: dict[str, SiteSlice] = {}

# install/phases/policy_gate.py -- the install pipeline.
SITE_SLICES["install-pipeline"] = SiteSlice(
    arrange=_nothing,
    command=lambda world: "apm install p-skill p-exec",
    classes={
        "cache_miss_fetch_fail/block": Expect(
            1, (KNOB_BLOCK,), absent=(SKILL, "apm.lock.yaml"), policy_fetch=True, smoke=True
        ),
        "cache_miss_fetch_fail/warn": Expect(0, (UNREACHABLE,), present=(SKILL,)),
        "cache=cold": Expect(1, (DENIED,), absent=(SKILL, HOOK), policy_fetch=True),
        "cache=warm-fresh": Expect(1, (DENIED,), absent=(SKILL, HOOK), policy_fetch=False),
        "cache=stale<7d": Expect(
            1,
            (DENIED, r"(?i)stale"),
            absent=(SKILL, HOOK),
        ),
        "cache=stale>7d-or-expired": Expect(0, (UNREACHABLE,), present=(SKILL,)),
    },
)

# policy/install_preflight.py -- an MCP-only install.
SITE_SLICES["mcp-install-preflight"] = SiteSlice(
    arrange=_nothing,
    command=lambda world: f"apm install --mcp {REGISTRY_SERVER}",
    classes={
        "cache_miss_fetch_fail/block": Expect(
            1,
            (KNOB_BLOCK,),
            absent=(".mcp.json",),
            unchanged=("apm.yml",),
        ),
        "cache_miss_fetch_fail/warn": Expect(0, (UNREACHABLE,)),
        "cache=cold": Expect(
            0, (r"Policy: org:policy-deny-pkg/\.github -- enforcement=block",), policy_fetch=True
        ),
        "cache=warm-fresh": Expect(
            0, (r"\(cached, fetched \d+s ago\) -- enforcement=block",), policy_fetch=False
        ),
        "cache=stale<7d": Expect(0, (r"(?i)stale",), command=_local_mcp),
        "cache=stale>7d-or-expired": Expect(0, (UNREACHABLE,), command=_local_mcp),
    },
)

# core/lifecycle_scripts.py -- a trusted project script runs only when the outcome allows.
SITE_SLICES["lifecycle-scripts"] = SiteSlice(
    arrange=_trusted_script,
    command=lambda world: "apm compile",
    classes={
        # Compile judges the installed packages first and fails closed, as install does.
        "cache_miss_fetch_fail/block": Expect(
            1, (TRUST_BLOCK + "no enforceable",), absent=(SCRIPT_MARKER,), smoke=True
        ),
        "cache_miss_fetch_fail/warn": Expect(
            0,
            forbids=(r"Lifecycle scripts suppressed",),
            present=(SCRIPT_MARKER,),
            home_writes=SCRIPT_LOG,
        ),
        "cache=cold": Expect(
            0,
            (r"Lifecycle scripts suppressed by org policy \(executables\.deny_all\)",),
            absent=(SCRIPT_MARKER,),
            policy_fetch=True,
            setup=_variant("exec-deny-all", "warn"),
        ),
        "cache=warm-fresh": Expect(
            0,
            (_DENY_ALL_SUPPRESSED,),
            absent=(SCRIPT_MARKER,),
            policy_fetch=False,
            setup=_warmed("exec-deny-all"),
        ),
        "cache=stale<7d": Expect(
            0,
            (_DENY_ALL_SUPPRESSED,),
            absent=(SCRIPT_MARKER,),
            setup=_aged(2 * _HOUR, "exec-deny-all"),
            home_writes=SCRIPT_LOG,
        ),
        "cache=stale>7d-or-expired": Expect(
            0,
            forbids=(r"Lifecycle scripts suppressed",),
            present=(SCRIPT_MARKER,),
            setup=_aged(8 * _DAY, "exec-deny-all"),
            home_writes=SCRIPT_LOG,
        ),
    },
)

# install/local_bundle_handler.py effective_bundle_allow_map -- a local bundle's trust reader.
SITE_SLICES["bundle-allow-map(getattr cache_only)"] = SiteSlice(
    arrange=_nothing,
    command=lambda world: f"apm install {world.packages['p-exec:bundle'].spec}",
    classes={
        "cache_miss_fetch_fail/block": Expect(
            1, (TRUST_BLOCK + "no enforceable", KNOB_BLOCK), absent=(HOOK, ".mcp.json"), smoke=True
        ),
        "hash_mismatch": Expect(1, (TRUST_BLOCK + "policy hash mismatch",), absent=(HOOK,)),
        "absent/block": Expect(
            1,
            (TRUST_BLOCK + r"no enforceable org policy was resolved \(outcome=absent\)",),
            absent=(HOOK, ".mcp.json"),
        ),
        "empty/block": Expect(
            1,
            (TRUST_BLOCK + r"no enforceable org policy was resolved \(outcome=empty\)",),
            absent=(HOOK, ".mcp.json"),
        ),
        "no_git_remote/block": Expect(
            1,
            (TRUST_BLOCK + r"no enforceable org policy was resolved \(outcome=no_git_remote\)",),
            absent=(HOOK, ".mcp.json"),
        ),
        "malformed/block": Expect(
            1,
            (TRUST_BLOCK + r"no enforceable org policy was resolved \(outcome=malformed\)",),
            absent=(HOOK, ".mcp.json"),
        ),
        "garbage_response/block": Expect(
            1,
            (TRUST_BLOCK + r"no enforceable org policy was resolved \(outcome=garbage_response\)",),
            absent=(HOOK, ".mcp.json"),
        ),
        "incomplete_chain": Expect(
            1,
            (TRUST_BLOCK + r"org policy inheritance chain is incomplete",),
            absent=(HOOK, ".mcp.json"),
        ),
        "cached_stale/org-block": Expect(
            1,
            (TRUST_BLOCK + r"org policy refresh failed and the cached policy",),
            absent=(HOOK, ".mcp.json"),
        ),
        "found": Expect(1, (_POLICY_DENY_PKG, _BUNDLE_DENIED), absent=(HOOK,)),
        "cache=cold": Expect(1, (_POLICY_DENY_PKG, _BUNDLE_DENIED), absent=(HOOK,)),
        "disabled": Expect(
            0, (r"Policy enforcement disabled by APM_POLICY_DISABLE=1",), absent=(HOOK,)
        ),
        "absent/warn": Expect(0, (), absent=(HOOK,)),
        "empty/warn": Expect(0, (EMPTY,), absent=(HOOK,)),
        "no_git_remote/warn": Expect(0, (), absent=(HOOK,)),
        "malformed/warn": Expect(0, (r"is malformed",), absent=(HOOK,)),
        "cache_miss_fetch_fail/warn": Expect(0, (UNREACHABLE,), absent=(HOOK,)),
        "garbage_response/warn": Expect(0, (r"is not valid YAML",), absent=(HOOK,)),
        "cached_stale/warn": Expect(
            1, (r"\(cached, fetched 2h ago\)", _BUNDLE_DENIED), absent=(HOOK,)
        ),
        "cache=warm-fresh": Expect(
            1, (r"\(cached, fetched \d+s ago\)", _BUNDLE_DENIED), absent=(HOOK,)
        ),
        "cache=stale>7d-or-expired": Expect(0, (UNREACHABLE,), absent=(HOOK,)),
        "cache=stale<7d": Expect(1, (r"(?i)stale", _BUNDLE_DENIED), absent=(HOOK,)),
    },
)

# install/exec_gate.py ReplayExecAllowMap -- audit's drift replay.
SITE_SLICES["audit-exec-replay(getattr)"] = SiteSlice(
    arrange=_installed_parked_exec,
    command=lambda world: "apm audit",
    classes={
        "hash_mismatch": Expect(
            1,
            (
                r"drift replay blocked: Blocked by org policy: policy hash mismatch",
                _FAIL_ON_DRIFT_UNRESOLVED,
            ),
            unchanged=("*",),
            smoke=True,
        ),
        "absent/block": _replay_blocked("no enforceable"),
        "empty/block": _replay_blocked("no enforceable"),
        "no_git_remote/block": _replay_blocked("no enforceable"),
        "malformed/block": _replay_blocked("no enforceable"),
        "cache_miss_fetch_fail/block": _replay_blocked("no enforceable"),
        "garbage_response/block": _replay_blocked("no enforceable"),
        "incomplete_chain": _replay_blocked("org policy inheritance chain is incomplete"),
        "cached_stale/org-block": _replay_blocked("org policy refresh failed"),
        "found": _replay_ran(),
        "disabled": _replay_ran(),
        "absent/warn": _replay_ran(),
        "empty/warn": _replay_ran(),
        "no_git_remote/warn": _replay_ran(),
        "malformed/warn": _replay_ran(),
        "cache_miss_fetch_fail/warn": _replay_ran(),
        "garbage_response/warn": _replay_ran(),
        "cached_stale/warn": _replay_ran(),
        "cache=stale>7d-or-expired": _replay_ran(),
        "cache=cold": dataclasses.replace(_replay_ran(), policy_fetch=True),
        "cache=warm-fresh": dataclasses.replace(_replay_ran(), policy_fetch=False),
        "cache=stale<7d": _replay_ran(),
    },
)

# security/executables.py resolve_project_exec_allow_map -- uninstall's survivor rebuild.
SITE_SLICES["exec-map(getattr: uninstall/hook rebuild/lsp)"] = SiteSlice(
    arrange=_installed_parked_exec,
    command=lambda world: "apm uninstall p-skill",
    classes={
        "hash_mismatch": Expect(
            1,
            (TRUST_BLOCK + "policy hash mismatch",),
            absent=(HOOK,),
        ),
        "absent/block": Expect(1, (TRUST_BLOCK,), absent=(HOOK,)),
        "empty/block": Expect(1, (TRUST_BLOCK,), absent=(HOOK,)),
        "no_git_remote/block": Expect(1, (TRUST_BLOCK,), absent=(HOOK,)),
        "malformed/block": Expect(1, (TRUST_BLOCK,), absent=(HOOK,)),
        "cache_miss_fetch_fail/block": Expect(1, (TRUST_BLOCK,), absent=(HOOK,)),
        "garbage_response/block": Expect(1, (TRUST_BLOCK,), absent=(HOOK,)),
        "incomplete_chain": Expect(1, (TRUST_BLOCK,), absent=(HOOK,)),
        "cached_stale/org-block": Expect(1, (TRUST_BLOCK,), absent=(HOOK,)),
        "found": Expect(0, (), absent=(HOOK, SKILL)),
        "disabled": Expect(0, (), absent=(HOOK, SKILL)),
        "absent/warn": Expect(0, (), absent=(HOOK, SKILL)),
        "no_git_remote/warn": Expect(0, (), absent=(HOOK, SKILL)),
        "cache=warm-fresh": Expect(0, (), absent=(HOOK, SKILL)),
        "cache=cold": Expect(0, (), absent=(HOOK, SKILL)),
        "empty/warn": Expect(0, (_not_applied("empty"),), absent=(HOOK, SKILL)),
        "malformed/warn": Expect(0, (_not_applied("malformed"),), absent=(HOOK, SKILL)),
        "cache_miss_fetch_fail/warn": Expect(
            0, (_not_applied("cache_miss_fetch_fail"),), absent=(HOOK, SKILL)
        ),
        "garbage_response/warn": Expect(
            0, (_not_applied("garbage_response"),), absent=(HOOK, SKILL)
        ),
        "cached_stale/warn": Expect(0, (r"Using stale cached org policy",), absent=(HOOK, SKILL)),
        "cache=stale>7d-or-expired": Expect(
            0, (_not_applied("cache_miss_fetch_fail"),), absent=(HOOK, SKILL)
        ),
        "cache=stale<7d": Expect(0, (r"Using stale cached org policy",)),
    },
)


# policy/ci_checks.py -- ``apm audit --ci`` policy checks.
_CI_FAILED = r"\(policy\.fetch_failure_default=block\)"
SITE_SLICES["audit-ci"] = SiteSlice(
    arrange=_installed_parked_exec,
    command=lambda world: "apm audit --ci",
    classes={
        "cache_miss_fetch_fail/block": Expect(1, (r"Policy fetch failed: HTTP 503", _CI_FAILED)),
        "cache_miss_fetch_fail/warn": Expect(0, (r"enforcement skipped",)),
        "hash_mismatch": Expect(1, (HASH,)),
        "absent/block": Expect(1, (r"No org policy found", _CI_FAILED)),
        "absent/warn": Expect(0),
        "no_git_remote/block": Expect(1, (r"Could not determine org from git remote", _CI_FAILED)),
        "no_git_remote/warn": Expect(0),
        # #4821: the policy outcome is the one finding; no baseline check repeats it.
        "empty/block": Expect(
            1,
            (EMPTY, _CI_FAILED),
            forbids=(r"hook-approval-pins\W+Blocked by org policy", r"drift replay blocked"),
            smoke=True,
        ),
        "empty/warn": Expect(0),
        "found": Expect(1, (_CHECK_FAILED,)),
        "disabled": Expect(0),
        "malformed/block": Expect(1, (r"Policy fetch failed: Invalid policy", _CI_FAILED)),
        "malformed/warn": Expect(0, (_unavailable("malformed"),)),
        "garbage_response/block": Expect(1, (r"is not a YAML mapping", _CI_FAILED)),
        "garbage_response/warn": Expect(0, (_unavailable("garbage_response"),)),
        "incomplete_chain": Expect(1, (r"Policy fetch failed: Policy chain incomplete",)),
        "cached_stale/org-block": Expect(1, (_STALE_BLOCK,)),
        "cached_stale/warn": Expect(1, (_CHECK_FAILED,)),
        "cache=cold": Expect(1, (_CHECK_FAILED,), policy_fetch=True),
        "cache=warm-fresh": Expect(1, (_CHECK_FAILED,), policy_fetch=False),
        "cache=stale<7d": Expect(1, (_CHECK_FAILED,)),
        "cache=stale>7d-or-expired": Expect(0, (r"enforcement skipped",)),
    },
)

# commands/approve.py -- approval routes the org policy through the trust-reader
# owner (resolve_trust_policy), once per command (#4178): an unusable policy under
# the block knob refuses and writes nothing; otherwise the miss is reported once.
_APPROVE_UNRESOLVED = r"Org policy not applied"
_NOTHING_WRITTEN = r"Nothing was written"
# The org dependency denylist names the package itself: approve refuses, exit 1,
# and writes nothing, the same rule as the gate machine (#5236).
_APPROVE_DEP_DENIED = (
    r"packages/p-exec is denied by org policy \(dependency-denylist: denied by pattern: "
    r"\*\*/p-exec\); approving cannot lift it",
    r"Nothing written\.",
)
_APPROVE_GRANTED = (_APPROVE_UNRESOLVED, r"\(\d+ approved\)", r"deploy the approved executables")


def _approve_dep_denied(*, policy_fetch: bool | None = None) -> Expect:
    return Expect(
        1,
        _APPROVE_DEP_DENIED,
        forbids=_APPROVE_GRANTED,
        unchanged=("*",),
        policy_fetch=policy_fetch,
    )


SITE_SLICES["approve"] = SiteSlice(
    arrange=_installed_parked_exec,
    command=lambda world: "apm approve p-exec",
    classes={
        "cache_miss_fetch_fail/block": Expect(
            1, (*_routed_block("cache_miss_fetch_fail"), _NOTHING_WRITTEN)
        ),
        "cache_miss_fetch_fail/warn": Expect(0, (_not_applied("cache_miss_fetch_fail"),)),
        "hash_mismatch": Expect(1, (TRUST_BLOCK + "policy hash mismatch", _NOTHING_WRITTEN)),
        "absent/block": Expect(
            1, (*_routed_block("absent"), _NOTHING_WRITTEN), forbids=(_APPROVE_UNRESOLVED,)
        ),
        "absent/warn": Expect(0, forbids=(_APPROVE_UNRESOLVED,)),
        "no_git_remote/block": Expect(
            1, (*_routed_block("no_git_remote"), _NOTHING_WRITTEN), forbids=(_APPROVE_UNRESOLVED,)
        ),
        "no_git_remote/warn": Expect(0, forbids=(_APPROVE_UNRESOLVED,)),
        "empty/block": Expect(
            1, (*_routed_block("empty"), _NOTHING_WRITTEN), forbids=(_APPROVE_UNRESOLVED,)
        ),
        "empty/warn": Expect(0, (_not_applied("empty"),)),
        "found": _approve_dep_denied(),
        "disabled": Expect(0, forbids=(_APPROVE_UNRESOLVED,)),
        "malformed/block": Expect(1, (*_routed_block("malformed"), _NOTHING_WRITTEN)),
        "malformed/warn": Expect(0, (_not_applied("malformed"),)),
        "garbage_response/block": Expect(1, (*_routed_block("garbage_response"), _NOTHING_WRITTEN)),
        "garbage_response/warn": Expect(0, (_not_applied("garbage_response"),)),
        "incomplete_chain": Expect(1, (_CHAIN_BLOCK, _NOTHING_WRITTEN)),
        "cached_stale/org-block": Expect(
            1, (_STALE_BLOCK, _NOTHING_WRITTEN), forbids=(_APPROVE_UNRESOLVED,)
        ),
        "cached_stale/warn": _approve_dep_denied(),
        "cache=cold": _approve_dep_denied(policy_fetch=True),
        "cache=warm-fresh": _approve_dep_denied(policy_fetch=False),
        "cache=stale<7d": _approve_dep_denied(),
        "cache=stale>7d-or-expired": Expect(0, (_not_applied("cache_miss_fetch_fail"),)),
    },
)


def _status(outcome: str) -> Expect:
    return Expect(0, (rf"Outcome\s*\|\s*{outcome}\s",), unchanged=("*",))


# commands/policy.py -- ``apm policy status`` reports the routed outcome.
SITE_SLICES["policy-status"] = SiteSlice(
    arrange=_nothing,
    command=lambda world: "apm policy status",
    classes={
        "cache_miss_fetch_fail/block": _status("cache_miss_fetch_fail"),
        "cache_miss_fetch_fail/warn": _status("cache_miss_fetch_fail"),
        "hash_mismatch": _status("hash_mismatch"),
        "absent/block": _status("absent"),
        "absent/warn": _status("absent"),
        "no_git_remote/block": _status("no_git_remote"),
        "no_git_remote/warn": _status("no_git_remote"),
        "empty/block": _status("empty"),
        "empty/warn": _status("empty"),
        "found": _status("found"),
        "disabled": _status("disabled"),
        "malformed/block": _status("malformed"),
        "malformed/warn": _status("malformed"),
        "garbage_response/block": _status("garbage_response"),
        "garbage_response/warn": _status("garbage_response"),
        "incomplete_chain": _status("incomplete_chain"),
        "cached_stale/org-block": _status("cached_stale"),
        "cached_stale/warn": _status("cached_stale"),
        "cache=cold": _status("found"),
        "cache=warm-fresh": _status("found"),
        "cache=stale<7d": Expect(0, (r"Outcome\s*\|\s*cached_stale\s",), unchanged=("*",)),
        "cache=stale>7d-or-expired": _status("cache_miss_fetch_fail"),
    },
)

# policy/install_preflight.py dry-run path -- a preview never fails closed.
SITE_SLICES["install-dry-run-preflight"] = SiteSlice(
    arrange=_nothing,
    command=lambda world: "apm install --dry-run p-skill p-exec",
    classes={
        "cache_miss_fetch_fail/block": Expect(
            0,
            (KNOB_BLOCK,),
            unchanged=("*",),
        ),
        "cache_miss_fetch_fail/warn": Expect(0, (UNREACHABLE,), unchanged=("*",)),
        "cache=cold": Expect(0, (DENIED,), unchanged=("*",), policy_fetch=True),
        "cache=warm-fresh": Expect(0, (DENIED,), unchanged=("*",), policy_fetch=False),
        "cache=stale<7d": Expect(0, (DENIED,), unchanged=("*",)),
        "cache=stale>7d-or-expired": Expect(0, (UNREACHABLE,), unchanged=("*",)),
    },
)

# commands/update.py -- the re-gate short circuit of an update with nothing to change.
SITE_SLICES["update-regate-shortcircuit"] = SiteSlice(
    arrange=_installed_parked_exec,
    command=lambda world: "apm update",
    classes={
        "cache_miss_fetch_fail/block": Expect(1, (KNOB_BLOCK,), present=(SKILL,)),
        "cache_miss_fetch_fail/warn": Expect(0, (UNREACHABLE,), present=(SKILL,)),
        "hash_mismatch": Expect(1, (HASH,), present=(SKILL,)),
        "absent/block": Expect(1, (KNOB_BLOCK,)),
        "absent/warn": Expect(0, present=(SKILL,)),
        "no_git_remote/block": Expect(1, (KNOB_BLOCK,)),
        "no_git_remote/warn": Expect(0, present=(SKILL,)),
        "empty/block": Expect(1, (KNOB_BLOCK,)),
        "empty/warn": Expect(0, present=(SKILL,)),
        "found": Expect(1, (DENIED,)),
        "disabled": Expect(0, present=(SKILL,)),
        "malformed/block": Expect(1, (KNOB_BLOCK,), present=(SKILL,)),
        "malformed/warn": Expect(0, (r"is malformed",), present=(SKILL,)),
        "garbage_response/block": Expect(1, (KNOB_BLOCK,), present=(SKILL,)),
        "garbage_response/warn": Expect(0, (r"is not valid YAML",), present=(SKILL,)),
        "incomplete_chain": Expect(1, (r"inheritance chain is incomplete",), present=(SKILL,)),
        "cached_stale/org-block": Expect(1, (r"fetch_failure=block",)),
        "cached_stale/warn": Expect(1, (DENIED,)),
        "cache=cold": Expect(1, (DENIED,)),
        "cache=warm-fresh": Expect(1, (DENIED,)),
        # A stale cache under 7 days is applied as a fresh one (#4456).
        "cache=stale<7d": Expect(1, (DENIED,)),
        "cache=stale>7d-or-expired": Expect(0, (UNREACHABLE,), present=(SKILL,)),
    },
)


def _installed_approved_exec(world: World, replay: RowReplay) -> None:
    """p-skill and an approved p-exec deployed (hook and MCP server), under ``allow``."""
    use_policy(world, "allow")
    replay.step("apm install p-skill p-exec")
    replay.step("apm approve p-exec")
    replay.step("apm install")


# security/trust.py McpAdmission -- audit's MCP consent check admits or refuses a
# deployed server against the org policy it resolves itself.
SITE_SLICES["mcp-admission(trust.py)"] = SiteSlice(
    arrange=_installed_approved_exec,
    command=lambda world: "apm audit --ci",
    classes={
        # The deployed server's consent and drift replay route the outcome (#4259)
        # and keep its cause, so the refusal still says why no policy resolved.
        "absent/block": Expect(
            1, (*_routed_block("absent"), r"No org policy found", _CHECK_FAILED)
        ),
        "empty/block": Expect(1, (*_routed_block("empty"), EMPTY, _CHECK_FAILED)),
        "no_git_remote/block": Expect(
            1,
            (
                *_routed_block("no_git_remote"),
                r"Could not determine org from git remote",
                _CHECK_FAILED,
            ),
        ),
        "malformed/block": Expect(
            1, (*_routed_block("malformed"), r"Invalid policy", _CHECK_FAILED)
        ),
        "cache_miss_fetch_fail/block": Expect(
            1, (*_routed_block("cache_miss_fetch_fail"), r"HTTP 503", _CHECK_FAILED)
        ),
        "garbage_response/block": Expect(
            1, (*_routed_block("garbage_response"), r"is not a YAML mapping", _CHECK_FAILED)
        ),
        "incomplete_chain": Expect(1, (_CHAIN_BLOCK, _CHECK_FAILED)),
        "malformed/warn": Expect(0, (_unavailable("malformed"), _CONSENT_OK)),
        "cache_miss_fetch_fail/warn": Expect(
            0, (_unavailable("cache_miss_fetch_fail"), _CONSENT_OK)
        ),
        "garbage_response/warn": Expect(0, (_unavailable("garbage_response"), _CONSENT_OK)),
        "absent/warn": Expect(0, (_CONSENT_OK,), forbids=(_UNAVAILABLE,)),
        "empty/warn": Expect(0, (_CONSENT_OK,), forbids=(_UNAVAILABLE,)),
        "no_git_remote/warn": Expect(0, (_CONSENT_OK,), forbids=(_UNAVAILABLE,)),
        "disabled": Expect(0, (_CONSENT_OK,), forbids=(_UNAVAILABLE,)),
        "found": Expect(1, (_CONSENT_OK, _CHECK_FAILED), forbids=(_UNAVAILABLE,)),
        "cached_stale/org-block": Expect(1, (_STALE_BLOCK,)),
        "cached_stale/warn": Expect(1, (_CONSENT_OK, _CHECK_FAILED), forbids=(_UNAVAILABLE,)),
        "cache=cold": Expect(
            1, (_CONSENT_OK, _CHECK_FAILED), forbids=(_UNAVAILABLE,), policy_fetch=True
        ),
        "cache=warm-fresh": Expect(
            1, (_CONSENT_OK, _CHECK_FAILED), forbids=(_UNAVAILABLE,), policy_fetch=False
        ),
        "cache=stale<7d": Expect(1, (_CHECK_FAILED,), forbids=(_UNAVAILABLE,)),
        "cache=stale>7d-or-expired": Expect(0, (_unavailable("cache_miss_fetch_fail"),)),
        "hash_mismatch": Expect(1, (HASH,)),
    },
)

# install/local_bundle_handler.py preflight (cache_only) -- a local bundle install.
SITE_SLICES["bundle-install-preflight(cache_only)"] = SiteSlice(
    arrange=_nothing,
    command=lambda world: f"apm install {world.packages['p-exec:bundle'].spec}",
    classes={
        "cache_miss_fetch_fail/block": Expect(
            1, (TRUST_BLOCK + "no enforceable", KNOB_BLOCK), absent=(HOOK, ".mcp.json")
        ),
        "cache_miss_fetch_fail/warn": Expect(0, (UNREACHABLE,), absent=(HOOK,)),
        "cache=cold": Expect(
            1, (_POLICY_DENY_PKG, _BUNDLE_DENIED), absent=(HOOK,), policy_fetch=True
        ),
        "cache=warm-fresh": Expect(
            1,
            (r"\(cached, fetched \d+s ago\)", _BUNDLE_DENIED),
            absent=(HOOK,),
            policy_fetch=False,
        ),
        "cache=stale<7d": Expect(1, (r"(?i)stale", _BUNDLE_DENIED), absent=(HOOK,)),
        "cache=stale>7d-or-expired": Expect(0, (UNREACHABLE,), absent=(HOOK,)),
    },
)


def _site_rows():
    for site, slice_ in SITE_SLICES.items():
        for cls, expect in slice_.classes.items():
            cell_id = f"P|{site}|{cls}"
            marks = []
            if expect.smoke:
                marks.append(pytest.mark.lifecycle_smoke)
            if expect.xfail:
                marks.append(expect.xfail.mark())
            yield pytest.param(cell_id, id=cell_id, marks=marks)


def _replay(world: World) -> RowReplay:
    row = Row(
        id="T7b/policy-outcome",
        promises=("P-OWN-trust-policy-outcome",),
        packages=("p-skill", "p-exec"),
        targets=("copilot",),
        scope="project",
        given=(),
        when=(),
    )
    return RowReplay(world, row)


def _audit_layers(
    world: World,
    options: str,
    expected_exit: int,
    *,
    discovered: str = "deny-pkg",
    ci: bool = True,
    disabled: bool = False,
) -> CommandResult:
    """P-INV-I4/I7: applying or refusing a policy must leave the checkout intact."""
    replay = _replay(world)
    _installed_parked_exec(world, replay)
    use_policy(world, discovered)
    if disabled:
        world.env["APM_POLICY_DISABLE"] = "1"
    (world.project / "context.yml").write_text(
        "name: context\nversion: '1.0'\nenforcement: block\n"
        "dependencies:\n  deny: ['**/p-skill']\n",
        encoding="utf-8",
    )
    (world.project / "loose.yml").write_text(
        "name: loose\nversion: '1.0'\nenforcement: warn\ndependencies:\n  allow: ['**']\n",
        encoding="utf-8",
    )
    before = replay.observe()
    replay.step({"run": f"apm audit {'--ci' if ci else ''} {options}", "exit": expected_exit})
    after = replay.observe()
    assert not oracles.durable_changes(before, after)
    assert after.state.lockfile_bytes == before.state.lockfile_bytes
    assert replay.last is not None
    return replay.last


@pytest.mark.parametrize("fmt", ["text", "json", "sarif"])
def test_audit_policy_add_tightens_discovery(lifecycle_world: World, fmt: str) -> None:
    result = _audit_layers(lifecycle_world, f"--policy-add ./context.yml -f {fmt}", 1)
    if fmt == "text":
        assert "policy-deny-pkg/.github" in result.stderr and "context.yml" in result.stderr
        assert "enforcement=block" in result.stderr
        details = result.stdout + result.stderr
    else:
        report = json.loads(result.stdout)
        if fmt == "json":
            policy = report["policy"]
            check = next(c for c in report["checks"] if c["name"] == "dependency-denylist")
            assert not check["passed"]
            details = "\n".join(check["details"])
        else:
            run = report["runs"][0]
            policy = run["invocations"][0]["properties"]["policy"]
            details = "\n".join(
                r["message"]["text"] for r in run["results"] if r["ruleId"] == "dependency-denylist"
            )
        assert policy["enforced"] and policy["enforcement"] == "block"
        base, context = policy["chain"]
        assert base.endswith("policy-deny-pkg/.github") and context.endswith("context.yml")
    assert "p-exec: denied by pattern" in details
    assert "p-skill: denied by pattern" in details


def test_audit_policy_add_order_and_no_relaxation(lifecycle_world: World) -> None:
    result = _audit_layers(
        lifecycle_world,
        "--policy-add ./context.yml --policy-add org --policy-add ./loose.yml -f json",
        1,
    )
    report = json.loads(result.stdout)
    base, first, second = report["policy"]["chain"]
    assert base.endswith("policy-deny-pkg/.github")
    assert first.endswith("context.yml") and second.endswith("loose.yml")
    assert report["policy"]["enforcement"] == "block"
    check = next(c for c in report["checks"] if c["name"] == "dependency-denylist")
    assert not check["passed"] and len(check["details"]) == 2


def test_audit_policy_add_unreachable_fails_closed(lifecycle_world: World) -> None:
    result = _audit_layers(
        lifecycle_world, "--policy-add policy-unreachable/.github --policy-add ./loose.yml", 1
    )
    assert "policy-unreachable/.github" in result.stderr and "HTTP 503" in result.stderr
    assert "--policy-add" in result.stderr


def test_audit_policy_add_keeps_warn_discovery_visible(lifecycle_world: World) -> None:
    result = _audit_layers(
        lifecycle_world, "--policy-add ./context.yml -f json", 1, discovered="unreachable"
    )
    assert "Discovered policy" in result.stderr and "HTTP 503" in result.stderr
    report = json.loads(result.stdout)
    assert report["policy"]["enforced"] and report["policy"]["source"].endswith("context.yml")
    check = next(c for c in report["checks"] if c["name"] == "dependency-denylist")
    assert not check["passed"] and "p-skill" in check["details"][0]


def test_audit_policy_add_allows_compliant_project(lifecycle_world: World) -> None:
    result = _audit_layers(
        lifecycle_world, "--policy-add ./loose.yml -f json", 0, discovered="allow"
    )
    report = json.loads(result.stdout)
    assert report["passed"] and report["policy"]["enforcement"] == "block"
    assert report["policy"]["chain"][-1].endswith("loose.yml")


@pytest.mark.parametrize(("second", "expected_exit"), [("warn", 0), ("block", 1)])
def test_audit_policy_add_layers_share_one_enforcement(
    lifecycle_world: World, second: str, expected_exit: int
) -> None:
    """Two additions deny one package each; enforcement is the stricter of all layers."""
    layers = {
        "base": "enforcement: warn\ndependencies:\n  allow: ['**']\n",
        "a": "enforcement: warn\ndependencies:\n  deny: ['**/p-exec']\n",
        "b": f"enforcement: {second}\ndependencies:\n  deny: ['**/p-skill']\n",
    }
    for name, body in layers.items():
        (lifecycle_world.project / f"{name}.yml").write_text(
            f"name: {name}\nversion: '1.0'\n{body}", encoding="utf-8"
        )
    options = "--policy ./base.yml --policy-add ./a.yml --policy-add ./b.yml --no-fail-fast -f json"
    result = _audit_layers(lifecycle_world, options, expected_exit)

    report = json.loads(result.stdout)
    assert report["policy"]["chain"] == ["file:base.yml", "file:a.yml", "file:b.yml"]
    assert report["policy"]["source"] == "file:base.yml + file:a.yml + file:b.yml"
    assert report["policy"]["enforcement"] == second
    (check,) = [c for c in report["checks"] if c["name"] == "dependency-denylist"]
    assert len(check["details"]) == 2
    assert any("p-exec: denied by pattern" in detail for detail in check["details"])
    assert any("p-skill: denied by pattern" in detail for detail in check["details"])
    warned = second == "warn"
    assert check["passed"] is warned and check.get("warned", False) is warned
    summary = report["summary"]
    assert summary["warned"] == int(warned) and summary["failed"] == int(not warned)
    assert summary["passed"] + summary["failed"] == summary["total"]
    assert report["passed"] is warned


def test_audit_policy_replacement_still_selects_one_source(lifecycle_world: World) -> None:
    result = _audit_layers(lifecycle_world, "--policy ./loose.yml -f json", 0)
    policy = json.loads(result.stdout)["policy"]
    assert policy["source"].endswith("loose.yml") and policy["enforcement"] == "warn"
    assert "chain" not in policy


def test_audit_policy_add_uses_selected_base(lifecycle_world: World) -> None:
    result = _audit_layers(
        lifecycle_world,
        "--policy-add ./context.yml --policy ./loose.yml --policy-add org -f json",
        1,
    )
    report = json.loads(result.stdout)
    base, context = report["policy"]["chain"]
    assert base.endswith("loose.yml") and context.endswith("context.yml")
    check = next(c for c in report["checks"] if c["name"] == "dependency-denylist")
    assert len(check["details"]) == 1 and "p-skill" in check["details"][0]


def test_audit_policy_add_cannot_rescue_missing_base(lifecycle_world: World) -> None:
    result = _audit_layers(lifecycle_world, "--policy ./missing.yml --policy-add ./loose.yml", 1)
    assert "missing.yml" in result.stderr and "not found" in result.stderr


def test_audit_policy_add_discloses_operator_disable(lifecycle_world: World) -> None:
    result = _audit_layers(lifecycle_world, "--policy-add ./missing.yml -f json", 0, disabled=True)
    assert not json.loads(result.stdout)["policy"]["enforced"]
    assert "APM_POLICY_DISABLE=1" in result.stderr and "--policy-add" in result.stderr


@pytest.mark.parametrize(
    ("options", "ci", "reason"),
    [
        ("--policy-add ./context.yml", False, "requires --ci"),
        ("--no-policy --policy-add ./context.yml", True, "mutually exclusive"),
        ("--policy-add '  '", True, "must not be blank"),
    ],
)
def test_audit_policy_add_refuses_invalid_usage(
    lifecycle_world: World, options: str, ci: bool, reason: str
) -> None:
    result = _audit_layers(lifecycle_world, options, 2, ci=ci)
    assert "--policy-add" in result.stderr and reason in result.stderr


def run_site_row(world: World, cell_id: str) -> None:
    """Arrange, apply the class, run the site command, check I1-I9 and the obligation."""
    _, site, cls = cell_id.split("|", 2)
    slice_ = SITE_SLICES[site]
    expect = slice_.classes[cls]
    replay = _replay(world)
    slice_.arrange(world, replay)
    (expect.setup or CLASS_SETUPS[cls])(world, replay)
    # The org policy input changed, so the converged state no longer holds.
    replay.model = dataclasses.replace(replay.model, converged=False)
    before = replay.observe()
    world.services.reset()
    with pytest.MonkeyPatch.context() as patch:
        if expect.home_writes:
            allowed = (*rows._PROJECT_HOME_ALLOWED, *expect.home_writes)
            patch.setattr(rows, "_PROJECT_HOME_ALLOWED", allowed)
        command = (expect.command or slice_.command)(world)
        replay.step({"run": command, "exit": expect.exit})
    after = replay.observe()
    egress = tuple(world.services.egress_log())
    requested = any(entry["path"].endswith(POLICY_CONTENTS) for entry in egress)
    served = any(entry["path"].endswith(SERVED_POLICY_CONTENTS) for entry in egress)
    if expect.policy_fetch is True:
        assert requested, egress
    elif expect.policy_fetch is False:
        assert not served, egress
    oracles.check_obligation(
        cell_id,
        strength="e2e",
        before=before,
        after=after,
        result=replay.last,
        evidence=oracles.Evidence(
            exit=expect.exit,
            output_matches=expect.output,
            output_forbids=expect.forbids,
            absent={"project": expect.absent} if expect.absent else {},
            present={"project": expect.present} if expect.present else {},
            unchanged={"project": expect.unchanged} if expect.unchanged else {},
            egress=egress,
            egress_present_hosts=(API_HOST,) if expect.policy_fetch else (),
        ),
    )


@pytest.mark.parametrize("cell_id", list(_site_rows()))
def test_site_routes_the_outcome(lifecycle_world: World, cell_id: str) -> None:
    run_site_row(lifecycle_world, cell_id)


def test_blocked_install_never_claims_to_proceed(lifecycle_world: World) -> None:
    replay = _replay(lifecycle_world)
    CLASS_SETUPS["cache_miss_fetch_fail/block"](lifecycle_world, replay)
    replay.step({"run": "apm install p-skill", "exit": 1})
    assert replay.last is not None
    assert "proceeding without policy enforcement" not in replay.last.stdout


def test_every_row_is_a_policy_obligation() -> None:
    known = security_obligations()["P"]
    rows = {cell: "unit" for cell in OWNER_ROWS}
    rows.update({f"P|{site}|{cls}": "e2e" for site, s in SITE_SLICES.items() for cls in s.classes})
    unknown = sorted(set(rows) - set(known))
    assert not unknown, f"rows with no P obligation id: {unknown}"
    wrong = sorted(cell for cell, strength in rows.items() if known[cell] != strength)
    assert not wrong, f"rows whose strength differs from the obligation: {wrong}"
    assert set(CLASS_SETUPS) >= {cls for s in SITE_SLICES.values() for cls in s.classes}
