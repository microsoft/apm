"""Version management for APM CLI."""

import sys
from pathlib import Path

from apm_cli.utils.git_env import get_git_executable, git_subprocess_env

# Build-time constants (will be injected during build)
# This avoids TOML parsing overhead during runtime
__BUILD_VERSION__ = None
__BUILD_SHA__ = None

_METADATA_VERSIONS: dict = {}


def get_version() -> str:
    """
    Get the current version efficiently.

    First tries build-time constant, then installed package metadata,
    then falls back to pyproject.toml parsing (for development).

    Returns:
        str: Version string
    """
    # Use build-time constant if available (fastest path - for PyInstaller binaries)
    if __BUILD_VERSION__:
        return __BUILD_VERSION__

    # Try to get version from installed package metadata (for pip installations)
    # Skip this in frozen/PyInstaller environments to avoid import issues
    if not getattr(sys, "frozen", False):
        # Bound before the try: an interrupt inside it would leave the except
        # clause naming an unbound local (#7235). Lazy, so frozen binaries skip it.
        from importlib import metadata

        version = metadata.version
        try:
            # One distribution scan per process: a lockfile read stamps and checks
            # this version every time (#5491). Keyed on the lookup itself, so a
            # replaced ``importlib.metadata.version`` is asked again.
            cached = _METADATA_VERSIONS.get(version)
            if cached is None:
                cached = _METADATA_VERSIONS[version] = version("apm-cli")
            return cached
        except metadata.PackageNotFoundError:
            pass

    # Fallback to reading from pyproject.toml (for development/source installations)
    try:
        # Handle PyInstaller bundle vs development
        if getattr(sys, "frozen", False):
            # Running in PyInstaller bundle
            pyproject_path = Path(sys._MEIPASS) / "pyproject.toml"
        else:
            # Running in development
            pyproject_path = Path(__file__).parent.parent.parent / "pyproject.toml"

        if pyproject_path.exists():
            # Simple regex parsing instead of full TOML library
            with open(pyproject_path, encoding="utf-8") as f:
                content = f.read()

            # Look for version = "x.y.z" pattern (including PEP 440 prereleases)
            import re

            match = re.search(r'version\s*=\s*["\']([^"\']+)["\']', content)
            if match:
                version_str = match.group(1)
                # Validate PEP 440 version patterns: x.y.z or x.y.z{a|b|rc}N
                if re.match(r"^\d+\.\d+\.\d+(a\d+|b\d+|rc\d+)?$", version_str):
                    return version_str
    except Exception:
        pass

    return "unknown"


def get_build_sha() -> str:
    """Get the short git commit SHA for the current build.

    Uses the build-time constant when available (shipped binaries),
    otherwise queries git only for the checkout containing the loaded source.
    """
    if __BUILD_SHA__:
        return __BUILD_SHA__

    # Fallback: query git at runtime (development only)
    if not getattr(sys, "frozen", False):
        import subprocess
        from importlib.metadata import distributions

        try:
            module_path = Path(__file__).resolve()
            repo_root = module_path.parent.parent.parent
            if module_path != repo_root / "src" / "apm_cli" / "version.py":
                return ""
            # A wheel can overwrite tracked source via --target <checkout>/src.
            if any(
                distribution.metadata.get("Name", "").lower().replace("_", "-") == "apm-cli"
                and distribution.read_text("WHEEL") is not None
                for distribution in distributions(path=[str(module_path.parent.parent)])
            ):
                return ""

            result = subprocess.run(
                [get_git_executable(), "rev-parse", "--show-toplevel", "--short", "HEAD"],
                cwd=repo_root,
                env=git_subprocess_env(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=5,
            )
            if result.returncode == 0:
                toplevel, sha = result.stdout.strip().splitlines()
                if Path(toplevel).resolve() == repo_root:
                    tracked = subprocess.run(
                        [
                            get_git_executable(),
                            "ls-files",
                            "--error-unmatch",
                            "--",
                            "src/apm_cli/version.py",
                            "pyproject.toml",
                        ],
                        cwd=repo_root,
                        env=git_subprocess_env(),
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        timeout=5,
                    )
                    if tracked.returncode == 0:
                        return sha
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            pass
    return ""


def __getattr__(name: str) -> str:
    """``__version__`` on first use, not at import: an interrupt while the CLI is
    still importing has no handler to end it as "Aborted!" (#7235)."""
    if name == "__version__":
        return get_version()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
