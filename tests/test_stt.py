"""Tests for the Viettel AI Speech-to-Text entity."""
from __future__ import annotations

import io
import logging
import wave

from aiohttp import web
from homeassistant.components.stt import (
    AudioBitRates,
    AudioChannels,
    AudioCodecs,
    AudioFormats,
    AudioSampleRates,
    SpeechMetadata,
    SpeechResultState,
)
from homeassistant.helpers.device_registry import DeviceEntryType
import pytest

from custom_components.viettel_ai import ViettelAIRuntimeData
from custom_components.viettel_ai.api import (
    ViettelAIClient,
    ViettelAIConnectionError,
)
from custom_components.viettel_ai.const import CONF_TOKEN, DOMAIN, SOURCE_TRAI_NGHIEM
from custom_components.viettel_ai.providers import SourceRouter, TraiNghiemSource
import custom_components.viettel_ai.stt as stt_module
from custom_components.viettel_ai.stt import (
    ViettelAISTTEntity,
    async_setup_entry as async_setup_stt_entry,
)

from .conftest import FakeConfigEntry, FakeHass, VALID_TEST_TOKEN, make_wav_bytes


def _default_metadata(language: str = "vi") -> SpeechMetadata:
    return SpeechMetadata(
        language=language,
        format=AudioFormats.WAV,
        codec=AudioCodecs.PCM,
        bit_rate=AudioBitRates.BITRATE_16,
        sample_rate=AudioSampleRates.SAMPLERATE_16000,
        channel=AudioChannels.CHANNEL_MONO,
    )


async def _chunk_stream(chunks: list[bytes]):
    for chunk in chunks:
        yield chunk


def _make_stt_entity(client_session, base_url: str) -> ViettelAISTTEntity:
    entry = FakeConfigEntry(data={CONF_TOKEN: VALID_TEST_TOKEN})
    client = ViettelAIClient(client_session, VALID_TEST_TOKEN, base_url=base_url)
    runtime = ViettelAIRuntimeData(
        router=SourceRouter(
            mode=SOURCE_TRAI_NGHIEM,
            trai_nghiem=TraiNghiemSource(client),
            secrets=(VALID_TEST_TOKEN,),
        ),
        voices=[],
        trai_nghiem_client=client,
    )
    return ViettelAISTTEntity(entry, runtime)


def test_stt_supported_properties(client_session):
    entity = _make_stt_entity(client_session, "http://127.0.0.1:9999")

    assert entity.has_entity_name is True
    assert entity.translation_key == "stt"
    assert entity.unique_id == "entry-viettel-001_stt"
    assert entity.device_info["identifiers"] == {(DOMAIN, "entry-viettel-001")}
    assert entity.device_info["name"] == "Viettel AI"
    assert entity.device_info["manufacturer"] == "Viettel"
    assert entity.device_info["entry_type"] == DeviceEntryType.SERVICE
    assert entity.supported_languages == ["vi", "vi-VN"]
    assert entity.supported_formats == [AudioFormats.WAV]
    assert entity.supported_codecs == [AudioCodecs.PCM]
    assert entity.supported_bit_rates == [AudioBitRates.BITRATE_16]
    assert entity.supported_sample_rates == [AudioSampleRates.SAMPLERATE_16000]
    assert entity.supported_channels == [AudioChannels.CHANNEL_MONO]


@pytest.mark.asyncio
async def test_stt_async_setup_entry_uses_runtime_data(client_session):
    entry = FakeConfigEntry(
        entry_id="entry-stt-runtime",
        data={CONF_TOKEN: VALID_TEST_TOKEN},
    )
    hass = FakeHass([entry])
    client = ViettelAIClient(client_session, VALID_TEST_TOKEN, base_url="http://127.0.0.1:9999")
    runtime = ViettelAIRuntimeData(
        router=SourceRouter(
            mode=SOURCE_TRAI_NGHIEM,
            trai_nghiem=TraiNghiemSource(client),
            secrets=(VALID_TEST_TOKEN,),
        ),
        voices=[],
        trai_nghiem_client=client,
    )
    entry.runtime_data = runtime

    added: list[ViettelAISTTEntity] = []
    await async_setup_stt_entry(hass, entry, added.extend)

    assert DOMAIN not in hass.data
    assert len(added) == 1
    assert isinstance(added[0], ViettelAISTTEntity)
    assert added[0]._runtime is runtime
    assert added[0].unique_id == "entry-stt-runtime_stt"


@pytest.mark.asyncio
async def test_stt_accepts_vi_vn_language(fake_viettel_server, client_session):
    entity = _make_stt_entity(client_session, fake_viettel_server.base_url)
    raw_wav = make_wav_bytes(pcm_data=b"\x04\x00" * 64)

    result = await entity.async_process_audio_stream(
        _default_metadata(language="vi-VN"),
        _chunk_stream([raw_wav]),
    )

    assert result.result == SpeechResultState.SUCCESS
    assert result.text == "xin chào việt nam"
    assert len(fake_viettel_server.requests) == 1


