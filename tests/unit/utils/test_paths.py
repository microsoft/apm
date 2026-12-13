"""Unit tests for portable path helpers.

Covers:
- Normal case: path under base returns relative POSIX path
- Path not under base: returns absolute POSIX path
- Nested path under base: correct relative POSIX path
- ValueError from relative_to falls back to resolved absolute POSIX
- OSError on first resolve: falls back to unresolved as_posix()
- Forward slashes used on all paths (no OS-specific separators)
"""

from __future__ import annotations

import ntpath
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

import pytest

from apm_cli.utils.paths import portable_link_relpath, portable_relpath


@pytest.mark.windows_compat
def test_portable_link_relpath_uses_forward_slashes_on_windows() -> None:
    """Generated Markdown paths stay relative and POSIX-like on Windows."""
    target = PureWindowsPath(r"C:\repo\apm_modules\MixedOrg\MixedRepo\Guide.md")
    base = PureWindowsPath(r"C:\repo\.github\instructions")

    assert portable_link_relpath(target, base, relpath=ntpath.relpath) == (
        "../../apm_modules/MixedOrg/MixedRepo/Guide.md"
    )


@pytest.mark.windows_compat
def test_portable_link_relpath_refuses_cross_drive_absolute_fallback() -> None:
    """Different Windows drives never leak an absolute path into Markdown."""
    target = PureWindowsPath(r"D:\modules\MixedOrg\MixedRepo\Guide.md")
    base = PureWindowsPath(r"C:\repo\.github\instructions")

    assert portable_link_relpath(target, base, relpath=ntpath.relpath) is None


# Entire module: this is the canonical owner of platform-independent
# relative-path formatting (microsoft/apm#2233's backslash-on-Windows
# diagnostic class). Selected by the PR-time Windows Compatibility
# Gate via `pytest -m windows_compat`; also runs on every other OS.
pytestmark = [pytest.mark.component, pytest.mark.windows_compat]


