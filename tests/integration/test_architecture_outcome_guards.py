"""Integration guardrails for install and policy outcome authorities."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest


def _write_plugin_consumer(
    tmp_path: Path, plugin_manifest: dict, *, root_manifest: bool = False
) -> tuple[Path, Path]:
    """Create a local plugin and a consumer that installs it.

    A ``.claude-plugin`` plugin installs whole at project scope (#3921); a root
    ``plugin.json`` (*root_manifest*) keeps the loose, split route.
    """
    import json

    plugin = tmp_path / "plugin"
    manifest_dir = plugin if root_manifest else plugin / ".claude-plugin"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "plugin.json").write_text(
        json.dumps(plugin_manifest),
        encoding="utf-8",
    )
    (plugin / "apm.yml").write_text(
        f"name: {plugin_manifest['name']}\nversion: {plugin_manifest.get('version', '1.0.0')}\n",
        encoding="utf-8",
    )
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    (consumer / ".claude").mkdir()
    (consumer / "apm.yml").write_text(
        "name: consumer\n"
        "version: 1.0.0\n"
        "targets: [claude]\n"
        "dependencies:\n"
        "  apm:\n"
        "    - path: ../plugin\n",
        encoding="utf-8",
    )
    return plugin, consumer


def test_install_result_disposition_owns_cli_exit_code() -> None:
    """Service classification and adapter exit translation must agree."""
    from apm_cli.install.outcome import finalize_install_result
    from apm_cli.models.results import InstallDisposition, InstallResult

    diagnostics = MagicMock(error_count=1, has_critical_security=False)
    result = finalize_install_result(
        InstallResult(diagnostics=diagnostics),
        force=False,
    )

    assert result.disposition is InstallDisposition.FAILED
    assert result.exit_code == 1


def test_missing_declared_plugin_component_fails_before_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit missing plugin path is an unsatisfied install requirement."""
    from click.testing import CliRunner

    from apm_cli.cli import cli

    plugin, consumer = _write_plugin_consumer(
        tmp_path,
        {
            "name": "missing-components",
            "version": "1.0.0",
            "agents": ["./agents/does-not-exist.agent.md"],
            "skills": ["./skills/does-not-exist"],
        },
    )
    monkeypatch.chdir(consumer)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)

    result = CliRunner().invoke(cli, ["install"])
    normalized_output = " ".join(result.output.split())

    assert result.exit_code != 0, result.output
    assert "missing-components" in result.output
    assert "agents" in result.output
    assert "./agents/does-not-exist.agent.md" in result.output
    assert "plugin root" in normalized_output
    assert "remove the declaration" in normalized_output
    assert not (consumer / "apm.lock.yaml").exists()
    assert not (consumer / ".claude" / "agents").exists()
    assert plugin.is_dir()


def test_requested_plugin_skill_with_no_match_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A named --skill miss must not become a successful no-op."""
    from click.testing import CliRunner

    from apm_cli.cli import cli

    plugin, consumer = _write_plugin_consumer(
        tmp_path,
        {
            "name": "selective-skills",
            "version": "1.0.0",
            "skills": ["./skills/engineering/tdd"],
        },
    )
    for name in ("tdd", "resolving-merge-conflicts"):
        skill = plugin / "skills" / "engineering" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
    monkeypatch.chdir(consumer)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)

    result = CliRunner().invoke(
        cli,
        ["install", "--skill", "engineering/resolving-merge-conflicts"],
    )

    assert result.exit_code != 0, result.output
    assert "engineering/resolving-merge-conflicts" in result.output
    assert "matched no declared skills" in result.output
    assert "tdd" in result.output
    assert "Run 'apm install ../plugin --skill engineering/tdd'" in " ".join(result.output.split())
    assert not (consumer / "apm.lock.yaml").exists()
    assert not (consumer / ".claude" / "skills" / "resolving-merge-conflicts").exists()


def test_declared_skills_container_is_selectable_by_skill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--skill`` must subset a plugin that declares its skills container.

    Regression for #2530: ``"skills": ["./skills/"]`` names the conventional
    container. Normalizing it under its own name left the enumerator backing
    ``--skill`` with nothing to match, so every requested name was rejected
    with ``Available: (none)`` even though a bare install deployed them all.
    """
    from click.testing import CliRunner

    from apm_cli.cli import cli

    plugin, consumer = _write_plugin_consumer(
        tmp_path,
        {
            "name": "container-skills",
            "version": "1.0.0",
            "skills": ["./skills/"],
        },
    )
    for name in ("csharp-scripts", "dotnet-pinvoke"):
        skill = plugin / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
    monkeypatch.chdir(consumer)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)

    result = CliRunner().invoke(cli, ["install", "--skill", "csharp-scripts"])

    assert result.exit_code == 0, result.output
    assert "Available: (none)" not in result.output
    deployed = consumer / ".claude" / "skills"
    assert (deployed / "csharp-scripts" / "SKILL.md").is_file()
    # Subsetting is the point: the sibling must stay out.
    assert not (deployed / "dotnet-pinvoke").exists()


