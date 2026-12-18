"""Tests for build spec helper functions (build/apm.spec).

``build/apm.spec`` is a PyInstaller spec file that is executed inside the
PyInstaller runtime.  It cannot be imported normally because the PyInstaller
globals (``SPECPATH``, ``Analysis``, ``PYZ``, ``EXE``, ``COLLECT``) do not
exist outside a build context.

Strategy
--------
1. **Syntax check** -- ``compile()`` the raw spec source.  Catches any Python
   syntax errors introduced by edits.
2. **Function-level extraction** -- use ``ast`` to locate the helper function
   definitions (``is_upx_available``, ``should_use_upx``,
   ``_read_version_from_pyproject``) and ``exec`` only those definitions into a
   controlled namespace.  The rest of the spec (which uses PyInstaller globals)
   is never executed.  This is the same technique used in
   ``tests/unit/test_ssl_cert_hook.py`` for the PyInstaller runtime hook.

This approach keeps the tests hermetic, fast, and dependency-free.
"""

import ast
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.component

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _find_repo_root() -> Path:
    """Walk up from this file until pyproject.toml is found (the repo root)."""
    current = Path(__file__).resolve().parent
    for candidate in [current] + list(current.parents):  # noqa: RUF005
        if (candidate / "pyproject.toml").is_file():
            return candidate
    raise RuntimeError("Cannot locate repository root (no pyproject.toml found)")


_REPO_ROOT = _find_repo_root()
_SPEC_FILE = _REPO_ROOT / "build" / "apm.spec"


def _collect_submodule_packages(source: str) -> list[str]:
    """Return package names passed to collect_submodules() in the spec."""
    tree = ast.parse(source)
    return [
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "collect_submodules"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Constant)
    ]


def _spec_entry_parts(tree: ast.Module) -> list[str]:
    """The path segments of the spec's ``entry_point = repo_root / '...' / ...``."""
    value = next(
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and [target.id for target in node.targets if isinstance(target, ast.Name)]
        == ["entry_point"]
    )
    parts: list[str] = []
    while isinstance(value, ast.BinOp) and isinstance(value.op, ast.Div):
        parts.insert(0, value.right.value)
        value = value.left
    assert isinstance(value, ast.Name) and value.id == "repo_root"
    return parts


def _main_guard_calls(tree: ast.Module) -> list[str]:
    """The functions an ``if __name__ == "__main__":`` block calls, in order."""
    return [
        statement.value.func.id
        for node in tree.body
        if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'"
        for statement in node.body
        if isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Call)
        and isinstance(statement.value.func, ast.Name)
    ]


def _analysis_scripts(tree: ast.Module) -> list[str]:
    """The script names passed to ``Analysis([...])``, as ``str(<name>)`` calls."""
    call = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Analysis"
    )
    return [ast.unparse(item.args[0]) for item in call.args[0].elts]


def _extract_spec_helpers() -> str:
    """Return a self-contained Python source snippet with only the helper
    function definitions extracted from the spec file.

    The returned snippet can be safely ``exec``'d without any PyInstaller
    globals present.  Functions are emitted in source order so that
    ``should_use_upx`` (which calls ``is_upx_available``) is always defined
    after its dependency.
    """
    spec_source = _SPEC_FILE.read_text(encoding="utf-8")
    tree = ast.parse(spec_source)
    lines = spec_source.splitlines()

    wanted = {
        "is_upx_available",
        "should_use_upx",
        "_read_version_from_pyproject",
        "_write_build_manifest",
        "_BUILD_MANIFEST",
    }

    # Standard-library imports the helper functions rely on.
    preamble = [
        "import sys",
        "import subprocess",
        "import os",
        "from pathlib import Path",
    ]

    func_parts: list[str] = []
    for node in tree.body:  # iterate in source order
        if (isinstance(node, ast.FunctionDef) and node.name in wanted) or (
            isinstance(node, ast.Assign)
            and [getattr(target, "id", "") for target in node.targets] == ["_BUILD_MANIFEST"]
        ):
            func_src = "\n".join(lines[node.lineno - 1 : node.end_lineno])
            func_parts.append(func_src)

    if not func_parts:
        raise RuntimeError(
            f"No helper functions found in {_SPEC_FILE}. "
            "Check that 'should_use_upx' and '_read_version_from_pyproject' still exist."
        )

    return "\n\n".join(preamble + func_parts)


