"""APMLifecycle: a same-name agent, prompt or instruction keeps one winner on every install (#6610).

PROMISE: P-INV-I1, P-INV-I2 -- when two dependencies ship an agent, a prompt and an
instruction with the same names, every deployed copy comes from one package, the first
install and every later one deploy the same bytes, the lockfile records the files under
that package only and stays byte-identical, and a file APM wrote earlier in the same run
is never reported as an unmanaged local file; the shallower declaration wins, and at
equal depth the first declared wins (source: issue #6610 scope record; OpenAPM req-pr-003).
CELL: OP=install,install,install SRC=git PRIM=agents+prompts+instructions SCOPE=project
TGT=opencode+claude+copilot DEPTH=equal|declared-vs-transitive ORDER=alpha-first|beta-first
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    remote_url,
    tree_bytes,
    write,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I1", "P-INV-I2"),
]

_TARGETS = ("opencode", "claude", "copilot")
_UNMANAGED = "not managed by APM"


def _publish(world: MarketplacePackWorld, name: str, *, deps=(), prefix: str = "") -> str:
    root = world.isolated.package_root / name
    lines = [f"name: {name}", "version: 1.0.0", f"description: {name}"]
    if deps:
        lines.append("dependencies:\n  apm:")
        lines += [f"    - git: {remote_url(dep)}\n      ref: {sha}" for dep, sha in deps]
    write(root / "apm.yml", "\n".join(lines) + "\n")
    apm = root / ".apm"
    write(
        apm / "agents" / f"{prefix}reviewer.agent.md",
        f"---\nname: reviewer\ndescription: Reviewer\n---\nSOURCE={name}\n",
    )
    write(
        apm / "prompts" / f"{prefix}deploy.prompt.md",
        f"---\ndescription: Deploy\n---\nSOURCE={name}\n",
    )
    write(
        apm / "instructions" / f"{prefix}style.instructions.md",
        f"---\napplyTo: '**'\ndescription: Style\n---\nSOURCE={name}\n",
    )
    _, commit = world.publish(name, root)
    return commit.sha


def _sources(consumer: Path) -> dict[str, str]:
    """``{deployed path: SOURCE=<package>}`` of every deployed same-name primitive."""
    found: dict[str, str] = {}
    for path in sorted(consumer.rglob("*.md")):
        relative = path.relative_to(consumer)
        if "apm_modules" in relative.parts or relative.parts[0] == "packages":
            continue
        text = path.read_text(encoding="utf-8")
        marks = [line for line in text.splitlines() if line.startswith("SOURCE=")]
        if marks:
            found[relative.as_posix()] = marks[0].removeprefix("SOURCE=")
    return found


def _install(world: MarketplacePackWorld, consumer: Path) -> tuple[str, dict, bytes, dict]:
    result = world.apm(consumer, "install", "--no-policy")
    text = output(result)
    lock = (consumer / "apm.lock.yaml").read_bytes()
    return text, _sources(consumer), lock, tree_bytes(consumer)


def _local_label_folder(label: str) -> str:
    """The folder a local package label names, in either printed form (package_label):
    the path as written, or in CI ``[local-path] <folder> #<6 hex>``."""
    shown = re.fullmatch(r"\[local-path\] (\S+) #[0-9a-f]{6}", label)
    return shown.group(1) if shown else label.rsplit("/", 1)[-1]


def _collision_lines(text: str, path: str) -> list[str]:
    return [line for line in text.splitlines() if f"{path}:" in line and "packages ship" in line]


