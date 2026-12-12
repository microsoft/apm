"""Forge web URLs install the named folder at the named ref (npx skills parity S1, #5990).

PROMISE: P-LAW-source.ref_cache_coherent -- materialized content, resolved
references and cache identity describe the same source revision (source:
tests/fixtures/lifecycle_bug_ledger/property_catalog/source.ref_cache_coherent.json).
``npx skills add`` accepts the URL a browser shows for a skill folder; ``apm
install <url>`` must install that folder at that ref, never the whole
repository at its default branch, and refuse loudly what it cannot read
(parity oracle SRC-1..7, MIS-1..3).

CELL: OP=install SRC=git(github.com | gitlab.com subgroup | dev.azure.com
shapes, via a CLI web URL) PRIM=skill SCOPE=project LOCK=absent. One local bare
repository is served under each host's URL through git ``insteadOf``; every
HTTP request goes to a dead proxy, so the only egress is git to that bare
repository. It holds ``skills/alpha`` and ``skills/beta`` on ``main``, a branch
``release/2`` whose ``alpha`` differs, and a tag ``release`` on ``main`` (so
``tree/release/2/...`` has two candidate ref splits).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlparse

import pytest
import yaml

from apm_cli.models.dependency.reference_support import WebSourceInManifestError
from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import assert_changes, changed_paths
from tests.utils.artifact_snapshot import ArtifactSnapshotSet

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I2", "P-INV-I7", "P-LAW-source.ref_cache_coherent"),
]

GITHUB = "https://github.com/acme/skills-repo"
GITLAB = "https://gitlab.com/acme/sub/skills-repo"
INSECURE = "http://gitlab.example.test/acme/sub/skills-repo"
SECRETS = ("SECRET-GITHUB-PAT", "SECRET-GITLAB-PAT", "SECRET-ADO-PAT")
ADO = "https://dev.azure.com/acme/proj/_git/skills-repo"
ALPHA = ".agents/skills/alpha/SKILL.md"
BETA = ".agents/skills/beta/SKILL.md"
INSTALL_WRITES = (
    "project:apm.yml",
    "project:apm.lock.yaml",
    "project:.gitignore",
    "project:.apm-local*",
    "project:apm_modules*",
    "project:.github*",
    "project:.agents*",
)


def _git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", "-c", "user.name=APM Test", "-c", "user.email=apm@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _skill(name: str, label: str) -> str:
    return f"---\nname: {name}\ndescription: {name} skill\n---\n\n{name} {label}\n"


@dataclass
class _World:
    root: Path
    project: Path
    env: dict[str, str]
    main_sha: str
    git_log: Path

    def run(self, argv: str):
        return driver.run(self, argv)

    def remote_calls(self) -> list[str]:
        """git argv that reach a remote, since the last read (local reads excluded)."""
        return [
            call
            for call in self.git_calls()
            if "://" in call or call.split(" ", 1)[0] in {"ls-remote", "clone", "fetch"}
        ]

    def git_calls(self) -> list[str]:
        """Every git argv since the last read (the log is then cleared)."""
        text = self.git_log.read_text(encoding="ascii") if self.git_log.exists() else ""
        self.git_log.write_text("", encoding="ascii")
        return text.splitlines()

    def git_env(self) -> str:
        path = Path(f"{self.git_log}.env")
        return path.read_text(encoding="ascii") if path.exists() else ""

    def listings(self) -> int:
        """``git ls-remote`` calls since the last read (the log is then cleared)."""
        lines = (
            self.git_log.read_text(encoding="ascii").splitlines() if self.git_log.exists() else []
        )
        self.git_log.write_text("", encoding="ascii")
        return sum(1 for line in lines if " ls-remote " in f" {line} ")

    def snapshot(self) -> ArtifactSnapshotSet:
        return ArtifactSnapshotSet.capture({"project": self.project})

    def deployed(self, relative: str) -> str | None:
        path = self.project / relative
        return path.read_text(encoding="ascii") if path.is_file() else None


def _world(tmp_path: Path) -> _World:
    work = tmp_path / "skills-src"
    for name in ("alpha", "beta"):
        (work / "skills" / name).mkdir(parents=True)
        (work / "skills" / name / "SKILL.md").write_text(_skill(name, "main"), encoding="ascii")
    _git("init", "-q", "-b", "main", str(work))
    _git("add", "-A", cwd=work)
    _git("commit", "-qm", "main", cwd=work)
    main_sha = _git("rev-parse", "HEAD", cwd=work)
    _git("tag", "release", cwd=work)
    _git("tag", "v1.0", cwd=work)
    _git("checkout", "-q", "-b", "release/2", cwd=work)
    (work / "skills" / "alpha" / "SKILL.md").write_text(
        _skill("alpha", "release"), encoding="ascii"
    )
    _git("commit", "-qam", "release", cwd=work)
    # A branch and a tag share the name "stable": the branch has the release
    # content, the tag the main content.
    _git("branch", "stable", cwd=work)
    _git("checkout", "-q", "main", cwd=work)
    _git("tag", "stable", cwd=work)
    origin = tmp_path / "skills-repo.git"
    _git("clone", "-q", "--bare", str(work), str(origin))

    config = [
        (f"url.{origin.as_uri()}.insteadOf", value)
        for remote in (GITHUB, GITLAB, ADO, INSECURE)
        for value in (f"{remote}.git", remote)
    ]
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("", encoding="ascii")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GIT_", "APM_", "GITHUB_", "GH_", "GITLAB_", "ADO_"))
        and key.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
    }
    env.update(
        {
            "HOME": str(home),
            "APM_HOME": str(home / ".apm"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(home / ".gitconfig"),
            "GIT_TERMINAL_PROMPT": "0",
            "HTTPS_PROXY": "http://127.0.0.1:9",
            "HTTP_PROXY": "http://127.0.0.1:9",
            "GIT_CONFIG_COUNT": str(len(config)),
            # Credentials a listing must never present to the wrong host or over HTTP.
            "GITHUB_APM_PAT": SECRETS[0],
            "GITLAB_APM_PAT": SECRETS[1],
            "ADO_APM_PAT": SECRETS[2],
        }
    )
    for index, (key, value) in enumerate(config):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value

    # Count git invocations: a wrapper on PATH logs argv, then runs real git.
    real_git = shutil.which("git")
    assert real_git
    shim = tmp_path / "shim"
    shim.mkdir()
    git_log = tmp_path / "git.log"
    (shim / "git").write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{git_log}"\n'
        f'env | grep -E "^GIT_(CONFIG_VALUE_|ASKPASS|HTTP_)" >> "{git_log}.env"\n'
        f'exec "{real_git}" "$@"\n',
        encoding="ascii",
    )
    (shim / "git").chmod(0o755)
    env["PATH"] = f"{shim}{os.pathsep}{env.get('PATH', '')}"

    project = tmp_path / "project"
    project.mkdir()
    manifest = {"name": "consumer", "version": "1.0.0", "targets": ["copilot"]}
    (project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return _World(tmp_path, project, env, main_sha, git_log)


def _install(world: _World, source: str):
    before = world.snapshot()
    result = world.run(f"apm install {source}")
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert output.isascii(), output
    assert_changes(changed_paths(before, world.snapshot()), INSTALL_WRITES, label=source)
    # I2: the converged install writes nothing.
    settled = world.snapshot()
    again = world.run("apm install")
    assert again.returncode == 0, again.stdout + again.stderr
    assert changed_paths(settled, world.snapshot()) == frozenset()
    return result


@pytest.mark.parametrize(
    ("cell", "source", "alpha"),
    [
        ("SRC-2", f"{GITHUB}/tree/main/skills/alpha", "main"),
        ("SRC-3/MIS-1", f"{GITLAB}/-/tree/main/skills/alpha", "main"),
        ("SRC-4/MIS-2", f"'{ADO}?path=/skills/alpha&version=GBrelease/2'", "release"),
        ("SRC-4-tag", f"'{ADO}?path=/skills/alpha&version=GTv1.0'", "main"),
        (
            "SRC-4-branch-named-like-a-tag",
            f"'{ADO}?path=/skills/alpha&version=GBstable'",
            "release",
        ),
        ("SRC-4-tag-named-like-a-branch", f"'{ADO}?path=/skills/alpha&version=GTstable'", "main"),
        ("SRC-3-ref-type-tags", f"'{GITLAB}/-/tree/stable/skills/alpha?ref_type=tags'", "main"),
        (
            "SRC-3-ref-type-heads",
            f"'{GITLAB}/-/tree/stable/skills/alpha?ref_type=heads'",
            "release",
        ),
        ("SRC-7-branch-with-slash", f"{GITHUB}/tree/release/2/skills/alpha", "release"),
        ("SRC-7-tag", f"{GITHUB}/tree/v1.0/skills/alpha", "main"),
        ("SRC-7-sha", f"{GITHUB}/tree/{{sha}}/skills/alpha", "main"),
        ("SRC-6", "acme/skills-repo/skills/alpha#release/2", "release"),
    ],
)
def test_web_url_installs_the_named_folder_at_the_named_ref(
    tmp_path: Path, cell: str, source: str, alpha: str
) -> None:
    world = _world(tmp_path)
    result = _install(world, source.replace("{sha}", world.main_sha))

    assert result.returncode == 0, cell
    assert (world.project / ALPHA).read_text(encoding="ascii") == _skill("alpha", alpha), cell
    # M-TREE: the folder in the URL is the install root, not the repository.
    assert not (world.project / BETA).exists(), cell


def test_shorthand_installs_the_whole_repository(tmp_path: Path) -> None:
    world = _world(tmp_path)
    result = _install(world, "acme/skills-repo")
    assert result.returncode == 0
    assert (world.project / ALPHA).read_text(encoding="ascii") == _skill("alpha", "main")
    assert (world.project / BETA).read_text(encoding="ascii") == _skill("beta", "main")


@pytest.mark.parametrize(
    ("cell", "source", "message"),
    [
        ("SRC-5/MIS-3", "github:acme/skills-repo", "'github:' source prefix is not supported"),
        ("MIS-unknown-ref", f"{GITHUB}/tree/nope/skills/alpha", "No branch or tag on the remote"),
        ("MIS-ado-version", f"'{ADO}?path=/skills/alpha&version=main'", "GB<branch>, GT<tag>"),
        ("MIS-blob", f"{GITHUB}/blob/main/skills/alpha/SKILL.md", "points at one file"),
        (
            "MIS-gitlab-ref-type-unknown",
            f"'{GITLAB}/-/tree/stable/skills/alpha?ref_type=commits'",
            "'ref_type' must be 'heads' or 'tags'",
        ),
        (
            "MIS-ado-wrong-namespace",
            f"'{ADO}?path=/skills/alpha&version=GBv1.0'",
            "failed validation",
        ),
    ],
)
def test_unreadable_source_is_refused_with_zero_writes(
    tmp_path: Path, cell: str, source: str, message: str
) -> None:
    world = _world(tmp_path)
    before = world.snapshot()
    result = world.run(f"apm install {source}")
    output = result.stdout + result.stderr
    assert result.returncode != 0, (cell, output)
    assert message in " ".join(output.split()), (cell, output)
    assert output.isascii(), output
    assert changed_paths(before, world.snapshot()) == frozenset(), cell


def test_split_listing_is_shared_with_ref_resolution_and_absent_on_replay(tmp_path: Path) -> None:
    """AUD T1/T2: one listing per repository per run; none on a locked replay."""
    tree = _world(tmp_path / "tree")
    tree.listings()
    _install(tree, f"{GITHUB}/tree/release/2/skills/alpha")
    tree_fresh = tree.listings()

    shorthand = _world(tmp_path / "shorthand")
    shorthand.listings()
    _install(shorthand, "acme/skills-repo/skills/alpha#release/2")
    shorthand_fresh = shorthand.listings()

    # The split listing is the one the ref resolution reads: no extra call.
    assert tree_fresh == shorthand_fresh, (tree_fresh, shorthand_fresh)
    entry = yaml.safe_load((tree.project / "apm.yml").read_text(encoding="utf-8"))
    assert entry["dependencies"]["apm"] == [
        {"git": GITHUB, "path": "skills/alpha", "ref": "release/2"}
    ]

    for world in (tree, shorthand):
        for argv in ("apm install --frozen", "apm audit --ci", "apm install"):
            result = world.run(argv)
            assert result.returncode == 0, (argv, result.stdout + result.stderr)
    assert tree.listings() == shorthand.listings()
    assert tree.deployed(ALPHA) == _skill("alpha", "release")


def test_listing_failure_is_reported_and_never_guessed(tmp_path: Path) -> None:
    """AUD T4: an unreachable repository fails with the listing error, zero writes."""
    world = _world(tmp_path)
    before = world.snapshot()
    result = world.run("apm install https://github.com/acme/unrouted/tree/main/skills/alpha")
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0, output
    assert "Could not list the branches and tags of the repository" in output, output
    assert changed_paths(before, world.snapshot()) == frozenset()


@pytest.mark.parametrize(
    "source",
    [
        "https://u:SECRET-TOKEN@github.com/acme/unrouted/tree/main/skills/alpha",
        "https://u:SECRET-TOKEN@github.com/acme/skills-repo/blob/main/skills/alpha/SKILL.md",
        "https://u:SECRET-TOKEN@gitlab.com/acme/sub/skills-repo/-/blob/main/x",
        "'github.com/acme/skills-repo?token=SECRET-TOKEN'",
        "'u:SECRET-TOKEN@github.com/acme/skills-repo?sig=SECRET-TOKEN'",
    ],
)
def test_url_credentials_are_never_echoed(tmp_path: Path, source: str) -> None:
    world = _world(tmp_path)
    result = world.run(f"apm install {source}")
    assert result.returncode != 0
    assert "SECRET-TOKEN" not in result.stdout, result.stdout
    assert "SECRET-TOKEN" not in result.stderr, result.stderr


def _assert_refused_without_contact(world: _World, argv: str, message: str) -> None:
    world.git_calls()
    before = world.snapshot()
    result = world.run(argv)
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0, output
    assert message in output, output
    assert world.remote_calls() == [], "a refused source was contacted"
    assert changed_paths(before, world.snapshot()) == frozenset()


@pytest.mark.parametrize(
    ("cell", "argv", "env", "message"),
    [
        (
            "Z2a-http-without-allow-insecure",
            f"apm install {INSECURE}/-/tree/main/skills/alpha",
            {},
            "HTTP dependency",
        ),
        (
            "Z2c-ghes-host-not-admitted",
            "apm install https://ghes.example.test/acme/skills-repo/tree/main/skills/alpha",
            {"GITHUB_HOST": "github.com"},
            "subpath cannot be embedded",
        ),
        (
            "Z2d-registry-only",
            f"apm install {GITHUB}/tree/main/skills/alpha",
            {"PROXY_REGISTRY_ONLY": "1", "PROXY_REGISTRY_URL": "https://127.0.0.1:9/registry"},
            "",
        ),
        (
            "traversal",
            f"apm install {GITHUB}/tree/main/%2E%2E/skills/alpha",
            {},
            "traversal",
        ),
    ],
)
def test_pre_network_refusal_runs_before_the_split_listing(
    tmp_path: Path, cell: str, argv: str, env: dict[str, str], message: str
) -> None:
    """AUD Z1/Z2: a refused tree URL runs no git command at all."""
    world = _world(tmp_path)
    world.env.update(env)
    _assert_refused_without_contact(world, argv, message)


def test_allow_insecure_lists_only_the_url_host_and_presents_no_token(tmp_path: Path) -> None:
    """AUD Z3: the split listing over HTTP goes to the URL's host with no APM token."""
    world = _world(tmp_path)
    world.git_calls()
    result = world.run(f"apm install --allow-insecure {INSECURE}/-/tree/main/skills/alpha")
    assert result.returncode == 0, result.stdout + result.stderr
    calls = world.git_calls()
    remotes = [call for call in calls if " ls-remote " in f" {call} "]
    assert remotes, calls
    urls = {token for call in remotes for token in call.split() if "://" in token}
    assert {(urlparse(u).scheme, urlparse(u).hostname) for u in urls} == {
        ("http", "gitlab.example.test")
    }, remotes
    recorded = "\n".join(calls) + world.git_env()
    assert not [secret for secret in SECRETS if secret in recorded]
    assert world.deployed(ALPHA) == _skill("alpha", "main")
    assert world.deployed(BETA) is None


