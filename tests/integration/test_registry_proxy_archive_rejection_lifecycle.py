"""Proxy archive links install like git, and refusals stay the reported cause (#3110).

An in-repository link member installs as a copy of its target, as a git
install of the same commit does; no link is created. A link that escapes,
is broken or loops refuses the archive and is named relative to the
package. An update the proxy refuses keeps the previously installed copy
byte-identical.

Behind ``PROXY_REGISTRY_URL`` APM tries several archive URLs in order. When
the proxy answers one URL with an archive that extraction refuses (a symlink
member) and every later URL answers HTTP 404, ``apm install`` reports the
refused archive, its URL and the reason, never the last 404. The refusal is
still a refusal: nothing from the package is written, the lockfile keeps its
bytes, no link is created and the registry token stays out of the output and
on the proxy origin. A package whose first URL 404s and a later URL serves a
valid archive still installs.
"""

from __future__ import annotations

import io
import os
import stat
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_github_https_fixture import local_github_https_fixture, openssl_executable
from tests.utils.local_scripted_https_proxy import (
    ScriptedHttpsProxy,
    ScriptedRequest,
    ScriptedResponse,
    local_scripted_https_proxy,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-LAW-outcome.status_matches_state",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-OWN-archive-extraction-limits",
    ),
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI required"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only fixture"),
]

PROXY_HOST = "art.example.test"
PREFIX = "/artifactory/github"
TOKEN = "proxy-archive-sentinel-3110"
REF = "1.0.0"
# The refusal cause, whitespace removed (terminal wrapping).
LINK_CAUSE = "archivemember'{member}'isasymboliclinkAPMcannotinstall:Symlink'{member}'targets"
ESCAPE = "whichresolvesoutsidetherepository'schecked-outcommit"
_GUIDE = "---\napplyTo: '**'\ndescription: proxy fixture\n---\n# {name}\n"


def _archive(name: str, *, link: bool, ref: str = REF) -> bytes:
    """A GitHub-style archive of ``acme/<name>``, optionally with an escaping link."""
    root = f"{name}-{ref}/"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(root, "")
        archive.writestr(f"{root}apm.yml", f"name: {name}\nversion: {ref}\n")
        archive.writestr(
            f"{root}.apm/instructions/{name}.instructions.md", _GUIDE.format(name=name)
        )
        if link:
            member = zipfile.ZipInfo(f"{root}.apm/instructions/alias.instructions.md")
            member.create_system = 3
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(member, "../../../outside.instructions.md")
    return buffer.getvalue()


def _url(name: str, tail: str) -> str:
    return f"https://{PROXY_HOST}{PREFIX}/acme/{name}/{tail}"


class _Proxy:
    """The registry proxy: exact archive paths answer 200, everything else 404."""

    def __init__(self) -> None:
        self.archives: dict[str, bytes] = {}

    def serve(self, name: str, tail: str, body: bytes) -> None:
        self.archives[f"{PREFIX}/acme/{name}/{tail}"] = body

    def handle(self, request: ScriptedRequest) -> ScriptedResponse:
        body = self.archives.get(request.path)
        if body is None:
            return ScriptedResponse(404)
        return ScriptedResponse(200, {"Content-Type": "application/zip"}, body)


