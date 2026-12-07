"""WS2a (#1116): shared clone cache tests for subdirectory dep deduplication.

Verifies:
1. parity: single subdir dep produces same result with/without cache.
2. dedup: two subdir deps from same repo+ref clone exactly once.
3. divergence: two subdir deps from same repo but different refs => 2 clones.
4. failure isolation: shared-clone failure surfaces to all consumers.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.shared_clone_cache import SharedCloneCache
from tests.utils.checkout_trust import trust_checkout_contents

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise(
        "P-OWN-single-file-package-materialization", "P-OWN-dependency-identity-materialization"
    ),
]


@pytest.fixture(autouse=True)
def _mock_git_object_links():
    """Mocked Git subprocesses carry no objects; real-git tests cover links."""
    with patch("apm_cli.deps.bare_cache.materialize_tracked_symlinks"):
        yield


# ---------------------------------------------------------------------------
# SharedCloneCache unit tests
# ---------------------------------------------------------------------------


class TestSharedCloneCache:
    """Direct unit tests for SharedCloneCache."""

    def test_single_subdir_dep_clones_once(self, tmp_path: Path) -> None:
        """Parity: 1 subdir dep clones once and cache returns the path."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_count = {"n": 0}

        def clone_fn(target: Path) -> None:
            clone_count["n"] += 1
            target.mkdir(parents=True, exist_ok=True)
            (target / "skills" / "X").mkdir(parents=True)
            (target / "skills" / "X" / "apm.yml").write_text("name: X\nversion: 1.0.0\n")

        result = cache.get_or_clone("https://github.com/owner/repo", "main", clone_fn)
        assert result.exists()
        assert (result / "skills" / "X" / "apm.yml").exists()
        assert clone_count["n"] == 1
        cache.cleanup()

    def test_dedup_two_subdir_deps_same_repo_ref(self, tmp_path: Path) -> None:
        """Two subdir deps from same repo+ref => exactly 1 clone invocation."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_count = {"n": 0}

        def clone_fn(target: Path) -> None:
            clone_count["n"] += 1
            target.mkdir(parents=True, exist_ok=True)
            (target / "skills" / "X").mkdir(parents=True)
            (target / "agents" / "Y").mkdir(parents=True)
            (target / "skills" / "X" / "apm.yml").write_text("name: X\n")
            (target / "agents" / "Y" / "apm.yml").write_text("name: Y\n")

        path1 = cache.get_or_clone("https://github.com/owner/repo", "main", clone_fn)
        path2 = cache.get_or_clone("https://github.com/owner/repo", "main", clone_fn)

        assert clone_count["n"] == 1
        assert path1 == path2
        assert (path1 / "skills" / "X" / "apm.yml").exists()
        assert (path1 / "agents" / "Y" / "apm.yml").exists()
        cache.cleanup()

    def test_divergent_refs_clone_independently(self, tmp_path: Path) -> None:
        """Two subdir deps from same repo but different refs => 2 clones."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_count = {"n": 0}

        def clone_fn(target: Path) -> None:
            clone_count["n"] += 1
            target.mkdir(parents=True, exist_ok=True)
            (target / "data.txt").write_text(f"ref-{clone_count['n']}")

        path1 = cache.get_or_clone("https://github.com/owner/repo", "v1.0", clone_fn)
        path2 = cache.get_or_clone("https://github.com/owner/repo", "v2.0", clone_fn)

        assert clone_count["n"] == 2
        assert path1 != path2
        cache.cleanup()

    def test_nested_gitlab_repositories_clone_independently(self, tmp_path: Path) -> None:
        """Full nested paths distinguish projects under a common group prefix."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_count = {"n": 0}

        def clone_fn(target: Path) -> None:
            clone_count["n"] += 1
            target.mkdir(parents=True, exist_ok=True)

        path1 = cache.get_or_clone(
            "https://gitlab.com/spiritt/tenants/spiritt/repo-a", "main", clone_fn
        )
        path2 = cache.get_or_clone(
            "https://gitlab.com/spiritt/tenants/spiritt/repo-b", "main", clone_fn
        )

        assert clone_count["n"] == 2
        assert path1 != path2
        cache.cleanup()

    def test_self_hosted_repositories_preserve_path_case(self, tmp_path: Path) -> None:
        """Case-distinct paths remain separate on case-sensitive Git hosts."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_count = {"n": 0}

        def clone_fn(target: Path) -> None:
            clone_count["n"] += 1
            target.mkdir(parents=True, exist_ok=True)

        path1 = cache.get_or_clone("https://git.corp/Group/Repo", "main", clone_fn)
        path2 = cache.get_or_clone("https://git.corp/group/repo", "main", clone_fn)

        assert clone_count["n"] == 2
        assert path1 != path2
        cache.cleanup()

    def test_tier0_bare_lookup_is_scoped_to_full_repository(self, tmp_path: Path) -> None:
        """A SHA fetch must not mutate a sibling nested project's bare clone."""
        cache = SharedCloneCache(base_dir=tmp_path)
        fetched = {"n": 0}
        cloned = {"n": 0}

        def clone_fn(target: Path) -> None:
            cloned["n"] += 1
            target.mkdir(parents=True, exist_ok=True)

        def fetch_fn(_bare_path: Path, _sha: str) -> bool:
            fetched["n"] += 1
            return True

        cache.get_or_clone("https://gitlab.com/spiritt/tenants/spiritt/repo-a", "main", clone_fn)
        cache.get_or_clone(
            "https://gitlab.com/spiritt/tenants/spiritt/repo-b",
            "a" * 40,
            clone_fn,
            fetch_fn=fetch_fn,
        )

        assert fetched["n"] == 0
        assert cloned["n"] == 2
        cache.cleanup()

    def test_tier0_fetch_miss_logs_safe_repository_context(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Diagnostics identify the repository without exposing URL credentials."""
        cache = SharedCloneCache(base_dir=tmp_path)
        repository_url = "https://oauth2:secret@git.corp/Group/Repo.git"

        def clone_fn(target: Path) -> None:
            target.mkdir(parents=True, exist_ok=True)

        def fail_fetch(_bare: Path, _ref: str) -> bool:
            raise RuntimeError("miss")

        cache.get_or_clone(repository_url, "main", clone_fn)

        with caplog.at_level(logging.INFO, logger="apm_cli.deps.shared_clone_cache"):
            cache.get_or_clone(
                repository_url,
                "a" * 40,
                clone_fn,
                fetch_fn=fail_fetch,
            )

        assert "git.corp/Group/Repo" in caplog.text
        assert "oauth2" not in caplog.text
        assert "secret" not in caplog.text
        cache.cleanup()

    def test_failure_surfaces_to_all_consumers(self, tmp_path: Path) -> None:
        """Shared-clone failure raises for the first caller.

        A subsequent retry with the same key should attempt a fresh clone
        (fail-closed: failures are not poison-cached).
        """
        cache = SharedCloneCache(base_dir=tmp_path)
        call_count = {"n": 0}

        def failing_clone(target: Path) -> None:
            call_count["n"] += 1
            raise RuntimeError("network timeout")

        with pytest.raises(RuntimeError, match="network timeout"):
            cache.get_or_clone("https://github.com/owner/repo", "main", failing_clone)

        # Second attempt retries (error cleared).
        with pytest.raises(RuntimeError, match="network timeout"):
            cache.get_or_clone("https://github.com/owner/repo", "main", failing_clone)

        # Both attempts called clone_fn (failure not cached).
        assert call_count["n"] == 2
        cache.cleanup()

    def test_concurrent_access_serializes_clone(self, tmp_path: Path) -> None:
        """Multiple threads waiting for the same key: only one clones."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_count = {"n": 0}
        clone_lock = threading.Lock()

        def slow_clone(target: Path) -> None:
            import time

            time.sleep(0.05)
            with clone_lock:
                clone_count["n"] += 1
            target.mkdir(parents=True, exist_ok=True)

        results: list[Path] = []
        errors: list[Exception] = []

        def worker() -> None:
            try:
                p = cache.get_or_clone("https://github.com/owner/repo", "main", slow_clone)
                results.append(p)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        assert clone_count["n"] == 1
        assert all(r == results[0] for r in results)
        cache.cleanup()

    def test_context_manager_cleanup(self, tmp_path: Path) -> None:
        """Using as context manager cleans up temp dirs."""
        with SharedCloneCache(base_dir=tmp_path) as cache:

            def clone_fn(target: Path) -> None:
                target.mkdir(parents=True, exist_ok=True)

            path = cache.get_or_clone("https://github.com/o/r", None, clone_fn)
            assert path.exists()

        # After exit, temp dirs should be cleaned
        # (path itself may or may not exist depending on shutil.rmtree timing)


# ---------------------------------------------------------------------------
# Integration with GitHubPackageDownloader.download_subdirectory_package
# ---------------------------------------------------------------------------


@trust_checkout_contents()
class TestDownloaderSharedCloneIntegration:
    """Test that the downloader uses shared_clone_cache when set."""

    def test_nested_gitlab_repositories_do_not_share_clone(self, tmp_path: Path) -> None:
        """Nested projects with a common group prefix need distinct cache entries."""
        from apm_cli.deps.github_downloader import GitHubPackageDownloader
        from apm_cli.models.apm_package import DependencyReference

        dep_a = DependencyReference.parse_from_dict(
            {
                "git": "gitlab.com/spiritt/tenants/spiritt/repo-a",
                "path": "skills/tool",
            }
        )
        dep_b = DependencyReference.parse_from_dict(
            {
                "git": "gitlab.com/spiritt/tenants/spiritt/repo-b",
                "path": "skills/tool",
            }
        )

        target_a = tmp_path / "modules" / "repo-a-tool"
        target_b = tmp_path / "modules" / "repo-b-tool"

        downloader = GitHubPackageDownloader.__new__(GitHubPackageDownloader)
        downloader.auth_resolver = MagicMock()
        downloader.token_manager = MagicMock()
        downloader._transport_selector = MagicMock()
        downloader._protocol_pref = MagicMock()
        downloader._allow_fallback = False
        downloader._fallback_port_warned = set()
        downloader._strategies = MagicMock()
        downloader.git_env = {}

        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        cache = SharedCloneCache(base_dir=cache_dir)
        downloader.shared_clone_cache = cache
        downloader.persistent_git_cache = None

        cloned_repositories: list[str] = []

        def fake_bare_clone(repo_url, bare_target, **kwargs):
            cloned_repositories.append(repo_url)
            bare_target.mkdir(parents=True, exist_ok=True)
            (bare_target / "HEAD").write_text("ref: refs/heads/main\n")
            (bare_target / "repository").write_text(repo_url)

        def fake_materialize(bare_path, consumer_dir, **kwargs):
            repo_url = (bare_path / "repository").read_text()
            package_dir = consumer_dir / "skills" / "tool"
            package_dir.mkdir(parents=True)
            (package_dir / "apm.yml").write_text(
                f"name: {repo_url.rsplit('/', 1)[-1]}\nversion: 1.0.0\n"
            )
            return "abc1234567890"

        with (
            patch.object(downloader, "_bare_clone_with_fallback", side_effect=fake_bare_clone),
            patch.object(downloader, "_materialize_from_bare", side_effect=fake_materialize),
            patch.object(downloader, "_git_env_dict", return_value={}),
            patch("apm_cli.deps.github_downloader.validate_cached_links"),
            patch("apm_cli.deps.github_downloader.validate_apm_package") as mock_validate,
        ):
            mock_result = MagicMock()
            mock_result.is_valid = True
            mock_result.package = MagicMock()
            mock_result.package.version = "1.0.0"
            mock_result.package_type = "skill"
            mock_validate.return_value = mock_result

            downloader.download_subdirectory_package(dep_a, target_a)
            downloader.download_subdirectory_package(dep_b, target_b)

        assert cloned_repositories == [dep_a.repo_url, dep_b.repo_url]
        assert "name: repo-a" in (target_a / "apm.yml").read_text()
        assert "name: repo-b" in (target_b / "apm.yml").read_text()
        cache.cleanup()

    def test_two_subdir_deps_share_single_clone(self, tmp_path: Path) -> None:
        """Mock _clone_with_fallback and verify call_count == 1 for 2 subdir deps."""
        from apm_cli.deps.github_downloader import GitHubPackageDownloader
        from apm_cli.models.apm_package import DependencyReference

        # Build two subdir dep refs from same repo
        dep_a = DependencyReference.parse("owner/repo/skills/X")
        dep_b = DependencyReference.parse("owner/repo/agents/Y")

        target_a = tmp_path / "modules" / "X"
        target_b = tmp_path / "modules" / "Y"

        # Create downloader with shared cache
        downloader = GitHubPackageDownloader.__new__(GitHubPackageDownloader)
        downloader.auth_resolver = MagicMock()
        downloader.token_manager = MagicMock()
        downloader._transport_selector = MagicMock()
        downloader._protocol_pref = MagicMock()
        downloader._allow_fallback = False
        downloader._fallback_port_warned = set()
        downloader._strategies = MagicMock()
        downloader.git_env = {}

        cache = SharedCloneCache(base_dir=tmp_path / "cache")
        (tmp_path / "cache").mkdir()
        downloader.shared_clone_cache = cache
        downloader.persistent_git_cache = None

        clone_call_count = {"n": 0}

        # New paradigm: SharedCloneCache holds bare clones; consumers
        # materialize their own working tree via _materialize_from_bare.
        # Patch _bare_clone_with_fallback to be the cache-populating
        # callable; patch _materialize_from_bare to lay down the subdir
        # contents per consumer.
        def fake_bare_clone(repo_url, bare_target, **kwargs):
            clone_call_count["n"] += 1
            bare_target.mkdir(parents=True, exist_ok=True)
            # Mark as bare-shaped (HEAD file at root, no .git/) so the
            # APM_DEBUG invariant in SharedCloneCache would not trip if
            # the caller enabled it.
            (bare_target / "HEAD").write_text("ref: refs/heads/main\n")

        def fake_materialize(bare_path, consumer_dir, **kwargs):
            consumer_dir.mkdir(parents=True, exist_ok=True)
            (consumer_dir / "skills" / "X").mkdir(parents=True)
            (consumer_dir / "skills" / "X" / "apm.yml").write_text("name: X\nversion: 1.0.0\n")
            (consumer_dir / "agents" / "Y").mkdir(parents=True)
            (consumer_dir / "agents" / "Y" / "apm.yml").write_text("name: Y\nversion: 1.0.0\n")
            return "abc1234567890"

        with (
            patch.object(downloader, "_bare_clone_with_fallback", side_effect=fake_bare_clone),
            patch.object(downloader, "_materialize_from_bare", side_effect=fake_materialize),
            patch.object(downloader, "_git_env_dict", return_value={}),
            patch("apm_cli.deps.github_downloader.validate_cached_links"),
            patch("apm_cli.deps.github_downloader.validate_apm_package") as mock_validate,
        ):
            # Configure validate mock
            mock_result = MagicMock()
            mock_result.is_valid = True
            mock_result.package = MagicMock()
            mock_result.package.version = "1.0.0"
            mock_result.package_type = "skill"
            mock_validate.return_value = mock_result

            downloader.download_subdirectory_package(dep_a, target_a)
            downloader.download_subdirectory_package(dep_b, target_b)

        # Key assertion: only 1 BARE clone despite 2 subdir deps
        # (each consumer materializes its own working tree from the bare).
        assert clone_call_count["n"] == 1
        cache.cleanup()


# ---------------------------------------------------------------------------
# #1126 fix: bare-cache + per-consumer materialization tests
# ---------------------------------------------------------------------------


def _make_bare_repo(path: Path) -> None:
    """Create a real bare git repo at ``path`` with a single commit.

    Used by tests that need a real-shaped bare for materialize-from-bare
    (mocking subprocess for those would defeat the purpose -- the test
    is precisely that the local-shared clone semantics work end-to-end).
    """
    import subprocess as sp

    work = path.parent / (path.name + "_work")
    work.mkdir(parents=True)
    sp.run(["git", "init", "-b", "main", str(work)], check=True, capture_output=True)
    sp.run(
        ["git", "-C", str(work), "config", "user.email", "t@t.t"],
        check=True,
        capture_output=True,
    )
    sp.run(
        ["git", "-C", str(work), "config", "user.name", "t"],
        check=True,
        capture_output=True,
    )
    (work / "skills").mkdir()
    (work / "skills" / "X").mkdir()
    (work / "skills" / "X" / "apm.yml").write_bytes(b"name: X\nversion: 1.0.0\n")
    (work / "agents").mkdir()
    (work / "agents" / "Y").mkdir()
    (work / "agents" / "Y" / "apm.yml").write_bytes(b"name: Y\nversion: 1.0.0\n")
    sp.run(["git", "-C", str(work), "add", "-A"], check=True, capture_output=True)
    sp.run(
        ["git", "-C", str(work), "commit", "-m", "init"],
        check=True,
        capture_output=True,
    )
    sp.run(
        ["git", "clone", "--bare", str(work), str(path)],
        check=True,
        capture_output=True,
    )


class TestBareCacheRaceCondition:
    """6.1: regression test for the parallel sparse-checkout race (#1126)."""

    @pytest.mark.windows_compat
    def test_parallel_different_subdirs_both_succeed(self, tmp_path: Path) -> None:
        """Two threads request same key, then extract different subdirs from
        the shared bare. Both must succeed (the v1 race lost one thread's
        files because the cache materialized one subdir at the cache layer).
        """
        cache = SharedCloneCache(base_dir=tmp_path)
        bare_src = tmp_path / "bare_src"
        _make_bare_repo(bare_src)

        def populate_bare(target: Path) -> None:
            # Cache lock serializes this; only one thread enters.
            import shutil

            shutil.copytree(bare_src, target)

        # Barrier forces both threads to do their materialize step in
        # parallel (after one has populated the bare and both have
        # received the same path back from the cache).
        materialize_barrier = threading.Barrier(2)
        results: dict[str, list] = {"errors": [], "subdirs_seen": []}

        def thread_a() -> None:
            try:
                bare = cache.get_or_clone("https://h/o/r", "main", populate_bare)
                # Force parallel materialize step.
                materialize_barrier.wait(timeout=5)
                consumer = tmp_path / "consumer_a"
                import subprocess as sp

                sp.run(
                    [
                        "git",
                        "clone",
                        "--local",
                        "--shared",
                        "--no-checkout",
                        str(bare),
                        str(consumer),
                    ],
                    check=True,
                    capture_output=True,
                )
                sp.run(
                    ["git", "-C", str(consumer), "checkout", "HEAD"],
                    check=True,
                    capture_output=True,
                )
                if (consumer / "skills" / "X" / "apm.yml").exists():
                    results["subdirs_seen"].append("X")
            except Exception as e:
                results["errors"].append(("a", e))

        def thread_b() -> None:
            try:
                bare = cache.get_or_clone("https://h/o/r", "main", populate_bare)
                materialize_barrier.wait(timeout=5)
                consumer = tmp_path / "consumer_b"
                import subprocess as sp

                sp.run(
                    [
                        "git",
                        "clone",
                        "--local",
                        "--shared",
                        "--no-checkout",
                        str(bare),
                        str(consumer),
                    ],
                    check=True,
                    capture_output=True,
                )
                sp.run(
                    ["git", "-C", str(consumer), "checkout", "HEAD"],
                    check=True,
                    capture_output=True,
                )
                if (consumer / "agents" / "Y" / "apm.yml").exists():
                    results["subdirs_seen"].append("Y")
            except Exception as e:
                results["errors"].append(("b", e))

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(thread_a), executor.submit(thread_b)]
            for future in futures:
                future.result()

        assert results["errors"] == [], f"Errors: {results['errors']}"
        assert "X" in results["subdirs_seen"]
        assert "Y" in results["subdirs_seen"]
        cache.cleanup()


