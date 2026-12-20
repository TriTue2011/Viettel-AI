"""Audio, text-splitting, and STT payload helpers for Viettel AI."""
from __future__ import annotations

import io
import re
from typing import Any
import wave

from .const import TTS_MAX_CHARS

_PARAGRAPH_SPLIT_RE = re.compile(r"\n+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+")
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[;:,])\s+")
_WHITESPACE_SPLIT_RE = re.compile(r"\s+")

_DIRECT_TEXT_KEYS: tuple[str, ...] = (
    "text",
    "transcript",
    "utterance",
    "sentence",
    "transcription",
    "content",
)
_CONTAINER_KEYS: tuple[str, ...] = (
    "response",
    "result",
    "results",
    "data",
    "segments",
    "alternatives",
    "hypotheses",
    "utterances",
    "sentences",
    "items",
)
_BEST_ONLY_KEYS: frozenset[str] = frozenset({"alternatives", "hypotheses"})
_MAX_EXTRACT_DEPTH = 6


def _hard_split(token: str, max_chars: int) -> list[str]:
    """Split a single token longer than max_chars into fixed-size slices."""
    return [token[i : i + max_chars] for i in range(0, len(token), max_chars)]


def _split_by_words(text: str, max_chars: int) -> list[str]:
    """Split text along whitespace boundaries, hard-splitting oversized tokens."""
    pieces: list[str] = []
    for word in _WHITESPACE_SPLIT_RE.split(text.strip()):
        if not word:
            continue
        if len(word) <= max_chars:
            pieces.append(word)
        else:
            pieces.extend(_hard_split(word, max_chars))
    return pieces


def _split_oversized_segment(segment: str, max_chars: int) -> list[str]:
    """Break a sentence longer than max_chars by clause, word, then hard cut."""
    pieces: list[str] = []
    for clause in _CLAUSE_SPLIT_RE.split(segment):
        cleaned = clause.strip()
        if not cleaned:
            continue
        if len(cleaned) <= max_chars:
            pieces.append(cleaned)
        else:
            pieces.extend(_split_by_words(cleaned, max_chars))
    return pieces


def split_text_for_tts(text: str, max_chars: int = TTS_MAX_CHARS) -> list[str]:
    """Split text into natural chunks no longer than max_chars."""
    if max_chars <= 0:
        raise ValueError("max_chars must be a positive integer")

    stripped = text.strip()
    if not stripped:
        return []
    if len(stripped) <= max_chars:
        return [stripped]

    segments: list[str] = []
    for paragraph in _PARAGRAPH_SPLIT_RE.split(stripped):
        cleaned_paragraph = paragraph.strip()
        if not cleaned_paragraph:
            continue
        for sentence in _SENTENCE_SPLIT_RE.split(cleaned_paragraph):
            cleaned_sentence = sentence.strip()
            if not cleaned_sentence:
                continue
            if len(cleaned_sentence) <= max_chars:
                segments.append(cleaned_sentence)
            else:
                segments.extend(_split_oversized_segment(cleaned_sentence, max_chars))

    chunks: list[str] = []
    current = ""
    for segment in segments:
        if not current:
            current = segment
        elif len(current) + 1 + len(segment) <= max_chars:
            current = f"{current} {segment}"
        else:
            chunks.append(current)
            current = segment
    if current:
        chunks.append(current)

    return chunks


def _strip_id3v2(data: bytes) -> bytes:
    """Remove a leading ID3v2 tag if a complete header and tag body are present."""
    if len(data) < 10 or data[:3] != b"ID3":
        return data

    b0, b1, b2, b3 = data[6], data[7], data[8], data[9]
    if (b0 | b1 | b2 | b3) & 0x80:
        return data
    tag_size = (
        ((b0 & 0x7F) << 21)
        | ((b1 & 0x7F) << 14)
        | ((b2 & 0x7F) << 7)
        | (b3 & 0x7F)
    )
    total_size = 10 + tag_size
    if data[5] & 0x10:
        total_size += 10

    if total_size > len(data):
        return data
    return data[total_size:]


def _strip_id3v1(data: bytes) -> bytes:
    """Remove a trailing 128-byte ID3v1 tag if present."""
    if len(data) >= 128 and data[-128:-125] == b"TAG":
        return data[:-128]
    return data


def strip_mp3_tags_for_stream(chunk: bytes, *, is_first: bool) -> bytes:
    """Strip ID3v1 on every chunk and ID3v2 on subsequent streamed MP3 chunks."""
    if not chunk:
        return chunk
    processed = chunk if is_first else _strip_id3v2(chunk)
    return _strip_id3v1(processed)


def concat_mp3(chunks: list[bytes]) -> bytes:
    """Concatenate MP3 chunks while stripping duplicate ID3 tags between chunks."""
    non_empty = [chunk for chunk in chunks if chunk]
    if not non_empty:
        return b""
    if len(non_empty) == 1:
        return non_empty[0]

    last_index = len(non_empty) - 1
    parts: list[bytes] = []
    for idx, chunk in enumerate(non_empty):
        processed = chunk
        if idx > 0:
            processed = _strip_id3v2(processed)
        if idx < last_index:
            processed = _strip_id3v1(processed)
        parts.append(processed)

    return b"".join(parts)


