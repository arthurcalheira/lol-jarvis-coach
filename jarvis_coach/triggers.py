"""Motor determinístico de gatilhos proativos (foco Mid) e timers da Season 2026.

Timers oficiais de Summoner's Rift na Season 2026 (Patch 26.1+):
- Dragão Elemental: nasce às 05:00, renasce a cada 05:00; após Alma (4 dragões de um time),
  Dragão Ancião nasce em 06:00 e renasce a cada 06:00.
- Larvas do Vazio (Void Grubs): nascem uma única vez às 08:00 e saem às 14:45.
- Arauto do Vale (Rift Herald): nasce às 15:00 e sai às 19:45.
- Barão Nashor: nasce às 20:00 e renasce a cada 06:00.
- Atakhan foi removido na Season 2026.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from . import calls
from .build_plan import BuildPlan
from .config import Config
from .facts import Sightings, contradiction, crowded, is_repetitive, read_towers, siege
from .habits import Habits
from .live_api import GameEvent, GameSnapshot, format_clock
from .mid_knowledge import analyze_wave_clock
from .minimap_tracker import MapFight
from .strategist import PlannedCall, Strategist

DRAGON_FIRST_SPAWN_S = 300.0
DRAGON_RESPAWN_S = 300.0
ELDER_RESPAWN_S = 360.0

GRUBS_SPAWN_S = 480.0
GRUBS_DESPAWN_S = 885.0

HERALD_SPAWN_S = 900.0
HERALD_DESPAWN_S = 1185.0

BARON_FIRST_SPAWN_S = 1200.0
BARON_RESPAWN_S = 360.0


@dataclass(frozen=True)
class ObjectiveWindow:
    key: str
    label: str
    spawn_time_s: float
    alive: bool

    def seconds_until(self, now_s: float) -> float:
        return self.spawn_time_s - now_s


@dataclass(frozen=True)
class CoachTrigger:
    kind: str  # ex.: MATCH_START, AFTER_FIGHT, OBJECTIVE_SOON, WAVE_CHECK
    reason: str = ""  # instrução para a IA (só quando não há `line`)
    needs_vision: bool = False
    priority: str = "normal"  # "alta" ou "normal"
    line: str = ""  # frase pronta: é falada como está, na hora, sem IA


def _call(kind: str, line: str, priority: str = "alta") -> CoachTrigger | None:
    return CoachTrigger(kind=kind, priority=priority, line=line) if line else None


class ObjectiveTracker:
    """Calcula janelas de objetivos da Season 2026 a partir dos eventos da Live API."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._processed_ids: set[int] = set()
        self.ally_dragons: int = 0
        self.enemy_dragons: int = 0
        self.soul_claimed: bool = False
        self.next_dragon_time_s: float = DRAGON_FIRST_SPAWN_S
        self.grubs_killed: int = 0
        self.herald_killed: bool = False
        self.next_baron_time_s: float = BARON_FIRST_SPAWN_S

    def update(self, snap: GameSnapshot) -> None:
        for ev in snap.events:
            if ev.event_id in self._processed_ids:
                continue
            self._processed_ids.add(ev.event_id)

            if ev.name == "DragonKill":
                is_ally = snap.event_is_ally(ev)
                dragon_type = str(ev.extra.get("DragonType", "")).lower()
                if dragon_type == "elder" or self.soul_claimed:
                    self.soul_claimed = True
                    self.next_dragon_time_s = ev.time_s + ELDER_RESPAWN_S
                else:
                    if is_ally:
                        self.ally_dragons += 1
                    elif is_ally is False:
                        self.enemy_dragons += 1
                    if self.ally_dragons >= 4 or self.enemy_dragons >= 4:
                        self.soul_claimed = True
                        self.next_dragon_time_s = ev.time_s + ELDER_RESPAWN_S
                    else:
                        self.next_dragon_time_s = ev.time_s + DRAGON_RESPAWN_S
            elif ev.name == "HordeKill":
                self.grubs_killed += 1
            elif ev.name == "HeraldKill":
                self.herald_killed = True
            elif ev.name == "BaronKill":
                self.next_baron_time_s = ev.time_s + BARON_RESPAWN_S

    def active_windows(self, now_s: float) -> list[ObjectiveWindow]:
        windows: list[ObjectiveWindow] = []

        # Dragão / Ancião
        dragon_label = "Dragão Ancião" if self.soul_claimed else "Dragão"
        windows.append(
            ObjectiveWindow(
                key=f"dragon_{int(self.next_dragon_time_s)}",
                label=dragon_label,
                spawn_time_s=self.next_dragon_time_s,
                alive=now_s >= self.next_dragon_time_s,
            )
        )

        # Larvas do Vazio (8:00 até 14:45, spawn único)
        if self.grubs_killed < 3 and now_s < GRUBS_DESPAWN_S:
            windows.append(
                ObjectiveWindow(
                    key="grubs_480",
                    label="Larvas do Vazio",
                    spawn_time_s=GRUBS_SPAWN_S,
                    alive=now_s >= GRUBS_SPAWN_S,
                )
            )

        # Arauto (15:00 até 19:45)
        if not self.herald_killed and GRUBS_DESPAWN_S - 90 <= now_s < HERALD_DESPAWN_S:
            windows.append(
                ObjectiveWindow(
                    key="herald_900",
                    label="Arauto do Vale",
                    spawn_time_s=HERALD_SPAWN_S,
                    alive=now_s >= HERALD_SPAWN_S,
                )
            )

        # Barão Nashor (20:00+)
        if now_s >= HERALD_DESPAWN_S - 120:
            windows.append(
                ObjectiveWindow(
                    key=f"baron_{int(self.next_baron_time_s)}",
                    label="Barão Nashor",
                    spawn_time_s=self.next_baron_time_s,
                    alive=now_s >= self.next_baron_time_s,
                )
            )

        return windows

    def summary_text(self, now_s: float) -> str:
        parts: list[str] = [f"Dragões: SEU time {self.ally_dragons} x {self.enemy_dragons} INIMIGO{self.soul_note()}"]
        for w in self.active_windows(now_s):
            if w.alive:
                parts.append(f"{w.label} VIVO")
            else:
                remaining = int(w.seconds_until(now_s))
                if remaining <= 180:
                    parts.append(f"{w.label} em {remaining}s ({format_clock(w.spawn_time_s)})")
                else:
                    parts.append(f"{w.label} só às {format_clock(w.spawn_time_s)}")
        return " | ".join(parts)

    def soul_note(self) -> str:
        if self.ally_dragons >= 4:
            return " (SEU time tem a ALMA)"
        if self.enemy_dragons >= 4:
            return " (INIMIGO tem a ALMA)"
        notes = []
        if self.ally_dragons == 3:
            notes.append("SEU time em ponto de alma")
        if self.enemy_dragons == 3:
            notes.append("INIMIGO em ponto de alma")
        return f" ({', '.join(notes)})" if notes else ""