def _make_helpers_ns(repo_root: Path | None = None) -> dict:
    """Compile and execute the helper functions into a fresh namespace.

    ``repo_root`` is stored in the namespace for convenience  -- callers pass
    it explicitly to ``_read_version_from_pyproject(repo_root)`` at call time.
    """
    ns: dict = {"repo_root": repo_root if repo_root is not None else _REPO_ROOT}
    code = compile(_extract_spec_helpers(), "<spec_helpers>", "exec")
    exec(code, ns)  # noqa: S102
    return ns


# ---------------------------------------------------------------------------
# 1. Syntax check
# ---------------------------------------------------------------------------


class TestSpecFileSyntax:
    """The spec file must be valid Python at all times."""

    def test_spec_file_exists(self):
        assert _SPEC_FILE.is_file(), f"Expected spec file at {_SPEC_FILE}"

    def test_spec_file_compiles_without_syntax_errors(self):
        """``compile()`` the raw source  -- catches SyntaxError without executing
        any PyInstaller-specific globals."""
        source = _SPEC_FILE.read_text(encoding="utf-8")
        try:
            compile(source, str(_SPEC_FILE), "exec")
        except SyntaxError as exc:
            pytest.fail(f"build/apm.spec contains a syntax error: {exc}")

    def test_spec_file_helper_functions_are_extractable(self):
        """AST extraction must succeed and return at least two function defs."""
        snippet = _extract_spec_helpers()
        assert "def should_use_upx" in snippet
        assert "def _read_version_from_pyproject" in snippet
        assert "def is_upx_available" in snippet

    def test_pyinstaller_optimize_is_2(self):
        """Regression guard: Analysis(optimize=...) must be 2 (python -OO).

        ``optimize=2`` strips both ``assert``s and ``__doc__`` from compiled
        bytecode. Stripping ``__doc__`` keeps the PYZ string surface small,
        which is critical for avoiding the Defender ML false positive
        (Trojan:Script/Wacatac.H!ml) that affected v0.14.0 -- see #1407.

        If this test fails, do NOT just lower the value to fix #1298-style
        docstring-fallback bugs. Instead, set ``help=`` (or ``short_help=``)
        explicitly on the offending Click command; the
        ``test_every_registered_command_has_explicit_help`` test in
        ``tests/unit/test_cli_consistency.py`` enforces this contract.
        """
        source = _SPEC_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(_SPEC_FILE))
        analysis_optimize_values: list[int] = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "Analysis"
            ):
                for kw in node.keywords:
                    if kw.arg == "optimize" and isinstance(kw.value, ast.Constant):
                        analysis_optimize_values.append(kw.value.value)
        assert analysis_optimize_values, "No Analysis(optimize=...) keyword found in build/apm.spec"
        assert all(v == 2 for v in analysis_optimize_values), (
            f"Analysis(optimize=...) must be 2 (got {analysis_optimize_values}). "
            "See test docstring for context."
        )

    def test_collects_rich_unicode_data_submodules(self):
        """Rich cell-width tables dynamically import versioned Unicode modules."""
        source = _SPEC_FILE.read_text(encoding="utf-8")
        collected_packages = _collect_submodule_packages(source)

        assert collected_packages.count("rich._unicode_data") == 1

    def test_collects_command_submodules_for_lazy_dispatch(self):
        """Lazy verbs are importlib string paths; freeze the commands package."""
        source = _SPEC_FILE.read_text(encoding="utf-8")
        collected_packages = _collect_submodule_packages(source)
        assert collected_packages.count("apm_cli.commands") == 1

    def test_the_binary_freezes_the_console_script_entry(self):
        """The frozen binary and a pip install run the same entry (#5838)."""
        import tomllib

        pyproject = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        module, function = pyproject["project"]["scripts"]["apm"].split(":")
        spec = ast.parse(_SPEC_FILE.read_text(encoding="utf-8"))
        script = _REPO_ROOT.joinpath(*_spec_entry_parts(spec))
        entry = ast.parse(script.read_text(encoding="utf-8"))

        assert script == _REPO_ROOT / "src" / Path(*module.split(".")).with_suffix(".py")
        assert _main_guard_calls(entry) == [function]
        assert _analysis_scripts(spec) == ["entry_point"]

    def test_linux_bundle_excludes_host_libgcc_s(self):
        """Regression guard: the build host's libgcc_s.so.1 must not be bundled.

        aarch64 python-build-standalone libpython lists libgcc_s.so.1 as
        NEEDED, so PyInstaller copied the ubuntu-24.04-arm runner's copy
        (GLIBC_2.35) and broke the APM_MAX_GLIBC=2.28 floor (#3399).
        """
        tree = ast.parse(_SPEC_FILE.read_text(encoding="utf-8"), filename=str(_SPEC_FILE))
        excluded: set[str] = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "_exclude_libs" for t in node.targets)
                and isinstance(node.value, ast.Set)
            ):
                excluded.update(
                    elt.value for elt in node.value.elts if isinstance(elt, ast.Constant)
                )
        assert excluded, "No _exclude_libs set found in build/apm.spec"
        assert "libgcc_s.so.1" in excluded


