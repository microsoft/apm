"""One digest owner for personal-overlay receipts (#6846, QL CRLF class).

PROMISE: a receipt, the claims an install may adopt (template), the apm list
personal layer (lens) and a promoted harness's kept render (team lock) all hash
a file the way the lock and the deployment ledger do
(:func:`apm_cli.utils.content_hash.compute_file_hash`: bytes read in binary mode,
UTF-8 text CRLF-normalized). A Windows-shaped CRLF file APM deployed byte-exact
reads as unchanged at every site; a real edit still reads as edited.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install import overlay_state, overlay_withhold
from apm_cli.lens import overlay_layer
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]

_CRLF = b"---\r\nname: review\r\n---\r\nReview the change.\r\n"


def _deployed(tmp_path: Path) -> Path:
    path = tmp_path / ".agents" / "skills" / "review" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(_CRLF)
    return path


def test_a_crlf_receipt_digest_is_the_ledger_hash_and_an_edit_still_differs(tmp_path: Path) -> None:
    path = _deployed(tmp_path)
    receipted = overlay_state.file_digest(path)

    assert f"sha256:{receipted}" == compute_file_hash(path)
    path.write_bytes(_CRLF + b"my edit\r\n")
    assert overlay_state.file_digest(path) != receipted


def test_the_lens_row_of_a_crlf_personal_copy_carries_the_classifier_hash(tmp_path: Path) -> None:
    path = _deployed(tmp_path)
    entry = overlay_state.ReceiptEntry("cursor", overlay_state.file_digest(path), ".", (), (), 0)

    [row] = overlay_layer._rows({".agents/skills/review/SKILL.md": entry})

    assert row.content_hash == compute_file_hash(path)


def test_a_kept_render_of_crlf_bytes_is_recorded_as_the_ledger_hash(tmp_path: Path) -> None:
    path = _deployed(tmp_path)
    ctx = SimpleNamespace(promoted_render={})
    conflict = SimpleNamespace(planned=lambda: _CRLF, path=".agents/skills/review/SKILL.md")

    overlay_withhold.kept_render(ctx, conflict)

    assert ctx.promoted_render[conflict.path] == compute_file_hash(path)
