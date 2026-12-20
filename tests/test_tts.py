"""Tests for the Viettel AI Text-to-Speech entity."""
from __future__ import annotations

import io
import logging
import wave

from aiohttp import web
from homeassistant.components.tts import Voice
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceEntryType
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
    DOMAIN,
    FORMAT_MP3,
    FORMAT_WAV,
    SOURCE_TRAI_NGHIEM,
    TTS_MAX_CHARS,
)
from custom_components.viettel_ai.providers import SourceRouter, TraiNghiemSource
from custom_components.viettel_ai.tts import (
    TTSAudioRequest,
    ViettelAITTSEntity,
    async_setup_entry as async_setup_tts_entry,
)

from .conftest import (
    FakeConfigEntry,
    FakeHass,
    VALID_TEST_TOKEN,
    make_id3v1_tag,
    make_id3v2_tag,
    make_mp3_frame,
)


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

    assert entity.has_entity_name is True
    assert entity.translation_key == "tts"
    assert entity.unique_id == "entry-viettel-001_tts"
    assert entity.device_info["identifiers"] == {(DOMAIN, "entry-viettel-001")}
    assert entity.device_info["name"] == "Viettel AI"
    assert entity.device_info["manufacturer"] == "Viettel"
    assert entity.device_info["entry_type"] == DeviceEntryType.SERVICE
    assert entity.supported_languages == ["vi", "vi-VN"]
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
async def test_tts_async_setup_entry_uses_runtime_data(client_session):
    entry = FakeConfigEntry(
        entry_id="entry-tts-runtime",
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
        voices=[("hn-quynhanh", "Quỳnh Anh — Nữ miền Bắc")],
        trai_nghiem_client=client,
    )
    entry.runtime_data = runtime

    added: list[ViettelAITTSEntity] = []
    await async_setup_tts_entry(hass, entry, added.extend)

    assert DOMAIN not in hass.data
    assert len(added) == 1
    assert isinstance(added[0], ViettelAITTSEntity)
    assert added[0]._runtime is runtime
    assert added[0].unique_id == "entry-tts-runtime_tts"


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


@pytest.mark.asyncio
async def test_stream_tts_mp3_yields_first_sentence_early(
    fake_viettel_server, client_session
):
    import asyncio

    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)
    release_second = asyncio.Event()
    second_sent = False

    async def _message_gen():
        nonlocal second_sent
        yield "Câu thứ nhất. "
        await release_second.wait()
        second_sent = True
        yield "Câu thứ hai."

    response = await entity.async_stream_tts_audio(
        TTSAudioRequest(
            language="vi",
            options={CONF_FORMAT: FORMAT_MP3},
            message_gen=_message_gen(),
        )
    )
    assert response.extension == FORMAT_MP3

    agen = response.data_gen.__aiter__()
    first_chunk = await agen.__anext__()
    assert first_chunk == make_mp3_frame("Câu thứ nhất.".encode("utf-8")[:16])
    assert second_sent is False
    assert len(fake_viettel_server.requests) == 1

    release_second.set()
    remaining = [chunk async for chunk in agen]
    assert remaining == [make_mp3_frame("Câu thứ hai.".encode("utf-8")[:16])]
    assert second_sent is True
    assert len(fake_viettel_server.requests) == 2


@pytest.mark.asyncio
async def test_stream_tts_mp3_strips_id3_tags_appropriately(
    fake_viettel_server, client_session
):
    id3v2 = make_id3v2_tag(b"TIT2\x00\x00\x00\x05\x00\x00\x00hello")
    id3v1 = make_id3v1_tag(b"Title")

    async def _tagged_tts(_request, body):
        frame = make_mp3_frame(body["text"].encode("utf-8")[:16])
        return web.Response(
            body=id3v2 + frame + id3v1,
            status=200,
            headers={"Content-Type": "audio/mpeg"},
        )

    fake_viettel_server.tts_handler = _tagged_tts
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)

    async def _message_gen():
        yield "Câu một. "
        yield "Câu hai."

    response = await entity.async_stream_tts_audio(
        TTSAudioRequest(
            language="vi",
            options={CONF_FORMAT: FORMAT_MP3},
            message_gen=_message_gen(),
        )
    )
    chunks = [chunk async for chunk in response.data_gen]

    assert len(chunks) == 2
    assert chunks[0] == id3v2 + make_mp3_frame("Câu một.".encode("utf-8")[:16])
    assert chunks[1] == make_mp3_frame("Câu hai.".encode("utf-8")[:16])


