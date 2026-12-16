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


def test_only_install_roots_strictly_inside_apm_modules_bound_a_dependency(tmp_path: Path) -> None:
    """An install path that is absolute and outside apm_modules (as a lockfile entry
    off apm_modules is reported), apm_modules itself, or a linked folder resolving to
    an ancestor of apm_modules is no install root; a real install root is kept."""
    from apm_cli.compilation.link_resolver import _contained_install_roots

    project = tmp_path / "project"
    modules = project / "apm_modules"
    (modules / "acme" / "flat").mkdir(parents=True)
    try:
        (modules / "acme" / "linked").symlink_to(project, target_is_directory=True)
        linked = ["acme/linked"]
    except OSError:
        linked = []
    names = [str(project), str(tmp_path / "elsewhere"), ".", *linked, "acme/flat"]

    roots = _contained_install_roots(names, modules)

    assert roots == ((modules / "acme" / "flat").resolve(),)
