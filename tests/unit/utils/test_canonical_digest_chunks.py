"""The canonical file digest streams in chunks and never depends on where they split.

PROMISE: a receipted file hashes the same read in one piece or in any chunks, so a
CRLF, a UTF-8 sequence or a NUL split across a read boundary changes nothing.
"""

from __future__ import annotations

import hashlib

import pytest

from apm_cli.utils.atomic_io import normalize_crlf_to_lf
from apm_cli.utils.content_hash import (
    canonical_digest_of_chunks,
    content_hash_of_bytes,
    text_write_hash,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]

# (raw bytes, the canonical image the receipt hashes)
_CASES = {
    "crlf text": (b"one\r\ntwo\r\n", b"one\ntwo\n"),
    "bare cr kept": (b"one\rtwo\r", b"one\rtwo\r"),
    "utf-8 text": ("caf\u00e9\r\n\u20ac\r\n".encode(), "caf\u00e9\n\u20ac\n".encode()),
    "nul is binary": (b"a\x00\r\n", b"a\x00\r\n"),
    "invalid utf-8 is binary": (b"\xff\r\n", b"\xff\r\n"),
    "truncated utf-8 is binary": (b"x\r\n\xe2\x82", b"x\r\n\xe2\x82"),
}


@pytest.mark.parametrize("case", sorted(_CASES))
def test_every_two_chunk_split_digests_the_canonical_image(case: str) -> None:
    raw, image = _CASES[case]
    expected = hashlib.sha256(image).hexdigest()

    digests = {canonical_digest_of_chunks((raw[:i], raw[i:])) for i in range(len(raw) + 1)}

    assert digests == {expected}


@pytest.mark.parametrize("text", ["a\nb\n", "a\r\nb\r\n", "a\rb\n", "a\x00b\r\n", "caf\u00e9\r\n"])
def test_an_lf_text_write_hash_is_the_canonical_content_hash(text: str) -> None:
    """#7410: write_seam's hash of an LF write is the lock's content hash of the same
    text, so the frozen keep check reuses the writer's hash instead of hashing again."""
    assert text_write_hash(text, lf=True) == content_hash_of_bytes(
        normalize_crlf_to_lf(text).encode("utf-8")
    )
