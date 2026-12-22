"""Orquestrador principal do LoL Jarvis Coach.

Une todas as camadas otimizadas para Windows 11 sem GPU dedicada (720p):
- Modo `live` (padrão): `gemini-live-1` GA (~0,4s TTFA, áudio nativo, barge-in real, ferramentas
  locais <2 ms e Google Search grátis no Free Tier) com fallback `gemini-4-live` -> `gemini-helium`.
- Inteligência tática Mid estilo Challenger/Faker alimentada pela Riot Live Client Data API +
  Riot Data Dragon (`pt_BR/champion.json` e `item.json` do patch atual).
- Rastreador local do minimapa a 2 FPS com ícones oficiais da Riot e direção real de movimento.
- Captura 720p em janela, sem borda ou tela cheia + 2 quadros temporais para direção da wave.
- Memória da partida inteira (`match_memory`) compartilhada pelos dois cérebros.
- Coach automático de Champ Select via LCU API (somente leitura) + dossiê pré-jogo na partida.
- Voz bidirecional por Push-to-Talk (`MOUSE4`/`F6`) OU Mãos-Livres VAD (`F7`).
"""

from __future__ import annotations

import datetime
import re
import threading
import time
from pathlib import Path
from typing import Any

from .audio_in import HandsFreeVADListener, PushToTalkRecorder
from .brain import PERIODIC_TRIGGERS, GeminiBrain
from .config import Config
from .ddragon import DataDragonClient
from .hotkeys import GlobalHotkeyMonitor
from .lcu import DraftSnapshot, LCUClient
from .live_api import GameSnapshot, LiveClientAPI
from .facts import contradiction, crowded, finished_items, read_base, read_towers, siege, situation
from .live_brain import GeminiLiveSession
from .match_log import MatchLog
from .match_memory import MatchMemory
from .mid_knowledge import analyze_draft_for_pool
from .minimap_calibration import MIN_CALIBRATION_SCORE, MinimapCalibrator
from .minimap_tracker import ZONE_AT_PT, MapFight, MinimapAlert, MinimapDetection, MinimapTracker
from .prompts import build_match_context
from .screen import ScreenCapture, ScreenCapturer
from .team_read import TeamReader
from .triggers import CoachTrigger, TriggerEngine
from .voice import JarvisSpeaker, play_beep
from .window_focus import enable_windows_dpi_awareness, is_lol_window_focused


MATCH_LOST_AFTER_S = 25.0  # API muda por menos que isso é engasgo do PC, não fim de partida
LIVE_SYNC_INTERVAL_S = 60.0
MINIMAP_DEBUG_MAX_FILES = 400
# Calls de macro: valem alguns segundos de espera para conferir na tela se fazem sentido.
GLANCE_TRIGGERS = frozenset(
    {"STRATEGY", "AFTER_FIGHT", "OBJECTIVE_SOON", "OBJECTIVE_FREE", "MAP_NUMBERS", "BUFF_TAKEN", "HIGH_GOLD_RECALL"}
)


# Estas também esperam a calma, mas não gastam uma olhada na tela.
CALM_TRIGGERS = GLANCE_TRIGGERS | {"ITEM_READY", "NEXT_ITEM", "HABIT", "ENEMY_ITEM_SPIKE"}
CALIBRATE_FROM_S = 3.0
CALIBRATION_TRIES = 60  # 12 no primeiro minuto, depois uma a cada 30s


