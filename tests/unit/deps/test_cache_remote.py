"""Every persistent Git cache call keys and contacts one remote per dependency (#7269)."""

from __future__ import annotations

import pytest

from apm_cli.deps.cache_remote import cache_remote
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-host-reference-coordinates")]


@pytest.mark.parametrize(
    ("declared", "remote"),
    [
        ("o/r", "https://github.com/o/r"),
        ("git@github.com:o/r.git", "https://github.com/o/r"),
        ("ssh://git@github.com/o/r.git", "https://github.com/o/r"),
        ("https://git.example.com:8443/team/repo.git", "https://git.example.com:8443/team/repo"),
        # A declared port keeps its transport: the cache never fills or looks up
        # through the HTTPS URL on that port.
        ("ssh://git@github.com:2222/o/r.git", "ssh://git@github.com:2222/o/r.git"),
        (
            "ssh://git@git.example.com:2222/team/repo.git",
            "ssh://git@git.example.com:2222/team/repo.git",
        ),
    ],
)
def test_one_remote_per_dependency(declared: str, remote: str) -> None:
    assert cache_remote(DependencyReference.parse(declared)) == remote


def test_a_lock_row_with_an_unrecovered_transport_stays_on_its_https_url() -> None:
    """A locked https://host:8443 row whose declaration was not recovered keeps no scheme:
    it may be a real HTTPS origin, so the cache never treats it as an SSH remote."""
    from dataclasses import replace

    row = replace(
        DependencyReference.parse("https://git.example.com:8443/team/repo.git"),
        explicit_scheme=None,
        transport_unknown=True,
    )

    assert cache_remote(row) == "https://git.example.com:8443/team/repo"


@pytest.fixture
def _fresh_ssh_origins():
    from apm_cli.core import ssh_origins

    saved = set(ssh_origins._ORIGINS)
    ssh_origins._ORIGINS.clear()
    yield ssh_origins._ORIGINS
    ssh_origins._ORIGINS.clear()
    ssh_origins._ORIGINS.update(saved)


def test_a_lock_row_on_a_port_an_ssh_source_declared_keys_its_ssh_remote(
    _fresh_ssh_origins,
) -> None:
    """The replay reads a scheme-less lock row: on a port an ssh:// source of the run
    declared, it keys the SSH remote the install filled, so the replay finds the cache."""
    from dataclasses import replace

    declared = DependencyReference.parse("ssh://git@git.noted.example:2222/team/repo.git")
    row = replace(declared, explicit_scheme=None, ssh_user=None, transport_unknown=True)

    assert (
        cache_remote(row)
        == cache_remote(declared)
        == "ssh://git@git.noted.example:2222/team/repo.git"
    )
    _fresh_ssh_origins.clear()
    assert cache_remote(row) == "https://git.noted.example:2222/team/repo"


def test_many_lookups_share_one_auth_resolver() -> None:
    """One resolver for every lookup, built only once a dependency needs it."""
    from apm_cli.deps.cache_remote import CacheRemotes

    remotes = CacheRemotes()
    assert remotes(DependencyReference.parse("o/r")) == "https://github.com/o/r"
    assert remotes._auth_resolver is None
    first = DependencyReference.parse("ssh://git@git.example.com:2222/team/r0.git")
    assert remotes(first) == "ssh://git@git.example.com:2222/team/r0.git"
    shared = remotes._auth_resolver
    for i in range(1, 3):
        ref = DependencyReference.parse(f"ssh://git@git.example.com:2222/team/r{i}.git")
        assert remotes(ref) == f"ssh://git@git.example.com:2222/team/r{i}.git"
    assert shared is not None and remotes._auth_resolver is shared


@pytest.mark.parametrize(
    ("declared", "remote"),
    [
        ("o/r", "https://github.com/o/r"),
        ("git@github.com:o/r.git", "https://github.com/o/r"),
        ("ghes.example.com/o/r", "https://ghes.example.com/o/r"),
        ("https://git.example.com:8443/team/repo.git", "https://git.example.com:8443/team/repo"),
        ("ssh://git@github.com:2222/o/r.git", "ssh://git@github.com:2222/o/r.git"),
    ],
)
def test_ssh_flag_keeps_mains_cache_remote_unless_it_moves_a_shorthand_port(
    declared: str, remote: str
) -> None:
    """Under --ssh only a shorthand that names a port changes its cache remote (#7304);
    every other dependency keys and contacts the remote main c398a101 does. An Azure
    DevOps Services shorthand keys its SSH remote instead (#7307,
    tests/unit/deps/test_ado_ssh_transport.py)."""
    from apm_cli.deps.transport_selection import ProtocolPreference

    dep = DependencyReference.parse(declared)
    assert cache_remote(dep, None, ProtocolPreference.SSH) == remote
    assert cache_remote(dep, None, ProtocolPreference.SSH) == cache_remote(dep)


