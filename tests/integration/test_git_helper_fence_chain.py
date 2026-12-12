"""#5740: a re-prepared Git environment keeps the user's helper and APM's fence.

Real Git, a logging credential helper and a loopback HTTPS Git server that
records every Authorization header; no network. Cells (AUD K1-K6):

- K1: the user idiom ``helper =`` then ``helper = <cmd>`` survives the pinned
  SHA fetch and the fallback clone of ``bare_clone_with_fallback``, which
  re-prepares the environment it already prepared.
- K2: a throttled anonymous commit lookup (#3185 / D1) never runs the helper or
  sends Authorization, whether its ``ls-remote`` fallback fails or succeeds.
- K3: APM's fence survives a later non-empty command-scope helper.
- K4: Azure DevOps without a token stays fenced.
- K5: preparing twice equals preparing once.
- K6: a managed Authorization header keeps helpers suppressed.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.deps.github_rate_limit import CommitResolutionThrottledError
from apm_cli.models.apm_package import DependencyReference
from apm_cli.utils import git_env
from apm_cli.utils.git_env import (
    get_git_executable,
    git_network_env,
    git_subprocess_env,
    set_git_authorization_header,
)
from tests.integration.test_marketplace_generic_https_credential_lifecycle import (
    _configure_git_https_fixture,
    _git_exec_path,
    _real_git,
    _write_tls_certificate,
)
from tests.utils.local_git_http_server import LocalGitHttpServer, LocalGitHttpServerFactory
from tests.utils.local_git_repository import LocalGitRepository, LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.component,
    pytest.mark.promise("P-OWN-host-credential-resolution"),
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
]

_USER = "x-access-token"
_PASSWORD = "fixture-helper-password"
_FENCE_URL = "https://git.example.test/acme/widgets.git"
_ADO_URL = "https://dev.azure.com/org/project/_git/widgets"
_PAYLOAD = b"---\ndescription: Example\n---\n# Example\n"


@dataclass(frozen=True)
class _World:
    home: Path
    helper: Path
    log: Path
    real_git: Path

    def helper_actions(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="ascii").split()


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _World:
    """A disposable HOME whose global config holds the user's helper idiom."""
    _real_git()
    real_git = Path(get_git_executable()).resolve()
    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "helper.log"
    helper = tmp_path / "helper.py"
    # The log and silent-flag paths are baked in: APM's own fill may scrub env.
    helper.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        f"with open({str(log)!r}, 'a', encoding='ascii') as log:\n"
        "    log.write(sys.argv[-1] + '\\n')\n"
        f"if sys.argv[-1] == 'get' and not os.path.exists({str(tmp_path / 'helper.silent')!r}):\n"
        f"    print('username={_USER}')\n"
        f"    print('password={_PASSWORD}')\n",
        encoding="ascii",
        newline="\n",
    )
    helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
    (home / ".gitconfig").write_text(
        f"[credential]\n\thelper =\n\thelper = !{helper.as_posix()}\n",
        encoding="ascii",
        newline="\n",
    )
    for name in tuple(os.environ):
        if (name.startswith("GIT_") and name != "GIT_EXEC_PATH") or name in {
            "ADO_APM_PAT",
            "GH_TOKEN",
            "GITHUB_APM_PAT",
            "GITHUB_TOKEN",
        }:
            monkeypatch.delenv(name)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    if "GIT_EXEC_PATH" not in os.environ:
        monkeypatch.setenv("GIT_EXEC_PATH", _git_exec_path(real_git))
    monkeypatch.setenv("APM_TEST_HELPER_LOG", str(log))
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    return _World(home=home, helper=helper, log=log, real_git=real_git)


@pytest.fixture
def served(world: _World, tmp_path: Path) -> Iterator[tuple[LocalGitHttpServer, ...]]:
    """One private and one public ``acme/*`` repository over loopback HTTPS."""
    root = tmp_path / "repositories"
    env = dict(os.environ)
    # The disposable HOME has no identity; CI git refuses to commit without one.
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "Fixture"
        env[f"GIT_{role}_EMAIL"] = "fixture@example.test"
    repositories = LocalGitRepositoryFactory(root / "acme", env=env)
    private = repositories.create("widgets")
    public = repositories.create("gadgets")
    for repository in (private, public):
        (repository.worktree / "SKILL.md").write_bytes(_PAYLOAD)
        repositories.commit(repository, message="seed")
    certificate, key = _write_tls_certificate(tmp_path)
    with LocalGitHttpServerFactory(root, real_git=world.real_git, env=env).start(
        (private, public),
        password=_PASSWORD,
        private_repositories=(private,),
        certfile=certificate,
        keyfile=key,
    ) as server:
        _configure_git_https_fixture(
            world.real_git,
            remote_base_url=server.proxy_url,
            config_paths=(world.home / ".gitconfig",),
        )
        yield server, private, public


