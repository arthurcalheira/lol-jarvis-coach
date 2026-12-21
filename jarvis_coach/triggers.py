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

from .config import Config
from .live_api import GameSnapshot, format_clock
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
    kind: str  # MATCH_START, FIRST_GANK_WINDOW, ENEMY_LEVEL6_DANGER, OBJECTIVE_SOON, ENEMY_ITEM_SPIKE, CANNON_RECALL_WINDOW, HIGH_GOLD_RECALL, LOW_HP_DANGER, BOT_TURRET_SIDE_SWAP, DEATH_REVIEW, WAVE_CHECK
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
        ally_names = {p.game_name.lower() for p in snap.allies} | {p.riot_id.lower() for p in snap.allies}
        for ev in snap.events:
            if ev.event_id in self._processed_ids:
                continue
            self._processed_ids.add(ev.event_id)

            if ev.name == "DragonKill":
                killer_l = ev.killer.lower()
                is_ally = killer_l in ally_names or killer_l.split("#", 1)[0] in ally_names
                dragon_type = str(ev.extra.get("DragonType", "")).lower()
                if dragon_type == "elder" or self.soul_claimed:
                    self.soul_claimed = True
                    self.next_dragon_time_s = ev.time_s + ELDER_RESPAWN_S
                else:
                    if is_ally:
                        self.ally_dragons += 1
                    else:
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
        parts: list[str] = [f"Dragões {self.ally_dragons}x{self.enemy_dragons}"]
        for w in self.active_windows(now_s):
            if w.alive:
                parts.append(f"{w.label} VIVO")
            else:
                remaining = int(w.seconds_until(now_s))
                if remaining <= 180:
                    parts.append(f"{w.label} em {remaining}s ({format_clock(w.spawn_time_s)})")
        return " | ".join(parts)


