"""O Jarvis não pode errar quem morreu, que torre está de pé, nem dar conselho impossível."""

from __future__ import annotations

import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from match5 import ENEMIES, kill, match, tower  # noqa: E402

from jarvis_coach.config import Config  # noqa: E402
from jarvis_coach.facts import contradiction, is_generic, read_towers, situation  # noqa: E402
from jarvis_coach.macro_guide import render  # noqa: E402
from jarvis_coach.match_log import MatchLog  # noqa: E402
from jarvis_coach.match_memory import MatchMemory  # noqa: E402
from jarvis_coach.prompts import build_match_context  # noqa: E402
from jarvis_coach.strategist import CONDITIONS, Strategist, parse_plan  # noqa: E402
from jarvis_coach.team_read import TeamReader  # noqa: E402
from jarvis_coach.triggers import TriggerEngine  # noqa: E402

MID_T1 = tower(90, 700, "Turret_T1_C_05_A")
BOT_T1, BOT_T2 = tower(91, 800, "Turret_T2_R_03_A"), tower(92, 900, "Turret_T2_R_02_A")


def _engine() -> TriggerEngine:
    engine = TriggerEngine(Config(gemini_api_key="x", enable_vision=False))
    engine._match_start_sent = True
    return engine


class TestFacts(unittest.TestCase):
    def test_reported_mistakes_are_caught(self) -> None:
        dead = match(900, {"Eu": 20})
        alive = match(900)
        # "mandou recuar e eu estava morto"
        self.assertTrue(contradiction("Recua agora, o Lee Sin está vindo.", dead))
        self.assertFalse(contradiction("Recua agora, o Lee Sin está vindo.", alive))
        self.assertFalse(contradiction("Quando voltar, empurra a wave do mid.", dead))
        # "mandou defender a base com todas as T1 de pé"
        self.assertTrue(contradiction("Vai defender as torres da base.", alive))
        exposed = match(1500, events=[tower(1, 900, "Turret_T1_C_05_A"), tower(2, 1000, "Turret_T1_C_04_A")])
        self.assertFalse(contradiction("Vai defender as torres da base.", exposed))
        # "mandou esperar o boneco renascer, mas ele estava vivo"
        for text in ("Espera o Yasuo renascer.", "O Yasuo está morto, empurra.", "Aproveita a morte do Yasuo e empurra."):
            self.assertTrue(contradiction(text, alive), text)
            self.assertFalse(contradiction(text, match(900, {"I0": 20})), text)

    def test_towers_are_counted_per_lane(self) -> None:
        towers = read_towers(match(1500, events=[MID_T1, BOT_T1, BOT_T2, tower(5, 1000, "Turret_T2_C_01_A")]))
        self.assertEqual(towers.front("MID", True), "segunda torre do mid")
        self.assertEqual(towers.front("BOT", False), "torre do inibidor do bot")
        self.assertEqual(towers.front("MID", False), "primeira torre do mid")  # torre do Nexus não é da rota
        self.assertTrue(towers.base_exposed(False))
        self.assertFalse(towers.base_exposed(True))

    def test_situation_says_who_is_dead(self) -> None:
        text = situation(match(1500, {"Eu": 26, "I3": 31}, [MID_T1]))
        self.assertIn("O JOGADOR (Irelia) ESTÁ MORTO e volta em 26s", text)
        self.assertIn("INIMIGOS mortos: Caitlyn (volta em 31s)", text)
        self.assertIn("NÃO está exposta", text)

    def test_generic_advice(self) -> None:
        self.assertTrue(is_generic("Tenha cuidado e jogue seguro."))
        self.assertFalse(is_generic("Darius está sozinho no top: leva a torre do bot com a Jinx."))