def _head(repository: LocalGitRepository) -> str:
    return subprocess.run(
        (get_git_executable(), "--git-dir", str(repository.origin), "rev-parse", "HEAD"),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _config(env: dict[str, str]) -> list[tuple[str, str]]:
    return [
        (env[f"GIT_CONFIG_KEY_{index}"], env[f"GIT_CONFIG_VALUE_{index}"])
        for index in range(int(env.get("GIT_CONFIG_COUNT", "0")))
    ]


def _assert_helper(world: _World, env: dict[str, str], url: str, *, runs: bool) -> None:
    """Ask real Git for a credential; the helper's log file records whether it ran."""
    before = len(world.helper_actions())
    parts = urlsplit(url)
    # The helper logs through this variable; without it "not run" is vacuous.
    probe_env = {**env, "APM_TEST_HELPER_LOG": str(world.log), "PATH": os.environ["PATH"]}
    fill = subprocess.run(
        (get_git_executable(), "credential", "fill"),
        input=f"protocol={parts.scheme}\nhost={parts.netloc}\npath={parts.path.lstrip('/')}\n\n",
        env=probe_env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    ran = world.log.exists() and len(world.log.read_text(encoding="ascii").split()) > before
    assert ran is runs, (fill.returncode, fill.stderr)
    assert (f"password={_PASSWORD}" in fill.stdout) is runs


# -- K1 ------------------------------------------------------------------------


def test_k1_pinned_sha_fetch_and_fallback_clone_keep_the_user_helper(
    world: _World, served: tuple, tmp_path: Path
) -> None:
    server, private, _public = served
    sha = _head(private)
    dep = DependencyReference.parse(f"{server.remote_url(private)}#{sha}")
    bare = tmp_path / "bare.git"

    GitHubPackageDownloader(auth_resolver=AuthResolver())._bare_clone_with_fallback(
        dep.repo_url, bare, dep_ref=dep, ref=sha, is_commit_sha=True
    )

    head = subprocess.run(
        (get_git_executable(), "--git-dir", str(bare), "rev-parse", "HEAD"),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert head == sha
    # Dumb HTTP refuses the shallow SHA fetch after authenticating, so both
    # the tier-1 fetch and the tier-2 clone ask the helper (#5740: neither did).
    assert world.helper_actions().count("get") >= 2, world.helper_actions()
    authorized = [o for o in server.observations if o.authorization_present]
    assert authorized and all(o.accepted for o in authorized), server.observations


# -- K2 ------------------------------------------------------------------------


def _throttled_http(url: str, **kwargs: object) -> MagicMock:
    headers = kwargs.get("headers") or {}
    assert "Authorization" not in headers, "a throttle alone must never send a credential"
    response = MagicMock()
    if urlsplit(url).hostname == "api.github.com" and "/commits/" in urlsplit(url).path:
        response.status_code = 403
        response.headers = {"X-RateLimit-Remaining": "0"}
        response.content = b'{"message": "API rate limit exceeded"}'
    else:
        response.status_code = 200
        response.headers = {}
        response.content = _PAYLOAD
    response.text = response.content.decode()
    return response


@pytest.mark.parametrize("listing", ("missing-fails", "public-resolves"))
def test_k2_throttle_never_runs_the_user_helper(
    world: _World, served: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listing: str
) -> None:
    server, _private, public = served
    stub_url = {
        "missing-fails": f"{server.proxy_url}/acme/missing.git",
        "public-resolves": server.remote_url(public),
    }[listing]
    real_remote_refs = git_env.git_remote_refs
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_anonymously", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_authenticated", lambda *a, **k: None
    )

    def ls_remote_on_stub(url: str, *patterns: str, env: dict[str, str], **kwargs: object):
        assert urlsplit(url).hostname == "github.com"
        # The anonymous env is prepared again for the stub: the double chain.
        return real_remote_refs(stub_url, *patterns, env=git_network_env(stub_url, env), **kwargs)

    dep = DependencyReference(
        repo_url="acme/widgets",
        virtual_path="prompts/example.prompt.md",
        is_virtual=True,
    )
    resolver = AuthResolver()
    with (
        patch("requests.get", side_effect=_throttled_http),
        patch("requests.Session.get", side_effect=_throttled_http),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote_on_stub),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        if listing == "missing-fails":
            with pytest.raises(CommitResolutionThrottledError) as error:
                downloader.download_virtual_file_package(dep, tmp_path / "pkg")
            message = str(error.value)
            assert "acme/widgets/prompts/example.prompt.md" in message
            assert "APM_GITHUB_AUTH_FIRST" in message
        else:
            package = downloader.download_virtual_file_package(dep, tmp_path / "pkg")
            assert package.resolved_reference.resolved_commit == _head(public)
    if listing != "public-resolves":
        assert not (tmp_path / "pkg").exists()
    # The helper also answers APM's own credential fill: D1 resolves nothing here.
    assert not world.log.exists(), world.log.read_text(encoding="ascii")
    assert server.observations, "the ls-remote fallback must reach the stub"
    assert not any(o.authorization_present for o in server.observations)


def test_k2c_challenge_after_throttle_reaches_only_apms_own_fill(
    world: _World, served: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#3185/D1: a 401 after a throttle unlocks APM's resolver fill, never git's helper."""
    server, private, _public = served
    (tmp_path / "helper.silent").write_text("no password for this host", encoding="ascii")
    stub_url = server.remote_url(private)
    real_remote_refs = git_env.git_remote_refs
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_anonymously", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_authenticated", lambda *a, **k: None
    )

    def ls_remote_on_stub(url: str, *patterns: str, env: dict[str, str], **kwargs: object):
        return real_remote_refs(stub_url, *patterns, env=git_network_env(stub_url, env), **kwargs)

    dep = DependencyReference(
        repo_url="acme/widgets", virtual_path="prompts/example.prompt.md", is_virtual=True
    )
    with (
        patch("requests.get", side_effect=_throttled_http),
        patch("requests.Session.get", side_effect=_throttled_http),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote_on_stub),
        pytest.raises(CommitResolutionThrottledError),
    ):
        GitHubPackageDownloader(auth_resolver=AuthResolver()).download_virtual_file_package(
            dep, tmp_path / "pkg"
        )

    assert not (tmp_path / "pkg").exists()
    # Exactly APM's one policy-authorized fill; git's fenced child never asks.
    assert world.helper_actions() == ["get"], world.helper_actions()
    assert server.observations, "the anonymous ls-remote must reach the stub"
    assert not any(o.authorization_present for o in server.observations)


# -- K3 / K4 / K6 --------------------------------------------------------------


def test_k3_apm_fence_survives_a_later_command_scope_helper(world: _World) -> None:
    fenced = AuthResolver.build_public_github_anonymous_git_env(base_env=dict(os.environ))
    prepared = git_network_env(_FENCE_URL, fenced)
    attacked = dict(prepared)
    index = int(attacked.get("GIT_CONFIG_COUNT", "0"))
    attacked["GIT_CONFIG_COUNT"] = str(index + 1)
    attacked[f"GIT_CONFIG_KEY_{index}"] = "credential.helper"
    attacked[f"GIT_CONFIG_VALUE_{index}"] = f"!{world.helper.as_posix()}"

    again = git_network_env(_FENCE_URL, attacked)

    _assert_helper(world, again, _FENCE_URL, runs=False)
    assert _config(again)[-1:] != [("credential.helper", f"!{world.helper.as_posix()}")]
    assert ("credential.helper", "") in _config(again)


@pytest.mark.parametrize("first_pass", ("positional-reset", "managed-header"))
def test_k3b_a_suppressing_pass_fences_every_later_pass(world: _World, first_pass: str) -> None:
    """Pass 1 suppresses without fence_git_credential_helpers; its fence still holds."""
    if first_pass == "positional-reset":
        env = git_subprocess_env(
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "credential.helper",
                "GIT_CONFIG_VALUE_0": "",
            }
        )
    else:
        env = git_subprocess_env(
            {
                "GIT_CONFIG_COUNT": "2",
                "GIT_CONFIG_KEY_0": "credential.helper",
                "GIT_CONFIG_VALUE_0": "",
                "GIT_CONFIG_KEY_1": "http.extraheader",
                "GIT_CONFIG_VALUE_1": "Authorization: Basic bWFuYWdlZDpzZWNyZXQ=",
                git_env._MANAGED_GIT_AUTH_INTENT_ENV: "1",
            }
        )
    assert git_env._HELPER_FENCE_INTENT_ENV not in env
    prepared = git_network_env(_FENCE_URL, env)
    _assert_helper(world, prepared, _FENCE_URL, runs=False)
    attacked = dict(prepared)
    attacked.pop(git_env._MANAGED_GIT_AUTH_INTENT_ENV, None)
    index = int(attacked.get("GIT_CONFIG_COUNT", "0"))
    attacked["GIT_CONFIG_COUNT"] = str(index + 1)
    attacked[f"GIT_CONFIG_KEY_{index}"] = "credential.helper"
    attacked[f"GIT_CONFIG_VALUE_{index}"] = f"!{world.helper.as_posix()}"

    again = git_network_env(_FENCE_URL, attacked)

    _assert_helper(world, again, _FENCE_URL, runs=False)