def test_skill_enumeration_matches_the_directory_that_deploys(
    tmp_path: Path,
) -> None:
    """``--skill`` validation and deployment must read one routing rule.

    Regression for #2530: the enumerator carried a plugin-only branch that
    read ``.apm/skills/`` while the deploy path preferred a root ``skills/``
    bundle, so a selectable name and a deployable name could disagree. A
    non-plugin keeps root-bundle precedence -- nothing normalizes its
    ``skills/``, so the raw directory is the declaration.
    """
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.models.validation import PackageType

    package = tmp_path / "pkg"
    for name in ("alpha", "beta"):
        skill = package / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")

    info = MagicMock(install_path=package, package_type=PackageType.SKILL_BUNDLE)

    assert SkillIntegrator.skill_source_paths(package, PackageType.SKILL_BUNDLE) == {
        "alpha": package / "skills" / "alpha",
        "beta": package / "skills" / "beta",
    }
    assert SkillIntegrator.available_skill_names(info) == frozenset({"alpha", "beta"})


def test_plugin_declaration_decides_which_skills_root_copy_stays_the_source(
    tmp_path: Path,
) -> None:
    """A plugin's resolved declaration outranks its raw ``skills/`` tree.

    Regression for #2537: the raw root directory is pre-resolution input.
    Letting it decide deployed skills the manifest never declared and dropped
    declared ones living outside the conventional container.

    The root copy still supplies the *content* wherever it exists. It is
    byte-identical to the normalized one but sits a level higher, so relative
    links leaving the bundle keep resolving against the package root.
    """
    from apm_cli.deps.plugin_parser import _map_plugin_artifacts
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.models.validation import PackageType

    package = tmp_path / "plugin"
    for name in ("declared", "undeclared"):
        skill = package / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
    outside = package / "extra-skills" / "outside"
    outside.mkdir(parents=True)
    (outside / "SKILL.md").write_text("# outside\n", encoding="utf-8")
    _map_plugin_artifacts(
        package,
        package / ".apm",
        {"skills": ["./skills/declared", "./extra-skills/outside"]},
    )

    info = MagicMock(install_path=package, package_type=PackageType.MARKETPLACE_PLUGIN)

    assert SkillIntegrator.available_skill_names(info) == frozenset({"declared", "outside"})
    assert SkillIntegrator.skill_source_paths(package, PackageType.MARKETPLACE_PLUGIN) == {
        "declared": package / "skills" / "declared",
        "outside": package / "extra-skills" / "outside",
    }


