"""Tests for the Viettel AI Text-to-Speech entity."""
from __future__ import annotations

import io
import logging
import wave

from aiohttp import web
from homeassistant.components.tts import Voice
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.viettel_ai import ViettelAIRuntimeData
from custom_components.viettel_ai.api import ViettelAIClient
from custom_components.viettel_ai.const import (
    CONF_FORMAT,
    CONF_SPEED,
    CONF_TOKEN,
    CONF_VOICE,
    CONF_WITHOUT_FILTER,
    DEFAULT_FORMAT,
    DEFAULT_SPEED,
    DEFAULT_VOICE,
    DEFAULT_WITHOUT_FILTER,
    FORMAT_MP3,
    FORMAT_WAV,
    SOURCE_TRAI_NGHIEM,
    TTS_MAX_CHARS,
)
from custom_components.viettel_ai.providers import SourceRouter, TraiNghiemSource
from custom_components.viettel_ai.tts import ViettelAITTSEntity

from .conftest import FakeConfigEntry, VALID_TEST_TOKEN, make_mp3_frame


def _make_tts_entity(
    client_session,
    base_url: str,
    *,
    options: dict | None = None,
    voices: list[tuple[str, str]] | None = None,
) -> ViettelAITTSEntity:
    entry = FakeConfigEntry(
        data={CONF_TOKEN: VALID_TEST_TOKEN},
        options=options
        or {
            CONF_VOICE: DEFAULT_VOICE,
            CONF_SPEED: DEFAULT_SPEED,
            CONF_FORMAT: DEFAULT_FORMAT,
            CONF_WITHOUT_FILTER: DEFAULT_WITHOUT_FILTER,
        },
    )
    client = ViettelAIClient(client_session, VALID_TEST_TOKEN, base_url=base_url)
    runtime = ViettelAIRuntimeData(
        router=SourceRouter(
            mode=SOURCE_TRAI_NGHIEM,
            trai_nghiem=TraiNghiemSource(client),
            secrets=(VALID_TEST_TOKEN,),
        ),
        voices=voices
        if voices is not None
        else [
            ("hn-quynhanh", "Quỳnh Anh — Nữ miền Bắc"),
            ("hcm-diemmy", "Diễm My — Nữ miền Nam"),
        ],
        trai_nghiem_client=client,
    )
    return ViettelAITTSEntity(entry, runtime)


def test_tts_properties_and_supported_voices(client_session):
    entity = _make_tts_entity(client_session, "http://127.0.0.1:9999")

    assert entity.supported_languages == ["vi"]
    assert entity.default_language == "vi"
    assert entity.supported_options == [
        CONF_VOICE,
        CONF_SPEED,
        CONF_FORMAT,
        CONF_WITHOUT_FILTER,
    ]

    vi_voices = entity.async_get_supported_voices("vi")
    vi_vn_voices = entity.async_get_supported_voices("vi-VN")
    assert vi_voices == [
        Voice(voice_id="hn-quynhanh", name="Quỳnh Anh — Nữ miền Bắc"),
        Voice(voice_id="hcm-diemmy", name="Diễm My — Nữ miền Nam"),
    ]
    assert vi_vn_voices == vi_voices
    assert entity.async_get_supported_voices("en") is None


