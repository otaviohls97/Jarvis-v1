"""core/voice_id.py — Local voice biometrics (Voice ID) for Jarvis.

All audio processing and speaker voiceprints stay 100% on this PC inside
``config/voiceid/`` (gitignored, mode ``0600`` on POSIX). Nothing is ever
uploaded to the cloud.

Backends:
- **local-mel (default, zero extra dependencies)**: Kaldi-style 80-band
  log-mel filterbank statistics (mean, std, temporal delta energy) computed
  with ``numpy``, producing a normalized 240-dim speaker voiceprint.
- **onnx-wespeaker (optional)**: If ``onnxruntime`` is installed and
  ``config/voiceid/voxceleb_resnet34_LM.onnx`` exists, uses the neural
  WeSpeaker ResNet34 embedding automatically.

When Voice ID is disabled or no voiceprint is enrolled, all speakers pass
through so normal usage is never blocked.
"""
from __future__ import annotations

import io
import json
import os
import threading
import wave
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from core.paths import config_dir

SR = 16000
MIN_SECONDS = 0.7
DEFAULT_THRESHOLD = float(os.environ.get("JARVIS_VOICE_ID_THRESHOLD", "0.78"))
ONNX_THRESHOLD = float(os.environ.get("JARVIS_VOICE_ID_ONNX_THRESHOLD", "0.35"))

VOICEID_DIR: Path = config_dir() / "voiceid"
PRINT_FILE: Path = VOICEID_DIR / "owner.npy"
META_FILE: Path = VOICEID_DIR / "meta.json"
MODEL_FILE: Path = VOICEID_DIR / "voxceleb_resnet34_LM.onnx"

LINES: tuple[str, ...] = (
    "Jarvis, qual é a minha agenda de hoje?",
    "Jarvis, verifique o status do computador e das tarefas.",
    "Jarvis, lembre que eu reviso os projetos todas as manhãs.",
)

_lock = threading.RLock()


# ── Audio parsing & VAD helpers ───────────────────────────────────────────────

def pcm16_to_float(pcm: bytes) -> np.ndarray:
    """Convert little-endian signed 16-bit PCM bytes to float32 in [-1, 1]."""
    if not pcm:
        return np.zeros(0, dtype=np.float32)
    usable = (len(pcm) // 2) * 2
    if usable == 0:
        return np.zeros(0, dtype=np.float32)
    arr = np.frombuffer(pcm[:usable], dtype="<i2").astype(np.float32)
    return arr / 32768.0


def parse_wav_bytes(data: bytes) -> tuple[np.ndarray, int]:
    """Decode WAV bytes (mono/stereo, 8/16/32-bit PCM) to float32 mono array + sample rate."""
    if not data:
        raise ValueError("Empty audio data")
    with wave.open(io.BytesIO(data), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if sampwidth == 2:
        audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sampwidth == 1:
        audio = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sampwidth == 4:
        audio = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth}")
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    if rate != SR and len(audio) > 0:
        target_len = max(1, int(round(len(audio) * SR / rate)))
        src_x = np.linspace(0.0, 1.0, len(audio), endpoint=False)
        dst_x = np.linspace(0.0, 1.0, target_len, endpoint=False)
        audio = np.interp(dst_x, src_x, audio).astype(np.float32)
        rate = SR
    return audio.astype(np.float32), rate


def audio_from_bytes(data: bytes) -> np.ndarray:
    """Parse WAV bytes if RIFF header is present, otherwise treat as 16 kHz PCM16."""
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        audio, _ = parse_wav_bytes(data)
        return audio
    return pcm16_to_float(data)


def speech_seconds(audio: np.ndarray) -> float:
    """Estimate active speech seconds using 20 ms energy frames."""
    if audio.size == 0:
        return 0.0
    frame_len = 320  # 20 ms at 16 kHz
    usable = (audio.size // frame_len) * frame_len
    if usable == 0:
        return 0.0
    frames = audio[:usable].reshape(-1, frame_len).astype(np.float64)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    peak = float(rms.max())
    if peak <= 1e-5:
        return 0.0
    return float((rms > 0.12 * peak).sum() * 0.02)


# ── Feature extraction & embeddings ───────────────────────────────────────────

@lru_cache(maxsize=1)
def _mel_bank() -> np.ndarray:
    """80 triangular mel filters spanning 20 Hz to 8 kHz over 256 FFT bins."""
    def mel(f):
        return 1127.0 * np.log(1.0 + np.asarray(f) / 700.0)

    edges = np.linspace(mel(20.0), mel(SR / 2.0), 82)
    bins = mel(np.arange(256) * SR / 512.0)
    lo, mid, hi = edges[:-2, None], edges[1:-1, None], edges[2:, None]
    up = (bins - lo) / np.maximum(mid - lo, 1e-9)
    down = (hi - bins) / np.maximum(hi - mid, 1e-9)
    return np.maximum(0.0, np.minimum(up, down)).astype(np.float32)


def fbank(audio: np.ndarray) -> np.ndarray:
    """Compute (frames, 80) mean-normalized log-mel filterbank features."""
    x = np.asarray(audio, dtype=np.float64)
    if x.size < 400:
        padded = np.zeros(400, dtype=np.float64)
        padded[: x.size] = x
        x = padded
    x = x * 32768.0
    n = 1 + (len(x) - 400) // 160
    idx = np.arange(400)[None, :] + 160 * np.arange(n)[:, None]
    frames = x[idx].copy()
    frames -= frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1]
    frames[:, 0] *= 0.03
    window = (0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(400) / 399.0)) ** 0.85
    power = np.abs(np.fft.rfft(frames * window, 512)) ** 2
    feats = np.log(np.maximum(power[:, :256] @ _mel_bank().T, 1.19e-7))
    return (feats - feats.mean(axis=0)).astype(np.float32)


