"""core/voice_id.py — Multi-user local voice biometrics (Voice ID) for Jarvis.

All audio processing and speaker voiceprints stay 100% on this PC inside
``models/voice/`` (gitignored, mode ``0600`` on POSIX), referenced by the local
RBAC user registry ``config/rbac_users.json`` (also gitignored). Nothing is
ever uploaded to the cloud.

Backends:
- **local-mel (default, zero extra dependencies)**: Kaldi-style 80-band
  log-mel filterbank statistics (mean, std, temporal delta std) computed with
  ``numpy``, producing a normalized 240-dim speaker voiceprint.
- **onnx-wespeaker (optional)**: If ``onnxruntime`` is installed and
  ``models/voice/voxceleb_resnet34_LM.onnx`` exists, uses the neural WeSpeaker
  ResNet34 embedding automatically.

Multi-user & 2FA support:
- Each enrolled user has a voiceprint at ``models/voice/<user_id>.npy``, an
  RBAC ``AccessLevel`` (1–5), an optional Android Keystore public key PEM for
  ``BiometricPrompt`` fallback signature verification, and an optional Level-3
  ``allowed_contacts`` list.
- Tracks failed voice attempts per device/client up to ``MAX_VOICE_ATTEMPTS``
  (3) before requiring biometric fingerprint fallback.
- Provides continuous speaker verification (`verify_user_voice`) against the
  active session's user profile.
"""
from __future__ import annotations

import base64
import datetime as dt
import io
import json
import os
import re
import threading
import wave
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from core.access_levels import normalize_level
from core.paths import config_dir, data_dir

SR = 16000
MIN_SECONDS = 0.7
MAX_VOICE_ATTEMPTS = 3
DEFAULT_THRESHOLD = float(os.environ.get("JARVIS_VOICE_ID_THRESHOLD", "0.93"))
ONNX_THRESHOLD = float(os.environ.get("JARVIS_VOICE_ID_ONNX_THRESHOLD", "0.35"))

VOICEID_DIR: Path = data_dir() / "models" / "voice"
PRINT_FILE: Path = VOICEID_DIR / "owner.npy"
META_FILE: Path = VOICEID_DIR / "meta.json"
MODEL_FILE: Path = VOICEID_DIR / "voxceleb_resnet34_LM.onnx"
USERS_FILE: Path = config_dir() / "rbac_users.json"

LINES: tuple[str, ...] = (
    "Jarvis, qual é a minha agenda de hoje?",
    "Jarvis, verifique o status do computador e das tarefas.",
    "Jarvis, lembre que eu reviso os projetos todas as manhãs.",
)

_SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
_lock = threading.RLock()
_attempts: dict[str, int] = {}


