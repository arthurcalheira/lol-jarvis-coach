"""Voz PT-BR na nuvem (edge-tts) + reprodução nativa leve no Windows (0% IA local).

- Gera MP3 natural via Microsoft Edge Neural Voices (`pt-BR-AntonioNeural` padrão).
- No Windows 11, toca via `winmm.dll` (MCI) nativo em uma thread dedicada:
  * 0 MB de dependências pesadas, sem ffmpeg;
  * Interrupção imediata (`interrupt()`) quando você aperta Push-to-Talk.
"""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .config import Config

# Substituições para pronúncia natural de termos de LoL em PT-BR
_TTS_REPLACEMENTS: list[tuple[str, str]] = [
    (r"\b(\d+)\.(\d{3})g\b", r"\1\2 de ouro"),
    (r"\b(\d+)g\b", r"\1 de ouro"),
    (r"\bHP\b", "vida"),
    (r"\bTP\b", "teleporte"),
    (r"\bCD\b", "tempo de recarga"),
    (r"\bCS/min\b", "de farm por minuto"),
    (r"\bCS\b", "farm"),
    (r"\bKDA\b", "K D A"),
    (r"\bAD\b", "dano físico"),
    (r"\bAP\b", "poder de habilidade"),
    (r"\bMR\b", "resistência mágica"),
    (r"\bCC\b", "controle de grupo"),
    (r"\bJG\b", "jungler"),
    (r"\bSUP\b", "suporte"),
    (r"\bADC\b", "atirador"),
    (r"\bnv(\d+)\b", r"nível \1"),
    (r"\b(\d+)s\b", r"\1 segundos"),
]


