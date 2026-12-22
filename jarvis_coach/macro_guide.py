"""Guia de macro: como decidir em cada momento da partida.

O modelo recebe só o trecho que vale agora (fase, placar, números, campeão). Mandar o guia inteiro faria
ele misturar conselho de rota com fim de jogo. Edite aqui para mudar o que o Jarvis pensa de macro.
Regras em forma de decisão ("se X, faça Y"): frase solta de motivação vira call genérica.
"""

from __future__ import annotations

from .facts import read_towers
from .live_api import GameSnapshot, PlayerInfo

AHEAD_RATIO = 0.08  # diferença de ouro em itens, relativa ao inimigo, para chamar de vantagem
MIN_TEAM_GOLD = 4000  # antes disso um único componente já pareceria vantagem

PRINCIPLES = """\
COMO PENSAR O MACRO (nesta ordem):
1. Condição de vitória: qual aliado forte vale acompanhar, qual inimigo não pode ser enfrentado de frente.
2. Próximo ponto de disputa: o objetivo ou torre que importa nos próximos 2 minutos, e se o time consegue disputar.
3. Tempo: qual wave empurrar antes, onde estar e quem precisa chegar junto. Quem chega primeiro com visão escolhe a luta.
4. Troca: se não dá para disputar, o que pegar do outro lado do mapa ao mesmo tempo. Ceder sem pegar nada é perder duas vezes.
5. Papel do jogador: a única coisa que ele, sozinho, deve fazer agora. O time do elo dele não segue plano complexo.
"""

_EARLY = """\
FASE DE ROTAS:
- Vai sair da rota (base, roam, objetivo)? Primeiro a wave entra na torre inimiga. Sair com a wave no meio dá farm e torre de graça.
- Oponente deu base ou sumiu para longe? Empurra a wave e escolhe UMA coisa: bater na torre, dar base junto ou ajudar uma rota.
- Roam só vale com três respostas "sim": a wave do Mid está na torre inimiga, o inimigo da outra rota está avançado, e \
dá para chegar sem passar por visão. Faltou uma? Fica e pega farm.
- Oponente saiu para ajudar outra rota: só segue se dá para chegar antes da luta acabar. Senão avisa e pune na torre do Mid.
- Seu jungler do seu lado: pode trocar e avançar. Seu jungler do outro lado do mapa: joga perto da sua torre.
- Morreu duas vezes para o mesmo inimigo: para de trocar com ele. Farm perto da torre, sem perder XP, e chama o jungler \
quando a wave estiver do seu lado.
- Dragão ou Larvas chegando: a wave do Mid empurrada antes é o que deixa o Mid descer ou subir primeiro.
- A primeira torre da partida dá ouro extra: com a rota ganha, derrubar a torre vale mais que perseguir abate."""

_MID = """\
MEIO DE JOGO:
- Ciclo: empurra uma wave de side, volta para perto do time, repete. Ficar parado no Mid com o time dividindo a mesma \
wave deixa todo mundo sem ouro.
- Passar do meio do mapa numa side só sabendo onde está a maioria dos inimigos. Três ou mais sumidos: empurra até o rio e volta.
- Cerca de um minuto antes do objetivo: empurra a wave mais próxima dele, gasta o ouro e chega antes com visão. Chegar \
depois, entrando no escuro, é pior que ceder.
- Inimigos agrupados de um lado e você longe: não corre atrasado. Pega torre, objetivo ou wave do lado oposto.
- Aliado sendo pego longe: não vai um por um atrás dele. Conta quem está vivo e troca por algo do outro lado.
- Torre caída abre a selva daquele lado: é por ali que se coloca visão e se pega inimigo andando sozinho."""

_LATE = """\
FIM DE JOGO:
- Uma luta decide. O jogador só se expõe em side quando nenhum objetivo grande está vivo ou para nascer, e com volta garantida.
- Ordem depois de ganhar luta: Nexus se dá para acabar; senão inibidor; senão Barão ou Ancião; senão torre. Abate a mais \
não vale perder essa janela.
- Barão: só começa com inimigos mortos (o jungler deles conta muito) ou com todos vistos longe. Se eles chegarem, vira \
para a luta em vez de terminar no Smite na sorte.
- Ancião vale mais que Barão quando os dois times ainda conseguem lutar. Ponto de Alma obriga a disputar o Dragão.
- Com Barão: waves empurradas em duas rotas e pressão na torre, sem mergulhar. Sem Barão contra Barão: limpa wave, não luta fora da torre.
- Antes da luta grande: base com o ouro gasto e elixir. Entrar com ouro parado é lutar com um item a menos."""

_AHEAD = """\
SEU TIME ESTÁ NA FRENTE:
- O perigo é devolver: nada de luta sem objetivo, mergulho em torre ou entrada na selva escura atrás de abate.
- Transforma vantagem em mapa: visão na selva deles, objetivo, torre. Deixa eles virem até você para não perder tudo.
- Quem está forte não anda sozinho; quem está fraco não puxa luta."""