class _Scenario:
    def __init__(self, tmp_path: Path, binary: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(
            tmp_path / "scenario", base_env=dict(os.environ)
        )
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
        self.proxy = _Proxy()
        self.project = self.isolated.work_root / "consumer"
        (self.project / ".github").mkdir(parents=True)
        (self.project / ".github" / "copilot-instructions.md").write_text("# c\n", encoding="utf-8")

    def write_manifest(self, *packages: str, ref: str = REF) -> None:
        deps = "".join(f"    - acme/{name}#{ref}\n" for name in packages)
        (self.project / "apm.yml").write_text(
            f"name: consumer\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n{deps}",
            encoding="utf-8",
        )

    def env(self, proxy: ScriptedHttpsProxy) -> dict[str, str]:
        env = proxy.child_environment(self.isolated.subprocess_env())
        env["APM_NON_INTERACTIVE"] = "1"
        env["PROXY_REGISTRY_URL"] = f"https://{PROXY_HOST}{PREFIX}"
        env["PROXY_REGISTRY_TOKEN"] = TOKEN
        env["PROXY_REGISTRY_ONLY"] = "1"
        return env

    def install(self, env: dict[str, str], step: str) -> CommandResult:
        return self.runner.run(
            ("install", "--target", "copilot", "--parallel-downloads", "0"),
            scenario_id=step,
            cwd=self.project,
            env=env,
        )

    def snapshot(self) -> dict[str, bytes]:
        return {
            path.relative_to(self.project).as_posix(): path.read_bytes()
            for path in sorted(self.project.rglob("*"))
            if path.is_file() and path.name != "apm.yml"
        }


def _text(result: CommandResult) -> str:
    return f"rc={result.returncode}\n{result.stdout}\n{result.stderr}"


def _flat(result: CommandResult) -> str:
    """Output without whitespace, so terminal wrapping cannot split a URL."""
    return "".join((result.stdout + result.stderr).split())


def _run(
    tmp_path: Path, binary: Path, arrange: Callable[[_Proxy], None], package: str
) -> tuple[_Scenario, bytes, dict[str, bytes], CommandResult, ScriptedHttpsProxy]:
    """Install ``acme/good``, then add *package* and install again."""
    scenario = _Scenario(tmp_path, binary)
    scenario.proxy.serve("good", f"archive/refs/heads/{REF}.zip", _archive("good", link=False))
    arrange(scenario.proxy)
    scenario.write_manifest("good")
    with local_scripted_https_proxy(
        scenario.isolated.root / "tls", {PROXY_HOST: scenario.proxy.handle}
    ) as proxy:
        env = scenario.env(proxy)
        first = scenario.install(env, "1-install-good")
        assert first.returncode == 0, _text(first)
        lock_bytes = (scenario.project / "apm.lock.yaml").read_bytes()
        before = scenario.snapshot()
        scenario.write_manifest("good", package)
        proxy.clear()
        second = scenario.install(env, f"2-install-{package}")
    return scenario, lock_bytes, before, second, proxy


def test_rejected_proxy_archive_is_reported_instead_of_later_404(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    rejected_url = _url("linked", f"archive/refs/heads/{REF}.zip")

    def arrange(proxy: _Proxy) -> None:
        proxy.serve("linked", f"archive/refs/heads/{REF}.zip", _archive("linked", link=True))

    scenario, lock_bytes, before, refused, proxy = _run(
        tmp_path, apm_binary_path, arrange, "linked"
    )

    flat = _flat(refused)
    assert refused.returncode != 0, _text(refused)
    # The cause is the refused archive, not the 404 of a later fallback URL.
    assert f"Archiveerror:Unsafeziparchivefrom{rejected_url}" in flat, _text(refused)
    assert LINK_CAUSE.format(member=".apm/instructions/alias.instructions.md") in flat, _text(
        refused
    )
    # The one action: the author repairs the link; git refuses the same link,
    # so no other route is offered.
    assert (
        "Askthepackageauthortorepairthelink'.apm/instructions/alias.instructions.md'inacme/linked."
    ) in flat, _text(refused)
    assert "PROXY_REGISTRY_URL" not in flat and "directgit" not in flat, _text(refused)
    assert "Lasterror:HTTP404" not in flat, _text(refused)
    # Every later fallback URL was tried and answered 404.
    statuses = {r.path: r.status for r in proxy.requests_to(PROXY_HOST)}
    later = [path for path in statuses if "/acme/linked/" in path and "refs/heads" not in path]
    assert later and all(statuses[path] == 404 for path in later), statuses
    # Containment holds and the failed install preserves state.
    assert (scenario.project / "apm.lock.yaml").read_bytes() == lock_bytes, _text(refused)
    assert scenario.snapshot() == before, _text(refused)
    assert not any(p.is_symlink() for p in scenario.project.rglob("*"))
    # The registry token never reaches the output or another origin.
    assert TOKEN not in refused.stdout + refused.stderr
    assert proxy.hosts_receiving(TOKEN) == {PROXY_HOST}


def test_fallback_to_a_valid_proxy_archive_still_installs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    def arrange(proxy: _Proxy) -> None:
        proxy.serve("tagged", f"archive/refs/tags/{REF}.zip", _archive("tagged", link=False))

    scenario, _lock, _before, second, proxy = _run(tmp_path, apm_binary_path, arrange, "tagged")

    assert second.returncode == 0, _text(second)
    deployed = scenario.project / ".github" / "instructions" / "tagged.instructions.md"
    assert deployed.read_text(encoding="utf-8") == _GUIDE.format(name="tagged")
    lock = (scenario.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "acme/tagged" in lock and "acme/good" in lock
    assert "Archiveerror" not in _flat(second), _text(second)
    assert TOKEN not in second.stdout + second.stderr
    assert proxy.hosts_receiving(TOKEN) == {PROXY_HOST}


def test_refused_link_update_keeps_the_installed_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    scenario = _Scenario(tmp_path, apm_binary_path)
    for ref, link in (("1.0.0", False), ("2.0.0", True), ("3.0.0", False)):
        scenario.proxy.serve(
            "skills", f"archive/refs/heads/{ref}.zip", _archive("skills", link=link, ref=ref)
        )
    installed = scenario.project / "apm_modules" / "acme" / "skills"
    with local_scripted_https_proxy(
        scenario.isolated.root / "tls", {PROXY_HOST: scenario.proxy.handle}
    ) as proxy:
        env = scenario.env(proxy)
        scenario.write_manifest("skills", ref="1.0.0")
        first = scenario.install(env, "1-install-1.0.0")
        assert first.returncode == 0, _text(first)
        before = scenario.snapshot()
        scenario.write_manifest("skills", ref="2.0.0")
        refused = scenario.install(env, "2-update-to-linked-2.0.0")
        after_refusal = scenario.snapshot()
        kept = (installed / "apm.yml").read_text(encoding="utf-8")
        beside = sorted(p.name for p in installed.parent.iterdir())
        scenario.write_manifest("skills", ref="3.0.0")
        updated = scenario.install(env, "3-update-to-3.0.0")

    assert refused.returncode != 0, _text(refused)
    # The previously installed copy, its deployed files and the lockfile keep
    # their bytes; nothing is left behind next to the package.
    assert after_refusal == before, _text(refused)
    assert kept == "name: skills\nversion: 1.0.0\n"
    assert beside == ["skills"]
    assert not any(p.is_symlink() for p in scenario.project.rglob("*"))
    # The refusal names the link member, relative to the package.
    assert LINK_CAUSE.format(member=".apm/instructions/alias.instructions.md") in _flat(refused), (
        _text(refused)
    )
    # A link-free update installs over the kept copy.
    assert updated.returncode == 0, _text(updated)
    assert (installed / "apm.yml").read_text(encoding="utf-8") == "name: skills\nversion: 3.0.0\n"


# @gocarlos's report (#3110): mattpocock/skills at this commit, whose root
# ``AGENTS.md`` is a link to ``CLAUDE.md``.
SHA = "6acc160e4e0cd062dbbbd7a1b26ae92855edf07e"
SKILL_DIR = "skills/productivity/grilling"
SKILL = "---\nname: grilling\ndescription: Grill the plan\n---\n# grilling\n"
BY_PATH = "path:"
SUBSET = "    - git: mattpocock/skills\n      ref: {ref}\n      skills: [grilling]\n"
BY_FOLDER = f"    - git: mattpocock/skills\n      ref: {{ref}}\n      path: {SKILL_DIR}\n"


def _skills_archive(ref: str = SHA, *, inner_link: bool = False, collide: bool = False) -> bytes:
    root = f"skills-{ref}/"
    links = {"AGENTS.md": "CLAUDE.md"}
    if inner_link:
        links[f"{SKILL_DIR}/alias.md"] = "../../../../outside.md"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(root, "")
        archive.writestr(f"{root}CLAUDE.md", "# agents\n")
        if collide:
            # The root link's path, case-folded: one file on macOS and Windows.
            archive.writestr(f"{root}agents.md", "# shadow\n")
        for name, target in links.items():
            member = zipfile.ZipInfo(f"{root}{name}")
            member.create_system = 3
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(member, target)
        archive.writestr(f"{root}{SKILL_DIR}/SKILL.md", SKILL)
    return buffer.getvalue()


def _reporter_scenario(tmp_path: Path, binary: Path) -> _Scenario:
    scenario = _Scenario(tmp_path, binary)
    scenario.proxy.archives[f"{PREFIX}/mattpocock/skills/archive/{SHA}.zip"] = _skills_archive()
    return scenario


def _write_reporter_manifest(scenario: _Scenario, dependency: str) -> None:
    # The reporter's manifest: claude target, one git dependency.
    (scenario.project / "apm.yml").write_text(
        f"name: proxytest\nversion: 0.0.1\ntargets: [claude]\ndependencies:\n  apm:\n{dependency}",
        encoding="utf-8",
    )


def _reporter_install(scenario: _Scenario, env: dict[str, str], step: str) -> CommandResult:
    return scenario.runner.run(("install", "-v"), scenario_id=step, cwd=scenario.project, env=env)


def test_reporter_skill_by_folder_installs_past_a_root_link(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    scenario = _reporter_scenario(tmp_path, apm_binary_path)
    _write_reporter_manifest(scenario, BY_FOLDER.format(ref=SHA))
    with local_scripted_https_proxy(
        scenario.isolated.root / "tls", {PROXY_HOST: scenario.proxy.handle}
    ) as proxy:
        result = _reporter_install(scenario, scenario.env(proxy), "1-install-by-folder")

    # Like a git install, a link outside the selected folder is not part of
    # the package and no longer refuses it (#3110).
    assert result.returncode == 0, _text(result)
    assert "Archiveerror" not in _flat(result), _text(result)
    deployed = scenario.project / ".claude" / "skills" / "grilling" / "SKILL.md"
    assert deployed.read_text(encoding="utf-8") == SKILL
    installed = scenario.project / "apm_modules" / "mattpocock" / "skills" / SKILL_DIR
    assert (installed / "SKILL.md").read_text(encoding="utf-8") == SKILL
    assert not os.path.lexists(installed / "AGENTS.md")
    assert not any(p.is_symlink() for p in scenario.project.rglob("*"))
    assert SHA in (scenario.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert proxy.hosts_receiving(TOKEN) == {PROXY_HOST}


def test_reporter_skills_subset_installs_the_link_as_a_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    scenario = _reporter_scenario(tmp_path, apm_binary_path)
    _write_reporter_manifest(scenario, SUBSET.format(ref=SHA))
    with local_scripted_https_proxy(
        scenario.isolated.root / "tls", {PROXY_HOST: scenario.proxy.handle}
    ) as proxy:
        result = _reporter_install(scenario, scenario.env(proxy), "1-install-subset")

    # @gocarlos's exact manifest: the root link installs as a regular copy of
    # its target, as a git install of the same commit writes it (#3110).
    assert result.returncode == 0, _text(result)
    package = scenario.project / "apm_modules" / "mattpocock" / "skills"
    agents = package / "AGENTS.md"
    assert not agents.is_symlink() and agents.is_file()
    assert agents.read_bytes() == (package / "CLAUDE.md").read_bytes() == b"# agents\n"
    deployed = scenario.project / ".claude" / "skills" / "grilling" / "SKILL.md"
    assert deployed.read_text(encoding="utf-8") == SKILL
    assert not any(p.is_symlink() for p in scenario.project.rglob("*"))
    assert proxy.hosts_receiving(TOKEN) == {PROXY_HOST}


def test_escaping_link_in_the_selected_folder_refuses_and_keeps_the_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    linked = "a" * 40
    scenario = _reporter_scenario(tmp_path, apm_binary_path)
    scenario.proxy.archives[f"{PREFIX}/mattpocock/skills/archive/{linked}.zip"] = _skills_archive(
        linked, inner_link=True
    )
    with local_scripted_https_proxy(
        scenario.isolated.root / "tls", {PROXY_HOST: scenario.proxy.handle}
    ) as proxy:
        env = scenario.env(proxy)
        _write_reporter_manifest(scenario, BY_FOLDER.format(ref=SHA))
        first = _reporter_install(scenario, env, "1-install-by-folder")
        assert first.returncode == 0, _text(first)
        lock_bytes = (scenario.project / "apm.lock.yaml").read_bytes()
        before = scenario.snapshot()
        _write_reporter_manifest(scenario, BY_FOLDER.format(ref=linked))
        refused = _reporter_install(scenario, env, "2-update-to-escaping-link")

    flat = _flat(refused)
    assert refused.returncode != 0, _text(refused)
    assert LINK_CAUSE.format(member=f"{SKILL_DIR}/alias.md") in flat, _text(refused)
    assert ESCAPE in flat, _text(refused)
    assert (scenario.project / "apm.lock.yaml").read_bytes() == lock_bytes, _text(refused)
    assert scenario.snapshot() == before, _text(refused)
    assert not any(p.is_symlink() for p in scenario.project.rglob("*"))


def test_a_left_out_link_that_collides_refuses_a_path_update_and_keeps_the_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7078: a link outside the selected folder still takes part in the duplicate check."""
    colliding = "b" * 40
    scenario = _reporter_scenario(tmp_path, apm_binary_path)
    scenario.proxy.archives[f"{PREFIX}/mattpocock/skills/archive/{colliding}.zip"] = (
        _skills_archive(colliding, collide=True)
    )
    with local_scripted_https_proxy(
        scenario.isolated.root / "tls", {PROXY_HOST: scenario.proxy.handle}
    ) as proxy:
        env = scenario.env(proxy)
        _write_reporter_manifest(scenario, BY_FOLDER.format(ref=SHA))
        first = _reporter_install(scenario, env, "1-install-by-folder")
        assert first.returncode == 0, _text(first)
        lock_bytes = (scenario.project / "apm.lock.yaml").read_bytes()
        before = scenario.snapshot()
        _write_reporter_manifest(scenario, BY_FOLDER.format(ref=colliding))
        refused = _reporter_install(scenario, env, "2-update-to-a-colliding-left-out-link")

    assert refused.returncode != 0, _text(refused)
    assert "Refusingtoextractduplicateentry:AGENTS.md" in _flat(refused), _text(refused)
    assert (scenario.project / "apm.lock.yaml").read_bytes() == lock_bytes, _text(refused)
    assert scenario.snapshot() == before, _text(refused)
    assert not any(p.is_symlink() for p in scenario.project.rglob("*"))


def _package_tree(project: Path) -> dict[str, bytes]:
    """Installed and deployed package bytes; the commit-specific pin is left out."""
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for top in ("apm_modules", ".claude")
        for path in sorted((project / top).rglob("*"))
        if path.is_file() and path.name != ".apm-pin"
    }


def _lock_hash(project: Path) -> str:
    import yaml

    lock = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    (entry,) = [d for d in lock["dependencies"] if "mattpocock/skills" in str(d.get("repo_url"))]
    return entry["content_hash"]


@pytest.mark.parametrize("dependency", [SUBSET, BY_FOLDER], ids=["skills-subset", "by-folder"])
def test_reporter_package_matches_the_git_install(
    tmp_path: Path, apm_binary_path: Path, dependency: str
) -> None:
    # The reporter's layout as one real commit, served over git and, as the
    # proxy serves it, as that commit's own `git archive` zip.
    isolated = IsolatedApmEnvironment.create(tmp_path / "git", base_env=dict(os.environ))
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())
    repository = factory.create("skills")
    (repository.worktree / "CLAUDE.md").write_text("# agents\n", encoding="utf-8")
    os.symlink("CLAUDE.md", repository.worktree / "AGENTS.md")
    (repository.worktree / SKILL_DIR).mkdir(parents=True)
    (repository.worktree / SKILL_DIR / "SKILL.md").write_text(SKILL, encoding="utf-8")
    sha = factory.commit(repository, message="skills").sha
    archive = subprocess.run(
        [
            "git",
            "-C",
            str(repository.origin),
            "archive",
            "--format=zip",
            f"--prefix=skills-{sha}/",
            sha,
        ],
        capture_output=True,
        check=True,
        env=isolated.subprocess_env(),
    ).stdout

    scenario = _Scenario(tmp_path / "proxy", apm_binary_path)
    scenario.proxy.archives[f"{PREFIX}/mattpocock/skills/archive/{sha}.zip"] = archive
    _write_reporter_manifest(scenario, dependency.format(ref=sha))
    with local_scripted_https_proxy(
        scenario.isolated.root / "tls", {PROXY_HOST: scenario.proxy.handle}
    ) as proxy:
        by_proxy = _reporter_install(scenario, scenario.env(proxy), "1-install-by-proxy")
    assert by_proxy.returncode == 0, _text(by_proxy)

    git_project = isolated.work_root / "consumer"
    git_project.mkdir(parents=True)
    (git_project / "apm.yml").write_text(
        "name: proxytest\nversion: 0.0.1\ntargets: [claude]\ndependencies:\n  apm:\n"
        + dependency.format(ref=sha),
        encoding="utf-8",
    )
    env = factory.url_rewrite_subprocess_env_many(
        [(repository, "https://github.com/mattpocock/skills")]
    )
    with local_github_https_fixture(
        isolated.root / "certs", {"mattpocock/skills": repository}
    ) as fixture:
        git_env = fixture.child_environment(env)
        git_env["APM_NON_INTERACTIVE"] = "1"
        by_git = scenario.runner.run(
            ("install", "-v"), scenario_id="2-install-by-git", cwd=git_project, env=git_env
        )
    assert by_git.returncode == 0, _text(by_git)

    # The oracle: one commit, two transports, one package.
    assert _lock_hash(scenario.project) == _lock_hash(git_project)
    tree = _package_tree(scenario.project)
    assert tree == _package_tree(git_project)
    assert tree[".claude/skills/grilling/SKILL.md"] == SKILL.encode()
    assert not any(p.is_symlink() for p in scenario.project.rglob("*"))
