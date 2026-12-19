"""Unit and integration tests for ModelHubClient, SourceRouter, and provider config."""
from __future__ import annotations

import logging
from typing import Any

import aiohttp
from aiohttp import web
import pytest

from custom_components.viettel_ai.api import (
    ModelHubClient,
    ViettelAIAPIError,
    ViettelAIAuthError,
    ViettelAIClient,
    ViettelAIConnectionError,
    ViettelAIQuotaError,
)
from custom_components.viettel_ai.const import (
    CONF_MODEL_HUB_API_KEY,
    CONF_SOURCE_MODE,
    CONF_TOKEN,
    DEFAULT_SPEED,
    DEFAULT_VOICE,
    FORMAT_MP3,
    FORMAT_WAV,
    OP_STT,
    OP_TTS,
    SOURCE_COOLDOWN_SECONDS,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
    SOURCE_TRAI_NGHIEM_TRUOC,
)
from custom_components.viettel_ai.providers import (
    ModelHubSource,
    SourceRouter,
    TraiNghiemSource,
    TTSOptions,
    get_effective_config,
    resolve_default_source_mode,
)
from tests.conftest import (
    VALID_MODEL_HUB_KEY,
    VALID_TEST_TOKEN,
    FakeConfigEntry,
    FakeViettelServer,
    make_mp3_frame,
    make_wav_bytes,
)


def _make_mh_client(
    session: aiohttp.ClientSession,
    fake_server: FakeViettelServer,
    api_key: str = VALID_MODEL_HUB_KEY,
) -> ModelHubClient:
    return ModelHubClient(
        session=session,
        api_key=api_key,
        base_url=fake_server.model_hub_base_url,
    )


def _make_trial_client(
    session: aiohttp.ClientSession,
    fake_server: FakeViettelServer,
    token: str = VALID_TEST_TOKEN,
) -> ViettelAIClient:
    return ViettelAIClient(
        session=session,
        token=token,
        base_url=fake_server.base_url,
    )


