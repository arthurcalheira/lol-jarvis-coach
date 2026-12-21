"""Testes unitários do motor tático Challenger/Faker Mid + Data Dragon item/champion lookup."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from jarvis_coach.ddragon import DataDragonClient
from jarvis_coach.live_api import parse_allgamedata
from jarvis_coach.mid_knowledge import (
    analyze_draft_for_pool,
    analyze_matchup_and_threats,
    analyze_wave_clock,
    get_champ_profile,
    suggest_next_buy,
)
from jarvis_coach.simulator import _build_payload


class TestMidKnowledge(unittest.TestCase):
    def _mock_ddragon(self, tmpdir: str) -> DataDragonClient:
        dd = DataDragonClient(Path(tmpdir))
        dd._index_champions_payload(
            {
                "data": {
                    "NewMage2026": {
                        "key": "999",
                        "name": "MagoNovo",
                        "tags": ["Mage"],
                        "stats": {"attackrange": 575},
                        "info": {"attack": 2, "magic": 9},
                        "partype": "Mana",
                    },
                    "NewTank2026": {
                        "key": "998",
                        "name": "TanqueNovo",
                        "tags": ["Tank"],
                        "stats": {"attackrange": 150},
                        "info": {"attack": 6, "magic": 2},
                        "partype": "Mana",
                    },
                }
            }
        )
        dd._index_items_payload(
            {
                "data": {
                    "3802": {
                        "name": "Capítulo Perdido",
                        "gold": {"total": 1200, "base": 250, "purchasable": True},
                        "into": ["3118"],
                        "from": ["1052", "1027"],
                        "tags": ["SpellDamage", "Mana"],
                        "maps": {"11": True},
                    },
                    "3118": {
                        "name": "Malevolência",
                        "gold": {"total": 2700, "base": 600, "purchasable": True},
                        "into": [],
                        "from": ["3802", "3108"],
                        "tags": ["SpellDamage", "Mana", "AbilityHaste"],
                        "maps": {"11": True},
                    },
                    "3108": {
                        "name": "Códex Demoníaco",
                        "gold": {"total": 850, "base": 450, "purchasable": True},
                        "into": ["3118"],
                        "from": ["1052"],
                        "tags": ["SpellDamage"],
                        "maps": {"11": True},
                    },
                    "3111": {
                        "name": "Passos de Mercúrio",
                        "gold": {"total": 1300, "base": 500, "purchasable": True},
                        "into": [],
                        "from": [],
                        "tags": ["Boots", "SpellBlock"],
                        "maps": {"11": True},
                    },
                }
            }
        )
        return dd

    def test_season_2026_wave_clock_pre_and_post_14min(self) -> None:
        wc0 = analyze_wave_clock(40.0)
        self.assertEqual(wc0.wave_number, 0)
        self.assertAlmostEqual(wc0.seconds_to_next_mid_meet, 25.0)

        # Wave 2 em 100s -> Wave 3 (CANHÃO) chega em 25s (125s)
        wc2 = analyze_wave_clock(100.0)
        self.assertEqual(wc2.wave_number, 2)
        self.assertTrue(wc2.next_is_cannon)
        self.assertAlmostEqual(wc2.seconds_to_next_mid_meet, 25.0)

        # Pós-14:00 (850s) -> cadência de 25s, canhão a cada 2 waves
        wc_late = analyze_wave_clock(850.0)
        self.assertGreaterEqual(wc_late.wave_number, 27)
        self.assertAlmostEqual(wc_late.seconds_to_next_mid_meet, 15.0)
        self.assertTrue(wc_late.next_is_cannon)

    def test_ddragon_dynamic_profile_for_new_champions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dd = self._mock_ddragon(tmp)
            p_mage = get_champ_profile("MagoNovo", ddragon=dd)
            self.assertEqual(p_mage.damage, "AP")
            self.assertTrue(p_mage.ranged)
            self.assertEqual(p_mage.archetype, "control_mage")

            p_tank = get_champ_profile("TanqueNovo", ddragon=dd)
            self.assertEqual(p_tank.damage, "AD")
            self.assertFalse(p_tank.ranged)
            self.assertEqual(p_tank.archetype, "tank")

    def test_dynamic_next_buy_and_enemy_mr_counter_intel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dd = self._mock_ddragon(tmp)

            # Jogador tem Capítulo Perdido (1200g) e 1550g no bolso -> JÁ FECHA Malevolência (2700 - 1200 = 1500g)!
            payload = _build_payload(500.0, 8, 1550, 800, 1000, 68, (2, 0, 1))
            payload["allPlayers"][0]["items"] = [
                {"itemID": 3802, "displayName": "Capítulo Perdido", "price": 1200, "count": 1, "slot": 0}
            ]
            # 2 inimigos com RM (Passos de Mercúrio)
            payload["allPlayers"][2]["items"] = [
                {"itemID": 3111, "displayName": "Passos de Mercúrio", "price": 1300, "count": 1, "slot": 0}
            ]
            payload["allPlayers"][3]["items"] = [
                {"itemID": 3111, "displayName": "Passos de Mercúrio", "price": 1300, "count": 1, "slot": 0}
            ]
            snap = parse_allgamedata(payload)
            assert snap is not None

            buy = suggest_next_buy(snap, ddragon=dd)
            self.assertIn("Malevolência", buy)
            self.assertIn("JÁ FECHA", buy)

            intel = analyze_matchup_and_threats(snap, ddragon=dd)
            self.assertIn("WAVE CLOCK", intel)
            self.assertIn("Range vs Melee", intel)
            self.assertIn("TP vs Ignite", intel)
            self.assertIn("Malevolência", intel)
            self.assertIn("penetração mágica", intel)

            # Com 1250g no bolso (faltam 250g para 1500g) -> avisa quanto falta!
            payload_near = _build_payload(500.0, 8, 1250, 800, 1000, 68, (2, 0, 1))
            payload_near["allPlayers"][0]["items"] = [
                {"itemID": 3802, "displayName": "Capítulo Perdido", "price": 1200, "count": 1, "slot": 0}
            ]
            snap_near = parse_allgamedata(payload_near)
            assert snap_near is not None
            buy_near = suggest_next_buy(snap_near, ddragon=dd)
            self.assertIn("250g", buy_near)
            self.assertIn("Malevolência", buy_near)

    def test_mono_irelia_pool_draft_and_playbooks(self) -> None:
        # 1. Irelia livre no draft -> recomenda Irelia
        free = analyze_draft_for_pool("", ("Orianna", "Lee Sin"), bans=("Zed",))
        self.assertIn("Irelia", free)
        self.assertIn("LIVRE", free)

        # 2. Irelia banida contra comp com muito CC -> recomenda Ahri
        banned_cc = analyze_draft_for_pool("", ("Lissandra", "Amumu", "Leona"), bans=("Irelia",))
        self.assertIn("BANIDA", banned_cc)
        self.assertIn("Ahri", banned_cc)

        # 3. Irelia banida contra comp frágil -> recomenda Akali
        banned_squishy = analyze_draft_for_pool("", ("Xerath", "Jinx", "Soraka", "Graves"), bans=("Irelia",))
        self.assertIn("BANIDA", banned_squishy)
        self.assertIn("Akali", banned_squishy)

        # 4. Na partida de Irelia com 950g -> 1º recall clássico Cetro Vampírico + playbook de 4 stacks
        payload = _build_payload(300.0, 5, 950, 720, 880, 42, (1, 0, 0))
        payload["allPlayers"][0]["championName"] = "Irelia"
        payload["allPlayers"][0]["rawChampionName"] = "game_character_displayname_Irelia"
        payload["allPlayers"][0]["items"] = [
            {"itemID": 1055, "displayName": "Lâmina de Doran", "price": 450, "count": 1, "slot": 0}
        ]
        snap = parse_allgamedata(payload)
        assert snap is not None
        intel = analyze_matchup_and_threats(snap)
        self.assertIn("IRELIA MID", intel)
        self.assertIn("4 stacks", intel)
        self.assertIn("Cetro Vampírico", intel)


if __name__ == "__main__":
    unittest.main()
