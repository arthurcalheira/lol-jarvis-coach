"""Testes unitários do rastreador de objetivos Season 2026 e dos gatilhos Challenger Mid."""

from __future__ import annotations

import unittest

from jarvis_coach.config import Config
from jarvis_coach.live_api import parse_allgamedata
from jarvis_coach.simulator import _build_payload
from jarvis_coach.triggers import ObjectiveTracker, TriggerEngine


class TestObjectivesAndTriggers(unittest.TestCase):
    def _cfg(self) -> Config:
        return Config(
            gemini_api_key="test-key",
            lane_check_interval_s=35,
            min_proactive_gap_s=25,
            high_gold_threshold=1300,
        )

    def test_season_2026_objective_timers(self) -> None:
        tracker = ObjectiveTracker()

        # 04:00 -> Dragão em 60s
        snap4 = parse_allgamedata(_build_payload(240.0, 5, 700, 700, 800, 30, (0, 0, 0)))
        assert snap4 is not None
        tracker.update(snap4)
        text4 = tracker.summary_text(240.0)
        self.assertIn("Dragão em 60s", text4)
        self.assertNotIn("Barão", text4)

        # 07:10 -> Larvas nascem às 08:00 (50s)
        snap7 = parse_allgamedata(_build_payload(430.0, 7, 700, 700, 800, 55, (0, 0, 0)))
        assert snap7 is not None
        tracker.update(snap7)
        self.assertIn("Larvas do Vazio em 50s", tracker.summary_text(430.0))

        # 14:10 -> Arauto nasce às 15:00 (50s)
        snap14 = parse_allgamedata(_build_payload(850.0, 10, 700, 900, 1100, 110, (1, 0, 0)))
        assert snap14 is not None
        tracker.update(snap14)
        self.assertIn("Arauto do Vale em 50s", tracker.summary_text(850.0))

        # 19:00 -> Barão nasce às 20:00 (60s) na Season 2026
        snap19 = parse_allgamedata(_build_payload(1140.0, 13, 900, 1200, 1400, 155, (2, 1, 2)))
        assert snap19 is not None
        tracker.update(snap19)
        self.assertIn("Barão Nashor em 60s", tracker.summary_text(1140.0))

    def test_dragon_soul_transitions_to_elder_6min(self) -> None:
        tracker = ObjectiveTracker()
        events = [
            {"EventID": 1, "EventName": "DragonKill", "EventTime": 330.0, "KillerName": "Arthur", "DragonType": "Fire"},
            {"EventID": 2, "EventName": "DragonKill", "EventTime": 650.0, "KillerName": "Arthur", "DragonType": "Ocean"},
            {"EventID": 3, "EventName": "DragonKill", "EventTime": 970.0, "KillerName": "Arthur", "DragonType": "Earth"},
            {"EventID": 4, "EventName": "DragonKill", "EventTime": 1300.0, "KillerName": "Arthur", "DragonType": "Earth"},
        ]
        snap = parse_allgamedata(_build_payload(1600.0, 15, 1000, 1500, 1600, 200, (5, 1, 4), events=events))
        assert snap is not None
        tracker.update(snap)
        self.assertEqual(tracker.ally_dragons, 4)
        self.assertTrue(tracker.soul_claimed)
        self.assertEqual(tracker.next_dragon_time_s, 1660.0)
        self.assertIn("Dragão Ancião em 60s", tracker.summary_text(1600.0))

    def test_proactive_triggers_and_anti_spam(self) -> None:
        engine = TriggerEngine(self._cfg())

        # 1. MATCH_START aos 25s
        s1 = parse_allgamedata(_build_payload(25.0, 1, 500, 580, 580, 0, (0, 0, 0)))
        assert s1 is not None
        t1 = engine.evaluate(s1)
        assert t1 is not None
        self.assertEqual(t1.kind, "MATCH_START")
        self.assertFalse(t1.needs_vision)
        engine.mark_spoken(25.0)

        # 2. FIRST_GANK_WINDOW aos 02:30 (150s)
        sg = parse_allgamedata(_build_payload(150.0, 3, 550, 620, 680, 16, (0, 0, 0)))
        assert sg is not None
        tg = engine.evaluate(sg)
        assert tg is not None
        self.assertEqual(tg.kind, "FIRST_GANK_WINDOW")
        self.assertIn("Lee Sin", tg.line)
        engine.mark_spoken(150.0)

        # 3. OBJECTIVE_SOON aos 04:05 (55s pro Dragão)
        s2 = parse_allgamedata(_build_payload(245.0, 5, 800, 750, 850, 35, (0, 0, 0)))
        assert s2 is not None
        t2 = engine.evaluate(s2)
        assert t2 is not None
        self.assertEqual(t2.kind, "OBJECTIVE_SOON")
        self.assertIn("rio de baixo", t2.line)
        self.assertFalse(t2.needs_vision)  # frase pronta: não espera foto nem IA
        engine.mark_spoken(245.0)

        # 4. Anti-spam bloqueia gatilho normal 5s depois
        s3 = parse_allgamedata(_build_payload(250.0, 5, 1500, 750, 850, 37, (0, 0, 0)))
        assert s3 is not None
        self.assertIsNone(engine.evaluate(s3))

        # 5. Aos 275s (30s antes da wave 9 de CANHÃO) com 1500g -> dispara CANNON_RECALL_WINDOW!
        s4 = parse_allgamedata(_build_payload(275.0, 6, 1500, 750, 850, 42, (0, 0, 0)))
        assert s4 is not None
        t4 = engine.evaluate(s4)
        assert t4 is not None
        self.assertEqual(t4.kind, "CANNON_RECALL_WINDOW")
        engine.mark_spoken(275.0)

        # 6. Aos 400s (wave 12 acabou de chegar; próx. wave 13 NÃO é canhão!) com 1500g -> dispara HIGH_GOLD_RECALL
        s_gold = parse_allgamedata(_build_payload(400.0, 7, 1500, 800, 950, 56, (1, 0, 0)))
        assert s_gold is not None
        t_gold = engine.evaluate(s_gold)
        assert t_gold is not None
        self.assertEqual(t_gold.kind, "HIGH_GOLD_RECALL")
        engine.mark_spoken(400.0)

        # 7. Morte com respawn >= 8s dispara DEATH_REVIEW
        s5 = parse_allgamedata(_build_payload(430.0, 7, 900, 0, 950, 60, (1, 1, 0), my_dead=True, respawn=16.0,
            events=[{"EventID": 3, "EventName": "ChampionKill", "EventTime": 429.0, "KillerName": "InimigoMid", "VictimName": "Arthur", "Assisters": []}]))
        assert s5 is not None
        t5 = engine.evaluate(s5)
        assert t5 is not None
        self.assertEqual(t5.kind, "DEATH_REVIEW")

    def test_enemy_level6_danger_and_bot_turret_side_swap(self) -> None:
        engine = TriggerEngine(self._cfg())
        payload = _build_payload(320.0, 5, 700, 750, 850, 44, (0, 0, 0))
        payload["allPlayers"][2]["level"] = 6  # Yasuo pegou nível 6 antes da Ahri nv5!
        snap = parse_allgamedata(payload)
        assert snap is not None
        t6 = engine.evaluate(snap)
        assert t6 is not None
        self.assertEqual(t6.kind, "ENEMY_LEVEL6_DANGER")
        self.assertIn("Yasuo", t6.line)
        engine.mark_spoken(320.0)

        # Queda da 1ª torre do Bot dispara BOT_TURRET_SIDE_SWAP
        events = [
            {"EventID": 10, "EventName": "TurretKilled", "EventTime": 680.0, "TurretKilled": "Turret_T2_L0_P3_A"}
        ]
        snap_swap = parse_allgamedata(_build_payload(690.0, 10, 700, 900, 1100, 95, (2, 1, 1), events=events))
        assert snap_swap is not None
        ts = engine.evaluate(snap_swap)
        assert ts is not None
        self.assertEqual(ts.kind, "BOT_TURRET_SIDE_SWAP")
        self.assertIn("Teleporte", ts.line)

    def test_fountain_purchase_guard_pauses_wave_check(self) -> None:
        engine = TriggerEngine(self._cfg())
        # Ouro alto antes da compra
        s_before = parse_allgamedata(_build_payload(320.0, 6, 1200, 900, 950, 48, (0, 0, 0)))
        assert s_before is not None
        engine.evaluate(s_before)
        engine.mark_spoken(320.0)

        # Comprou item na fonte (ouro caiu 900g com vida cheia) -> pausa WAVE_CHECK por 16s
        s_bought = parse_allgamedata(_build_payload(360.0, 6, 300, 940, 950, 48, (0, 0, 0)))
        assert s_bought is not None
        self.assertIsNone(engine.evaluate(s_bought))
        self.assertTrue(engine.is_leaving_fountain)

    def test_enemy_item_spike_trigger(self) -> None:
        engine = TriggerEngine(self._cfg())
        s0 = parse_allgamedata(_build_payload(25.0, 1, 500, 580, 580, 0, (0, 0, 0)))
        assert s0 is not None
        engine.evaluate(s0)
        engine.mark_spoken(25.0)

        s1 = parse_allgamedata(
            _build_payload(
                520.0,
                8,
                700,
                900,
                1000,
                70,
                (1, 0, 0),
                enemy_mid_items=[
                    {"itemID": 3153, "displayName": "Espada do Rei Destruído", "price": 3200, "count": 1, "slot": 0}
                ],
            )
        )
        assert s1 is not None
        t1 = engine.evaluate(s1)
        assert t1 is not None
        self.assertEqual(t1.kind, "ENEMY_ITEM_SPIKE")
        self.assertIn("Yasuo", t1.line)

    def test_engine_resets_when_new_match_starts(self) -> None:
        engine = TriggerEngine(self._cfg())
        s_late = parse_allgamedata(_build_payload(1200.0, 14, 900, 1200, 1400, 160, (4, 2, 3)))
        assert s_late is not None
        engine.evaluate(s_late)
        engine.mark_spoken(1200.0)

        s_new = parse_allgamedata(_build_payload(20.0, 1, 500, 580, 580, 0, (0, 0, 0)))
        assert s_new is not None
        t_new = engine.evaluate(s_new)
        assert t_new is not None
        self.assertEqual(t_new.kind, "MATCH_START")


if __name__ == "__main__":
    unittest.main()
