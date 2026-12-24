"""The persistent cache contacts a key URL through another URL this run (#7754).

Under ``--ssh`` a GitLab, generic Git or Azure DevOps Server shorthand keys the
cache by its canonical HTTPS URL and contacts its SSH URL: every network step
uses the contact, the bare keeps the key as its origin, and the contact is not
recorded as a move.
"""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.cache.git_cache import GitCache

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-git-cache-key-normalization", "P-LAW-outcome.transport_parity"),
]

_KEY = "https://gitlab.com/acme/tools"
_CONTACT = "git@gitlab.com:acme/tools.git"
_SHA = "a" * 40


def _record_git(cache: GitCache, action) -> list[list[str]]:
    """Run *action* with every git subprocess recorded and answered with success."""
    captured: list[list[str]] = []

    def _fake_run(*args, **kwargs):
        captured.append([str(part) for part in (args[0] if args else kwargs["args"])])
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch("subprocess.run", side_effect=_fake_run), suppress(RuntimeError):
        action()
    return captured


def test_the_bare_is_cloned_through_the_contact_and_keeps_the_key_as_origin(
    tmp_path: Path,
) -> None:
    cache = GitCache(tmp_path)
    cache._contacts[_KEY] = _CONTACT

    commands = _record_git(cache, lambda: cache._ensure_bare_repo(_KEY, "shard1", _SHA))

    clones = [c for c in commands if "clone" in c and "--bare" in c]
    assert clones, commands
    assert all(_CONTACT in c and _KEY not in c for c in clones), clones
    origin = [c for c in commands if c[-3:-1] == ["config", "remote.origin.url"]]
    assert origin and origin[-1][-1] == _KEY, commands
    assert _KEY not in cache._moved, "a contact is not a move"


def test_a_fetch_goes_through_the_contact(tmp_path: Path) -> None:
    cache = GitCache(tmp_path)
    cache._contacts[_KEY] = _CONTACT
    bare = tmp_path / "bare"
    bare.mkdir()

    commands = _record_git(cache, lambda: cache._fetch_sha_into(bare, _KEY, _SHA))

    fetches = [c for c in commands if "fetch" in c]
    assert fetches and all(_CONTACT in c and _KEY not in c for c in fetches), commands
    assert _KEY not in cache._moved


def test_ref_resolution_goes_through_the_contact(tmp_path: Path) -> None:
    cache = GitCache(tmp_path)
    cache._contacts[_KEY] = _CONTACT
    with patch.object(cache, "_ls_remote_resolve", return_value=_SHA) as resolve:
        assert cache._resolve_sha(_KEY, "main") == _SHA
    assert resolve.call_args.args[0] == _CONTACT


def test_without_a_contact_every_step_uses_the_key(tmp_path: Path) -> None:
    cache = GitCache(tmp_path)

    commands = _record_git(cache, lambda: cache._ensure_bare_repo(_KEY, "shard1", _SHA))

    clones = [c for c in commands if "clone" in c and "--bare" in c]
    assert clones and all(_KEY in c for c in clones), clones
    assert cache._contact(_KEY) == _KEY


def test_get_checkout_registers_the_contact_only_when_it_differs(tmp_path: Path) -> None:
    cache = GitCache(tmp_path)
    with patch.object(cache, "_get_checkout", side_effect=RuntimeError("stop")):
        with suppress(RuntimeError):
            cache.get_checkout(_KEY, "main", contact_url=_KEY)
        assert cache._contacts == {}
        with suppress(RuntimeError):
            cache.get_checkout(_KEY, "main", contact_url=_CONTACT)
    assert cache._contacts == {_KEY: _CONTACT}
    assert cache._contact(_KEY) == _CONTACT


def test_a_later_request_without_a_contact_reaches_the_key(tmp_path: Path) -> None:
    cache = GitCache(tmp_path)
    with patch.object(cache, "_get_checkout", side_effect=RuntimeError("stop")):
        with suppress(RuntimeError):
            cache.get_checkout(_KEY, "main", contact_url=_CONTACT)
        with suppress(RuntimeError):
            cache.get_checkout(_KEY, "main")
    assert cache._contacts == {}
    assert cache._contact(_KEY) == _KEY


def test_a_pinned_commit_is_verified_through_the_contact(tmp_path: Path) -> None:
    cache = GitCache(tmp_path)
    cache._contacts[_KEY] = _CONTACT
    with (
        patch(
            "apm_cli.cache.commit_reachability.require_reachable_commit",
            side_effect=RuntimeError("stop"),
        ) as verify,
        pytest.raises(RuntimeError, match="stop"),
    ):
        cache._get_checkout(_KEY, None, locked_sha=_SHA, env=None, sparse_paths=None)
    assert verify.call_args.args[1] == _CONTACT
    assert verify.call_args.kwargs["origin"] == _KEY


def test_a_sparse_checkout_whose_promisor_is_the_contact_is_trusted(tmp_path: Path) -> None:
    from apm_cli.cache.git_cache import cache_shard_key

    cache = GitCache(tmp_path)
    checkout = tmp_path / "checkouts_v1" / cache_shard_key(_KEY) / _SHA / "sparse"
    with patch("apm_cli.cache.git_cache.cached_repo_is_trusted") as trusted:
        cache._checkout_trusted(checkout)
        origin_ok = trusted.call_args.kwargs["origin_ok"]
        assert not origin_ok(_CONTACT), "only a contact registered this run is trusted"
        cache._contacts[_KEY] = _CONTACT
        assert origin_ok(_CONTACT)
        assert not origin_ok("git@gitlab.com:other/tools.git")


def test_a_parallel_request_without_a_contact_leaves_the_other_threads_contact(
    tmp_path: Path,
) -> None:
    import threading

    cache = GitCache(tmp_path)
    registered, other_done = threading.Event(), threading.Event()
    seen: list[str] = []

    def _with_contact(url, *args, **kwargs):
        registered.set()
        other_done.wait(5)
        seen.append(cache._contact(url))
        raise RuntimeError("stop")

    def _ssh_request() -> None:
        with suppress(RuntimeError):
            cache.get_checkout(_KEY, "main", contact_url=_CONTACT)

    with patch.object(cache, "_get_checkout", side_effect=_with_contact):
        worker = threading.Thread(target=_ssh_request)
        worker.start()
        assert registered.wait(5)
        with patch.object(cache, "_get_checkout", side_effect=RuntimeError("stop")):
            with suppress(RuntimeError):
                cache.get_checkout(_KEY, "main")
        other_done.set()
        worker.join(5)
    assert seen == [_CONTACT]


def test_the_tag_only_commit_probe_never_lazy_fetches(tmp_path: Path) -> None:
    import subprocess

    cache = GitCache(tmp_path)
    cache._contacts[_KEY] = _CONTACT
    staged = tmp_path / "staged"
    subprocess.run(["git", "init", "-q", "--bare", str(staged)], check=True)
    envs: list[dict[str, str]] = []

    def _fake_run(*args, **kwargs):
        envs.append(kwargs.get("env") or {})
        return MagicMock(returncode=0, stdout="commit\n", stderr="")

    with patch("subprocess.run", side_effect=_fake_run):
        cache._fetch_tag_only_commit(staged, _KEY, _SHA)
    assert envs, "the probe ran no git"
    assert envs[-1]["GIT_NO_LAZY_FETCH"] == "1"
    assert envs[-1]["GIT_ALLOW_PROTOCOL"] == "none"
