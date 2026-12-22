"""Simulador offline Mid + Benchmark de desempenho local (CPU/ms) para PCs fracos."""

from __future__ import annotations

import random
import sys
import time
from types import SimpleNamespace
from typing import Any

from PIL import Image, ImageDraw

from .audio_in import compute_pcm16_rms
from .brain import GeminiBrain
from .config import Config
from .live_api import parse_allgamedata
from .match_memory import MatchMemory
from .mid_knowledge import analyze_matchup_and_threats
from .minimap_tracker import ALLY_EVERY_S, MinimapTracker
from .prompts import build_match_context
from .screen import crop_and_encode
from .team_read import TeamReader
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


def _process_memory_mb() -> float:
    """RAM ocupada por este processo (só o Jarvis; não olha nenhum outro programa)."""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class _Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (name, ctypes.c_size_t)
                    for name in (
                        "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                        "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
                    )
                ]

            counters = _Counters()
            counters.cb = ctypes.sizeof(counters)
            kernel32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
            if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                return 0.0
            return counters.WorkingSetSize / 1048576.0
        with open("/proc/self/statm", encoding="ascii") as fh:
            return int(fh.read().split()[1]) * 4096 / 1048576.0
    except Exception:
        return 0.0


def _crowded_minimap() -> tuple[Image.Image, dict[str, Image.Image]]:
    """Pior caso realista: 5 inimigos agrupados no Mid, com minions e aliados por perto."""
    rnd = random.Random(3)
    mini = Image.new("RGB", (158, 158), (24, 34, 28))
    draw = ImageDraw.Draw(mini)
    icons: dict[str, Image.Image] = {}
    # Encostados, mas sem um cobrir o outro: cada um precisa ser identificado (é isso que custa)
    spots = [(62, 62), (80, 66), (98, 60), (70, 82), (92, 80), (52, 80), (84, 98), (106, 92)]
    for i, (x, y) in enumerate(spots):
        icon = Image.new("RGB", (48, 48), tuple(rnd.randrange(20, 230) for _ in range(3)))
        dr = ImageDraw.Draw(icon)
        for _ in range(6):
            px, py = rnd.randrange(40), rnd.randrange(40)
            dr.ellipse([px, py, px + rnd.randrange(8, 24), py + rnd.randrange(8, 24)], fill=tuple(rnd.randrange(256) for _ in range(3)))
        enemy = i < 5
        draw.ellipse([x - 9, y - 9, x + 9, y + 9], fill=(235, 32, 32) if enemy else (40, 120, 235))
        mask = Image.new("L", (15, 15), 0)
        ImageDraw.Draw(mask).ellipse([0, 0, 14, 14], fill=255)
        mini.paste(icon.resize((15, 15), Image.Resampling.BILINEAR), (x - 7, y - 7), mask)
        if enemy:
            icons[f"Inimigo {i + 1}"] = icon
    for i in range(12):
        draw.ellipse([90 + 3 * i, 66 - 3 * i, 93 + 3 * i, 69 - 3 * i], fill=(225, 35, 35))
    return mini, icons