def concat_wav(chunks: list[bytes]) -> bytes:
    """Concatenate WAV chunks with matching audio parameters into one RIFF/WAVE."""
    non_empty = [chunk for chunk in chunks if chunk]
    if not non_empty:
        return b""
    if len(non_empty) == 1:
        return non_empty[0]

    expected_params: tuple[int, int, int, str] | None = None
    compname = "not compressed"
    frames: list[bytes] = []

    for idx, chunk in enumerate(non_empty):
        try:
            with wave.open(io.BytesIO(chunk), "rb") as reader:
                params = (
                    reader.getnchannels(),
                    reader.getsampwidth(),
                    reader.getframerate(),
                    reader.getcomptype(),
                )
                if expected_params is None:
                    expected_params = params
                    compname = reader.getcompname()
                elif params != expected_params:
                    raise ValueError(
                        f"WAV chunk {idx} parameters {params} do not match "
                        f"expected {expected_params}"
                    )
                frames.append(reader.readframes(reader.getnframes()))
        except (wave.Error, EOFError) as err:
            raise ValueError(f"Invalid WAV data in chunk {idx}: {err}") from err

    assert expected_params is not None
    nchannels, sampwidth, framerate, comptype = expected_params
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setnchannels(nchannels)
        writer.setsampwidth(sampwidth)
        writer.setframerate(framerate)
        writer.setcomptype(comptype, compname)
        for frame in frames:
            writer.writeframesraw(frame)
    return output.getvalue()


def pcm_to_wav(
    pcm_bytes: bytes,
    sample_rate: int = 16000,
    channels: int = 1,
    sample_width: int = 2,
) -> bytes:
    """Wrap raw PCM bytes in a standard RIFF/WAVE header."""
    if sample_rate <= 0:
        raise ValueError("sample_rate must be a positive integer")
    if channels <= 0:
        raise ValueError("channels must be a positive integer")
    if sample_width <= 0:
        raise ValueError("sample_width must be a positive integer")

    output = io.BytesIO()
    try:
        with wave.open(output, "wb") as writer:
            writer.setnchannels(channels)
            writer.setsampwidth(sample_width)
            writer.setframerate(sample_rate)
            writer.writeframes(pcm_bytes)
    except wave.Error as err:
        raise ValueError(f"Invalid WAV parameters: {err}") from err
    return output.getvalue()


def _extract_list(
    items: list[Any],
    depth: int,
    best_only: bool,
) -> tuple[bool, str]:
    """Extract transcript text from a list node."""
    if depth > _MAX_EXTRACT_DEPTH or not items:
        return (False, "")

    if best_only:
        for item in items:
            if isinstance(item, str):
                return (True, item.strip())
            if isinstance(item, dict):
                found, text = _extract_node(item, depth + 1)
                if found:
                    return (True, text)
        return (False, "")

    any_found = False
    parts: list[str] = []
    for item in items:
        if isinstance(item, str):
            any_found = True
            cleaned = item.strip()
            if cleaned:
                parts.append(cleaned)
        elif isinstance(item, dict):
            found, text = _extract_node(item, depth + 1)
            if found:
                any_found = True
                if text:
                    parts.append(text)

    if any_found:
        return (True, " ".join(parts))
    return (False, "")


def _extract_node(node: Any, depth: int = 0) -> tuple[bool, str]:
    """Recursively search a decoded STT JSON payload for recognized text."""
    if depth > _MAX_EXTRACT_DEPTH:
        return (False, "")

    if isinstance(node, dict):
        for key in _DIRECT_TEXT_KEYS:
            if key in node and isinstance(node[key], str):
                return (True, node[key].strip())

        for key in _CONTAINER_KEYS:
            if key not in node:
                continue
            value = node[key]
            if isinstance(value, str):
                return (True, value.strip())
            if isinstance(value, dict):
                found, text = _extract_node(value, depth + 1)
                if found:
                    return (True, text)
            elif isinstance(value, list) and value:
                found, text = _extract_list(
                    value,
                    depth + 1,
                    best_only=(key in _BEST_ONLY_KEYS),
                )
                if found:
                    return (True, text)

        return (False, "")

    if isinstance(node, list):
        return _extract_list(node, depth, best_only=False)

    return (False, "")


def extract_stt_text(payload: Any) -> str | None:
    """Extract recognized text from a Viettel AI STT JSON payload."""
    found, text = _extract_node(payload, depth=0)
    return text if found else None


def _describe_node(node: Any, depth: int, max_depth: int) -> str:
    """Format the structure (keys and types only) of a JSON-like value."""
    if isinstance(node, dict):
        if depth >= max_depth:
            return "dict"
        entries: list[str] = []
        for key, value in node.items():
            key_str = str(key)
            if "token" in key_str.lower():
                entries.append(f"{key_str}:<redacted>")
            else:
                entries.append(
                    f"{key_str}:{_describe_node(value, depth + 1, max_depth)}"
                )
        return f"dict({', '.join(entries)})"

    if isinstance(node, list):
        if depth >= max_depth or not node:
            return f"list(len={len(node)})"
        return (
            f"list(len={len(node)}, "
            f"item={_describe_node(node[0], depth + 1, max_depth)})"
        )

    return type(node).__name__


def describe_payload_structure(payload: Any, max_depth: int = 4) -> str:
    """Describe keys and Python types of a payload without exposing values."""
    return _describe_node(payload, depth=0, max_depth=max_depth)