def sanitize_user_id(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", str(raw or "").strip().lower()).strip("_-")
    if not slug or len(slug) < 2:
        raise ValueError("Invalid user_id (use at least 2 alphanumeric characters)")
    return slug[:40]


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
    bins = mel(np.arange(256) * SR / 512)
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
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm <= 1e-9:
        return np.zeros_like(arr, dtype=np.float32)
    return (arr / norm).astype(np.float32)


def embed(audio: np.ndarray) -> np.ndarray:
    """Compute a unit-length speaker embedding for a 16 kHz float audio clip."""
    feats = fbank(audio)
    if _onnx_available():
        import onnxruntime as ort
        sess = ort.InferenceSession(str(MODEL_FILE), providers=["CPUExecutionProvider"])
        out = sess.run(None, {"feats": feats[None]})[0][0]
        return _normalize(np.asarray(out, dtype=np.float32))

    frame_energy = feats.mean(axis=1)
    active = frame_energy > np.percentile(frame_energy, 25)
    sel = feats[active] if active.sum() >= 3 else feats
    mean = sel.mean(axis=0)
    std = sel.std(axis=0)
    delta_std = np.diff(sel, axis=0).std(axis=0) if sel.shape[0] >= 2 else np.zeros_like(mean)
    return _normalize(np.concatenate([mean, std, delta_std], axis=0))


# ── Low-level atomic file helpers ─────────────────────────────────────────────

def _write_json_0600(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _save_npy(path: Path, vec: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = path.with_name(path.name + ".tmp")
    with open(tmp_file, "wb") as fh:
        np.save(fh, vec.astype(np.float32))
    try:
        os.chmod(tmp_file, 0o600)
    except OSError:
        pass
    os.replace(tmp_file, path)


def _load_npy(path: Path) -> np.ndarray | None:
    if not path.exists():
        return None
    try:
        return np.load(path).astype(np.float32)
    except Exception:
        return None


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
        _write_json_0600(META_FILE, meta)


# ── Legacy single-user API (kept backward-compatible) ─────────────────────────

def _load_owner() -> np.ndarray | None:
    with _lock:
        return _load_npy(PRINT_FILE)


def _save_owner(vec: np.ndarray) -> None:
    with _lock:
        _save_npy(PRINT_FILE, vec)


def enroll(audio: np.ndarray, *, owner_name: str = "owner", reset: bool = False) -> dict[str, Any]:
    """Enroll or refine the single owner voiceprint from one speech clip."""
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
    owner = _load_owner()
    if owner is None or speech_seconds(audio) < MIN_SECONDS:
        return None
    vec = embed(audio)
    if vec.shape != owner.shape:
        return None
    return float(np.clip(np.dot(vec, owner), -1.0, 1.0))


def verify(audio: np.ndarray) -> dict[str, Any]:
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
        "users_count": len(_read_users_raw()),
    }


# ── Multi-user RBAC Voice ID Registry ─────────────────────────────────────────

def _read_users_raw() -> dict[str, dict[str, Any]]:
    with _lock:
        if not USERS_FILE.exists():
            return {}
        try:
            data = json.loads(USERS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data.get("users", data) if "users" in data and isinstance(data["users"], dict) else data
            return {}
        except (OSError, ValueError):
            return {}


def _write_users_raw(users: dict[str, dict[str, Any]]) -> None:
    with _lock:
        _write_json_0600(USERS_FILE, {"version": 1, "users": users})


def _public_user_view(record: dict[str, Any]) -> dict[str, Any]:
    """Return user record without exposing raw biometric embedding paths."""
    return {
        "user_id": record.get("user_id", ""),
        "name": record.get("name", ""),
        "level": int(record.get("level", 1)),
        "samples": int(record.get("samples", 0)),
        "has_voiceprint": bool(record.get("voice_profile")),
        "has_biometric_key": bool(record.get("biometric_public_key_pem")),
        "allowed_contacts": list(record.get("allowed_contacts") or []),
        "backend": record.get("backend", backend_name()),
        "created_at": record.get("created_at", ""),
        "updated_at": record.get("updated_at", ""),
    }


def list_users() -> list[dict[str, Any]]:
    return [_public_user_view(u) for u in _read_users_raw().values()]


def get_user(user_id: str) -> dict[str, Any] | None:
    users = _read_users_raw()
    return users.get(user_id) or users.get(str(user_id or "").strip().lower())


def user_count() -> int:
    return len(_read_users_raw())


def enroll_user(
    user_id: str,
    *,
    name: str,
    level: int,
    audio: np.ndarray | None = None,
    embedding: list[float] | np.ndarray | None = None,
    biometric_public_key_pem: str = "",
    allowed_contacts: list[str] | None = None,
    created_by: str = "system",
    reset: bool = False,
) -> dict[str, Any]:
    """Enroll or update a registered RBAC user with voiceprint and biometric public key."""
    uid = sanitize_user_id(user_id)
    if not _SAFE_ID_RE.match(uid):
        raise ValueError(f"Invalid user_id: {uid}")
    lv = normalize_level(level)

    if audio is None and embedding is None:
        raise ValueError("Provide either an audio sample or a pre-extracted voice embedding")

    if embedding is not None:
        vec = _normalize(np.asarray(embedding, dtype=np.float32))
        if vec.size == 0 or float(np.linalg.norm(vec)) <= 1e-6:
            raise ValueError("Invalid voice embedding")
    else:
        assert audio is not None
        secs = speech_seconds(audio)
        if secs < MIN_SECONDS:
            raise ValueError(f"Áudio muito curto ({secs:.2f}s de fala). Fale por pelo menos {MIN_SECONDS:.1f}s.")
        vec = embed(audio)

    profile_path = VOICEID_DIR / f"{uid}.npy"
    cur_backend = backend_name()
    now_iso = dt.datetime.now().isoformat(timespec="seconds")

    with _lock:
        users = _read_users_raw()
        prev = users.get(uid) or {}
        existing_vec = None if (reset or prev.get("backend") != cur_backend) else _load_npy(profile_path)
        prev_samples = int(prev.get("samples", 0)) if existing_vec is not None else 0
        if existing_vec is not None and existing_vec.shape == vec.shape and prev_samples > 0:
            merged = _normalize((existing_vec * prev_samples + vec) / (prev_samples + 1))
            samples = prev_samples + 1
        else:
            merged = vec
            samples = 1
        _save_npy(profile_path, merged)

        pub_key = (biometric_public_key_pem or prev.get("biometric_public_key_pem") or "").strip()
        contacts = (
            [str(c).strip() for c in allowed_contacts if str(c).strip()]
            if allowed_contacts is not None
            else list(prev.get("allowed_contacts") or [])
        )
        record = {
            "user_id": uid,
            "name": (name or prev.get("name") or uid).strip()[:80],
            "level": int(lv),
            "voice_profile": str(profile_path),
            "samples": samples,
            "backend": cur_backend,
            "biometric_public_key_pem": pub_key,
            "allowed_contacts": contacts,
            "created_by": str(prev.get("created_by") or created_by),
            "created_at": str(prev.get("created_at") or now_iso),
            "updated_at": now_iso,
        }
        users[uid] = record
        _write_users_raw(users)
    return _public_user_view(record)


def delete_user(user_id: str) -> bool:
    uid = sanitize_user_id(user_id)
    with _lock:
        users = _read_users_raw()
        rec = users.pop(uid, None)
        if not rec:
            return False
        _write_users_raw(users)
        profile_path = Path(rec.get("voice_profile") or (VOICEID_DIR / f"{uid}.npy"))
        profile_path.unlink(missing_ok=True)
        return True


def identify_voice(audio: np.ndarray) -> dict[str, Any]:
    """Compare `audio` against every enrolled user voiceprint in `models/voice/`."""
    th = threshold()
    users = _read_users_raw()
    if not users:
        return {
            "matched": False,
            "user_id": None,
            "name": "",
            "level": 0,
            "score": None,
            "threshold": th,
            "backend": backend_name(),
            "reason": "no_users_enrolled",
        }
    secs = speech_seconds(audio)
    if secs < MIN_SECONDS:
        return {
            "matched": False,
            "user_id": None,
            "name": "",
            "level": 0,
            "score": None,
            "threshold": th,
            "backend": backend_name(),
            "reason": "clip_too_short",
        }
    vec = embed(audio)
    best_uid = None
    best_rec = None
    best_score = -2.0
    for uid, rec in users.items():
        path = Path(rec.get("voice_profile") or (VOICEID_DIR / f"{uid}.npy"))
        stored = _load_npy(path)
        if stored is None or stored.shape != vec.shape:
            continue
        sim = float(np.clip(np.dot(vec, stored), -1.0, 1.0))
        if sim > best_score:
            best_score = sim
            best_uid = uid
            best_rec = rec
    if best_rec is None:
        return {
            "matched": False,
            "user_id": None,
            "name": "",
            "level": 0,
            "score": None,
            "threshold": th,
            "backend": backend_name(),
            "reason": "no_compatible_voiceprints",
        }
    matched = best_score >= th
    return {
        "matched": matched,
        "user_id": best_uid if matched else None,
        "candidate_user_id": best_uid,
        "name": str(best_rec.get("name") or best_uid) if matched else "",
        "level": int(best_rec.get("level", 1)) if matched else 0,
        "score": round(best_score, 4),
        "threshold": th,
        "backend": backend_name(),
        "reason": "matched" if matched else "speaker_mismatch",
    }


def verify_user_voice(user_id: str, audio: np.ndarray) -> dict[str, Any]:
    """Continuous speaker verification against a specific active session user."""
    th = threshold()
    rec = get_user(user_id)
    if not rec:
        return {
            "verified": False,
            "user_id": user_id,
            "score": None,
            "threshold": th,
            "backend": backend_name(),
            "reason": "user_not_found",
        }
    secs = speech_seconds(audio)
    if secs < MIN_SECONDS:
        return {
            "verified": False,
            "user_id": user_id,
            "score": None,
            "threshold": th,
            "backend": backend_name(),
            "reason": "clip_too_short",
        }
    path = Path(rec.get("voice_profile") or (VOICEID_DIR / f"{rec['user_id']}.npy"))
    stored = _load_npy(path)
    if stored is None:
        return {
            "verified": False,
            "user_id": user_id,
            "score": None,
            "threshold": th,
            "backend": backend_name(),
            "reason": "voiceprint_missing",
        }
    vec = embed(audio)
    if vec.shape != stored.shape:
        return {
            "verified": False,
            "user_id": user_id,
            "score": None,
            "threshold": th,
            "backend": backend_name(),
            "reason": "embedding_mismatch",
        }
    sim = float(np.clip(np.dot(vec, stored), -1.0, 1.0))
    matched = sim >= th
    return {
        "verified": matched,
        "user_id": rec["user_id"],
        "score": round(sim, 4),
        "threshold": th,
        "backend": backend_name(),
        "reason": "matched" if matched else "speaker_mismatch",
    }


# ── 3-attempt voice login counter ─────────────────────────────────────────────

def get_attempts(client_id: str) -> int:
    with _lock:
        return int(_attempts.get(client_id or "default", 0))


def record_voice_failure(client_id: str) -> int:
    key = client_id or "default"
    with _lock:
        count = int(_attempts.get(key, 0)) + 1
        _attempts[key] = count
        return count


def reset_attempts(client_id: str) -> None:
    with _lock:
        _attempts.pop(client_id or "default", None)


def requires_biometric_fallback(client_id: str) -> bool:
    return get_attempts(client_id) >= MAX_VOICE_ATTEMPTS


# ── Android Keystore BiometricPrompt signature verification ──────────────────

def verify_biometric_signature(
    public_key_pem: str,
    challenge: str,
    signature_b64: str,
) -> bool:
    """Verify an ECDSA/RSA SHA-256 signature produced by Android Keystore."""
    if not public_key_pem or not challenge or not signature_b64:
        return False
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

        raw_pem = public_key_pem.strip()
        if "BEGIN PUBLIC KEY" not in raw_pem:
            raw_pem = (
                "-----BEGIN PUBLIC KEY-----\n"
                + raw_pem
                + "\n-----END PUBLIC KEY-----\n"
            )
        pub_key = serialization.load_pem_public_key(raw_pem.encode("utf-8"))
        sig = base64.b64decode(signature_b64.strip())
        msg = challenge.encode("utf-8")

        if isinstance(pub_key, ec.EllipticCurvePublicKey):
            pub_key.verify(sig, msg, ec.ECDSA(hashes.SHA256()))
            return True
        if isinstance(pub_key, rsa.RSAPublicKey):
            pub_key.verify(sig, msg, padding.PKCS1v15(), hashes.SHA256())
            return True
        return False
    except (InvalidSignature, ValueError, TypeError):
        return False
    except Exception:
        return False
