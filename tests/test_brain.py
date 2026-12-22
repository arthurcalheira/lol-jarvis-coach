"""Testes unitários do cérebro Gemini Helium (streaming por frase, 2 quadros, Mid IQ e Champ Select)."""

from __future__ import annotations

import sys
import types as pytypes
import unittest
from types import SimpleNamespace

from jarvis_coach.brain import (
    GeminiBrain,
    is_repetitive,
    parse_proactive_json,
    split_ready_sentences,
    thinking_level_for,
)
from jarvis_coach.config import Config
from jarvis_coach.lcu import DraftSlot, DraftSnapshot
from jarvis_coach.live_api import parse_allgamedata
from jarvis_coach.screen import ScreenCapture
from jarvis_coach.simulator import _build_payload
from jarvis_coach.triggers import CoachTrigger


def _install_fake_genai_types() -> None:
    """Fornece stubs leves de google.genai.types caso o SDK não esteja instalado no CI."""
    if "google.genai.types" in sys.modules:
        return

    google_mod = sys.modules.setdefault("google", pytypes.ModuleType("google"))
    genai_mod = pytypes.ModuleType("google.genai")
    types_mod = pytypes.ModuleType("google.genai.types")

    class FakePart:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        @classmethod
        def from_text(cls, text: str):
            return cls(text=text)

        @classmethod
        def from_bytes(cls, data: bytes, mime_type: str):
            return cls(data=data, mime_type=mime_type)

    class FakeThinkingConfig:
        def __init__(self, thinking_level: str):
            self.thinking_level = thinking_level

    class FakeGenerateContentConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    types_mod.Part = FakePart  # type: ignore[attr-defined]
    types_mod.ThinkingConfig = FakeThinkingConfig  # type: ignore[attr-defined]
    types_mod.GenerateContentConfig = FakeGenerateContentConfig  # type: ignore[attr-defined]

    genai_mod.types = types_mod  # type: ignore[attr-defined]
    google_mod.genai = genai_mod  # type: ignore[attr-defined]
    sys.modules["google.genai"] = genai_mod
    sys.modules["google.genai.types"] = types_mod


class _FakeModels:
    def __init__(self, reply_text: str, fail_once_with: Exception | None = None, stream_chunks: list[str] | None = None):
        self.reply_text = reply_text
        self.fail_once_with = fail_once_with
        self.stream_chunks = stream_chunks
        self.calls: list[dict] = []

    def generate_content(self, model: str, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self.fail_once_with is not None:
            err = self.fail_once_with
            self.fail_once_with = None
            raise err
        return SimpleNamespace(text=self.reply_text)

    def generate_content_stream(self, model: str, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config, "stream": True})
        if self.fail_once_with is not None:
            err = self.fail_once_with
            self.fail_once_with = None
            raise err
        chunks = self.stream_chunks if self.stream_chunks is not None else [self.reply_text]
        for ch in chunks:
            yield SimpleNamespace(text=ch)


