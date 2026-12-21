"""Testes unitários do rastreador de objetivos Season 2026 e do motor de gatilhos."""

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
            macro_check_interval_s=55,
            min_proactive_gap_s=25,
            high_gold_threshold=1300,
        )

    def test_season_2026_objective_timers(self) -> None:
        tracker = ObjectiveTracker()

        # 04:00 -> Dragão em 60s, Larvas às 08:00 (240s)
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
        self.assertEqual(tracker.next_dragon_time_s, 1660.0)  # 1300 + 360
        self.assertIn("Dragão Ancião em 60s", tracker.summary_text(1600.0))

    def test_proactive_triggers_and_anti_spam(self) -> None:
        engine = TriggerEngine(self._cfg())

        # 1. MATCH_START aos 25s
        s1 = parse_allgamedata(_build_payload(25.0, 1, 500, 580, 580, 0, (0, 0, 0)))
        assert s1 is not None
        t1 = engine.evaluate(s1)
        self.assertIsNotNone(t1)
        assert t1 is not None
        self.assertEqual(t1.kind, "MATCH_START")
        self.assertFalse(t1.needs_vision)
        engine.mark_spoken(25.0)

        # 2. OBJECTIVE_SOON aos 04:05 (55s pro Dragão)
        s2 = parse_allgamedata(_build_payload(245.0, 5, 800, 750, 850, 35, (0, 0, 0)))
        assert s2 is not None
        t2 = engine.evaluate(s2)
        self.assertIsNotNone(t2)
        assert t2 is not None
        self.assertEqual(t2.kind, "OBJECTIVE_SOON")
        self.assertTrue(t2.needs_vision)
        engine.mark_spoken(245.0)

        # 3. Anti-spam bloqueia gatilho normal 5s depois
        s3 = parse_allgamedata(_build_payload(250.0, 5, 1500, 750, 850, 37, (0, 0, 0)))
        assert s3 is not None
        self.assertIsNone(engine.evaluate(s3))

        # 4. Após passar o intervalo anti-spam (275s), dispara HIGH_GOLD_RECALL
        s4 = parse_allgamedata(_build_payload(275.0, 6, 1500, 750, 850, 42, (0, 0, 0)))
        assert s4 is not None
        t4 = engine.evaluate(s4)
        self.assertIsNotNone(t4)
        assert t4 is not None
        self.assertEqual(t4.kind, "HIGH_GOLD_RECALL")
        engine.mark_spoken(275.0)

        # 5. Morte com respawn >= 8s dispara DEATH_REVIEW
        s5 = parse_allgamedata(_build_payload(310.0, 6, 900, 0, 850, 45, (0, 1, 0), my_dead=True, respawn=16.0))
        assert s5 is not None
        t5 = engine.evaluate(s5)
        self.assertIsNotNone(t5)
        assert t5 is not None
        self.assertEqual(t5.kind, "DEATH_REVIEW")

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
                enemy_mid_items=[{"itemID": 3153, "displayName": "Espada do Rei Destruído", "price": 3200, "count": 1, "slot": 0}],
            )
        )
        assert s1 is not None
        t1 = engine.evaluate(s1)
        self.assertIsNotNone(t1)
        assert t1 is not None
        self.assertEqual(t1.kind, "ENEMY_ITEM_SPIKE")
        self.assertIn("Yasuo", t1.reason)

    def test_engine_resets_when_new_match_starts(self) -> None:
        engine = TriggerEngine(self._cfg())
        s_late = parse_allgamedata(_build_payload(1200.0, 14, 900, 1200, 1400, 160, (4, 2, 3)))
        assert s_late is not None
        engine.evaluate(s_late)
        engine.mark_spoken(1200.0)

        # Novo jogo: relógio volta para 20s
        s_new = parse_allgamedata(_build_payload(20.0, 1, 500, 580, 580, 0, (0, 0, 0)))
        assert s_new is not None
        t_new = engine.evaluate(s_new)
        self.assertIsNotNone(t_new)
        assert t_new is not None
        self.assertEqual(t_new.kind, "MATCH_START")


if __name__ == "__main__":
    unittest.main()
