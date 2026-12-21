"""Captura passiva e ultraleve da tela para visão da wave e do minimapa.

Otimizada para PCs fracos (sem GPU dedicada, 720p):
- Captura apenas sob demanda (a cada ~35s ou no Push-to-Talk), nunca vídeo contínuo.
- Gera 2 JPEGs minúsculos em memória:
  1. Tela redimensionada (máx. 854x480, ~30-45 KB) para ler wave, torres e barras de vida.
  2. Recorte ampliado do minimapa (288x288, ~18 KB) para o Gemini enxergar ícones com clareza.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image


@dataclass(frozen=True)
class ScreenCapture:
    lane_jpeg: bytes
    minimap_jpeg: bytes
    src_width: int
    src_height: int


def crop_and_encode(
    img: Image.Image,
    minimap_side: str = "right",
    minimap_ratio: float = 0.22,
    lane_max_width: int = 854,
    minimap_output_size: int = 288,
    lane_quality: int = 65,
    minimap_quality: int = 80,
) -> ScreenCapture:
    """Recorta o minimapa e compacta ambos os frames em JPEG na memória."""
    rgb = img.convert("RGB")
    src_w, src_h = rgb.size

    # 1. Visão geral da lane (mantém proporção, leve para envio rápido)
    if src_w > lane_max_width:
        scale = lane_max_width / float(src_w)
        lane_img = rgb.resize((lane_max_width, max(1, int(src_h * scale))), Image.Resampling.BILINEAR)
    else:
        lane_img = rgb

    lane_buf = io.BytesIO()
    lane_img.save(lane_buf, format="JPEG", quality=lane_quality, optimize=True)

    # 2. Recorte quadrado do minimapa no canto inferior (direito por padrão)
    side_px = max(64, min(src_w, src_h, int(src_h * minimap_ratio)))
    top = max(0, src_h - side_px)
    if minimap_side == "left":
        left = 0
        right = side_px
    else:
        left = max(0, src_w - side_px)
        right = src_w

    minimap_crop = rgb.crop((left, top, right, src_h))
    if minimap_crop.size != (minimap_output_size, minimap_output_size):
        minimap_crop = minimap_crop.resize(
            (minimap_output_size, minimap_output_size),
            Image.Resampling.BILINEAR,
        )

    minimap_buf = io.BytesIO()
    minimap_crop.save(minimap_buf, format="JPEG", quality=minimap_quality, optimize=True)

    return ScreenCapture(
        lane_jpeg=lane_buf.getvalue(),
        minimap_jpeg=minimap_buf.getvalue(),
        src_width=src_w,
        src_height=src_h,
    )


class ScreenCapturer:
    """Wrapper leve em cima do `mss` para captura sob demanda sem tocar no processo do LoL."""

    def __init__(
        self,
        monitor_index: int = 1,
        minimap_side: str = "right",
        minimap_ratio: float = 0.22,
    ):
        self.monitor_index = monitor_index
        self.minimap_side = minimap_side
        self.minimap_ratio = minimap_ratio

    def capture(self) -> ScreenCapture | None:
        """Captura a tela atual e retorna os JPEGs compactados, ou None em caso de erro."""
        try:
            import mss
        except ImportError:
            return None

        try:
            with mss.mss() as sct:
                monitors = sct.monitors
                idx = self.monitor_index if self.monitor_index < len(monitors) else 1
                raw = sct.grab(monitors[idx])
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                return crop_and_encode(
                    img,
                    minimap_side=self.minimap_side,
                    minimap_ratio=self.minimap_ratio,
                )
        except Exception:
            return None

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
