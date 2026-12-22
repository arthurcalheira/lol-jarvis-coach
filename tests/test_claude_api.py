"""Claude no estrategista: pago, opcional, e nunca pode atrapalhar a partida."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from jarvis_coach.brain import GeminiBrain
from jarvis_coach.claude_api import ClaudeClient, ClaudeError, cost_usd
from jarvis_coach.config import Config, load_config
from jarvis_coach.screen import ScreenCapture
from jarvis_coach.strategist import StrategicPlan

KEY = "sk-ant-chave-de-mentira"
LINE = "Sem o Lee Sin eles não disputam nada: chama a Jinx e leva o bot."
PLAN = {"leitura": "Jinx carrega.", "plano": "Jogar no bot.", "calls": [{"quando": "JUNGLER_INIMIGO_MORTO", "fala": LINE}]}


def _reply(stop: str = "end_turn", out: int = 1000, model: str = "claude-opus-5-6") -> bytes:
    content = [{"type": "thinking", "thinking": ""}, {"type": "text", "text": json.dumps(PLAN)}]
    usage = {"input_tokens": 3000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 2000, "output_tokens": out}
    return json.dumps({"model": model, "content": content, "stop_reason": stop, "usage": usage}).encode()


class _Server:
    def __init__(self, *answers: object) -> None:
        self.answers = list(answers)
        self.requests: list = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)


def _http_error(code: int, kind: str) -> urllib.error.HTTPError:
    body = json.dumps({"type": "error", "error": {"type": kind, "message": "x"}}).encode()
    return urllib.error.HTTPError("https://api.anthropic.com", code, "x", {}, io.BytesIO(body))


class TestClaude(unittest.TestCase):
    def _brain(self, server: _Server, key: str = KEY, **extra) -> tuple[GeminiBrain, list[str], list[str]]:
        logs: list[str] = []
        gemini: list[str] = []
        brain = GeminiBrain(Config(gemini_api_key="AIzaFake", claude_api_key=key, **extra), client=SimpleNamespace())
        brain.on_log = logs.append
        brain.claude._open = server
        brain._gemini_plan = lambda *_a: gemini.append("x") or StrategicPlan("gemini", "", [])  # type: ignore[method-assign]
        return brain, logs, gemini

    def test_off_without_key(self) -> None:
        for key in ("", "COLE_SUA_CHAVE_AQUI"):
            server = _Server(_reply())
            brain, _, gemini = self._brain(server, key=key)
            self.assertEqual(brain.strategic_plan("ctx").reading, "gemini")
            self.assertEqual((server.requests, gemini), ([], ["x"]))

    def test_key_from_another_program_is_never_used(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": KEY, "CLAUDE_API_KEY": KEY, "CLAUDE_EFFORT": "max"}, clear=True):
            config = load_config(Path(tmp) / ".env")
            self.assertEqual((config.claude_api_key, config.claude_effort), ("", "medium"))

    def test_model_can_be_chosen_by_nickname(self) -> None:
        for value, expected in (("", "claude-opus-5-6"), ("Sonnet", "claude-sonnet-5-6"), ("claude-opus-5-5", "claude-opus-5-5")):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"JARVIS_CLAUDE_MODEL": value}, clear=True):
                self.assertEqual(load_config(Path(tmp) / ".env").claude_model, expected)

    def test_request_and_answer(self) -> None:
        server = _Server(_reply())
        brain, logs, gemini = self._brain(server)
        capture = ScreenCapture(lane_jpeg=b"tela", minimap_jpeg=b"mapa", src_width=1, src_height=1)
        plan = brain.strategic_plan("CONTEXTO", capture)
        self.assertEqual([c.text for c in plan.calls], [LINE])
        self.assertEqual(gemini, [])
        request = server.requests[0]
        self.assertEqual(request.get_header("X-api-key"), KEY)
        body = json.loads(request.data)
        self.assertEqual([b["type"] for b in body["messages"][0]["content"]], ["image", "image", "text"])
        self.assertIn("CONTEXTO", body["messages"][0]["content"][-1]["text"])
        self.assertIn("COMO PENSAR O MACRO", body["system"][0]["text"])
        self.assertNotIn("CONTEXTO", body["system"][0]["text"])  # o que muda fica fora do cache
        for forbidden in ("temperature", "top_p", "thinking", "tool_choice"):
            self.assertNotIn(forbidden, body)
        self.assertNotIn(KEY, " ".join(logs))
        self.assertGreater(brain.claude.spent_usd, 0)

    def test_failures_go_to_gemini_in_the_same_turn(self) -> None:
        for answer in (_http_error(529, "overloaded_error"), TimeoutError(), urllib.error.URLError("sem rede"), _reply("max_tokens"), b"<html>"):
            brain, logs, gemini = self._brain(_Server(answer))
            self.assertEqual(brain.strategic_plan("ctx").reading, "gemini", answer)
            self.assertTrue(any("O Gemini faz esta análise" in line for line in logs), logs)
            self.assertTrue(brain.claude.available())  # passageiro: tenta de novo na próxima
        brain, _, gemini = self._brain(_Server(TimeoutError()))
        self.assertIsNone(brain.strategic_plan("ctx", only_claude=True))
        self.assertEqual(gemini, [])

    def test_bad_key_stops_until_next_match(self) -> None:
        server = _Server(_http_error(401, "authentication_error"))
        brain, logs, _ = self._brain(server)
        for _i in range(3):
            brain.strategic_plan("ctx")
        self.assertEqual(len(server.requests), 1)
        self.assertIn("chave inválida", logs[0])
        brain.reset_match_memory()
        self.assertTrue(brain.claude.available())

    def test_spending_never_passes_the_match_limit(self) -> None:
        for answer in (_reply(out=8000), TimeoutError()):
            server = _Server(answer)
            brain, logs, _ = self._brain(server, claude_max_usd_per_match=1.0)
            for _i in range(40):
                brain.strategic_plan("ctx")
            self.assertGreater(len(server.requests), 2)
            self.assertLessEqual(brain.claude.spent_usd, 1.0)
            self.assertEqual(sum("pausado até a próxima partida" in line for line in logs), 1)

    def test_cost(self) -> None:
        usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
        self.assertEqual(cost_usd("claude-opus-5-6", usage), 24.0)
        self.assertEqual(cost_usd("modelo-novo", usage), 60.0)

    def test_strange_key_does_not_crash(self) -> None:
        client = ClaudeClient("chave\ncom quebra", "claude-opus-5-6")
        with mock.patch("http.client.HTTPSConnection.connect"), self.assertRaises(ClaudeError):
            client.ask_json("s", "p", {}, [])


if __name__ == "__main__":
    unittest.main()