def sanitize_for_tts(text: str) -> str:
    """Limpa markdown e expande siglas para o Jarvis falar com naturalidade em PT-BR."""
    cleaned = text.strip()
    cleaned = re.sub(r"[*_`#>~]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    for pattern, repl in _TTS_REPLACEMENTS:
        cleaned = re.sub(pattern, repl, cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


async def _synthesize_edge_tts_async(text: str, voice: str, rate: str, out_path: Path) -> None:
    import edge_tts

    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    await communicate.save(str(out_path))


def synthesize_to_mp3(text: str, voice: str, rate: str, out_path: Path) -> bool:
    """Gera o arquivo MP3 usando edge-tts (nuvem, 0% CPU local)."""
    spoken = sanitize_for_tts(text)
    if not spoken:
        return False
    try:
        asyncio.run(_synthesize_edge_tts_async(spoken, voice=voice, rate=rate, out_path=out_path))
        return out_path.exists() and out_path.stat().st_size > 0
    except Exception:
        return False


def play_beep(freq_hz: int = 780, duration_ms: int = 65, enabled: bool = True) -> None:
    """Sinal sonoro bem sutil no Windows para confirmar início/fim do Push-to-Talk."""
    if not enabled or sys.platform != "win32":
        return

    def _run() -> None:
        try:
            import winsound

            winsound.Beep(freq_hz, duration_ms)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


@dataclass
class _SpeechJob:
    text: str
    cache_key: str | None = None
    interrupt: bool = False


class JarvisSpeaker:
    """Fila de fala assíncrona com suporte a interrupção instantânea (barge-in)."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._queue: queue.Queue[_SpeechJob | None] = queue.Queue()
        self._stop_event = threading.Event()
        self._interrupt_event = threading.Event()
        self._is_speaking = threading.Event()
        self._subproc_lock = threading.Lock()
        self._current_proc: subprocess.Popen[bytes] | None = None
        self._worker = threading.Thread(target=self._run_worker, name="jarvis-voice", daemon=True)
        self._worker.start()

    @property
    def is_speaking(self) -> bool:
        return self._is_speaking.is_set()

    def speak(self, text: str, interrupt: bool = False, cache_key: str | None = None) -> None:
        """Enfileira uma fala; se interrupt=True, corta a fala atual imediatamente."""
        cleaned = text.strip()
        if not cleaned:
            return
        if interrupt:
            self.interrupt()
        self._queue.put(_SpeechJob(text=cleaned, cache_key=cache_key, interrupt=interrupt))

    def interrupt(self) -> None:
        """Interrompe a fala em andamento e limpa falas pendentes (barge-in do Push-to-Talk)."""
        self._interrupt_event.set()
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except queue.Empty:
                break
        with self._subproc_lock:
            if self._current_proc is not None and self._current_proc.poll() is None:
                try:
                    self._current_proc.terminate()
                except Exception:
                    pass

    def wait_idle(self, timeout_s: float = 15.0) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self._queue.empty() and not self._is_speaking.is_set():
                return
            time.sleep(0.05)

    def close(self) -> None:
        self.interrupt()
        self._stop_event.set()
        self._queue.put(None)
        self._worker.join(timeout=2.0)

    def _resolve_audio_file(self, job: _SpeechJob) -> tuple[Path | None, bool]:
        """Retorna (caminho_mp3, deve_deletar_depois)."""
        if job.cache_key:
            self.config.cache_dir.mkdir(parents=True, exist_ok=True)
            h = hashlib.sha1(f"{self.config.voice_name}:{self.config.voice_rate}:{job.text}".encode()).hexdigest()[:12]
            cached = self.config.cache_dir / f"{job.cache_key}_{h}.mp3"
            if cached.exists() and cached.stat().st_size > 0:
                return cached, False
            ok = synthesize_to_mp3(job.text, self.config.voice_name, self.config.voice_rate, cached)
            return (cached, False) if ok else (None, False)

        fd, raw_path = tempfile.mkstemp(prefix="jarvis_", suffix=".mp3")
        os.close(fd)
        tmp_path = Path(raw_path)
        ok = synthesize_to_mp3(job.text, self.config.voice_name, self.config.voice_rate, tmp_path)
        if not ok:
            tmp_path.unlink(missing_ok=True)
            return None, False
        return tmp_path, True

    def _run_worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                job = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if job is None:
                self._queue.task_done()
                break

            self._interrupt_event.clear()
            mp3_path, should_delete = self._resolve_audio_file(job)
            if mp3_path is None:
                self._queue.task_done()
                continue

            if self._interrupt_event.is_set():
                if should_delete:
                    mp3_path.unlink(missing_ok=True)
                self._queue.task_done()
                continue

            self._is_speaking.set()
            try:
                if sys.platform == "win32":
                    self._play_windows_mci(mp3_path)
                else:
                    self._play_posix(mp3_path)
            finally:
                self._is_speaking.clear()
                if should_delete:
                    mp3_path.unlink(missing_ok=True)
                self._queue.task_done()

    def _play_windows_mci(self, mp3_path: Path) -> None:
        """Toca MP3 via winmm.dll MCI nativo do Windows (thread dedicada, 0 deps, barge-in rápido)."""
        mci = ctypes.windll.winmm.mciSendStringW
        alias = f"jarvis_{int(time.monotonic() * 1000) % 100000}"
        buf = ctypes.create_unicode_buffer(128)
        vol = int(max(0.0, min(1.0, self.config.voice_volume)) * 1000)
        safe_path = str(mp3_path.resolve()).replace('"', "")

        if mci(f'open "{safe_path}" type mpegvideo alias {alias}', None, 0, None) != 0:
            return
        try:
            mci(f"setaudio {alias} volume to {vol}", None, 0, None)
            if mci(f"play {alias}", None, 0, None) != 0:
                return
            while not self._interrupt_event.is_set() and not self._stop_event.is_set():
                mci(f"status {alias} mode", buf, len(buf), None)
                if buf.value.strip().lower() != "playing":
                    break
                time.sleep(0.04)
            mci(f"stop {alias}", None, 0, None)
        finally:
            mci(f"close {alias}", None, 0, None)

    def _play_posix(self, mp3_path: Path) -> None:
        """Fallback leve para Linux/macOS (testes fora do Windows)."""
        cmd: list[str] | None = None
        if sys.platform == "darwin" and shutil.which("afplay"):
            cmd = ["afplay", "-v", str(self.config.voice_volume), str(mp3_path)]
        elif shutil.which("ffplay"):
            vol = int(self.config.voice_volume * 100)
            cmd = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-volume", str(vol), str(mp3_path)]
        elif shutil.which("mpg123"):
            cmd = ["mpg123", "-q", str(mp3_path)]

        if cmd is None:
            return

        with self._subproc_lock:
            self._current_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            while self._current_proc.poll() is None:
                if self._interrupt_event.is_set() or self._stop_event.is_set():
                    self._current_proc.terminate()
                    break
                time.sleep(0.04)
        finally:
            with self._subproc_lock:
                self._current_proc = None
