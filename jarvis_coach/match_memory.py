"""Memória da partida inteira (determinística, sem IA e sem custo de API).

O modelo de voz só "lembra" do que ainda está na janela da sessão, e perde tudo quando a conexão
é refeita do zero. Aqui fica o registro completo e confiável do jogo, reconstruído a partir dos
eventos oficiais da Live Client Data API (que são cumulativos: se o Jarvis reiniciar no meio da
partida, a história volta sozinha), mais o que foi conversado por voz.
"""

from __future__ import annotations

import threading
from collections import Counter, deque
from dataclasses import dataclass

from .live_api import GameEvent, GameSnapshot, PlayerInfo, format_clock, parse_structure_name

FIGHT_GAP_S = 15.0
FIGHT_MIN_KILLS = 3
CHECKPOINT_EVERY_S = 300.0

_DRAGON_NAMES_PT = {
    "fire": "Infernal",
    "water": "do Oceano",
    "earth": "da Montanha",
    "air": "das Nuvens",
    "hextech": "Hextec",
    "chemtech": "Quimtec",
    "elder": "Ancião",
}
_LANE_NAMES_PT = {"TOP": "do Top", "MID": "do Mid", "BOT": "do Bot"}


@dataclass(frozen=True)
class KillFact:
    time_s: float
    killer: str  # campeão, "torre", "minions" ou "monstro"
    victim: str
    killer_is_ally: bool
    victim_is_ally: bool
    i_killed: bool
    i_died: bool
    i_assisted: bool
    helpers: tuple[str, ...] = ()


def group_fights(kills: list[KillFact]) -> list[list[KillFact]]:
    """Agrupa abates próximos no tempo (cada grupo é uma luta ou um abate isolado)."""
    groups: list[list[KillFact]] = []
    for kill in sorted(kills, key=lambda k: k.time_s):
        if groups and kill.time_s - groups[-1][-1].time_s <= FIGHT_GAP_S:
            groups[-1].append(kill)
        else:
            groups.append([kill])
    return groups


