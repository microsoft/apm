"""A deployed skill's missing shipped files fail ``audit --ci --no-drift`` (#7760).

PROMISE: P-INV-I8 -- a deployed skill whose shipped files are missing is a
presence failure, not drift: with the lockfile's ``deployed_files`` rows for
the skill gone and only the ``deployments`` ledger still recording its files,
both ``apm audit --ci`` and ``apm audit --ci --no-drift`` exit 1, the ``[x]``
line names the skill and the missing file, and the printed ``apm install``
remedy restores exit 0; an intact install keeps its exit code and a skill
removed through ``apm uninstall`` is not reported (source: #7760 scope record
8035591393).
"""

from __future__ import annotations

import pytest
import yaml

from tests.lifecycle.team_world import TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I8")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_CHECKLIST = ".claude/skills/review/references/checklist.md"


def test_missing_shipped_skill_files_fail_both_audit_forms(tmp_path) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/kit/apm.yml", "name: kit\nversion: 1.0.0\nincludes: auto\n")
    ana.write("packages/kit/.apm/skills/review/SKILL.md", _SKILL)
    ana.write("packages/kit/.apm/skills/review/references/checklist.md", "# Checklist\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n",
    )

    result = ana.apm("install")
    assert result.returncode == 0, result.stdout
    assert (ana.project / _CHECKLIST).is_file(), result.stdout

    # Control: an intact install keeps its exit code under both forms.
    for args in ((), ("--no-drift",)):
        result = ana.apm("audit", "--ci", "--no-policy", *args)
        assert result.returncode == 0, result.stdout

    # The state #7697 left behind: mirror rows gone, ledger still records
    # the skill's files, and the shipped files themselves are missing.
    lock_path = ana.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    dependency = lock["dependencies"][0]
    dependency["deployed_files"] = []
    dependency.pop("deployed_file_hashes", None)
    for record in lock["deployments"]:
        record["content_hash"] = None
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    (ana.project / ".claude/skills/review/SKILL.md").unlink()
    (ana.project / _CHECKLIST).unlink()

    for args in (("--no-drift",), ()):
        result = ana.apm("audit", "--ci", "--no-policy", *args)
        assert result.returncode == 1, result.stdout
        folded = " ".join(result.stdout.replace("|", " ").split())
        assert "skill 'review' is missing shipped file" in folded, result.stdout
        assert "apm install" in result.stdout, result.stdout
        result.stdout.encode("ascii")  # ASCII-only output

    # The printed remedy, run as printed, restores the skill.
    result = ana.apm("install")
    assert result.returncode == 0, result.stdout
    assert (ana.project / _CHECKLIST).is_file(), result.stdout
    for args in ((), ("--no-drift",)):
        result = ana.apm("audit", "--ci", "--no-policy", *args)
        assert result.returncode == 0, result.stdout

    # Control: a skill removed through uninstall is not reported.
    result = ana.apm("uninstall", "./packages/kit")
    assert result.returncode == 0, result.stdout
    assert not (ana.project / _CHECKLIST).exists(), result.stdout
    result = ana.apm("audit", "--ci", "--no-policy", "--no-drift")
    assert result.returncode == 0, result.stdout