def test_root_tree_url_keeps_its_repository_and_replays_frozen(tmp_path: Path) -> None:
    world = _world(tmp_path)
    _install(world, f"{GITLAB}/-/tree/main")
    data = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    assert data["dependencies"]["apm"] == [{"git": GITLAB, "ref": "main"}]
    for relative in (".agents", "apm_modules"):
        shutil.rmtree(world.project / relative)
    frozen = world.run("apm install --frozen")
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    assert (world.deployed(ALPHA), world.deployed(BETA)) == (
        _skill("alpha", "main"),
        _skill("beta", "main"),
    )


def test_skill_selection_on_a_folder_url_survives_a_fresh_install(tmp_path: Path) -> None:
    world = _world(tmp_path)
    _install(world, f"{GITHUB}/tree/main --skill alpha")
    data = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    assert data["dependencies"]["apm"] == [{"git": GITHUB, "ref": "main", "skills": ["alpha"]}]
    for relative in (".agents", "apm_modules", "apm.lock.yaml"):
        target = world.project / relative
        shutil.rmtree(target) if target.is_dir() else target.unlink()
    fresh = world.run("apm install")
    assert fresh.returncode == 0, fresh.stdout + fresh.stderr
    assert (world.deployed(ALPHA), world.deployed(BETA)) == (_skill("alpha", "main"), None)


