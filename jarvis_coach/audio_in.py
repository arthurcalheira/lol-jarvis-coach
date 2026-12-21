"""Captura leve de microfone: Push-to-Talk + Modo Mãos-Livres (VAD por energia RMS).

- 0% IA local (sem Whisper, sem Silero ONNX): detecção de voz usa apenas RMS em array C nativo (~0,04% CPU).
- Auto-calibra o ruído de fundo do microfone e evita eco enquanto o Jarvis estiver falando.
- Gera WAV 16 kHz mono PCM16 na memória (ou envia chunks PCM16 diretos para o Gemini 4 Live).
"""

from __future__ import annotations

import array
import collections
import io
import math
import threading
import time
import wave
from typing import Any, Callable

SAMPLE_RATE = 16000
MIN_DURATION_S = 0.35
MAX_DURATION_S = 12.0


def encode_pcm16_wav(pcm_bytes: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Empacota bytes PCM16 mono em um arquivo WAV válido na memória."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def compute_pcm16_rms(pcm_bytes: bytes) -> float:
    """Calcula a energia RMS (0..32768) de um buffer PCM16 mono sem precisar de numpy."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    n = len(samples)
    if n == 0:
        return 0.0
    acc = 0
    for s in samples:
        acc += s * s
    return math.sqrt(acc / n)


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
        self._on_pcm_chunk: Callable[[bytes], None] | None = None

    @property
    def is_recording(self) -> bool:
        return self._recording

    def start(self, on_pcm_chunk: Callable[[bytes], None] | None = None) -> bool:
        """Inicia captura do microfone padrão. Opcionalmente repassa chunks PCM em tempo real."""
        with self._lock:
            if self._recording:
                return True
            try:
                import sounddevice as sd
            except ImportError:
                return False

            self._chunks = []
            self._started_at = time.monotonic()
            self._on_pcm_chunk = on_pcm_chunk
            pre_stream_buf: list[bytes] = []
            stream_flushed = False

            def _callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
                nonlocal stream_flushed
                if not self._recording:
                    return
                elapsed = time.monotonic() - self._started_at
                if elapsed <= self.max_duration_s:
                    raw = bytes(indata)
                    self._chunks.append(raw)
                    cb = self._on_pcm_chunk
                    if cb is not None:
                        # Segura os primeiros 130 ms em RAM: evita enviar clique acidental em MOUSE4 no meio da fight!
                        if not stream_flushed:
                            pre_stream_buf.append(raw)
                            if elapsed >= 0.13:
                                stream_flushed = True
                                for buffered in pre_stream_buf:
                                    try:
                                        cb(buffered)
                                    except Exception:
                                        pass
                                pre_stream_buf.clear()
                        else:
                            try:
                                cb(raw)
                            except Exception:
                                pass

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
            except Exception as exc:
                print(f"[AVISO MIC] Falha ao abrir microfone: {exc}", flush=True)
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
            self._on_pcm_chunk = None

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
        if not self.start():
            return None
        time.sleep(duration_s)
        return self.stop()


class HandsFreeVADListener:
    """Detector mãos-livres estilo Jarvis usando apenas energia RMS (~0,04% CPU).

    Mantém um buffer circular de 0,3s antes da fala para nunca cortar a primeira sílaba,
    auto-calibra o ruído de fundo e ignora áudio enquanto o Jarvis está falando (anti-eco).
    """

    def __init__(
        self,
        on_utterance: Callable[[bytes], None],
        is_suppressed: Callable[[], bool] | None = None,
        sample_rate: int = SAMPLE_RATE,
        silence_s: float = 0.75,
        energy_multiplier: float = 2.6,
        min_threshold: float = 280.0,
        max_utterance_s: float = 9.0,
    ) -> None:
        self.on_utterance = on_utterance
        self.is_suppressed = is_suppressed or (lambda: False)
        self.sample_rate = sample_rate
        self.silence_s = silence_s
        self.energy_multiplier = energy_multiplier
        self.min_threshold = min_threshold
        self.max_utterance_s = max_utterance_s

        self._running = False
        self._stream: Any | None = None
        self._noise_floor: float = 180.0
        self._calibrated_frames: int = 0
        self._pre_roll: collections.deque[bytes] = collections.deque(maxlen=5)
        self._active_chunks: list[bytes] = []
        self._in_speech = False
        self._speech_start_t = 0.0
        self._last_voice_t = 0.0
        self._lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> bool:
        with self._lock:
            if self._running:
                return True
            try:
                import sounddevice as sd
            except ImportError:
                return False

            self._pre_roll.clear()
            self._active_chunks = []
            self._in_speech = False
            self._calibrated_frames = 0
            self._noise_floor = 180.0

            def _callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
                if not self._running:
                    return
                self.feed_chunk(bytes(indata), now=time.monotonic())

            try:
                self._stream = sd.RawInputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=1024,  # ~64 ms por bloco a 16 kHz
                    callback=_callback,
                )
                self._stream.start()
                self._running = True
                return True
            except Exception as exc:
                print(f"[AVISO VAD] Não foi possível ativar modo Mãos-Livres: {exc}", flush=True)
                self._stream = None
                self._running = False
                return False

    def stop(self) -> None:
        with self._lock:
            self._running = False
            stream = self._stream
            self._stream = None
            self._in_speech = False
            self._active_chunks = []
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def feed_chunk(self, raw_pcm: bytes, now: float | None = None) -> bytes | None:
        """Processa um chunk de PCM16; retorna WAV e dispara callback ao detectar fim de fala."""
        t = time.monotonic() if now is None else now
        if self.is_suppressed():
            self._in_speech = False
            self._active_chunks = []
            self._pre_roll.clear()
            return None

        rms = compute_pcm16_rms(raw_pcm)
        threshold = max(self.min_threshold, self._noise_floor * self.energy_multiplier)

        if not self._in_speech:
            self._pre_roll.append(raw_pcm)
            # Atualiza suavemente o piso de ruído enquanto está em silêncio
            if rms < threshold or self._calibrated_frames < 15:
                alpha = 0.25 if self._calibrated_frames < 15 else 0.04
                self._noise_floor = (1.0 - alpha) * self._noise_floor + alpha * rms
                self._calibrated_frames += 1

            if self._calibrated_frames >= 8 and rms >= threshold:
                self._in_speech = True
                self._speech_start_t = t
                self._last_voice_t = t
                self._active_chunks = list(self._pre_roll)
                self._pre_roll.clear()
            return None

        # Já está capturando fala
        self._active_chunks.append(raw_pcm)
        if rms >= threshold * 0.72:
            self._last_voice_t = t

        speech_dur = t - self._speech_start_t
        silence_dur = t - self._last_voice_t
        if silence_dur >= self.silence_s or speech_dur >= self.max_utterance_s:
            chunks = self._active_chunks
            self._active_chunks = []
            self._in_speech = False
            if speech_dur >= MIN_DURATION_S and chunks:
                wav = encode_pcm16_wav(b"".join(chunks), sample_rate=self.sample_rate)
                threading.Thread(target=self._safe_emit, args=(wav,), daemon=True).start()
                return wav
        return None

    def _safe_emit(self, wav: bytes) -> None:
        try:
            self.on_utterance(wav)
        except Exception as exc:
            print(f"[AVISO VAD] Erro ao processar fala mãos-livres: {exc}", flush=True)