def test_plugin_skill_links_leaving_the_bundle_survive_declaration_filtering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Honouring the declaration must not move where skill content is read from.

    A skill's relative link that leaves the bundle is rewritten against the
    package root. Sourcing the same skill from the normalized ``.apm/skills/``
    copy instead of the root one puts it a level deeper, so that link silently
    resolves somewhere else and lands in the target unrewritten (#2537).
    """
    from click.testing import CliRunner

    from apm_cli.cli import cli

    plugin, consumer = _write_plugin_consumer(
        tmp_path,
        {"name": "linked-skills", "version": "1.0.0", "skills": ["./skills/"]},
        root_manifest=True,
    )
    (plugin / "docs").mkdir()
    (plugin / "docs" / "guide.md").write_text("# guide\n", encoding="utf-8")
    skill = plugin / "skills" / "alpha"
    (skill / "references").mkdir(parents=True)
    (skill / "references" / "r.md").write_text("# r\n", encoding="utf-8")
    (skill / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: d\n---\n"
        "internal: [ref](references/r.md)\n"
        "escaping: [guide](../../docs/guide.md)\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(consumer)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)

    result = CliRunner().invoke(cli, ["install"])
    assert result.exit_code == 0, result.output

    deployed = consumer / ".claude" / "skills" / "alpha"
    body = (deployed / "SKILL.md").read_text(encoding="utf-8")
    assert (deployed / "references" / "r.md").is_file()
    assert "[ref](references/r.md)" in body
    # Rewritten back at the package, not left pointing inside the target tree.
    assert "../../docs/guide.md" not in body
    assert "apm_modules" in body and "docs/guide.md" in body


def test_plugin_empty_skills_declaration_resolves_to_nothing(
    tmp_path: Path,
) -> None:
    """``"skills": []`` means no skills, not "fall back to the raw tree".

    Regression for #2537: an empty resolution is a real answer. The same path
    covers a declared component rejected for escaping the plugin root, which
    must fail closed rather than deploy whatever the tree happens to hold.
    """
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.models.validation import PackageType

    package = tmp_path / "plugin"
    skill = package / "skills" / "not-declared"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# not-declared\n", encoding="utf-8")

    info = MagicMock(install_path=package, package_type=PackageType.MARKETPLACE_PLUGIN)

    assert SkillIntegrator.available_skill_names(info) == frozenset()


def test_staged_plugin_skill_is_not_promoted_after_empty_declaration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A staged normalized skill cannot bypass an empty parser receipt."""
    from click.testing import CliRunner

    from apm_cli.cli import cli

    plugin, consumer = _write_plugin_consumer(
        tmp_path,
        {"name": "staged-skills", "version": "1.0.0", "skills": []},
    )
    # An eligible apm.yml plus .apm/ is an APM package, not a plugin.
    (plugin / "apm.yml").unlink()
    staged = plugin / ".apm" / "skills" / "staged"
    staged.mkdir(parents=True)
    (staged / "SKILL.md").write_text(
        "---\nname: staged\ndescription: d\n---\n# staged\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(consumer)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)

    result = CliRunner().invoke(cli, ["install"])

    assert result.exit_code == 0, result.output
    assert "declares no deployable skills" not in result.output
    assert not (consumer / ".claude" / "skills" / "staged").exists()


def test_plugin_declaring_no_skills_says_which_ones_it_shadowed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A declaration that deploys nothing must not be indistinguishable from no skills.

    Zero deployable skills is a legitimate answer -- most plugins ship none,
    and none of them should be nagged. It stops being obvious once the package
    carries a root ``skills/`` bundle whose contents used to deploy: after
    #2537 the declaration decides, so exactly that shape needs one line
    telling "no skills by design" apart from a declaration that ate them.
    """
    from click.testing import CliRunner

    from apm_cli.cli import cli

    plugin, consumer = _write_plugin_consumer(
        tmp_path,
        {"name": "quiet-skills", "version": "1.0.0", "skills": []},
        root_manifest=True,
    )
    for name in ("alpha", "beta"):
        skill = plugin / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: d\n---\n# {name}\n", encoding="utf-8"
        )
    monkeypatch.chdir(consumer)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)

    result = CliRunner().invoke(cli, ["install"])

    assert result.exit_code == 0, result.output
    assert "declares no deployable skills" in result.output
    assert "alpha, beta" in result.output
    # The declaration is still authoritative -- the note explains, not undoes.
    assert not (consumer / ".claude" / "skills" / "alpha").exists()

    # A re-pass over the unchanged plugin says the same thing (#5838).
    again = CliRunner().invoke(cli, ["install"])
    assert again.exit_code == 0, again.output
    assert "declares no deployable skills" in again.output
    assert "alpha, beta" in again.output
    assert not (consumer / ".claude" / "skills" / "alpha").exists()


def test_plugin_without_any_skills_stays_quiet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No root bundle means nothing was shadowed, so there is nothing to say."""
    from click.testing import CliRunner

    from apm_cli.cli import cli

    plugin, consumer = _write_plugin_consumer(
        tmp_path,
        {"name": "agents-only", "version": "1.0.0"},
    )
    agents = plugin / "agents"
    agents.mkdir()
    (agents / "helper.agent.md").write_text(
        "---\nname: helper\ndescription: d\n---\n# helper\n", encoding="utf-8"
    )
    monkeypatch.chdir(consumer)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)

    result = CliRunner().invoke(cli, ["install"])

    assert result.exit_code == 0, result.output
    assert "declares no deployable skills" not in result.output


def test_skill_enumeration_falls_back_to_the_normalized_container(
    tmp_path: Path,
) -> None:
    """Parser-authorized normalized skills remain enumerable (#2530)."""
    from apm_cli.deps.plugin_parser import _map_plugin_artifacts, normalized_plugin_skill_sources
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.models.validation import PackageType

    package = tmp_path / "pkg"
    for name in ("csharp-scripts", "dotnet-pinvoke"):
        skill = package / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
    _map_plugin_artifacts(package, package / ".apm", {"skills": "./skills"})

    info = MagicMock(install_path=package, package_type=PackageType.MARKETPLACE_PLUGIN)
    expected = frozenset({"csharp-scripts", "dotnet-pinvoke"})

    # #5838: the receipt maps each skill to its source; no .apm/skills copy is made.
    assert set(normalized_plugin_skill_sources(package)[0]) == expected
    assert not (package / ".apm" / "skills").exists()
    assert SkillIntegrator.available_skill_names(info) == expected


def test_stale_persisted_skill_pin_warns_instead_of_silent_noop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A persisted skill pin that deploys nothing must remain visible."""
    from click.testing import CliRunner

    from apm_cli.cli import cli

    bundle = tmp_path / "bundle"
    skill = bundle / "skills" / "tdd"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# tdd\n", encoding="utf-8")
    (bundle / "apm.yml").write_text(
        "name: skill-bundle\nversion: 1.0.0\ndescription: local skill bundle\n",
        encoding="utf-8",
    )
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    (consumer / ".github").mkdir()
    (consumer / "apm.yml").write_text(
        "name: consumer\n"
        "version: 1.0.0\n"
        "targets: [copilot]\n"
        "dependencies:\n"
        "  apm:\n"
        "    - path: ../bundle\n"
        "      skills: [missing]\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(consumer)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)

    result = CliRunner().invoke(cli, ["install"])

    assert result.exit_code == 1, result.output
    assert "Skill selection matched no available skills" in result.output
    assert "Requested:" in result.output
    assert "missing" in result.output
    assert "Available:" in result.output
    assert "tdd" in result.output
    normalized_output = " ".join(result.output.split())
    assert (
        "Edit 'skills:' in apm.yml to use an available name or remove the filter"
        in normalized_output
    )
    assert not (consumer / ".github" / "skills" / "missing").exists()


def test_pipeline_diagnostics_make_install_exit_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real CLI adapter must use the service-owned disposition."""
    from click.testing import CliRunner

    from apm_cli.cli import cli
    from apm_cli.utils.diagnostics import DiagnosticCollector

    (tmp_path / "apm.yml").write_text(
        "name: demo\nversion: 1.0.0\ntargets: [copilot]\n",
        encoding="utf-8",
    )
    (tmp_path / ".github").mkdir()
    diagnostics = DiagnosticCollector()
    diagnostics.error("integration failed")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)
    monkeypatch.setattr(
        "apm_cli.commands.install._install_apm_packages",
        lambda *_a, **_k: (0, 0, 0, diagnostics),
    )

    result = CliRunner().invoke(cli, ["install"])

    assert result.exit_code == 1
    assert "Installation failed" in result.output
    assert "Install interrupted" not in result.output


