"""Unit tests for pure link classification helpers in apm_cli.compilation.link_resolver.

Covers:
- _is_external_url (various schemes, no netloc, malformed)
- _is_context_file (positive, negative)
- _is_rewritable_relative_link (empty, fragment, //, /, scheme, relative)
- _split_link_target (no delimiter, fragment, query, both)
- _remove_frontmatter
- validate_link_targets with #fragment / ?query suffixes (#3255)
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.compilation.link_resolver import (
    UnifiedLinkResolver,
    _remove_frontmatter,
    validate_link_targets,
)

pytestmark = pytest.mark.unit

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def resolver() -> UnifiedLinkResolver:
    return UnifiedLinkResolver(Path("/project"))


# ---------------------------------------------------------------------------
# _is_external_url
# ---------------------------------------------------------------------------


class TestIsExternalUrl:
    def test_http_with_netloc_is_external(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_external_url("http://example.com/path") is True

    def test_https_with_netloc_is_external(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_external_url("https://github.com/org/repo") is True

    def test_ftp_is_not_external(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_external_url("ftp://files.example.com") is False

    def test_no_scheme_is_not_external(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_external_url("relative/path.md") is False

    def test_http_without_netloc_is_not_external(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_external_url("http:relative") is False

    def test_data_scheme_is_not_external(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_external_url("data:text/html,<h1>hi</h1>") is False

    def test_javascript_scheme_is_not_external(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_external_url("javascript:alert(1)") is False

    def test_empty_string_is_not_external(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_external_url("") is False


# ---------------------------------------------------------------------------
# _is_context_file
# ---------------------------------------------------------------------------


class TestIsContextFile:
    def test_context_extension_returns_true(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_context_file("api-standards.context.md") is True

    def test_memory_extension_returns_true(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_context_file("notes.memory.md") is True

    def test_plain_md_returns_false(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_context_file("README.md") is False

    def test_uppercase_extension_returns_true(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_context_file("API.CONTEXT.MD") is True


# ---------------------------------------------------------------------------
# _is_rewritable_relative_link
# ---------------------------------------------------------------------------


class TestIsRewritableRelativeLink:
    def test_empty_returns_false(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_rewritable_relative_link("") is False

    def test_whitespace_only_returns_false(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_rewritable_relative_link("   ") is False

    def test_fragment_only_returns_false(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_rewritable_relative_link("#section") is False

    def test_protocol_relative_returns_false(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_rewritable_relative_link("//cdn.example.com/lib.js") is False

    def test_root_absolute_returns_false(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_rewritable_relative_link("/absolute/path.md") is False

    def test_http_scheme_returns_false(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_rewritable_relative_link("http://example.com") is False

    def test_relative_path_returns_true(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_rewritable_relative_link("images/logo.png") is True

    def test_dotdot_relative_returns_true(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_rewritable_relative_link("../sibling/file.md") is True

    def test_current_dir_relative_returns_true(self, resolver: UnifiedLinkResolver) -> None:
        assert resolver._is_rewritable_relative_link("./local.md") is True


# ---------------------------------------------------------------------------
# _split_link_target
# ---------------------------------------------------------------------------


class TestSplitLinkTarget:
    def test_no_delimiter_returns_full_path_and_empty(self, resolver: UnifiedLinkResolver) -> None:
        path, suffix = resolver._split_link_target("images/logo.png")
        assert path == "images/logo.png"
        assert suffix == ""

    def test_fragment_delimiter_splits_correctly(self, resolver: UnifiedLinkResolver) -> None:
        path, suffix = resolver._split_link_target("doc.md#section")
        assert path == "doc.md"
        assert suffix == "#section"

    def test_query_delimiter_splits_correctly(self, resolver: UnifiedLinkResolver) -> None:
        path, suffix = resolver._split_link_target("file.md?v=2")
        assert path == "file.md"
        assert suffix == "?v=2"

    def test_both_delimiters_splits_at_first(self, resolver: UnifiedLinkResolver) -> None:
        path, suffix = resolver._split_link_target("file.md?x=1#sec")
        assert path == "file.md"
        assert suffix == "?x=1#sec"

    def test_fragment_before_query(self, resolver: UnifiedLinkResolver) -> None:
        path, suffix = resolver._split_link_target("file.md#sec?x=1")
        assert path == "file.md"
        assert suffix == "#sec?x=1"


# ---------------------------------------------------------------------------
# Legacy functions
# ---------------------------------------------------------------------------


class TestRemoveFrontmatter:
    def test_no_frontmatter_returns_stripped_content(self) -> None:
        assert _remove_frontmatter("# Heading\n\nContent") == "# Heading\n\nContent"

    def test_frontmatter_is_stripped(self) -> None:
        content = "---\ntitle: Test\n---\n# Heading\n\nBody"
        result = _remove_frontmatter(content)
        assert "title" not in result
        assert "# Heading" in result

    def test_empty_frontmatter_is_stripped(self) -> None:
        content = "---\n---\n# Heading"
        result = _remove_frontmatter(content)
        assert result == "# Heading"

    def test_content_without_leading_dashes_unchanged(self) -> None:
        content = "# No frontmatter\n\nBody text"
        assert _remove_frontmatter(content) == content


# ---------------------------------------------------------------------------
# validate_link_targets with suffixes (#3255)
# ---------------------------------------------------------------------------


class TestValidateLinkTargetsSuffixes:
    @pytest.mark.parametrize("suffix", ["#template", "?view=full", "?view=full#template"])
    def test_existing_file_with_suffix_no_errors(self, tmp_path: Path, suffix: str) -> None:
        (tmp_path / "standards.md").write_text("content")
        errors = validate_link_targets(f"[Standards](standards.md{suffix})", tmp_path)
        assert errors == []

    @pytest.mark.parametrize("suffix", ["#template", "?view=full", "?view=full#template"])
    def test_missing_file_with_suffix_reports_path_without_suffix(
        self, tmp_path: Path, suffix: str
    ) -> None:
        errors = validate_link_targets(f"[Standards](missing.md{suffix})", tmp_path)
        assert errors == ["Referenced file not found: missing.md (in link 'Standards')"]


class TestValidateLinkTargetsWithTheCompileLookup:
    """#7157: only a link the compile rewriter resolves takes the compile lookup."""

    @pytest.mark.parametrize("link", ["file\x00.md", "arch\x00.context.md"])
    def test_a_nul_in_a_link_is_reported_never_raised(self, tmp_path: Path, link: str) -> None:
        source = tmp_path / ".apm" / "instructions" / "rules.instructions.md"
        source.parent.mkdir(parents=True)
        resolver = UnifiedLinkResolver(tmp_path)

        errors = validate_link_targets(
            f"[bad]({link})", source.parent, resolver=resolver, source_file=source
        )

        assert errors == [f"Referenced file not found: {link} (in link 'bad')"]


