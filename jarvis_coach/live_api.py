"""Cliente leve para a Riot Live Client Data API (https://127.0.0.1:2999).

Usa exclusivamente a API local oficial exposta pelo próprio League of Legends
durante uma partida ativa. Não lê memória do processo nem injeta código.
"""

from __future__ import annotations

import json
import ssl
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from typing import Any, Callable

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

COMPLETED_ITEM_MIN_GOLD = 2200
LANE_PHASE_END_S = 840.0  # 14:00 (ou antes, quando cai a primeira torre do Mid)
LATE_GAME_START_S = 1560.0  # 26:00

# item_id -> (custo total em ouro, é bota?). Preenchido pelo catálogo do Data Dragon.
ItemLookup = Callable[[int], "tuple[int, bool, str] | None"]  # custo total, é bota?, nome em português


def format_clock(seconds: float) -> str:
    """Formata tempo de jogo em MM:SS."""
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def parse_structure_name(raw: str) -> tuple[str, str]:
    """Extrai (time dono, rota) do nome de uma torre/inibidor destruído; "" quando não reconhece.

    Aceita os dois formatos que a Riot já usou: `Turret_T2_R_03_A` / `Barracks_T2_R1` (L/C/R =
    top/mid/bot) e `Turret_TChaos_L0_P3_123` (L0/L1/L2 = bot/mid/top). O time é o dono da
    estrutura que CAIU, não quem a derrubou.
    """
    parts = (raw or "").upper().split("_")
    if len(parts) < 3:
        return "", ""
    team = {"T1": "ORDER", "TORDER": "ORDER", "T2": "CHAOS", "TCHAOS": "CHAOS"}.get(parts[1], "")
    lane_token = parts[2]
    lane = {"L0": "BOT", "L1": "MID", "L2": "TOP"}.get(lane_token, "") if parts[0] == "TURRET" else ""
    if not lane:
        lane = {"L": "TOP", "C": "MID", "R": "BOT"}.get(lane_token[:1], "")
    # Torres coladas nos inibidores laterais usam o token do Mid no formato antigo (C_06 / C_07).
    if lane_token == "C" and len(parts) > 3 and parts[3] in {"06", "07"}:
        lane = "TOP" if parts[3] == "06" else "BOT"
    return team, lane


def _norm_id(value: str | None) -> str:
    return (value or "").strip().lower()


def _base_name(value: str | None) -> str:
    return _norm_id(value).split("#", 1)[0].strip()


