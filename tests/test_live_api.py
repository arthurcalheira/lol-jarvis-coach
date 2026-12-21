"""Testes unitários do parser da Riot Live Client Data API."""

from __future__ import annotations

import unittest

from jarvis_coach.live_api import format_clock, parse_allgamedata
from jarvis_coach.simulator import _build_payload


class TestLiveAPI(unittest.TestCase):
    def test_format_clock(self) -> None:
        self.assertEqual(format_clock(0), "00:00")
        self.assertEqual(format_clock(65.9), "01:05")
        self.assertEqual(format_clock(1205), "20:05")
        self.assertEqual(format_clock(-10), "00:00")

    def test_parse_standard_mid_match(self) -> None:
        payload = _build_payload(
            game_time_s=420.0,
            my_level=7,
            my_gold=1450.0,
            my_hp=700.0,
            my_max_hp=1000.0,
            my_cs=56,
            my_kda=(2, 1, 1),
        )
        snap = parse_allgamedata(payload, preferred_role="MID")
        self.assertIsNotNone(snap)
        assert snap is not None

        self.assertEqual(snap.clock, "07:00")
        self.assertEqual(snap.me.champion, "Ahri")
        self.assertEqual(snap.me.position, "MID")
        self.assertEqual(snap.me.kda_str, "2/1/1")
        self.assertAlmostEqual(snap.hp_pct, 0.70, places=2)
        self.assertEqual(snap.cs_per_min, 8.0)
        self.assertEqual(snap.phase, "early_lane")
        self.assertIsNotNone(snap.lane_opponent)
        assert snap.lane_opponent is not None
        self.assertEqual(snap.lane_opponent.champion, "Yasuo")
        self.assertIsNotNone(snap.enemy_jungler)
        assert snap.enemy_jungler is not None
        self.assertEqual(snap.enemy_jungler.champion, "Lee Sin")
        self.assertIsNotNone(snap.ally_jungler)
        assert snap.ally_jungler is not None
        self.assertEqual(snap.ally_jungler.champion, "Viego")

        ctx = snap.to_compact_context("Dragões 0x0 | Dragão VIVO")
        self.assertIn("Ahri", ctx)
        self.assertIn("Yasuo", ctx)
        self.assertIn("Lee Sin", ctx)
        self.assertIn("1450g", ctx)
        self.assertIn("Season 2026", ctx)

    def test_matches_active_player_with_riot_id_tag_mismatch(self) -> None:
        payload = _build_payload(180.0, 4, 600, 500, 600, 20, (0, 0, 0))
        # Simula caso real em que activePlayer tem #TAG mas allPlayers vem só com gameName
        payload["activePlayer"]["riotId"] = "Arthur#BR1"
        payload["activePlayer"]["summonerName"] = "Arthur#BR1"
        payload["allPlayers"][0]["riotId"] = ""
        payload["allPlayers"][0]["summonerName"] = "Arthur"
        payload["allPlayers"][0]["position"] = ""  # partida contra bots

        snap = parse_allgamedata(payload, preferred_role="MID")
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual(snap.me.champion, "Ahri")
        self.assertEqual(snap.me.position, "MID")

    def test_detects_jungler_by_smite_when_position_empty(self) -> None:
        payload = _build_payload(300.0, 5, 800, 600, 800, 35, (0, 0, 0))
        for p in payload["allPlayers"]:
            p["position"] = ""
        snap = parse_allgamedata(payload, preferred_role="MID")
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertIsNotNone(snap.enemy_jungler)
        assert snap.enemy_jungler is not None
        self.assertEqual(snap.enemy_jungler.champion, "Lee Sin")
        # Oponente de rota não deve pegar o jungler
        self.assertIsNotNone(snap.lane_opponent)
        assert snap.lane_opponent is not None
        self.assertEqual(snap.lane_opponent.champion, "Yasuo")


if __name__ == "__main__":
    unittest.main()
