"""Gravação leve de microfone (Push-to-Talk) em memória — sem Whisper local.

O áudio gravado (WAV 16 kHz mono PCM16) é enviado diretamente para o Gemini Helium,
economizando 100% da CPU/RAM de transcrição local em PCs fracos.
"""

from __future__ import annotations

import io
import threading
import time
import wave
from typing import Any

SAMPLE_RATE = 16000
MIN_DURATION_S = 0.35
MAX_DURATION_S = 12.0


def encode_pcm16_wav(pcm_bytes: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Empacota bytes PCM16 mono em um arquivo WAV válido na memória."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)  # int16
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


class PushToTalkRecorder:
    """Grava o microfone apenas enquanto o botão Push-to-Talk está pressionado."""

    def __init__(self, sample_rate: int = SAMPLE_RATE, max_duration_s: float = MAX_DURATION_S) -> None:
        self.sample_rate = sample_rate
        self.max_duration_s = max_duration_s
        self._lock = threading.Lock()
        self._chunks: list[bytes] = []
        self._stream: Any | None = None
        self._started_at: float = 0.0
        self._recording: bool = False

    @property
    def is_recording(self) -> bool:
        return self._recording

    def start(self) -> bool:
        """Inicia captura do microfone padrão. Retorna False se o microfone não estiver disponível."""
        with self._lock:
            if self._recording:
                return True
            try:
                import sounddevice as sd
            except ImportError:
                return False

            self._chunks = []
            self._started_at = time.monotonic()

            def _callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
                if not self._recording:
                    return
                if (time.monotonic() - self._started_at) <= self.max_duration_s:
                    self._chunks.append(bytes(indata))

            try:
                self._stream = sd.RawInputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=1024,
                    callback=_callback,
                )
                self._stream.start()
                self._recording = True
                return True
            except Exception:
                self._stream = None
                self._recording = False
                return False

    def stop(self) -> bytes | None:
        """Para a gravação e retorna os bytes WAV (ou None se foi só um toque muito curto)."""
        with self._lock:
            if not self._recording:
                return None
            self._recording = False
            duration = time.monotonic() - self._started_at
            stream = self._stream
            self._stream = None
            chunks = self._chunks
            self._chunks = []

        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

        if duration < MIN_DURATION_S or not chunks:
            return None

        pcm_bytes = b"".join(chunks)
        if len(pcm_bytes) < int(self.sample_rate * 2 * MIN_DURATION_S * 0.5):
            return None
        return encode_pcm16_wav(pcm_bytes, sample_rate=self.sample_rate)

    def record_fixed(self, duration_s: float = 3.5) -> bytes | None:
        """Grava por tempo fixo (usado no comando --test-mic)."""
        if not self.start():
            return None
        time.sleep(duration_s)
        return self.stop()
