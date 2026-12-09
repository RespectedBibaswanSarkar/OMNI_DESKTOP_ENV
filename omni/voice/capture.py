from __future__ import annotations

import math
import struct
import tempfile
import wave
from pathlib import Path
from typing import Callable, Iterable

from omni.voice.service import VoiceUnavailable

SAMPLE_RATE = 16000
CHANNELS = 1
CHUNK_MS = 100
SILENCE_STOP_S = 0.8
MAX_DURATION_S = 12.0
DEFAULT_ENERGY_THRESHOLD = 450.0


def rms_int16(frame_bytes: bytes) -> float:
    """Compute RMS energy of little-endian int16 PCM bytes."""
    count = len(frame_bytes) // 2
    if count == 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", frame_bytes[: count * 2])
    mean_sq = sum(s * s for s in samples) / count
    return math.sqrt(mean_sq)


def capture_from_chunks(
    chunks: Iterable[bytes],
    sample_rate: int = SAMPLE_RATE,
    channels: int = CHANNELS,
    chunk_ms: int = CHUNK_MS,
    silence_s: float = SILENCE_STOP_S,
    max_s: float = MAX_DURATION_S,
    energy_threshold: float = DEFAULT_ENERGY_THRESHOLD,
    output_path: Path | None = None,
) -> Path:
    """Consume PCM int16 chunks with energy VAD and write a WAV file."""
    collected: list[bytes] = []
    speech_started = False
    silence_elapsed = 0.0
    total_elapsed = 0.0
    chunk_dur = chunk_ms / 1000.0

    for raw in chunks:
        if not raw:
            continue
        collected.append(raw)
        total_elapsed += chunk_dur
        energy = rms_int16(raw)

        if energy >= energy_threshold:
            speech_started = True
            silence_elapsed = 0.0
        elif speech_started:
            silence_elapsed += chunk_dur
            if silence_elapsed + 1e-9 >= silence_s:
                break

        if total_elapsed + 1e-9 >= max_s:
            break

    if not collected:
        raise VoiceUnavailable("No audio was captured.")

    if output_path is None:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            target = Path(tmp.name)
    else:
        target = Path(output_path)

    with wave.open(str(target), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"".join(collected))

    return target


def capture_audio_vad(
    sample_rate: int = SAMPLE_RATE,
    channels: int = CHANNELS,
    silence_s: float = SILENCE_STOP_S,
    max_s: float = MAX_DURATION_S,
    energy_threshold: float = DEFAULT_ENERGY_THRESHOLD,
    recorder: Callable[[], str | Path] | None = None,
    chunk_iter: Iterable[bytes] | None = None,
) -> Path:
    """Record 16 kHz mono audio, stopping after 0.8 s silence post-speech or 12 s max."""
    if recorder is not None:
        return Path(recorder())

    if chunk_iter is not None:
        return capture_from_chunks(
            chunk_iter,
            sample_rate=sample_rate,
            channels=channels,
            silence_s=silence_s,
            max_s=max_s,
            energy_threshold=energy_threshold,
        )

    try:
        import sounddevice as sd
    except ImportError as exc:
        raise VoiceUnavailable(
            "Microphone capture is unavailable. Install sounddevice or use text input."
        ) from exc

    frames_per_chunk = int(sample_rate * (CHUNK_MS / 1000.0))

    def _stream_chunks() -> Iterable[bytes]:
        with sd.RawInputStream(
            samplerate=sample_rate,
            channels=channels,
            dtype="int16",
            blocksize=frames_per_chunk,
        ) as stream:
            max_chunks = int(math.ceil(max_s / (CHUNK_MS / 1000.0)))
            for _ in range(max_chunks):
                data, _overflowed = stream.read(frames_per_chunk)
                yield bytes(data)

    try:
        return capture_from_chunks(
            _stream_chunks(),
            sample_rate=sample_rate,
            channels=channels,
            silence_s=silence_s,
            max_s=max_s,
            energy_threshold=energy_threshold,
        )
    except VoiceUnavailable:
        raise
    except Exception as exc:
        raise VoiceUnavailable(f"Microphone capture failed: {exc}") from exc