class _FakeClock:
    """Simple controllable monotonic clock for cooldown tests."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _assert_no_secrets(text: str, *secrets: str) -> None:
    """Assert that none of the secrets or raw Bearer tokens appear in text."""
    for secret in secrets:
        assert secret not in text
        assert f"Bearer {secret}" not in text


class TestModelHubClientTTS:
    """Tests for ModelHubClient.async_synthesize."""

    @pytest.mark.parametrize("audio_format", [FORMAT_MP3, FORMAT_WAV])
    async def test_default_voice_and_speed_omits_optional_params(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        audio_format: str,
    ) -> None:
        client = _make_mh_client(client_session, fake_viettel_server)
        audio = await client.async_synthesize(
            text="xin chào model hub",
            audio_format=audio_format,
            voice=DEFAULT_VOICE,
            speed=DEFAULT_SPEED,
        )

        assert audio
        if audio_format == FORMAT_WAV:
            assert audio[:4] == b"RIFF"
        else:
            assert audio.startswith(b"\xff\xfb\x90\x00")

        assert len(fake_viettel_server.requests) == 1
        req = fake_viettel_server.requests[0]
        assert req["method"] == "POST"
        assert req["path"] == "/model-as-a-service/v1/audio/speech"
        headers_lower = {k.lower(): v for k, v in req["headers"].items()}
        assert headers_lower["authorization"] == f"Bearer {VALID_MODEL_HUB_KEY}"
        assert req["json"] == {
            "model": "vai-tts",
            "input": "xin chào model hub",
            "response_format": audio_format,
        }
        assert "voice" not in req["json"]
        assert "speed" not in req["json"]

    @pytest.mark.parametrize(
        ("voice", "speed", "expected_extras"),
        [
            ("hcm-diemmy", DEFAULT_SPEED, {"voice": "hcm-diemmy"}),
            (DEFAULT_VOICE, 1.1, {"speed": 1.1}),
            ("hcm-diemmy", 0.9, {"voice": "hcm-diemmy", "speed": 0.9}),
        ],
    )
    async def test_non_default_voice_or_speed_is_included(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        voice: str,
        speed: float,
        expected_extras: dict[str, Any],
    ) -> None:
        client = _make_mh_client(client_session, fake_viettel_server)
        await client.async_synthesize(
            text="kiểm tra tham số",
            audio_format=FORMAT_MP3,
            voice=voice,
            speed=speed,
        )

        assert len(fake_viettel_server.requests) == 1
        body = fake_viettel_server.requests[0]["json"]
        assert body == {
            "model": "vai-tts",
            "input": "kiểm tra tham số",
            "response_format": FORMAT_MP3,
            **expected_extras,
        }

    async def test_400_unknown_params_retries_once_remembers_and_logs_once(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        async def _reject_extras(_req: web.Request, body: dict[str, Any]) -> web.Response:
            if "voice" in body or "speed" in body:
                return web.json_response(
                    {
                        "error": {
                            "message": "Unknown parameter: voice",
                            "type": "invalid_request_error",
                            "code": "unknown_parameter",
                        }
                    },
                    status=400,
                )
            return web.Response(
                body=make_mp3_frame(b"ok"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.model_hub_tts_handler = _reject_extras
        client = _make_mh_client(client_session, fake_viettel_server)

        with caplog.at_level(logging.WARNING, logger="custom_components.viettel_ai.api"):
            audio1 = await client.async_synthesize(
                text="lượt một",
                audio_format=FORMAT_MP3,
                voice="hcm-diemmy",
                speed=1.1,
            )
            audio2 = await client.async_synthesize(
                text="lượt hai",
                audio_format=FORMAT_MP3,
                voice="hue-maingoc",
                speed=0.9,
            )
            audio3 = await client.async_synthesize(
                text="lượt ba",
                audio_format=FORMAT_MP3,
                voice="hcm-minhquan",
                speed=1.2,
            )

        assert audio1.startswith(b"\xff\xfb\x90\x00")
        assert audio2.startswith(b"\xff\xfb\x90\x00")
        assert audio3.startswith(b"\xff\xfb\x90\x00")

        # Call 1: 2 requests (with extras -> 400, retry without extras -> 200)
        # Calls 2 & 3: 1 request each, without voice/speed
        assert len(fake_viettel_server.requests) == 4
        assert "voice" in fake_viettel_server.requests[0]["json"]
        assert "speed" in fake_viettel_server.requests[0]["json"]
        for req in fake_viettel_server.requests[1:]:
            assert "voice" not in req["json"]
            assert "speed" not in req["json"]

        warning_records = [
            rec
            for rec in caplog.records
            if rec.levelno == logging.WARNING and "voice/speed" in rec.getMessage()
        ]
        assert len(warning_records) == 1

    async def test_400_retry_also_fails_raises_api_error_without_looping(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        async def _always_400(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {
                    "error": {
                        "message": "Invalid input text",
                        "type": "invalid_request_error",
                        "code": "bad_request",
                    }
                },
                status=400,
            )

        fake_viettel_server.model_hub_tts_handler = _always_400
        client = _make_mh_client(client_session, fake_viettel_server)

        with pytest.raises(ViettelAIAPIError) as exc_info:
            await client.async_synthesize(
                text="lỗi 400",
                audio_format=FORMAT_MP3,
                voice="hcm-diemmy",
                speed=1.1,
            )

        assert not isinstance(exc_info.value, (ViettelAIAuthError, ViettelAIQuotaError))
        assert len(fake_viettel_server.requests) == 2

    @pytest.mark.parametrize(
        ("http_status", "err_type", "err_code", "expected_exc"),
        [
            (401, "authentication_error", "invalid_api_key", ViettelAIAuthError),
            (403, "permission_error", "permission_denied", ViettelAIAuthError),
            (402, "insufficient_quota", "billing_hard_limit_reached", ViettelAIQuotaError),
            (429, "rate_limit_error", "rate_limit_exceeded", ViettelAIQuotaError),
        ],
    )
    async def test_tts_openai_error_classification_no_retry_loop(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        http_status: int,
        err_type: str,
        err_code: str,
        expected_exc: type[Exception],
    ) -> None:
        async def _fail(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {
                    "error": {
                        "message": f"Model Hub error with {VALID_MODEL_HUB_KEY}",
                        "type": err_type,
                        "code": err_code,
                    }
                },
                status=http_status,
            )

        fake_viettel_server.model_hub_tts_handler = _fail
        client = _make_mh_client(client_session, fake_viettel_server)

        with pytest.raises(expected_exc) as exc_info:
            await client.async_synthesize(
                text="xin chào",
                audio_format=FORMAT_MP3,
                voice="hcm-diemmy",
                speed=1.1,
            )

        assert len(fake_viettel_server.requests) == 1
        _assert_no_secrets(str(exc_info.value), VALID_MODEL_HUB_KEY)

    async def test_400_with_openai_auth_or_quota_code_does_not_retry(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        async def _quota_400(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {
                    "error": {
                        "message": "Insufficient quota",
                        "type": "insufficient_quota",
                        "code": "insufficient_quota",
                    }
                },
                status=400,
            )

        fake_viettel_server.model_hub_tts_handler = _quota_400
        client = _make_mh_client(client_session, fake_viettel_server)

        with pytest.raises(ViettelAIQuotaError):
            await client.async_synthesize(
                text="xin chào",
                voice="hcm-diemmy",
                speed=1.1,
            )

        assert len(fake_viettel_server.requests) == 1


class TestModelHubClientSTT:
    """Tests for ModelHubClient.async_recognize."""

    async def test_sends_multipart_and_reads_text(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        wav = make_wav_bytes()
        fake_viettel_server.model_hub_stt_payload = {"text": "  chào buổi sáng  "}
        client = _make_mh_client(client_session, fake_viettel_server)

        result = await client.async_recognize(wav, filename="sample.wav")

        assert result == "chào buổi sáng"
        assert len(fake_viettel_server.requests) == 1
        req = fake_viettel_server.requests[0]
        assert req["method"] == "POST"
        assert req["path"] == "/model-as-a-service/v1/audio/transcriptions"
        headers_lower = {k.lower(): v for k, v in req["headers"].items()}
        assert headers_lower["authorization"] == f"Bearer {VALID_MODEL_HUB_KEY}"
        parts = req["multipart"]
        assert parts["model"]["data"] == b"vai-stt"
        assert parts["language"]["data"] == b"vi"
        assert parts["file"]["content_type"] == "audio/wav"
        assert parts["file"]["filename"] == "sample.wav"
        assert parts["file"]["data"] == wav

    @pytest.mark.parametrize(
        ("http_status", "err_type", "err_code", "expected_exc"),
        [
            (401, "authentication_error", "invalid_api_key", ViettelAIAuthError),
            (403, "permission_error", "forbidden", ViettelAIAuthError),
            (402, "insufficient_quota", "insufficient_quota", ViettelAIQuotaError),
            (429, "rate_limit_error", "rate_limit_exceeded", ViettelAIQuotaError),
        ],
    )
    async def test_stt_openai_error_classification(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        http_status: int,
        err_type: str,
        err_code: str,
        expected_exc: type[Exception],
    ) -> None:
        async def _fail(_req: web.Request, _parts: dict[str, Any]) -> web.Response:
            return web.json_response(
                {
                    "error": {
                        "message": f"STT error Bearer {VALID_MODEL_HUB_KEY}",
                        "type": err_type,
                        "code": err_code,
                    }
                },
                status=http_status,
            )

        fake_viettel_server.model_hub_stt_handler = _fail
        client = _make_mh_client(client_session, fake_viettel_server)

        with pytest.raises(expected_exc) as exc_info:
            await client.async_recognize(make_wav_bytes())

        _assert_no_secrets(str(exc_info.value), VALID_MODEL_HUB_KEY)


class TestViettelAIClientQuotaErrors:
    """Tests for quota/rate-limit classification on ViettelAIClient (Trải nghiệm)."""

    @pytest.mark.parametrize(
        ("http_status", "payload"),
        [
            (402, {"code": 402, "message": "Payment required"}),
            (429, {"code": 429, "message": "Too many requests"}),
            (200, {"code": 400, "vi_message": "Hết hạn mức sử dụng"}),
            (200, {"code": 400, "en_message": "Daily quota exceeded"}),
        ],
    )
    async def test_tts_raises_quota_error(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        http_status: int,
        payload: dict[str, Any],
    ) -> None:
        async def _quota(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(payload, status=http_status)

        fake_viettel_server.tts_handler = _quota
        client = _make_trial_client(client_session, fake_viettel_server)

        with pytest.raises(ViettelAIQuotaError):
            await client.async_synthesize(
                text="xin chào",
                voice=DEFAULT_VOICE,
                speed=DEFAULT_SPEED,
                audio_format=FORMAT_MP3,
                without_filter=False,
            )

    @pytest.mark.parametrize(
        ("http_status", "payload"),
        [
            (402, {"code": 402, "message": "Payment required"}),
            (429, {"code": 429, "message": "Too many requests"}),
            (200, {"code": 400, "vi_message": "Hết hạn mức sử dụng"}),
            (200, {"code": 400, "en_message": "Account quota exceeded"}),
        ],
    )
    async def test_stt_raises_quota_error(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        http_status: int,
        payload: dict[str, Any],
    ) -> None:
        async def _quota(_req: web.Request, _parts: dict[str, Any]) -> web.Response:
            return web.json_response(payload, status=http_status)

        fake_viettel_server.stt_handler = _quota
        client = _make_trial_client(client_session, fake_viettel_server)

        with pytest.raises(ViettelAIQuotaError):
            await client.async_recognize(make_wav_bytes())


class TestSourceRouterFailover:
    """Tests for SourceRouter in trai_nghiem_truoc and fixed modes."""

    async def test_trial_healthy_uses_trial(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        trial_client = _make_trial_client(client_session, fake_viettel_server)
        mh_client = _make_mh_client(client_session, fake_viettel_server)
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=TraiNghiemSource(trial_client),
            model_hub=ModelHubSource(mh_client),
            secrets=(VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY),
        )

        audio = await router.tts("xin chào", TTSOptions())
        text = await router.stt(make_wav_bytes())

        assert audio
        assert text == "xin chào việt nam"
        assert router.last_source(OP_TTS) == SOURCE_TRAI_NGHIEM
        assert router.last_source(OP_STT) == SOURCE_TRAI_NGHIEM
        assert router.is_trial_in_cooldown(OP_TTS) is False
        assert router.is_trial_in_cooldown(OP_STT) is False
        assert all(
            not req["path"].startswith("/model-as-a-service")
            for req in fake_viettel_server.requests
        )

    async def test_403_cools_down_both_tts_and_stt_then_recovers(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        clock = _FakeClock()
        trial_should_fail = True
        trial_calls = 0

        async def _trial_tts(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            nonlocal trial_calls
            trial_calls += 1
            if trial_should_fail:
                return web.json_response(
                    {"code": 403, "vi_message": "Bị từ chối quyền truy cập"},
                    status=403,
                )
            return web.Response(
                body=make_mp3_frame(b"trial"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_tts
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=TraiNghiemSource(
                _make_trial_client(client_session, fake_viettel_server)
            ),
            model_hub=ModelHubSource(
                _make_mh_client(client_session, fake_viettel_server)
            ),
            clock=clock,
            secrets=(VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY),
        )

        # First call fails 403 -> fallback to Model Hub and cool down both ops
        await router.tts("lượt 1", TTSOptions())
        assert trial_calls == 1
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB
        assert router.is_trial_in_cooldown(OP_TTS) is True
        assert router.is_trial_in_cooldown(OP_STT) is True

        # Before 3600s: TTS and STT skip trial and go straight to Model Hub
        clock.advance(SOURCE_COOLDOWN_SECONDS - 1)
        await router.tts("lượt 2", TTSOptions())
        stt_text = await router.stt(make_wav_bytes())
        assert stt_text == "xin chào từ model hub"
        assert trial_calls == 1
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB
        assert router.last_source(OP_STT) == SOURCE_MODEL_HUB

        # At >= 3600s: trial is healthy again and router switches back
        trial_should_fail = False
        clock.advance(1)
        audio = await router.tts("lượt 3", TTSOptions())
        assert audio == make_mp3_frame(b"trial")
        assert trial_calls == 2
        assert router.last_source(OP_TTS) == SOURCE_TRAI_NGHIEM
        assert router.is_trial_in_cooldown(OP_TTS) is False

    async def test_quota_cools_down_only_failing_operation_then_recovers(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        clock = _FakeClock()
        trial_quota_exhausted = True
        trial_tts_calls = 0

        async def _trial_tts(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            nonlocal trial_tts_calls
            trial_tts_calls += 1
            if trial_quota_exhausted:
                return web.json_response(
                    {"code": 429, "vi_message": "Hết hạn mức sử dụng"},
                    status=429,
                )
            return web.Response(
                body=make_mp3_frame(b"trial-ok"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_tts
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=TraiNghiemSource(
                _make_trial_client(client_session, fake_viettel_server)
            ),
            model_hub=ModelHubSource(
                _make_mh_client(client_session, fake_viettel_server)
            ),
            clock=clock,
            secrets=(VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY),
        )

        # Quota error on TTS -> fallback and cooldown for TTS only
        await router.tts("lượt 1", TTSOptions())
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB
        assert router.is_trial_in_cooldown(OP_TTS) is True
        assert router.is_trial_in_cooldown(OP_STT) is False

        # STT still uses trial while TTS is in cooldown
        stt_text = await router.stt(make_wav_bytes())
        assert stt_text == "xin chào việt nam"
        assert router.last_source(OP_STT) == SOURCE_TRAI_NGHIEM

        # Subsequent TTS call within cooldown skips trial
        clock.advance(100)
        await router.tts("lượt 2", TTSOptions())
        assert trial_tts_calls == 1

        # After cooldown, TTS retries trial and switches back
        trial_quota_exhausted = False
        clock.advance(SOURCE_COOLDOWN_SECONDS)
        audio = await router.tts("lượt 3", TTSOptions())
        assert audio == make_mp3_frame(b"trial-ok")
        assert trial_tts_calls == 2
        assert router.last_source(OP_TTS) == SOURCE_TRAI_NGHIEM
        assert router.is_trial_in_cooldown(OP_TTS) is False

    async def test_connection_error_falls_back_without_cooldown(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        clock = _FakeClock()

        class _FlakyTrial(TraiNghiemSource):
            def __init__(self, client: ViettelAIClient) -> None:
                super().__init__(client)
                self.calls = 0

            async def tts(self, text: str, opts: TTSOptions) -> bytes:
                self.calls += 1
                if self.calls == 1:
                    raise ViettelAIConnectionError("Tạm thời mất kết nối")
                return await super().tts(text, opts)

        trial_src = _FlakyTrial(_make_trial_client(client_session, fake_viettel_server))
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=trial_src,
            model_hub=ModelHubSource(
                _make_mh_client(client_session, fake_viettel_server)
            ),
            clock=clock,
            secrets=(VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY),
        )

        # Call 1 fails with connection error -> tries Model Hub, NO cooldown
        await router.tts("lượt 1", TTSOptions())
        assert trial_src.calls == 1
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB
        assert router.is_trial_in_cooldown(OP_TTS) is False

        # Call 2 immediately retries trial (without advancing clock)
        await router.tts("lượt 2", TTSOptions())
        assert trial_src.calls == 2
        assert router.last_source(OP_TTS) == SOURCE_TRAI_NGHIEM

    async def test_both_sources_fail_raises_sanitized_hub_error_and_records_both(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        async def _trial_fail(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {
                    "code": 403,
                    "vi_message": f"Lỗi trial {VALID_TEST_TOKEN} Bearer {VALID_MODEL_HUB_KEY}",
                },
                status=403,
            )

        async def _mh_fail(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {
                    "error": {
                        "message": f"Lỗi hub {VALID_MODEL_HUB_KEY} {VALID_TEST_TOKEN}",
                        "type": "rate_limit_error",
                        "code": "rate_limit_exceeded",
                    }
                },
                status=429,
            )

        fake_viettel_server.tts_handler = _trial_fail
        fake_viettel_server.model_hub_tts_handler = _mh_fail

        trial_client = _make_trial_client(client_session, fake_viettel_server)
        mh_client = _make_mh_client(client_session, fake_viettel_server)
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=TraiNghiemSource(trial_client),
            model_hub=ModelHubSource(mh_client),
            secrets=(VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY),
        )

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ViettelAIQuotaError) as exc_info:
                await router.tts("xin chào", TTSOptions())

        errors = router.last_errors(OP_TTS)
        assert errors[SOURCE_TRAI_NGHIEM] is not None
        assert errors[SOURCE_MODEL_HUB] is not None

        _assert_no_secrets(repr(trial_client), VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY)
        _assert_no_secrets(repr(mh_client), VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY)
        _assert_no_secrets(str(exc_info.value), VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY)
        _assert_no_secrets(
            str(errors[SOURCE_TRAI_NGHIEM]), VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY
        )
        _assert_no_secrets(
            str(errors[SOURCE_MODEL_HUB]), VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY
        )
        _assert_no_secrets(caplog.text, VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY)

    async def test_single_source_only_trial(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=TraiNghiemSource(
                _make_trial_client(client_session, fake_viettel_server)
            ),
            model_hub=None,
        )

        assert await router.tts("xin chào", TTSOptions())
        assert await router.stt(make_wav_bytes()) == "xin chào việt nam"
        assert router.last_source(OP_TTS) == SOURCE_TRAI_NGHIEM
        assert router.last_source(OP_STT) == SOURCE_TRAI_NGHIEM

    async def test_single_source_only_model_hub(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=None,
            model_hub=ModelHubSource(
                _make_mh_client(client_session, fake_viettel_server)
            ),
        )

        assert await router.tts("xin chào", TTSOptions())
        assert await router.stt(make_wav_bytes()) == "xin chào từ model hub"
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB
        assert router.last_source(OP_STT) == SOURCE_MODEL_HUB

    async def test_fixed_mode_trai_nghiem_does_not_failover(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        async def _trial_403(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response({"code": 403, "message": "Forbidden"}, status=403)

        fake_viettel_server.tts_handler = _trial_403
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM,
            trai_nghiem=TraiNghiemSource(
                _make_trial_client(client_session, fake_viettel_server)
            ),
            model_hub=ModelHubSource(
                _make_mh_client(client_session, fake_viettel_server)
            ),
        )

        with pytest.raises(ViettelAIAuthError):
            await router.tts("xin chào", TTSOptions())

        assert all(
            not req["path"].startswith("/model-as-a-service")
            for req in fake_viettel_server.requests
        )

    async def test_fixed_mode_model_hub_does_not_failover(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        async def _mh_401(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {
                    "error": {
                        "message": "Invalid key",
                        "type": "authentication_error",
                        "code": "invalid_api_key",
                    }
                },
                status=401,
            )

        fake_viettel_server.model_hub_tts_handler = _mh_401
        router = SourceRouter(
            mode=SOURCE_MODEL_HUB,
            trai_nghiem=TraiNghiemSource(
                _make_trial_client(client_session, fake_viettel_server)
            ),
            model_hub=ModelHubSource(
                _make_mh_client(client_session, fake_viettel_server)
            ),
        )

        with pytest.raises(ViettelAIAuthError):
            await router.tts("xin chào", TTSOptions())

        assert all(
            req["path"].startswith("/model-as-a-service")
            for req in fake_viettel_server.requests
        )


class TestSourceConfigHelpers:
    """Tests for resolve_default_source_mode and get_effective_config."""

    @pytest.mark.parametrize(
        ("has_trial", "has_mh", "expected"),
        [
            (True, True, SOURCE_TRAI_NGHIEM_TRUOC),
            (True, False, SOURCE_TRAI_NGHIEM),
            (False, True, SOURCE_MODEL_HUB),
            (False, False, SOURCE_TRAI_NGHIEM),
        ],
    )
    def test_resolve_default_source_mode(
        self,
        has_trial: bool,
        has_mh: bool,
        expected: str,
    ) -> None:
        assert resolve_default_source_mode(has_trial, has_mh) == expected

    def test_get_effective_config_options_override_data(self) -> None:
        entry = FakeConfigEntry(
            data={
                CONF_TOKEN: VALID_TEST_TOKEN,
                CONF_MODEL_HUB_API_KEY: "old-hub-key",
                CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            },
            options={
                CONF_TOKEN: f"  {VALID_TEST_TOKEN}-new  ",
                CONF_MODEL_HUB_API_KEY: f"  {VALID_MODEL_HUB_KEY}  ",
                CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC,
            },
        )
        trial, hub, mode = get_effective_config(entry)
        assert trial == f"{VALID_TEST_TOKEN}-new"
        assert hub == VALID_MODEL_HUB_KEY
        assert mode == SOURCE_TRAI_NGHIEM_TRUOC

    def test_get_effective_config_defaults_to_trai_nghiem_truoc_with_both_keys(
        self,
    ) -> None:
        entry = FakeConfigEntry(
            data={
                CONF_TOKEN: VALID_TEST_TOKEN,
                CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY,
            }
        )
        trial, hub, mode = get_effective_config(entry)
        assert trial == VALID_TEST_TOKEN
        assert hub == VALID_MODEL_HUB_KEY
        assert mode == SOURCE_TRAI_NGHIEM_TRUOC

    def test_get_effective_config_normalizes_missing_fixed_source(self) -> None:
        entry_only_hub = FakeConfigEntry(
            data={
                CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY,
                CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM,
            }
        )
        assert get_effective_config(entry_only_hub) == (
            "",
            VALID_MODEL_HUB_KEY,
            SOURCE_MODEL_HUB,
        )

        entry_only_trial = FakeConfigEntry(
            data={
                CONF_TOKEN: VALID_TEST_TOKEN,
                CONF_SOURCE_MODE: SOURCE_MODEL_HUB,
            }
        )
        assert get_effective_config(entry_only_trial) == (
            VALID_TEST_TOKEN,
            "",
            SOURCE_TRAI_NGHIEM,
        )

    def test_get_effective_config_invalid_mode_falls_back(self) -> None:
        entry = FakeConfigEntry(
            data={
                CONF_TOKEN: VALID_TEST_TOKEN,
                CONF_MODEL_HUB_API_KEY: VALID_MODEL_HUB_KEY,
                CONF_SOURCE_MODE: "khong_hop_le",
            }
        )
        assert get_effective_config(entry)[2] == SOURCE_TRAI_NGHIEM_TRUOC
