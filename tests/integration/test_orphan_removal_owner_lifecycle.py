"""Installed-CLI regression: every command's orphan removal comes from one owner (#4011).

Each offline preview (``apm install --dry-run``, ``apm prune --dry-run``,
``apm uninstall --dry-run``) must name exactly what the real run then removes.
Files a retained owner still deploys are kept in the preview and the real
run alike. The same owner keeps a targeted install from touching unrelated orphans,
removes unlocked ``apm_modules`` directories in prune, rescues a transitive
dependency a surviving package still declares in uninstall, and gives
``apm audit --ci`` the direct-entry projection of the install decision.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackage, LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
]

_INSTALL_FLAGS = ("--target", "claude", "--no-policy", "--parallel-downloads", "0")


@dataclass
class _Project:
    """One isolated consumer project driven through the installed CLI."""

    runner: ApmLifecycleRunner
    environment: dict[str, str]
    root: Path
    packages: dict[str, LocalPackage]

    def run(self, *arguments: str, expect: int = 0) -> CommandResult:
        result = self.runner.run(
            arguments, scenario_id="orphan-removal-owner", cwd=self.root, env=self.environment
        )
        assert result.returncode == expect, f"{result.stdout}\n{result.stderr}"
        return result

    def install(self, *arguments: str) -> CommandResult:
        return self.run("install", *arguments, *_INSTALL_FLAGS)

    def lock(self) -> dict[str, dict[str, object]]:
        lock = load_yaml(self.root / "apm.lock.yaml")
        return {entry["name"]: entry for entry in lock["dependencies"]}

    def declared(self) -> list[object]:
        return list(load_yaml(self.root / "apm.yml")["dependencies"]["apm"])

    def declaration(self, name: str) -> object:
        source = str(self.packages[name].root)
        matches = [entry for entry in self.declared() if str(entry).endswith(name)]
        assert len(matches) == 1, (source, self.declared())
        return matches[0]

    def undeclare(self, name: str) -> None:
        manifest = load_yaml(self.root / "apm.yml")
        manifest["dependencies"]["apm"] = [
            entry for entry in manifest["dependencies"]["apm"] if entry != self.declaration(name)
        ]
        dump_yaml(manifest, self.root / "apm.yml")

    def skills(self) -> set[str]:
        skills = self.root / ".claude" / "skills"
        return {path.name for path in skills.iterdir() if path.is_dir()}


_STATUS = re.compile(r"^\s*\[.\]\s*")


def _lines(output: str) -> list[str]:
    """Return output lines without their ``[i]``-style status symbol."""
    return [_STATUS.sub("", line).strip() for line in output.splitlines()]


def _listed(output: str, header: str) -> set[str]:
    """Return the ``- item`` lines that follow *header* in CLI output."""
    lines = _lines(output)
    starts = [index for index, line in enumerate(lines) if header in line]
    assert starts, f"{header!r} not in output:\n{output}"
    listed: set[str] = set()
    for line in lines[starts[0] + 1 :]:
        if not line.startswith("- "):
            break
        listed.add(line[2:].removesuffix(" (would be removed)").strip())
    return listed


def _setup(tmp_path: Path, runner: ApmLifecycleRunner) -> _Project:
    """A consumer with parent (-> dropped, shared), sibling (-> shared) and bystander."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "lifecycle", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    environment["APM_NO_CACHE"] = "1"
    environment["COLUMNS"] = "500"
    environment.pop("CLAUDE_CONFIG_DIR", None)
    factory = LocalPackageFactory(isolated.package_root)

    def package(name: str, deps: tuple[LocalPackage, ...] = ()) -> LocalPackage:
        created = factory.create(name, dependencies=tuple(str(dep.root) for dep in deps))
        factory.add_skill(
            created, name, f"---\nname: {name}\ndescription: Skill {name}\n---\n# {name}\n"
        )
        return created

    dropped = package("leaf-dropped")
    shared = package("leaf-shared")
    parent = package("parent", (dropped, shared))
    sibling = package("sibling", (shared,))
    bystander = package("bystander")
    root = isolated.work_root / "consumer"
    root.mkdir(parents=True)
    (root / "apm.yml").write_text("name: consumer\nversion: 1.0.0\n", encoding="utf-8")
    consumer = _Project(
        runner,
        environment,
        root,
        {"parent": parent, "sibling": sibling, "bystander": bystander},
    )
    # Parent first, so the shared leaf is recorded under it.
    for name in ("parent", "sibling", "bystander"):
        consumer.install(str(consumer.packages[name].root))
    assert {"parent", "leaf-dropped", "leaf-shared", "sibling", "bystander"} <= consumer.skills()
    return consumer