class TriggerEngine:
    """Decide o momento certo de acionar o Jarvis proativamente sem gerar spam."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.objectives = ObjectiveTracker()
        self.reset()

    def reset(self) -> None:
        self.objectives.reset()
        self._last_game_time_s: float = -1.0
        self._match_start_sent: bool = False
        self._first_gank_warned: bool = False
        self._enemy_lvl6_warned: bool = False
        self._side_swap_warned: bool = False
        self._was_dead: bool = False
        self._prev_gold: float = -1.0
        self._fountain_guard_until_s: float = -1.0
        self._seen_enemy_completed_items: set[tuple[str, int]] = set()
        self._warned_objectives: set[str] = set()

        self._last_spoken_game_s: float = -999.0
        self._last_wave_check_s: float = 0.0
        self._last_gold_alert_s: float = -999.0
        self._last_low_hp_alert_s: float = -999.0
        self._last_death_review_s: float = -999.0
        self._last_item_spike_s: float = -999.0

    def mark_spoken(self, game_time_s: float) -> None:
        """Registra que o Jarvis efetivamente falou (controla o intervalo anti-spam)."""
        self._last_spoken_game_s = game_time_s

    def _can_speak(self, now_s: float, urgent: bool = False) -> bool:
        min_gap = self.config.min_proactive_gap_s
        if urgent:
            min_gap = max(10, min_gap // 2)
        return (now_s - self._last_spoken_game_s) >= min_gap

    @property
    def is_leaving_fountain(self) -> bool:
        return self._last_game_time_s > 0 and self._last_game_time_s < self._fountain_guard_until_s

    def evaluate(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Avalia o estado atual da partida e retorna um gatilho (ou None)."""
        now_s = snap.game_time_s

        # Detecta início de nova partida se o relógio voltou
        if self._last_game_time_s > 0 and now_s < self._last_game_time_s - 5.0:
            self.reset()
        self._last_game_time_s = now_s

        self.objectives.update(snap)

        # Detecta compra recente na base (ouro caiu >= 250g com vida quase cheia) ou respawn recente:
        # pausa WAVE_CHECK por 16s para não gastar análise olhando a fonte!
        if (
            self._prev_gold >= 0
            and not snap.me.is_dead
            and (self._prev_gold - snap.my_gold) >= 250.0
            and snap.hp_pct >= 0.90
        ):
            self._fountain_guard_until_s = max(self._fountain_guard_until_s, now_s + 16.0)
        self._prev_gold = snap.my_gold

        is_sr = snap.game_mode.upper() in {"CLASSIC", "SWIFTPLAY", "PRACTICETOOL", "TUTORIAL_MODULE_1"}

        # 1. Plano de jogo inicial (Matchup Mid + junglers) entre 0:15 e 1:15
        if not self._match_start_sent and 15.0 <= now_s <= 75.0:
            self._match_start_sent = True
            self._record_enemy_items(snap)
            return CoachTrigger(
                kind="MATCH_START",
                reason=(
                    "Início de partida. Dê um plano cirúrgico estilo Challenger em 2 frases para o Mid "
                    "(corrida do nível 2 nas 2 primeiras waves, postura de troca/wave e qual lado cuidar do jungler inimigo)."
                ),
                needs_vision=False,
                priority="alta",
            )

        # 2. Revisão na tela de morte (melhor momento para falar sem atrapalhar!)
        just_died = snap.me.is_dead and not self._was_dead
        just_respawned = (not snap.me.is_dead) and self._was_dead
        self._was_dead = snap.me.is_dead

        if just_respawned:
            self._fountain_guard_until_s = max(self._fountain_guard_until_s, now_s + 16.0)

        if just_died and snap.me.respawn_timer >= 8.0 and (now_s - self._last_death_review_s) >= 75.0:
            self._last_death_review_s = now_s
            return CoachTrigger(
                kind="DEATH_REVIEW",
                reason=(
                    "O jogador acabou de morrer e está na tela de respawn. Dê 1 orientação construtiva "
                    "e calma: ajuste de item contra quem está forte ou foco imediato ao voltar para a lane."
                ),
                needs_vision=False,
                priority="normal",
            )

        # Se estiver morto, não dispara gatilhos de wave/ouro/vida
        if snap.me.is_dead:
            return None

        # 3. Janela do 1º gank da Season 2026 (02:20-02:55, quando a selva nasce ~30s mais cedo!)
        if (
            is_sr
            and not self._first_gank_warned
            and 140.0 <= now_s <= 175.0
            and snap.enemy_jungler is not None
            and not snap.enemy_jungler.is_dead
            and self._can_speak(now_s, urgent=True)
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

        # 4. Oponente do Mid pegou nível 6 ANTES de você (perigo de Flash + Ult imediato!)
        if (
            is_sr
            and not self._enemy_lvl6_warned
            and snap.lane_opponent is not None
            and not snap.lane_opponent.is_dead
            and snap.lane_opponent.level >= 6
            and snap.me.level < 6
            and self._can_speak(now_s, urgent=True)
        ):
            self._enemy_lvl6_warned = True
            opp_name = snap.lane_opponent.champion
            return CoachTrigger(
                kind="ENEMY_LEVEL6_DANGER",
                reason=(
                    f"ALERTA NÍVEL 6: {opp_name} acabou de bater nível 6 enquanto você ainda está nível {snap.me.level}. "
                    "Avise imediatamente para respeitar distância e evitar all-in até você igualar o nível 6."
                ),
                needs_vision=False,
                priority="alta",
            )

        # 5. Alerta de objetivo próximo (45s a 75s antes de nascer) — foco em prioridade de Mid!
        if is_sr and self._can_speak(now_s, urgent=True):
            for w in self.objectives.active_windows(now_s):
                secs = w.seconds_until(now_s)
                if 45.0 <= secs <= 75.0 and w.key not in self._warned_objectives:
                    self._warned_objectives.add(w.key)
                    return CoachTrigger(
                        kind="OBJECTIVE_SOON",
                        reason=(
                            f"{w.label} nasce em {int(secs)} segundos. Avalie a tela/minimapa e diga "
                            f"se o Mid deve empurrar a wave agora para garantir prioridade e resetar ou rotacionar."
                        ),
                        needs_vision=True,
                        priority="alta",
                    )

        # 6. Primeira torre do Bot caiu -> momento clássico de trocar Mid para Side Lane!
        bot_turret_down = any(
            ev.name == "TurretKilled" and "L0" in str(ev.extra.get("TurretKilled", ""))
            for ev in snap.events
        )
        if (
            is_sr
            and not self._side_swap_warned
            and bot_turret_down
            and now_s >= 420.0
            and self._can_speak(now_s, urgent=False)
        ):
            self._side_swap_warned = True
            tp_rule = (
                "como você tem Teleporte, vá para a side oposta ao próximo objetivo"
                if has_spell(snap.me, "teleport", "teleporte")
                else "sem Teleporte, vá para a side do mesmo lado do próximo objetivo"
            )
            return CoachTrigger(
                kind="BOT_TURRET_SIDE_SWAP",
                reason=(
                    f"Uma torre da rota inferior caiu. Oriente o Mid em 1 frase sobre liberar o Mid para o ADC/Suporte "
                    f"e rotacionar para a side lane ({tp_rule})."
                ),
                needs_vision=False,
                priority="normal",
            )

        # 7. Spike de item grande do oponente de rota ou jungler inimigo
        new_spike = self._detect_new_enemy_spike(snap)
        if new_spike and self._can_speak(now_s, urgent=False) and (now_s - self._last_item_spike_s) >= 60.0:
            champ, item_name = new_spike
            self._last_item_spike_s = now_s
            return CoachTrigger(
                kind="ENEMY_ITEM_SPIKE",
                reason=(
                    f"{champ} acabou de fechar {item_name}. Avise brevemente sobre esse pico de poder "
                    f"e como ajustar a postura na wave."
                ),
                needs_vision=False,
                priority="normal",
            )

        # 8. Janela perfeita de Crash + Recall na Wave de Canhão (estilo Challenger!)
        wc = analyze_wave_clock(now_s)
        if (
            is_sr
            and 180.0 <= now_s <= 900.0
            and now_s >= self._fountain_guard_until_s
            and snap.my_gold >= 900.0
            and wc.next_is_cannon
            and 14.0 <= wc.seconds_to_next_mid_meet <= 32.0
            and self._can_speak(now_s, urgent=False)
            and (now_s - self._last_gold_alert_s) >= 90.0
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

        # 9. Ouro acumulado no bolso (hora de planejar crash de wave + recall limpo)
        gold_limit = self.config.high_gold_threshold
        if (
            is_sr
            and now_s >= 150.0
            and now_s >= self._fountain_guard_until_s
            and snap.my_gold >= gold_limit
            and self._can_speak(now_s, urgent=False)
            and (now_s - self._last_gold_alert_s) >= 95.0
        ):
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

        # 10. Vida baixa na lane (evitar morrer de bobeira por ganância)
        if (
            is_sr
            and 120.0 <= now_s <= 960.0
            and now_s >= self._fountain_guard_until_s
            and snap.hp_pct <= 0.34
            and snap.my_gold >= 600
            and self._can_speak(now_s, urgent=True)
            and (now_s - self._last_low_hp_alert_s) >= 80.0
        ):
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

        # 11. Check-in proativo de wave + minimapa (pula se acabou de sair da base/comprar item!)
        interval = (
            self.config.lane_check_interval_s
            if snap.phase == "early_lane"
            else self.config.macro_check_interval_s
        )
        if (
            is_sr
            and self.config.enable_vision
            and now_s >= 95.0
            and now_s >= self._fountain_guard_until_s
            and (now_s - self._last_wave_check_s) >= interval
            and self._can_speak(now_s, urgent=False)
        ):
            self._last_wave_check_s = now_s
            if snap.phase == "early_lane":
                reason = (
                    "Check-in proativo da fase de rotas (Mid). Compare os 2 quadros da wave e o minimapa: "
                    "veja para qual lado os minions estão andando e diga se deve puxar, fazer slow push, "
                    "freezar, dar recall ou jogar colado no lado seguro — OU fique em silêncio se nada relevante mudou."
                )
            else:
                reason = (
                    "Check-in proativo de mid/late game. Analise a tela e o minimapa: avalie side lane, "
                    "empurrar mid antes de objetivo ou risco de pickoff — OU fique em silêncio se nada mudou."
                )
            return CoachTrigger(
                kind="WAVE_CHECK",
                reason=reason,
                needs_vision=True,
                priority="normal",
            )

        return None

    def _record_enemy_items(self, snap: GameSnapshot) -> None:
        for e in snap.enemies:
            for it in e.completed_items:
                self._seen_enemy_completed_items.add((e.champion, it.item_id))

    def _detect_new_enemy_spike(self, snap: GameSnapshot) -> tuple[str, str] | None:
        watched: list[str] = []
        if snap.lane_opponent:
            watched.append(snap.lane_opponent.champion)
        if snap.enemy_jungler:
            watched.append(snap.enemy_jungler.champion)

        found: tuple[str, str] | None = None
        for e in snap.enemies:
            for it in e.completed_items:
                key = (e.champion, it.item_id)
                if key not in self._seen_enemy_completed_items:
                    self._seen_enemy_completed_items.add(key)
                    if found is None and e.champion in watched:
                        found = (e.champion, it.name)
        return found
