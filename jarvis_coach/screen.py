"""Captura passiva e ultraleve da tela em 720p nativo + 2 quadros temporais para wave.

Otimizada para PCs fracos (sem GPU dedicada, Windows 11, 720p):
- Mantém resolução nativa até 1280x720 (qualidade 76, ~70-95 KB) para deixar minions e barras
  de vida bem nítidos na leitura de wave (puxar vs freezar).
- Suporta captura de 2 quadros com ~2,2s de intervalo (`capture_wave_pair`) para a IA enxergar
  a direção real do movimento da wave (avançando vs voltando).
- `capture_minimap_image()` copia só o quadradinho do minimapa para o rastreador local a 2 FPS.
- Janela/sem borda usa GDI (`mss`). Em Tela Cheia exclusiva o GDI só enxerga preto, então entra a
  Desktop Duplication do Windows (`dxgi_capture`), carregada apenas nesse caso.
- Toda captura passa por UMA thread: cada objeto do `mss` segura uma imagem inteira na memória, e
  criar um por análise esgotava a RAM de PCs com 4 GB ao longo da partida.
"""

from __future__ import annotations

import io
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageStat

from .dxgi_capture import DxgiGrabber
from .minimap_calibration import SEARCH_RATIO, MinimapBox
from .window_focus import get_lol_window_rect, is_exclusive_fullscreen


@dataclass(frozen=True)
class ScreenCapture:
    lane_jpeg: bytes
    minimap_jpeg: bytes
    src_width: int
    src_height: int
    prev_lane_jpeg: bytes | None = None
    frame_gap_s: float = 0.0
    motion_score: float = 100.0


def compute_motion_score(img_a: Image.Image, img_b: Image.Image) -> float:
    """Mede diferença visual média (0..255) entre dois quadros em ~0,2 ms (detecta tela parada)."""
    thumb_a = img_a.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
    thumb_b = img_b.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
    diff = ImageChops.difference(thumb_a, thumb_b)
    return float(ImageStat.Stat(diff).mean[0])


