"""Partida 5x5 de mentira para os testes (o simulador só tem quatro jogadores)."""

from __future__ import annotations

from typing import Any

from jarvis_coach.live_api import GameSnapshot, parse_allgamedata

ALLIES = (("Irelia", "MIDDLE", "Eu"), ("Garen", "TOP", "A1"), ("Viego", "JUNGLE", "A2"), ("Jinx", "BOTTOM", "A3"), ("Thresh", "UTILITY", "A4"))
ENEMIES = (("Yasuo", "MIDDLE", "I0"), ("Darius", "TOP", "I1"), ("Lee Sin", "JUNGLE", "I2"), ("Caitlyn", "BOTTOM", "I3"), ("Lux", "UTILITY", "I4"))


def kill(i: int, t: float, killer: str, victim: str, *helpers: str) -> dict[str, Any]:
    return {"EventID": i, "EventName": "ChampionKill", "EventTime": float(t), "KillerName": killer, "VictimName": victim, "Assisters": list(helpers)}


def tower(i: int, t: float, name: str) -> dict[str, Any]:
    return {"EventID": i, "EventName": "TurretKilled", "EventTime": float(t), "KillerName": "Eu", "TurretKilled": name, "Assisters": []}


def match(
    t: float,
    dead: dict[str, float] | None = None,
    events: list[dict[str, Any]] | None = None,
    gold: float = 600,
    hp: float = 0.8,
    level: int = 9,
) -> GameSnapshot:
    dead = dead or {}
    players = []
    for team, roster in (("ORDER", ALLIES), ("CHAOS", ENEMIES)):
        for champion, position, name in roster:
            second = "Golpear" if position == "JUNGLE" else "Teleporte" if name == "Eu" else "Incendiar"
            players.append(
                {
                    "championName": champion,
                    "rawChampionName": "game_character_displayname_" + champion.replace(" ", ""),
                    "team": team,
                    "position": position,
                    "riotId": f"{name}#BR1",
                    "riotIdGameName": name,
                    "level": level,
                    "isDead": name in dead,
                    "respawnTimer": float(dead.get(name, 0.0)),
                    "scores": {"kills": 1, "deaths": 1, "assists": 1, "creepScore": 100, "wardScore": 5},
                    "items": [],
                    "summonerSpells": {"summonerSpellOne": {"displayName": "Flash"}, "summonerSpellTwo": {"displayName": second}},
                }
            )
    snap = parse_allgamedata(
        {
            "activePlayer": {
                "riotId": "Eu#BR1",
                "level": level,
                "currentGold": gold,
                "championStats": {"currentHealth": 0 if "Eu" in dead else 1500 * hp, "maxHealth": 1500, "resourceValue": 200, "resourceMax": 400},
                "abilities": {},
            },
            "allPlayers": players,
            "gameData": {"gameMode": "CLASSIC", "gameTime": float(t), "mapName": "Map11"},
            "events": {"Events": events or []},
        },
        preferred_role="MID",
    )
    assert snap is not None
    return snap