@dataclass(frozen=True)
class ItemInfo:
    item_id: int
    name: str
    price: int  # custo total em ouro (corrigido pelo Data Dragon quando disponível)
    count: int
    slot: int
    is_boots: bool = False
    name_pt: str = ""  # o jogo manda o nome na língua do cliente, que pode não ser português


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
        """Itens grandes fechados (fora trinket e botas)."""
        return tuple(
            it for it in self.items if it.slot != 6 and not it.is_boots and it.price >= COMPLETED_ITEM_MIN_GOLD
        )

    @property
    def is_full_build(self) -> bool:
        """Seis espaços ocupados só com itens grandes ou botas: ouro no bolso não pede mais recall."""
        slots = [it for it in self.items if it.slot != 6]
        return len(slots) >= 6 and all(it.is_boots or it.price >= COMPLETED_ITEM_MIN_GOLD for it in slots)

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
        """Fase real do jogo: a de rotas acaba às 14:00 ou quando cai uma torre do Mid."""
        if self.game_time_s >= LATE_GAME_START_S:
            return "late_game"
        if self.game_time_s >= LANE_PHASE_END_S or self.turrets_down(lane="MID"):
            return "mid_game"
        return "early_lane"

    def turrets_down(self, lane: str = "", team: str = "") -> int:
        """Quantas torres já caíram, filtrando por rota ("MID") e/ou time dono ("ORDER"/"CHAOS")."""
        count = 0
        for ev in self.events:
            if ev.name != "TurretKilled":
                continue
            owner, ev_lane = parse_structure_name(str(ev.extra.get("TurretKilled", "")))
            if (not lane or ev_lane == lane) and (not team or owner == team):
                count += 1
        return count

    @property
    def is_summoners_rift(self) -> bool:
        return self.game_mode.upper() in {"CLASSIC", "SWIFTPLAY", "PRACTICETOOL", "TUTORIAL_MODULE_1"}

    @property
    def allies_alive(self) -> int:
        return sum(1 for p in self.allies if not p.is_dead)

    @property
    def enemies_alive(self) -> int:
        return sum(1 for p in self.enemies if not p.is_dead)

    def player_by_name(self, name: str) -> PlayerInfo | None:
        """Acha o jogador citado em um evento (com ou sem #TAG)."""
        base = _base_name(name)
        if not base:
            return None
        for p in (*self.allies, *self.enemies):
            if base in {_base_name(p.riot_id), _base_name(p.game_name)}:
                return p
        return None

    def event_is_ally(self, ev: GameEvent) -> bool | None:
        """True se o evento foi do seu time, False se dos inimigos, None se não dá para saber."""
        for name in (ev.killer, *ev.assisters):
            player = self.player_by_name(name)
            if player is not None:
                return player.team == self.me.team
        return None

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
            f"Seus itens: {self.me.short_items_str()} | Feitiços escolhidos (recarga desconhecida): {', '.join(s for s in self.me.spells if s)}",
        ]

        if self.lane_opponent:
            opp = self.lane_opponent
            opp_status = f"MORTO ({int(opp.respawn_timer)}s)" if opp.is_dead else "vivo"
            lines.append(
                f"OPONENTE DE ROTA: {opp.champion} nv{opp.level} ({opp_status}) | "
                f"CS: {opp.cs} | KDA: {opp.kda_str} | Feitiços escolhidos (recarga desconhecida): {', '.join(s for s in opp.spells if s)} | "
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
            f"{e.champion}({e.position or '?'} nv{e.level} {e.kda_str} {_life_str(e)})"
            for e in self.enemies
        ]
        ally_brief = [
            f"{a.champion}({a.position or '?'} nv{a.level} {a.kda_str} {_life_str(a)})"
            for a in self.allies
        ]
        lines.append(f"VIVOS AGORA: {self.allies_alive} aliados x {self.enemies_alive} inimigos")
        lines.append("Time aliado: " + ", ".join(ally_brief))
        lines.append("Time inimigo: " + ", ".join(enemy_brief))

        if objectives_summary:
            lines.append(f"OBJETIVOS (Season 2026): {objectives_summary}")

        # Eventos recentes dos últimos 75 segundos
        recent = [ev for ev in self.events if self.game_time_s - ev.time_s <= 75 and ev.name not in {"GameStart", "MinionsSpawning"}]
        if recent:
            ev_strs = [self._describe_event(ev) for ev in recent[-6:]]
            lines.append("Eventos recentes: " + " | ".join(s for s in ev_strs if s))

        return "\n".join(lines)


    def _describe_event(self, ev: GameEvent) -> str:
        """Evento com autor e lado: 'BaronKill' sozinho não diz ao modelo se é bom ou ruim."""
        when = format_clock(ev.time_s)
        is_ally = self.event_is_ally(ev)
        owner = "" if is_ally is None else (" do SEU time" if is_ally else " do INIMIGO")
        if ev.name == "ChampionKill":
            killer, victim = self.player_by_name(ev.killer), self.player_by_name(ev.victim)
            if victim is None:
                return ""
            side = "aliado" if victim.team == self.me.team else "inimigo"
            who = "VOCÊ" if victim.is_me else f"{victim.champion} ({side})"
            return f"{when} {who} morreu para {killer.champion if killer else 'torre/minions/monstro'}"
        if ev.name in {"TurretKilled", "InhibKilled"}:
            team, lane = parse_structure_name(str(ev.extra.get(ev.name, "")))
            what = "torre" if ev.name == "TurretKilled" else "inibidor"
            side = "" if not team else (" SEU" if team == self.me.team else " INIMIGO")
            return f"{when} caiu {what} {lane}{side}".rstrip()
        if ev.name == "Ace":
            acing = str(ev.extra.get("AcingTeam", "")).upper()
            return f"{when} ACE {'do SEU time' if acing == self.me.team else 'do INIMIGO'}"
        labels = {"DragonKill": "Dragão", "BaronKill": "BARÃO", "HeraldKill": "Arauto", "HordeKill": "Larva do Vazio"}
        if ev.name in labels:
            elder = " ANCIÃO" if str(ev.extra.get("DragonType", "")).lower() == "elder" else ""
            return f"{when} {labels[ev.name]}{elder}{owner}"
        return ""


def _life_str(player: PlayerInfo) -> str:
    return f"MORTO {int(player.respawn_timer)}s" if player.is_dead else "vivo"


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


