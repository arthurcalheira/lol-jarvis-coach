"""Testes unitários da captura leve 720p nativa, 2 quadros temporais e recorte do minimapa."""

from __future__ import annotations

import io
import random
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from PIL import Image, ImageDraw

from jarvis_coach.dxgi_capture import DxgiGrabber
from jarvis_coach.minimap_calibration import SEARCH_RATIO, MinimapCalibrator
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
        sc.close()
        self.assertIsNone(sc.capture())

    def test_many_analysis_threads_share_one_mss_handle(self) -> None:
        """Cada objeto do mss segura uma tela inteira na RAM: criar um por análise esgotava PCs de 4 GB."""
        fake = _FakeMss()
        with _patched_mss(fake):
            sc = ScreenCapturer()
            threads = [threading.Thread(target=sc.capture) for _ in range(30)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(fake.created, 1)
            sc.close()
            deadline = time.monotonic() + 2.0
            while fake.closed == 0 and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(fake.closed, 1)

    def test_black_screen_switches_to_dxgi_and_reports_when_both_fail(self) -> None:
        with _patched_mss(_FakeMss(color=(0, 0, 0))):
            dxgi = _FakeDxgi(Image.new("RGB", (1280, 720), (90, 80, 70)))
            sc = ScreenCapturer(dxgi=dxgi)
            # Uma imagem preta isolada (tela de carregamento) não carrega o DXGI
            self.assertIsNone(sc.capture())
            self.assertIn("preta", sc.last_problem)
            self.assertEqual(dxgi.calls, 0)
            sc.capture()
            sc.capture()
            self.assertIsNotNone(sc.capture())
            self.assertEqual(sc.active_backend, "dxgi")
            self.assertEqual(sc.last_problem, "")
            sc.close()

            sc = ScreenCapturer(backend="dxgi", dxgi=_FakeDxgi(None))
            self.assertIsNone(sc.capture())
            self.assertIn("dxgi", sc.last_problem)
            sc.close()

    def test_dxgi_grabber_converts_region_and_never_blocks_caller(self) -> None:
        class _Frame:
            shape = (100, 200, 3)

            def tobytes(self) -> bytes:
                return bytes((10, 20, 30)) * (100 * 200)

        class _Camera:
            width, height = 1280, 720

            def __init__(self, left: int) -> None:
                desc = SimpleNamespace(DesktopCoordinates=SimpleNamespace(left=left, top=0))
                self._output = SimpleNamespace(desc=desc)
                self.regions: list[tuple[int, int, int, int]] = []
                self.released = False

            def grab(self, region):
                self.regions.append(region)
                # Logo depois de abrir, a Desktop Duplication costuma devolver None
                return None if len(self.regions) == 1 else _Frame()

            def release(self) -> None:
                self.released = True

        main, second = _Camera(0), _Camera(1280)

        def _factory(device_idx=0, output_idx=0):
            if device_idx or output_idx > 1:
                raise IndexError
            return second if output_idx else main

        grabber = DxgiGrabber(camera_factory=_factory)
        img = grabber.grab({"left": 1380, "top": 50, "width": 200, "height": 100})
        assert img is not None
        self.assertEqual(img.size, (200, 100))
        self.assertEqual(img.getpixel((5, 5)), (10, 20, 30))
        self.assertEqual(second.regions[0], (100, 50, 300, 150))
        self.assertTrue(main.released)
        grabber.close()

        release = threading.Event()
        stuck = _Camera(0)
        stuck.grab = lambda region: release.wait(5)  # type: ignore[method-assign]
        slow = DxgiGrabber(timeout_s=0.05, camera_factory=lambda **_kw: stuck)
        region = {"left": 0, "top": 0, "width": 10, "height": 10}
        t0 = time.monotonic()
        self.assertIsNone(slow.grab(region))
        self.assertIsNone(slow.grab(region))  # não empilha pedidos atrás do que travou
        self.assertLess(time.monotonic() - t0, 0.5)
        release.set()
        slow.close()


class TestMinimapCalibration(unittest.TestCase):
    def test_finds_minimap_size_and_margin(self) -> None:
        rnd = random.Random(7)
        world = Image.new("RGB", (512, 512), (40, 60, 45))
        dr = ImageDraw.Draw(world)
        for _ in range(60):
            x, y, w, h = rnd.randrange(480), rnd.randrange(480), rnd.randrange(20, 90), rnd.randrange(20, 90)
            dr.rectangle([x, y, x + w, y + h], fill=tuple(rnd.randrange(20, 200) for _ in range(3)))
        calibrator = MinimapCalibrator(world)

        side_px = int(720 * SEARCH_RATIO)
        for ratio, margin in ((0.18, 0.0), (0.25, 0.01), (0.31, 0.0)):
            corner = Image.effect_noise((side_px, side_px), 60).convert("RGB")
            size, gap = round(720 * ratio), round(720 * margin)
            corner.paste(world.resize((size, size)), (side_px - size - gap, side_px - size - gap))
            found = calibrator.locate(corner, "right")
            assert found is not None
            score, box = found
            self.assertGreater(score, 0.6)
            self.assertAlmostEqual(box.ratio, ratio, delta=0.006)
            self.assertAlmostEqual(box.margin, margin, delta=0.005)

        nothing = calibrator.locate(Image.effect_noise((side_px, side_px), 60).convert("RGB"), "right")
        self.assertTrue(nothing is None or nothing[0] < 0.35)


class _FakeMss:
    def __init__(self, color=(60, 70, 80)) -> None:
        self.color = color
        self.created = 0
        self.closed = 0
        self.monitors = [{"left": 0, "top": 0, "width": 1280, "height": 720}] * 2

    def mss(self):
        self.created += 1
        return self

    def grab(self, region):
        size = (region["width"], region["height"])
        r, g, b = self.color
        return SimpleNamespace(size=size, bgra=bytes((b, g, r, 0)) * (size[0] * size[1]))

    def close(self) -> None:
        self.closed += 1


def _patched_mss(fake: _FakeMss):
    return mock.patch.dict(sys.modules, {"mss": SimpleNamespace(mss=fake.mss)})


class _FakeDxgi:
    available = True
    last_error = "sem quadro"

    def __init__(self, image) -> None:
        self.image = image
        self.calls = 0

    def grab(self, _region):
        self.calls += 1
        return self.image

    def close(self) -> None:
        pass


if __name__ == "__main__":
    unittest.main()