def test_handled_install_error_uses_failure_completion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Handled errors must not be mislabeled as interruptions."""
    from click.testing import CliRunner

    from apm_cli.cli import cli

    (tmp_path / "apm.yml").write_text("name: demo\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)

    result = CliRunner().invoke(cli, ["install"])

    assert result.exit_code == 1
    assert "Install failed after" in result.output
    assert "Install interrupted" not in result.output


def _invoke_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str):
    from click.testing import CliRunner

    from apm_cli.cli import cli

    (tmp_path / "apm.yml").write_text("name: demo\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)
    return CliRunner().invoke(cli, ["install", *args])


def test_a_usage_error_before_any_work_prints_no_interruption_banner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rejected argv is not an interrupted install: Click's usage error is the whole output."""
    result = _invoke_install(
        tmp_path, monkeypatch, "--mcp", "x", "--url", "http://a", "--transport", "stdio"
    )

    assert result.exit_code == 2
    assert "stdio transport doesn't accept --url" in result.output
    assert "Install interrupted" not in result.output
    assert (tmp_path / "apm.yml").read_text(encoding="utf-8") == "name: demo\n"


def test_a_rejected_argv_has_no_side_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Argument errors come before root, replay, policy and bundle checks: nothing runs or writes."""
    replays: list[object] = []
    monkeypatch.setattr(
        "apm_cli.commands.install.replay_before_install_entry",
        lambda *args, **kwargs: replays.append(args),
    )
    (tmp_path / "apm.yml").write_text("name: demo\n", encoding="utf-8")
    before = sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*"))

    result = _invoke_install(
        tmp_path,
        monkeypatch,
        *("--root", "new-root", "--mcp", "x", "--url", "http://a", "--transport", "stdio"),
    )

    assert result.exit_code == 2, result.output
    assert "stdio transport doesn't accept --url" in result.output
    assert replays == []
    assert not (tmp_path / "new-root").exists()
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")) == before
    assert (tmp_path / "apm.yml").read_text(encoding="utf-8") == "name: demo\n"


def _archive_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A plugin-format .tar.gz in a project without apm.yml, and an empty temp root to watch."""
    import json
    import tarfile
    import tempfile

    bundle = tmp_path / "src" / "bundle"
    (bundle / "skills" / "coding").mkdir(parents=True)
    (bundle / "plugin.json").write_text(json.dumps({"name": "b", "id": "b"}), encoding="utf-8")
    (bundle / "skills" / "coding" / "SKILL.md").write_text("# Coding\n", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    archive = project / "bundle.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(bundle, arcname="bundle")
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    monkeypatch.chdir(project)
    return archive, temp_root


def test_an_archive_with_an_mcp_only_flag_is_refused_before_any_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from apm_cli.cli import cli

    archive, temp_root = _archive_bundle(tmp_path, monkeypatch)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)

    result = CliRunner().invoke(cli, ["install", archive.name, "--url", "http://a"])

    assert result.exit_code == 2, result.output
    assert "--url requires --mcp" in result.output
    assert list(temp_root.iterdir()) == []


