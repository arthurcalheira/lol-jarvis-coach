"""Testes unitários de config/.env, hotkeys Win32, sanitizer PT-BR e WAV PCM16."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
import wave
from pathlib import Path

from jarvis_coach.audio_in import encode_pcm16_wav
from jarvis_coach.config import load_config
from jarvis_coach.hotkeys import parse_vk_codes
from jarvis_coach.voice import sanitize_for_tts


class TestHotkeysVoiceAndConfig(unittest.TestCase):
    def test_parse_vk_codes(self) -> None:
        self.assertEqual(parse_vk_codes(("MOUSE4", "CAPSLOCK")), (0x05, 0x14))
        self.assertEqual(parse_vk_codes(("mouse5", "F8", "F9")), (0x06, 0x77, 0x78))
        self.assertEqual(parse_vk_codes(("XBUTTON1", "MOUSE4")), (0x05,))  # sem duplicatas

    def test_sanitize_for_tts(self) -> None:
        raw = "**Empurra a wave!** Você tem 1.400g e 35% HP, usa TP no dragão em 45s."
        clean = sanitize_for_tts(raw)
        self.assertNotIn("*", clean)
        self.assertIn("1400 de ouro", clean)
        self.assertIn("vida", clean)
        self.assertIn("teleporte", clean)
        self.assertIn("45 segundos", clean)

    def test_encode_pcm16_wav(self) -> None:
        pcm = b"\x00\x00" * 1600  # 0.1s a 16 kHz mono int16
        wav_bytes = encode_pcm16_wav(pcm, sample_rate=16000)
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getnframes(), 1600)

    def test_load_config_from_env_file(self) -> None:
        saved_env = {k: os.environ.pop(k, None) for k in ("GEMINI_API_KEY", "GEMINI_MODEL", "MINIMAP_SIDE", "HIGH_GOLD_THRESHOLD")}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                env_file = Path(tmp) / ".env"
                env_file.write_text(
                    "GEMINI_API_KEY=AIzaTest123\n"
                    "GEMINI_MODEL=gemini-helium\n"
                    "MINIMAP_SIDE=left\n"
                    "HIGH_GOLD_THRESHOLD=1450\n",
                    encoding="utf-8",
                )
                cfg = load_config(env_file)
                self.assertTrue(cfg.has_valid_api_key)
                self.assertEqual(cfg.gemini_model, "gemini-helium")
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
