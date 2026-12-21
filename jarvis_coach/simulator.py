"""Simulador offline Mid + Benchmark de desempenho local (CPU/ms) para PCs fracos."""

from __future__ import annotations

import time
from typing import Any

from PIL import Image, ImageDraw

from .audio_in import compute_pcm16_rms
from .brain import GeminiBrain
from .config import Config
from .live_api import parse_allgamedata
from .mid_knowledge import analyze_matchup_and_threats
from .minimap_tracker import MinimapTracker
from .screen import crop_and_encode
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
    my_champion: str = "Ahri",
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
                "championName": my_champion,
                "rawChampionName": f"game_character_displayname_{my_champion}",
                "team": "ORDER",
                "position": "MIDDLE",
                "riotId": "Arthur#BR1",
                "riotIdGameName": "Arthur",
                "level": my_level,
                "isDead": my_dead,
                "respawnTimer": respawn,
                "scores": {"kills": my_kda[0], "deaths": my_kda[1], "assists": my_kda[2], "creepScore": my_cs, "wardScore": 6.0},
                "items": [{"itemID": 1055 if my_champion == "Irelia" else 1056, "displayName": "Lâmina de Doran" if my_champion == "Irelia" else "Anel de Doran", "price": 450 if my_champion == "Irelia" else 400, "count": 1, "slot": 0}],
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


def run_local_benchmark() -> dict[str, float]:
    """Mede o custo real de CPU local (ms/operação) no seu PC sem precisar de API nem LoL."""
    # 1. Benchmark de compressão 720p (2 quadros + minimapa)
    frame_a = Image.new("RGB", (1280, 720), (32, 48, 38))
    frame_b = Image.new("RGB", (1280, 720), (35, 50, 40))
    ImageDraw.Draw(frame_b).rectangle([540, 290, 740, 420], fill=(180, 70, 60))

    t0 = time.perf_counter()
    n_enc = 10
    cap = None
    for _ in range(n_enc):
        cap = crop_and_encode(frame_b, prev_img=frame_a, frame_gap_s=2.2)
    encode_ms = (time.perf_counter() - t0) * 1000.0 / n_enc

    # 2. Benchmark do rastreador do minimapa (160x160 a 2 FPS)
    icon = Image.new("RGB", (32, 32), (35, 75, 165))
    dr = ImageDraw.Draw(icon)
    dr.ellipse([6, 4, 26, 26], fill=(225, 180, 125))
    dr.rectangle([8, 12, 24, 16], fill=(195, 35, 35))

    mini = Image.new("RGB", (160, 160), (24, 34, 28))
    md = ImageDraw.Draw(mini)
    for mx, my in [(25, 120), (30, 115), (80, 80), (115, 45), (130, 130)]:
        md.ellipse([mx - 1, my - 1, mx + 1, my + 1], fill=(225, 35, 35))
    md.ellipse([43, 43, 61, 61], fill=(235, 32, 32))
    small = icon.resize((14, 14), Image.Resampling.BILINEAR)
    mask = Image.new("L", (14, 14), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, 13, 13], fill=255)
    mini.paste(small, (45, 45), mask)

    tracker = MinimapTracker()
    tracker.register_enemy_icon("Lee Sin", icon)
    t0 = time.perf_counter()
    n_mm = 40
    for _ in range(n_mm):
        tracker.detect_frame(mini, {"Lee Sin"}, my_team="ORDER")
    minimap_ms = (time.perf_counter() - t0) * 1000.0 / n_mm

    # 3. Benchmark do VAD por energia RMS (bloco de 64 ms a 16 kHz)
    pcm_block = (b"\x10\x02" * 1024)
    t0 = time.perf_counter()
    n_vad = 100
    for _ in range(n_vad):
        compute_pcm16_rms(pcm_block)
    vad_ms = (time.perf_counter() - t0) * 1000.0 / n_vad

    # 4. Benchmark do parser Live Client Data API + Motor Mid Challenger IQ
    payload = _build_payload(430.0, 7, 1480, 820, 1050, 58, (1, 0, 0), my_champion="Irelia")
    t0 = time.perf_counter()
    n_api = 100
    snap = None
    for _ in range(n_api):
        snap = parse_allgamedata(payload, preferred_role="MID")
    parse_ms = (time.perf_counter() - t0) * 1000.0 / n_api

    assert snap is not None
    t0 = time.perf_counter()
    for _ in range(n_api):
        analyze_matchup_and_threats(snap)
    mid_iq_ms = (time.perf_counter() - t0) * 1000.0 / n_api

    cpu_pct_est = (
        (minimap_ms * 2.0)  # 2 FPS minimapa
        + (encode_ms / 35.0)  # 1 check-in 720p a cada 35s
        + (vad_ms * 15.6)  # 15.6 blocos/s de 64 ms (quando Mãos-Livres ligado)
        + ((parse_ms + mid_iq_ms) / 1.5)  # 1 poll API a cada 1.5s
    ) / 10.0  # ms/s -> % de 1 núcleo de CPU

    results = {
        "encode_720p_pair_ms": round(encode_ms, 2),
        "lane_kb": round(len(cap.lane_jpeg) / 1024.0, 1) if cap else 0.0,
        "minimap_kb": round(len(cap.minimap_jpeg) / 1024.0, 1) if cap else 0.0,
        "minimap_2fps_ms": round(minimap_ms, 2),
        "vad_block_ms": round(vad_ms, 3),
        "api_parse_ms": round(parse_ms, 3),
        "mid_iq_ms": round(mid_iq_ms, 3),
        "est_single_core_cpu_pct": round(cpu_pct_est, 2),
    }

    print("=== BENCHMARK LOCAL DE DESEMPENHO (0% IA local) ===")
    print(f"  Codificação 720p (2 quadros + minimapa): {results['encode_720p_pair_ms']:.2f} ms  ({results['lane_kb']} KB + {results['minimap_kb']} KB)")
    print(f"  Rastreador do minimapa (por quadro)    : {results['minimap_2fps_ms']:.2f} ms  (a 2 FPS = {results['minimap_2fps_ms']*2:.1f} ms/s)")
    print(f"  VAD Mãos-Livres (bloco de 64 ms)       : {results['vad_block_ms']:.3f} ms")
    print(f"  Parser Live API + Motor Mid Challenger : {results['api_parse_ms']:.3f} ms + {results['mid_iq_ms']:.3f} ms")
    print(f"  Uso estimado total em 1 núcleo de CPU  : ~{results['est_single_core_cpu_pct']:.2f}% (praticamente 0 FPS perdidos!)")
    return results


