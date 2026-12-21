"""Captura via Desktop Duplication (DXGI) para o LoL em Tela Cheia exclusiva.

O `mss` usa GDI, que enxerga uma tela preta (ou congelada) quando o jogo está em tela cheia
exclusiva. A Desktop Duplication é a API oficial do Windows para gravar a tela, continua passiva
(não toca no processo do jogo) e só copia a região pedida.

Tudo roda em UMA thread própria porque o `dxcam`, ao perder acesso à tela (Alt-Tab, troca de
resolução), fica tentando de novo em loop: quem chama nunca pode travar junto.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from typing import Any

from PIL import Image

Region = dict[str, int]


class _Request:
    def __init__(self, region: Region) -> None:
        self.region = region
        self.done = threading.Event()
        self.image: Image.Image | None = None


class DxgiGrabber:
    """Pega uma região da tela pela Desktop Duplication, com tempo máximo de espera."""

    def __init__(self, timeout_s: float = 1.5, camera_factory: Any | None = None) -> None:
        self.timeout_s = timeout_s
        self.last_error = ""
        self._camera_factory = camera_factory
        self._lock = threading.Lock()
        self._queue: queue.Queue[_Request | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._pending: _Request | None = None
        self._unavailable = camera_factory is None and sys.platform != "win32"
        self._retry_after = 0.0
        self._camera: Any | None = None
        self._origin = (0, 0)

    @property
    def available(self) -> bool:
        return not self._unavailable

    def grab(self, region: Region) -> Image.Image | None:
        with self._lock:
            if self._unavailable or time.monotonic() < self._retry_after:
                return None
            # Um pedido anterior ainda preso (tela em transição): não empilha outro.
            if self._pending is not None and not self._pending.done.is_set():
                return None
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="jarvis-dxgi", daemon=True)
                self._thread.start()
            req = _Request(region)
            self._pending = req
            self._queue.put(req)
        if not req.done.wait(self.timeout_s):
            self.last_error = "tempo esgotado (tela em transição)"
            return None
        return req.image

    def close(self) -> None:
        self._queue.put(None)
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    # ------------------------------------------------------------------
    # Daqui para baixo, só a thread dedicada executa
    # ------------------------------------------------------------------
    def _run(self) -> None:
        while True:
            req = self._queue.get()
            if req is None:
                self._release_camera()
                return
            try:
                req.image = self._grab_in_worker(req.region)
            except ImportError as exc:
                self._unavailable = True
                self.last_error = f"dxcam não instalado ({exc})"
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._retry_after = time.monotonic() + 5.0
                self._release_camera()
            finally:
                req.done.set()

    def _grab_in_worker(self, region: Region) -> Image.Image | None:
        rel = self._relative_region(region)
        if rel is None:
            self._open_camera(region)
            rel = self._relative_region(region)
            if rel is None:
                self.last_error = "monitor do jogo não encontrado"
                return None
        assert self._camera is not None
        # O jogo redesenha o tempo todo; se nada novo chegou ainda, espera poucos milissegundos.
        for _ in range(6):
            frame = self._camera.grab(region=rel)
            if frame is not None:
                height, width = int(frame.shape[0]), int(frame.shape[1])
                self.last_error = ""
                return Image.frombytes("RGB", (width, height), frame.tobytes())
            time.sleep(0.015)
        self.last_error = "nenhum quadro novo"
        return None

    def _relative_region(self, region: Region) -> tuple[int, int, int, int] | None:
        """Converte coordenadas da área de trabalho para coordenadas do monitor aberto."""
        if self._camera is None:
            return None
        left = region["left"] - self._origin[0]
        top = region["top"] - self._origin[1]
        right = left + region["width"]
        bottom = top + region["height"]
        if left < 0 or top < 0 or right > int(self._camera.width) or bottom > int(self._camera.height):
            return None
        return (left, top, right, bottom)

    def _open_camera(self, region: Region) -> None:
        self._release_camera()
        factory = self._camera_factory
        if factory is None:
            import dxcam

            def factory(**kwargs: Any) -> Any:
                # "numpy" usa o módulo já compilado do dxcam e dispensa o OpenCV.
                return dxcam.create(output_color="RGB", processor_backend="numpy", **kwargs)

        # Primeiro o monitor principal; só depois procura nos outros.
        candidates: list[dict[str, int]] = [{}]
        candidates += [{"device_idx": d, "output_idx": o} for d in range(2) for o in range(3)]
        for kwargs in candidates:
            try:
                camera = factory(**kwargs)
            except (IndexError, RuntimeError):  # placa/monitor inexistente ou placa sem tela principal
                continue
            self._camera = camera
            self._origin = _camera_origin(camera)
            if self._relative_region(region) is not None:
                return
            self._release_camera()

    def _release_camera(self) -> None:
        camera, self._camera = self._camera, None
        if camera is not None:
            try:
                camera.release()
            except Exception:
                pass


def _camera_origin(camera: Any) -> tuple[int, int]:
    """Posição do monitor na área de trabalho (o dxcam não expõe isso publicamente)."""
    try:
        coords = camera._output.desc.DesktopCoordinates
        return int(coords.left), int(coords.top)
    except AttributeError:
        return 0, 0