class TestReadyCalls(unittest.TestCase):
    def test_lost_fight_names_the_tower_that_is_really_standing(self) -> None:
        fight = [kill(1, 1500, "I0", "A1"), kill(2, 1501, "I0", "A2"), kill(3, 1502, "I0", "A3")]
        dead = {"A1": 30, "A2": 28, "A3": 31}
        trigger = _engine().evaluate(match(1507, dead, fight))
        self.assertIn("primeira torre do mid", trigger.line)
        self.assertIn("2 contra 5", trigger.line)
        trigger = _engine().evaluate(match(1507, dead, [*fight, MID_T1]))
        self.assertIn("segunda torre do mid", trigger.line)

    def test_ace_with_open_base_ends_the_game(self) -> None:
        events = [kill(i, 2100 + i, "Eu", f"I{i}") for i in range(5)] + [BOT_T1, BOT_T2, tower(93, 1000, "Turret_T2_C_07_A")]
        trigger = _engine().evaluate(match(2105, {f"I{i}": 45 for i in range(5)}, events))
        self.assertIn("Nexus", trigger.line)

    def test_low_health_comes_before_objective(self) -> None:
        trigger = _engine().evaluate(match(420, hp=0.2, gold=300))
        self.assertEqual(trigger.kind, "LOW_HP_DANGER")

    def test_opponent_death_opens_window_once(self) -> None:
        engine = _engine()
        engine.evaluate(match(400))
        events = [kill(1, 400.5, "Eu", "I0")]
        first = engine.evaluate(match(401, {"I0": 16}, events, gold=1150))
        self.assertEqual(first.kind, "OPPONENT_DOWN")
        self.assertIn("Yasuo morto por 16 segundos", first.line)
        second = engine.evaluate(match(409, {"I0": 8}, events, gold=1150))
        self.assertNotEqual(getattr(second, "kind", ""), "OPPONENT_DOWN")

    def test_no_line_ever_contradicts_the_game(self) -> None:
        """Partidas aleatórias: nenhuma frase pronta pode contradizer o estado em que foi dita."""
        rnd = random.Random(7)
        names = ["Eu", "A1", "A2", "A3", "A4", "I0", "I1", "I2", "I3", "I4"]
        zones = ["TOP_LANE", "BOT_LANE", "RIO_SUPERIOR", "RIO_INFERIOR", "MID_LANE"]
        towers = [f"Turret_T{t}_{x}_A" for t in (1, 2) for x in ("L_03", "L_02", "C_06", "C_05", "C_04", "R_03", "R_02")]
        spoken: dict[str, int] = {}
        for _ in range(120):
            engine = _engine()
            engine.sightings = lambda: {e[0]: (rnd.choice(zones), rnd.random() * 6) for e in ENEMIES}
            t, events, back = rnd.uniform(120, 1900), [], {}
            for step in range(30):
                t += rnd.uniform(1, 9)
                back = {n: at for n, at in back.items() if at > t}
                if rnd.random() < 0.35:
                    victim, killer = rnd.sample(names, 2)
                    if victim not in back and killer[0] != victim[0]:
                        events.append(kill(1000 + step, t, killer, victim))
                        back[victim] = t + rnd.uniform(8, 45)
                if rnd.random() < 0.1:
                    events.append(tower(5000 + step, t, rnd.choice(towers)))
                snap = match(t, {n: at - t for n, at in back.items()}, list(events), rnd.uniform(0, 3000), rnd.uniform(0.1, 1))
                trigger = engine.evaluate(snap)
                if trigger is None:
                    continue
                self.assertTrue(trigger.line)
                self.assertEqual(contradiction(trigger.line, snap), "", trigger.line)
                self.assertLessEqual(len(trigger.line.split()), 40, trigger.line)
                spoken[trigger.kind] = spoken.get(trigger.kind, 0) + 1
                engine.mark_spoken(t)
        self.assertGreaterEqual(len(spoken), 8, spoken)


class TestMacroGuide(unittest.TestCase):
    def test_only_the_current_phase_is_sent(self) -> None:
        early, mid, late = render(match(400)), render(match(1200)), render(match(2100))
        self.assertIn("FASE DE ROTAS", early)
        self.assertNotIn("Barão", early)
        self.assertIn("MEIO DE JOGO", mid)
        self.assertIn("Irelia:", mid)
        self.assertIn("FIM DE JOGO", late)
        for text in (mid, late):
            self.assertNotIn("FASE DE ROTAS", text)
            for word in ("freez", "slow push", "nível 6"):
                self.assertNotIn(word, text.lower())

    def test_numbers_and_open_base(self) -> None:
        self.assertIn("gente a mais", render(match(1500, {"I0": 20, "I1": 20})))
        self.assertIn("gente a menos", render(match(1500, {"A1": 20, "A2": 20})))
        self.assertNotIn("objetivo ou torre já", render(match(1500, {"Eu": 20, "I0": 20, "I1": 20, "I2": 20})))
        events = [BOT_T1, BOT_T2, tower(95, 1000, "Turret_T2_R_01_A")]
        self.assertIn("base inimiga está aberta pelo BOT", render(match(2100, events=events)))

    def test_guide_reaches_every_brain(self) -> None:
        self.assertIn("GUIA DE MACRO PARA ESTE MOMENTO", build_match_context(match(1500)))


