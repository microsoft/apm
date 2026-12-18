"""Hermetic world for lockfile compatibility lifecycle tests (#5549).

A project depends on two local packages (``pkg`` and ``other``) and deploys to
one target. Helpers stamp the lockfile as written by a newer APM, plant fields
this APM does not know at the top level, in every dependency row and in every
deployment row, and break the format the ways 0.39.2 must still refuse.

Compatibility is decided by ``lockfile_version``, not ``apm_version``
(issue #5549 section 3): a newer writer only warns, once, on stderr.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

GUIDE = '---\napplyTo: "**"\n---\n# guide\n'
LOCK = "apm.lock.yaml"
TOP_FIELD = "future_top_field"
VENDOR_FIELD = "x-future-vendor"
DEP_FIELD = "future_dep_field"
DEPLOY_FIELD = "future_deploy_field"
UNKNOWN_FIELDS = (TOP_FIELD, DEP_FIELD, DEPLOY_FIELD)
NEWER = re.compile(
    r"\[!\][^\[]*?was written by APM (\S+?), newer than this APM (\S+?)[.;,]?(?:\s|$)"
)
_TIMING = re.compile(r"\b\d+(?:\.\d+)?m?s\b")


def collapsed(text: str) -> str:
    return " ".join(text.split())


def evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nrc={result.returncode}\n"
        f"--stdout--\n{result.stdout}\n--stderr--\n{result.stderr}"
    )


def newer_warnings(result: CommandResult) -> list[tuple[str, str]]:
    """Return ``(writer, running)`` for each newer-writer ``[!]`` line on stderr."""
    return NEWER.findall(collapsed(result.stderr))


def assert_newer_warning_once(result: CommandResult, newer: str, running: str) -> None:
    """Promise 2: exactly one ``[!]`` line on stderr, nothing on stdout, no refusal."""
    assert newer_warnings(result) == [(newer, running)], evidence(result)
    assert "lockfile_version" in collapsed(result.stderr), evidence(result)
    assert "newer than this APM" not in result.stdout, evidence(result)
    out = collapsed(result.stdout + result.stderr)
    assert "Refusing" not in out, evidence(result)
    assert "will refuse until" not in out, evidence(result)


def assert_no_newer_warning(result: CommandResult) -> None:
    assert "newer than this APM" not in result.stdout + result.stderr, evidence(result)


def assert_no_move_aside(result: CommandResult) -> None:
    """Promise 4: refusals never advise moving the lockfile aside."""
    out = collapsed(result.stdout + result.stderr).lower()
    assert "aside" not in out, evidence(result)
    assert "then run 'apm lock'" not in out, evidence(result)


def normalized(text: str, roots: tuple[Path, ...]) -> list[str]:
    """Drop per-run noise so twin runs compare.

    Absolute roots and timings differ per run, and dependencies resolve in
    parallel, so line order is not part of the contract.
    """
    for root in roots:
        text = text.replace(str(root), "<root>")
    return sorted(_TIMING.sub("<t>", text).splitlines())


def durable_project_files(tree: Mapping[str, bytes]) -> dict[str, bytes]:
    """Project state a user commits: no package cache, pack output, install id or lockfile."""
    return {
        name: data
        for name, data in tree.items()
        if name.startswith("proj/")
        and not name.startswith(("proj/apm_modules/", "proj/build/", "proj/.apm-local/"))
        and name != f"proj/{LOCK}"
    }


def write_package(root: Path, name: str) -> Path:
    (root / ".apm" / "instructions").mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="utf-8")
    (root / ".apm" / "instructions" / f"{name}.instructions.md").write_text(GUIDE, "utf-8")
    return root


class CompatProject:
    """A seeded project whose lockfile the tests age, extend and corrupt."""

    def __init__(
        self,
        tmp_path: Path,
        apm_binary_path: Path,
        *,
        packages: tuple[str, ...] = ("pkg", "other"),
        targets: tuple[str, ...] | None = ("copilot",),
        env: Mapping[str, str] | None = None,
        git: bool = False,
    ) -> None:
        self.isolated = IsolatedApmEnvironment.create(
            tmp_path.resolve() / "isolated", base_env=dict(os.environ)
        )
        self.git = git
        self.env = self.isolated.subprocess_env()
        if git:
            # ``apm pack`` refuses local path dependencies: serve packages from
            # local bare repos behind https://github.com/test/<name>.
            from tests.utils.local_git_repository import LocalGitRepositoryFactory

            factory = LocalGitRepositoryFactory(self.isolated.repository_root, env=self.env)
            routes = []
            for name in packages:
                source = write_package(self.isolated.package_root / name, name)
                repository = factory.create(name, source_tree=source)
                factory.commit(repository, message=f"publish {name}")
                routes.append((repository, f"https://github.com/test/{name}.git"))
            self.env = factory.url_rewrite_subprocess_env_many(routes)
        # Plain ``apm install`` is frozen under CI (install/service.py); tests opt in.
        self.env.pop("CI", None)
        self.env["COLUMNS"] = "1000"
        self.env["APM_NO_UPDATE_CHECK"] = "1"
        self.env.update(env or {})
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        self.work = self.isolated.work_root
        for name in packages:
            write_package(self.work / name, name)
        self.root = self.work / "proj"
        self.root.mkdir()
        self.targets = targets
        self.packages = list(packages)
        self.extra_manifest = ""
        self.write_manifest()
        self.lock = self.root / LOCK

    # -- manifest -------------------------------------------------------
    def write_manifest(self) -> None:
        lines = ["name: proj", "version: 1.0.0"]
        if self.targets:
            lines.append(f"targets: [{', '.join(self.targets)}]")
        if self.packages:
            lines += ["dependencies:", "  apm:"]
            lines += [
                f"    - test/{name}" if self.git else f"    - path: ../{name}"
                for name in self.packages
            ]
        (self.root / "apm.yml").write_text(
            "\n".join(lines) + "\n" + self.extra_manifest, encoding="utf-8"
        )

    def declare(self, name: str) -> None:
        if not (self.work / name).exists():
            write_package(self.work / name, name)
        self.packages.append(name)
        self.write_manifest()

    def undeclare(self, name: str) -> None:
        self.packages.remove(name)
        self.write_manifest()

    def edit_package(self, name: str, marker: str = "# changed\n") -> None:
        guide = self.work / name / ".apm" / "instructions" / f"{name}.instructions.md"
        guide.write_text(GUIDE + marker, encoding="utf-8")

    # -- commands -------------------------------------------------------
    def run(self, *args: str, env: Mapping[str, str] | None = None, cwd: Path | None = None):
        return self.runner.run(
            args,
            scenario_id=" ".join(args),
            cwd=cwd or self.root,
            env={**self.env, **(env or {})},
        )

    def bundle(self, fmt: str) -> str:
        """Pack this project as a *fmt* bundle outside the project; return its path."""
        out = self.work / f"bundle-{fmt}"
        result = self.run("pack", "--format", fmt, "-o", str(out))
        assert result.returncode == 0, evidence(result)
        return str(next(iter(sorted(out.iterdir()))))

    def seed(self, *args: str) -> None:
        seeded = self.run("install", *args)
        assert seeded.returncode == 0, evidence(seeded)

    # -- lockfile -------------------------------------------------------
    def stamped(self, lock: Path | None = None) -> str:
        found = re.search(r"(?m)^apm_version: (.*)$", (lock or self.lock).read_text("utf-8"))
        assert found, (lock or self.lock).read_text("utf-8")
        return found.group(1).strip("'\"")

    def stamp(self, version: str, lock: Path | None = None) -> None:
        path = lock or self.lock
        text = re.sub(r"(?m)^apm_version: .*$", f"apm_version: {version}", path.read_text("utf-8"))
        path.write_text(text, encoding="utf-8")

    def newer(self) -> str:
        return f"{int(self.stamped().split('.', 1)[0]) + 1}.0.0"

    def data(self, lock: Path | None = None) -> dict:
        loaded = load_yaml(lock or self.lock)
        assert isinstance(loaded, dict)
        return loaded

    def write_data(self, data: dict, lock: Path | None = None) -> None:
        dump_yaml(data, lock or self.lock)

    def inject_unknown_fields(self, lock: Path | None = None) -> None:
        """Plant a field this APM does not know at every level of the lockfile."""
        data = self.data(lock)
        data[TOP_FIELD] = {"kept": True}
        data[VENDOR_FIELD] = "vendor"
        for row in data.get("dependencies") or []:
            row[DEP_FIELD] = f"dep:{row.get('name')}"
        for row in data.get("deployments") or []:
            row[DEPLOY_FIELD] = f"deploy:{row.get('value')}"
        self.write_data(data, lock)

    def edit_lock(self, edit: Callable[[str], str], lock: Path | None = None) -> None:
        path = lock or self.lock
        path.write_text(edit(path.read_text("utf-8")), encoding="utf-8")

    # -- state ----------------------------------------------------------
    def tree(self) -> dict[str, bytes]:
        """Every byte APM could write: the project and the user scope."""
        files: dict[str, bytes] = {}
        for base, label in ((self.root, "proj"), (self.isolated.config_root, "home")):
            for path in sorted(base.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    files[f"{label}/{path.relative_to(base).as_posix()}"] = path.read_bytes()
        return files


def changed(before: Mapping[str, bytes], after: Mapping[str, bytes]) -> list[str]:
    """Paths added, removed or rewritten between two :meth:`CompatProject.tree` captures."""
    return sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))


def dep_row(data: Mapping, name: str) -> dict:
    rows = [row for row in data.get("dependencies") or [] if row.get("name") == name]
    assert len(rows) == 1, (name, data.get("dependencies"))
    return rows[0]


def deploy_rows(data: Mapping, owner: str) -> list[dict]:
    """Deployment rows of the package *owner* names (``../pkg``, ``test/pkg`` or ``pkg``)."""
    name = owner.rsplit("/", 1)[-1]
    rows = [
        row
        for row in data.get("deployments") or []
        if str(row.get("active_owner", "")).rsplit("/", 1)[-1] == name
    ]
    assert rows, (owner, data.get("deployments"))
    return rows


# Ways 0.39.2 must still refuse a lockfile (promise 4), keyed by case id.
def _v6(text: str) -> str:
    return re.sub(r"(?m)^lockfile_version: .*$", "lockfile_version: '6'", text)


def _dup_apm_version(text: str) -> str:
    return re.sub(r"(?m)^(apm_version: .*)$", r"\1\n\1", text, count=1)


def _dup_lockfile_version(text: str) -> str:
    return re.sub(r"(?m)^(lockfile_version: .*)$", r"\1\n\1", text, count=1)


def _unknown_kind(text: str) -> str:
    return text.replace("kind: project-relative", "kind: future-kind", 1)


def _row_field(key: str, value: str) -> Callable[[str], str]:
    def edit(text: str) -> str:
        edited = re.sub(r"(?m)^(- repo_url: .*)$", rf"\1\n  {key}: {value}", text, count=1)
        assert edited != text, text
        return edited

    return edit


_unknown_exec_status = _row_field("exec_status", "future-status")
_unknown_host_type = _row_field("host_type", "future-host")


UNREADABLE: Mapping[str, Callable[[str], str]] = {
    "unsupported-version": _v6,
    "duplicate-apm-version": _dup_apm_version,
    "duplicate-lockfile-version": _dup_lockfile_version,
    "unknown-kind": _unknown_kind,
    "unknown-exec-status": _unknown_exec_status,
    "unknown-host-type": _unknown_host_type,
}