@pytest.mark.parametrize(
    ("cell", "url", "repo", "path"),
    [
        ("github-tree", f"{GITHUB}/tree/main/skills/alpha", GITHUB, "skills/alpha"),
        ("github-blob", f"{GITHUB}/blob/main/skills/alpha/SKILL.md", GITHUB, "skills/alpha"),
        ("gitlab-tree", f"{GITLAB}/-/tree/main/skills/alpha", GITLAB, "skills/alpha"),
        ("ado-query", f"{ADO}?path=/skills/alpha&version=GBmain", ADO, "skills/alpha"),
    ],
)
def test_web_url_string_in_apm_yml_is_refused_and_the_object_form_installs(
    tmp_path: Path, cell: str, url: str, repo: str, path: str
) -> None:
    """AUD N2: every command refuses a web URL string with one message; the hint installs."""
    world = _world(tmp_path)
    raw = url.replace("https://", "https://u:SECRET-TOKEN@", 1)
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": [raw]}
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    expected = " ".join(str(WebSourceInManifestError(raw)).split())
    assert "SECRET-TOKEN" not in expected

    world.git_calls()
    before = world.snapshot()
    for argv in ("apm install", "apm install --frozen", "apm audit --ci"):
        result = world.run(argv)
        # audit --ci wraps the message in a table: compare without its borders.
        output = " ".join((result.stdout + result.stderr).replace("|", " ").split())
        assert result.returncode != 0, (cell, argv, output)
        assert expected in output, (cell, argv, output)
        assert "SECRET-TOKEN" not in output, (cell, argv)
    assert world.remote_calls() == [], cell
    assert changed_paths(before, world.snapshot()) == frozenset(), cell

    # The printed remedy: the object form installs the same folder.
    data["dependencies"] = {"apm": [{"git": repo, "path": path, "ref": "main"}]}
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    fixed = world.run("apm install")
    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    assert (world.project / ALPHA).read_text(encoding="ascii") == _skill("alpha", "main")
    assert not (world.project / BETA).exists()