def test_the_bare_cache_reader_keys_the_remote_the_ssh_writer_filled() -> None:
    """Under --ssh the L2 bare-cache tier reads the remote the downloader wrote (#7304),
    so a repeat install hits the cache instead of keying a different remote."""
    from apm_cli.deps.cache_remote import CacheRemotes
    from apm_cli.deps.tiered_ref_resolver import L2BareRevParse
    from apm_cli.deps.transport_selection import ProtocolPreference

    dep = DependencyReference.parse("git.example.com:8443/team/repo")
    written = cache_remote(dep, None, ProtocolPreference.SSH)

    assert written != cache_remote(dep)
    assert ":8443" not in written
    assert CacheRemotes(cli_pref=ProtocolPreference.SSH)(dep) == written
    assert L2BareRevParse(None, cli_pref=ProtocolPreference.SSH)._cache_remote(dep) == written


@pytest.fixture
def _fresh_ssh_sources():
    from apm_cli.core import ssh_origins

    saved = dict(ssh_origins._SSH_SOURCES)
    ssh_origins.forget_ssh_sources()
    yield
    ssh_origins.forget_ssh_sources()
    ssh_origins._SSH_SOURCES.update(saved)


@pytest.mark.parametrize(
    ("source", "row", "remote", "contact"),
    [
        (
            "ssh://alice@github.com/o/r.git",
            "o/r",
            "https://github.com/o/r",
            "alice@github.com:o/r.git",
        ),
        (
            "ssh://alice@gitlab.example.com/o/r.git",
            "gitlab.example.com/o/r",
            "alice@gitlab.example.com:o/r.git",
            "alice@gitlab.example.com:o/r.git",
        ),
        ("ssh://git@github.com/o/r.git", "o/r", "https://github.com/o/r", "git@github.com:o/r.git"),
        (None, "o/r", "https://github.com/o/r", "https://github.com/o/r"),
    ],
    ids=["github-alice", "gitlab-alice", "github-git-control", "shorthand-control"],
)
def test_a_shorthand_row_an_ssh_source_named_keys_its_remote_and_contacts_its_user(
    _fresh_ssh_sources, monkeypatch, source: str | None, row: str, remote: str, contact: str
) -> None:
    """The lock row an ``ssh://user@host`` command-line source rereads as shorthand keeps
    github.com's HTTPS cache key, and the cache contacts that source's user, never
    ``git@`` (PR #7725 review, #7482)."""
    from apm_cli.core.ssh_origins import note_ssh_source
    from apm_cli.deps.cache_remote import ssh_source_contact
    from apm_cli.deps.github_downloader import GitHubPackageDownloader

    for name in ("GITHUB_TOKEN", "GITHUB_APM_PAT", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    if source is not None:
        note_ssh_source(DependencyReference.parse(source))
    dep = DependencyReference.parse(row)

    key = cache_remote(dep)
    reached = ssh_source_contact(GitHubPackageDownloader(), dep, key) or key

    assert key == remote
    assert reached == contact


@pytest.mark.parametrize(
    ("declared", "ssh_flag", "contact"),
    [
        ("ssh://git@github.com/o/r.git", True, "git@github.com:o/r.git"),
        ("ssh://alice@github.com/o/r.git", True, "alice@github.com:o/r.git"),
        ("ssh://git@github.com/o/r.git", False, "git@github.com:o/r.git"),
        ("https://github.com/o/r.git", True, "https://github.com/o/r"),
    ],
    ids=["ssh-git", "ssh-alice", "ssh-without-flag", "https-control"],
)
def test_a_user_written_ssh_reference_contacts_its_ssh_remote(
    monkeypatch, declared: str, ssh_flag: bool, contact: str
) -> None:
    """A dependency the user wrote as ``ssh://`` keeps github.com's HTTPS cache key
    and the cache contacts its SSH URL, with or without ``--ssh``, so a cold install
    makes no HTTPS cache clone first; an explicit ``https://`` reference keeps
    contacting HTTPS (#7483 review)."""
    from apm_cli.deps.cache_remote import ssh_source_contact
    from apm_cli.deps.github_downloader import GitHubPackageDownloader
    from apm_cli.deps.transport_selection import ProtocolPreference

    for name in ("GITHUB_TOKEN", "GITHUB_APM_PAT", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    dep = DependencyReference.parse(declared)
    pref = ProtocolPreference.SSH if ssh_flag else ProtocolPreference.NONE
    downloader = GitHubPackageDownloader(protocol_pref=pref)

    key = cache_remote(dep, cli_pref=pref) if ssh_flag else cache_remote(dep)

    assert key == "https://github.com/o/r"
    assert (ssh_source_contact(downloader, dep, key) or key) == contact


@pytest.mark.parametrize(
    ("source", "row", "noted"),
    [
        ("ssh://deploy@git.corp.example/Team/Tool.git", "git.corp.example/Team/tool", None),
        ("ssh://deploy@git.corp.example/Team/Tool.git", "git.corp.example/Team/Tool", "deploy"),
        ("ssh://alice@github.com/Acme/Tools.git", "acme/tools", "alice"),
    ],
    ids=["case-sensitive-other-repo", "case-sensitive-same-repo", "github-case-insensitive"],
)
def test_an_ssh_source_marks_only_the_repository_it_names(
    _fresh_ssh_sources, source: str, row: str, noted: str | None
) -> None:
    """On a host whose paths are case-sensitive, ``Team/Tool`` and ``Team/tool`` are two
    repositories: only the one the SSH source named inherits SSH. github.com paths
    are case-insensitive, so any casing does (#7482 review)."""
    from apm_cli.core.ssh_origins import note_ssh_source, noted_ssh_user

    note_ssh_source(DependencyReference.parse(source))
    dep = DependencyReference.parse(row)

    assert noted_ssh_user(dep.host, dep.port, dep.repo_url) == noted


@pytest.mark.parametrize("prefer_ssh", [False, True], ids=["default", "ssh-flag"])
@pytest.mark.parametrize(
    ("source", "contact"),
    [
        (
            "ssh://deploy@git.example.com:2222/team/repo.git",
            "ssh://deploy@git.example.com:2222/team/repo.git",
        ),
        ("ssh://deploy@git.example.com/team/repo.git", "deploy@git.example.com:team/repo.git"),
    ],
    ids=["declared-port", "default-port"],
)
def test_a_reread_ssh_source_keeps_its_user_and_port_at_the_url_boundary(
    _fresh_ssh_sources, monkeypatch, source: str, contact: str, prefer_ssh: bool
) -> None:
    """The shorthand row an ``ssh://user@host[:port]`` command-line source is written
    as builds its SSH URL with that source's user and port, with or without --ssh
    (#7482 review: the shared URL-building boundary restores the noted reference)."""
    from apm_cli.core.ssh_origins import note_ssh_source
    from apm_cli.deps.github_downloader import GitHubPackageDownloader
    from apm_cli.deps.transport_selection import ProtocolPreference

    for name in ("GITHUB_TOKEN", "GITHUB_APM_PAT", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    declared = DependencyReference.parse(source)
    note_ssh_source(declared)
    row = DependencyReference.parse(declared.to_canonical())
    downloader = GitHubPackageDownloader(
        protocol_pref=ProtocolPreference.SSH if prefer_ssh else None
    )

    assert downloader._build_repo_url(row.repo_url, use_ssh=True, dep_ref=row) == contact


def test_a_marketplace_derived_ssh_reference_keeps_mains_cache_contact(monkeypatch) -> None:
    """Control (#7483 review, QL ruling): a reference a marketplace resolved to an
    ``ssh://`` source keeps main's cache contact; only a user-written one switches."""
    from dataclasses import replace

    from apm_cli.deps.cache_remote import ssh_source_contact
    from apm_cli.deps.github_downloader import GitHubPackageDownloader

    for name in ("GITHUB_TOKEN", "GITHUB_APM_PAT", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    dep = replace(
        DependencyReference.parse("ssh://git@github.com/o/r.git"), marketplace_name="corp-market"
    )

    key = cache_remote(dep)

    assert key == "https://github.com/o/r"
    assert ssh_source_contact(GitHubPackageDownloader(), dep, key) is None


@pytest.mark.parametrize(
    ("declared", "contact"),
    [
        ("gitlab.com/acme/tools", "git@gitlab.com:acme/tools.git"),
        ("gitea.example.org/acme/tools", "git@gitea.example.org:acme/tools.git"),
        ("ado.corp.example.com/org/proj/_git/tools", "git@ado.corp.example.com:org/proj/tools.git"),
    ],
    ids=["gitlab", "generic", "ado-server"],
)
def test_ssh_contacts_the_ssh_url_and_keeps_the_key(declared: str, contact: str) -> None:
    """#7754: under --ssh these shorthands key their canonical HTTPS URL and contact SSH."""
    from apm_cli.deps.cache_remote import cache_contact
    from apm_cli.deps.transport_selection import ProtocolPreference

    dep = DependencyReference.parse(declared)
    assert cache_contact(dep, cli_pref=ProtocolPreference.SSH) == contact
    assert cache_remote(dep, cli_pref=ProtocolPreference.SSH) == dep.to_github_url()
    # Without --ssh the contact is the key, as on main.
    assert cache_contact(dep) == cache_remote(dep) == dep.to_github_url()


@pytest.mark.parametrize(
    "declared",
    [
        "github.com/acme/tools",  # GitHub shorthands keep their transport (out of scope)
        "dev.azure.com/o/p/_git/r",  # Azure DevOps Services already keys SSH (#7307)
        "git.example.com:8443/team/repo",  # --ssh moves this port: the key is SSH already
        "ssh://git@gitlab.com/acme/tools.git",  # an explicit scheme wins
        "https://gitlab.com/acme/tools.git",
    ],
)
def test_every_other_dependency_contacts_its_key(declared: str) -> None:
    from apm_cli.deps.cache_remote import cache_contact
    from apm_cli.deps.transport_selection import ProtocolPreference

    dep = DependencyReference.parse(declared)
    pref = ProtocolPreference.SSH
    assert cache_contact(dep, cli_pref=pref) == cache_remote(dep, cli_pref=pref)


def test_an_ssh_source_never_outlives_its_invocation(_fresh_ssh_sources) -> None:
    """#7546 review: the SSH source one command named is forgotten when that command
    ends, so a later invocation in the same process (embedded use, several commands)
    reads the shorthand under its own preference, never the earlier SSH user."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.core.ssh_origins import note_ssh_source, noted_ssh_user
    from apm_cli.deps.transport_selection import ProtocolPreference, initial_transport_scheme

    shorthand = DependencyReference.parse("o/r")
    with invocation_scope():
        note_ssh_source(DependencyReference.parse("ssh://alice@github.com/o/r.git"))
        assert initial_transport_scheme(shorthand) == "ssh"

    with invocation_scope():
        assert noted_ssh_user("github.com", None, "o/r") is None
        assert initial_transport_scheme(shorthand, ProtocolPreference.HTTPS) == "https"


def test_overlapping_invocations_never_read_each_other_s_ssh_source(_fresh_ssh_sources) -> None:
    """#7546 review: while invocation scopes overlap (threads, nested runners) no run
    reads an SSH source another noted, as no run reads another's memo (#6940 review),
    so each reads the shorthand under its own preference."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.core.ssh_origins import note_ssh_source, noted_ssh_user
    from apm_cli.deps.transport_selection import ProtocolPreference, initial_transport_scheme

    shorthand = DependencyReference.parse("o/r")
    with invocation_scope():
        note_ssh_source(DependencyReference.parse("ssh://alice@github.com/o/r.git"))
        assert noted_ssh_user("github.com", None, "o/r") == "alice"
        with invocation_scope():  # a second invocation overlaps the first
            assert noted_ssh_user("github.com", None, "o/r") is None
            assert initial_transport_scheme(shorthand, ProtocolPreference.HTTPS) == "https"


def test_a_read_racing_a_new_overlapping_invocation_returns_no_ssh_user(
    _fresh_ssh_sources,
) -> None:
    """#7546 review: a reader past the overlap check, waiting for the notes' lock while a
    second invocation starts and notes another user, reads nothing once it gets the
    lock: the overlap is checked again after the copy."""
    import inspect
    import sys
    import threading
    import time

    from apm_cli.core import ssh_origins
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.core.ssh_origins import note_ssh_source, noted_ssh_user

    lines, first = inspect.getsourcelines(noted_ssh_user)
    lock_line = first + next(i for i, line in enumerate(lines) if "with _LOCK" in line)
    read: list[str | None] = []
    with invocation_scope():
        note_ssh_source(DependencyReference.parse("ssh://alice@github.com/o/r.git"))
        with ssh_origins._LOCK:
            reader = threading.Thread(
                target=lambda: read.append(noted_ssh_user("github.com", None, "o/r"))
            )
            reader.start()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:  # the reader waits on the lock
                frame = sys._current_frames().get(reader.ident)
                while frame is not None and frame.f_code is not noted_ssh_user.__code__:
                    frame = frame.f_back
                if frame is not None and frame.f_lineno == lock_line:
                    break
                time.sleep(0.001)
            else:
                pytest.fail("the reader never reached the notes' lock")
            with invocation_scope():  # a second invocation overlaps, noting bob
                key = next(iter(ssh_origins._SSH_SOURCES))
                ssh_origins._SSH_SOURCES[key] = "bob"
                ssh_origins._LOCK.release()
                try:
                    reader.join(timeout=10)
                finally:
                    ssh_origins._LOCK.acquire()

    assert read == [None], read
