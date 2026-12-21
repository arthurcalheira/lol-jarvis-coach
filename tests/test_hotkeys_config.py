"""Testes unitários de config/.env v3, hotkeys Win32, janela em foco, VAD mãos-livres e voz."""

from __future__ import annotations

import array
import base64
import io
import json
import os
import tempfile
import time
import unittest
import urllib.request
import wave
from pathlib import Path
from unittest import mock

from jarvis_coach.audio_in import HandsFreeVADListener, compute_pcm16_rms, encode_pcm16_wav
from jarvis_coach.config import load_config
from jarvis_coach.hotkeys import parse_vk_codes
from jarvis_coach.voice import (
    encode_pcm16_to_wav,
    needs_ptbr_lol_phonetics,
    sanitize_for_tts,
    scale_pcm16,
    synthesize_gemini_tts_audio,
    trim_tts_tail_artifact,
)
from jarvis_coach.window_focus import is_lol_window_focused


class TestHotkeysVoiceAndConfig(unittest.TestCase):
    def test_parse_vk_codes(self) -> None:
        self.assertEqual(parse_vk_codes(("MOUSE4", "F6")), (0x05, 0x75))
        self.assertEqual(parse_vk_codes(("mouse5", "F7", "F8", "F9")), (0x06, 0x76, 0x77, 0x78))
        self.assertEqual(parse_vk_codes(("XBUTTON1", "MOUSE4")), (0x05,))  # sem duplicatas

    def test_sanitize_for_tts_phonetics_and_scale_pcm16(self) -> None:
        raw = "**Empurra a wave!** Você tem 1.400g e 35% HP, usa TP no dragão em 45s."
        clean = sanitize_for_tts(raw, apply_lol_phonetics=False)
        self.assertNotIn("*", clean)
        self.assertIn("1400 de ouro", clean)
        self.assertIn("vida", clean)
        self.assertIn("teleporte", clean)
        self.assertIn("45 segundos", clean)
        # Sem fonética monolíngue, mantém "wave" natural (ideal para Gemini TTS / vozes multilíngues)
        self.assertIn("wave", clean.lower())

        # Com fonética LoL BR (para AntonioNeural / SAPI monolíngue)
        jargon = "Irelia, empilha 4 stacks, faz slow push na wave e cuidado com gank antes do spike de BORK."
        phon = sanitize_for_tts(jargon, apply_lol_phonetics=True)
        self.assertIn("Irélia", phon)
        self.assertIn("slou pâsh", phon)
        self.assertIn("uêive", phon)
        self.assertIn("guênque", phon)
        self.assertIn("bórqui", phon)

        self.assertTrue(needs_ptbr_lol_phonetics("pt-BR-AntonioNeural"))
        self.assertFalse(needs_ptbr_lol_phonetics("en-US-AndrewMultilingualNeural"))
        self.assertFalse(needs_ptbr_lol_phonetics("pt-BR-ThalitaMultilingualNeural"))

        pcm = array.array("h", [10000, -10000, 2000]).tobytes()
        half = array.array("h")
        half.frombytes(scale_pcm16(pcm, 0.5))
        self.assertEqual(list(half), [5000, -5000, 1000])
        self.assertEqual(scale_pcm16(pcm, 0.0), b"\x00" * len(pcm))

    def test_trim_tts_tail_artifact_and_gemini_tts_api(self) -> None:
        sr = 24000
        # 200 ms de fala forte + 50 ms silêncio + 70 ms chiado final (artefato 3.8 TTS)
        speech = array.array("h", [6000 if (i % 8 < 4) else -6000 for i in range(int(sr * 0.20))])
        gap = array.array("h", [0] * int(sr * 0.05))
        scratch = array.array("h", [1200 if (i % 2 == 0) else -1200 for i in range(int(sr * 0.07))])
        raw_pcm = (speech + gap + scratch).tobytes()

        cleaned = trim_tts_tail_artifact(raw_pcm, sample_rate=sr, channels=1)
        # Chiado final removido (tamanho reduzido de ~320 ms para ~210-220 ms)
        self.assertLess(len(cleaned), int(sr * 0.25) * 2)
        self.assertGreater(len(cleaned), int(sr * 0.18) * 2)
        tail_samples = array.array("h")
        tail_samples.frombytes(cleaned[-20:])
        # Última amostra zerada pelo fade-out de 15 ms (sem click!)
        self.assertEqual(tail_samples[-1], 0)

        # Testa chamada HTTP da Interactions API mockada no formato REST real (steps[].content[])
        wav_payload = encode_pcm16_to_wav(speech.tobytes(), sample_rate=24000, channels=1)
        fake_resp_body = json.dumps(
            {
                "id": "int_123",
                "steps": [
                    {"type": "user_input", "content": [{"type": "text", "text": "Irelia, faz slow push com 900 de ouro."}]},
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "audio",
                                "mime_type": "audio/wav",
                                "data": base64.b64encode(wav_payload).decode("ascii"),
                            }
                        ],
                    },
                ],
            }
        ).encode("utf-8")

        captured_req: dict[str, object] = {}

        class _FakeHTTPResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self) -> bytes:
                return fake_resp_body

        def _fake_urlopen(req, timeout=10.0):
            captured_req["url"] = req.full_url
            captured_req["headers"] = dict(req.header_items())
            captured_req["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHTTPResp()

        with mock.patch.object(urllib.request, "urlopen", side_effect=_fake_urlopen):
            res, err, status = synthesize_gemini_tts_audio(
                "Irelia, faz slow push com 900g.",
                api_key="AIzaFakeKey",
                model="gemini-3.8-flash-lite-tts",
                voice_name="Orus",
            )

        self.assertIsNone(err)
        self.assertEqual(status, 200)
        self.assertIsNotNone(res)
        assert res is not None
        pcm_out, rate_out, ch_out = res
        self.assertEqual((rate_out, ch_out), (24000, 1))
        self.assertGreater(len(pcm_out), 1000)
        self.assertIn("/v1beta/interactions", str(captured_req["url"]))
        body = captured_req["body"]
        assert isinstance(body, dict)
        self.assertEqual(body["model"], "gemini-3.8-flash-lite-tts")
        self.assertEqual(body["generation_config"]["speech_config"][0]["voice"], "Orus")
        content_item = body["input"][0]["content"][0]
        # Texto enviado mantém "slow push" natural e expande "900g" -> "900 de ouro"
        self.assertIn("slow push", content_item["text"])
        self.assertIn("900 de ouro", content_item["text"])
        self.assertEqual(content_item["annotations"][0]["type"], "speech_metadata")

    def test_encode_pcm16_wav_and_rms(self) -> None:
        pcm = array.array("h", [1000] * 1600).tobytes()
        self.assertAlmostEqual(compute_pcm16_rms(pcm), 1000.0, places=1)
        wav_bytes = encode_pcm16_wav(pcm, sample_rate=16000)
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getnframes(), 1600)

    def test_hands_free_vad_detects_speech_and_respects_suppression(self) -> None:
        emitted: list[bytes] = []
        suppressed = {"flag": False}
        vad = HandsFreeVADListener(
            on_utterance=lambda w: emitted.append(w),
            is_suppressed=lambda: suppressed["flag"],
            silence_s=0.4,
            energy_multiplier=2.5,
            min_threshold=250.0,
        )
        quiet = array.array("h", [40] * 1024).tobytes()
        loud = array.array("h", [2200] * 1024).tobytes()

        t = 0.0
        for _ in range(10):
            vad.feed_chunk(quiet, now=t)
            t += 0.064
        for _ in range(8):
            vad.feed_chunk(loud, now=t)
            t += 0.064
        wav_ret = None
        for _ in range(8):
            res = vad.feed_chunk(quiet, now=t)
            if res is not None:
                wav_ret = res
            t += 0.064

        self.assertIsNotNone(wav_ret)
        time.sleep(0.05)
        self.assertEqual(len(emitted), 1)

        suppressed["flag"] = True
        for _ in range(10):
            self.assertIsNone(vad.feed_chunk(loud, now=t))
            t += 0.064

    def test_window_focus_detection(self) -> None:
        self.assertTrue(is_lol_window_focused(title="League of Legends (TM) Client", require_focus=True))
        self.assertFalse(is_lol_window_focused(title="YouTube - League of Legends Highlights - Google Chrome", require_focus=True))
        self.assertFalse(is_lol_window_focused(title="Discord", require_focus=True))
        self.assertFalse(is_lol_window_focused(title="", require_focus=True))
        self.assertTrue(is_lol_window_focused(title="Google Chrome", require_focus=False))

    def test_load_config_v3_defaults_and_env_overrides(self) -> None:
        keys = (
            "GEMINI_API_KEY",
            "COACH_MODE",
            "LIVE_MODEL",
            "LIVE_FALLBACK_MODEL",
            "LIVE_VOICE_NAME",
            "LIVE_ENABLE_GOOGLE_SEARCH",
            "LIVE_ENABLE_TOOLS",
            "GEMINI_MODEL",
            "GEMINI_FALLBACK_MODELS",
            "TTS_ENGINE",
            "GEMINI_TTS_MODEL",
            "PTT_KEYS",
            "MINIMAP_SIDE",
            "HIGH_GOLD_THRESHOLD",
        )
        saved_env = {k: os.environ.pop(k, None) for k in keys}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                env_file = Path(tmp) / ".env"
                env_file.write_text(
                    "GEMINI_API_KEY=AIzaTest123\n"
                    "MINIMAP_SIDE=left\n"
                    "HIGH_GOLD_THRESHOLD=1450\n",
                    encoding="utf-8",
                )
                cfg = load_config(env_file)
                self.assertTrue(cfg.has_valid_api_key)
                self.assertEqual(cfg.coach_mode, "live")
                self.assertEqual(cfg.live_model, "gemini-live-1")
                self.assertEqual(cfg.live_fallback_model, "gemini-4-live")
                self.assertEqual(cfg.live_voice_name, "Orus")
                self.assertTrue(cfg.live_enable_google_search)
                self.assertTrue(cfg.live_enable_tools)
                self.assertEqual(cfg.gemini_model, "gemini-helium")
                self.assertEqual(cfg.gemini_fallback_models, ("gemini-3.8-flash", "gemini-3.5-flash-lite"))
                self.assertEqual(cfg.tts_engine, "auto")
                self.assertEqual(cfg.gemini_tts_model, "gemini-3.8-flash-lite-tts")
                self.assertEqual(cfg.main_champion, "Irelia")
                self.assertEqual(cfg.backup_champions, ("Akali", "Ahri"))
                self.assertEqual(cfg.ptt_keys, ("MOUSE4", "F6"))
                self.assertNotIn("CAPSLOCK", cfg.ptt_keys)
                self.assertEqual(cfg.lane_max_width, 1280)
                self.assertEqual(cfg.minimap_side, "left")
                self.assertEqual(cfg.high_gold_threshold, 1450)
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
