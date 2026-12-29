"""Local, bounded transcription of Telegram voice messages."""
from __future__ import annotations

import io
import re
import threading

import requests

MAX_BYTES = 5 * 1024 * 1024
MAX_SECONDS = 60
_FILE_PATH = re.compile(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*\.[A-Za-z0-9]{1,8}")


def download(token: str, file_path: str) -> bytes:
    if not isinstance(file_path, str) or not _FILE_PATH.fullmatch(file_path):
        raise ValueError("invalid Telegram file path")
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.get(f"https://api.telegram.org/file/bot{token}/{file_path}",
                             timeout=(5, 20), allow_redirects=False, stream=True) as response:
                if response.status_code != 200:
                    raise RuntimeError(f"Telegram file returned HTTP {response.status_code}")
                chunks, size = [], 0
                for chunk in response.iter_content(chunk_size=65536):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise ValueError("audio file is too large")
                    chunks.append(chunk)
                return b"".join(chunks)
    except requests.RequestException as exc:
        raise RuntimeError(f"Telegram download failed ({type(exc).__name__})") from None


class LocalVoiceTranscriber:
    def __init__(self):
        self._model = None
        self._lock = threading.Lock()

    def transcribe(self, data: bytes) -> str:
        import av
        import numpy as np
        from providers.stt_whisper import _threads
        from faster_whisper import WhisperModel

        if not data or len(data) > MAX_BYTES:
            raise ValueError("invalid audio size")
        samples, count = [], 0
        try:
            with av.open(io.BytesIO(data), mode="r") as container:
                if not container.streams.audio:
                    raise ValueError("audio stream is missing")
                resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
                for frame in container.decode(audio=0):
                    for converted in resampler.resample(frame):
                        count += converted.samples
                        if count > MAX_SECONDS * 16000:
                            raise ValueError("audio is longer than 60 seconds")
                        samples.append(converted.to_ndarray().reshape(-1))
                for converted in resampler.resample(None):
                    count += converted.samples
                    if count > MAX_SECONDS * 16000:
                        raise ValueError("audio is longer than 60 seconds")
                    samples.append(converted.to_ndarray().reshape(-1))
        except av.error.FFmpegError as exc:
            raise ValueError("audio cannot be decoded") from exc
        if not samples:
            raise ValueError("audio contains no samples")
        with self._lock:
            if self._model is None:
                self._model = WhisperModel("base", device="cpu", compute_type="int8",
                                           cpu_threads=_threads(), local_files_only=True)
            segments, _ = self._model.transcribe(
                np.concatenate(samples), beam_size=1, vad_filter=True,
                condition_on_previous_text=False)
            return " ".join(segment.text.strip() for segment in segments).strip()
