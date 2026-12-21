"""Descobre sozinho o tamanho e o lado do minimapa na tela do jogador.

O LoL deixa mudar a escala do minimapa. Se o recorte não bater com o tamanho real, tudo desloca: um
inimigo parado no meio do Mid parece estar no rio. Aqui a imagem oficial do mapa (Data Dragon) é
comparada com o canto da tela em vários tamanhos, e o que melhor encaixa vence.

Roda poucas vezes por partida (dezenas de ms cada). Na dúvida devolve None e vale o MINIMAP_RATIO.
"""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image, ImageChops, ImageFilter

from .minimap_tracker import cosine_ncc, normalize_vector

MIN_CALIBRATION_SCORE = 0.42  # sem minimapa na tela o encaixe fica abaixo de ~0,15; com ele, acima de ~0,6
SEARCH_RATIO = 0.42  # canto da tela analisado, em fração da altura
MIN_RATIO, MAX_RATIO = 0.13, 0.40
_SIZE = 40


@dataclass(frozen=True)
class MinimapBox:
    """Posição do minimapa: tamanho e margem em fração da altura da tela."""

    ratio: float
    margin: float = 0.0
    side: str = "right"

    def pixels(self, width: int, height: int) -> tuple[int, int, int]:
        """(left, top, tamanho) em pixels dentro da área do jogo."""
        size = max(64, min(width, height, int(round(height * self.ratio))))
        gap = int(round(height * self.margin))
        left = gap if self.side == "left" else width - size - gap
        return max(0, left), max(0, height - size - gap), size


def _signature(img: Image.Image, box: tuple[float, float, float, float] | None = None) -> tuple[float, ...] | None:
    """Relevo local do mapa (paredes x caminhos), sem depender do brilho nem da névoa de guerra."""
    small = img.resize((_SIZE, _SIZE), Image.Resampling.BOX if box is None else Image.Resampling.BILINEAR, box=box)
    blurred = small.filter(ImageFilter.GaussianBlur(4))
    local = ImageChops.subtract(small, blurred, scale=1.0, offset=128)
    return normalize_vector(tuple(local.tobytes()))


class MinimapCalibrator:
    def __init__(self, map_image: Image.Image) -> None:
        flat = Image.new("RGB", map_image.size, (0, 0, 0))
        rgba = map_image.convert("RGBA")
        flat.paste(rgba, mask=rgba.getchannel("A"))
        self._reference = _signature(flat.convert("L"))

    def _score(self, gray: Image.Image, left: float, top: float, size: float) -> float:
        if left < 0 or top < 0 or left + size > gray.width or top + size > gray.height:
            return -1.0
        vec = _signature(gray, (left, top, left + size, top + size))
        return -1.0 if vec is None or self._reference is None else cosine_ncc(vec, self._reference)

    def locate(self, corner: Image.Image, side: str) -> tuple[float, MinimapBox] | None:
        """Melhor encaixe em um canto quadrado da tela (lado = SEARCH_RATIO da altura)."""
        gray = corner.convert("L")
        height = gray.height / SEARCH_RATIO
        best: tuple[float, float, float] = (-1.0, 0.0, 0.0)

        def _try(ratio: float, margin: float) -> None:
            nonlocal best
            if not MIN_RATIO <= ratio <= MAX_RATIO or margin < 0:
                return
            size, gap = ratio * height, margin * height
            left = gap if side == "left" else gray.width - size - gap
            score = self._score(gray, left, gray.height - size - gap, size)
            if score > best[0]:
                best = (score, ratio, margin)

        for step in range(int((MAX_RATIO - MIN_RATIO) / 0.01) + 1):
            for margin in (0.0, 0.007, 0.014, 0.021):
                _try(MIN_RATIO + step * 0.01, margin)
        _, ratio, margin = best
        for d_ratio in (-0.0075, -0.005, -0.0025, 0.0, 0.0025, 0.005, 0.0075):
            for d_margin in (-0.0035, 0.0, 0.0035):
                _try(ratio + d_ratio, margin + d_margin)
        score, ratio, margin = best
        return None if score <= 0 else (score, MinimapBox(ratio=ratio, margin=max(0.0, margin), side=side))
