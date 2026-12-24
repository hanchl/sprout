#!/usr/bin/env python3
"""Offline TTS batch dubbing & millisecond Viseme alignment pipeline for Sprout.

Generates zero-GCP-cost MP3 audio clips for Units 1-3 using Microsoft `edge-tts`
(default voice: `en-US-AnaNeural`) with `boundary="WordBoundary"`, aligns each
clip to canonical curriculum Visemes, and writes `assets/audio/manifest.json`.

Usage (from repo root or backend/):
    cd backend && uv run python ../scripts/generate_lesson_audio.py
    cd backend && uv run python ../scripts/generate_lesson_audio.py --force
    cd backend && uv run python ../scripts/generate_lesson_audio.py --voice en-US-AnaNeural --engine edge
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CURRICULUM_DIR = REPO_ROOT / "curriculum"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "assets" / "audio"
DEFAULT_VOICE = "en-US-AnaNeural"
MANIFEST_SCHEMA_VERSION = "1.0.0"

# Normal, slow phonics, sentence, and dialogue prompt speech rates for 6yo learners.
RATE_WORD_NORMAL = "-12%"
RATE_WORD_SLOW = "-35%"
RATE_SENTENCE = "-15%"
RATE_DIALOGUE = "-15%"

# MPEG-1/2 Layer III bitrate & sample-rate tables for pure-Python MP3 duration calculation.
_MPEG1_L3_BITRATES = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
_MPEG2_L3_BITRATES = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0]
_SAMPLE_RATES: dict[int, list[int]] = {
    3: [44100, 48000, 32000, 0],  # MPEG 1
    2: [22050, 24000, 16000, 0],  # MPEG 2
    0: [11025, 12000, 8000, 0],   # MPEG 2.5
}


@dataclass(frozen=True)
class WordBoundary:
    text: str
    start_ms: int
    duration_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "start_ms": self.start_ms,
            "duration_ms": self.duration_ms,
        }


@dataclass(frozen=True)
class SynthesisResult:
    audio_bytes: bytes
    word_boundaries: list[WordBoundary]


@dataclass(frozen=True)
class AudioTrackSpec:
    audio_id: str
    kind: str  # word_normal | word_slow | word_sentence | dialogue_prompt
    unit_id: str
    text: str
    rate: str
    relative_path: str
    focus_viseme_id: str
    word_id: str | None = None
    word: str | None = None
    turn_index: int | None = None
    hint_viseme_sequence: tuple[str, ...] = ()


class TTSSynthesizer(Protocol):
    engine_name: str

    async def synthesize(self, text: str, voice: str, rate: str) -> SynthesisResult:
        ...


class EdgeTTSSynthesizer:
    """Free Microsoft Edge Neural TTS synthesizer with real WordBoundary timestamps."""

    engine_name = "edge"

    def __init__(self, max_retries: int = 3) -> None:
        self.max_retries = max_retries

    async def synthesize(self, text: str, voice: str, rate: str) -> SynthesisResult:
        import edge_tts

        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                communicate = edge_tts.Communicate(
                    text,
                    voice=voice,
                    rate=rate,
                    boundary="WordBoundary",
                )
                audio_chunks: list[bytes] = []
                boundaries: list[WordBoundary] = []
                async for chunk in communicate.stream():
                    chunk_type = chunk.get("type")
                    if chunk_type == "audio":
                        data = chunk.get("data")
                        if isinstance(data, (bytes, bytearray)):
                            audio_chunks.append(bytes(data))
                    elif chunk_type == "WordBoundary":
                        # Microsoft Edge TTS reports offset and duration in 100-nanosecond ticks.
                        offset_ms = max(0, int(round(int(chunk.get("offset", 0)) / 10_000)))
                        duration_ms = max(40, int(round(int(chunk.get("duration", 0)) / 10_000)))
                        word_text = str(chunk.get("text", "")).strip()
                        if word_text:
                            boundaries.append(
                                WordBoundary(
                                    text=word_text,
                                    start_ms=offset_ms,
                                    duration_ms=duration_ms,
                                )
                            )
                audio_data = b"".join(audio_chunks)
                if not audio_data:
                    raise RuntimeError(f"edge-tts returned empty audio for: {text!r}")
                return SynthesisResult(audio_bytes=audio_data, word_boundaries=boundaries)
            except Exception as exc:  # pragma: no cover - network retry path
                last_exc = exc
                if attempt < self.max_retries:
                    await asyncio.sleep(0.8 * attempt)
        raise RuntimeError(f"edge-tts failed after {self.max_retries} attempts for {text!r}: {last_exc}")


class KokoroLocalSynthesizer:
    """Extension hook for fully local offline Kokoro-82M neural TTS synthesis.

    Install `kokoro` + `soundfile` + an MP3 encoder (or wire a local kokoro runner)
    and implement `synthesize()` to generate offline audio with zero internet access.
    """

    engine_name = "kokoro"

    async def synthesize(self, text: str, voice: str, rate: str) -> SynthesisResult:
        raise NotImplementedError(
            "Kokoro local TTS engine hook is reserved for future fully-offline synthesis. "
            "Use `--engine edge` (default, 0 GCP cost via Microsoft edge-tts) for now, "
            "or install `kokoro` and wire `KokoroLocalSynthesizer.synthesize()`."
        )


def build_synthesizer(engine: str) -> TTSSynthesizer:
    normalized = engine.strip().lower()
    if normalized == "edge":
        return EdgeTTSSynthesizer()
    if normalized == "kokoro":
        return KokoroLocalSynthesizer()
    raise ValueError(f"Unsupported TTS engine: {engine!r}. Choose 'edge' or 'kokoro'.")


def compute_mp3_duration_ms(mp3_bytes: bytes) -> int:
    """Computes approximate MP3 duration in milliseconds by scanning MPEG frame headers."""
    idx = 0
    total_len = len(mp3_bytes)

    # Skip optional ID3v2 header
    if total_len >= 10 and mp3_bytes[:3] == b"ID3":
        size = (
            ((mp3_bytes[6] & 0x7F) << 21)
            | ((mp3_bytes[7] & 0x7F) << 14)
            | ((mp3_bytes[8] & 0x7F) << 7)
            | (mp3_bytes[9] & 0x7F)
        )
        idx = 10 + size

    total_seconds = 0.0
    while idx + 4 <= total_len:
        b0 = mp3_bytes[idx]
        b1 = mp3_bytes[idx + 1]
        if b0 != 0xFF or (b1 & 0xE0) != 0xE0:
            idx += 1
            continue

        version_bits = (b1 >> 3) & 0x03
        layer_bits = (b1 >> 1) & 0x03
        b2 = mp3_bytes[idx + 2]
        bitrate_idx = (b2 >> 4) & 0x0F
        sample_rate_idx = (b2 >> 2) & 0x03
        padding = (b2 >> 1) & 0x01

        if version_bits == 1 or layer_bits != 1 or bitrate_idx in (0, 15) or sample_rate_idx == 3:
            idx += 1
            continue

        sample_rate = _SAMPLE_RATES.get(version_bits, [0, 0, 0, 0])[sample_rate_idx]
        if sample_rate <= 0:
            idx += 1
            continue

        if version_bits == 3:
            bitrate_kbps = _MPEG1_L3_BITRATES[bitrate_idx]
            samples_per_frame = 1152
            frame_len = int((144_000 * bitrate_kbps) // sample_rate) + padding
        else:
            bitrate_kbps = _MPEG2_L3_BITRATES[bitrate_idx]
            samples_per_frame = 576
            frame_len = int((72_000 * bitrate_kbps) // sample_rate) + padding

        if frame_len <= 4:
            idx += 1
            continue

        total_seconds += samples_per_frame / sample_rate
        idx += frame_len

    return int(round(total_seconds * 1000))


def word_to_viseme_sequence(
    raw_word: str,
    word_viseme_lookup: dict[str, list[str]],
    valid_visemes: set[str],
    default_viseme: str,
    max_visemes: int = 3,
) -> list[str]:
    """Maps an English word token into 1..max_visemes canonical curriculum Viseme IDs."""
    token = re.sub(r"[^a-zA-Z]", "", raw_word).lower()
    if not token:
        return [default_viseme]

    if token in word_viseme_lookup:
        seq = [v for v in word_viseme_lookup[token] if v in valid_visemes]
        if seq:
            return seq[:max_visemes]
    if token.endswith("s") and token[:-1] in word_viseme_lookup:
        seq = [v for v in word_viseme_lookup[token[:-1]] if v in valid_visemes]
        if seq:
            return seq[:max_visemes]

    # Common short high-frequency words for crisp mouth shapes in sentences & dialogues.
    common_map: dict[str, list[str]] = {
        "you": ["OO_ROUND_LIPS"],
        "to": ["OO_ROUND_LIPS"],
        "too": ["OO_ROUND_LIPS"],
        "do": ["OO_ROUND_LIPS"],
        "who": ["OO_ROUND_LIPS"],
        "blue": ["M_B_P_CLOSED", "L_TIP_UP", "OO_ROUND_LIPS"],
        "zoo": ["S_Z_TEETH", "OO_ROUND_LIPS"],
        "the": ["TH_TONGUE", "AE_BIG_OPEN"],
        "this": ["TH_TONGUE", "EE_WIDE_SMILE", "S_Z_TEETH"],
        "there": ["TH_TONGUE", "R_CURL"],
        "thank": ["TH_TONGUE", "AE_BIG_OPEN"],
        "i": ["AE_BIG_OPEN", "EE_WIDE_SMILE"],
        "am": ["AE_BIG_OPEN", "M_B_P_CLOSED"],
        "my": ["M_B_P_CLOSED", "AE_BIG_OPEN"],
        "me": ["M_B_P_CLOSED", "EE_WIDE_SMILE"],
        "we": ["OO_ROUND_LIPS", "EE_WIDE_SMILE"],
        "see": ["S_Z_TEETH", "EE_WIDE_SMILE"],
        "please": ["M_B_P_CLOSED", "L_TIP_UP", "EE_WIDE_SMILE"],
        "sweet": ["S_Z_TEETH", "EE_WIDE_SMILE"],
        "friend": ["F_V_BITE", "R_CURL"],
        "fruit": ["F_V_BITE", "R_CURL", "OO_ROUND_LIPS"],
        "shop": ["SH_CH_FUNNEL", "AE_BIG_OPEN", "M_B_P_CLOSED"],
        "shh": ["SH_CH_FUNNEL"],
        "white": ["OO_ROUND_LIPS", "AE_BIG_OPEN"],
        "swim": ["S_Z_TEETH", "EE_WIDE_SMILE", "M_B_P_CLOSED"],
        "little": ["L_TIP_UP", "EE_WIDE_SMILE", "L_TIP_UP"],
        "like": ["L_TIP_UP", "AE_BIG_OPEN"],
        "look": ["L_TIP_UP", "OO_ROUND_LIPS"],
        "red": ["R_CURL", "AE_BIG_OPEN"],
        "roar": ["R_CURL", "OO_ROUND_LIPS", "R_CURL"],
        "pink": ["M_B_P_CLOSED", "EE_WIDE_SMILE"],
        "purple": ["M_B_P_CLOSED", "R_CURL", "L_TIP_UP"],
        "yellow": ["EE_WIDE_SMILE", "L_TIP_UP", "OO_ROUND_LIPS"],
        "soft": ["S_Z_TEETH", "AE_BIG_OPEN", "F_V_BITE"],
        "fluffy": ["F_V_BITE", "L_TIP_UP", "EE_WIDE_SMILE"],
        "smile": ["S_Z_TEETH", "M_B_P_CLOSED", "L_TIP_UP"],
        "star": ["S_Z_TEETH", "AE_BIG_OPEN", "R_CURL"],
        "wave": ["OO_ROUND_LIPS", "EE_WIDE_SMILE", "F_V_BITE"],
        "round": ["R_CURL", "OO_ROUND_LIPS"],
        "lips": ["L_TIP_UP", "EE_WIDE_SMILE", "M_B_P_CLOSED"],
        "hop": ["AE_BIG_OPEN", "M_B_P_CLOSED"],
        "big": ["M_B_P_CLOSED", "EE_WIDE_SMILE"],
        "say": ["S_Z_TEETH", "EE_WIDE_SMILE"],
        "says": ["S_Z_TEETH", "AE_BIG_OPEN", "S_Z_TEETH"],
        "for": ["F_V_BITE", "R_CURL"],
        "fast": ["F_V_BITE", "AE_BIG_OPEN", "S_Z_TEETH"],
        "funny": ["F_V_BITE", "AE_BIG_OPEN", "EE_WIDE_SMILE"],
        "loves": ["L_TIP_UP", "AE_BIG_OPEN", "F_V_BITE"],
        "yummy": ["EE_WIDE_SMILE", "M_B_P_CLOSED", "EE_WIDE_SMILE"],
        "magic": ["M_B_P_CLOSED", "AE_BIG_OPEN", "SH_CH_FUNNEL"],
        "welcome": ["OO_ROUND_LIPS", "L_TIP_UP", "M_B_P_CLOSED"],
        "sprout": ["S_Z_TEETH", "M_B_P_CLOSED", "R_CURL"],
    }
    if token in common_map:
        return [v for v in common_map[token] if v in valid_visemes][:max_visemes]

    # Grapheme-to-Viseme scan (digraphs before single letters).
    extracted: list[str] = []
    i = 0
    while i < len(token):
        pair = token[i : i + 2]
        matched: str | None = None
        step = 1
        if pair == "th":
            matched, step = "TH_TONGUE", 2
        elif pair in ("sh", "ch"):
            matched, step = "SH_CH_FUNNEL", 2
        elif pair in ("ee", "ea", "ie", "ey"):
            matched, step = "EE_WIDE_SMILE", 2
        elif pair in ("oo", "ui", "ou", "ew", "ue"):
            matched, step = "OO_ROUND_LIPS", 2
        elif pair in ("ph",):
            matched, step = "F_V_BITE", 2
        else:
            ch = token[i]
            if ch in ("f", "v"):
                matched = "F_V_BITE"
            elif ch == "j":
                matched = "SH_CH_FUNNEL"
            elif ch == "r":
                matched = "R_CURL"
            elif ch == "l":
                matched = "L_TIP_UP"
            elif ch in ("m", "b", "p"):
                matched = "M_B_P_CLOSED"
            elif ch in ("s", "z"):
                matched = "S_Z_TEETH"
            elif ch in ("w", "u"):
                matched = "OO_ROUND_LIPS"
            elif ch in ("a", "o"):
                matched = "AE_BIG_OPEN"
            elif ch in ("e", "i", "y"):
                matched = "EE_WIDE_SMILE"

        if matched and matched in valid_visemes and (not extracted or extracted[-1] != matched):
            extracted.append(matched)
        i += step

    if not extracted:
        return [default_viseme]

    if len(extracted) <= max_visemes:
        return extracted

    # Keep first, middle, and last distinct landmarks so word onset & coda stay crisp.
    return [extracted[0], extracted[len(extracted) // 2], extracted[-1]]


def align_viseme_timeline(
    text: str,
    word_boundaries: list[WordBoundary],
    focus_viseme_id: str,
    word_viseme_lookup: dict[str, list[str]],
    valid_visemes: set[str],
    hint_viseme_sequence: tuple[str, ...] = (),
    is_single_word: bool = False,
    audio_duration_ms: int = 0,
) -> list[dict[str, Any]]:
    """Generates a monotonic, millisecond-aligned viseme timeline from real WordBoundary events."""
    cues: list[dict[str, Any]] = []
    valid_hints = [v for v in hint_viseme_sequence if v in valid_visemes]

    # Fallback synthetic boundaries if an engine ever omits WordBoundary chunks.
    effective_boundaries = list(word_boundaries)
    if not effective_boundaries:
        words = [w for w in re.sub(r"[^a-zA-Z\s']", " ", text).split() if w]
        if not words:
            words = [text.strip() or "hello"]
        total_ms = max(audio_duration_ms, len(words) * 260)
        slot_ms = max(120, total_ms // len(words))
        effective_boundaries = [
            WordBoundary(text=w, start_ms=idx * slot_ms, duration_ms=max(80, slot_ms - 20))
            for idx, w in enumerate(words)
        ]

    cursor_floor = 0
    for idx, wb in enumerate(effective_boundaries):
        if is_single_word and idx == 0 and valid_hints:
            visemes = list(valid_hints)
        else:
            max_v = 3 if wb.duration_ms >= 240 else (2 if wb.duration_ms >= 140 else 1)
            visemes = word_to_viseme_sequence(
                wb.text,
                word_viseme_lookup=word_viseme_lookup,
                valid_visemes=valid_visemes,
                default_viseme=focus_viseme_id,
                max_visemes=max_v,
            )

        word_start = max(cursor_floor, wb.start_ms)
        word_dur = max(60, wb.duration_ms)
        seg_count = max(1, len(visemes))
        base_seg = max(30, word_dur // seg_count)

        seg_cursor = word_start
        for v_idx, viseme_id in enumerate(visemes):
            if v_idx == seg_count - 1:
                seg_dur = max(30, (word_start + word_dur) - seg_cursor)
            else:
                seg_dur = base_seg
            cues.append(
                {
                    "start_ms": int(seg_cursor),
                    "duration_ms": int(seg_dur),
                    "viseme_id": viseme_id,
                    "intensity": 1.0 if viseme_id == focus_viseme_id else 0.85,
                }
            )
            seg_cursor += seg_dur

        cursor_floor = seg_cursor

    if not cues:
        cues.append(
            {
                "start_ms": 0,
                "duration_ms": max(240, audio_duration_ms or 400),
                "viseme_id": focus_viseme_id,
                "intensity": 1.0,
            }
        )

    return cues


def build_track_specs(units_data: dict[str, Any]) -> list[AudioTrackSpec]:
    """Enumerates all Unit 1-3 normal words, slow words, sentences, and dialogue prompts."""
    tracks: list[AudioTrackSpec] = []
    for unit in units_data.get("units", []):
        unit_id = str(unit["unit_id"])

        for word in unit.get("words", []):
            word_id = str(word["word_id"])
            word_text = str(word["word"])
            primary_viseme = str(word["primary_viseme_id"])
            viseme_seq = tuple(str(v) for v in word.get("viseme_sequence", [primary_viseme]))

            tracks.append(
                AudioTrackSpec(
                    audio_id=f"word:{word_id}:normal",
                    kind="word_normal",
                    unit_id=unit_id,
                    word_id=word_id,
                    word=word_text,
                    text=word_text,
                    rate=RATE_WORD_NORMAL,
                    relative_path=f"words/{word_id}_normal.mp3",
                    focus_viseme_id=primary_viseme,
                    hint_viseme_sequence=viseme_seq,
                )
            )
            tracks.append(
                AudioTrackSpec(
                    audio_id=f"word:{word_id}:slow",
                    kind="word_slow",
                    unit_id=unit_id,
                    word_id=word_id,
                    word=word_text,
                    text=word_text,
                    rate=RATE_WORD_SLOW,
                    relative_path=f"words/{word_id}_slow.mp3",
                    focus_viseme_id=primary_viseme,
                    hint_viseme_sequence=viseme_seq,
                )
            )
            tracks.append(
                AudioTrackSpec(
                    audio_id=f"sentence:{word_id}",
                    kind="word_sentence",
                    unit_id=unit_id,
                    word_id=word_id,
                    word=word_text,
                    text=str(word["example_sentence"]),
                    rate=RATE_SENTENCE,
                    relative_path=f"sentences/{word_id}_sentence.mp3",
                    focus_viseme_id=primary_viseme,
                    hint_viseme_sequence=viseme_seq,
                )
            )

        for turn in unit.get("dialogue_turns", []):
            turn_index = int(turn["turn_index"])
            tracks.append(
                AudioTrackSpec(
                    audio_id=f"dialogue:{unit_id}:turn_{turn_index}",
                    kind="dialogue_prompt",
                    unit_id=unit_id,
                    turn_index=turn_index,
                    text=str(turn["teacher_prompt_en"]),
                    rate=RATE_DIALOGUE,
                    relative_path=f"dialogues/{unit_id}_turn_{turn_index}_prompt.mp3",
                    focus_viseme_id=str(turn["target_viseme_id"]),
                )
            )

    return tracks


def compute_track_hash(engine: str, voice: str, rate: str, text: str) -> str:
    payload = f"{engine}|{voice}|{rate}|{text}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def can_skip_existing_track(
    spec: AudioTrackSpec,
    existing_item: dict[str, Any] | None,
    output_dir: Path,
    engine: str,
    voice: str,
) -> bool:
    if not existing_item:
        return False
    expected_hash = compute_track_hash(engine, voice, spec.rate, spec.text)
    if existing_item.get("sha256_text") != expected_hash:
        return False
    if existing_item.get("relative_path") != spec.relative_path:
        return False
    if not existing_item.get("viseme_timeline"):
        return False
    mp3_path = output_dir / spec.relative_path
    return mp3_path.is_file() and mp3_path.stat().st_size > 0


async def generate_all_audio(
    curriculum_dir: Path = DEFAULT_CURRICULUM_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    engine: str = "edge",
    voice: str = DEFAULT_VOICE,
    force: bool = False,
    concurrency: int = 4,
    synthesizer: TTSSynthesizer | None = None,
) -> dict[str, Any]:
    units_data = json.loads((curriculum_dir / "units.json").read_text(encoding="utf-8"))
    visemes_data = json.loads((curriculum_dir / "phoneme_visemes.json").read_text(encoding="utf-8"))

    valid_visemes = {str(v["viseme_id"]) for v in visemes_data["visemes"]}
    word_viseme_lookup: dict[str, list[str]] = {}
    for unit in units_data.get("units", []):
        for word in unit.get("words", []):
            key = str(word["word"]).strip().lower()
            word_viseme_lookup[key] = [str(v) for v in word.get("viseme_sequence", [])]

    tracks = build_track_specs(units_data)
    manifest_path = output_dir / "manifest.json"
    existing_items: dict[str, dict[str, Any]] = {}
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded.get("items"), dict):
                existing_items = loaded["items"]
        except Exception:
            existing_items = {}

    tts = synthesizer or build_synthesizer(engine)
    semaphore = asyncio.Semaphore(max(1, concurrency))
    generated_count = 0
    skipped_count = 0
    results: dict[str, dict[str, Any]] = {}

    async def process_track(spec: AudioTrackSpec) -> tuple[str, dict[str, Any], bool]:
        if not force and can_skip_existing_track(
            spec,
            existing_items.get(spec.audio_id),
            output_dir=output_dir,
            engine=engine,
            voice=voice,
        ):
            return spec.audio_id, existing_items[spec.audio_id], True

        async with semaphore:
            synth = await tts.synthesize(spec.text, voice=voice, rate=spec.rate)

        mp3_path = output_dir / spec.relative_path
        mp3_path.parent.mkdir(parents=True, exist_ok=True)
        mp3_path.write_bytes(synth.audio_bytes)

        mp3_ms = compute_mp3_duration_ms(synth.audio_bytes)
        boundary_end_ms = (
            max((wb.start_ms + wb.duration_ms for wb in synth.word_boundaries), default=0) + 120
        )
        duration_ms = max(mp3_ms, boundary_end_ms, 240)

        is_single_word = spec.kind in ("word_normal", "word_slow")
        timeline = align_viseme_timeline(
            text=spec.text,
            word_boundaries=synth.word_boundaries,
            focus_viseme_id=spec.focus_viseme_id,
            word_viseme_lookup=word_viseme_lookup,
            valid_visemes=valid_visemes,
            hint_viseme_sequence=spec.hint_viseme_sequence,
            is_single_word=is_single_word,
            audio_duration_ms=duration_ms,
        )

        entry: dict[str, Any] = {
            "audio_id": spec.audio_id,
            "kind": spec.kind,
            "unit_id": spec.unit_id,
            "text": spec.text,
            "rate": spec.rate,
            "voice": voice,
            "engine": engine,
            "sha256_text": compute_track_hash(engine, voice, spec.rate, spec.text),
            "relative_path": spec.relative_path,
            "url": f"/assets/audio/{spec.relative_path}",
            "file_size_bytes": len(synth.audio_bytes),
            "duration_ms": duration_ms,
            "focus_viseme_id": spec.focus_viseme_id,
            "word_boundaries": [wb.to_dict() for wb in synth.word_boundaries],
            "viseme_timeline": timeline,
        }
        if spec.word_id is not None:
            entry["word_id"] = spec.word_id
        if spec.word is not None:
            entry["word"] = spec.word
        if spec.turn_index is not None:
            entry["turn_index"] = spec.turn_index

        return spec.audio_id, entry, False

    processed = await asyncio.gather(*(process_track(spec) for spec in tracks))
    for audio_id, entry, was_skipped in processed:
        results[audio_id] = entry
        if was_skipped:
            skipped_count += 1
        else:
            generated_count += 1

    # Preserve deterministic manifest key ordering matching curriculum order
    ordered_items = {spec.audio_id: results[spec.audio_id] for spec in tracks}
    total_bytes = sum(int(item["file_size_bytes"]) for item in ordered_items.values())

    manifest: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "engine": engine,
        "voice": voice,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "track_count": len(ordered_items),
        "total_size_bytes": total_bytes,
        "items": ordered_items,
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = manifest_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp_path.replace(manifest_path)

    print(
        f"[sprout-tts] Done! engine={engine} voice={voice} "
        f"generated={generated_count} skipped={skipped_count} "
        f"total_tracks={len(ordered_items)} total_size={total_bytes / 1024:.1f} KB "
        f"manifest={manifest_path}"
    )
    return manifest


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate free offline MP3 audio & millisecond Viseme manifest for Sprout Units 1-3."
    )
    parser.add_argument(
        "--engine",
        choices=("edge", "kokoro"),
        default="edge",
        help="TTS backend engine (default: edge via Microsoft edge-tts; kokoro hook reserved).",
    )
    parser.add_argument(
        "--voice",
        default=DEFAULT_VOICE,
        help=f"Neural voice name (default: {DEFAULT_VOICE}).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Regenerate all tracks even if existing MP3 files match the current text & voice.",
    )
    parser.add_argument(
        "--curriculum-dir",
        type=Path,
        default=DEFAULT_CURRICULUM_DIR,
        help="Directory containing units.json and phoneme_visemes.json.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Destination directory for generated MP3 files and manifest.json.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=4,
        help="Maximum concurrent TTS requests (default: 4).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    asyncio.run(
        generate_all_audio(
            curriculum_dir=args.curriculum_dir,
            output_dir=args.output_dir,
            engine=args.engine,
            voice=args.voice,
            force=args.force,
            concurrency=args.concurrency,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