class TestPortableRelpath:
    """Tests for portable_relpath()."""

    # ------------------------------------------------------------------
    # Happy-path: path IS under base
    # ------------------------------------------------------------------

    def test_simple_relative(self, tmp_path: Path) -> None:
        """Direct child path returns a single-segment POSIX string."""
        child = tmp_path / "sub" / "file.md"
        child.parent.mkdir(parents=True, exist_ok=True)
        child.touch()
        result = portable_relpath(child, tmp_path)
        assert result == "sub/file.md"

    def test_deeply_nested_relative(self, tmp_path: Path) -> None:
        """Deeply nested path uses forward slashes throughout."""
        child = tmp_path / "a" / "b" / "c" / "d.txt"
        child.parent.mkdir(parents=True, exist_ok=True)
        child.touch()
        result = portable_relpath(child, tmp_path)
        assert result == "a/b/c/d.txt"

    def test_file_directly_in_base(self, tmp_path: Path) -> None:
        """File directly under base returns just the filename."""
        child = tmp_path / "readme.txt"
        child.touch()
        result = portable_relpath(child, tmp_path)
        assert result == "readme.txt"

    def test_same_directory_returns_dot(self, tmp_path: Path) -> None:
        """Path equal to base resolves to '.'."""
        result = portable_relpath(tmp_path, tmp_path)
        assert result == "."

    def test_no_backslashes_in_result(self, tmp_path: Path) -> None:
        """Result must never contain backslashes."""
        child = tmp_path / "x" / "y" / "z.txt"
        child.parent.mkdir(parents=True, exist_ok=True)
        child.touch()
        result = portable_relpath(child, tmp_path)
        assert "\\" not in result

    # ------------------------------------------------------------------
    # Path NOT under base: falls back to absolute POSIX
    # ------------------------------------------------------------------

    def test_path_not_under_base_returns_absolute(self, tmp_path: Path) -> None:
        """If path is not relative to base, the resolved absolute POSIX path is returned."""
        base = tmp_path / "base_dir"
        base.mkdir()
        unrelated = tmp_path / "other" / "file.txt"
        unrelated.parent.mkdir(parents=True, exist_ok=True)
        unrelated.touch()
        result = portable_relpath(unrelated, base)
        # Must be absolute on the current platform (pathlib uses the right
        # Path class for the OS, so this works for POSIX "/..." and Windows
        # "C:/..." but not drive-relative "C:foo").
        assert Path(result).is_absolute()
        # Must use forward slashes
        assert "\\" not in result
        # Must contain the filename
        assert "file.txt" in result

    # ------------------------------------------------------------------
    # ValueError fallback (relative_to raises)
    # ------------------------------------------------------------------

    def test_value_error_falls_back_to_resolved_absolute(self, tmp_path: Path) -> None:
        """ValueError from relative_to() triggers fallback to resolved absolute path."""
        child = tmp_path / "nested" / "f.txt"
        child.parent.mkdir(parents=True, exist_ok=True)
        child.touch()

        resolved_child = child.resolve()

        # Patch relative_to on the resolved object to raise ValueError
        original_resolve = Path.resolve

        def patched_resolve(self, **kwargs):  # type: ignore[override]
            result = original_resolve(self, **kwargs)

            class _NoRelativeTo(type(result)):
                def relative_to(self, *args, **kw):  # type: ignore[override]
                    raise ValueError("not relative")

            # Re-bind as subclass instance only for child path
            if str(result) == str(resolved_child):
                obj = _NoRelativeTo(str(result))
                return obj
            return result

        with patch.object(Path, "resolve", patched_resolve):
            result = portable_relpath(child, tmp_path)

        # Falls back to a resolved absolute path on the current platform
        # (handles both POSIX "/..." and Windows "C:/..."; not drive-relative).
        assert Path(result).is_absolute()
        assert "f.txt" in result

    # ------------------------------------------------------------------
    # OSError fallback (resolve raises)
    # ------------------------------------------------------------------

    def test_oserror_on_resolve_falls_back_to_as_posix(self, tmp_path: Path) -> None:
        """OSError from resolve() falls back to unresolved as_posix()."""
        child = tmp_path / "f.txt"
        child.touch()

        call_count = 0

        original_resolve = Path.resolve

        def patched_resolve(self, **kwargs):  # type: ignore[override]
            nonlocal call_count
            call_count += 1
            # Raise on first call (child.resolve()), succeed on base.resolve()
            if call_count == 1:
                raise OSError("resolve failed")
            return original_resolve(self, **kwargs)

        with patch.object(Path, "resolve", patched_resolve):
            result = portable_relpath(child, tmp_path)

        # Fell back to child.as_posix() (unresolved)
        assert "f.txt" in result

    # ------------------------------------------------------------------
    # RuntimeError fallback
    # ------------------------------------------------------------------

    def test_runtime_error_on_relative_to_falls_back(self, tmp_path: Path) -> None:
        """RuntimeError from relative_to triggers fallback."""
        child = tmp_path / "a.txt"
        child.touch()

        resolved_child = child.resolve()
        original_resolve = Path.resolve

        def patched_resolve(self, **kwargs):  # type: ignore[override]
            result = original_resolve(self, **kwargs)

            class _RuntimeRelativeTo(type(result)):
                def relative_to(self, *args, **kw):  # type: ignore[override]
                    raise RuntimeError("cross-device")

            if str(result) == str(resolved_child):
                return _RuntimeRelativeTo(str(result))
            return result

        with patch.object(Path, "resolve", patched_resolve):
            result = portable_relpath(child, tmp_path)

        assert "a.txt" in result

    def test_double_oserror_falls_back_to_as_posix(self, tmp_path: Path) -> None:
        """When both resolve() calls raise, returns path.as_posix() (deepest fallback)."""
        child = tmp_path / "f.txt"
        child.touch()

        original_resolve = Path.resolve  # noqa: F841

        def always_raise(self, **kwargs):  # type: ignore[override]
            raise OSError("resolve always fails")

        with patch.object(Path, "resolve", always_raise):
            result = portable_relpath(child, tmp_path)

        # Must fall back to unresolved as_posix
        assert "f.txt" in result
        assert "\\" not in result


def _case_insensitive(root: Path) -> bool:
    probe = root / "CaseProbe"
    probe.write_text("x")
    try:
        return (root / "caseprobe").exists()
    finally:
        probe.unlink()


