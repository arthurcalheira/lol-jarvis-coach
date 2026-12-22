"""Erros de uma partida real (Irelia x Lux, 32:46): o Jarvis falava sem ver o que estava acontecendo."""

from __future__ import annotations

import io
import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))

from match5 import kill, match, tower  # noqa: E402

from jarvis_coach import calls  # noqa: E402
from jarvis_coach.brain import PROACTIVE_TIMEOUT_MS, GeminiBrain, _quota_detail  # noqa: E402
from jarvis_coach.config import Config  # noqa: E402
from jarvis_coach.ddragon import DDragonItemMeta  # noqa: E402
from jarvis_coach.facts import contradiction, crowded, read_base, read_towers, siege, situation  # noqa: E402
from jarvis_coach.live_api import ItemInfo, parse_allgamedata  # noqa: E402
from jarvis_coach.mid_knowledge import suggest_next_buy  # noqa: E402
from jarvis_coach.screen import ScreenCapture  # noqa: E402
from jarvis_coach.simulator import _build_payload  # noqa: E402
from jarvis_coach.strategist import PlannedCall, StrategicPlan, Strategist, conditions_text, parse_plan  # noqa: E402
from jarvis_coach.triggers import CoachTrigger, TriggerEngine  # noqa: E402


def inhib(i: int, t: float, name: str) -> dict:
    return {"EventID": i, "EventName": "InhibKilled", "EventTime": float(t), "KillerName": "I1", "InhibKilled": name, "Assisters": []}


# Nomes exatamente como a Riot mandou no fim daquela partida
END = [
    tower(1, 933, "Turret_TOrder_L1_P3_1242677625_0_1073742037"),
    tower(2, 1203, "Turret_TOrder_L1_P2_1225900006_0_1073741867"),
    tower(3, 1309, "Turret_TOrder_L1_P1_1209122387_0_1073741875"),
    inhib(4, 1912, "Inhib_TOrder_L1_P1_2786523670_0_1073741906"),
    inhib(5, 1937, "Inhib_TOrder_L0_P1_2971077479_0_1073741986"),
    tower(6, 1949, "Turret_TOrder_L1_P4_3675873665_0_1073741922"),
    tower(7, 1954, "Turret_TOrder_L1_P5_3625540808_0_1073741958"),
]
LOST_FIGHT = [kill(20, 1928, "I1", "A2"), kill(21, 1946, "I0", "A3"), kill(22, 1947, "I0", "A4")]


def _engine(death_calls: bool = False, **seen) -> TriggerEngine:
    engine = TriggerEngine(Config(gemini_api_key="x", enable_vision=False, death_calls=death_calls))
    engine._match_start_sent = True
    engine.sightings = lambda: seen
    return engine


class TestSiege(unittest.TestCase):
    def test_nexus_under_attack_is_the_only_subject(self) -> None:
        dead = {"A2": 29, "A3": 21, "A4": 44}
        snap = match(1955, dead, END + LOST_FIGHT)
        self.assertEqual(siege(snap), "nexus")
        self.assertEqual(read_base(snap, True).nexus_towers_down, 2)
        self.assertIn("ATACANDO O SEU NEXUS", situation(snap))
        self.assertTrue(contradiction("Não contesta o Barão Nashor, segura a base com o time.", snap))
        self.assertFalse(contradiction("Volta e limpa os minions do Nexus.", snap))
        trigger = _engine().evaluate(snap)
        self.assertEqual(trigger.kind, "BASE_UNDER_ATTACK")
        self.assertIn("Nexus", trigger.line)
        self.assertNotIn("Barão", trigger.line)

    def test_dead_player_hears_nothing_during_the_siege(self) -> None:
        snap = match(1955, {"Eu": 45, "A2": 29, "A3": 21, "A4": 44}, END + LOST_FIGHT)
        self.assertIsNone(_engine().evaluate(snap))

    def test_siege_ends_and_inhibitor_comes_back(self) -> None:
        self.assertEqual(siege(match(1700, events=END[:3])), "")
        self.assertEqual(siege(match(1913, events=END[:4])), "base")
        self.assertEqual(siege(match(1913, {f"I{i}": 30 for i in range(5)}, END[:4])), "")  # ace: acabou o cerco
        self.assertEqual(read_base(match(2300, events=END[:4]), True).inhibs_down, ())

    def test_enemies_seen_inside_the_base_count(self) -> None:
        seen = {"Sona": ("BASE_ALIADA", 1.0), "Lux": ("BASE_ALIADA", 2.0)}
        self.assertEqual(siege(match(1700, events=END[:3]), seen), "base")
        self.assertEqual(siege(match(500), seen), "")  # torres de pé: é só alguém passando perto

    def test_nexus_towers_are_not_mid_towers(self) -> None:
        self.assertEqual(read_towers(match(1955, events=END[5:])).ally["MID"], 0)


