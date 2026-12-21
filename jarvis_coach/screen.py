"""Captura passiva e ultraleve da tela em 720p nativo + 2 quadros temporais para wave.

Otimizada para PCs fracos (sem GPU dedicada, Windows 11, 720p):
- Mantém resolução nativa até 1280x720 (qualidade 76, ~70-95 KB) para deixar minions e barras
  de vida bem nítidos na leitura de wave (puxar vs freezar).
- Suporta captura de 2 quadros com ~2,2s de intervalo (`capture_wave_pair`) para a IA enxergar
  a direção real do movimento da wave (avançando vs voltando).
- Suporta `capture_minimap_image()` recortando só o quadradinho do minimapa (~1 ms no mss)
  para o rastreador local de ganks a 2 FPS.
"""

from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageStat

from .window_focus import get_lol_window_rect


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


def crop_minimap_image(img: Image.Image, minimap_side: str = "right", minimap_ratio: float = 0.22) -> Image.Image:
    """Recorta o quadrado do minimapa no canto inferior direito ou esquerdo."""
    rgb = img.convert("RGB")
    src_w, src_h = rgb.size
    side_px = max(64, min(src_w, src_h, int(src_h * minimap_ratio)))
    top = max(0, src_h - side_px)
    if minimap_side == "left":
        left, right = 0, side_px
    else:
        left, right = max(0, src_w - side_px), src_w
    return rgb.crop((left, top, right, src_h))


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
) -> ScreenCapture:
    """Recorta o minimapa e compacta a lane em 720p nítido (+ quadro anterior opcional)."""
    rgb = img.convert("RGB")
    src_w, src_h = rgb.size

    lane_bytes = encode_lane_jpeg(rgb, max_width=lane_max_width, quality=lane_quality)

    minimap_crop = crop_minimap_image(rgb, minimap_side=minimap_side, minimap_ratio=minimap_ratio)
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
    if len(monitors) == 1:
        m = monitors[0]
        return {
            "left": int(m["left"]),
            "top": int(m["top"]),
            "width": int(m["width"]),
            "height": int(m["height"]),
        }

    singles = monitors[1:]
    if monitor_index <= 1:
        for m in singles:
            if int(m.get("left", -1)) == 0 and int(m.get("top", -1)) == 0:
                return {
                    "left": int(m["left"]),
                    "top": int(m["top"]),
                    "width": int(m["width"]),
                    "height": int(m["height"]),
                }
        m = singles[0]
        return {
            "left": int(m["left"]),
            "top": int(m["top"]),
            "width": int(m["width"]),
            "height": int(m["height"]),
        }

    idx = min(monitor_index, len(monitors) - 1)
    m = monitors[idx]
    return {
        "left": int(m["left"]),
        "top": int(m["top"]),
        "width": int(m["width"]),
        "height": int(m["height"]),
    }


