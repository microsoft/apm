"""T-a (#5828): only the clone's user-helper policy may re-admit native helpers.

Each attempt env here is UNFENCED and carries a user helper, so the policy
gate in ``_fetch_objects`` is the only thing keeping the helper away from
git-lfs: an anonymous-first (throttle) attempt, a token attempt and an Azure
DevOps dependency must all hand git-lfs no helper. The argv is read at the
subprocess boundary; no owner symbol is patched.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from apm_cli.deps.lfs_hydration import LfsPointer, _fetch_objects
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-auth.credentials_isolated")]

_SENTINEL = "!apm-t-a-sentinel-helper"
_UNFENCED = {
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "credential.helper",
    "GIT_CONFIG_VALUE_0": _SENTINEL,
}


class _Resolver:
    def __init__(self, anonymous_first: bool, token: str | None) -> None:
        self._anonymous_first = anonymous_first
        self._token = token
        self.env: dict[str, str] = {}

    def uses_public_github_anonymous_first(self, *_args, **_kwargs) -> bool:
        return self._anonymous_first

    def try_with_fallback(self, _host, attempt, **_kwargs) -> None:
        attempt(self._token, dict(self.env))

    def build_public_github_authenticated_git_env(self, _token, base_env) -> dict[str, str]:
        return dict(base_env)  # stays unfenced: only the policy gate may refuse


def _helpers_handed_to_git_lfs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: str, resolver: _Resolver
) -> list[str]:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("", encoding="utf-8")
    world = {"HOME": str(home), "XDG_CONFIG_HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"}
    world["GIT_CONFIG_GLOBAL"] = str(home / ".gitconfig")
    for key, value in world.items():
        monkeypatch.setenv(key, value)
    unfenced = {**world, **_UNFENCED}
    resolver.env = unfenced
    dep_ref = DependencyReference.parse(spec)
    origin = f"https://{dep_ref.host}/{dep_ref.repo_url}"
    downloader = SimpleNamespace(
        auth_resolver=resolver,
        git_env=dict(unfenced),
        _cache_git_env=lambda _dep: dict(unfenced),
    )
    real_run = subprocess.run
    seen: list[list[str]] = []

    def run(argv, *args, **kwargs):
        if "lfs" in argv and "fetch" in argv:
            seen.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    pointer = LfsPointer("asset.bin", "0" * 64, 1)
    fetched = _fetch_objects(downloader, dep_ref, tmp_path, origin, tmp_path, [pointer], "")
    assert fetched is True
    assert len(seen) == 1
    host = urlsplit(origin).hostname
    values = [arg for arg in seen[0] if arg.startswith("credential.")]
    origin_scoped = f"credential.https://{host}.helper="
    assert [v for v in values if not v.startswith(origin_scoped)] == ["credential.helper="]
    return [v[len(origin_scoped) :] for v in values if v.startswith(origin_scoped)]


def test_t_a_positive_control_the_clone_policy_re_admits_the_user_helper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    helpers = _helpers_handed_to_git_lfs(
        monkeypatch,
        tmp_path,
        "git.example.test/owner/repo",
        _Resolver(anonymous_first=False, token=None),
    )
    assert helpers == [_SENTINEL]


@pytest.mark.parametrize(
    ("spec", "anonymous_first", "token"),
    [
        pytest.param(
            "git.example.test/owner/repo", True, None, id="anonymous-first-throttle-attempt"
        ),
        pytest.param("git.example.test/owner/repo", True, "ghp_t_a_token", id="token-attempt"),
        pytest.param("dev.azure.com/org/proj/_git/repo", False, None, id="azure-devops"),
    ],
)
def test_t_a_no_helper_outside_the_clone_user_helper_policy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    spec: str,
    anonymous_first: bool,
    token: str | None,
) -> None:
    helpers = _helpers_handed_to_git_lfs(
        monkeypatch, tmp_path, spec, _Resolver(anonymous_first, token)
    )
    assert helpers == []
