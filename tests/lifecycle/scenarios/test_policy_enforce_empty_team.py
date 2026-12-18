"""``compilation.target.enforce`` judges a declared empty team (#6968, QL 21:59).

``targets: []`` is a declared selection: under ``enforce: claude`` it fails
``apm audit --ci`` and a blocking ``apm install``, naming ``apm targets add claude``.
An undeclared ``targets:`` is unchanged, and a developer's personal harness is judged
by ``allow`` only, never by ``enforce``.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from tests.lifecycle.scenarios.test_team_overlay import _args, _team_project
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5")]

_ENFORCE_CLAUDE = (
    'name: enforce-claude\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    enforce: claude\n"
)


def _with_policy(dev: Dev, tmp_path: Path) -> None:
    policy = tmp_path / "org-policy.yml"
    policy.write_text(_ENFORCE_CLAUDE, encoding="utf-8")
    dev.env["APM_POLICY_SOURCE"] = str(policy)


def _empty_team(tmp_path: Path, harness) -> Dev:
    world = TeamWorld(tmp_path / "team")
    _team_project(world, declared=())
    bob = world.dev("bob", harness=harness)
    _with_policy(bob, tmp_path)
    return bob


def test_audit_ci_fails_a_declared_empty_team_under_enforce(tmp_path: Path) -> None:
    bob = _empty_team(tmp_path, harness=None)

    result = bob.apm("audit", "--ci")

    args = _args(bob, result)
    out = result.stdout + result.stderr
    assert result.returncode != 0, args
    assert "compilation-target" in out or "Enforced target 'claude'" in out, args
    assert "apm targets add claude" in out, args


def _git_apm_state(dev: Dev) -> dict[str, bytes]:
    root = dev.project / ".git" / "apm"
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_a_blocking_install_refuses_a_declared_empty_team_under_enforce(tmp_path: Path) -> None:
    """Law C: the refused install writes nothing: every checkout file (apm.yml, the
    lock, harness roots) and .git/apm are byte-identical."""
    bob = _empty_team(tmp_path, harness="claude")
    before, state_before = bob.snapshot(), _git_apm_state(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    out = result.stdout + result.stderr
    assert result.returncode != 0, args
    assert "apm targets add claude" in out, args
    assert bob.snapshot() == before, args
    assert _git_apm_state(bob) == state_before, args
    assert not (bob.project / ".claude").exists(), args


_PERSONAL_UNDER_ENFORCE = (
    'name: enforce-copilot\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    enforce: copilot\n    allow:\n      - copilot\n      - claude\n"
)


@pytest.mark.parametrize(
    ("harness", "deployed"),
    [("claude", True), ("cursor", False)],
    ids=["personal-in-allow-installs", "personal-outside-allow-withheld"],
)
def test_a_personal_harness_is_judged_by_allow_never_by_enforce(
    tmp_path: Path, harness: str, deployed: bool
) -> None:
    """The team [copilot] meets enforce: copilot. A personal harness is judged by allow
    only: claude (allowed) deploys for the developer; cursor (outside allow) is withheld
    with a warning and the team install still succeeds. Enforce never refuses either."""
    world = TeamWorld(tmp_path / "team")
    _team_project(world, declared=("copilot",))
    bob = world.dev("bob", harness=harness)
    policy = tmp_path / "org-policy.yml"
    policy.write_text(_PERSONAL_UNDER_ENFORCE, encoding="utf-8")
    bob.env["APM_POLICY_SOURCE"] = str(policy)

    result = bob.apm("install")

    args = _args(bob, result)
    out = result.stdout + result.stderr
    assert result.returncode == 0, args
    assert "Enforced target" not in out, args
    root = bob.project / f".{harness}" / "skills" / "review" / "SKILL.md"
    assert root.is_file() is deployed, args
    if not deployed:  # the withhold names the rule that refused it: allow, never enforce
        assert f"Not deploying personal harness {harness}" in out, args
        assert "allows only copilot, claude" in out and "enforces copilot" not in out, args


def _copilot_team(tmp_path: Path, declared: tuple[str, ...], policy_text: str) -> Dev:
    world = TeamWorld(tmp_path / "team")
    _team_project(world, declared=declared)
    bob = world.dev("bob", harness="claude")
    policy = tmp_path / "org-policy.yml"
    policy.write_text(policy_text, encoding="utf-8")
    bob.env["APM_POLICY_SOURCE"] = str(policy)
    return bob


def test_a_personal_target_flag_is_judged_by_allow_not_enforce(tmp_path: Path) -> None:
    """E08 step 6: the team [copilot] meets enforce: copilot; `--target claude` names a
    personal harness, judged by allow only (claude is allowed), so the install deploys it."""
    bob = _copilot_team(tmp_path, ("copilot",), _PERSONAL_UNDER_ENFORCE)

    result = bob.apm("install", "--target", "claude")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "Enforced target" not in result.stdout + result.stderr, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args


_ENFORCE_COPILOT = (
    'name: enforce-copilot\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    enforce: copilot\n"
)


def test_a_team_missing_the_enforced_target_names_the_add_that_converges(tmp_path: Path) -> None:
    """E08 step 8: the team [claude] lacks the enforced copilot. The refusal names
    `apm targets add copilot` (an alternative to asking the admin, never a contradiction),
    and running it converges."""
    bob = _copilot_team(tmp_path, ("claude",), _ENFORCE_COPILOT)

    refused = bob.apm("install")

    args = _args(bob, refused)
    out = refused.stdout + refused.stderr
    assert refused.returncode != 0, args
    assert "apm targets add copilot" in out, args
    assert ". Contact your policy admin" not in out, args
    assert bob.apm("targets", "add", "copilot").returncode == 0, args
    again = bob.apm("install")
    assert again.returncode == 0, _args(bob, again)


def test_control_an_undeclared_team_is_judged_as_before(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path / "team")
    ana = _team_project(world)
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]\n", ""))
    ana.commit_push("undeclared team")
    _with_policy(ana, tmp_path)

    result = ana.apm("install")

    assert result.returncode == 0, _args(ana, result)


_ALLOW_AND_ENFORCE = (
    'name: allow-and-enforce\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    enforce: copilot\n    allow:\n      - copilot\n      - claude\n"
)


def _allow_and_enforce_team(tmp_path: Path) -> Dev:
    world = TeamWorld(tmp_path / "team")
    _team_project(world, declared=("copilot", "cursor"))
    bob = world.dev("bob", harness="claude")
    policy = tmp_path / "org-policy.yml"
    policy.write_text(_ALLOW_AND_ENFORCE, encoding="utf-8")
    bob.env["APM_POLICY_SOURCE"] = str(policy)
    return bob


def test_allow_is_judged_when_enforce_passes_in_audit_ci(tmp_path: Path) -> None:
    """#6968 add-on: [copilot, cursor] meets enforce: copilot, but allow [copilot, claude]
    refuses cursor, so audit --ci fails and names it."""
    bob = _allow_and_enforce_team(tmp_path)

    result = bob.apm("audit", "--ci")

    args = _args(bob, result)
    assert result.returncode != 0, args
    assert "cursor" in result.stdout + result.stderr, args


def test_allow_is_judged_when_enforce_passes_in_a_blocking_install(tmp_path: Path) -> None:
    """#6968 add-on: the same selection refuses a blocking install before any write."""
    bob = _allow_and_enforce_team(tmp_path)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode != 0, args
    assert "cursor" in result.stdout + result.stderr, args
    assert not (bob.project / ".cursor" / "skills").exists(), args


