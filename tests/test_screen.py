"""Testes unitários da captura leve 720p e recorte do minimapa."""

from __future__ import annotations

import io
import unittest

from PIL import Image

from jarvis_coach.screen import crop_and_encode


class TestScreenCapture(unittest.TestCase):
    def _make_720p_frame(self) -> Image.Image:
        """Cria um quadro sintético 1280x720 com cantos coloridos distintos."""
        img = Image.new("RGB", (1280, 720), color=(30, 40, 50))
        # Canto inferior direito (minimapa padrão) em verde vivo
        for x in range(1100, 1280):
            for y in range(540, 720):
                img.putpixel((x, y), (20, 220, 40))
        # Canto inferior esquerdo (minimapa invertido) em azul vivo
        for x in range(0, 180):
            for y in range(540, 720):
                img.putpixel((x, y), (30, 60, 230))
        return img

    def test_720p_resize_and_right_minimap_crop(self) -> None:
        cap = crop_and_encode(self._make_720p_frame(), minimap_side="right", minimap_ratio=0.22)
        self.assertEqual((cap.src_width, cap.src_height), (1280, 720))

        lane = Image.open(io.BytesIO(cap.lane_jpeg))
        self.assertEqual(lane.size, (854, 480))

        mini = Image.open(io.BytesIO(cap.minimap_jpeg))
        self.assertEqual(mini.size, (288, 288))
        # Centro do recorte direito deve ser predominantemente verde
        r, g, b = mini.getpixel((144, 144))
        self.assertGreater(g, 180)
        self.assertLess(r, 80)

        # JPEGs devem ser extremamente leves para internet e tokens
        self.assertLess(len(cap.lane_jpeg), 30_000)
        self.assertLess(len(cap.minimap_jpeg), 20_000)

    def test_left_minimap_crop(self) -> None:
        cap = crop_and_encode(self._make_720p_frame(), minimap_side="left", minimap_ratio=0.22)
        mini = Image.open(io.BytesIO(cap.minimap_jpeg))
        r, g, b = mini.getpixel((144, 144))
        self.assertGreater(b, 180)
        self.assertLess(g, 100)


if __name__ == "__main__":
    unittest.main()