def _allies_minimap() -> tuple[Image.Image, dict[str, Image.Image]]:
    """O time do jogador espalhado pelo mapa, com o anel azul no tamanho medido em tela real."""
    _, faces = _crowded_minimap()
    mini = Image.new("RGB", (162, 162), (24, 34, 28))
    draw = ImageDraw.Draw(mini)
    mask = Image.new("L", (23, 23), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, 22, 22], fill=255)
    for (x, y), face in zip([(80, 80), (30, 40), (50, 110), (100, 146), (130, 138)], faces.values()):
        draw.ellipse([x - 13, y - 13, x + 13, y + 13], fill=(80, 160, 227))
        mini.paste(face.resize((23, 23), Image.Resampling.BILINEAR), (x - 11, y - 11), mask)
    return mini, faces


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

    crowded, icons = _crowded_minimap()
    tracker = MinimapTracker()
    for name, champ_icon in icons.items():
        tracker.register_enemy_icon(name, champ_icon)
    tracker.assume_icon_radius(9.5 / crowded.width)  # em jogo ele aprende isso nos primeiros minutos
    t0 = time.perf_counter()
    for _ in range(n_mm):
        tracker.detect_frame(crowded, set(icons), my_team="ORDER")
    crowded_ms = (time.perf_counter() - t0) * 1000.0 / n_mm

    team_map, faces = _allies_minimap()
    tracker = MinimapTracker()
    for name, champ_icon in faces.items():
        tracker.register_ally_icon(name, champ_icon)
    team = tuple(SimpleNamespace(champion=name, is_dead=False, team="ORDER") for name in faces)
    t0 = time.perf_counter()
    for _ in range(n_mm):
        tracker.locate_allies(team_map, SimpleNamespace(allies=team, me=team[0]), 100.0)
    allies_ms = (time.perf_counter() - t0) * 1000.0 / n_mm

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
        max(minimap_ms * 2.0, crowded_ms)  # 2 fotos/s nas rotas; 1 foto/s depois, contando teamfight eterna
        + allies_ms / ALLY_EVERY_S
        + (encode_ms / 60.0)  # 1 check-in 720p por minuto
        + (vad_ms * 15.6)  # 15.6 blocos/s de 64 ms (quando Mãos-Livres ligado)
        + (parse_ms + mid_iq_ms)  # 1 poll da API por segundo
    ) / 10.0  # ms/s -> % de 1 núcleo de CPU

    results = {
        "encode_720p_pair_ms": round(encode_ms, 2),
        "lane_kb": round(len(cap.lane_jpeg) / 1024.0, 1) if cap else 0.0,
        "minimap_kb": round(len(cap.minimap_jpeg) / 1024.0, 1) if cap else 0.0,
        "minimap_2fps_ms": round(minimap_ms, 2),
        "minimap_crowded_ms": round(crowded_ms, 2),
        "minimap_allies_ms": round(allies_ms, 2),
        "ram_mb": round(_process_memory_mb(), 1),
        "vad_block_ms": round(vad_ms, 3),
        "api_parse_ms": round(parse_ms, 3),
        "mid_iq_ms": round(mid_iq_ms, 3),
        "est_single_core_cpu_pct": round(cpu_pct_est, 2),
    }

    print("=== BENCHMARK LOCAL DE DESEMPENHO (0% IA local) ===")
    print(f"  Codificação 720p (2 quadros + minimapa): {results['encode_720p_pair_ms']:.2f} ms  ({results['lane_kb']} KB + {results['minimap_kb']} KB)")
    print(f"  Rastreador do minimapa (por foto, 2/s) : {results['minimap_2fps_ms']:.2f} ms  (5 inimigos colados: {results['minimap_crowded_ms']:.2f} ms, 1/s)")
    print(f"  Você e aliados no minimapa             : {results['minimap_allies_ms']:.2f} ms  (a cada {ALLY_EVERY_S:.1f}s)")
    print(f"  VAD Mãos-Livres (bloco de 64 ms)       : {results['vad_block_ms']:.3f} ms")
    print(f"  Parser Live API + Motor Mid Challenger : {results['api_parse_ms']:.3f} ms + {results['mid_iq_ms']:.3f} ms")
    print(f"  Uso estimado total em 1 núcleo de CPU  : até ~{results['est_single_core_cpu_pct']:.2f}% (sem contar a foto da tela)")
    print(f"  RAM deste teste                        : {results['ram_mb']:.0f} MB (em jogo soma ~65 MB de voz e conexão)")
    print("  O custo da foto da tela no seu PC aparece no --test-capture.")
    return results