_SKILL_TEXT = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_ALLOW_COPILOT = (
    'name: allow-copilot\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    enforce: copilot\n    allow:\n      - copilot\n"
)


def _inferred_team(tmp_path: Path, team: str, policy_text: str, harness=None) -> Dev:
    """An undeclared project whose committed lock makes *team* the inferred team: the
    first install of a new project selects it with --target (P01). Bob joins."""
    world = TeamWorld(tmp_path / "team")
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL_TEXT)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install", "--target", team)
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup")
    bob = world.dev("bob", harness=harness)
    policy = tmp_path / "org-policy.yml"
    policy.write_text(policy_text, encoding="utf-8")
    bob.env["APM_POLICY_SOURCE"] = str(policy)
    return bob


def test_an_inferred_team_meets_enforce_for_a_personal_target(tmp_path: Path) -> None:
    """[team-includes-enforced] (QL, policy-schema.md:195): the inferred team [copilot]
    meets enforce: copilot, so a personal `--target claude` (allowed) deploys for Bob,
    and audit --ci agrees on the same team set."""
    bob = _inferred_team(tmp_path, "copilot", _PERSONAL_UNDER_ENFORCE)

    result = bob.apm("install", "--target", "claude")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "Enforced target" not in result.stdout + result.stderr, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    audit = bob.apm("audit", "--ci")
    assert audit.returncode == 0, _args(bob, audit)


def test_control_an_inferred_team_without_the_enforced_target_refuses(tmp_path: Path) -> None:
    """[team-lacks-enforced]: the inferred team [cursor] lacks copilot; a personal
    `--target claude` never stands in for it, so the install refuses before any write."""
    bob = _inferred_team(tmp_path, "cursor", _PERSONAL_UNDER_ENFORCE)
    before = bob.snapshot()

    result = bob.apm("install", "--target", "claude")

    args = _args(bob, result)
    assert result.returncode == 1, args
    assert "Enforced target 'copilot'" in result.stdout + result.stderr, args
    assert bob.snapshot() == before, args


def test_control_a_detected_personal_harness_outside_allow_is_withheld(tmp_path: Path) -> None:
    """[personal-not-allowed] (Group B): the team [copilot] is installed; Bob's detected
    claude is outside allow, so it is withheld and named, and the install succeeds."""
    bob = _inferred_team(tmp_path, "copilot", _ALLOW_COPILOT, harness="claude")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "Not deploying personal harness claude" in result.stdout + result.stderr, args
    assert not (bob.project / ".claude" / "skills" / "review" / "SKILL.md").exists(), args