def _secret_files(root: Path) -> list[str]:
    return sorted(
        str(path)
        for path in root.rglob("*")
        if path.is_file() and b"SECRET-TOKEN" in path.read_bytes()
    )


@pytest.mark.parametrize(
    ("cell", "entry"),
    [
        ("string-web-url", "https://u:SECRET-TOKEN@github.com/acme/skills-repo/tree/main/skills/a"),
        ("string-too-short", "https://u:SECRET-TOKEN@github.com/acme"),
        ("string-schemeless", "u:SECRET-TOKEN@github.com/acme/skills-repo"),
        ("string-schemeless-port", "SECRET-TOKEN@ghes.corp:8443/acme/skills-repo"),
        ("string-schemeless-no-path", "user:SECRET-TOKEN@host"),
        ("string-schemeless-query", "github.com/acme/skills-repo?token=SECRET-TOKEN"),
        ("object-web-url", {"git": "https://u:SECRET-TOKEN@github.com/acme/skills-repo/tree/main"}),
        ("object-schemeless", {"git": "SECRET-TOKEN@github.com/acme/skills-repo"}),
    ],
)
def test_dependency_credentials_are_redacted_in_output_and_files(
    tmp_path: Path, cell: str, entry: object
) -> None:
    """AUD N5: an unreadable dependency with credentials never echoes or stores them."""
    world = _world(tmp_path)
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": [entry]}
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    home = world.root / "home"
    before = _secret_files(home)

    for argv in ("apm install", "apm install --frozen", "apm audit --ci"):
        result = world.run(argv)
        assert result.returncode != 0, (cell, argv, result.stdout + result.stderr)
        assert "SECRET-TOKEN" not in result.stdout, (cell, argv, result.stdout)
        assert "SECRET-TOKEN" not in result.stderr, (cell, argv, result.stderr)
    # Only the user's own apm.yml holds the value; no lock, log or cache file does.
    assert _secret_files(world.project) == [str(manifest)], cell
    assert _secret_files(home) == before, cell
    assert world.remote_calls() == [], cell


