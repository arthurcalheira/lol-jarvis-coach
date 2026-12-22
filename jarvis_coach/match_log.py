"""Log completo de cada partida em logs/partidas/*_log.txt.

O console fica atrás do jogo e some ao fechar. Este arquivo mostra o que o Jarvis sabia, o que falou,
quanto demorou e por que ficou calado: é por ele que se descobre a causa de uma call ruim.
"""

from __future__ import annotations

import datetime
import threading
from collections import deque
from pathlib import Path
from typing import TextIO

KEEP_FILES = 20


class MatchLog:
    def __init__(self, folder: Path, enabled: bool = True, secrets: tuple[str, ...] = ()) -> None:
        self.folder = folder
        self.enabled = enabled
        self._secrets = tuple(s.strip() for s in secrets if len(s.strip()) >= 8)
        self._lock = threading.Lock()
        self._file: TextIO | None = None
        self._path: Path | None = None
        self._before: deque[str] = deque(maxlen=60)  # o que aconteceu antes da partida abrir (conexão etc.)

    def write(self, tag: str, message: str) -> None:
        if not self.enabled:
            return
        text = message
        for secret in self._secrets:
            text = text.replace(secret, "***")
        line = f"[{datetime.datetime.now():%H:%M:%S}] [{tag}] {text}\n"
        with self._lock:
            if self._file is None:
                self._before.append(line)
                return
            try:
                self._file.write(line)
                self._file.flush()
            except (OSError, ValueError):
                self._file = None  # disco cheio não pode derrubar o coach

    def open(self, champion: str) -> Path | None:
        self.close()
        if not self.enabled:
            return None
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            for old in sorted(self.folder.glob("*_log.txt"))[: -(KEEP_FILES - 1)]:
                for extra in self.folder.glob(old.name.replace("_log.txt", "_minimapa_*.png")):
                    extra.unlink(missing_ok=True)
                old.unlink(missing_ok=True)
            path = self.folder / f"{datetime.datetime.now():%Y-%m-%d_%H-%M-%S}_{champion or 'Partida'}_log.txt"
            handle = path.open("w", encoding="utf-8")
        except OSError:
            return None
        with self._lock:
            handle.writelines(self._before)
            self._before.clear()
            self._file, self._path = handle, path
        return path

    def sibling(self, suffix: str) -> Path | None:
        """Caminho de outro arquivo da mesma partida (`..._minimapa_1.png`)."""
        with self._lock:
            path = self._path if self._file is not None else None
        return path.with_name(path.name.replace("_log.txt", f"_{suffix}")) if path is not None else None

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                try:
                    self._file.close()
                except OSError:
                    pass
                self._file = None