def test_q1_a_fresh_attempt_env_drops_an_inherited_fence(world: _World) -> None:
    """#3185: the attempt builder (the credentialed retry's path) starts unfenced.

    An env that inherited APM's fence marker from an earlier fenced pass goes
    through AuthResolver._build_git_env for a generic host; the marker is gone
    and the user's own helper chain answers again.
    """
    inherited = git_subprocess_env()
    inherited[git_env._HELPER_FENCE_INTENT_ENV] = "1"
    _assert_helper(world, git_network_env(_FENCE_URL, inherited), _FENCE_URL, runs=False)

    retry = AuthResolver._build_git_env(None, host_kind="generic", base_env=inherited)

    assert git_env._HELPER_FENCE_INTENT_ENV not in retry
    _assert_helper(world, git_network_env(_FENCE_URL, retry), _FENCE_URL, runs=True)


def test_k4_ado_without_a_token_stays_fenced(world: _World) -> None:
    env = AuthResolver._build_git_env(None, host_kind="ado", base_env=dict(os.environ))

    once = git_network_env(_ADO_URL, env)
    twice = git_network_env(_ADO_URL, once)

    _assert_helper(world, once, _ADO_URL, runs=False)
    _assert_helper(world, twice, _ADO_URL, runs=False)


@pytest.mark.parametrize("marker", ("with-marker", "without-marker"))
def test_k6_managed_header_keeps_helpers_suppressed(world: _World, marker: str) -> None:
    env = git_subprocess_env()
    set_git_authorization_header(env, "Basic", "bWFuYWdlZDpzZWNyZXQ=")
    if marker == "without-marker":
        env.pop(git_env._HELPER_FENCE_INTENT_ENV)

    once = git_network_env(_FENCE_URL, env)
    twice = git_network_env(_FENCE_URL, once)

    for prepared in (once, twice):
        _assert_helper(world, prepared, _FENCE_URL, runs=False)
        assert ("credential.helper", "") in _config(prepared)
        assert any(
            value == "Authorization: Basic bWFuYWdlZDpzZWNyZXQ=" for _k, value in _config(prepared)
        )