class TestBareCloneFallback:
    """Tests for _bare_clone_with_fallback (6.4, 6.12, 6.18)."""

    def _make_downloader(self, tmp_path: Path):
        """Build a minimal downloader with the auth/transport plumbing
        sufficient for _bare_clone_with_fallback's _execute_transport_plan
        path to run synchronously through one attempt.
        """
        from apm_cli.deps.github_downloader import GitHubPackageDownloader

        d = GitHubPackageDownloader.__new__(GitHubPackageDownloader)
        d.auth_resolver = MagicMock()
        d.token_manager = MagicMock()
        d._transport_selector = MagicMock()
        d._protocol_pref = MagicMock()
        d._allow_fallback = False
        d._fallback_port_warned = set()
        d._strategies = MagicMock()
        d.git_env = {}

        # Stub the helpers the template uses.
        d._build_repo_url = MagicMock(return_value="https://example/o/r")
        d._resolve_dep_token = MagicMock(return_value="")
        d._resolve_dep_auth_ctx = MagicMock(return_value=None)
        d._sanitize_git_error = MagicMock(side_effect=lambda s: s)

        # Single-attempt plan: one HTTPS no-token attempt.
        from apm_cli.deps.transport_selection import TransportAttempt, TransportPlan

        attempt = TransportAttempt(
            scheme="https",
            label="https",
            use_token=False,
        )
        plan = TransportPlan(
            attempts=[attempt],
            strict=False,
        )
        d._transport_selector.select = MagicMock(return_value=plan)
        return d

    def test_sha_ref_tier1_init_fetch_path(self, tmp_path: Path) -> None:
        """6.4 + 6.18: full SHA triggers init+fetch tier 1 with update-ref HEAD."""
        from apm_cli.models.dependency.reference import DependencyReference

        # Real 40-char hex SHA (tier-1 only runs for full SHAs, not abbreviations).
        full_sha = "0123456789abcdef0123456789abcdef01234567"
        d = self._make_downloader(tmp_path)
        dep = DependencyReference.parse(f"o/r/skills/X#{full_sha}")
        bare = tmp_path / "bare"
        captured: list[list[str]] = []

        def fake_run(args, **kwargs):
            captured.append(list(args))
            # Tier-1 happy path: every call succeeds.
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch("subprocess.run", side_effect=fake_run):
            d._bare_clone_with_fallback(
                "https://example/o/r",
                bare,
                dep_ref=dep,
                ref=full_sha,
                is_commit_sha=True,
            )

        # Verify tier-1 sequence
        cmd_strings = [" ".join(c) for c in captured]
        assert any("init" in c and "--bare" in c for c in captured), "missing init --bare"
        assert any("remote add origin" in s for s in cmd_strings), "missing remote add"
        assert any("fetch --depth=1" in s for s in cmd_strings), "missing fetch --depth=1"
        # 6.18: update-ref HEAD <sha> MUST be called
        update_ref_calls = [
            c for c in captured if len(c) >= 4 and c[-3] == "update-ref" and c[-2] == "HEAD"
        ]
        assert len(update_ref_calls) == 1, (
            f"expected 1 update-ref HEAD call, got {update_ref_calls}"
        )
        assert update_ref_calls[0][-1] == full_sha
        # 6.19: token scrub via remote set-url origin redacted://
        assert any("remote set-url origin redacted://" in s for s in cmd_strings), (
            "missing token scrub"
        )

    def test_sha_ref_tier2_fallback_on_fetch_rejection(self, tmp_path: Path) -> None:
        """6.12: tier-1 fetch fails (server rejects SHA fetch) -> tier-2 full clone.

        Also covers Copilot review #1135: tier-2 must use the full 40-char SHA
        from `rev-parse --verify <ref>^{commit}` for `update-ref HEAD`, not
        the (possibly abbreviated) input ref.
        """
        import subprocess as sp

        from apm_cli.models.dependency.reference import DependencyReference

        full_sha = "0123456789abcdef0123456789abcdef01234567"
        d = self._make_downloader(tmp_path)
        dep = DependencyReference.parse(f"o/r/skills/X#{full_sha}")
        bare = tmp_path / "bare"
        captured: list[list[str]] = []

        def fake_run(args, **kwargs):
            captured.append(list(args))
            cmd_str = " ".join(args)
            if "fetch --depth=1" in cmd_str:
                # Tier-1 fetch fails (simulating allowReachableSHA1InWant=false)
                raise sp.CalledProcessError(1, args, stderr=b"reject")
            if "rev-parse --verify" in cmd_str:
                # Tier-2 resolves the (possibly abbreviated) ref to the
                # canonical 40-char SHA via rev-parse stdout.
                return MagicMock(returncode=0, stdout=full_sha + "\n", stderr="")
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch("subprocess.run", side_effect=fake_run):
            d._bare_clone_with_fallback(
                "https://example/o/r",
                bare,
                dep_ref=dep,
                ref=full_sha,
                is_commit_sha=True,
            )

        cmd_strings = [" ".join(c) for c in captured]
        # Tier 2: full clone --bare invoked after tier-1 failed
        assert any(
            "clone" in c and "--bare" in c and "--depth=1" not in c and "--branch" not in c
            for c in captured
        ), f"missing tier-2 full bare clone: {cmd_strings}"
        # rev-parse --verify validates the SHA
        assert any("rev-parse --verify" in s and "^{commit}" in s for s in cmd_strings), (
            "missing tier-2 SHA verify"
        )
        # update-ref HEAD <sha> still set on tier 2 with the full 40-char SHA
        update_ref_calls = [
            c for c in captured if len(c) >= 4 and c[-3] == "update-ref" and c[-2] == "HEAD"
        ]
        assert len(update_ref_calls) == 1
        assert update_ref_calls[0][-1] == full_sha

    def test_short_sha_skips_tier1_and_resolves_via_tier2(self, tmp_path: Path) -> None:
        """Copilot review #1135: short SHA must skip tier 1 (which requires
        full SHA for `git fetch <sha>`) and resolve to a 40-char SHA via
        tier 2, which expands the abbreviation to its unique commit when no
        branch or tag holds that name. The resolved 40-char SHA is what gets
        passed to `update-ref HEAD`, not the abbreviation.
        """
        from apm_cli.models.dependency.reference import DependencyReference

        short_sha = "abc1234"  # 7-char abbreviation
        full_sha = "abc12345670000000000000000000000000fffff"
        d = self._make_downloader(tmp_path)
        dep = DependencyReference.parse(f"o/r/skills/X#{short_sha}")
        bare = tmp_path / "bare"
        captured: list[list[str]] = []

        def fake_run(args, **kwargs):
            captured.append(list(args))
            cmd_str = " ".join(args)
            if "rev-parse --verify" in cmd_str or "rev-parse --disambiguate" in cmd_str:
                return MagicMock(returncode=0, stdout=full_sha + "\n", stderr="")
            if "cat-file -t" in cmd_str:
                return MagicMock(returncode=0, stdout="commit\n", stderr="")
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch("subprocess.run", side_effect=fake_run):
            d._bare_clone_with_fallback(
                "https://example/o/r",
                bare,
                dep_ref=dep,
                ref=short_sha,
                is_commit_sha=True,
            )

        cmd_strings = [" ".join(c) for c in captured]
        # Tier 1 (init+fetch) MUST NOT be attempted for short SHAs.
        assert not any("init" in c and "--bare" in c for c in captured), (
            f"tier-1 must be skipped for short SHA, got {cmd_strings}"
        )
        assert not any("fetch --depth=1" in s for s in cmd_strings), (
            "tier-1 fetch must be skipped for short SHA"
        )
        # Tier 2 full clone + rev-parse + update-ref
        assert any("clone" in c and "--bare" in c for c in captured), "missing tier-2 clone"
        update_ref_calls = [
            c for c in captured if len(c) >= 4 and c[-3] == "update-ref" and c[-2] == "HEAD"
        ]
        assert len(update_ref_calls) == 1
        # CRITICAL: the resolved full 40-char SHA is set, not the abbreviation.
        assert update_ref_calls[0][-1] == full_sha
        assert update_ref_calls[0][-1] != short_sha

    def test_symbolic_ref_tier1_shallow_clone(self, tmp_path: Path) -> None:
        """Symbolic ref triggers tier-1 shallow clone with --branch."""
        from apm_cli.models.dependency.reference import DependencyReference

        d = self._make_downloader(tmp_path)
        dep = DependencyReference.parse("o/r/skills/X#main")
        bare = tmp_path / "bare"
        captured: list[list[str]] = []

        def fake_run(args, **kwargs):
            captured.append(list(args))
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch("subprocess.run", side_effect=fake_run):
            d._bare_clone_with_fallback(
                "https://example/o/r",
                bare,
                dep_ref=dep,
                ref="main",
                is_commit_sha=False,
            )

        cmd_strings = [" ".join(c) for c in captured]
        assert any(
            "clone" in c
            and "--bare" in c
            and "--depth=1" in c
            and c[c.index("--branch") + 1] == "main"
            for c in captured
            if "--branch" in c
        ), f"missing tier-1 shallow clone: {cmd_strings}"


