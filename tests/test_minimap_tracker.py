"""Testes rigorosos do rastreador local do minimapa a 2 FPS (multi-escala, gank duplo, falsos positivos e latência)."""

from __future__ import annotations

import math
import sys
import time
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).parent))

from match5 import match  # noqa: E402

from jarvis_coach.live_api import parse_allgamedata  # noqa: E402
from jarvis_coach.minimap_tracker import MinimapTracker, classify_sr_zone, find_ally_rings, split_camera  # noqa: E402
from jarvis_coach.simulator import _build_payload  # noqa: E402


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
    r_ring: int = 13,
) -> None:
    dr = ImageDraw.Draw(mini)
    dr.ellipse([cx - r_ring, cy - r_ring, cx + r_ring, cy + r_ring], fill=(228, 61, 50))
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

        for size in (130, 180, 240):  # o ícone cresce junto com o minimapa
            mini = self._base_minimap()
            _paste_enemy_ring(mini, lee_icon, 58, 58)  # rio superior (~0.32, 0.32)
            mini = mini.resize((size, size), Image.Resampling.LANCZOS)
            dets = tracker.detect_frame(mini, {"Lee Sin", "Yasuo"}, my_team="ORDER")
            self.assertEqual([d.champion for d in dets], ["Lee Sin"], f"Falha no minimapa de {size} px")
            self.assertEqual(dets[0].zone, "RIO_SUPERIOR")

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
        _paste_enemy_ring(mini, lee_icon, 110, 124)
        _paste_enemy_ring(mini, naut_icon, 132, 124)

        dets = tracker.detect_frame(mini, {"Lee Sin", "Nautilus"}, my_team="ORDER")
        found = {d.champion for d in dets}
        self.assertEqual(found, {"Lee Sin", "Nautilus"})

    def _paste_ally(self, mini: Image.Image, icon: Image.Image, cx: int, cy: int) -> None:
        """Como na tela real: retrato com um anel azul de 1 px, raio 12 num mapa de 162."""
        ImageDraw.Draw(mini).ellipse([cx - 13, cy - 13, cx + 13, cy + 13], fill=(80, 160, 227))
        small = icon.resize((23, 23), Image.Resampling.BILINEAR)
        mask = Image.new("L", (23, 23), 0)
        ImageDraw.Draw(mask).ellipse([0, 0, 22, 22], fill=255)
        mini.paste(small, (cx - 11, cy - 11), mask)

    def test_player_and_allies_are_located(self) -> None:
        tracker = self._tracker()
        me = _make_portrait((150, 40, 60), (235, 210, 190), (40, 40, 70))
        garen = _make_portrait((60, 90, 40), (230, 200, 90), (120, 70, 30))
        tracker.register_ally_icon("Irelia", me)
        tracker.register_ally_icon("Garen", garen)
        snap = match(1200.0)
        mini = self._base_minimap()
        ImageDraw.Draw(mini).line([(20, 20), (160, 160)], fill=(30, 80, 95), width=16)  # rio: azul escuro, não é aliado
        self._paste_ally(mini, me, 90, 90)
        self._paste_ally(mini, garen, 20, 70)
        _paste_enemy_ring(mini, self.LEE, 104, 92)
        for t in (1200.0, 1200.5, 1201.0):
            tracker.update(mini, snap, now_s=t)
        view = tracker.view(1201.5)
        self.assertEqual(view.my_zone, "MID_LANE")
        self.assertEqual(view.allies["Garen"][0], "TOP_LANE")
        self.assertEqual(view.enemies_near_me, ("Lee Sin",))
        text = tracker.format_map_memory(1201.5)
        self.assertIn("O JOGADOR está em: Mid", text)
        self.assertIn("Garen em Top", text)
        self.assertEqual(tracker.view(1210.0).my_zone, "")  # posição velha não vale como atual

    def _with_camera(self, mini: Image.Image, cx: int, cy: int) -> None:
        w, h = round(0.29 * mini.width / 2), round(0.17 * mini.height / 2)
        ImageDraw.Draw(mini).rectangle([cx - w, cy - h, cx + w, cy + h], outline=(255, 255, 255), width=2)

    def test_camera_line_over_the_portrait_does_not_hide_the_champion(self) -> None:
        for dy in (0, 5, 12, 18):
            mini = self._base_minimap()
            _paste_enemy_ring(mini, self.LEE, 90, 90)
            self._with_camera(mini, 80, 90 + dy)
            dets = self._tracker().detect_frame(split_camera(mini)[0], {"Lee Sin", "Yasuo"})
            self.assertEqual([d.champion for d in dets], ["Lee Sin"], dy)
        _, center = split_camera(mini)
        self.assertAlmostEqual(center[0], 80 / 180, delta=0.02)
        self.assertAlmostEqual(center[1], 108 / 180, delta=0.02)
        self.assertIsNone(split_camera(self._base_minimap())[1])

    def test_player_covered_by_an_enemy_is_found_by_the_camera(self) -> None:
        tracker = self._tracker()
        me = _make_portrait((150, 40, 60), (235, 210, 190), (40, 40, 70))
        tracker.register_ally_icon("Irelia", me)
        tracker.register_ally_icon("Garen", _make_portrait((60, 90, 40), (230, 200, 90), (120, 70, 30)))
        mini = self._base_minimap()
        self._paste_ally(mini, me, 90, 96)
        _paste_enemy_ring(mini, self.LEE, 92, 85)
        self._with_camera(mini, 92, 90)
        for t in (1200.0, 1201.5, 1203.0):
            tracker.update(mini, match(1200.0), now_s=t)
        view = tracker.view(1203.0)
        self.assertEqual(view.my_zone, "MID_LANE")
        self.assertEqual(view.enemies_near_me, ("Lee Sin",))

    def test_towers_never_teach_a_wrong_champion_size(self) -> None:
        """Partida real: uma torre lida como Sett na base deixou o rastreador cego por 30 minutos."""
        tracker = self._tracker()
        for i in range(12):
            mini = self._base_minimap()
            for x, y in ((160, 20), (130, 12), (164, 50), (136, 42)):
                ImageDraw.Draw(mini).rectangle([x - 6, y - 6, x + 6, y + 6], outline=(200, 40, 40), width=2)
            tracker.update(mini, self._snap(20.0 + i), now_s=20.0 + i)
        self.assertEqual(tracker.sightings(40.0), {})
        self._walk(tracker, (0.32, 0.32), (0.32, 0.32), 2)
        self.assertIn("Lee Sin", tracker.sightings(303.0))

    def test_map_without_champions_has_no_allies(self) -> None:
        self.assertEqual(find_ally_rings(self._base_minimap()), [])

    # ------------------------------------------------------------------
    # Direção do movimento e alertas
    # ------------------------------------------------------------------
    LEE = _make_portrait((35, 75, 165), (225, 180, 125), (210, 35, 35))
    YASUO = _make_portrait((25, 45, 95), (210, 220, 240), (60, 140, 220))

    def _tracker(self) -> MinimapTracker:
        tracker = MinimapTracker()
        tracker.register_enemy_icon("Lee Sin", self.LEE)
        tracker.register_enemy_icon("Yasuo", self.YASUO)
        return tracker

    def _snap(self, t: float, **player_changes):
        payload = _build_payload(t, 4, 600, 700, 800, 25, (0, 0, 0))
        for champ, changes in player_changes.items():
            for p in payload["allPlayers"]:
                if p["championName"].replace(" ", "") == champ:
                    p.update(changes)
        snap = parse_allgamedata(payload)
        assert snap is not None
        return snap

    def _walk(self, tracker, start, end, seconds, t0=300.0, icon=None, can_alert=lambda _p: True, **changes):
        """Anda em linha reta a 2 FPS; o snapshot só é renovado a cada 1,5s, como no jogo."""
        alerts = []
        frames = int(seconds * 2) + 1
        for i in range(frames):
            k = i / max(1, frames - 1)
            mini = self._base_minimap()
            x = start[0] + (end[0] - start[0]) * k
            y = start[1] + (end[1] - start[1]) * k
            _paste_enemy_ring(mini, icon or self.LEE, round(x * 180), round(y * 180))
            now = t0 + i * 0.5
            snap = self._snap(t0 + (i // 3) * 1.5, **changes)
            alerts += tracker.update(mini, snap, now_s=now, can_alert=can_alert)
        return alerts

    def test_jungler_standing_in_river_is_not_called_as_coming(self) -> None:
        tracker = self._tracker()
        self.assertEqual(self._walk(tracker, (0.32, 0.32), (0.32, 0.32), 20), [])
        mem = tracker.format_map_memory(320.0)
        self.assertIn("Lee Sin: Rio Superior", mem)
        self.assertNotIn("indo pro Mid", mem)

    def test_jungler_walking_to_mid_alerts_once_with_right_side(self) -> None:
        tracker = self._tracker()
        alerts = self._walk(tracker, (0.27, 0.27), (0.44, 0.44), 6)
        self.assertEqual([a.priority for a in alerts], ["alta"])
        self.assertIn("vindo pro Mid pelo lado de cima", alerts[0].message)
        self.assertIn("lado de baixo", alerts[0].message)

        alerts = self._walk(self._tracker(), (0.73, 0.73), (0.56, 0.56), 6)
        self.assertIn("pelo lado de baixo", alerts[0].message)

    def test_jungler_walking_away_from_mid_does_not_alert(self) -> None:
        tracker = self._tracker()
        self.assertEqual(self._walk(tracker, (0.42, 0.42), (0.27, 0.27), 6), [])
        self.assertIn("se afastando do Mid", tracker.format_map_memory(306.0))

    def test_jungler_between_own_camps_does_not_alert(self) -> None:
        paths = {
            "krugs-red": ((0.44, 0.18), (0.48, 0.26)),
            "red-raptors": ((0.48, 0.26), (0.53, 0.35)),
            "gromp-blue": ((0.85, 0.57), (0.77, 0.50)),
            "blue-lobos": ((0.77, 0.50), (0.74, 0.42)),
        }
        for name, (start, end) in paths.items():
            with self.subTest(name):
                alerts = self._walk(self._tracker(), start, end, math.dist(start, end) / 0.03)
                self.assertEqual([a.message for a in alerts if a.priority == "alta"], [])

    def test_never_says_mid_is_free_unless_opponent_is_dead(self) -> None:
        alerts = self._walk(self._tracker(), (0.92, 0.75), (0.92, 0.70), 5)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].priority, "normal")
        self.assertIn("no Bot", alerts[0].message)
        self.assertNotIn("livre", alerts[0].message.lower())

        dead = {"isDead": True, "respawnTimer": 15.0}
        alerts = self._walk(self._tracker(), (0.92, 0.75), (0.92, 0.70), 5, Yasuo=dead)
        self.assertIn("Mid livre", alerts[0].message)

    def test_lane_opponent_in_mid_never_alerts(self) -> None:
        self.assertEqual(self._walk(self._tracker(), (0.58, 0.42), (0.50, 0.50), 8, icon=self.YASUO), [])

    def test_no_lane_alerts_after_laning_phase(self) -> None:
        self.assertEqual(self._walk(self._tracker(), (0.27, 0.27), (0.44, 0.44), 6, t0=1800.0), [])

    def test_blocked_alert_does_not_waste_cooldown(self) -> None:
        tracker = self._tracker()
        self.assertEqual(self._walk(tracker, (0.27, 0.27), (0.37, 0.37), 3.5, can_alert=lambda _p: False), [])
        self.assertEqual(len(self._walk(tracker, (0.38, 0.38), (0.44, 0.44), 2.0, t0=304.0)), 1)

    def test_short_gap_keeps_track_and_dead_enemy_leaves_memory(self) -> None:
        tracker = self._tracker()
        self._walk(tracker, (0.30, 0.30), (0.34, 0.34), 1.5, can_alert=lambda _p: False)
        tracker.update(self._base_minimap(), self._snap(301.5), now_s=302.0)  # sumiu 1 quadro
        # Só 1 quadro depois do sumiço já basta: o caminho anterior continuou valendo
        self.assertEqual(len(self._walk(tracker, (0.37, 0.37), (0.37, 0.37), 0.0, t0=302.5)), 1)

        dead = {"isDead": True, "respawnTimer": 12.0}
        tracker.update(self._base_minimap(), self._snap(306.0, LeeSin=dead), now_s=306.0)
        self.assertNotIn("Lee Sin", tracker.format_map_memory(306.0))

    def test_unknown_champion_and_red_ping_are_not_forced_into_a_name(self) -> None:
        tracker = self._tracker()
        stranger = _make_portrait((150, 120, 30), (60, 30, 90), (240, 240, 120))
        mini = self._base_minimap()
        _paste_enemy_ring(mini, stranger, 58, 58)
        ImageDraw.Draw(mini).ellipse([106, 106, 132, 132], outline=(228, 61, 50), width=2)
        self.assertEqual(tracker.detect_frame(mini, {"Lee Sin", "Yasuo"}), [])

    def test_champion_touching_minion_wave_keeps_right_position(self) -> None:
        tracker = self._tracker()
        mini = self._base_minimap()
        for i in range(6):
            x, y = 97 + 3 * i, 83 - 3 * i
            ImageDraw.Draw(mini).ellipse([x - 1, y - 1, x + 2, y + 2], fill=(230, 35, 35))
        _paste_enemy_ring(mini, self.YASUO, 90, 90)
        dets = tracker.detect_frame(mini, {"Lee Sin", "Yasuo"})
        self.assertEqual([d.champion for d in dets], ["Yasuo"])
        self.assertEqual(dets[0].zone, "MID_LANE")
        self.assertAlmostEqual(dets[0].nx, 0.5, delta=0.03)

    def test_sr_zones_and_latency_budget(self) -> None:
        self.assertEqual(classify_sr_zone(0.50, 0.50, "ORDER"), "MID_LANE")
        self.assertEqual(classify_sr_zone(0.32, 0.32, "ORDER"), "RIO_SUPERIOR")
        self.assertEqual(classify_sr_zone(0.68, 0.68, "ORDER"), "RIO_INFERIOR")
        self.assertEqual(classify_sr_zone(0.10, 0.12, "ORDER"), "TOP_LANE")
        self.assertEqual(classify_sr_zone(0.88, 0.90, "ORDER"), "BOT_LANE")
        self.assertEqual(classify_sr_zone(0.10, 0.92, "ORDER"), "BASE_ALIADA")
        self.assertEqual(classify_sr_zone(0.10, 0.92, "CHAOS"), "BASE_INIMIGA")
        # Gromp de cada lado é selva, não lane; torres dos inibidores laterais são base
        self.assertEqual(classify_sr_zone(0.86, 0.57, "ORDER"), "SELVA_BOT_INIMIGA")
        self.assertEqual(classify_sr_zone(0.15, 0.44, "ORDER"), "SELVA_TOP_ALIADA")
        self.assertEqual(classify_sr_zone(0.71, 0.09, "ORDER"), "BASE_INIMIGA")

        lee_icon = _make_portrait((35, 75, 165), (225, 180, 125), (210, 35, 35))
        tracker = MinimapTracker()
        tracker.register_enemy_icon("Lee Sin", lee_icon)
        mini = self._base_minimap()
        _paste_enemy_ring(mini, lee_icon, 58, 58)

        t0 = time.perf_counter()
        for _ in range(20):
            tracker.detect_frame(mini, {"Lee Sin"})
        avg_ms = (time.perf_counter() - t0) * 1000.0 / 20.0
        self.assertLess(avg_ms, 8.0, f"Rastreador lento demais para 2 FPS em PC fraco: {avg_ms:.2f} ms")


if __name__ == "__main__":
    unittest.main()
