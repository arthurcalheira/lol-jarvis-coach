"""Testes unitários do cliente Data Dragon PT-BR e do leitor LCU Champ Select."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from jarvis_coach.ddragon import DataDragonClient, normalize_champ_slug
from jarvis_coach.lcu import parse_champ_select_session, parse_lockfile_content


class TestLcuAndDataDragon(unittest.TestCase):
    def test_slug_normalization_handles_pt_br_and_raw_names(self) -> None:
        self.assertEqual(normalize_champ_slug("Kha'Zix"), "khazix")
        self.assertEqual(normalize_champ_slug("Nunu e Willump"), "nunuewillump")
        self.assertEqual(normalize_champ_slug("game_character_displayname_MonkeyKing"), "monkeyking")
        self.assertEqual(normalize_champ_slug("Bardo"), "bardo")

    def test_item_names_follow_the_language_of_the_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "version.txt").write_text("16.24.1", encoding="utf-8")
            items = {"3031": ("Gume do Infinito", "Infinity Edge"), "3086": ("Zelo", "Zeal")}
            payload = {k: {"name": pt, "gold": {"total": 3000}} for k, (pt, _) in items.items()}
            (cache / "items_16.24.1.json").write_text(json.dumps({"data": payload}), encoding="utf-8")
            names = {k: en for k, (_, en) in items.items()}
            (cache / "item_names_en_16.24.1.json").write_text(json.dumps(names), encoding="utf-8")

            client = DataDragonClient(cache_dir=cache)
            client._fetch_bytes = lambda _url: None  # type: ignore[method-assign]
            client.load_item_catalog()
            client.learn_client_language([("Gume do Infinito", "Gume do Infinito")])
            self.assertEqual(client.get_item_meta(3086).name, "Zelo")
            client.learn_client_language([("Infinity Edge", "Gume do Infinito")])
            self.assertEqual(client.get_item_meta(3086).name, "Zeal")
            self.assertEqual(client.item_cost(3086), (3000, False, "Zelo"))

            again = DataDragonClient(cache_dir=cache)  # a próxima partida já começa sabendo
            again._fetch_bytes = lambda _url: None  # type: ignore[method-assign]
            again.load_item_catalog()
            self.assertEqual(again.get_item_meta(3031).name, "Infinity Edge")

    def test_ddragon_disk_cache_pt_br_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "version.txt").write_text("16.24.1", encoding="utf-8")
            (cache / "champions_16.24.1.json").write_text(
                json.dumps(
                    {
                        "data": {
                            "Bard": {
                                "key": "432",
                                "name": "Bardo",
                                "tags": ["Support", "Mage"],
                                "stats": {"attackrange": 500},
                                "info": {"attack": 4, "magic": 5},
                                "partype": "Mana",
                            },
                            "MonkeyKing": {
                                "key": "62",
                                "name": "Wukong",
                                "tags": ["Fighter", "Tank"],
                                "stats": {"attackrange": 175},
                                "info": {"attack": 8, "magic": 2},
                                "partype": "Mana",
                            },
                            "Ahri": {
                                "key": "103",
                                "name": "Ahri",
                                "tags": ["Mage", "Assassin"],
                                "stats": {"attackrange": 550},
                                "info": {"attack": 3, "magic": 8},
                                "partype": "Mana",
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            dd = DataDragonClient(cache)
            # Desativa rede neste teste para garantir funcionamento 100% do cache em disco
            dd._fetch_bytes = lambda _url: None  # type: ignore[method-assign]
            dd.load_champion_catalog()

            self.assertEqual(dd.champion_name_by_id(432), "Bardo")
            self.assertEqual(dd.resolve_champion_key("Bardo"), "Bard")
            self.assertEqual(dd.resolve_champion_key("Wukong", "game_character_displayname_MonkeyKing"), "MonkeyKing")
            meta = dd.get_champion_meta("Bardo")
            self.assertIsNotNone(meta)
            assert meta is not None
            self.assertEqual(meta.key, "Bard")
            self.assertEqual(meta.attack_range, 500.0)

    def test_lockfile_and_champ_select_parsing(self) -> None:
        info = parse_lockfile_content("LeagueClient:12345:54321:secretpass:https")
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.port, 54321)
        self.assertEqual(info.password, "secretpass")
        self.assertIsNone(parse_lockfile_content("invalid_line"))

        with tempfile.TemporaryDirectory() as tmp:
            dd = DataDragonClient(Path(tmp))
            dd._id_to_name = {103: "Ahri", 157: "Yasuo", 64: "Lee Sin", 238: "Zed"}
            payload = {
                "localPlayerCellId": 2,
                "timer": {"phase": "FINALIZATION"},
                "myTeam": [
                    {"cellId": 2, "assignedPosition": "middle", "championId": 103},
                ],
                "theirTeam": [
                    {"cellId": 7, "assignedPosition": "middle", "championId": 157},
                    {"cellId": 8, "assignedPosition": "jungle", "championId": 64},
                ],
                "bans": {"myTeamBans": [238], "theirTeamBans": []},
            }
            draft = parse_champ_select_session(payload, ddragon=dd)
            self.assertIsNotNone(draft)
            assert draft is not None
            self.assertEqual(draft.phase, "FINALIZATION")
            self.assertEqual(draft.my_role, "MID")
            self.assertEqual(draft.my_champion, "Ahri")
            self.assertEqual(draft.enemy_picks_count, 2)
            self.assertEqual(draft.bans, ("Zed",))
            ctx = draft.to_prompt_context()
            self.assertIn("Ahri", ctx)
            self.assertIn("Yasuo", ctx)
            self.assertIn("Zed", ctx)


if __name__ == "__main__":
    unittest.main()