class TestSingleFileSuffixedContextLinks:
    """#7219: single-file compile rewrites a suffixed context link with an explicit path
    for the file it writes, and validation agrees; a bare suffixed name stays as
    written and is still named missing (#7162)."""

    @staticmethod
    def _world(tmp_path: Path) -> tuple[UnifiedLinkResolver, Path]:
        source = tmp_path / ".apm" / "instructions" / "rules.instructions.md"
        source.parent.mkdir(parents=True)
        context = tmp_path / ".apm" / "context" / "arch.context.md"
        context.parent.mkdir(parents=True)
        context.write_text("# Arch\n", encoding="utf-8")
        resolver = UnifiedLinkResolver(tmp_path)
        resolver.context_registry["arch.context.md"] = context
        resolver.context_candidates["arch.context.md"] = [context]
        return resolver, source

    @pytest.mark.parametrize(
        ("output_dir", "expected"),
        [(".", ".apm/context/arch.context.md"), (".github", "../.apm/context/arch.context.md")],
    )
    def test_an_explicit_path_is_written_for_the_output_file(
        self, tmp_path: Path, output_dir: str, expected: str
    ) -> None:
        resolver, source = self._world(tmp_path)
        content = "[a](../context/arch.context.md#intro) [b](arch.context.md?view=1)"

        out = resolver.inline_instruction_links(
            content, source, tmp_path, output_dir=tmp_path / output_dir
        )

        assert out == f"[a]({expected}#intro) [b](arch.context.md?view=1)"

    @pytest.mark.parametrize(
        ("link", "errors"),
        [
            (".apm/context/arch.context.md#intro", []),
            (
                "arch.context.md#intro",
                ["Referenced file not found: arch.context.md (in link 'x')"],
            ),
        ],
    )
    def test_validation_agrees_with_the_single_file_rewrite(
        self, tmp_path: Path, link: str, errors: list[str]
    ) -> None:
        resolver, source = self._world(tmp_path)

        found = validate_link_targets(
            f"[x]({link})", source.parent, resolver=resolver, source_file=source, single_file=True
        )

        assert found == errors


