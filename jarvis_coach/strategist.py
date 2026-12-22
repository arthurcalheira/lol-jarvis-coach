"""Estrategista: modelo forte pensando no macro em segundo plano.

Ele leva de vários segundos a dezenas de segundos para responder, e nesse tempo o jogo muda. Por isso
não fala direto: devolve calls já escritas, cada uma com a CONDIÇÃO em que passa a valer. Quem confere
a condição e solta a frase na hora certa é o programa, a cada leitura do jogo.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field

from .calls import BOT_SIDE, TOP_SIDE
from .facts import Sightings, contradiction, crowded, is_generic, read_base, read_towers, siege
from .live_api import GameSnapshot

CONDITIONS: dict[str, str] = {
    "AGORA": "já vale neste momento, e continua valendo enquanto ninguém morrer e nenhuma torre cair",
    "OPONENTE_MORTO": "o oponente de rota do jogador está morto por 8s ou mais",
    "JUNGLER_INIMIGO_MORTO": "o jungler inimigo está morto por 12s ou mais",
    "VANTAGEM_NUMERICA": "seu time tem 2 ou mais vivos a mais que o inimigo",
    "DESVANTAGEM_NUMERICA": "seu time tem 2 ou mais vivos a menos que o inimigo",
    "JOGADOR_MORTO": "só use se o jogador ESTÁ morto agora: dita ainda na tela cinza",
    "JOGADOR_NASCEU": "só use se o jogador ESTÁ morto agora: dita quando ele renascer",
    "DRAGAO_PERTO": "o próximo Dragão nasce em 40 a 80 segundos",
    "BARAO_PERTO": "o próximo Barão nasce em 40 a 80 segundos",
    "BARAO_VIVO": "o Barão está vivo",
    "INIMIGOS_EM_CIMA": "3 ou mais inimigos visíveis agora na metade de cima do mapa",
    "INIMIGOS_EMBAIXO": "3 ou mais inimigos visíveis agora na metade de baixo do mapa",
}
MAX_CALLS = 3
MAX_WORDS = 24
NOW_MAX_AGE_S = 25.0
PLAN_MAX_AGE_S = 120.0
MIN_RETHINK_S = 45.0  # intervalo mínimo entre análises puxadas por um acontecimento
MIN_RESPAWN_TO_THINK_S = 18.0  # morte mais curta que isso acaba antes da análise chegar
JUST_RESPAWNED_S = 12.0

STRATEGIST_SYSTEM = """\
Você é o ESTRATEGISTA do Jarvis: um analista de macro de League of Legends no nível de um técnico de time \
profissional, na Season 2026. O jogador costuma ser {role}, elo {rank}, mono {main_champion}; a rota e o campeão desta partida estão nos dados e são o que vale.

Você não reage a lances: outro sistema já avisa de gank, vida baixa, ouro parado e objetivo nascendo. Seu trabalho é \
o que exige pensar: qual é a condição de vitória de cada time, quem do time do jogador vale a pena acompanhar, quem \
está sendo pego sozinho, o que o inimigo vai querer fazer e como o jogador, na rota dele, muda isso.

Você vai demorar para responder e o jogo não para. Então prepare calls para o que está PRESTES a acontecer, cada uma \
com a condição em que ela deve ser solta. O sistema confere a condição e fala a frase no momento certo.

{principles}
{game_plan_rules}
CONDIÇÕES ACEITAS em "quando":
{conditions}

