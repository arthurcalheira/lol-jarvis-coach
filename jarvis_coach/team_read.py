"""Como cada time está se comportando, calculado dos eventos oficiais (sem IA).

É a matéria-prima do estrategista: quem morre sozinho, quem carrega, se a vantagem cresce ou some.
"""

from __future__ import annotations

from collections import deque

from .live_api import GameSnapshot, PlayerInfo
from .match_memory import FIGHT_MIN_KILLS, KillFact, group_fights

SAMPLE_EVERY_S = 60.0
TREND_WINDOW_S = 300.0
RECENT_S = 480.0


def _gold(players: tuple[PlayerInfo, ...]) -> int:
    return sum(p.item_gold_total for p in players)


class TeamReader:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._samples: deque[tuple[float, int]] = deque(maxlen=8)  # (tempo, diferença de ouro em itens)

    def observe(self, snap: GameSnapshot) -> None:
        if not self._samples or snap.game_time_s - self._samples[-1][0] >= SAMPLE_EVERY_S:
            self._samples.append((snap.game_time_s, _gold(snap.allies) - _gold(snap.enemies)))

    def render(self, snap: GameSnapshot, kills: list[KillFact]) -> str:
        now = snap.game_time_s
        lines = ["LEITURA DOS TIMES (calculada dos dados do jogo):", self._gold_line(snap)]

        groups = group_fights(kills)
        fights = [g for g in groups if len(g) >= FIGHT_MIN_KILLS]
        won = sum(1 for g in fights if 2 * sum(k.victim_is_ally for k in g) < len(g))
        lost = sum(1 for g in fights if 2 * sum(k.victim_is_ally for k in g) > len(g))
        if fights:
            lines.append(f"- Lutas em grupo: seu time ganhou {won} e perdeu {lost}.")

        alone_ally: dict[str, int] = {}
        alone_enemy: dict[str, int] = {}
        for group in groups:
            if len(group) == 1 and now - group[0].time_s <= RECENT_S:
                side = alone_ally if group[0].victim_is_ally else alone_enemy
                side[group[0].victim] = side.get(group[0].victim, 0) + 1

        lines.append("- SEU time: " + "; ".join(self._player(p, snap.allies, alone_ally) for p in snap.allies))
        lines.append("- Time INIMIGO: " + "; ".join(self._player(p, snap.enemies, alone_enemy) for p in snap.enemies))
        return "\n".join(lines)

    def _gold_line(self, snap: GameSnapshot) -> str:
        diff = _gold(snap.allies) - _gold(snap.enemies)
        text = f"- Ouro em itens: seu time {_gold(snap.allies)} x {_gold(snap.enemies)} ({diff:+d})."
        old = next((s for s in self._samples if snap.game_time_s - s[0] <= TREND_WINDOW_S), None)
        if old is not None and snap.game_time_s - old[0] >= 120.0:
            change = diff - old[1]
            mins = int((snap.game_time_s - old[0]) // 60)
            trend = "estável" if abs(change) < 600 else "melhorando" if change > 0 else "piorando"
            text += f" Últimos {mins} min: {change:+d}, {trend}."
        return text

    @staticmethod
    def _player(p: PlayerInfo, team: tuple[PlayerInfo, ...], alone: dict[str, int]) -> str:
        notes = []
        team_kills = sum(x.kills for x in team)
        if team_kills >= 5:
            notes.append(f"participou de {round(100 * (p.kills + p.assists) / team_kills)}% dos abates")
        if alone.get(p.champion, 0) >= 2:
            notes.append(f"foi pego sozinho {alone[p.champion]}x nos últimos {int(RECENT_S // 60)} min")
        if p.kills - p.deaths >= 3:
            notes.append("FORTE")
        elif p.deaths - p.kills >= 3 and p.assists < 2 * p.deaths:
            notes.append("atrasado")
        who = f"{p.champion} {'(o JOGADOR) ' if p.is_me else ''}{p.position or '?'} nv{p.level} {p.kda_str}, {p.item_gold_total}g em itens"
        return who + (f" [{', '.join(notes)}]" if notes else "")