def _parse_player(raw: dict[str, Any], is_me: bool, item_lookup: ItemLookup | None = None) -> PlayerInfo:
    items_list: list[ItemInfo] = []
    for it in raw.get("items") or []:
        item_id = int(it.get("itemID", 0) or 0)
        # O `price` da Live API é o custo de COMBINAR a receita (BORK = 725g, não 3200g), então
        # o custo total vem do catálogo oficial sempre que ele já estiver carregado.
        price = int(it.get("price", 0) or 0)
        is_boots, name_pt = False, ""
        known = item_lookup(item_id) if item_lookup is not None else None
        if known is not None:
            price = max(price, known[0])
            is_boots, name_pt = known[1], known[2]
        items_list.append(
            ItemInfo(
                item_id=item_id,
                name=str(it.get("displayName", "") or ""),
                price=price,
                count=int(it.get("count", 1) or 1),
                slot=int(it.get("slot", 0) or 0),
                is_boots=is_boots,
                name_pt=name_pt,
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


def parse_allgamedata(
    payload: dict[str, Any],
    preferred_role: str = "MID",
    item_lookup: ItemLookup | None = None,
) -> GameSnapshot | None:
    """Converte o JSON bruto de /liveclientdata/allgamedata em GameSnapshot."""
    active = payload.get("activePlayer") or {}
    players_raw = payload.get("allPlayers") or []
    game_data = payload.get("gameData") or {}
    events_raw = (payload.get("events") or {}).get("Events") or []

    if not players_raw or not active:
        return None

    me_idx = _match_active_player(active, players_raw)
    players = [_parse_player(p, is_me=(i == me_idx), item_lookup=item_lookup) for i, p in enumerate(players_raw)]
    me = players[me_idx]

    # Se a API não informar posição (ex: partida personalizada/bots), usa a rota configurada
    if not me.position and preferred_role:
        me = replace(me, position=preferred_role)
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
        events=tuple(_resolve_event_names(events, players)),
        my_keystone=my_keystone,
        my_attack_range=float(stats.get("attackRange", 0.0) or 0.0),
        my_ap=float(stats.get("abilityPower", 0.0) or 0.0),
        my_ad=float(stats.get("attackDamage", 0.0) or 0.0),
        my_ability_haste=float(stats.get("abilityHaste", 0.0) or 0.0),
        my_armor=float(stats.get("armor", 0.0) or 0.0),
        my_mr=float(stats.get("magicResist", 0.0) or 0.0),
        my_move_speed=float(stats.get("moveSpeed", 0.0) or 0.0),
    )


_NPC_HINTS = ("turret", "obelisk", "minion", "sru_", "barracks", "inhib", "nexus", "shrine")


def _name_key(value: str) -> str:
    folded = unicodedata.normalize("NFKC", value or "").split("#", 1)[0].casefold()
    return "".join(c for c in folded if not c.isspace() and unicodedata.category(c) != "Cf")


def _resolve_event_names(events: list[GameEvent], players: list[PlayerInfo]) -> list[GameEvent]:
    """Troca os nomes dos eventos pelos nomes da lista de jogadores.

    Às vezes a Riot escreve o mesmo jogador de um jeito no evento e de outro na lista, e toda morte causada
    por ele parecia "torre ou minions". Se sobra um único nome sem dono e um único jogador que nunca apareceu
    nos eventos com placar compatível, os dois são a mesma pessoa.
    """
    known: dict[str, str] = {}
    for p in players:
        for name in (p.riot_id, p.game_name, p.champion):
            if _name_key(name):
                known.setdefault(_name_key(name), p.riot_id or p.game_name)
    kills = [ev for ev in events if ev.name == "ChampionKill"]
    orphans: dict[str, list[int]] = {}
    seen: set[str] = set()
    for ev in kills:
        for slot, name in ((0, ev.killer), (1, ev.victim), *((2, a) for a in ev.assisters)):
            key = _name_key(name)
            if not key or any(hint in key for hint in _NPC_HINTS):
                continue
            if key in known:
                seen.add(known[key])
            else:
                orphans.setdefault(key, [0, 0, 0])[slot] += 1
    unseen = [p for p in players if (p.riot_id or p.game_name) not in seen]
    for key, counts in orphans.items():
        fits = [p for p in unseen if [p.kills, p.deaths, p.assists] == counts]
        if len(fits) != 1:  # o placar pode estar um passo à frente ou atrás do evento
            fits = [p for p in unseen if all(abs(h - n) <= 1 for h, n in zip((p.kills, p.deaths, p.assists), counts))]
        if len(orphans) == 1 and len(unseen) == 1:
            fits = unseen
        if len(fits) == 1:
            known[key] = fits[0].riot_id or fits[0].game_name

    def fix(name: str) -> str:
        return known.get(_name_key(name), name)

    return [
        replace(ev, killer=fix(ev.killer), victim=fix(ev.victim), assisters=tuple(fix(a) for a in ev.assisters))
        for ev in events
    ]


class LiveClientAPI:
    """Consulta a Live Client Data API local do LoL sem overhead nem avisos SSL."""

    def __init__(
        self,
        url: str = "https://127.0.0.1:2999/liveclientdata/allgamedata",
        timeout_s: float = 1.0,
        item_lookup: ItemLookup | None = None,
    ):
        self.url = url
        self.timeout_s = timeout_s
        self.item_lookup = item_lookup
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
        return parse_allgamedata(raw, preferred_role=preferred_role, item_lookup=self.item_lookup)
