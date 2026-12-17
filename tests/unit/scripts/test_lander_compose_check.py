"""Lander compose check: which gates a landing needs, and what the PR's code sees.

The real-git landings are in tests/integration/test_lander_compose_check.py.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

from scripts import lander_compose_check as lander

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-ci-validation-topology"),
    pytest.mark.skipif(
        sys.platform == "win32", reason="the lander runs on the POSIX release host only"
    ),
]


@pytest.mark.parametrize(
    ("load5", "other_linter", "workers"),
    [(0.5, False, 4), (15.99, False, 4), (16.0, False, 1), (30.0, False, 1), (0.5, True, 1)],
)
def test_the_arch_linter_uses_four_workers_only_on_a_quiet_host_with_no_other_linter(
    load5: float, other_linter: bool, workers: int
) -> None:
    chosen = lander.arch_workers(load=lambda: (0.0, load5, 0.0), running=lambda: other_linter)
    assert chosen == workers


def test_the_gate_env_is_an_allowlist_with_a_throwaway_home() -> None:
    lander_env = {
        "PATH": f"bin{os.pathsep}/usr/bin{os.pathsep}.{os.pathsep}",
        "LANG": "C.UTF-8",
        "HOME": "/home/lander",
        "XDG_CONFIG_HOME": "/home/lander/.config",
        "GH_CONFIG_DIR": "/home/lander/.config/gh",
        "GH_TOKEN": "secret",
        "GITHUB_TOKEN": "secret",
        "NPM_TOKEN": "secret",
        "ADO_APM_PAT": "secret",
        "AWS_SECRET_ACCESS_KEY": "secret",
        "SSH_AUTH_SOCK": "/agent",
        "GIT_DIR": "/elsewhere",
    }
    tree = Path("/scratch/tree")
    home = Path("/scratch/home-x")

    env = lander.gate_env(tree, home, lander_env)

    assert env == {
        "PATH": "/usr/bin",
        "LANG": "C.UTF-8",
        "PYTHONPATH": f"{tree / 'src'}{os.pathsep}{tree}",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "XDG_CACHE_HOME": str(home),
        "XDG_DATA_HOME": str(home),
        "GH_CONFIG_DIR": str(home / "gh"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


ROOT = Path(__file__).resolve().parents[3]


def test_every_registry_gate_is_a_quality_module_of_this_checkout() -> None:
    assert lander.REGISTRY_GATES
    missing = [gate for gate in lander.REGISTRY_GATES if not (ROOT / gate).is_file()]
    assert missing == []


MODULES = {
    "tests/quality/test_a.py": "from tests.quality.taxonomy import behavioral_marker\n",
    "tests/quality/test_b.py": "BASELINE = 'complexity_baseline.json'\n",
    "tests/quality/test_c.py": "def test_c():\n    pass\n",
    "tests/quality/test_known_cell_closing.py": "from tests.quality import taxonomy\n",
}


@pytest.mark.parametrize(
    ("changed", "selected"),
    [
        (["docs/x.md", "src/apm_cli/x.py"], []),
        (["tests/quality/test_c.py"], ["tests/quality/test_c.py"]),
        (["tests/quality/test_gone.py"], []),  # deleted by the PR
        (["tests/quality/taxonomy.py"], ["tests/quality/test_a.py"]),
        (["tests/quality/complexity_baseline.json"], ["tests/quality/test_b.py"]),
        (["tests/quality/test_known_cell_closing.py"], []),  # a registry gate runs anyway
        (
            ["tests/quality/test_c.py", "tests/quality/taxonomy.py"],
            ["tests/quality/test_a.py", "tests/quality/test_c.py"],
        ),
    ],
)
def test_only_the_quality_modules_whose_inputs_changed_run(
    changed: list[str], selected: list[str]
) -> None:
    assert lander.quality_modules(changed, MODULES) == selected


def test_a_loaded_host_is_waited_out_before_anything_runs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    loads = iter([(30.0, 19.4, 15.0), (20.0, 16.5, 15.0), (9.0, 16.0, 15.0)])
    slept: list[float] = []

    lander.wait_for_load(load=lambda: next(loads), sleep=slept.append)

    assert slept == [30, 30]
    assert capsys.readouterr().out.splitlines() == [
        "[i] waiting: 5-minute load 19.4 > 16, sleeping 30s",
        "[i] waiting: 5-minute load 16.5 > 16, sleeping 30s",
    ]


def _runs(*runs: tuple[str, str, str, str | None]):
    def run(name: str, conclusion: str, created: str, base: str | None) -> dict:
        pulls = [] if base is None else [{"base": {"sha": base}, "head": {"sha": "h"}}]
        return {
            "id": len(created), "name": name, "conclusion": conclusion, "head_sha": "h",
            "created_at": created, "run_started_at": "9999", "pull_requests": pulls,
        }  # fmt: skip

    return lambda path: {"workflow_runs": [run(*fields) for fields in runs]}


@pytest.mark.parametrize(
    ("fetch", "cited"),
    [
        (
            _runs(
                ("CI", "success", "2026-12-16T20:00:00Z", "b1"),
                ("CI", "success", "2026-12-16T21:00:00Z", "b2"),
                ("Merge Gate", "success", "2026-12-16T22:00:00Z", "b3"),
            ),
            lander.CiRun(base="b2", run_id=20, created_at="2026-12-16T21:00:00Z"),
        ),
        (
            _runs(("CI", "success", "2026-12-16T21:00:00Z", None)),
            lander.CiRun(base=None, run_id=20, created_at="2026-12-16T21:00:00Z"),
        ),
        (_runs(("CI", "failure", "2026-12-16T21:00:00Z", "b1")), None),
        (_runs(), None),
    ],
)
def test_the_cited_run_carries_the_base_it_tested_never_a_timestamp(fetch, cited) -> None:
    assert lander.green_ci_run("h", fetch=fetch) == cited


def test_duplication_covers_the_architecture_linter_and_a_src_landing_only() -> None:
    with_src = lander.default_steps("py", 1, [], [], True, "m" * 40, "/venv/bin/ruff")
    without = lander.default_steps("py", 1, [], [], False, "m" * 40, "/venv/bin/ruff")

    (pylint,) = [step.argv for step in with_src if step.name == "pylint"]
    assert pylint[-2:] == ("src/apm_cli/", "scripts/architecture_linter/")
    assert "pylint" not in [step.name for step in without]


def test_the_trimmed_plan_keeps_only_the_registry_joins() -> None:
    steps = lander.default_steps("py", 1, ["tests/quality/test_x.py"], [], False, "m", "ruff", True)

    (registry,) = [step.argv for step in steps if step.name == "registry"]
    assert registry == (
        "py",
        "-m",
        "pytest",
        *lander.PYTEST_FLAGS,
        "-k",
        lander.TRIM_K,
        *lander.TRIM_GATES,
    )
    assert "quality" not in [step.name for step in steps]
    assert "-x" in lander.PYTEST_FLAGS


@pytest.mark.parametrize(
    ("platform", "found", "works", "sandbox"),
    [
        ("win32", {"sandbox-exec", "bwrap"}, True, None),
        ("darwin", set(), True, None),
        ("linux", set(), True, None),
        ("darwin", {"sandbox-exec"}, True, "sandbox-exec"),
        ("linux", {"bwrap"}, True, "bwrap"),
        ("darwin", {"sandbox-exec"}, False, None),  # present but cannot start a command
        ("linux", {"bwrap"}, False, None),
    ],
)
def test_a_gate_sandbox_is_the_os_one_or_none(
    tmp_path: Path, platform: str, found: set[str], works: bool, sandbox: str | None
) -> None:
    def which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name in found else None

    chosen = lander.detect_sandbox(
        tmp_path,
        home=Path("/home/lander"),
        platform=platform,
        which=which,
        probe=lambda prefix: works,
    )

    assert (chosen.name if chosen else None) == sandbox
    if sandbox == "bwrap":
        assert {"--unshare-net", "--die-with-parent"} <= set(chosen.prefix)
        assert chosen.wrap(["python", "-V"])[-2:] == ("python", "-V")


def test_the_macos_profile_denies_every_write_but_the_temp_device_and_scratch_dirs(
    tmp_path: Path,
) -> None:
    home = "/Users/lander"

    profile = lander.macos_profile(Path(home), tmp_path).splitlines()

    scratch = os.path.realpath(tmp_path)
    secrets = " ".join(
        f'(subpath "{home}/{rel}")'
        for rel in (".config/gh", ".ssh", ".copilot", "Library/Keychains")
    )
    files = f'(literal "{home}/.git-credentials") (literal "{home}/.netrc")'
    assert profile == [
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-write*)",
        '(allow file-write* (subpath "/private/var/folders") (subpath "/private/tmp")'
        f' (subpath "/dev") (subpath "{scratch}"))',
        f"(deny file-read* {secrets} {files})",
    ]


def test_the_macos_sandbox_takes_its_profile_inline_never_from_a_gate_writable_file(
    tmp_path: Path,
) -> None:
    chosen = lander.detect_sandbox(
        tmp_path,
        home=Path("/Users/lander"),
        platform="darwin",
        which=lambda name: f"/usr/bin/{name}",
        probe=lambda prefix: True,
    )

    assert chosen is not None
    assert chosen.prefix == (
        "/usr/bin/sandbox-exec",
        "-p",
        lander.macos_profile(Path("/Users/lander"), tmp_path),
    )
    assert list(tmp_path.iterdir()) == []


ROOT_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "lander_compose_check.py"


def test_no_environment_variable_selects_a_gate_sandbox() -> None:
    source = ROOT_SCRIPT.read_text(encoding="utf-8")

    env_reads = set(re.findall(r"environ\.get\(\s*\"([^\"]+)\"", source))
    env_reads |= set(re.findall(r"environ\[\s*\"([^\"]+)\"\s*\]", source))
    assert env_reads == {"TMPDIR"}
    assert "getenv(" not in source


def test_a_log_dir_a_gate_can_write_is_refused(tmp_path: Path) -> None:
    assert lander.unsafe_log_dir(tmp_path / "logs").startswith(f"--log-dir {tmp_path / 'logs'}")
    assert lander.unsafe_log_dir(Path("/srv/lander/logs")) == ""
    assert lander.unsafe_log_dir(Path("/srv/lander/logs"), Path("/srv/lander")) == (
        "--log-dir /srv/lander/logs is gate-writable (under /srv/lander)"
    )


@pytest.mark.parametrize("planted", ["file", "dir"])
def test_a_log_write_never_follows_a_planted_symlink(tmp_path: Path, planted: str) -> None:
    host = tmp_path / "host"
    host.mkdir()
    (host / "quality.log").write_text("original\n", encoding="utf-8")
    logs = tmp_path / "logs"
    if planted == "dir":
        logs.symlink_to(host)
    else:
        logs.mkdir()
        (logs / "quality.log").symlink_to(host / "quality.log")

    with pytest.raises(OSError):
        lander.write_log(logs, "quality", "PR-CONTROLLED OUTPUT")
    assert (host / "quality.log").read_text(encoding="utf-8") == "original\n"


def test_a_log_is_written_in_a_lander_owned_dir(tmp_path: Path) -> None:
    lander.write_log(tmp_path / "logs", "quality", "boom-marker\n")
    lander.write_log(tmp_path / "logs", "quality", "second run\n")  # truncates

    assert (tmp_path / "logs" / "quality.log").read_text(encoding="utf-8") == "second run\n"