def encode_lane_jpeg(img: Image.Image, max_width: int = 1280, quality: int = 76) -> bytes:
    """Compacta a tela inteira preservando 720p nativo (sem borrar minions)."""
    rgb = img.convert("RGB")
    src_w, src_h = rgb.size
    if src_w > max_width:
        scale = max_width / float(src_w)
        rgb = rgb.resize((max_width, max(1, int(src_h * scale))), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def looks_black(img: Image.Image) -> bool:
    """True se a captura veio toda preta (sinal de tela cheia que o método não enxerga)."""
    sample = img.resize((32, 18), Image.Resampling.NEAREST).convert("L")
    return int(sample.getextrema()[1]) <= 6


def crop_minimap_image(
    img: Image.Image, minimap_side: str = "right", minimap_ratio: float = 0.22, margin: float = 0.0
) -> Image.Image:
    """Recorta o quadrado do minimapa no canto inferior direito ou esquerdo."""
    left, top, size = MinimapBox(minimap_ratio, margin, minimap_side).pixels(*img.size)
    return img.convert("RGB").crop((left, top, left + size, top + size))


def crop_and_encode(
    img: Image.Image,
    minimap_side: str = "right",
    minimap_ratio: float = 0.22,
    lane_max_width: int = 1280,
    minimap_output_size: int = 288,
    lane_quality: int = 76,
    minimap_quality: int = 82,
    prev_img: Image.Image | None = None,
    frame_gap_s: float = 0.0,
    minimap_margin: float = 0.0,
) -> ScreenCapture:
    """Recorta o minimapa e compacta a lane em 720p nítido (+ quadro anterior opcional)."""
    rgb = img.convert("RGB")
    src_w, src_h = rgb.size

    lane_bytes = encode_lane_jpeg(rgb, max_width=lane_max_width, quality=lane_quality)

    minimap_crop = crop_minimap_image(rgb, minimap_side, minimap_ratio, minimap_margin)
    if minimap_crop.size != (minimap_output_size, minimap_output_size):
        minimap_crop = minimap_crop.resize(
            (minimap_output_size, minimap_output_size),
            Image.Resampling.BILINEAR,
        )
    minimap_buf = io.BytesIO()
    minimap_crop.save(minimap_buf, format="JPEG", quality=minimap_quality)

    prev_bytes: bytes | None = None
    motion = 100.0
    if prev_img is not None:
        motion = compute_motion_score(prev_img, rgb)
        # Quadro anterior levemente mais leve (~50 KB) para economizar upload/tokens
        prev_bytes = encode_lane_jpeg(prev_img, max_width=min(960, lane_max_width), quality=68)

    return ScreenCapture(
        lane_jpeg=lane_bytes,
        minimap_jpeg=minimap_buf.getvalue(),
        src_width=src_w,
        src_height=src_h,
        prev_lane_jpeg=prev_bytes,
        frame_gap_s=frame_gap_s if prev_img is not None else 0.0,
        motion_score=motion,
    )


def select_target_region(
    monitors: list[dict[str, int]],
    monitor_index: int = 1,
    lol_rect: tuple[int, int, int, int] | None = None,
) -> dict[str, int] | None:
    """Escolhe a região exata de captura sem misturar 2 monitores.

    Prioridade:
    1. Área útil da janela do LoL (`lol_rect`), esteja ela no monitor 1 ou 2 (mesmo com X negativo).
    2. Monitor Principal do Windows (`left == 0` e `top == 0`) quando `monitor_index <= 1`.
    3. Monitor escolhido manualmente (`MONITOR_INDEX`), nunca `monitors[0]` (desktop combinado).
    """
    if lol_rect is not None:
        left, top, right, bottom = lol_rect
        w = int(right) - int(left)
        h = int(bottom) - int(top)
        if w >= 640 and h >= 480 and left > -20000 and top > -20000:
            return {"left": int(left), "top": int(top), "width": w, "height": h}

    if not monitors:
        return None
    singles = monitors[1:] or monitors
    if monitor_index <= 1:
        primary = [m for m in singles if int(m.get("left", -1)) == 0 and int(m.get("top", -1)) == 0]
        chosen = (primary or singles)[0]
    else:
        chosen = monitors[min(monitor_index, len(monitors) - 1)]
    return {key: int(chosen[key]) for key in ("left", "top", "width", "height")}


class ScreenCapturer:
    """Captura a janela do LoL (multi-monitor seguro) escolhendo sozinha entre GDI e DXGI."""

    def __init__(
        self,
        monitor_index: int = 1,
        minimap_side: str = "right",
        minimap_ratio: float = 0.22,
        lane_max_width: int = 1280,
        backend: str = "auto",
        dxgi: DxgiGrabber | None = None,
    ):
        self.monitor_index = monitor_index
        self.minimap_box = MinimapBox(ratio=minimap_ratio, side=minimap_side)
        self.lane_max_width = lane_max_width
        self.backend = backend if backend in {"auto", "mss", "dxgi"} else "auto"
        self.active_backend = ""  # último método que entregou imagem ("mss" ou "dxgi")
        self.last_problem = ""  # motivo da última captura sem imagem (vazio = tudo certo)
        self._dxgi = dxgi or DxgiGrabber()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jarvis-captura")
        self._sct: Any | None = None  # usado só dentro da thread de captura
        self._prefer_dxgi_until = 0.0
        self._black_streak = 0
        self._cached_window: tuple[tuple[int, int, int, int] | None, bool] = (None, False)
        self._cached_window_ts: float = 0.0
        self._closed = False

    def set_minimap_box(self, box: MinimapBox) -> None:
        self.minimap_box = box

    def _window_state(self) -> tuple[tuple[int, int, int, int] | None, bool]:
        """(área da janela do LoL, está em tela cheia exclusiva?) com cache de 1,5s."""
        now = time.monotonic()
        if (now - self._cached_window_ts) >= 1.5:
            self._cached_window = (get_lol_window_rect(), is_exclusive_fullscreen())
            self._cached_window_ts = now
        return self._cached_window

    def _get_sct(self) -> Any | None:
        if self._sct is None:
            try:
                import mss

                self._sct = mss.mss()
            except Exception as exc:
                self.last_problem = f"mss indisponível ({exc})"
        return self._sct

    def _reset_sct(self) -> None:
        sct, self._sct = self._sct, None
        if sct is not None:
            try:
                sct.close()
            except Exception:
                pass

    def close(self) -> None:
        """Libera os recursos de captura."""
        if self._closed:
            return
        self._closed = True
        try:
            self._executor.submit(self._reset_sct)
        except RuntimeError:
            pass
        self._executor.shutdown(wait=False)
        self._dxgi.close()

    def describe_capture_target(self) -> list[str]:
        """Retorna linhas de diagnóstico listando monitores detectados e o alvo escolhido."""
        return self._on_capture_thread(self._describe_target) or ["[AVISO] Captura indisponível neste ambiente."]

    def _describe_target(self) -> list[str]:
        sct = self._get_sct()
        if sct is None:
            return [f"[AVISO] {self.last_problem}"]
        lines: list[str] = []
        monitors = list(sct.monitors)
        for i, m in enumerate(monitors[1:], start=1):
            is_primary = int(m.get("left", -1)) == 0 and int(m.get("top", -1)) == 0
            tag = " [PRINCIPAL]" if is_primary else ""
            lines.append(f"  Monitor {i}: {m['width']}x{m['height']} em ({m['left']}, {m['top']}){tag}")
        lol_rect, fullscreen = self._window_state()
        region = select_target_region(monitors, monitor_index=self.monitor_index, lol_rect=lol_rect)
        if region is not None:
            what = "Janela do LoL" if lol_rect is not None else "Monitor (o LoL ainda não está aberto)"
            lines.append(
                f"  Alvo ativo: {what} ({region['width']}x{region['height']} em {region['left']},{region['top']})"
            )
        lines.append(f"  Tela cheia exclusiva: {'SIM' if fullscreen else 'não'}")
        return lines

    def _on_capture_thread(self, fn: Any, *args: Any) -> Any:
        if self._closed:
            return None
        try:
            return self._executor.submit(fn, *args).result(timeout=5.0)
        except Exception as exc:
            self.last_problem = f"{type(exc).__name__}: {exc}"
            return None

    def _game_region(self) -> dict[str, int] | None:
        lol_rect, _ = self._window_state()
        if lol_rect is not None:
            return select_target_region([], lol_rect=lol_rect)
        sct = self._get_sct()
        return None if sct is None else select_target_region(list(sct.monitors), monitor_index=self.monitor_index)

    def _grab_mss(self, region: dict[str, int]) -> Image.Image | None:
        for _attempt in range(2):
            sct = self._get_sct()
            if sct is None:
                return None
            try:
                raw = sct.grab(region)
                return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            except Exception as exc:
                self.last_problem = f"mss: {exc}"
                self._reset_sct()
        return None

    def _grab_region(self, region: dict[str, int]) -> Image.Image | None:
        """Tenta o método certo para o modo de tela atual e troca se a imagem vier preta."""
        fullscreen = self._window_state()[1]
        dxgi_first = self.backend == "dxgi" or (
            self.backend == "auto" and (fullscreen or time.monotonic() < self._prefer_dxgi_until)
        )
        if dxgi_first:
            order = ["dxgi", "mss"]
        elif self.backend == "auto" and self._black_streak >= 3:
            # Só insiste no DXGI (que ocupa mais RAM) depois de algumas imagens pretas seguidas:
            # uma sozinha pode ser só a tela de carregamento.
            order = ["mss", "dxgi"]
        else:
            order = ["mss"]
        problems: list[str] = []
        for name in order:
            if name == "dxgi" and not self._dxgi.available:
                problems.append(f"dxgi: {self._dxgi.last_error or 'só existe no Windows'}")
                continue
            img = self._dxgi.grab(region) if name == "dxgi" else self._grab_mss(region)
            if img is None:
                problems.append(f"dxgi: {self._dxgi.last_error}" if name == "dxgi" else self.last_problem or "mss falhou")
            elif looks_black(img):
                problems.append(f"{name}: imagem preta")
                self._black_streak += 1
            else:
                self._black_streak = 0
                self.active_backend = name
                self.last_problem = ""
                if name == "dxgi" and self.backend == "auto":
                    self._prefer_dxgi_until = time.monotonic() + 30.0
                return img
        self.last_problem = "; ".join(problems)
        return None

    def _grab_full(self) -> Image.Image | None:
        region = self._game_region()
        return None if region is None else self._grab_region(region)

    def _grab_part(self, left: int, top: int, size: int, region: dict[str, int]) -> Image.Image | None:
        return self._grab_region(
            {"left": region["left"] + left, "top": region["top"] + top, "width": size, "height": size}
        )

    def _grab_minimap(self) -> Image.Image | None:
        region = self._game_region()
        if region is None:
            return None
        return self._grab_part(*self.minimap_box.pixels(region["width"], region["height"]), region)

    def _grab_corner(self, side: str) -> Image.Image | None:
        region = self._game_region()
        if region is None:
            return None
        size = min(region["width"], int(region["height"] * SEARCH_RATIO))
        left = 0 if side == "left" else region["width"] - size
        return self._grab_part(left, region["height"] - size, size, region)

    def _grab_full_image(self) -> Image.Image | None:
        return self._on_capture_thread(self._grab_full)

    def capture_minimap_image(self) -> Image.Image | None:
        """Captura APENAS a região do minimapa para o rastreador a 2 FPS."""
        return self._on_capture_thread(self._grab_minimap)

    def capture_corner(self, side: str) -> Image.Image | None:
        """Canto inferior da tela, com folga, para descobrir o tamanho real do minimapa."""
        return self._on_capture_thread(self._grab_corner, side)

    def _encode(self, img: Image.Image, prev_img: Image.Image | None = None, gap_s: float = 0.0) -> ScreenCapture:
        return crop_and_encode(
            img,
            minimap_side=self.minimap_box.side,
            minimap_ratio=self.minimap_box.ratio,
            minimap_margin=self.minimap_box.margin,
            lane_max_width=self.lane_max_width,
            prev_img=prev_img,
            frame_gap_s=gap_s,
        )

    def capture(self) -> ScreenCapture | None:
        """Captura 1 quadro nítido em 720p + minimapa ampliado."""
        img = self._grab_full_image()
        return None if img is None else self._encode(img)

    def capture_wave_pair(self, gap_s: float = 2.2) -> ScreenCapture | None:
        """Captura 2 quadros espaçados por `gap_s` para revelar a direção real da wave."""
        img_a = self._grab_full_image()
        if img_a is None:
            return None
        time.sleep(max(0.5, gap_s))
        img_b = self._grab_full_image()
        return self._encode(img_a) if img_b is None else self._encode(img_b, prev_img=img_a, gap_s=gap_s)

    def save_debug_images(self, output_dir: Path | str = ".") -> tuple[Path, Path] | None:
        """Salva debug_lane.jpg e debug_minimap.jpg para conferir enquadramento em 720p."""
        cap = self.capture()
        if cap is None:
            return None
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        lane_path = out / "debug_lane.jpg"
        minimap_path = out / "debug_minimap.jpg"
        lane_path.write_bytes(cap.lane_jpeg)
        minimap_path.write_bytes(cap.minimap_jpeg)
        return lane_path, minimap_path
