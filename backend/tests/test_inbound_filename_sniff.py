"""Inbound attachments without a filename must keep a usable extension.

WeCom's aibot file frame carries a download URL and a decryption key but **no
filename**, so ``_ingest_inbound_files`` used to fall back to ``{msg_id}_{n}.bin``.
That placeholder is not cosmetic: RAGFlow rejects a ``.bin`` upload with HTTP
500, so the agent could not hand the original document to a knowledge base and
instead re-extracted text by hand (the private KB ended up holding a derived
``.md`` rather than the user's ``.docx``).

The fix sniffs the extension from the bytes: OOXML packages are identified by
their member parts, so a Word/Excel/PowerPoint payload gets ``.docx`` /
``.xlsx`` / ``.pptx`` instead of an opaque ``.bin``.
"""

from __future__ import annotations

import asyncio
import io
import zipfile

import pytest

from deerflow.uploads.manager import sniff_extension


def _office_zip(main_part: str) -> bytes:
    """Build the smallest ZIP that carries one Office main part."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(main_part, "<document/>")
    return buffer.getvalue()


DOCX_BYTES = _office_zip("word/document.xml")
XLSX_BYTES = _office_zip("xl/workbook.xml")
PPTX_BYTES = _office_zip("ppt/presentation.xml")


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (DOCX_BYTES, ".docx"),
        (XLSX_BYTES, ".xlsx"),
        (PPTX_BYTES, ".pptx"),
        (b"%PDF-1.7\n...", ".pdf"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 8, ".png"),
        (b"\xff\xd8\xff\xe0" + b"\x00" * 8, ".jpg"),
        (b"GIF89a" + b"\x00" * 8, ".gif"),
        (b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 4, ".webp"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 8, ".doc"),
    ],
)
def test_sniff_known_formats(data: bytes, expected: str) -> None:
    assert sniff_extension(data) == expected


def test_plain_zip_is_not_called_a_document() -> None:
    # A generic ZIP must not claim to be .docx: an Office parser would then fail
    # on a file that was never a document.
    assert sniff_extension(_office_zip("readme.txt")) == ".zip"


def test_unknown_and_empty_content_return_no_extension() -> None:
    # Callers keep their own fallback (".bin", or ".png" for images).
    assert sniff_extension(b"") == ""
    assert sniff_extension(b"just some plain text that matches no magic") == ""


def test_truncated_zip_does_not_raise() -> None:
    # The payload may be cut short; sniffing must never break ingest.
    assert sniff_extension(DOCX_BYTES[:20]) in {".zip", ""}


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _ingest(tmp_path, files: list[dict]) -> list:
    from unittest.mock import patch

    from app.channels import manager
    from app.channels.message_bus import InboundMessage

    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir()
    msg = InboundMessage(
        channel_name="wecom",
        chat_id="chat-1",
        user_id="user-1",
        text="see attachment",
        thread_ts="abc123",
        files=files,
    )
    with patch("deerflow.uploads.manager.ensure_uploads_dir", return_value=uploads_dir):
        created = _run(manager._ingest_inbound_files("thread-1", msg))
    return uploads_dir, created


def test_wecom_docx_without_filename_is_stored_as_docx(tmp_path) -> None:
    """The reported bug: a Word attachment reached disk as ``<msgid>_0.bin``."""
    uploads_dir, created = _ingest(tmp_path, [{"type": "file", "_content": DOCX_BYTES}])

    assert [entry["filename"] for entry in created] == ["abc123_0.docx"]
    assert (uploads_dir / "abc123_0.docx").read_bytes() == DOCX_BYTES
    assert created[0]["path"] == "/mnt/user-data/uploads/abc123_0.docx"


def test_explicit_filename_is_never_rewritten(tmp_path) -> None:
    uploads_dir, created = _ingest(
        tmp_path,
        [{"type": "file", "filename": "授权委托书.docx", "_content": DOCX_BYTES}],
    )

    assert created[0]["filename"] == "授权委托书.docx"
    assert (uploads_dir / "授权委托书.docx").exists()


def test_unknown_payload_keeps_the_bin_placeholder(tmp_path) -> None:
    _uploads_dir, created = _ingest(tmp_path, [{"type": "file", "_content": b"\x00\x01\x02opaque"}])

    assert created[0]["filename"] == "abc123_0.bin"


def test_unknown_image_payload_keeps_png_fallback(tmp_path) -> None:
    _uploads_dir, created = _ingest(tmp_path, [{"type": "image", "_content": b"opaque-image"}])

    assert created[0]["filename"] == "abc123_0.png"


def test_counters_keep_extension_per_file(tmp_path) -> None:
    """Two attachments in one message must not collapse to one extension."""
    _uploads_dir, created = _ingest(
        tmp_path,
        [
            {"type": "file", "_content": DOCX_BYTES},
            {"type": "file", "_content": XLSX_BYTES},
        ],
    )

    assert [entry["filename"] for entry in created] == ["abc123_0.docx", "abc123_1.xlsx"]
