"""Exported patch names stay distinct when credential-shaped refs mask alike (#5950).

Two packages whose names sanitize to one stem, each with a lock-only ref
shaped like ``token=VALUE``, export patches whose names hide the value, stay
distinct and stable across exports, and apply with ``git apply --check``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-credential-value-rendering")]

_COMMIT = "c" * 40


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    for variable in ("HOME", "USERPROFILE", "APM_HOME"):
        monkeypatch.setenv(variable, str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    root = tmp_path / "proj"
    root.mkdir()
    monkeypatch.chdir(root)
    return root


def test_colliding_patch_names_stay_distinct_and_apply_with_masked_refs(
    project: Path, tmp_path: Path, monkeypatch
):
    import subprocess

    keys = {"a/b__c": "token=S3CRETAAAA1111", "a__b/c": "token=S3CRETBBBB2222"}
    original = b"# Std\n\nrule one\n"
    sources: dict[str, Path] = {}
    rows = []
    scratch = tmp_path / "scratch"
    for index, (key, ref) in enumerate(keys.items()):
        deployed = f".github/instructions/s{index}.instructions.md"
        source = tmp_path / f"src{index}"
        (source / ".apm/instructions").mkdir(parents=True)
        (source / f".apm/instructions/s{index}.instructions.md").write_bytes(original)
        sources[key] = source
        for root, content in ((scratch, original), (project, original + b"rule two\n")):
            (root / deployed).parent.mkdir(parents=True, exist_ok=True)
            (root / deployed).write_bytes(content)
        rows.append(
            f"- repo_url: {key}\n  resolved_commit: '{_COMMIT}'\n  resolved_ref: '{ref}'\n"
            f"  deployed_files:\n  - {deployed}\n"
        )
    (project / "apm.yml").write_text("name: proj\nversion: 1.0.0\ntarget: copilot\n")
    (project / "apm.lock.yaml").write_text(
        "lockfile_version: '2'\ndependencies:\n" + "".join(rows) + "deployments: []\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("apm_cli.install.drift.run_replay", lambda *a, **k: scratch)
    monkeypatch.setattr(
        "apm_cli.install.drift._materialize_install_path",
        lambda lock_dep, *a, **k: sources[lock_dep.repo_url],
    )

    first = CliRunner().invoke(cli, ["export-patch", "-o", "patches"])
    names = sorted(path.name for path in (project / "patches").iterdir())
    second = CliRunner().invoke(cli, ["export-patch", "-o", "again"])

    assert (first.exit_code, second.exit_code) == (0, 0), first.output + second.output
    assert len(names) == 2
    assert names == sorted(path.name for path in (project / "again").iterdir())
    assert all("S3CRET" not in name for name in names)
    for path in (project / "patches").iterdir():
        assert "S3CRET" not in path.read_text(encoding="utf-8")
    for key, source in sources.items():
        patch_file = next(
            path
            for path in (project / "patches").iterdir()
            if f"s{list(keys).index(key)}.instructions.md" in path.read_text(encoding="utf-8")
        )
        check = subprocess.run(
            ["git", "apply", "--check", str(patch_file)],
            cwd=source,
            capture_output=True,
            text=True,
            check=False,
        )
        assert check.returncode == 0, check.stderr
