"""Cliente leve para a Riot Live Client Data API (https://127.0.0.1:2999).

Usa exclusivamente a API local oficial exposta pelo próprio League of Legends
durante uma partida ativa. Não lê memória do processo nem injeta código.
"""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

POSITION_ALIASES = {
    "MIDDLE": "MID",
    "MID": "MID",
    "TOP": "TOP",
    "JUNGLE": "JUNGLE",
    "BOTTOM": "ADC",
    "BOT": "ADC",
    "UTILITY": "SUP",
    "SUPPORT": "SUP",
}

ROLE_TO_API_POS = {
    "MID": "MIDDLE",
    "TOP": "TOP",
    "JUNGLE": "JUNGLE",
    "ADC": "BOTTOM",
    "SUP": "UTILITY",
}

# Nomes de feitiços de Smite em inglês e português para detectar jungler
# mesmo em partidas customizadas/bots onde o campo `position` vem vazio.
SMITE_HINTS = ("smite", "golpear")


def format_clock(seconds: float) -> str:
    """Formata tempo de jogo em MM:SS."""
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def _norm_id(value: str | None) -> str:
    return (value or "").strip().lower()


def _base_name(value: str | None) -> str:
    return _norm_id(value).split("#", 1)[0].strip()


@dataclass(frozen=True)
class ItemInfo:
    item_id: int
    name: str
    price: int
    count: int
    slot: int


@dataclass(frozen=True)
class PlayerInfo:
    champion: str
    team: str  # "ORDER" (azul) ou "CHAOS" (vermelho)
    position: str  # "MID", "TOP", "JUNGLE", "ADC", "SUP" ou ""
    riot_id: str
    game_name: str
    level: int
    is_dead: bool
    respawn_timer: float
    kills: int
    deaths: int
    assists: int
    cs: int
    ward_score: float
    items: tuple[ItemInfo, ...]
    spells: tuple[str, str]
    is_me: bool = False
    raw_champion_name: str = ""

    @property
    def item_gold_total(self) -> int:
        return sum(it.price * max(1, it.count) for it in self.items if it.slot != 6)

    @property
    def completed_items(self) -> tuple[ItemInfo, ...]:
        """Itens grandes fechados (preço >= 2200, fora trinket)."""
        return tuple(it for it in self.items if it.slot != 6 and it.price >= 2200)

    @property
    def has_smite(self) -> bool:
        joined = " ".join(self.spells).lower()
        return any(h in joined for h in SMITE_HINTS)

    @property
    def kda_str(self) -> str:
        return f"{self.kills}/{self.deaths}/{self.assists}"

    def short_items_str(self) -> str:
        names = [it.name for it in self.items if it.slot != 6 and it.name]
        return ", ".join(names) if names else "sem itens"


