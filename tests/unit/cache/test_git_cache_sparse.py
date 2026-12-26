"""Tests for sparse-cone checkout support in GitCache (perf #1433)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import pytest

from apm_cli.cache.git_cache import (
    GitCache,
    _partial_clone_fallback_warning,
    _partial_clone_filter_unsupported,
    _variant_key,
)


@pytest.fixture(autouse=True)
def _allow_bare_repos(monkeypatch):
    """Override safe.bareRepository so `git -C <bare>` works in test env."""
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "safe.bareRepository")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "all")


class TestVariantKey:
    """Variant key derivation must be deterministic and order-independent."""

    def test_empty_or_none_is_full(self):
        assert _variant_key(None) == "full"
        assert _variant_key([]) == "full"

    def test_sparse_paths_produce_sparse_prefix(self):
        v = _variant_key(["plugins/x"])
        assert v.startswith("sparse-")
        # 16 hex chars after the prefix
        assert len(v) == len("sparse-") + 16

    def test_order_independent(self):
        assert _variant_key(["a", "b"]) == _variant_key(["b", "a"])

    def test_distinct_sets_distinct_keys(self):
        assert _variant_key(["a"]) != _variant_key(["b"])
        assert _variant_key(["a", "b"]) != _variant_key(["a"])

    def test_deterministic_across_calls(self):
        v1 = _variant_key(["plugins/x", "tools/y"])
        v2 = _variant_key(["tools/y", "plugins/x"])
        assert v1 == v2


def test_partial_clone_warning_redacts_url_credentials() -> None:
    """A completed filter fallback warning never exposes URL credentials."""
    warning = _partial_clone_fallback_warning(
        "https://alice:" + "example-token" + "@github.com/acme/private"
    )
    rendered_url = next(token.rstrip(";") for token in warning.split() if "://" in token)
    parsed = urlparse(rendered_url)

    assert parsed.hostname == "github.com"
    assert parsed.username == "***"
    assert parsed.password is None


def test_auth_failure_is_not_classified_as_filter_rejection() -> None:
    """An authentication failure must reach the outer AuthResolver immediately."""
    failure = subprocess.CalledProcessError(
        128,
        ("git", "clone"),
        stderr="fatal: Authentication failed",
    )

    assert _partial_clone_filter_unsupported(failure) is False


def test_sparse_cache_hit_runs_no_link_materialization(tmp_path: Path) -> None:
    """A clean sparse hit was materialized at creation; it reuses the shard as is."""
    from tests.utils.git_link_fixture import build_link_origin

    origin, sha = build_link_origin(tmp_path)
    cache = GitCache(tmp_path / "cache")
    first = cache.get_checkout(str(origin), sha, locked_sha=sha, sparse_paths=["pkg"])

    with patch("apm_cli.cache.git_cache.materialize_tracked_symlinks") as materialize:
        for _ in range(10):
            assert (
                cache.get_checkout(str(origin), sha, locked_sha=sha, sparse_paths=["pkg"]) == first
            )

    materialize.assert_not_called()


def _build_local_bare_repo(tmp_path: Path) -> tuple[Path, str]:
    """Create a local git repo with multiple top-level subdirs and a bare clone.

    Returns (bare_path, head_sha).
    """
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "t@e"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "t"], check=True)

    for sub in ("alpha", "beta", "gamma"):
        d = work / sub
        d.mkdir()
        (d / "file.txt").write_text(f"{sub}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "."], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-q", "-m", "init"], check=True)
    sha = subprocess.run(
        ["git", "-C", str(work), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    bare = tmp_path / "bare.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True)
    return bare, sha


class TestGetCheckoutLayout:
    """get_checkout must land checkouts at <shard>/<sha>/<variant>/."""

    def test_full_variant_layout(self, tmp_path: Path):
        bare, sha = _build_local_bare_repo(tmp_path)
        cache_root = tmp_path / "cache"
        cache = GitCache(cache_root)

        url = bare.as_uri()
        result = cache.get_checkout(url, "main", locked_sha=sha)
        assert result.name == "full"
        assert result.parent.name == sha
        assert (result / "alpha" / "file.txt").is_file()
        assert (result / "beta" / "file.txt").is_file()
        assert (result / "gamma" / "file.txt").is_file()

    def test_sparse_variant_layout_only_requested_subdir(self, tmp_path: Path):
        bare, sha = _build_local_bare_repo(tmp_path)
        cache_root = tmp_path / "cache"
        cache = GitCache(cache_root)

        url = bare.as_uri()
        result = cache.get_checkout(url, "main", locked_sha=sha, sparse_paths=["alpha"])
        assert result.name.startswith("sparse-")
        assert result.parent.name == sha
        assert (result / "alpha" / "file.txt").is_file()
        # Sparse-cone excludes other top-level dirs:
        assert not (result / "beta").exists()
        assert not (result / "gamma").exists()

    def test_full_and_sparse_coexist(self, tmp_path: Path):
        bare, sha = _build_local_bare_repo(tmp_path)
        cache_root = tmp_path / "cache"
        cache = GitCache(cache_root)

        url = bare.as_uri()
        full = cache.get_checkout(url, "main", locked_sha=sha)
        sparse = cache.get_checkout(url, "main", locked_sha=sha, sparse_paths=["alpha"])
        # Both live under same SHA parent, different variant subdirs.
        assert full.parent == sparse.parent
        assert full != sparse
        assert full.is_dir()
        assert sparse.is_dir()

    def test_two_distinct_sparse_sets_separate_shards(self, tmp_path: Path):
        bare, sha = _build_local_bare_repo(tmp_path)
        cache_root = tmp_path / "cache"
        cache = GitCache(cache_root)

        url = bare.as_uri()
        a = cache.get_checkout(url, "main", locked_sha=sha, sparse_paths=["alpha"])
        b = cache.get_checkout(url, "main", locked_sha=sha, sparse_paths=["beta"])
        assert a != b
        assert a.parent == b.parent
        assert (a / "alpha").is_dir()
        assert not (a / "beta").exists()
        assert (b / "beta").is_dir()
        assert not (b / "alpha").exists()


class TestPartialBareFlavor:
    """Partial-clone (perf #1433 follow-up): sparse callers should
    use the ``__p`` bare flavor and the consumer should be configured
    as a promisor."""

    def test_sparse_caller_uses_partial_bare_dir(self, tmp_path: Path):
        bare, sha = _build_local_bare_repo(tmp_path)
        cache_root = tmp_path / "cache"
        cache = GitCache(cache_root)

        url = bare.as_uri()
        cache.get_checkout(url, "main", locked_sha=sha, sparse_paths=["alpha"])

        # The partial-flavor bare lives at <shard>__p.
        bare_root = cache_root / "git" / "db_v1"
        partial_bares = [p for p in bare_root.iterdir() if p.is_dir() and p.name.endswith("__p")]
        assert len(partial_bares) == 1
        full_bares = [p for p in bare_root.iterdir() if p.is_dir() and not p.name.endswith("__p")]
        assert len(full_bares) == 0

    def test_full_caller_uses_non_partial_bare_dir(self, tmp_path: Path):
        bare, sha = _build_local_bare_repo(tmp_path)
        cache_root = tmp_path / "cache"
        cache = GitCache(cache_root)

        url = bare.as_uri()
        cache.get_checkout(url, "main", locked_sha=sha)

        bare_root = cache_root / "git" / "db_v1"
        partial_bares = [p for p in bare_root.iterdir() if p.is_dir() and p.name.endswith("__p")]
        assert len(partial_bares) == 0
        full_bares = [p for p in bare_root.iterdir() if p.is_dir() and not p.name.endswith("__p")]
        assert len(full_bares) == 1

    def test_full_and_sparse_callers_coexist_as_separate_bare_flavors(self, tmp_path: Path):
        bare, sha = _build_local_bare_repo(tmp_path)
        cache_root = tmp_path / "cache"
        cache = GitCache(cache_root)

        url = bare.as_uri()
        cache.get_checkout(url, "main", locked_sha=sha)
        cache.get_checkout(url, "main", locked_sha=sha, sparse_paths=["alpha"])

        bare_root = cache_root / "git" / "db_v1"
        names = sorted(p.name for p in bare_root.iterdir() if p.is_dir())
        assert len(names) == 2
        assert sum(1 for n in names if n.endswith("__p")) == 1
        assert sum(1 for n in names if not n.endswith("__p")) == 1

    def test_promisor_config_set_on_sparse_consumer(self, tmp_path: Path):
        bare, sha = _build_local_bare_repo(tmp_path)
        cache_root = tmp_path / "cache"
        cache = GitCache(cache_root)

        url = bare.as_uri()
        result = cache.get_checkout(url, "main", locked_sha=sha, sparse_paths=["alpha"])

        # Consumer's remote.origin.url must point at the promisor URL,
        # not the local bare path, so lazy blob fetch can reach upstream.
        cfg = subprocess.run(
            ["git", "-C", str(result), "config", "remote.origin.url"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert cfg == url
        promisor = subprocess.run(
            ["git", "-C", str(result), "config", "remote.origin.promisor"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert promisor == "true"
        pfilter = subprocess.run(
            ["git", "-C", str(result), "config", "remote.origin.partialclonefilter"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert pfilter == "blob:none"

    def test_promisor_setup_uses_single_config_spawn(self, tmp_path: Path, monkeypatch):
        """The promisor keys ride on the clone via ``-c``; only ``remote.origin.url``
        needs a post-clone ``git config`` (clone always rewrites url to the source).

        Guards the spawn-count reduction: three ``git config`` subprocesses
        collapsed to one, which matters on hosts where each process exec is
        expensive.
        """
        bare, sha = _build_local_bare_repo(tmp_path)
        cache = GitCache(tmp_path / "cache")

        real_run = subprocess.run
        clone_cmds: list[list[str]] = []
        config_cmds: list[list[str]] = []

        def _spy(cmd, *args, **kwargs):
            # Normalize any argv sequence (list/tuple) to a copied list so a
            # call site that passes a tuple can't slip past this spawn guard.
            # A bare str command (shell=True) is wrapped so ``in`` still works.
            argv = [cmd] if isinstance(cmd, (str, bytes)) else list(cmd)
            if "clone" in argv:
                clone_cmds.append(argv)
            if "config" in argv:
                config_cmds.append(argv)
            return real_run(cmd, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", _spy)

        url = bare.as_uri()
        cache.get_checkout(url, "main", locked_sha=sha, sparse_paths=["alpha"])

        # The consumer clone carries the two clone-survivable promisor keys.
        consumer_clone = next(c for c in clone_cmds if "--no-checkout" in c and "--shared" in c)
        joined = " ".join(consumer_clone)
        assert "remote.origin.promisor=true" in joined
        assert "remote.origin.partialclonefilter=blob:none" in joined
        # Exactly one post-clone `git config` -- for remote.origin.url only.
        url_configs = [c for c in config_cmds if "remote.origin.url" in c]
        assert len(url_configs) == 1
        assert not any("remote.origin.promisor" in c for c in config_cmds)
        assert not any("remote.origin.partialclonefilter" in c for c in config_cmds)

    def test_full_consumer_has_no_promisor_config(self, tmp_path: Path):
        bare, sha = _build_local_bare_repo(tmp_path)
        cache_root = tmp_path / "cache"
        cache = GitCache(cache_root)

        url = bare.as_uri()
        result = cache.get_checkout(url, "main", locked_sha=sha)

        # Full path: no promisor config; remote.origin.url points at
        # local bare (default `clone --local` behavior).
        rc = subprocess.run(
            ["git", "-C", str(result), "config", "remote.origin.promisor"],
            capture_output=True,
            text=True,
        )
        assert rc.returncode != 0  # config key not set

    def test_partial_clone_fallback_to_full_on_server_rejection(self, tmp_path: Path, monkeypatch):
        """Server rejects --filter=blob:none -> retry without filter succeeds.

        Older Gerrit / pre-2.20 GHE do not support filter v2. The cache
        must transparently degrade to a full bare clone (baseline
        behavior) rather than fail the install.
        """
        bare, sha = _build_local_bare_repo(tmp_path)
        cache_root = tmp_path / "cache"
        cache = GitCache(cache_root)

        import apm_cli.cache.git_cache as git_cache_mod

        real_run = subprocess.run
        rejected: list[list[str]] = []
        retried: list[list[str]] = []
        warnings: list[str] = []

        def fake_run(cmd, *args, **kwargs):
            if isinstance(cmd, list) and "--filter=blob:none" in cmd:
                rejected.append(list(cmd))
                raise subprocess.CalledProcessError(
                    128, cmd, output=b"", stderr=b"fatal: server does not support filter"
                )
            if (
                isinstance(cmd, list)
                and "clone" in cmd
                and "--bare" in cmd
                and "--filter=blob:none" not in cmd
            ):
                retried.append(list(cmd))
            return real_run(cmd, *args, **kwargs)

        monkeypatch.setattr(git_cache_mod.subprocess, "run", fake_run)
        monkeypatch.setattr(
            "apm_cli.utils.console._rich_warning",
            warnings.append,
        )

        url = bare.as_uri()
        result = cache.get_checkout(url, "main", locked_sha=sha, sparse_paths=["alpha"])

        assert rejected, "partial clone (with --filter) should have been attempted"
        assert retried, "fallback retry (without --filter) should have been issued"
        assert all("--filter=blob:none" not in c for c in retried)
        assert len(warnings) == 1
        assert "Partial clone unavailable" in warnings[0]
        assert "cached a full bare clone instead" in warnings[0]
        assert (result / "alpha" / "file.txt").is_file()

    def test_partial_clone_auth_failure_does_not_retry_full_clone(
        self,
        tmp_path: Path,
        monkeypatch,
    ):
        """Auth failure exits after one negotiation so AuthResolver can retry."""
        cache = GitCache(tmp_path / "cache")
        clone_commands: list[list[str]] = []

        def reject_auth(cmd, *args, **kwargs):
            argv = list(cmd)
            if "clone" in argv and "--bare" in argv:
                clone_commands.append(argv)
                raise subprocess.CalledProcessError(
                    128,
                    argv,
                    stderr="fatal: Authentication failed",
                )
            raise AssertionError(f"unexpected subprocess: {argv}")

        import apm_cli.cache.git_cache as git_cache_mod

        monkeypatch.setattr(git_cache_mod.subprocess, "run", reject_auth)

        with pytest.raises(RuntimeError, match="Failed to clone"):
            cache.get_checkout(
                "https://github.com/acme/private",
                "a" * 40,
                locked_sha="a" * 40,
                sparse_paths=["alpha"],
            )

        assert len(clone_commands) == 1
        assert "--filter=blob:none" in clone_commands[0]


def _build_repo_with_out_of_cone_symlink_target(tmp_path: Path) -> tuple[Path, str]:
    """Repro shape for #2707: a symlink inside the cone, target outside it."""
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "t@e"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "t"], check=True)

    cone_dir = work / "alpha" / "skill"
    cone_dir.mkdir(parents=True)
    (cone_dir / "ref.md").write_text("stand-in for a symlink entry\n")

    shared_dir = work / "shared"
    shared_dir.mkdir()
    (shared_dir / "ref.md").write_text("the real target content\n")

    subprocess.run(["git", "-C", str(work), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(work), "commit", "-q", "-m", "test: init fixture repo"], check=True
    )
    sha = subprocess.run(
        ["git", "-C", str(work), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    bare = tmp_path / "bare-symlink.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True)
    return bare, sha


class TestDanglingSymlinkRepair:
    """#2707: GitCache's sparse-cone checkout must not ship a dangling symlink."""

    def test_out_of_cone_link_resolves_without_widening(self, tmp_path: Path) -> None:
        """A link whose target sits outside the cone resolves from Git objects."""
        from tests.utils.git_link_fixture import EXPECTED_PKG, build_link_origin, tree_bytes

        origin, sha = build_link_origin(tmp_path)
        cache = GitCache(tmp_path / "cache")

        result = cache.get_checkout(str(origin), "main", locked_sha=sha, sparse_paths=["pkg"])

        assert tree_bytes(result / "pkg") == EXPECTED_PKG
        assert not (result / "shared").exists()

    def test_no_dangling_symlink_cone_stays_narrow(self, tmp_path: Path):
        bare, sha = _build_repo_with_out_of_cone_symlink_target(tmp_path)
        cache_root = tmp_path / "cache"
        cache = GitCache(cache_root)

        url = bare.as_uri()
        result = cache.get_checkout(url, "main", locked_sha=sha, sparse_paths=["alpha/skill"])

        assert (result / "alpha" / "skill" / "ref.md").is_file()
        # No dangling symlink was ever reported (the stand-in is a plain
        # file), so the cone must stay narrow -- no repair should fire.
        assert not (result / "shared").exists()


def test_the_tag_only_commit_probe_never_lazy_fetches(tmp_path: Path) -> None:
    """The ``cat-file -t`` probe of a staged partial clone runs offline: a missing
    commit is fetched only through the contact the caller passes, never lazily from
    the clone's canonical origin (e.g. HTTPS under --ssh, #7483 review)."""
    import subprocess as sp

    cache = GitCache(tmp_path / "cache")
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(args, **kwargs):
        calls.append((list(args), dict(kwargs.get("env") or {})))
        return sp.CompletedProcess(args, 0, stdout="commit\n", stderr="")

    staged = tmp_path / "staged"
    sp.run(["git", "init", "-q", "--bare", str(staged)], check=True)  # no ref names the sha
    cache._contacts["https://github.com/o/r"] = "git@github.com:o/r.git"
    with patch("apm_cli.cache.git_cache.run_git_text", side_effect=fake_run):
        cache._fetch_tag_only_commit(staged, "https://github.com/o/r", "a" * 40, partial=True)

    probes = [env for args, env in calls if "cat-file" in args]
    assert probes, calls
    fence = [(env.get("GIT_NO_LAZY_FETCH"), env.get("GIT_ALLOW_PROTOCOL")) for env in probes]
    assert fence == [("1", "none")] * len(probes), fence
    assert not [args for args, _env in calls if "fetch" in args], calls


def _contact_world(tmp_path: Path) -> tuple[Path, Path, str]:
    """A work repo and a bare clone that serves partial fetches of any commit."""
    bare, sha = _build_local_bare_repo(tmp_path)
    for key in ("uploadpack.allowFilter", "uploadpack.allowAnySHA1InWant"):
        subprocess.run(["git", "--git-dir", str(bare), "config", key, "true"], check=True)
    return tmp_path / "work", bare, sha


def _push_second_commit(work: Path, bare: Path) -> str:
    (work / "alpha" / "file.txt").write_text("alpha two\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "commit", "-qam", "two"], check=True)
    subprocess.run(["git", "-C", str(work), "push", "-q", str(bare), "main"], check=True)
    return subprocess.run(
        ["git", "-C", str(work), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


_CANONICAL = "https://git.example.invalid/acme/tools.git"


def test_a_sparse_checkout_reached_over_a_contact_keeps_its_canonical_origin(tmp_path: Path):
    """A sparse checkout this run reaches over another contact (SSH under --ssh)
    records the canonical URL as its origin, so the next lookup trusts and reuses it
    instead of rebuilding it (#7483 review)."""
    _work, bare, sha = _contact_world(tmp_path)
    cache = GitCache(tmp_path / "cache")
    kwargs = {"locked_sha": sha, "sparse_paths": ["alpha"], "contact_url": bare.as_uri()}

    checkout = cache.get_checkout(_CANONICAL, sha, **kwargs)

    origin = subprocess.run(
        ["git", "-C", str(checkout), "config", "remote.origin.url"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert origin == _CANONICAL
    assert (checkout / "alpha" / "file.txt").is_file()
    landed = checkout.stat().st_ino
    assert cache.get_checkout(_CANONICAL, sha, **kwargs) == checkout
    assert checkout.stat().st_ino == landed  # reused, not rebuilt


def test_a_warm_partial_bare_fetching_over_a_contact_stays_trusted(tmp_path: Path):
    """A warm partial bare that fetches a new commit over this run's contact records
    no contact-named promisor remote, so it stays a trusted cache entry (#7483 review)."""
    from apm_cli.cache.git_cache import _PARTIAL_BARE_SUFFIX
    from apm_cli.cache.url_normalize import cache_shard_key

    work, bare, first = _contact_world(tmp_path)
    cache = GitCache(tmp_path / "cache")
    contact = bare.as_uri()
    cache.get_checkout(
        _CANONICAL, first, locked_sha=first, sparse_paths=["alpha"], contact_url=contact
    )
    second = _push_second_commit(work, bare)

    checkout = cache.get_checkout(
        _CANONICAL, second, locked_sha=second, sparse_paths=["alpha"], contact_url=contact
    )

    assert (checkout / "alpha" / "file.txt").read_text(encoding="utf-8") == "alpha two\n"
    bare_dir = cache._db_root / (cache_shard_key(_CANONICAL) + _PARTIAL_BARE_SUFFIX)
    # A later run, which has no contact, still trusts the bare.
    assert GitCache(tmp_path / "cache")._bare_trusted(bare_dir, url=_CANONICAL)


def test_a_later_run_over_a_warm_contact_checkout_never_reaches_its_canonical_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A later run finds a file missing from a sparse checkout landed over a contact.
    It rebuilds the file over its own contact: no git call, lazy fetch included, reaches
    the checkout's canonical origin (#7546 review, the #7754 no-HTTPS promise). The
    canonical origin is a reachable copy, so a contact that leaked to it still lands
    the checkout and this assertion, not a failed fetch, is what reports it."""
    _work, contact, sha = _contact_world(tmp_path)
    canonical = tmp_path / "canonical.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(contact), str(canonical)], check=True)
    for key in ("uploadpack.allowFilter", "uploadpack.allowAnySHA1InWant"):
        subprocess.run(["git", "--git-dir", str(canonical), "config", key, "true"], check=True)
    kwargs = {"locked_sha": sha, "sparse_paths": ["alpha"], "contact_url": contact.as_uri()}
    checkout = GitCache(tmp_path / "cache").get_checkout(canonical.as_uri(), sha, **kwargs)
    (checkout / "alpha" / "file.txt").unlink()
    trace = tmp_path / "trace.log"
    monkeypatch.setenv("GIT_TRACE", str(trace))

    again = GitCache(tmp_path / "cache").get_checkout(canonical.as_uri(), sha, **kwargs)

    assert (again / "alpha" / "file.txt").read_text(encoding="utf-8") == "alpha\n"
    calls = trace.read_text(encoding="utf-8", errors="replace")
    assert "upload-pack" in calls, calls  # the trace saw the rebuild's network calls
    # The canonical URL may be written as config; no transfer ever reaches it.
    contacts = ("upload-pack", "fetch", "ls-remote", "clone", "remote-https")
    reached = [
        line
        for line in calls.splitlines()
        if canonical.name in line and any(word in line for word in contacts)
    ]
    assert reached == [], reached


def test_a_rejected_sha_fetch_over_a_contact_keeps_the_partial_bare_trusted(tmp_path: Path):
    """A server that refuses to fetch a commit by SHA gets the ref fallback, also over
    this run's contact: that filtered fetch records no contact-named promisor remote
    either, so a later run still trusts the bare (#7546 review)."""
    from apm_cli.cache import git_cache as module
    from apm_cli.cache.git_cache import _PARTIAL_BARE_SUFFIX
    from apm_cli.cache.url_normalize import cache_shard_key

    work, bare, first = _contact_world(tmp_path)
    cache = GitCache(tmp_path / "cache")
    contact = bare.as_uri()
    cache.get_checkout(
        _CANONICAL, first, locked_sha=first, sparse_paths=["alpha"], contact_url=contact
    )
    second = _push_second_commit(work, bare)
    real = module.run_git_text

    def refuse_sha_fetch(args, **kwargs):
        if "fetch" in args and args[-1] == second:
            raise subprocess.CalledProcessError(128, args, stderr="not our ref")
        return real(args, **kwargs)

    with patch.object(module, "run_git_text", side_effect=refuse_sha_fetch):
        checkout = cache.get_checkout(
            _CANONICAL, second, locked_sha=second, sparse_paths=["alpha"], contact_url=contact
        )

    assert (checkout / "alpha" / "file.txt").read_text(encoding="utf-8") == "alpha two\n"
    bare_dir = cache._db_root / (cache_shard_key(_CANONICAL) + _PARTIAL_BARE_SUFFIX)
    remotes = subprocess.run(
        ["git", "--git-dir", str(bare_dir), "config", "--get-regexp", r"^remote\."],
        capture_output=True,
        text=True,
    ).stdout
    assert contact not in remotes, remotes
    assert GitCache(tmp_path / "cache")._bare_trusted(bare_dir, url=_CANONICAL)
