"""Fatos da partida que não admitem erro: quem está morto, quais torres caíram, e o que os contradiz.

O modelo recebia o placar inteiro e tinha de deduzir isso sozinho. Às vezes trocava quem estava
morto ou mandava defender uma base que ninguém estava atacando.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .live_api import GameSnapshot, PlayerInfo, parse_structure_name

LANES = ("TOP", "MID", "BOT")
LANE_OF_PT = {"TOP": "do top", "MID": "do mid", "BOT": "do bot"}
_TIER_PT = ("primeira torre", "segunda torre", "torre do inibidor")
INHIB_RESPAWN_S = 300.0


@dataclass(frozen=True)
class Towers:
    """Quantas torres de cada rota já caíram.

    Numa rota as torres só podem cair em ordem (externa, interna, inibidor), então basta contar;
    não dependemos do número que vem no nome, que a Riot já mudou.
    """

    ally: dict[str, int]
    enemy: dict[str, int]
    unknown: int = 0

    def _side(self, is_ally: bool) -> dict[str, int]:
        return self.ally if is_ally else self.enemy

    def front(self, lane: str, is_ally: bool) -> str:
        """Torre mais avançada ainda de pé na rota ("segunda torre do mid"); "" se não sobrou nenhuma."""
        down = self._side(is_ally)[lane]
        return "" if down >= 3 else f"{_TIER_PT[down]} {LANE_OF_PT[lane]}"

    def base_exposed(self, is_ally: bool) -> bool:
        return any(n >= 2 for n in self._side(is_ally).values())

    def open_lane(self, is_ally: bool) -> str:
        """Rota sem nenhuma torre até o inibidor ("" se não há)."""
        return next((lane for lane in ("MID", "TOP", "BOT") if self._side(is_ally)[lane] >= 3), "")

    def describe(self, is_ally: bool) -> str:
        side = self._side(is_ally)
        if not any(side.values()):
            return "TODAS de pé" if not self.unknown else "nenhuma queda confirmada"
        parts = []
        for lane in LANES:
            down = side[lane]
            if down:
                parts.append(f"{lane}: {down} caída(s), de pé a partir da {self.front(lane, is_ally) or 'base (rota aberta)'}")
            else:
                parts.append(f"{lane}: todas de pé")
        return "; ".join(parts)


def read_towers(snap: GameSnapshot) -> Towers:
    ally = dict.fromkeys(LANES, 0)
    enemy = dict.fromkeys(LANES, 0)
    unknown = 0
    seen: set[str] = set()
    for ev in snap.events:
        if ev.name != "TurretKilled":
            continue
        raw = str(ev.extra.get("TurretKilled", "")).upper()
        if raw in seen:
            continue
        seen.add(raw)
        if re.match(r"TURRET_T[12]_C_0[12]\b", raw.replace("_A", "")):
            continue  # torres do Nexus: não são de rota nenhuma
        team, lane = parse_structure_name(raw)
        if not team or lane not in LANES:
            unknown += 1
            continue
        side = ally if team == snap.me.team else enemy
        side[lane] = min(3, side[lane] + 1)
    return Towers(ally, enemy, unknown)


def _dead_list(players: tuple[PlayerInfo, ...]) -> str:
    dead = [f"{p.champion} (volta em {int(p.respawn_timer)}s)" for p in players if p.is_dead and not p.is_me]
    return ", ".join(dead) if dead else "nenhum"


def situation(snap: GameSnapshot) -> str:
    """Bloco curto que abre todo prompt: o que é verdade AGORA e o que por isso não faz sentido dizer."""
    me = snap.me
    lines = [f"SITUAÇÃO AGORA ({snap.clock}) — fatos exatos; ignore qualquer estado anterior a este:"]
    if me.is_dead:
        lines.append(
            f"- O JOGADOR ({me.champion}) ESTÁ MORTO e volta em {int(me.respawn_timer)}s. Fale só do que comprar e do que "
            "fazer quando ele nascer. Não mande recuar, farmar, empurrar, trocar nem wardar agora."
        )
    else:
        lines.append(f"- O JOGADOR ({me.champion}) ESTÁ VIVO, com {int(snap.hp_pct * 100)}% de vida.")
    lines.append(f"- INIMIGOS mortos: {_dead_list(snap.enemies)}. Os outros {snap.enemies_alive} inimigos estão VIVOS.")
    lines.append(f"- ALIADOS mortos (fora o jogador): {_dead_list(snap.allies)}.")
    if snap.is_summoners_rift:
        towers = read_towers(snap)
        lines.append(f"- Torres do SEU time: {towers.describe(True)}.")
        lines.append(f"- Torres INIMIGAS: {towers.describe(False)}.")
        if not towers.base_exposed(True):
            lines.append("- A base do seu time NÃO está exposta: não fale em defender base, inibidor ou Nexus.")
    return "\n".join(lines)


def _plain(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in folded if not unicodedata.combining(c))).strip()


_ACT_NOW = re.compile(
    r"\b(recu[ae]\w*|sai da lane|joga (atras|colado|perto|safe|seguro)|farm[ae]\w*|empurr[ae]\w*|pux[ae]\w*|"
    r"freez[ae]\w*|congel[ae]\w*|crash[ae]\w*|da (base|recall)|reset[ae]\w*|bate na torre)\b"
)
_AFTER_RESPAWN = re.compile(r"\b(volt|nasc|renasc|respawn|compr|depois|proxim|enquanto|time|aliad)")
_DEFEND_BASE = re.compile(r"\b(defend|segur|proteg)\w*\b.{0,30}\b(base|inibidor(es)?|nexus)\b")
_DEAD_AFTER = r".{0,12}\b(esta morto|esta morta|morto|morta|renasc\w*|nascer|respawn\w*)\b"


def contradiction(text: str, snap: GameSnapshot) -> str:
    """Motivo pelo qual a frase é impossível no estado atual, ou "" se ela não contradiz nada."""
    plain = _plain(text)
    if snap.me.is_dead and _ACT_NOW.search(plain) and not _AFTER_RESPAWN.search(plain):
        return "o jogador está morto"
    if snap.is_summoners_rift and _DEFEND_BASE.search(plain):
        towers = read_towers(snap)
        if not towers.base_exposed(True) and not towers.unknown:
            return "a base do seu time não está exposta"
    for player in snap.enemies:
        if player.is_dead:
            continue
        name = re.escape(_plain(player.champion))
        if not name:
            continue
        waiting = rf"\b(renascer|nascer|respawn|morte)( d[oae])? {name}\b"
        if re.search(rf"\b{name}\b{_DEAD_AFTER}", plain) or re.search(waiting, plain):
            return f"{player.champion} está vivo"
    return ""


_GENERIC = re.compile(
    r"\b((tenha|tome|muito) cuidado|fi(que|ca) atento|jog(a|ue) (seguro|safe|com calma)|mant(em|enha) (a calma|o foco)|"
    r"farm(a|e) (bem|com seguranca)|foc(a|o|ar|ue) (no|em) farm\w*|continu(a|e) assim|controle de wave)\b"
)


def is_generic(text: str) -> bool:
    """Conselho que serviria para qualquer partida: não vale interromper o jogador por isso."""
    plain = _plain(text)
    return bool(_GENERIC.search(plain)) or len(plain.split()) < 3