def run_simulation(config: Config, speak: bool = True) -> None:
    """Executa 4 momentos clássicos de uma partida Mid usando a pool principal do jogador."""
    if not config.has_valid_api_key:
        print("[ERRO] Configure GEMINI_API_KEY no arquivo .env para rodar a simulação.")
        return

    my_champ = config.main_champion or "Irelia"
    engine = TriggerEngine(config)
    brain = GeminiBrain(config)
    speaker = JarvisSpeaker(config) if speak else None

    scenarios = [
        (
            "Início da partida (00:30)",
            _build_payload(30.0, my_level=1, my_gold=500, my_hp=590, my_max_hp=590, my_cs=0, my_kda=(0, 0, 0), my_champion=my_champ),
        ),
        (
            "Janela do 1º gank Season 2026 (02:30)",
            _build_payload(150.0, my_level=3, my_gold=620, my_hp=650, my_max_hp=740, my_cs=17, my_kda=(0, 0, 0), my_champion=my_champ),
        ),
        (
            "Dragão nascendo em 55s (04:05)",
            _build_payload(245.0, my_level=5, my_gold=920, my_hp=720, my_max_hp=880, my_cs=34, my_kda=(0, 0, 0), my_champion=my_champ),
        ),
        (
            "Recall de Canhão + 950g Cetro Vampírico (04:35)",
            _build_payload(275.0, my_level=6, my_gold=950, my_hp=760, my_max_hp=960, my_cs=42, my_kda=(1, 0, 0), my_champion=my_champ),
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
                my_champion=my_champ,
            ),
        ),
    ]

    print(f"=== SIMULAÇÃO MID ({my_champ} vs Yasuo | Lee Sin JG) ===\n")
    try:
        for title, payload in scenarios:
            snap = parse_allgamedata(payload, preferred_role="MID")
            assert snap is not None
            trigger = engine.evaluate(snap)
            print(f"Cenário: {title} -> Gatilho: {trigger.kind if trigger else 'nenhum'}")
            if trigger is None:
                continue
            obj_text = engine.objectives.summary_text(snap.game_time_s)
            t0 = time.monotonic()
            try:
                decision = brain.proactive_check(snap, trigger, obj_text, capture=None, force_speak=False)
            except Exception as exc:
                print(f"  [AVISO] Falha temporária na API do Gemini: {exc}\n")
                continue
            dt_ms = int((time.monotonic() - t0) * 1000)
            model_tag = brain.active_model
            print(
                f"  Jarvis ({dt_ms} ms | {model_tag} | {'FALAR' if decision.speak else 'SILÊNCIO'}): "
                f"{decision.text or '(ficou calado)'}\n"
            )
            if decision.speak:
                engine.mark_spoken(snap.game_time_s)
                if speaker is not None:
                    speaker.speak(decision.text)
                    speaker.wait_idle(timeout_s=15.0)
    finally:
        if speaker is not None:
            speaker.close()
