"""Calls prontas: frases montadas com os números exatos do jogo, sem passar por nenhuma IA.

São faladas na hora (sem esperar resposta da nuvem), não gastam cota e não conseguem inverter quem
morreu. A IA fica para o que só ela faz: ler a wave na imagem e responder ao jogador.

Regra da casa: se não há nada específico a dizer, devolva "" e o Jarvis fica calado.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .build_plan import BuildPlan
from .facts import Sightings, crowded, my_lane, read_base, read_towers, siege
from .live_api import GameSnapshot, PlayerInfo
from .minimap_tracker import ZONE_AT_PT, MapFight

if TYPE_CHECKING:
    from .triggers import ObjectiveWindow

TOP_SIDE = frozenset({"TOP_LANE", "RIO_SUPERIOR", "SELVA_TOP_ALIADA", "SELVA_TOP_INIMIGA"})
BOT_SIDE = frozenset({"BOT_LANE", "RIO_INFERIOR", "SELVA_BOT_ALIADA", "SELVA_BOT_INIMIGA"})
JOIN_DISTANCE = 0.30  # uns 10 segundos andando: dá para chegar com a luta ainda viva
_NUMBERS = {2: "Dois", 3: "Três", 4: "Quatro", 5: "Cinco"}


def _secs(value: float) -> str:
    return f"{int(value)} segundos"


def _gold(snap: GameSnapshot) -> str:
    return f"{int(snap.my_gold) // 50 * 50} de ouro"


def _names(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} e {items[-1]}"


def article(label: str) -> str:
    return f"as {label}" if label.startswith("Larvas") else f"o {label}"


def objective_side(label: str) -> str:
    return "baixo" if "Dragão" in label else "cima"


def _spend(snap: GameSnapshot, build: BuildPlan | None) -> str:
    """Quanto ouro ele tem e no que gastar."""
    item = build.buys_now(snap) if build is not None else ""
    if not item:
        return _gold(snap)
    if build is not None and build.target and item != build.target:
        return f"{_gold(snap)}, compra {item}"
    return f"{_gold(snap)}, fecha {item}"


def two_dead_window(players: tuple[PlayerInfo, ...]) -> float:
    """Por quanto tempo ainda haverá pelo menos dois deles mortos (ou um, se só um morreu)."""
    timers = sorted((p.respawn_timer for p in players if p.is_dead), reverse=True)
    return timers[min(1, len(timers) - 1)] if timers else 0.0


def push_target(snap: GameSnapshot) -> str:
    """Próxima torre inimiga a bater: a rota mais avançada (empate: Mid)."""
    towers = read_towers(snap)
    lanes = sorted(("MID", "TOP", "BOT"), key=lambda lane: -towers.enemy[lane])
    return next((t for t in (towers.front(lane, False) for lane in lanes) if t), "")


def fallback_tower(snap: GameSnapshot) -> str:
    """Torre do Mid em que dá para segurar a wave."""
    return read_towers(snap).front("MID", True)


def base_attacked(snap: GameSnapshot, under: str) -> str:
    """Única call que importa quando eles estão dentro da base."""
    if under == "nexus":
        return "Estão no seu Nexus! Volta agora e limpa os minions."
    return f"Eles entraram na sua base, {snap.allies_alive} contra {snap.enemies_alive}. Volta e defende com o time."


def _way_in(snap: GameSnapshot) -> str:
    """Rota por onde a base inimiga já está aberta ("" se nenhuma)."""
    down = read_base(snap, False).inhibs_down
    return (down[0] if down else read_towers(snap).open_lane(False)).lower()


BASE_RECOVERY_S = 45.0  # torre do inibidor caiu agora: a wave que a derrubou ainda está lá dentro


def after_fight(
    snap: GameSnapshot, alive: list[str], soon: str, build: BuildPlan | None = None, seen: Sightings | None = None
) -> str:
    """Luta acabou com o jogador vivo: o que os números permitem fazer agora."""
    allies, enemies = snap.allies_alive, snap.enemies_alive
    diff = allies - enemies
    seen = seen or {}
    if snap.me.is_dead:
        return ""  # morto, quem fala é a análise feita depois da morte

    if diff >= 2:
        window = two_dead_window(snap.enemies)
        dead = sum(1 for e in snap.enemies if e.is_dead)
        head = f"{_NUMBERS.get(dead, dead)} deles mortos por {_secs(window)}." if dead > 1 else f"Vocês estão {allies} contra {enemies}."
        open_lane = read_towers(snap).open_lane(False)
        if window < 12.0:
            return ""
        if read_base(snap, False).nexus_towers_down or (enemies == 0 and open_lane and window >= 20.0):
            plan = "Vai direto no Nexus, termina o jogo."
        elif dead >= 3 and window >= 20.0 and snap.hp_pct >= 0.30 and (lane := _way_in(snap)):
            plan = f"Entra pelo {lane} com o time e termina o jogo."
        elif read_base(snap, True).last_loss_age_s <= BASE_RECOVERY_S:
            plan = "Eles acabaram de abrir sua base: limpa a wave dela antes de sair."
        elif snap.hp_pct < 0.45:
            plan = "Você está com pouca vida: dá base enquanto o time pega o mapa."
        elif "Dragão Ancião" in alive:
            plan = "Dragão Ancião agora."
        elif "Barão Nashor" in alive and window >= 20.0 and allies >= 3:
            plan = "Barão agora."
        elif "Dragão" in alive:
            plan = "Dragão agora."
        elif "Arauto do Vale" in alive:
            plan = "Arauto agora."
        else:
            target = push_target(snap)
            if target.startswith("torre do inibidor") and window < 25.0:
                return ""  # eles nascem ao lado dela: não dá tempo de derrubar e sair
            plan = f"Leva a {target}." if target else "Entra na base com o time."
        return f"{head} {plan}"

    if diff <= -2:
        head = f"{allies} contra {enemies}, não luta."
        if siege(snap, seen):
            return f"{head} Fica dentro da base limpando minion."
        tower = fallback_tower(snap)
        hold = f"Segura a wave na {tower}." if tower else ""
        if not hold or crowded(hold, snap, seen):
            return f"{head} Espera o time nascer dentro da base."
        return f"{head} {hold}"

    if snap.hp_pct < 0.40:
        return f"Você está com {int(snap.hp_pct * 100)}% de vida. Dá base agora{soon}."
    if snap.my_gold >= 1300 and not snap.me.is_full_build:
        return f"Luta parelha. Dá base com {_spend(snap, build)}{soon}."
    return ""


def buff_taken(snap: GameSnapshot, name: str, is_ally: bool) -> str:
    if snap.me.is_dead:
        return ""
    if is_ally:
        target = push_target(snap)
        where = f"empurra com o time a {target}" if target else "entra na base com o time"
        return f"{name} é de vocês. Dá base, compra e {where}."
    tower = fallback_tower(snap)
    return f"Eles fizeram o {name}. Limpa wave {f'na {tower}' if tower else 'dentro da base'} e não luta no rio."


def objective_soon(
    snap: GameSnapshot, window: "ObjectiveWindow", secs: float, note: str, build: BuildPlan | None = None
) -> str:
    label, side = window.label, objective_side(window.label)
    verb = "nascem" if label.startswith("Larvas") else "nasce"
    head = f"{label} {verb} em {_secs(secs)}{note}."
    if snap.phase == "early_lane":
        if side == "cima" and my_lane(snap) == "bot":
            return ""  # do outro lado do mapa: não é objetivo do bot na fase de rotas
        if snap.my_gold >= 900 and secs >= 55.0:
            return f"{head} Empurra essa wave, dá base com {_spend(snap, build)} e volta pelo rio de {side}."
        return f"{head} Empurra a wave do {my_lane(snap)} antes de {'descer' if side == 'baixo' else 'subir'}."
    late_allies = sum(1 for p in snap.allies if p.is_dead and p.respawn_timer > secs - 10.0)
    late_enemies = sum(1 for p in snap.enemies if p.is_dead and p.respawn_timer > secs - 10.0)
    if late_allies - late_enemies >= 2:
        return f"{head} {_NUMBERS.get(late_allies, late_allies)} dos seus não nascem a tempo: não começa essa luta."
    if snap.my_gold >= 1300 and secs >= 55.0 and not snap.me.is_full_build:
        return f"{head} Dá base já com {_spend(snap, build)}."
    partner = snap.ally_jungler
    if partner is None or partner.is_dead or partner.is_me:
        return ""
    return f"{head} Só entra no rio junto com {partner.champion}."


def first_gank(snap: GameSnapshot, seen: Sightings) -> str:
    name = snap.enemy_jungler.champion if snap.enemy_jungler else ""
    zone, age = seen.get(name, ("", 999.0))
    if age <= 40.0 and zone in TOP_SIDE | BOT_SIDE:
        here, away = ("cima", "baixo") if zone in TOP_SIDE else ("baixo", "cima")
        return f"{name} foi visto no lado de {here} faz {_secs(age)}. O gank vem de lá: ward em {here} e joga pro lado de {away}."
    return f"Hora do primeiro gank de {name}. Ward num rio agora e joga colado nesse lado."


def enemy_level6(snap: GameSnapshot, opp: PlayerInfo) -> str:
    return f"{opp.champion} pegou nível {opp.level} e você é {snap.me.level}. Fica longe até igualar."


def item_spike(snap: GameSnapshot, champion: str, item: str) -> str:
    enemy = next((e for e in snap.enemies if e.champion == champion), None)
    if enemy is None or enemy.is_dead and snap.me.is_dead:
        return ""
    behind = len(enemy.completed_items) - len(snap.me.completed_items)
    if behind < 1:
        return ""  # item igual não muda nada que o jogador vá fazer
    return f"{champion} fechou {item}, {'um item' if behind == 1 else f'{behind} itens'} na sua frente. Evita o um contra um."


def gold(snap: GameSnapshot, cannon_in_s: float | None, build: BuildPlan | None = None) -> str:
    spend = _spend(snap, build)
    if snap.phase != "early_lane":
        return f"Você tem {spend}, e nenhum objetivo agora. Dá base."
    if cannon_in_s is not None:
        return f"Canhão chega em {_secs(cannon_in_s)} e você tem {spend}. Joga essa wave na torre e dá base."
    return f"Você tem {spend}. Joga a próxima wave na torre e dá base."


def low_hp(snap: GameSnapshot, seen: Sightings) -> str:
    name = snap.enemy_jungler.champion if snap.enemy_jungler else ""
    zone, age = seen.get(name, ("", 999.0))
    where = " de cima" if zone in TOP_SIDE else " de baixo" if zone in BOT_SIDE else ""
    warn = f" {name} apareceu no lado{where} faz {_secs(age)}." if where and age <= 20.0 else ""
    return f"{int(snap.hp_pct * 100)}% de vida e {_gold(snap)}. Sai da lane e dá base.{warn}"


def opponent_down(snap: GameSnapshot, opp: PlayerInfo, build: BuildPlan | None = None) -> str:
    """Oponente de rota morto na fase de rotas: a janela mais valiosa que o Mid tem."""
    head = f"{opp.champion} fora por {_secs(opp.respawn_timer)}."
    if snap.hp_pct < 0.30:
        return f"{head} Dá base agora, você está com {int(snap.hp_pct * 100)}% de vida."
    if snap.my_gold >= 900 and opp.respawn_timer >= 9.0:
        return f"{head} Joga a wave na torre e dá base com {_spend(snap, build)}."
    return f"{head} Empurra a wave e bate na torre."


def objective_free(jungler: PlayerInfo, label: str) -> str:
    return f"{jungler.champion} fora por {_secs(jungler.respawn_timer)}, eles estão sem Smite. Chama o time pr{article(label)}."


def map_numbers(snap: GameSnapshot, seen: Sightings, alive: list[str]) -> str:
    """Três ou mais inimigos vistos AGORA no mesmo lado: o outro lado do mapa é a jogada."""
    now = {c: zone for c, (zone, age) in seen.items() if age <= 3.0}
    top = [c for c, z in now.items() if z in TOP_SIDE]
    bot = [c for c, z in now.items() if z in BOT_SIDE]
    if len(top) >= 3 and not bot:
        there, group, lane, prizes = "em cima", top, "BOT", ("Dragão Ancião", "Dragão")
    elif len(bot) >= 3 and not top:
        there, group, lane, prizes = "embaixo", bot, "TOP", ("Barão Nashor", "Arauto do Vale")
    else:
        return ""
    prize = next((p for p in prizes if p in alive), "")
    target = read_towers(snap).front(lane, False)
    if prize and snap.allies_alive >= 4:
        plan = f"Chama o time pr{article(prize)}."
    elif target:
        plan = f"Pressiona a {target}."
    else:
        return ""
    return f"{_NUMBERS[min(5, len(group))]} deles {there}: {_names(sorted(group)[:3])}. {plan}"


def item_ready(snap: GameSnapshot, build: BuildPlan) -> str:
    """O ouro chegou no item que ele está fazendo."""
    if snap.phase == "early_lane":
        return f"Você já tem ouro pra fechar {build.target}. Joga essa wave na torre e dá base."
    return f"Você já tem ouro pra fechar {build.target}. Dá base agora."


def shop_while_dead(snap: GameSnapshot, build: BuildPlan) -> str:
    """Tela cinza: só a compra, em poucas palavras."""
    if build.missing_gold(snap) == 0:
        return f"Fecha {build.target}."
    part = build.buys_now(snap)
    return f"Compra {part}, rumo a {build.target}." if part else ""


def next_item(snap: GameSnapshot, build: BuildPlan) -> str:
    order = "próximo" if snap.me.completed_items else "primeiro"
    why = build.reason.strip().rstrip(".")
    return f"Seu {order} item é {build.target}{f': {why}' if why else ''}."


def fight_elsewhere(snap: GameSnapshot, fight: MapFight) -> str:
    """Teamfight visível no minimapa e o jogador fora dela."""
    place, there, against = ZONE_AT_PT.get(fight.zone, "no mapa"), len(fight.allies), len(fight.enemies)
    if fight.distance <= JOIN_DISTANCE:
        if snap.hp_pct < 0.40:
            return ""
        if there + 1 >= against:
            return f"Teamfight {place}, {there} de vocês contra {against}. Vai pra lá agora."
        return f"Luta {place}, {there} contra {against}. Não entra nessa."
    if against < 3:
        return ""
    target = push_target(snap)
    return f"{_NUMBERS.get(against, against)} deles estão lutando {place} e você está longe. Bate na {target} agora." if target else ""