class TestCompileLookupContainment:
    """#7162: a ``../`` link out of the package is refused on its lexical path, before
    any filesystem call outside the package; a symlink out is refused once resolved."""

    @staticmethod
    def _world(tmp_path: Path) -> tuple[Path, Path, Path]:
        project = tmp_path / "project"
        source = project / ".apm" / "instructions" / "rules.instructions.md"
        source.parent.mkdir(parents=True)
        source.write_text("rules\n", encoding="utf-8")
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.context.md").write_text("secret\n", encoding="utf-8")
        return project, source, outside

    def test_a_link_out_of_the_package_touches_nothing_outside_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        project, source, outside = self._world(tmp_path)
        resolver = UnifiedLinkResolver(project)
        touched: list[str] = []
        for name in ("stat", "lstat"):
            real = getattr(os, name)

            def spy(path, *args, _real=real, **kwargs):
                if not isinstance(path, int):
                    touched.append(os.fsdecode(path))
                return _real(path, *args, **kwargs)

            monkeypatch.setattr(os, name, spy)

        found = resolver._resolve_compile_link("../../../outside/secret.context.md", source)

        monkeypatch.undo()
        assert found is None
        assert resolver.escaped_links, "the escape is named, never silently dropped"
        roots = (str(outside), str(outside.resolve()))
        assert not [path for path in touched if path.startswith(roots)], touched

    def test_a_symlink_out_of_the_package_is_refused_once_resolved(self, tmp_path: Path) -> None:
        project, source, outside = self._world(tmp_path)
        context = project / ".apm" / "context"
        context.mkdir(parents=True)
        (context / "link.context.md").symlink_to(outside / "secret.context.md")
        resolver = UnifiedLinkResolver(project)

        found = resolver._resolve_compile_link("../context/link.context.md", source)

        assert found is None
        assert resolver.escaped_links