class ScreenCapturer:
    """Wrapper ultraleve em cima do `mss` com auto-trava na janela do LoL (multi-monitor seguro)."""

    def __init__(
        self,
        monitor_index: int = 1,
        minimap_side: str = "right",
        minimap_ratio: float = 0.22,
        lane_max_width: int = 1280,
    ):
        self.monitor_index = monitor_index
        self.minimap_side = minimap_side
        self.minimap_ratio = minimap_ratio
        self.lane_max_width = lane_max_width
        self._tls = threading.local()
        self._handles_lock = threading.Lock()
        self._handles: list[Any] = []
        self._cached_lol_rect: tuple[int, int, int, int] | None = None
        self._cached_lol_rect_ts: float = 0.0

    def _get_lol_rect_cached(self) -> tuple[int, int, int, int] | None:
        now = time.monotonic()
        if (now - self._cached_lol_rect_ts) >= 1.5:
            self._cached_lol_rect = get_lol_window_rect()
            self._cached_lol_rect_ts = now
        return self._cached_lol_rect

    def _get_sct(self) -> Any | None:
        sct = getattr(self._tls, "sct", None)
        if sct is not None:
            return sct
        try:
            import mss
        except ImportError:
            return None
        try:
            sct = mss.mss()
            self._tls.sct = sct
            with self._handles_lock:
                self._handles.append(sct)
            return sct
        except Exception:
            return None

    def _reset_thread_sct(self) -> None:
        sct = getattr(self._tls, "sct", None)
        if sct is not None:
            self._tls.sct = None
            try:
                sct.close()
            except Exception:
                pass
            with self._handles_lock:
                try:
                    self._handles.remove(sct)
                except ValueError:
                    pass

    def close(self) -> None:
        """Libera todos os handles GDI do `mss` criados pelas threads."""
        with self._handles_lock:
            handles = list(self._handles)
            self._handles.clear()
        self._tls.sct = None
        for sct in handles:
            try:
                sct.close()
            except Exception:
                pass

    def describe_capture_target(self) -> list[str]:
        """Retorna linhas de diagnóstico listando monitores detectados e o alvo escolhido."""
        lines: list[str] = []
        sct = self._get_sct()
        if sct is None:
            return ["[AVISO] mss indisponível neste ambiente."]
        monitors = list(sct.monitors)
        for i, m in enumerate(monitors[1:], start=1):
            is_primary = int(m.get("left", -1)) == 0 and int(m.get("top", -1)) == 0
            tag = " [PRINCIPAL]" if is_primary else ""
            lines.append(
                f"  Monitor {i}: {m['width']}x{m['height']} em ({m['left']}, {m['top']}){tag}"
            )
        lol_rect = get_lol_window_rect()
        region = select_target_region(monitors, monitor_index=self.monitor_index, lol_rect=lol_rect)
        if lol_rect is not None and region is not None:
            lines.append(
                f"  Alvo ativo: Janela do LoL detectada automaticamente "
                f"({region['width']}x{region['height']} em {region['left']},{region['top']})"
            )
        elif region is not None:
            lines.append(
                f"  Alvo ativo: Monitor Principal/Configurado "
                f"({region['width']}x{region['height']} em {region['left']},{region['top']}) "
                f"— quando o LoL abrir, a captura trava automaticamente na janela do jogo."
            )
        return lines

    def _resolve_region(self, sct: Any) -> dict[str, int] | None:
        lol_rect = self._get_lol_rect_cached()
        return select_target_region(list(sct.monitors), monitor_index=self.monitor_index, lol_rect=lol_rect)

    def _grab_full_image(self) -> Image.Image | None:
        for _attempt in range(2):
            sct = self._get_sct()
            if sct is None:
                return None
            try:
                region = self._resolve_region(sct)
                if region is None:
                    return None
                raw = sct.grab(region)
                return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            except Exception:
                self._reset_thread_sct()
        return None

    def capture_minimap_image(self) -> Image.Image | None:
        """Captura APENAS a região do minimapa (~1 ms no Windows) para o rastreador a 2 FPS."""
        for _attempt in range(2):
            sct = self._get_sct()
            if sct is None:
                return None
            try:
                mon = self._resolve_region(sct)
                if mon is None:
                    return None
                w = int(mon["width"])
                h = int(mon["height"])
                side_px = max(64, min(w, h, int(h * self.minimap_ratio)))
                left = int(mon["left"]) if self.minimap_side == "left" else int(mon["left"]) + max(0, w - side_px)
                top = int(mon["top"]) + max(0, h - side_px)
                region = {"left": left, "top": top, "width": side_px, "height": side_px}
                raw = sct.grab(region)
                return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            except Exception:
                self._reset_thread_sct()
        return None

    def capture(self) -> ScreenCapture | None:
        """Captura 1 quadro nítido em 720p + minimapa ampliado."""
        img = self._grab_full_image()
        if img is None:
            return None
        return crop_and_encode(
            img,
            minimap_side=self.minimap_side,
            minimap_ratio=self.minimap_ratio,
            lane_max_width=self.lane_max_width,
        )

    def capture_wave_pair(self, gap_s: float = 2.2) -> ScreenCapture | None:
        """Captura 2 quadros espaçados por `gap_s` para revelar a direção real da wave."""
        img_a = self._grab_full_image()
        if img_a is None:
            return None
        time.sleep(max(0.5, gap_s))
        img_b = self._grab_full_image()
        if img_b is None:
            return crop_and_encode(
                img_a,
                minimap_side=self.minimap_side,
                minimap_ratio=self.minimap_ratio,
                lane_max_width=self.lane_max_width,
            )
        return crop_and_encode(
            img_b,
            minimap_side=self.minimap_side,
            minimap_ratio=self.minimap_ratio,
            lane_max_width=self.lane_max_width,
            prev_img=img_a,
            frame_gap_s=gap_s,
        )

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
