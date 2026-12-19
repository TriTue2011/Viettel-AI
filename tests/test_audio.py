"""Unit tests for custom_components.viettel_ai.audio."""
from __future__ import annotations

import io
import wave

import pytest

from custom_components.viettel_ai.audio import (
    concat_mp3,
    concat_wav,
    describe_payload_structure,
    extract_stt_text,
    pcm_to_wav,
    split_text_for_tts,
)
from tests.conftest import (
    make_id3v1_tag,
    make_id3v2_tag,
    make_mp3_frame,
    make_wav_bytes,
)


class TestSplitTextForTTS:
    """Tests for split_text_for_tts."""

    def test_short_text_returns_single_chunk(self) -> None:
        text = "Xin chào Việt Nam, hôm nay trời rất đẹp."
        assert split_text_for_tts(text, max_chars=100) == [text]

    def test_empty_and_whitespace_return_empty_list(self) -> None:
        assert split_text_for_tts("") == []
        assert split_text_for_tts("   \t\n  ") == []

    @pytest.mark.parametrize("bad_max", [0, -1, -500])
    def test_non_positive_max_chars_raises(self, bad_max: int) -> None:
        with pytest.raises(ValueError):
            split_text_for_tts("Xin chào", max_chars=bad_max)

    def test_vietnamese_sentences_split_on_boundaries(self) -> None:
        text = (
            "Hôm nay thời tiết Hà Nội rất dễ chịu. "
            "Nhiệt độ ngoài trời khoảng hai mươi lăm độ C! "
            "Buổi tối có thể có mưa rào nhẹ ở vài nơi? "
            "Hãy mang theo ô khi ra đường nhé."
        )
        max_chars = 65
        chunks = split_text_for_tts(text, max_chars=max_chars)

        assert len(chunks) >= 3
        assert all(len(chunk) <= max_chars for chunk in chunks)
        assert chunks[0].endswith(".")
        assert chunks[1].endswith("!")
        assert all(chunk.strip() == chunk for chunk in chunks)
        assert " ".join(chunks) == text

    def test_paragraph_breaks_split_text(self) -> None:
        text = "Đoạn thứ nhất khá ngắn.\n\nĐoạn thứ hai cũng khá ngắn.\nĐoạn ba."
        max_chars = 35
        chunks = split_text_for_tts(text, max_chars=max_chars)

        assert len(chunks) >= 2
        assert all(len(chunk) <= max_chars for chunk in chunks)
        for chunk in chunks:
            assert "\n" not in chunk
        assert "Đoạn thứ nhất khá ngắn." in chunks[0]
        assert any("Đoạn ba." in chunk for chunk in chunks)

    def test_long_sentence_splits_by_clause_punctuation_and_spaces(self) -> None:
        clause_text = (
            "Buổi sáng thức dậy sớm, tập thể dục ngoài công viên; "
            "ăn sáng với phở bò nóng: sau đó bắt đầu làm việc tập trung"
        )
        max_chars = 40
        chunks = split_text_for_tts(clause_text, max_chars=max_chars)

        assert len(chunks) >= 3
        assert all(len(chunk) <= max_chars for chunk in chunks)
        # Reconstructed words match original content
        assert " ".join(chunks) == clause_text

        space_only_sentence = " ".join(["tiếng"] * 20)
        word_chunks = split_text_for_tts(space_only_sentence, max_chars=25)
        assert len(word_chunks) > 1
        assert all(len(chunk) <= 25 for chunk in word_chunks)
        assert " ".join(word_chunks) == space_only_sentence

    def test_single_oversized_token_hard_split(self) -> None:
        token = "A" * 25
        chunks = split_text_for_tts(token, max_chars=10)
        assert chunks == ["A" * 10, "A" * 10, "A" * 5]
        assert all(len(chunk) <= 10 for chunk in chunks)
        assert "".join(chunks) == token