def test_the_bootstrap_target_preflight_never_extracts_an_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its probe only asks whether the path looks like a bundle, valid or corrupt archive alike."""
    import tempfile

    from apm_cli.install.manifest_helpers import preflight_bootstrap_targets

    archive, temp_root = _archive_bundle(tmp_path, monkeypatch)
    corrupt = archive.with_name("corrupt.tar.gz")
    corrupt.write_bytes(b"not a tarball")
    extractions: list[object] = []
    real_mkdtemp = tempfile.mkdtemp

    def counted(*args, **kwargs):
        extractions.append(kwargs.get("prefix"))
        return real_mkdtemp(*args, **kwargs)

    monkeypatch.setattr(tempfile, "mkdtemp", counted)

    # None, as before, for every --target: the result never used the bundle's contents.
    for probe in (archive, corrupt):
        for target in (None, "copilot", "claude,copilot"):
            assert (
                preflight_bootstrap_targets((probe.name,), target, mcp_name=None, global_=False)
                is None
            )
    assert extractions == []
    assert list(temp_root.iterdir()) == []


def test_an_archive_bundle_install_leaves_no_extraction_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The success path: the local-bundle install alone extracts the archive and removes it."""
    from click.testing import CliRunner

    from apm_cli.cli import cli

    archive, temp_root = _archive_bundle(tmp_path, monkeypatch)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)

    result = CliRunner().invoke(cli, ["install", archive.name, "--target", "copilot"])

    # Pinned to main's transcript: the bundle path, not the bootstrap, handles --target.
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "[>] Installing local bundle from bundle.tar.gz",
        "[!] Bundle has no apm.lock.yaml -- skipping integrity check. It was produced by an "
        "older APM version or by another tool; repack it with 'apm pack' to embed an "
        "integrity manifest.",
        "[*] Created apm.yml",
        "[*] Installed 1 file(s) from local bundle",
        "  |-- 1 file(s) deployed -> .agents/skills/",
    ]
    assert list(temp_root.iterdir()) == []


