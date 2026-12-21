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

from dataclasses import dataclass
from typing import Any

from .config import Config
from .live_api import GameEvent, GameSnapshot, format_clock, parse_structure_name
from .mid_knowledge import analyze_wave_clock, get_champ_profile, has_spell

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
    kind: str  # ex.: MATCH_START, AFTER_FIGHT, OBJECTIVE_SOON, WAVE_CHECK, MACRO_CHECK
    reason: str
    needs_vision: bool
    priority: str = "normal"  # "alta" ou "normal"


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

    def big_objectives_up(self, now_s: float) -> list[str]:
        """Barão/Ancião vivos agora (os que decidem partida)."""
        return [w.label for w in self.active_windows(now_s) if w.alive and w.label in {"Barão Nashor", "Dragão Ancião"}]


class CombatMonitor:
    """Percebe quando o jogador está lutando, para o Jarvis calar a boca na hora certa.

    A Live API não informa combate, então ele é inferido por perda brusca de vida entre leituras e
    por abates recentes. Na fase de rotas só conta luta do próprio jogador (briga no bot não cala o
    Mid); depois dela, dois abates seguidos em qualquer lugar já indicam teamfight.
    """

    HP_DROP_FRACTION = 0.12
    CALM_AFTER_DAMAGE_S = 6.0
    CALM_AFTER_KILL_S = 7.0

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._prev_hp: float | None = None
        self._prev_t = -1.0
        self._busy_until_s = -1.0

    def observe(self, snap: GameSnapshot) -> None:
        now_s = snap.game_time_s
        if snap.me.is_dead or snap.my_max_hp <= 0:
            self._prev_hp = None
        else:
            if self._prev_hp is not None and 0.0 < now_s - self._prev_t <= 6.0:
                if (self._prev_hp - snap.my_hp) / snap.my_max_hp >= self.HP_DROP_FRACTION:
                    self._busy_until_s = max(self._busy_until_s, now_s + self.CALM_AFTER_DAMAGE_S)
            self._prev_hp = snap.my_hp
        self._prev_t = now_s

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
        "_match_start_sent", "_first_gank_warned", "_enemy_lvl6_warned", "_side_swap_warned", "_pending_spike",
        "_last_item_spike_s", "_handled_fight_end_s", "_last_death_review_s", "_warned_objectives", "_handled_events",
    )
    ITEM_SPIKE_TTL_S = 45.0
    DEATH_REVIEW_TTL_S = 8.0

    def __init__(self, config: Config) -> None:
        self.config = config
        self.objectives = ObjectiveTracker()
        self.combat = CombatMonitor()
        self.reset()

    def reset(self) -> None:
        self._consumed: tuple[CoachTrigger, dict[str, tuple[Any, Any]]] | None = None
        self.objectives.reset()
        self.combat.reset()
        self._last_game_time_s: float = -1.0
        self._match_start_sent: bool = False
        self._first_gank_warned: bool = False
        self._enemy_lvl6_warned: bool = False
        self._side_swap_warned: bool = False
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
        self._last_death_review_s: float = -999.0
        self._last_item_spike_s: float = -999.0

    def mark_spoken(self, game_time_s: float) -> None:
        """Registra que o Jarvis efetivamente falou (controla o intervalo anti-spam)."""
        self._last_spoken_game_s = game_time_s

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
        if trigger is not None:
            after = self._one_shot_state()
            self._consumed = (trigger, {k: (before[k], after[k]) for k in after if after[k] != before[k]})
        return trigger

    def _one_shot_state(self) -> dict[str, Any]:
        state = {name: getattr(self, name) for name in self._ONE_SHOTS}
        return {k: frozenset(v) if isinstance(v, set) else v for k, v in state.items()}

    def release(self, trigger: CoachTrigger) -> None:
        """A call foi descartada antes de ser falada: rearma o aviso único para tentar de novo."""
        if self._consumed is None or self._consumed[0] is not trigger:
            return
        changes, self._consumed = self._consumed[1], None
        for name, (old, new) in changes.items():
            current = getattr(self, name)
            if isinstance(current, set):
                current.difference_update(new - old)
            elif current == new:
                setattr(self, name, old)

    def _choose(self, snap: GameSnapshot) -> CoachTrigger | None:
        now_s = snap.game_time_s
        if self.combat.in_combat(now_s):
            # Na rota, a própria morte encerra a luta do jogador, e o respawn cedo é curto demais
            # para esperar a calmaria. Depois da rota o time segue lutando: espera o AFTER_FIGHT.
            return self._death_review(snap) if snap.phase == "early_lane" else None

        is_sr = snap.is_summoners_rift

        if not self._match_start_sent and 15.0 <= now_s <= 75.0:
            self._match_start_sent = True
            return CoachTrigger(
                kind="MATCH_START",
                reason=(
                    "Início de partida. Dê um plano cirúrgico estilo Challenger em 2 frases para o Mid "
                    "(corrida do nível 2 nas 2 primeiras waves, postura de troca/wave e qual lado cuidar do jungler inimigo)."
                ),
                needs_vision=False,
                priority="alta",
            )

        if is_sr:
            trigger = self._after_fight(snap) or self._big_buff_taken(snap)
            if trigger is not None:
                return trigger

        trigger = self._death_review(snap)
        if trigger is not None:
            return trigger

        if not is_sr:
            return None

        # Morto também recebe aviso de objetivo: é na tela cinza que dá para se planejar.
        trigger = self._objective_soon(snap)
        if trigger is not None or snap.me.is_dead:
            return trigger

        if snap.phase == "early_lane":
            trigger = self._lane_warnings(snap)
            if trigger is not None:
                return trigger

        return (
            self._side_swap(snap)
            or self._enemy_item_spike(snap)
            or self._gold_to_spend(snap)
            or self._low_hp(snap)
            or self._periodic_check(snap)
        )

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
        watched = {p.champion for p in (snap.lane_opponent, snap.enemy_jungler) if p is not None}
        if snap.phase != "early_lane" and snap.enemies:
            watched.add(max(snap.enemies, key=lambda e: (e.item_gold_total, e.kills)).champion)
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
        if snap.phase == "early_lane":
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
        self._handled_fight_end_s = kills[-1]

        respawns = sorted(int(e.respawn_timer) for e in snap.enemies if e.is_dead)
        facts = [f"{snap.allies_alive} aliados vivos x {snap.enemies_alive} inimigos vivos"]
        if respawns:
            facts.append(f"inimigos mortos voltam em {', '.join(f'{x}s' for x in respawns)}")
        up = [w.label for w in self.objectives.active_windows(now_s) if w.alive]
        facts.append(f"objetivos vivos: {', '.join(up) if up else 'nenhum'}")
        if any(ev.name == "InhibKilled" and snap.event_is_ally(ev) for ev in snap.events[-40:]):
            facts.append("seu time já derrubou inibidor nesta partida")
        if snap.me.is_dead:
            facts.append(f"o jogador está MORTO por {int(snap.me.respawn_timer)}s")

        if diff >= 2:
            guide = (
                "Vantagem numérica: diga UMA conversão que caiba no tempo de respawn inimigo "
                "(terminar o jogo se todos morreram e a base está aberta; senão Barão/Ancião, inibidor, torre ou dragão)."
            )
        elif diff <= -2:
            guide = "Desvantagem numérica: diga o que ceder e o que defender. Nada de contestar objetivo agora."
        else:
            guide = "Números parecidos: diga se vale resetar e comprar ou segurar posição para o próximo objetivo."
        return CoachTrigger(
            kind="AFTER_FIGHT",
            reason=f"A luta acabou agora. {'; '.join(facts)}. {guide}",
            needs_vision=False,
            priority="alta",
        )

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
            name = "Ancião" if is_elder else "Barão"
            guide = (
                "Diga como usar o buff: resetar rápido, agrupar e cercar qual rota, sem luta desnecessária."
                if is_ally
                else "Diga como segurar: limpar wave de longe, não brigar no rio e quem não pode ser pego sozinho."
            )
            return CoachTrigger(
                kind="BUFF_TAKEN",
                reason=(
                    f"{'SEU time' if is_ally else 'O INIMIGO'} acabou de fazer o {name}. "
                    f"{snap.allies_alive} aliados vivos x {snap.enemies_alive} inimigos vivos. {guide}"
                ),
                needs_vision=False,
                priority="alta",
            )
        return None

    def _death_review(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Revisão na tela de morte (hora boa de falar, porque não atrapalha a mecânica)."""
        now_s = snap.game_time_s
        if (
            not snap.me.is_dead
            or snap.me.respawn_timer < 8.0
            or self._died_at_s <= self._last_death_review_s
            # O próprio abate conta como combate por alguns segundos, então dá folga para a revisão.
            or now_s - self._died_at_s > self.DEATH_REVIEW_TTL_S + CombatMonitor.CALM_AFTER_KILL_S
            or now_s - self._last_death_review_s < 75.0
        ):
            return None
        self._last_death_review_s = now_s
        deaths = [ev for ev in snap.events if ev.name == "ChampionKill" and _is_me(snap, ev.victim)]
        how = ""
        if deaths:
            killer = snap.player_by_name(deaths[-1].killer)
            helpers = [p.champion for p in map(snap.player_by_name, deaths[-1].assisters) if p is not None]
            how = f" Morreu para {killer.champion if killer else 'torre/minions'}"
            how += f" com ajuda de {', '.join(helpers)}." if helpers else " sozinho."
            if killer is not None:
                same = sum(1 for ev in deaths if snap.player_by_name(ev.killer) is killer)
                if same >= 2:
                    how += f" É a {same}ª morte para {killer.champion} na partida."
        focus = (
            "ajuste de postura/item e o que fazer ao voltar para a lane"
            if snap.phase == "early_lane"
            else f"o que o time deve ceder ou defender nos {int(snap.me.respawn_timer)}s até ele nascer e para onde ir depois"
        )
        return CoachTrigger(
            kind="DEATH_REVIEW",
            reason=f"O jogador morreu e está na tela de respawn.{how} Dê 1 orientação construtiva e calma: {focus}.",
            needs_vision=False,
            priority="normal",
        )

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
            if snap.me.is_dead:
                guide = f"O jogador está morto por {int(snap.me.respawn_timer)}s: diga se dá tempo de disputar e o que preparar."
            elif snap.phase == "early_lane":
                guide = (
                    "Avalie a tela/minimapa e diga se o Mid deve empurrar a wave agora para garantir "
                    "prioridade e resetar ou rotacionar."
                )
            else:
                guide = (
                    "Diga o plano de grupo: resetar já, empurrar a side e chegar primeiro com visão, "
                    "ou trocar por outro objetivo se o time estiver em desvantagem."
                )
            soul = self.objectives.soul_note() if "Dragão" in w.label else ""
            return CoachTrigger(
                kind="OBJECTIVE_SOON",
                reason=f"{w.label} nasce em {int(secs)} segundos{soul}. {guide}",
                needs_vision=not snap.me.is_dead,
                priority="alta",
            )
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
            jg_name = snap.enemy_jungler.champion
            jg_prof = get_champ_profile(jg_name, snap.enemy_jungler.raw_champion_name)
            gank_style = "é ganker agressivo cedo" if jg_prof.early_ganker else "termina o primeiro clear agora"
            return CoachTrigger(
                kind="FIRST_GANK_WINDOW",
                reason=(
                    f"Janela crítica do 1º gank da Season 2026 (02:20-02:55): {jg_name} {gank_style}. "
                    "Avise em 1 frase curta para colocar ward no rio/acampamento das galinhas e jogar colado no lado com visão."
                ),
                needs_vision=False,
                priority="alta",
            )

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
            return CoachTrigger(
                kind="ENEMY_LEVEL6_DANGER",
                reason=(
                    f"ALERTA NÍVEL 6: {opp.champion} está nível {opp.level} enquanto você ainda está nível {snap.me.level}. "
                    "Avise imediatamente para respeitar distância e evitar all-in até você igualar o nível 6."
                ),
                needs_vision=False,
                priority="alta",
            )
        return None

    def _side_swap(self, snap: GameSnapshot) -> CoachTrigger | None:
        """1ª torre do Bot caiu -> momento clássico de trocar Mid para Side Lane (só até 18:00)."""
        now_s = snap.game_time_s
        if self._side_swap_warned or not (420.0 <= now_s <= 1080.0) or not self.can_speak(now_s):
            return None
        fallen = [
            (ev, parse_structure_name(str(ev.extra.get("TurretKilled", ""))))
            for ev in snap.events
            if ev.name == "TurretKilled"
        ]
        recent_bot = [team for ev, (team, lane) in fallen if lane == "BOT" and now_s - ev.time_s <= 90.0]
        if not recent_bot:
            return None
        self._side_swap_warned = True
        whose = "aliada" if recent_bot[-1] == snap.me.team else "inimiga"
        tp_rule = (
            "como você tem Teleporte, vá para a side oposta ao próximo objetivo"
            if has_spell(snap.me, "teleport", "teleporte")
            else "sem Teleporte, vá para a side do mesmo lado do próximo objetivo"
        )
        return CoachTrigger(
            kind="BOT_TURRET_SIDE_SWAP",
            reason=(
                f"A torre {whose} do Bot caiu. Oriente o Mid em 1 frase sobre liberar o Mid para o ADC/Suporte "
                f"e rotacionar para a side lane ({tp_rule})."
            ),
            needs_vision=False,
            priority="normal",
        )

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
        focus = "como ajustar a postura na wave" if snap.phase == "early_lane" else "como jogar as próximas lutas contra isso"
        return CoachTrigger(
            kind="ENEMY_ITEM_SPIKE",
            reason=f"{champ} acabou de fechar {item_name}. Avise brevemente sobre esse pico de poder e {focus}.",
            needs_vision=False,
            priority="normal",
        )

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
            return CoachTrigger(
                kind="HIGH_GOLD_RECALL",
                reason=(
                    f"O jogador tem {int(snap.my_gold)} de ouro sem gastar e nenhum objetivo grande nas próximas. "
                    "Diga em 1 frase se é hora segura de base, conforme mapa e números."
                ),
                needs_vision=True,
                priority="normal",
            )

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
            return CoachTrigger(
                kind="CANNON_RECALL_WINDOW",
                reason=(
                    f"Janela perfeita de recall de canhão: próxima wave é de CANHÃO em {int(wc.seconds_to_next_mid_meet)}s "
                    f"e você tem {int(snap.my_gold)}g no bolso. Olhe a wave e diga se deve empurrar rápido agora "
                    f"e dar recall limpo sem perder minions."
                ),
                needs_vision=True,
                priority="normal",
            )

        # Ouro acumulado no bolso (hora de planejar crash de wave + recall limpo)
        if snap.my_gold >= self.config.high_gold_threshold and since_last >= 95.0:
            self._last_gold_alert_s = now_s
            self._last_wave_check_s = now_s
            return CoachTrigger(
                kind="HIGH_GOLD_RECALL",
                reason=(
                    f"O jogador está com {int(snap.my_gold)} de ouro sem gastar. Olhe os 2 quadros da wave "
                    f"e diga exatamente como preparar o recall (empurrar até a torre agora ou esperar a próxima wave)."
                ),
                needs_vision=True,
                priority="normal",
            )
        return None

    def _low_hp(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Vida baixa na lane (evitar morrer de bobeira por ganância)."""
        now_s = snap.game_time_s
        if (
            snap.phase != "early_lane"
            or now_s < 120.0
            or now_s < self._fountain_guard_until_s
            or snap.hp_pct > 0.34
            or snap.my_gold < 600
            or not self.can_speak(now_s, urgent=True)
            or (now_s - self._last_low_hp_alert_s) < 80.0
        ):
            return None
        self._last_low_hp_alert_s = now_s
        return CoachTrigger(
            kind="LOW_HP_DANGER",
            reason=(
                f"O jogador está com pouca vida ({int(snap.hp_pct * 100)}%) e {int(snap.my_gold)} de ouro. "
                f"Veja na tela/minimapa se há risco de dive ou gank e sugira se vale resetar agora."
            ),
            needs_vision=True,
            priority="alta",
        )

    def _periodic_check(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Check-in periódico: wave na fase de rotas, macro depois dela (sempre pode ficar calado)."""
        now_s = snap.game_time_s
        in_lane = snap.phase == "early_lane"
        interval = self.config.lane_check_interval_s if in_lane else self.config.macro_check_interval_s
        if (
            not self.config.enable_vision
            or now_s < 95.0
            or now_s < self._fountain_guard_until_s
            or (now_s - self._last_wave_check_s) < interval
            or not self.can_speak(now_s)
        ):
            return None
        self._last_wave_check_s = now_s
        if in_lane:
            return CoachTrigger(
                kind="WAVE_CHECK",
                reason=(
                    "Check-in proativo da fase de rotas (Mid). Compare os 2 quadros da wave e o minimapa: "
                    "veja para qual lado os minions estão andando e diga se deve puxar, fazer slow push, "
                    "freezar, dar recall ou jogar colado no lado seguro — OU fique em silêncio se nada relevante mudou."
                ),
                needs_vision=True,
                priority="normal",
            )
        big = self.objectives.big_objectives_up(now_s)
        focus = (
            f"{' e '.join(big)} VIVO: priorize visão, agrupar e não ser pego sozinho."
            if big
            else "Veja qual side está mais empurrada contra você, quem está sozinho e onde agrupar."
        )
        return CoachTrigger(
            kind="MACRO_CHECK",
            reason=(
                f"Check-in de macro ({'late' if snap.phase == 'late_game' else 'mid'} game). {focus} "
                "Se a tela mostrar luta acontecendo ou nada importante mudou, fique em silêncio. "
                "Proibido falar de freeze, slow push, nível 6 ou primeiro recall."
            ),
            needs_vision=True,
            priority="normal",
        )


def _is_me(snap: GameSnapshot, name: str) -> bool:
    player = snap.player_by_name(name)
    return player is not None and player.is_me