def test_a_user_scope_run_is_judged_by_what_it_deploys(tmp_path: Path) -> None:
    """User scope has no team: enforce judges the run's own selection, never the user
    manifest's unused `targets:`. `-g --target copilot` under enforce: claude refuses
    and deploys nothing."""
    world = TeamWorld(tmp_path / "team")
    bob = world.dev("bob", harness=("claude", "copilot"))
    package = tmp_path / "pkg"
    (package / ".apm" / "instructions").mkdir(parents=True)
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    (package / ".apm" / "instructions" / "rule.instructions.md").write_text(
        "---\napplyTo: '**'\ndescription: c\n---\n# rule\n", encoding="utf-8"
    )
    (bob.home / ".apm" / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        f"    - path: {package.as_posix()}\n",
        encoding="utf-8",
    )
    policy = tmp_path / "org-policy.yml"
    policy.write_text(_ENFORCE_CLAUDE, encoding="utf-8")
    configured = bob.apm("config", "set", "policy-source", str(policy))
    assert configured.returncode == 0, _args(bob, configured)

    result = bob.apm("install", "--target", "copilot", scope="user")

    args = _args(bob, result)
    assert result.returncode == 1, args
    assert "Enforced target 'claude'" in result.stdout + result.stderr, args
    assert not list((bob.home / ".copilot").rglob("*.md")), args
    # The remedy is a user-scope selection holding the enforced target, never the
    # project's `apm targets add`; running it as printed converges (QL T2, #7024 rule).
    output = result.stdout + result.stderr
    assert "apm targets add" not in output, args
    printed = re.findall(r"'(apm install -g --target [^']+)'", output)
    assert printed, args
    remedy = shlex.split(printed[0])[1:]
    fixed = bob.apm(*remedy)
    assert fixed.returncode == 0, _args(bob, fixed)
    assert list((bob.home / ".claude").rglob("*.md")), _args(bob, fixed)
    # The refused flag states a selection without claude, so the converged repeat is the
    # remedy's own selection (I2).
    again = bob.apm(*remedy)
    assert again.returncode == 0, _args(bob, again)


_ALLOW_CLAUDE = (
    'name: allow-claude\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n"
)


def _inferred_empty_team(tmp_path: Path, policy_text: str) -> Dev:
    """An undeclared project whose committed lock records no harness (an empty inferred
    team); Bob's untracked .claude/ makes claude his personal harness."""
    world = TeamWorld(tmp_path / "team")
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL_TEXT)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.write("apm.lock.yaml", "lockfile_version: '4'\ndependencies: []\n")
    ana.commit_push("team setup")
    bob = world.dev("bob")
    (bob.project / ".claude").mkdir()
    policy = tmp_path / "org-policy.yml"
    policy.write_text(policy_text, encoding="utf-8")
    bob.env["APM_POLICY_SOURCE"] = str(policy)
    return bob


def test_an_empty_inferred_team_is_judged_by_enforce_like_a_declared_one(tmp_path: Path) -> None:
    """#6968 (CEO ruling B): an empty inferred team plus a personal claude deploys {claude};
    enforce: copilot judges it like a declared `targets: []` and refuses before any write,
    and audit --ci is red on the same case."""
    bob = _inferred_empty_team(tmp_path, _ENFORCE_COPILOT)
    before = bob.snapshot()

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 1, args
    assert "Enforced target 'copilot'" in result.stdout + result.stderr, args
    assert bob.snapshot() == before, args
    audit = bob.apm("audit", "--ci")
    assert audit.returncode != 0, _args(bob, audit)


def test_control_an_empty_inferred_team_without_enforce_deploys_personally(
    tmp_path: Path,
) -> None:
    """Control: with no enforce and claude allowed, the same world deploys claude for Bob."""
    bob = _inferred_empty_team(tmp_path, _ALLOW_CLAUDE)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args


_ENFORCE_AND_ALLOW_CLAUDE = (
    'name: enforce-allow-claude\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    enforce: claude\n    allow:\n      - claude\n"
)


def test_an_empty_inferred_team_meets_enforce_by_what_deploys(tmp_path: Path) -> None:
    """One judged set (QL): an empty inferred team plus a personal claude judges {claude},
    so enforce: claude passes by inclusion and claude deploys, as v0.42.0 auto-detect did;
    audit --ci agrees."""
    bob = _inferred_empty_team(tmp_path, _ENFORCE_CLAUDE)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    assert "Enforced target" not in result.stdout + result.stderr, args


def test_an_empty_inferred_team_judges_allow_per_personal_member(tmp_path: Path) -> None:
    """One judged set (QL): beside an empty inferred team, allow judges each personal
    harness, so a refused cursor is withheld while claude, meeting enforce, deploys."""
    bob = _inferred_empty_team(tmp_path, _ENFORCE_AND_ALLOW_CLAUDE)
    (bob.project / ".cursor").mkdir()

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    assert not list((bob.project / ".cursor").rglob("SKILL.md")), args
    assert (
        "[!] Not deploying personal harness cursor: org policy compilation.target "
        "allows only claude (source: " in result.stdout + result.stderr
    ), args