def _assert_one_stable_winner(world: MarketplacePackWorld, consumer: Path) -> tuple[str, str]:
    first_text, first, first_lock, first_tree = _install(world, consumer)
    assert first, first_text
    assert _UNMANAGED not in first_text, first_text
    winners = set(first.values())
    assert len(winners) == 1, (first, first_text)
    for attempt in (1, 2, 3):
        if attempt == 1:
            text, sources, lock, tree = first_text, first, first_lock, first_tree
        else:
            text, sources, lock, tree = _install(world, consumer)
        assert sources == first, (attempt, first, sources, text)
        assert lock == first_lock, (attempt, text)
        assert tree == first_tree, (attempt, text)
        # Every install names each contested path exactly once.
        for path in first:
            assert len(_collision_lines(text, path)) == 1, (attempt, path, text)
    # I3: audit's replay of the lock takes the same decision, so it reports no drift.
    audit = world.apm(consumer, "audit", "--ci", "--no-policy", expect=None)
    assert audit.returncode == 0, output(audit)
    assert tree_bytes(consumer) == first_tree, output(audit)
    return winners.pop(), first_text


@pytest.mark.parametrize("alpha_first", [True, False], ids=["alpha-first", "beta-first"])
def test_equal_depth_same_name_primitives_keep_one_winner(
    tmp_path: Path, apm_binary_path: Path, alpha_first: bool
) -> None:
    """The #6610 G-eq case: alpha and beta, both declared, ship the same names."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    deps = [{"git": remote_url(name), "ref": _publish(world, name)} for name in ("alpha", "beta")]
    consumer = world.consumer(
        "consumer", targets=_TARGETS, deps=deps if alpha_first else deps[::-1]
    )

    winner, text = _assert_one_stable_winner(world, consumer)

    first, second = ("alpha", "beta") if alpha_first else ("beta", "alpha")
    assert winner == first, text
    named = [line for line in text.splitlines() if "declared first" in line]
    assert named, text
    for line in named:
        kept = line.split("kept ", 1)[1].split("'s", 1)[0]
        assert kept == first or kept.endswith(f"/{first}"), (line, text)
        assert second in line, (line, text)


def test_a_declared_package_keeps_its_same_name_primitives_over_its_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The #6610 G-tr case: wrapper (declared) depends on alpha; both ship the same names."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    alpha = _publish(world, "alpha")
    wrapper = _publish(world, "wrapper", deps=(("alpha", alpha),))
    consumer = world.consumer(
        "consumer", targets=_TARGETS, deps=({"git": remote_url("wrapper"), "ref": wrapper},)
    )

    winner, text = _assert_one_stable_winner(world, consumer)

    assert winner == "wrapper", text


def test_distinct_names_from_two_packages_deploy_both_without_a_warning(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: no same-name collision, so both packages deploy, nothing is skipped,
    no collision warning prints, and a repeat install changes nothing."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    deps = [
        {"git": remote_url(name), "ref": _publish(world, name, prefix=f"{name}-")}
        for name in ("alpha", "beta")
    ]
    consumer = world.consumer("consumer", targets=_TARGETS, deps=deps)

    text, sources, lock, tree = _install(world, consumer)

    assert set(sources.values()) == {"alpha", "beta"}, (sources, text)
    for name in ("alpha", "beta"):
        assert (consumer / ".opencode" / "agents" / f"{name}-reviewer.md").exists(), text
    for name in ("alpha", "beta"):
        own = [path for path, source in sources.items() if source == name]
        assert all(f"{name}-" in path for path in own), (name, own)
    assert "packages ship" not in text and _UNMANAGED not in text and "skipped" not in text, text
    again_text, again, again_lock, again_tree = _install(world, consumer)
    assert (again, again_lock, again_tree) == (sources, lock, tree), again_text
    assert "packages ship" not in again_text, again_text


@pytest.mark.parametrize("alpha_first", [True, False], ids=["alpha-first", "beta-first"])
def test_a_named_install_never_takes_a_path_the_declared_winner_holds(
    tmp_path: Path, apm_binary_path: Path, alpha_first: bool
) -> None:
    """`apm install beta` integrates only beta, yet the winner is a function of the whole
    graph: alpha declared first keeps its files (beta-first is the control: beta wins)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    shas = {name: _publish(world, name) for name in ("alpha", "beta")}
    deps = [{"git": remote_url(name), "ref": shas[name]} for name in ("alpha", "beta")]
    consumer = world.consumer(
        "consumer", targets=_TARGETS, deps=deps if alpha_first else deps[::-1]
    )
    first = "alpha" if alpha_first else "beta"
    _text, sources, lock, tree = _install(world, consumer)
    assert set(sources.values()) == {first}, sources

    named = world.apm(consumer, "install", "--no-policy", f"{remote_url('beta')}#{shas['beta']}")

    text = output(named)
    assert named.returncode == 0, text
    assert _sources(consumer) == sources, text
    assert tree_bytes(consumer) == tree, text
    assert (consumer / "apm.lock.yaml").read_bytes() == lock, text


