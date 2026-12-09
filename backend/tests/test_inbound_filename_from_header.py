"""Inbound attachments must keep the filename the media response advertises.

WeCom's aibot file frame carries only ``url`` + ``aeskey`` — no filename field —
so ``_ingest_inbound_files`` had nothing to name the upload with and fell back to
``{msg_id}_{n}.bin``. Sniffing the extension fixed the *type*, but the user's
original name (``专利说明书.docx``) was still lost, which is not what the WeCom
client itself does when a human downloads the same attachment.

The real name does exist: the media response carries it in
``Content-Disposition`` (the vendor SDK parses exactly this field in
``aibot/api.py::download_file_raw``). DeerFlow's own downloader discarded the
response headers entirely, so this file covers that channel:

* ``_filename_from_content_disposition`` accepts RFC 5987, quoted and bare forms.
* ``_split_reader_result`` keeps older bare-``bytes`` readers working.
* WeCom's reader forwards the name while still decrypting the payload.
* A frame-supplied filename always wins over the header.
* An unusable header name degrades to the sniffed name instead of dropping the
  attachment.
"""

from __future__ import annotations

import asyncio
import io
import zipfile

import httpx
import pytest

from app.channels import manager


def _office_zip(main_part: str) -> bytes:
    """Build the smallest ZIP that carries one Office main part."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(main_part, "<document/>")
    return buffer.getvalue()


DOCX_BYTES = _office_zip("word/document.xml")


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# --------------------------------------------------------------------------- #
# Content-Disposition parsing
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        # RFC 5987, percent-encoded UTF-8: how a Chinese filename actually arrives.
        (
            "attachment; filename*=UTF-8''%E4%B8%93%E5%88%A9%E8%AF%B4%E6%98%8E%E4%B9%A6.docx",
            "专利说明书.docx",
        ),
        ("attachment; filename*=utf-8''report%20v2.docx", "report v2.docx"),
        ('attachment; filename="report.docx"', "report.docx"),
        ("attachment; filename=report.docx", "report.docx"),
        ("attachment;filename=" + "plain.docx", "plain.docx"),
        # RFC 5987 wins when both forms are present.
        (
            'attachment; filename="fallback.docx"; filename*=UTF-8\'\'%E4%B8%AD%E6%96%87.docx',
            "中文.docx",
        ),
        # A disposition without a filename parameter must not invent one.
        ("attachment", None),
        ("inline", None),
        ("", None),
        (None, None),
    ],
)
def test_filename_from_content_disposition(header, expected) -> None:
    assert manager._filename_from_content_disposition(header) == expected


def test_filename_from_content_disposition_keeps_extension_semantics() -> None:
    # The whole point of the fix: the real extension survives.
    name = manager._filename_from_content_disposition(
        "attachment; filename*=UTF-8''%E6%8E%88%E6%9D%83%E5%A7%94%E6%89%98%E4%B9%A6.docx"
    )
    assert name == "授权委托书.docx"
    assert name.endswith(".docx")


# --------------------------------------------------------------------------- #
# Reader-result normalisation
# --------------------------------------------------------------------------- #


def test_split_reader_result_accepts_legacy_bare_bytes() -> None:
    # Third-party / older readers return bytes only; that must keep working.
    assert manager._split_reader_result(b"payload") == (b"payload", None)


def test_split_reader_result_accepts_tuple() -> None:
    assert manager._split_reader_result((b"payload", "a.docx")) == (b"payload", "a.docx")


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (None, (None, None)),
        ((None, "a.docx"), (None, "a.docx")),
        ((b"payload", ""), (b"payload", None)),
        ((b"payload", "   "), (b"payload", None)),
        ((b"payload",), (b"payload", None)),
        ((b"payload", 123), (b"payload", None)),
        ("not-bytes", (None, None)),
    ],
)
def test_split_reader_result_degrades_safely(result, expected) -> None:
    assert manager._split_reader_result(result) == expected


# --------------------------------------------------------------------------- #
# HTTP reader: the header must survive the download
# --------------------------------------------------------------------------- #


def _mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class _AsyncChunks(httpx.AsyncByteStream):
    """Streaming body for MockTransport.

    ``httpx.Response(200, content=...)`` pre-reads the body (it wraps a
    ``ByteStream``), so the reader's ``aiter_raw()`` would fail with "attempting
    to stream the response content more than once". Handing it a real async
    stream keeps the download path realistic.
    """

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk


def _streaming_response(data: bytes, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(200, headers=headers or {}, stream=_AsyncChunks([data]))


def test_read_http_inbound_file_returns_header_filename() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _streaming_response(
            DOCX_BYTES,
            {"content-disposition": "attachment; filename*=UTF-8''%E4%B8%93%E5%88%A9.docx"},
        )

    async def scenario():
        async with _mock_client(handler) as client:
            return await manager._read_http_inbound_file(
                {"url": "https://example.test/media/1"}, client
            )

    data, filename = _run(scenario())
    assert data == DOCX_BYTES
    assert filename == "专利.docx"


def test_read_http_inbound_file_without_header_names_nothing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _streaming_response(DOCX_BYTES)

    async def scenario():
        async with _mock_client(handler) as client:
            return await manager._read_http_inbound_file(
                {"url": "https://example.test/media/1"}, client
            )

    assert _run(scenario()) == (DOCX_BYTES, None)


def test_read_http_inbound_file_missing_url_is_a_pair() -> None:
    async def scenario():
        async with _mock_client(lambda request: httpx.Response(200)) as client:
            return await manager._read_http_inbound_file({}, client)

    # Callers unpack two values; returning bare None here would blow up.
    assert _run(scenario()) == (None, None)


# --------------------------------------------------------------------------- #
# WeCom reader: decrypt must still receive bytes, not the pair
# --------------------------------------------------------------------------- #


def _wecom_reader(file_info, handler, monkeypatch):
    monkeypatch.setattr(manager, "_is_allowed_wecom_media_url", lambda *a, **k: True)
    monkeypatch.setattr(manager, "_wecom_extra_media_host_suffixes", lambda: frozenset())

    async def scenario():
        async with _mock_client(handler) as client:
            return await manager._read_wecom_inbound_file(file_info, client)

    return _run(scenario())


def test_wecom_reader_forwards_header_filename(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _streaming_response(
            b"ciphertext", {"content-disposition": "attachment; filename*=UTF-8''%E5%90%88%E5%90%8C.docx"}
        )

    assert _wecom_reader({"url": "https://example.test/m/1"}, handler, monkeypatch) == (
        b"ciphertext",
        "合同.docx",
    )


def test_wecom_reader_decrypts_bytes_and_keeps_filename(monkeypatch) -> None:
    received: list[object] = []

    def fake_decrypt(data, aeskey):
        received.append(data)
        return b"plaintext-docx"

    import aibot.crypto_utils as crypto_utils

    monkeypatch.setattr(crypto_utils, "decrypt_file", fake_decrypt)

    def handler(request: httpx.Request) -> httpx.Response:
        return _streaming_response(
            b"ciphertext", {"content-disposition": "attachment; filename*=UTF-8''%E5%90%88%E5%90%8C.docx"}
        )

    data, filename = _wecom_reader(
        {"url": "https://example.test/m/1", "aeskey": "a2V5"}, handler, monkeypatch
    )

    # Regression guard: forwarding the filename must not turn the payload into
    # the (data, name) tuple that decrypt_file cannot handle.
    assert received == [b"ciphertext"]
    assert (data, filename) == (b"plaintext-docx", "合同.docx")


def test_wecom_reader_blocked_host_returns_a_pair(monkeypatch) -> None:
    monkeypatch.setattr(manager, "_is_allowed_wecom_media_url", lambda *a, **k: False)
    monkeypatch.setattr(manager, "_wecom_extra_media_host_suffixes", lambda: frozenset())

    async def scenario():
        async with _mock_client(lambda request: httpx.Response(200)) as client:
            return await manager._read_wecom_inbound_file(
                {"url": "https://evil.test/m/1"}, client
            )

    assert _run(scenario()) == (None, None)


# --------------------------------------------------------------------------- #
# Ingest: naming precedence and degradation
# --------------------------------------------------------------------------- #


def _ingest(tmp_path, files: list[dict], reader=None, channel: str = "wecom"):
    from unittest.mock import patch

    from app.channels.message_bus import InboundMessage

    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir()
    msg = InboundMessage(
        channel_name=channel,
        chat_id="chat-1",
        user_id="user-1",
        text="see attachment",
        thread_ts="abc123",
        files=files,
    )

    overrides = {}
    if reader is not None:
        overrides[channel] = reader
    with patch("deerflow.uploads.manager.ensure_uploads_dir", return_value=uploads_dir), patch.dict(
        manager.INBOUND_FILE_READERS, overrides
    ):
        created = _run(manager._ingest_inbound_files("thread-1", msg))
    return uploads_dir, created


def test_header_filename_is_used_when_frame_has_none(tmp_path) -> None:
    async def reader(file_info, client):
        return DOCX_BYTES, "授权委托书.docx"

    uploads_dir, created = _ingest(tmp_path, [{"type": "file", "url": "https://x/1"}], reader)

    assert [entry["filename"] for entry in created] == ["授权委托书.docx"]
    assert (uploads_dir / "授权委托书.docx").read_bytes() == DOCX_BYTES


def test_frame_filename_wins_over_header(tmp_path) -> None:
    async def reader(file_info, client):
        return DOCX_BYTES, "from-header.docx"

    _uploads_dir, created = _ingest(
        tmp_path,
        [{"type": "file", "filename": "from-frame.docx", "url": "https://x/1"}],
        reader,
    )

    assert created[0]["filename"] == "from-frame.docx"


def test_unusable_header_filename_degrades_to_sniffed_name(tmp_path) -> None:
    """A provider-side name with a path separator must not lose the attachment."""

    async def reader(file_info, client):
        # Windows-style separators make normalize_filename() raise; dropping the
        # file over a cosmetic name problem would be the worse failure.
        return DOCX_BYTES, "dir\\sub\\报告.docx"

    uploads_dir, created = _ingest(tmp_path, [{"type": "file", "url": "https://x/1"}], reader)

    assert [entry["filename"] for entry in created] == ["abc123_0.docx"]
    assert (uploads_dir / "abc123_0.docx").exists()


def test_legacy_reader_returning_bare_bytes_still_ingests(tmp_path) -> None:
    async def reader(file_info, client):
        return DOCX_BYTES

    _uploads_dir, created = _ingest(tmp_path, [{"type": "file", "url": "https://x/1"}], reader)

    assert created[0]["filename"] == "abc123_0.docx"


def test_header_name_collision_is_deduplicated(tmp_path) -> None:
    async def reader(file_info, client):
        return DOCX_BYTES, "同名.docx"

    files = [
        {"type": "file", "url": "https://x/1"},
        {"type": "file", "url": "https://x/2"},
    ]
    _uploads_dir, created = _ingest(tmp_path, files, reader)

    names = [entry["filename"] for entry in created]
    assert names[0] == "同名.docx"
    assert names[1] != names[0]
    assert names[1].endswith(".docx")
