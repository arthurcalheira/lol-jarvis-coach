"""Testes unitários do GeminiLiveSession (gemini-live-1 GA, tools, Google Search, barge-in e fallback)."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
import types as pytypes
import unittest
from types import SimpleNamespace
from unittest import mock

from jarvis_coach.audio_in import encode_pcm16_wav
from jarvis_coach.config import Config
from jarvis_coach.live_brain import GeminiLiveSession, _go_away_margin_s, build_live_connect_config, extract_wav_pcm
from jarvis_coach.screen import ScreenCapture


def _ensure_fake_live_types() -> None:
    google_mod = sys.modules.setdefault("google", pytypes.ModuleType("google"))
    genai_mod = sys.modules.setdefault("google.genai", pytypes.ModuleType("google.genai"))
    types_mod = sys.modules.setdefault("google.genai.types", pytypes.ModuleType("google.genai.types"))

    class _Box:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            for k, v in kwargs.items():
                setattr(self, k, v)

    class _Part(_Box):
        @classmethod
        def from_text(cls, text: str):
            return cls(text=text)

        @classmethod
        def from_bytes(cls, data: bytes, mime_type: str):
            return cls(data=data, mime_type=mime_type)

    for name in (
        "PrebuiltVoiceConfig",
        "VoiceConfig",
        "SpeechConfig",
        "AudioTranscriptionConfig",
        "SlidingWindow",
        "ContextWindowCompressionConfig",
        "SessionResumptionConfig",
        "ThinkingConfig",
        "LiveConnectConfig",
        "Blob",
        "Content",
        "FunctionResponse",
    ):
        if not hasattr(types_mod, name):
            setattr(types_mod, name, type(name, (_Box,), {}))

    if not hasattr(types_mod, "Part"):
        types_mod.Part = _Part  # type: ignore[attr-defined]

    genai_mod.types = types_mod  # type: ignore[attr-defined]
    google_mod.genai = genai_mod  # type: ignore[attr-defined]


class _FakePCMPlayer:
    def __init__(self) -> None:
        self.pushed: list[bytes] = []
        self.cleared = 0
        self.closed = False

    @property
    def is_playing(self) -> bool:
        return False

    def push_pcm(self, data: bytes) -> None:
        self.pushed.append(data)

    def clear(self) -> None:
        self.cleared += 1

    def close(self) -> None:
        self.closed = True


class _FakeAsyncSession:
    def __init__(self, incoming_batches: list[list[object]]) -> None:
        self.incoming_batches = list(incoming_batches)
        self.realtime_inputs: list[dict] = []
        self.client_contents: list[dict] = []
        self.tool_responses: list[list] = []

    async def send_realtime_input(self, **kwargs) -> None:
        self.realtime_inputs.append(kwargs)

    async def send_client_content(self, **kwargs) -> None:
        self.client_contents.append(kwargs)

    async def send_tool_response(self, function_responses) -> None:
        self.tool_responses.append(list(function_responses))

    async def receive(self):
        if self.incoming_batches:
            batch = self.incoming_batches.pop(0)
            for msg in batch:
                await asyncio.sleep(0.01)
                yield msg
        else:
            await asyncio.sleep(0.05)


class _FakeConnectCM:
    def __init__(self, session_or_exc):
        self._obj = session_or_exc

    async def __aenter__(self):
        if isinstance(self._obj, Exception):
            raise self._obj
        return self._obj

    async def __aexit__(self, exc_type, exc, tb):
        return False


class TestLiveBrain(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_fake_live_types()

    def test_build_live_connect_config_rules_across_models(self) -> None:
        cfg = Config(gemini_api_key="AIzaFake")
        self.assertEqual(cfg.live_voice_name, "Orus")

        # 1. gemini-live-1: thinking_level=MINIMAL + custom_vocabulary LoL BR + Google Search + tools
        c1 = build_live_connect_config(cfg, "gemini-live-1", resumption_handle="hdl-1")
        self.assertEqual(getattr(c1.kwargs["thinking_config"], "thinking_level", None), "MINIMAL")
        self.assertEqual(getattr(c1.kwargs["session_resumption"], "handle", None), "hdl-1")
        self.assertIn("context_window_compression", c1.kwargs)
        vocab = c1.kwargs["input_audio_transcription"].kwargs.get("custom_vocabulary", [])
        self.assertIn("Irelia", vocab)
        self.assertIn("slow push", vocab)
        self.assertIn("BORK", vocab)
        tools = c1.kwargs["tools"]
        self.assertTrue(any("google_search" in t for t in tools))
        self.assertTrue(any("function_declarations" in t for t in tools))

        # 2. gemini-3.8-live: NUNCA deve enviar thinking_level, google_search nem custom_vocabulary
        c38 = build_live_connect_config(cfg, "gemini-3.8-live")
        self.assertNotIn("thinking_config", c38.kwargs)
        self.assertNotIn("custom_vocabulary", c38.kwargs["input_audio_transcription"].kwargs)
        tools38 = c38.kwargs.get("tools", [])
        self.assertFalse(any("google_search" in t for t in tools38))

    def test_extract_wav_pcm(self) -> None:
        raw = b"\x01\x02" * 400
        wav = encode_pcm16_wav(raw, sample_rate=16000)
        pcm, rate = extract_wav_pcm(wav)
        self.assertEqual(rate, 16000)
        self.assertEqual(pcm, raw)

    def test_live_session_audio_barge_in_tool_calls_and_frame_separation(self) -> None:
        cap_for_tool = ScreenCapture(lane_jpeg=b"tool_lane", minimap_jpeg=b"tool_mini", src_width=1280, src_height=720)
        incoming = [
            [
                # 1. Server pede tool call `olhar_tela_agora`
                SimpleNamespace(
                    tool_call=SimpleNamespace(
                        function_calls=[SimpleNamespace(name="olhar_tela_agora", id="call-1", args={})]
                    )
                ),
                # 2. Server envia áudio + transcrição + resumption handle
                SimpleNamespace(
                    session_resumption_update=SimpleNamespace(resumable=True, new_handle="res-abc"),
                    server_content=SimpleNamespace(
                        interrupted=False,
                        model_turn=SimpleNamespace(
                            parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"\x10\x20" * 50))]
                        ),
                        input_transcription=SimpleNamespace(text="puxo ou congelo"),
                        output_transcription=SimpleNamespace(text="Empurra a wave agora."),
                        turn_complete=True,
                    ),
                ),
                # 3. Server sinaliza barge-in interrupted
                SimpleNamespace(
                    server_content=SimpleNamespace(interrupted=True, turn_complete=False)
                ),
            ]
        ]
        fake_session = _FakeAsyncSession(incoming)
        connect_calls: list[dict] = []

        def _connect(model, config):
            connect_calls.append({"model": model, "config": config})
            return _FakeConnectCM(fake_session)

        fake_client = SimpleNamespace(aio=SimpleNamespace(live=SimpleNamespace(connect=_connect)))
        fake_player = _FakePCMPlayer()
        transcripts: list[str] = []
        user_transcripts: list[str] = []

        session = GeminiLiveSession(
            config=Config(gemini_api_key="AIzaFake"),
            on_transcript=transcripts.append,
            on_user_transcript=user_transcripts.append,
            tool_handlers={"olhar_tela_agora": lambda _args: ("Frame enviado.", cap_for_tool)},
            client=fake_client,
            pcm_player=fake_player,  # type: ignore[arg-type]
        )
        try:
            self.assertTrue(session.start(connect_timeout_s=3.0))
            # send_realtime_frame NÃO deve chamar send_client_content (seguro durante áudio PTT)
            session.send_realtime_frame(cap_for_tool)
            session.sync_idle_context("Telemetria silenciosa")
            time.sleep(0.25)

            self.assertEqual(connect_calls[0]["model"], "gemini-live-1")
            self.assertGreaterEqual(len(fake_player.pushed), 1)
            self.assertGreaterEqual(fake_player.cleared, 1)
            self.assertEqual(transcripts, ["Empurra a wave agora."])
            self.assertEqual(user_transcripts, ["puxo ou congelo"])
            self.assertEqual(session._resumption_handle, "res-abc")
            # Tool call respondeu e enviou os 2 frames do tool
            self.assertEqual(len(fake_session.tool_responses), 1)
            self.assertEqual(fake_session.tool_responses[0][0].kwargs["name"], "olhar_tela_agora")
            self.assertEqual(len(fake_session.client_contents), 1)
            self.assertGreaterEqual(len(fake_session.realtime_inputs), 4)
        finally:
            session.close()
        self.assertTrue(fake_player.closed)

    def test_progressive_fallback_on_1007_and_1008(self) -> None:
        fake_session = _FakeAsyncSession([])
        attempts: list[str] = []

        def _connect(model, config):
            attempts.append(model)
            # 1ª tentativa (live-1 com search) falha 1007 -> desliga search
            if len(attempts) == 1:
                return _FakeConnectCM(RuntimeError("1007 Invalid argument: google_search"))
            # 2ª tentativa (live-1 sem search) falha 1008 -> cai para gemini-4-live!
            if len(attempts) == 2:
                return _FakeConnectCM(RuntimeError("1008 model not found"))
            return _FakeConnectCM(fake_session)

        fake_client = SimpleNamespace(aio=SimpleNamespace(live=SimpleNamespace(connect=_connect)))
        session = GeminiLiveSession(
            config=Config(gemini_api_key="AIzaFake", live_model="gemini-live-1", live_fallback_model="gemini-4-live"),
            client=fake_client,
            pcm_player=_FakePCMPlayer(),  # type: ignore[arg-type]
        )
        try:
            self.assertTrue(session.start(connect_timeout_s=3.0))
            self.assertEqual(session.active_model, "gemini-4-live")
            self.assertEqual(attempts, ["gemini-live-1", "gemini-live-1", "gemini-4-live"])
        finally:
            session.close()


    def test_inactivity_1008_enters_standby_and_wakes_on_demand_same_model(self) -> None:
        class _IdleClosingSession(_FakeAsyncSession):
            async def receive(self):
                await asyncio.sleep(0.03)
                raise RuntimeError("1008 None. Session closed due to client inactivity.")
                yield  # pragma: no cover

        first_session = _IdleClosingSession([])
        second_session = _FakeAsyncSession([])
        models_connected: list[str] = []

        def _connect(model, config):
            models_connected.append(model)
            if len(models_connected) == 1:
                return _FakeConnectCM(first_session)
            return _FakeConnectCM(second_session)

        fake_client = SimpleNamespace(aio=SimpleNamespace(live=SimpleNamespace(connect=_connect)))
        session = GeminiLiveSession(
            config=Config(gemini_api_key="AIzaFake", live_model="gemini-live-1", live_fallback_model="gemini-4-live"),
            client=fake_client,
            pcm_player=_FakePCMPlayer(),  # type: ignore[arg-type]
        )
        try:
            self.assertTrue(session.start(connect_timeout_s=3.0))
            # Aguarda o timeout 1008 de ociosidade colocar em standby (sem reconectar em loop!)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not session.is_standby:
                time.sleep(0.02)
            self.assertTrue(session.is_standby)
            self.assertTrue(session.is_connected)
            self.assertEqual(models_connected, ["gemini-live-1"])

            # Ao enviar uma pergunta/fala, acorda automaticamente no MESMO gemini-live-1 (nunca cai para gemini-4-live!)
            self.assertTrue(session.prompt_speech("Puxo ou congelo essa wave?"))
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not second_session.realtime_inputs:
                time.sleep(0.02)

            self.assertEqual(models_connected, ["gemini-live-1", "gemini-live-1"])
            self.assertEqual(session.active_model, "gemini-live-1")
            self.assertFalse(session.is_standby)
            self.assertTrue(any(inp.get("text") == "Puxo ou congelo essa wave?" for inp in second_session.realtime_inputs))
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Memória ao reconectar, corte de fala e mensagens vencidas
    # ------------------------------------------------------------------
    @staticmethod
    def _audio_msg(data: bytes, text: str = "", done: bool = False):
        return SimpleNamespace(
            server_content=SimpleNamespace(
                interrupted=False,
                model_turn=SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(data=data))]) if data else None,
                input_transcription=None,
                output_transcription=SimpleNamespace(text=text) if text else None,
                turn_complete=done,
            )
        )

    def _session(self, connections: list, **kwargs) -> GeminiLiveSession:
        """`connections`: sessões (ou exceções) devolvidas a cada conexão, a última se repete."""
        self.attempts = 0

        def _connect(model, config):
            obj = connections[min(self.attempts, len(connections) - 1)]
            self.attempts += 1
            return _FakeConnectCM(obj)

        session = GeminiLiveSession(
            config=Config(gemini_api_key="AIzaFake"),
            client=SimpleNamespace(aio=SimpleNamespace(live=SimpleNamespace(connect=_connect))),
            pcm_player=_FakePCMPlayer(),  # type: ignore[arg-type]
            **kwargs,
        )
        self.addCleanup(session.close)
        return session

    def _wait(self, condition, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(condition())

    def test_fresh_connection_gets_match_memory_before_the_question(self) -> None:
        order: list[str] = []

        class _Ordered(_FakeAsyncSession):
            async def send_client_content(self, **kwargs) -> None:
                order.append(kwargs["turns"].parts[0].text)

            async def send_realtime_input(self, **kwargs) -> None:
                order.append(kwargs.get("text", "?"))

            async def receive(self):
                await asyncio.sleep(0.02)
                yield SimpleNamespace(server_content=None)

        # Outros arquivos de teste também trocam este módulo; aqui interessa ler o texto enviado
        part = SimpleNamespace(from_text=lambda text: SimpleNamespace(text=text))
        patcher = mock.patch.object(sys.modules["google.genai.types"], "Part", part)
        patcher.start()
        self.addCleanup(patcher.stop)
        memory = {"text": ""}
        second = _Ordered([])
        session = self._session([_Ordered([]), second], context_provider=lambda: memory["text"])
        self.assertTrue(session.start(connect_timeout_s=3.0))
        self.assertEqual(order, [])  # fora de partida não há o que lembrar
        memory["text"] = "Você MORREU para Yasuo"
        self.assertTrue(session.start_fresh())
        self._wait(lambda: self.attempts == 2 and session.is_connected)
        session.prompt_speech("quantas vezes eu morri?")
        self._wait(lambda: len(order) == 2)
        self.assertEqual(order, ["Você MORREU para Yasuo", "quantas vezes eu morri?"])

    def test_resumed_connection_is_not_reseeded(self) -> None:
        session = self._session([_FakeAsyncSession([])], context_provider=lambda: "resumo")
        session._resumption_handle = "res-1"
        self.assertFalse(session._restore_context())
        session._resumption_handle = None
        self.assertTrue(session._restore_context())

    def test_rejected_memory_does_not_disable_tools_or_loop(self) -> None:
        class _Rejects(_FakeAsyncSession):
            async def receive(self):
                await asyncio.sleep(0.03)
                raise RuntimeError("1007 Request contains an invalid argument.")
                yield  # pragma: no cover

        good = _FakeAsyncSession([])
        status: list[str] = []
        session = self._session(
            [_Rejects([]), good], context_provider=lambda: "resumo", on_status=status.append,
            tool_handlers={"consultar_minimapa": lambda _a: "ok"},
        )
        self.assertTrue(session.start(connect_timeout_s=3.0))
        self._wait(lambda: self.attempts >= 2 and sum("conectado" in m for m in status) == 2)
        self.assertEqual(good.client_contents, [])
        self.assertIn("tools", status[-1])

    def test_connection_that_always_drops_gives_up_instead_of_looping(self) -> None:
        class _Drops(_FakeAsyncSession):
            async def receive(self):
                raise RuntimeError("1011 internal error")
                yield  # pragma: no cover

        session = self._session([_Drops([])])
        real_sleep = asyncio.sleep
        with mock.patch("jarvis_coach.live_brain.asyncio.sleep", lambda s: real_sleep(min(s, 0.01))):
            session.start(connect_timeout_s=3.0)
            self._wait(lambda: session.fatal_error is not None)
        self.assertFalse(session.is_connected)
        self.assertLessEqual(self.attempts, 5)

    def test_interrupt_discards_rest_of_old_answer_but_not_the_new_one(self) -> None:
        gate = threading.Event()
        heard: list[str] = []
        msg = self._audio_msg

        class _Session(_FakeAsyncSession):
            async def receive(self):
                yield msg(b"v1", "velha")
                while not gate.is_set():
                    await asyncio.sleep(0.005)
                yield msg(b"v2", " resto")
                yield msg(b"", done=True)
                yield msg(b"n1", "nova")
                yield msg(b"", done=True)
                await asyncio.sleep(5)

        session = self._session([_Session([])], on_transcript=heard.append)
        self.assertTrue(session.start(connect_timeout_s=3.0))
        player = session.pcm_player
        self._wait(lambda: player.pushed == [b"v1"])
        self.assertTrue(session.is_busy)
        session.interrupt()
        self.assertFalse(session.is_busy)
        session.end_audio_turn()
        self.assertTrue(session.is_answering_player)
        gate.set()
        self._wait(lambda: len(heard) == 2)
        self.assertEqual(player.pushed, [b"v1", b"n1"])
        self.assertEqual(heard, ["velha", "nova"])
        self.assertFalse(session.is_busy)

    def test_renewal_waits_for_the_conversation_to_finish(self) -> None:
        class _GoAway(_FakeAsyncSession):
            async def receive(self):
                yield SimpleNamespace(go_away=SimpleNamespace(time_left="20s"), server_content=None)
                await asyncio.sleep(5)

        first = _GoAway([])
        session = self._session([first, _FakeAsyncSession([])])
        self.assertTrue(session.start(connect_timeout_s=3.0))
        session._last_audio_chunk_ts = time.monotonic() + 0.3  # jogador falando
        time.sleep(0.6)
        self.assertEqual((self.attempts, session.drops), (1, 0))
        self._wait(lambda: self.attempts == 2 and session.is_connected)
        self.assertEqual(session.drops, 1)

    def test_go_away_margin(self) -> None:
        self.assertEqual(_go_away_margin_s(SimpleNamespace(time_left="12.5s")), 10.5)
        self.assertEqual(_go_away_margin_s(SimpleNamespace(time_left="1s")), 0.5)
        self.assertEqual(_go_away_margin_s(SimpleNamespace(time_left=None)), 3.0)

    def test_stale_prompt_is_not_spoken_late(self) -> None:
        fake = _FakeAsyncSession([])
        session = self._session([fake])
        session._pending_outbound.append(("prompt", ("Dragão em 30s", None), time.monotonic() - 20))
        self.assertTrue(session.start(connect_timeout_s=3.0))
        session.prompt_speech("Barão agora")
        self._wait(lambda: bool(fake.realtime_inputs))
        self.assertEqual([i.get("text") for i in fake.realtime_inputs], ["Barão agora"])

if __name__ == "__main__":
    unittest.main()