def test_an_uninstall_rebuild_keeps_the_declared_winner(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Uninstalling the winner rebuilds the survivors by declaration rank, not lock order:
    with gamma, beta, alpha declared, removing gamma hands the contested files to beta
    (declared before alpha), exactly as a fresh install of the remaining graph does."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    shas = {name: _publish(world, name) for name in ("alpha", "beta", "gamma")}
    declared = [{"git": remote_url(name), "ref": shas[name]} for name in ("gamma", "beta", "alpha")]
    consumer = world.consumer("consumer", targets=_TARGETS, deps=declared)
    fresh = world.consumer("fresh", targets=_TARGETS, deps=declared[1:])
    _text, installed, _lock, _tree = _install(world, consumer)
    assert set(installed.values()) == {"gamma"}, installed
    _fresh_text, expected, _lock, _tree = _install(world, fresh)
    assert set(expected.values()) == {"beta"}, expected

    removed = world.apm(consumer, "uninstall", remote_url("gamma"))

    text = output(removed)
    assert removed.returncode == 0, text
    assert _sources(consumer) == expected, text


def _local_kinds_package(root: Path, name: str, deps: tuple[str, ...] = ()) -> None:
    """A local package shipping a same-name skill, agent, prompt and instruction."""
    manifest = f"name: {name}\nversion: 1.0.0\n"
    if deps:
        manifest += "dependencies:\n  apm:\n" + "".join(f"    - {dep}\n" for dep in deps)
    write(root / "apm.yml", manifest)
    apm = root / ".apm"
    write(
        apm / "skills/helper/SKILL.md", f"---\nname: helper\ndescription: H\n---\nSOURCE={name}\n"
    )
    write(
        apm / "agents/reviewer.agent.md",
        f"---\nname: reviewer\ndescription: R\n---\nSOURCE={name}\n",
    )
    write(apm / "prompts/deploy.prompt.md", f"---\ndescription: D\n---\nSOURCE={name}\n")
    write(
        apm / "instructions/style.instructions.md",
        f"---\napplyTo: '**'\ndescription: S\n---\nSOURCE={name}\n",
    )


def _deployed_kinds(project: Path) -> dict[str, str]:
    """``{kind: SOURCE}`` of the deployed same-name primitives under ``.claude``."""
    found = {
        kind: _sources(project / ".claude" / kind)
        for kind in ("skills", "agents", "commands", "rules")
    }
    assert all(found.values()), found
    for kind, sources in found.items():
        assert len(set(sources.values())) == 1, (kind, sources)
    return {kind: next(iter(sources.values())) for kind, sources in found.items()}


def test_every_same_name_kind_keeps_one_winner_through_install_reanchor_rebuild_and_replay(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6693 cell (e), one world: w and e declared, dev z -> e, all shipping a same-name
    skill, agent, prompt and instruction. Install deploys w's copy of every kind; removing
    ./vendor/e re-anchors it under z and w keeps every kind; removing ./vendor/w rebuilds
    the survivors and z (now the shallowest) takes every kind, as a fresh install of the
    survivors does; audit's replay agrees after every step."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    _local_kinds_package(vendor / "w", "w")
    _local_kinds_package(vendor / "e", "e")
    _local_kinds_package(vendor / "z", "z", ("../e",))
    manifest = {
        "name": "proj",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": ["./vendor/w", "./vendor/e"]},
        "devDependencies": {"apm": ["./vendor/z"]},
    }
    dump_yaml(manifest, world.project / "apm.yml")
    (world.project / ".claude").mkdir()
    every = dict.fromkeys(("skills", "agents", "commands", "rules"))

    world.apm("install")
    assert _deployed_kinds(world.project) == dict.fromkeys(every, "w")
    world.audit_clean()

    reanchored = world.apm("uninstall", "./vendor/e")
    said = " ".join((reanchored.stdout + reanchored.stderr).split())
    assert "./vendor/e stays installed because" in said, said
    assert _deployed_kinds(world.project) == dict.fromkeys(every, "w"), said
    world.apm("install", "--frozen")
    world.audit_clean()

    rebuilt = world.apm("uninstall", "./vendor/w")
    said = rebuilt.stdout + rebuilt.stderr
    assert _deployed_kinds(world.project) == dict.fromkeys(every, "z"), said
    world.audit_clean()
    lock = (world.project / "apm.lock.yaml").read_bytes()
    world.apm("install")
    assert _deployed_kinds(world.project) == dict.fromkeys(every, "z")
    assert (world.project / "apm.lock.yaml").read_bytes() == lock


def _agent_owners(project: Path, rel: str) -> tuple[tuple[str, ...], tuple, object]:
    """(packages listing *rel* in deployed_files, its deployment owners, active owner)."""
    from apm_cli.utils.yaml_io import load_yaml

    data = load_yaml(project / "apm.lock.yaml")
    listed = tuple(
        dep["repo_url"] for dep in data["dependencies"] if rel in (dep.get("deployed_files") or ())
    )
    rows = [row for row in data.get("deployments") or () if row["value"] == rel]
    assert len(rows) == 1, rows
    return listed, tuple(rows[0].get("owners") or ()), rows[0].get("active_owner")


@pytest.mark.parametrize("fast_path", ["1", "0"], ids=["fast-path", "full-pipeline"])
def test_a_named_install_of_an_identical_loser_keeps_the_recorded_winner(
    tmp_path: Path, apm_binary_path: Path, fast_path: str
) -> None:
    """#6693 review: alpha and beta, alpha declared first, ship byte-identical agents.
    `apm install ./vendor/beta` (beta integrates, alpha is retained) never moves the
    recorded owner to beta, and a bare install after it leaves the lock's bytes as is."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    world.env["APM_INSTALL_FAST_PATH"] = fast_path
    for name in ("alpha", "beta"):
        root = world.project / "vendor" / name
        write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
        write(
            root / ".apm/agents/reviewer.agent.md",
            "---\nname: reviewer\ndescription: R\n---\nSame.\n",
        )
    manifest = {
        "name": "proj",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": ["./vendor/alpha", "./vendor/beta"]},
    }
    dump_yaml(manifest, world.project / "apm.yml")
    (world.project / ".claude").mkdir()
    rel = ".claude/agents/reviewer.md"
    winner = (("_local/alpha",), ("./vendor/alpha",), "./vendor/alpha")

    world.apm("install")
    assert _agent_owners(world.project, rel) == winner
    lock = (world.project / "apm.lock.yaml").read_bytes()

    named = world.apm("install", "./vendor/beta")

    assert _agent_owners(world.project, rel) == winner, named.stdout + named.stderr
    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    world.apm("install")
    assert (world.project / "apm.lock.yaml").read_bytes() == lock


# kind -> (source path in the package, deployed path for copilot, content of package *name*)
_FORCED_KINDS = {
    "agent": (
        ".apm/agents/reviewer.agent.md",
        ".github/agents/reviewer.agent.md",
        lambda name: f"---\nname: reviewer\ndescription: R\n---\nSOURCE={name}\n",
    ),
    "prompt": (
        ".apm/prompts/deploy.prompt.md",
        ".github/prompts/deploy.prompt.md",
        lambda name: f"---\ndescription: D\n---\nSOURCE={name}\n",
    ),
    "instruction": (
        ".apm/instructions/style.instructions.md",
        ".github/instructions/style.instructions.md",
        lambda name: f"---\napplyTo: '**'\ndescription: S\n---\nSOURCE={name}\n",
    ),
    "skill": (
        ".apm/skills/helper/SKILL.md",
        ".agents/skills/helper/SKILL.md",
        lambda name: f"---\nname: helper\ndescription: H\n---\nSOURCE={name}\n",
    ),
    "canvas": (
        ".apm/extensions/board/extension.mjs",
        ".github/extensions/board/extension.mjs",
        lambda name: f"export default 'SOURCE={name}';\n",
    ),
}


@pytest.mark.parametrize("a_first", [True, False], ids=["a-first", "b-first"])
@pytest.mark.parametrize("kind", sorted(_FORCED_KINDS))
def test_a_forced_install_records_the_package_whose_same_name_bytes_are_on_disk(
    tmp_path: Path, apm_binary_path: Path, kind: str, a_first: bool
) -> None:
    """#6693 review (QL oracle): a and b ship the same-name *kind* with different bytes.
    Under `install --force`, in either declaration order, the first declared writes it,
    the other skips it, and the lock records the package whose bytes are on disk."""
    source, rel, content = _FORCED_KINDS[kind]
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    for name in ("a", "b"):
        root = world.project / "vendor" / name
        write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
        write(root / source, content(name))
    deps = ["./vendor/a", "./vendor/b"] if a_first else ["./vendor/b", "./vendor/a"]
    manifest = {
        "name": "proj",
        "version": "1.0.0",
        "targets": ["copilot"],
        "dependencies": {"apm": deps},
        "executables": {"allow": {dep: {"canvas": True} for dep in deps}},
    }
    dump_yaml(manifest, world.project / "apm.yml")
    if kind == "canvas":
        world.apm("experimental", "enable", "canvas")
    winner = deps[0].rsplit("/", 1)[1]

    installed = world.apm("install", "--force")

    said = installed.stdout + installed.stderr
    assert f"SOURCE={winner}" in (world.project / rel).read_text(encoding="utf-8"), said
    assert _agent_owners(world.project, rel) == (
        (f"_local/{winner}",),
        (f"./vendor/{winner}",),
        f"./vendor/{winner}",
    ), said


def test_a_same_name_warning_in_ci_never_names_an_absolute_local_parent(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6693 review (CI nondisclosure, core/json_envelope.local_path_field): two absolute
    local dependencies ship the same-name agent; under CI the lost-claim warning labels
    them through the one local-path form and never prints their parent directories."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    private = world.isolated.work_root / "private-parent-dir"
    deps = []
    for name in ("a", "b"):
        root = private / name
        write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
        write(
            root / ".apm/agents/reviewer.agent.md",
            f"---\nname: reviewer\ndescription: R\n---\nSOURCE={name}\n",
        )
        deps.append(str(root))
    manifest = {"name": "proj", "version": "1.0.0", "targets": ["copilot"]}
    dump_yaml({**manifest, "dependencies": {"apm": deps}}, world.project / "apm.yml")
    world.env["CI"] = "true"

    installed = world.apm("install")

    said = installed.stdout + installed.stderr
    named = [line for line in said.splitlines() if "packages ship this file" in line]
    assert len(named) == 1, said
    assert "private-parent-dir" not in said, said
    assert str(private) not in said, said


def test_an_older_lock_keeps_its_recorded_owner_through_a_cold_audit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6751 review: a lock written when beta won (beta declared first) keeps beta's
    agent, prompt and instruction through `apm audit --ci` after alpha moves first in
    apm.yml. Replay restores what the lock records, as it does for skills; moving the
    winner is a writable install's job, so the audit reports no drift and exits 0."""
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    deps = [{"git": remote_url(name), "ref": _publish(world, name)} for name in ("alpha", "beta")]
    consumer = world.consumer("consumer", targets=_TARGETS, deps=deps[::-1])
    text, sources, lock, tree = _install(world, consumer)
    assert sources and set(sources.values()) == {"beta"}, text
    manifest = load_yaml(consumer / "apm.yml")
    manifest["dependencies"]["apm"] = deps  # alpha first now; nothing reinstalled
    dump_yaml(manifest, consumer / "apm.yml")
    files_before = {path: data for path, data in tree.items() if path != "apm.yml"}

    audited = world.apm(consumer, "audit", "--ci", "--no-policy", expect=None)

    said = output(audited)
    assert audited.returncode == 0, said
    assert "Drift detected" not in said, said
    assert (consumer / "apm.lock.yaml").read_bytes() == lock
    after = {path: data for path, data in tree_bytes(consumer).items() if path != "apm.yml"}
    assert after == files_before


def test_an_older_lock_keeps_its_recorded_owner_through_a_frozen_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6693 review (frozen seed): a lock written when beta won keeps beta's files
    through `apm install --frozen` after alpha moves first in apm.yml; a frozen install
    reproduces the lock, so the hash check passes and nothing changes."""
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    deps = [{"git": remote_url(name), "ref": _publish(world, name)} for name in ("alpha", "beta")]
    consumer = world.consumer("consumer", targets=_TARGETS, deps=deps[::-1])
    text, sources, lock, tree = _install(world, consumer)
    assert sources and set(sources.values()) == {"beta"}, text
    manifest = load_yaml(consumer / "apm.yml")
    manifest["dependencies"]["apm"] = deps
    dump_yaml(manifest, consumer / "apm.yml")
    files_before = {path: data for path, data in tree.items() if path != "apm.yml"}

    frozen = world.apm(consumer, "install", "--frozen", "--no-policy", expect=None)

    said = output(frozen)
    assert frozen.returncode == 0, said
    assert _sources(consumer) == sources, said
    assert (consumer / "apm.lock.yaml").read_bytes() == lock
    after = {path: data for path, data in tree_bytes(consumer).items() if path != "apm.yml"}
    assert after == files_before


def _publish_shared(world: MarketplacePackWorld, name: str, source: str) -> str:
    """A package whose same-name primitives carry *source*, so two packages can ship
    byte-identical copies."""
    root = world.isolated.package_root / name
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\ndescription: {name}\n")
    write(
        root / ".apm" / "agents" / "reviewer.agent.md",
        f"---\nname: reviewer\ndescription: Reviewer\n---\nSOURCE={source}\n",
    )
    _, commit = world.publish(name, root)
    return commit.sha


def test_a_retained_shared_owner_outranks_a_named_install_whatever_the_lock_order(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6693 review (rank seed): beta and alpha ship identical agents and both retain the
    file; declared [beta, gamma, alpha], a named `apm install gamma` never takes the file,
    because beta outranks gamma, even though the lock lists alpha before beta."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    shas = {
        "beta": _publish_shared(world, "beta", "shared"),
        "gamma": _publish_shared(world, "gamma", "gamma"),
        "alpha": _publish_shared(world, "alpha", "shared"),
    }
    deps = [{"git": remote_url(name), "ref": shas[name]} for name in ("beta", "gamma", "alpha")]
    consumer = world.consumer("consumer", targets=("claude",), deps=deps)
    text, sources, lock, tree = _install(world, consumer)
    assert set(sources.values()) == {"shared"}, text

    named = world.apm(consumer, "install", "--no-policy", f"{remote_url('gamma')}#{shas['gamma']}")

    said = output(named)
    assert named.returncode == 0, said
    assert _sources(consumer) == sources, said
    assert tree_bytes(consumer) == tree, said
    assert (consumer / "apm.lock.yaml").read_bytes() == lock, said


@pytest.mark.parametrize("linked", [True, False], ids=["linked-claude", "plain-claude"])
def test_a_named_user_install_keeps_the_winner_under_a_symlinked_claude_folder(
    tmp_path: Path, apm_binary_path: Path, linked: bool
) -> None:
    """#6693 review (folder keys): with ~/.claude linked into a dotfiles folder (a
    supported user-scope layout), a named `apm install -g beta` never overwrites the
    agent alpha, declared first, holds: retained lock claims and the run's claims key
    by the same resolved folder."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    shas = {name: _publish_shared(world, name, name) for name in ("alpha", "beta")}
    home = world.isolated.home
    dotfiles = home / "dotfiles" / "claude" if linked else home / ".claude"
    dotfiles.mkdir(parents=True)
    if linked:
        (home / ".claude").symlink_to(dotfiles, target_is_directory=True)
    for name in ("alpha", "beta"):
        world.apm(home, "install", "-g", "--no-policy", f"{remote_url(name)}#{shas[name]}")
    agent = dotfiles / "agents" / "reviewer.md"
    assert agent.read_text(encoding="utf-8").endswith("SOURCE=alpha\n"), agent.read_text()
    lock = (home / ".apm" / "apm.lock.yaml").read_bytes()

    # The full pipeline integrates beta (no fast path), so the claims decide.
    world.env = {**world.env, "APM_INSTALL_FAST_PATH": "0"}
    named = world.apm(home, "install", "-g", "--no-policy", f"{remote_url('beta')}#{shas['beta']}")

    said = output(named)
    assert named.returncode == 0, said
    assert "acme/beta" in said, said
    # alpha's file is APM's: it is never called an unmanaged local file (#6610).
    assert _UNMANAGED not in said, said
    assert agent.read_text(encoding="utf-8").endswith("SOURCE=alpha\n"), said
    assert (home / ".apm" / "apm.lock.yaml").read_bytes() == lock, said


def test_four_packages_shipping_one_agent_print_one_grouped_warning_line(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7075 (record 7854087338): four declared packages ship the same agent file. The
    first declared copy is deployed and the rest are skipped, as before; install tells
    the user once for that path, as one [!] warning (the 1.0.0 level, D2) with the
    count, the kept package and the skipped ones. The per-package detail and the rename remedy appear only with
    --verbose. Control: the deployed bytes and the lockfile are the same either way."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    names = ("a", "b", "c", "d")
    deps = []
    for name in names:
        root = world.isolated.work_root / "packages" / name
        write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
        write(
            root / ".apm/agents/reviewer.agent.md",
            f"---\nname: reviewer\ndescription: R\n---\nSOURCE={name}\n",
        )
        deps.append(str(root))
    manifest = {"name": "proj", "version": "1.0.0", "targets": ["copilot"]}
    dump_yaml({**manifest, "dependencies": {"apm": deps}}, world.project / "apm.yml")
    deployed = world.project / ".github" / "agents" / "reviewer.agent.md"

    installed = world.apm("install")

    said = installed.stdout + installed.stderr
    assert installed.returncode == 0, said
    about = [line for line in said.splitlines() if "reviewer.agent.md" in line]
    assert len(about) == 1, said
    assert about[0].lstrip().startswith("[!] "), said
    assert "4 packages ship this file" in about[0], said
    kept = about[0].split("kept ", 1)[1].split("'s", 1)[0]
    skipped = about[0].split("skipped ", 1)[1].rstrip(".").split(", ")
    # A local package's label: its path, or in CI "[local-path] <folder> #<6 hex>".
    assert _local_label_folder(kept) == "a", said
    assert [_local_label_folder(label) for label in skipped] == ["b", "c", "d"], said
    assert [line for line in said.splitlines() if "[!]" in line] == about, said
    assert "Rename one of the files" not in said, said
    assert deployed.read_text(encoding="utf-8").endswith("SOURCE=a\n"), said
    lock = (world.project / "apm.lock.yaml").read_bytes()

    verbose = world.apm("install", "--verbose")

    told = verbose.stdout + verbose.stderr
    assert verbose.returncode == 0, told
    assert len([line for line in told.splitlines() if "Rename one of the files" in line]) == 3
    assert deployed.read_text(encoding="utf-8").endswith("SOURCE=a\n"), told
    assert (world.project / "apm.lock.yaml").read_bytes() == lock, told
