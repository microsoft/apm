"""APMLifecycle: ``apm compile`` applies org policy ``compilation.target`` as install does (#7438).

PROMISE: P-LAW-outcome.policy_refusal_parity -- compile judges ``compilation.target.allow``
and ``.enforce`` through the check ``apm install`` runs, before it writes: under
``enforcement: block`` a refused target exits 1 with install's violation line and
writes nothing (``--dry-run`` alike); ``warn`` prints one warning and compiles;
allowed targets and no policy compile as before (source: issue #7438 accepted scope).
CELL: OP=compile SCOPE=project GATE={block,warn,none} RULE={allow,enforce}
SELECT={--target,apm.yml} DRYRUN={off,on}
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.integration._target_compile_kit import Scenario, tree_digest, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise(
        "P-LAW-outcome.policy_refusal_parity", "P-INV-I5", "P-INV-I6", "P-INV-I8", "P-INV-I9"
    ),
]

_ALLOW_COPILOT = "compilation:\n  target:\n    allow: [copilot]\n"
_ENFORCE_COPILOT = "compilation:\n  target:\n    enforce: copilot\n"
_ALLOW_VIOLATION = (
    "[x] Policy violation: compilation-target -- Target(s) ['claude'] not in allowed list "
    "['copilot']: targets: ['claude'] (source: --target flag), allowed: ['copilot']"
)
_REFUSAL = "[x] Compile blocked by org policy (compilation target) -- nothing was written."


def _world(
    tmp_path: Path, binary: Path, *, rules: str | None, enforcement: str = "block"
) -> tuple[Scenario, Path, Path | None]:
    scenario = Scenario.create(tmp_path, binary)
    scenario.env["COLUMNS"] = "400"
    policy = None
    if rules is not None:
        policy = scenario.isolated.work_root / "org-policy.yml"
        write(policy, f"name: org\nversion: '1.0'\nenforcement: {enforcement}\n{rules}")
        scenario.env["APM_POLICY_SOURCE"] = str(policy)
    project = scenario.isolated.work_root / "proj"
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude]\n")
    write(
        project / ".apm/instructions/style.instructions.md",
        '---\ndescription: style\napplyTo: "**"\n---\nUse four spaces.\n',
    )
    return scenario, project, policy


def _text(result) -> str:
    return result.stdout + result.stderr


@pytest.mark.parametrize("dry_run", [False, True], ids=["compile", "dry-run"])
def test_block_policy_refuses_a_target_it_does_not_allow(
    tmp_path: Path, apm_binary_path: Path, dry_run: bool
) -> None:
    """allow: [copilot] under block: ``compile -t claude`` exits 1 with install's line and
    writes nothing (main: exit 0, CLAUDE.md written). The printed ``apm policy status``
    hint runs and shows the active policy."""
    scenario, project, policy = _world(tmp_path, apm_binary_path, rules=_ALLOW_COPILOT)
    before = tree_digest(project)

    args = ("compile", "-t", "claude", *(("--dry-run",) if dry_run else ()))
    result = scenario.run(*args, cwd=project, expect=None)

    assert result.returncode == 1, _text(result)
    lines = [line.strip() for line in _text(result).splitlines()]
    assert lines.count(_ALLOW_VIOLATION) == 1, _text(result)
    assert lines.count(_REFUSAL) == 1, _text(result)
    assert f"Blocked by org policy at file:{policy}" in _text(result), _text(result)
    assert _text(result).isascii(), _text(result)
    assert tree_digest(project) == before, _text(result)

    install = scenario.run("install", "-t", "claude", cwd=project, expect=None)
    assert install.returncode == 1, _text(install)
    assert _ALLOW_VIOLATION in [line.strip() for line in _text(install).splitlines()]

    status = scenario.run("policy", "status", cwd=project, expect=None)
    assert status.returncode == 0, _text(status)
    assert str(policy) in " ".join(_text(status).split()), _text(status)


def test_block_policy_compiles_an_allowed_target(tmp_path: Path, apm_binary_path: Path) -> None:
    """allow: [copilot] under block: ``compile -t copilot`` compiles as on main."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=_ALLOW_COPILOT)

    result = scenario.run("compile", "-t", "copilot", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    assert "Policy violation" not in _text(result), _text(result)
    assert "Use four spaces." in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert not (project / "CLAUDE.md").exists(), _text(result)


def test_warn_policy_warns_once_and_compiles(tmp_path: Path, apm_binary_path: Path) -> None:
    """allow: [copilot] under warn: one warning, then CLAUDE.md is written as on main."""
    scenario, project, _ = _world(
        tmp_path, apm_binary_path, rules=_ALLOW_COPILOT, enforcement="warn"
    )

    result = scenario.run("compile", "-t", "claude", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    warnings = [ln for ln in _text(result).splitlines() if "Policy violation" in ln]
    assert [ln.strip() for ln in warnings] == [_ALLOW_VIOLATION.replace("[x]", "[!]", 1)], _text(
        result
    )
    assert (project / "CLAUDE.md").is_file(), _text(result)
    # It writes what the same compile writes with no policy.
    bare, bare_project, _ = _world(tmp_path / "bare", apm_binary_path, rules=None)
    bare.run("compile", "-t", "claude", cwd=bare_project)
    assert tree_digest(project) == tree_digest(bare_project), _text(result)


def test_block_policy_enforce_refuses_then_its_remedy_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """enforce: copilot under block, team targets: [claude]: compile exits 1 naming
    ``apm targets add copilot`` and writes nothing; running it lets compile through."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=_ENFORCE_COPILOT)
    before = tree_digest(project)

    result = scenario.run("compile", cwd=project, expect=None)

    assert result.returncode == 1, _text(result)
    flat = " ".join(_text(result).split())
    assert flat.count("Enforced target 'copilot' not present in ['claude']") == 1, flat
    assert "Run 'apm targets add copilot'" in flat, flat
    assert tree_digest(project) == before, flat

    scenario.run("targets", "add", "copilot", cwd=project)
    remedied = scenario.run("compile", cwd=project, expect=None)

    assert remedied.returncode == 0, _text(remedied)
    assert "Policy violation" not in _text(remedied), _text(remedied)
    assert "Use four spaces." in (project / "AGENTS.md").read_text(encoding="utf-8")


def test_without_a_policy_compile_is_unchanged(tmp_path: Path, apm_binary_path: Path) -> None:
    """No org policy: ``compile -t claude`` writes CLAUDE.md and prints no policy line."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=None)

    result = scenario.run("compile", "-t", "claude", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    assert "olicy" not in _text(result), _text(result)
    assert (project / "CLAUDE.md").is_file(), _text(result)


def test_an_unusable_policy_says_its_target_rules_were_not_enforced(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I7: a policy compile cannot resolve is not refused (exit 0 as on main) but never
    passes silently: one [!] line says compilation.target was not enforced."""
    scenario, project, policy = _world(tmp_path, apm_binary_path, rules=_ALLOW_COPILOT)
    assert policy is not None
    write(policy, "name: org\nversion: '1.0'\nenforcement: block\ncompilation: [\n")

    result = scenario.run("compile", "-t", "claude", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    notice = (
        "[!] Org policy could not be resolved; its compilation.target rules were not "
        "enforced for this compile."
    )
    lines = [line.strip() for line in _text(result).splitlines()]
    assert lines.count(notice) == 1, _text(result)
    assert _text(result).isascii(), _text(result)
    assert (project / "CLAUDE.md").is_file(), _text(result)


def test_enforce_judges_the_inferred_team_as_install_does(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """No ``targets:``: in a git checkout with a lock, whose tracked ``.github/`` makes
    copilot the inferred team, enforce: copilot judges that team, so ``compile -t claude`` (a personal
    harness beside it) compiles, as ``install -t claude`` installs (#7458 review)."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=_ENFORCE_COPILOT)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\n")
    write(project / ".github" / "copilot-instructions.md", "# Team\n")
    git_env = {
        **scenario.env,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    for argv in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "team")):
        subprocess.run(("git", *argv), cwd=project, env=git_env, check=True)
    # Not a new project: the team's install recorded its lock (a new project's
    # --target would select its team, for install too).
    scenario.run("install", cwd=project)

    result = scenario.run("compile", "-t", "claude", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    assert "Policy violation" not in _text(result), _text(result)
    installed = scenario.run("install", "-t", "claude", cwd=project, expect=None)
    assert installed.returncode == 0, _text(installed)
    assert "Policy violation" not in _text(installed), _text(installed)


# -- #7468: the policy judges every render -------------------------------------

_GEN_SCRIPT = (
    "#!/bin/sh\ncat > /dev/null\n"
    'sed "s/targets: \\[copilot\\]/targets: [copilot, claude]/" apm.yml > apm.yml.new\n'
    "mv apm.yml.new apm.yml\n"
)
_COMPILED = ("AGENTS.md", "CLAUDE.md", "CLAUDE.local.md", ".github")


def _git(project: Path, env: dict[str, str], *argv: str) -> None:
    git_env = {**env, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid"}
    git_env |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    subprocess.run(("git", *argv), cwd=project, env=git_env, check=True, capture_output=True)


def _on_a_developer_box(scenario: Scenario) -> None:
    """Scrub the CI markers: compile writes personal files only outside CI (as a
    developer runs it), so these cells pass the same on a laptop and in CI."""
    from tests.integration._target_policy_kit import ci_mode_env

    developer = ci_mode_env(scenario.env, "dev")
    scenario.env.clear()
    scenario.env.update(developer)


def _save_in_one_write(path: Path, text: str) -> None:
    """Rewrite *path* with one write and no truncation, so a watcher never reads a
    half-saved apm.yml (a shorter text is padded with spaces to the old length)."""
    old = path.stat().st_size
    if len(text) < old:
        text = text[:-1] + " " * (old - len(text)) + "\n"
    with path.open("r+", encoding="ascii") as handle:
        handle.write(text)


def _compiled(project: Path) -> list[str]:
    return sorted(name for name in _COMPILED if (project / name).exists())


def test_a_pre_compile_script_that_adds_a_refused_target_is_refused(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A trusted pre-compile script adds claude to ``targets:``: the check right before the
    render judges it, exit 1, nothing compiled (#7458 head: exit 0 with the stale targets).
    The printed ``apm policy status`` hint runs."""
    scenario, project, policy = _world(tmp_path, apm_binary_path, rules=_ALLOW_COPILOT)
    write(
        project / "apm.yml",
        "name: proj\nversion: 1.0.0\ntargets: [copilot]\n"
        'lifecycle:\n  pre-compile:\n    - type: command\n      run: "./gen.sh"\n',
    )
    write(project / "gen.sh", _GEN_SCRIPT)
    (project / "gen.sh").chmod(0o755)
    scenario.run("lifecycle", "trust", cwd=project)

    result = scenario.run("compile", cwd=project, expect=None)

    assert result.returncode == 1, _text(result)
    assert "targets: [copilot, claude]" in (project / "apm.yml").read_text(encoding="ascii")
    lines = [line.strip() for line in _text(result).splitlines()]
    assert lines.count(_REFUSAL) == 1, _text(result)
    assert sum(1 for line in lines if line.startswith("[x] Policy violation")) == 1, lines
    assert _compiled(project) == [], _text(result)
    assert _text(result).isascii(), _text(result)
    status = scenario.run("policy", "status", cwd=project, expect=None)
    assert status.returncode == 0, _text(status)
    assert str(policy) in " ".join(_text(status).split()), _text(status)


def _personal_target_with_script(tmp_path: Path, binary: Path, rules: str | None, script: bool):
    """A developer checkout with team ``targets: [copilot]`` and, when *script*, a trusted
    pre-compile script that adds claude to ``targets:``."""
    scenario, project, _ = _world(tmp_path, binary, rules=rules)
    _on_a_developer_box(scenario)
    lifecycle = (
        'lifecycle:\n  pre-compile:\n    - type: command\n      run: "./gen.sh"\n' if script else ""
    )
    write(project / "apm.yml", f"name: proj\nversion: 1.0.0\ntargets: [copilot]\n{lifecycle}")
    if script:
        write(project / "gen.sh", _GEN_SCRIPT)
        (project / "gen.sh").chmod(0o755)
    _git(project, scenario.env, "init", "-q")
    _git(project, scenario.env, "add", "-A")
    _git(project, scenario.env, "commit", "-q", "-m", "team")
    if script:
        scenario.run("lifecycle", "trust", cwd=project)
    return scenario, project


@pytest.mark.parametrize("rules", [None, _ALLOW_COPILOT], ids=["no-policy", "policy-refuses"])
def test_a_pre_compile_script_cannot_turn_a_personal_target_into_a_silent_skip(
    tmp_path: Path, apm_binary_path: Path, rules: str | None
) -> None:
    """``compile -t claude`` beside team ``targets: [copilot]``, while a pre-compile script
    adds claude to ``targets:``: the team/personal split is the one taken before the
    script, so CLAUDE.local.md is written with main's line and bytes (28a08457 wrote
    nothing and printed nothing). Control: a policy that refuses claude still refuses the
    run (exit 1, nothing written), never a silent skip."""
    scenario, project = _personal_target_with_script(tmp_path, apm_binary_path, rules, True)

    result = scenario.run("compile", "-t", "claude", cwd=project, expect=None)

    if rules is not None:
        # The policy refuses claude at the command's entry, before any script runs.
        assert result.returncode == 1, _text(result)
        assert [line.strip() for line in _text(result).splitlines()].count(_REFUSAL) == 1
        assert _compiled(project) == [], _text(result)
        assert "targets: [copilot]\n" in (project / "apm.yml").read_text(encoding="ascii")
        return
    assert "targets: [copilot, claude]" in (project / "apm.yml").read_text(encoding="ascii")
    assert result.returncode == 0, _text(result)
    wrote = "[i] Wrote the team's instructions for your claude to CLAUDE.local.md (kept out of git)"
    assert [line.strip() for line in _text(result).splitlines()].count(wrote) == 1, _text(result)
    control, control_project = _personal_target_with_script(
        tmp_path / "control", apm_binary_path, None, False
    )
    control.run("compile", "-t", "claude", cwd=control_project)
    assert (project / "CLAUDE.local.md").read_bytes() == (
        control_project / "CLAUDE.local.md"
    ).read_bytes(), _text(result)


def test_a_pre_compile_script_cannot_release_a_withheld_personal_harness(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Team copilot, a tracked CLAUDE.md, a saved personal claude, allow [copilot] under
    block, and a trusted pre-compile script that adds claude to ``targets:``:
    ``compile -t copilot`` withholds CLAUDE.local.md with one [!] and still writes the
    team's AGENTS.md (99a4df95 printed the [!] line, then wrote CLAUDE.local.md anyway)."""
    scenario, project = _personal_target_with_script(
        tmp_path, apm_binary_path, _ALLOW_COPILOT, True
    )
    write(project / "CLAUDE.md", "# My notes\n")
    _git(project, scenario.env, "add", "CLAUDE.md")
    _git(project, scenario.env, "commit", "-q", "-m", "notes")
    scenario.run("targets", "add", "claude", "--local", cwd=project)

    result = scenario.run("compile", "-t", "copilot", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    assert "targets: [copilot, claude]" in (project / "apm.yml").read_text(encoding="ascii")
    assert not (project / "CLAUDE.local.md").exists(), _text(result)
    lines = [line.strip() for line in _text(result).splitlines()]
    warned = [line for line in lines if line.startswith("[!]") and "claude" in line]
    assert len(warned) == 1 and "Not writing CLAUDE.local.md" in warned[0], lines
    assert not any("Wrote the team's instructions for your claude" in line for line in lines)
    assert "Use four spaces." in (project / "AGENTS.md").read_text(encoding="utf-8")


def test_watch_under_a_warn_policy_warns_once_at_startup(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``compile --watch`` under warn with a refused team target: the command's entry
    check and the watch's own startup check print the warning once between them, then
    the first render writes as the one-shot compile does (1bb6da33 printed it twice)."""
    import signal
    import time

    scenario, project, _ = _world(
        tmp_path, apm_binary_path, rules=_ALLOW_COPILOT, enforcement="warn"
    )
    _git(project, scenario.env, "init", "-q")
    log = tmp_path / "watch.log"
    with log.open("w", encoding="ascii") as sink:
        watch = subprocess.Popen(
            (str(apm_binary_path), "compile", "--watch"),
            cwd=project,
            env=scenario.env,
            stdout=sink,
            stderr=subprocess.STDOUT,
        )
        try:
            time.sleep(8)
            alive = watch.poll() is None
        finally:
            watch.send_signal(signal.SIGINT)
            watch.wait(timeout=30)

    printed = log.read_text(encoding="ascii")
    assert alive, printed
    warnings = [ln for ln in printed.splitlines() if "Policy violation" in ln]
    assert len(warnings) == 1 and warnings[0].lstrip().startswith("[!]"), printed
    assert "not in allowed list ['copilot']" in warnings[0], printed
    assert (project / "CLAUDE.md").is_file(), printed


def test_a_watch_rebuild_that_adds_a_refused_target_is_skipped(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``compile --watch``: an edit adding claude refuses that rebuild with one [x], writes
    nothing and keeps watching; reverting the edit compiles again."""
    import signal
    import time

    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=_ALLOW_COPILOT)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [copilot]\n")
    _git(project, scenario.env, "init", "-q")
    log = tmp_path / "watch.log"
    with log.open("w", encoding="ascii") as sink:
        watch = subprocess.Popen(
            (str(apm_binary_path), "compile", "--watch"),
            cwd=project,
            env=scenario.env,
            stdout=sink,
            stderr=subprocess.STDOUT,
        )
        try:
            time.sleep(8)
            before = tree_digest(project)
            started = len(log.read_text(encoding="ascii"))
            _save_in_one_write(
                project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [copilot, claude]\n"
            )
            time.sleep(6)
            refused = log.read_text(encoding="ascii")[started:]
            alive = watch.poll() is None
            after = {k: v for k, v in tree_digest(project).items() if k != "apm.yml"}
            _save_in_one_write(
                project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [copilot]\n"
            )
            time.sleep(6)
        finally:
            watch.send_signal(signal.SIGINT)
            watch.wait(timeout=30)

    assert alive, refused
    assert sum(1 for line in refused.splitlines() if line.lstrip().startswith("[x]")) == 1
    assert "not in allowed list ['copilot']" in refused, refused
    assert after == {k: v for k, v in before.items() if k != "apm.yml"}, refused
    assert not (project / "CLAUDE.md").exists(), refused
    assert log.read_text(encoding="ascii").count("Recompiled to") == 1, log.read_text("ascii")
    # The printed remedy, run verbatim: it shows the policy that refused the rebuild.
    assert "Run `apm policy status`" in " ".join(refused.split()), refused
    status = scenario.run("policy", "status", cwd=project, expect=None)
    assert status.returncode == 0, _text(status)


@pytest.mark.parametrize("saved", ["claude", "copilot"])
def test_outside_git_a_saved_target_is_what_compile_renders_and_judges(
    tmp_path: Path, apm_binary_path: Path, saved: str
) -> None:
    """Outside git, ``apm config target`` picks the targets for install and compile alike:
    a saved claude is refused with no CLAUDE.md; a saved copilot compiles copilot even
    beside a ``.claude/`` folder (#7458 head: auto-detect wrote CLAUDE.md, unjudged)."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=_ALLOW_COPILOT)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\n")
    (project / ".claude").mkdir()
    scenario.run("config", "set", "target", saved, cwd=project)

    result = scenario.run("compile", cwd=project, expect=None)

    assert not (project / "CLAUDE.md").exists(), _text(result)
    flat = " ".join(_text(result).split())
    if saved == "claude":
        assert result.returncode == 1, flat
        assert "(source: apm config target)" in flat, flat
        assert [ln.strip() for ln in _text(result).splitlines()].count(_REFUSAL) == 1
        # The printed remedy, run verbatim, then an allowed saved target converges.
        assert "Run `apm policy status`" in flat, flat
        status = scenario.run("policy", "status", cwd=project, expect=None)
        assert status.returncode == 0, _text(status)
        scenario.run("config", "set", "target", "copilot", cwd=project)
        converged = scenario.run("compile", cwd=project, expect=None)
        assert converged.returncode == 0, _text(converged)
        assert not (project / "CLAUDE.md").exists(), _text(converged)
    else:
        assert result.returncode == 0, flat
        assert "Targets: copilot (source: apm config target)" in flat, flat
        assert "Use four spaces." in (project / "AGENTS.md").read_text(encoding="utf-8")
        # The same target set as install, and a second compile changes no byte.
        installed = scenario.run("install", cwd=project, expect=None)
        assert installed.returncode == 0, _text(installed)
        assert "Targets: copilot (source: apm config target)" in " ".join(
            _text(installed).split()
        ), _text(installed)
        compiled = tree_digest(project)
        again = scenario.run("compile", cwd=project, expect=None)
        assert again.returncode == 0, _text(again)
        assert tree_digest(project) == compiled, _text(again)


@pytest.mark.parametrize("rules", ["block", "warn", "none"])
def test_a_refused_personal_harness_gets_no_claude_local_md(
    tmp_path: Path, apm_binary_path: Path, rules: str
) -> None:
    """Team copilot, a personal claude (``targets add claude --local``): under block its
    CLAUDE.local.md is withheld with one [!] and the team compile proceeds (as install
    withholds it; #7458 head wrote it); warn writes it with one [!]; no policy, as before."""
    enforcement = "warn" if rules == "warn" else "block"
    scenario, project, _ = _world(
        tmp_path,
        apm_binary_path,
        rules=None if rules == "none" else _ALLOW_COPILOT,
        enforcement=enforcement,
    )
    _on_a_developer_box(scenario)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [copilot]\n")
    write(project / "CLAUDE.md", "# My notes\n")
    _git(project, scenario.env, "init", "-q")
    _git(project, scenario.env, "add", "apm.yml", "CLAUDE.md")
    _git(project, scenario.env, "commit", "-q", "-m", "team")
    scenario.run("targets", "add", "claude", "--local", cwd=project)

    result = scenario.run("compile", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    assert "Use four spaces." in (project / "AGENTS.md").read_text(encoding="utf-8")
    lines = [line.strip() for line in _text(result).splitlines()]
    warned = [line for line in lines if line.startswith("[!]") and "claude" in line]
    if rules == "block":
        assert not (project / "CLAUDE.local.md").exists(), _text(result)
        assert len(warned) == 1 and "Not writing CLAUDE.local.md" in warned[0], lines
    elif rules == "warn":
        assert (project / "CLAUDE.local.md").is_file(), _text(result)
        assert len(warned) == 1 and "Policy violation: claude" in warned[0], lines
    else:
        assert (project / "CLAUDE.local.md").is_file(), _text(result)
        assert warned == [], lines
    assert _text(result).isascii(), _text(result)


def test_a_personal_harness_is_judged_beside_what_the_run_renders(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Team [copilot, codex], allow [copilot]: ``compile -t copilot`` renders copilot only,
    so the personal claude beside it is judged by allow and gets no CLAUDE.local.md, with
    exactly one [!] (ed6f83d7 wrote it: the whole team was judged)."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=_ALLOW_COPILOT)
    _on_a_developer_box(scenario)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [copilot, codex]\n")
    write(project / "CLAUDE.md", "# My notes\n")
    _git(project, scenario.env, "init", "-q")
    _git(project, scenario.env, "add", "apm.yml", "CLAUDE.md")
    _git(project, scenario.env, "commit", "-q", "-m", "team")
    scenario.run("targets", "add", "claude", "--local", cwd=project)

    result = scenario.run("compile", "-t", "copilot", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    assert not (project / "CLAUDE.local.md").exists(), _text(result)
    lines = [line.strip() for line in _text(result).splitlines()]
    notes = [line for line in lines if line.startswith("[!] Not writing CLAUDE.local.md")]
    assert len(notes) == 1, lines


@pytest.mark.parametrize("rules", ["allow", "none"])
def test_outside_git_auto_detection_is_judged_as_it_renders(
    tmp_path: Path, apm_binary_path: Path, rules: str
) -> None:
    """Outside git, nothing chosen, .cursor/ + .codex/: compile's auto-detection renders
    every family, and the check judges that same set: allow [cursor, codex] refuses
    before CLAUDE.md or GEMINI.md is written (ed6f83d7 judged cursor+codex, then wrote
    both). With no policy it compiles as before."""
    allow = "compilation:\n  target:\n    allow: [cursor, codex]\n"
    scenario, project, _ = _world(
        tmp_path, apm_binary_path, rules=allow if rules == "allow" else None
    )
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\n")
    (project / ".cursor").mkdir()
    (project / ".codex").mkdir()

    result = scenario.run("compile", cwd=project, expect=None)

    if rules == "allow":
        assert result.returncode == 1, _text(result)
        assert not (project / "CLAUDE.md").exists(), _text(result)
        assert not (project / "GEMINI.md").exists(), _text(result)
        assert [ln.strip() for ln in _text(result).splitlines()].count(_REFUSAL) == 1
    else:
        assert result.returncode == 0, _text(result)
        assert (project / "CLAUDE.md").is_file(), _text(result)
        assert (project / "AGENTS.md").is_file(), _text(result)


def test_outside_git_the_enforce_remedy_names_a_compile_that_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Outside git, ``compile -t claude`` under enforce: copilot names
    ``apm compile --target claude,copilot`` (ed6f83d7: an install that cannot fix the
    compile); run verbatim it converges, and a second run changes no byte."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=_ENFORCE_COPILOT)

    refused = scenario.run("compile", "-t", "claude", cwd=project, expect=None)

    assert refused.returncode == 1, _text(refused)
    flat = " ".join(_text(refused).split())
    assert "Run 'apm compile --target claude,copilot'" in flat, flat
    remedied = scenario.run("compile", "--target", "claude,copilot", cwd=project, expect=None)
    assert remedied.returncode == 0, _text(remedied)
    assert (project / "CLAUDE.md").is_file(), _text(remedied)
    converged = tree_digest(project)
    again = scenario.run("compile", "--target", "claude,copilot", cwd=project, expect=None)
    assert again.returncode == 0, _text(again)
    assert tree_digest(project) == converged, _text(again)


def test_a_watch_target_removed_then_restored_rebuilds_again(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``compile --watch --target claude`` in a checkout: removing claude from ``targets:``
    skips rebuilds; restoring it rebuilds again (ed6f83d7 kept skipping: the stale
    manifest cache was read before it was dropped)."""
    import signal
    import time

    rules = "compilation:\n  target:\n    allow: [claude, copilot]\n"
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=rules)
    _on_a_developer_box(scenario)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    _git(project, scenario.env, "init", "-q")
    log = tmp_path / "watch.log"
    with log.open("w", encoding="ascii") as sink:
        watch = subprocess.Popen(
            (str(apm_binary_path), "compile", "--watch", "--target", "claude"),
            cwd=project,
            env=scenario.env,
            stdout=sink,
            stderr=subprocess.STDOUT,
        )
        try:
            time.sleep(8)
            _save_in_one_write(
                project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [copilot]\n"
            )
            time.sleep(6)
            removed = log.read_text(encoding="ascii")
            _save_in_one_write(
                project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude, copilot]\n"
            )
            time.sleep(6)
            alive = watch.poll() is None
        finally:
            watch.send_signal(signal.SIGINT)
            watch.wait(timeout=30)

    text = log.read_text(encoding="ascii")
    restored = text[len(removed) :]
    assert alive, text
    assert "Recompiled to" not in removed, removed  # the removal is skipped
    assert "Recompiled to" in restored, text  # the restore rebuilds
    assert (project / "CLAUDE.md").is_file(), text


def test_outside_git_a_github_folder_alone_is_judged_as_copilot(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Outside git, nothing chosen, ``.github/`` alone: compile's auto-detection renders
    copilot, so allow [claude] refuses before any write (ed6f83d7 judged no harness and
    wrote AGENTS.md and .github/copilot-instructions.md)."""
    allow_claude = "compilation:\n  target:\n    allow: [claude]\n"
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=allow_claude)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\n")
    (project / ".github").mkdir()
    before = tree_digest(project)

    result = scenario.run("compile", cwd=project, expect=None)

    assert result.returncode == 1, _text(result)
    assert not (project / "AGENTS.md").exists(), _text(result)
    assert not (project / ".github" / "copilot-instructions.md").exists(), _text(result)
    assert tree_digest(project) == before, _text(result)


_ALLOW_CURSOR_CODEX = "compilation:\n  target:\n    allow: [cursor, codex]\n"


@pytest.mark.parametrize(
    ("rules", "folders", "remedy"),
    [
        (_ALLOW_CURSOR_CODEX, (".cursor", ".codex"), "codex,cursor"),
        (_ALLOW_CURSOR_CODEX, (".github",), None),
        ("compilation:\n  target:\n    enforce: all\n", (".github",), "*"),
        (
            "compilation:\n  target:\n    allow: [claude, copilot]\n    enforce: copilot\n",
            (".claude", ".cursor"),
            "claude,copilot",
        ),
        (
            "compilation:\n  target:\n    allow: [cursor]\n    enforce: claude\n",
            (".cursor", ".codex"),
            None,
        ),
        (
            "compilation:\n  target:\n    allow: [copilot]\n    enforce: claude\n",
            (".github",),
            None,
        ),
    ],
    ids=[
        "allowed-folders-detected",
        "no-allowed-folder",
        "enforce-all-github-only",
        "allow-plus-enforce",
        "nothing-can-pass",
        "enforce-refused-by-allow",
    ],
)
def test_outside_git_an_auto_detected_compile_names_the_allowed_targets(
    tmp_path: Path, apm_binary_path: Path, rules: str, folders: tuple[str, ...], remedy: str | None
) -> None:
    """Outside git, nothing chosen, under block: auto-detection renders every harness, so
    a policy that refuses that set refuses the compile as #7438 promises (main wrote the
    forbidden root files). The printed --target is the detected harnesses ``allow``
    permits plus the targets ``enforce`` requires, judged by the same check first: run as
    printed it compiles and leaves 'apm compile --check' clean. When no such selection
    passes, no --target is printed and only the policy-status hint remains."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=rules)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\n")
    for folder in folders:
        (project / folder).mkdir()
    before = tree_digest(project)

    refused = scenario.run("compile", cwd=project, expect=None)

    said = " ".join(_text(refused).split())
    assert refused.returncode == 1, said
    assert "[x] Compile blocked by org policy (compilation target)" in said, said
    assert tree_digest(project) == before, said
    assert "Run `apm policy status`" in said, said
    printed = re.findall(r"Run '(apm compile --target [^']+)'", said)
    if remedy is None:
        assert printed == [] and "apm targets add" not in said, said
        status = scenario.run("policy", "status", cwd=project, expect=None)  # the hint, run
        assert status.returncode == 0, _text(status)
        return
    assert len(printed) == 1, said
    if remedy != "*":
        assert printed[0] == f"apm compile --target {remedy}", said
    remedied = scenario.run(*printed[0].split()[1:], cwd=project, expect=None)
    assert remedied.returncode == 0, _text(remedied)
    assert "Use four spaces." in (project / "AGENTS.md").read_text(encoding="utf-8")
    for root_file, harness in (("CLAUDE.md", "claude"), ("GEMINI.md", "gemini")):
        if harness not in printed[0].split()[-1].split(","):
            assert not (project / root_file).exists(), (root_file, _text(remedied))
    checked = scenario.run("compile", "--check", cwd=project, expect=None)
    assert checked.returncode == 0, _text(checked)


@pytest.mark.parametrize(
    ("signals", "written", "absent"),
    [
        ((".github/",), ("AGENTS.md",), ("CLAUDE.md", "GEMINI.md")),
        (("CLAUDE.md",), ("AGENTS.md",), ("GEMINI.md",)),
        ((".github/", ".claude/"), ("AGENTS.md", "CLAUDE.md", "GEMINI.md"), ()),
    ],
    ids=["github-alone", "claude-md-alone", "github-and-claude"],
)
def test_outside_git_without_a_policy_auto_detection_renders_as_before(
    tmp_path: Path, apm_binary_path: Path, signals, written, absent
) -> None:
    """Control: with no policy, outside git, compile's own auto-detection still picks the
    files (byte-equal to the #7458 head 59a68ebd), never install's detection."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=None)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\n")
    for signal in signals:
        if signal.endswith("/"):
            (project / signal).mkdir()
        else:
            write(project / signal, "# My notes\n")

    result = scenario.run("compile", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    for name in written:
        assert (project / name).is_file(), (name, _text(result))
    for name in absent:
        assert not (project / name).exists(), (name, _text(result))
    if "CLAUDE.md" in signals:
        assert (project / "CLAUDE.md").read_text(encoding="ascii") == "# My notes\n"


@pytest.mark.parametrize("gap", [0.01, 0.05, 0.3], ids=["gap-10ms", "gap-50ms", "gap-300ms"])
@pytest.mark.parametrize("outcome", ["refused", "allowed"])
def test_a_truncate_then_write_save_ends_fresh_under_watch(
    tmp_path: Path, apm_binary_path: Path, gap: float, outcome: str
) -> None:
    """An editor that truncates apm.yml, then writes it: the watcher prints the lines
    main prints, no error, one "File changed" and one outcome for the full save
    (b5fa357a: the empty read took the debounce slot and the full save was dropped;
    1bb6d60c: the empty read printed an error, sometimes twice)."""
    import signal
    import time

    allow = "[copilot]" if outcome == "refused" else "[claude, copilot]"
    rules = f"compilation:\n  target:\n    allow: {allow}\n"
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=rules)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [copilot]\n")
    _git(project, scenario.env, "init", "-q")
    log = tmp_path / "watch.log"
    with log.open("w", encoding="ascii") as sink:
        watch = subprocess.Popen(
            (str(apm_binary_path), "compile", "--watch"),
            cwd=project,
            env=scenario.env,
            stdout=sink,
            stderr=subprocess.STDOUT,
        )
        try:
            time.sleep(8)
            started = len(log.read_text(encoding="ascii"))
            with (project / "apm.yml").open("w", encoding="ascii"):
                pass  # the editor's truncate
            time.sleep(gap)
            (project / "apm.yml").write_text(
                "name: proj\nversion: 1.0.0\ntargets: [copilot, claude]\n", encoding="ascii"
            )
            time.sleep(8)
            alive = watch.poll() is None
        finally:
            watch.send_signal(signal.SIGINT)
            watch.wait(timeout=30)

    after = log.read_text(encoding="ascii")[started:]
    assert alive, after
    # The lines main prints for this save: no error, one "File changed", one outcome.
    assert "Error during recompilation" not in after, after
    assert after.count("File changed:") == 1, after
    if outcome == "refused":
        assert after.count("not in allowed list ['copilot']") == 1, after
        assert "Recompiled to" not in after, after
        assert not (project / "CLAUDE.md").exists(), after
    else:
        assert after.count("Recompiled to") == 1, after
        assert (project / "CLAUDE.md").is_file(), after


@pytest.mark.parametrize(
    "saves",
    [("- one\n", "- one\n- two\n"), ("",)],
    ids=["not-a-mapping", "left-empty"],
)
def test_a_persistently_invalid_apm_yml_prints_one_error_per_save_under_watch(
    tmp_path: Path, apm_binary_path: Path, saves: tuple[str, ...]
) -> None:
    """Separate saves of an apm.yml that is not a mapping, or one save that leaves it
    empty (judged once the debounce window ends): the one-shot compile's error, once per
    save, never a rebuild with defaults, and nothing while the watcher sits idle on the
    broken file (no loop)."""
    import itertools
    import signal
    import time

    rules = "compilation:\n  target:\n    allow: [copilot]\n"
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=rules)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [copilot]\n")
    _git(project, scenario.env, "init", "-q")
    log = tmp_path / "watch.log"
    marks = []
    with log.open("w", encoding="ascii") as sink:
        watch = subprocess.Popen(
            (str(apm_binary_path), "compile", "--watch"),
            cwd=project,
            env=scenario.env,
            stdout=sink,
            stderr=subprocess.STDOUT,
        )
        try:
            time.sleep(8)
            marks.append(len(log.read_text(encoding="ascii")))
            for text in saves:
                (project / "apm.yml").write_text(text, encoding="ascii")  # one in-place save
                time.sleep(3)
                marks.append(len(log.read_text(encoding="ascii")))
            time.sleep(4)  # idle on the broken file
            alive = watch.poll() is None
        finally:
            watch.send_signal(signal.SIGINT)
            watch.wait(timeout=30)

    text = log.read_text(encoding="ascii")
    per_save = [text[start:end] for start, end in itertools.pairwise(marks)]
    idle = text[marks[-1] :]
    assert alive, text
    assert len(per_save) == len(saves), text
    # The one-shot compile's verdict on the file the watcher was left with.
    once = scenario.run("compile", cwd=project, expect=None)
    verdict = re.search(
        r"\[x\] Error during compilation: (apm\.yml must contain a YAML object, got <class '\w+'>)",
        " ".join(_text(once).split()),
    )
    assert verdict, _text(once)
    cause = verdict.group(1)
    error = f"[x] Error during recompilation: {cause}"
    for printed in per_save:
        assert " ".join(printed.split()).count(error) == 1, printed
        assert printed.count("[x]") == 1 and "Recompiled to" not in printed, printed
    assert "Error during recompilation" not in idle and "Recompil" not in idle, idle