class TestPhysicalAlias:
    def test_same_spelling_and_different_names_never_alias(self, tmp_path: Path) -> None:
        from apm_cli.utils.paths import physical_alias

        (tmp_path / "rules").mkdir()
        (tmp_path / "rules" / "Guide.md").write_text("g")
        (tmp_path / "rules" / "other.md").write_text("o")
        candidates = ["rules/Guide.md", "rules/other.md", "mcp://x"]
        assert physical_alias("rules/Guide.md", tmp_path, candidates) is None
        assert physical_alias("rules/missing.md", tmp_path, ["rules/MISSING.md"]) is None

    def test_case_only_spelling_aliases_only_on_case_insensitive_fs(self, tmp_path: Path) -> None:
        from apm_cli.utils.paths import physical_alias

        (tmp_path / "rules").mkdir()
        (tmp_path / "rules" / "Guide.md").write_text("g")
        result = physical_alias("rules/Guide.md", tmp_path, ["rules/guide.md"])
        if _case_insensitive(tmp_path):
            assert result == "rules/guide.md"
        else:
            assert result is None


class TestSpellingAliasIndex:
    def test_lookup_cost_is_bounded_by_matching_bucket(self, tmp_path: Path, monkeypatch) -> None:
        """Repeated lookups never rescan the inventory (O(bucket), not O(inventory))."""
        from apm_cli.utils import paths

        inventory = [f"rules/r{i}.md" for i in range(2000)]
        index = paths.SpellingAliasIndex(inventory)
        calls = {"key": 0, "samefile": 0}
        real_key = paths._spelling_key
        monkeypatch.setattr(
            paths,
            "_spelling_key",
            lambda p: calls.__setitem__("key", calls["key"] + 1) or real_key(p),
        )
        monkeypatch.setattr(
            paths.os.path,
            "samefile",
            lambda a, b: calls.__setitem__("samefile", calls["samefile"] + 1) or False,
        )
        for i in range(200):
            assert index.alias(f"rules/other{i}.md", tmp_path) is None
        assert calls == {"key": 200, "samefile": 0}

    def test_alias_matches_physical_alias(self, tmp_path: Path) -> None:
        from apm_cli.utils.paths import SpellingAliasIndex, physical_alias

        (tmp_path / "rules").mkdir()
        (tmp_path / "rules" / "Guide.md").write_text("g")
        inventory = ["rules/guide.md", "rules/other.md"]
        expected = physical_alias("rules/Guide.md", tmp_path, inventory)
        assert SpellingAliasIndex(inventory).alias("rules/Guide.md", tmp_path) == expected


class TestStoredSpelling:
    def test_exact_and_missing_entries(self, tmp_path: Path) -> None:
        from apm_cli.utils.paths import stored_spelling

        (tmp_path / "a").mkdir()
        (tmp_path / "a" / "Guide.md").write_text("g")
        assert stored_spelling(tmp_path, "a/Guide.md") == "a/Guide.md"
        assert stored_spelling(tmp_path, "a/missing.md") is None
        assert stored_spelling(tmp_path, "a/other/x.md") is None

    def test_case_variant_returns_stored_spelling_only_when_same_entry(
        self, tmp_path: Path
    ) -> None:
        from apm_cli.utils.paths import stored_spelling

        (tmp_path / "Agents").mkdir()
        (tmp_path / "Agents" / "Helper.md").write_text("h")
        result = stored_spelling(tmp_path, "agents/helper.md")
        if _case_insensitive(tmp_path):
            assert result == "Agents/Helper.md"
        else:
            assert result is None


def test_home_is_recognized_even_when_resolving_it_fails(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6054: HOME is compared lexically first, so a resolve error never re-admits it."""
    import os as _os

    from apm_cli.utils import paths

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    real = _os.path.realpath

    def failing(path, *args, **kwargs):
        if _os.fspath(path).startswith(str(home)):
            raise OSError("resolve failed")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(_os.path, "realpath", failing)

    assert paths.is_user_home(home) is True
    assert paths.is_user_home(home / ".apm") is False
