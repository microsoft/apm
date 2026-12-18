"""Real-binary contract for #3732: compilation-target policy judges the
canonical target set in ``apm audit`` and ``apm install``.

Every manifest spelling (plural ``targets:``, CSV ``target:``, the ``vscode``
alias, legacy ``targets: [all]``) is projected to the profiles install
deploys before it meets ``compilation.target.allow``. Audit therefore agrees
with the install gate instead of reading only the singular key.

Policy reaches ``install`` the way the Govern contract does: an ADO-shaped
origin, a leaf served at its repository's remote meaning by a scripted HTTPS
proxy that ``extends`` a strict local policy, and ``apm policy status``
warming the cache. Audit reads the same strict file with ``--policy``. No
network is used.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.remote_policy_leaf import remote_policy_leaf

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_e2e_mode,
    pytest.mark.requires_apm_binary,
]

_POLICY_SOURCE = "dev.azure.com/contoso/apm/apm-policy"
_POLICY_REMOTE = "https://dev.azure.com/contoso/project/_git/compilation-target"
_POLICY_DIAGNOSTIC = f"Policy: org:{_POLICY_SOURCE} (cached"
_STRICT = PurePosixPath(".apm-policy") / "strict.yml"
_AUDIT = (
    "audit",
    "--ci",
    "--no-fail-fast",
    "--no-drift",
    "--format",
    "json",
    "--policy",
    _STRICT.as_posix(),
)
_INSTRUCTION = "---\napplyTo: '**'\ndescription: compilation-target contract\n---\n# rule\n"
_ECHO_MCP = {
    "name": "local-echo",
    "registry": False,
    "transport": "stdio",
    "command": "echo",
    "args": ["hi"],
}


def _git(args: tuple[str, ...], *, cwd: Path, env: dict[str, str]) -> None:
    subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=True, timeout=30)


def _project(root: Path, name: str, declaration: dict, env: dict[str, str], **extra) -> Path:
    project = root / name
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / ".apm" / "instructions" / "rule.instructions.md").write_text(_INSTRUCTION)
    dump_yaml({"name": name, "version": "1.0.0", **declaration, **extra}, project / "apm.yml")
    _git(("git", "init", "--initial-branch=main"), cwd=project, env=env)
    _git(("git", "remote", "add", "origin", _POLICY_REMOTE), cwd=project, env=env)
    strict = project.joinpath(*_STRICT.parts)
    strict.parent.mkdir()
    dump_yaml(
        {
            "name": "compilation-target-contract",
            "version": "1",
            "enforcement": "block",
            "fetch_failure": "block",
            "compilation": {"target": {"allow": ["claude", "copilot"]}},
        },
        strict,
    )
    # The leaf is R's remote, never a local file at R (#6475).
    dump_yaml(
        {"name": "compilation-target-leaf", "extends": _STRICT.as_posix()}, _remote_leaf(project)
    )
    return project


def _remote_leaf(project: Path) -> Path:
    return project.parent / f"{project.name}-remote-policy.yml"


def _run(
    runner: ApmLifecycleRunner,
    args: tuple[str, ...],
    *,
    cwd: Path,
    env: dict[str, str],
    scenario_id: str,
    expected: int,
) -> CommandResult:
    result = runner.run(args, scenario_id=scenario_id, cwd=cwd, env=env)
    assert result.returncode == expected, (
        f"{scenario_id}: expected exit {expected}, got {result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )
    return result


def _compilation_target(runner, project: Path, env, tag: str, expected: int) -> dict:
    manifest_before = (project / "apm.yml").read_bytes()
    audit = _run(
        runner, _AUDIT, cwd=project, env=env, scenario_id=f"{tag}-audit", expected=expected
    )
    payload = json.loads(audit.stdout)
    assert payload["policy"]["enforced"] is True, payload["policy"]
    assert (project / "apm.yml").read_bytes() == manifest_before
    checks = {check["name"]: check for check in payload["checks"]}
    return checks["compilation-target"]


def _install(runner, project: Path, env, tag: str, expected: int) -> CommandResult:
    tls = project.parent / f"{project.name}-remote-tls"
    with remote_policy_leaf(_POLICY_SOURCE, _remote_leaf(project), tls, env) as (remote_env, _):
        _run(
            runner,
            (
                "policy",
                "status",
                "--policy-source",
                _POLICY_SOURCE,
                "--json",
                "--check",
                "--no-cache",
            ),
            cwd=project,
            env=remote_env,
            scenario_id=f"{tag}-warm-policy",
            expected=0,
        )
        result = _run(
            runner,
            ("install", "--parallel-downloads", "0"),
            cwd=project,
            env=remote_env,
            scenario_id=f"{tag}-install",
            expected=expected,
        )
    assert _POLICY_DIAGNOSTIC in result.stdout + result.stderr
    return result


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    root = tmp_path_factory.mktemp("compilation-target")
    isolated = IsolatedApmEnvironment.create(root / "isolated", base_env=dict(os.environ))
    return isolated, isolated.subprocess_env()


def _runner(apm_binary_path: Path) -> ApmLifecycleRunner:
    return ApmLifecycleRunner(
        (str(apm_binary_path),), timeout_seconds=120, scenario_timeout_seconds=600
    )


@pytest.mark.parametrize(
    ("tag", "declaration", "passed"),
    [
        pytest.param("plural-violation", {"targets": ["claude", "cursor"]}, False, id="L1"),
        pytest.param("csv-compliant", {"target": "claude,copilot"}, True, id="L2"),
        pytest.param("alias-compliant", {"target": "vscode"}, True, id="L3"),
        pytest.param("legacy-all", {"targets": ["all"]}, True, id="L4"),
    ],
)
def test_audit_judges_the_canonical_declared_targets(
    harness, apm_binary_path, tag, declaration, passed
):
    isolated, env = harness
    runner = _runner(apm_binary_path)
    project = _project(isolated.work_root, tag, declaration, env)

    check = _compilation_target(runner, project, env, tag, expected=0 if passed else 1)

    assert check["passed"] is passed, check
    if not passed:
        assert "cursor" in check["message"], check
    assert not (project / "apm.lock.yaml").exists()


@pytest.mark.req("req-pl-002")
def test_install_blocks_a_noncompliant_plural_declaration_before_writing(harness, apm_binary_path):
    isolated, env = harness
    runner = _runner(apm_binary_path)
    project = _project(isolated.work_root, "plural-install", {"targets": ["claude", "cursor"]}, env)

    result = _install(runner, project, env, "L5", expected=1)

    assert "compilation target" in (result.stdout + result.stderr).lower()
    assert not (project / "apm.lock.yaml").exists()
    for root in (".claude", ".cursor", ".github"):
        written = [p for p in (project / root).rglob("*") if p.is_file()]
        assert written == [], written


def test_vscode_alias_complies_and_uses_the_copilot_mcp_destination(harness, apm_binary_path):
    isolated, env = harness
    runner = _runner(apm_binary_path)
    project = _project(
        isolated.work_root,
        "alias-install",
        {"targets": ["vscode"]},
        env,
        dependencies={"mcp": [_ECHO_MCP]},
    )

    _install(runner, project, env, "L3-install", expected=0)

    # ``vscode`` is a deprecated alias of ``copilot``: same .mcp.json destination.
    assert (project / ".mcp.json").is_file()
    assert not (project / ".vscode" / "mcp.json").exists()
    assert not (project / ".github" / "mcp.json").exists()
    assert _compilation_target(runner, project, env, "L3-after", expected=0)["passed"] is True


@pytest.mark.promise("P-OWN-effective-install-target-selection")
@pytest.mark.parametrize(
    ("ci", "argv"),
    [(False, ()), (True, ()), (False, ("--target", "claude")), (True, ("--target", "claude"))],
    ids=["local", "ci", "stated-target", "ci-stated-target"],
)
def test_install_judges_auto_detected_targets_against_the_allow_list(
    tmp_path: Path, harness, apm_binary_path: Path, ci: bool, argv: tuple[str, ...]
) -> None:
    """Regression trap (#6616 review, policy_target_check:59): a fresh checkout with no lock,
    no ``targets:`` and an untracked ``.claude/`` (a CI runner) auto-detects claude.
    A block policy allowing only cursor judges that detected target exactly like a
    declared one, so install refuses before any write."""
    _isolated, env = harness
    project = tmp_path / "fresh"
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / ".apm" / "instructions" / "rule.instructions.md").write_text(_INSTRUCTION)
    dump_yaml({"name": "fresh", "version": "1.0.0"}, project / "apm.yml")
    (project / ".claude").mkdir()
    _git(("git", "init", "--initial-branch=main"), cwd=project, env=env)
    policy = tmp_path / "cursor-only.yml"
    dump_yaml(
        {
            "name": "cursor-only",
            "version": "1",
            "enforcement": "block",
            "compilation": {"target": {"allow": ["cursor"]}},
        },
        policy,
    )
    run_env = {**env, "APM_POLICY_SOURCE": str(policy)}
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    run_env = {k: v for k, v in run_env.items() if k not in CI_ENV_VARS}
    if ci:
        run_env["CI"] = "true"

    result = _runner(apm_binary_path).run(
        ("install", "--parallel-downloads", "0", *argv),
        scenario_id="auto-detected-target-install",
        cwd=project,
        env=run_env,
    )

    output = result.stdout + result.stderr
    flat = " ".join(output.split())  # whitespace-tolerant: Rich may wrap the line
    if ci and not argv:
        # D3 (QL, targets.md:71-74): CI detects no personal harness and the inferred team
        # is empty, so nothing deploys and no lock is written; the share hint names .claude.
        assert result.returncode == 0, output
        assert "claude stays yours" in flat, output
        # Only the informational team line is CI noise; the share hint above is not.
        assert "Team harnesses inferred" not in flat, output
        # A CI clone keeps no per-clone state: the hint is printed, never claimed (Law C).
        assert not (project / ".git" / "apm").exists(), output
        assert sorted(p.name for p in (project / ".claude").iterdir()) == [], output
        assert not (project / ".cursor").exists(), output
        assert not (project / "apm.lock.yaml").exists(), output
        return
    assert result.returncode == 1, output
    assert "Policy violation: compilation-target" in flat, output
    assert "Target(s) ['claude'] not in allowed list ['cursor']" in flat, output
    assert sorted(p.name for p in (project / ".claude").iterdir()) == [], output
    assert not (project / "apm.lock.yaml").exists(), output


@pytest.mark.promise("P-OWN-effective-install-target-selection")
@pytest.mark.parametrize("world", ["declared-empty", "committed-lock"])
def test_a_refused_personal_harness_with_no_team_refuses_on_every_run(
    tmp_path: Path, harness, apm_binary_path: Path, world: str
) -> None:
    """D2 (QL ruling 2): with nothing team to install (apm.yml ``targets: []``, or an
    inferred team that a committed lock records as empty) and every detected harness
    refused by a block policy, install refuses rc 1 before any write, on a later run
    too; withholding with rc 0 applies only while a team set is installed."""
    _isolated, env = harness
    project = tmp_path / "later"
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / ".apm" / "instructions" / "rule.instructions.md").write_text(_INSTRUCTION)
    manifest = {"name": "later", "version": "1.0.0"}
    if world == "declared-empty":
        manifest["targets"] = []
    dump_yaml(manifest, project / "apm.yml")
    _git(("git", "init", "--initial-branch=main"), cwd=project, env=env)
    lock = project / "apm.lock.yaml"
    if world == "committed-lock":
        lock.write_text("lockfile_version: '4'\ndependencies: []\n", encoding="utf-8")
        _git(("git", "add", "apm.yml", "apm.lock.yaml"), cwd=project, env=env)
        _git(
            ("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "team"),
            cwd=project,
            env=env,
        )
    (project / ".claude").mkdir()
    before = lock.read_bytes() if lock.exists() else None
    policy = tmp_path / "cursor-only.yml"
    dump_yaml(
        {
            "name": "cursor-only",
            "version": "1",
            "enforcement": "block",
            "compilation": {"target": {"allow": ["cursor"]}},
        },
        policy,
    )
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    run_env = {k: v for k, v in env.items() if k not in CI_ENV_VARS}
    run_env["APM_POLICY_SOURCE"] = str(policy)

    result = _runner(apm_binary_path).run(
        ("install", "--parallel-downloads", "0"),
        scenario_id=f"no-team-refused-{world}",
        cwd=project,
        env=run_env,
    )

    output = result.stdout + result.stderr
    flat = " ".join(output.split())
    assert result.returncode == 1, output
    assert "Policy violation: compilation-target" in flat, output
    assert "Not deploying personal harness" not in flat, output
    assert sorted(p.name for p in (project / ".claude").iterdir()) == [], output
    assert (lock.read_bytes() if lock.exists() else None) == before, output


@pytest.mark.promise("P-OWN-effective-install-target-selection")
@pytest.mark.parametrize("ci", [False, True], ids=["dev", "ci"])
def test_outside_git_auto_detect_deploys_as_released(
    tmp_path: Path, harness, apm_binary_path: Path, ci: bool
) -> None:
    """Outside a git checkout there is no team model (targets.md:69-71): the released
    auto-detect stands, CI or not. A fresh folder with .claude/ and no lock deploys the
    local content to claude and writes the lock (v0.42.0 behaviour, Daniel A)."""
    _isolated, env = harness
    project = tmp_path / "loose"
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / ".apm" / "instructions" / "rule.instructions.md").write_text(_INSTRUCTION)
    dump_yaml({"name": "loose", "version": "1.0.0"}, project / "apm.yml")
    (project / ".claude").mkdir()
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    run_env = {k: v for k, v in env.items() if k not in CI_ENV_VARS}
    if ci:
        run_env["CI"] = "true"

    result = _runner(apm_binary_path).run(
        ("install", "--parallel-downloads", "0"),
        scenario_id="outside-git-auto-detect",
        cwd=project,
        env=run_env,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert not (project / ".git").exists(), output
    assert [p.name for p in (project / ".claude" / "rules").iterdir()] == ["rule.md"], output
    assert (project / "apm.lock.yaml").is_file(), output


@pytest.mark.promise("P-OWN-effective-install-target-selection")
@pytest.mark.parametrize(
    ("declared", "stated", "refused"),
    [("claude", "copilot", True), ("copilot", "claude", False)],
    ids=["stated-lacks-enforced", "stated-holds-enforced"],
)
def test_outside_git_enforce_judges_the_stated_target_as_released(
    tmp_path: Path, harness, apm_binary_path: Path, declared: str, stated: str, refused: bool
) -> None:
    """Outside a git checkout there are no personal harnesses, so a --target outside the
    declared team is what deploys: enforce judges it, as v0.42.0 did (Daniel A), never the
    unused manifest selection. enforce: claude refuses --target copilot and passes
    --target claude, whatever apm.yml declares."""
    _isolated, env = harness
    project = tmp_path / "loose"
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / ".apm" / "instructions" / "rule.instructions.md").write_text(_INSTRUCTION)
    dump_yaml({"name": "loose", "version": "1.0.0", "targets": [declared]}, project / "apm.yml")
    policy = tmp_path / "enforce-claude.yml"
    dump_yaml(
        {
            "name": "enforce-claude",
            "version": "1",
            "enforcement": "block",
            "compilation": {"target": {"enforce": "claude"}},
        },
        policy,
    )
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    run_env = {k: v for k, v in env.items() if k not in CI_ENV_VARS}
    run_env["APM_POLICY_SOURCE"] = str(policy)

    result = _runner(apm_binary_path).run(
        ("install", "--target", stated, "--parallel-downloads", "0"),
        scenario_id=f"outside-git-enforce-{stated}",
        cwd=project,
        env=run_env,
    )

    output = result.stdout + result.stderr
    flat = " ".join(output.split())
    assert not (project / ".git").exists(), output
    if refused:
        assert result.returncode == 1, output
        assert "Enforced target 'claude'" in flat, output
        assert "(source: --target flag)" in flat, output
        assert "apm targets add" not in flat, output
        assert not (project / ".github").exists(), output
        assert not (project / "apm.lock.yaml").exists(), output
        # The printed remedy is the run's selection plus the enforced harness; run as
        # printed, it converges (the refused flag itself never can).
        printed = re.findall(r"'(apm install --target [^']+)'", flat)
        assert printed, output
        fixed = _runner(apm_binary_path).run(
            (*shlex.split(printed[0])[1:], "--parallel-downloads", "0"),
            scenario_id="outside-git-enforce-remedy",
            cwd=project,
            env=run_env,
        )
        assert fixed.returncode == 0, fixed.stdout + fixed.stderr
        rules = project / ".claude" / "rules"
        assert [p.name for p in rules.iterdir()] == ["rule.md"], fixed.stdout + fixed.stderr
        return
    assert result.returncode == 0, output
    assert [p.name for p in (project / ".claude" / "rules").iterdir()] == ["rule.md"], output


@pytest.mark.promise("P-OWN-effective-install-target-selection")
@pytest.mark.parametrize(
    ("in_git", "stated", "refused"),
    [
        (True, False, True),
        (True, True, False),
        (False, False, True),
        (False, True, True),
    ],
    ids=["git-declared", "git-stated", "no-git-declared", "no-git-stated"],
)
def test_enforce_across_the_git_checkout_axis(
    tmp_path: Path, harness, apm_binary_path: Path, in_git: bool, stated: bool, refused: bool
) -> None:
    """{in git, outside git} x {declared, --target} under enforce: claude (QL T3 class).
    A declared copilot team lacks claude, so a plain install refuses in or out of git and
    names `apm targets add claude`. In git a --target outside the team is a personal
    harness, judged by allow only (Option B); outside git nothing is personal, so the
    stated copilot is judged and refused, naming `apm install --target copilot,claude`.
    Every printed remedy runs as printed and the next install converges."""
    _isolated, env = harness
    project = tmp_path / "axis"
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / ".apm" / "instructions" / "rule.instructions.md").write_text(_INSTRUCTION)
    declared = "claude" if stated else "copilot"
    dump_yaml({"name": "axis", "version": "1.0.0", "targets": [declared]}, project / "apm.yml")
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    run_env = {k: v for k, v in env.items() if k not in CI_ENV_VARS}
    if in_git:
        _git(("git", "init", "--initial-branch=main"), cwd=project, env=run_env)
    policy = tmp_path / "enforce-claude.yml"
    dump_yaml(
        {
            "name": "enforce-claude",
            "version": "1",
            "enforcement": "block",
            "compilation": {"target": {"enforce": "claude"}},
        },
        policy,
    )
    run_env["APM_POLICY_SOURCE"] = str(policy)
    install = ("install", *(("--target", "copilot") if stated else ()), "--parallel-downloads", "0")
    runner = _runner(apm_binary_path)

    result = runner.run(install, scenario_id="axis", cwd=project, env=run_env)

    output = result.stdout + result.stderr
    flat = " ".join(output.split())
    assert (project / ".git").exists() is in_git, output
    if not refused:
        assert result.returncode == 0, output
        assert "Enforced target" not in flat, output
        return
    assert result.returncode == 1, output
    assert "Enforced target 'claude'" in flat, output
    assert not (project / "apm.lock.yaml").exists(), output
    printed = re.findall(r"Run '(apm [^']+)'", flat)
    assert printed, output
    want = "apm install --target copilot,claude" if stated else "apm targets add claude"
    assert printed[0] == want, output
    fixed = runner.run(
        tuple(shlex.split(printed[0])[1:]), scenario_id="axis-remedy", cwd=project, env=run_env
    )
    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    again = runner.run(
        install if not stated else tuple(shlex.split(printed[0])[1:]),
        scenario_id="axis-converged",
        cwd=project,
        env=run_env,
    )
    assert again.returncode == 0, again.stdout + again.stderr
    assert (project / ".claude" / "rules" / "rule.md").is_file(), again.stdout + again.stderr