class TestConcatMp3:
    """Tests for concat_mp3."""

    def test_empty_and_single_chunk(self) -> None:
        assert concat_mp3([]) == b""
        assert concat_mp3([b"", b""]) == b""
        frame = make_mp3_frame(b"\x01\x02\x03\x04")
        assert concat_mp3([frame]) == frame
        assert concat_mp3([b"", frame, b""]) == frame

    def test_concat_raw_mp3_frames(self) -> None:
        f1 = make_mp3_frame(b"\x11" * 16)
        f2 = make_mp3_frame(b"\x22" * 16)
        f3 = make_mp3_frame(b"\x33" * 16)
        assert concat_mp3([f1, f2, f3]) == f1 + f2 + f3

    def test_strips_inner_id3v2_and_id3v1_tags(self) -> None:
        id3v2_first = make_id3v2_tag(b"TIT2\x00\x00\x00\x05first")
        id3v2_second = make_id3v2_tag(b"TIT2\x00\x00\x00\x06second")
        id3v2_third = make_id3v2_tag(b"TIT2\x00\x00\x00\x05third")

        id3v1_first = make_id3v1_tag(b"First")
        id3v1_second = make_id3v1_tag(b"Second")
        id3v1_third = make_id3v1_tag(b"Third")

        frame1 = make_mp3_frame(b"\xaa" * 20)
        frame2 = make_mp3_frame(b"\xbb" * 20)
        frame3 = make_mp3_frame(b"\xcc" * 20)

        chunk1 = id3v2_first + frame1 + id3v1_first
        chunk2 = id3v2_second + frame2 + id3v1_second
        chunk3 = id3v2_third + frame3 + id3v1_third

        merged = concat_mp3([chunk1, chunk2, chunk3])

        # First ID3v2 header and final ID3v1 trailer are preserved; inner tags stripped
        assert merged == id3v2_first + frame1 + frame2 + frame3 + id3v1_third
        assert merged.startswith(id3v2_first)
        assert merged.endswith(id3v1_third)
        assert merged.count(b"ID3") == 1
        assert id3v2_second not in merged
        assert id3v2_third not in merged
        assert id3v1_first not in merged
        assert id3v1_second not in merged

    def test_strips_id3v2_with_footer_flag(self) -> None:
        body = b"TPE1\x00\x00\x00\x04test"
        size = len(body)
        syncsafe = bytes(
            [
                (size >> 21) & 0x7F,
                (size >> 14) & 0x7F,
                (size >> 7) & 0x7F,
                size & 0x7F,
            ]
        )
        # ID3v2.4 with footer flag (0x10)
        header = b"ID3\x04\x00\x10" + syncsafe
        footer = b"3DI\x04\x00\x10" + syncsafe

        frame1 = make_mp3_frame(b"\x10" * 16)
        frame2 = make_mp3_frame(b"\x20" * 16)
        chunk2 = header + body + footer + frame2

        merged = concat_mp3([frame1, chunk2])
        assert merged == frame1 + frame2
        assert b"ID3" not in merged
        assert b"3DI" not in merged


class TestConcatWav:
    """Tests for concat_wav."""

    def test_empty_and_single_chunk(self) -> None:
        assert concat_wav([]) == b""
        assert concat_wav([b""]) == b""
        wav = make_wav_bytes(b"\x01\x02" * 50)
        assert concat_wav([wav]) == wav

    def test_concat_multiple_wav_chunks(self) -> None:
        pcm1 = b"\x01\x00" * 100
        pcm2 = b"\x02\x00" * 150
        pcm3 = b"\x03\x00" * 50
        w1 = make_wav_bytes(pcm1, sample_rate=16000, channels=1, sample_width=2)
        w2 = make_wav_bytes(pcm2, sample_rate=16000, channels=1, sample_width=2)
        w3 = make_wav_bytes(pcm3, sample_rate=16000, channels=1, sample_width=2)

        merged = concat_wav([w1, w2, w3])
        assert merged[:4] == b"RIFF"
        assert merged[8:12] == b"WAVE"

        with wave.open(io.BytesIO(merged), "rb") as reader:
            assert reader.getnchannels() == 1
            assert reader.getsampwidth() == 2
            assert reader.getframerate() == 16000
            assert reader.getnframes() == 300
            assert reader.readframes(reader.getnframes()) == pcm1 + pcm2 + pcm3

    def test_mismatched_sample_rate_raises(self) -> None:
        w1 = make_wav_bytes(b"\x00\x01" * 40, sample_rate=16000, channels=1)
        w2 = make_wav_bytes(b"\x00\x01" * 40, sample_rate=22050, channels=1)
        with pytest.raises(ValueError):
            concat_wav([w1, w2])

    def test_mismatched_channels_raises(self) -> None:
        w1 = make_wav_bytes(b"\x00\x01" * 40, sample_rate=16000, channels=1)
        w2 = make_wav_bytes(b"\x00\x01" * 40, sample_rate=16000, channels=2)
        with pytest.raises(ValueError):
            concat_wav([w1, w2])

    def test_corrupted_wav_raises(self) -> None:
        valid = make_wav_bytes(b"\x00\x01" * 20)
        with pytest.raises(ValueError):
            concat_wav([valid, b"not a valid wav file"])