class CombatMonitor:
    """Percebe quando o jogador está lutando, para o Jarvis calar a boca na hora certa.

    A Live API não informa combate, então ele é inferido por perda brusca de vida entre leituras e
    por abates recentes. Na fase de rotas só conta luta do próprio jogador (briga no bot não cala o
    Mid); depois dela, dois abates seguidos em qualquer lugar já indicam teamfight.
    """

    HP_DROP_FRACTION = 0.10
    HP_WINDOW_S = 4.0  # somar uns segundos pega o dano que chega aos poucos
    CALM_AFTER_DAMAGE_S = 6.0
    CALM_AFTER_KILL_S = 7.0

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._hp: deque[tuple[float, float]] = deque(maxlen=12)
        self.last_damage_s = -999.0
        self._busy_until_s = -1.0

    def observe(self, snap: GameSnapshot) -> None:
        now_s = snap.game_time_s
        if snap.me.is_dead or snap.my_max_hp <= 0 or (self._hp and now_s < self._hp[-1][0]):
            self._hp.clear()
        else:
            peak = max((hp for t, hp in self._hp if now_s - t <= self.HP_WINDOW_S), default=snap.my_hp)
            if (peak - snap.my_hp) / snap.my_max_hp >= self.HP_DROP_FRACTION and snap.my_hp < self._hp[-1][1]:
                self.last_damage_s = now_s
                self._busy_until_s = max(self._busy_until_s, now_s + self.CALM_AFTER_DAMAGE_S)
            self._hp.append((now_s, snap.my_hp))

        recent = [ev for ev in snap.events if ev.name == "ChampionKill" and 0.0 <= now_s - ev.time_s <= 12.0]
        if not recent:
            return
        is_teamfight = snap.phase != "early_lane" and len(recent) >= 2
        relevant = recent if is_teamfight else [ev for ev in recent if _involves_me(snap, ev)]
        if relevant:
            last = max(ev.time_s for ev in relevant)
            self._busy_until_s = max(self._busy_until_s, last + self.CALM_AFTER_KILL_S)

    def in_combat(self, now_s: float) -> bool:
        return now_s < self._busy_until_s


def _involves_me(snap: GameSnapshot, ev: GameEvent) -> bool:
    for name in (ev.killer, ev.victim, *ev.assisters):
        player = snap.player_by_name(name)
        if player is not None and player.is_me:
            return True
    return False