class TestMaterializeFromBare:
    """Tests for _materialize_from_bare (6.10, 6.11, 6.16)."""

    def _make_downloader(self):
        from apm_cli.deps.github_downloader import GitHubPackageDownloader

        d = GitHubPackageDownloader.__new__(GitHubPackageDownloader)
        d.git_env = {}
        return d

    def test_materialize_from_real_bare(self, tmp_path: Path) -> None:
        """End-to-end: real bare repo -> materialized consumer dir with content."""
        d = self._make_downloader()
        bare = tmp_path / "bare"
        _make_bare_repo(bare)
        consumer = tmp_path / "consumer"

        sha = d._materialize_from_bare(bare, consumer, ref=None, env={})

        assert (consumer / "skills" / "X" / "apm.yml").exists()
        assert (consumer / "agents" / "Y" / "apm.yml").exists()
        assert len(sha) == 40 and all(c in "0123456789abcdef" for c in sha)

    def test_consumer_resolved_sha_obtained_from_bare_not_consumer(self, tmp_path: Path) -> None:
        """6.11: rev-parse HEAD MUST target --git-dir=<bare> (not consumer).

        Consumer rev-parse opens a Repo handle that leaks on Windows and
        blocks downstream rmtree (lifetime invariant 5.2.1).
        """
        d = self._make_downloader()
        bare = tmp_path / "bare"
        consumer = tmp_path / "consumer"
        captured: list[list[str]] = []

        def fake_run(args, **kwargs):
            captured.append(list(args))
            if "rev-parse" in args:
                return MagicMock(returncode=0, stdout="abc123\n", stderr="")
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch("subprocess.run", side_effect=fake_run):
            d._materialize_from_bare(bare, consumer, ref=None, env={})

        rev_parse_calls = [c for c in captured if "rev-parse" in c]
        assert len(rev_parse_calls) == 1
        # rev-parse MUST be against --git-dir <bare>, not against consumer
        rp = rev_parse_calls[0]
        assert "--git-dir" in rp
        gd_idx = rp.index("--git-dir")
        assert rp[gd_idx + 1] == str(bare), f"rev-parse must target bare, not consumer: {rp}"

    def test_known_sha_shortcut_avoids_rev_parse(self, tmp_path: Path) -> None:
        """When known_sha is provided, skip rev-parse entirely (avoids the
        ambiguity of init+fetch bares before update-ref runs)."""
        d = self._make_downloader()
        bare = tmp_path / "bare"
        consumer = tmp_path / "consumer"
        captured: list[list[str]] = []

        def fake_run(args, **kwargs):
            captured.append(list(args))
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch("subprocess.run", side_effect=fake_run):
            sha = d._materialize_from_bare(
                bare, consumer, ref=None, env={}, known_sha="deadbeef" * 5
            )

        assert sha == "deadbeef" * 5
        rev_parse_calls = [c for c in captured if "rev-parse" in c]
        assert rev_parse_calls == [], "known_sha must skip rev-parse"

    def test_materialize_disables_lfs_smudge(self, tmp_path: Path) -> None:
        """6.16 / #5828: a required LFS filter never runs; LFS files keep their pointer."""
        import subprocess as sp

        d = self._make_downloader()
        work = tmp_path / "work"
        pointer = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"c" * 64
        pointer += b"\nsize 7\n"
        sp.run(["git", "init", "-q", "-b", "main", str(work)], check=True, capture_output=True)
        (work / ".gitattributes").write_text("*.bin filter=lfs diff=lfs merge=lfs -text\n")
        (work / "deck.bin").write_bytes(pointer)
        sp.run(["git", "-C", str(work), "add", "-A"], check=True, capture_output=True)
        sp.run(
            [
                "git",
                "-C",
                str(work),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t.t",
                "commit",
                "-qm",
                "l",
            ],
            check=True,
            capture_output=True,
        )
        bare = tmp_path / "bare"
        sp.run(
            ["git", "clone", "-q", "--bare", str(work), str(bare)], check=True, capture_output=True
        )
        failing_filter = {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "filter.lfs.smudge",
            "GIT_CONFIG_VALUE_0": "false",
            "GIT_CONFIG_KEY_1": "filter.lfs.required",
            "GIT_CONFIG_VALUE_1": "true",
        }
        consumer = tmp_path / "consumer"

        d._materialize_from_bare(bare, consumer, ref=None, env=failing_filter)

        assert (consumer / "deck.bin").read_bytes() == pointer

    def test_materialize_pins_autocrlf_false(self, tmp_path: Path) -> None:
        """6.10: core.autocrlf=false ensures byte-identical content across users."""
        d = self._make_downloader()
        bare = tmp_path / "bare"
        _make_bare_repo(bare)
        consumer = tmp_path / "consumer"

        d._materialize_from_bare(bare, consumer, ref=None, env={})

        config_text = (consumer / ".git" / "config").read_text()
        assert "autocrlf = false" in config_text or "autocrlf=false" in config_text

    def test_materialize_known_sha_checks_out_correct_commit(self, tmp_path: Path) -> None:
        """materialize_from_bare checks out known_sha, not HEAD."""
        import subprocess as sp

        from apm_cli.deps.bare_cache import materialize_from_bare

        bare = tmp_path / "bare.git"
        consumer = tmp_path / "consumer"

        env = {k: v for k, v in __import__("os").environ.items()}

        git_exe = "git"

        # Create a normal repo with 2 commits, then clone as bare.
        src = tmp_path / "src"
        src.mkdir()
        sp.run([git_exe, "init", "-b", "main", str(src)], env=env, check=True, capture_output=True)
        sp.run(
            [git_exe, "-C", str(src), "config", "user.email", "t@t"],
            env=env,
            check=True,
            capture_output=True,
        )
        sp.run(
            [git_exe, "-C", str(src), "config", "user.name", "t"],
            env=env,
            check=True,
            capture_output=True,
        )
        (src / "a.txt").write_text("first")
        sp.run([git_exe, "-C", str(src), "add", "."], env=env, check=True, capture_output=True)
        sp.run(
            [git_exe, "-C", str(src), "commit", "-m", "first"],
            env=env,
            check=True,
            capture_output=True,
        )
        first_sha = sp.run(
            [git_exe, "-C", str(src), "rev-parse", "HEAD"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        (src / "b.txt").write_text("second")
        sp.run([git_exe, "-C", str(src), "add", "."], env=env, check=True, capture_output=True)
        sp.run(
            [git_exe, "-C", str(src), "commit", "-m", "second"],
            env=env,
            check=True,
            capture_output=True,
        )

        # Clone as bare
        sp.run(
            [git_exe, "clone", "--bare", str(src), str(bare)],
            env=env,
            check=True,
            capture_output=True,
        )

        # Materialize with known_sha pointing to the FIRST commit
        resolved = materialize_from_bare(bare, consumer, ref=None, env=env, known_sha=first_sha)

        # Assert HEAD in consumer equals first_sha
        consumer_head = sp.run(
            [git_exe, "-C", str(consumer), "rev-parse", "HEAD"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert consumer_head == first_sha, f"Expected {first_sha}, got {consumer_head}"
        assert resolved == first_sha
        # First commit should have a.txt but NOT b.txt
        assert (consumer / "a.txt").exists()
        assert not (consumer / "b.txt").exists()

    """6.16: cache enforces bare-shape invariant in debug mode."""

    def test_apm_debug_rejects_non_bare_clone(self, tmp_path: Path, monkeypatch) -> None:
        """If clone_fn produces a working-tree-shaped dir under APM_DEBUG=1,
        the cache must raise (canary against v1 regression)."""
        monkeypatch.setenv("APM_DEBUG", "1")
        cache = SharedCloneCache(base_dir=tmp_path)

        def bad_populate(target: Path) -> None:
            # Working-tree shape: nested .git/, no HEAD at root
            target.mkdir(parents=True)
            (target / ".git").mkdir()

        with pytest.raises(RuntimeError, match="not a bare repo"):
            cache.get_or_clone("https://h/o/r", "main", bad_populate)
        cache.cleanup()

    def test_apm_debug_accepts_bare_clone(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("APM_DEBUG", "1")
        cache = SharedCloneCache(base_dir=tmp_path)

        def good_populate(target: Path) -> None:
            target.mkdir(parents=True)
            (target / "HEAD").write_text("ref: refs/heads/main\n")

        path = cache.get_or_clone("https://h/o/r", "main", good_populate)
        assert (path / "HEAD").is_file()
        cache.cleanup()


class TestExecuteTransportPlanWtAction:
    """6.13: regression-guard the new rmtree-before-attempt behavior in _wt_action.

    The refactor adds shutil.rmtree(target, ignore_errors=True) before
    each attempt. The 8 existing _clone_with_fallback callsites depended
    on the old behavior (no pre-rmtree); verify the new behavior is
    benign for empty/missing targets and correctly cleans stale state
    between attempts.
    """

    def test_wt_action_handles_missing_target(self, tmp_path: Path) -> None:
        """Pre-attempt rmtree must not raise on missing target."""
        from apm_cli.deps.github_downloader import GitHubPackageDownloader
        from apm_cli.models.dependency.reference import DependencyReference

        d = GitHubPackageDownloader.__new__(GitHubPackageDownloader)
        d.auth_resolver = MagicMock()
        d.token_manager = MagicMock()
        d._transport_selector = MagicMock()
        d._protocol_pref = MagicMock()
        d._allow_fallback = False
        d._fallback_port_warned = set()
        d._strategies = MagicMock()
        d.git_env = {}
        d._build_repo_url = MagicMock(return_value="https://example/o/r")
        d._resolve_dep_token = MagicMock(return_value="")
        d._resolve_dep_auth_ctx = MagicMock(return_value=None)
        d._sanitize_git_error = MagicMock(side_effect=lambda s: s)

        from apm_cli.deps.transport_selection import TransportAttempt, TransportPlan

        plan = TransportPlan(
            attempts=[TransportAttempt(scheme="https", use_token=False, label="https")],
            strict=False,
        )
        d._transport_selector.select = MagicMock(return_value=plan)
        dep = DependencyReference.parse("o/r#main")

        # Target does not exist -- _wt_action must handle gracefully.
        target = tmp_path / "does_not_exist"
        with patch("apm_cli.deps.github_downloader.Repo") as mock_repo:
            mock_repo.clone_from = MagicMock()
            d._clone_with_fallback("https://example/o/r", target, dep_ref=dep)

        mock_repo.clone_from.assert_called_once()


class TestBareCloneRetryRmtree:
    """6.15: bare clone re-attempts must wipe target between attempts.

    Specifically: when _execute_transport_plan re-invokes _bare_action
    on retry (e.g. ADO bearer retry), the prior attempt's partial bare
    state (init+fetch) must be removed before re-init, otherwise
    `git init --bare` would fail or leak state.
    """

    def test_bare_action_rmtrees_target_before_init(self, tmp_path: Path) -> None:
        """_bare_action wipes existing target via shutil.rmtree pre-init."""
        from apm_cli.deps.github_downloader import GitHubPackageDownloader
        from apm_cli.deps.transport_selection import TransportAttempt, TransportPlan
        from apm_cli.models.dependency.reference import DependencyReference

        d = GitHubPackageDownloader.__new__(GitHubPackageDownloader)
        d.auth_resolver = MagicMock()
        d.token_manager = MagicMock()
        d._transport_selector = MagicMock()
        d._protocol_pref = MagicMock()
        d._allow_fallback = False
        d._fallback_port_warned = set()
        d._strategies = MagicMock()
        d.git_env = {}
        d._build_repo_url = MagicMock(return_value="https://example/o/r")
        d._resolve_dep_token = MagicMock(return_value="")
        d._resolve_dep_auth_ctx = MagicMock(return_value=None)
        d._sanitize_git_error = MagicMock(side_effect=lambda s: s)

        plan = TransportPlan(
            attempts=[TransportAttempt(scheme="https", use_token=False, label="https")],
            strict=False,
        )
        d._transport_selector.select = MagicMock(return_value=plan)
        sha = "abc1234567890abcdef1234567890abcdef12345"
        dep = DependencyReference.parse(f"o/r/skills/X#{sha}")

        # Pre-create the target with stale content; verify it gets wiped.
        bare = tmp_path / "bare"
        bare.mkdir()
        (bare / "stale_file").write_text("from previous failed attempt")

        captured: list[list[str]] = []

        def fake_run(args, **kwargs):
            captured.append(list(args))
            # init must see clean target
            if args[1] == "init" and args[2] == "--bare":
                assert not (bare / "stale_file").exists(), "rmtree did not run before init"
            if "rev-parse" in args:
                return MagicMock(returncode=0, stdout=sha + "\n", stderr="")
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch("subprocess.run", side_effect=fake_run):
            d._bare_clone_with_fallback(
                "https://example/o/r",
                bare,
                dep_ref=dep,
                ref=sha,
                is_commit_sha=True,
            )


class TestInvalidSubdirErrorWording:
    """6.14: typo'd subdir still surfaces 'Subdirectory ... not found'.

    Regression-trap for the user-facing typo-detection promise. The WS2
    bare-cache path materializes a FULL working tree (unlike the v1
    sparse checkout that only had the requested subdir), so a future
    refactor could accidentally swallow the explicit subdir-existence
    check at the consumer level. This test ensures the typo case still
    raises with the subdir name in the message.
    """

    def test_typo_subdir_raises_subdirectory_not_found(self, tmp_path: Path) -> None:
        from apm_cli.deps.github_downloader import GitHubPackageDownloader
        from apm_cli.models.dependency.reference import DependencyReference

        # Real bare repo containing only "skills/X" and "agents/Y".
        bare_src = tmp_path / "bare_src"
        _make_bare_repo(bare_src)

        downloader = GitHubPackageDownloader()

        # Stub _bare_clone_with_fallback to copy our pre-built bare into
        # the cache target dir (avoids real network).
        def fake_bare_clone(url, target, *, dep_ref, ref, is_commit_sha):
            import shutil as _sh

            if target.exists():
                _sh.rmtree(target)
            _sh.copytree(bare_src, target)

        with SharedCloneCache(base_dir=tmp_path / "cache") as cache:
            (tmp_path / "cache").mkdir()
            downloader.shared_clone_cache = cache

            dep = DependencyReference.parse("github/awesome-copilot/skills/DOES_NOT_EXIST_TYPO")
            with (
                # The default branch is admitted at the tip a real bare clone holds.
                patch.object(
                    downloader,
                    "resolve_git_reference",
                    return_value=_default_branch(_rev_parse(tmp_path / "bare_src_work", "HEAD")),
                ),
                patch.object(downloader, "_bare_clone_with_fallback", side_effect=fake_bare_clone),
            ):
                target_out = tmp_path / "out"
                target_out.parent.mkdir(parents=True, exist_ok=True)
                with pytest.raises(
                    Exception,
                    match=r"Subdirectory ['\"]?skills/DOES_NOT_EXIST_TYPO['\"]? not found",
                ):
                    downloader.download_subdirectory_package(dep, target_out)

    @pytest.mark.parametrize("served", [True, False], ids=["fetched-by-sha", "fetch-refused"])
    def test_a_cached_bare_without_the_admitted_commit_fetches_it_by_sha(
        self, tmp_path: Path, served: bool
    ) -> None:
        """#5199: the admitted commit is fetched into the bare by SHA, or the download fails."""
        import shutil
        import subprocess as sp

        from apm_cli.deps.github_downloader import GitHubPackageDownloader
        from apm_cli.models.dependency.reference import DependencyReference

        bare_src = tmp_path / "bare_src"
        _make_bare_repo(bare_src)
        work = tmp_path / "bare_src_work"
        (work / "README.md").write_text("moved\n", encoding="utf-8")
        sp.run(["git", "-C", str(work), "add", "-A"], check=True, capture_output=True)
        sp.run(["git", "-C", str(work), "commit", "-m", "tip"], check=True, capture_output=True)
        admitted = _rev_parse(work, "HEAD")
        fetched: list[str] = []

        def fake_bare_clone(url, target, *, dep_ref, ref, is_commit_sha):
            shutil.copytree(bare_src, target)  # an older bare: no admitted commit

        def fake_fetch(bare: Path, sha: str, *, dep_ref) -> bool:
            fetched.append(sha)
            if served:
                sp.run(["git", f"--git-dir={bare}", "fetch", "-q", str(work), sha], check=True)
            return served

        downloader = GitHubPackageDownloader()
        with SharedCloneCache(base_dir=tmp_path / "cache") as cache:
            (tmp_path / "cache").mkdir()
            downloader.shared_clone_cache = cache
            dep = DependencyReference.parse("github/awesome-copilot/skills/DOES_NOT_EXIST_TYPO")
            with (
                patch.object(
                    downloader, "resolve_git_reference", return_value=_default_branch(admitted)
                ),
                patch.object(downloader, "_bare_clone_with_fallback", side_effect=fake_bare_clone),
                patch.object(downloader, "_fetch_sha_into_bare", side_effect=fake_fetch),
                pytest.raises(RuntimeError) as failed,
            ):
                downloader.download_subdirectory_package(dep, tmp_path / "out")
            # Checked under the cache lock before publishing: a bare that lacks
            # the admitted commit is never shared with another download.
            published = [path for bares in cache._repo_bares.values() for _ref, path in bares]

        assert fetched == [admitted]
        assert bool(published) is served, published
        message = str(failed.value)
        if served:
            assert "Subdirectory 'skills/DOES_NOT_EXIST_TYPO' not found" in message, message
        else:
            assert f"does not hold the admitted commit {admitted[:12]}" in message, message
        assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())


def _rev_parse(repo: Path, rev: str) -> str:
    import subprocess as sp

    return sp.run(
        ["git", "-C", str(repo), "rev-parse", rev], check=True, capture_output=True, text=True
    ).stdout.strip()


def _default_branch(commit: str):
    from apm_cli.models.dependency.types import GitReferenceType, ResolvedReference

    return ResolvedReference(
        original_ref="main",
        ref_type=GitReferenceType.BRANCH,
        resolved_commit=commit,
        ref_name="main",
    )


class TestBareScrubFetchHead:
    """Supply-chain panel follow-up: tier-1 init+fetch leaves the tokenized
    URL inside ``FETCH_HEAD`` even after the config scrub. The bare-cache
    scrub helper must truncate ``FETCH_HEAD`` so the token does not survive
    on disk in any artifact.
    """

    def test_scrub_truncates_fetch_head_when_present(self, tmp_path: Path) -> None:
        from apm_cli.deps.bare_cache import _scrub_bare_remote_url

        bare = tmp_path / "bare"
        bare.mkdir()
        fetch_head = bare / "FETCH_HEAD"
        fetch_head.write_text(
            "abcdef0123456789  branch 'main' of "
            "https://oauth2:ghp_SECRET_TOKEN_FAKE@github.com/o/r\n"
        )

        with patch("subprocess.run") as run_mock:
            run_mock.return_value = MagicMock(returncode=0, stdout="", stderr="")
            _scrub_bare_remote_url(bare, "/usr/bin/git", {})

        assert fetch_head.exists(), "FETCH_HEAD must be preserved (only truncated)"
        assert fetch_head.read_text() == "", (
            "FETCH_HEAD must be truncated so the tokenized URL does not persist on disk"
        )

    def test_scrub_no_op_when_fetch_head_absent(self, tmp_path: Path) -> None:
        from apm_cli.deps.bare_cache import _scrub_bare_remote_url

        bare = tmp_path / "bare"
        bare.mkdir()
        # No FETCH_HEAD file present (tier-2 path: full clone --bare).

        with patch("subprocess.run") as run_mock:
            run_mock.return_value = MagicMock(returncode=0, stdout="", stderr="")
            # Must not raise even when FETCH_HEAD does not exist.
            _scrub_bare_remote_url(bare, "/usr/bin/git", {})

        assert not (bare / "FETCH_HEAD").exists()


class TestAdoBareBearerRetry:
    """Panel follow-up: the ADO bearer 401 retry path in
    ``_execute_transport_plan`` must compose correctly with the bare
    clone action, so that an ADO bare cache materialization recovers
    from a stale PAT exactly the way the working-tree clone path does
    (validation parity).
    """

    def _make_ado_downloader(self, tmp_path: Path):
        from apm_cli.core.auth import AuthContext, AuthResolver, HostInfo
        from apm_cli.deps.github_downloader import GitHubPackageDownloader
        from apm_cli.deps.transport_selection import TransportAttempt, TransportPlan

        d = GitHubPackageDownloader.__new__(GitHubPackageDownloader)
        helper_store = MagicMock()
        helper_store.resolve_git_helper_credential.return_value = None
        d.auth_resolver = AuthResolver(token_manager=helper_store)
        d.auth_resolver.emit_stale_pat_diagnostic = MagicMock()
        d.token_manager = MagicMock()
        d._transport_selector = MagicMock()
        d._protocol_pref = MagicMock()
        d._allow_fallback = False
        d._fallback_port_warned = set()
        d._strategies = MagicMock()
        d.git_env = {}
        d.ado_token = "pat-token"
        d.has_ado_token = True

        # Token attempt with basic auth scheme on ADO is the trigger
        # condition for the bearer retry branch.
        d._build_repo_url = MagicMock(
            side_effect=lambda *a, **kw: (
                "https://bearer-url/o/r"
                if kw.get("auth_scheme") == "bearer"
                else "https://pat-url/o/r"
            )
        )
        d._resolve_dep_token = MagicMock(return_value="pat-token")
        ctx = AuthContext(
            token="pat-token",
            source="ADO_APM_PAT",
            token_type="unknown",
            host_info=HostInfo(
                host="dev.azure.com",
                kind="ado",
                has_public_repos=False,
                api_base="https://dev.azure.com",
            ),
            git_env={},
            auth_scheme="basic",
        )
        d._resolve_dep_auth_ctx = MagicMock(return_value=ctx)
        d.auth_resolver.resolve = MagicMock(return_value=ctx)
        d._sanitize_git_error = MagicMock(side_effect=lambda s: s)

        attempt = TransportAttempt(scheme="https", label="https-token", use_token=True)
        plan = TransportPlan(attempts=[attempt], strict=False)
        d._transport_selector.select = MagicMock(return_value=plan)
        return d

    def test_bare_clone_recovers_via_ado_bearer_after_pat_401(self, tmp_path: Path) -> None:
        """ADO bare clone: PAT 401 -> bearer retry succeeds."""
        import subprocess as sp

        from apm_cli.models.dependency.reference import DependencyReference

        d = self._make_ado_downloader(tmp_path)
        # ADO-style ref.
        dep = DependencyReference.parse("dev.azure.com/org/proj/_git/repo/skills/X#main")
        assert dep.is_azure_devops(), "fixture sanity: dep must be ADO"

        bare = tmp_path / "bare"
        schemes_seen: list[str] = []

        def fake_run(args, **kwargs):
            if "clone" in args and "--bare" in args:
                # The chain carries each credential as an Authorization
                # header in the child environment, not in the URL.
                env_text = " ".join(str(v) for v in (kwargs.get("env") or {}).values())
                scheme = "bearer" if "Bearer fake-bearer-token" in env_text else "pat"
                schemes_seen.append(scheme)
                if scheme == "pat":
                    raise sp.CalledProcessError(
                        128, args, stderr=b"fatal: Authentication failed for 'https://...'"
                    )
                return MagicMock(returncode=0, stdout="", stderr="")
            return MagicMock(returncode=0, stdout="", stderr="")

        # Stub the bearer provider to be available with a fake token.
        bearer_provider = MagicMock()
        bearer_provider.is_available.return_value = True
        bearer_provider.get_bearer_token.return_value = "fake-bearer-token"

        with (
            patch("subprocess.run", side_effect=fake_run),
            patch(
                "apm_cli.core.azure_cli.get_bearer_provider",
                return_value=bearer_provider,
            ),
        ):
            d._bare_clone_with_fallback(
                "https://pat-url/o/r",
                bare,
                dep_ref=dep,
                ref="main",
                is_commit_sha=False,
            )

        # PAT first, then the bearer retry after the PAT failure.
        assert "pat" in schemes_seen, f"expected PAT clone attempt, got {schemes_seen}"
        assert "bearer" in schemes_seen, f"expected bearer retry, got {schemes_seen}"
        assert schemes_seen.index("bearer") > schemes_seen.index("pat"), schemes_seen
        # Stale-PAT diagnostic must be emitted on bearer success.
        assert d.auth_resolver.emit_stale_pat_diagnostic.called


# ---------------------------------------------------------------------------
# #1258 fix: fetch_sha_into_bare() tests
# ---------------------------------------------------------------------------


class TestFetchShaIntoBare:
    """Tests for the fetch_sha_into_bare() free function."""

    def test_sha_already_present_returns_true_without_fetch(self, tmp_path: Path) -> None:
        """SHA already present in bare: rev-parse succeeds, no network fetch."""
        from apm_cli.deps.bare_cache import fetch_sha_into_bare
        from apm_cli.models.apm_package import DependencyReference

        bare_path = tmp_path / "bare"
        bare_path.mkdir()
        sha = "a" * 40

        dep_ref = DependencyReference.parse("owner/repo/sub#main")
        mock_execute = MagicMock()

        with patch("subprocess.run") as mock_run:
            # rev-parse returns success (exit code 0)
            mock_run.return_value = MagicMock(returncode=0)

            result = fetch_sha_into_bare(
                mock_execute,
                "https://github.com/owner/repo.git",
                bare_path,
                sha,
                dep_ref=dep_ref,
            )

        assert result is True
        # execute_transport_plan should NOT be called
        mock_execute.assert_not_called()
        # Two subprocess.run calls: rev-parse (check) + update-ref (pin ref)
        assert mock_run.call_count == 2
        pin_call_argv = mock_run.call_args_list[1][0][0]
        assert "update-ref" in pin_call_argv
        assert f"refs/heads/apm-pin-{sha[:12]}" in pin_call_argv

    def test_shallow_fetch_full_sha_succeeds(self, tmp_path: Path) -> None:
        """Full 40-char SHA: shallow fetch via transport plan succeeds."""
        from apm_cli.deps.bare_cache import fetch_sha_into_bare
        from apm_cli.models.apm_package import DependencyReference

        bare_path = tmp_path / "bare"
        bare_path.mkdir()
        sha = "b" * 40

        dep_ref = DependencyReference.parse("owner/repo/sub#main")

        # Capture the clone_action passed to execute_transport_plan
        captured_actions: list = []

        def mock_execute(
            repo_url_base: str, bare_target: Path, *, dep_ref, clone_action, **kwargs
        ) -> None:
            captured_actions.append(clone_action)
            # Simulate successful fetch by setting returncode 0
            # The clone_action will be called with url, env, target

        with patch("subprocess.run") as mock_run:
            # First rev-parse returns 1 (SHA not present)
            # Second rev-parse (after fetch) returns 0 (SHA now present)
            mock_run.side_effect = [
                MagicMock(returncode=1),  # SHA not present initially
                MagicMock(returncode=0),  # SHA present after fetch
                MagicMock(returncode=0),  # update-ref pin (apm-pin-<sha12>)
            ]

            result = fetch_sha_into_bare(
                mock_execute,
                "https://github.com/owner/repo.git",
                bare_path,
                sha,
                dep_ref=dep_ref,
            )

        assert result is True
        assert len(captured_actions) == 1
        # Invoke the captured clone_action to verify it runs the right command
        captured_action = captured_actions[0]
        with patch("subprocess.run") as mock_run_fetch:
            mock_run_fetch.return_value = MagicMock(returncode=0)
            captured_action(
                url="https://github.com/owner/repo.git",
                env={},
                target=bare_path,
            )
        # Verify the fetch command uses the URL and SHA
        call_args = mock_run_fetch.call_args[0][0]
        assert "fetch" in call_args
        assert "--depth=1" in call_args
        assert sha in call_args
        assert "https://github.com/owner/repo.git" in call_args
        # P8: verify pin ref uses the correct ref name
        pin_argv = mock_run.call_args_list[-1][0][0]
        assert "update-ref" in pin_argv
        assert f"refs/heads/apm-pin-{sha[:12]}" in pin_argv

    def test_short_sha_skips_shallow_fetch_goes_to_broad(self, tmp_path: Path) -> None:
        """Short 7-char SHA: skip shallow fetch, go directly to broad fetch."""
        from apm_cli.deps.bare_cache import fetch_sha_into_bare
        from apm_cli.models.apm_package import DependencyReference

        bare_path = tmp_path / "bare"
        bare_path.mkdir()
        sha = "c" * 7  # Short SHA

        dep_ref = DependencyReference.parse("owner/repo/sub#main")
        captured_actions: list = []

        def mock_execute(
            repo_url_base: str, bare_target: Path, *, dep_ref, clone_action, **kwargs
        ) -> None:
            captured_actions.append(clone_action)

        with patch("subprocess.run") as mock_run:
            # First rev-parse returns 1 (SHA not present)
            # Second rev-parse (after broad fetch) returns 0
            # NOTE: update-ref is skipped for non-40-char SHAs (hex validation guard)
            mock_run.side_effect = [
                MagicMock(returncode=1),  # SHA not present
                MagicMock(returncode=0),  # SHA present after broad fetch
            ]

            result = fetch_sha_into_bare(
                mock_execute,
                "https://github.com/owner/repo.git",
                bare_path,
                sha,
                dep_ref=dep_ref,
            )

        assert result is True
        # Only one transport plan call (the broad fetch, not shallow)
        assert len(captured_actions) == 1
        # Verify the broad fetch action doesn't include the SHA
        captured_action = captured_actions[0]
        with patch("subprocess.run") as mock_run_fetch:
            mock_run_fetch.return_value = MagicMock(returncode=0)
            captured_action(
                url="https://github.com/owner/repo.git",
                env={},
                target=bare_path,
            )
        call_args = mock_run_fetch.call_args[0][0]
        assert "fetch" in call_args
        # Should NOT have the SHA in a broad fetch (only the URL)
        assert sha not in call_args
        assert "https://github.com/owner/repo.git" in call_args
        # Non-40-char SHA: pin ref is intentionally skipped (hex validation guard)
        assert mock_run.call_count == 2

    def test_all_steps_fail_returns_false(self, tmp_path: Path) -> None:
        """All fetch attempts fail: return False."""
        from apm_cli.deps.bare_cache import fetch_sha_into_bare
        from apm_cli.models.apm_package import DependencyReference

        bare_path = tmp_path / "bare"
        bare_path.mkdir()
        sha = "d" * 40

        dep_ref = DependencyReference.parse("owner/repo/sub#main")

        def mock_execute_fail(
            repo_url_base: str, bare_target: Path, *, dep_ref, clone_action, **kwargs
        ) -> None:
            # Simulate transport plan failure
            raise Exception("Transport plan failed")

        with patch("subprocess.run") as mock_run:
            # rev-parse always returns 1 (SHA never present)
            mock_run.return_value = MagicMock(returncode=1)

            result = fetch_sha_into_bare(
                mock_execute_fail,
                "https://github.com/owner/repo.git",
                bare_path,
                sha,
                dep_ref=dep_ref,
            )

        assert result is False

    def test_fetch_action_uses_explicit_url_not_origin(self, tmp_path: Path) -> None:
        """Fetch action uses the explicit URL from transport plan, not 'origin'."""
        from apm_cli.deps.bare_cache import fetch_sha_into_bare
        from apm_cli.models.apm_package import DependencyReference

        bare_path = tmp_path / "bare"
        bare_path.mkdir()
        sha = "e" * 40

        dep_ref = DependencyReference.parse("owner/repo/sub#main")
        captured_actions: list = []

        def mock_execute(
            repo_url_base: str, bare_target: Path, *, dep_ref, clone_action, **kwargs
        ) -> None:
            captured_actions.append(clone_action)

        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=1),  # SHA not present
                MagicMock(returncode=0),  # SHA present after fetch
                MagicMock(returncode=0),  # update-ref pin (apm-pin-<sha12>)
            ]

            fetch_sha_into_bare(
                mock_execute,
                "https://github.com/owner/repo.git",
                bare_path,
                sha,
                dep_ref=dep_ref,
            )

        # Verify the action uses the explicit URL
        captured_action = captured_actions[0]
        explicit_url = "https://explicit.example.com/repo.git"
        with patch("subprocess.run") as mock_run_fetch:
            mock_run_fetch.return_value = MagicMock(returncode=0)
            captured_action(url=explicit_url, env={}, target=bare_path)

        call_args = mock_run_fetch.call_args[0][0]
        assert explicit_url in call_args
        # Verify "origin" is NOT used as a shorthand (remote URL is redacted)
        assert "origin" not in call_args or call_args.index("origin") < call_args.index(
            explicit_url
        )
        # Ensure 'origin' shorthand is never used (remote URL is redacted)
        for call_args_item in mock_run_fetch.call_args_list:
            argv = call_args_item[0][0] if call_args_item[0] else call_args_item[1].get("args", [])
            assert "origin" not in argv, f"Found 'origin' in fetch argv: {argv}"


# ---------------------------------------------------------------------------
# #1258 fix: SharedCloneCache repo-level reuse tests
# ---------------------------------------------------------------------------


class TestSharedCloneCacheRepoReuse:
    """Tests for SharedCloneCache repo-level bare reuse via fetch_fn."""

    def test_fetch_fn_reuses_existing_bare_for_different_sha(self, tmp_path: Path) -> None:
        """fetch_fn allows reusing an existing bare for a different SHA."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_count_1 = {"n": 0}
        clone_count_2 = {"n": 0}

        def clone_fn_1(target: Path) -> None:
            clone_count_1["n"] += 1
            target.mkdir(parents=True, exist_ok=True)
            (target / "HEAD").write_text("ref: refs/heads/main\n")

        def clone_fn_2(target: Path) -> None:
            clone_count_2["n"] += 1
            target.mkdir(parents=True, exist_ok=True)

        def fetch_fn_mock(bare_path: Path, sha: str) -> bool:
            # Simulate successful fetch
            return True

        # First call: normal clone with "main"
        path1 = cache.get_or_clone("https://github.com/owner/repo", "main", clone_fn_1)

        # Second call: fetch_fn should be tried for the SHA
        sha = "a" * 40
        path2 = cache.get_or_clone(
            "https://github.com/owner/repo",
            sha,
            clone_fn_2,
            fetch_fn=fetch_fn_mock,
        )

        # Both should return the same path (bare reuse)
        assert path1 == path2
        # clone_fn_1 called once, clone_fn_2 NOT called (fetch_fn succeeded)
        assert clone_count_1["n"] == 1
        assert clone_count_2["n"] == 0
        cache.cleanup()

    def test_fetch_fn_failure_falls_through_to_fresh_clone(self, tmp_path: Path) -> None:
        """fetch_fn returns False: fall through to fresh clone."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_count_1 = {"n": 0}
        clone_count_2 = {"n": 0}

        def clone_fn_1(target: Path) -> None:
            clone_count_1["n"] += 1
            target.mkdir(parents=True, exist_ok=True)
            (target / "HEAD").write_text("ref: refs/heads/main\n")

        def clone_fn_2(target: Path) -> None:
            clone_count_2["n"] += 1
            target.mkdir(parents=True, exist_ok=True)

        def fetch_fn_fail(bare_path: Path, sha: str) -> bool:
            # Simulate fetch failure
            return False

        # First call: normal clone
        path1 = cache.get_or_clone("https://github.com/owner/repo", "main", clone_fn_1)

        # Second call: fetch_fn fails, should fall through to clone_fn_2
        sha = "b" * 40
        path2 = cache.get_or_clone(
            "https://github.com/owner/repo",
            sha,
            clone_fn_2,
            fetch_fn=fetch_fn_fail,
        )

        # Different paths (two separate bares)
        assert path1 != path2
        # Both clone functions called once
        assert clone_count_1["n"] == 1
        assert clone_count_2["n"] == 1
        cache.cleanup()

    def test_fetch_fn_exception_falls_through_to_fresh_clone(self, tmp_path: Path) -> None:
        """fetch_fn raises: catch exception and fall through to fresh clone."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_count_1 = {"n": 0}
        clone_count_2 = {"n": 0}

        def clone_fn_1(target: Path) -> None:
            clone_count_1["n"] += 1
            target.mkdir(parents=True, exist_ok=True)
            (target / "HEAD").write_text("ref: refs/heads/main\n")

        def clone_fn_2(target: Path) -> None:
            clone_count_2["n"] += 1
            target.mkdir(parents=True, exist_ok=True)

        def fetch_fn_raises(bare_path: Path, sha: str) -> bool:
            raise RuntimeError("Fetch failed unexpectedly")

        # First call: normal clone
        path1 = cache.get_or_clone("https://github.com/owner/repo", "main", clone_fn_1)

        # Second call: fetch_fn raises, should be caught and fall through
        sha = "c" * 40
        path2 = cache.get_or_clone(
            "https://github.com/owner/repo",
            sha,
            clone_fn_2,
            fetch_fn=fetch_fn_raises,
        )

        # Different paths (two separate bares)
        assert path1 != path2
        # Both clone functions called once
        assert clone_count_1["n"] == 1
        assert clone_count_2["n"] == 1
        cache.cleanup()

    def test_fetch_fn_called_for_non_sha_refs(self, tmp_path: Path) -> None:
        """fetch_fn is called for any non-None ref (not just SHAs)."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_count_1 = {"n": 0}
        clone_count_2 = {"n": 0}
        fetch_call_count = {"n": 0}

        def clone_fn_1(target: Path) -> None:
            clone_count_1["n"] += 1
            target.mkdir(parents=True, exist_ok=True)
            (target / "HEAD").write_text("ref: refs/heads/main\n")

        def clone_fn_2(target: Path) -> None:
            clone_count_2["n"] += 1
            target.mkdir(parents=True, exist_ok=True)

        def fetch_fn_track(bare_path: Path, ref: str) -> bool:
            fetch_call_count["n"] += 1
            return True

        # First call: clone with "main"
        _ = cache.get_or_clone("https://github.com/owner/repo", "main", clone_fn_1)

        # Second call: with "develop" ref, fetch_fn should be called
        _ = cache.get_or_clone(
            "https://github.com/owner/repo",
            "develop",
            clone_fn_2,
            fetch_fn=fetch_fn_track,
        )

        # fetch_fn should have been called
        assert fetch_call_count["n"] == 1
        cache.cleanup()

    def test_fetch_fn_not_called_when_ref_is_none(self, tmp_path: Path) -> None:
        """fetch_fn is not called when ref is None."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_count_1 = {"n": 0}
        clone_count_2 = {"n": 0}
        fetch_call_count = {"n": 0}

        def clone_fn_1(target: Path) -> None:
            clone_count_1["n"] += 1
            target.mkdir(parents=True, exist_ok=True)
            (target / "HEAD").write_text("ref: refs/heads/main\n")

        def clone_fn_2(target: Path) -> None:
            clone_count_2["n"] += 1
            target.mkdir(parents=True, exist_ok=True)

        def fetch_fn_track(bare_path: Path, ref: str) -> bool:
            fetch_call_count["n"] += 1
            return True

        # First call: clone with "main"
        _ = cache.get_or_clone("https://github.com/owner/repo", "main", clone_fn_1)

        # Second call: with ref=None, fetch_fn should NOT be called
        _ = cache.get_or_clone(
            "https://github.com/owner/repo",
            None,
            clone_fn_2,
            fetch_fn=fetch_fn_track,
        )

        # fetch_fn should NOT have been called (ref is None)
        assert fetch_call_count["n"] == 0
        # Both clones called (no fetch opportunity)
        assert clone_count_1["n"] == 1
        assert clone_count_2["n"] == 1
        cache.cleanup()

    def test_repo_bares_cleared_on_cleanup(self, tmp_path: Path) -> None:
        """_find_repo_bare returns None after cleanup."""
        cache = SharedCloneCache(base_dir=tmp_path)

        def clone_fn(target: Path) -> None:
            target.mkdir(parents=True, exist_ok=True)
            (target / "HEAD").write_text("ref: refs/heads/main\n")

        # Clone to populate _repo_bares
        path = cache.get_or_clone("https://github.com/owner/repo", "main", clone_fn)
        assert path is not None

        # Verify _find_repo_bare finds it
        found = cache._find_repo_bare("https://github.com/owner/repo")
        assert found is not None

        # After cleanup, _find_repo_bare should return None
        cache.cleanup()
        found_after = cache._find_repo_bare("https://github.com/owner/repo")
        assert found_after is None

    def test_fetch_fn_none_skips_tier0(self, tmp_path: Path) -> None:
        """When fetch_fn is None, Tier-0 is skipped even if repo_bares has entries."""
        cache = SharedCloneCache(base_dir=tmp_path)
        clone_called = threading.Event()

        def clone_fn(target: Path) -> None:
            clone_called.set()
            target.mkdir(parents=True, exist_ok=True)
            (target / "HEAD").write_text("ref: refs/heads/main\n")

        # First clone populates _repo_bares
        cache.get_or_clone("https://gh/o/r", "main", clone_fn)

        # Second call with fetch_fn=None should NOT try Tier-0
        clone2_called = threading.Event()

        def clone_fn2(target: Path) -> None:
            clone2_called.set()
            target.mkdir(parents=True, exist_ok=True)
            (target / "HEAD").write_text("ref: refs/heads/main\n")

        cache.get_or_clone("https://gh/o/r", "dev", clone_fn2, fetch_fn=None)
        assert clone2_called.is_set(), "Should have cloned fresh when fetch_fn=None"
        cache.cleanup()


# ---------------------------------------------------------------------------
# #1258 fix: materialize_from_bare checkout target tests
# ---------------------------------------------------------------------------


class TestMaterializeCheckoutTarget:
    """Tests for materialize_from_bare known_sha parameter."""

    def test_checkout_uses_known_sha_when_provided(self, tmp_path: Path) -> None:
        """materialize_from_bare uses known_sha for checkout when provided."""
        from apm_cli.deps.bare_cache import materialize_from_bare

        bare_path = tmp_path / "bare"
        bare_path.mkdir()
        consumer_dir = tmp_path / "consumer"
        known_sha = "f" * 40

        with patch("subprocess.run") as mock_run:
            # Mock all subprocess calls (clone, config, checkout)
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")

            materialize_from_bare(
                bare_path,
                consumer_dir,
                ref=None,
                env={},
                known_sha=known_sha,
            )

        # Find the checkout call and verify it uses the known_sha
        checkout_calls = [call for call in mock_run.call_args_list if call[0][0][-2] == "checkout"]
        assert len(checkout_calls) > 0, "checkout command should have been called"

        # The checkout command should use the known_sha as the target, not HEAD
        checkout_args = checkout_calls[0][0][0]
        assert known_sha in checkout_args

    def test_checkout_uses_head_when_known_sha_is_none(self, tmp_path: Path) -> None:
        """materialize_from_bare uses HEAD for checkout when known_sha is None."""
        from apm_cli.deps.bare_cache import materialize_from_bare

        bare_path = tmp_path / "bare"
        bare_path.mkdir()
        consumer_dir = tmp_path / "consumer"

        with patch("subprocess.run") as mock_run:
            # Mock all subprocess calls
            mock_run.return_value = MagicMock(returncode=0, stdout="abc1234567890", stderr="")

            materialize_from_bare(
                bare_path,
                consumer_dir,
                ref=None,
                env={},
                known_sha=None,
            )

        # Find the checkout call and verify it uses HEAD
        checkout_calls = [call for call in mock_run.call_args_list if call[0][0][-2] == "checkout"]
        assert len(checkout_calls) > 0, "checkout command should have been called"

        checkout_args = checkout_calls[0][0][0]
        assert "HEAD" in checkout_args