def _whole_tree_clones(calls: list[str]) -> list[str]:
    """``git clone`` calls that check out the whole default-branch tree (#6014)."""
    return [
        call
        for call in calls
        if " clone " in f" {call} "
        and " --filter=" not in f" {call} "
        and " --bare " not in f" {call} "
        and " --mirror " not in f" {call} "
        and " --no-checkout " not in f" {call} "
    ]


def test_a_default_branch_subdirectory_resolves_by_listing_not_a_whole_clone(
    tmp_path: Path,
) -> None:
    """#6014: a folder that names no ref reads its commit from the ref listing."""
    world = _world(tmp_path)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"] = {"apm": [{"git": GITHUB, "path": "skills/alpha"}]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), "utf-8")
    world.git_calls()
    installed = world.run("apm install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    install_calls = world.git_calls()
    assert _whole_tree_clones(install_calls) == [], install_calls

    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row,) = lock["dependencies"]
    assert row["resolved_commit"] == world.main_sha, row
    assert world.deployed(ALPHA) == _skill("alpha", "main")

    updated = world.run("apm update --yes")
    assert updated.returncode == 0, updated.stdout + updated.stderr
    update_calls = world.git_calls()
    assert _whole_tree_clones(update_calls) == [], update_calls
    assert sum(1 for call in update_calls if " ls-remote " in f" {call} ") <= 1, update_calls

    # I3: the lock the listing produced replays frozen and audits clean.
    for argv in ("apm install --frozen", "apm audit --ci"):
        result = world.run(argv)
        assert result.returncode == 0, (argv, result.stdout + result.stderr)
    assert world.deployed(ALPHA) == _skill("alpha", "main")


def test_a_default_branch_that_cannot_be_listed_fails_closed(tmp_path: Path) -> None:
    """#6014: an unreachable default branch is refused with a named message, zero writes."""
    world = _world(tmp_path)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"] = {
        "apm": [{"git": "https://github.com/acme/unrouted", "path": "skills/alpha"}]
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), "utf-8")
    before = world.snapshot()
    result = world.run("apm install")
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0, output
    assert "acme/unrouted" in output, output
    assert changed_paths(before, world.snapshot()) == frozenset()


@pytest.mark.parametrize(
    ("cell", "entry", "env", "message"),
    [
        (
            "N1-http-without-allow-insecure",
            {"git": INSECURE, "path": "skills/alpha"},
            {},
            "HTTP dependency (unencrypted)",
        ),
        (
            "N1-registry-only",
            {"git": GITHUB, "path": "skills/alpha"},
            {"PROXY_REGISTRY_ONLY": "1", "PROXY_REGISTRY_URL": "https://127.0.0.1:9/registry"},
            "Artifactory does not report the default branch",
        ),
    ],
)
def test_a_refused_default_branch_folder_is_never_listed(
    tmp_path: Path, cell: str, entry: dict, env: dict[str, str], message: str
) -> None:
    """#6014 (AUD N1): the default-branch listing sits behind every pre-network refusal."""
    world = _world(tmp_path)
    world.env.update(env)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"] = {"apm": [entry]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), "utf-8")
    _assert_refused_without_contact(world, "apm install", message)


RED_VALUE = "QWERTY0SECRET9"


def _pct(text: str) -> str:
    return "".join(f"%{ord(ch):02X}" for ch in text)


def _layers(text: str, count: int) -> str:
    for _ in range(count):
        text = quote(text, safe="")
    return text


_V, _P = RED_VALUE, _pct(RED_VALUE)
_D = _P.replace("%", "%25")
# The value raw and percent-encoded at every depth up to seven.
RED_FORMS = (_V, *(_P.replace("%", "%" + "25" * depth) for depth in range(7)))
_UNROUTED = "gitlab.com/acme/unrouted/-/tree/main/skills/alpha"