@pytest.mark.asyncio
async def test_stream_tts_mp3_does_not_split_on_decimal_point(
    fake_viettel_server, client_session
):
    import asyncio

    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)
    first_read = asyncio.Event()
    proceed = asyncio.Event()

    async def _message_gen():
        yield "Giá là 3.5"
        first_read.set()
        await proceed.wait()
        yield " triệu đồng."

    response = await entity.async_stream_tts_audio(
        TTSAudioRequest(
            language="vi",
            options={CONF_FORMAT: FORMAT_MP3},
            message_gen=_message_gen(),
        )
    )

    async def _collect():
        return [chunk async for chunk in response.data_gen]

    task = asyncio.create_task(_collect())
    await first_read.wait()
    await asyncio.sleep(0)
    assert fake_viettel_server.requests == []

    proceed.set()
    chunks = await task
    assert len(fake_viettel_server.requests) == 1
    assert fake_viettel_server.requests[0]["json"]["text"] == "Giá là 3.5 triệu đồng."
    assert len(chunks) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options",
    [
        {CONF_VOICE: "   "},
        {CONF_SPEED: True},
        {CONF_SPEED: 0.5},
        {CONF_FORMAT: "ogg"},
        {CONF_WITHOUT_FILTER: "invalid"},
    ],
)
async def test_stream_tts_validates_options_eagerly(
    fake_viettel_server, client_session, options
):
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)
    gen_consumed = False

    async def _message_gen():
        nonlocal gen_consumed
        gen_consumed = True
        yield "Xin chào."

    with pytest.raises(HomeAssistantError):
        await entity.async_stream_tts_audio(
            TTSAudioRequest(
                language="vi",
                options=options,
                message_gen=_message_gen(),
            )
        )

    assert gen_consumed is False
    assert fake_viettel_server.requests == []


@pytest.mark.asyncio
async def test_stream_tts_mp3_empty_and_api_error_without_token_leak(
    fake_viettel_server, client_session, caplog
):
    caplog.set_level(logging.DEBUG)
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)

    async def _empty_gen():
        yield ""
        yield "   "

    empty_resp = await entity.async_stream_tts_audio(
        TTSAudioRequest(
            language="vi",
            options={CONF_FORMAT: FORMAT_MP3},
            message_gen=_empty_gen(),
        )
    )
    with pytest.raises(HomeAssistantError):
        _ = [chunk async for chunk in empty_resp.data_gen]
    assert fake_viettel_server.requests == []

    async def _error_handler(_request, body):
        return web.json_response(
            {
                "code": 401,
                "vi_message": f"Lỗi token {body.get('token')}",
            },
            status=401,
        )

    fake_viettel_server.tts_handler = _error_handler

    async def _msg_gen():
        yield "Xin chào."

    err_resp = await entity.async_stream_tts_audio(
        TTSAudioRequest(
            language="vi",
            options={CONF_FORMAT: FORMAT_MP3},
            message_gen=_msg_gen(),
        )
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        _ = [chunk async for chunk in err_resp.data_gen]

    assert VALID_TEST_TOKEN not in str(exc_info.value)
    assert VALID_TEST_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_stream_tts_wav_concatenates_valid_riff_wave(
    fake_viettel_server, client_session
):
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)
    long_sentences = [
        f"Đoạn số {i} để kiểm tra stream WAV nối chuẩn xác." for i in range(1, 25)
    ]

    async def _message_gen():
        for sentence in long_sentences:
            yield f"{sentence} "

    response = await entity.async_stream_tts_audio(
        TTSAudioRequest(
            language="vi",
            options={CONF_FORMAT: FORMAT_WAV},
            message_gen=_message_gen(),
        )
    )
    assert response.extension == FORMAT_WAV
    chunks = [chunk async for chunk in response.data_gen]
    assert len(chunks) == 1
    audio = chunks[0]
    assert audio[:4] == b"RIFF"
    assert audio[8:12] == b"WAVE"

    num_requests = len(fake_viettel_server.requests)
    assert num_requests >= 2
    with wave.open(io.BytesIO(audio), "rb") as wav_file:
        assert wav_file.getnchannels() == 1
        assert wav_file.getsampwidth() == 2
        assert wav_file.getframerate() == 16000
        assert wav_file.getnframes() == num_requests * 16


@pytest.mark.asyncio
async def test_stream_tts_does_not_split_decimal_at_fragment_boundary(
    fake_viettel_server, client_session
):
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)
    spoken_texts: list[str] = []
    orig_tts = entity._runtime.router.tts

    async def _record_tts(text, opts):
        spoken_texts.append(text)
        return await orig_tts(text, opts)

    entity._runtime.router.tts = _record_tts  # type: ignore[method-assign]

    async def _message_gen():
        for fragment in ("Nhiệt độ là 3", "6.", "5 độ C."):
            yield fragment

    response = await entity.async_stream_tts_audio(
        TTSAudioRequest(
            language="vi",
            options={CONF_FORMAT: FORMAT_MP3},
            message_gen=_message_gen(),
        )
    )
    chunks = [chunk async for chunk in response.data_gen]

    assert chunks
    assert any("36.5" in text for text in spoken_texts)
    assert not any(text.endswith("36.") for text in spoken_texts)
    assert not any(text.startswith("5 độ C.") for text in spoken_texts)


