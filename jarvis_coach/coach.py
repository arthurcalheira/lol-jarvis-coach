"""Orquestrador principal v3.0 do LoL Jarvis Coach.

Une todas as camadas otimizadas para Windows 11 sem GPU dedicada (720p):
- Modo `live` (padrão): `gemini-live-1` GA (~0,4s TTFA, áudio nativo, barge-in real, ferramentas
  locais <2 ms e Google Search grátis no Free Tier) com fallback `gemini-4-live` -> `gemini-helium`.
- Inteligência tática Mid estilo Challenger/Faker alimentada pela Riot Live Client Data API +
  Riot Data Dragon (`pt_BR/champion.json` e `item.json` do patch atual).
- Rastreador local do minimapa a 2 FPS (~2 ms/quadro, <0,5% CPU) com ícones oficiais da Riot.
- Captura 720p nítida com DPI awareness do Windows 11 + 2 quadros temporais para direção da wave.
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
from .brain import GeminiBrain
from .config import Config
from .ddragon import DataDragonClient
from .hotkeys import GlobalHotkeyMonitor
from .lcu import DraftSnapshot, LCUClient
from .live_api import GameSnapshot, LiveClientAPI
from .live_brain import GeminiLiveSession
from .mid_knowledge import analyze_draft_for_pool, analyze_matchup_and_threats
from .minimap_tracker import MinimapTracker
from .screen import ScreenCapture, ScreenCapturer
from .triggers import CoachTrigger, TriggerEngine
from .voice import JarvisSpeaker, play_beep
from .window_focus import enable_windows_dpi_awareness, is_lol_window_focused


class JarvisCoach:
    """Orquestrador completo do Jarvis (Champ Select -> Partida ao Vivo -> Pós-Jogo)."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.api = LiveClientAPI(url=config.live_api_url)
        self.ddragon = DataDragonClient(cache_dir=config.ddragon_cache_dir)
        self.lcu = LCUClient(ddragon=self.ddragon, custom_install_dir=config.lol_install_dir)
        self.triggers = TriggerEngine(config)
        self.minimap_tracker = MinimapTracker()
        self.screen = ScreenCapturer(
            monitor_index=config.monitor_index,
            minimap_side=config.minimap_side,
            minimap_ratio=config.minimap_ratio,
            lane_max_width=config.lane_max_width,
        )
        self.brain = GeminiBrain(config, ddragon=self.ddragon)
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

        self._stop_event = threading.Event()
        self._busy_lock = threading.Lock()
        self._proactive_muted = False
        self._hands_free_enabled = config.hands_free_default
        self._ptt_streaming_live = False
        self._live_fallback_notified = False

        self._in_match = False
        self._match_finished_guard = False
        self._miss_polls = 0
        self._last_snapshot: GameSnapshot | None = None
        self._last_draft: DraftSnapshot | None = None
        self._last_draft_advised_sig: str = ""
        self._pregame_scouting_brief: str = ""
        self._last_lcu_poll_t: float = 0.0
        self._last_live_sync_t: float = 0.0
        self._match_notes: list[str] = []
        self._match_stop_event = threading.Event()
        self._minimap_thread: threading.Thread | None = None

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
        live_spk = self.live_session.is_speaking if self.live_session else False
        return live_spk or self.speaker.is_speaking

    def _is_hands_free_suppressed(self) -> bool:
        return self._is_jarvis_speaking or self.recorder.is_recording

    def _log(self, tag: str, message: str) -> None:
        now = datetime.datetime.now().strftime("%H:%M:%S")
        print(f"[{now}] [{tag}] {message}", flush=True)

    def _build_full_tactical_context(self, snap: GameSnapshot) -> str:
        """Monta o pacote completo (Live API + Minimapa + Mid IQ / Data Dragon) em <1 ms."""
        obj_text = self.triggers.objectives.summary_text(snap.game_time_s)
        map_mem = self.minimap_tracker.format_map_memory(snap.game_time_s)
        mid_intel = analyze_matchup_and_threats(snap, ddragon=self.ddragon)
        parts = [snap.to_compact_context(obj_text)]
        if map_mem:
            parts.append(map_mem)
        if mid_intel:
            parts.append(f"INTELIGÊNCIA TÁTICA MID:\n{mid_intel}")
        return "\n".join(parts)

    # ------------------------------------------------------------------
    # Ferramentas locais (<2 ms) expostas ao Gemini Live 1 (Function Calling)
    # ------------------------------------------------------------------
    def _build_live_tool_handlers(self) -> dict[str, Any]:
        return {
            "consultar_estado_partida": self._tool_get_match_state,
            "consultar_minimapa": self._tool_get_minimap,
            "olhar_tela_agora": self._tool_capture_screen,
        }

    def _tool_get_match_state(self, _args: dict[str, Any]) -> str:
        snap = self.api.fetch_snapshot(preferred_role=self.config.role) or self._last_snapshot
        if snap is not None:
            return self._build_full_tactical_context(snap)
        if self._last_draft is not None:
            return self._last_draft.to_prompt_context()
        return "Nenhuma partida ativa ou Champ Select detectado no momento."

    def _tool_get_minimap(self, _args: dict[str, Any]) -> str:
        snap = self._last_snapshot
        if snap is None:
            return "Partida ainda não iniciada; sem leituras do minimapa."
        mem = self.minimap_tracker.format_map_memory(snap.game_time_s)
        return mem or "Nenhum campeão inimigo confirmado no minimapa nos últimos 90 segundos."

    def _tool_capture_screen(self, _args: dict[str, Any]) -> tuple[str, ScreenCapture | None]:
        if not self.config.enable_vision:
            return "Visão de tela está desativada no .env.", None
        if not is_lol_window_focused(require_focus=self.config.require_lol_focus):
            return "A janela do League of Legends não está em foco no momento (Alt-Tab).", None
        cap = self.screen.capture()
        if cap is None:
            return "Não foi possível capturar a tela agora.", None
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
        print("  LoL JARVIS COACH v3.1 — Assistente Proativo (Mid Challenger / 720p)")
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
        print(f"  ChampSelect: {'LCU AUTOMÁTICO + DOSSIÊ' if self.config.enable_lcu_draft else 'DESLIGADO'}")
        print(f"  Falar (PTT): segure {' ou '.join(self.config.ptt_keys)}")
        print(
            f"  Mãos-Livres: toque em {' ou '.join(self.config.hands_free_keys)} "
            f"(atual: {'ON' if self._hands_free_enabled else 'OFF'})"
        )
        print(f"  Olhar wave : toque em {' ou '.join(self.config.inspect_keys)}")
        print(f"  Silenciar  : toque em {' ou '.join(self.config.mute_keys)} (Ctrl+C para sair)")
        print("=" * 72)

    def _init_live_mode_if_enabled(self) -> None:
        if self.config.coach_mode != "live":
            return
        self._log("SISTEMA", f"Conectando ao {self.config.live_model} (áudio nativo ~0,4s)...")
        session = GeminiLiveSession(
            config=self.config,
            on_transcript=self._on_live_jarvis_transcript,
            on_user_transcript=lambda txt: self._log("VOCÊ", txt) if txt else None,
            on_status=lambda msg: self._log("LIVE", msg),
            tool_handlers=self._build_live_tool_handlers(),
        )
        if session.start(connect_timeout_s=8.0):
            self.live_session = session
            self._live_fallback_notified = False
        else:
            session.close()
            self._log(
                "AVISO",
                "Não foi possível conectar ao Gemini Live agora — ativando fallback automático para Gemini Helium Streaming.",
            )

    def _on_live_jarvis_transcript(self, text: str) -> None:
        if not text:
            return
        clock = self._last_snapshot.clock if self._last_snapshot else "lobby"
        self._match_notes.append(f"[{clock}] {text}")
        self.brain.remember_spoken(clock, text)
        self._log("JARVIS", f"{clock} | {text}")

    def _say_direct(self, text: str, interrupt: bool = False, cache_key: str | None = None) -> None:
        """Fala uma frase exata usando a voz única do modo ativo (Live ou Helium)."""
        if self._using_live_voice and self.live_session is not None:
            if interrupt:
                self.live_session.interrupt()
            self.live_session.prompt_speech(
                f"Diga esta orientação tática ao jogador em português do Brasil, de forma calma, direta e curta: {text}"
            )
            return
        self.speaker.speak(text, interrupt=interrupt, cache_key=cache_key)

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
                snap = self.api.fetch_snapshot(preferred_role=self.config.role)
                if snap is not None:
                    self._handle_active_snapshot(snap)
                else:
                    self._handle_no_snapshot()
                    self._poll_champ_select_if_due()
                time.sleep(self.config.poll_interval_s)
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
                    f"Champ Select atualizado:\n{draft.to_prompt_context()}\n{pool_note}\n"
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
        self._miss_polls = 0
        self._last_draft = None

        if self._match_finished_guard:
            if snap.game_time_s < 15.0 and not any(ev.name == "GameEnd" for ev in snap.events):
                self._match_finished_guard = False
            else:
                return

        self._last_snapshot = snap

        if not self._in_match:
            self._in_match = True
            self._match_notes = []
            self._last_live_sync_t = 0.0
            self.triggers.reset()
            self.minimap_tracker.reset()
            self.brain.reset_match_memory()
            opp_name = snap.lane_opponent.champion if snap.lane_opponent else "?"
            self._log(
                "PARTIDA",
                f"Conectado! {snap.me.champion} ({snap.me.position}) vs {opp_name} | {snap.side_pt}",
            )
            if self._using_live_voice and self.live_session is not None:
                self.live_session.wake_up()
                if self._pregame_scouting_brief:
                    self.live_session.sync_idle_context(
                        f"[Dossiê pré-jogo da partida que acabou de começar]\n{self._pregame_scouting_brief}"
                    )
                    self._pregame_scouting_brief = ""
            if self.config.enable_minimap_tracker and self.config.enable_vision:
                self._start_minimap_tracker_for_match(snap)

        if any(ev.name == "GameEnd" for ev in snap.events):
            self._match_finished_guard = True
            self._finish_match()
            return

        # Sincronia silenciosa periódica (~22s) do estado para o Live APENAS quando ocioso
        # (nunca conflita com áudio do microfone ou fala ativa!)
        now_m = time.monotonic()
        if (
            self._using_live_voice
            and self.live_session is not None
            and not self.recorder.is_recording
            and not self._is_jarvis_speaking
            and (now_m - self._last_live_sync_t) >= 22.0
        ):
            self._last_live_sync_t = now_m
            self.live_session.sync_idle_context(
                f"[Telemetria silenciosa atualizada — não responda ainda]\n{self._build_full_tactical_context(snap)}"
            )

        if self._proactive_muted or self.recorder.is_recording:
            return

        trigger = self.triggers.evaluate(snap)
        if trigger is None:
            return

        if self._is_jarvis_speaking or not self._busy_lock.acquire(blocking=False):
            return

        threading.Thread(
            target=self._run_proactive_trigger,
            args=(snap, trigger, False),
            daemon=True,
        ).start()

    def _start_minimap_tracker_for_match(self, snap: GameSnapshot) -> None:
        """Baixa os 5 ícones inimigos (cache em disco) e liga o loop do minimapa a 2 FPS."""
        self._match_stop_event.set()
        match_stop = threading.Event()
        self._match_stop_event = match_stop
        enemies = [(e.champion, e.raw_champion_name) for e in snap.enemies]

        def _bootstrap_and_loop() -> None:
            loaded = 0
            for champ, raw_name in enemies:
                icon = self.ddragon.get_champion_icon(champ, raw_champion_name=raw_name)
                if icon is not None and self.minimap_tracker.register_enemy_icon(champ, icon):
                    loaded += 1
            if loaded == 0:
                self._log("MINIMAPA", "Sem ícones do Data Dragon disponíveis; rastreador local pausado.")
                return
            self._log("MINIMAPA", f"Rastreador 2 FPS ativo para {loaded}/{len(enemies)} inimigos (<0,5% CPU).")

            step_s = 1.0 / max(0.5, self.config.minimap_fps)
            while self._in_match and not match_stop.is_set() and not self._stop_event.is_set():
                t0 = time.monotonic()
                cur_snap = self._last_snapshot
                if (
                    cur_snap is not None
                    and not cur_snap.me.is_dead
                    and not self._proactive_muted
                    and is_lol_window_focused(require_focus=self.config.require_lol_focus)
                ):
                    mini_img = self.screen.capture_minimap_image()
                    if mini_img is not None:
                        alerts = self.minimap_tracker.update(mini_img, cur_snap)
                        for alert in alerts:
                            self._dispatch_minimap_alert(alert)
                elapsed = time.monotonic() - t0
                match_stop.wait(timeout=max(0.05, step_s - elapsed))

        self._minimap_thread = threading.Thread(target=_bootstrap_and_loop, name="jarvis-minimap", daemon=True)
        self._minimap_thread.start()

    def _dispatch_minimap_alert(self, alert: Any) -> None:
        """Dispara alerta imediato do rastreador do minimapa (ex: Jungler no rio!)."""
        if self.recorder.is_recording or self._proactive_muted:
            return
        self.triggers.mark_spoken(alert.game_time_s)
        self._log("MINIMAPA", alert.message)
        clock = self._last_snapshot.clock if self._last_snapshot else "--:--"
        self._match_notes.append(f"[{clock}] (MINIMAPA) {alert.message}")
        self.brain.remember_spoken("minimapa", alert.message)
        self._say_direct(alert.message, interrupt=(alert.priority == "alta"))

    def _handle_no_snapshot(self) -> None:
        self._match_finished_guard = False
        if not self._in_match:
            return
        self._miss_polls += 1
        if self._miss_polls >= 4:
            self._finish_match()

    def _capture_for_trigger(self, trigger: CoachTrigger) -> ScreenCapture | None:
        if not trigger.needs_vision or not self.config.enable_vision:
            return None
        if not is_lol_window_focused(require_focus=self.config.require_lol_focus):
            return None
        # Para decisões de wave, captura 2 quadros 720p espaçados para enxergar a direção dos minions!
        if trigger.kind in {"WAVE_CHECK", "CANNON_RECALL_WINDOW", "HIGH_GOLD_RECALL", "MANUAL_INSPECT", "OBJECTIVE_SOON"}:
            return self.screen.capture_wave_pair(gap_s=self.config.wave_frame_gap_s)
        return self.screen.capture()

    def _run_proactive_trigger(self, snap: GameSnapshot, trigger: CoachTrigger, force_speak: bool) -> None:
        try:
            capture = self._capture_for_trigger(trigger)
            if trigger.needs_vision and self.config.enable_vision and capture is None and not force_speak:
                # Jogador está em Alt-Tab fora do LoL -> pula check-in silenciosamente
                return

            obj_text = self.triggers.objectives.summary_text(snap.game_time_s)
            map_mem = self.minimap_tracker.format_map_memory(snap.game_time_s)

            # No modo LIVE:
            # - Para WAVE_CHECK periódico, usamos a triagem silenciosa JSON do Helium primeiro
            #   (assim o Live nunca fala "Silêncio"!) e só falamos na voz Live se houver algo útil.
            # - Para todos os outros gatilhos de alto valor e MANUAL_INSPECT, mandamos direto ao
            #   Gemini Live 1 para resposta em ~0,4s!
            if self._using_live_voice and self.live_session is not None and trigger.kind != "WAVE_CHECK":
                full_ctx = self._build_full_tactical_context(snap)
                prompt = (
                    f"GATILHO ({trigger.kind}): {trigger.reason}\n"
                    f"ESTADO:\n{full_ctx}\n"
                    "Responda com 1 ou 2 frases curtas, cirúrgicas e diretas em PT-BR."
                )
                self.triggers.mark_spoken(snap.game_time_s)
                self.live_session.prompt_speech(prompt, capture=capture)
                return

            decision = self.brain.proactive_check(
                snapshot=snap,
                trigger=trigger,
                objectives_text=obj_text,
                capture=capture,
                map_memory=map_mem,
                force_speak=force_speak,
            )

            if decision.speak and decision.text:
                self.triggers.mark_spoken(snap.game_time_s)
                self._match_notes.append(f"[{snap.clock}] ({trigger.kind}) {decision.text}")
                if self._using_live_voice and self.live_session is not None:
                    self._say_direct(decision.text, interrupt=(decision.priority == "alta" or force_speak))
                else:
                    self._log("JARVIS", f"{snap.clock} | {decision.text}")
                    self.speaker.speak(decision.text, interrupt=(decision.priority == "alta" or force_speak))
            elif trigger.kind == "WAVE_CHECK":
                self._log("CHECK", f"{snap.clock} | Wave/mapa (2 frames 720p) — sem alerta necessário.")
        except Exception as exc:
            self._log("AVISO", f"Falha na análise ({trigger.kind}): {exc}")
        finally:
            self._busy_lock.release()

    # ------------------------------------------------------------------
    # Voz Bidirecional (Push-to-Talk + Mãos-Livres + Inspeção Rápida)
    # ------------------------------------------------------------------
    def _interrupt_all_voice(self) -> None:
        if self.live_session is not None:
            self.live_session.interrupt()
        self.speaker.interrupt()

    def _on_ptt_down(self) -> None:
        self._interrupt_all_voice()
        self._ptt_streaming_live = False

        if self._using_live_voice and self.live_session is not None:
            # Acorda imediatamente se estava em standby (handshake ~250 ms acontece enquanto você começa a falar!)
            self.live_session.wake_up()
            # Envia APENAS 1 frame 720p via send_realtime_input(video=...) (NUNCA send_client_content
            # em paralelo com áudio ao vivo!). Os dados exatos já estão em sync + tool calling.
            if self.config.enable_vision:
                threading.Thread(target=self._push_live_frame_only, daemon=True).start()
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
            if wav_bytes is not None:
                play_beep(520, 45, enabled=self.config.enable_beep)
                self.live_session.end_audio_turn()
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
                    map_mem = self.minimap_tracker.format_map_memory(snap.game_time_s) if snap else ""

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
                        draft=self._last_draft,
                        hands_free_wake_word=(hands_free and self.config.wake_word_required),
                        on_sentence=None if relay_to_live else _on_sentence,
                    )
                    if reply:
                        clock = snap.clock if snap else "lobby"
                        self._match_notes.append(f"[{clock}] (VOZ) {reply}")
                        if relay_to_live:
                            self._say_direct(reply, interrupt=True)
                        else:
                            self._log("JARVIS", f"{clock} | {reply}")
                except Exception as exc:
                    self._log("AVISO", f"Erro ao responder pergunta: {exc}")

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

        if not self._busy_lock.acquire(blocking=False):
            return

        play_beep(660, 45, enabled=self.config.enable_beep)
        self._log("INSPEÇÃO", f"{snap.clock} | Capturando 2 quadros 720p da wave + minimapa...")
        trigger = CoachTrigger(
            kind="MANUAL_INSPECT",
            reason=(
                "O jogador pediu inspeção imediata da wave. Compare os 2 quadros da lane e o minimapa "
                "e diga em 1 frase direta estilo Challenger o que fazer agora (puxar, freezar, dar recall ou rotacionar)."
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
        self._match_stop_event.set()
        self._miss_polls = 0
        self._last_snapshot = None
        self._match_notes = []

        self._log("PARTIDA", "Partida encerrada. Voltando a aguardar a próxima.")
        if not self.config.save_postgame_report or final_snap is None or final_snap.game_time_s < 240:
            return

        def _postgame_worker() -> None:
            try:
                obj_text = self.triggers.objectives.summary_text(final_snap.game_time_s)
                spoken, md_text = self.brain.generate_postgame_report(final_snap, notes, obj_text)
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
