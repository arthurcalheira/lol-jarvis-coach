"""Pedidos do jogador: item claro e na hora do ouro, teamfight no minimapa, dicas de farm e de ward."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from match5 import kill, match  # noqa: E402

from jarvis_coach.build_plan import BuildPlan  # noqa: E402
from jarvis_coach.config import Config  # noqa: E402
from jarvis_coach.ddragon import DataDragonClient  # noqa: E402
from jarvis_coach.live_api import GameSnapshot, ItemInfo  # noqa: E402
from jarvis_coach.minimap_tracker import MapFight, MinimapTracker  # noqa: E402
from jarvis_coach.strategist import PLAN_SCHEMA, parse_plan  # noqa: E402
from jarvis_coach.triggers import TriggerEngine  # noqa: E402

# id: (português, inglês, preço, receita, tags)
SHOP = {
    1036: ("Espada Longa", "Long Sword", 350, (), ("Damage",)),
    1042: ("Adaga", "Dagger", 250, (), ("AttackSpeed",)),
    1053: ("Cetro Vampírico", "Vampiric Scepter", 900, (1036,), ("Damage", "LifeSteal")),
    1043: ("Arco Recurvo", "Recurve Bow", 700, (1042,), ("AttackSpeed",)),
    1037: ("Picareta", "Pickaxe", 875, (), ("Damage",)),
    3153: ("Espada do Rei Destruído", "Blade of the Ruined King", 3200, (1053, 1043, 1037), ("Damage",)),
    6333: ("Dança da Morte", "Death's Dance", 3300, (1037,), ("Damage",)),
    3031: ("Gume do Infinito", "Infinity Edge", 3500, (1037,), ("CriticalStrike",)),
    3111: ("Passos de Mercúrio", "Mercury's Treads", 1250, (), ("Boots",)),
    2055: ("Sentinela de Controle", "Control Ward", 75, (), ("Vision",)),
}


def _catalog() -> DataDragonClient:
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp)
        (cache / "version.txt").write_text("16.24.1", encoding="utf-8")
        data = {
            str(k): {"name": pt, "gold": {"total": gold}, "from": [str(p) for p in parts], "tags": list(tags)}
            for k, (pt, _, gold, parts, tags) in SHOP.items()
        }
        (cache / "items_16.24.1.json").write_text(json.dumps({"data": data}), encoding="utf-8")
        client = DataDragonClient(cache_dir=cache)
        client._fetch_bytes = lambda _url: None  # type: ignore[method-assign]
        client.load_item_catalog()
    return client


CATALOG = _catalog()


def _snap(t: float, items: tuple[int, ...] = (), gold: float = 300, cs: int = 100, ward: float = 0.0, enemy_cs: int = 100, **kw) -> GameSnapshot:
    snap = match(t, gold=gold, **kw)
    bag = tuple(ItemInfo(i, SHOP[i][0], SHOP[i][2], 1, k, "Boots" in SHOP[i][4]) for k, i in enumerate(items))
    me = replace(snap.me, items=bag, cs=cs, ward_score=ward)
    assert snap.lane_opponent is not None
    return replace(
        snap,
        me=me,
        allies=tuple(me if p.is_me else p for p in snap.allies),
        lane_opponent=replace(snap.lane_opponent, cs=enemy_cs),
    )


def _engine() -> TriggerEngine:
    engine = TriggerEngine(Config(gemini_api_key="x", enable_vision=False))
    engine._match_start_sent = True
    engine.build.ddragon = CATALOG
    return engine


class TestItemTarget(unittest.TestCase):
    def test_says_the_item_the_moment_the_gold_is_enough_and_only_once(self) -> None:
        engine = _engine()
        engine._item_named = 3153
        self.assertEqual(engine.build.target, "")
        engine.evaluate(_snap(500, (1053,), gold=2000), can_speak=False)
        self.assertEqual(engine.build.target, "Espada do Rei Destruído")  # primeiro item da Irelia
        self.assertEqual(engine.build.missing_gold(_snap(500, (1053,), gold=2000)), 300)  # já tem 900 na bolsa
        trigger = engine.evaluate(_snap(501, (1053,), gold=2300))
        self.assertEqual(trigger.kind, "ITEM_READY")
        self.assertIn("ouro pra fechar Espada do Rei Destruído", trigger.line)
        engine.mark_spoken(501)
        for t in range(502, 560):
            again = engine.evaluate(_snap(t, (1053,), gold=2350))
            self.assertNotEqual(getattr(again, "kind", ""), "ITEM_READY")

    def test_gold_is_split_into_parts_of_the_same_item(self) -> None:
        build = BuildPlan()
        build.ddragon = CATALOG
        build.observe(_snap(300, (1053,)))
        self.assertEqual(build.buys_now(_snap(300, (1053,), gold=1600)), "Picareta e Arco Recurvo")
        self.assertEqual(build.buys_now(_snap(300, (1053,), gold=200)), "")

    def test_target_is_stable_and_player_choice_wins(self) -> None:
        build = BuildPlan()
        build.ddragon = CATALOG
        done = _snap(900, (3153,))
        self.assertFalse(build.propose("Item que não existe", "", done))
        self.assertFalse(build.propose("Espada do Rei Destruído", "", done))  # já tem
        self.assertTrue(build.propose("Death's Dance", "contra a Caitlyn", done) or build.propose("Dança da Morte", "contra a Caitlyn", done))
        self.assertEqual(build.hear_player("Qual o próximo item?", done), "")
        self.assertEqual(build.hear_player("Próximo item é Lâmina do Infinito.", done), "Gume do Infinito")
        self.assertFalse(build.propose("Dança da Morte", "", done))
        self.assertIn("escolhido pelo jogador", build.context(done))
        build.observe(_snap(1200, (3153, 3031)))  # fechou: volta a aceitar sugestão
        self.assertEqual(build.target, "")

    def test_started_item_is_not_swapped(self) -> None:
        build = BuildPlan()
        build.ddragon = CATALOG
        snap = _snap(600, (1053, 1037))  # metade da Espada do Rei Destruído
        build.observe(snap)
        self.assertFalse(build.propose("Dança da Morte", "", snap))

    def test_while_dead_only_the_purchase_in_few_words(self) -> None:
        engine = _engine()
        engine.evaluate(_snap(700, (1053,), gold=2400), can_speak=False)
        said = []
        for t in range(702, 725):
            snap = _snap(t, (1053,), gold=2400, dead={"Eu": 727 - t}, events=[kill(1, 701, "I0", "Eu")])
            trigger = engine.evaluate(snap)
            if trigger is not None:
                said.append(trigger.line)
                engine.mark_spoken(t)
        self.assertEqual(said, ["Fecha Espada do Rei Destruído."])

    def test_strategist_answer_carries_the_item(self) -> None:
        raw = {"leitura": "a", "plano": "b", "item": {"nome": "Dança da Morte", "motivo": "aguenta a Caitlyn"}, "calls": []}
        plan = parse_plan(json.dumps(raw))
        self.assertEqual((plan.item, plan.item_reason), ("Dança da Morte", "aguenta a Caitlyn"))
        self.assertEqual(parse_plan('{"leitura": "a", "plano": "b", "calls": []}').item, "")
        self.assertIn("item", PLAN_SCHEMA["required"])


class TestTeamfight(unittest.TestCase):
    @staticmethod
    def _tracker(me: tuple[float, float], allies: list, enemies: list) -> MinimapTracker:
        tracker = MinimapTracker()
        tracker._me = "Irelia"
        tracker._last_ally_t = 1500.0
        tracker._ally_pos = {"Irelia": (*me, "MID_LANE", 1500.0)}
        tracker._ally_pos.update({f"A{i}": (x, y, "", 1500.0) for i, (x, y) in enumerate(allies)})
        tracker._enemy_pos = {f"E{i}": (x, y, 1500.0) for i, (x, y) in enumerate(enemies)}
        return tracker

    def test_cluster_on_the_minimap_is_a_teamfight(self) -> None:
        dragon = [(0.66, 0.68), (0.70, 0.70), (0.68, 0.73)]
        fight = self._tracker((0.5, 0.5), dragon, dragon).fight(1500.5, "ORDER")
        self.assertEqual((fight.zone, len(fight.allies), len(fight.enemies), fight.player_in), ("RIO_INFERIOR", 3, 3, False))
        self.assertLess(fight.distance, 0.30)
        self.assertTrue(self._tracker((0.67, 0.70), dragon, dragon).fight(1500.5, "ORDER").player_in)
        self.assertIsNone(self._tracker((0.5, 0.5), dragon, dragon).fight(1510.0, "ORDER"))  # leitura velha
        bot_lane = [(0.90, 0.88), (0.92, 0.90)]
        self.assertIsNone(self._tracker((0.5, 0.5), bot_lane, bot_lane).fight(1500.5, "ORDER"))  # 2x2 é rota
        self.assertIn("TEAMFIGHT AGORA", self._tracker((0.5, 0.5), dragon, dragon).format_map_memory(1500.5))

    def _line(self, allies: int, enemies: int, distance: float, hp: float = 0.9) -> str:
        engine = _engine()
        engine._item_named = 3153
        engine.map_fight = lambda: MapFight("RIO_INFERIOR", ("a",) * allies, ("e",) * enemies, False, distance)
        lines = []
        for t in (1500, 1501):  # a segunda leitura confirma
            trigger = engine.evaluate(match(t, hp=hp))
            if trigger is not None and trigger.kind == "TEAMFIGHT":
                lines.append((t, trigger.line))
        self.assertTrue(all(t == 1501 for t, _ in lines))
        return lines[0][1] if lines else ""

    def test_call_depends_on_numbers_distance_and_life(self) -> None:
        self.assertIn("Vai pra lá", self._line(3, 3, 0.2))
        self.assertIn("Não entra", self._line(2, 4, 0.2))
        self.assertIn("você está longe", self._line(2, 4, 0.6))
        self.assertEqual(self._line(4, 2, 0.2, hp=0.2), "")


class TestHabits(unittest.TestCase):
    def _tips(self, items: tuple[int, ...] = (), cs_min: float = 8, enemy_cs_min: float = 8, ward_min: float = 1.0) -> list[str]:
        engine = _engine()
        out = []
        for t in range(360, 720, 5):
            m = t / 60
            engine.habits.observe(_snap(t, items, cs=int(m * cs_min), ward=m * ward_min, enemy_cs=int(m * enemy_cs_min)))
            kind, line = engine.habits.tip(_snap(t, items, cs=int(m * cs_min), ward=m * ward_min, enemy_cs=int(m * enemy_cs_min)), "baixo")
            if line:
                engine.habits.last_tip_s[kind] = t
                out.append(f"{kind}: {line}")
        return out

    def test_good_player_hears_nothing(self) -> None:
        self.assertEqual(self._tips(), [])

    def test_low_farm_missing_vision_and_unused_control_ward(self) -> None:
        self.assertTrue(any("farm" in tip and "Yasuo tem" in tip for tip in self._tips(cs_min=3.5)))
        self.assertTrue(any("placar de visão" in tip for tip in self._tips(ward_min=0.0)))
        self.assertTrue(any("sentinela de controle" in tip for tip in self._tips(items=(2055,))))
        self.assertLessEqual(len(self._tips(items=(2055,), cs_min=3.5, ward_min=0.0)), 3)  # sem virar metralhadora


if __name__ == "__main__":
    unittest.main()