def test_a_usage_error_after_the_install_wrote_keeps_the_elapsed_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control: --root creates its folder first, so F5 (#1116) still times the run."""
    result = _invoke_install(tmp_path, monkeypatch, "--root", "new-root", "--as", "x", "owner/repo")

    assert result.exit_code == 2
    assert "--as requires a local bundle path" in result.output
    assert "Install interrupted after" in result.output


def test_failed_install_does_not_fire_post_install_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Service lifecycle hooks must observe the classified result."""
    from apm_cli.install.request import InstallRequest
    from apm_cli.install.service import InstallService
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.results import InstallDisposition, InstallResult

    runner = MagicMock()
    monkeypatch.setattr(
        InstallService,
        "_build_script_runner",
        staticmethod(lambda _request: runner),
    )
    monkeypatch.setattr(
        "apm_cli.install.pipeline.run_install_pipeline",
        lambda *_a, **_k: InstallResult(
            disposition=InstallDisposition.FAILED,
            exit_code=1,
        ),
    )

    result = InstallService().run(
        InstallRequest(apm_package=APMPackage(name="demo", version="1.0.0"))
    )

    assert result.disposition is InstallDisposition.FAILED
    # pre-install goes through the runner's deferrable entry point (#6425); a
    # plain install is not deferrable. post-install never fires.
    runner.fire_pre_install.assert_called_once()
    assert runner.fire_pre_install.call_args.kwargs == {"deferrable": False}
    assert runner.fire.call_args_list == []


def test_cancelled_install_skips_mcp_and_lsp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Declining a plan must terminate all downstream mutation phases."""
    from click.testing import CliRunner

    from apm_cli.cli import cli
    from apm_cli.models.results import InstallDisposition, InstallResult

    (tmp_path / "apm.yml").write_text(
        "name: demo\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n    - owner/repo\n",
        encoding="utf-8",
    )
    (tmp_path / ".github").mkdir()
    mcp_install = MagicMock()
    lsp_install = MagicMock()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)
    monkeypatch.setattr(
        "apm_cli.commands.install._install_apm_dependencies",
        lambda *_a, **_k: InstallResult(disposition=InstallDisposition.CANCELLED),
    )
    monkeypatch.setattr("apm_cli.install.mcp.run_mcp_integration", mcp_install)
    monkeypatch.setattr("apm_cli.install.lsp.run_lsp_integration", lsp_install)

    result = CliRunner().invoke(cli, ["install"])

    assert result.exit_code == 0, result.output
    mcp_install.assert_not_called()
    lsp_install.assert_not_called()