# -- K5 ------------------------------------------------------------------------


def _user_idiom() -> dict[str, str]:
    return git_subprocess_env()


def _apm_fence() -> dict[str, str]:
    env = git_subprocess_env()
    git_env.fence_git_credential_helpers(env)
    return env


@pytest.mark.parametrize(
    ("build", "helper_expected"),
    ((_user_idiom, True), (_apm_fence, False)),
    ids=("user-reset-idiom", "apm-fence"),
)
def test_k5_preparing_twice_equals_preparing_once(
    world: _World, build, helper_expected: bool
) -> None:
    once = git_network_env(_FENCE_URL, build())
    twice = git_network_env(_FENCE_URL, once)

    assert _config(twice) == _config(once)
    _assert_helper(world, once, _FENCE_URL, runs=helper_expected)
    _assert_helper(world, twice, _FENCE_URL, runs=helper_expected)


def test_explicit_command_level_reset_still_disables_helpers(world: _World) -> None:
    env = git_subprocess_env(
        {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "credential.helper", "GIT_CONFIG_VALUE_0": ""}
    )

    once = git_network_env(_FENCE_URL, env)
    twice = git_network_env(_FENCE_URL, once)

    for prepared in (once, twice):
        _assert_helper(world, prepared, _FENCE_URL, runs=False)
        # The fence strips every inherited helper, not only Git's reset order.
        helpers = [value for key, value in _config(prepared) if key.lower().endswith(".helper")]
        assert helpers == [""], helpers