@pytest.mark.parametrize(
    ("cell", "path", "entry"),
    [
        ("cli-token", "cli", f"github.com/acme/skills-repo?token={_V}"),
        ("cli-access-token-pct", "cli", f"github.com/acme/skills-repo?access_token={_P}"),
        ("cli-private-token-double", "cli", f"github.com/acme/skills-repo?private_token={_D}"),
        ("cli-password-mixed-case", "cli", f"github.com/acme/skills-repo?PassWord={_V}"),
        ("cli-sig-https", "cli", f"https://github.com/acme/skills-repo?sig={_V}"),
        ("cli-fragment", "cli", f"github.com/acme/skills-repo#access_token={_V}"),
        ("cli-tree-query", "cli", f"{GITHUB}/tree/main/skills/alpha?X-Amz-Signature={_V}"),
        ("cli-userinfo-and-query", "cli", f"u:{_V}@github.com/acme/skills-repo?apikey={_P}"),
        ("yml-string-private-token", "yml", f"github.com/acme/skills-repo?private_token={_V}"),
        ("yml-string-sig-pct", "yml", f"https://github.com/acme/skills-repo?sig={_P}"),
        ("yml-string-mixed-case", "yml", f"gitlab.com/acme/sub/skills-repo?Token={_D}"),
        ("yml-dict-access-token", "yml", {"git": f"github.com/acme/skills-repo?access_token={_V}"}),
        ("yml-dict-password-double", "yml", {"git": f"{GITHUB}.git?password={_D}"}),
        ("yml-dict-ref-query", "yml", {"git": GITHUB, "ref": f"main?token={_V}"}),
        ("listing-userinfo", "cli", f"https://u:{_V}@{_UNROUTED}"),
        ("listing-query", "cli", f"https://{_UNROUTED}?ref_type=heads&code={_P}"),
        ("cli-x-any-name", "cli", f"github.com/acme/skills-repo?x={_V}"),
        ("cli-multi-param", "cli", f"github.com/acme/skills-repo?a=1&b={_V}"),
        ("cli-fragment-k", "cli", f"github.com/acme/skills-repo#k={_V}"),
        ("cli-encoded-query-mark", "cli", f"github.com/acme/skills-repo%3Ftoken%3D{_V}"),
        ("cli-encoded-fragment-mark", "cli", f"github.com/acme/skills-repo%23k%3D{_V}"),
        ("cli-userinfo-password", "cli", f"https://user:{_V}@git.example.invalid/acme/skills-repo"),
        ("yml-string-x", "yml", f"github.com/acme/skills-repo?x={_V}"),
        ("yml-string-encoded-query-mark", "yml", f"github.com/acme/skills-repo%3Fsig%3D{_P}"),
        ("yml-dict-multi-param", "yml", {"git": f"github.com/acme/skills-repo?a=1&sig={_V}"}),
        ("yml-dict-fragment", "yml", {"git": f"{GITHUB}#k={_V}"}),
        ("parse-alias", "cli", f"acme/skills-repo@alias?token={_V}"),
        ("parse-port", "cli", f"git.example.com:99999/acme/skills-repo?token={_V}"),
        ("cli-encoded-4-layers", "cli", f"github.com/acme/skills-repo{_layers('?token=' + _V, 4)}"),
        ("cli-encoded-5-layers", "cli", f"github.com/acme/skills-repo{_layers('#k=' + _P, 5)}"),
        ("cli-tree-4-layers", "cli", f"{GITHUB}/tree/main{_layers('?sig=' + _V, 4)}"),
        ("yml-string-4-layers", "yml", f"github.com/acme/skills-repo{_layers('?sig=' + _V, 4)}"),
        ("yml-string-5-layers", "yml", f"github.com/acme/skills-repo{_layers('?x=' + _P, 5)}"),
        ("yml-dict-ref-4-layers", "yml", {"git": GITHUB, "ref": _layers(f"token={_V}", 4)}),
        ("cli-backslash-key", "cli", f"github.com/acme/skills-repo?x%5Cq={_V}"),
        ("yml-string-backslash-key", "yml", f"github.com/acme/skills-repo?x\\1={_V}"),
    ],
)
def test_red_team_source_credentials_never_reach_output(
    tmp_path: Path, cell: str, path: str, entry: object
) -> None:
    """B2 red team: no spelling of the value survives any echo path."""
    world = _world(tmp_path)
    if path == "cli":
        argvs = [["apm", "install", entry]]
    else:
        manifest = world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["dependencies"] = {"apm": [entry]}
        manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        argvs = [["apm", "install"], ["apm", "install", "--frozen"], ["apm", "audit", "--ci"]]
    for argv in argvs:
        result = world.run(argv)
        for stream, text in (("stdout", result.stdout), ("stderr", result.stderr)):
            assert not [form for form in RED_FORMS if form in text], (cell, argv, stream, text)
            assert RED_VALUE.lower() not in text.lower(), (cell, argv, stream, text)
            assert "Traceback" not in text and "bad escape" not in text, (cell, stream, text)
    # The CLI never writes the value into the manifest; no path writes it to the lock.
    for name in ("apm.yml", "apm.lock.yaml") if path == "cli" else ("apm.lock.yaml",):
        written = world.project / name
        content = written.read_text(encoding="utf-8") if written.exists() else ""
        assert not [form for form in RED_FORMS if form in content], (cell, name, content)


EXISTING_REF = "token=EXISTINGREF0SECRET"


@pytest.mark.parametrize("path", ["cli", "yml"])
def test_existing_key_value_ref_installs_with_its_value_masked_in_output(
    tmp_path: Path, path: str
) -> None:
    """``=`` is valid in a git ref: a real ``token=...`` branch installs.

    The lock and apm.yml keep the declared ref; console lines mask its value.
    """
    world = _world(tmp_path)
    origin = tmp_path / "skills-repo.git"
    _git("--git-dir", str(origin), "branch", EXISTING_REF, "release/2")
    marker = EXISTING_REF.split("=", 1)[1]
    if path == "cli":
        argvs = [["apm", "install", f"github.com/acme/skills-repo#{EXISTING_REF}"]]
    else:
        manifest = world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["dependencies"] = {"apm": [{"git": GITHUB, "ref": EXISTING_REF}]}
        manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        argvs = [["apm", "install"]]
    argvs += [["apm", "install", "--frozen"], ["apm", "audit", "--ci"]]
    for argv in argvs:
        result = world.run(argv)
        assert result.returncode == 0, (argv, result.stdout + result.stderr)
        assert marker not in result.stdout, (argv, result.stdout)
        assert marker not in result.stderr, (argv, result.stderr)
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    refs = [dep.get("resolved_ref") for dep in lock["dependencies"] if dep.get("resolved_ref")]
    assert refs == [EXISTING_REF], lock
    assert EXISTING_REF in (world.project / "apm.yml").read_text(encoding="utf-8")
    assert world.deployed(ALPHA) == _skill("alpha", "release")


