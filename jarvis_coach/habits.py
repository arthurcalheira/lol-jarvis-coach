"""Hábitos que decidem elo e que o jogador não percebe no meio do jogo: farm e visão.

Tudo sai de números oficiais da partida, comparados com ele mesmo alguns minutos antes.
"""

from __future__ import annotations

from collections import deque

from .facts import my_lane
from .live_api import GameSnapshot

CONTROL_WARD_ID = 2055
SAMPLE_EVERY_S = 15.0
WINDOW_S = 240.0
SAME_TIP_GAP_S = 330.0
ANY_TIP_GAP_S = 150.0
CARRIED_WARD_S = 120.0


class Habits:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._samples: deque[tuple[float, int, float]] = deque(maxlen=40)  # (tempo, farm, placar de visão)
        self._ward_in_bag_since = -1.0
        self.last_tip_s: dict[str, float] = {}

    def observe(self, snap: GameSnapshot) -> None:
        now = snap.game_time_s
        if not self._samples or now - self._samples[-1][0] >= SAMPLE_EVERY_S:
            self._samples.append((now, snap.me.cs, snap.me.ward_score))
        if any(it.item_id == CONTROL_WARD_ID for it in snap.me.items):
            if self._ward_in_bag_since < 0 or snap.me.is_dead:
                self._ward_in_bag_since = now  # morto não tem como colocar
        else:
            self._ward_in_bag_since = -1.0

    def tip(self, snap: GameSnapshot, river_side: str) -> tuple[str, str]:
        """(tipo, frase) da dica que vale agora, ou ("", ""). `river_side`: lado do próximo objetivo."""
        now = snap.game_time_s
        if now - max(self.last_tip_s.values(), default=-999.0) < ANY_TIP_GAP_S:
            return "", ""
        for kind, line in (
            ("sentinela", self._carried_ward(now, river_side)),
            ("farm", self._farm(snap)),
            ("visao", self._vision(snap, river_side)),
        ):
            if line and now - self.last_tip_s.get(kind, -999.0) >= SAME_TIP_GAP_S:
                return kind, line
        return "", ""

    def _before(self, now: float) -> tuple[float, int, float] | None:
        """Amostra de uns quatro minutos atrás."""
        return next((s for s in self._samples if WINDOW_S <= now - s[0] + SAMPLE_EVERY_S <= WINDOW_S + 60.0), None)

    def _carried_ward(self, now: float, river_side: str) -> str:
        if self._ward_in_bag_since < 0 or now - self._ward_in_bag_since < CARRIED_WARD_S:
            return ""
        return f"Você está andando com uma sentinela de controle na bolsa. Coloca no rio de {river_side}."

    def _farm(self, snap: GameSnapshot) -> str:
        now, me, old = snap.game_time_s, snap.me, self._before(snap.game_time_s)
        if old is None or now < 360.0 or me.position in {"JUNGLE", "SUP"}:
            return ""
        recent = me.cs - old[1]
        minutes = (now - old[0]) / 60.0
        opp = snap.lane_opponent
        behind = opp.cs - me.cs if opp is not None else 0
        if recent / minutes >= 5.0 or (behind < 12 and me.cs / (now / 60.0) >= 6.5):
            return ""
        lane = my_lane(snap)
        where = f"Pega a wave do {lane} inteira" if snap.phase == "early_lane" else "Limpa uma wave de lado"
        if behind >= 12:
            return f"Seu farm está em {me.cs} e {opp.champion} tem {opp.cs}. {where} antes de rodar de novo."
        return f"Você fez só {recent} de farm em {round(minutes)} minutos. {where} antes de rodar de novo."

    def _vision(self, snap: GameSnapshot, river_side: str) -> str:
        now, old = snap.game_time_s, self._before(snap.game_time_s)
        # O placar de visão sobe sozinho enquanto há ward sua de pé: parado, não há nenhuma.
        if old is None or now < 300.0 or snap.me.ward_score - old[2] >= 0.5:
            return ""
        return f"Faz {round((now - old[0]) / 60)} minutos que seu placar de visão não sobe. Coloca uma ward no rio de {river_side}."
