"""Testes unitários da captura leve 720p nativa, 2 quadros temporais e recorte do minimapa."""

from __future__ import annotations

import io
import unittest

from PIL import Image, ImageDraw

from jarvis_coach.screen import ScreenCapturer, compute_motion_score, crop_and_encode, select_target_region


class TestScreenCapture(unittest.TestCase):
    def _make_720p_frame(self, shift_x: int = 0) -> Image.Image:
        """Cria um quadro sintético 1280x720 com cantos coloridos distintos e objeto móvel."""
        img = Image.new("RGB", (1280, 720), color=(30, 40, 50))
        dr = ImageDraw.Draw(img)
        # Canto inferior direito (minimapa padrão) em verde vivo
        dr.rectangle([1100, 540, 1279, 719], fill=(20, 220, 40))
        # Canto inferior esquerdo (minimapa invertido) em azul vivo
        dr.rectangle([0, 540, 179, 719], fill=(30, 60, 230))
        # Objeto móvel na lane para testar motion_score
        dr.rectangle([500 + shift_x, 280, 720 + shift_x, 420], fill=(210, 80, 60))
        return img

    def test_native_720p_and_right_minimap_crop(self) -> None:
        cap = crop_and_encode(self._make_720p_frame(), minimap_side="right", minimap_ratio=0.22)
        self.assertEqual((cap.src_width, cap.src_height), (1280, 720))

        lane = Image.open(io.BytesIO(cap.lane_jpeg))
        self.assertEqual(lane.size, (1280, 720))

        mini = Image.open(io.BytesIO(cap.minimap_jpeg))
        self.assertEqual(mini.size, (288, 288))
        r, g, b = mini.getpixel((144, 144))
        self.assertGreater(g, 180)
        self.assertLess(r, 80)

        self.assertIsNone(cap.prev_lane_jpeg)
        self.assertLess(len(cap.lane_jpeg), 50_000)
        self.assertLess(len(cap.minimap_jpeg), 25_000)

    def test_left_minimap_crop(self) -> None:
        cap = crop_and_encode(self._make_720p_frame(), minimap_side="left", minimap_ratio=0.22)
        mini = Image.open(io.BytesIO(cap.minimap_jpeg))
        r, g, b = mini.getpixel((144, 144))
        self.assertGreater(b, 180)
        self.assertLess(g, 100)

    def test_two_frame_temporal_capture_and_motion_score(self) -> None:
        f1 = self._make_720p_frame(shift_x=0)
        f2_static = self._make_720p_frame(shift_x=0)
        f2_moving = self._make_720p_frame(shift_x=180)

        self.assertAlmostEqual(compute_motion_score(f1, f2_static), 0.0, places=3)
        self.assertGreater(compute_motion_score(f1, f2_moving), 2.0)

        cap_pair = crop_and_encode(f2_moving, prev_img=f1, frame_gap_s=2.2)
        self.assertIsNotNone(cap_pair.prev_lane_jpeg)
        self.assertAlmostEqual(cap_pair.frame_gap_s, 2.2)
        self.assertGreater(cap_pair.motion_score, 2.0)
        prev_im = Image.open(io.BytesIO(cap_pair.prev_lane_jpeg or b""))
        self.assertEqual(prev_im.size[0], 960)

    def test_dual_monitor_select_target_region(self) -> None:
        # Setup clássico com Monitor 2 à esquerda (X negativo) listado antes do Principal (0, 0)
        monitors = [
            {"left": -1920, "top": 0, "width": 3200, "height": 1080},  # monitors[0]: desktop combinado (NUNCA usar!)
            {"left": -1920, "top": 0, "width": 1920, "height": 1080},  # monitors[1]: monitor secundário
            {"left": 0, "top": 0, "width": 1280, "height": 720},       # monitors[2]: monitor PRINCIPAL
        ]

        # Sem LoL aberto -> prioriza automaticamente o Monitor Principal (0, 0)
        reg_primary = select_target_region(monitors, monitor_index=1, lol_rect=None)
        self.assertEqual(reg_primary, {"left": 0, "top": 0, "width": 1280, "height": 720})

        # LoL aberto em janela/sem moldura no Monitor Principal -> trava na janela exata
        reg_lol_main = select_target_region(monitors, monitor_index=1, lol_rect=(0, 0, 1280, 720))
        self.assertEqual(reg_lol_main, {"left": 0, "top": 0, "width": 1280, "height": 720})

        # LoL aberto no Monitor 2 (X negativo) -> acompanha a janela automaticamente!
        reg_lol_sec = select_target_region(monitors, monitor_index=1, lol_rect=(-1920, 0, -640, 720))
        self.assertEqual(reg_lol_sec, {"left": -1920, "top": 0, "width": 1280, "height": 720})

        # Janela minimizada do Windows (-32000) -> ignora e cai limpo para o Monitor Principal
        reg_minimized = select_target_region(monitors, monitor_index=1, lol_rect=(-32000, -32000, -31840, -31972))
        self.assertEqual(reg_minimized, {"left": 0, "top": 0, "width": 1280, "height": 720})

    def test_capturer_close_is_safe_without_handles(self) -> None:
        sc = ScreenCapturer()
        sc.close()


if __name__ == "__main__":
    unittest.main()
