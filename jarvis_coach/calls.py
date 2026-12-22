"""Calls prontas: frases montadas com os números exatos do jogo, sem passar por nenhuma IA.

São faladas na hora (sem esperar resposta da nuvem), não gastam cota e não conseguem inverter quem
morreu. A IA fica para o que só ela faz: ler a wave na imagem e responder ao jogador.

Regra da casa: se não há nada específico a dizer, devolva "" e o Jarvis fica calado.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .ddragon import DataDragonClient
from .facts import read_towers
from .live_api import GameSnapshot, PlayerInfo
from .mid_knowledge import has_spell, suggest_next_buy

if TYPE_CHECKING:
    from .triggers import ObjectiveWindow

# champion -> (zona do minimapa, há quantos segundos foi visto)
Sightings = dict[str, tuple[str, float]]

TOP_SIDE = frozenset({"TOP_LANE", "RIO_SUPERIOR", "SELVA_TOP_ALIADA", "SELVA_TOP_INIMIGA"})
BOT_SIDE = frozenset({"BOT_LANE", "RIO_INFERIOR", "SELVA_BOT_ALIADA", "SELVA_BOT_INIMIGA"})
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


def closes_now(snap: GameSnapshot, ddragon: DataDragonClient | None) -> str:
    """Nome do item que o ouro atual já fecha ("" se nenhum)."""
    match = re.search(r"já fecha:? ([^,(+/]+)", suggest_next_buy(snap, ddragon=ddragon), flags=re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _spend(snap: GameSnapshot, ddragon: DataDragonClient | None) -> str:
    item = closes_now(snap, ddragon)
    return f"{_gold(snap)}, fecha {item}" if item else _gold(snap)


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


def after_fight(snap: GameSnapshot, alive: list[str], soon: str, ddragon: DataDragonClient | None = None) -> str:
    """Luta acabou: o que os números permitem fazer agora."""
    allies, enemies = snap.allies_alive, snap.enemies_alive
    diff = allies - enemies
    me_back = f"Você volta em {_secs(snap.me.respawn_timer)}" if snap.me.is_dead else ""

    if diff >= 2:
        window = two_dead_window(snap.enemies)
        dead = sum(1 for e in snap.enemies if e.is_dead)
        head = f"{_NUMBERS.get(dead, dead)} deles mortos por {_secs(window)}." if dead > 1 else f"Vocês estão {allies} contra {enemies}."
        open_lane = read_towers(snap).open_lane(False)
        if window < 12.0:
            plan = "Não dá tempo de objetivo: reseta e compra."
        elif enemies == 0 and open_lane and window >= 20.0:
            plan = "Vai direto no Nexus, termina o jogo."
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
            plan = f"Leva a {target}." if target else "Entra na base com o time."
        if snap.me.is_dead:
            return f"{head} O time pode fazer isso sem você: {plan[0].lower() + plan[1:]} {me_back}."
        return f"{head} {plan}"

    if diff <= -2:
        big = next((o for o in ("Dragão Ancião", "Barão Nashor", "Dragão") if o in alive), "")
        tower = fallback_tower(snap)
        hold = f"segura a wave na {tower}" if tower else "segura a base com o time"
        if snap.me.is_dead:
            cede = f" Eles devem ir n{article(big)}: não corre pra lá sozinho." if big else ""
            return f"{me_back} com {_spend(snap, ddragon)}.{cede} Quando nascer, {hold}."
        cede = f"Não contesta {article(big)}, " if big else "Não luta agora, "
        return f"Vocês estão {allies} contra {enemies}. {cede}{hold}."

    if snap.me.is_dead:
        return ""  # a revisão da morte já cobre
    if snap.hp_pct < 0.40:
        return f"Vocês estão {allies} contra {enemies} e você com {int(snap.hp_pct * 100)}% de vida. Dá base agora{soon}."
    if snap.my_gold >= 1300 and not snap.me.is_full_build:
        return f"Luta parelha, {allies} contra {enemies}. Dá base com {_spend(snap, ddragon)}{soon}."
    return ""


def buff_taken(snap: GameSnapshot, name: str, is_ally: bool) -> str:
    if is_ally:
        target = push_target(snap)
        where = f"empurra com o time a {target}" if target else "entra na base com o time"
        return f"{name} é de vocês. Reseta rápido, compra e {where}."
    tower = fallback_tower(snap)
    where = f"na {tower}" if tower else "dentro da base"
    if snap.me.is_dead:
        return f"Eles fizeram o {name}. Você volta em {_secs(snap.me.respawn_timer)}: vai limpar wave {where}, sem lutar no rio."
    return f"Eles fizeram o {name}. Limpa wave {where} e não luta no rio."


def death_review(
    snap: GameSnapshot, killer: PlayerInfo | None, helpers: list[PlayerInfo], times: int, ddragon: DataDragonClient | None = None
) -> str:
    """O que matou, o que mudou por causa disso e o que fazer ao nascer."""
    back = f"Você volta em {_secs(snap.me.respawn_timer)}"
    item = closes_now(snap, ddragon)
    buy = f" Compra {item}." if item else ""
    if killer is None:
        return f"{back}.{buy} Essa foi pra torre ou minions: deixa a wave entrar antes de trocar."
    again = f"{times}ª morte pro {killer.champion}. " if times >= 2 else ""
    if snap.phase != "early_lane":
        who = f"{killer.champion} te pegou com {_names([h.champion for h in helpers[:2]])}. " if helpers else f"{killer.champion} te matou sozinho. "
        lesson = "Não vai pra side sem saber onde eles estão." if helpers else "Não aceita ele no um contra um agora."
        return f"{again or who}{back}.{buy} {lesson}"

    jungler = snap.enemy_jungler
    ganked = jungler is not None and (killer is jungler or jungler in helpers)
    if ganked:
        return f"{again}Foi gank do {jungler.champion}. {back}.{buy} Ward no rio antes de empurrar a wave de novo."
    if helpers:
        return f"{again}{killer.champion} teve ajuda de {_names([h.champion for h in helpers[:2]])}. {back}.{buy} Ward no rio antes de empurrar."
    lead = killer.level - snap.me.level
    if lead > 0:
        gap = f"Ele está {lead} {'nível' if lead == 1 else 'níveis'} na sua frente"
        return f"{again}{back}.{buy} {gap}: pega experiência perto da torre e não troca até igualar."
    if killer.item_gold_total - snap.me.item_gold_total >= 400:
        return f"{again}{back}.{buy} {killer.champion} tem mais item que você: só farma até igualar."
    if times >= 2:
        friend = f" sem o {snap.ally_jungler.champion} por perto" if snap.ally_jungler is not None else " sozinho"
        return f"{again}{back}.{buy} Para de aceitar troca com ele{friend}."
    if has_spell(killer, "ignite", "incendiar"):
        return f"{again}{back}.{buy} {killer.champion} tem Incendiar: não troca abaixo de metade da vida."
    return f"{again}{back}.{buy} Nível e item estão parelhos com {killer.champion}: troca só com a sua wave maior."


def objective_soon(snap: GameSnapshot, window: "ObjectiveWindow", secs: float, note: str, ddragon: DataDragonClient | None = None) -> str:
    label, side = window.label, objective_side(window.label)
    verb = "nascem" if label.startswith("Larvas") else "nasce"
    head = f"{label} {verb} em {_secs(secs)}{note}."
    if snap.me.is_dead:
        back = snap.me.respawn_timer
        if back + 25.0 <= secs:
            return f"{head} Você nasce em {_secs(back)}, dá tempo: compra e vai pro rio de {side}."
        return f"{head} Você só nasce em {_secs(back)}: não vai chegar primeiro, avisa o time pra não começar sem você."
    if snap.phase == "early_lane":
        if snap.my_gold >= 900 and secs >= 55.0:
            return f"{head} Empurra essa wave, dá base com {_spend(snap, ddragon)} e volta pelo rio de {side}."
        return f"{head} Empurra a wave do mid agora e desce primeiro pro rio de {side}." if side == "baixo" else (
            f"{head} Empurra a wave do mid agora e sobe primeiro pro rio de cima."
        )
    late_allies = sum(1 for p in snap.allies if p.is_dead and p.respawn_timer > secs - 10.0)
    late_enemies = sum(1 for p in snap.enemies if p.is_dead and p.respawn_timer > secs - 10.0)
    if late_allies - late_enemies >= 2:
        return f"{head} {_NUMBERS.get(late_allies, late_allies)} dos seus não nascem a tempo: não começa essa luta."
    if snap.my_gold >= 1300 and secs >= 55.0 and not snap.me.is_full_build:
        return f"{head} Dá base já com {_spend(snap, ddragon)} e chega antes deles no rio de {side}."
    return f"{head} Limpa a wave do mid e chega com o time no rio de {side}, com ward."


def first_gank(snap: GameSnapshot, seen: Sightings) -> str:
    name = snap.enemy_jungler.champion if snap.enemy_jungler else ""
    zone, age = seen.get(name, ("", 999.0))
    if age <= 40.0 and zone in TOP_SIDE | BOT_SIDE:
        here, away = ("cima", "baixo") if zone in TOP_SIDE else ("baixo", "cima")
        return f"{name} foi visto no lado de {here} faz {_secs(age)}. O gank vem de lá: ward em {here} e joga pro lado de {away}."
    return f"Hora do primeiro gank do {name}. Ward num rio agora e joga colado nesse lado."


def enemy_level6(snap: GameSnapshot, opp: PlayerInfo) -> str:
    return f"{opp.champion} pegou nível {opp.level} e você é {snap.me.level}. Fica fora do alcance dele até igualar."


def side_swap(snap: GameSnapshot, own_tower: bool, next_objective: str) -> str:
    side = objective_side(next_objective) if next_objective else ""
    whose = "A sua torre do bot caiu" if own_tower else "Torre do bot deles caiu"
    if not side:
        return f"{whose}. Deixa o mid pro atirador e pega uma side."
    near, far = ("bot", "top") if side == "baixo" else ("top", "bot")
    if has_spell(snap.me, "teleport", "teleporte"):
        return f"{whose}. Deixa o mid pro atirador e vai pro {far}: você tem Teleporte pr{article(next_objective)}."
    return f"{whose}. Deixa o mid pro atirador e vai pro {near}, perto d{article(next_objective)}."


def item_spike(snap: GameSnapshot, champion: str, item: str) -> str:
    enemy = next((e for e in snap.enemies if e.champion == champion), None)
    if enemy is None or enemy.is_dead and snap.me.is_dead:
        return ""
    behind = len(enemy.completed_items) - len(snap.me.completed_items)
    if behind >= 1:
        gap = "um item" if behind == 1 else f"{behind} itens"
        return f"{champion} fechou {item} e está {gap} na sua frente. Não aceita um contra um até fechar o seu."
    return f"{champion} fechou {item}. Vocês estão iguais em item agora."


def gold(snap: GameSnapshot, cannon_in_s: float | None, ddragon: DataDragonClient | None = None) -> str:
    spend = _spend(snap, ddragon)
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


def opponent_down(snap: GameSnapshot, opp: PlayerInfo, ddragon: DataDragonClient | None = None) -> str:
    """Oponente de rota morto na fase de rotas: a janela mais valiosa que o Mid tem."""
    head = f"{opp.champion} morto por {_secs(opp.respawn_timer)}."
    if snap.hp_pct < 0.30:
        return f"{head} Dá base agora, você está com {int(snap.hp_pct * 100)}% de vida."
    if snap.my_gold >= 900 and opp.respawn_timer >= 9.0:
        return f"{head} Joga a wave na torre e dá base com {_spend(snap, ddragon)}."
    return f"{head} Empurra a wave e bate na torre."


def objective_free(jungler: PlayerInfo, label: str) -> str:
    return f"{jungler.champion} morto por {_secs(jungler.respawn_timer)}, eles estão sem Smite. Chama o time pr{article(label)}."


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
