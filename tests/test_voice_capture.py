from __future__ import annotations

import json
import struct
import wave
from pathlib import Path

from fastapi.testclient import TestClient

from omni.api.app import app
from omni.voice.capture import capture_from_chunks


def _pcm_chunk(amplitude: int, frames: int = 1600) -> bytes:
    return struct.pack(f"<{frames}h", *([amplitude] * frames))


def _make_wav(path: Path) -> Path:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(_pcm_chunk(1200, 1600))
    return path


def test_vad_stops_after_silence_following_speech(tmp_path):
    # 0.3s speech (3 chunks) + 1.5s silence (15 chunks) -> should stop at 0.3 + 0.8 = 1.1s (11 chunks)
    chunks = [_pcm_chunk(2000)] * 3 + [_pcm_chunk(0)] * 15
    out = capture_from_chunks(chunks, output_path=tmp_path / "vad.wav")
    with wave.open(str(out), "rb") as wav:
        assert wav.getframerate() == 16000
        assert wav.getnchannels() == 1
        assert wav.getnframes() == 11 * 1600


def test_vad_caps_at_max_duration(tmp_path):
    # Continuous speech for 20s (200 chunks) -> capped at 12s (120 chunks)
    chunks = [_pcm_chunk(2000)] * 200
    out = capture_from_chunks(chunks, output_path=tmp_path / "max.wav")
    with wave.open(str(out), "rb") as wav:
        assert wav.getnframes() == 120 * 1600


def test_voice_listen_endpoint_with_fake_recorder(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNI_LLM_MOCK", "1")
    wav_file = _make_wav(tmp_path / "speech.wav")
    with TestClient(app) as client:
        app.state.voice_recorder = lambda: wav_file
        app.state.voice_engine = lambda _p: "open terminal"
        resp = client.post("/api/voice/listen")
    assert resp.status_code == 200
    data = resp.json()
    assert data["text"] == "open terminal"
    assert data["task_id"]


def test_voice_listen_empty_speech_returns_null_task(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNI_LLM_MOCK", "1")
    wav_file = _make_wav(tmp_path / "empty.wav")
    with TestClient(app) as client:
        app.state.voice_recorder = lambda: wav_file
        app.state.voice_engine = lambda _p: "   "
        resp = client.post("/api/voice/listen")
    assert resp.status_code == 200
    assert resp.json() == {"text": "", "task_id": None}


def test_gnome_extension_files_and_schema():
    ext_dir = Path("gnome-extension/omni-bridge@omni.local")
    meta = json.loads((ext_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["uuid"] == "omni-bridge@omni.local"
    assert meta["settings-schema"] == "org.gnome.shell.extensions.omni-bar"
    schema = (ext_dir / "schemas/org.gnome.shell.extensions.omni-bar.gschema.xml").read_text(encoding="utf-8")
    assert 'name="toggle-bar"' in schema
    assert 'name="daemon-url"' in schema
    js = (ext_dir / "extension.js").read_text(encoding="utf-8")
    assert "Main.wm.addKeybinding" in js
    assert "'toggle-bar'" in js
    assert "Main.wm.removeKeybinding('toggle-bar')" in js
    assert "Toggle" in js