class TestBrain(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _install_fake_genai_types()

    def test_parse_proactive_json_and_sentence_splitter(self) -> None:
        d1 = parse_proactive_json('{"falar": true, "prioridade": "alta", "fala": "Empurra a wave agora."}')
        self.assertTrue(d1.speak)
        self.assertEqual(d1.priority, "alta")

        self.assertFalse(parse_proactive_json('```json\n{"falar": false, "prioridade": "normal", "fala": ""}\n```').speak)
        self.assertFalse(parse_proactive_json("SILENCIO").speak)

        ready, rem = split_ready_sentences("Empurra a wave até a torre agora. Depois volta base com ")
        self.assertEqual(ready, ["Empurra a wave até a torre agora."])
        self.assertEqual(rem, "Depois volta base com ")

    def test_anti_repetition(self) -> None:
        recent = ["[06:10] Empurra a wave até a torre e dá recall com seu ouro."]
        self.assertTrue(is_repetitive("Empurra a wave até a torre e dá recall com esse ouro.", recent))
        self.assertFalse(is_repetitive("Dragão em 50 segundos, desce pelo rio com o jungler.", recent))

    def test_proactive_check_two_frames_mid_intel_and_static_skip(self) -> None:
        fake_models = _FakeModels('{"falar": true, "prioridade": "normal", "fala": "Empurra a wave e volta base."}')
        cfg = Config(gemini_api_key="AIzaFake", gemini_model="gemini-helium", thinking_proactive="MINIMAL")
        brain = GeminiBrain(cfg, client=SimpleNamespace(models=fake_models))

        snap = parse_allgamedata(_build_payload(430.0, 7, 1450, 800, 1000, 58, (1, 0, 0)))
        assert snap is not None

        # Tela parada em WAVE_CHECK deve pular sem gastar API!
        static_cap = ScreenCapture(
            lane_jpeg=b"now", minimap_jpeg=b"mini", src_width=1280, src_height=720, prev_lane_jpeg=b"prev", frame_gap_s=2.2, motion_score=0.2
        )
        dec_static = brain.proactive_check(snap, CoachTrigger("WAVE_CHECK", "Check", needs_vision=True), "Dragões 0x0", capture=static_cap)
        self.assertFalse(dec_static.speak)
        self.assertEqual(len(fake_models.calls), 0)

        # Com movimento e 2 quadros -> envia 3 JPEGs + bloco INTELIGÊNCIA TÁTICA MID
        moving_cap = ScreenCapture(
            lane_jpeg=b"now", minimap_jpeg=b"mini", src_width=1280, src_height=720, prev_lane_jpeg=b"prev", frame_gap_s=2.2, motion_score=14.0
        )
        dec = brain.proactive_check(snap, CoachTrigger("HIGH_GOLD_RECALL", "Ouro alto", needs_vision=True), "Dragões 0x0", capture=moving_cap)
        self.assertTrue(dec.speak)
        call = fake_models.calls[0]
        self.assertEqual(call["model"], "gemini-helium")
        self.assertNotIn("temperature", call["config"].kwargs)
        self.assertEqual(call["config"].kwargs["thinking_config"].thinking_level, "MINIMAL")
        mime_types = [p.kwargs.get("mime_type") for p in call["contents"]]
        self.assertEqual(mime_types.count("image/jpeg"), 3)
        prompt_text = call["contents"][0].kwargs["text"]
        self.assertIn("INTELIGÊNCIA TÁTICA MID", prompt_text)
        self.assertIn("WAVE CLOCK", prompt_text)

        # Call gerada mas nunca falada não conta como repetida; depois de falada, conta
        self.assertTrue(
            brain.proactive_check(snap, CoachTrigger("HIGH_GOLD_RECALL", "Ouro alto", needs_vision=True), "Dragões 0x0").speak
        )
        brain.remember_spoken(snap.clock, dec.text)
        dec2 = brain.proactive_check(snap, CoachTrigger("HIGH_GOLD_RECALL", "Ouro alto", needs_vision=True), "Dragões 0x0", capture=moving_cap)
        self.assertFalse(dec2.speak)

    def test_voice_question_streams_sentences_and_filters_hands_free_silence(self) -> None:
        fake_models = _FakeModels(
            "",
            stream_chunks=["Fecha Zhonya agora contra o Yasuo. ", "Depois empurra o mid para o dragão."],
        )
        brain = GeminiBrain(
            Config(gemini_api_key="AIzaFake", gemini_model="gemini-helium", thinking_voice="MINIMAL"),
            client=SimpleNamespace(models=fake_models),
        )
        snap = parse_allgamedata(_build_payload(700.0, 10, 1200, 900, 1100, 90, (2, 1, 2)))
        capture = ScreenCapture(lane_jpeg=b"lane", minimap_jpeg=b"mini", src_width=1280, src_height=720)
        emitted: list[str] = []
        reply = brain.answer_voice_question(
            b"RIFF....WAVE", snap, "Dragões 1x0", capture=capture, on_sentence=emitted.append
        )
        self.assertEqual(len(emitted), 2)
        self.assertIn("Zhonya", emitted[0])
        self.assertIn("dragão", reply)

        # Modo mãos-livres com ruído -> SILENCIO não dispara TTS
        silent_models = _FakeModels("", stream_chunks=["SILENCIO"])
        brain_s = GeminiBrain(Config(gemini_api_key="AIzaFake"), client=SimpleNamespace(models=silent_models))
        emitted_s: list[str] = []
        r_s = brain_s.answer_voice_question(
            b"RIFF", snap, hands_free_wake_word=True, on_sentence=emitted_s.append
        )
        self.assertEqual(r_s, "")
        self.assertEqual(emitted_s, [])

    def test_champ_select_advice_and_pregame_scouting_brief(self) -> None:
        fake_models = _FakeModels("Leve Teleporte e Eletrocutar; puna o Yasuo nível 1 com ataques básicos.")
        brain = GeminiBrain(Config(gemini_api_key="AIzaFake"), client=SimpleNamespace(models=fake_models))
        draft = DraftSnapshot(
            phase="FINALIZATION",
            my_role="MID",
            my_champion="Ahri",
            my_champion_id=103,
            allies=(DraftSlot(0, "MID", 103, "Ahri", True),),
            enemies=(DraftSlot(5, "MID", 157, "Yasuo", False), DraftSlot(6, "JUNGLE", 64, "Lee Sin", False)),
            bans=("Zed",),
        )
        tip = brain.advise_champ_select(draft)
        self.assertIn("Teleporte", tip)
        brief = brain.build_pregame_scouting_brief(draft)
        self.assertTrue(len(brief) > 10)

    def test_postgame_report_and_rate_limit_all_models_down(self) -> None:
        report_json = (
            '{"resumo_voz": "Bom farm no mid. Na próxima partida, empurre antes do dragão.",'
            '"o_que_foi_bem": ["CS consistente"],'
            '"o_que_melhorar": ["Reset atrasado"],'
            '"foco_proxima_partida": "Empurrar a wave do mid 50s antes do dragão."}'
        )
        brain = GeminiBrain(Config(gemini_api_key="AIzaFake"), client=SimpleNamespace(models=_FakeModels(report_json)))
        snap = parse_allgamedata(_build_payload(1650.0, 15, 950, 1400, 1600, 210, (7, 2, 6)))
        assert snap is not None
        spoken, md = brain.generate_postgame_report(snap, ["[04:10] Puxa o mid."], "Dragões 3x1")
        self.assertIn("dragão", spoken.lower())
        self.assertIn("# Relatório Pós-Jogo", md)

        # Quando TODOS os modelos falham com 429, levanta RuntimeError e pausa proativos
        class _Always429Models:
            def __init__(self) -> None:
                self.tried: list[str] = []

            def generate_content(self, model: str, contents, config):
                self.tried.append(model)
                raise RuntimeError("429 RESOURCE_EXHAUSTED")

        always_429 = _Always429Models()
        brain_rl = GeminiBrain(Config(gemini_api_key="AIzaFake"), client=SimpleNamespace(models=always_429))
        with self.assertRaises(RuntimeError):
            brain_rl.proactive_check(snap, CoachTrigger("WAVE_CHECK", "Check", needs_vision=False), "Dragões 0x0")
        self.assertEqual(always_429.tried, ["gemini-helium", "gemini-3.8-flash", "gemini-3.5-flash-lite"])
        self.assertFalse(
            brain_rl.proactive_check(snap, CoachTrigger("WAVE_CHECK", "Check", needs_vision=False), "Dragões 0x0").speak
        )

    def test_dead_connection_times_out_and_fails_over(self) -> None:
        # Mesma hierarquia de nomes do httpx real (ReadTimeout -> TimeoutException)
        TimeoutException = type("TimeoutException", (Exception,), {})
        tried: list[str] = []

        class _Models:
            def generate_content(self, model: str, contents, config):
                tried.append(model)
                if model == "gemini-helium":
                    raise type("ReadTimeout", (TimeoutException,), {})("The read operation timed out")
                return SimpleNamespace(text='{"falar": true, "fala": "Agrupa pro Dragão."}')

        snap = parse_allgamedata(_build_payload(700.0, 10, 1200, 900, 1100, 90, (2, 1, 2)))
        brain = GeminiBrain(Config(gemini_api_key="AIzaFake"), client=SimpleNamespace(models=_Models()))
        trigger = CoachTrigger("OBJECTIVE_SOON", "Dragão", needs_vision=False)
        self.assertTrue(brain.proactive_check(snap, trigger, "").speak)
        self.assertEqual(tried, ["gemini-helium", "gemini-3.8-flash"])
        brain.proactive_check(snap, trigger, "")
        self.assertEqual(tried[-1], "gemini-3.8-flash")  # o que travou fica de molho

        def _offline(**_kw):
            raise ConnectionError("rede caiu")

        offline = GeminiBrain(Config(gemini_api_key="AIzaFake"), client=SimpleNamespace(models=SimpleNamespace(generate_content=_offline)))
        with self.assertRaisesRegex(RuntimeError, "internet"):
            offline.proactive_check(snap, trigger, "")

    def test_each_model_gets_a_thinking_level_it_accepts(self) -> None:
        self.assertEqual(thinking_level_for("gemini-helium", "MINIMAL"), "MINIMAL")
        self.assertEqual(thinking_level_for("gemini-3.8-flash", "MINIMAL"), "LOW")
        self.assertEqual(thinking_level_for("gemini-4-neon", "HIGH"), "HIGH")

    def test_model_that_keeps_failing_rests_longer(self) -> None:
        brain = GeminiBrain(Config(gemini_api_key="AIzaFake"), client=SimpleNamespace())
        self.assertEqual([brain._rest_model("m", 45.0) for _ in range(6)], [45, 90, 180, 360, 720, 900])

    def test_strategist_uses_its_own_prompt_and_high_thinking(self) -> None:
        models = _FakeModels('{"leitura": "Jinx forte.", "plano": "Bot.", "calls": [{"quando": "BARAO_VIVO", "fala": "Chama a Jinx pro Barão."}]}')
        brain = GeminiBrain(Config(gemini_api_key="AIzaFake"), client=SimpleNamespace(models=models))
        plan = brain.strategic_plan("CONTEXTO")
        self.assertEqual([c.when for c in plan.calls], ["BARAO_VIVO"])
        sent = models.calls[0]["config"].kwargs
        self.assertIn("ESTRATEGISTA", sent["system_instruction"])
        self.assertEqual(sent["thinking_config"].thinking_level, "HIGH")
        brain.remember_spoken("20:00", "Chama a Jinx pro Barão.")
        self.assertEqual(brain.strategic_plan("CONTEXTO").calls, [])

    def test_503_automatic_failover_chain_and_cooldown(self) -> None:
        class _FailoverModels:
            def __init__(self) -> None:
                self.tried: list[str] = []

            def generate_content(self, model: str, contents, config):
                self.tried.append(model)
                if model == "gemini-helium":
                    raise RuntimeError("503 UNAVAILABLE: This model is currently experiencing high demand.")
                if model == "gemini-3.8-flash":
                    raise RuntimeError("503 UNAVAILABLE: high demand")
                return SimpleNamespace(
                    text='{"falar": true, "prioridade": "alta", "fala": "Crash na wave de canhão e volta base."}'
                )

            def generate_content_stream(self, model: str, contents, config):
                self.tried.append(f"stream:{model}")
                if model == "gemini-helium":
                    raise RuntimeError("503 UNAVAILABLE")
                yield SimpleNamespace(text="Empurra a wave agora e pega o Cetro Vampírico.")

        fm = _FailoverModels()
        cfg = Config(
            gemini_api_key="AIzaFake",
            gemini_model="gemini-helium",
            gemini_fallback_models=("gemini-3.8-flash", "gemini-3.5-flash-lite"),
        )
        brain = GeminiBrain(cfg, client=SimpleNamespace(models=fm))
        snap = parse_allgamedata(_build_payload(275.0, 6, 950, 760, 960, 42, (1, 0, 0), my_champion="Irelia"))
        assert snap is not None

        dec = brain.proactive_check(snap, CoachTrigger("CANNON_RECALL_WINDOW", "Recall 900g", needs_vision=False), "Dragões 0x0")
        self.assertTrue(dec.speak)
        self.assertEqual(brain.active_model, "gemini-3.5-flash-lite")
        self.assertEqual(fm.tried, ["gemini-helium", "gemini-3.8-flash", "gemini-3.5-flash-lite"])

        # Na próxima chamada, modelos em cooldown são pulados -> vai direto no saudável!
        emitted: list[str] = []
        reply = brain.answer_voice_question(b"RIFF", snap, "Dragões 0x0", on_sentence=emitted.append)
        self.assertIn("Cetro Vampírico", reply)
        self.assertEqual(len(emitted), 1)
        self.assertEqual(fm.tried[-1], "stream:gemini-3.5-flash-lite")


if __name__ == "__main__":
    unittest.main()