_BEHIND = """\
SEU TIME ESTÁ ATRÁS:
- Não disputa objetivo de igual para igual. Cede o que está longe e pega wave, torre ou selva do outro lado.
- Luta só com número a mais, perto da sua torre, ou em cima de alguém que se adiantou sozinho.
- Limpar wave debaixo da torre ganha tempo para os itens do seu time. O inimigo na frente erra quando tenta acabar rápido."""

_EVEN = """\
JOGO PARELHO:
- Ganha quem chega primeiro no próximo objetivo com a wave empurrada e o ouro gasto. Não força luta longe disso."""

_ROLE = {
    "Irelia": "Irelia: forte sozinha na side contra um inimigo só. Puxa a atenção de dois e avisa o time para usar o outro "
    "lado. Em luta, entra depois que o controle de grupo principal deles foi gasto, nunca primeiro.",
    "Akali": "Akali: joga na side e chega pelo lado da luta, no atirador ou mago deles. Não serve para segurar torre nem abrir "
    "luta de frente; se já viram ela, espera outra entrada.",
    "Ahri": "Ahri: limpa wave rápido e se move com o jungler. Fica perto do time e procura um inimigo isolado com o charme "
    "antes do objetivo, em vez de ficar longe na side.",
}


def lead(snap: GameSnapshot) -> str:
    """"ahead", "behind" ou "even" pelo ouro em itens, que é o que decide luta."""
    ally = sum(p.item_gold_total for p in snap.allies)
    enemy = sum(p.item_gold_total for p in snap.enemies)
    if max(ally, enemy) < MIN_TEAM_GOLD:
        return "even"
    ratio = (ally - enemy) / max(1, enemy)
    return "ahead" if ratio >= AHEAD_RATIO else "behind" if ratio <= -AHEAD_RATIO else "even"


def _strong(players: tuple[PlayerInfo, ...]) -> PlayerInfo | None:
    best = max(players, key=lambda p: (p.kills - p.deaths, p.item_gold_total), default=None)
    return best if best is not None and best.kills - best.deaths >= 3 else None


def _right_now(snap: GameSnapshot) -> list[str]:
    """Regras que só existem por causa do estado exato deste instante."""
    notes: list[str] = []
    diff = snap.allies_alive - snap.enemies_alive
    if snap.me.is_dead:
        notes.append("O jogador está morto: tudo aqui serve só para decidir a compra e o primeiro passo quando ele nascer.")
    elif diff >= 2:
        notes.append("Vocês têm gente a mais: é hora de pegar objetivo ou torre já. Dar base agora joga a vantagem fora.")
    elif diff <= -2:
        notes.append("Vocês têm gente a menos: ninguém luta nem corre para objetivo até o time nascer. Só limpar wave na torre.")

    towers = read_towers(snap)
    if snap.phase != "early_lane":
        open_enemy, open_ally = towers.open_lane(False), towers.open_lane(True)
        if open_enemy:
            notes.append(f"A base inimiga está aberta pelo {open_enemy}: essa wave empurrada segura um deles em casa.")
        if open_ally:
            notes.append(f"A sua base está aberta pelo {open_ally}: alguém limpa essa wave antes de qualquer objetivo.")

    ally = _strong(tuple(p for p in snap.allies if not p.is_me))
    if ally is not None:
        notes.append(f"{ally.champion} é o aliado forte ({ally.kda_str}): jogar junto rende mais que jogada sozinha.")
    enemy = _strong(snap.enemies)
    if enemy is not None:
        notes.append(
            f"{enemy.champion} é o inimigo forte ({enemy.kda_str}): não enfrenta sozinho. Quando ele aparece longe, o outro lado do mapa é seu."
        )
    if snap.me.kills - snap.me.deaths >= 3:
        notes.append("O jogador está forte e cada morte dele devolve ouro extra: puxa a jogada, mas com o time perto.")
    return notes


def render(snap: GameSnapshot) -> str:
    """Guia para ESTE momento da partida ("" fora de Summoner's Rift)."""
    if not snap.is_summoners_rift:
        return ""
    parts = ["GUIA DE MACRO PARA ESTE MOMENTO (use para decidir; não recite):"]
    parts.append({"early_lane": _EARLY, "mid_game": _MID}.get(snap.phase, _LATE))
    parts.append({"ahead": _AHEAD, "behind": _BEHIND}.get(lead(snap), _EVEN))
    notes = _right_now(snap)
    if snap.phase != "early_lane" and snap.me.champion in _ROLE:
        notes.append(_ROLE[snap.me.champion])
    if notes:
        parts.append("NESTA PARTIDA, AGORA:\n" + "\n".join(f"- {n}" for n in notes))
    return "\n".join(parts)