@dataclass(frozen=True)
class GameEvent:
    event_id: int
    name: str
    time_s: float
    killer: str = ""
    victim: str = ""
    assisters: tuple[str, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GameSnapshot:
    game_time_s: float
    game_mode: str
    map_name: str
    me: PlayerInfo
    my_gold: float
    my_hp: float
    my_max_hp: float
    my_resource: float
    my_max_resource: float
    my_resource_type: str
    my_abilities: dict[str, int]
    allies: tuple[PlayerInfo, ...]
    enemies: tuple[PlayerInfo, ...]
    lane_opponent: PlayerInfo | None
    enemy_jungler: PlayerInfo | None
    ally_jungler: PlayerInfo | None
    events: tuple[GameEvent, ...]
    my_keystone: str = ""
    my_attack_range: float = 0.0
    my_ap: float = 0.0
    my_ad: float = 0.0
    my_ability_haste: float = 0.0
    my_armor: float = 0.0
    my_mr: float = 0.0
    my_move_speed: float = 0.0

    @property
    def clock(self) -> str:
        return format_clock(self.game_time_s)

    @property
    def hp_pct(self) -> float:
        if self.my_max_hp <= 0:
            return 1.0
        return max(0.0, min(1.0, self.my_hp / self.my_max_hp))

    @property
    def resource_pct(self) -> float:
        if self.my_max_resource <= 0:
            return 1.0
        return max(0.0, min(1.0, self.my_resource / self.my_max_resource))

    @property
    def cs_per_min(self) -> float:
        if self.game_time_s < 60:
            return 0.0
        return round(self.me.cs / (self.game_time_s / 60.0), 1)

    @property
    def side_pt(self) -> str:
        return "Lado Azul (baixo/esquerda)" if self.me.team == "ORDER" else "Lado Vermelho (cima/direita)"

    @property
    def phase(self) -> str:
        if self.game_time_s < 870:  # até 14:30 (fim das placas / fase de rotas)
            return "early_lane"
        if self.game_time_s < 1560:  # até 26:00
            return "mid_game"
        return "late_game"

    def to_compact_context(self, objectives_summary: str = "") -> str:
        """Gera um resumo enxuto (~250-350 tokens) para enviar ao Gemini Live / Helium."""
        keystone_part = f" | Runa: {self.my_keystone}" if self.my_keystone else ""
        ab_str = "/".join(f"{k}{self.my_abilities.get(k, 0)}" for k in ("Q", "W", "E", "R"))
        lines: list[str] = [
            f"Tempo: {self.clock} | Fase: {self.phase} | Modo: {self.game_mode} | {self.side_pt}",
            (
                f"VOCÊ ({self.me.position or 'MID'}): {self.me.champion} nv{self.me.level} ({ab_str}){keystone_part} | "
                f"Vida {int(self.hp_pct * 100)}% ({int(self.my_hp)}/{int(self.my_max_hp)}) | "
                f"{self.my_resource_type} {int(self.resource_pct * 100)}% | "
                f"Ouro no bolso: {int(self.my_gold)}g | CS: {self.me.cs} ({self.cs_per_min}/min) | "
                f"KDA: {self.me.kda_str} | Morto: {'SIM (' + str(int(self.me.respawn_timer)) + 's)' if self.me.is_dead else 'NÃO'}"
            ),
            f"Seus itens: {self.me.short_items_str()} | Feitiços: {', '.join(s for s in self.me.spells if s)}",
        ]

        if self.lane_opponent:
            opp = self.lane_opponent
            opp_status = f"MORTO ({int(opp.respawn_timer)}s)" if opp.is_dead else "vivo"
            lines.append(
                f"OPONENTE DE ROTA: {opp.champion} nv{opp.level} ({opp_status}) | "
                f"CS: {opp.cs} | KDA: {opp.kda_str} | Feitiços: {', '.join(s for s in opp.spells if s)} | "
                f"Itens: {opp.short_items_str()}"
            )

        if self.enemy_jungler:
            ej = self.enemy_jungler
            ej_status = f"MORTO ({int(ej.respawn_timer)}s)" if ej.is_dead else "vivo"
            lines.append(
                f"JUNGLER INIMIGO: {ej.champion} nv{ej.level} ({ej_status}) | "
                f"KDA: {ej.kda_str} | Itens: {ej.short_items_str()}"
            )

        if self.ally_jungler:
            aj = self.ally_jungler
            aj_status = f"MORTO ({int(aj.respawn_timer)}s)" if aj.is_dead else "vivo"
            lines.append(f"JUNGLER ALIADO: {aj.champion} nv{aj.level} ({aj_status}) | KDA: {aj.kda_str}")

        # Resumo compacto dos times (quem está forte/feedado e builds)
        ally_kills = sum(p.kills for p in self.allies)
        enemy_kills = sum(p.kills for p in self.enemies)
        ally_gold_items = sum(p.item_gold_total for p in self.allies)
        enemy_gold_items = sum(p.item_gold_total for p in self.enemies)
        lines.append(
            f"PLACAR: Aliados {ally_kills} x {enemy_kills} Inimigos | "
            f"Ouro em itens: {ally_gold_items}g vs {enemy_gold_items}g"
        )

        enemy_brief = [
            f"{e.champion}({e.position or '?'} nv{e.level} {e.kda_str} {'MORTO' if e.is_dead else 'vivo'})"
            for e in self.enemies
        ]
        ally_brief = [
            f"{a.champion}({a.position or '?'} nv{a.level} {a.kda_str} {'MORTO' if a.is_dead else 'vivo'})"
            for a in self.allies
        ]
        lines.append("Time aliado: " + ", ".join(ally_brief))
        lines.append("Time inimigo: " + ", ".join(enemy_brief))

        if objectives_summary:
            lines.append(f"OBJETIVOS (Season 2026): {objectives_summary}")

        # Eventos recentes dos últimos 75 segundos
        recent = [ev for ev in self.events if self.game_time_s - ev.time_s <= 75 and ev.name not in {"GameStart", "MinionsSpawning"}]
        if recent:
            ev_strs = [f"{format_clock(ev.time_s)} {ev.name}" for ev in recent[-5:]]
            lines.append("Eventos recentes: " + " | ".join(ev_strs))

        return "\n".join(lines)


def _match_active_player(active: dict[str, Any], players_raw: list[dict[str, Any]]) -> int:
    """Encontra o índice do jogador ativo em allPlayers (compatível com Riot ID e SummonerName)."""
    active_ids = {
        _norm_id(active.get("riotId")),
        _norm_id(active.get("summonerName")),
    } - {""}
    active_base = {
        _base_name(active.get("riotIdGameName")),
        _base_name(active.get("riotId")),
        _base_name(active.get("summonerName")),
    } - {""}

    for idx, p in enumerate(players_raw):
        p_ids = {_norm_id(p.get("riotId")), _norm_id(p.get("summonerName"))} - {""}
        if active_ids & p_ids:
            return idx

    for idx, p in enumerate(players_raw):
        p_bases = {
            _base_name(p.get("riotIdGameName")),
            _base_name(p.get("riotId")),
            _base_name(p.get("summonerName")),
        } - {""}
        if active_base & p_bases:
            return idx

    # Fallback para partidas contra bots ou Streamer Mode onde o nome difere
    for idx, p in enumerate(players_raw):
        if not p.get("isBot", False):
            return idx
    return 0


def _parse_player(raw: dict[str, Any], is_me: bool) -> PlayerInfo:
    items_list: list[ItemInfo] = []
    for it in raw.get("items") or []:
        items_list.append(
            ItemInfo(
                item_id=int(it.get("itemID", 0) or 0),
                name=str(it.get("displayName", "") or ""),
                price=int(it.get("price", 0) or 0),
                count=int(it.get("count", 1) or 1),
                slot=int(it.get("slot", 0) or 0),
            )
        )

    scores = raw.get("scores") or {}
    spells_raw = raw.get("summonerSpells") or {}
    s1 = str((spells_raw.get("summonerSpellOne") or {}).get("displayName", "") or "")
    s2 = str((spells_raw.get("summonerSpellTwo") or {}).get("displayName", "") or "")

    raw_pos = str(raw.get("position", "") or "").upper()
    norm_pos = POSITION_ALIASES.get(raw_pos, "")

    riot_id = str(raw.get("riotId") or raw.get("summonerName") or "")
    game_name = str(raw.get("riotIdGameName") or riot_id.split("#", 1)[0])

    return PlayerInfo(
        champion=str(raw.get("championName", "Desconhecido") or "Desconhecido"),
        team=str(raw.get("team", "ORDER") or "ORDER"),
        position=norm_pos,
        riot_id=riot_id,
        game_name=game_name,
        level=int(raw.get("level", 1) or 1),
        is_dead=bool(raw.get("isDead", False)),
        respawn_timer=float(raw.get("respawnTimer", 0.0) or 0.0),
        kills=int(scores.get("kills", 0) or 0),
        deaths=int(scores.get("deaths", 0) or 0),
        assists=int(scores.get("assists", 0) or 0),
        cs=int(scores.get("creepScore", 0) or 0),
        ward_score=float(scores.get("wardScore", 0.0) or 0.0),
        items=tuple(items_list),
        spells=(s1, s2),
        is_me=is_me,
        raw_champion_name=str(raw.get("rawChampionName", "") or ""),
    )


def _find_jungler(team_players: list[PlayerInfo]) -> PlayerInfo | None:
    for p in team_players:
        if p.position == "JUNGLE":
            return p
    for p in team_players:
        if p.has_smite:
            return p
    return None


def _find_lane_opponent(me: PlayerInfo, enemies: list[PlayerInfo], preferred_role: str) -> PlayerInfo | None:
    target_role = me.position or preferred_role
    for e in enemies:
        if e.position == target_role:
            return e
    # Em partidas contra bots, position costuma vir vazio: evita escolher o jungler
    non_junglers = [e for e in enemies if not e.has_smite]
    return non_junglers[0] if non_junglers else (enemies[0] if enemies else None)


def parse_allgamedata(payload: dict[str, Any], preferred_role: str = "MID") -> GameSnapshot | None:
    """Converte o JSON bruto de /liveclientdata/allgamedata em GameSnapshot."""
    active = payload.get("activePlayer") or {}
    players_raw = payload.get("allPlayers") or []
    game_data = payload.get("gameData") or {}
    events_raw = (payload.get("events") or {}).get("Events") or []

    if not players_raw or not active:
        return None

    me_idx = _match_active_player(active, players_raw)
    players = [_parse_player(p, is_me=(i == me_idx)) for i, p in enumerate(players_raw)]
    me = players[me_idx]

    # Se a API não informar posição (ex: partida personalizada/bots), usa a rota configurada
    if not me.position and preferred_role:
        me = PlayerInfo(
            champion=me.champion,
            team=me.team,
            position=preferred_role,
            riot_id=me.riot_id,
            game_name=me.game_name,
            level=me.level,
            is_dead=me.is_dead,
            respawn_timer=me.respawn_timer,
            kills=me.kills,
            deaths=me.deaths,
            assists=me.assists,
            cs=me.cs,
            ward_score=me.ward_score,
            items=me.items,
            spells=me.spells,
            is_me=True,
            raw_champion_name=me.raw_champion_name,
        )
        players[me_idx] = me

    allies = [p for p in players if p.team == me.team]
    enemies = [p for p in players if p.team != me.team]

    stats = active.get("championStats") or {}
    abilities_raw = active.get("abilities") or {}
    my_abilities: dict[str, int] = {}
    for key in ("Q", "W", "E", "R"):
        ab = abilities_raw.get(key) or {}
        my_abilities[key] = int(ab.get("abilityLevel", 0) or 0)

    full_runes = active.get("fullRunes") or {}
    keystone_obj = full_runes.get("keystone") or {}
    my_keystone = str(keystone_obj.get("displayName", "") or "")

    events: list[GameEvent] = []
    for ev in events_raw:
        extra = {
            k: v
            for k, v in ev.items()
            if k not in {"EventID", "EventName", "EventTime", "KillerName", "VictimName", "Assisters"}
        }
        events.append(
            GameEvent(
                event_id=int(ev.get("EventID", 0) or 0),
                name=str(ev.get("EventName", "") or ""),
                time_s=float(ev.get("EventTime", 0.0) or 0.0),
                killer=str(ev.get("KillerName", "") or ""),
                victim=str(ev.get("VictimName", "") or ""),
                assisters=tuple(str(a) for a in (ev.get("Assisters") or [])),
                extra=extra,
            )
        )

    return GameSnapshot(
        game_time_s=float(game_data.get("gameTime", 0.0) or 0.0),
        game_mode=str(game_data.get("gameMode", "CLASSIC") or "CLASSIC"),
        map_name=str(game_data.get("mapName", "Map11") or "Map11"),
        me=me,
        my_gold=float(active.get("currentGold", 0.0) or 0.0),
        my_hp=float(stats.get("currentHealth", 0.0) or 0.0),
        my_max_hp=float(stats.get("maxHealth", 0.0) or 0.0),
        my_resource=float(stats.get("resourceValue", 0.0) or 0.0),
        my_max_resource=float(stats.get("resourceMax", 0.0) or 0.0),
        my_resource_type=str(stats.get("resourceType", "MANA") or "MANA"),
        my_abilities=my_abilities,
        allies=tuple(allies),
        enemies=tuple(enemies),
        lane_opponent=_find_lane_opponent(me, enemies, preferred_role),
        enemy_jungler=_find_jungler(enemies),
        ally_jungler=_find_jungler(allies),
        events=tuple(events),
        my_keystone=my_keystone,
        my_attack_range=float(stats.get("attackRange", 0.0) or 0.0),
        my_ap=float(stats.get("abilityPower", 0.0) or 0.0),
        my_ad=float(stats.get("attackDamage", 0.0) or 0.0),
        my_ability_haste=float(stats.get("abilityHaste", 0.0) or 0.0),
        my_armor=float(stats.get("armor", 0.0) or 0.0),
        my_mr=float(stats.get("magicResist", 0.0) or 0.0),
        my_move_speed=float(stats.get("moveSpeed", 0.0) or 0.0),
    )


class LiveClientAPI:
    """Consulta a Live Client Data API local do LoL sem overhead nem avisos SSL."""

    def __init__(self, url: str = "https://127.0.0.1:2999/liveclientdata/allgamedata", timeout_s: float = 1.0):
        self.url = url
        self.timeout_s = timeout_s
        # A Riot usa certificado autoassinado no servidor local (127.0.0.1:2999).
        self._ssl_ctx = ssl._create_unverified_context()

    def fetch_raw(self) -> dict[str, Any] | None:
        """Retorna o JSON bruto ou None se nenhuma partida estiver ativa."""
        req = urllib.request.Request(self.url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s, context=self._ssl_ctx) as resp:
                if resp.status != 200:
                    return None
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            return None

    def fetch_snapshot(self, preferred_role: str = "MID") -> GameSnapshot | None:
        raw = self.fetch_raw()
        if not raw:
            return None
        return parse_allgamedata(raw, preferred_role=preferred_role)
