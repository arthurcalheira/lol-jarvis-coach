"""Fatos da partida que não admitem erro: quem está morto, quais torres caíram, e o que os contradiz.

O modelo recebia o placar inteiro e tinha de deduzir isso sozinho. Às vezes trocava quem estava
morto ou mandava defender uma base que ninguém estava atacando.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .live_api import COMPLETED_ITEM_MIN_GOLD, GameSnapshot, PlayerInfo, parse_structure_name

LANES = ("TOP", "MID", "BOT")
LANE_OF_PT = {"TOP": "do top", "MID": "do mid", "BOT": "do bot"}
_TIER_PT = ("primeira torre", "segunda torre", "torre do inibidor")
INHIB_RESPAWN_S = 300.0
NEXUS_TOWER_RESPAWN_S = 180.0

# champion -> (zona do minimapa, há quantos segundos foi visto)
Sightings = dict[str, tuple[str, float]]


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


# Torres do Nexus: `Turret_TOrder_L1_P4_...` / `_P5_` no formato atual e `Turret_T1_C_01_A` / `_02_` no antigo.
_NEXUS_TOWER = re.compile(r"TURRET_(T(ORDER|CHAOS)_L1_P[45]|T[12]_C_0[12])(_|$)")
_INHIB_TOWER = re.compile(r"TURRET_(T(ORDER|CHAOS)_L[0-2]_P1|T[12]_(C_0[367]|[LR]_01))(_|$)")


@dataclass(frozen=True)
class Base:
    """O que já caiu dentro de uma base e há quanto tempo foi a última queda."""

    inhibs_down: tuple[str, ...] = ()
    nexus_towers_down: int = 0
    last_loss_age_s: float = 9999.0


def read_base(snap: GameSnapshot, is_ally: bool) -> Base:
    now = snap.game_time_s
    inhibs: dict[str, float] = {}
    nexus = 0
    last = -9999.0
    for ev in snap.events:
        if ev.name not in {"InhibKilled", "TurretKilled"}:
            continue
        raw = str(ev.extra.get(ev.name, "")).upper()
        team, lane = parse_structure_name(raw.replace("INHIB_", "TURRET_", 1))
        if not team or (team == snap.me.team) != is_ally:
            continue
        if ev.name == "InhibKilled":
            inhibs[lane] = ev.time_s
        elif _NEXUS_TOWER.match(raw):
            nexus += now - ev.time_s < NEXUS_TOWER_RESPAWN_S
        elif not _INHIB_TOWER.match(raw):
            continue
        last = max(last, ev.time_s)
    down = tuple(lane for lane in LANES if lane in inhibs and now - inhibs[lane] < INHIB_RESPAWN_S)
    return Base(down, nexus, now - last)


def _their_base_is_open(snap: GameSnapshot) -> bool:
    return bool(read_base(snap, False).inhibs_down or read_towers(snap).open_lane(False))


def siege(snap: GameSnapshot, seen: Sightings | None = None) -> str:
    """A base do jogador está sendo atacada AGORA? "nexus" (o jogo pode acabar), "base" ou "" (não)."""
    if not snap.is_summoners_rift or snap.enemies_alive == 0:
        return ""
    if snap.allies_alive - snap.enemies_alive >= 2 and _their_base_is_open(snap) and not read_base(snap, True).nexus_towers_down:
        return ""  # dois deles batendo na nossa base enquanto o time termina o jogo: voltar é perder a vitória
    base = read_base(snap, True)
    inside = sum(zone == "BASE_ALIADA" and age <= 5.0 for zone, age in (seen or {}).values())
    if base.nexus_towers_down and (base.last_loss_age_s <= 45.0 or inside):
        return "nexus"
    if base.last_loss_age_s <= 20.0 or (inside >= 2 and read_towers(snap).base_exposed(True)):
        return "base"
    return ""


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
        if _NEXUS_TOWER.match(raw):
            continue  # não são de rota nenhuma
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


def my_lane(snap: GameSnapshot) -> str:
    """Rota do jogador NESTA partida ("mid", "top", "bot"): ele não joga sempre de Mid."""
    return {"TOP": "top", "ADC": "bot", "SUP": "bot"}.get(snap.me.position, "mid")


def boots_are_hidden(snap: GameSnapshot) -> bool:
    """A missão de rota do ADC tira a bota dos 6 espaços, e o jogo deixa de listá-la: não dá para dizer que falta."""
    return snap.me.position == "ADC" and snap.game_time_s >= 600.0 and not any(it.is_boots for it in snap.me.items)


def situation(snap: GameSnapshot, seen: Sightings | None = None) -> str:
    """Bloco curto que abre todo prompt: o que é verdade AGORA e o que por isso não faz sentido dizer."""
    me = snap.me
    under = siege(snap, seen)
    lines = [f"SITUAÇÃO AGORA ({snap.clock}) — fatos exatos; ignore qualquer estado anterior a este:"]
    if under:
        what = "O SEU NEXUS: o jogo pode acabar em segundos" if under == "nexus" else "A SUA BASE"
        lines.append(f"- OS INIMIGOS ESTÃO ATACANDO {what}. Nada mais importa: não fale de objetivo, side, compra ou rotação.")
    if me.position not in {"MID", ""}:
        lines.append(
            f"- NESTA PARTIDA o jogador é {me.position} ({me.champion}, rota: {my_lane(snap)}), NÃO é o Mid. Fale da rota e da função dele."
        )
    if any(it.name and it.name_pt and it.name.lower() != it.name_pt.lower() for it in me.items):
        lines.append("- O cliente do jogador está em INGLÊS: diga nomes de itens e runas em inglês, como ele vê na loja.")
    if boots_are_hidden(snap):
        lines.append("- O jogo não lista a bota do ADC nesta fase: ele provavelmente JÁ TEM. Não mande comprar bota.")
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
        for is_ally, whose in ((True, "SEU time"), (False, "time INIMIGO")):
            base = read_base(snap, is_ally)
            if base.inhibs_down or base.nexus_towers_down:
                lost = [f"inibidor do {lane}" for lane in base.inhibs_down]
                if base.nexus_towers_down:
                    lost.append(f"{base.nexus_towers_down} torre(s) do Nexus")
                lines.append(f"- Base do {whose} sem: {', '.join(lost)}.")
        if has_teleport(me):
            lines.append("- O Teleporte foi escolhido, mas NÃO dá para saber se está pronto: nunca diga que ele está.")
        if not towers.base_exposed(True):
            lines.append("- A base do seu time NÃO está exposta: não fale em defender base, inibidor ou Nexus.")
    return "\n".join(lines)


def has_teleport(player: PlayerInfo) -> bool:
    return "telep" in " ".join(player.spells).lower()


def plain_text(text: str) -> str:
    """Minúsculas, sem acento nem pontuação: a forma em que as frases são comparadas."""
    folded = unicodedata.normalize("NFKD", text.lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in folded if not unicodedata.combining(c))).strip()


_ACT_NOW = re.compile(
    r"\b(recu[ae]\w*|sai da lane|joga (atras|colado|perto|safe|seguro)|farm[ae]\w*|empurr[ae]\w*|pux[ae]\w*|"
    r"freez[ae]\w*|congel[ae]\w*|crash[ae]\w*|da (base|recall)|reset[ae]\w*|bate na torre)\b"
)
_AFTER_RESPAWN = re.compile(r"\b(volt|nasc|renasc|respawn|compr|depois|proxim|enquanto|time|aliad)")
_DEFEND_BASE = re.compile(r"\b(defend|segur|proteg)\w*\b.{0,30}\b(base|inibidor(es)?|nexus)\b")
_DEAD_AFTER = r".{0,12}\b(esta morto|esta morta|morto|morta|renasc\w*|(?<!ao )nascer|respawn\w*)\b"


def contradiction(text: str, snap: GameSnapshot, seen: Sightings | None = None) -> str:
    """Motivo pelo qual a frase é impossível no estado atual, ou "" se ela não contradiz nada."""
    plain = plain_text(text)
    if snap.me.is_dead and _ACT_NOW.search(plain) and not _AFTER_RESPAWN.search(plain):
        return "o jogador está morto"
    under = siege(snap, seen)
    if under and _FAR_FROM_BASE.search(plain) and not _HOME.search(plain):
        return "os inimigos estão dentro da base"
    if under == "nexus" and _FAR_OBJECTIVE.search(plain):
        return "o Nexus está sendo atacado"
    if _TELEPORT_READY.search(plain):
        return "não dá para saber se o Teleporte está pronto"
    if snap.is_summoners_rift and _DEFEND_BASE.search(plain):
        towers = read_towers(snap)
        if not towers.base_exposed(True) and not towers.unknown:
            return "a base do seu time não está exposta"
    owned = _tells_to_buy_owned(plain, snap)
    if owned:
        return f"o jogador já tem {owned}"
    for player in snap.enemies:
        if player.is_dead:
            continue
        name = re.escape(plain_text(player.champion))
        if not name:
            continue
        waiting = rf"\b(renascer|nascer|respawn|morte)( d[oae])? {name}\b"
        if re.search(rf"\b{name}\b{_DEAD_AFTER}", plain) or re.search(waiting, plain):
            return f"{player.champion} está vivo"
    return ""


_BUY = (
    r"\b(?:fech(?:a|e|ar)|compr(?:a|e|ar)|peg(?:a|ue|ar)|termin(?:a|e|ar)|complet(?:a|e|ar)|mont(?:a|e|ar)|faz|faca)"
    r"(?: (?:o|a|os|as|logo|agora|ja|sua|seu|suas|seus|teu|tua))*"
)


def finished_items(snap: GameSnapshot) -> list[str]:
    """Itens prontos e botas do jogador: comprar outro igual nunca é conselho."""
    return [
        it.name
        for it in snap.me.items
        if it.slot != 6 and it.name and (it.price > 300 if it.is_boots else it.price >= COMPLETED_ITEM_MIN_GOLD)
    ]


def _tells_to_buy_owned(plain: str, snap: GameSnapshot) -> str:
    if boots_are_hidden(snap) and re.search(rf"{_BUY} (?:botas?|grevas)\b", plain):
        return "bota (o jogo não lista a do ADC)"
    # A frase pode vir em português e o cliente estar em inglês: compara com os dois nomes.
    translated = {it.name: it.name_pt for it in snap.me.items if it.name_pt}
    for item in finished_items(snap):
        full = plain_text(item)
        names = [full, plain_text(translated.get(item, ""))]
        tail = full.split()[-2:]  # "Rei Destruído" para "Espada do Rei Destruído"
        if len(tail) == 2 and tail[0] not in {"de", "da", "do", "das", "dos"}:
            names.append(" ".join(tail))
        if any(len(n.split()) >= 2 and re.search(rf"{_BUY} {re.escape(n)}\b", plain) for n in names):
            return item
    return ""


_FAR_OBJECTIVE = re.compile(r"\b(barao|dragao|anciao|arauto|larvas?)\b")
_FAR_FROM_BASE = re.compile(r"\b(barao|dragao|anciao|arauto|larvas?|rio|side|top|bot|selva)\b")
_HOME = re.compile(r"\b(nexus|base|inibidor(es)?)\b")
_TELEPORT_READY = re.compile(r"\b((tem|com|usa|guarda|guardando|guardado|seu) (o )?(flash e )?(teleporte|tp)|(teleporte|tp) (pront|guardad|dispon))")

_PLACES: tuple[tuple[str, frozenset[str], str], ...] = (
    (r"rio de cima|barao|arauto|larvas?", frozenset({"RIO_SUPERIOR"}), "no rio de cima"),
    (r"rio de baixo|dragao|anciao", frozenset({"RIO_INFERIOR"}), "no rio de baixo"),
    (r"mid", frozenset({"MID_LANE"}), "no mid"),
    (r"top", frozenset({"TOP_LANE"}), "no top"),
    (r"bot", frozenset({"BOT_LANE"}), "no bot"),
)
_GO = (
    r"(?:vai|va|sobe|desce|corre|volta|entra|limpa|empurra|puxa|pressiona|bate|leva|pega|segura|faz|forca|comeca|"
    r"nasce(?:r|ndo)?)"
)


def crowded(text: str, snap: GameSnapshot, seen: Sightings) -> str:
    """A frase manda o jogador para um lugar onde os inimigos acabaram de ser vistos? Diz quem está lá."""
    plain = plain_text(text)
    if re.search(r"\b(com o time|junto|juntos|todo mundo|chama)\b", plain) and snap.allies_alive >= snap.enemies_alive:
        return ""
    for pattern, zones, where in _PLACES:
        going = re.search(rf"(.{{0,18}})\b{_GO}\b(?: \w+){{0,7}}? (?:{pattern})\b", plain)
        if going is None or re.search(r"\b(nao|nem|sem|evita)\b", going.group(1)):
            continue
        there = [c for c, (zone, age) in seen.items() if zone in zones and age <= 12.0]
        opponent = snap.lane_opponent.champion if snap.lane_opponent is not None else ""
        if snap.phase == "early_lane":
            there = [c for c in there if c != opponent or where != "no mid"]  # o oponente está sempre lá
        if len(there) >= 2 or (len(there) == 1 and where in {"no top", "no bot"} and _beats_me(there[0], snap)):
            return f"{' e '.join(there[:3])} {'estão' if len(there) > 1 else 'está'} {where}"
    return ""


def _beats_me(champion: str, snap: GameSnapshot) -> bool:
    """Já matou o jogador nesta partida ou tem bem mais item."""
    enemy = next((e for e in snap.enemies if e.champion == champion), None)
    if enemy is None:
        return False
    killed_me = any(
        ev.name == "ChampionKill" and snap.player_by_name(ev.killer) is enemy and snap.player_by_name(ev.victim) is snap.me
        for ev in snap.events
    )
    return killed_me or enemy.item_gold_total - snap.me.item_gold_total >= 1000


_GENERIC = re.compile(
    r"\b((tenha|tome|muito) cuidado|fi(que|ca) atento|jog(a|ue) (seguro|safe|com calma)|mant(em|enha) (a calma|o foco)|"
    r"farm(a|e) (bem|com seguranca)|foc(a|o|ar|ue) (no|em) farm\w*|continu(a|e) assim|controle de wave)\b"
)


def is_generic(text: str) -> bool:
    """Conselho que serviria para qualquer partida: não vale interromper o jogador por isso."""
    plain = plain_text(text)
    return bool(_GENERIC.search(plain)) or len(plain.split()) < 3


def _words(text: str) -> set[str]:
    clean = re.sub(r"[^a-zà-ú0-9\s]", " ", text.lower())
    return {w for w in clean.split() if len(w) >= 3}


def is_repetitive(candidate: str, recent_lines: list[str], threshold: float = 0.68) -> bool:
    """A frase é praticamente uma das anteriores?"""
    words = _words(candidate)
    if not words:
        return True
    return any(
        len(words & prev) / float(max(len(words), len(prev))) >= threshold for prev in map(_words, recent_lines) if prev
    )