@pytest.mark.asyncio
async def test_stt_wraps_chunked_pcm_to_wav_and_sends_multipart(
    fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    entity = _make_stt_entity(client_session, fake_viettel_server.base_url)

    chunk1 = b"\x01\x00" * 80
    chunk2 = b"\x02\x00" * 80
    expected_pcm = chunk1 + chunk2

    result = await entity.async_process_audio_stream(
        _default_metadata(),
        _chunk_stream([chunk1, chunk2]),
    )

    assert result.result == SpeechResultState.SUCCESS
    assert result.text == "xin chào việt nam"

    assert len(fake_viettel_server.requests) == 1
    parts = fake_viettel_server.requests[0]["multipart"]
    assert parts["token"]["data"].decode("utf-8") == VALID_TEST_TOKEN

    sent_wav = parts["file"]["data"]
    with wave.open(io.BytesIO(sent_wav), "rb") as wav_file:
        assert wav_file.getframerate() == 16000
        assert wav_file.getnchannels() == 1
        assert wav_file.getsampwidth() == 2
        assert wav_file.readframes(wav_file.getnframes()) == expected_pcm
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_stt_preserves_existing_wav_header(
    fake_viettel_server, client_session
):
    entity = _make_stt_entity(client_session, fake_viettel_server.base_url)
    raw_wav = make_wav_bytes(pcm_data=b"\x03\x00" * 100)

    result = await entity.async_process_audio_stream(
        _default_metadata(),
        _chunk_stream([raw_wav[:40], raw_wav[40:]]),
    )

    assert result.result == SpeechResultState.SUCCESS
    assert result.text == "xin chào việt nam"
    sent_wav = fake_viettel_server.requests[0]["multipart"]["file"]["data"]
    assert sent_wav == raw_wav


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "expected_text"),
    [
        ({"code": 200, "response": {"result": "tôi muốn bật đèn"}}, "tôi muốn bật đèn"),
        ({"code": 200, "text": "thời tiết hôm nay"}, "thời tiết hôm nay"),
        (
            {
                "code": 200,
                "response": {
                    "segments": [
                        {"text": "xin chào"},
                        {"text": "home assistant"},
                    ]
                },
            },
            "xin chào home assistant",
        ),
    ],
)
async def test_stt_parses_multiple_response_shapes(
    fake_viettel_server, client_session, payload, expected_text
):
    fake_viettel_server.stt_response_payload = payload
    entity = _make_stt_entity(client_session, fake_viettel_server.base_url)

    result = await entity.async_process_audio_stream(
        _default_metadata(),
        _chunk_stream([b"\x00\x01" * 32]),
    )

    assert result.result == SpeechResultState.SUCCESS
    assert result.text == expected_text


@pytest.mark.asyncio
async def test_stt_unknown_response_shape_logs_keys_without_token(
    fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.WARNING)
    fake_viettel_server.stt_response_payload = {
        "code": 200,
        "unexpected_field": {"nested_num": 123},
        "token": VALID_TEST_TOKEN,
    }
    entity = _make_stt_entity(client_session, fake_viettel_server.base_url)

    result = await entity.async_process_audio_stream(
        _default_metadata(),
        _chunk_stream([b"\x00\x01" * 32]),
    )

    assert result.result == SpeechResultState.ERROR
    assert result.text is None
    assert "unexpected_field" in caplog.text
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_stt_empty_stream_returns_error(fake_viettel_server, client_session):
    entity = _make_stt_entity(client_session, fake_viettel_server.base_url)

    result = await entity.async_process_audio_stream(
        _default_metadata(),
        _chunk_stream([b"", b""]),
    )

    assert result.result == SpeechResultState.ERROR
    assert result.text is None
    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
async def test_stt_exceeding_max_audio_bytes_returns_error(
    monkeypatch, fake_viettel_server, client_session
):
    monkeypatch.setattr(stt_module, "STT_MAX_AUDIO_BYTES", 64)
    entity = _make_stt_entity(client_session, fake_viettel_server.base_url)

    result = await entity.async_process_audio_stream(
        _default_metadata(),
        _chunk_stream([b"\x00" * 40, b"\x00" * 40]),
    )

    assert result.result == SpeechResultState.ERROR
    assert result.text is None
    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 500])
async def test_stt_server_error_returns_error_without_token_leak(
    fake_viettel_server, client_session, caplog, status
):
    caplog.set_level(logging.DEBUG)

    async def _error_handler(request, parts):
        return web.json_response(
            {
                "code": status,
                "message": f"Failure {status} with {VALID_TEST_TOKEN}",
            },
            status=status,
        )

    fake_viettel_server.stt_handler = _error_handler
    entity = _make_stt_entity(client_session, fake_viettel_server.base_url)

    result = await entity.async_process_audio_stream(
        _default_metadata(),
        _chunk_stream([b"\x00\x01" * 32]),
    )

    assert result.result == SpeechResultState.ERROR
    assert result.text is None
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_stt_connection_error_returns_error_without_token_leak(
    client_session, caplog
):
    caplog.set_level(logging.DEBUG)

    class _FailingClient:
        async def async_recognize(self, wav_bytes: bytes, filename: str = "audio.wav") -> str:
            raise ViettelAIConnectionError("connection reset")

    entry = FakeConfigEntry(data={CONF_TOKEN: VALID_TEST_TOKEN})
    failing_client = _FailingClient()
    runtime = ViettelAIRuntimeData(
        router=SourceRouter(
            mode=SOURCE_TRAI_NGHIEM,
            trai_nghiem=TraiNghiemSource(failing_client),  # type: ignore[arg-type]
            secrets=(VALID_TEST_TOKEN,),
        ),
        voices=[],
        trai_nghiem_client=failing_client,  # type: ignore[arg-type]
    )
    entity = ViettelAISTTEntity(entry, runtime)

    result = await entity.async_process_audio_stream(
        _default_metadata(),
        _chunk_stream([b"\x00\x01" * 32]),
    )

    assert result.result == SpeechResultState.ERROR
    assert result.text is None
    assert VALID_TEST_TOKEN not in caplog.text