class JarvisCoach:
    """Orquestrador completo do Jarvis (Champ Select -> Partida ao Vivo -> Pós-Jogo)."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.ddragon = DataDragonClient(cache_dir=config.ddragon_cache_dir)
        self.api = LiveClientAPI(url=config.live_api_url, item_lookup=self.ddragon.item_cost)
        self.lcu = LCUClient(ddragon=self.ddragon, custom_install_dir=config.lol_install_dir)
        self.triggers = TriggerEngine(config)
        self.minimap_tracker = MinimapTracker()
        self.match_memory = MatchMemory()
        self.screen = ScreenCapturer(
            monitor_index=config.monitor_index,
            minimap_side=config.minimap_side,
            minimap_ratio=config.minimap_ratio,
            lane_max_width=config.lane_max_width,
            backend=config.capture_backend,
        )
        self.brain = GeminiBrain(config, ddragon=self.ddragon)
        self.brain.on_log = lambda msg: self._log("CÉREBRO", msg)
        self.speaker = JarvisSpeaker(config)
        self.recorder = PushToTalkRecorder()
        self.live_session: GeminiLiveSession | None = None

        self.vad_listener = HandsFreeVADListener(
            on_utterance=self._on_hands_free_utterance,
            is_suppressed=self._is_hands_free_suppressed,
            silence_s=config.vad_silence_s,
            energy_multiplier=config.vad_energy_multiplier,
        )

        self.hotkeys = GlobalHotkeyMonitor(
            ptt_keys=config.ptt_keys,
            hands_free_keys=config.hands_free_keys,
            inspect_keys=config.inspect_keys,
            mute_keys=config.mute_keys,
            on_ptt_down=self._on_ptt_down,
            on_ptt_up=self._on_ptt_up,
            on_hands_free_toggle=self._on_hands_free_toggle,
            on_inspect=self._on_inspect_now,
            on_mute_toggle=self._on_mute_toggle,
        )

        self.team_reader = TeamReader()
        self.match_log = MatchLog(
            config.logs_dir, enabled=config.match_log, secrets=(config.gemini_api_key, config.claude_api_key)
        )
        self.triggers.build.ddragon = self.ddragon
        self.triggers.map_fight = self._map_fight
        self.triggers.sightings = lambda: self.minimap_tracker.sightings(self._game_now())

        self._stop_event = threading.Event()
        self._busy_lock = threading.Lock()
        self._proactive_muted = False
        self._hands_free_enabled = config.hands_free_default
        self._ptt_streaming_live = False
        self._ptt_live_drops = 0
        self._live_fallback_notified = False

        self._in_match = False
        self._match_finished_guard = False
        self._matches_played = 0
        self._last_snapshot: GameSnapshot | None = None
        self._last_snapshot_at: float = 0.0
        self._last_draft: DraftSnapshot | None = None
        self._last_draft_advised_sig: str = ""
        self._pregame_scouting_brief: str = ""
        self._last_lcu_poll_t: float = 0.0
        self._last_live_sync_t: float = 0.0
        self._last_live_sync_state: tuple[object, ...] = ()
        self._under_siege = ""
        self._logged_events: set[int] = set()
        self._minimap_samples = 0
        self._last_state_log_s: float = -999.0
        self._match_notes: list[str] = []
        self._match_stop_event = threading.Event()
        self._minimap_thread: threading.Thread | None = None

        self._last_player_request_t: float = -999.0  # último PTT/pergunta: o jogador tem prioridade
        self._voice_generation = 0  # muda a cada corte de voz, para frases antigas não voltarem
        self._live_retry_at: float = 0.0
        self._live_retry_wait_s: float = 60.0
        self._last_capture_ok_t: float = 0.0
        self._capture_warned = False
        self._debug_files_saved = 0
        self._last_loop_error_t: float = -999.0

    @property
    def _using_live_voice(self) -> bool:
        connected = self.live_session is not None and self.live_session.is_connected
        if (
            not connected
            and self.live_session is not None
            and self.live_session.fatal_error is not None
            and not self._live_fallback_notified
        ):
            self._live_fallback_notified = True
            self._log(
                "AVISO",
                "Sessão Gemini Live encerrada no meio da partida — seguindo automaticamente no modo Gemini Helium Streaming.",
            )
        return connected

    @property
    def _is_jarvis_speaking(self) -> bool:
        """Falando ou já preparando uma resposta: mandar outra coisa agora cortaria essa fala."""
        live_busy = self.live_session.is_busy if self.live_session else False
        return live_busy or self.speaker.is_speaking

    def _game_now(self) -> float:
        """Relógio do jogo agora. O snapshot é de até 1s atrás; o minimapa precisa do tempo exato."""
        snap = self._last_snapshot
        if snap is None:
            return 0.0
        return snap.game_time_s + min(6.0, max(0.0, time.monotonic() - self._last_snapshot_at))

    def _is_hands_free_suppressed(self) -> bool:
        return self._is_jarvis_speaking or self.recorder.is_recording

    def _log(self, tag: str, message: str) -> None:
        now = datetime.datetime.now().strftime("%H:%M:%S")
        print(f"[{now}] [{tag}] {message}", flush=True)
        self.match_log.write(tag, message)

    def _build_full_tactical_context(self, snap: GameSnapshot, include_dialog: bool = True) -> str:
        """Estado + minimapa + Mid IQ + memória da partida em um texto só."""
        return build_match_context(
            snap,
            objectives_text=self.triggers.objectives.summary_text(snap.game_time_s),
            map_memory=self.minimap_tracker.format_map_memory(max(snap.game_time_s, self._game_now())),
            match_memory=self.match_memory.render(include_dialog=include_dialog),
            analysis=self._analysis(snap),
            ddragon=self.ddragon,
            seen=self.triggers.sightings(),
        )

    def _analysis(self, snap: GameSnapshot) -> str:
        """Comportamento dos times + a última leitura do estrategista."""
        if not snap.is_summoners_rift:
            return ""
        parts = [self.team_reader.render(snap, self.match_memory.kills())]
        parts.append(self.triggers.strategist.context(snap.game_time_s))
        parts.append(self.triggers.build.context(snap))
        return "\n".join(p for p in parts if p)

    def _live_context_seed(self) -> str:
        """Resumo para uma sessão Live que nasceu sem memória (reconexão ou partida nova)."""
        snap = self._last_snapshot
        if not self._in_match or snap is None:
            return ""
        brief = f"Dossiê pré-jogo:\n{self._pregame_scouting_brief}\n\n" if self._pregame_scouting_brief else ""
        return (
            "[Memória da partida em andamento — só para você saber, não responda agora]\n"
            f"{brief}{self._build_full_tactical_context(snap)}"
        )

    # ------------------------------------------------------------------
    # Ferramentas locais (<2 ms) expostas ao Gemini Live 1 (Function Calling)
    # ------------------------------------------------------------------
    def _build_live_tool_handlers(self) -> dict[str, Any]:
        return {
            "consultar_estado_partida": self._tool_get_match_state,
            "consultar_historico_partida": self._tool_get_history,
            "consultar_minimapa": self._tool_get_minimap,
            "olhar_tela_agora": self._tool_capture_screen,
        }

    def _tool_get_match_state(self, _args: dict[str, Any]) -> str:
        snap = self.api.fetch_snapshot(preferred_role=self.config.role) or self._last_snapshot
        if snap is not None:
            return self._build_full_tactical_context(snap, include_dialog=False)
        if self._last_draft is not None:
            return self._last_draft.to_prompt_context()
        return "Nenhuma partida ativa ou Champ Select detectado no momento."

    def _tool_get_history(self, _args: dict[str, Any]) -> str:
        return self.match_memory.render(max_events=30) or "Nada relevante aconteceu ainda nesta partida."

    def _tool_get_minimap(self, _args: dict[str, Any]) -> str:
        snap = self._last_snapshot
        if snap is None:
            return "Partida ainda não iniciada; sem leituras do minimapa."
        mem = self.minimap_tracker.format_map_memory(self._game_now())
        return mem or "Nenhum campeão inimigo confirmado no minimapa nos últimos 90 segundos."

    def _tool_capture_screen(self, _args: dict[str, Any]) -> tuple[str, ScreenCapture | None]:
        if not self.config.enable_vision:
            return "Visão de tela está desativada no .env.", None
        if not is_lol_window_focused(require_focus=self.config.require_lol_focus):
            return "A janela do League of Legends não está em foco no momento (Alt-Tab).", None
        cap = self.screen.capture()
        if cap is None:
            return f"Não foi possível capturar a tela agora ({self.screen.last_problem or 'sem imagem'}).", None
        return "Captura atual em 720p e recorte do minimapa enviados. Analise a imagem agora.", cap

    def _print_banner(self) -> None:
        helium_voice = (
            f"{self.config.live_voice_name} ({self.config.gemini_tts_model})"
            if self.config.tts_engine in {"auto", "gemini"}
            else self.config.voice_name
        )
        mode_str = (
            f"LIVE INSTANTÂNEO ({self.live_session.active_model}, voz {self.config.live_voice_name}, ~0.4s)"
            if self._using_live_voice and self.live_session is not None
            else f"HELIUM STREAMING ({self.config.gemini_model}, voz {helium_voice})"
        )
        print("=" * 72)
        print("  LoL JARVIS COACH v4.7 — Assistente Proativo (Mid Challenger / 720p)")
        print("=" * 72)
        print(f"  Motor Voz  : {mode_str}")
        print(
            f"  Rota / Elo : {self.config.role} ({self.config.player_rank}) | "
            f"Pool: Mono {self.config.main_champion} (reserva: {', '.join(self.config.backup_champions)})"
        )
        print(
            f"  Visão 720p : {'LIGADA (auto-trava LoL / 2 frames)' if self.config.enable_vision else 'DESLIGADA'} | "
            f"Minimapa 2 FPS: {'LIGADO' if self.config.enable_minimap_tracker else 'DESLIGADO'}"
        )
        if not self.config.enable_strategist:
            strategist = "DESLIGADO"
        elif self.brain.claude.configured:
            strategist = f"{self.config.claude_model} (até US$ {self.config.claude_max_usd_per_match:.2f} por partida)"
        else:
            strategist = f"{self.config.strategist_model} (grátis, raciocínio {self.config.thinking_strategist})"
        print(f"  Estrategista: {strategist}")
        print(f"  ChampSelect: {'LCU AUTOMÁTICO + DOSSIÊ' if self.config.enable_lcu_draft else 'DESLIGADO'}")
        print(f"  Falar (PTT): segure {' ou '.join(self.config.ptt_keys)}")
        print(
            f"  Mãos-Livres: toque em {' ou '.join(self.config.hands_free_keys)} "
            f"(atual: {'ON' if self._hands_free_enabled else 'OFF'})"
        )
        print(f"  Olhar wave : toque em {' ou '.join(self.config.inspect_keys)}")
        print(f"  Silenciar  : toque em {' ou '.join(self.config.mute_keys)} (Ctrl+C para sair)")
        print("=" * 72)

    def _init_live_mode_if_enabled(self, quiet: bool = False) -> bool:
        if self.config.coach_mode != "live":
            return False
        if not quiet:
            self._log("SISTEMA", f"Conectando ao {self.config.live_model} (áudio nativo ~0,4s)...")
        session = GeminiLiveSession(
            config=self.config,
            on_transcript=self._on_live_jarvis_transcript,
            on_user_transcript=self._on_player_transcript,
            on_status=lambda msg: None if quiet and not self._using_live_voice else self._log("LIVE", msg),
            tool_handlers=self._build_live_tool_handlers(),
            context_provider=self._live_context_seed,
        )
        if session.start(connect_timeout_s=8.0):
            self.live_session = session
            self._live_fallback_notified = False
            self._live_retry_wait_s = 60.0
            return True
        session.close()
        self._live_retry_at = time.monotonic() + self._live_retry_wait_s
        if not quiet:
            self._log(
                "AVISO",
                "Não foi possível conectar ao Gemini Live agora — ativando fallback automático para Gemini Helium Streaming.",
            )
        return False

    def _retry_live_if_due(self) -> None:
        """Internet caiu e voltou: tenta recuperar a voz Live em vez de ficar no Helium para sempre."""
        now = time.monotonic()
        if self.config.coach_mode != "live" or self._using_live_voice or now < self._live_retry_at:
            return
        dead = self.live_session
        if dead is not None and dead.fatal_error is None:
            return
        self._live_retry_at = now + self._live_retry_wait_s + 20.0
        self._live_retry_wait_s = min(300.0, self._live_retry_wait_s * 2)
        self.live_session = None

        def _worker() -> None:
            if dead is not None:
                dead.close()
            if self._init_live_mode_if_enabled(quiet=True):
                self._log("LIVE", "Voz Live recuperada.")

        threading.Thread(target=_worker, name="jarvis-live-retry", daemon=True).start()

    def _on_player_transcript(self, text: str) -> None:
        if text:
            self._log("VOCÊ", text)
            self.match_memory.note_player(self._clock(), text)

            snap = self._last_snapshot
            chosen = self.triggers.build.hear_player(text, snap) if self._in_match and snap is not None else ""
            if chosen:
                self._log("ITEM", f"Alvo escolhido por você: {chosen}")

    def _map_fight(self) -> MapFight | None:
        snap = self._last_snapshot
        return self.minimap_tracker.fight(self._game_now(), snap.me.team) if snap is not None else None

    def _clock(self) -> str:
        return self._last_snapshot.clock if self._last_snapshot else "lobby"

    def _record_jarvis_line(self, text: str, tag: str = "") -> None:
        """Único lugar que guarda o que foi FALADO (memória, anti-repetição e relatório pós-jogo)."""
        clock = self._clock()
        self._match_notes.append(f"[{clock}] {f'({tag}) ' if tag else ''}{text}")
        self.brain.remember_spoken(clock, text)
        self.match_memory.note_jarvis(clock, text)
        self._log("JARVIS", f"{clock} | {text}")
        snap = self._last_snapshot
        wrong = contradiction(text, snap) if snap is not None else ""
        if wrong:
            self._log("ERRO DE FATO", f"Falei algo que não bate com o jogo: {wrong}.")

    def _on_live_jarvis_transcript(self, text: str) -> None:
        if text:
            self._record_jarvis_line(text)

    def _say_direct(
        self,
        text: str,
        interrupt: bool = False,
        cache_key: str | None = None,
        ttl_s: float | None = None,
        for_player: bool = False,
    ) -> None:
        """Fala uma frase exata usando a voz única do modo ativo (Live ou Helium)."""
        if self._using_live_voice and self.live_session is not None:
            if interrupt:
                self.live_session.interrupt()
            self.live_session.prompt_speech(
                "Leia em voz alta, em português do Brasil, EXATAMENTE a frase entre aspas. Não acrescente, não troque "
                f'e não comente nada: "{text}"',
                for_player=for_player,
            )
            return
        self.speaker.speak(text, interrupt=interrupt, cache_key=cache_key, ttl_s=ttl_s)

    def _say_failure(self) -> None:
        """O jogador pediu algo e não deu: ele está olhando o jogo, então precisa OUVIR que falhou."""
        play_beep(300, 160, enabled=self.config.enable_beep)
        self.speaker.speak("Não consegui responder agora. Tenta de novo.", cache_key="falha_resposta", ttl_s=15.0)

    def run(self) -> None:
        """Loop principal: Champ Select (LCU) -> Partida ao Vivo -> Pós-Jogo."""
        if not self.config.has_valid_api_key:
            print("\n[ERRO] GEMINI_API_KEY não configurada no arquivo .env!")
            print("1. Pegue sua chave grátis em: https://aistudio.google.com/apikey")
            print("2. Abra o arquivo .env na pasta do projeto e cole a chave.")
            return

        # Garante coordenadas exatas de pixels mesmo com escala 125%/150% no Windows 11!
        enable_windows_dpi_awareness()

        self._init_live_mode_if_enabled()
        self._print_banner()

        if self.hotkeys.start():
            self._log("SISTEMA", "Atalhos globais ativos (modo Win32 sem hooks).")
        else:
            self._log("SISTEMA", "Atalhos globais nativos só rodam no Windows; modo passivo ativo.")

        if self._hands_free_enabled:
            if self.vad_listener.start():
                self._log("MÃOS-LIVRES", "Escuta contínua ativada (diga 'Jarvis' + sua pergunta).")
            else:
                self._hands_free_enabled = False

        # Pré-carrega catálogo Data Dragon PT-BR (campeões + itens do patch atual) em background
        threading.Thread(target=self.ddragon.preload_all, daemon=True).start()

        self._log("SISTEMA", "Aguardando Champ Select ou partida do League of Legends...")
        if self._using_live_voice and self.live_session is not None:
            self.live_session.prompt_speech("Diga apenas: Jarvis online. Aguardando sua partida.")
        else:
            self.speaker.speak("Jarvis online. Aguardando sua partida.", cache_key="startup")

        try:
            while not self._stop_event.is_set():
                try:
                    self._poll_once()
                except Exception as exc:
                    # Um dado inesperado da API não pode derrubar o Jarvis no meio da partida.
                    if time.monotonic() - self._last_loop_error_t > 30.0:
                        self._last_loop_error_t = time.monotonic()
                        self._log("AVISO", f"Erro no loop principal (seguindo): {type(exc).__name__}: {exc}")
                self._stop_event.wait(self.config.poll_interval_s)
        except KeyboardInterrupt:
            self._log("SISTEMA", "Encerrando Jarvis...")
        finally:
            self._stop_event.set()
            self._match_stop_event.set()
            self.vad_listener.stop()
            self.hotkeys.stop()
            if self.live_session is not None:
                self.live_session.close()
            self.speaker.close()
            self.screen.close()

    def _poll_once(self) -> None:
        self._retry_live_if_due()
        snap = self.api.fetch_snapshot(preferred_role=self.config.role)
        if snap is not None:
            self._handle_active_snapshot(snap)
        else:
            self._handle_no_snapshot()
            self._poll_champ_select_if_due()

    # ------------------------------------------------------------------
    # Champ Select (LCU API) + Dossiê Pré-Jogo
    # ------------------------------------------------------------------
    def _poll_champ_select_if_due(self) -> None:
        if not self.config.enable_lcu_draft or self._in_match or self._proactive_muted:
            return
        now = time.monotonic()
        if (now - self._last_lcu_poll_t) < 2.5:
            return
        self._last_lcu_poll_t = now

        draft = self.lcu.fetch_champ_select(default_role=self.config.role)
        self._last_draft = draft
        if draft is None:
            self._last_draft_advised_sig = ""
            return

        # Fala dica de draft quando o jogador escolheu campeão ou quando >= 2 inimigos já lockaram
        should_advise = (
            draft.signature != self._last_draft_advised_sig
            and (draft.my_champion_id > 0 or draft.enemy_picks_count >= 2)
            and draft.phase in {"BAN_PICK", "FINALIZATION"}
        )
        if not should_advise or self._is_jarvis_speaking:
            return
        if not self._busy_lock.acquire(blocking=False):
            return

        self._last_draft_advised_sig = draft.signature
        threading.Thread(target=self._run_draft_advice, args=(draft,), daemon=True).start()

    def _language_note(self) -> str:
        return "O cliente do jogador está em INGLÊS: diga runas e itens em inglês.\n" if self.ddragon.client_in_english else ""

    def _run_draft_advice(self, draft: DraftSnapshot) -> None:
        try:
            self._log("DRAFT", f"Champ Select detectado ({draft.my_role} | {draft.my_champion or 'escolhendo'})")
            pool_note = analyze_draft_for_pool(
                my_champion=draft.my_champion,
                enemy_champions=tuple(e.champion_name for e in draft.enemies if e.champion_name),
                bans=draft.bans,
                main_champion=self.config.main_champion,
                backup_champions=self.config.backup_champions,
                ddragon=self.ddragon,
            )
            if self._using_live_voice and self.live_session is not None:
                self.live_session.prompt_speech(
                    f"Champ Select atualizado:\n{draft.to_prompt_context()}\n{pool_note}\n{self._language_note()}"
                    "Dê 1 dica curta e prática respeitando a pool do jogador (Irelia se livre; Akali ou Ahri se banida), "
                    "runa/feitiço ou plano dos níveis 1 a 3."
                )
            else:
                tip = self.brain.advise_champ_select(draft, capture=None)
                if tip:
                    self._log("JARVIS", f"Draft | {tip}")
                    self.speaker.speak(tip, interrupt=False)

            # Na fase FINALIZATION (times completos), gera o dossiê silencioso para a partida
            if draft.phase == "FINALIZATION" and draft.my_champion_id > 0:
                try:
                    brief = self.brain.build_pregame_scouting_brief(draft)
                    if brief:
                        self._pregame_scouting_brief = brief
                        self._log("DRAFT", "Dossiê pré-jogo Challenger salvo para a partida.")
                except Exception:
                    pass
        except Exception as exc:
            self._log("AVISO", f"Falha na dica de Champ Select: {exc}")
        finally:
            self._busy_lock.release()

    # ------------------------------------------------------------------
    # Partida ao Vivo + Rastreador Local do Minimapa a 2 FPS
    # ------------------------------------------------------------------
    def _handle_active_snapshot(self, snap: GameSnapshot) -> None:
        self._last_draft = None

        if self._match_finished_guard:
            # A partida encerrada sempre traz o GameEnd; sem ele, é outra. (Não dá para exigir relógio
            # perto de zero: em PC fraco o jogo termina de carregar com a partida já andando.)
            if any(ev.name == "GameEnd" for ev in snap.events):
                return
            self._match_finished_guard = False

        just_died = (
            self._in_match and snap.me.is_dead and self._last_snapshot is not None and not self._last_snapshot.me.is_dead
        )
        under = siege(snap, self.triggers.sightings()) if self._in_match else ""
        self._last_snapshot = snap
        self._last_snapshot_at = time.monotonic()
        if just_died:
            self._cut_stale_speech("o jogador morreu")
        elif under and not self._under_siege:
            self._cut_stale_speech("estão atacando a base")
        self._under_siege = under

        if not self._in_match:
            self._in_match = True
            self._match_notes = []
            self._last_live_sync_t = time.monotonic()
            self._last_capture_ok_t = time.monotonic()
            self._capture_warned = False
            self.triggers.reset()
            self.minimap_tracker.reset()
            self.match_memory.reset()
            self.team_reader.reset()
            self._last_live_sync_state = ()
            self._logged_events = set()
            self._minimap_samples = 0
            self._last_state_log_s = -999.0
            log_path = self.match_log.open(re.sub(r"[^A-Za-z0-9_-]", "", snap.me.champion))
            if log_path is not None:
                self._log("LOG", f"Gravando o log completo desta partida em {log_path}")
            self.brain.reset_match_memory()
            opp_name = snap.lane_opponent.champion if snap.lane_opponent else "?"
            self._log(
                "PARTIDA",
                f"Conectado! {snap.me.champion} ({snap.me.position}) vs {opp_name} | {snap.side_pt}",
            )
            if self._using_live_voice and self.live_session is not None:
                if self._matches_played > 0:
                    # Conversa nova: sem isso o Jarvis misturaria esta partida com a anterior.
                    self.live_session.start_fresh()
                else:
                    self.live_session.wake_up()
                    if self._pregame_scouting_brief:
                        self.live_session.sync_idle_context(
                            f"[Dossiê pré-jogo da partida que acabou de começar]\n{self._pregame_scouting_brief}"
                        )
            self._matches_played += 1
            if self.config.enable_minimap_tracker and self.config.enable_vision:
                self._start_minimap_tracker_for_match(snap)

        if any(ev.name == "GameEnd" for ev in snap.events):
            self._match_finished_guard = True
            self._finish_match()
            return

        self.match_memory.observe(snap)
        self.team_reader.observe(snap)
        self._log_match_state(snap)
        self._maybe_think_macro(snap)
        busy = self.recorder.is_recording or self._is_jarvis_speaking or self._busy_lock.locked()

        # O motor sempre vê o snapshot (objetivos, combate, itens), mesmo mudo ou ocupado: assim ele
        # não perde avisos únicos nem responde com placar de dragão velho depois.
        trigger = self.triggers.evaluate(snap, can_speak=not busy and not self._proactive_muted)
        if trigger is None:
            if not busy:
                self._sync_live_context(snap)
            return
        self.match_log.write("DECISÃO", f"{snap.clock} | {trigger.kind} | {trigger.line or '(IA) ' + trigger.reason}")
        if not self._busy_lock.acquire(blocking=False):
            self.triggers.release(trigger)
            return
        threading.Thread(
            target=self._run_proactive_trigger,
            args=(snap, trigger, False),
            daemon=True,
        ).start()

    def _cut_stale_speech(self, why: str) -> None:
        """A frase em andamento era para uma situação que acabou de deixar de existir."""
        asked_recently = time.monotonic() - self._last_player_request_t < 10.0
        answering = self.live_session is not None and self.live_session.is_answering_player
        if self._is_jarvis_speaking and not answering and not asked_recently and not self.recorder.is_recording:
            self._log("CHECK", f"Fala cortada: {why}.")
            self._interrupt_all_voice()

    def _log_match_state(self, snap: GameSnapshot) -> None:
        """Estado e eventos crus só no arquivo: é o que permite conferir depois se a call fazia sentido."""
        for ev in snap.events:
            if ev.event_id in self._logged_events:
                continue
            self._logged_events.add(ev.event_id)
            detail = " ".join(f"{k}={v}" for k, v in ev.extra.items() if k in {"TurretKilled", "InhibKilled", "DragonType"})
            names = [p.champion if p else "?" for p in (snap.player_by_name(ev.killer), snap.player_by_name(ev.victim))]
            self.match_log.write("EVENTO", f"{int(ev.time_s)}s {ev.name} {'>'.join(names)} {detail}".rstrip())
        if snap.game_time_s - self._last_state_log_s >= 30.0:
            self._last_state_log_s = snap.game_time_s
            self.match_log.write(
                "ESTADO",
                f"{snap.phase} | ouro {int(snap.my_gold)} | {situation(snap, self.triggers.sightings())} | "
                f"{self.triggers.objectives.summary_text(snap.game_time_s)} | "
                f"{self.minimap_tracker.format_map_memory(self._game_now())} | {self.triggers.build.context(snap)}".replace("\n", " "),
            )

    # ------------------------------------------------------------------
    # Estrategista: pensa em segundo plano, sem segurar nenhuma fala
    # ------------------------------------------------------------------
    def _maybe_think_macro(self, snap: GameSnapshot) -> None:
        if not self.config.enable_strategist or self._proactive_muted:
            return
        strategist = self.triggers.strategist
        epoch = strategist.begin(snap, self.triggers.sightings())
        if epoch:
            threading.Thread(target=self._think_macro, args=(snap, epoch), name="jarvis-macro", daemon=True).start()

    def _think_macro(self, snap: GameSnapshot, epoch: int) -> None:
        started = time.monotonic()
        plan = None
        try:
            capture = None
            if self.config.enable_vision and is_lol_window_focused(require_focus=self.config.require_lol_focus):
                capture = self.screen.capture()
            plan = self.brain.strategic_plan(self._build_full_tactical_context(snap), capture)
        except Exception as exc:
            self._log("ESTRATEGISTA", f"Sem análise desta vez: {exc}")
        finally:
            kept = self.triggers.strategist.finish(
                epoch, snap, plan, self._game_now(), float(self.config.strategist_interval_s)
            )
        if kept and plan is not None:
            calls_text = " || ".join(f"{c.when}: {c.text}" for c in plan.calls) or "nenhuma call"
            self._log("ESTRATEGISTA", f"{snap.clock} | Análise pronta em {time.monotonic() - started:.0f}s.")
            self.match_log.write("PLANO", f"{plan.reading} | {plan.plan} | {calls_text}")
            latest = self._last_snapshot or snap
            if plan.item and self.triggers.build.propose(plan.item, plan.item_reason, latest):
                self.match_log.write("ITEM", f"Alvo: {self.triggers.build.target} ({plan.item_reason})")
            elif plan.item:
                self.match_log.write("ITEM", f"Sugestão recusada: {plan.item} (alvo: {self.triggers.build.target or 'nenhum'})")

    def _fresh_facts(self, snap: GameSnapshot) -> str:
        """Só o que é verdade neste segundo: quem vive, bases, e onde cada inimigo foi visto."""
        where = self.minimap_tracker.format_map_memory(self._game_now(), max_age_s=40.0)
        owned = finished_items(snap)
        items = f"ITENS PRONTOS QUE O JOGADOR JÁ TEM (nunca recomende de novo): {', '.join(owned)}." if owned else ""
        head = "[Telemetria silenciosa — não responda]"
        parts = (head, situation(snap, self.triggers.sightings()), items, self.triggers.build.context(snap), where)
        return "\n".join(p for p in parts if p)

    def _sync_live_context(self, snap: GameSnapshot) -> None:
        """Conta para a sessão Live o que mudou, em silêncio e só quando ninguém está falando.

        Vai o estado atual + acontecimentos novos. O pacote completo segue nos gatilhos e nas
        ferramentas; repeti-lo aqui enchia a janela da sessão e empurrava a conversa para fora.
        """
        now_m = time.monotonic()
        if not self._using_live_voice or self.live_session is None or self.live_session.is_standby:
            return
        # Morte, renascimento e torre vão na hora: é o que o modelo não pode errar se o jogador perguntar.
        towers = read_towers(snap)
        state = (
            frozenset((p.team, p.champion) for p in (*snap.allies, *snap.enemies) if p.is_dead),
            tuple(towers.ally.values()),
            tuple(towers.enemy.values()),
            read_base(snap, True).inhibs_down,
            self._under_siege,
            tuple(finished_items(snap)),
        )
        changed = bool(self._last_live_sync_state) and state != self._last_live_sync_state
        due = now_m - self._last_live_sync_t >= LIVE_SYNC_INTERVAL_S and not self.triggers.combat.in_combat(snap.game_time_s)
        if not due:
            if changed or not self._last_live_sync_state:
                self._last_live_sync_state = state
            if changed:
                self.live_session.sync_idle_context(self._fresh_facts(snap))
            return
        self._last_live_sync_state = state
        self._last_live_sync_t = now_m
        parts = [situation(snap, self.triggers.sightings()), self.triggers.strategist.context(snap.game_time_s)]
        parts += [snap.to_compact_context(self.triggers.objectives.summary_text(snap.game_time_s))]
        parts.append(self.minimap_tracker.format_map_memory(self._game_now()))
        news = self.match_memory.drain_updates(snap.game_time_s)
        if news:
            parts.append(f"Aconteceu desde a última atualização: {news}")
        self.live_session.sync_idle_context(
            "[Telemetria silenciosa atualizada — não responda ainda]\n" + "\n".join(p for p in parts if p)
        )

    def _start_minimap_tracker_for_match(self, snap: GameSnapshot) -> None:
        """Baixa os ícones dos 10 campeões (cache em disco) e liga o loop do minimapa a 2 FPS."""
        self._match_stop_event.set()
        match_stop = threading.Event()
        self._match_stop_event = match_stop
        enemies = [(e.champion, e.raw_champion_name) for e in snap.enemies]
        allies = [(a.champion, a.raw_champion_name) for a in snap.allies]

        def _bootstrap_and_loop() -> None:
            missing = list(enemies)
            missing_allies = list(allies)
            next_icon_try = 0.0
            calibration_tries = CALIBRATION_TRIES if self.config.minimap_auto_size and snap.is_summoners_rift else 0
            next_calibration = 0.0
            next_language_check = 0.0
            announced = False
            while self._in_match and not match_stop.is_set() and not self._stop_event.is_set():
                t0 = time.monotonic()
                try:
                    if (missing or missing_allies) and t0 >= next_icon_try:
                        had_missing = bool(missing)
                        missing = [e for e in missing if not self._load_enemy_icon(*e)]
                        missing_allies = [a for a in missing_allies if not self._load_ally_icon(*a)]
                        next_icon_try = time.monotonic() + 30.0
                        if not announced or (had_missing and not missing):
                            announced = True
                            ok = len(enemies) - len(missing)
                            self._log("MINIMAPA", f"Rastreador ativo para {ok}/{len(enemies)} inimigos.")
                    if t0 >= next_language_check and self._last_snapshot is not None:
                        next_language_check = t0 + 30.0
                        players = (*self._last_snapshot.allies, *self._last_snapshot.enemies)
                        self.ddragon.learn_client_language([(it.name, it.name_pt) for p in players for it in p.items])
                    if is_lol_window_focused(require_focus=self.config.require_lol_focus):
                        # A API já responde na tela de carregamento, onde ainda não há minimapa para medir.
                        if calibration_tries > 0 and t0 >= next_calibration and self._game_now() >= CALIBRATE_FROM_S:
                            calibration_tries -= 1
                            tried = CALIBRATION_TRIES - calibration_tries
                            next_calibration = t0 + (5.0 if tried < 12 else 30.0)
                            if self._calibrate_minimap(warn=tried == 12):
                                calibration_tries = 0
                        if self.minimap_tracker.registered_champions:
                            self._track_minimap_frame()
                    else:
                        self._last_capture_ok_t = t0  # Alt-Tab não é "tela cega"
                except Exception as exc:
                    if t0 - self._last_loop_error_t > 30.0:
                        self._last_loop_error_t = t0
                        self._log("AVISO", f"Erro no rastreador do minimapa (seguindo): {type(exc).__name__}: {exc}")
                match_stop.wait(timeout=max(0.05, self._minimap_step_s() - (time.monotonic() - t0)))

        self._minimap_thread = threading.Thread(target=_bootstrap_and_loop, name="jarvis-minimap", daemon=True)
        self._minimap_thread.start()

    def _minimap_step_s(self) -> float:
        """Intervalo entre fotos do minimapa. O ritmo cheio só serve para medir gank na fase de rotas;
        depois dela 1 foto por segundo basta, e alivia o PC justamente nas teamfights."""
        fps = max(0.5, self.config.minimap_fps)
        snap = self._last_snapshot
        return 1.0 / (fps if snap is None or snap.phase == "early_lane" else min(1.0, fps))

    def _load_enemy_icon(self, champion: str, raw_name: str) -> bool:
        icon = self.ddragon.get_champion_icon(champion, raw_champion_name=raw_name)
        return icon is not None and self.minimap_tracker.register_enemy_icon(champion, icon)

    def _load_ally_icon(self, champion: str, raw_name: str) -> bool:
        icon = self.ddragon.get_champion_icon(champion, raw_champion_name=raw_name)
        return icon is not None and self.minimap_tracker.register_ally_icon(champion, icon)

    def _calibrate_minimap(self, warn: bool) -> bool:
        """Acha tamanho e lado reais do minimapa; se não tiver certeza, mantém o do .env."""
        map_image = self.ddragon.get_map_image()
        if map_image is None:
            return False
        calibrator = MinimapCalibrator(map_image)
        found = []
        for side in ("right", "left"):
            corner = self.screen.capture_corner(side)
            result = calibrator.locate(corner, side) if corner is not None else None
            if result is not None:
                found.append(result)
        score, box = max(found, key=lambda f: f[0]) if found else (0.0, None)
        if box is not None and score >= MIN_CALIBRATION_SCORE:
            self.screen.set_minimap_box(box)
            side_pt = "direito" if box.side == "right" else "esquerdo"
            self._log("MINIMAPA", f"Tamanho detectado: {box.ratio:.3f} da altura, lado {side_pt} (certeza {score:.2f}).")
            return True
        if warn:
            self._log(
                "MINIMAPA",
                f"Ainda não reconheci o tamanho do minimapa (certeza {score:.2f}); usando MINIMAP_RATIO="
                f"{self.config.minimap_ratio} e tentando de novo. Confira o debug_minimap.jpg do testar_jarvis.bat.",
            )
        return False

    def _track_minimap_frame(self) -> None:
        # Continua rastreando morto ou mudo: é quando o jogador mais pergunta onde está todo mundo.
        snap = self._last_snapshot
        if snap is None:
            return
        image = self.screen.capture_minimap_image()
        now_m = time.monotonic()
        if image is None:
            self._warn_if_blind(now_m)
            return
        self._last_capture_ok_t = now_m
        alerts = self.minimap_tracker.update(
            image, snap, now_s=self._game_now(), can_alert=self._can_minimap_alert
        )
        jungler = snap.enemy_jungler.champion if snap.enemy_jungler else ""
        for det in self.minimap_tracker.confirmed_now:
            if det.champion == jungler:
                self.match_memory.note_sighting(self._game_now(), det.champion, ZONE_AT_PT.get(det.zone, det.zone))
        self._save_minimap_sample(image)
        if self.config.minimap_debug:
            self._save_minimap_debug(image, self.minimap_tracker.confirmed_now, bool(alerts))
        for alert in alerts:
            self._dispatch_minimap_alert(alert)

    def _warn_if_blind(self, now_m: float) -> None:
        """Avisa uma vez, por voz, que a tela não está sendo vista (o console fica atrás do jogo)."""
        if self._capture_warned or now_m - self._last_capture_ok_t < 20.0 or self._is_jarvis_speaking:
            return
        self._capture_warned = True
        self._log(
            "AVISO",
            f"Não estou conseguindo ver a tela do jogo ({self.screen.last_problem}). "
            "Se estiver em Tela Cheia, use Sem Moldura; voz, ouro, itens e objetivos continuam funcionando.",
        )
        self._say_direct("Não estou conseguindo ver sua tela. O resto continua funcionando.", cache_key="sem_tela")

    def _save_minimap_sample(self, image: Any) -> None:
        """Quatro recortes por partida, ao lado do log: mostram a cor real dos ícones para melhorar o rastreador."""
        times = (240.0, 600.0, 1080.0, 1500.0)
        if self._minimap_samples >= len(times) or self._game_now() < times[self._minimap_samples]:
            return
        self._minimap_samples += 1
        path = self.match_log.sibling(f"minimapa_{self._minimap_samples}.png")
        if path is not None:
            image.save(path)

    def _save_minimap_debug(self, image: Any, detections: list[MinimapDetection], alerted: bool) -> None:
        """MINIMAP_DEBUG=true: guarda recortes reais para calibrar o rastreador depois."""
        if self._debug_files_saved >= MINIMAP_DEBUG_MAX_FILES:
            return
        self._debug_files_saved += 1
        folder = self.config.minimap_debug_dir
        folder.mkdir(parents=True, exist_ok=True)
        seen = "_".join(f"{re.sub(r'[^A-Za-z]', '', d.champion)}-{d.zone}" for d in detections) or "nada"
        name = f"{self._debug_files_saved:04d}_{int(self._game_now())}s{'_ALERTA' if alerted else ''}_{seen}.png"
        image.save(folder / name[:180])

    def _can_minimap_alert(self, priority: str) -> bool:
        if self._proactive_muted or self.recorder.is_recording:
            return False
        if self.live_session is not None and self.live_session.is_answering_player:
            return False
        if time.monotonic() - self._last_player_request_t < 10.0 and (
            self._busy_lock.locked() or self.speaker.is_speaking
        ):
            return False  # nem gank corta a resposta que o jogador pediu
        if priority == "alta":
            return True  # gank chegando vale mesmo trocando com o oponente
        now_s = self._game_now()
        return (
            not self._is_jarvis_speaking
            and self.triggers.can_speak(now_s)
            and not self.triggers.combat.in_combat(now_s)
        )

    def _dispatch_minimap_alert(self, alert: MinimapAlert) -> None:
        # O último estado tem até 1s: confere na fonte (leitura local) para não mandar um morto recuar.
        fresh = self.api.fetch_snapshot(preferred_role=self.config.role) or self._last_snapshot
        if fresh is not None and fresh.me.is_dead:
            return
        self.triggers.mark_spoken(alert.game_time_s)
        self._log("MINIMAPA", alert.message)
        if not self._using_live_voice:
            self._record_jarvis_line(alert.message, tag="MINIMAPA")
        self._say_direct(alert.message, interrupt=(alert.priority == "alta"), ttl_s=4.0)

    def _handle_no_snapshot(self) -> None:
        if not self._in_match:
            return
        if time.monotonic() - self._last_snapshot_at >= MATCH_LOST_AFTER_S:
            self._finish_match()

    def _capture_for_trigger(self, trigger: CoachTrigger) -> ScreenCapture | None:
        if not trigger.needs_vision or not self.config.enable_vision:
            return None
        if not is_lol_window_focused(require_focus=self.config.require_lol_focus):
            return None
        # Para decisões de wave, captura 2 quadros 720p espaçados para enxergar a direção dos minions!
        if trigger.kind in {"WAVE_CHECK", "MANUAL_INSPECT"}:
            return self.screen.capture_wave_pair(gap_s=self.config.wave_frame_gap_s)
        return self.screen.capture()

    def _capture_now(self) -> ScreenCapture | None:
        if not self.config.enable_vision or not is_lol_window_focused(require_focus=self.config.require_lol_focus):
            return None
        return self.screen.capture()

    def _still_worth_saying(self, snap: GameSnapshot, trigger: CoachTrigger, started_at: float) -> bool:
        """Confere de novo na hora de falar: capturar e pensar leva segundos, e o jogo não espera."""
        if self._proactive_muted or self.recorder.is_recording or self._last_player_request_t > started_at:
            return False
        latest = self._last_snapshot
        if not self._in_match or latest is None or self._is_jarvis_speaking:
            return False
        # As frases que saem sem olhar a tela são ditas no instante da decisão, e o motor já pesou o combate.
        if not trigger.line or trigger.kind in CALM_TRIGGERS:
            if self.triggers.combat.in_combat(self._game_now()) or self._in_the_crowd(latest):
                return False
        if latest.me.is_dead != snap.me.is_dead:
            return False
        if trigger.line:
            seen = self.triggers.sightings()
            if contradiction(trigger.line, latest, seen) or crowded(trigger.line, latest, seen):
                return False
        return time.monotonic() - started_at <= (12.0 if trigger.needs_vision else 8.0)

    def _in_the_crowd(self, snap: GameSnapshot) -> bool:
        """Dois ou mais inimigos em cima do jogador: é luta, mesmo que ele ainda não tenha levado dano."""
        near = self.minimap_tracker.view(self._game_now()).enemies_near_me
        return not snap.me.is_dead and len(near) >= 2

    def _run_proactive_trigger(self, snap: GameSnapshot, trigger: CoachTrigger, force_speak: bool) -> None:
        started_at = time.monotonic()
        try:
            capture = self._capture_for_trigger(trigger)
            if trigger.needs_vision and self.config.enable_vision and capture is None and not force_speak:
                if trigger.kind in PERIODIC_TRIGGERS or not is_lol_window_focused(self.config.require_lol_focus):
                    self.triggers.release(trigger)
                    return  # Alt-Tab, ou check-in que só existe por causa da imagem
            if not force_speak and not self._still_worth_saying(snap, trigger, started_at):
                self.triggers.release(trigger)
                return

            near = self.minimap_tracker.view(self._game_now()).enemies_near_me
            if trigger.kind in GLANCE_TRIGGERS and near and not snap.me.is_dead and self.brain.claude.configured:
                # Inimigo perto pode ser luta ou só rota: isso o minimapa não diz, a tela diz.
                looked = self._capture_now()
                facts = f"{situation(snap, self.triggers.sightings())}\n{self.minimap_tracker.format_map_memory(self._game_now())}"
                why_not = self.brain.glance(trigger.line, snap, facts, looked)
                if why_not or not self._still_worth_saying(snap, trigger, started_at):
                    self._log("CHECK", f"{snap.clock} | Não falei: {why_not or 'a situação mudou'}. ({trigger.line})")
                    return

            if trigger.line:
                self.triggers.mark_spoken(snap.game_time_s)
                if not self._using_live_voice:
                    self._record_jarvis_line(trigger.line, tag=trigger.kind)
                self._say_direct(trigger.line, ttl_s=5.0)
                return

            # No modo LIVE os check-ins periódicos passam antes pela triagem JSON do Helium (o Live
            # falaria "Silêncio" em voz alta). Os demais gatilhos vão direto, com resposta em ~0,4s.
            if self._using_live_voice and self.live_session is not None and trigger.kind not in PERIODIC_TRIGGERS:
                prompt = (
                    f"GATILHO ({trigger.kind}): {trigger.reason}\n"
                    f"{self._build_full_tactical_context(snap, include_dialog=False)}\n"
                    "Responda com 1 ou 2 frases curtas, cirúrgicas e diretas em PT-BR."
                )
                self.triggers.mark_spoken(snap.game_time_s)
                if force_speak:
                    self.live_session.interrupt()
                self.live_session.prompt_speech(prompt, capture=capture, for_player=force_speak)
                return

            decision = self.brain.proactive_check(
                snapshot=snap,
                trigger=trigger,
                objectives_text=self.triggers.objectives.summary_text(snap.game_time_s),
                capture=capture,
                map_memory=self.minimap_tracker.format_map_memory(self._game_now()),
                match_memory=self.match_memory.render(),
                analysis=self._analysis(snap),
                force_speak=force_speak,
            )
            if not decision.speak or not decision.text:
                if force_speak:
                    self._say_failure()
                elif trigger.kind in PERIODIC_TRIGGERS:
                    self._log("CHECK", f"{snap.clock} | Tela/mapa conferidos — sem alerta necessário.")
                return
            latest = self._last_snapshot
            seen = self.triggers.sightings()
            wrong = (
                contradiction(decision.text, latest, seen) or crowded(decision.text, latest, seen)
                if latest is not None and not force_speak
                else ""
            )
            if wrong or (not force_speak and not self._still_worth_saying(snap, trigger, started_at)):
                self._log("CHECK", f"{snap.clock} | Call descartada: a situação mudou enquanto eu pensava.")
                self.triggers.release(trigger)
                return
            self.triggers.mark_spoken(snap.game_time_s)
            if not self._using_live_voice:
                self._record_jarvis_line(decision.text, tag=trigger.kind)
            self._say_direct(decision.text, interrupt=force_speak, ttl_s=None if force_speak else 8.0, for_player=force_speak)
        except Exception as exc:
            self._log("AVISO", f"Falha na análise ({trigger.kind}): {exc}")
            if force_speak:
                self._say_failure()
        finally:
            self._busy_lock.release()

    # ------------------------------------------------------------------
    # Voz Bidirecional (Push-to-Talk + Mãos-Livres + Inspeção Rápida)
    # ------------------------------------------------------------------
    def _interrupt_all_voice(self) -> None:
        self._voice_generation += 1
        if self.live_session is not None:
            self.live_session.interrupt()
        self.speaker.interrupt()

    def _on_ptt_down(self) -> None:
        self._last_player_request_t = time.monotonic()
        self._interrupt_all_voice()
        self._ptt_streaming_live = False

        if self._using_live_voice and self.live_session is not None:
            # Acorda imediatamente se estava em standby (handshake ~250 ms acontece enquanto você começa a falar!)
            self.live_session.wake_up()
            # Envia APENAS 1 frame 720p via send_realtime_input(video=...) (NUNCA send_client_content
            # em paralelo com áudio ao vivo!). Os dados exatos já estão em sync + tool calling.
            if self.config.enable_vision:
                threading.Thread(target=self._push_live_frame_only, daemon=True).start()
            # Antes do áudio (nunca durante): sem isso ele responderia com o placar de até um minuto atrás.
            if self._in_match and self._last_snapshot is not None:
                self.live_session.sync_idle_context(self._fresh_facts(self._last_snapshot))
            self._ptt_live_drops = self.live_session.drops
            ok = self.recorder.start(on_pcm_chunk=self.live_session.send_audio_chunk)
            if ok:
                self._ptt_streaming_live = True
                play_beep(780, 50, enabled=self.config.enable_beep)
                self._log("MIC", "Ouvindo ao vivo (Gemini Live)... solte para resposta imediata.")
                return

        if self.recorder.start():
            play_beep(780, 50, enabled=self.config.enable_beep)
            self._log("MIC", "Ouvindo... (solte o botão para enviar)")
        else:
            self._log("AVISO", "Microfone indisponível. Verifique sounddevice/dispositivo padrão.")
            self._say_direct("Não consegui abrir seu microfone.", cache_key="sem_mic")

    def _push_live_frame_only(self) -> None:
        if not self._using_live_voice or self.live_session is None:
            return
        if not is_lol_window_focused(require_focus=self.config.require_lol_focus):
            return
        capture = self.screen.capture()
        if capture is not None:
            self.live_session.send_realtime_frame(capture)

    def _on_ptt_up(self) -> None:
        was_live_stream = self._ptt_streaming_live
        self._ptt_streaming_live = False
        wav_bytes = self.recorder.stop()

        if was_live_stream and self._using_live_voice and self.live_session is not None:
            if wav_bytes is not None and self.live_session.drops != self._ptt_live_drops:
                # A conexão foi trocada no meio da fala e um pedaço se perdeu: manda a gravação inteira.
                play_beep(520, 45, enabled=self.config.enable_beep)
                self._answer_recorded_wav(wav_bytes, hands_free=False)
                return
            # Mesmo num toque curto demais, fecha o turno: pedaços de áudio já podem ter sido enviados.
            self.live_session.end_audio_turn(expect_reply=wav_bytes is not None)
            if wav_bytes is not None:
                play_beep(520, 45, enabled=self.config.enable_beep)
            return

        if wav_bytes is None:
            return
        play_beep(520, 45, enabled=self.config.enable_beep)
        self._answer_recorded_wav(wav_bytes, hands_free=False)

    def _on_hands_free_utterance(self, wav_bytes: bytes) -> None:
        if not self._hands_free_enabled or self.recorder.is_recording:
            return
        self._log("MÃOS-LIVRES", "Voz detectada — processando...")
        self._answer_recorded_wav(wav_bytes, hands_free=True)

    def _answer_recorded_wav(self, wav_bytes: bytes, hands_free: bool) -> None:
        self._last_player_request_t = time.monotonic()
        generation = self._voice_generation

        def _worker() -> None:
            with self._busy_lock:
                try:
                    snap = self.api.fetch_snapshot(preferred_role=self.config.role) or self._last_snapshot
                    capture = (
                        self.screen.capture()
                        if (self.config.enable_vision and is_lol_window_focused(require_focus=self.config.require_lol_focus))
                        else None
                    )
                    obj_text = self.triggers.objectives.summary_text(snap.game_time_s) if snap else ""
                    map_mem = self.minimap_tracker.format_map_memory(self._game_now()) if snap else ""

                    # No modo Live sem wake-word obrigatório, envia direto ao WebSocket (~0,4s!)
                    if self._using_live_voice and self.live_session is not None and not (
                        hands_free and self.config.wake_word_required
                    ):
                        ctx = (
                            self._build_full_tactical_context(snap)
                            if snap is not None
                            else (self._last_draft.to_prompt_context() if self._last_draft else "")
                        )
                        self.live_session.send_wav_utterance(wav_bytes, context_text=ctx, capture=capture)
                        return

                    # Se vai repassar a resposta curta para a voz Live (ex: Mãos-Livres com filtro wake-word),
                    # envia UMA única vez a resposta inteira para não gerar dois turnos sobrepostos no WebSocket!
                    relay_to_live = self._using_live_voice and self.live_session is not None

                    t0 = time.monotonic()
                    first_emitted = False

                    def _on_sentence(sentence: str) -> None:
                        nonlocal first_emitted
                        wrong = contradiction(sentence, snap) if snap is not None else ""
                        if wrong:
                            self._log("CÉREBRO", f"Frase barrada ({wrong}): {sentence}")
                            return
                        if self._voice_generation != generation:
                            return  # o jogador já falou de novo: esta resposta ficou velha
                        is_first = not first_emitted
                        if is_first:
                            first_emitted = True
                            dt_ms = int((time.monotonic() - t0) * 1000)
                            self._log("HELIUM", f"1ª frase pronta em {dt_ms} ms")
                        self.speaker.speak(sentence, interrupt=is_first)

                    reply = self.brain.answer_voice_question(
                        audio_wav=wav_bytes,
                        snapshot=snap,
                        objectives_text=obj_text,
                        capture=capture,
                        map_memory=map_mem,
                        match_memory=self.match_memory.render(),
                        analysis=self._analysis(snap) if snap is not None else "",
                        draft=self._last_draft,
                        hands_free_wake_word=(hands_free and self.config.wake_word_required),
                        on_sentence=None if relay_to_live else _on_sentence,
                    )
                    if reply:
                        if relay_to_live:
                            self._say_direct(reply, interrupt=True, for_player=True)
                        elif self._voice_generation == generation and first_emitted:
                            self._record_jarvis_line(reply, tag="VOZ")
                        elif self._voice_generation == generation:
                            self._say_failure()  # tudo o que ele respondeu contradizia o jogo
                    elif not hands_free:
                        self._say_failure()
                except Exception as exc:
                    self._log("AVISO", f"Erro ao responder pergunta: {exc}")
                    if not hands_free:
                        self._say_failure()

        threading.Thread(target=_worker, daemon=True).start()

    def _on_hands_free_toggle(self) -> None:
        self._hands_free_enabled = not self._hands_free_enabled
        if self._hands_free_enabled:
            if self.vad_listener.start():
                self._log("MÃOS-LIVRES", "ATIVADO (fale naturalmente; diga 'Jarvis' para chamar).")
                self._say_direct("Modo mãos livres ativado.", interrupt=True, cache_key="hf_on")
            else:
                self._hands_free_enabled = False
                self._log("AVISO", "Não foi possível abrir microfone para Mãos-Livres.")
        else:
            self.vad_listener.stop()
            self._log("MÃOS-LIVRES", "DESATIVADO (use o botão Push-to-Talk).")
            self._say_direct("Modo mãos livres desativado.", interrupt=True, cache_key="hf_off")

    def _on_inspect_now(self) -> None:
        snap = self.api.fetch_snapshot(preferred_role=self.config.role) or self._last_snapshot
        if snap is None:
            self._log("AVISO", "Nenhuma partida ativa para inspecionar a wave.")
            self._say_direct("Nenhuma partida ativa no momento.", interrupt=True, cache_key="no_match")
            return

        self._last_player_request_t = time.monotonic()
        # Se um check-in de rotina estiver no meio, ele desiste ao ver o pedido do jogador.
        if not self._busy_lock.acquire(timeout=4.0):
            play_beep(300, 160, enabled=self.config.enable_beep)
            return

        play_beep(660, 45, enabled=self.config.enable_beep)
        self._log("INSPEÇÃO", f"{snap.clock} | Capturando 2 quadros 720p da wave + minimapa...")
        trigger = CoachTrigger(
            kind="MANUAL_INSPECT",
            reason=(
                "O jogador pediu inspeção imediata da wave. Compare os 2 quadros da lane e o minimapa "
                "e diga em 1 frase direta estilo Challenger o que fazer agora (puxar, freezar, dar recall ou rotacionar)."
                if snap.phase == "early_lane"
                else "O jogador pediu uma leitura imediata da situação. Olhe a tela, o minimapa, quem está vivo e os "
                "objetivos e diga em 1 frase direta a melhor jogada agora (agrupar, disputar, ceder, empurrar side ou base)."
            ),
            needs_vision=True,
            priority="alta",
        )
        threading.Thread(
            target=self._run_proactive_trigger,
            args=(snap, trigger, True),
            daemon=True,
        ).start()

    def _on_mute_toggle(self) -> None:
        self._proactive_muted = not self._proactive_muted
        if self._proactive_muted:
            self._interrupt_all_voice()
            self._log("MODO", "Avisos proativos SILENCIADOS (sua voz continua funcionando).")
            self._say_direct("Modo silencioso ativado.", interrupt=True, cache_key="mute_on")
        else:
            self._log("MODO", "Avisos proativos REATIVADOS.")
            self._say_direct("Avisos proativos reativados.", interrupt=True, cache_key="mute_off")

    def _finish_match(self) -> None:
        final_snap = self._last_snapshot
        notes = list(self._match_notes)
        self._in_match = False
        history = self.match_memory.render(max_events=40)
        self._pregame_scouting_brief = ""
        self._match_stop_event.set()
        self._last_snapshot = None
        self._match_notes = []

        self._log("PARTIDA", "Partida encerrada. Voltando a aguardar a próxima.")
        if not self.config.save_postgame_report or final_snap is None or final_snap.game_time_s < 240:
            return

        def _postgame_worker() -> None:
            try:
                obj_text = self.triggers.objectives.summary_text(final_snap.game_time_s)
                spoken, md_text = self.brain.generate_postgame_report(final_snap, notes, obj_text, match_memory=history)
                self.config.logs_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M")
                safe_champ = re.sub(r"[^A-Za-z0-9_-]", "", final_snap.me.champion) or "Match"
                report_path: Path = self.config.logs_dir / f"{stamp}_{safe_champ}.md"
                report_path.write_text(md_text, encoding="utf-8")
                self._log("PÓS-JOGO", f"Relatório salvo em {report_path}")
                if not self._using_live_voice:
                    self._log("JARVIS", f"Pós-jogo | {spoken}")
                self._say_direct(spoken, interrupt=False)
            except Exception as exc:
                self._log("AVISO", f"Não foi possível gerar relatório pós-jogo: {exc}")

        threading.Thread(target=_postgame_worker, daemon=True).start()