def test_install_and_prune_previews_match_real_runs_and_targeted_install_is_isolated(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project = _setup(tmp_path, ApmLifecycleRunner((str(apm_binary_path),)))
    bystander_files = set(project.lock()["bystander"]["deployed_files"])
    assert bystander_files
    project.undeclare("bystander")

    # A targeted install previews and removes nothing outside its subtree.
    preview = project.run("install", str(project.packages["sibling"].root), "--dry-run")
    assert "Files that would be removed" not in preview.stdout
    project.install(str(project.packages["sibling"].root))
    assert "bystander" in project.lock()
    assert all((project.root / path).exists() for path in bystander_files)

    # The full-install preview names exactly the files the real run removes.
    preview = project.run("install", "--dry-run", *_INSTALL_FLAGS)
    previewed = _listed(preview.stdout, "Files that would be removed")
    assert previewed == bystander_files
    project.install()
    assert "bystander" not in project.lock()
    assert not any((project.root / path).exists() for path in previewed)
    assert {"parent", "leaf-dropped", "leaf-shared", "sibling"} <= project.skills()

    # Prune: the uninstalled checkout plus an unlocked directory, nothing else.
    stray = project.root / "apm_modules" / "stray-org" / "stray-pkg"
    stray.mkdir(parents=True)
    (stray / "apm.yml").write_text("name: stray-pkg\nversion: 0.1.0\n", encoding="utf-8")
    preview = project.run("prune", "--dry-run")
    previewed = _listed(preview.stdout, "orphaned package(s)")
    assert "stray-org/stray-pkg" in previewed
    assert any(path.endswith("bystander") for path in previewed)
    real = project.run("prune")
    removed = {
        line.removeprefix("Removed ") for line in _lines(real.stdout) if line.startswith("Removed ")
    }
    assert removed == previewed
    assert not stray.exists()
    assert {"parent", "leaf-dropped", "leaf-shared", "sibling"} <= set(project.lock())


def test_uninstall_preview_matches_real_run_and_rescues_shared_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project = _setup(tmp_path, ApmLifecycleRunner((str(apm_binary_path),)))
    target = str(project.declaration("parent"))

    preview = project.run("uninstall", target, "--dry-run")
    previewed = _listed(preview.stdout, "Transitive dependencies that would be removed")
    # Only the exclusive leaf; the shared one is rescued in the preview too.
    assert len(previewed) == 1
    assert next(iter(previewed)).endswith("/leaf-dropped")

    project.run("uninstall", target)
    after = project.lock()
    assert "parent" not in after
    assert "leaf-dropped" not in after
    # Rescued: the surviving sibling still declares the shared leaf.
    assert "leaf-shared" in after
    assert "leaf-shared" in project.skills()
    assert "leaf-dropped" not in project.skills()


def test_install_preview_keeps_files_a_retained_owner_still_claims(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """An orphan never takes the files of the project skill that shadows its own (#5962)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "lifecycle", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    environment["APM_NO_CACHE"] = "1"
    environment["COLUMNS"] = "500"
    environment.pop("CLAUDE_CONFIG_DIR", None)
    factory = LocalPackageFactory(isolated.package_root)
    package = factory.create("claimed")
    factory.add_skill(package, "claimed", "---\nname: claimed\ndescription: pkg\n---\n# pkg\n")
    root = isolated.work_root / "consumer"
    local_skill = root / ".apm" / "skills" / "claimed"
    local_skill.mkdir(parents=True)
    (local_skill / "SKILL.md").write_text(
        "---\nname: claimed\ndescription: local\n---\n# local\n", encoding="utf-8"
    )
    (root / "apm.yml").write_text("name: consumer\nversion: 1.0.0\n", encoding="utf-8")
    project = _Project(
        ApmLifecycleRunner((str(apm_binary_path),)), environment, root, {"claimed": package}
    )
    project.install(str(package.root))
    # The project's skill shadows the dependency's: the project owns its files.
    assert not project.lock()["claimed"].get("deployed_files")
    local = load_yaml(root / "apm.lock.yaml")["local_deployed_files"]
    shared = {path for path in local if path.startswith(".claude/skills/claimed")}
    assert ".claude/skills/claimed" in shared
    project.undeclare("claimed")

    preview = project.run("install", "--dry-run", "--verbose", *_INSTALL_FLAGS)
    assert preview.returncode == 0, preview.stderr
    assert "Files that would be removed" not in preview.stdout

    project.install()
    assert "claimed" not in project.lock()
    assert all((root / path).exists() for path in shared)
    assert "# local" in (root / ".claude" / "skills" / "claimed" / "SKILL.md").read_text(
        encoding="utf-8"
    )


def test_install_preview_keeps_files_a_remaining_dependency_co_claims(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Safety retention: an orphan's file a remaining dependency also claims survives."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "lifecycle", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    environment["APM_NO_CACHE"] = "1"
    environment["COLUMNS"] = "500"
    environment.pop("CLAUDE_CONFIG_DIR", None)
    factory = LocalPackageFactory(isolated.package_root)
    packages = {}
    for name in ("first", "second"):
        packages[name] = factory.create(name)
        factory.add_skill(
            packages[name], "shared", f"---\nname: shared\ndescription: {name}\n---\n# {name}\n"
        )
    root = isolated.work_root / "consumer"
    root.mkdir(parents=True)
    (root / "apm.yml").write_text("name: consumer\nversion: 1.0.0\n", encoding="utf-8")
    project = _Project(ApmLifecycleRunner((str(apm_binary_path),)), environment, root, packages)
    project.install(str(packages["first"].root), str(packages["second"].root))
    # A lock in which both dependencies claim the same skill, as an earlier
    # release could record it: the claim the orphan shares must keep the file.
    lock_path = root / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    entries = {entry["name"]: entry for entry in lock["dependencies"]}
    owner = next(entry for entry in entries.values() if entry.get("deployed_files"))
    orphan = next(name for name, entry in entries.items() if entry is not owner)
    shared = set(owner["deployed_files"])
    assert ".claude/skills/shared" in shared
    entries[orphan]["deployed_files"] = sorted(shared)
    entries[orphan]["deployed_file_hashes"] = dict(owner.get("deployed_file_hashes") or {})
    dump_yaml(lock, lock_path)
    before = (root / ".claude" / "skills" / "shared" / "SKILL.md").read_bytes()
    project.undeclare(orphan)

    preview = project.run("install", "--dry-run", "--verbose", *_INSTALL_FLAGS)
    assert "Files that would be removed" not in preview.stdout
    kept = {
        line.removeprefix("Kept ").split(":", 1)[0]
        for line in _lines(preview.stdout)
        if line.startswith("Kept ") and line.endswith("still deployed by a remaining package.")
    }
    assert kept == shared

    project.install()
    assert orphan not in project.lock()
    assert all((root / path).exists() for path in shared)
    assert (root / ".claude" / "skills" / "shared" / "SKILL.md").read_bytes() == before


def test_install_preview_names_an_edited_orphan_it_would_keep(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R132c(3): the preview names a predicted keep once, exits 0, and the real run keeps it."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "lifecycle", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    environment["APM_NO_CACHE"] = "1"
    environment["COLUMNS"] = "500"
    environment.pop("CLAUDE_CONFIG_DIR", None)
    factory = LocalPackageFactory(isolated.package_root)
    package = factory.create("edited")
    factory.add_instruction(
        package, "style", "---\ndescription: style\napplyTo: '**'\n---\n# style\n"
    )
    root = isolated.work_root / "consumer"
    root.mkdir(parents=True)
    (root / "apm.yml").write_text("name: consumer\nversion: 1.0.0\n", encoding="utf-8")
    project = _Project(
        ApmLifecycleRunner((str(apm_binary_path),)), environment, root, {"edited": package}
    )
    project.install(str(package.root))
    hashed = sorted(project.lock()["edited"].get("deployed_file_hashes") or {})
    assert hashed, project.lock()["edited"]
    edited = hashed[0]
    target = root / edited
    target.write_text(target.read_text(encoding="utf-8") + "\nmine\n", encoding="utf-8")
    edited_bytes = target.read_bytes()
    project.undeclare("edited")
    lock_before = (root / "apm.lock.yaml").read_bytes()

    preview = project.run("install", "--dry-run", *_INSTALL_FLAGS)
    assert preview.returncode == 0, preview.stdout
    named = [line for line in preview.stdout.splitlines() if f"Would keep {edited}:" in line]
    assert len(named) == 1, preview.stdout
    assert named[0].lstrip().startswith("[!]"), named[0]
    assert "Move it aside or restore it, or delete it if you no longer need it." in named[0]
    if "Files that would be removed" in preview.stdout:
        assert edited not in _listed(preview.stdout, "Files that would be removed")
    assert target.read_bytes() == edited_bytes
    assert (root / "apm.lock.yaml").read_bytes() == lock_before

    real = project.install()
    assert real.returncode == 0, real.stdout
    assert target.read_bytes() == edited_bytes
    output = real.stdout + real.stderr
    kept = [line for line in output.splitlines() if edited in line and "[!]" in line]
    assert len(kept) == 1, output
    assert "Move it aside or restore it, or delete it if you no longer need it" in kept[0], kept[0]


def test_audit_reports_the_direct_entry_projection(tmp_path: Path, apm_binary_path: Path) -> None:
    project = _setup(tmp_path, ApmLifecycleRunner((str(apm_binary_path),)))
    project.undeclare("parent")

    audit = project.run("audit", "--ci", "--no-policy", "--format", "json", expect=1)
    payload = json.loads(audit.stdout)
    check = next(item for item in payload["checks"] if item["name"] == "no-orphaned-packages")
    # Only the undeclared direct entry; its transitive leaves belong to it.
    assert check["passed"] is False
    assert len(check["details"]) == 1
    assert check["details"][0].endswith("/parent")
