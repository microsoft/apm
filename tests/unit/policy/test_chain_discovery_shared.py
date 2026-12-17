"""Unit tests for the shared chain-aware discovery seam.

Covers:
- ``discover_policy_with_chain`` returns same chain_refs as gate-phase path
- ``no_policy=True`` short-circuits to outcome="disabled"
- ``APM_POLICY_DISABLE=1`` short-circuits to outcome="disabled"
- Cache hit path returns merged effective policy + chain_refs
- Cache miss path calls resolve_policy_chain and writes cache atomically

These tests validate that ALL command sites (gate-phase, --mcp, --dry-run)
share one discovery+chain implementation via
``apm_cli.policy.discovery.discover_policy_with_chain``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, call, patch
from urllib.parse import urlparse

import pytest

from apm_cli.policy.discovery import (
    PolicyFetchResult,
    discover_policy_with_chain,
)
from apm_cli.policy.schema import ApmPolicy, DependencyPolicy

pytestmark = pytest.mark.unit

# Patch targets -- all live in apm_cli.policy.discovery (same module)
_PATCH_DISCOVER = "apm_cli.policy.discovery.discover_policy"
_PATCH_WRITE_CACHE = "apm_cli.policy.discovery._write_cache"


# -- Helpers ---------------------------------------------------------------


def _make_policy(*, enforcement="warn", extends=None, deny=None):
    """Build a minimal ApmPolicy for testing."""
    return ApmPolicy(
        enforcement=enforcement,
        extends=extends,
        dependencies=DependencyPolicy(deny=deny),
    )


def _make_fetch(
    policy=None,
    outcome="found",
    source="org:contoso/.github",
    cached=False,
    error=None,
    cache_age_seconds=None,
):
    """Build a PolicyFetchResult for testing."""
    return PolicyFetchResult(
        policy=policy,
        source=source,
        cached=cached,
        outcome=outcome,
        error=error,
        cache_age_seconds=cache_age_seconds,
    )


# ======================================================================
# Escape hatches
# ======================================================================


class TestEscapeHatches:
    """no_policy and APM_POLICY_DISABLE short-circuit to disabled."""

    def test_env_var_disable_returns_disabled(self):
        with patch.dict(os.environ, {"APM_POLICY_DISABLE": "1"}):
            result = discover_policy_with_chain(Path("/fake"))
        assert result.outcome == "disabled"
        assert result.policy is None

    def test_env_var_disable_short_circuits_before_io(self):
        """#832: ``no_policy`` parameter was removed; env var is the only escape hatch.

        The CLI ``--no-policy`` flag is now enforced by the install
        pipeline gate / preflight helpers BEFORE they call
        ``discover_policy_with_chain``, so the function only needs the
        env-var defence-in-depth check.
        """
        # Patch the inner discovery to fail loudly so we know the early
        # short-circuit fired without doing any I/O.
        with (
            patch.dict(os.environ, {"APM_POLICY_DISABLE": "1"}),
            patch(_PATCH_DISCOVER, side_effect=AssertionError("must not be called")),
        ):
            result = discover_policy_with_chain(Path("/fake"))
        assert result.outcome == "disabled"

    def test_env_var_not_set_proceeds(self):
        """Without the env var, discovery actually runs."""
        policy = _make_policy()
        fetch = _make_fetch(policy=policy)

        with patch(_PATCH_DISCOVER, return_value=fetch):
            result = discover_policy_with_chain(Path("/fake"))
        assert result.outcome == "found"
        assert result.policy is not None


# ======================================================================
# Chain resolution
# ======================================================================


class TestChainResolution:
    """discover_policy_with_chain resolves extends: chains."""

    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_extends_triggers_chain_resolution(self, mock_discover, mock_write_cache):
        """A leaf with extends: triggers parent fetch + merge + cache write."""
        leaf = _make_policy(enforcement="warn", extends="parent-org/.github")
        leaf_fetch = _make_fetch(policy=leaf, source="org:contoso/.github", cached=False)

        parent = _make_policy(enforcement="block", deny=("evil/*",))
        parent_fetch = _make_fetch(policy=parent, source="org:parent-org/.github")

        mock_discover.side_effect = [leaf_fetch, parent_fetch]

        result = discover_policy_with_chain(Path("/fake"))

        # The merged policy should tighten to block (parent's enforcement)
        assert result.policy.enforcement == "block"
        # Parent's deny list should be merged in
        assert "evil/*" in result.policy.dependencies.deny

        # Cache writer should have been called with real chain_refs
        assert mock_write_cache.called
        kw = mock_write_cache.call_args
        chain_refs = kw.kwargs.get("chain_refs") or kw[1].get("chain_refs")
        assert chain_refs is not None
        assert len(chain_refs) == 2
        assert "parent-org/.github" in chain_refs[0]
        assert "contoso/.github" in chain_refs[1]

    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_fully_permissive_chain_reports_empty_outcome(
        self,
        mock_discover: MagicMock,
        mock_write_cache: MagicMock,
    ) -> None:
        leaf = _make_policy(extends="parent/.github")
        leaf_fetch = _make_fetch(policy=leaf, source="org:child/.github", cached=False)
        parent_fetch = _make_fetch(
            policy=_make_policy(),
            source="org:parent/.github",
            cached=False,
        )
        mock_discover.side_effect = [leaf_fetch, parent_fetch]

        result = discover_policy_with_chain(Path("/fake"))

        assert result.outcome == "empty"
        assert result.policy is not None
        mock_write_cache.assert_called_once()

    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_no_extends_no_chain_resolution(self, mock_discover, mock_write_cache):
        """Without extends:, no chain resolution or re-caching happens."""
        policy = _make_policy(enforcement="warn")
        fetch = _make_fetch(policy=policy, cached=False)
        mock_discover.return_value = fetch

        result = discover_policy_with_chain(Path("/fake"))
        mock_write_cache.assert_not_called()
        assert result.policy.enforcement == "warn"

    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_cached_result_skips_chain_resolution(self, mock_discover, mock_write_cache):
        """When result is from cache, skip re-resolution even with extends:."""
        policy = _make_policy(enforcement="warn", extends="org")
        fetch = _make_fetch(policy=policy, cached=True)
        mock_discover.return_value = fetch

        result = discover_policy_with_chain(Path("/fake"))  # noqa: F841
        mock_write_cache.assert_not_called()
        # discover_policy called only once (no parent fetch)
        assert mock_discover.call_count == 1

    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_no_cache_reaches_every_parent(
        self, mock_discover: MagicMock, mock_write_cache: MagicMock
    ) -> None:
        leaf = _make_policy(extends="parent/.github", deny=("child/deny",))
        leaf_fetch = _make_fetch(policy=leaf, source="org:child/.github", cached=False)
        parent = _make_policy(enforcement="block", deny=("parent/deny",))
        parent_fetch = _make_fetch(policy=parent, source="org:parent/.github", cached=False)
        mock_discover.side_effect = [leaf_fetch, parent_fetch]
        discover_policy_with_chain(Path("/fake"), no_cache=True)
        assert mock_discover.call_args_list == [
            call(
                Path("/fake"),
                policy_override=None,
                no_cache=True,
                expected_hash=None,
            ),
            call(Path("/fake"), policy_override="parent/.github", no_cache=True),
        ]

    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_merged_cache_retains_leaf_raw_bytes_hash(
        self, mock_discover: MagicMock, mock_write_cache: MagicMock
    ) -> None:
        leaf = _make_policy(extends="parent/.github", deny=("child/deny",))
        leaf_fetch = _make_fetch(policy=leaf, source="org:child/.github", cached=False)
        leaf_fetch.raw_bytes_hash = "sha256:" + ("a" * 64)
        parent_fetch = _make_fetch(
            policy=_make_policy(enforcement="block"),
            source="org:parent/.github",
        )
        mock_discover.side_effect = [leaf_fetch, parent_fetch]
        discover_policy_with_chain(Path("/fake"))
        assert mock_write_cache.call_args.kwargs["raw_bytes_hash"] == "sha256:" + ("a" * 64)

    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_url_chain_keeps_raw_cache_identity_but_redacts_chain_refs(
        self,
        mock_discover: MagicMock,
        mock_write_cache: MagicMock,
    ) -> None:
        raw_leaf = "https://alice:s3cr3t@policy.example.com/apm-policy.yml?sig=private-signature"
        safe_leaf = "https://policy.example.com/apm-policy.yml"
        raw_parent = "https://bob:parent-secret@policy.example.com/base.yml"
        safe_parent = "https://policy.example.com/base.yml"
        leaf = _make_policy(extends=raw_parent)
        leaf_fetch = _make_fetch(
            policy=leaf,
            source=f"url:{safe_leaf}",
            cached=False,
        )
        leaf_fetch.cache_ref = raw_leaf
        parent_fetch = _make_fetch(
            policy=_make_policy(enforcement="block"),
            source=f"url:{safe_parent}",
        )
        parent_fetch.cache_ref = raw_parent
        mock_discover.side_effect = [leaf_fetch, parent_fetch]

        discover_policy_with_chain(Path("/fake"))

        assert mock_write_cache.call_args.args[0] == raw_leaf
        chain_refs = mock_write_cache.call_args.kwargs["chain_refs"]
        parsed_refs = [urlparse(ref) for ref in chain_refs]
        assert [(parsed.hostname, parsed.path) for parsed in parsed_refs] == [
            ("policy.example.com", "/base.yml"),
            ("policy.example.com", "/apm-policy.yml"),
        ]
        assert all(parsed.username is None for parsed in parsed_refs)
        assert all(parsed.password is None for parsed in parsed_refs)
        assert all(parsed.query == "" for parsed in parsed_refs)


# ======================================================================
# Cache paths
# ======================================================================


class TestCachePaths:
    """Cache hit and cache miss paths."""

    @patch(_PATCH_DISCOVER)
    def test_cache_hit_returns_merged_policy(self, mock_discover):
        """Cached result (no extends) returns immediately."""
        policy = _make_policy(enforcement="block", deny=("bad/*",))
        fetch = _make_fetch(policy=policy, cached=True, cache_age_seconds=300)
        mock_discover.return_value = fetch

        result = discover_policy_with_chain(Path("/fake"))
        assert result.policy.enforcement == "block"
        assert result.cached is True
        assert result.cache_age_seconds == 300

    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_cache_miss_fetches_and_writes(self, mock_discover, mock_write_cache):
        """Fresh fetch with extends: merges and writes cache atomically."""
        leaf = _make_policy(enforcement="warn", extends="hub/.github")
        leaf_fetch = _make_fetch(policy=leaf, source="org:team/.github", cached=False)
        parent = _make_policy(enforcement="block")
        parent_fetch = _make_fetch(policy=parent, source="org:hub/.github")
        mock_discover.side_effect = [leaf_fetch, parent_fetch]

        result = discover_policy_with_chain(Path("/fake"))  # noqa: F841

        # Cache writer called with merged policy
        assert mock_write_cache.called
        written_policy = mock_write_cache.call_args[0][1]
        assert written_policy.enforcement == "block"


# ======================================================================
# Shared seam: gate-phase delegates here
# ======================================================================


class TestGatePhaseDelegate:
    """policy_gate._discover_with_chain delegates to the shared function."""

    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_gate_discover_returns_same_as_shared(self, mock_discover, mock_write_cache):
        """Gate-phase _discover_with_chain produces identical results."""
        from dataclasses import dataclass, field
        from typing import Any, List  # noqa: F401, UP035

        @dataclass
        class _FakeCtx:
            project_root: Path = field(default_factory=lambda: Path("/fake"))
            logger: Any = None
            no_policy: bool = False

        leaf = _make_policy(enforcement="warn", extends="parent/.github")
        leaf_fetch = _make_fetch(policy=leaf, source="org:child/.github", cached=False)
        parent = _make_policy(enforcement="block")
        parent_fetch = _make_fetch(policy=parent, source="org:parent/.github")
        mock_discover.side_effect = [leaf_fetch, parent_fetch]

        from apm_cli.install.phases.policy_gate import _discover_with_chain

        ctx = _FakeCtx()
        result = _discover_with_chain(ctx)

        # Result should have merged enforcement
        assert result.policy.enforcement == "block"

        # chain_refs in cache should cover both
        kw = mock_write_cache.call_args
        chain_refs = kw.kwargs.get("chain_refs") or kw[1].get("chain_refs")
        assert len(chain_refs) == 2


# ======================================================================
# Preflight also uses shared seam
# ======================================================================


class TestPreflightUsesSharedSeam:
    """install_preflight.run_policy_preflight uses discover_policy_with_chain."""

    @patch(
        "apm_cli.policy.install_preflight.discover_policy_with_chain",
    )
    def test_preflight_calls_chain_aware_discovery(self, mock_chain_discover):
        """run_policy_preflight invokes the chain-aware shared function."""
        policy = _make_policy(enforcement="warn")
        fetch = _make_fetch(policy=policy)
        mock_chain_discover.return_value = fetch

        from apm_cli.policy.install_preflight import run_policy_preflight

        logger = MagicMock()
        run_policy_preflight(
            project_root=Path("/fake"),
            apm_deps=[],
            no_policy=False,
            logger=logger,
        )

        mock_chain_discover.assert_called_once_with(Path("/fake"))


# ======================================================================
# Multi-level extends chain (#831)
# ======================================================================


class TestMultiLevelExtendsChain:
    """Recursive walk of `extends:` follows N levels (up to MAX_CHAIN_DEPTH)."""

    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_three_level_chain_resolves_all(self, mock_discover, mock_write_cache):
        """leaf -> mid -> root: all three policies merged, chain_refs has 3 entries."""
        leaf = _make_policy(enforcement="warn", extends="org-mid/.github")
        mid = _make_policy(enforcement="warn", extends="enterprise-root/.github")
        root = _make_policy(enforcement="block", deny=("evil/*",))

        leaf_fetch = _make_fetch(policy=leaf, source="org:contoso/.github")
        mid_fetch = _make_fetch(policy=mid, source="org:org-mid/.github")
        root_fetch = _make_fetch(policy=root, source="org:enterprise-root/.github")

        mock_discover.side_effect = [leaf_fetch, mid_fetch, root_fetch]

        result = discover_policy_with_chain(Path("/fake"))

        # Merged policy must reflect root's tightening.
        assert result.policy.enforcement == "block"
        assert "evil/*" in result.policy.dependencies.deny

        # Cache write must include all three sources, root-first (existing
        # convention also used by the 2-level case).
        kw = mock_write_cache.call_args
        chain_refs = kw.kwargs.get("chain_refs") or kw[1].get("chain_refs")
        assert chain_refs is not None
        assert len(chain_refs) == 3
        assert "enterprise-root/.github" in chain_refs[0]
        assert "org-mid/.github" in chain_refs[1]
        assert "contoso/.github" in chain_refs[2]

    @pytest.mark.req("req-pl-003")
    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_cycle_in_chain_raises(self, mock_discover, mock_write_cache):
        """A extends B, B extends A -> PolicyInheritanceError."""
        from apm_cli.policy.inheritance import PolicyInheritanceError

        leaf = _make_policy(enforcement="warn", extends="org-b/.github")
        b = _make_policy(enforcement="warn", extends="org-a/.github")
        a = _make_policy(enforcement="warn", extends="org-b/.github")

        leaf_fetch = _make_fetch(policy=leaf, source="org:org-a/.github")
        b_fetch = _make_fetch(policy=b, source="org:org-b/.github")
        a_fetch = _make_fetch(policy=a, source="org:org-a/.github")

        mock_discover.side_effect = [leaf_fetch, b_fetch, a_fetch]

        with pytest.raises(PolicyInheritanceError, match="Cycle") as exc_info:
            discover_policy_with_chain(Path("/fake"))
        assert "org-a/.github" in str(exc_info.value)
        assert "org-b/.github" in str(exc_info.value)

    @pytest.mark.req("req-pl-003")
    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_depth_limit_raises(self, mock_discover, mock_write_cache):
        """A 6-level chain exceeds MAX_CHAIN_DEPTH=5."""
        from apm_cli.policy.inheritance import (
            MAX_CHAIN_DEPTH,
            PolicyInheritanceError,
        )

        # Build leaf + 5 ancestors all chained, then a 6th that would tip it.
        # Each policy points to the next via extends:.
        levels = [f"level-{i}/.github" for i in range(6)]
        # Leaf has extends -> level-0; level-i has extends -> level-{i+1};
        # level-5 has no extends.  That gives 7 policies total > MAX=5.
        leaf = _make_policy(enforcement="warn", extends=levels[0])
        ancestors = []
        for i in range(5):
            ancestors.append(_make_policy(enforcement="warn", extends=levels[i + 1]))
        # Enough policies to overflow.

        leaf_fetch = _make_fetch(policy=leaf, source="org:leaf/.github")
        anc_fetches = [
            _make_fetch(policy=a, source=f"org:{levels[i]}") for i, a in enumerate(ancestors)
        ]
        mock_discover.side_effect = [leaf_fetch] + anc_fetches  # noqa: RUF005

        with pytest.raises(PolicyInheritanceError) as exc_info:
            discover_policy_with_chain(Path("/fake"))
        assert str(MAX_CHAIN_DEPTH) in str(exc_info.value)

    @pytest.mark.req("req-pl-010")
    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_partial_chain_fails_closed(self, mock_discover, mock_write_cache):
        """leaf -> mid -> root(404) yields no enforceable partial policy."""

        leaf = _make_policy(enforcement="warn", extends="org-mid/.github")
        mid = _make_policy(enforcement="warn", extends="enterprise-root/.github")

        leaf_fetch = _make_fetch(policy=leaf, source="org:contoso/.github")
        mid_fetch = _make_fetch(policy=mid, source="org:org-mid/.github")
        # root fetch fails: policy=None, no source
        root_fetch = _make_fetch(
            policy=None,
            source="",
            outcome="cache_miss_fetch_fail",
            error="404",
        )

        mock_discover.side_effect = [leaf_fetch, mid_fetch, root_fetch]

        result = discover_policy_with_chain(Path("/fake"))

        assert result.policy is None
        assert result.outcome == "incomplete_chain"
        assert "enterprise-root/.github" in (result.error or "")
        assert "2 of 3" in (result.error or "")
        mock_write_cache.assert_not_called()

    @patch(_PATCH_WRITE_CACHE)
    @patch(_PATCH_DISCOVER)
    def test_single_level_chain_still_works(self, mock_discover, mock_write_cache):
        """Existing single-level extends behavior is preserved."""
        leaf = _make_policy(enforcement="warn", extends="hub/.github")
        parent = _make_policy(enforcement="block")

        leaf_fetch = _make_fetch(policy=leaf, source="org:team/.github")
        parent_fetch = _make_fetch(policy=parent, source="org:hub/.github")
        mock_discover.side_effect = [leaf_fetch, parent_fetch]

        result = discover_policy_with_chain(Path("/fake"))

        assert result.policy.enforcement == "block"
        kw = mock_write_cache.call_args
        chain_refs = kw.kwargs.get("chain_refs") or kw[1].get("chain_refs")
        assert len(chain_refs) == 2


@pytest.mark.parametrize(
    ("value", "disabled"),
    [("1", True), (" 1 ", True), ("0", False), ("true", False), ("", False)],
)
def test_policy_disabled_by_env_accepts_only_the_documented_value(
    monkeypatch, value: str, disabled: bool
) -> None:
    from apm_cli.policy.discovery import policy_disabled_by_env

    monkeypatch.setenv("APM_POLICY_DISABLE", value)
    assert policy_disabled_by_env() is disabled


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX modes; the Windows twin is test_admin_policy_windows_acl::"
    "test_a_required_admin_file_refuses_the_switch_on_windows",
)
def test_a_required_admin_file_leaves_the_switch_requested_but_never_disabling(
    monkeypatch, tmp_path
) -> None:
    """#6724 review: the one switch owner refuses APM_POLICY_DISABLE=1 under a required
    admin file, so no command that reads it skips policy; the refusal line still sees it."""
    from apm_cli.policy import admin_source
    from apm_cli.policy.discovery import policy_disabled_by_env

    seam = tmp_path / "admin" / "policy.yml"
    seam.parent.mkdir()
    seam.write_text("required: true\n", encoding="utf-8")
    seam.chmod(0o644)
    monkeypatch.setenv("APM_POLICY_DISABLE", "1")
    monkeypatch.setenv(admin_source.SEAM_ENV, str(seam))
    assert policy_disabled_by_env() is False
    assert policy_disabled_by_env(requested=True) is True

    seam.write_text("dependencies:\n  deny: []\n", encoding="utf-8")
    assert policy_disabled_by_env() is True
