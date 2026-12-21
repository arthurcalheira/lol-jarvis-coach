"""Orquestrador principal do LoL Jarvis Coach."""

from __future__ import annotations

import datetime
import re
import threading
import time
from pathlib import Path

from .audio_in import PushToTalkRecorder
from .brain import GeminiBrain
from .config import Config
from .hotkeys import GlobalHotkeyMonitor
from .live_api import GameSnapshot, LiveClientAPI
from .screen import ScreenCapturer
from .triggers import CoachTrigger, TriggerEngine
from .voice import JarvisSpeaker, play_beep


class JarvisCoach:
    """Liga todas as camadas: Live API, Captura leve, Gatilhos Mid, Gemini Helium e Voz."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.api = LiveClientAPI(url=config.live_api_url)
        self.triggers = TriggerEngine(config)
        self.screen = ScreenCapturer(
            monitor_index=config.monitor_index,
            minimap_side=config.minimap_side,
            minimap_ratio=config.minimap_ratio,
        )
        self.brain = GeminiBrain(config)
        self.speaker = JarvisSpeaker(config)
        self.recorder = PushToTalkRecorder()
        self.hotkeys = GlobalHotkeyMonitor(
            ptt_keys=config.ptt_keys,
            inspect_keys=config.inspect_keys,
            mute_keys=config.mute_keys,
            on_ptt_down=self._on_ptt_down,
            on_ptt_up=self._on_ptt_up,
            on_inspect=self._on_inspect_now,
            on_mute_toggle=self._on_mute_toggle,
        )

        self._stop_event = threading.Event()
        self._busy_lock = threading.Lock()
        self._proactive_muted = False

        self._in_match = False
        self._match_finished_guard = False
        self._miss_polls = 0
        self._last_snapshot: GameSnapshot | None = None
        self._match_notes: list[str] = []

    def _log(self, tag: str, message: str) -> None:
        now = datetime.datetime.now().strftime("%H:%M:%S")
        print(f"[{now}] [{tag}] {message}", flush=True)

    def _print_banner(self) -> None:
        print("=" * 66)
        print("  LoL JARVIS COACH — Assistente Proativo de Voz (Mid / Season 2026)")
        print("=" * 66)
        print(f"  Modelo IA  : {self.config.gemini_model} (proativo={self.config.thinking_proactive}, voz={self.config.thinking_voice})")
        print(f"  Rota / Elo : {self.config.role} ({self.config.player_rank})")
        print(f"  Visão 720p : {'LIGADA' if self.config.enable_vision else 'DESLIGADA'} (minimapa={self.config.minimap_side})")
        print(f"  Voz PT-BR  : {self.config.voice_name} ({self.config.voice_rate})")
        print(f"  Falar (PTT): segure {' ou '.join(self.config.ptt_keys)}")
        print(f"  Olhar wave : toque em {' ou '.join(self.config.inspect_keys)}")
        print(f"  Silenciar  : toque em {' ou '.join(self.config.mute_keys)} (Ctrl+C para sair)")
        print("=" * 66)

    def run(self) -> None:
        """Loop principal: aguarda partidas, monitora em tempo real e responde voz."""
        if not self.config.has_valid_api_key:
            print("\n[ERRO] GEMINI_API_KEY não configurada no arquivo .env!")
            print("1. Pegue sua chave grátis em: https://aistudio.google.com/apikey")
            print("2. Abra o arquivo .env na pasta do projeto e cole a chave.")
            return

        self._print_banner()
        if self.hotkeys.start():
            self._log("SISTEMA", "Atalhos globais ativos (modo leve sem hooks).")
        else:
            self._log("SISTEMA", "Atalhos globais nativos só rodam no Windows; modo passivo ativo.")

        self._log("SISTEMA", "Aguardando partida do League of Legends abrir...")
        self.speaker.speak("Jarvis online. Aguardando sua partida.", cache_key="startup")

        try:
            while not self._stop_event.is_set():
                snap = self.api.fetch_snapshot(preferred_role=self.config.role)
                if snap is not None:
                    self._handle_active_snapshot(snap)
                else:
                    self._handle_no_snapshot()
                time.sleep(self.config.poll_interval_s)
        except KeyboardInterrupt:
            self._log("SISTEMA", "Encerrando Jarvis...")
        finally:
            self.hotkeys.stop()
            self.speaker.close()

    def _handle_active_snapshot(self, snap: GameSnapshot) -> None:
        self._miss_polls = 0

        # Se a partida anterior acabou de terminar mas a porta 2999 ainda está aberta,
        # aguarda o fechamento do cliente ou o relógio zerar em uma nova partida.
        if self._match_finished_guard:
            if snap.game_time_s < 15.0 and not any(ev.name == "GameEnd" for ev in snap.events):
                self._match_finished_guard = False
            else:
                return

        self._last_snapshot = snap

        if not self._in_match:
            self._in_match = True
            self._match_notes = []
            self.triggers.reset()
            self.brain.reset_match_memory()
            opp_name = snap.lane_opponent.champion if snap.lane_opponent else "?"
            self._log(
                "PARTIDA",
                f"Conectado! {snap.me.champion} ({snap.me.position}) vs {opp_name} | {snap.side_pt}",
            )

        # Verifica evento oficial de fim de partida
        if any(ev.name == "GameEnd" for ev in snap.events):
            self._match_finished_guard = True
            self._finish_match()
            return

        if self._proactive_muted or self.recorder.is_recording:
            return

        trigger = self.triggers.evaluate(snap)
        if trigger is None:
            return

        # Não empilha chamadas se o cérebro já estiver processando ou falando
        if self.speaker.is_speaking or not self._busy_lock.acquire(blocking=False):
            return

        threading.Thread(
            target=self._run_proactive_trigger,
            args=(snap, trigger, False),
            daemon=True,
        ).start()

    def _handle_no_snapshot(self) -> None:
        self._match_finished_guard = False
        if not self._in_match:
            return
        self._miss_polls += 1
        # Aguarda ~6s sem resposta da porta 2999 antes de considerar partida encerrada
        if self._miss_polls >= 4:
            self._finish_match()

    def _run_proactive_trigger(self, snap: GameSnapshot, trigger: CoachTrigger, force_speak: bool) -> None:
        try:
            capture = None
            if trigger.needs_vision and self.config.enable_vision:
                capture = self.screen.capture()

            obj_text = self.triggers.objectives.summary_text(snap.game_time_s)
            decision = self.brain.proactive_check(
                snapshot=snap,
                trigger=trigger,
                objectives_text=obj_text,
                capture=capture,
                force_speak=force_speak,
            )

            if decision.speak and decision.text:
                self.triggers.mark_spoken(snap.game_time_s)
                note = f"[{snap.clock}] ({trigger.kind}) {decision.text}"
                self._match_notes.append(note)
                self._log("JARVIS", f"{snap.clock} | {decision.text}")
                self.speaker.speak(decision.text, interrupt=(decision.priority == "alta" or force_speak))
            elif trigger.kind == "WAVE_CHECK":
                self._log("CHECK", f"{snap.clock} | Wave/mapa analisados — sem alerta necessário.")
        except Exception as exc:
            self._log("AVISO", f"Falha na análise ({trigger.kind}): {exc}")
        finally:
            self._busy_lock.release()

    def _on_ptt_down(self) -> None:
        # Interrompe o Jarvis imediatamente para você falar
        self.speaker.interrupt()
        if self.recorder.start():
            play_beep(780, 60, enabled=self.config.enable_beep)
            self._log("MIC", "Ouvindo... (solte o botão para enviar)")
        else:
            self._log("AVISO", "Microfone indisponível. Verifique sounddevice/dispositivo padrão.")

    def _on_ptt_up(self) -> None:
        wav_bytes = self.recorder.stop()
        if wav_bytes is None:
            return
        play_beep(520, 55, enabled=self.config.enable_beep)
        self._log("MIC", "Enviando pergunta ao Gemini Helium...")

        def _worker() -> None:
            with self._busy_lock:
                try:
                    snap = self.api.fetch_snapshot(preferred_role=self.config.role) or self._last_snapshot
                    capture = self.screen.capture() if self.config.enable_vision else None
                    obj_text = self.triggers.objectives.summary_text(snap.game_time_s) if snap else ""
                    reply = self.brain.answer_voice_question(
                        audio_wav=wav_bytes,
                        snapshot=snap,
                        objectives_text=obj_text,
                        capture=capture,
                    )
                    if reply:
                        clock = snap.clock if snap else "lobby"
                        self._match_notes.append(f"[{clock}] (VOZ) {reply}")
                        self._log("JARVIS", f"{clock} | {reply}")
                        self.speaker.speak(reply, interrupt=True)
                except Exception as exc:
                    self._log("AVISO", f"Erro ao responder pergunta: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_inspect_now(self) -> None:
        snap = self.api.fetch_snapshot(preferred_role=self.config.role) or self._last_snapshot
        if snap is None:
            self._log("AVISO", "Nenhuma partida ativa para inspecionar a wave.")
            self.speaker.speak("Nenhuma partida ativa no momento.", interrupt=True, cache_key="no_match")
            return

        if not self._busy_lock.acquire(blocking=False):
            return

        play_beep(660, 50, enabled=self.config.enable_beep)
        self._log("INSPEÇÃO", f"{snap.clock} | Analisando wave e minimapa agora...")
        trigger = CoachTrigger(
            kind="MANUAL_INSPECT",
            reason=(
                "O jogador apertou o botão de inspeção rápida. Olhe a wave e o minimapa agora e diga "
                "em 1 frase direta o que fazer nos próximos 20 segundos (puxar, freezar, dar recall ou rotacionar)."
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
            self.speaker.interrupt()
            self._log("MODO", "Avisos proativos SILENCIADOS (Push-to-Talk continua funcionando).")
            self.speaker.speak("Modo silencioso ativado.", interrupt=True, cache_key="mute_on")
        else:
            self._log("MODO", "Avisos proativos REATIVADOS.")
            self.speaker.speak("Avisos proativos reativados.", interrupt=True, cache_key="mute_off")

    def _finish_match(self) -> None:
        final_snap = self._last_snapshot
        notes = list(self._match_notes)
        self._in_match = False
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
                self._log("JARVIS", f"Pós-jogo | {spoken}")
                self.speaker.speak(spoken, interrupt=False)
            except Exception as exc:
                self._log("AVISO", f"Não foi possível gerar relatório pós-jogo: {exc}")

        threading.Thread(target=_postgame_worker, daemon=True).start()