def _short(text: str, limit: int = 170) -> str:
    clean = " ".join(text.split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


class MatchMemory:
    """Linha do tempo da partida + conversa. Segura para uso por várias threads."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._seen_events: set[int] = set()
            self._kills: list[KillFact] = []
            self._facts: list[tuple[float, str]] = []
            self._checkpoints: list[tuple[float, str]] = []
            self._next_checkpoint_s = CHECKPOINT_EVERY_S
            self._known_items: set[tuple[str, int]] = set()
            self._items_primed = False
            self._dialog: deque[tuple[str, str, str]] = deque(maxlen=10)
            self._sightings: deque[tuple[float, str, str]] = deque(maxlen=5)
            self._synced_until_s = -1.0

    # ------------------------------------------------------------------
    # Entrada de fatos
    # ------------------------------------------------------------------
    def observe(self, snap: GameSnapshot) -> None:
        """Absorve o que há de novo em um snapshot (barato: só olha eventos ainda não vistos)."""
        with self._lock:
            names = _build_name_index(snap)
            for ev in snap.events:
                if ev.event_id in self._seen_events:
                    continue
                self._seen_events.add(ev.event_id)
                self._absorb_event(ev, snap, names)
            self._absorb_items(snap)
            self._absorb_checkpoint(snap)

    def note_player(self, clock: str, text: str) -> None:
        self._note_dialog(clock, "JOGADOR", text)

    def note_jarvis(self, clock: str, text: str) -> None:
        self._note_dialog(clock, "JARVIS", text)

    def note_sighting(self, time_s: float, champion: str, place: str) -> None:
        """Registra onde o jungler inimigo foi visto (junta leituras repetidas do mesmo lugar)."""
        with self._lock:
            if self._sightings:
                last_t, last_champ, last_place = self._sightings[-1]
                if last_champ == champion and last_place == place and time_s - last_t <= 25.0:
                    self._sightings[-1] = (time_s, champion, place)
                    return
            self._sightings.append((time_s, champion, place))

    def _note_dialog(self, clock: str, who: str, text: str) -> None:
        clean = _short(text or "")
        if clean:
            with self._lock:
                self._dialog.append((clock, who, clean))

    def _absorb_event(self, ev: GameEvent, snap: GameSnapshot, names: dict[str, PlayerInfo]) -> None:
        if ev.name == "ChampionKill":
            victim = names.get(_key(ev.victim))
            if victim is None:
                return
            killer = names.get(_key(ev.killer))
            helpers = [names[_key(a)] for a in ev.assisters if _key(a) in names]
            victim_is_ally = victim.team == snap.me.team
            self._kills.append(
                KillFact(
                    time_s=ev.time_s,
                    killer=killer.champion if killer else _describe_npc(ev.killer),
                    victim=victim.champion,
                    killer_is_ally=(killer.team == snap.me.team) if killer else not victim_is_ally,
                    victim_is_ally=victim_is_ally,
                    i_killed=killer is not None and killer.is_me,
                    i_died=victim.is_me,
                    i_assisted=any(h.is_me for h in helpers),
                    helpers=tuple(h.champion for h in helpers if not h.is_me),
                )
            )
            return

        owner = _team_word(ev, snap, names)
        if ev.name == "DragonKill":
            kind = _DRAGON_NAMES_PT.get(str(ev.extra.get("DragonType", "")).lower(), "")
            self._facts.append((ev.time_s, f"Dragão {kind}".strip() + f" {owner}"))
        elif ev.name == "HeraldKill":
            self._facts.append((ev.time_s, f"Arauto {owner}"))
        elif ev.name == "BaronKill":
            self._facts.append((ev.time_s, f"BARÃO {owner}"))
        elif ev.name in {"TurretKilled", "InhibKilled"}:
            what = "Torre" if ev.name == "TurretKilled" else "Inibidor"
            team, lane = parse_structure_name(str(ev.extra.get(ev.name, "")))
            side = "" if not team else (" ALIADA caiu" if team == snap.me.team else " inimiga caiu")
            if what == "Inibidor":
                side = side.replace("ALIADA", "ALIADO").replace("inimiga", "inimigo")
            self._facts.append((ev.time_s, f"{what} {_LANE_NAMES_PT.get(lane, '')}".strip() + (side or " caiu")))
        elif ev.name == "Ace":
            acing = str(ev.extra.get("AcingTeam", "")).upper()
            if acing in {"ORDER", "CHAOS"}:
                self._facts.append((ev.time_s, "ACE do seu time" if acing == snap.me.team else "ACE dos inimigos"))

    def _absorb_items(self, snap: GameSnapshot) -> None:
        watched = [("Você", snap.me)]
        if snap.lane_opponent is not None:
            watched.append((snap.lane_opponent.champion, snap.lane_opponent))
        for label, player in watched:
            for item in player.completed_items:
                key = (label, item.item_id)
                if key in self._known_items:
                    continue
                self._known_items.add(key)
                # Na primeira leitura não sabemos QUANDO o item foi fechado: só registra que existe.
                if self._items_primed:
                    self._facts.append((snap.game_time_s, f"{label} fechou {item.name}"))
        self._items_primed = True

    def _absorb_checkpoint(self, snap: GameSnapshot) -> None:
        if snap.game_time_s < self._next_checkpoint_s:
            return
        while self._next_checkpoint_s <= snap.game_time_s:
            self._next_checkpoint_s += CHECKPOINT_EVERY_S
        opp = snap.lane_opponent
        text = f"CS {snap.me.cs}, nv{snap.me.level}, KDA {snap.me.kda_str}"
        if opp is not None:
            text += f" (vs {opp.champion}: CS {opp.cs}, nv{opp.level}, KDA {opp.kda_str})"
        self._checkpoints.append((snap.game_time_s, text))

    # ------------------------------------------------------------------
    # Saída para os prompts
    # ------------------------------------------------------------------
    def kills(self) -> list[KillFact]:
        with self._lock:
            return list(self._kills)

    def last_fight(self, now_s: float, max_age_s: float = 25.0) -> list[KillFact]:
        """Última luta com 3+ abates terminada há no máximo `max_age_s` (ou lista vazia)."""
        with self._lock:
            groups = group_fights(self._kills)
        if not groups or len(groups[-1]) < FIGHT_MIN_KILLS:
            return []
        return groups[-1] if 0.0 <= now_s - groups[-1][-1].time_s <= max_age_s else []

    def _timeline(self) -> list[tuple[float, str]]:
        entries = list(self._facts)
        for group in group_fights(self._kills):
            if len(group) >= FIGHT_MIN_KILLS:
                entries.append((group[0].time_s, _describe_fight(group)))
                continue
            for kill in group:
                line = _describe_personal_kill(kill)
                if line:
                    entries.append((kill.time_s, line))
        entries.sort(key=lambda e: e[0])
        return entries

    def render(self, max_events: int = 14, include_dialog: bool = True) -> str:
        """Resumo compacto da partida inteira para o prompt (cerca de 300-500 tokens)."""
        with self._lock:
            lines: list[str] = []
            deaths = Counter(k.killer for k in self._kills if k.i_died)
            if deaths:
                detail = ", ".join(f"{name} {n}x" for name, n in deaths.most_common(4))
                lines.append(f"Quem te matou até agora: {detail}")
            if self._checkpoints:
                marks = [f"{format_clock(t)} {txt}" for t, txt in self._checkpoints[-4:]]
                lines.append("Evolução: " + " | ".join(marks))
            timeline = self._timeline()
            if timeline:
                shown = timeline[-max_events:]
                prefix = f"(+{len(timeline) - len(shown)} anteriores) " if len(timeline) > len(shown) else ""
                lines.append("Linha do tempo: " + prefix + " | ".join(f"{format_clock(t)} {txt}" for t, txt in shown))
            if self._sightings:
                seen = " | ".join(f"{format_clock(t)} {champ}: {place}" for t, champ, place in self._sightings)
                lines.append(f"Jungler inimigo visto em: {seen}")
            if self._dialog and include_dialog:
                lines.append("Conversa recente:")
                lines.extend(f"- [{clock}] {who}: {text}" for clock, who, text in self._dialog)
            if not lines:
                return ""
            return "MEMÓRIA DESTA PARTIDA:\n" + "\n".join(lines)

    def drain_updates(self, now_s: float) -> str:
        """Só o que aconteceu desde a última sincronia (evita repetir a história inteira na sessão Live)."""
        with self._lock:
            # Espera a luta terminar para sincronizar um resumo só, em vez de um pedaço dela.
            groups = group_fights(self._kills)
            limit = now_s
            if groups and now_s - groups[-1][-1].time_s <= FIGHT_GAP_S:
                limit = groups[-1][0].time_s - 0.01
            fresh = [(t, txt) for t, txt in self._timeline() if self._synced_until_s < t <= limit]
            self._synced_until_s = max(self._synced_until_s, limit)
        return " | ".join(f"{format_clock(t)} {txt}" for t, txt in fresh)


def _key(name: str) -> str:
    return (name or "").strip().lower().split("#", 1)[0].strip()


def _build_name_index(snap: GameSnapshot) -> dict[str, PlayerInfo]:
    index: dict[str, PlayerInfo] = {}
    for player in (*snap.enemies, *snap.allies):
        for name in (player.riot_id, player.game_name):
            if _key(name):
                index[_key(name)] = player
    return index


def _describe_npc(raw: str) -> str:
    low = (raw or "").lower()
    if "turret" in low or "obelisk" in low:
        return "torre"
    if "minion" in low:
        return "minions"
    return "monstro"


def _team_word(ev: GameEvent, snap: GameSnapshot, names: dict[str, PlayerInfo]) -> str:
    for name in (ev.killer, *ev.assisters):
        player = names.get(_key(name))
        if player is not None:
            return "do seu time" if player.team == snap.me.team else "dos inimigos"
    return "(time não identificado)"


def _describe_personal_kill(kill: KillFact) -> str:
    helpers = f" com {', '.join(kill.helpers[:2])}" if kill.helpers else ""
    if kill.i_died:
        return f"Você MORREU para {kill.killer}{helpers}"
    if kill.i_killed:
        return f"Você matou {kill.victim}{helpers}"
    if kill.i_assisted:
        return f"Você ajudou a matar {kill.victim}"
    return ""


def _describe_fight(group: list[KillFact]) -> str:
    ally_kills = sum(1 for k in group if not k.victim_is_ally)
    enemy_kills = len(group) - ally_kills
    mine = ""
    if any(k.i_died for k in group):
        killer = next(k.killer for k in group if k.i_died)
        mine = f"; você morreu para {killer}"
    my_kills = sum(1 for k in group if k.i_killed)
    if my_kills:
        mine += f"; você matou {my_kills}"
    result = "GANHA" if ally_kills > enemy_kills else "PERDIDA" if ally_kills < enemy_kills else "empatada"
    return f"Luta {result} {ally_kills}x{enemy_kills}{mine}"