def sample_context() -> str:
    """Contexto de uma partida de exemplo, para testar o estrategista sem abrir o jogo."""
    kills = [("InimigoMid", "Arthur", 300.0), ("Arthur", "InimigoMid", 640.0), ("InimigoMid", "Arthur", 1010.0)]
    events = [
        {"EventID": i, "EventName": "ChampionKill", "EventTime": t, "KillerName": k, "VictimName": v, "Assisters": []}
        for i, (k, v, t) in enumerate(kills)
    ]
    events.append({"EventID": 9, "EventName": "TurretKilled", "EventTime": 900.0, "TurretKilled": "Turret_T1_R_03_A", "KillerName": ""})
    snap = parse_allgamedata(
        _build_payload(1130.0, 11, 1400.0, 1500.0, 2000.0, 130, (1, 2, 2), events=events, my_champion="Irelia"),
        preferred_role="MID",
    )
    assert snap is not None
    engine, memory = TriggerEngine(Config(gemini_api_key="")), MatchMemory()
    engine.objectives.update(snap)
    memory.observe(snap)
    analysis = TeamReader().render(snap, memory.kills())
    return build_match_context(snap, engine.objectives.summary_text(snap.game_time_s), "", memory.render(), analysis)


def run_simulation(config: Config, speak: bool = True) -> None:
    """Executa momentos clássicos (do nível 1 ao late game) de uma partida Mid usando a pool principal do jogador."""
    if not config.has_valid_api_key:
        print("[ERRO] Configure GEMINI_API_KEY no arquivo .env para rodar a simulação.")
        return

    my_champ = config.main_champion or "Irelia"
    engine = TriggerEngine(config)
    memory = MatchMemory()
    brain = GeminiBrain(config)
    speaker = JarvisSpeaker(config) if speak else None

    towers = [
        {"EventID": 1, "EventName": "TurretKilled", "EventTime": 900.0, "KillerName": "Arthur", "TurretKilled": "Turret_T2_C_05_A", "Assisters": []},
        {"EventID": 2, "EventName": "DragonKill", "EventTime": 1300.0, "KillerName": "InimigoJG", "DragonType": "Fire", "Assisters": []},
    ]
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
        (
            "Mid game: Barão nascendo, rotas acabaram (24:20)",
            _build_payload(1460.0, my_level=14, my_gold=800, my_hp=1900, my_max_hp=2200, my_cs=190, my_kda=(4, 3, 5), my_champion=my_champ, events=towers),
        ),
        (
            "Late game sem objetivo iminente (36:00)",
            _build_payload(2160.0, my_level=18, my_gold=900, my_hp=2600, my_max_hp=2700, my_cs=290, my_kda=(7, 5, 9), my_champion=my_champ, events=towers),
        ),
    ]

    print(f"=== SIMULAÇÃO MID ({my_champ} vs Yasuo | Lee Sin JG) ===\n")
    try:
        for title, payload in scenarios:
            snap = parse_allgamedata(payload, preferred_role="MID")
            assert snap is not None
            memory.observe(snap)
            trigger = engine.evaluate(snap)
            print(f"Cenário: {title} -> Gatilho: {trigger.kind if trigger else 'nenhum'}")
            if trigger is None:
                continue
            if trigger.line:
                print(f"  Jarvis (0 ms | sem IA): {trigger.line}\n")
                engine.mark_spoken(snap.game_time_s)
                memory.note_jarvis(snap.clock, trigger.line)
                brain.remember_spoken(snap.clock, trigger.line)
                if speaker is not None:
                    speaker.speak(trigger.line)
                    speaker.wait_idle(timeout_s=15.0)
                continue
            obj_text = engine.objectives.summary_text(snap.game_time_s)
            t0 = time.monotonic()
            try:
                decision = brain.proactive_check(snap, trigger, obj_text, capture=None, match_memory=memory.render(), force_speak=False)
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
                memory.note_jarvis(snap.clock, decision.text)
                brain.remember_spoken(snap.clock, decision.text)
                if speaker is not None:
                    speaker.speak(decision.text)
                    speaker.wait_idle(timeout_s=15.0)
    finally:
        if speaker is not None:
            speaker.close()