def test_manifest_inheritance_cannot_relax_explicit_includes() -> None:
    """Either ancestor or child may tighten explicit-include enforcement."""
    from apm_cli.policy.inheritance import merge_policies
    from apm_cli.policy.schema import ApmPolicy, ManifestPolicy

    parent_true = ApmPolicy(manifest=ManifestPolicy(require_explicit_includes=True))
    child_false = ApmPolicy(manifest=ManifestPolicy(require_explicit_includes=False))
    parent_false = ApmPolicy(manifest=ManifestPolicy(require_explicit_includes=False))
    child_true = ApmPolicy(manifest=ManifestPolicy(require_explicit_includes=True))

    assert merge_policies(parent_true, child_false).manifest.require_explicit_includes
    assert merge_policies(parent_false, child_true).manifest.require_explicit_includes


def test_explicit_policy_uses_chain_aware_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Explicit leaves must resolve ancestors through the shared entry point."""
    from apm_cli.policy import discovery
    from apm_cli.policy.schema import ApmPolicy

    calls: list[str | None] = []
    leaf = discovery.PolicyFetchResult(
        policy=ApmPolicy(extends="owner/parent"),
        source="org:owner/leaf",
        outcome="found",
    )
    missing_parent = discovery.PolicyFetchResult(
        policy=None,
        source="org:owner/parent",
        outcome="cache_miss_fetch_fail",
        error="unreachable",
    )

    def fake_discover(_root, *, policy_override=None, **_kwargs):
        calls.append(policy_override)
        return leaf if len(calls) == 1 else missing_parent

    monkeypatch.setattr(discovery, "discover_policy", fake_discover)

    result = discovery.discover_policy_with_chain(
        tmp_path,
        policy_override="owner/leaf",
        no_cache=True,
    )

    assert calls == ["owner/leaf", "owner/parent"]
    assert result.outcome == "incomplete_chain"
    assert result.policy is None


@pytest.mark.req("req-pl-010")
def test_incomplete_policy_chain_always_fails_closed() -> None:
    """A partial ancestor set must never become an enforceable policy."""
    from apm_cli.install.errors import PolicyViolationError
    from apm_cli.policy.discovery import PolicyFetchResult
    from apm_cli.policy.outcome_routing import route_discovery_outcome

    result = PolicyFetchResult(
        policy=None,
        source="org:owner/leaf",
        outcome="incomplete_chain",
        error="parent unreachable",
    )

    with pytest.raises(PolicyViolationError):
        route_discovery_outcome(
            result,
            logger=MagicMock(),
            fetch_failure_default="warn",
        )


@pytest.mark.parametrize(
    ("requested", "available", "next_step"),
    (
        pytest.param(("nope",), ("beta", "alpha"), "apm install o/r#v1 --skill alpha", id="miss"),
        pytest.param(
            ("beta", "nope", "alpha"),
            ("alpha", "beta"),
            "apm install o/r#v1 --skill beta --skill alpha",
            id="partial-keeps-available",
        ),
        pytest.param(("nope",), (), "apm install o/r#v1", id="none-available"),
    ),
)
def test_requested_component_miss_names_one_runnable_install(
    requested: tuple[str, ...], available: tuple[str, ...], next_step: str
) -> None:
    """A --skill miss ends with one runnable install that selects available skills (#4206)."""
    from apm_cli.install.outcome import require_requested_components

    diagnostics = MagicMock()
    assert not require_requested_components(
        diagnostics,
        option="--skill",
        component="skill",
        requested=requested,
        available=available,
        package="o/r",
        install_spec="o/r#v1",
    )
    (message,), _kwargs = diagnostics.error.call_args
    assert message.count("Run '") == 1, message
    assert f"Run '{next_step}' to install " in message, message
