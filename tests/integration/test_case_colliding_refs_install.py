"""Install from a repository whose ref names differ only in case (#6015).

The origin holds ``nwparker/UX-2`` and ``nwparker/ux-2`` (as stablyai/orca
does), kept in packed-refs so any filesystem holds them. On a case-insensitive
filesystem (default macOS) the reachability fetch used to fail and APM
reported it as a network problem. The real CLI installs over git
``insteadOf`` from a local origin; no network, no credentials.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-git-ref-freshness"),
]

_URL = "https://github.com/acme/orca.git"


def _world(tmp_path: Path):
    """main -> pinned -> upper -> lower; refs: main=base, UX-2=upper, ux-2=lower."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    repository = repositories.create("orca")
    skill = repository.worktree / ".apm" / "skills" / "orca-cli" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    dump_yaml({"name": "orca-cli", "version": "1.0.0"}, repository.worktree / "apm.yml")
    shas = {}
    for label in ("base", "pinned", "upper", "lower"):
        skill.write_text(f"---\nname: orca-cli\ndescription: d\n---\n{label}\n", encoding="ascii")
        shas[label] = repositories.commit(repository, message=label).sha
    refs = {
        "refs/heads/main": shas["base"],
        "refs/heads/nwparker/UX-2": shas["upper"],
        "refs/heads/nwparker/ux-2": shas["lower"],
    }
    (repository.origin / "refs" / "heads" / "main").unlink()
    _set_refs(repository.origin, refs)
    env = repositories.url_rewrite_subprocess_env(repository, _URL)
    env.update(APM_PROGRESS="never", APM_DISABLE_UPDATE_CHECK="1", APM_E2E_TESTS="1")
    project = isolated.work_root / "consumer"
    project.mkdir()
    return env, project, shas, repository.origin


def _set_refs(origin: Path, refs: dict[str, str]) -> None:
    """Every origin ref, in packed-refs (names may differ only in case)."""
    (origin / "packed-refs").write_text(
        "# pack-refs with: peeled \n"
        + "".join(f"{sha} {name}\n" for name, sha in sorted(refs.items())),
        encoding="utf-8",
    )


def _declare(project: Path, ref: str) -> None:
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [{"git": _URL, "ref": ref}], "mcp": []},
        },
        project / "apm.yml",
    )


def _apm(apm: Path, project: Path, env: dict, *args: str):
    return ApmLifecycleRunner((str(apm),)).run(
        args, scenario_id="-".join(args), cwd=project, env=env
    )


def _locked_commit(project: Path) -> str:
    (row,) = load_yaml(project / "apm.lock.yaml")["dependencies"]
    return row["resolved_commit"]


def test_a_pinned_commit_installs_beside_case_colliding_refs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The reporter's case: a non-tip commit installs; frozen and audit agree."""
    env, project, shas, _origin = _world(tmp_path)
    _declare(project, shas["pinned"])

    installed = _apm(apm_binary_path, project, env, "install")

    output = installed.stdout + installed.stderr
    assert installed.returncode == 0, output
    assert "network access" not in output
    skill = project / ".claude" / "skills" / "orca-cli" / "SKILL.md"
    assert skill.read_text(encoding="ascii").endswith("pinned\n")
    assert _locked_commit(project) == shas["pinned"]
    lock = (project / "apm.lock.yaml").read_bytes()
    for args in (("install", "--frozen"), ("audit", "--ci")):
        result = _apm(apm_binary_path, project, env, *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
        assert (project / "apm.lock.yaml").read_bytes() == lock


def test_each_case_spelling_installs_its_own_commit(tmp_path: Path, apm_binary_path: Path) -> None:
    """C2: nwparker/ux-2 then nwparker/UX-2 each install their own content, no aliasing."""
    env, project, shas, _origin = _world(tmp_path)
    skill = project / ".claude" / "skills" / "orca-cli" / "SKILL.md"

    for ref, label in (("nwparker/ux-2", "lower"), ("nwparker/UX-2", "upper")):
        _declare(project, ref)
        installed = _apm(apm_binary_path, project, env, "install")
        assert installed.returncode == 0, f"{ref}: {installed.stdout}{installed.stderr}"
        assert skill.read_text(encoding="ascii").endswith(f"{label}\n"), ref
        assert _locked_commit(project) == shas[label], ref
        frozen = _apm(apm_binary_path, project, env, "install", "--frozen")
        assert frozen.returncode == 0, f"{ref}: {frozen.stdout}{frozen.stderr}"


def test_a_ref_that_matches_only_in_case_is_refused(tmp_path: Path, apm_binary_path: Path) -> None:
    """S3: nwparker/Ux-2 names neither ref; nothing is written."""
    env, project, _shas, _origin = _world(tmp_path)
    _declare(project, "nwparker/Ux-2")

    refused = _apm(apm_binary_path, project, env, "install")

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    assert not (project / "apm.lock.yaml").exists()
    assert not (project / ".claude" / "skills" / "orca-cli").exists()


@pytest.mark.parametrize(
    ("refs", "ref", "named"),
    [
        (
            {"refs/heads/UX-2": "upper", "refs/heads/ux-2": "lower"},
            "Ux-2",
            ("refs/heads/UX-2", "refs/heads/ux-2"),
        ),
        (
            {"refs/heads/rel/X": "upper", "refs/tags/rel/x": "lower"},
            "REL/x",
            ("refs/heads/rel/X", "refs/tags/rel/x"),
        ),
    ],
    ids=["S3-branches", "S4-branch-and-tag"],
)
def test_a_case_only_match_is_refused_naming_each_ref_once(
    tmp_path: Path, apm_binary_path: Path, refs: dict, ref: str, named: tuple
) -> None:
    """S3/S4: the refusal names every ref that differs only in case, exactly once."""
    env, project, shas, origin = _world(tmp_path)
    _set_refs(
        origin,
        {"refs/heads/main": shas["base"], **{n: shas[label] for n, label in refs.items()}},
    )
    _declare(project, ref)

    refused = _apm(apm_binary_path, project, env, "install")

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    for name in named:
        assert output.count(name) == 1, output
    assert "differ only in letter case" in output, output
    assert not (project / "apm.lock.yaml").exists()


def test_two_hundred_colliding_pairs_cost_one_reachability_fetch(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Cost (Gate C): 200 case pairs and a non-tip pin admit with exactly one fetch."""
    env, project, shas, origin = _world(tmp_path)
    refs = {"refs/heads/main": shas["base"], "refs/heads/keep": shas["upper"]}
    for i in range(200):
        refs[f"refs/heads/feature/x{i}-UX"] = shas["base"] if i % 2 else shas["lower"]
        refs[f"refs/heads/feature/x{i}-ux"] = shas["base"]
    _set_refs(origin, refs)
    _declare(project, shas["pinned"])
    trace = tmp_path / "git-trace.log"

    installed = _apm(apm_binary_path, project, {**env, "GIT_TRACE": str(trace)}, "install")

    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert _locked_commit(project) == shas["pinned"]
    fetches = [
        line
        for line in trace.read_text(encoding="utf-8", errors="replace").splitlines()
        if "built-in: git fetch" in line
    ]
    assert len(fetches) == 1, fetches
    assert "--stdin" in fetches[0] and "--no-tags" in fetches[0], fetches