class TestPcmToWav:
    """Tests for pcm_to_wav."""

    def test_wraps_pcm_with_valid_44_byte_wav_header(self) -> None:
        pcm = b"\x12\x34" * 80
        wav_bytes = pcm_to_wav(pcm)

        assert len(wav_bytes) == 44 + len(pcm)
        assert wav_bytes[:4] == b"RIFF"
        assert wav_bytes[8:12] == b"WAVE"

        with wave.open(io.BytesIO(wav_bytes), "rb") as reader:
            assert reader.getnchannels() == 1
            assert reader.getsampwidth() == 2
            assert reader.getframerate() == 16000
            assert reader.getnframes() == 80
            assert reader.readframes(reader.getnframes()) == pcm

    @pytest.mark.parametrize(
        ("sample_rate", "channels", "sample_width"),
        [
            (0, 1, 2),
            (-16000, 1, 2),
            (16000, 0, 2),
            (16000, -1, 2),
            (16000, 1, 0),
            (16000, 1, -2),
        ],
    )
    def test_non_positive_params_raise(
        self, sample_rate: int, channels: int, sample_width: int
    ) -> None:
        with pytest.raises(ValueError):
            pcm_to_wav(
                b"\x00\x00",
                sample_rate=sample_rate,
                channels=channels,
                sample_width=sample_width,
            )


class TestExtractSttText:
    """Tests for extract_stt_text."""

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ({"code": 200, "response": {"result": "xin chào"}}, "xin chào"),
            ({"response": {"text": "hôm nay trời đẹp"}}, "hôm nay trời đẹp"),
            ({"response": {"transcript": "tôi đang nghe"}}, "tôi đang nghe"),
            (
                {
                    "response": {
                        "result": [
                            {"transcript": "xin"},
                            {"transcript": "chào"},
                        ]
                    }
                },
                "xin chào",
            ),
            (
                {
                    "response": {
                        "segments": [
                            {"text": "một"},
                            {"text": "hai"},
                        ]
                    }
                },
                "một hai",
            ),
            (
                {
                    "response": {
                        "hypotheses": [
                            {"transcript": "tốt nhất"},
                            {"transcript": "phương án hai"},
                        ]
                    }
                },
                "tốt nhất",
            ),
            ({"response": "chuỗi trực tiếp"}, "chuỗi trực tiếp"),
            ({"response": {"foo": 123}}, None),
        ],
    )
    def test_supported_and_unknown_shapes(self, payload: object, expected: str | None) -> None:
        assert extract_stt_text(payload) == expected


class TestDescribePayloadStructure:
    """Tests for describe_payload_structure."""

    def test_shows_keys_and_types_without_values_and_redacts_tokens(self) -> None:
        payload = {
            "code": 200,
            "message": "secret-message-value",
            "token": "SUPER_SECRET_TOKEN_999",
            "nested": {
                "api_token": "ANOTHER_SECRET_888",
                "count": 42,
                "items": [{"label": "private-label", "ok": True}],
            },
        }
        desc = describe_payload_structure(payload)

        assert "dict(" in desc
        assert "code:int" in desc
        assert "message:str" in desc
        assert "token:<redacted>" in desc
        assert "api_token:<redacted>" in desc
        assert "count:int" in desc
        assert "items:list(len=1, item=dict(label:str, ok:bool))" in desc

        # Ensure actual values never leak
        assert "secret-message-value" not in desc
        assert "SUPER_SECRET_TOKEN_999" not in desc
        assert "ANOTHER_SECRET_888" not in desc
        assert "private-label" not in desc
        assert "200" not in desc
        assert "42" not in desc
