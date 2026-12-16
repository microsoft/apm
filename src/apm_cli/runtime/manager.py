"""
Runtime management functionality for APM CLI.
Handles installation, configuration, and management of AI runtimes.
"""

import logging
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import click
from colorama import Fore, Style

from ..core.remediation import LLM_TLS_BOOTSTRAP_MISSING
from ..core.tls_trust import build_child_tls_env, ensure_child_tls_bootstrap
from ..core.token_manager import setup_runtime_environment
from ..utils import executable_exclusion as _exclusion
from ..utils import git_env
from ..utils.subprocess_env import external_process_env
from .registry import get_runtime_descriptor, runtime_descriptors

# A runtime version is a value (1.0.122, latest, rust-v0.5.0), never a script
# option: it must start with a letter or digit, so ``--vanilla`` cannot be forwarded.
_RUNTIME_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]*")

logger = logging.getLogger(__name__)


def _required_helper(*names: str) -> str:
    """Return the first of *names* installed outside the project, or raise."""
    for name in names:
        path = git_env.trusted_executable(name)
        if path is not None:
            return path
    raise FileNotFoundError(
        _exclusion.not_found_message(f"{names[0]} executable not found on PATH", *names)
    )


class RuntimeManager:
    """Manages AI runtime installation and configuration via embedded scripts."""

    @property
    def _is_windows(self) -> bool:
        return sys.platform == "win32"

    def __init__(self):
        self.runtime_dir = Path.home() / ".apm" / "runtimes"
        ext = ".ps1" if sys.platform == "win32" else ".sh"
        self.supported_runtimes = {
            descriptor.name: {
                "script": f"{descriptor.setup_script}{ext}",
                "description": descriptor.description,
                "binary": descriptor.binary,
            }
            for descriptor in runtime_descriptors()
        }

    def get_embedded_script(self, script_name: str) -> str:
        """Get embedded setup script content."""
        try:
            # Try PyInstaller bundle first
            if getattr(sys, "frozen", False):
                # Running in PyInstaller bundle
                bundle_dir = Path(sys._MEIPASS)
                script_path = bundle_dir / "scripts" / "runtime" / script_name
                if script_path.exists():
                    return script_path.read_text(encoding="utf-8")

            # Fall back to direct file access for development
            # Look for scripts relative to the repo structure
            current_file = Path(__file__)
            repo_root = current_file.parent.parent.parent.parent  # Go up to repo root
            script_path = repo_root / "scripts" / "runtime" / script_name
            if script_path.exists():
                return script_path.read_text(encoding="utf-8")

            raise FileNotFoundError(f"Script not found: {script_name}")
        except Exception as e:
            click.echo(
                f"{Fore.RED}[x] Failed to load embedded script {script_name}: {e}{Style.RESET_ALL}",
                err=True,
            )
            raise RuntimeError(f"Could not load setup script: {script_name}")  # noqa: B904

    def get_common_script(self) -> str:
        """Get the common utilities script."""
        script_name = "setup-common.ps1" if self._is_windows else "setup-common.sh"
        return self.get_embedded_script(script_name)

    def get_token_helper_script(self) -> str:
        """Get the GitHub token helper script."""
        if self._is_windows:
            # On Windows, tokens are passed via environment variables directly
            return ""
        try:
            # Try PyInstaller bundle first
            if getattr(sys, "frozen", False):
                # Running in PyInstaller bundle
                bundle_dir = Path(sys._MEIPASS)
                script_path = bundle_dir / "scripts" / "github-token-helper.sh"
                if script_path.exists():
                    return script_path.read_text(encoding="utf-8")

            # Fall back to direct file access for development
            # Look for scripts relative to the repo structure
            current_file = Path(__file__)
            repo_root = current_file.parent.parent.parent.parent  # Go up to repo root
            script_path = repo_root / "scripts" / "github-token-helper.sh"
            if script_path.exists():
                return script_path.read_text(encoding="utf-8")

            raise FileNotFoundError("github-token-helper.sh not found")
        except Exception as e:
            click.echo(
                f"{Fore.RED}[x] Failed to load github-token-helper.sh: {e}{Style.RESET_ALL}",
                err=True,
            )
            raise RuntimeError("Could not load token helper script")  # noqa: B904

    def run_embedded_script(
        self, script_content: str, common_content: str, script_args: list[str] | None = None
    ) -> bool:
        """Execute an embedded setup script with common utilities."""
        script_args = script_args or []

        from ..config import get_apm_temp_dir

        with tempfile.TemporaryDirectory(dir=get_apm_temp_dir()) as temp_dir:
            temp_path = Path(temp_dir)

            if self._is_windows:
                # Write common utilities as PowerShell
                common_script = temp_path / "setup-common.ps1"
                common_script.write_text(common_content, encoding="utf-8")

                # Write GitHub token helper (empty on Windows)
                token_helper_content = self.get_token_helper_script()
                if token_helper_content:
                    token_helper_script = temp_path / "github-token-helper.ps1"
                    token_helper_script.write_text(token_helper_content, encoding="utf-8")

                # Write main script as PowerShell
                main_script = temp_path / "setup-script.ps1"
                main_script.write_text(script_content, encoding="utf-8")
            else:
                # Write common utilities as bash
                common_script = temp_path / "setup-common.sh"
                common_script.write_text(common_content, encoding="utf-8")
                common_script.chmod(0o755)

                # Write GitHub token helper
                try:
                    token_helper_content = self.get_token_helper_script()
                    token_helper_script = temp_path / "github-token-helper.sh"
                    token_helper_script.write_text(token_helper_content, encoding="utf-8")
                    token_helper_script.chmod(0o755)
                except Exception as e:
                    click.echo(
                        f"{Fore.YELLOW}[!]  Token helper not available, scripts may use fallback authentication: {e}{Style.RESET_ALL}"
                    )

                # Write main script as bash
                main_script = temp_path / "setup-script.sh"
                main_script.write_text(script_content, encoding="utf-8")
                main_script.chmod(0o755)

            # Execute script with environment that includes npm authentication
            try:
                if self._is_windows:
                    ps_cmd = _required_helper("pwsh", "powershell")
                    cmd = [  # noqa: RUF005
                        ps_cmd,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(main_script),
                    ] + script_args
                else:
                    cmd = [_required_helper("bash"), str(main_script)] + script_args  # noqa: RUF005

                # Prepare environment with GitHub tokens for all authentication needs
                # Restore the caller's loader paths so a frozen binary's bundled
                # libraries never leak into the setup script's python3/node children.
                env = external_process_env()

                # Set up comprehensive GitHub token environment for all runtimes
                # New token precedence:
                # - GITHUB_APM_PAT: APM module access
                # - GITHUB_TOKEN: User authentication for GitHub Models (Codex CLI)

                # Setup GitHub tokens using centralized manager
                env = setup_runtime_environment(env)  # Pass env to preserve CI tokens

                # Wire OS-trust child shim so the setup subprocess (and any
                # Python runtime it spawns) verifies HTTPS against the OS store.
                env = build_child_tls_env(env)
                # APM authored this script: what it calls resolves outside the project.
                env = git_env.trusted_path_environment(env)

                result = subprocess.run(
                    cmd,
                    cwd=temp_dir,
                    capture_output=False,  # Show output to user
                    text=True,
                    encoding="utf-8",
                    env=env,
                )
                return result.returncode == 0
            except Exception as e:
                click.echo(
                    f"{Fore.RED}[x] Failed to execute setup script: {e}{Style.RESET_ALL}", err=True
                )
                return False

    def setup_runtime(
        self, runtime_name: str, version: str | None = None, vanilla: bool = False
    ) -> bool:
        """Set up a specific runtime."""
        if runtime_name not in self.supported_runtimes:
            click.echo(
                f"{Fore.RED}[x] Unsupported runtime: {runtime_name}{Style.RESET_ALL}", err=True
            )
            click.echo(
                f"{Fore.BLUE}[i]  Supported runtimes: {', '.join(self.supported_runtimes.keys())}{Style.RESET_ALL}"
            )
            return False

        if version is not None and not _RUNTIME_VERSION.fullmatch(version):
            from ..utils.diagnostics import printable_ascii_text

            click.echo(
                f"{Fore.RED}[x] Invalid runtime version '{printable_ascii_text(version)}': use a version such as "
                f"1.0.122 or a tag such as latest{Style.RESET_ALL}",
                err=True,
            )
            return False

        runtime_info = self.supported_runtimes[runtime_name]
        script_name = runtime_info["script"]
        description = runtime_info["description"]

        click.echo(f"{Fore.BLUE} Setting up {runtime_name} runtime: {description}{Style.RESET_ALL}")

        if vanilla:
            click.echo(
                f"{Fore.YELLOW}[!]  Installing in vanilla mode - no APM configuration will be applied{Style.RESET_ALL}"
            )
        else:
            click.echo(
                f"{Fore.BLUE}[i]  Installing with APM defaults (GitHub Models for free access){Style.RESET_ALL}"
            )

        try:
            # Get scripts
            script_content = self.get_embedded_script(script_name)
            common_content = self.get_common_script()

            # Prepare arguments (PowerShell scripts use named params like -Version/-Vanilla)
            script_args = []
            if version:
                if self._is_windows:
                    script_args.extend(["-Version", version])
                else:
                    script_args.append(version)
            if vanilla:
                if self._is_windows:
                    script_args.append("-Vanilla")
                else:
                    script_args.append("--vanilla")

            # Run setup script
            success = self.run_embedded_script(script_content, common_content, script_args)

            if success:
                # Deliver the self-contained OS-trust bootstrap into the llm
                # runtime venv so its interpreter (which has neither apm_cli nor
                # truststore on PYTHONPATH) verifies HTTPS against the OS store.
                # Done in Python -- not the shell script -- so the shipped
                # bootstrap files resolve identically for source and frozen apm.
                if runtime_name == "llm":
                    self._install_llm_tls_bootstrap()

                click.echo(
                    f"{Fore.GREEN}[+] Successfully set up {runtime_name} runtime{Style.RESET_ALL}"
                )
                return True
            else:
                click.echo(
                    f"{Fore.RED}[x] Failed to set up {runtime_name} runtime{Style.RESET_ALL}",
                    err=True,
                )
                return False

        except Exception as e:
            click.echo(
                f"{Fore.RED}[x] Error setting up {runtime_name}: {e}{Style.RESET_ALL}", err=True
            )
            return False

    def _install_llm_tls_bootstrap(self) -> None:
        """Drop the OS-trust bootstrap into the llm runtime venv (best-effort).

        The llm venv is created by ``setup-llm.sh`` with ``truststore``
        installed; this generates the ``.pth`` and copies the bootstrap module
        into its site-packages so the child interpreter injects the OS trust
        store at startup. Silent and non-fatal -- a bootstrap failure must not
        fail runtime setup.
        """
        venv_path = self.runtime_dir / "llm-venv"
        try:
            if not ensure_child_tls_bootstrap(venv_path):
                click.echo(
                    f"{Fore.YELLOW}[!]  Could not install OS-trust bootstrap into the llm venv; "
                    f"{LLM_TLS_BOOTSTRAP_MISSING.clause()}. See: "
                    "https://microsoft.github.io/apm/troubleshooting/ssl-issues/"
                    f"{Style.RESET_ALL}"
                )
        except Exception as exc:
            logger.debug("TLS bootstrap installation raised unexpectedly: %s", exc)

    def list_runtimes(self) -> dict[str, dict[str, str]]:
        """List available and installed runtimes."""
        runtimes = {}

        for name, info in self.supported_runtimes.items():
            binary_name = info["binary"]

            # Check different installation paths based on runtime type
            # For all runtimes, check APM runtime directory first, then system PATH
            path = self._managed_binary(binary_name) or git_env.trusted_executable(binary_name)
            installed = path is not None

            runtime_status = {
                "description": info["description"],
                "installed": installed,
                "path": path,
            }

            # Try to get version if installed
            if runtime_status["installed"]:
                try:
                    version_cmd = [path, "--version"]
                    result = subprocess.run(
                        version_cmd,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        timeout=5,
                        env=external_process_env(),
                    )
                    if result.returncode == 0:
                        runtime_status["version"] = result.stdout.strip()
                except Exception:
                    runtime_status["version"] = "unknown"

            runtimes[name] = runtime_status

        return runtimes

    def is_runtime_available(self, runtime_name: str) -> bool:
        """Check if a runtime is installed and available."""
        if runtime_name not in self.supported_runtimes:
            return False

        binary_name = self.supported_runtimes[runtime_name]["binary"]

        # For all runtimes, check APM runtime directory first, then system PATH
        if self._managed_binary(binary_name) is not None:
            return True

        # Check in system PATH as fallback
        return git_env.trusted_executable(binary_name) is not None

    def _managed_binary(self, binary_name: str) -> str | None:
        """Return the APM-managed *binary_name* only while it stays inside the runtime dir."""
        from ..utils.path_security import PathTraversalError, ensure_path_within

        candidate = self.runtime_dir / binary_name
        if not candidate.is_file():
            return None
        try:
            ensure_path_within(candidate, self.runtime_dir)
        except PathTraversalError:
            return None
        return str(candidate)

    def remove_runtime(self, runtime_name: str) -> bool:
        """Remove an installed runtime."""
        if runtime_name not in self.supported_runtimes:
            click.echo(f"{Fore.RED}[x] Unknown runtime: {runtime_name}{Style.RESET_ALL}", err=True)
            return False

        descriptor = get_runtime_descriptor(runtime_name)
        if descriptor.npm_package:
            try:
                result = subprocess.run(
                    [_required_helper("npm"), "uninstall", "-g", descriptor.npm_package],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=external_process_env(),
                )
                if result.returncode == 0:
                    click.echo(
                        f"{Fore.GREEN}[+] Successfully removed {runtime_name} runtime{Style.RESET_ALL}"
                    )
                    return True
                else:
                    click.echo(
                        f"{Fore.RED}[x] Failed to remove {runtime_name}: {result.stderr}{Style.RESET_ALL}",
                        err=True,
                    )
                    return False
            except Exception as e:
                click.echo(
                    f"{Fore.RED}[x] Failed to remove {runtime_name}: {e}{Style.RESET_ALL}", err=True
                )
                return False

        # Handle other runtimes (installed in APM runtime directory)
        binary_name = self.supported_runtimes[runtime_name]["binary"]
        binary_path = self.runtime_dir / binary_name

        if not binary_path.exists():
            click.echo(
                f"{Fore.YELLOW}[!]  Runtime {runtime_name} is not installed in APM runtime directory{Style.RESET_ALL}"
            )
            return False

        try:
            if binary_path.is_file():
                binary_path.unlink()
            elif binary_path.is_dir():
                shutil.rmtree(binary_path)

            # Also remove virtual environment for LLM
            if runtime_name == "llm":
                venv_path = self.runtime_dir / "llm-venv"
                if venv_path.exists():
                    shutil.rmtree(venv_path)

            click.echo(
                f"{Fore.GREEN}[+] Successfully removed {runtime_name} runtime{Style.RESET_ALL}"
            )
            return True

        except Exception as e:
            click.echo(
                f"{Fore.RED}[x] Failed to remove {runtime_name}: {e}{Style.RESET_ALL}", err=True
            )
            return False

    def get_runtime_preference(self) -> list[str]:
        """Get the runtime preference order."""
        return [descriptor.name for descriptor in runtime_descriptors()]

    def get_available_runtime(self) -> str | None:
        """Get the first available runtime based on preference."""
        for runtime in self.get_runtime_preference():
            if self.is_runtime_available(runtime):
                return runtime
        return None