# ---------------------------------------------------------------------------
# 2. should_use_upx()
# ---------------------------------------------------------------------------


class TestShouldUseUpx:
    """``should_use_upx()`` disables UPX on Windows, delegates on other platforms."""

    def test_returns_false_on_windows(self, monkeypatch):
        """Regression guard: UPX must be disabled on win32 to avoid AV false positives."""
        monkeypatch.setattr(sys, "platform", "win32")
        ns = _make_helpers_ns()
        result = ns["should_use_upx"]()
        assert result is False, "should_use_upx() must return False on win32"

    def test_delegates_to_is_upx_available_when_upx_present_on_linux(self, monkeypatch):
        """On Linux, should_use_upx() returns True when UPX is installed."""
        monkeypatch.setattr(sys, "platform", "linux")
        ns = _make_helpers_ns()
        ns["is_upx_available"] = lambda: True  # inject mock into helpers' namespace
        result = ns["should_use_upx"]()
        assert result is True

    def test_delegates_to_is_upx_available_when_upx_absent_on_linux(self, monkeypatch):
        """On Linux, should_use_upx() returns False when UPX is not installed."""
        monkeypatch.setattr(sys, "platform", "linux")
        ns = _make_helpers_ns()
        ns["is_upx_available"] = lambda: False
        result = ns["should_use_upx"]()
        assert result is False

    def test_delegates_to_is_upx_available_on_darwin(self, monkeypatch):
        """On macOS (darwin), should_use_upx() delegates correctly."""
        monkeypatch.setattr(sys, "platform", "darwin")
        ns = _make_helpers_ns()
        ns["is_upx_available"] = lambda: True
        assert ns["should_use_upx"]() is True

        ns["is_upx_available"] = lambda: False
        assert ns["should_use_upx"]() is False

    def test_never_calls_is_upx_available_on_windows(self, monkeypatch):
        """On win32, is_upx_available() must not be invoked at all."""
        monkeypatch.setattr(sys, "platform", "win32")
        ns = _make_helpers_ns()

        called = []
        ns["is_upx_available"] = lambda: called.append(True) or True

        result = ns["should_use_upx"]()
        assert result is False
        assert called == [], "is_upx_available() must not be called on Windows"


# ---------------------------------------------------------------------------
# 3. _read_version_from_pyproject()
# ---------------------------------------------------------------------------