class TestWhereEnemiesAre(unittest.TestCase):
    def test_does_not_send_player_into_a_crowd(self) -> None:
        snap = match(1550)
        mid = {"Lux": ("MID_LANE", 2.0), "Caitlyn": ("MID_LANE", 6.0), "Darius": ("TOP_LANE", 80.0)}
        for line in ("Limpa o mid e espera o time.", "Quando nascer, limpa primeiro o mid.", "Empurra a wave do mid."):
            self.assertIn("no mid", crowded(line, snap, mid), line)
        self.assertEqual(crowded("Não vai pro mid agora.", snap, mid), "")
        self.assertEqual(crowded("Limpa o mid.", snap, {"Lux": ("MID_LANE", 40.0), "Caitlyn": ("MID_LANE", 41.0)}), "")

    def test_does_not_send_player_to_who_keeps_killing_them(self) -> None:
        """"Puxa o top" com o Jax no top, que já tinha matado o jogador."""
        top = {"Darius": ("TOP_LANE", 3.0)}
        beaten = match(1650, events=[kill(1, 1532, "I1", "Eu")])
        self.assertIn("Darius está no top", crowded("Puxa o top agora.", beaten, top))
        self.assertEqual(crowded("Puxa o top agora.", match(1650), top), "")

    def test_lane_opponent_in_mid_is_normal_early(self) -> None:
        self.assertEqual(crowded("Empurra a wave do mid.", match(400), {"Yasuo": ("MID_LANE", 1.0)}), "")

    def test_lost_fight_does_not_point_to_the_crowded_mid(self) -> None:
        events = [kill(1, 1500, "I0", "A1"), kill(2, 1501, "I0", "A2"), kill(3, 1502, "I0", "A3")]
        dead = {"A1": 30, "A2": 28, "A3": 31}
        line = _engine(Yasuo=("MID_LANE", 1.0), Lux=("MID_LANE", 1.0)).evaluate(match(1507, dead, events)).line
        self.assertIn("dentro da base", line)

    def test_teleport_is_never_promised(self) -> None:
        snap = match(1650)
        for line in ("Você tem Flash e Teleporte prontos.", "Puxa o top com Teleporte guardado."):
            self.assertTrue(contradiction(line, snap), line)
        plan = parse_plan(json.dumps({"calls": [{"quando": "AGORA", "fala": "Puxa o bot e volta de Teleporte pro Barão com o Viego."}]}))
        self.assertEqual(plan.calls, [])