class TestStrategist(unittest.TestCase):
    def _plan(self, *calls: tuple[str, str]):
        return parse_plan(json.dumps({"leitura": "Jinx carrega.", "plano": "Jogar no bot.", "calls": [{"quando": w, "fala": f} for w, f in calls]}))

    def test_bad_calls_are_filtered(self) -> None:
        plan = self._plan(
            ("AGORA", "Tenha cuidado e farme bem no mid."),
            ("QUANDO_DER", "Leva a torre do bot com a Jinx."),
            ("BARAO_VIVO", "Barão em 30 segundos, junta com a Jinx agora."),
            ("JUNGLER_INIMIGO_MORTO", "Sem o Lee Sin eles não disputam nada: chama a Jinx e leva o bot."),
        )
        self.assertEqual([c.when for c in plan.calls], ["JUNGLER_INIMIGO_MORTO"])
        self.assertIsNone(parse_plan("desculpe, não consigo"))
        self.assertEqual(parse_plan('{"calls": "nada"}').calls, [])

    def test_call_waits_for_its_condition_and_is_said_once(self) -> None:
        engine = _engine()
        basis = match(1500)
        engine.evaluate(basis)
        epoch = engine.strategist.begin(basis)
        self.assertTrue(epoch)
        self.assertFalse(engine.strategist.begin(basis))  # já está pensando
        line = "Sem o Lee Sin eles não disputam nada: chama a Jinx e leva a torre do bot."
        engine.strategist.finish(epoch, basis, self._plan(("JUNGLER_INIMIGO_MORTO", line)), 1510, 90)
        waiting = engine.evaluate(match(1512))
        self.assertNotEqual(getattr(waiting, "kind", ""), "STRATEGY")
        ready = engine.evaluate(match(1540, {"I2": 30}))
        self.assertEqual((ready.kind, ready.line), ("STRATEGY", line))
        engine.release(ready)  # descartada antes de falar: volta
        self.assertEqual(engine.evaluate(match(1541, {"I2": 29})).line, line)
        engine.mark_spoken(1541)
        again = engine.evaluate(match(1560, {"I2": 16}))
        self.assertNotEqual(getattr(again, "line", ""), line)

    def test_now_call_dies_when_the_game_changes(self) -> None:
        strategist = Strategist()
        basis = match(1500)
        plan = self._plan(("AGORA", "Darius está sozinho no top: leva a torre do bot com a Jinx."))
        strategist.finish(strategist.begin(basis), basis, plan, 1510, 90)
        self.assertIsNotNone(strategist.ready_call(match(1511), {}, {}))
        self.assertIsNone(strategist.ready_call(match(1511, {"A3": 30}), {}, {}))
        self.assertIsNone(strategist.ready_call(match(1560), {}, {}))

    def test_plan_from_previous_match_is_ignored(self) -> None:
        strategist = Strategist()
        basis = match(1500)
        epoch = strategist.begin(basis)
        strategist.reset()
        self.assertFalse(strategist.finish(epoch, basis, self._plan(), 5, 90))
        self.assertEqual(strategist.context(5), "")

    def test_every_condition_is_implemented(self) -> None:
        strategist = Strategist()
        basis = match(1500)
        strategist.finish(strategist.begin(basis), basis, self._plan(), 1500, 90)
        strategist._respawned_at_s = 1500
        everything = [
            (match(1500), {"Dragão": 60.0, "Barão Nashor": 60.0}, {}),
            (match(1500, {"I0": 20, "I2": 20}), {"Barão Nashor": -5.0}, {c: ("TOP_LANE", 1.0) for c, _, _ in ENEMIES}),
            (match(1500, {"A1": 20, "A2": 20}), {}, {c: ("BOT_LANE", 1.0) for c, _, _ in ENEMIES}),
            (match(1500, {"Eu": 20}), {}, {}),
        ]
        for name in CONDITIONS:
            self.assertTrue(any(strategist._holds(name, *case) for case in everything), name)


class TestTeamReadAndLog(unittest.TestCase):
    def test_team_behaviour(self) -> None:
        events = [kill(1, 1000, "I1", "A1"), kill(2, 1100, "I1", "A1"), kill(3, 1300, "A3", "I3"), kill(4, 1301, "A3", "I4"), kill(5, 1302, "I1", "A4")]
        snap = match(1400, events=events)
        memory, reader = MatchMemory(), TeamReader()
        memory.observe(snap)
        reader.observe(snap)
        text = reader.render(snap, memory.kills())
        self.assertIn("ganhou 1 e perdeu 0", text)
        self.assertRegex(text, r"Garen[^;]*pego sozinho 2x")
        self.assertIn("Irelia (o JOGADOR)", text)

    def test_log_keeps_context_hides_key_and_prunes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "partidas"
            log = MatchLog(folder, secrets=("", "AIzaSegredo123"))
            log.write("LIVE", "conectou com AIzaSegredo123")
            folder.mkdir()
            for i in range(30):
                (folder / f"2020-01-{i + 1:02d}_Ahri_log.txt").write_text("x", encoding="utf-8")
            report = folder / "2020-01-01_Ahri.md"
            report.write_text("relatório", encoding="utf-8")
            path = log.open("Irelia")
            log.write("JARVIS", "15:00 | Dragão agora.")
            log.close()
            text = path.read_text(encoding="utf-8")
            self.assertIn("conectou com ***", text)
            self.assertIn("Dragão agora.", text)
            self.assertEqual(len(list(folder.glob("*_log.txt"))), 20)
            self.assertTrue(report.exists())


if __name__ == "__main__":
    unittest.main()
