"""Hermetic content twins of the upstream repositories the journeys install (#4110).

A twin has the same file layout and frontmatter keys as the upstream at the
documented ref, with short original bodies. ``publish_twins`` commits each
twin to a bare repository and registers it with the world's local GitHub
server, so ``apm install microsoft/apm-sample-package#v1.0.0`` resolves
inside the hermetic world.

Fidelity against the real upstream (O10, #6512) runs on two tiers. The
primitive layout of each authored twin's upstream at its ref is recorded in
``twin_layouts.json``: on the PR tier the journey runner's O10 compares the
served twin with that recording (``twin_layout_diff``), and the nightly
``live`` node ``test_twin_fidelity_o10`` asserts the recording still equals a
real clone (``python -m tests.lifecycle.journeys.twins --record`` refreshes it).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from tests.utils.local_git_repository import LocalGitRepositoryFactory

_REPO_ROOT = Path(__file__).parents[3]
RELEASE_TAG = "v" + next(
    line.split('"')[1]
    for line in (_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8").splitlines()
    if line.startswith("version = ")
)


@dataclass(frozen=True)
class Twin:
    slug: str  # owner/repo on github.com
    ref: str  # the tag the docs pin
    files: Mapping[str, str]  # relative path -> text
    copy_from: str = ""  # repo-relative directory copied under ``copy_to``
    copy_to: str = ""
    # Upstream path prefixes this twin models (O10 compares only these).
    scope: tuple[str, ...] = ()


def _md(front: str, body: str) -> str:
    return f"---\n{front}---\n\n{body}\n"


SAMPLE_PACKAGE = Twin(
    "microsoft/apm-sample-package",
    "v1.0.0",
    {
        "apm.yml": (
            "name: apm-sample-package\n"
            "version: 1.0.0\n"
            "description: Sample APM package with instructions, prompts, skills and agents.\n"
            "\n"
            "dependencies:\n"
            "  apm:\n"
            "    - github/awesome-copilot/skills/review-and-refactor\n"
        ),
        ".gitignore": "\n# APM dependencies\napm_modules/\n",
        "README.md": "# apm-sample-package (lifecycle twin)\n",
        ".apm/agents/design-reviewer.agent.md": _md(
            'description: "A design review specialist"\n', "# Design Reviewer\n\nReview designs."
        ),
        ".apm/instructions/design-standards.instructions.md": _md(
            'applyTo: "**"\n', "# Design Standards\n\nUse semantic HTML."
        ),
        ".apm/prompts/accessibility-audit.prompt.md": _md(
            'mode: agent\ndescription: "Audit code for accessibility"\n',
            "# Accessibility Audit\n\nAudit the code.",
        ),
        ".apm/prompts/design-review.prompt.md": _md(
            'mode: agent\ndescription: "Review code for design compliance"\n',
            "# Design Review\n\nReview the code.",
        ),
        ".apm/skills/style-checker/SKILL.md": "# Style Checker\n\nCheck code style.\n",
    },
    scope=(".apm/", "apm.yml"),
)
AWESOME_COPILOT = Twin(
    "github/awesome-copilot",
    "main",
    {
        "README.md": "# awesome-copilot (lifecycle twin)\n",
        "skills/review-and-refactor/SKILL.md": _md(
            "name: review-and-refactor\ndescription: Review and refactor code.\n",
            "# Review and refactor\n\nReview, then refactor.",
        ),
    },
    scope=("skills/review-and-refactor/",),
)
# The README pins the guide to the current release; the twin serves the real package.
APM_GUIDE = Twin(
    "microsoft/apm",
    RELEASE_TAG,
    {"README.md": "# apm (lifecycle twin)\n"},
    copy_from="packages/apm-guide",
    copy_to="packages/apm-guide",
)
TWINS: Mapping[str, Twin] = {
    twin.slug: twin for twin in (SAMPLE_PACKAGE, AWESOME_COPILOT, APM_GUIDE)
}


LAYOUTS_FILE = Path(__file__).with_name("twin_layouts.json")
Layout = dict[str, list[str]]


def _in_scope(path: str, scope: Iterable[str]) -> bool:
    return any(
        path == prefix or (prefix.endswith("/") and path.startswith(prefix)) for prefix in scope
    )


def _front_keys(text: str) -> list[str]:
    if not text.startswith("---\n"):
        return []
    front = text.split("---\n", 2)[1]
    return sorted(
        {line.split(":", 1)[0] for line in front.splitlines() if re.match(r"^[a-zA-Z]", line)}
    )


def primitive_layout(files: Mapping[str, str], scope: Iterable[str]) -> Layout:
    """What O10 compares, per file under *scope*: a markdown file's frontmatter keys,
    ``apm.yml``'s dependencies (as JSON), any other file's presence."""
    prefixes = tuple(scope)
    layout: Layout = {}
    for path, text in files.items():
        if not _in_scope(path, prefixes):
            continue
        if path.rsplit("/", 1)[-1] == "apm.yml":
            dependencies = (yaml.safe_load(text) or {}).get("dependencies")
            layout[path] = [json.dumps(dependencies, sort_keys=True)]
        elif path.endswith(".md"):
            layout[path] = _front_keys(text)
        else:
            layout[path] = []
    return dict(sorted(layout.items()))


def twin_layout_diff(twin: Mapping[str, list[str]], upstream: Mapping[str, list[str]]) -> list[str]:
    """Where *twin*'s layout differs from *upstream*'s, one line per path."""
    found = []
    for path in sorted({*twin, *upstream}):
        if path not in twin:
            found.append(f"upstream has {path}; the twin lacks it")
        elif path not in upstream:
            found.append(f"the twin has {path}; upstream lacks it")
        elif list(twin[path]) != list(upstream[path]):
            found.append(
                f"{path}: the twin has {list(twin[path])}, upstream has {list(upstream[path])}"
            )
    return found


def catalog_drift(
    served: Iterable[str], upstream: Iterable[str], twin_only: Iterable[str]
) -> list[str]:
    """Where a twin marketplace's plugin names differ from its real upstream catalog
    plus the entries the twin declares as its own, one line per name."""
    want = {*upstream, *twin_only}
    names = list(served)
    found = [f"the twin serves {name!r}; upstream lacks it" for name in names if name not in want]
    found += [f"upstream has {name!r}; the twin lacks it" for name in sorted(want - {*names})]
    return found


def recorded_layouts() -> dict[str, dict]:
    """``{slug: {"ref", "commit", "scope", "layout"}}``: each authored twin's upstream, recorded."""
    return json.loads(LAYOUTS_FILE.read_text(encoding="utf-8"))["twins"]