class TestDeathAndStrategy(unittest.TestCase):
    LINE = "A Lux te prendeu no rio sem visão: compra Botas de Mercúrio contra ela."

    def test_only_analysis_of_this_death_is_spoken(self) -> None:
        engine = _engine(death_calls=True)
        before = match(1500)
        engine.evaluate(before)
        stale = StrategicPlan("", "", [PlannedCall("JOGADOR_MORTO", "Compra Espada Longa e limpa o mid quando nascer.")])
        engine.strategist.finish(engine.strategist.begin(before), before, stale, 1505, 90)
        dead = match(1510, {"Eu": 35}, [kill(1, 1509, "I4", "Eu", "I0")])
        self.assertIsNone(engine.evaluate(dead))  # preparada antes de morrer: não tem a ver com esta morte

        epoch = engine.strategist.begin(dead)
        self.assertTrue(epoch)  # a morte chama uma análise nova na hora
        engine.strategist.finish(epoch, dead, StrategicPlan("", "", [PlannedCall("JOGADOR_MORTO", self.LINE)]), 1522, 90)
        spoken = engine.evaluate(match(1522, {"Eu": 23}, [kill(1, 1509, "I4", "Eu", "I0")]))
        self.assertEqual(spoken.line, self.LINE)
        engine.mark_spoken(1522)
        self.assertIsNone(engine.evaluate(match(1530, {"Eu": 15}, [kill(1, 1509, "I4", "Eu", "I0")])))

    def test_silent_while_dead_by_default(self) -> None:
        """O jogador pediu para parar de falar depois que ele morre."""
        engine = _engine()
        engine.evaluate(match(1500))
        dead = match(1510, {"Eu": 35}, [kill(1, 1509, "I4", "Eu", "I0")])
        engine.evaluate(dead)
        plan = StrategicPlan("", "", [PlannedCall("JOGADOR_MORTO", self.LINE)])
        engine.strategist.finish(engine.strategist.begin(dead), dead, plan, 1522, 90)
        self.assertIsNone(engine.evaluate(match(1522, {"Eu": 23}, [kill(1, 1509, "I4", "Eu", "I0")])))
        self.assertNotIn("JOGADOR_MORTO", conditions_text(False))
        self.assertIn("JOGADOR_NASCEU", conditions_text(False))

    def test_plan_dies_when_the_map_changes(self) -> None:
        strategist = Strategist()
        basis = match(1500)
        plan = StrategicPlan("", "", [PlannedCall("BARAO_VIVO", "Chama o Viego pro Barão.")])
        strategist.finish(strategist.begin(basis), basis, plan, 1510, 90)
        windows = {"Barão Nashor": -5.0}
        self.assertIsNotNone(strategist.ready_call(match(1520), windows, {}))
        self.assertIsNone(strategist.ready_call(match(1520, events=[tower(1, 1519, "Turret_TOrder_L1_P3_1")]), windows, {}))

    def test_second_goal_waits_for_the_first(self) -> None:
        """"Barão agora" e, 12 segundos depois, "desce pro Dragão": o jogador não sabe a quem obedecer."""
        engine = _engine()
        engine._pending_line = "Três deles mortos por 34 segundos. Barão agora."
        engine.mark_spoken(1500)
        dragon = CoachTrigger("STRATEGY", line="Desce com o Viego pro Dragão antes da Lux.")
        self.assertTrue(engine._pointless(dragon, match(1512)))
        self.assertFalse(engine._pointless(dragon, match(1560)))

    def test_similar_sentence_about_another_goal_is_not_a_repeat(self) -> None:
        engine = _engine()
        engine._pending_line = "Quatro deles mortos por 31 segundos. Dragão agora."
        engine.mark_spoken(1500)
        baron = CoachTrigger("AFTER_FIGHT", line="Três deles mortos por 34 segundos. Barão agora.")
        self.assertFalse(engine._pointless(baron, match(1590)))

    def test_slow_damage_is_combat(self) -> None:
        engine = _engine()
        for t, hp in ((1500, 0.9), (1501, 0.85), (1502, 0.8), (1503, 0.75)):
            engine.evaluate(match(t, hp=hp))
        self.assertTrue(engine.combat.in_combat(1504))


