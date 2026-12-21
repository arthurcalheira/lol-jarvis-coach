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
    kind: str  # MATCH_START, OBJECTIVE_SOON, HIGH_GOLD_RECALL, LOW_HP_DANGER, ENEMY_ITEM_SPIKE, DEATH_REVIEW, WAVE_CHECK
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
        self._was_dead: bool = False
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

    def evaluate(self, snap: GameSnapshot) -> CoachTrigger | None:
        """Avalia o estado atual da partida e retorna um gatilho (ou None)."""
        now_s = snap.game_time_s

        # Detecta início de nova partida se o relógio voltou
        if self._last_game_time_s > 0 and now_s < self._last_game_time_s - 5.0:
            self.reset()
        self._last_game_time_s = now_s

        self.objectives.update(snap)

        # Ignora modos que não são Summoner's Rift nos gatilhos de wave/objetivos específicos,
        # mantendo ainda death review e perguntas manuais.
        is_sr = snap.game_mode.upper() in {"CLASSIC", "SWIFTPLAY", "PRACTICETOOL", "TUTORIAL_MODULE_1"}

        # 1. Plano de jogo inicial (Matchup Mid + junglers) entre 0:15 e 1:15
        if not self._match_start_sent and 15.0 <= now_s <= 75.0:
            self._match_start_sent = True
            # Inicializa itens já vistos no começo
            self._record_enemy_items(snap)
            return CoachTrigger(
                kind="MATCH_START",
                reason=(
                    "Início de partida. Dê um plano rápido de 2 frases para o Mid (níveis 1 a 3: "
                    "puxar ou respeitar a wave, e qual lado cuidar do jungler inimigo)."
                ),
                needs_vision=False,
                priority="alta",
            )

        # 2. Revisão na tela de morte (melhor momento para falar sem atrapalhar!)
        just_died = snap.me.is_dead and not self._was_dead
        self._was_dead = snap.me.is_dead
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

        # 3. Alerta de objetivo próximo (45s a 75s antes de nascer) — foco em prioridade de Mid!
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

        # 4. Spike de item grande do oponente de rota ou jungler inimigo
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

        # 5. Ouro acumulado no bolso (hora de planejar crash de wave + recall limpo)
        gold_limit = self.config.high_gold_threshold
        if (
            is_sr
            and now_s >= 150.0
            and snap.my_gold >= gold_limit
            and self._can_speak(now_s, urgent=False)
            and (now_s - self._last_gold_alert_s) >= 95.0
        ):
            self._last_gold_alert_s = now_s
            self._last_wave_check_s = now_s
            return CoachTrigger(
                kind="HIGH_GOLD_RECALL",
                reason=(
                    f"O jogador está com {int(snap.my_gold)} de ouro sem gastar. Olhe a wave na tela "
                    f"e diga exatamente como preparar o recall (empurrar até a torre agora ou esperar a próxima wave)."
                ),
                needs_vision=True,
                priority="normal",
            )

        # 6. Vida baixa na lane (evitar morrer de bobeira por ganância)
        if (
            is_sr
            and 120.0 <= now_s <= 960.0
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

        # 7. Check-in proativo de wave + minimapa (o coração do "Jarvis Mid")
        interval = (
            self.config.lane_check_interval_s
            if snap.phase == "early_lane"
            else self.config.macro_check_interval_s
        )
        if (
            is_sr
            and self.config.enable_vision
            and now_s >= 95.0
            and (now_s - self._last_wave_check_s) >= interval
            and self._can_speak(now_s, urgent=False)
        ):
            self._last_wave_check_s = now_s
            if snap.phase == "early_lane":
                reason = (
                    "Check-in proativo da fase de rotas (Mid). Analise a posição dos minions na tela "
                    "e o minimapa: diga se deve puxar, fazer slow push, freezar, dar recall ou jogar "
                    "colado no lado seguro — OU fique em silêncio se não houver nada útil/novo."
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