class TestCompileLookupFaults:
    """#7162: a destination the filesystem cannot answer for, or cannot express, leaves
    the link as written; it never falls back to another file of the same name."""

    def test_a_filesystem_error_never_falls_back_to_a_registered_name(self, tmp_path: Path) -> None:
        resolver = _registered(tmp_path, _shipped(tmp_path, "pkg"))
        link = "d" * 300 + "/arch.context.md#section"

        found = resolver._resolve_compile_link(link, _instruction(tmp_path, "pkg"))

        assert found is None

    def test_a_cross_drive_context_link_stays_as_written(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apm_cli.compilation import link_resolver

        shipped = _shipped(tmp_path, "pkg")
        resolver = _registered(tmp_path, shipped)
        content = "[a](../context/arch.context.md#intro)"
        # What portable_link_relpath returns across Windows drives.
        monkeypatch.setattr(link_resolver, "portable_link_relpath", lambda *_a, **_k: None)

        rendered = resolver.resolve_links_for_compilation(
            content, _instruction(tmp_path, "pkg"), tmp_path / "AGENTS.md"
        )

        assert rendered == content


class TestDeployedLinkTargets:
    """A sibling the same install deploys is linked at its deployed copy (#5523, #5782)."""

    def _render(self, tmp_path: Path, link: str, *, frame: bool = False) -> str:
        live = tmp_path / "project"
        root = tmp_path / "scratch" if frame else live
        pkg_root = live / "apm_modules" / "_local" / "producer"
        for rel in ("skills/a/SKILL.md", "skills/b/SKILL.md", "standards/style.md"):
            (pkg_root / rel).parent.mkdir(parents=True, exist_ok=True)
            (pkg_root / rel).write_text("# x\n", encoding="utf-8")
        resolver = UnifiedLinkResolver(root)
        resolver.package_root = pkg_root
        resolver.deployment_frame = (root, live) if frame else None
        resolver.deployed_link_targets = {
            (pkg_root / "skills/b/SKILL.md").resolve(): root / ".claude/skills/b/SKILL.md"
        }
        source_file = pkg_root / "skills/a/SKILL.md"
        target_file = root / ".claude/skills/a/SKILL.md"
        return resolver.resolve_links_for_installation(
            f"See [it]({link}).", source_file, target_file
        )

    def test_the_deployed_copy_wins_and_keeps_the_fragment(self, tmp_path: Path) -> None:
        assert self._render(tmp_path, "../b/SKILL.md#usage") == "See [it](../b/SKILL.md#usage)."

    def test_replay_links_the_deployed_copy_in_live_coordinates(self, tmp_path: Path) -> None:
        installed = self._render(tmp_path, "../b/SKILL.md")
        assert self._render(tmp_path, "../b/SKILL.md", frame=True) == installed

    def test_a_sibling_the_install_does_not_deploy_falls_back(self, tmp_path: Path) -> None:
        rendered = self._render(tmp_path, "../../standards/style.md#top")
        expected = "../../../apm_modules/_local/producer/standards/style.md#top"
        assert rendered == f"See [it]({expected})."


# ---------------------------------------------------------------------------
# Compile lookup (#6035): the linking file's own path wins
# ---------------------------------------------------------------------------


def _shipped(root: Path, package: str) -> Path:
    path = root / package / ".apm" / "context" / "arch.context.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"# {package}\n", encoding="ascii")
    return path


def _instruction(root: Path, package: str) -> Path:
    path = root / package / ".apm" / "instructions" / "rules.instructions.md"
    path.parent.mkdir(parents=True)
    path.write_text("x\n", encoding="ascii")
    return path


def _registered(root: Path, *contexts: Path) -> UnifiedLinkResolver:
    from types import SimpleNamespace

    resolver = UnifiedLinkResolver(root)
    winner, *shadowed = contexts
    resolver.register_contexts(
        SimpleNamespace(
            contexts=[SimpleNamespace(file_path=winner, source="local")],
            shadowed_contexts=[SimpleNamespace(file_path=path) for path in shadowed],
        )
    )
    return resolver


class TestCompileLookup:
    def test_a_path_from_the_instruction_wins_over_the_registry(self, tmp_path: Path) -> None:
        local, shared = _shipped(tmp_path, "local"), _shipped(tmp_path, "shared")
        resolver = _registered(tmp_path, local, shared)

        found = resolver._resolve_compile_link(
            "../context/arch.context.md", _instruction(tmp_path, "shared")
        )

        assert found == shared.resolve()
        assert resolver.ambiguous_links == {}

    def test_a_bare_name_one_package_ships_falls_back_to_the_registry(self, tmp_path: Path) -> None:
        only = _shipped(tmp_path, "only")
        resolver = _registered(tmp_path, only)

        assert resolver._resolve_compile_link("arch.context.md", _instruction(tmp_path, "x")) == (
            only
        )

    def test_a_bare_name_two_packages_ship_is_ambiguous(self, tmp_path: Path) -> None:
        first, second = _shipped(tmp_path, "first"), _shipped(tmp_path, "second")
        resolver = _registered(tmp_path, first, second)

        found = resolver._resolve_compile_link("arch.context.md", _instruction(tmp_path, "x"))

        assert found is None
        assert resolver.ambiguous_links == {"arch.context.md": (first, second)}
        (warning,) = resolver.ambiguous_link_warnings()
        assert "first/.apm/context/arch.context.md" in warning
        assert "second/.apm/context/arch.context.md" in warning


class TestInstallSplitsTheLinkBeforeAnyNameLookup:
    """#7211, #7220: install classifies a link by its path part, as compile does (#7162),
    so a #fragment or ?query never reaches install's lookup by name."""

    def _install(self, tmp_path: Path, link: str) -> str:
        other = tmp_path / "shared" / ".apm" / "context" / "other.context.md"
        other.parent.mkdir(parents=True)
        other.write_text("# other\n", encoding="ascii")
        resolver = _registered(tmp_path, other)
        source = _instruction(tmp_path, "shared")
        target = tmp_path / ".github" / "instructions" / "rules.instructions.md"
        return resolver.resolve_links_for_installation(f"See [it]({link}).", source, target)

    @pytest.mark.parametrize(
        "link",
        [
            "../context/missing.context.md#sub/other.context.md",
            "../context/missing.context.md?f=other.context.md",
            "../guide.md#other.context.md",
            "arch.context.md#" + "a" * 290 + ".context.md",
        ],
        ids=["fragment-names-a-file", "query-names-a-file", "non-context-path", "long-fragment"],
    )
    def test_a_suffix_never_selects_a_file(self, tmp_path: Path, link: str) -> None:
        assert self._install(tmp_path, link) == f"See [it]({link})."

    def test_a_link_without_a_suffix_still_takes_the_registered_file(self, tmp_path: Path) -> None:
        rendered = self._install(tmp_path, "../context/missing/other.context.md")
        assert rendered == "See [it](../../shared/.apm/context/other.context.md)."

    @pytest.mark.parametrize(
        ("link", "install", "compile"),
        [
            ("arch.context.md", True, True),
            ("arch.context.md#intro", False, True),
            ("arch.context.md?v=1", False, True),
            ("missing.context.md#sub/other.context.md", False, True),
            ("guide.md#sub/other.context.md", False, False),
            ("#other.context.md", False, False),
        ],
    )
    def test_the_path_part_alone_classifies_a_context_link(
        self, link: str, install: bool, compile: bool
    ) -> None:
        resolver = UnifiedLinkResolver(Path("/project"))
        assert resolver._is_context_link(link, compile_lookup=False) is install
        assert resolver._is_context_link(link, compile_lookup=True) is compile


def _render_skill(deploy_root: Path, target_file: Path, frame, package: Path) -> str:
    """Render a skill link the way install (frame None) or the audit replay does."""
    source_file = package / ".apm" / "skills" / "p" / "SKILL.md"
    resolver = UnifiedLinkResolver(deploy_root)
    resolver.package_root = package
    resolver.deployment_package_root = package
    resolver.deployment_frame = frame
    content = "Read [the guide](../../../docs/guide.md) first."
    return resolver.resolve_links_for_installation(content, source_file, target_file)


def test_an_external_replay_root_renders_where_install_deployed_it(tmp_path: Path) -> None:
    """#7481: a skill replayed under an external target's scratch root renders the link
    install wrote under that target's recorded live root; an external replay root the
    frame does not record keeps the scratch -> deploy root mapping (QL negative control)."""
    from apm_cli.compilation.link_resolver import DeploymentFrame

    package = tmp_path / "home" / ".apm" / "apm_modules" / "_local" / "p"
    (package / ".apm" / "skills" / "p").mkdir(parents=True)
    (package / ".apm" / "skills" / "p" / "SKILL.md").write_text("x\n", encoding="ascii")
    (package / "docs").mkdir()
    (package / "docs" / "guide.md").write_text("# Guide\n", encoding="ascii")
    home, scratch = tmp_path / "home", tmp_path / "scratch"
    claude = tmp_path / "dotfiles" / "claude"
    replay_claude = scratch / ".apm-audit-targets" / "claude"
    frame = DeploymentFrame(scratch, home, [(replay_claude, claude)])
    skill = Path("skills") / "p" / "SKILL.md"

    installed = _render_skill(claude, claude / skill, None, package)
    replayed = _render_skill(scratch, replay_claude / skill, frame, package)
    assert "](../../../../home/.apm/apm_modules/_local/p/docs/guide.md)" in installed
    assert replayed == installed

    other = scratch / ".apm-audit-targets" / "other"
    unrecorded = _render_skill(scratch, other / skill, frame, package)
    as_home = _render_skill(home, home / ".apm-audit-targets" / "other" / skill, None, package)
    assert unrecorded == as_home != installed
    assert frame.to_replay(claude / skill) == replay_claude / skill
    assert frame.to_replay(home / ".claude" / skill) is None
    scratch_target, live_target = frame
    assert (scratch_target, live_target) == (scratch, home)


class TestMissingInstallContexts:
    """#7252: only a miss in install's context lookup produces a warning."""

    def test_yaml_escapes_preserve_authored_link_positions(self, tmp_path: Path) -> None:
        source = _instruction(tmp_path, "shared")
        resolver = _registered(tmp_path, _shipped(tmp_path, "shared"))
        text = (
            "---\ndescription: &info # [comment]\n"
            '  "\\u005bfirst\\u005d(guide.context.md) [ok](arch.context.md) '
            '[path](g\\u0075ide.context.md) [a \\\\[b](guide.context.md)"\n---\n'
        )
        misses = resolver.source_context_links(source, text, "", ("description",), [])
        assert [(m.label, m.position) for m in misses] == [
            ("first", text.index("\\u005d")),
            ("path", text.index("](g\\u0075ide")),
            (r"a \[b", text.index("](guide.context.md)")),
        ]

    def test_collects_misses_during_the_existing_lookup(self, tmp_path: Path, monkeypatch) -> None:
        source = _instruction(tmp_path, "shared")
        resolver = _registered(tmp_path, _shipped(tmp_path, "shared"))
        target = tmp_path / "deployed" / "rules.md"
        content = (
            "[guide](../README.md) [fragment](#missing.context.md) "
            "[url](https://example.com/missing.context.md) [anchor](gone.context.md#intro) "
            "[query](gone.context.md?x=1) [registry](../wrong/arch.context.md) "
            "``[`example`](example.context.md)`` [memo](../memory/absent.memory.md)"
        )
        # Compare to the same render without diagnostics, including filesystem probes.
        probes = []
        stat = Path.stat

        def track(path, *args, **kwargs):
            probes.append(path)
            return stat(path, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", track)
        expected = resolver.resolve_links_for_installation(content, source, target)
        baseline = probes.copy()
        probes.clear()
        missing = []
        actual = resolver.resolve_links_for_installation(
            content, source, target, missing_contexts=missing
        )
        assert probes == baseline
        assert actual == expected
        (miss,) = missing
        assert miss.position == content.index("](../memory/")
        assert (
            miss.message == "Referenced file not found: ../memory/absent.memory.md (in link 'memo')"
        )

    def test_existing_file_without_a_relative_path_is_not_missing(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        source = _instruction(tmp_path, "shared")
        resolver = _registered(tmp_path, _shipped(tmp_path, "shared"))
        monkeypatch.setattr(
            "apm_cli.compilation.link_resolver.portable_link_relpath", lambda *_: None
        )
        content = "[arch](../context/arch.context.md)"
        missing = []
        assert (
            resolver.resolve_links_for_installation(
                content, source, tmp_path / "out.md", missing_contexts=missing
            )
            == content
        )
        assert missing == []
