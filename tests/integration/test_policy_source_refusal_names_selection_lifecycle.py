"""APMLifecycle: an unloadable explicit policy source is refused by the way it was chosen (#7586).

PROMISE: P-OWN-policy-outcome-routing -- when an explicit policy source cannot be
loaded the install is refused, and the refusal names how the source was chosen
(``--policy``, ``APM_POLICY_SOURCE`` or the ``policy-source`` config key) with no
period directly before ")" (source: issue #7586, policy/outcome_routing.py,
policy/selected_source.source_selection)
CELL: OP=install SRC=local SCOPE=project|user GATE=policy-source-unloadable
SELECT=flag|env|config-key
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-policy-outcome-routing"),
]

# A policy file that exists and does not parse: an unloadable source, offline.
_BROKEN_POLICY = "name: org\nenforcement: [unclosed\n"
_FOLLOW_ON = {
    "flag": "a named --policy source must load whatever policy.fetch_failure_default says",
    "env": (
        "a policy source selected by APM_POLICY_SOURCE must load whatever "
        "policy.fetch_failure_default says"
    ),
    "config-key": (
        "a policy source selected by the policy-source config key must load whatever "
        "policy.fetch_failure_default says"
    ),
}


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


# The refusal may wrap (a parser's reason spans lines): read it with whitespace folded.
_REFUSAL = re.compile(
    r"Install blocked: explicit policy source (?P<source>.+?) could not be loaded "
    r"\((?P<reason>.*)\); (?P<follow_on>[^;]*?must load whatever "
    r"policy\.fetch_failure_default says)"
)


def _refusal(output: str) -> re.Match[str]:
    folded = " ".join(output.split())
    found = list(_REFUSAL.finditer(folded))
    assert len(found) == 1, output
    return found[0]


@pytest.mark.parametrize("selection", sorted(_FOLLOW_ON))
def test_an_unloadable_policy_source_is_refused_by_the_way_it_was_chosen(
    tmp_path: Path, apm_binary_path: Path, selection: str
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    env.pop("APM_POLICY_SOURCE", None)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    broken = tmp_path / "org-policy.yml"
    broken.write_text(_BROKEN_POLICY, encoding="ascii")
    packages = LocalPackageFactory(isolated.work_root)
    package = packages.create("shared")
    packages.add_instruction(
        package, "py", "---\napplyTo: '**/*.py'\ndescription: py\n---\n\nUse type hints.\n"
    )

    if selection == "config-key":
        cwd = isolated.home
        (isolated.home / ".apm").mkdir(exist_ok=True)
        configured = runner.run(("config", "set", "policy-source", str(broken)), cwd=cwd, env=env)
        assert configured.returncode == 0, _evidence(configured)
        args: tuple[str, ...] = ("install", "-g", str(package.root))
        written = isolated.home / ".agents"
    else:
        project = packages.create("consumer", targets=("codex",))
        packages.add_relative_dependency(project, package)
        cwd = project.root
        args = ("install",)
        if selection == "flag":
            args = ("install", "--policy", str(broken))
        else:
            env["APM_POLICY_SOURCE"] = str(broken)
        written = project.root / "apm_modules"

    refused = runner.run(args, cwd=cwd, env=env)
    output = refused.stdout + refused.stderr
    assert output.isascii(), _evidence(refused)
    # The refusal still blocks and writes nothing.
    assert refused.returncode == 1, _evidence(refused)
    assert not written.exists() or not any(written.rglob("*.md")), _evidence(refused)
    refusal = _refusal(output)
    # main: every way says "a named --policy source must load ...", and a reason
    # ending in a period keeps it inside the parenthesis.
    assert refusal["follow_on"] == _FOLLOW_ON[selection], refusal.group(0)
    assert not refusal["reason"].endswith("."), refusal.group(0)
    for other, follow_on in _FOLLOW_ON.items():
        if other != selection:
            assert follow_on not in output, output


def test_a_credentialed_policy_url_is_refused_without_echoing_the_credential(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """APM_POLICY_SOURCE naming an https URL with userinfo that cannot be reached."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    secret = "s3cr3t-token-7586"
    env["APM_POLICY_SOURCE"] = f"https://user:{secret}@127.0.0.1:9/org-policy.yml"
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    packages = LocalPackageFactory(isolated.work_root)
    package = packages.create("shared")
    project = packages.create("consumer", targets=("codex",))
    packages.add_relative_dependency(project, package)

    refused = runner.run(("install",), cwd=project.root, env=env)
    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, _evidence(refused)
    assert secret not in output, output
    refusal = _refusal(output)
    assert refusal["follow_on"] == _FOLLOW_ON["env"], refusal.group(0)
    assert not refusal["reason"].endswith("."), refusal.group(0)