def tree_files(root: Path, scope: Iterable[str]) -> dict[str, str]:
    """``{relative path: text}`` of every file under *root* within *scope*."""
    prefixes = tuple(scope)
    files = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if (
            path.is_file()
            and ".git" not in path.relative_to(root).parts
            and _in_scope(relative, prefixes)
        ):
            files[relative] = path.read_text(encoding="utf-8", errors="replace")
    return files


def repository_files(origin: Path, ref: str, scope: Iterable[str], env=None) -> dict[str, str]:
    """``{relative path: text}`` of every file at *ref* of the (bare) repository *origin*."""

    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", f"--git-dir={origin}", *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        if done.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} in {origin}: {done.stderr.strip()}")
        return done.stdout

    prefixes = tuple(scope)
    names = [
        n for n in git("ls-tree", "-r", "--name-only", ref).splitlines() if _in_scope(n, prefixes)
    ]
    return {name: git("show", f"{ref}:{name}") for name in sorted(names)}


def clone_upstream(slug: str, ref: str, destination: Path) -> str:
    """Shallow-clone github.com/*slug* at *ref* into *destination*; return the commit."""
    for args in (
        [
            "git",
            "clone",
            "-q",
            "--depth",
            "1",
            "--branch",
            ref,
            f"https://github.com/{slug}",
            str(destination),
        ],
        ["git", "-C", str(destination), "rev-parse", "HEAD"],
    ):
        done = subprocess.run(args, capture_output=True, text=True, timeout=300, check=False)
        assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def record_layouts() -> None:
    """Re-record every authored twin's upstream layout (network; nightly refresh)."""
    recorded = {}
    for slug, twin in sorted(TWINS.items()):
        if twin.copy_from:
            continue
        with tempfile.TemporaryDirectory() as scratch:
            commit = clone_upstream(slug, twin.ref, Path(scratch) / "upstream")
            layout = primitive_layout(
                tree_files(Path(scratch) / "upstream", twin.scope), twin.scope
            )
        recorded[slug] = {
            "ref": twin.ref,
            "commit": commit,
            "scope": list(twin.scope),
            "layout": layout,
        }
    document = {
        "description": (
            "Primitive layout of each authored content twin's real upstream at its ref (O10, #6512). "
            "Refresh: python -m tests.lifecycle.journeys.twins --record"
        ),
        "twins": recorded,
    }
    LAYOUTS_FILE.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _author(twin: Twin, tree: Path) -> None:
    for relative, text in twin.files.items():
        path = tree / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        # LF bytes on every OS, so a twin commit (and a journey's pinned SHA) is identical.
        path.write_text(text, encoding="ascii", newline="\n")
    if twin.copy_from:
        shutil.copytree(_REPO_ROOT / twin.copy_from, tree / twin.copy_to)


def publish_twin(factory: LocalGitRepositoryFactory, twin: Twin, root: Path) -> Path:
    """Author *twin* under *root*, commit it at its ref through *factory*; the bare origin."""
    name = twin.slug.replace("/", "__")
    tree = root / "trees" / name
    _author(twin, tree)
    repository = factory.create(name, source_tree=tree)
    commit = factory.commit(repository, message=f"{twin.slug} {twin.ref}")
    if twin.ref != "main":
        factory.tag(repository, twin.ref, commit)
    return repository.origin


def publish_twins(services, root: Path, env: Mapping[str, str]) -> dict[str, Path]:
    """Publish every twin under *root* and register it with *services* (once per session)."""
    factory = LocalGitRepositoryFactory(root / "repositories", env=env)
    published = {slug: publish_twin(factory, twin, root) for slug, twin in TWINS.items()}
    # Core gap: WorldServices has no public publish(); see the T-8a report.
    services._repositories.update(published)
    return published


if __name__ == "__main__":
    if sys.argv[1:] != ["--record"]:
        raise SystemExit("usage: python -m tests.lifecycle.journeys.twins --record")
    record_layouts()
