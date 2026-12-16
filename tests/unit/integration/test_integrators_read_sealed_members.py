"""Prompt, instruction and agent deploys read a sealed image's verified bytes.

A local package image kept this command (#5838, #6704) is sealed with the digests
its keep verified. Every deploy reader goes through the seal, so a member edited
after the keep is refused (nothing deployed under the stale digest) and is never
read straight from the disk.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]

_ORIGINAL = "---\ndescription: kept\n---\nUse the kept text.\n"


@pytest.fixture(autouse=True)
def _one_command():
    from apm_cli.core.invocation_memo import invocation_scope

    with invocation_scope():
        yield


def _copy_prompt(source: Path, target: Path) -> None:
    from apm_cli.integration.prompt_integrator import PromptIntegrator

    PromptIntegrator().copy_prompt(source, target)


def _copy_instruction(source: Path, target: Path) -> None:
    from apm_cli.integration.instruction_integrator import InstructionIntegrator

    InstructionIntegrator().copy_instruction(source, target)


def _copy_agent(source: Path, target: Path) -> None:
    from apm_cli.integration.agent_integrator import AgentIntegrator

    AgentIntegrator().copy_agent(source, target)


_READERS: dict[str, tuple[str, Callable[[Path, Path], None]]] = {
    "prompt": (".apm/prompts/p.prompt.md", _copy_prompt),
    "instruction": (".apm/instructions/i.instructions.md", _copy_instruction),
    "agent": (".apm/agents/a.agent.md", _copy_agent),
}


@pytest.mark.parametrize("kind", sorted(_READERS))
def test_a_member_edited_after_the_seal_is_refused_and_nothing_deploys(
    tmp_path: Path, kind: str
) -> None:
    from apm_cli.utils.sealed_files import SealedImageChangedError, seal_image

    rel, deploy = _READERS[kind]
    image = tmp_path / "apm_modules" / "_local" / "kit"
    member = image / rel
    member.parent.mkdir(parents=True)
    member.write_text(_ORIGINAL, encoding="utf-8")
    seal_image(
        image,
        {},
        {rel: hashlib.sha256(member.read_bytes()).hexdigest()},
        owner="kit",
    )
    member.write_text(_ORIGINAL + "Injected after the keep.\n", encoding="utf-8")
    target = tmp_path / "deployed" / member.name

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        deploy(member, target)
    assert not target.exists()


@pytest.mark.parametrize("kind", sorted(_READERS))
def test_an_unchanged_sealed_member_deploys_its_verified_text(tmp_path: Path, kind: str) -> None:
    from apm_cli.utils.sealed_files import seal_image

    rel, deploy = _READERS[kind]
    image = tmp_path / "apm_modules" / "_local" / "kit"
    member = image / rel
    member.parent.mkdir(parents=True)
    member.write_text(_ORIGINAL, encoding="utf-8")
    seal_image(
        image,
        {},
        {rel: hashlib.sha256(member.read_bytes()).hexdigest()},
        owner="kit",
    )
    target = tmp_path / "deployed" / member.name
    target.parent.mkdir(parents=True)

    deploy(member, target)
    assert "Use the kept text." in target.read_text(encoding="utf-8")