class TestReadVersionFromPyproject:
    """``_read_version_from_pyproject()`` must parse semver strings robustly."""

    def test_parses_actual_pyproject_version(self):
        """Smoke-test: parses the real pyproject.toml in the repo."""
        ns = _make_helpers_ns(repo_root=_REPO_ROOT)
        result = ns["_read_version_from_pyproject"](_REPO_ROOT)
        major, minor, patch_v, build = result
        # We expect a proper semver tuple, not the zero fallback
        assert isinstance(major, int) and major >= 0
        assert isinstance(minor, int) and minor >= 0
        assert isinstance(patch_v, int) and patch_v >= 0
        assert build == 0, "Fourth element of the tuple must always be 0"
        assert (major, minor, patch_v) != (0, 0, 0), (
            "Version parsed from pyproject.toml should not be all-zeros"
        )

    def test_parses_semver_correctly(self, tmp_path):
        """Canonical semver ``major.minor.patch`` is mapped to a 4-tuple."""
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text('[project]\nversion = "1.23.4"\n', encoding="utf-8")
        ns = _make_helpers_ns(repo_root=tmp_path)
        assert ns["_read_version_from_pyproject"](tmp_path) == (1, 23, 4, 0)

    def test_parses_version_with_prerelease_suffix(self, tmp_path):
        """Pre-release suffix (``1.2.3rc1``) is ignored; only digits are kept."""
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text('[project]\nversion = "2.0.0rc1"\n', encoding="utf-8")
        ns = _make_helpers_ns(repo_root=tmp_path)
        assert ns["_read_version_from_pyproject"](tmp_path) == (2, 0, 0, 0)

    def test_returns_zero_tuple_when_pyproject_missing(self, tmp_path):
        """If pyproject.toml does not exist the function must return (0,0,0,0)."""
        ns = _make_helpers_ns(repo_root=tmp_path)  # tmp_path has no pyproject.toml
        assert ns["_read_version_from_pyproject"](tmp_path) == (0, 0, 0, 0)

    def test_returns_zero_tuple_when_version_key_absent(self, tmp_path):
        """pyproject.toml without a ``version =`` line returns (0,0,0,0)."""
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text('[project]\nname = "my-app"\n', encoding="utf-8")
        ns = _make_helpers_ns(repo_root=tmp_path)
        assert ns["_read_version_from_pyproject"](tmp_path) == (0, 0, 0, 0)

    def test_returns_zero_tuple_for_non_numeric_version(self, tmp_path):
        """A version string with no leading digit group returns (0,0,0,0)."""
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text('[project]\nversion = "alpha"\n', encoding="utf-8")
        ns = _make_helpers_ns(repo_root=tmp_path)
        assert ns["_read_version_from_pyproject"](tmp_path) == (0, 0, 0, 0)

    def test_returns_zero_tuple_for_empty_file(self, tmp_path):
        """Empty pyproject.toml (no version key) returns (0,0,0,0)."""
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text("", encoding="utf-8")
        ns = _make_helpers_ns(repo_root=tmp_path)
        assert ns["_read_version_from_pyproject"](tmp_path) == (0, 0, 0, 0)

    def test_result_is_four_tuple_of_ints(self, tmp_path):
        """Return type must always be a 4-tuple of ints."""
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text('[project]\nversion = "0.8.6"\n', encoding="utf-8")
        ns = _make_helpers_ns(repo_root=tmp_path)
        result = ns["_read_version_from_pyproject"](tmp_path)
        assert isinstance(result, tuple), "Must return a tuple"
        assert len(result) == 4, "Tuple must have exactly 4 elements"
        assert all(isinstance(x, int) for x in result), "All elements must be int"


# ---------------------------------------------------------------------------
# The build manifest the frozen identity binds (#6069, AUD B1)
# ---------------------------------------------------------------------------


class TestBuildManifest:
    """The spec writes one manifest of every bundled file into the contents directory."""

    @staticmethod
    def _bundle(root: Path) -> Path:
        (root / "_internal").mkdir(parents=True)
        (root / "apm").write_bytes(b"bootloader")
        (root / "_internal" / "LICENSE").write_text("MIT", encoding="utf-8")
        return root

    def test_the_manifest_names_every_bundled_file_by_its_hash(self, tmp_path):
        import hashlib
        import json

        bundle = self._bundle(tmp_path / "apm")
        written = _make_helpers_ns()["_write_build_manifest"](bundle, "_internal", "1.2.3", "abc")

        body = json.loads(written.read_text(encoding="utf-8"))
        assert written == bundle / "_internal" / "apm-build-manifest.json"
        assert body["version"] == "1.2.3" and body["sha"] == "abc"
        assert body["files"] == {
            "apm": hashlib.sha256(b"bootloader").hexdigest(),
            "_internal/LICENSE": hashlib.sha256(b"MIT").hexdigest(),
        }

    def test_one_changed_bundled_byte_changes_the_manifest(self, tmp_path):
        write = _make_helpers_ns()["_write_build_manifest"]
        bundle = self._bundle(tmp_path / "apm")
        before = write(bundle, "_internal", "1.2.3", "abc").read_bytes()
        (bundle / "_internal" / "LICENSE").write_text("MIT.", encoding="utf-8")

        after = write(bundle, "_internal", "1.2.3", "abc").read_bytes()

        assert after != before

    def test_the_spec_writes_the_manifest_the_runtime_reads(self):
        from apm_cli.install import verdict_record

        spec = _SPEC_FILE.read_text(encoding="utf-8")

        assert _make_helpers_ns()["_BUILD_MANIFEST"] == verdict_record.FROZEN_MANIFEST
        assert "_write_build_manifest(\n    os.path.join(DISTPATH, 'apm')," in spec
