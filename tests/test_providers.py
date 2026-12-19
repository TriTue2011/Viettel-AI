"""Unit and integration tests for ModelHubClient, SourceRouter, and provider config."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import logging
from typing import Any

import aiohttp
from aiohttp import web
import pytest

from custom_components.viettel_ai.api import (
    ModelHubClient,
    PlateDetectionResult,
    ViettelAIAPIError,
    ViettelAIAuthError,
    ViettelAIClient,
    ViettelAIConnectionError,
    ViettelAIError,
    ViettelAIQuotaError,
)
from custom_components.viettel_ai.const import (
    CONF_KEY_ENABLED,
    CONF_KEY_ID,
    CONF_KEY_LABEL,
    CONF_KEY_VALUE,
    CONF_MODEL_HUB_API_KEY,
    CONF_MODEL_HUB_KEYS,
    CONF_SOURCE_MODE,
    CONF_TOKEN,
    CONF_TRAI_NGHIEM_KEYS,
    DEFAULT_SPEED,
    DEFAULT_VOICE,
    FORMAT_MP3,
    FORMAT_WAV,
    MAX_TRANSIENT_COOLDOWN_SECONDS,
    OP_ANPR,
    OP_STT,
    OP_TTS,
    RATE_LIMIT_COOLDOWN_SECONDS,
    SOURCE_COOLDOWN_SECONDS,
    SOURCE_MODEL_HUB,
    SOURCE_TRAI_NGHIEM,
    SOURCE_TRAI_NGHIEM_TRUOC,
)
from custom_components.viettel_ai.providers import (
    APIKeyConfig,
    KeyedSource,
    ModelHubSource,
    SourceRouter,
    TraiNghiemSource,
    TTSOptions,
    assign_effective_labels,
    get_all_entry_secrets,
    get_effective_config,
    get_effective_keys_and_mode,
    mask_secret,
    normalize_key_list,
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

TRIAL_KEY_1 = "TRIAL_SECRET_KEY_ONE_1111"
TRIAL_KEY_2 = "TRIAL_SECRET_KEY_TWO_2222"
TRIAL_KEY_3 = "TRIAL_SECRET_KEY_THREE_3333"
MH_KEY_1 = "MH_SECRET_KEY_ONE_AAAA"
MH_KEY_2 = "MH_SECRET_KEY_TWO_BBBB"
DISABLED_KEY = "DISABLED_SECRET_KEY_ZZZZ"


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


def _trial_keyed(
    session: aiohttp.ClientSession,
    fake_server: FakeViettelServer,
    key_id: str,
    token: str,
    *,
    label: str = "",
    enabled: bool = True,
) -> KeyedSource:
    return KeyedSource(
        key_id=key_id,
        group=SOURCE_TRAI_NGHIEM,
        label=label,
        source=TraiNghiemSource(_make_trial_client(session, fake_server, token=token)),
        enabled=enabled,
    )


def _mh_keyed(
    session: aiohttp.ClientSession,
    fake_server: FakeViettelServer,
    key_id: str,
    api_key: str,
    *,
    label: str = "",
    enabled: bool = True,
) -> KeyedSource:
    return KeyedSource(
        key_id=key_id,
        group=SOURCE_MODEL_HUB,
        label=label,
        source=ModelHubSource(_make_mh_client(session, fake_server, api_key=api_key)),
        enabled=enabled,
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
            "voice": DEFAULT_VOICE,  # Model Hub bắt buộc voice (đo thật 19/12)
        }
        assert "speed" not in req["json"]

    @pytest.mark.parametrize(
        ("voice", "speed", "expected_extras"),
        [
            ("hcm-diemmy", DEFAULT_SPEED, {"voice": "hcm-diemmy"}),
            (DEFAULT_VOICE, 1.1, {"voice": DEFAULT_VOICE, "speed": 1.1}),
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
            if "speed" in body:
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
            assert "voice" in req["json"]  # voice bắt buộc, không bao giờ bỏ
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

        with pytest.raises(ViettelAIQuotaError) as exc_info:
            await client.async_synthesize(
                text="xin chào",
                voice=DEFAULT_VOICE,
                speed=DEFAULT_SPEED,
                audio_format=FORMAT_MP3,
                without_filter=False,
            )
        assert exc_info.value.is_rate_limit is (http_status == 429)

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

        with pytest.raises(ViettelAIQuotaError) as exc_info:
            await client.async_recognize(make_wav_bytes())
        assert exc_info.value.is_rate_limit is (http_status == 429)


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

    async def test_403_cools_down_all_ops_then_recovers(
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

        # First call fails 403 -> fallback to Model Hub and cool down all ops
        await router.tts("lượt 1", TTSOptions())
        assert trial_calls == 1
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB
        assert router.is_trial_in_cooldown(OP_TTS) is True
        assert router.is_trial_in_cooldown(OP_STT) is True
        assert router.is_trial_in_cooldown(OP_ANPR) is True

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

    async def test_402_quota_cools_down_only_failing_operation_for_3600s(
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
                    {"code": 402, "vi_message": "Hết hạn mức sử dụng"},
                    status=402,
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

        # 402 quota error on TTS -> fallback and 3600s cooldown for TTS only
        await router.tts("lượt 1", TTSOptions())
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB
        assert router.is_trial_in_cooldown(OP_TTS) is True
        assert router.is_trial_in_cooldown(OP_STT) is False
        assert router.is_trial_in_cooldown(OP_ANPR) is False

        # STT still uses trial while TTS is in cooldown
        stt_text = await router.stt(make_wav_bytes())
        assert stt_text == "xin chào việt nam"
        assert router.last_source(OP_STT) == SOURCE_TRAI_NGHIEM

        # Subsequent TTS call at 3599s still skips trial
        clock.advance(SOURCE_COOLDOWN_SECONDS - 1)
        await router.tts("lượt 2", TTSOptions())
        assert trial_tts_calls == 1

        # At 3600s, TTS retries trial and switches back
        trial_quota_exhausted = False
        clock.advance(1)
        audio = await router.tts("lượt 3", TTSOptions())
        assert audio == make_mp3_frame(b"trial-ok")
        assert trial_tts_calls == 2
        assert router.last_source(OP_TTS) == SOURCE_TRAI_NGHIEM
        assert router.is_trial_in_cooldown(OP_TTS) is False

    async def test_429_without_retry_after_cools_down_60s(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        clock = _FakeClock()
        trial_rate_limited = True
        trial_tts_calls = 0

        async def _trial_tts(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            nonlocal trial_tts_calls
            trial_tts_calls += 1
            if trial_rate_limited:
                return web.json_response(
                    {"code": 429, "message": "Too many requests"},
                    status=429,
                )
            return web.Response(
                body=make_mp3_frame(b"trial-60s"),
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

        await router.tts("lượt 1", TTSOptions())
        assert trial_tts_calls == 1
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB
        assert router.is_trial_in_cooldown(OP_TTS) is True
        assert router.is_trial_in_cooldown(OP_STT) is False

        # At 59s still resting
        clock.advance(RATE_LIMIT_COOLDOWN_SECONDS - 1)
        await router.tts("lượt 2", TTSOptions())
        assert trial_tts_calls == 1
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB

        # At 60s retries trial and recovers
        trial_rate_limited = False
        clock.advance(1)
        audio = await router.tts("lượt 3", TTSOptions())
        assert audio == make_mp3_frame(b"trial-60s")
        assert trial_tts_calls == 2
        assert router.last_source(OP_TTS) == SOURCE_TRAI_NGHIEM
        assert router.is_trial_in_cooldown(OP_TTS) is False

    async def test_429_with_numeric_retry_after_120s(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        clock = _FakeClock()
        trial_rate_limited = True
        trial_tts_calls = 0

        async def _trial_tts(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            nonlocal trial_tts_calls
            trial_tts_calls += 1
            if trial_rate_limited:
                return web.json_response(
                    {"code": 429, "message": "Rate limited"},
                    status=429,
                    headers={"Retry-After": "120"},
                )
            return web.Response(
                body=make_mp3_frame(b"trial-120s"),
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

        await router.tts("lượt 1", TTSOptions())
        assert trial_tts_calls == 1
        assert router.is_trial_in_cooldown(OP_TTS) is True

        # At 119s: must NOT retry trial yet
        clock.advance(119)
        await router.tts("lượt 2", TTSOptions())
        assert trial_tts_calls == 1
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB

        # At 120s: retries trial and succeeds
        trial_rate_limited = False
        clock.advance(1)
        audio = await router.tts("lượt 3", TTSOptions())
        assert audio == make_mp3_frame(b"trial-120s")
        assert trial_tts_calls == 2
        assert router.last_source(OP_TTS) == SOURCE_TRAI_NGHIEM

    async def test_429_with_http_date_retry_after_180s(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        retry_dt = datetime.now(timezone.utc) + timedelta(seconds=180)
        http_date = format_datetime(retry_dt, usegmt=True)

        async def _trial_tts(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {"code": 429, "message": "Too many requests"},
                status=429,
                headers={"Retry-After": http_date},
            )

        fake_viettel_server.tts_handler = _trial_tts

        # Direct client check: parsed retry_after should be a reasonable positive value near 180s
        trial_client = _make_trial_client(client_session, fake_viettel_server)
        with pytest.raises(ViettelAIQuotaError) as exc_info:
            await trial_client.async_synthesize(
                text="xin chào",
                voice=DEFAULT_VOICE,
                speed=DEFAULT_SPEED,
                audio_format=FORMAT_MP3,
                without_filter=False,
            )
        assert exc_info.value.is_rate_limit is True
        assert exc_info.value.retry_after is not None
        assert 150.0 <= exc_info.value.retry_after <= 185.0

        # Router check: cooldown lasts ~180s
        clock = _FakeClock()
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem=TraiNghiemSource(trial_client),
            model_hub=ModelHubSource(
                _make_mh_client(client_session, fake_viettel_server)
            ),
            clock=clock,
            secrets=(VALID_TEST_TOKEN, VALID_MODEL_HUB_KEY),
        )

        await router.tts("lượt 1", TTSOptions())
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB
        assert router.is_trial_in_cooldown(OP_TTS) is True

        clock.advance(140)
        assert router.is_trial_in_cooldown(OP_TTS) is True

        clock.advance(50)
        assert router.is_trial_in_cooldown(OP_TTS) is False

    async def test_token_expired_message_cools_down_all_three_ops_for_3600s(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        clock = _FakeClock()

        async def _trial_expired(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {"code": 400, "en_message": "Token expired"},
                status=200,
            )

        fake_viettel_server.tts_handler = _trial_expired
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

        await router.tts("lượt 1", TTSOptions())
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB
        assert router.is_trial_in_cooldown(OP_TTS) is True
        assert router.is_trial_in_cooldown(OP_STT) is True
        assert router.is_trial_in_cooldown(OP_ANPR) is True

        clock.advance(SOURCE_COOLDOWN_SECONDS - 1)
        assert router.is_trial_in_cooldown(OP_TTS) is True
        assert router.is_trial_in_cooldown(OP_STT) is True
        assert router.is_trial_in_cooldown(OP_ANPR) is True

        clock.advance(1)
        assert router.is_trial_in_cooldown(OP_TTS) is False
        assert router.is_trial_in_cooldown(OP_STT) is False
        assert router.is_trial_in_cooldown(OP_ANPR) is False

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

        assert "Mọi khoá đều lỗi" in str(exc_info.value)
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


class TestSourceRouterMultiKey:
    """Tests for multi-key ordering, failover, cooldown, redaction, STT & ANPR."""

    async def test_respects_user_order_and_skips_disabled_keys(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        fake_viettel_server.valid_tokens = {TRIAL_KEY_1, TRIAL_KEY_2}
        fake_viettel_server.valid_model_hub_keys = {MH_KEY_1}
        call_order: list[str] = []

        async def _trial_tts(_req: web.Request, body: dict[str, Any]) -> web.Response:
            tok = body.get("token", "")
            call_order.append(tok)
            if tok == TRIAL_KEY_1:
                return web.json_response({"code": 500, "message": "boom"}, status=500)
            return web.Response(
                body=make_mp3_frame(b"ok"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_tts
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                _trial_keyed(
                    client_session,
                    fake_viettel_server,
                    "t_off",
                    DISABLED_KEY,
                    label="Tắt",
                    enabled=False,
                ),
                _trial_keyed(
                    client_session,
                    fake_viettel_server,
                    "t1",
                    TRIAL_KEY_1,
                    label="TN chính",
                ),
                _trial_keyed(
                    client_session,
                    fake_viettel_server,
                    "t2",
                    TRIAL_KEY_2,
                    label="TN phụ",
                ),
            ],
            model_hub_sources=[
                _mh_keyed(client_session, fake_viettel_server, "m1", MH_KEY_1, label="MH 1")
            ],
            secrets=(DISABLED_KEY, TRIAL_KEY_1, TRIAL_KEY_2, MH_KEY_1),
        )

        audio = await router.tts("xin chào", TTSOptions())
        assert audio == make_mp3_frame(b"ok")
        assert call_order == [TRIAL_KEY_1, TRIAL_KEY_2]
        assert DISABLED_KEY not in call_order
        assert router.last_source(OP_TTS) == SOURCE_TRAI_NGHIEM
        assert router.last_key_label(OP_TTS) == "TN phụ"

    @pytest.mark.parametrize("status_code", [401, 403])
    async def test_401_403_cools_down_key1_all_ops_3600s_and_tries_key2_immediately(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        status_code: int,
    ) -> None:
        clock = _FakeClock()
        calls: list[str] = []

        async def _trial_tts(_req: web.Request, body: dict[str, Any]) -> web.Response:
            tok = body.get("token", "")
            calls.append(tok)
            if tok == TRIAL_KEY_1:
                return web.json_response(
                    {"code": status_code, "vi_message": "Token lỗi"},
                    status=status_code,
                )
            return web.Response(
                body=make_mp3_frame(b"key2"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_tts
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="TN 1"),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="TN 2"),
            ],
            clock=clock,
            secrets=(TRIAL_KEY_1, TRIAL_KEY_2),
        )

        audio = await router.tts("xin chào", TTSOptions())
        assert audio == make_mp3_frame(b"key2")
        assert calls == [TRIAL_KEY_1, TRIAL_KEY_2]
        assert router.last_key_label(OP_TTS) == "TN 2"
        assert router.is_key_in_cooldown("t1", OP_TTS) is True
        assert router.is_key_in_cooldown("t1", OP_STT) is True
        assert router.is_key_in_cooldown("t1", OP_ANPR) is True
        assert router.is_key_in_cooldown("t2", OP_TTS) is False
        assert router.resting_key_labels(OP_TTS) == ["TN 1"]
        assert router.resting_key_count(OP_TTS) == 1

        clock.advance(SOURCE_COOLDOWN_SECONDS - 1)
        assert router.is_key_in_cooldown("t1", OP_TTS) is True
        clock.advance(1)
        assert router.is_key_in_cooldown("t1", OP_TTS) is False

    async def test_429_on_key1_cools_down_and_tries_key2_immediately(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        clock = _FakeClock()
        calls: list[str] = []

        async def _trial_tts(_req: web.Request, body: dict[str, Any]) -> web.Response:
            tok = body.get("token", "")
            calls.append(tok)
            if tok == TRIAL_KEY_1:
                return web.json_response(
                    {"code": 429, "message": "Rate limit"},
                    status=429,
                    headers={"Retry-After": "90"},
                )
            return web.Response(
                body=make_mp3_frame(b"key2-429"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_tts
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="TN 1"),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="TN 2"),
            ],
            clock=clock,
            secrets=(TRIAL_KEY_1, TRIAL_KEY_2),
        )

        audio = await router.tts("xin chào", TTSOptions())
        assert audio == make_mp3_frame(b"key2-429")
        assert calls == [TRIAL_KEY_1, TRIAL_KEY_2]
        assert router.last_key_label(OP_TTS) == "TN 2"
        assert router.is_key_in_cooldown("t1", OP_TTS) is True
        assert router.is_key_in_cooldown("t1", OP_STT) is False

        clock.advance(89)
        assert router.is_key_in_cooldown("t1", OP_TTS) is True
        clock.advance(1)
        assert router.is_key_in_cooldown("t1", OP_TTS) is False

    @pytest.mark.parametrize(
        ("status", "payload"),
        [
            (402, {"code": 402, "vi_message": "Hết hạn mức"}),
            (200, {"code": 400, "vi_message": "Hết hạn mức"}),
        ],
    )
    async def test_quota_exhausted_on_key1_cools_down_3600s_and_tries_key2(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        status: int,
        payload: dict[str, Any],
    ) -> None:
        clock = _FakeClock()
        calls: list[str] = []

        async def _trial_tts(_req: web.Request, body: dict[str, Any]) -> web.Response:
            tok = body.get("token", "")
            calls.append(tok)
            if tok == TRIAL_KEY_1:
                return web.json_response(payload, status=status)
            return web.Response(
                body=make_mp3_frame(b"key2-quota"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_tts
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="TN 1"),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="TN 2"),
            ],
            clock=clock,
            secrets=(TRIAL_KEY_1, TRIAL_KEY_2),
        )

        audio = await router.tts("xin chào", TTSOptions())
        assert audio == make_mp3_frame(b"key2-quota")
        assert calls == [TRIAL_KEY_1, TRIAL_KEY_2]
        assert router.last_key_label(OP_TTS) == "TN 2"
        assert router.is_key_in_cooldown("t1", OP_TTS) is True
        assert router.is_key_in_cooldown("t1", OP_STT) is False

        clock.advance(SOURCE_COOLDOWN_SECONDS - 1)
        assert router.is_key_in_cooldown("t1", OP_TTS) is True
        clock.advance(1)
        assert router.is_key_in_cooldown("t1", OP_TTS) is False

    async def test_exhausts_all_trial_keys_then_falls_over_across_model_hub_keys(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        trace: list[str] = []

        async def _trial_tts(_req: web.Request, body: dict[str, Any]) -> web.Response:
            trace.append(body.get("token", ""))
            return web.json_response({"code": 402, "vi_message": "Hết hạn mức"}, status=402)

        async def _mh_tts(req: web.Request, _body: dict[str, Any]) -> web.Response:
            auth = req.headers.get("Authorization", "")
            trace.append(auth)
            if auth == f"Bearer {MH_KEY_1}":
                return web.json_response(
                    {"error": {"message": "Rate limited", "type": "rate_limit_error"}},
                    status=429,
                )
            return web.Response(
                body=make_mp3_frame(b"mh2-ok"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_tts
        fake_viettel_server.model_hub_tts_handler = _mh_tts
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="TN 1"),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="TN 2"),
            ],
            model_hub_sources=[
                _mh_keyed(client_session, fake_viettel_server, "m1", MH_KEY_1, label="MH 1"),
                _mh_keyed(client_session, fake_viettel_server, "m2", MH_KEY_2, label="MH 2"),
            ],
            secrets=(TRIAL_KEY_1, TRIAL_KEY_2, MH_KEY_1, MH_KEY_2),
        )

        audio = await router.tts("xin chào", TTSOptions())
        assert audio == make_mp3_frame(b"mh2-ok")
        assert trace == [
            TRIAL_KEY_1,
            TRIAL_KEY_2,
            f"Bearer {MH_KEY_1}",
            f"Bearer {MH_KEY_2}",
        ]
        assert router.last_source(OP_TTS) == SOURCE_MODEL_HUB
        assert router.last_key_label(OP_TTS) == "MH 2"

    async def test_fixed_mode_trai_nghiem_failovers_within_group_only(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        trial_calls: list[str] = []
        mh_calls = 0

        async def _trial_tts(_req: web.Request, body: dict[str, Any]) -> web.Response:
            tok = body.get("token", "")
            trial_calls.append(tok)
            if tok == TRIAL_KEY_1:
                return web.json_response({"code": 403, "message": "Forbidden"}, status=403)
            return web.Response(
                body=make_mp3_frame(b"t2"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        async def _mh_tts(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            nonlocal mh_calls
            mh_calls += 1
            return web.Response(body=make_mp3_frame(b"mh"), status=200)

        fake_viettel_server.tts_handler = _trial_tts
        fake_viettel_server.model_hub_tts_handler = _mh_tts
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="TN 1"),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="TN 2"),
            ],
            model_hub_sources=[
                _mh_keyed(client_session, fake_viettel_server, "m1", MH_KEY_1, label="MH 1")
            ],
        )

        audio = await router.tts("xin chào", TTSOptions())
        assert audio == make_mp3_frame(b"t2")
        assert trial_calls == [TRIAL_KEY_1, TRIAL_KEY_2]
        assert mh_calls == 0

    async def test_fixed_mode_model_hub_failovers_within_group_only(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        mh_calls: list[str] = []
        trial_calls = 0

        async def _trial_tts(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            nonlocal trial_calls
            trial_calls += 1
            return web.Response(body=make_mp3_frame(b"t"), status=200)

        async def _mh_tts(req: web.Request, _body: dict[str, Any]) -> web.Response:
            auth = req.headers.get("Authorization", "")
            mh_calls.append(auth)
            if auth == f"Bearer {MH_KEY_1}":
                return web.json_response(
                    {"error": {"message": "bad key", "code": "invalid_api_key"}},
                    status=401,
                )
            return web.Response(
                body=make_mp3_frame(b"m2"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_tts
        fake_viettel_server.model_hub_tts_handler = _mh_tts
        router = SourceRouter(
            mode=SOURCE_MODEL_HUB,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="TN 1")
            ],
            model_hub_sources=[
                _mh_keyed(client_session, fake_viettel_server, "m1", MH_KEY_1, label="MH 1"),
                _mh_keyed(client_session, fake_viettel_server, "m2", MH_KEY_2, label="MH 2"),
            ],
        )

        audio = await router.tts("xin chào", TTSOptions())
        assert audio == make_mp3_frame(b"m2")
        assert mh_calls == [f"Bearer {MH_KEY_1}", f"Bearer {MH_KEY_2}"]
        assert trial_calls == 0

    @pytest.mark.parametrize("error_kind", ["connection", "timeout", "http_500"])
    async def test_transient_error_fails_over_without_long_cooldown(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        error_kind: str,
    ) -> None:
        clock = _FakeClock()
        key1_calls = 0

        class _FlakySource(TraiNghiemSource):
            async def tts(self, text: str, opts: TTSOptions) -> bytes:
                nonlocal key1_calls
                key1_calls += 1
                if key1_calls == 1:
                    if error_kind == "connection":
                        raise ViettelAIConnectionError("Mất kết nối mạng")
                    if error_kind == "timeout":
                        raise ViettelAIConnectionError("Timeout khi gọi API")
                    raise ViettelAIAPIError("HTTP 500 server error", http_status=500)
                return make_mp3_frame(b"key1-recovered")

        fake_viettel_server.valid_tokens = {TRIAL_KEY_1, TRIAL_KEY_2}
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                KeyedSource(
                    key_id="t1",
                    group=SOURCE_TRAI_NGHIEM,
                    label="TN 1",
                    source=_FlakySource(
                        _make_trial_client(client_session, fake_viettel_server, TRIAL_KEY_1)
                    ),
                ),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="TN 2"),
            ],
            transient_cooldown_seconds=0.0,
            clock=clock,
        )

        # Call 1: transient failure on key 1 -> immediately succeeds on key 2, no cooldown
        await router.tts("lượt 1", TTSOptions())
        assert key1_calls == 1
        assert router.last_key_label(OP_TTS) == "TN 2"
        assert router.is_key_in_cooldown("t1", OP_TTS) is False

        # Call 2: without advancing clock, key 1 is retried immediately
        audio = await router.tts("lượt 2", TTSOptions())
        assert audio == make_mp3_frame(b"key1-recovered")
        assert key1_calls == 2
        assert router.last_key_label(OP_TTS) == "TN 1"

    async def test_transient_cooldown_is_capped_at_60s(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        clock = _FakeClock()

        async def _trial_500(_req: web.Request, body: dict[str, Any]) -> web.Response:
            if body.get("token") == TRIAL_KEY_1:
                return web.json_response({"code": 500, "message": "Server error"}, status=500)
            return web.Response(
                body=make_mp3_frame(b"t2"),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_500
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="TN 1"),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="TN 2"),
            ],
            transient_cooldown_seconds=300.0,
            clock=clock,
        )

        await router.tts("xin chào", TTSOptions())
        assert router.is_key_in_cooldown("t1", OP_TTS) is True

        clock.advance(MAX_TRANSIENT_COOLDOWN_SECONDS - 1)
        assert router.is_key_in_cooldown("t1", OP_TTS) is True

        clock.advance(1)
        assert router.is_key_in_cooldown("t1", OP_TTS) is False

    async def test_never_retries_more_than_total_enabled_candidate_keys(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        calls = 0

        async def _always_fail_trial(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            nonlocal calls
            calls += 1
            return web.json_response({"code": 500, "message": "fail"}, status=500)

        async def _always_fail_mh(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            nonlocal calls
            calls += 1
            return web.json_response(
                {"error": {"message": "fail", "code": "server_error"}},
                status=500,
            )

        fake_viettel_server.tts_handler = _always_fail_trial
        fake_viettel_server.model_hub_tts_handler = _always_fail_mh
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="TN 1"),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="TN 2"),
                _trial_keyed(
                    client_session,
                    fake_viettel_server,
                    "t_off",
                    DISABLED_KEY,
                    label="TN tắt",
                    enabled=False,
                ),
            ],
            model_hub_sources=[
                _mh_keyed(client_session, fake_viettel_server, "m1", MH_KEY_1, label="MH 1"),
                _mh_keyed(client_session, fake_viettel_server, "m2", MH_KEY_2, label="MH 2"),
            ],
        )

        with pytest.raises(ViettelAIAPIError):
            await router.tts("xin chào", TTSOptions())

        assert calls == 4

    async def test_all_keys_fail_lists_labels_and_reasons_and_redacts_secrets(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        all_secrets = (TRIAL_KEY_1, TRIAL_KEY_2, MH_KEY_1)

        async def _trial_fail(_req: web.Request, body: dict[str, Any]) -> web.Response:
            tok = body.get("token", "")
            if tok == TRIAL_KEY_1:
                return web.json_response(
                    {"code": 403, "vi_message": f"Cấm {TRIAL_KEY_1} Bearer {MH_KEY_1}"},
                    status=403,
                )
            return web.json_response(
                {"code": 402, "vi_message": f"Hết tiền {TRIAL_KEY_2}"},
                status=402,
            )

        async def _mh_fail(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {
                    "error": {
                        "message": f"Vượt tải Bearer {MH_KEY_1} {TRIAL_KEY_1}",
                        "type": "rate_limit_error",
                    }
                },
                status=429,
            )

        fake_viettel_server.tts_handler = _trial_fail
        fake_viettel_server.model_hub_tts_handler = _mh_fail
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="Nhà"),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="Văn phòng"),
            ],
            model_hub_sources=[
                _mh_keyed(client_session, fake_viettel_server, "m1", MH_KEY_1, label="Dự phòng MH")
            ],
            secrets=all_secrets,
        )

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ViettelAIError) as exc_info:
                await router.tts("xin chào", TTSOptions())

        msg = str(exc_info.value)
        assert "Mọi khoá đều lỗi" in msg
        assert "Nhà" in msg
        assert "Văn phòng" in msg
        assert "Dự phòng MH" in msg
        assert "Cấm" in msg
        assert "Hết tiền" in msg
        assert "Vượt tải" in msg
        _assert_no_secrets(msg, *all_secrets)
        _assert_no_secrets(caplog.text, *all_secrets)

        errors_by_label = router.last_errors_by_label(OP_TTS)
        assert set(errors_by_label) == {"Nhà", "Văn phòng", "Dự phòng MH"}
        for err_text in errors_by_label.values():
            assert err_text is not None
            _assert_no_secrets(err_text, *all_secrets)

    async def test_all_keys_in_cooldown_makes_no_api_call_and_reports_resting(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        clock = _FakeClock()

        async def _trial_403(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response({"code": 403, "vi_message": "Từ chối"}, status=403)

        async def _mh_401(_req: web.Request, _body: dict[str, Any]) -> web.Response:
            return web.json_response(
                {"error": {"message": "Sai key", "code": "invalid_api_key"}},
                status=401,
            )

        fake_viettel_server.tts_handler = _trial_403
        fake_viettel_server.model_hub_tts_handler = _mh_401
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="TN 1")
            ],
            model_hub_sources=[
                _mh_keyed(client_session, fake_viettel_server, "m1", MH_KEY_1, label="MH 1")
            ],
            clock=clock,
            secrets=(TRIAL_KEY_1, MH_KEY_1),
        )

        with pytest.raises(ViettelAIAuthError):
            await router.tts("lượt 1", TTSOptions())

        req_count_after_first = len(fake_viettel_server.requests)
        assert req_count_after_first == 2

        with pytest.raises(ViettelAIError) as exc_info:
            await router.tts("lượt 2", TTSOptions())

        # Plain ViettelAIError, zero new HTTP calls, lists resting labels
        assert type(exc_info.value) is ViettelAIError
        assert len(fake_viettel_server.requests) == req_count_after_first
        msg = str(exc_info.value)
        assert "Mọi khoá đều lỗi" in msg
        assert "TN 1" in msg
        assert "MH 1" in msg
        assert "đang tạm nghỉ" in msg

    async def test_recovery_resets_cooldown_and_restores_highest_priority_key_label(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        clock = _FakeClock()
        key1_broken = True

        async def _trial_tts(_req: web.Request, body: dict[str, Any]) -> web.Response:
            tok = body.get("token", "")
            if tok == TRIAL_KEY_1 and key1_broken:
                return web.json_response({"code": 402, "vi_message": "Hết hạn mức"}, status=402)
            return web.Response(
                body=make_mp3_frame(tok.encode("utf-8")[:8]),
                status=200,
                headers={"Content-Type": "audio/mpeg"},
            )

        fake_viettel_server.tts_handler = _trial_tts
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="Ưu tiên 1"),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="Ưu tiên 2"),
            ],
            clock=clock,
        )

        await router.tts("lượt 1", TTSOptions())
        assert router.last_key_label(OP_TTS) == "Ưu tiên 2"
        assert router.is_key_in_cooldown("t1", OP_TTS) is True

        key1_broken = False
        clock.advance(SOURCE_COOLDOWN_SECONDS)
        await router.tts("lượt 2", TTSOptions())
        assert router.last_key_label(OP_TTS) == "Ưu tiên 1"
        assert router.is_key_in_cooldown("t1", OP_TTS) is False
        assert router.resting_key_count(OP_TTS) == 0

    async def test_stt_failover_across_trial_and_model_hub_keys(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        calls: list[str] = []

        async def _trial_stt(_req: web.Request, parts: dict[str, Any]) -> web.Response:
            tok = parts.get("token", {}).get("data", b"").decode("utf-8")
            calls.append(tok)
            return web.json_response({"code": 402, "vi_message": "Hết hạn mức"}, status=402)

        async def _mh_stt(req: web.Request, _parts: dict[str, Any]) -> web.Response:
            auth = req.headers.get("Authorization", "")
            calls.append(auth)
            if auth == f"Bearer {MH_KEY_1}":
                return web.json_response(
                    {"error": {"message": "Rate limit", "type": "rate_limit_error"}},
                    status=429,
                )
            return web.json_response({"text": "kết quả từ MH 2"}, status=200)

        fake_viettel_server.stt_handler = _trial_stt
        fake_viettel_server.model_hub_stt_handler = _mh_stt
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM_TRUOC,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="TN 1"),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="TN 2"),
            ],
            model_hub_sources=[
                _mh_keyed(client_session, fake_viettel_server, "m1", MH_KEY_1, label="MH 1"),
                _mh_keyed(client_session, fake_viettel_server, "m2", MH_KEY_2, label="MH 2"),
            ],
        )

        text = await router.stt(make_wav_bytes())
        assert text == "kết quả từ MH 2"
        assert calls == [
            TRIAL_KEY_1,
            TRIAL_KEY_2,
            f"Bearer {MH_KEY_1}",
            f"Bearer {MH_KEY_2}",
        ]
        assert router.last_source(OP_STT) == SOURCE_MODEL_HUB
        assert router.last_key_label(OP_STT) == "MH 2"

    async def test_anpr_failover_uses_only_trial_keys_and_ignores_model_hub(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        anpr_calls: list[str] = []

        async def _anpr(_req: web.Request, parts: dict[str, Any]) -> web.Response:
            tok = parts.get("token", {}).get("data", b"").decode("utf-8")
            anpr_calls.append(tok)
            if tok == TRIAL_KEY_1:
                return web.json_response({"code": 403, "vi_message": "Từ chối"}, status=403)
            return web.json_response(
                {
                    "number": "51F-999.99",
                    "confident": 0.95,
                    "description": "Biển trắng",
                    "request_id": "anpr-2",
                    "response_code": 200,
                },
                status=200,
            )

        fake_viettel_server.anpr_handler = _anpr
        router = SourceRouter(
            mode=SOURCE_MODEL_HUB,
            trai_nghiem_sources=[
                _trial_keyed(client_session, fake_viettel_server, "t1", TRIAL_KEY_1, label="TN 1"),
                _trial_keyed(client_session, fake_viettel_server, "t2", TRIAL_KEY_2, label="TN 2"),
            ],
            model_hub_sources=[
                _mh_keyed(client_session, fake_viettel_server, "m1", MH_KEY_1, label="MH 1")
            ],
        )

        result = await router.detect_plate(b"\xff\xd8\xff\xe0fakejpeg")
        assert isinstance(result, PlateDetectionResult)
        assert result.bien_so == "51F-999.99"
        assert anpr_calls == [TRIAL_KEY_1, TRIAL_KEY_2]
        assert router.last_source(OP_ANPR) == SOURCE_TRAI_NGHIEM
        assert router.last_key_label(OP_ANPR) == "TN 2"
        # 403 on ANPR key 1 cools it down across TTS/STT/ANPR
        assert router.is_key_in_cooldown("t1", OP_TTS) is True
        assert router.is_key_in_cooldown("t1", OP_STT) is True
        assert router.is_key_in_cooldown("t1", OP_ANPR) is True
        assert all(
            not req["path"].startswith("/model-as-a-service")
            for req in fake_viettel_server.requests
        )

    async def test_anpr_with_only_model_hub_raises_viettel_error(
        self,
        fake_viettel_server: FakeViettelServer,
        client_session: aiohttp.ClientSession,
    ) -> None:
        router = SourceRouter(
            mode=SOURCE_MODEL_HUB,
            model_hub_sources=[
                _mh_keyed(client_session, fake_viettel_server, "m1", MH_KEY_1, label="MH 1")
            ],
        )

        with pytest.raises(ViettelAIError, match="Trải nghiệm"):
            await router.detect_plate(b"\xff\xd8\xff\xe0fakejpeg")
        assert fake_viettel_server.requests == []


class TestSourceConfigHelpers:
    """Tests for mask_secret, label/key normalization, and config readers."""

    @pytest.mark.parametrize(
        ("secret", "expected"),
        [
            ("abcdefghijklmnop", "abcd…mnop"),
            ("123456789", "1234…6789"),
            ("12345678", "12…78"),
            ("12345", "12…45"),
            ("1234", "****"),
            ("abc", "****"),
            ("a", "****"),
            ("", ""),
            ("   ", ""),
        ],
    )
    def test_mask_secret(self, secret: str, expected: str) -> None:
        assert mask_secret(secret) == expected

    def test_assign_effective_labels_custom_default_and_duplicates(self) -> None:
        keys = [
            APIKeyConfig(key_id="k1", group=SOURCE_TRAI_NGHIEM, key="key1", label=""),
            APIKeyConfig(key_id="k2", group=SOURCE_TRAI_NGHIEM, key="key2", label="Chính"),
            APIKeyConfig(key_id="k3", group=SOURCE_MODEL_HUB, key="key3", label="Chính"),
            APIKeyConfig(key_id="k4", group=SOURCE_MODEL_HUB, key="key4", label=""),
        ]
        labels = assign_effective_labels(keys)
        assert labels == {
            "k1": "Trải nghiệm #1",
            "k2": "Chính",
            "k3": "Chính (2)",
            "k4": "Model Hub #2",
        }

    def test_normalize_key_list_drops_empty_dedups_and_fills_defaults(self) -> None:
        raw = [
            {CONF_KEY_VALUE: "   "},
            {"label": "Thiếu key"},
            {CONF_KEY_VALUE: f"  {TRIAL_KEY_1}  "},
            {CONF_KEY_VALUE: TRIAL_KEY_1, CONF_KEY_LABEL: "Trùng"},
            {
                CONF_KEY_ID: "custom-id-2",
                CONF_KEY_VALUE: TRIAL_KEY_2,
                CONF_KEY_LABEL: "  Phụ  ",
                CONF_KEY_ENABLED: False,
            },
            {
                CONF_KEY_VALUE: TRIAL_KEY_3,
                CONF_KEY_ENABLED: "false",
            },
            "not-a-dict",
        ]
        normalized = normalize_key_list(raw, SOURCE_TRAI_NGHIEM)
        assert len(normalized) == 3

        assert normalized[0][CONF_KEY_VALUE] == TRIAL_KEY_1
        assert normalized[0][CONF_KEY_ID]
        assert normalized[0][CONF_KEY_LABEL] == ""
        assert normalized[0][CONF_KEY_ENABLED] is True

        assert normalized[1] == {
            CONF_KEY_ID: "custom-id-2",
            CONF_KEY_VALUE: TRIAL_KEY_2,
            CONF_KEY_LABEL: "Phụ",
            CONF_KEY_ENABLED: False,
        }

        assert normalized[2][CONF_KEY_VALUE] == TRIAL_KEY_3
        assert normalized[2][CONF_KEY_ENABLED] is False

        assert normalize_key_list("invalid", SOURCE_TRAI_NGHIEM) == []

    def test_get_effective_keys_and_mode_v2_data(self) -> None:
        entry = FakeConfigEntry(
            version=2,
            data={
                CONF_TRAI_NGHIEM_KEYS: [
                    {
                        CONF_KEY_ID: "t1",
                        CONF_KEY_VALUE: DISABLED_KEY,
                        CONF_KEY_LABEL: "Tắt",
                        CONF_KEY_ENABLED: False,
                    },
                    {
                        CONF_KEY_ID: "t2",
                        CONF_KEY_VALUE: TRIAL_KEY_1,
                        CONF_KEY_LABEL: "Bật",
                        CONF_KEY_ENABLED: True,
                    },
                ],
                CONF_MODEL_HUB_KEYS: [
                    {
                        CONF_KEY_ID: "m1",
                        CONF_KEY_VALUE: MH_KEY_1,
                        CONF_KEY_LABEL: "MH 1",
                        CONF_KEY_ENABLED: True,
                    }
                ],
            },
            options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC},
        )
        trial_keys, mh_keys, mode = get_effective_keys_and_mode(entry)
        assert [k.key for k in trial_keys] == [DISABLED_KEY, TRIAL_KEY_1]
        assert [k.key for k in mh_keys] == [MH_KEY_1]
        assert mode == SOURCE_TRAI_NGHIEM_TRUOC

        # Backwards-compatible get_effective_config skips disabled keys
        assert get_effective_config(entry) == (
            TRIAL_KEY_1,
            MH_KEY_1,
            SOURCE_TRAI_NGHIEM_TRUOC,
        )

    def test_get_effective_keys_and_mode_ignores_disabled_keys_for_mode_normalization(
        self,
    ) -> None:
        entry = FakeConfigEntry(
            version=2,
            data={
                CONF_TRAI_NGHIEM_KEYS: [
                    {
                        CONF_KEY_VALUE: DISABLED_KEY,
                        CONF_KEY_ENABLED: False,
                    }
                ],
                CONF_MODEL_HUB_KEYS: [
                    {
                        CONF_KEY_VALUE: MH_KEY_1,
                        CONF_KEY_ENABLED: True,
                    }
                ],
            },
            options={CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM},
        )
        _, _, mode = get_effective_keys_and_mode(entry)
        assert mode == SOURCE_MODEL_HUB

    def test_get_effective_keys_and_mode_v1_fallback(self) -> None:
        entry = FakeConfigEntry(
            version=1,
            data={
                CONF_TOKEN: "old-token",
                CONF_MODEL_HUB_API_KEY: "old-mh",
            },
            options={
                CONF_TOKEN: VALID_TEST_TOKEN,
                CONF_SOURCE_MODE: SOURCE_TRAI_NGHIEM_TRUOC,
            },
        )
        trial_keys, mh_keys, mode = get_effective_keys_and_mode(entry)
        assert len(trial_keys) == 1
        assert trial_keys[0].key == VALID_TEST_TOKEN
        assert trial_keys[0].enabled is True
        assert len(mh_keys) == 1
        assert mh_keys[0].key == "old-mh"
        assert mode == SOURCE_TRAI_NGHIEM_TRUOC

    def test_get_all_entry_secrets_includes_enabled_and_disabled(self) -> None:
        entry = FakeConfigEntry(
            version=2,
            data={
                CONF_TRAI_NGHIEM_KEYS: [
                    {CONF_KEY_VALUE: TRIAL_KEY_1, CONF_KEY_ENABLED: True},
                    {CONF_KEY_VALUE: DISABLED_KEY, CONF_KEY_ENABLED: False},
                ],
                CONF_MODEL_HUB_KEYS: [
                    {CONF_KEY_VALUE: MH_KEY_1, CONF_KEY_ENABLED: False},
                    {CONF_KEY_VALUE: MH_KEY_2, CONF_KEY_ENABLED: True},
                ],
            },
        )
        secrets = get_all_entry_secrets(entry)
        assert set(secrets) == {TRIAL_KEY_1, DISABLED_KEY, MH_KEY_1, MH_KEY_2}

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


class TestOCRReviewRegressions:
    """Regression tests for defects identified during OCR self-review."""

    def test_parse_retry_after_clamps_huge_values(self) -> None:
        from custom_components.viettel_ai.api import _parse_retry_after

        assert _parse_retry_after("999999999") == SOURCE_COOLDOWN_SECONDS
        assert _parse_retry_after("1e308") == SOURCE_COOLDOWN_SECONDS
        assert (
            _parse_retry_after("Fri, 31 Dec 9999 23:59:59 GMT")
            == SOURCE_COOLDOWN_SECONDS
        )
        assert _parse_retry_after("0") is None
        assert _parse_retry_after("-5") is None

    def test_build_classified_error_rate_limit_by_code_or_type(self) -> None:
        from custom_components.viettel_ai.api import _build_classified_error

        err_code = _build_classified_error(
            service_label="Model Hub TTS",
            http_status=400,
            code="rate_limit_exceeded",
            message="Slow down",
            secret="secret-xyz",
        )
        assert isinstance(err_code, ViettelAIQuotaError)
        assert err_code.is_rate_limit is True

        err_type = _build_classified_error(
            service_label="Model Hub TTS",
            http_status=400,
            code="too_fast",
            message="Slow down",
            error_type="rate_limit_error",
            secret="secret-xyz",
        )
        assert isinstance(err_type, ViettelAIQuotaError)
        assert err_type.is_rate_limit is True

    async def test_router_sanitizes_secret_pasted_into_key_label_and_clamps_retry_after(
        self,
    ) -> None:
        class _FailRateLimit:
            async def tts(self, text: str, opts: TTSOptions) -> bytes:
                raise ViettelAIQuotaError(
                    "Rate limited",
                    http_status=429,
                    retry_after=float("inf"),
                    is_rate_limit=True,
                )

            async def stt(self, wav: bytes, filename: str = "audio.wav") -> str:
                raise NotImplementedError

            async def validate(self) -> None:
                return None

        class _OkSource:
            async def tts(self, text: str, opts: TTSOptions) -> bytes:
                return b"ok"

            async def stt(self, wav: bytes, filename: str = "audio.wav") -> str:
                return "ok"

            async def validate(self) -> None:
                return None

        clock = _FakeClock()
        secret = "SUPER_SECRET_PASTED_IN_LABEL"
        router = SourceRouter(
            mode=SOURCE_TRAI_NGHIEM,
            trai_nghiem_sources=[
                KeyedSource(
                    key_id="k1",
                    group=SOURCE_TRAI_NGHIEM,
                    label=f"acc {secret}",
                    source=_FailRateLimit(),  # type: ignore[arg-type]
                ),
                KeyedSource(
                    key_id="k2",
                    group=SOURCE_TRAI_NGHIEM,
                    label="acc 2",
                    source=_OkSource(),  # type: ignore[arg-type]
                ),
            ],
            clock=clock,
            secrets=(secret,),
        )

        audio = await router.tts("xin chào", TTSOptions())
        assert audio == b"ok"
        assert router.last_key_label(OP_TTS) == "acc 2"
        assert secret not in repr(router.resting_key_labels(OP_TTS))
        assert secret not in repr(router.last_errors_by_label(OP_TTS))
        # Inf retry_after falls back to rate_limit cooldown (60s), not frozen forever
        clock.advance(60.0)
        assert router.is_key_in_cooldown("k1", OP_TTS) is False

    def test_normalize_key_list_resolves_id_collision(self) -> None:
        from custom_components.viettel_ai.providers import (
            compute_key_id,
            normalize_key_list,
        )

        colliding_id = compute_key_id(SOURCE_TRAI_NGHIEM, "key-b")
        items = normalize_key_list(
            [
                {"id": colliding_id, "key": "key-a", "label": "A", "enabled": True},
                {"key": "key-b", "label": "B", "enabled": True},
            ],
            SOURCE_TRAI_NGHIEM,
        )
        assert len(items) == 2
        assert items[0]["id"] != items[1]["id"]