class TriggerEngine:
    """Decide o momento certo de acionar o Jarvis proativamente sem gerar spam.

    `evaluate` sempre atualiza o estado (objetivos, combate, itens), mas só CONSOME um aviso quando
    `can_speak=True`. Assim um alerta único (ex.: Barão em 60s) não se perde porque o Jarvis estava
    ocupado ou silenciado naquele instante.
    """

    # Estado dos avisos que só saem uma vez (devolvido por `release` se a fala for descartada)
    _ONE_SHOTS = (
        "_match_start_sent", "_first_gank_warned", "_enemy_lvl6_warned", "_pending_spike",
        "_last_item_spike_s", "_handled_fight_end_s", "_warned_objectives", "_handled_events",
        "_opponent_down_used", "_jungler_down_used", "_last_map_call_s", "_last_siege_call_s",
        "_item_ready_said", "_item_named", "_last_fight_call_s",
    )
    ITEM_SPIKE_TTL_S = 45.0
    STRATEGY_GAP_S = 60.0
    REPEAT_WINDOW_S = 120.0
    GOAL_LOCK_S = 45.0

    def __init__(self, config: Config) -> None:
        self.config = config
        self.objectives = ObjectiveTracker()
        self.combat = CombatMonitor()
        self.build = BuildPlan()
        self.habits = Habits()
        self.map_fight: Callable[[], MapFight | None] = lambda: None  # preenchido pelo rastreador do minimapa
        self.sightings: Callable[[], Sightings] = dict  # preenchido pelo rastreador do minimapa
        self.strategist = Strategist()
        self._strategy_call: PlannedCall | None = None
        self.reset()

    def reset(self) -> None:
        self._consumed: tuple[CoachTrigger, dict[str, tuple[Any, Any]]] | None = None
        self.objectives.reset()
        self.combat.reset()
        self.strategist.reset()
        self.build.reset()
        self.habits.reset()
        self._item_ready_said = 0
        self._item_named = 0
        self._last_fight_call_s: float = -999.0
        self._fight_seen_s: float = -999.0
        self._opponent_down_used = False
        self._jungler_down_used = False
        self._last_map_call_s: float = -999.0
        self._last_game_time_s: float = -1.0
        self._match_start_sent: bool = False
        self._first_gank_warned: bool = False
        self._enemy_lvl6_warned: bool = False
        self._was_dead: bool = False
        self._died_at_s: float = -999.0
        self._prev_gold: float = -1.0
        self._fountain_guard_until_s: float = -1.0
        self._seen_enemy_items: set[tuple[str, int]] | None = None
        self._pending_spike: tuple[str, str, float] | None = None
        self._warned_objectives: set[str] = set()
        self._handled_events: set[int] = set()
        self._handled_fight_end_s: float = -999.0

        self._last_spoken_game_s: float = -999.0
        self._last_wave_check_s: float = 0.0
        self._last_gold_alert_s: float = -999.0
        self._last_low_hp_alert_s: float = -999.0
        self._last_siege_call_s: float = -999.0
        self._last_strategy_s: float = -999.0
        self._prev_strategy_s: float = -999.0
        self._spoken_since_death = False
        self._recent_lines: deque[tuple[float, str]] = deque(maxlen=12)
        self._pending_line = ""
        self._last_item_spike_s: float = -999.0

    def mark_spoken(self, game_time_s: float) -> None:
        """Registra que o Jarvis efetivamente falou (controla o intervalo anti-spam)."""
        self._last_spoken_game_s = game_time_s
        self._spoken_since_death = True
        if self._pending_line:
            self._recent_lines.append((game_time_s, self._pending_line))
            self._pending_line = ""

    def can_speak(self, now_s: float, urgent: bool = False) -> bool:
        min_gap = self.config.min_proactive_gap_s
        if urgent:
            min_gap = max(10, min_gap // 2)
        return (now_s - self._last_spoken_game_s) >= min_gap

    @property
    def is_leaving_fountain(self) -> bool:
        return self._last_game_time_s > 0 and self._last_game_time_s < self._fountain_guard_until_s

    def evaluate(self, snap: GameSnapshot, can_speak: bool = True) -> CoachTrigger | None:
        """Atualiza o estado e devolve no máximo um gatilho (a ordem das checagens é a prioridade)."""
        self._observe(snap)
        if not can_speak:
            return None
        before = self._one_shot_state()
        trigger = self._choose(snap)
        self._pending_line = ""
        if trigger is not None and trigger.line:
            if trigger.kind != "BASE_UNDER_ATTACK" and self._pointless(trigger, snap):
                if trigger.kind == "STRATEGY":
                    self._last_strategy_s = self._prev_strategy_s
                return None
            self._pending_line = trigger.line
        if trigger is not None:
            after = self._one_shot_state()
            self._consumed = (trigger, {k: (before[k], after[k]) for k in after if after[k] != before[k]})
        return trigger

    def _pointless(self, trigger: CoachTrigger, snap: GameSnapshot) -> bool:
        """Última conferência antes de abrir a boca: repetida, impossível, perigosa ou contra a call anterior."""
        now_s, seen = snap.game_time_s, self.sightings()
        recent = [(t, line) for t, line in self._recent_lines if now_s - t <= self.REPEAT_WINDOW_S]
        goal = _goal(trigger.line)
        # "Dragão agora" e "Barão agora" são quase as mesmas palavras e calls completamente diferentes.
        if is_repetitive(trigger.line, [line for _, line in recent if _goal(line) == goal], threshold=0.6):
            return True
        if contradiction(trigger.line, snap, seen) or crowded(trigger.line, snap, seen):
            return True
        if trigger.kind in _RECALL_KINDS and _RECALL in trigger.line.lower():
            if any(_RECALL in line.lower() for _, line in recent):
                return True  # já mandei dar base há pouco: ele ouviu
        last_goal = next((_goal(line) for t, line in reversed(recent) if now_s - t <= self.GOAL_LOCK_S and _goal(line)), "")
        return trigger.kind in {"STRATEGY", "OBJECTIVE_SOON"} and bool(goal and last_goal) and goal != last_goal

    def _one_shot_state(self) -> dict[str, Any]:
        state = {name: getattr(self, name) for name in self._ONE_SHOTS}
        return {k: frozenset(v) if isinstance(v, set) else v for k, v in state.items()}

    def release(self, trigger: CoachTrigger) -> None:
        """A call foi descartada antes de ser falada: rearma o aviso único para tentar de novo."""
        if self._consumed is None or self._consumed[0] is not trigger:
            return
        changes, self._consumed = self._consumed[1], None
        if trigger.kind == "STRATEGY" and self._strategy_call is not None:
            self._strategy_call.used = False
            self._last_strategy_s = self._prev_strategy_s
        for name, (old, new) in changes.items():
            current = getattr(self, name)
            if isinstance(current, set):
                current.difference_update(new - old)
            elif current == new:
                setattr(self, name, old)

    def _choose(self, snap: GameSnapshot) -> CoachTrigger | None:
        now_s = snap.game_time_s
        is_sr = snap.is_summoners_rift
        under = siege(snap, self.sightings())
        if under:
            # Com inimigos na base não existe outro assunto. Morto ou lutando ali, o jogador já sabe.
            if snap.me.is_dead or self.combat.in_combat(now_s) or now_s - self._last_siege_call_s < 60.0:
                return None
            self._last_siege_call_s = now_s
            return _call("BASE_UNDER_ATTACK", calls.base_attacked(snap, under))
        if snap.me.is_dead:
            # Morto, o padrão é silêncio (pedido do jogador). Com DEATH_CALLS, só a análise feita depois desta morte.
            if not is_sr or self._spoken_since_death:
                return None
            return self._shop_while_dead(snap) or (self._strategic(snap) if self.config.death_calls else None)
        trigger = self._fight_elsewhere(snap) if is_sr else None
        if trigger is not None:
            return trigger
        if self.combat.in_combat(now_s):
            # Exceções à calmaria: a morte do oponente de rota e a luta que já acabou.
            # São janelas curtas; esperar o silêncio completo faria a call chegar atrasada.
            if snap.phase == "early_lane":
                return self._opponent_down(snap) if is_sr else None
            return self._after_fight(snap) if is_sr else None

        if not self._match_start_sent and 15.0 <= now_s <= 75.0:
            self._match_start_sent = True
            return CoachTrigger(
                kind="MATCH_START",
                reason=(
                    "Início de partida. Dê um plano cirúrgico em 2 frases para a rota do jogador, específico deste confronto: "
                    "quem ganha a corrida do nível 2 e do 3, em qual habilidade do oponente entrar ou recuar, "
                    "e de que lado o jungler inimigo tende a vir."
                ),
                priority="alta",
            )

        if is_sr:
            trigger = self._after_fight(snap) or self._big_buff_taken(snap)
            if trigger is not None:
                return trigger

        if not is_sr:
            return None

        trigger = self._low_hp(snap)
        if trigger is not None:
            return trigger  # antes de qualquer plano: com pouca vida, "empurra e desce" é morte certa

        trigger = self._item_ready(snap) or self._strategic(snap) or self._objective_soon(snap)
        if trigger is not None:
            return trigger

        if snap.phase == "early_lane":
            trigger = self._opponent_down(snap) or self._lane_warnings(snap)
            if trigger is not None:
                return trigger

        return (
            self._objective_free(snap)
            or self._map_numbers(snap)
            or self._next_item(snap)
            or self._enemy_item_spike(snap)
            or self._gold_to_spend(snap)
            or self._habit(snap)
            or self._wave_check(snap)
        )

    # ------------------------------------------------------------------
    # Calls do estrategista e janelas que se abrem quando alguém morre
    # ------------------------------------------------------------------
    def _alive_labels(self, now_s: float) -> list[str]:
        return [w.label for w in self.objectives.active_windows(now_s) if w.alive]

    def _strategic(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Call que o modelo forte deixou preparada e cuja condição acabou de se cumprir."""
        now_s = snap.game_time_s
        last_kill = max((ev.time_s for ev in snap.events if ev.name == "ChampionKill"), default=-999.0)
        if not snap.me.is_dead and (
            now_s - self._last_strategy_s < self.STRATEGY_GAP_S
            or now_s - last_kill < 5.0  # o placar de vivos ainda está mudando
            or not self.can_speak(now_s, urgent=True)
        ):
            return None
        windows = {w.label: w.seconds_until(now_s) for w in self.objectives.active_windows(now_s)}
        call = self.strategist.ready_call(snap, windows, self.sightings())
        if call is None:
            return None
        call.used = True
        self._strategy_call = call
        self._prev_strategy_s, self._last_strategy_s = self._last_strategy_s, now_s
        # Esta call já cobre o acontecimento: a frase padrão sobre ele seria repetição.
        if call.when == "OPONENTE_MORTO":
            self._opponent_down_used = True
        elif call.when == "JUNGLER_INIMIGO_MORTO":
            self._jungler_down_used = True
        elif call.when in {"DRAGAO_PERTO", "BARAO_PERTO"}:
            word = "Dragão" if call.when == "DRAGAO_PERTO" else "Barão"
            near = [w.key for w in self.objectives.active_windows(now_s) if word in w.label]
            self._warned_objectives.update(near)
        return _call("STRATEGY", call.text)

    # ------------------------------------------------------------------
    # Item alvo, teamfight e hábitos
    # ------------------------------------------------------------------
    def _item_ready(self, snap: GameSnapshot) -> CoachTrigger | None:
        """O ouro acabou de chegar no item que ele está fazendo: uma vez por item."""
        target, now_s = self.build.target_id, snap.game_time_s
        if not target or self._item_ready_said == target or now_s < self._fountain_guard_until_s:
            return None
        if self.build.missing_gold(snap) > 0 or not self.can_speak(now_s, urgent=True):
            return None
        soon = any(-20.0 <= w.seconds_until(now_s) <= 40.0 for w in self.objectives.active_windows(now_s))
        if soon and snap.phase != "early_lane":
            return None  # com o objetivo nascendo, ir para a base entrega ele
        self._item_ready_said = target
        self._last_gold_alert_s = now_s
        return _call("ITEM_READY", calls.item_ready(snap, self.build))

    def _shop_while_dead(self, snap: GameSnapshot) -> CoachTrigger | None:
        """A única coisa útil na tela cinza é a compra. Espera a poeira da luta baixar."""
        target = self.build.target_id
        if not target or snap.game_time_s - self._died_at_s < 3.0 or snap.me.respawn_timer < 4.0:
            return None
        if self.build.missing_gold(snap) == 0:
            self._item_ready_said = target
        self._item_named = target
        return _call("SHOP", calls.shop_while_dead(snap, self.build))

    def _next_item(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Diz uma vez qual é o item novo, para o jogador nunca ficar em dúvida."""
        target = self.build.target_id
        if not target or self._item_named == target or not self.can_speak(snap.game_time_s):
            return None
        self._item_named = target
        return _call("NEXT_ITEM", calls.next_item(snap, self.build), "normal")

    def _fight_elsewhere(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Teamfight no minimapa sem o jogador: ir, não ir ou aproveitar o outro lado."""
        fight, now_s = self.map_fight(), snap.game_time_s
        if fight is None or fight.player_in or fight.distance > 2.0 or snap.phase == "early_lane":
            self._fight_seen_s = -999.0
            return None
        if self._fight_seen_s < 0:
            self._fight_seen_s = now_s  # confirma na leitura seguinte: gente só passando não é luta
            return None
        if now_s - self._last_fight_call_s < 45.0 or now_s - self.combat.last_damage_s < 5.0:
            return None
        trigger = _call("TEAMFIGHT", calls.fight_elsewhere(snap, fight))
        if trigger is not None:
            self._last_fight_call_s = now_s
        return trigger

    def _habit(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Farm e visão: só quando não há nada mais importante acontecendo."""
        now_s = snap.game_time_s
        if now_s < self._fountain_guard_until_s or not self.can_speak(now_s) or read_towers(snap).base_exposed(True):
            return None
        coming = sorted((w.seconds_until(now_s), w.label) for w in self.objectives.active_windows(now_s))
        coming = [(secs, label) for secs, label in coming if secs > -20.0]
        if coming and coming[0][0] <= 45.0 and snap.phase != "early_lane":
            return None
        side = calls.objective_side(coming[0][1]) if coming else "baixo"
        kind, line = self.habits.tip(snap, side)
        if not line:
            return None
        self.habits.last_tip_s[kind] = now_s
        return _call("HABIT", line, "normal")

    def _opponent_down(self, snap: GameSnapshot) -> CoachTrigger | None:
        opp, now_s = snap.lane_opponent, snap.game_time_s
        if (
            self._opponent_down_used
            or opp is None
            or not opp.is_dead
            or opp.respawn_timer < 7.0
            or snap.me.is_dead
            or now_s - self.combat.last_damage_s < 2.0
            or now_s - self._last_spoken_game_s < 5.0
        ):
            return None
        self._opponent_down_used = True
        self._last_gold_alert_s = now_s
        return _call("OPPONENT_DOWN", calls.opponent_down(snap, opp, self.build))

    def _objective_free(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Jungler inimigo morto com objetivo vivo: eles não têm Smite."""
        jungler, now_s = snap.enemy_jungler, snap.game_time_s
        if (
            self._jungler_down_used
            or jungler is None
            or not jungler.is_dead
            or jungler.respawn_timer < 15.0
            or (snap.ally_jungler is not None and snap.ally_jungler.is_dead)
            or not self.can_speak(now_s, urgent=True)
        ):
            return None
        diff = snap.allies_alive - snap.enemies_alive
        for label in self._alive_labels(now_s):
            if diff >= (2 if label in {"Barão Nashor", "Dragão Ancião"} else 1):
                self._jungler_down_used = True
                return _call("OBJECTIVE_FREE", calls.objective_free(jungler, label))
        return None

    def _map_numbers(self, snap: GameSnapshot) -> CoachTrigger | None:
        now_s = snap.game_time_s
        if read_towers(snap).base_exposed(True):
            return None  # com a própria base aberta, "pressiona o outro lado" é entregar o jogo
        if snap.phase == "early_lane" or now_s - self._last_map_call_s < 90.0 or not self.can_speak(now_s, urgent=True):
            return None
        trigger = _call("MAP_NUMBERS", calls.map_numbers(snap, self.sightings(), self._alive_labels(now_s)))
        if trigger is not None:
            self._last_map_call_s = now_s
        return trigger

    # ------------------------------------------------------------------
    # Estado (roda em toda leitura, fale ou não)
    # ------------------------------------------------------------------
    def _observe(self, snap: GameSnapshot) -> None:
        now_s = snap.game_time_s
        # Detecta início de nova partida se o relógio voltou
        if self._last_game_time_s > 0 and now_s < self._last_game_time_s - 5.0:
            self.reset()
        self._last_game_time_s = now_s

        self.objectives.update(snap)
        self.combat.observe(snap)
        self.strategist.observe(snap)
        self.build.observe(snap)
        self.habits.observe(snap)
        if snap.lane_opponent is None or not snap.lane_opponent.is_dead:
            self._opponent_down_used = False
        if snap.enemy_jungler is None or not snap.enemy_jungler.is_dead:
            self._jungler_down_used = False

        # Compra recente na base (ouro caiu >= 250g com vida quase cheia) ou respawn recente:
        # segura avisos por 16s para não gastar análise olhando a fonte!
        if (
            self._prev_gold >= 0
            and not snap.me.is_dead
            and (self._prev_gold - snap.my_gold) >= 250.0
            and snap.hp_pct >= 0.90
        ):
            self._fountain_guard_until_s = max(self._fountain_guard_until_s, now_s + 16.0)
        self._prev_gold = snap.my_gold

        if snap.me.is_dead and not self._was_dead:
            self._died_at_s = now_s
            self._spoken_since_death = False
        elif self._was_dead and not snap.me.is_dead:
            self._fountain_guard_until_s = max(self._fountain_guard_until_s, now_s + 16.0)
        self._was_dead = snap.me.is_dead

        self._observe_enemy_items(snap)

    def _observe_enemy_items(self, snap: GameSnapshot) -> None:
        # Guarda TODOS os itens (não só os grandes): o preço certo pode chegar depois, quando o
        # catálogo do Data Dragon carrega, e item antigo não pode virar "acabou de fechar".
        current = {(e.champion, it.item_id) for e in snap.enemies for it in e.items}
        if self._seen_enemy_items is None:
            self._seen_enemy_items = current
            return
        # Só interessa o item de quem o jogador enfrenta: o oponente de rota e quem mais o matou.
        watched = {snap.lane_opponent.champion} if snap.lane_opponent is not None else set()
        killers = [p.champion for ev in snap.events if ev.name == "ChampionKill" and _is_me(snap, ev.victim)
                   and (p := snap.player_by_name(ev.killer)) is not None]
        watched |= {c for c in killers if killers.count(c) >= 2}
        for enemy in snap.enemies:
            for item in enemy.completed_items:
                if (enemy.champion, item.item_id) not in self._seen_enemy_items and enemy.champion in watched:
                    self._pending_spike = (enemy.champion, item.name, snap.game_time_s)
        self._seen_enemy_items |= current

    # ------------------------------------------------------------------
    # Calls de mid/late game (o que decide partida)
    # ------------------------------------------------------------------
    def _after_fight(self, snap: GameSnapshot) -> CoachTrigger | None:
        """A melhor hora de falar: luta acabou, e quem sobrou decide o próximo objetivo."""
        if snap.phase == "early_lane" or snap.me.is_dead:
            return None
        now_s = snap.game_time_s
        kills = sorted(ev.time_s for ev in snap.events if ev.name == "ChampionKill")
        if not kills or not (0.0 <= now_s - kills[-1] <= 22.0) or kills[-1] <= self._handled_fight_end_s:
            return None
        fight = [kills[-1]]
        for t in reversed(kills[:-1]):
            if fight[-1] - t > 15.0:
                break
            fight.append(t)
        diff = snap.allies_alive - snap.enemies_alive
        if len(fight) < 2 or (len(fight) < 3 and abs(diff) < 2):
            return None
        # A luta acabou mesmo? Um lado morreu inteiro, ou faz 4s sem abate e sem apanhar.
        wiped = 0 in (snap.allies_alive, snap.enemies_alive)
        if not wiped and (now_s - kills[-1] < 4.0 or now_s - self.combat.last_damage_s < 3.0):
            return None
        if now_s - self._last_spoken_game_s < 6.0:
            return None
        self._handled_fight_end_s = kills[-1]
        soon = ""
        for w in self.objectives.active_windows(now_s):
            if 25.0 <= w.seconds_until(now_s) <= 90.0:
                soon = f" e volta pr{calls.article(w.label)} em {int(w.seconds_until(now_s))} segundos"
                break
        line = calls.after_fight(snap, self._alive_labels(now_s), soon, self.build, self.sightings())
        return _call("AFTER_FIGHT", line)

    def _big_buff_taken(self, snap: GameSnapshot) -> CoachTrigger | None:
        now_s = snap.game_time_s
        for ev in snap.events:
            is_elder = ev.name == "DragonKill" and str(ev.extra.get("DragonType", "")).lower() == "elder"
            if not (ev.name == "BaronKill" or is_elder) or ev.event_id in self._handled_events:
                continue
            is_ally = snap.event_is_ally(ev)
            if now_s - ev.time_s > 25.0 or is_ally is None:
                self._handled_events.add(ev.event_id)
                continue
            self._handled_events.add(ev.event_id)
            return _call("BUFF_TAKEN", calls.buff_taken(snap, "Ancião" if is_elder else "Barão", is_ally))
        return None

    def _objective_soon(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Alerta de objetivo próximo (45s a 75s antes de nascer)."""
        now_s = snap.game_time_s
        if not self.can_speak(now_s, urgent=True):
            return None
        for w in self.objectives.active_windows(now_s):
            secs = w.seconds_until(now_s)
            if not (45.0 <= secs <= 75.0) or w.key in self._warned_objectives:
                continue
            self._warned_objectives.add(w.key)
            note = self.objectives.soul_note() if "Dragão" in w.label else ""
            return _call("OBJECTIVE_SOON", calls.objective_soon(snap, w, secs, note.replace(" (", ", ").replace(")", ""), self.build))
        return None

    # ------------------------------------------------------------------
    # Avisos que só existem na fase de rotas
    # ------------------------------------------------------------------
    def _lane_warnings(self, snap: GameSnapshot) -> CoachTrigger | None:
        now_s = snap.game_time_s
        # Janela do 1º gank da Season 2026 (02:20-02:55, quando a selva nasce ~30s mais cedo!)
        if (
            not self._first_gank_warned
            and 140.0 <= now_s <= 175.0
            and snap.enemy_jungler is not None
            and not snap.enemy_jungler.is_dead
            and self.can_speak(now_s, urgent=True)
        ):
            self._first_gank_warned = True
            return _call("FIRST_GANK_WINDOW", calls.first_gank(snap, self.sightings()))

        # Oponente do Mid pegou nível 6 ANTES de você (perigo de Flash + Ult imediato!)
        opp = snap.lane_opponent
        if (
            not self._enemy_lvl6_warned
            and opp is not None
            and not opp.is_dead
            and opp.level >= 6
            and snap.me.level < 6
            and self.can_speak(now_s, urgent=True)
        ):
            self._enemy_lvl6_warned = True
            return _call("ENEMY_LEVEL6_DANGER", calls.enemy_level6(snap, opp))
        return None

    def _enemy_item_spike(self, snap: GameSnapshot) -> CoachTrigger | None:
        now_s = snap.game_time_s
        if self._pending_spike is None:
            return None
        champ, item_name, seen_at = self._pending_spike
        if snap.phase == "late_game" or now_s - seen_at > self.ITEM_SPIKE_TTL_S:
            self._pending_spike = None
            return None
        if not self.can_speak(now_s) or (now_s - self._last_item_spike_s) < 60.0:
            return None
        self._pending_spike = None
        self._last_item_spike_s = now_s
        return _call("ENEMY_ITEM_SPIKE", calls.item_spike(snap, champ, item_name), "normal")

    def _gold_to_spend(self, snap: GameSnapshot) -> CoachTrigger | None:
        now_s = snap.game_time_s
        if now_s < 150.0 or now_s < self._fountain_guard_until_s or not self.can_speak(now_s) or snap.me.is_full_build:
            return None
        since_last = now_s - self._last_gold_alert_s

        if snap.phase != "early_lane":
            # Depois da lane ouro no bolso é normal: só vale lembrar quando dá um item de verdade
            # e nenhum objetivo grande está para nascer ou já vivo.
            contested = any(w.seconds_until(now_s) <= 75.0 for w in self.objectives.active_windows(now_s))
            if snap.my_gold < max(2200, self.config.high_gold_threshold) or contested or since_last < 180.0:
                return None
            self._last_gold_alert_s = now_s
            return _call("HIGH_GOLD_RECALL", calls.gold(snap, None, self.build), "normal")

        # Janela perfeita de Crash + Recall na Wave de Canhão (estilo Challenger!)
        wc = analyze_wave_clock(now_s)
        if (
            now_s >= 180.0
            and snap.my_gold >= 900.0
            and wc.next_is_cannon
            and 14.0 <= wc.seconds_to_next_mid_meet <= 32.0
            and since_last >= 90.0
        ):
            self._last_gold_alert_s = now_s
            self._last_wave_check_s = now_s
            return _call("CANNON_RECALL_WINDOW", calls.gold(snap, wc.seconds_to_next_mid_meet, self.build), "normal")

        # Ouro acumulado no bolso (hora de planejar crash de wave + recall limpo)
        if snap.my_gold >= self.config.high_gold_threshold and since_last >= 95.0:
            self._last_gold_alert_s = now_s
            self._last_wave_check_s = now_s
            return _call("HIGH_GOLD_RECALL", calls.gold(snap, None, self.build), "normal")
        return None

    def _low_hp(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Vida baixa na lane (evitar morrer de bobeira por ganância)."""
        now_s = snap.game_time_s
        if (
            snap.phase != "early_lane"
            or snap.me.is_dead
            or now_s < 120.0
            or now_s < self._fountain_guard_until_s
            or snap.hp_pct > 0.34
            or (snap.my_gold < 600 and snap.hp_pct > 0.22)
            or not self.can_speak(now_s, urgent=True)
            or (now_s - self._last_low_hp_alert_s) < 80.0
        ):
            return None
        self._last_low_hp_alert_s = now_s
        return _call("LOW_HP_DANGER", calls.low_hp(snap, self.sightings()))

    def _wave_check(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Única análise proativa por imagem: a posição dos minions não existe em nenhuma API."""
        now_s = snap.game_time_s
        if (
            not self.config.enable_vision
            or snap.phase != "early_lane"
            or now_s < 95.0
            or now_s < self._fountain_guard_until_s
            or (now_s - self._last_wave_check_s) < self.config.lane_check_interval_s
            or not self.can_speak(now_s)
        ):
            return None
        self._last_wave_check_s = now_s
        return CoachTrigger(
            kind="WAVE_CHECK",
            reason=(
                "Leia a wave da rota do jogador comparando os 2 quadros. Só fale se conseguir dizer as três coisas: de quem é a wave "
                "maior ou para onde ela anda, o que fazer com ela agora, e por que nesta situação (vida, ouro, nível, "
                "jungler visto). Se não enxergar os minions com clareza ou a wave estiver neutra, fique em silêncio."
            ),
            needs_vision=True,
        )


_RECALL = "dá base"
_RECALL_KINDS = frozenset({"STRATEGY", "CANNON_RECALL_WINDOW", "HIGH_GOLD_RECALL", "OBJECTIVE_SOON"})
_GOALS = ("Barão", "Ancião", "Dragão", "Arauto", "Larvas", "Nexus")


def _goal(line: str) -> str:
    """Primeiro objetivo grande citado na frase ("" se nenhum)."""
    found = [(line.find(goal), goal) for goal in _GOALS if goal in line]
    return min(found)[1] if found else ""


def _is_me(snap: GameSnapshot, name: str) -> bool:
    player = snap.player_by_name(name)
    return player is not None and player.is_me
