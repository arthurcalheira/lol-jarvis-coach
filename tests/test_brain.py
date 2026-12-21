"""Testes unitários do cérebro Gemini Helium (sem chamadas reais de rede)."""

from __future__ import annotations

import sys
import types as pytypes
import unittest
from types import SimpleNamespace

from jarvis_coach.brain import GeminiBrain, is_repetitive, parse_proactive_json
from jarvis_coach.config import Config
from jarvis_coach.live_api import parse_allgamedata
from jarvis_coach.screen import ScreenCapture
from jarvis_coach.simulator import _build_payload
from jarvis_coach.triggers import CoachTrigger


def _install_fake_genai_types() -> None:
    """Fornece stubs leves de google.genai.types caso o SDK não esteja instalado no ambiente de CI."""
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
    def __init__(self, reply_text: str, fail_once_with: Exception | None = None):
        self.reply_text = reply_text
        self.fail_once_with = fail_once_with
        self.calls: list[dict] = []

    def generate_content(self, model: str, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self.fail_once_with is not None:
            err = self.fail_once_with
            self.fail_once_with = None
            raise err
        return SimpleNamespace(text=self.reply_text)


class TestBrain(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _install_fake_genai_types()

    def test_parse_proactive_json_variants(self) -> None:
        d1 = parse_proactive_json('{"falar": true, "prioridade": "alta", "fala": "Empurra a wave agora."}')
        self.assertTrue(d1.speak)
        self.assertEqual(d1.priority, "alta")
        self.assertEqual(d1.text, "Empurra a wave agora.")

        d2 = parse_proactive_json('```json\n{"falar": false, "prioridade": "normal", "fala": ""}\n```')
        self.assertFalse(d2.speak)

        d3 = parse_proactive_json("SILENCIO")
        self.assertFalse(d3.speak)

    def test_anti_repetition(self) -> None:
        recent = ["[06:10] Empurra a wave até a torre e dá recall com seu ouro."]
        self.assertTrue(is_repetitive("Empurra a wave até a torre e dá recall com esse ouro.", recent))
        self.assertFalse(is_repetitive("Dragão em 50 segundos, desce pelo rio com o jungler.", recent))

    def test_proactive_check_uses_gemini_helium_minimal_and_no_temperature(self) -> None:
        fake_models = _FakeModels('{"falar": true, "prioridade": "normal", "fala": "Empurra a wave e volta base."}')
        fake_client = SimpleNamespace(models=fake_models)
        cfg = Config(gemini_api_key="AIzaFake", gemini_model="gemini-helium", thinking_proactive="MINIMAL")
        brain = GeminiBrain(cfg, client=fake_client)

        snap = parse_allgamedata(_build_payload(430.0, 7, 1450, 800, 1000, 58, (1, 0, 0)))
        assert snap is not None
        trigger = CoachTrigger("HIGH_GOLD_RECALL", "Ouro alto", needs_vision=True)
        capture = ScreenCapture(lane_jpeg=b"lane", minimap_jpeg=b"mini", src_width=1280, src_height=720)

        dec = brain.proactive_check(snap, trigger, "Dragões 0x0", capture=capture)
        self.assertTrue(dec.speak)
        self.assertEqual(dec.text, "Empurra a wave e volta base.")

        self.assertEqual(len(fake_models.calls), 1)
        call = fake_models.calls[0]
        self.assertEqual(call["model"], "gemini-helium")
        cfg_kwargs = call["config"].kwargs
        # Gemini Helium não deve enviar temperature/top_p/top_k
        self.assertNotIn("temperature", cfg_kwargs)
        self.assertNotIn("top_p", cfg_kwargs)
        self.assertNotIn("top_k", cfg_kwargs)
        self.assertEqual(cfg_kwargs["thinking_config"].thinking_level, "MINIMAL")
        # Deve conter imagens da lane e minimapa
        mime_types = [p.kwargs.get("mime_type") for p in call["contents"]]
        self.assertEqual(mime_types.count("image/jpeg"), 2)

        # Segunda chamada idêntica deve ser bloqueada pela memória anti-repetição
        dec2 = brain.proactive_check(snap, trigger, "Dragões 0x0", capture=capture)
        self.assertFalse(dec2.speak)

    def test_voice_question_sends_audio_wav_and_images(self) -> None:
        fake_models = _FakeModels("Fecha Zhonya agora contra o burst do Yasuo e Lee Sin.")
        fake_client = SimpleNamespace(models=fake_models)
        cfg = Config(gemini_api_key="AIzaFake", gemini_model="gemini-helium", thinking_voice="LOW")
        brain = GeminiBrain(cfg, client=fake_client)

        snap = parse_allgamedata(_build_payload(700.0, 10, 1200, 900, 1100, 90, (2, 1, 2)))
        capture = ScreenCapture(lane_jpeg=b"lane", minimap_jpeg=b"mini", src_width=1280, src_height=720)
        reply = brain.answer_voice_question(b"RIFF....WAVE", snap, "Dragões 1x0", capture=capture)

        self.assertIn("Zhonya", reply)
        call = fake_models.calls[0]
        self.assertEqual(call["config"].kwargs["thinking_config"].thinking_level, "LOW")
        mime_types = [p.kwargs.get("mime_type") for p in call["contents"]]
        self.assertIn("audio/wav", mime_types)
        self.assertEqual(mime_types.count("image/jpeg"), 2)

    def test_postgame_report_generation(self) -> None:
        report_json = (
            '{"resumo_voz": "Bom farm no mid. Na próxima partida, empurre antes do dragão.",'
            '"o_que_foi_bem": ["CS consistente"],'
            '"o_que_melhorar": ["Reset atrasado antes do 2º dragão"],'
            '"foco_proxima_partida": "Empurrar a wave do mid 50s antes do dragão."}'
        )
        fake_models = _FakeModels(report_json)
        brain = GeminiBrain(Config(gemini_api_key="AIzaFake"), client=SimpleNamespace(models=fake_models))
        snap = parse_allgamedata(_build_payload(1650.0, 15, 950, 1400, 1600, 210, (7, 2, 6)))
        assert snap is not None

        spoken, md = brain.generate_postgame_report(snap, ["[04:10] Puxa o mid."], "Dragões 3x1")
        self.assertIn("dragão", spoken.lower())
        self.assertIn("# Relatório Pós-Jogo", md)
        self.assertIn("Empurrar a wave do mid 50s antes do dragão.", md)

    def test_thinking_config_fallback_and_rate_limit_backoff(self) -> None:
        # 1. Fallback automático se um modelo/SDK rejeitar thinking_level
        fake_models = _FakeModels(
            '{"falar": true, "prioridade": "normal", "fala": "Congela perto da torre."}',
            fail_once_with=RuntimeError("400 Invalid argument: thinking_level not supported"),
        )
        brain = GeminiBrain(Config(gemini_api_key="AIzaFake"), client=SimpleNamespace(models=fake_models))
        snap = parse_allgamedata(_build_payload(300.0, 5, 700, 750, 850, 40, (0, 0, 0)))
        assert snap is not None
        trigger = CoachTrigger("WAVE_CHECK", "Check wave", needs_vision=False)

        dec = brain.proactive_check(snap, trigger, "Dragões 0x0")
        self.assertTrue(dec.speak)
        self.assertEqual(len(fake_models.calls), 2)
        self.assertNotIn("thinking_config", fake_models.calls[1]["config"].kwargs)

        # 2. Pausa limpa em 429 sem travar o próximo check-in
        rate_models = _FakeModels("", fail_once_with=RuntimeError("429 RESOURCE_EXHAUSTED"))
        brain_rl = GeminiBrain(Config(gemini_api_key="AIzaFake"), client=SimpleNamespace(models=rate_models))
        with self.assertRaises(RuntimeError):
            brain_rl.proactive_check(snap, trigger, "Dragões 0x0")
        # Próximo check-in durante a pausa retorna silêncio sem chamar a API
        dec_paused = brain_rl.proactive_check(snap, trigger, "Dragões 0x0")
        self.assertFalse(dec_paused.speak)
        self.assertEqual(len(rate_models.calls), 1)


if __name__ == "__main__":
    unittest.main()