class TestNamesAndBrain(unittest.TestCase):
    def test_player_with_different_name_in_events_is_recognised(self) -> None:
        """Toda morte para o Maokai virava "essa foi pra torre ou minions"."""
        payload = _build_payload(900.0, 9, 300, 700, 1000, 80, (0, 1, 0))
        rival = next(p for p in payload["allPlayers"] if p["championName"] == "Lee Sin")
        rival["scores"].update(kills=1, deaths=0, assists=0)
        payload["events"] = {"Events": [
            {"EventID": 1, "EventName": "ChampionKill", "EventTime": 800.0, "KillerName": "nome diferente", "VictimName": "Arthur", "Assisters": []},
            {"EventID": 2, "EventName": "ChampionKill", "EventTime": 850.0, "KillerName": "Turret_T1_C_05_A", "VictimName": "Arthur", "Assisters": []},
        ]}
        snap = parse_allgamedata(payload)
        self.assertEqual(snap.player_by_name(snap.events[0].killer).champion, "Lee Sin")
        self.assertIsNone(snap.player_by_name(snap.events[1].killer))

    def test_gemini_deadline_is_accepted_by_google(self) -> None:
        self.assertGreaterEqual(PROACTIVE_TIMEOUT_MS, 10_000)  # com 6s o Google recusava toda leitura de wave

    def test_quota_log_says_which_limit(self) -> None:
        message = "429 RESOURCE_EXHAUSTED " + "x" * 300 + "'quotaId': 'GenerateRequestsPerDayPerProjectPerModel-FreeTier'"
        self.assertIn("PerDay", _quota_detail(message))

    def _brain(self, answer: dict) -> tuple[GeminiBrain, list]:
        requests: list = []
        body = {"model": "claude-haiku-5-5", "stop_reason": "end_turn", "usage": {"input_tokens": 2000, "output_tokens": 80},
                "content": [{"type": "text", "text": json.dumps(answer)}]}

        def _open(request, timeout):
            requests.append(json.loads(request.data))
            return io.BytesIO(json.dumps(body).encode())

        brain = GeminiBrain(Config(gemini_api_key="x", claude_api_key="sk-ant-teste"), client=SimpleNamespace())
        brain.claude._open = _open
        brain.on_log = lambda _m: None
        return brain, requests

    def test_glance_blocks_what_the_screen_contradicts(self) -> None:
        capture = ScreenCapture(lane_jpeg=b"tela", minimap_jpeg=b"mapa", src_width=1, src_height=1)
        for problem, blocked in (("lutando", True), ("ja_esta_fazendo", True), ("nenhum", False)):
            brain, requests = self._brain({"o_que_vejo": "mid", "problema": problem})
            self.assertEqual(bool(brain.glance("Limpa o mid.", match(1500), "", capture)), blocked)
        self.assertEqual(requests[0]["model"], "claude-haiku-5-5")
        self.assertLess(brain.claude.spent_usd, 0.001)

    def test_report_uses_claude_when_gemini_quota_is_over(self) -> None:
        brain, _ = self._brain(
            {"resumo_voz": "Boa.", "o_que_foi_bem": ["Farm"], "o_que_melhorar": ["Mortes"], "foco_proxima_partida": "Sair depois do abate"}
        )
        brain._build_parts = lambda *a, **k: []  # type: ignore[method-assign]

        def _no_quota(*_a, **_k):
            raise RuntimeError("429")

        brain._generate = _no_quota  # type: ignore[method-assign]
        spoken, report = brain.generate_postgame_report(match(1900), [], "")
        self.assertEqual(spoken, "Boa.")
        self.assertIn("Sair depois do abate", report)
        brain.claude._key = ""
        with self.assertRaises(RuntimeError):
            brain.generate_postgame_report(match(1900), [], "")

    def test_never_tells_to_buy_what_the_player_already_has(self) -> None:
        def _item(item_id: int, name: str, price: int, slot: int, boots: bool = False) -> ItemInfo:
            return ItemInfo(item_id, name, price, 1, slot, boots)

        snap = match(1400)
        items = (
            _item(6333, "Dança da Morte", 3300, 0),
            _item(3153, "Espada do Rei Destruído", 3200, 1),
            _item(3111, "Passos de Mercúrio", 1250, 2, True),
            _item(1036, "Espada Longa", 350, 3),
        )
        me = replace(snap.me, items=items)
        snap = replace(snap, me=me, allies=tuple(me if p.is_me else p for p in snap.allies))
        for bad in ("Fecha Dança da Morte agora.", "Feche a Dança da Morte logo.", "Volta e termina o Rei Destruído."):
            self.assertIn("já tem", contradiction(bad, snap), bad)
        for good in (
            "Fecha o Anjo Guardião.",
            "Com Dança da Morte você aguenta a troca no mid.",
            "Pega Espada Longa e volta.",
            "Compra Faixa de Mercúrio contra o Yasuo.",
        ):
            self.assertEqual(contradiction(good, snap), "", good)

    def test_owned_item_is_recognised_in_a_client_in_english(self) -> None:
        snap = match(1600)
        item = ItemInfo(3031, "Infinity Edge", 3400, 1, 0, False, "Gume do Infinito")
        me = replace(snap.me, items=(item,))
        snap = replace(snap, me=me)
        self.assertIn("já tem", contradiction("Vai pro mid e fecha o Gume do Infinito.", snap))
        self.assertIn("já tem", contradiction("Fecha Infinity Edge.", snap))
        self.assertIn("INGLÊS", situation(snap))
        self.assertNotIn("INGLÊS", situation(match(1600)))

    def test_adc_is_not_told_to_buy_boots_the_game_hides(self) -> None:
        def _adc(t: float):
            snap = match(t)
            return replace(snap, me=replace(snap.me, position="ADC"))

        self.assertTrue(contradiction("Compra as Grevas do Berserker agora.", _adc(1600)))
        self.assertFalse(contradiction("Compra a bota e volta.", _adc(300)))
        self.assertIn("NÃO é o Mid", situation(_adc(300)))
        self.assertNotIn("NÃO é o Mid", situation(match(300)))

    def test_adc_is_not_told_to_close_an_assassin_item(self) -> None:
        def _meta(iid: int, name: str, gold: int, tags: tuple, into: tuple = (), made_of: tuple = ()) -> DDragonItemMeta:
            return DDragonItemMeta(iid, name, gold, gold, True, into, made_of, tags)

        catalog = {
            1036: _meta(1036, "Long Sword", 350, ("Damage",), (3142, 6672)),
            3142: _meta(3142, "Youmuu's Ghostblade", 2800, ("Damage", "ArmorPenetration"), (), (1036,)),
            6672: _meta(6672, "Kraken Slayer", 2700, ("Damage", "AttackSpeed"), (), (1036,)),
        }
        snap = match(620, gold=2500)
        items = (ItemInfo(1036, "Long Sword", 350, 1, 0),)
        shop = SimpleNamespace(get_item_meta=catalog.get)
        adc = replace(snap, me=replace(snap.me, position="ADC", items=items))
        self.assertIn("Kraken", suggest_next_buy(adc, shop))
        self.assertNotIn("Youmuu", suggest_next_buy(adc, shop))
        mid = replace(snap, me=replace(snap.me, items=items))
        self.assertIn("Youmuu", suggest_next_buy(mid, shop))

    def test_calls_talk_about_the_lane_of_this_match(self) -> None:
        snap = match(230, gold=300)
        adc = replace(snap, me=replace(snap.me, position="ADC"))
        dragon = SimpleNamespace(label="Dragão")
        grubs = SimpleNamespace(label="Larvas do Vazio")
        self.assertIn("wave do bot", calls.objective_soon(adc, dragon, 70, ""))
        self.assertIn("wave do mid", calls.objective_soon(snap, dragon, 70, ""))
        self.assertEqual(calls.objective_soon(adc, grubs, 70, ""), "")

    def test_winning_push_is_not_called_back_to_defend(self) -> None:
        """Partida real: 5 contra 2, na base inimiga, e ele mandou voltar para defender."""
        dead = {"I2": 34, "I3": 36, "I4": 38}
        fell = [inhib(1, 1688, "Inhib_TChaos_L2_P1_2669080337_0_1073741858"), tower(2, 1772, "Turret_TOrder_L2_P1_1_0_1")]
        snap = match(1773, dead, fell)
        self.assertEqual(siege(snap), "")
        self.assertIn("Entra pelo top com o time e termina", calls.after_fight(snap, ["Barão Nashor"], ""))
        self.assertEqual(siege(match(1773, {}, fell)), "base")

    def test_dominik_answer_is_not_read_as_amumu_dead(self) -> None:
        self.assertEqual(contradiction("Lord Dominik contra o Darius. Ao nascer, agrupe.", match(1500)), "")
        self.assertTrue(contradiction("Espera o Darius nascer.", match(1500)))

    def test_same_recall_advice_is_not_repeated(self) -> None:
        engine = _engine()
        engine._recent_lines.append((400.0, "Joga essa wave na torre deles e dá base: fecha Zelo."))
        snap = match(450)
        self.assertTrue(engine._pointless(CoachTrigger("CANNON_RECALL_WINDOW", line="Canhão chega em 20 segundos. Dá base."), snap))
        self.assertFalse(engine._pointless(CoachTrigger("LOW_HP_DANGER", line="20% de vida. Sai da lane e dá base."), snap))

    def test_no_baron_call_while_the_open_base_has_a_wave(self) -> None:
        dead = {"I1": 40, "I2": 40}
        fell = [tower(1, 1582, "Turret_TOrder_L1_P1_1209122387_0_1073741875")]
        self.assertIn("base", calls.after_fight(match(1606, dead, fell), ["Barão Nashor"], ""))
        self.assertIn("Barão agora", calls.after_fight(match(1700, dead, fell), ["Barão Nashor"], ""))
        self.assertNotIn("Barão agora", calls.after_fight(match(1700, dead, fell, hp=0.41), ["Barão Nashor"], ""))

    def test_glance_failure_does_not_mute_jarvis(self) -> None:
        brain, _ = self._brain({})
        capture = ScreenCapture(lane_jpeg=b"t", minimap_jpeg=b"m", src_width=1, src_height=1)

        def _down(*_a, **_k):
            raise TimeoutError

        brain.claude._open = _down
        self.assertEqual(brain.glance("Barão agora.", match(1500), "", capture), "")

    def test_wave_reading_uses_fast_claude_before_gemini(self) -> None:
        brain, requests = self._brain({"falar": True, "prioridade": "normal", "fala": "A wave deles está maior: segura perto da sua torre."})
        brain._build_parts = lambda *a, **k: []  # type: ignore[method-assign]
        brain._generate = lambda *a, **k: self.fail("não devia gastar a cota do Gemini")  # type: ignore[method-assign]
        capture = ScreenCapture(lane_jpeg=b"b", minimap_jpeg=b"c", src_width=1, src_height=1, prev_lane_jpeg=b"a")
        decision = brain.proactive_check(match(400), CoachTrigger("WAVE_CHECK", "leia a wave", needs_vision=True), "", capture)
        self.assertTrue(decision.speak)
        self.assertEqual([b["type"] for b in requests[0]["messages"][0]["content"]], ["image", "image", "image", "text"])


if __name__ == "__main__":
    unittest.main()