@pytest.mark.asyncio
async def test_stream_tts_does_not_split_semver_across_fragments(
    fake_viettel_server, client_session
):
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)
    spoken_texts: list[str] = []
    orig_tts = entity._runtime.router.tts

    async def _record_tts(text, opts):
        spoken_texts.append(text)
        return await orig_tts(text, opts)

    entity._runtime.router.tts = _record_tts  # type: ignore[method-assign]

    async def _message_gen():
        for fragment in ("Phiên bản 2", ".", "0", ".", "1 mới."):
            yield fragment

    response = await entity.async_stream_tts_audio(
        TTSAudioRequest(
            language="vi",
            options={CONF_FORMAT: FORMAT_MP3},
            message_gen=_message_gen(),
        )
    )
    chunks = [chunk async for chunk in response.data_gen]

    assert chunks
    assert any("2.0.1" in text for text in spoken_texts)


@pytest.mark.asyncio
async def test_stream_tts_emits_normal_sentence_immediately_and_flushes_trailing_number_dot(
    fake_viettel_server, client_session
):
    import asyncio

    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)
    spoken_texts: list[str] = []
    orig_tts = entity._runtime.router.tts

    async def _record_tts(text, opts):
        spoken_texts.append(text)
        return await orig_tts(text, opts)

    entity._runtime.router.tts = _record_tts  # type: ignore[method-assign]

    # 1. Normal sentence emits immediately before a gated second fragment is yielded
    release_second = asyncio.Event()
    second_sent = False

    async def _gated_gen():
        nonlocal second_sent
        yield "Xin chào."
        await release_second.wait()
        second_sent = True
        yield " Tạm biệt."

    response = await entity.async_stream_tts_audio(
        TTSAudioRequest(
            language="vi",
            options={CONF_FORMAT: FORMAT_MP3},
            message_gen=_gated_gen(),
        )
    )
    agen = response.data_gen.__aiter__()
    first_chunk = await agen.__anext__()
    assert first_chunk == make_mp3_frame("Xin chào.".encode("utf-8")[:16])
    assert second_sent is False
    assert spoken_texts == ["Xin chào."]

    release_second.set()
    remaining = [chunk async for chunk in agen]
    assert remaining == [make_mp3_frame("Tạm biệt.".encode("utf-8")[:16])]
    assert second_sent is True
    assert spoken_texts == ["Xin chào.", "Tạm biệt."]

    # 2. Trailing "<digits>." at end-of-stream is still flushed cleanly
    spoken_texts.clear()

    async def _trailing_gen():
        yield "Nhiệt độ là 36."

    trailing_resp = await entity.async_stream_tts_audio(
        TTSAudioRequest(
            language="vi",
            options={CONF_FORMAT: FORMAT_MP3},
            message_gen=_trailing_gen(),
        )
    )
    trailing_chunks = [chunk async for chunk in trailing_resp.data_gen]
    assert trailing_chunks == [make_mp3_frame("Nhiệt độ là 36.".encode("utf-8")[:16])]
    assert spoken_texts == ["Nhiệt độ là 36."]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fragments", "expected"),
    [
        (["Giá là .", "5 triệu."], ["Giá là .5 triệu."]),
        (["Nhiệt độ 36.", "5 độ."], ["Nhiệt độ 36.5 độ."]),
    ],
)
async def test_stream_tts_dot_at_fragment_edge_waits_for_next_char(
    fake_viettel_server, client_session, fragments, expected
):
    """Dấu chấm cuối fragment chưa phải ranh giới câu: «.» + «5» và «36.» + «5» vẫn là số."""
    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)

    async def _message_gen():
        for f in fragments:
            yield f

    response = await entity.async_stream_tts_audio(
        TTSAudioRequest(language="vi", options={CONF_FORMAT: FORMAT_MP3}, message_gen=_message_gen())
    )
    [chunk async for chunk in response.data_gen]
    assert [r["json"]["text"] for r in fake_viettel_server.requests] == expected


@pytest.mark.asyncio
async def test_stream_tts_long_buffer_keeps_word_spacing(fake_viettel_server, client_session):
    """Bộ đệm vượt TTS_MAX_CHARS không có dấu câu: không dính chữ giữa hai fragment («xin » + «chào»)."""
    from custom_components.viettel_ai.const import TTS_MAX_CHARS

    entity = _make_tts_entity(client_session, fake_viettel_server.base_url)
    dai = ("chữ " * (TTS_MAX_CHARS // 4 + 20))

    async def _message_gen():
        yield dai + "xin "
        yield "chào"

    response = await entity.async_stream_tts_audio(
        TTSAudioRequest(language="vi", options={CONF_FORMAT: FORMAT_MP3}, message_gen=_message_gen())
    )
    [chunk async for chunk in response.data_gen]
    texts = " ".join(r["json"]["text"] for r in fake_viettel_server.requests)
    assert "xinchào" not in texts
    assert "xin chào" in texts
