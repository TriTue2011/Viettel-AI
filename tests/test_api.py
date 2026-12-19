"""Unit and integration tests for custom_components.viettel_ai.api."""
from __future__ import annotations

import asyncio
import logging
from unittest.mock import patch

import aiohttp
from aiohttp import web
import pytest

from custom_components.viettel_ai.api import (
    ViettelAIAPIError,
    ViettelAIAuthError,
    ViettelAIClient,
    ViettelAIConnectionError,
)
from custom_components.viettel_ai.const import (
    DEFAULT_VOICES,
    FORMAT_MP3,
    FORMAT_WAV,
    VALIDATION_TEXT,
)
from tests.conftest import (
    VALID_TEST_TOKEN,
    FakeViettelServer,
    make_wav_bytes,
)


def _make_client(
    session: aiohttp.ClientSession,
    fake_server: FakeViettelServer,
    token: str = VALID_TEST_TOKEN,
) -> ViettelAIClient:
    return ViettelAIClient(session=session, token=token, base_url=fake_server.base_url)


class TestAsyncSynthesize:
    """Tests for ViettelAIClient.async_synthesize."""

    @pytest.mark.parametrize(
        ("audio_format", "expected_option"),
        [
            (FORMAT_MP3, 3),
            (FORMAT_WAV, 2),
        ],
    )
    async def test_sends_expected_payload_and_returns_audio(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
        audio_format: str,
        expected_option: int,
    ) -> None:
        client = _make_client(client_session, fake_viettel_server)
        with caplog.at_level(logging.DEBUG):
            audio = await client.async_synthesize(
                text="xin chào việt nam",
                voice="hn-quynhanh",
                speed=1.1,
                audio_format=audio_format,
                without_filter=True,
            )

        assert audio
        if audio_format == FORMAT_WAV:
            assert audio[:4] == b"RIFF"
            assert audio[8:12] == b"WAVE"
        else:
            assert audio.startswith(b"\xff\xfb\x90\x00")

        assert len(fake_viettel_server.requests) == 1
        req = fake_viettel_server.requests[0]
        assert req["method"] == "POST"
        assert req["path"] == "/tts/speech_synthesis"
        headers_lower = {k.lower(): v for k, v in req["headers"].items()}
        assert headers_lower.get("accept") == "*/*"
        assert req["json"] == {
            "text": "xin chào việt nam",
            "voice": "hn-quynhanh",
            "speed": 1.1,
            "tts_return_option": expected_option,
            "token": VALID_TEST_TOKEN,
            "without_filter": True,
        }
        assert VALID_TEST_TOKEN not in caplog.text
        assert VALID_TEST_TOKEN not in repr(client)

    @pytest.mark.parametrize("status", [400, 500])
    async def test_http_error_json_raises_api_error(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
        status: int,
    ) -> None:
        async def _handler(_request: web.Request, _body: dict) -> web.StreamResponse:
            return web.json_response(
                {
                    "code": status,
                    "vi_message": f"Lỗi máy chủ {status} ({VALID_TEST_TOKEN})",
                    "en_message": f"Server error {status}",
                },
                status=status,
            )

        fake_viettel_server.tts_handler = _handler
        client = _make_client(client_session, fake_viettel_server)

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ViettelAIAPIError) as exc_info:
                await client.async_synthesize("xin chào", "hn-quynhanh", 1.0, FORMAT_MP3, False)

        err_text = str(exc_info.value)
        assert f"Lỗi máy chủ {status}" in err_text
        assert VALID_TEST_TOKEN not in err_text
        assert VALID_TEST_TOKEN not in caplog.text

    @pytest.mark.parametrize("status", [401, 403])
    async def test_http_auth_error_raises_auth_error(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
        status: int,
    ) -> None:
        async def _handler(_request: web.Request, _body: dict) -> web.StreamResponse:
            return web.json_response(
                {
                    "code": status,
                    "vi_message": "Không có quyền truy cập",
                    "en_message": "Unauthorized",
                },
                status=status,
            )

        fake_viettel_server.tts_handler = _handler
        client = _make_client(client_session, fake_viettel_server)

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ViettelAIAuthError) as exc_info:
                await client.async_synthesize("xin chào", "hn-quynhanh", 1.0, FORMAT_MP3, False)

        assert str(status) in str(exc_info.value)
        assert VALID_TEST_TOKEN not in str(exc_info.value)
        assert VALID_TEST_TOKEN not in caplog.text

    @pytest.mark.parametrize(
        ("code", "expected_exc"),
        [
            (401, ViettelAIAuthError),
            (400, ViettelAIAPIError),
        ],
    )
    async def test_http_200_with_error_json_body(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        code: int,
        expected_exc: type[Exception],
    ) -> None:
        async def _handler(_request: web.Request, _body: dict) -> web.StreamResponse:
            return web.json_response(
                {
                    "code": code,
                    "vi_message": f"Phản hồi lỗi {code}",
                    "en_message": f"Error {code}",
                },
                status=200,
            )

        fake_viettel_server.tts_handler = _handler
        client = _make_client(client_session, fake_viettel_server)

        with pytest.raises(expected_exc) as exc_info:
            await client.async_synthesize("xin chào", "hn-quynhanh", 1.0, FORMAT_MP3, False)

        assert f"code={code}" in str(exc_info.value)
        assert VALID_TEST_TOKEN not in str(exc_info.value)

    async def test_http_200_empty_body_raises_api_error(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        async def _handler(_request: web.Request, _body: dict) -> web.StreamResponse:
            return web.Response(body=b"", status=200, headers={"Content-Type": "audio/mpeg"})

        fake_viettel_server.tts_handler = _handler
        client = _make_client(client_session, fake_viettel_server)

        with pytest.raises(ViettelAIAPIError):
            await client.async_synthesize("xin chào", "hn-quynhanh", 1.0, FORMAT_MP3, False)

    async def test_unsupported_format_raises_value_error(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        client = _make_client(client_session, fake_viettel_server)
        with pytest.raises(ValueError):
            await client.async_synthesize("xin chào", "hn-quynhanh", 1.0, "ogg", False)


class TestAsyncValidateToken:
    """Tests for ViettelAIClient.async_validate_token."""

    async def test_valid_token_calls_short_tts(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        client = _make_client(client_session, fake_viettel_server)
        with caplog.at_level(logging.DEBUG):
            await client.async_validate_token()

        assert len(fake_viettel_server.requests) == 1
        assert fake_viettel_server.requests[0]["json"]["text"] == VALIDATION_TEXT
        assert VALID_TEST_TOKEN not in caplog.text

    async def test_invalid_token_raises_auth_error(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        bad_token = "BAD_SECRET_TOKEN_XYZ"
        client = _make_client(client_session, fake_viettel_server, token=bad_token)
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ViettelAIAuthError) as exc_info:
                await client.async_validate_token()

        assert bad_token not in str(exc_info.value)
        assert bad_token not in caplog.text


class TestAsyncGetVoices:
    """Tests for ViettelAIClient.async_get_voices."""

    async def test_fetches_voices_without_sending_token(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        client = _make_client(client_session, fake_viettel_server)
        with caplog.at_level(logging.DEBUG):
            voices = await client.async_get_voices()

        assert voices == [
            ("hn-quynhanh", "Quỳnh Anh — Nữ miền Bắc"),
            ("hcm-diemmy", "Diễm My — Nữ miền Nam"),
        ]
        assert len(fake_viettel_server.requests) == 1
        req = fake_viettel_server.requests[0]
        assert req["method"] == "GET"
        assert req["path"] == "/tts/voices"
        assert VALID_TEST_TOKEN not in str(req["query"])
        assert VALID_TEST_TOKEN not in str(req["headers"])
        assert VALID_TEST_TOKEN not in caplog.text

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            (
                {
                    "data": [
                        {"code": "hn-quynhanh", "name": "Quỳnh Anh"},
                        {"code": "hcm-minhquan", "name": "Minh Quân"},
                    ]
                },
                [("hn-quynhanh", "Quỳnh Anh"), ("hcm-minhquan", "Minh Quân")],
            ),
            (
                {
                    "voices": [
                        {"code": "hue-maingoc", "name": "Mai Ngọc"},
                    ]
                },
                [("hue-maingoc", "Mai Ngọc")],
            ),
            (
                {
                    "hn-thanhtung": "Thanh Tùng",
                    "hcm-thuydung": "Thùy Dung",
                },
                [("hn-thanhtung", "Thanh Tùng"), ("hcm-thuydung", "Thùy Dung")],
            ),
            (
                ["hn-quynhanh", "custom-voice"],
                [
                    ("hn-quynhanh", "Quỳnh Anh — Nữ miền Bắc"),
                    ("custom-voice", "custom-voice"),
                ],
            ),
        ],
    )
    async def test_parses_flexible_voice_payloads(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        payload: object,
        expected: list[tuple[str, str]],
    ) -> None:
        fake_viettel_server.voices_payload = payload
        client = _make_client(client_session, fake_viettel_server)
        voices = await client.async_get_voices()
        assert voices == expected

    async def test_fallback_on_http_500(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        async def _handler(_request: web.Request) -> web.StreamResponse:
            return web.Response(text="error", status=500)

        fake_viettel_server.voices_handler = _handler
        client = _make_client(client_session, fake_viettel_server)
        assert await client.async_get_voices() == list(DEFAULT_VOICES)

    async def test_fallback_on_invalid_json(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        async def _handler(_request: web.Request) -> web.StreamResponse:
            return web.Response(text="{invalid json", status=200)

        fake_viettel_server.voices_handler = _handler
        client = _make_client(client_session, fake_viettel_server)
        assert await client.async_get_voices() == list(DEFAULT_VOICES)

    async def test_fallback_on_empty_list(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_viettel_server.voices_payload = []
        client = _make_client(client_session, fake_viettel_server)
        assert await client.async_get_voices() == list(DEFAULT_VOICES)

    async def test_fallback_on_network_error(
        self,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        client = ViettelAIClient(
            session=client_session,
            token=VALID_TEST_TOKEN,
            base_url="http://127.0.0.1:1",
        )
        with caplog.at_level(logging.DEBUG):
            voices = await client.async_get_voices()

        assert voices == list(DEFAULT_VOICES)
        assert VALID_TEST_TOKEN not in caplog.text


class TestAsyncRecognize:
    """Tests for ViettelAIClient.async_recognize."""

    async def test_sends_multipart_wav_and_token(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        wav_bytes = make_wav_bytes(b"\x01\x02" * 160)
        client = _make_client(client_session, fake_viettel_server)

        with caplog.at_level(logging.DEBUG):
            text = await client.async_recognize(wav_bytes, filename="sample.wav")

        assert text == "xin chào việt nam"
        assert len(fake_viettel_server.requests) == 1
        req = fake_viettel_server.requests[0]
        assert req["method"] == "POST"
        assert req["path"] == "/asr/recognize"

        file_part = req["multipart"]["file"]
        assert file_part["content_type"] == "audio/wav"
        assert file_part["filename"] == "sample.wav"
        assert file_part["data"] == wav_bytes

        token_part = req["multipart"]["token"]
        assert token_part["data"].decode("utf-8") == VALID_TEST_TOKEN
        assert VALID_TEST_TOKEN not in caplog.text

    @pytest.mark.parametrize(
        ("stt_payload", "expected"),
        [
            ({"code": 200, "response": {"result": "xin chào"}}, "xin chào"),
            ({"code": 200, "response": {"text": "một hai ba"}}, "một hai ba"),
            (
                {"code": 200, "response": {"segments": [{"text": "bật"}, {"text": "đèn"}]}},
                "bật đèn",
            ),
            (
                {
                    "code": 200,
                    "response": {
                        "hypotheses": [
                            {"transcript": "lựa chọn một"},
                            {"transcript": "lựa chọn hai"},
                        ]
                    },
                },
                "lựa chọn một",
            ),
            ({"code": 200, "response": "chuỗi trực tiếp"}, "chuỗi trực tiếp"),
        ],
    )
    async def test_reads_multiple_response_shapes(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        stt_payload: dict,
        expected: str,
    ) -> None:
        fake_viettel_server.stt_response_payload = stt_payload
        client = _make_client(client_session, fake_viettel_server)
        assert await client.async_recognize(make_wav_bytes()) == expected

    async def test_unknown_response_shape_raises_and_logs_keys_without_token(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        fake_viettel_server.stt_response_payload = {
            "code": 200,
            "response": {"unexpected_field": 123, "token": VALID_TEST_TOKEN},
        }
        client = _make_client(client_session, fake_viettel_server)

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ViettelAIAPIError) as exc_info:
                await client.async_recognize(make_wav_bytes())

        assert "unexpected_field" in caplog.text
        assert "token:<redacted>" in caplog.text
        assert any(rec.levelno == logging.WARNING for rec in caplog.records)
        assert VALID_TEST_TOKEN not in caplog.text
        assert VALID_TEST_TOKEN not in str(exc_info.value)

    @pytest.mark.parametrize("status", [401, 403])
    async def test_http_auth_error_raises_auth_error(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
        status: int,
    ) -> None:
        async def _handler(_request: web.Request, _parts: dict) -> web.StreamResponse:
            return web.json_response(
                {"code": status, "message": "Invalid token"},
                status=status,
            )

        fake_viettel_server.stt_handler = _handler
        client = _make_client(client_session, fake_viettel_server)

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ViettelAIAuthError) as exc_info:
                await client.async_recognize(make_wav_bytes())

        assert str(status) in str(exc_info.value)
        assert VALID_TEST_TOKEN not in str(exc_info.value)
        assert VALID_TEST_TOKEN not in caplog.text

    @pytest.mark.parametrize(
        ("code", "expected_exc"),
        [
            (500, ViettelAIAPIError),
            (401, ViettelAIAuthError),
        ],
    )
    async def test_json_error_code_raises_expected_exception(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        code: int,
        expected_exc: type[Exception],
    ) -> None:
        fake_viettel_server.stt_response_payload = {
            "code": code,
            "message": f"STT error {code}",
        }
        client = _make_client(client_session, fake_viettel_server)

        with pytest.raises(expected_exc) as exc_info:
            await client.async_recognize(make_wav_bytes())

        assert f"code={code}" in str(exc_info.value)
        assert VALID_TEST_TOKEN not in str(exc_info.value)


class TestNetworkAndTimeoutErrors:
    """Tests for connection and timeout failures across TTS and STT."""

    async def test_connection_refused_raises_connection_error(
        self,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        client = ViettelAIClient(
            session=client_session,
            token=VALID_TEST_TOKEN,
            base_url="http://127.0.0.1:1",
        )

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ViettelAIConnectionError) as tts_exc:
                await client.async_synthesize("xin chào", "hn-quynhanh", 1.0, FORMAT_MP3, False)
            with pytest.raises(ViettelAIConnectionError) as stt_exc:
                await client.async_recognize(make_wav_bytes())

        assert VALID_TEST_TOKEN not in str(tts_exc.value)
        assert VALID_TEST_TOKEN not in str(stt_exc.value)
        assert VALID_TEST_TOKEN not in caplog.text
        assert VALID_TEST_TOKEN not in repr(client)

    async def test_timeout_raises_connection_error(
        self,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        client = ViettelAIClient(
            session=client_session,
            token=VALID_TEST_TOKEN,
            base_url="http://127.0.0.1:1",
        )
        timeout_err = asyncio.TimeoutError(f"timed out for {VALID_TEST_TOKEN}")

        with (
            caplog.at_level(logging.DEBUG),
            patch.object(client_session, "post", side_effect=timeout_err),
        ):
            with pytest.raises(ViettelAIConnectionError) as tts_exc:
                await client.async_synthesize("xin chào", "hn-quynhanh", 1.0, FORMAT_MP3, False)
            with pytest.raises(ViettelAIConnectionError) as stt_exc:
                await client.async_recognize(make_wav_bytes())

        assert VALID_TEST_TOKEN not in str(tts_exc.value)
        assert VALID_TEST_TOKEN not in str(stt_exc.value)
        assert VALID_TEST_TOKEN not in caplog.text

    async def test_repr_redacts_token(
        self,
        client_session: aiohttp.ClientSession,
    ) -> None:
        client = ViettelAIClient(
            session=client_session,
            token=VALID_TEST_TOKEN,
            base_url="https://example.invalid",
        )
        text = repr(client)
        assert VALID_TEST_TOKEN not in text
        assert "***" in text
