"""Testes rigorosos do rastreador local do minimapa a 2 FPS (multi-escala, gank duplo, falsos positivos e latência)."""

from __future__ import annotations

import time
import unittest

from PIL import Image, ImageDraw

from jarvis_coach.live_api import parse_allgamedata
from jarvis_coach.minimap_tracker import MinimapTracker, classify_sr_zone
from jarvis_coach.simulator import _build_payload


def _make_portrait(base_rgb: tuple[int, int, int], accent_rgb: tuple[int, int, int], stripe_rgb: tuple[int, int, int]) -> Image.Image:
    im = Image.new("RGB", (32, 32), base_rgb)
    dr = ImageDraw.Draw(im)
    dr.ellipse([5, 4, 27, 27], fill=accent_rgb)
    dr.rectangle([7, 12, 25, 17], fill=stripe_rgb)
    return im


def _paste_enemy_ring(
    mini: Image.Image,
    icon: Image.Image,
    cx: int,
    cy: int,
    r_ring: int,
) -> None:
    dr = ImageDraw.Draw(mini)
    dr.ellipse([cx - r_ring, cy - r_ring, cx + r_ring, cy + r_ring], fill=(235, 32, 32))
    inner_d = max(6, int(round((r_ring - 2) * 2)))
    small = icon.resize((inner_d, inner_d), Image.Resampling.BILINEAR)
    mask = Image.new("L", (inner_d, inner_d), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, inner_d - 1, inner_d - 1], fill=255)
    mini.paste(small, (cx - inner_d // 2, cy - inner_d // 2), mask)


class TestMinimapTracker(unittest.TestCase):
    def _base_minimap(self) -> Image.Image:
        mini = Image.new("RGB", (180, 180), (24, 36, 28))
        dr = ImageDraw.Draw(mini)
        # 12 minions vermelhos sólidos (não devem disparar falso positivo!)
        for mx, my in [
            (20, 155), (26, 150), (32, 145), (86, 94), (90, 90), (94, 86),
            (140, 40), (146, 34), (150, 145), (155, 140), (45, 22), (51, 22),
        ]:
            dr.ellipse([mx - 1, my - 1, mx + 1, my + 1], fill=(230, 35, 35))
        # 2 torres vermelhas sólidas (100% preenchidas -> devem ser rejeitadas!)
        dr.rectangle([120, 52, 127, 61], fill=(225, 30, 30))
        dr.rectangle([152, 118, 159, 127], fill=(225, 30, 30))
        return mini

    def test_all_hud_scales_and_red_accented_champion(self) -> None:
        # Retrato com faixa vermelha (tipo Lee Sin / Zed / Katarina)
        lee_icon = _make_portrait((35, 75, 165), (225, 180, 125), (210, 35, 35))
        yasuo_icon = _make_portrait((25, 45, 95), (210, 220, 240), (60, 140, 220))

        tracker = MinimapTracker()
        self.assertTrue(tracker.register_enemy_icon("Lee Sin", lee_icon))
        self.assertTrue(tracker.register_enemy_icon("Yasuo", yasuo_icon))

        for r_ring in (6, 7, 9, 11, 13):
            mini = self._base_minimap()
            # Rio superior (~0.32, 0.32)
            _paste_enemy_ring(mini, lee_icon, 58, 58, r_ring=r_ring)
            dets = tracker.detect_frame(mini, {"Lee Sin", "Yasuo"}, my_team="ORDER")
            self.assertEqual(len(dets), 1, f"Falha na escala r_ring={r_ring}: {dets}")
            self.assertEqual(dets[0].champion, "Lee Sin")
            self.assertEqual(dets[0].zone, "RIO_SUPERIOR")
            self.assertGreaterEqual(dets[0].similarity, 0.65)

    def test_zero_false_positives_on_minions_and_turrets_only(self) -> None:
        lee_icon = _make_portrait((35, 75, 165), (225, 180, 125), (210, 35, 35))
        tracker = MinimapTracker()
        tracker.register_enemy_icon("Lee Sin", lee_icon)
        dets = tracker.detect_frame(self._base_minimap(), {"Lee Sin"}, my_team="ORDER")
        self.assertEqual(dets, [])

    def test_double_gank_touching_rings_split(self) -> None:
        lee_icon = _make_portrait((35, 75, 165), (225, 180, 125), (210, 35, 35))
        naut_icon = _make_portrait((30, 95, 70), (205, 175, 85), (45, 150, 110))

        tracker = MinimapTracker()
        tracker.register_enemy_icon("Lee Sin", lee_icon)
        tracker.register_enemy_icon("Nautilus", naut_icon)

        mini = self._base_minimap()
        # Dois inimigos colados horizontalmente no rio inferior (anéis se tocando)
        _paste_enemy_ring(mini, lee_icon, 114, 124, r_ring=9)
        _paste_enemy_ring(mini, naut_icon, 130, 124, r_ring=9)

        dets = tracker.detect_frame(mini, {"Lee Sin", "Nautilus"}, my_team="ORDER")
        found = {d.champion for d in dets}
        self.assertEqual(found, {"Lee Sin", "Nautilus"})

    def test_temporal_confirmation_tactical_alert_cooldown_and_memory(self) -> None:
        lee_icon = _make_portrait((35, 75, 165), (225, 180, 125), (210, 35, 35))
        tracker = MinimapTracker(confirm_frames=2, alert_cooldown_s=35.0)
        tracker.register_enemy_icon("Lee Sin", lee_icon)

        mini = self._base_minimap()
        _paste_enemy_ring(mini, lee_icon, 58, 58, r_ring=9)  # RIO_SUPERIOR

        snap1 = parse_allgamedata(_build_payload(200.0, 4, 600, 700, 800, 25, (0, 0, 0)))
        snap2 = parse_allgamedata(_build_payload(200.5, 4, 600, 700, 800, 25, (0, 0, 0)))
        snap3 = parse_allgamedata(_build_payload(202.0, 4, 600, 700, 800, 25, (0, 0, 0)))
        assert snap1 and snap2 and snap3

        # 1º quadro: ainda não confirmado
        self.assertEqual(tracker.update(mini, snap1), [])
        # 2º quadro consecutivo: confirma e dispara alerta urgente de gank!
        alerts2 = tracker.update(mini, snap2)
        self.assertEqual(len(alerts2), 1)
        self.assertEqual(alerts2[0].champion, "Lee Sin")
        self.assertEqual(alerts2[0].priority, "alta")
        self.assertIn("baixo", alerts2[0].message.lower())

        # 3º quadro logo em seguida: bloqueado por cooldown (sem spam)
        self.assertEqual(tracker.update(mini, snap3), [])
        mem = tracker.format_map_memory(210.0)
        self.assertIn("Lee Sin", mem)
        self.assertIn("Rio Superior", mem)

    def test_sr_zones_and_latency_budget(self) -> None:
        self.assertEqual(classify_sr_zone(0.50, 0.50, "ORDER"), "MID_LANE")
        self.assertEqual(classify_sr_zone(0.32, 0.32, "ORDER"), "RIO_SUPERIOR")
        self.assertEqual(classify_sr_zone(0.68, 0.68, "ORDER"), "RIO_INFERIOR")
        self.assertEqual(classify_sr_zone(0.10, 0.12, "ORDER"), "TOP_LANE")
        self.assertEqual(classify_sr_zone(0.88, 0.90, "ORDER"), "BOT_LANE")
        self.assertEqual(classify_sr_zone(0.10, 0.92, "ORDER"), "BASE_ALIADA")
        self.assertEqual(classify_sr_zone(0.10, 0.92, "CHAOS"), "BASE_INIMIGA")

        lee_icon = _make_portrait((35, 75, 165), (225, 180, 125), (210, 35, 35))
        tracker = MinimapTracker()
        tracker.register_enemy_icon("Lee Sin", lee_icon)
        mini = self._base_minimap()
        _paste_enemy_ring(mini, lee_icon, 58, 58, r_ring=9)

        t0 = time.perf_counter()
        for _ in range(20):
            tracker.detect_frame(mini, {"Lee Sin"})
        avg_ms = (time.perf_counter() - t0) * 1000.0 / 20.0
        self.assertLess(avg_ms, 8.0, f"Rastreador lento demais para 2 FPS em PC fraco: {avg_ms:.2f} ms")


if __name__ == "__main__":
    unittest.main()