SHORT_VALUE = "ZQ9K7"


@pytest.mark.parametrize(
    "entry",
    [
        f"github.com/acme/skills-repo%3Fx%3D{SHORT_VALUE}",
        f"github.com/acme/skills-repo%3fx%3d{SHORT_VALUE}",
        f"github.com/acme/skills-repo?x%3D{SHORT_VALUE}",
        f"github.com/acme/skills-repo%253Fx%253D{SHORT_VALUE}",
        f"github.com/acme/skills-repo?x={SHORT_VALUE}",
    ],
)
def test_short_source_values_are_masked_in_every_prefix_spelling(
    tmp_path: Path, entry: str
) -> None:
    """A value too short to mask bare is masked after each spelling of its key."""
    world = _world(tmp_path)
    result = world.run(["apm", "install", entry, "--verbose"])
    assert result.returncode != 0, result.stdout + result.stderr
    assert SHORT_VALUE not in result.stdout, result.stdout
    assert SHORT_VALUE not in result.stderr, result.stderr


@pytest.mark.parametrize(
    ("cell", "ref", "form"),
    [
        ("branch-hash", "release=2", "hash"),
        ("branch-ref-field", "release=2", "ref"),
        ("tag-hash", "v=1", "hash"),
        ("tag-ref-field", "v=1", "ref"),
    ],
)
def test_key_value_refs_install_and_are_recorded_verbatim(
    tmp_path: Path, cell: str, ref: str, form: str
) -> None:
    """``=`` is valid in a git ref (D-REF-EQ): the exact name installs and is recorded."""
    world = _world(tmp_path)
    origin = tmp_path / "skills-repo.git"
    _git("--git-dir", str(origin), "branch", "release=2", "release/2")
    _git("--git-dir", str(origin), "tag", "v=1", "release/2")
    if form == "hash":
        argv = ["apm", "install", f"github.com/acme/skills-repo#{ref}"]
    else:
        manifest = world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["dependencies"] = {"apm": [{"git": GITHUB, "ref": ref}]}
        manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        argv = ["apm", "install"]
    result = world.run(argv)
    assert result.returncode == 0, (cell, result.stdout + result.stderr)
    assert ref in result.stdout, (cell, result.stdout)
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    refs = [dep.get("resolved_ref") for dep in lock["dependencies"] if dep.get("resolved_ref")]
    assert refs == [ref], (cell, lock)
    assert ref in (world.project / "apm.yml").read_text(encoding="utf-8"), cell
    assert world.deployed(ALPHA) == _skill("alpha", "release"), cell


@pytest.mark.parametrize("ref", ["x?y", "-oops", "main.lock", "a\\b", "top@{1}"])
def test_refs_git_cannot_name_are_refused_before_any_network_call(tmp_path: Path, ref: str) -> None:
    """A ref ``git check-ref-format`` rejects is refused at parse: rc 1, zero egress."""
    world = _world(tmp_path)
    before = world.snapshot()
    world.remote_calls()
    result = world.run(["apm", "install", f"github.com/acme/skills-repo#{ref}"])
    assert result.returncode == 1, (ref, result.stdout + result.stderr)
    assert "ref" in result.stderr, (ref, result.stderr)
    assert world.remote_calls() == [], ref
    assert changed_paths(before, world.snapshot()) == frozenset()


def test_missing_secret_shaped_ref_is_refused_masked_with_nothing_written(
    tmp_path: Path,
) -> None:
    """A pasted ``#token=...`` that names no ref: masked refusal, zero writes.

    The ref never travels inside a URL: only ``ls-remote`` may carry it, as a
    local filter argument.
    """
    world = _world(tmp_path)
    home = tmp_path / "home"
    before = world.snapshot()
    world.git_calls()
    result = world.run(["apm", "install", f"acme/skills-repo#token={RED_VALUE}", "--verbose"])
    assert result.returncode != 0, result.stdout + result.stderr
    assert RED_VALUE not in result.stdout, result.stdout
    assert RED_VALUE not in result.stderr, result.stderr
    assert changed_paths(before, world.snapshot()) == frozenset()
    assert not (world.project / "apm_modules").exists()
    assert not (world.project / "apm.lock.yaml").exists()
    assert not [
        str(path)
        for path in home.rglob("*")
        if path.is_file() and RED_VALUE.encode() in path.read_bytes()
    ]
    carried = [call for call in world.git_calls() if RED_VALUE in call]
    assert not [
        token for call in carried for token in call.split() if "://" in token and RED_VALUE in token
    ], carried


