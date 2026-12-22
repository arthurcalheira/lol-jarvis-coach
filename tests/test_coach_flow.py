"""Fluxo do JarvisCoach com uma partida falsa: quando fala, quando cala e o que lembra."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from jarvis_coach.brain import CoachDecision
from jarvis_coach.coach import JarvisCoach
from jarvis_coach.config import Config
from jarvis_coach.live_api import parse_allgamedata
from jarvis_coach.minimap_calibration import MinimapBox
from jarvis_coach.minimap_tracker import MapView, MinimapAlert
from jarvis_coach.simulator import _build_payload
from jarvis_coach.strategist import parse_plan
from jarvis_coach.triggers import CoachTrigger
from jarvis_coach.voice import JarvisSpeaker, LivePCMPlayer


class _FakeSpeaker:
    def __init__(self) -> None:
        self.said: list[str] = []
        self.is_speaking = False

    def speak(self, text, interrupt=False, cache_key=None, ttl_s=None) -> None:
        self.said.append(text)

    def interrupt(self) -> None:
        pass

    def close(self) -> None:
        pass


class _FakeLive:
    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.synced: list[str] = []
        self.fresh = 0
        self.wakes = 0
        self.interrupts = 0
        self.is_connected = True
        self.is_standby = False
        self.is_busy = False
        self.is_answering_player = False
        self.fatal_error = None
        self.drops = 0
        self.ended: list[bool] = []
        self.wavs: list[bytes] = []

    def prompt_speech(self, text, capture=None, for_player=False) -> bool:
        self.prompts.append(text)
        return True

    def sync_idle_context(self, text) -> bool:
        self.synced.append(text)
        return True

    def send_audio_chunk(self, _pcm) -> bool:
        return True

    def end_audio_turn(self, expect_reply=True) -> bool:
        self.ended.append(expect_reply)
        return True

    def send_wav_utterance(self, wav, context_text="", capture=None) -> bool:
        self.wavs.append(wav)
        return True

    def start_fresh(self) -> bool:
        self.fresh += 1
        return True

    def wake_up(self) -> bool:
        self.wakes += 1
        return True

    def interrupt(self) -> None:
        self.interrupts += 1

    def close(self) -> None:
        pass


class TestCoachFlow(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = Config(
            gemini_api_key="AIzaFake",
            coach_mode="helium",
            enable_vision=False,
            enable_beep=False,
            save_postgame_report=False,
            enable_strategist=True,
            base_dir=Path(tmp.name),
        )
        with mock.patch("jarvis_coach.coach.JarvisSpeaker", lambda _cfg: _FakeSpeaker()):
            self.coach = JarvisCoach(config)
        self.addCleanup(self.coach.screen.close)
        self.speaker: _FakeSpeaker = self.coach.speaker  # type: ignore[assignment]
        self.logs: list[tuple[str, str]] = []
        self.coach._log = lambda tag, msg: self.logs.append((tag, msg))  # type: ignore[method-assign]
        self.brain_calls: list[dict] = []
        self.coach.brain.proactive_check = self._proactive  # type: ignore[method-assign]
        self.coach.brain.strategic_plan = lambda _ctx, _cap=None: None  # type: ignore[method-assign]

    def _proactive(self, **kwargs) -> CoachDecision:
        self.brain_calls.append(kwargs)
        return CoachDecision(speak=True, text="Agrupa pro Dragão.")

    def _snap(self, t: float, events=None, dead: bool = False, hp: float = 700):
        payload = _build_payload(t, 9, 300, hp, 1000, 80, (1, 1, 0), events=events)
        payload["allPlayers"][0]["isDead"] = dead
        snap = parse_allgamedata(payload)
        assert snap is not None
        return snap

    def _start(self, t: float = 600.0):
        snap = self._snap(t)
        self.coach._handle_active_snapshot(snap)
        self._wait_idle()
        self.speaker.said.clear()
        self.brain_calls.clear()
        return snap

    def _wait_idle(self) -> None:
        deadline = time.monotonic() + 3.0
        while self.coach._busy_lock.locked() and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertFalse(self.coach._busy_lock.locked())

    def _trigger(self, snap, kind="OBJECTIVE_SOON", force=False, vision=False) -> None:
        self.coach._busy_lock.acquire()
        self.coach._run_proactive_trigger(snap, CoachTrigger(kind, "teste", needs_vision=vision), force)

    # --- Quando fala e quando cala -------------------------------------------------
    def test_speaks_and_remembers_what_was_said(self) -> None:
        snap = self._start()
        self.coach.match_memory.note_player("09:58", "vou jogar de split")
        self._trigger(snap)
        self.assertEqual(self.speaker.said, ["Agrupa pro Dragão."])
        self.assertIn("Agrupa pro Dragão.", self.coach.match_memory.render())
        self.assertIn("vou jogar de split", self.brain_calls[0]["match_memory"])

    def test_call_is_dropped_when_fight_starts_while_thinking(self) -> None:
        snap = self._start()

        def _slow_brain(**_kw):
            self.coach.triggers.combat.in_combat = lambda _now: True  # a luta começou no meio
            return CoachDecision(speak=True, text="Congela a wave.")

        self.coach.brain.proactive_check = _slow_brain  # type: ignore[method-assign]
        self._trigger(snap)
        self.assertEqual(self.speaker.said, [])

    def test_call_is_dropped_when_player_died_muted_or_asked_something(self) -> None:
        for change in ("morreu", "mudo", "perguntou"):
            with self.subTest(change):
                snap = self._start()

                def _brain(**_kw):
                    if change == "morreu":
                        self.coach._last_snapshot = self._snap(601.0, dead=True)
                    elif change == "mudo":
                        self.coach._proactive_muted = True
                    else:
                        self.coach._last_player_request_t = time.monotonic() + 0.001
                    return CoachDecision(speak=True, text="Puxa a wave.")

                self.coach.brain.proactive_check = _brain  # type: ignore[method-assign]
                self._trigger(snap)
                self.assertEqual(self.speaker.said, [])
                self.coach._proactive_muted = False
                self.coach._last_player_request_t = 0.0
                self.coach._last_snapshot = snap

    def test_dropped_objective_warning_comes_back(self) -> None:
        self._start(560.0)
        engine = self.coach.triggers
        engine._last_spoken_game_s = -999.0
        window = SimpleNamespace(key="drag-x", label="Dragão", seconds_until=lambda now: 620.0 - now, alive=False)
        engine.objectives.active_windows = lambda _now: [window]  # type: ignore[method-assign]
        self.coach._proactive_muted = True  # descartada na hora de falar
        first = engine.evaluate(self._snap(561.0))
        self.assertEqual(first.kind, "OBJECTIVE_SOON")
        self._trigger(self.coach._last_snapshot, kind="WAVE_CHECK")  # outro gatilho não rearma este
        self.assertNotEqual(getattr(engine.evaluate(self._snap(562.0)), "kind", ""), "OBJECTIVE_SOON")

        engine._warned_objectives.clear()
        again = engine.evaluate(self._snap(563.0))
        self.coach._busy_lock.acquire()
        self.coach._run_proactive_trigger(self._snap(563.0), again, False)
        self.coach._proactive_muted = False
        self.assertEqual(engine.evaluate(self._snap(565.0)).kind, "OBJECTIVE_SOON")

    def test_player_request_that_fails_is_spoken_as_failure(self) -> None:
        snap = self._start()
        self.coach.brain.proactive_check = mock.Mock(side_effect=RuntimeError("503"))  # type: ignore[method-assign]
        self._trigger(snap, kind="MANUAL_INSPECT", force=True)
        self.assertEqual(len(self.speaker.said), 1)
        self.assertIn("Não consegui responder", self.speaker.said[0])
        # Já um aviso proativo que falha fica quieto
        self.speaker.said.clear()
        self._trigger(snap)
        self.assertEqual(self.speaker.said, [])

    def test_engine_keeps_state_while_muted(self) -> None:
        self._start()
        self.coach._proactive_muted = True
        dragon = {"EventID": 7, "EventName": "DragonKill", "EventTime": 700.0, "KillerName": "InimigoJG", "DragonType": "Fire"}
        self.coach._handle_active_snapshot(self._snap(705.0, events=[dragon]))
        self.assertEqual(self.speaker.said, [])
        self.assertIn("Dragão Infernal dos inimigos", self.coach.match_memory.render())

    def test_minimap_alert_rules(self) -> None:
        self._start()
        self.assertTrue(self.coach._can_minimap_alert("alta"))
        self.coach.triggers.combat.in_combat = lambda _now: True
        self.assertFalse(self.coach._can_minimap_alert("normal"))
        self.assertTrue(self.coach._can_minimap_alert("alta"))
        # Nem gank corta a resposta que o jogador pediu
        self.coach._last_player_request_t = time.monotonic()
        self.speaker.is_speaking = True
        self.assertFalse(self.coach._can_minimap_alert("alta"))
        self.speaker.is_speaking = False
        self.coach._proactive_muted = True
        self.assertFalse(self.coach._can_minimap_alert("alta"))

    def test_minimap_alert_counts_for_antispam_and_memory(self) -> None:
        self._start()
        now = self.coach._game_now()
        self.coach._dispatch_minimap_alert(MinimapAlert("Lee Sin", "jungler", "RIVER_TOP", "alta", "Lee Sin vindo pro Mid.", now))
        self.assertEqual(self.speaker.said, ["Lee Sin vindo pro Mid."])
        self.assertFalse(self.coach.triggers.can_speak(now + 5))
        self.assertIn("Lee Sin vindo pro Mid.", self.coach.match_memory.render())

    def test_minimap_slows_down_after_lane_phase(self) -> None:
        self._start(300.0)
        self.assertAlmostEqual(self.coach._minimap_step_s(), 0.5)
        self.coach._handle_active_snapshot(self._snap(1800.0))
        self.assertAlmostEqual(self.coach._minimap_step_s(), 1.0)

    def test_blind_screen_is_reported_once_by_voice(self) -> None:
        self._start()
        self.coach._last_capture_ok_t = time.monotonic() - 30
        self.coach._warn_if_blind(time.monotonic())
        self.coach._warn_if_blind(time.monotonic())
        self.assertEqual(len(self.speaker.said), 1)
        self.assertIn("ver sua tela", self.speaker.said[0])

    def test_death_cuts_the_sentence_meant_for_the_living(self) -> None:
        self._start()
        cuts: list[int] = []
        self.speaker.interrupt = lambda: cuts.append(1)  # type: ignore[method-assign]
        self.speaker.is_speaking = True
        self.coach._handle_active_snapshot(self._snap(601.0))
        self.assertEqual(cuts, [])
        self.coach._handle_active_snapshot(self._snap(602.0, dead=True))
        self.assertEqual(cuts, [1])

    def _enemies_near(self, *names: str) -> None:
        self.coach.minimap_tracker.view = lambda _now: MapView(my_zone="MID_LANE", enemies_near_me=names)  # type: ignore[method-assign]

    def test_no_enemy_near_means_no_wait_for_the_screen(self) -> None:
        snap = self._start(1500.0)
        self.coach.brain.claude._key = "sk-ant-teste"
        self.coach.brain.glance = lambda *_a: self.fail("não havia inimigo perto para conferir")  # type: ignore[method-assign]
        self._enemies_near()
        self.coach._busy_lock.acquire()
        self.coach._run_proactive_trigger(snap, CoachTrigger("STRATEGY", line="Chama o Viego e leva a segunda torre."), False)
        self.assertEqual(len(self.speaker.said), 1)

    def test_two_enemies_on_top_of_the_player_is_a_fight(self) -> None:
        snap = self._start(1500.0)
        self._enemies_near("Lee Sin", "Darius")
        self.coach._busy_lock.acquire()
        self.coach._run_proactive_trigger(snap, CoachTrigger("STRATEGY", line="Chama o Viego e leva a segunda torre."), False)
        self.assertEqual(self.speaker.said, [])

    def test_minimap_is_measured_only_after_the_loading_screen(self) -> None:
        measured: list[float] = []
        clock = {"now": 0.0}
        self.coach._game_now = lambda: clock["now"]  # type: ignore[method-assign]
        self.coach._calibrate_minimap = lambda warn: measured.append(clock["now"]) or True  # type: ignore[method-assign]
        self.coach._load_enemy_icon = lambda *_a: False  # type: ignore[method-assign]
        self.coach._load_ally_icon = lambda *_a: False  # type: ignore[method-assign]
        self.coach._minimap_step_s = lambda: 0.05  # type: ignore[method-assign]
        self.coach._in_match = True
        self.coach._start_minimap_tracker_for_match(self._snap(0.0))
        self.addCleanup(self.coach._match_stop_event.set)
        time.sleep(0.3)
        self.assertEqual(measured, [])
        clock["now"] = 5.0
        deadline = time.monotonic() + 2.0
        while not measured and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(measured, [5.0])

    def test_macro_call_is_checked_against_the_screen(self) -> None:
        snap = self._start(1500.0)
        self._enemies_near("Yasuo")
        self.coach.brain.claude._key = "sk-ant-teste"
        asked: list[str] = []
        answer = {"why": "quatro inimigos no mid"}
        self.coach.brain.glance = lambda line, *_a: asked.append(line) or answer["why"]  # type: ignore[method-assign]
        line = "Chama o Viego e leva a segunda torre."
        for why, said in (("quatro inimigos no mid", []), ("", [line])):
            answer["why"] = why
            self.coach._busy_lock.acquire()
            self.coach._run_proactive_trigger(snap, CoachTrigger("STRATEGY", line=line), False)
            self.assertEqual(self.speaker.said, said)
        self.coach._busy_lock.acquire()
        self.coach._run_proactive_trigger(snap, CoachTrigger("LOW_HP_DANGER", line="Sai da lane."), False)
        self.assertEqual(asked, [line, line])  # aviso urgente não espera a conferência

    def test_attack_on_the_base_cuts_other_subjects(self) -> None:
        self._start(1500.0)
        cuts: list[int] = []
        self.speaker.interrupt = lambda: cuts.append(1)  # type: ignore[method-assign]
        self.speaker.is_speaking = True
        lost = {"EventID": 9, "EventName": "InhibKilled", "EventTime": 1501.0, "KillerName": "InimigoMid", "InhibKilled": "Inhib_TOrder_L1_P1_1"}
        for t in (1502.0, 1503.0):
            self.coach._handle_active_snapshot(self._snap(t, events=[lost]))
        self.assertEqual(cuts, [1])

    def test_gank_alert_is_not_given_to_a_dead_player(self) -> None:
        self._start()
        self.coach.api.fetch_snapshot = lambda **_k: self._snap(600.5, dead=True)  # type: ignore[method-assign]
        self.coach._dispatch_minimap_alert(MinimapAlert("Lee Sin", "JUNGLE", "RIO_SUPERIOR", "alta", "Lee Sin vindo. Recua.", 600.0))
        self.assertEqual(self.speaker.said, [])

    def test_ai_call_that_contradicts_the_game_is_dropped(self) -> None:
        snap = self._start()
        self.coach.brain.proactive_check = lambda **_k: CoachDecision(speak=True, text="Espera o Yasuo renascer.")  # type: ignore[method-assign]
        self._trigger(snap, kind="WAVE_CHECK")
        self.assertEqual(self.speaker.said, [])

    def test_strategist_runs_in_background_without_blocking_speech(self) -> None:
        self._start(1500.0)
        gate, asked = threading.Event(), []

        def _slow_plan(context, capture=None):
            asked.append(context)
            gate.wait(3)
            return parse_plan(
                '{"leitura": "Viego carrega.", "plano": "Jogar em volta dele.", "calls": '
                '[{"quando": "BARAO_VIVO", "fala": "O Lee Sin está atrasado: chama o Viego e força o Barão."}]}'
            )

        self.coach.brain.strategic_plan = _slow_plan  # type: ignore[method-assign]
        self.coach.triggers.strategist.reset()
        self.coach._handle_active_snapshot(self._snap(1502.0))
        self.assertFalse(self.coach._busy_lock.locked())  # pensando, mas livre para falar
        gate.set()
        strategist = self.coach.triggers.strategist
        deadline = time.monotonic() + 2.0
        while not strategist.context(1503.0) and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertIn("LEITURA DOS TIMES", asked[0])
        self.assertIn("SITUAÇÃO AGORA", asked[0])
        self.coach.triggers._last_spoken_game_s = -999.0
        self.coach._handle_active_snapshot(self._snap(1504.0))
        self._wait_idle()
        self.assertEqual(self.speaker.said, ["O Lee Sin está atrasado: chama o Viego e força o Barão."])
        self.assertIn("Viego carrega", self.coach._tool_get_match_state({}))

    def test_match_log_file_tells_what_happened(self) -> None:
        del self.coach._log  # usa o registro de verdade
        with mock.patch("builtins.print"):
            self._start(200.0)
            event = {"EventID": 3, "EventName": "TurretKilled", "EventTime": 205.0, "TurretKilled": "Turret_T2_C_05_A", "KillerName": ""}
            self.coach._handle_active_snapshot(self._snap(206.0, events=[event]))
            self.coach._record_jarvis_line("Espera o Yasuo renascer.")
        self.coach.match_log.close()
        text = next(self.coach.config.logs_dir.glob("*_log.txt")).read_text(encoding="utf-8")
        for piece in ("[ESTADO]", "Turret_T2_C_05_A", "[JARVIS]", "[ERRO DE FATO]", "Yasuo está vivo"):
            self.assertIn(piece, text)

    # --- Ciclo da partida ----------------------------------------------------------
    def test_api_hiccup_does_not_erase_match(self) -> None:
        self._start()
        self.coach.match_memory.note_player("10:00", "vou de build tanque")
        for _ in range(10):
            self.coach._handle_no_snapshot()
        self.assertTrue(self.coach._in_match)
        self.assertIn("build tanque", self.coach.match_memory.render())
        self.coach._last_snapshot_at -= 60
        self.coach._handle_no_snapshot()
        self.assertFalse(self.coach._in_match)

    def test_next_match_is_accepted_even_if_pc_loads_late(self) -> None:
        self._start()
        end = {"EventID": 9, "EventName": "GameEnd", "EventTime": 1500.0, "Result": "Win"}
        self.coach._handle_active_snapshot(self._snap(1500.0, events=[end]))
        self.assertFalse(self.coach._in_match)
        self.coach._handle_active_snapshot(self._snap(1503.0, events=[end]))
        self.coach._handle_no_snapshot()  # a API engasga na tela de vitória
        self.coach._handle_active_snapshot(self._snap(1506.0, events=[end]))
        self.assertFalse(self.coach._in_match)  # tela de vitória da mesma partida
        self.assertEqual(self.coach._matches_played, 1)
        self.coach._handle_active_snapshot(self._snap(70.0))
        self.assertTrue(self.coach._in_match)

    def test_loop_survives_unexpected_error(self) -> None:
        self.coach.config = Config(gemini_api_key="AIzaFake", coach_mode="helium", poll_interval_s=0.01)
        calls = []

        def _poll() -> None:
            calls.append(1)
            if len(calls) >= 3:
                self.coach._stop_event.set()
            raise ValueError("dado estranho")

        self.coach._poll_once = _poll  # type: ignore[method-assign]
        self.coach.ddragon = SimpleNamespace(preload_all=lambda: None)
        self.coach.vad_listener = SimpleNamespace(stop=lambda: None)
        with mock.patch("builtins.print"):
            self.coach.run()
        self.assertEqual(len(calls), 3)
        self.assertEqual(sum("dado estranho" in m for _t, m in self.logs), 1)

    # --- Modo Live -----------------------------------------------------------------
    def test_live_match_start_sync_and_seed(self) -> None:
        live = _FakeLive()
        self.coach.live_session = live  # type: ignore[assignment]
        self.coach._pregame_scouting_brief = "Yasuo: respeita o nível 2."
        self._start(200.0)
        self.assertEqual((live.wakes, live.fresh), (1, 0))
        self.assertIn("Yasuo", live.synced[0])

        kill = {"EventID": 4, "EventName": "ChampionKill", "EventTime": 230.0, "KillerName": "InimigoMid", "VictimName": self.coach._last_snapshot.me.game_name, "Assisters": []}
        self.coach._last_live_sync_t = time.monotonic() - 100
        self.coach.triggers.evaluate = lambda _s, can_speak=True: None  # type: ignore[method-assign]
        self.coach._handle_active_snapshot(self._snap(260.0, events=[kill]))
        self.assertIn("MORREU para Yasuo", live.synced[-1])
        self.assertNotIn("INTELIGÊNCIA TÁTICA", live.synced[-1])  # telemetria enxuta

        seed = self.coach._live_context_seed()
        self.assertIn("MORREU para Yasuo", seed)
        self.assertIn("não responda agora", seed)
        self.assertIn("MORREU para Yasuo", self.coach._tool_get_history({}))

        self.coach._finish_match()
        self.assertEqual(self.coach._live_context_seed(), "")
        self.coach._handle_active_snapshot(self._snap(5.0))
        self.assertEqual(live.fresh, 1)
        self.assertNotIn("MORREU", self.coach.match_memory.render())

    def test_live_learns_who_died_right_away(self) -> None:
        live = _FakeLive()
        self.coach.live_session = live  # type: ignore[assignment]
        self._start(600.0)
        self.coach.triggers.evaluate = lambda _s, can_speak=True: None  # type: ignore[method-assign]
        self.coach._handle_active_snapshot(self._snap(601.0))
        live.synced.clear()
        self.coach._handle_active_snapshot(self._snap(602.0))
        self.assertEqual(live.synced, [])
        self.coach._handle_active_snapshot(self._snap(603.0, dead=True))
        self.assertEqual(len(live.synced), 1)
        self.assertIn("ESTÁ MORTO", live.synced[0])

    def test_ptt_sends_fresh_facts_before_the_audio(self) -> None:
        live = _FakeLive()
        self.coach.live_session = live  # type: ignore[assignment]
        self._start(600.0)
        live.synced.clear()
        self.coach.recorder.start = lambda **_k: self.assertEqual(len(live.synced), 1) or True  # type: ignore[method-assign]
        self.coach._on_ptt_down()
        self.assertIn("SITUAÇÃO AGORA", live.synced[0])

    def test_ptt_resends_whole_question_if_connection_changed(self) -> None:
        live = _FakeLive()
        self.coach.live_session = live  # type: ignore[assignment]
        self.coach.recorder = SimpleNamespace(start=lambda on_pcm_chunk=None: True, stop=lambda: b"WAV", is_recording=False)
        self.coach.api.fetch_snapshot = lambda **_k: None  # type: ignore[method-assign]
        self.coach._on_ptt_down()
        self.coach._on_ptt_up()
        self.assertEqual((live.ended, live.wavs), ([True], []))
        self.coach._on_ptt_down()
        live.drops += 1
        self.coach._on_ptt_up()
        self._wait_idle()
        deadline = time.monotonic() + 2.0
        while not live.wavs and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual((live.ended, live.wavs), ([True], [b"WAV"]))

    def test_live_periodic_checks_pass_through_silent_triage(self) -> None:
        live = _FakeLive()
        self.coach.live_session = live  # type: ignore[assignment]
        snap = self._start()
        live.prompts.clear()
        self.coach.brain.proactive_check = lambda **_k: CoachDecision(speak=False, text="")  # type: ignore[method-assign]
        self._trigger(snap, kind="WAVE_CHECK")
        self.assertEqual(live.prompts, [])
        self._trigger(snap, kind="OBJECTIVE_SOON")
        self.assertEqual(len(live.prompts), 1)

    def test_tool_handlers_match_declarations(self) -> None:
        from jarvis_coach.live_brain import LIVE_SYSTEM_PROMPT_TEMPLATE, build_live_tool_declarations

        names = {d["name"] for d in build_live_tool_declarations()}
        self.assertEqual(names, set(self.coach._build_live_tool_handlers()))
        for name in names:
            self.assertIn(name, LIVE_SYSTEM_PROMPT_TEMPLATE)

    def test_minimap_calibration_result_is_applied(self) -> None:
        box = MinimapBox(0.29, 0.0, "left")
        self.coach.ddragon.get_map_image = lambda: Image.new("RGB", (8, 8))  # type: ignore[method-assign]
        self.coach.screen.capture_corner = lambda _side: Image.new("RGB", (8, 8))  # type: ignore[method-assign]
        fake = SimpleNamespace(locate=lambda _img, side: (0.8, box) if side == "left" else (0.1, MinimapBox(0.2)))
        with mock.patch("jarvis_coach.coach.MinimapCalibrator", lambda _m: fake):
            self.assertTrue(self.coach._calibrate_minimap(warn=False))
        self.assertEqual(self.coach.screen.minimap_box, box)
        weak = SimpleNamespace(locate=lambda _img, side: (0.2, MinimapBox(0.15)))
        with mock.patch("jarvis_coach.coach.MinimapCalibrator", lambda _m: weak):
            self.assertFalse(self.coach._calibrate_minimap(warn=True))
        self.assertEqual(self.coach.screen.minimap_box, box)


class TestSpeakerRobustness(unittest.TestCase):
    def test_live_player_keeps_first_piece_of_new_reply_after_cut(self) -> None:
        written: list[bytes] = []

        class _Stream:
            def __init__(self, **_kw) -> None:
                pass

            def write(self, data) -> None:
                written.append(bytes(data))

            def start(self) -> None: ...
            def stop(self) -> None: ...
            def close(self) -> None: ...
            def abort(self) -> None: ...

        with mock.patch.dict("sys.modules", {"sounddevice": SimpleNamespace(RawOutputStream=_Stream)}):
            player = LivePCMPlayer(volume=1.0)
            self.addCleanup(player.close)
            a, b1, b2 = b"\x01\x00", b"\x02\x00", b"\x03\x00"
            player.push_pcm(a)
            deadline = time.monotonic() + 2.0
            while not written and time.monotonic() < deadline:
                time.sleep(0.005)
            time.sleep(0.05)  # o player agora espera a continuação da frase velha
            player.clear()
            player.push_pcm(b1)
            player.push_pcm(b2)
            while len(written) < 3 and time.monotonic() < deadline:
                time.sleep(0.005)
        self.assertEqual(written, [a, b1, b2])

    def _speaker(self) -> JarvisSpeaker:
        speaker = JarvisSpeaker(Config(gemini_api_key="", tts_engine="edge", enable_beep=False))
        self.addCleanup(speaker.close)
        self.played: list[str] = []
        speaker._play_mp3_in_memory = lambda data: self.played.append(data.decode()) or True  # type: ignore
        return speaker

    def test_worker_survives_synthesis_error_and_drops_expired(self) -> None:
        speaker = self._speaker()

        def _resolve(job):
            if job.text == "quebra":
                raise OSError("disco cheio")
            if job.text == "lenta":
                time.sleep(0.08)
            return job.text.encode(), None

        speaker._resolve_mp3_bytes = _resolve  # type: ignore[method-assign]
        with mock.patch("builtins.print"):
            speaker.speak("quebra")
            speaker.speak("lenta", ttl_s=0.03)
            speaker.speak("depois")
            self.assertTrue(speaker.is_speaking)  # na fila já conta como ocupado
            speaker.wait_idle(3.0)
        self.assertEqual(self.played, ["depois"])
        self.assertFalse(speaker.is_speaking)

    def test_interrupt_clears_queue(self) -> None:
        speaker = self._speaker()
        gate = threading.Event()

        def _resolve(job):
            gate.wait(2)
            return job.text.encode(), None

        speaker._resolve_mp3_bytes = _resolve  # type: ignore[method-assign]
        speaker.speak("a")
        speaker.speak("b")
        time.sleep(0.05)
        speaker.speak("nova", interrupt=True)
        gate.set()
        speaker.wait_idle(3.0)
        self.assertEqual(self.played, ["nova"])


if __name__ == "__main__":
    unittest.main()