def _onnx_available() -> bool:
    if not MODEL_FILE.exists():
        return False
    try:
        import onnxruntime  # noqa: F401
        return True
    except ImportError:
        return False


def backend_name() -> str:
    return "onnx-wespeaker" if _onnx_available() else "local-mel"


def threshold() -> float:
    return ONNX_THRESHOLD if _onnx_available() else DEFAULT_THRESHOLD


def _normalize(vec: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-9:
        return np.zeros_like(vec, dtype=np.float32)
    return (vec / norm).astype(np.float32)


def embed(audio: np.ndarray) -> np.ndarray:
    """Compute a unit-length speaker embedding for a 16 kHz float audio clip."""
    feats = fbank(audio)
    if _onnx_available():
        import onnxruntime as ort
        sess = ort.InferenceSession(str(MODEL_FILE), providers=["CPUExecutionProvider"])
        out = sess.run(None, {"feats": feats[None]})[0][0]
        return _normalize(np.asarray(out, dtype=np.float32))

    # Zero-dependency spectral-prosodic voiceprint:
    # per-band log-mel energy stats (mean, std) + temporal delta std (240 dims)
    frame_energy = feats.mean(axis=1)
    active = frame_energy > np.percentile(frame_energy, 25)
    sel = feats[active] if active.sum() >= 3 else feats
    mean = sel.mean(axis=0)
    std = sel.std(axis=0)
    if sel.shape[0] >= 2:
        delta_std = np.diff(sel, axis=0).std(axis=0)
    else:
        delta_std = np.zeros_like(mean)
    raw = np.concatenate([mean, std, delta_std], axis=0).astype(np.float32)
    return _normalize(raw)


# ── Storage & metadata ────────────────────────────────────────────────────────

def _read_meta() -> dict[str, Any]:
    with _lock:
        if not META_FILE.exists():
            return {"enabled": False, "samples": 0, "owner_name": "owner", "backend": backend_name()}
        try:
            data = json.loads(META_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {"enabled": False, "samples": 0, "owner_name": "owner", "backend": backend_name()}


def _write_meta(meta: dict[str, Any]) -> None:
    with _lock:
        VOICEID_DIR.mkdir(parents=True, exist_ok=True)
        tmp = META_FILE.with_name(META_FILE.name + ".tmp")
        tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, META_FILE)


def _load_owner() -> np.ndarray | None:
    with _lock:
        if not PRINT_FILE.exists():
            return None
        try:
            vec = np.load(PRINT_FILE)
            return vec.astype(np.float32)
        except Exception:
            return None


def _save_owner(vec: np.ndarray) -> None:
    with _lock:
        VOICEID_DIR.mkdir(parents=True, exist_ok=True)
        tmp_file = VOICEID_DIR / "owner.npy.tmp"
        with open(tmp_file, "wb") as fh:
            np.save(fh, vec.astype(np.float32))
        try:
            os.chmod(tmp_file, 0o600)
        except OSError:
            pass
        os.replace(tmp_file, PRINT_FILE)


# ── Public API ────────────────────────────────────────────────────────────────

def enroll(audio: np.ndarray, *, owner_name: str = "owner", reset: bool = False) -> dict[str, Any]:
    """Enroll or refine the owner's voiceprint from one speech clip."""
    secs = speech_seconds(audio)
    if secs < MIN_SECONDS:
        raise ValueError(f"Áudio muito curto ({secs:.2f}s de fala). Fale por pelo menos {MIN_SECONDS:.1f}s.")
    vec = embed(audio)
    cur_backend = backend_name()
    with _lock:
        meta = _read_meta()
        existing = None if (reset or meta.get("backend") != cur_backend) else _load_owner()
        samples = int(meta.get("samples", 0)) if existing is not None else 0
        if existing is not None and existing.shape == vec.shape and samples > 0:
            merged = _normalize((existing * samples + vec) / (samples + 1))
            samples += 1
        else:
            merged = vec
            samples = 1
        _save_owner(merged)
        meta = {
            "enabled": True,
            "samples": samples,
            "owner_name": (owner_name or "owner").strip()[:60],
            "backend": cur_backend,
        }
        _write_meta(meta)
    return status()


def score(audio: np.ndarray) -> float | None:
    """Cosine similarity (-1..1) to the enrolled owner, or None if unavailable."""
    owner = _load_owner()
    if owner is None or speech_seconds(audio) < MIN_SECONDS:
        return None
    vec = embed(audio)
    if vec.shape != owner.shape:
        return None
    return float(np.clip(np.dot(vec, owner), -1.0, 1.0))


def verify(audio: np.ndarray) -> dict[str, Any]:
    """Verify whether `audio` matches the enrolled owner voiceprint."""
    meta = _read_meta()
    owner = _load_owner()
    th = threshold()
    if not meta.get("enabled") or owner is None:
        return {
            "verified": True,
            "active": False,
            "score": None,
            "threshold": th,
            "backend": backend_name(),
            "reason": "voice_id_inactive",
        }
    secs = speech_seconds(audio)
    if secs < MIN_SECONDS:
        return {
            "verified": True,
            "active": True,
            "score": None,
            "threshold": th,
            "backend": backend_name(),
            "reason": "clip_too_short",
        }
    s = score(audio)
    matched = bool(s is not None and s >= th)
    return {
        "verified": matched,
        "active": True,
        "score": round(s, 4) if s is not None else None,
        "threshold": th,
        "backend": backend_name(),
        "reason": "matched" if matched else "speaker_mismatch",
    }


def is_enabled() -> bool:
    meta = _read_meta()
    return bool(meta.get("enabled") and PRINT_FILE.exists())


def set_enabled(enabled: bool) -> dict[str, Any]:
    with _lock:
        meta = _read_meta()
        meta["enabled"] = bool(enabled)
        _write_meta(meta)
    return status()


def forget() -> bool:
    """Delete the enrolled voiceprint and disable Voice ID."""
    with _lock:
        had = PRINT_FILE.exists()
        PRINT_FILE.unlink(missing_ok=True)
        meta = _read_meta()
        meta["enabled"] = False
        meta["samples"] = 0
        _write_meta(meta)
        return had


def status() -> dict[str, Any]:
    meta = _read_meta()
    enrolled = PRINT_FILE.exists()
    return {
        "enabled": bool(meta.get("enabled") and enrolled),
        "enrolled": enrolled,
        "samples": int(meta.get("samples", 0)) if enrolled else 0,
        "owner_name": str(meta.get("owner_name") or "owner"),
        "backend": str(meta.get("backend") or backend_name()),
        "threshold": threshold(),
        "lines": list(LINES),
    }