@pytest.mark.asyncio
async def test_tts_get_audio_mp3_and_wav_with_overrides(
    fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)

    ext_mp3, data_mp3 = await entity.async_get_tts_audio("Xin chào", "vi", {})
    assert ext_mp3 == FORMAT_MP3
    assert data_mp3 == make_mp3_frame("Xin chào".encode("utf-8")[:16])

    req_mp3 = fake_viettel_server.requests[-1]
    assert req_mp3["json"] == {
        "text": "Xin chào",
        "voice": DEFAULT_VOICE,
        "speed": DEFAULT_SPEED,
        "tts_return_option": 3,
        "token": VALID_TEST_TOKEN,
        "without_filter": DEFAULT_WITHOUT_FILTER,
    }

    ext_wav, data_wav = await entity.async_get_tts_audio(
        "Chào buổi sáng",
        "vi",
        {
            CONF_VOICE: "hcm-diemmy",
            CONF_SPEED: 1.1,
            CONF_FORMAT: FORMAT_WAV,
            CONF_WITHOUT_FILTER: True,
        },
    )
    assert ext_wav == FORMAT_WAV
    assert data_wav[:4] == b"RIFF"
    assert data_wav[8:12] == b"WAVE"

    req_wav = fake_viettel_server.requests[-1]
    assert req_wav["json"] == {
        "text": "Chào buổi sáng",
        "voice": "hcm-diemmy",
        "speed": 1.1,
        "tts_return_option": 2,
        "token": VALID_TEST_TOKEN,
        "without_filter": True,
    }
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_tts_long_text_splits_and_concatenates_mp3(
    fake_viettel_server, client_session
):
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)
    long_text = " ".join(
        [f"Câu thứ {i} dùng để kiểm thử tách văn bản dài." for i in range(1, 30)]
    )
    assert len(long_text) > TTS_MAX_CHARS

    ext, audio = await entity.async_get_tts_audio(
        long_text, "vi", {CONF_FORMAT: FORMAT_MP3}
    )

    assert ext == FORMAT_MP3
    assert len(fake_viettel_server.requests) >= 2
    expected = b"".join(
        make_mp3_frame(req["json"]["text"].encode("utf-8")[:16])
        for req in fake_viettel_server.requests
    )
    assert audio == expected


@pytest.mark.asyncio
async def test_tts_long_text_splits_and_concatenates_wav(
    fake_viettel_server, client_session
):
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)
    long_text = " ".join(
        [f"Đoạn số {i} để kiểm tra nối tệp WAV chính xác." for i in range(1, 30)]
    )
    assert len(long_text) > TTS_MAX_CHARS

    ext, audio = await entity.async_get_tts_audio(
        long_text, "vi", {CONF_FORMAT: FORMAT_WAV}
    )

    assert ext == FORMAT_WAV
    num_chunks = len(fake_viettel_server.requests)
    assert num_chunks >= 2

    # Fake server emits 32 bytes (16 frames at 16-bit mono) per chunk
    expected_frames = num_chunks * 16
    with wave.open(io.BytesIO(audio), "rb") as wav_file:
        assert wav_file.getnchannels() == 1
        assert wav_file.getsampwidth() == 2
        assert wav_file.getframerate() == 16000
        assert wav_file.getnframes() == expected_frames


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 500])
async def test_tts_server_error_raises_ha_error_without_token_leak(
    fake_viettel_server, client_session, caplog, status
):
    caplog.set_level(logging.DEBUG)

    async def _error_handler(request, body):
        return web.json_response(
            {
                "code": status,
                "vi_message": f"Lỗi máy chủ {status} cho {body.get('token')}",
            },
            status=status,
        )

    fake_viettel_server.tts_handler = _error_handler
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)

    with pytest.raises(HomeAssistantError) as exc_info:
        await entity.async_get_tts_audio("Xin chào", "vi", {})

    assert VALID_TEST_TOKEN not in str(exc_info.value)
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "options"),
    [
        ("", {}),
        ("   ", {}),
        ("Xin chào", {CONF_SPEED: True}),
        ("Xin chào", {CONF_SPEED: 0.5}),
        ("Xin chào", {CONF_SPEED: 1.5}),
        ("Xin chào", {CONF_SPEED: float("nan")}),
        ("Xin chào", {CONF_FORMAT: "ogg"}),
        ("Xin chào", {CONF_WITHOUT_FILTER: "abc"}),
    ],
)
async def test_tts_invalid_inputs_raise_ha_error(
    fake_viettel_server, client_session, message, options
):
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)

    with pytest.raises(HomeAssistantError):
        await entity.async_get_tts_audio(message, "vi", options)

    assert fake_viettel_server.requests == []