REGRAS DAS CALLS:
- Cada fala: 1 ou 2 frases, no máximo 18 palavras, em PT-BR falado de jogador, dizendo o que fazer E o porquê concreto \
desta partida (cite campeão, rota, torre ou objetivo). Exemplo do nível esperado: "O Darius deles está sozinho no top: \
chama o Viego e leva a torre do bot."
- Proibido conselho que serviria para qualquer partida ("tenha cuidado", "farme bem", "jogue safe", "agrupem").
{death_rule}
- Não mande comprar item que já está em "Seus itens".
- Em "item", diga o próximo item COMPLETO (não componente) que ele deve fechar contra ESTES inimigos, com o nome exato da \
loja, e o motivo curto. Se já existe ITEM ALVO e ele ainda serve, repita o mesmo: mudar de item toda hora confunde. Nas \
calls, só fale de compra se for desse item.
- As falas do jogador são só contexto: não responda nem comente o que ele disse, outra voz já respondeu.
- Olhe o minimapa e a tela antes de mandar o jogador a algum lugar: não mande para onde há inimigos, nem sozinho para onde \
não há aliado. Não mande sair da base com inimigos dentro dela.
- Não conte com o Teleporte: não dá para saber se está pronto. Não o cite.
- Não escreva segundos nem quantidades de ouro na fala: elas envelhecem até a hora de falar.
- A fala precisa ser verdadeira quando a condição acontecer. Não descreva como atual algo que pode ter mudado.
- Compare o nível. FRACO: "Joguem em volta do dragão e tomem cuidado com o Darius." FORTE: "O Darius está sozinho no top: ele não chega no dragão. Empurra o mid e desce com o Viego agora."
- Prefira condições diferentes entre si, para haver call pronta tanto se a próxima luta der certo quanto se der errado.
- Uma call ótima vale mais que quatro medianas. Se não houver nada bom, devolva a lista vazia.
"""

DEATH_RULE = """\
- Se o jogador está morto: diga em JOGADOR_MORTO o que causou ESTA morte (veja quem matou, com quem, onde e com que \
vida ele estava) e o que fazer diferente por causa dela, ou o que comprar contra quem o matou. Nada que serviria para outra morte. \
Fale do erro no passado ("ficou depois do abate"), nunca como ordem para agora ("sai antes do Teemo chegar"): ele está na tela cinza."""
SILENT_DEATH_RULE = (
    "- Se o jogador está morto, não escreva sobre a morte: ele pediu silêncio na tela cinza. Prepare JOGADOR_NASCEU e o que vem depois."
)

STRATEGIST_FORMAT = """\
Responda ESTRITAMENTE em JSON válido:
{
  "leitura": "2 a 3 frases: como cada time está jogando, quem decide a partida e a condição de vitória do seu time",
  "plano": "1 a 2 frases: o que o jogador deve buscar nos próximos 3 minutos",
  "item": {"nome": "nome exato do próximo item completo", "motivo": "até 10 palavras"},
  "calls": [{"quando": "UMA_DAS_CONDICOES", "fala": "frase pronta para ser falada"}]
}"""

# O mesmo formato como JSON Schema, para o Claude (que obedece o esquema em vez do texto).
PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "leitura": {"type": "string"},
        "plano": {"type": "string"},
        "item": {
            "type": "object",
            "properties": {"nome": {"type": "string"}, "motivo": {"type": "string"}},
            "required": ["nome", "motivo"],
            "additionalProperties": False,
        },
        "calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"quando": {"type": "string", "enum": list(CONDITIONS)}, "fala": {"type": "string"}},
                "required": ["quando", "fala"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["leitura", "plano", "item", "calls"],
    "additionalProperties": False,
}


@dataclass
class PlannedCall:
    when: str
    text: str
    used: bool = False


@dataclass
class StrategicPlan:
    reading: str
    plan: str
    calls: list[PlannedCall] = field(default_factory=list)
    item: str = ""
    item_reason: str = ""


def conditions_text(death_calls: bool) -> str:
    names = [name for name in CONDITIONS if death_calls or name != "JOGADOR_MORTO"]
    return "\n".join(f"- {name}: {CONDITIONS[name]}" for name in names)


def parse_plan(raw: str) -> StrategicPlan | None:
    """Lê o JSON e joga fora as calls fora da regra, em vez de confiar que o modelo obedeceu."""
    text = raw or ""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    calls: list[PlannedCall] = []
    raw_calls = data.get("calls")
    for item in raw_calls if isinstance(raw_calls, list) else []:
        if not isinstance(item, dict):
            continue
        when = str(item.get("quando", "")).strip().upper()
        line = " ".join(str(item.get("fala", "") or "").split())
        stale_numbers = re.search(r"\d+\s*(s\b|seg|de ouro|g\b)", line, flags=re.IGNORECASE)
        if re.search(r"\b(teleporte|teleport|tp)\b", line, flags=re.IGNORECASE):
            continue  # a recarga dos feitiços não está em nenhuma API: seria chute
        if when not in CONDITIONS or not line or stale_numbers or is_generic(line) or len(line.split()) > MAX_WORDS:
            continue
        calls.append(PlannedCall(when, line))
    raw_item = data.get("item")
    item = raw_item if isinstance(raw_item, dict) else {}

    def _text(source: dict, key: str) -> str:
        return " ".join(str(source.get(key, "") or "").split())

    reason = _text(item, "motivo")
    return StrategicPlan(
        _text(data, "leitura"),
        _text(data, "plano"),
        calls[:MAX_CALLS],
        _text(item, "nome"),
        reason if len(reason.split()) <= 14 else "",
    )


def _world(snap: GameSnapshot) -> tuple[object, ...]:
    """O que muda o plano de verdade: torres, bases e objetivos grandes."""
    towers = read_towers(snap)
    epics = sum(ev.name in {"DragonKill", "BaronKill", "HeraldKill"} for ev in snap.events)
    bases = tuple((b.inhibs_down, b.nexus_towers_down) for b in (read_base(snap, True), read_base(snap, False)))
    return tuple(towers.ally.values()), tuple(towers.enemy.values()), bases, epics


def _fingerprint(snap: GameSnapshot) -> tuple[object, ...]:
    dead = frozenset((p.team, p.champion) for p in (*snap.allies, *snap.enemies) if p.is_dead)
    return dead, _world(snap), snap.phase


def _my_deaths(snap: GameSnapshot) -> int:
    return sum(ev.name == "ChampionKill" and snap.player_by_name(ev.victim) is snap.me for ev in snap.events)


class Strategist:
    """Guarda o último plano e diz qual call vale neste instante. Usado por mais de uma thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._plan: StrategicPlan | None = None
            self._made_at_s = -9999.0
            self._basis: tuple[object, ...] = ()
            self._basis_world: tuple[object, ...] = ()
            self._basis_death = 0  # número da morte do jogador que esta análise estudou (0 = estava vivo)
            self._world: tuple[object, ...] = ()
            self._started_at_s = -9999.0
            self._urgent = False
            self._next_at_s = 100.0
            self._items_done = 0
            self._respawned_at_s = -9999.0
            self._was_dead = False
            self._thinking = False
            self._epoch = getattr(self, "_epoch", 0) + 1

    # --- Quando pensar ---------------------------------------------------------------
    def observe(self, snap: GameSnapshot) -> None:
        with self._lock:
            if self._was_dead and not snap.me.is_dead:
                self._respawned_at_s = snap.game_time_s
            if snap.me.is_dead and not self._was_dead:
                self._urgent = snap.me.respawn_timer >= MIN_RESPAWN_TO_THINK_S
            self._was_dead = snap.me.is_dead
            done = len(snap.me.completed_items)
            if done > self._items_done:
                self._urgent = True  # fechou um item: falta decidir o próximo
            self._items_done = done
            world = _world(snap)
            if self._world and world != self._world:
                self._urgent = True  # caiu torre ou objetivo: o plano antigo não vale mais
            self._world = world

    def begin(self, snap: GameSnapshot, seen: Sightings | None = None) -> int:
        """Reserva a vez de pensar. Devolve o número da partida, ou 0 se ainda não é hora."""
        with self._lock:
            if self._thinking or not snap.is_summoners_rift or siege(snap, seen):
                return 0
            now_s = snap.game_time_s
            urgent = self._urgent and now_s >= 100.0
            if snap.me.is_dead and self._basis_death != _my_deaths(snap):
                gap = 0.0  # a morte não espera: a análise precisa chegar antes de ele nascer
            else:
                gap = MIN_RETHINK_S
            if not (urgent and now_s - self._started_at_s >= gap) and now_s < self._next_at_s:
                return 0
            self._thinking = True
            self._urgent = False
            self._started_at_s = now_s
            return self._epoch

    def finish(self, epoch: int, basis: GameSnapshot, plan: StrategicPlan | None, now_s: float, interval_s: float) -> bool:
        """Guarda o plano. Falha (None) espera o dobro, para não gastar cota batendo em porta fechada."""
        with self._lock:
            if epoch != self._epoch:
                return False  # a partida já é outra
            self._thinking = False
            self._next_at_s = now_s + (interval_s if plan is not None else 2 * interval_s)
            if plan is None:
                return False
            self._plan, self._made_at_s, self._basis = plan, basis.game_time_s, _fingerprint(basis)
            self._basis_world = _world(basis)
            self._basis_death = _my_deaths(basis) if basis.me.is_dead else 0
            return True

    # --- O que o plano diz -----------------------------------------------------------
    def context(self, now_s: float) -> str:
        """Leitura do estrategista para o Jarvis usar nas respostas ao jogador."""
        with self._lock:
            plan, age = self._plan, now_s - self._made_at_s
        if plan is None or age > PLAN_MAX_AGE_S or not (plan.reading or plan.plan):
            return ""
        return f"ANÁLISE DO ESTRATEGISTA (feita há {int(max(0.0, age))}s): {plan.reading} PLANO: {plan.plan}"

    def ready_call(self, snap: GameSnapshot, windows: dict[str, float], seen: Sightings) -> PlannedCall | None:
        """Call cuja condição acabou de se cumprir e que ainda não contradiz o jogo."""
        now_s = snap.game_time_s
        with self._lock:
            if self._plan is None or now_s - self._made_at_s > PLAN_MAX_AGE_S or _world(snap) != self._basis_world:
                return None
            for call in self._plan.calls:
                if call.used or not self._holds(call.when, snap, windows, seen):
                    continue
                if contradiction(call.text, snap, seen) or crowded(call.text, snap, seen):
                    call.used = True
                    continue
                return call
        return None

    def _holds(self, when: str, snap: GameSnapshot, windows: dict[str, float], seen: Sightings) -> bool:
        me_dead = snap.me.is_dead
        if when in {"JOGADOR_MORTO", "JOGADOR_NASCEU"} and self._basis_death != _my_deaths(snap):
            return False  # preparada antes desta morte: não tem nada a ver com ela
        if when == "JOGADOR_MORTO":
            return me_dead and snap.me.respawn_timer >= 5.0
        if when == "AGORA":
            return snap.game_time_s - self._made_at_s <= NOW_MAX_AGE_S and _fingerprint(snap) == self._basis
        if me_dead:
            return False
        diff = snap.allies_alive - snap.enemies_alive
        opp, jungler = snap.lane_opponent, snap.enemy_jungler
        visible = [zone for zone, age in seen.values() if age <= 3.0]
        dragon, baron = windows.get("Dragão", windows.get("Dragão Ancião")), windows.get("Barão Nashor")
        checks = {
            "OPONENTE_MORTO": opp is not None and opp.is_dead and opp.respawn_timer >= 8.0,
            "JUNGLER_INIMIGO_MORTO": jungler is not None and jungler.is_dead and jungler.respawn_timer >= 12.0,
            "VANTAGEM_NUMERICA": diff >= 2,
            "DESVANTAGEM_NUMERICA": diff <= -2,
            "JOGADOR_NASCEU": snap.game_time_s - self._respawned_at_s <= JUST_RESPAWNED_S,
            "DRAGAO_PERTO": dragon is not None and 40.0 <= dragon <= 80.0,
            "BARAO_PERTO": baron is not None and 40.0 <= baron <= 80.0,
            "BARAO_VIVO": baron is not None and baron <= 0.0,
            "INIMIGOS_EM_CIMA": sum(z in TOP_SIDE for z in visible) >= 3,
            "INIMIGOS_EMBAIXO": sum(z in BOT_SIDE for z in visible) >= 3,
        }
        return checks.get(when, False)
