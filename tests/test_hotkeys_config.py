"""Testes unitários de config/.env v3, hotkeys Win32, janela em foco, VAD mãos-livres e voz."""

from __future__ import annotations

import array
import io
import os
import tempfile
import time
import unittest
import wave
from pathlib import Path

from jarvis_coach.audio_in import HandsFreeVADListener, compute_pcm16_rms, encode_pcm16_wav
from jarvis_coach.config import load_config
from jarvis_coach.hotkeys import parse_vk_codes
from jarvis_coach.voice import sanitize_for_tts, scale_pcm16
from jarvis_coach.window_focus import is_lol_window_focused


class TestHotkeysVoiceAndConfig(unittest.TestCase):
    def test_parse_vk_codes(self) -> None:
        self.assertEqual(parse_vk_codes(("MOUSE4", "F6")), (0x05, 0x75))
        self.assertEqual(parse_vk_codes(("mouse5", "F7", "F8", "F9")), (0x06, 0x76, 0x77, 0x78))
        self.assertEqual(parse_vk_codes(("XBUTTON1", "MOUSE4")), (0x05,))  # sem duplicatas

    def test_sanitize_for_tts_and_scale_pcm16(self) -> None:
        raw = "**Empurra a wave!** Você tem 1.400g e 35% HP, usa TP no dragão em 45s."
        clean = sanitize_for_tts(raw)
        self.assertNotIn("*", clean)
        self.assertIn("1400 de ouro", clean)
        self.assertIn("vida", clean)
        self.assertIn("teleporte", clean)
        self.assertIn("45 segundos", clean)

        pcm = array.array("h", [10000, -10000, 2000]).tobytes()
        half = array.array("h")
        half.frombytes(scale_pcm16(pcm, 0.5))
        self.assertEqual(list(half), [5000, -5000, 1000])
        self.assertEqual(scale_pcm16(pcm, 0.0), b"\x00" * len(pcm))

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
        # 10 blocos de ruído de fundo para calibrar
        for _ in range(10):
            vad.feed_chunk(quiet, now=t)
            t += 0.064
        # 8 blocos de fala (~0.51s)
        for _ in range(8):
            vad.feed_chunk(loud, now=t)
            t += 0.064
        # Silêncio >= 0.4s encerra a fala e emite WAV
        wav_ret = None
        for _ in range(8):
            res = vad.feed_chunk(quiet, now=t)
            if res is not None:
                wav_ret = res
            t += 0.064

        self.assertIsNotNone(wav_ret)
        time.sleep(0.05)
        self.assertEqual(len(emitted), 1)

        # Anti-eco: suprimido enquanto Jarvis fala não dispara nada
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
            "LIVE_ENABLE_GOOGLE_SEARCH",
            "LIVE_ENABLE_TOOLS",
            "GEMINI_MODEL",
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
                self.assertTrue(cfg.live_enable_google_search)
                self.assertTrue(cfg.live_enable_tools)
                self.assertEqual(cfg.gemini_model, "gemini-helium")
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