@pytest.mark.parametrize(
    "source",
    [
        f"{ADO}?path=/skills/alpha&version=GBrelease/2",
        f"{GITLAB}/-/tree/stable/skills/alpha?ref_type=heads",
    ],
)
def test_structural_query_values_stay_readable_in_verbose_output(
    tmp_path: Path, source: str
) -> None:
    """Folder and ref keys of a source form are not credentials: nothing is masked."""
    world = _world(tmp_path)
    result = world.run(["apm", "install", source, "--verbose"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "********" not in result.stdout, result.stdout
    assert "********" not in result.stderr, result.stderr
    assert "skills/alpha" in result.stdout, result.stdout
    assert world.deployed(ALPHA) == _skill("alpha", "release")


REFSPECS = ("main:refs/heads/evil", "+main")


@pytest.mark.parametrize("ref", REFSPECS)
@pytest.mark.parametrize("form", ["cli", "ref-field", "transitive"])
def test_refspec_shaped_refs_are_refused_before_any_fetch(
    tmp_path: Path, ref: str, form: str
) -> None:
    """A ref that would read as a refspec (``src:dst``, ``+ref``) never reaches git."""
    world = _world(tmp_path)
    manifest = world.project / "apm.yml"
    if form == "transitive":
        work = tmp_path / "skills-src"
        _git("checkout", "-q", "-b", "trans", "main", cwd=work)
        package = {
            "name": "trans",
            "version": "1.0.0",
            "dependencies": {"apm": [f"acme/skills-repo#{ref}"]},
        }
        (work / "apm.yml").write_text(yaml.safe_dump(package, sort_keys=False), encoding="utf-8")
        _git("add", "-A", cwd=work)
        _git("commit", "-qm", "trans", cwd=work)
        _git("push", "-q", str(tmp_path / "skills-repo.git"), "trans", cwd=work)
        argv = ["apm", "install", "github.com/acme/skills-repo#trans"]
    elif form == "cli":
        argv = ["apm", "install", f"github.com/acme/skills-repo#{ref}"]
    else:
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["dependencies"] = {"apm": [{"git": GITHUB, "ref": ref}]}
        manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        argv = ["apm", "install"]
    before = manifest.read_text(encoding="utf-8")
    world.git_calls()
    result = world.run(argv)
    assert result.returncode != 0, (form, ref, result.stdout + result.stderr)
    assert "not a valid git branch, tag or commit name" in result.stdout + result.stderr, (
        form,
        result.stdout + result.stderr,
    )
    assert not [call for call in world.git_calls() if ref in call], (form, ref)
    assert manifest.read_text(encoding="utf-8") == before, form
    assert not (world.project / "apm.lock.yaml").exists(), form


SUCCESS_MARKER = "SECRETMARK123"
_CREDENTIALED_HOST = "https://example.invalid/acme/pkg"


@pytest.mark.parametrize(
    "source",
    [
        f"https://u:{SUCCESS_MARKER}@example.invalid/acme/pkg#v1.0",
        f"{_CREDENTIALED_HOST}.git?token={SUCCESS_MARKER}#v1.0",
    ],
    ids=["userinfo", "query-token"],
)
def test_credentialed_source_that_installs_never_prints_or_writes_the_credential(
    tmp_path: Path, source: str
) -> None:
    """A source carrying a credential that resolves (rc 0) keeps it out of output and files.

    Success-path ``--verbose`` lines repeat the source; none may carry the value.
    """
    world = _world(tmp_path)
    origin = (tmp_path / "skills-repo.git").as_uri()
    rewrites = [
        (f"url.{origin}.insteadOf", f"https://u:{SUCCESS_MARKER}@example.invalid/acme/pkg"),
        (f"url.{origin}.insteadOf", _CREDENTIALED_HOST),
    ]
    count = int(world.env["GIT_CONFIG_COUNT"])
    for index, (key, value) in enumerate(rewrites, count):
        world.env[f"GIT_CONFIG_KEY_{index}"] = key
        world.env[f"GIT_CONFIG_VALUE_{index}"] = value
    world.env["GIT_CONFIG_COUNT"] = str(count + len(rewrites))
    for name in ("GITHUB_APM_PAT", "GITLAB_APM_PAT", "ADO_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN"):
        world.env.pop(name, None)

    result = world.run(["apm", "install", source, "--verbose"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert SUCCESS_MARKER not in result.stdout, result.stdout
    assert SUCCESS_MARKER not in result.stderr, result.stderr
    assert world.deployed(ALPHA) == _skill("alpha", "main")
    lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert SUCCESS_MARKER not in lock, lock
    manifest = (world.project / "apm.yml").read_text(encoding="utf-8")
    assert SUCCESS_MARKER not in manifest, manifest
    home = tmp_path / "home"
    written = [
        str(path)
        for root in (world.project, home)
        for path in root.rglob("*")
        if path.is_file() and SUCCESS_MARKER.encode() in path.read_bytes()
    ]
    assert written == []


def test_a_moved_default_branch_folder_updates_with_one_listing(tmp_path: Path) -> None:
    """#6014 / #5895: an update of a default-branch folder whose branch moved lists the
    origin once, fetches the new commit by its id, and clones no whole tree, even though
    the update now refetches a virtual parent while resolving."""
    world = _world(tmp_path)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"] = {"apm": [{"git": GITHUB, "path": "skills/alpha"}]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), "utf-8")
    installed = world.run("apm install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    work = tmp_path / "skills-src"
    (work / "skills" / "alpha" / "SKILL.md").write_text(_skill("alpha", "v2"), encoding="ascii")
    _git("commit", "-qam", "v2", cwd=work)
    moved = _git("rev-parse", "HEAD", cwd=work)
    _git("push", "-q", str(tmp_path / "skills-repo.git"), "main", cwd=work)
    world.git_calls()

    updated = world.run("apm update --yes")

    assert updated.returncode == 0, updated.stdout + updated.stderr
    calls = world.git_calls()
    listings = [call for call in calls if " ls-remote " in f" {call} "]
    fetches = [call for call in calls if " fetch " in f" {call} " and "://" in call]
    assert len(listings) == 1, calls
    assert _whole_tree_clones(calls) == [], calls
    assert len(fetches) == 1 and moved in fetches[0], calls
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert [row["resolved_commit"] for row in lock["dependencies"]] == [moved]
    assert world.deployed(ALPHA) == _skill("alpha", "v2")
