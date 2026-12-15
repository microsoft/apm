"""Tests for path security utilities (CVE path traversal fix).

Covers:
- ensure_path_within() with various traversal payloads
- safe_rmtree() containment enforcement
- Integration with DependencyReference.parse / parse_from_dict / get_install_path
"""

import os
import shutil  # noqa: F401
from urllib.parse import urlparse

import pytest

from apm_cli.models.dependency import DependencyReference
from apm_cli.utils.path_security import (
    PathTraversalError,
    decode_url_path_segments,
    ensure_path_within,
    has_all_dot_component,
    parse_url_path_segments,
    validate_path_segments,
)

pytestmark = pytest.mark.unit

# ---------------------------------------------------------------------------
# ensure_path_within
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# safe_rmtree
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# validate_path_segments
# ---------------------------------------------------------------------------


class TestValidatePathSegments:
    """Unit tests for the validate_path_segments utility."""

    def test_accepts_clean_path(self):
        validate_path_segments("owner/repo")

    def test_accepts_single_segment(self):
        validate_path_segments("repo")

    def test_accepts_deep_path(self):
        validate_path_segments("org/project/repo/sub/dir")

    def test_rejects_dotdot(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("owner/../evil")

    def test_rejects_single_dot(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("owner/./repo")

    def test_rejects_leading_dotdot(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("../escape")

    def test_rejects_nested_dotdot(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("a/b/../../c")

    def test_rejects_backslash_dotdot(self):
        """Backslashes are normalised to forward slashes before checking."""
        with pytest.raises(PathTraversalError):
            validate_path_segments("owner\\..\\evil")

    def test_rejects_mixed_separators(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("sub\\..\\..\\esc")

    def test_empty_segments_allowed_by_default(self):
        # Double-slash produces empty segments; allowed unless reject_empty
        validate_path_segments("owner//repo")

    def test_reject_empty_catches_double_slash(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("owner//repo", reject_empty=True)

    def test_reject_empty_catches_trailing_slash(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("owner/repo/", reject_empty=True)

    def test_reject_empty_catches_leading_slash(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("/owner/repo", reject_empty=True)

    def test_reject_empty_passes_clean_path(self):
        validate_path_segments("owner/repo", reject_empty=True)

    def test_context_appears_in_message(self):
        with pytest.raises(PathTraversalError, match="repo_url"):
            validate_path_segments("a/../b", context="repo_url")

    def test_bare_dot_rejected(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments(".")

    def test_bare_dotdot_rejected(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("..")

    def test_rejects_percent_encoded_dotdot(self):
        """Round 4 panel (supply-chain required): single-pass percent-encoded
        '..' must not slip past the segment guard."""
        with pytest.raises(PathTraversalError):
            validate_path_segments("owner/%2E%2E/evil")

    def test_rejects_double_percent_encoded_dotdot(self):
        """Round 4 panel (supply-chain required): doubly percent-encoded '..'
        ('%252E%252E') must not slip past the segment guard. The guard
        iteratively unquotes each segment until stable so multi-encoded
        traversal markers cannot bypass the reject set."""
        with pytest.raises(PathTraversalError):
            validate_path_segments("owner/%252E%252E/evil")

    def test_rejects_percent_encoded_dot(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("owner/%2E/evil")

    def test_allow_current_dir_accepts_dot_segments(self):
        # ./bin/server pattern for shell command call sites
        validate_path_segments("./bin/server", allow_current_dir=True)
        validate_path_segments(".", allow_current_dir=True)
        validate_path_segments("a/./b", allow_current_dir=True)

    def test_allow_current_dir_still_rejects_dotdot(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("../escape", allow_current_dir=True)
        with pytest.raises(PathTraversalError):
            validate_path_segments("a/../b", allow_current_dir=True)

    def test_empty_string_with_reject_empty(self):
        with pytest.raises(PathTraversalError):
            validate_path_segments("", reject_empty=True)


# ---------------------------------------------------------------------------
# Strict URL-path decoding
# ---------------------------------------------------------------------------


class TestDecodeUrlPathSegments:
    """Lock strict URL decoding to one canonical safety boundary."""

    @pytest.mark.parametrize(
        ("raw_path", "expected"),
        [
            (
                "contoso/My%20Projects/_git/agent-skills",
                ("contoso", "My Projects", "_git", "agent-skills"),
            ),
            (
                "/contoso/My%20Projects/_git/agent-skills",
                ("contoso", "My Projects", "_git", "agent-skills"),
            ),
        ],
    )
    def test_decodes_safe_encoded_segments(self, raw_path: str, expected: tuple[str, ...]) -> None:
        assert decode_url_path_segments(raw_path) == expected

    def test_retains_encoded_segments_for_url_transport(self) -> None:
        raw, decoded = parse_url_path_segments("team/My%20Group")

        assert raw == ("team", "My%20Group")
        assert decoded == ("team", "My Group")

    @pytest.mark.parametrize(
        "raw_path",
        [
            "contoso/%/repo",
            "contoso/%2/repo",
            "contoso/%GG/repo",
            "contoso/%FF/repo",
            "contoso/%2F/repo",
            r"contoso/%5C/repo",
            "contoso/%00/repo",
            "contoso//repo",
            "contoso/%252E%252E/repo",
            "contoso/%252F/repo",
            "contoso/%2E%2E/repo",
        ],
    )
    def test_rejects_unsafe_or_recursive_encoded_segments(self, raw_path: str) -> None:
        with pytest.raises(PathTraversalError):
            decode_url_path_segments(raw_path)


# ---------------------------------------------------------------------------
# DependencyReference parse-time traversal rejection
# ---------------------------------------------------------------------------


class TestDependencyParseTraversalRejection:
    """Verify that parse() and parse_from_dict() reject traversal sequences."""

    def test_parse_rejects_dotdot_in_repo(self):
        with pytest.raises((ValueError, PathTraversalError)):
            DependencyReference.parse("owner/../evil")

    def test_parse_rejects_dotdot_in_virtual_path(self):
        with pytest.raises((ValueError, PathTraversalError)):
            DependencyReference.parse("owner/repo/../../etc/passwd")

    def test_parse_rejects_single_dot_segment(self):
        with pytest.raises((ValueError, PathTraversalError)):
            DependencyReference.parse("owner/./repo")

    def test_parse_from_dict_rejects_dotdot_in_path(self):
        entry = {"git": "https://github.com/owner/repo", "path": "../../etc"}
        with pytest.raises((ValueError, PathTraversalError)):
            DependencyReference.parse_from_dict(entry)

    def test_parse_from_dict_rejects_single_dot_in_path(self):
        entry = {"git": "https://github.com/owner/repo", "path": "./hidden"}
        with pytest.raises((ValueError, PathTraversalError)):
            DependencyReference.parse_from_dict(entry)

    def test_parse_from_dict_rejects_nested_dotdot(self):
        entry = {
            "git": "https://github.com/owner/repo",
            "path": "subdir/../../escape",
        }
        with pytest.raises((ValueError, PathTraversalError)):
            DependencyReference.parse_from_dict(entry)

    def test_parse_from_dict_rejects_backslash_traversal(self):
        """Windows-style backslash traversal must be caught."""
        entry = {"git": "https://github.com/owner/repo", "path": "..\\..\\etc"}
        with pytest.raises((ValueError, PathTraversalError)):
            DependencyReference.parse_from_dict(entry)

    def test_parse_from_dict_rejects_mixed_separator_traversal(self):
        entry = {"git": "https://github.com/owner/repo", "path": "sub\\..\\..\\esc"}
        with pytest.raises((ValueError, PathTraversalError)):
            DependencyReference.parse_from_dict(entry)

    def test_parse_from_dict_accepts_valid_subpath(self):
        entry = {"git": "https://github.com/owner/repo", "path": "skills/my-skill"}
        dep = DependencyReference.parse_from_dict(entry)
        assert dep.virtual_path == "skills/my-skill"
        assert dep.is_virtual is True

    def test_parse_accepts_normal_virtual_package(self):
        dep = DependencyReference.parse("owner/repo/prompts/my-file.prompt.md")
        assert dep.is_virtual is True

    def test_full_https_ado_decodes_identity_after_structural_parse(self) -> None:
        dep = DependencyReference.parse(
            "https://dev.azure.com/contoso/My%20Projects/_git/agent-skills"
        )

        assert dep.repo_url == "contoso/My Projects/agent-skills"
        assert dep.ado_organization == "contoso"
        assert dep.ado_project == "My Projects"
        assert dep.ado_repo == "agent-skills"
        parsed = urlparse(dep.to_github_url())
        assert parsed.path == "/contoso/My%20Projects/_git/agent-skills"

    def test_full_https_non_ado_keeps_encoded_transport_path(self) -> None:
        dep = DependencyReference.parse("https://gitlab.example.com/team/My%20Group")

        assert dep.repo_url == "team/My%20Group"
        parsed = urlparse(dep.to_github_url())
        assert parsed.path == "/team/My%20Group"

    @pytest.mark.parametrize(
        "url",
        [
            "https://dev.azure.com/contoso/%/_git/repo",
            "https://dev.azure.com/contoso/%FF/_git/repo",
            "https://dev.azure.com/contoso/%2F/_git/repo",
            "https://dev.azure.com/contoso/%252E%252E/_git/repo",
            "https://gitlab.example.com/team/%",
            "https://gitlab.example.com/team/%FF",
            "https://gitlab.example.com/team/%2F",
            "https://gitlab.example.com/team/%252E%252E",
        ],
    )
    def test_full_https_unsafe_encoded_path_fails_during_parse(self, url: str) -> None:
        with pytest.raises(ValueError):
            DependencyReference.parse(url)

    # --- SSH URL traversal rejection ---

    def test_ssh_parse_rejects_dotdot_in_repo(self):
        """SSH URLs with '..' traversal in the repo path must be rejected."""
        with pytest.raises(PathTraversalError):
            DependencyReference.parse("git@github.com:owner/../evil")

    def test_ssh_parse_rejects_nested_dotdot(self):
        with pytest.raises(PathTraversalError):
            DependencyReference.parse("git@github.com:org/../../etc/passwd")

    def test_ssh_parse_rejects_single_dot(self):
        with pytest.raises(PathTraversalError):
            DependencyReference.parse("git@github.com:owner/./repo")

    def test_ssh_parse_accepts_normal_url(self):
        dep = DependencyReference.parse("git@github.com:owner/repo#main")
        assert dep.repo_url == "owner/repo"
        assert dep.reference == "main"

    def test_ssh_parse_accepts_url_with_git_suffix(self):
        dep = DependencyReference.parse("git@gitlab.com:team/project.git#v1.0")
        assert dep.repo_url == "team/project"
        assert dep.reference == "v1.0"

    def test_ssh_parse_rejects_dotdot_with_alias(self):
        with pytest.raises(PathTraversalError):
            DependencyReference.parse("git@github.com:owner/../evil@my-alias")

    def test_ssh_parse_rejects_dotdot_with_reference(self):
        with pytest.raises(PathTraversalError):
            DependencyReference.parse("git@github.com:owner/../../etc#main")

    def test_ssh_parse_rejects_double_slash(self):
        with pytest.raises(PathTraversalError):
            DependencyReference.parse("git@github.com:owner//repo")

    def test_ssh_parse_rejects_trailing_slash(self):
        with pytest.raises(PathTraversalError):
            DependencyReference.parse("git@github.com:owner/repo/")


# ---------------------------------------------------------------------------
# DependencyReference.get_install_path containment
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# filesystem_containment(): the filesystem-aware containment calculation
# ---------------------------------------------------------------------------


class TestFilesystemContainment:
    """Case and Unicode spellings of a root are judged by directory identity."""

    def test_child_of_the_root_is_contained(self, tmp_path):
        from apm_cli.utils.path_security import filesystem_containment

        root = tmp_path / "project"
        (root / "bin").mkdir(parents=True)
        assert filesystem_containment(root / "bin", root) is True

    def test_sibling_of_the_root_is_outside(self, tmp_path):
        from apm_cli.utils.path_security import filesystem_containment

        root = tmp_path / "project"
        root.mkdir()
        (tmp_path / "tools").mkdir()
        assert filesystem_containment(tmp_path / "tools", root) is False

    def test_unicode_case_variant_of_the_root_is_contained(self, tmp_path, monkeypatch):
        import os

        from apm_cli.utils.path_security import filesystem_containment

        root = tmp_path / "project-\u0390"
        root.mkdir()
        variant = tmp_path / "PROJECT-\u03aa\u0301"
        variant.mkdir(exist_ok=True)
        # Stand in for a case-insensitive volume, where both spellings are one directory.
        monkeypatch.setattr(os.path, "samefile", lambda *_args: True)
        assert filesystem_containment(variant / "bin", root) is True

    def test_unverifiable_case_variant_is_unknown(self, tmp_path, monkeypatch):
        import os

        from apm_cli.utils.path_security import filesystem_containment

        # Spellings no lexical or normcase fast path folds together, on any platform.
        root = tmp_path / "project-\u0390"
        root.mkdir()
        variant = tmp_path / "PROJECT-\u03aa\u0301"

        def _unverifiable(*_args):
            raise PermissionError("cannot stat")

        monkeypatch.setattr(os.path, "samefile", _unverifiable)
        assert filesystem_containment(variant / "bin", root) is None


def test_the_refusal_names_a_link_as_printable_ascii() -> None:
    """A link name with control characters is rendered printable before display (#5215)."""
    from apm_cli.utils.path_security import symlinked_deploy_refusal

    message = symlinked_deploy_refusal("skills\x1b[31m\u202e")

    assert message.isascii() and message.isprintable()
    assert "\x1b" not in message and "\u202e" not in message


# ---------------------------------------------------------------------------
# has_symlink_component(): a Windows junction below the base is a link (#5229)
# ---------------------------------------------------------------------------


@pytest.mark.windows_compat
@pytest.mark.skipif(os.name != "nt", reason="NTFS junctions are Windows-only")
def test_a_junction_below_the_base_counts_as_a_link(tmp_path) -> None:
    import _winapi

    from apm_cli.utils.path_security import has_symlink_component

    base = tmp_path / "project"
    base.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    _winapi.CreateJunction(str(outside), str(base / "agents"))

    assert has_symlink_component(base, base / "agents" / "a.md") is True
    assert has_symlink_component(base, base / "agents" / ".." / "a.md") is True


@pytest.mark.windows_compat
@pytest.mark.skipif(os.name != "nt", reason="NTFS junctions are Windows-only")
def test_a_junctioned_base_itself_is_not_flagged(tmp_path) -> None:
    import _winapi

    from apm_cli.utils.path_security import has_symlink_component

    real = tmp_path / "real"
    (real / "agents").mkdir(parents=True)
    base = tmp_path / "junction-base"
    _winapi.CreateJunction(str(real), str(base))

    assert has_symlink_component(base, base / "agents" / "a.md") is False


def _reparse_stat(tag: int):
    """A directory lstat result carrying a reparse point with *tag* (Windows fields)."""
    import stat
    from types import SimpleNamespace

    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400, st_reparse_tag=tag)


@pytest.mark.parametrize(
    ("tag", "linked"),
    [(0xA000001D, True), (0xA0000003, True), (0x9000001A, False)],
    ids=["lx-symlink", "junction", "data-only-cloud-file"],
)
def test_a_name_surrogate_reparse_point_below_the_base_counts_as_a_link(
    tmp_path, monkeypatch, tag: int, linked: bool
) -> None:
    from pathlib import Path

    from apm_cli.utils.path_security import has_symlink_component

    base = tmp_path / "project"
    (base / "agents").mkdir(parents=True)
    reparse = base / "agents"
    real_lstat = Path.lstat

    def _lstat(self: Path, *args, **kwargs):
        return _reparse_stat(tag) if self == reparse else real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _lstat)

    assert has_symlink_component(base, reparse / "a.md") is linked


def test_stepping_back_over_a_name_surrogate_reparse_point_counts_as_a_link(
    tmp_path, monkeypatch
) -> None:
    """``..`` after a junction is judged like ``..`` after a symbolic link."""
    from pathlib import Path

    from apm_cli.utils.path_security import has_symlink_component

    base = tmp_path / "project"
    (base / "agents").mkdir(parents=True)
    reparse = base / "agents"
    real_lstat = Path.lstat

    def _lstat(self: Path, *args, **kwargs):
        return _reparse_stat(0xA0000003) if self == reparse else real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _lstat)

    assert has_symlink_component(base, reparse / ".." / "a.md") is True


@pytest.mark.parametrize(
    ("path", "min_dots", "expected"),
    [
        ("a/[...slug].astro", 1, False),
        ("a/a..b.md", 1, False),
        ("a/ /b", 1, False),
        ("a/. /b", 1, True),
        ("a/.. /b", 1, True),
        (r"a\. .\b", 1, True),
        ("a/ ../b", 1, True),
        ("a/. /b", 2, False),
        ("a/./b", 2, False),
        ("a/.. /b", 2, True),
        ("a/...  /b", 2, True),
    ],
)
def test_all_dot_components_include_trailing_dots_and_spaces(
    path: str, min_dots: int, expected: bool
) -> None:
    """A component of dots and spaces counts once it has min_dots dots (Win32 strips both)."""
    assert has_all_dot_component(path, min_dots=min_dots) is expected


@pytest.mark.parametrize(
    ("attributes", "tag", "expected"),
    [
        (0x400, 0xA0000003, True),  # mount point (directory junction)
        (0x400, 0xA000000C, True),  # symbolic link
        (0x400, 0x8000001B, False),  # app execution alias: not a name surrogate
        (0, 0xA0000003, False),  # no reparse-point attribute
        (0, 0, False),
    ],
)
def test_a_name_surrogate_reparse_point_is_a_link(
    attributes: int, tag: int, expected: bool
) -> None:
    from types import SimpleNamespace

    from apm_cli.utils.path_security import is_link_stat

    info = SimpleNamespace(st_mode=0o040755, st_file_attributes=attributes, st_reparse_tag=tag)
    assert is_link_stat(info) is expected


# -- Symlink loops at the containment owner (#6472) ---------------------------

_LOOP_REFUSAL = r"^Path '.+' is a symlink loop$"


def _loop(tmp_path, shape: str):
    """A looping path below ``root`` for *shape*, and the root."""
    from pathlib import Path

    root = tmp_path / "root"
    root.mkdir()
    a = root / "a"
    try:
        if shape == "self":
            a.symlink_to(a, target_is_directory=True)
        elif shape == "two-cycle":
            a.symlink_to(root / "b", target_is_directory=True)
            (root / "b").symlink_to(a, target_is_directory=True)
        else:
            outside = tmp_path / "outside"
            outside.mkdir()
            a.symlink_to(outside / "x", target_is_directory=True)
            (outside / "x").symlink_to(a, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")
    return Path(a) / "f", root


@pytest.mark.parametrize("shape", ["self", "two-cycle", "through-outside"])
def test_a_looping_path_is_refused_as_a_symlink_loop(tmp_path, shape: str) -> None:
    """A path whose resolution loops (``Path.resolve`` raises RuntimeError on 3.12 and
    returns the looping path on 3.13+) is refused on every Python with the existing
    refusal type, and its message says it is a loop, never that it leaves the root;
    the links are left alone."""
    path, root = _loop(tmp_path, shape)

    with pytest.raises(PathTraversalError, match=_LOOP_REFUSAL) as refused:
        ensure_path_within(path, root)

    assert str(refused.value) == f"Path '{path}' is a symlink loop"

    assert (root / "a").is_symlink()


def test_a_looping_base_is_refused_as_a_symlink_loop(tmp_path) -> None:
    """The base itself loops (``apm_modules`` replaced by a link to itself): every
    path below it is refused with the existing refusal type, naming the base."""
    base = tmp_path / "apm_modules"
    try:
        base.symlink_to(base, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")

    with pytest.raises(PathTraversalError, match=_LOOP_REFUSAL):
        ensure_path_within(base / "owner" / "repo", base)

    assert base.is_symlink()


def test_containment_of_ordinary_paths_keeps_its_result_and_syscall_cost(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control (#6472): an in-root, a missing in-root, an out-of-root path and an
    in-root link keep their verdict and their os-level stat, lstat, readlink, open
    and realpath count (the Linux kernel resolve form, measured warm)."""
    from apm_cli.utils import realpath

    root = tmp_path / "root"
    (root / "d").mkdir(parents=True)
    (root / "d" / "f").write_text("x", encoding="utf-8")
    (tmp_path / "out").mkdir()
    if not realpath.kernel_resolves() or realpath._link_free(str(root / "d" / "f")) is not True:
        pytest.skip("counts are pinned for the openat2 link-free form (Linux 5.6+, no seccomp)")
    (root / "link").symlink_to(root / "d", target_is_directory=True)
    # Warm the once-per-process /proc proof, so the counts are steady-state on any order.
    ensure_path_within(root / "link" / "f", root)
    counts: dict[str, int] = {}

    def counted(name, real):
        def call(*args, **kwargs):
            counts[name] = counts.get(name, 0) + 1
            return real(*args, **kwargs)

        return call

    cases = {
        "in": root / "d" / "f",
        "missing": root / "d" / "nope",
        "out": tmp_path / "out",
        "link": root / "link" / "f",
    }
    expected = {case: path.resolve() for case, path in cases.items()}
    for name in ("stat", "lstat", "readlink", "open"):
        monkeypatch.setattr(os, name, counted(name, getattr(os, name)))
    monkeypatch.setattr(os.path, "realpath", counted("realpath", os.path.realpath))
    observed = {}
    for case, path in cases.items():
        counts.clear()
        try:
            verdict = ensure_path_within(path, root) == expected[case]
        except PathTraversalError:
            verdict = "refused"
        observed[case] = (verdict, dict(counts))

    assert observed == {
        "in": (True, {}),
        "missing": (True, {}),
        "out": ("refused", {}),
        "link": (True, {"open": 1, "readlink": 1}),
    }
    assert (root / "link").is_symlink()
