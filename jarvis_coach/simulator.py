"""Simulador offline de uma partida Mid (Ahri vs Yasuo) para testar o Jarvis sem abrir o LoL."""

from __future__ import annotations

from typing import Any

from .brain import GeminiBrain
from .config import Config
from .live_api import parse_allgamedata
from .triggers import TriggerEngine
from .voice import JarvisSpeaker


def _build_payload(
    game_time_s: float,
    my_level: int,
    my_gold: float,
    my_hp: float,
    my_max_hp: float,
    my_cs: int,
    my_kda: tuple[int, int, int],
    my_dead: bool = False,
    respawn: float = 0.0,
    enemy_mid_items: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "activePlayer": {
            "riotId": "Arthur#BR1",
            "riotIdGameName": "Arthur",
            "summonerName": "Arthur#BR1",
            "currentGold": my_gold,
            "level": my_level,
            "abilities": {
                "Q": {"abilityLevel": min(5, max(1, my_level // 2))},
                "W": {"abilityLevel": 1},
                "E": {"abilityLevel": 1},
                "R": {"abilityLevel": 1 if my_level >= 6 else 0},
            },
            "championStats": {
                "currentHealth": my_hp,
                "maxHealth": my_max_hp,
                "resourceValue": 380.0,
                "resourceMax": 550.0,
                "resourceType": "MANA",
            },
        },
        "allPlayers": [
            {
                "championName": "Ahri",
                "team": "ORDER",
                "position": "MIDDLE",
                "riotId": "Arthur#BR1",
                "riotIdGameName": "Arthur",
                "level": my_level,
                "isDead": my_dead,
                "respawnTimer": respawn,
                "scores": {"kills": my_kda[0], "deaths": my_kda[1], "assists": my_kda[2], "creepScore": my_cs, "wardScore": 6.0},
                "items": [{"itemID": 1056, "displayName": "Anel de Doran", "price": 400, "count": 1, "slot": 0}],
                "summonerSpells": {
                    "summonerSpellOne": {"displayName": "Flash"},
                    "summonerSpellTwo": {"displayName": "Teleporte"},
                },
            },
            {
                "championName": "Viego",
                "team": "ORDER",
                "position": "JUNGLE",
                "riotId": "AliadoJG#BR1",
                "riotIdGameName": "AliadoJG",
                "level": my_level,
                "isDead": False,
                "respawnTimer": 0.0,
                "scores": {"kills": 1, "deaths": 0, "assists": 1, "creepScore": max(12, my_cs - 8), "wardScore": 4.0},
                "items": [],
                "summonerSpells": {
                    "summonerSpellOne": {"displayName": "Flash"},
                    "summonerSpellTwo": {"displayName": "Golpear"},
                },
            },
            {
                "championName": "Yasuo",
                "team": "CHAOS",
                "position": "MIDDLE",
                "riotId": "InimigoMid#BR1",
                "riotIdGameName": "InimigoMid",
                "level": my_level,
                "isDead": False,
                "respawnTimer": 0.0,
                "scores": {"kills": 1, "deaths": 1, "assists": 0, "creepScore": my_cs + 3, "wardScore": 4.0},
                "items": enemy_mid_items or [{"itemID": 1055, "displayName": "Lâmina de Doran", "price": 450, "count": 1, "slot": 0}],
                "summonerSpells": {
                    "summonerSpellOne": {"displayName": "Flash"},
                    "summonerSpellTwo": {"displayName": "Incendiar"},
                },
            },
            {
                "championName": "Lee Sin",
                "team": "CHAOS",
                "position": "JUNGLE",
                "riotId": "InimigoJG#BR1",
                "riotIdGameName": "InimigoJG",
                "level": my_level,
                "isDead": False,
                "respawnTimer": 0.0,
                "scores": {"kills": 1, "deaths": 0, "assists": 1, "creepScore": max(15, my_cs - 5), "wardScore": 5.0},
                "items": [],
                "summonerSpells": {
                    "summonerSpellOne": {"displayName": "Flash"},
                    "summonerSpellTwo": {"displayName": "Golpear"},
                },
            },
        ],
        "gameData": {"gameMode": "CLASSIC", "gameTime": game_time_s, "mapName": "Map11"},
        "events": {"Events": events or [{"EventID": 0, "EventName": "GameStart", "EventTime": 0.0}]},
    }


def run_simulation(config: Config, speak: bool = True) -> None:
    """Executa 4 momentos clássicos de uma partida Mid usando o Gemini Helium real."""
    if not config.has_valid_api_key:
        print("[ERRO] Configure GEMINI_API_KEY no arquivo .env para rodar a simulação.")
        return

    engine = TriggerEngine(config)
    brain = GeminiBrain(config)
    speaker = JarvisSpeaker(config) if speak else None

    scenarios = [
        (
            "Início da partida (00:30)",
            _build_payload(30.0, my_level=1, my_gold=500, my_hp=590, my_max_hp=590, my_cs=0, my_kda=(0, 0, 0)),
        ),
        (
            "Dragão nascendo em 55s (04:05)",
            _build_payload(245.0, my_level=5, my_gold=920, my_hp=720, my_max_hp=880, my_cs=34, my_kda=(0, 0, 0)),
        ),
        (
            "Ouro acumulado para recall (07:10)",
            _build_payload(430.0, my_level=7, my_gold=1480, my_hp=820, my_max_hp=1050, my_cs=58, my_kda=(1, 0, 0)),
        ),
        (
            "Yasuo fechou 1º item grande (10:20)",
            _build_payload(
                620.0,
                my_level=9,
                my_gold=620,
                my_hp=900,
                my_max_hp=1200,
                my_cs=82,
                my_kda=(1, 1, 1),
                enemy_mid_items=[
                    {"itemID": 3153, "displayName": "Espada do Rei Destruído", "price": 3200, "count": 1, "slot": 0}
                ],
            ),
        ),
    ]

    print("=== SIMULAÇÃO MID (Ahri vs Yasuo | Lee Sin JG) ===\n")
    try:
        for title, payload in scenarios:
            snap = parse_allgamedata(payload, preferred_role="MID")
            assert snap is not None
            trigger = engine.evaluate(snap)
            print(f"Cenário: {title} -> Gatilho: {trigger.kind if trigger else 'nenhum'}")
            if trigger is None:
                continue
            obj_text = engine.objectives.summary_text(snap.game_time_s)
            decision = brain.proactive_check(snap, trigger, obj_text, capture=None)
            print(f"  Jarvis ({'FALAR' if decision.speak else 'SILÊNCIO'}): {decision.text or '(ficou calado)'}\n")
            if decision.speak:
                engine.mark_spoken(snap.game_time_s)
                if speaker is not None:
                    speaker.speak(decision.text)
                    speaker.wait_idle(timeout_s=12.0)
    finally:
        if speaker is not None:
            speaker.close()
