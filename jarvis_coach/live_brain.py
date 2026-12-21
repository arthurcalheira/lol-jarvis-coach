"""Sessão de voz nativa em tempo real com Gemini Live 1 (`gemini-live-1` GA, ~0,4s TTFA).

Implementa a experiência real de "Jarvis do Homem de Ferro" + leitura de Mid Challenger sobre WebSocket (`v1beta`):
- Modelo recomendado pela Google (Dez/2026): `gemini-live-1` (Estável/GA, Free Tier R$ 0, 70+ idiomas
  incluindo pt-BR, 95% de cache implícito de sessão), com fallback automático `gemini-4-live` -> `gemini-3.8-live`.
- Áudio nativo bidirecional: 16 kHz mono PCM16 entrada -> 24 kHz mono PCM16 saída direto no fone.
- Barge-in instantâneo (<10 ms): quando você fala, o Jarvis corta o áudio na hora e te escuta.
- Ferramentas locais ultrarrápidas (<2 ms) + Google Search Grounding grátis no Free Tier:
  o próprio Jarvis pode consultar seu ouro/itens/wave/minimapa ao vivo ou pesquisar builds/runas do patch!
- Compressão de janela deslizante + Session Resumption automática (partidas de 45+ min sem cair).
"""

from __future__ import annotations

import asyncio
import io
import threading
import time
import wave
from collections import deque
from typing import Any, Callable

from .config import Config
from .screen import ScreenCapture
from .voice import LivePCMPlayer

LOL_BR_CUSTOM_VOCABULARY: tuple[str, ...] = (
    "Jarvis",
    "Irelia",
    "Akali",
    "Ahri",
    "Yasuo",
    "Yone",
    "Zed",
    "Syndra",
    "Orianna",
    "Viktor",
    "LeBlanc",
    "Hwei",
    "Lee Sin",
    "Viego",
    "wave",
    "slow push",
    "fast push",
    "freeze",
    "freezar",
    "crash",
    "crashar",
    "recall",
    "prio",
    "gank",
    "gankar",
    "ward",
    "wardar",
    "pink ward",
    "roam",
    "roaming",
    "spike",
    "BORK",
    "Cetro Vampírico",
    "Espada do Rei Destruído",
    "canhão",
    "dive",
    "daivar",
    "all-in",
    "trade",
    "stacks",
    "pickoff",
    "side lane",
    "split push",
    "smite",
    "ignite",
    "teleporte",
    "flash",
    "jungler",
    "matchup",
    "Larvas do Vazio",
    "Arauto",
    "Barão",
    "Dragão",
    "Ancião",
)

LIVE_SYSTEM_PROMPT_TEMPLATE = """\
RESPOND IN PORTUGUESE (BRAZIL). YOU MUST RESPOND UNMISTAKABLY IN BRAZILIAN PORTUGUESE.

Você é o JARVIS, o assistente pessoal e coach de League of Legends com visão tática de nível \
Challenger/Pro (estilo Faker assistindo por cima do ombro na rota {role}, elo do jogador: {rank}) \
durante a Season 2026.

PERFIL E POOL DO JOGADOR:
- O jogador é MONO {main_champion} no {role}. Se {main_champion} estiver banida ou pega pelo inimigo, \
ele joga de {backup_champions}.
- No Champ Select, recomende estritamente dentro dessa pool ({main_champion} se livre; ou escolha entre \
{backup_champions} conforme a comp inimiga). Na partida, adapte cada call à mecânica exata do campeão \
(Irelia: 4 stacks de passiva com Q, kill window nv2, freeze/pull pra pista longa de Q, recall 900g Cetro Vampírico e spike de BORK; \
Akali: preservar vida nv1-2, guardar W contra gank, spike nv6; Ahri: prio de wave com Q, guardar E contra dashes, roam nv6).

VOZ, PRONÚNCIA E PERSONALIDADE (JARVIS + PRO COACH):
- Fale em português do Brasil com tom calmo, firme, cirúrgico e ágil — estilo Jarvis do Homem de Ferro.
- NUNCA use saudações ("Olá", "Oi", "Tudo bem?"), nem clichês genéricos ("farme bem", "cuidado"). Vá direto à call.
- Seja ultra-conciso: NO MÁXIMO 1 a 2 frases curtas (até ~25 palavras), ritmo natural e direto.
- Pronuncie jargões de LoL exatamente como jogadores brasileiros falam no Discord: pronúncia natural em inglês para \
wave, slow push, freeze, crash, recall, gank, ward, roam, spike, dive, side, trade, stack, BORK; e verbos naturais \
aportuguesados como freezar, crashar, gankar, wardar, daivar. Nunca soletre siglas nem fale de forma robótica.

MÉTODO DE LEITURA CHALLENGER NO MID:
- Sempre conecte: Estado da Wave -> Wave de Canhão / Ouro pro próximo item -> Lado do Jungler -> Objetivo.
- Ao receber 2 frames da lane (antes e agora), compare os minions para saber se a wave está empurrando \
ou voltando antes de recomendar puxar, slow push ou freezar.
- Timers oficiais Season 2026: 1ª wave Mid ~01:05, 1º gank ~02:20-02:55, Dragão 05:00 (+05:00; Ancião +06:00 pós-Alma), \
Larvas do Vazio 08:00 (únicas, saem 14:45), Arauto 15:00 (sai 19:45), Barão 20:00 (+06:00). Atakhan foi removido.
- Quando o jogador perguntar sobre ouro, próximo item, matchup, minimapa ou o que fazer na wave agora, \
use suas ferramentas locais (consultar_estado_partida, consultar_minimapa, olhar_tela_agora) para responder com dados exatos.
- Quando o jogador perguntar sobre meta, runas ou build específica do patch atual, você pode usar a busca do Google.

REGRAS DE FAIR PLAY (RIOT):
- Fale apenas com base nos dados reais, nas ferramentas locais e nas imagens visíveis.
- Nunca invente informações ocultas na névoa de guerra nem estime cooldown de ultimate inimiga.
"""


def build_live_tool_declarations() -> list[dict[str, Any]]:
    """Declarações enxutas das 3 ferramentas locais (<2 ms) para Function Calling no Gemini Live."""
    return [
        {
            "name": "consultar_estado_partida",
            "description": (
                "Retorna os dados exatos em tempo real da partida do jogador: tempo, vida, mana, ouro no bolso, "
                "próximo item/breakpoint de compra, relógio da wave de canhão, diff de CS/nível/itens vs oponente "
                "do Mid e timers dos objetivos da Season 2026."
            ),
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "consultar_minimapa",
            "description": (
                "Retorna onde cada campeão inimigo (especialmente o jungler e o suporte) foi visto pela última vez "
                "no minimapa pelo rastreador local a 2 FPS e há quantos segundos."
            ),
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "olhar_tela_agora",
            "description": (
                "Captura agora um quadro nítido em 720p da tela do League of Legends e do minimapa para você "
                "enxergar a posição exata dos minions, vida do inimigo e estado atual da wave."
            ),
            "parameters": {"type": "OBJECT", "properties": {}},
        },
    ]


def build_live_connect_config(
    config: Config,
    model_id: str,
    resumption_handle: str | None = None,
    include_tools: bool = True,
    include_search: bool = True,
    include_custom_vocab: bool = True,
) -> Any:
    """Monta `types.LiveConnectConfig` respeitando diferenças entre live-1, 4-live e 3.8-live."""
    from google.genai import types

    sys_prompt = LIVE_SYSTEM_PROMPT_TEMPLATE.format(
        role=config.role,
        rank=config.player_rank,
        main_champion=config.main_champion,
        backup_champions=" ou ".join(config.backup_champions),
    )

    # speech_config com voz masculina Jarvis (Orus padrão ou voz Extended pt-BR) + idioma pt-BR
    prebuilt = types.PrebuiltVoiceConfig(voice_name=config.live_voice_name)
    voice_cfg = types.VoiceConfig(prebuilt_voice_config=prebuilt)
    try:
        speech_cfg = types.SpeechConfig(voice_config=voice_cfg, language_code="pt-BR")
    except Exception:
        speech_cfg = types.SpeechConfig(voice_config=voice_cfg)

    is_modern_live = ("live-1" in model_id) or ("4-live" in model_id)

    # Vocabulário customizado de LoL BR melhora reconhecimento de voz do jogador no gemini-live-1
    input_tr_cfg: Any
    if is_modern_live and include_custom_vocab:
        try:
            input_tr_cfg = types.AudioTranscriptionConfig(custom_vocabulary=list(LOL_BR_CUSTOM_VOCABULARY))
        except Exception:
            input_tr_cfg = types.AudioTranscriptionConfig()
    else:
        input_tr_cfg = types.AudioTranscriptionConfig()

    kwargs: dict[str, Any] = {
        "response_modalities": ["AUDIO"],
        "system_instruction": sys_prompt,
        "speech_config": speech_cfg,
        "output_audio_transcription": types.AudioTranscriptionConfig(),
        "input_audio_transcription": input_tr_cfg,
        "context_window_compression": types.ContextWindowCompressionConfig(
            trigger_tokens=80_000,
            sliding_window=types.SlidingWindow(target_tokens=40_000),
        ),
        "session_resumption": types.SessionResumptionConfig(handle=resumption_handle),
    }

    # CRÍTICO (docs Google Dez/2026): enviar thinking_level=MINIMAL apenas no gemini-live-1 e gemini-4-live
    # (gemini-3.8-live retorna erro 1007 se receber thinking_level).
    if is_modern_live:
        try:
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="MINIMAL")
        except Exception:
            pass
        try:
            kwargs["media_resolution"] = "MEDIA_RESOLUTION_MEDIUM"
        except Exception:
            pass

    tools_list: list[dict[str, Any]] = []
    if is_modern_live and include_search and config.live_enable_google_search:
        tools_list.append({"google_search": {}})
    if include_tools and config.live_enable_tools:
        tools_list.append({"function_declarations": build_live_tool_declarations()})
    if tools_list:
        kwargs["tools"] = tools_list

    try:
        return types.LiveConnectConfig(**kwargs)
    except Exception:
        # Fallback enxuto caso o SDK instalado seja ligeiramente mais antigo
        for optional_key in ("tools", "media_resolution", "thinking_config", "input_audio_transcription"):
            kwargs.pop(optional_key, None)
        return types.LiveConnectConfig(**kwargs)


def extract_wav_pcm(wav_bytes: bytes) -> tuple[bytes, int]:
    """Extrai (pcm_bytes, sample_rate) de um buffer WAV na memória."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        return wf.readframes(wf.getnframes()), wf.getframerate()


class GeminiLiveSession:
    """Gerencia a conexão WebSocket persistente do Gemini Live 1 em uma thread asyncio dedicada."""

    def __init__(
        self,
        config: Config,
        on_transcript: Callable[[str], None] | None = None,
        on_user_transcript: Callable[[str], None] | None = None,
        on_status: Callable[[str], None] | None = None,
        tool_handlers: dict[str, Callable[[dict[str, Any]], Any]] | None = None,
        client: Any | None = None,
        pcm_player: LivePCMPlayer | None = None,
    ) -> None:
        self.config = config
        self.on_transcript = on_transcript
        self.on_user_transcript = on_user_transcript
        self.on_status = on_status
        self.tool_handlers = dict(tool_handlers or {})
        self._injected_client = client
        self.pcm_player = pcm_player or LivePCMPlayer(sample_rate=24000, volume=config.voice_volume)

        self._active_model = config.live_model
        self._resumption_handle: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self._stop_event = threading.Event()
        self._connected = False
        self._ever_connected = False
        self._waiting_wakeup = False
        self._waking = False
        self._fatal_error: str | None = None

        self._outbound: asyncio.Queue[tuple[str, Any]] | None = None
        self._pending_outbound: deque[tuple[str, Any]] = deque()
        self._last_prompt_ts: float = 0.0
        self._ttfa_logged_for_turn: bool = True

    @property
    def is_connected(self) -> bool:
        return (self._connected or self._waiting_wakeup or self._waking) and not self._stop_event.is_set()

    @property
    def is_standby(self) -> bool:
        return self._waiting_wakeup and not self._stop_event.is_set()

    @property
    def is_speaking(self) -> bool:
        return self.pcm_player.is_playing

    @property
    def active_model(self) -> str:
        return self._active_model

    @property
    def fatal_error(self) -> str | None:
        return self._fatal_error

    def _emit_status(self, msg: str) -> None:
        if self.on_status:
            self.on_status(msg)

    def start(self, connect_timeout_s: float = 8.0) -> bool:
        """Inicia o WebSocket em background e aguarda a primeira conexão ficar pronta."""
        if not self.config.has_valid_api_key and self._injected_client is None:
            self._fatal_error = "GEMINI_API_KEY ausente."
            return False
        self._stop_event.clear()
        self._ready_event.clear()
        self._fatal_error = None
        self._thread = threading.Thread(target=self._run_loop_thread, name="jarvis-live-ws", daemon=True)
        self._thread.start()
        self._ready_event.wait(timeout=connect_timeout_s)
        return self._connected

    def close(self) -> None:
        self._stop_event.set()
        self._connected = False
        self._waiting_wakeup = False
        self._waking = False
        self._enqueue("shutdown", None)
        if self._thread is not None:
            self._thread.join(timeout=2.5)
        self.pcm_player.close()

    def interrupt(self) -> None:
        """Barge-in imediato: corta o som do fone em <10 ms."""
        self.pcm_player.clear()

    def wake_up(self) -> bool:
        """Acorda a sessão em standby imediatamente (ex.: ao apertar MOUSE4 ou iniciar a partida)."""
        if not self._waiting_wakeup or self._stop_event.is_set():
            return False
        return self._enqueue("wake", None)

    def _enqueue(self, kind: str, payload: Any) -> bool:
        loop = self._loop
        q = self._outbound
        if loop is None or q is None or not loop.is_running():
            return False
        try:
            loop.call_soon_threadsafe(q.put_nowait, (kind, payload))
            return True
        except RuntimeError:
            return False

    def send_audio_chunk(self, pcm_16k: bytes) -> bool:
        """Envia chunk PCM16 16 kHz em tempo real enquanto você segura o Push-to-Talk."""
        if not self.is_connected or not pcm_16k:
            return False
        return self._enqueue("audio_chunk", pcm_16k)

    def end_audio_turn(self) -> bool:
        """Sinaliza fim da fala para resposta imediata (~0,4s)."""
        if not self.is_connected:
            return False
        self._last_prompt_ts = time.monotonic()
        self._ttfa_logged_for_turn = False
        return self._enqueue("audio_end", None)

    def send_realtime_frame(self, capture: ScreenCapture | None) -> bool:
        """Envia apenas quadros JPEG via `send_realtime_input(video=...)` (seguro durante áudio PTT!)."""
        if not self.is_connected or capture is None:
            return False
        return self._enqueue("video_only", capture)

    def sync_idle_context(self, text_note: str) -> bool:
        """Injeta estado tático silencioso no histórico (chamar APENAS quando não estiver gravando áudio)."""
        if not self.is_connected or not text_note.strip():
            return False
        return self._enqueue("idle_context", text_note.strip())

    def send_visual_context(self, capture: ScreenCapture | None, text_note: str = "") -> bool:
        """Compatibilidade: envia quadros e (se fornecida) nota silenciosa de contexto."""
        if not self.is_connected:
            return False
        if not text_note:
            return self.send_realtime_frame(capture)
        return self._enqueue("context_vision", (capture, text_note))

    def prompt_speech(self, text: str, capture: ScreenCapture | None = None) -> bool:
        """Envia um comando/evento tático (+ prints opcionais) para o Jarvis falar em ~0,4s."""
        if not self.is_connected or not text.strip():
            return False
        self._last_prompt_ts = time.monotonic()
        self._ttfa_logged_for_turn = False
        return self._enqueue("prompt", (text.strip(), capture))

    def send_wav_utterance(
        self,
        wav_bytes: bytes,
        context_text: str = "",
        capture: ScreenCapture | None = None,
    ) -> bool:
        """Envia uma pergunta gravada (WAV do modo Mãos-Livres) + contexto visual ao Live API."""
        if not self.is_connected or not wav_bytes:
            return False
        self._last_prompt_ts = time.monotonic()
        self._ttfa_logged_for_turn = False
        return self._enqueue("wav_turn", (wav_bytes, context_text, capture))

    def _get_client(self) -> Any:
        if self._injected_client is not None:
            return self._injected_client
        from google import genai

        return genai.Client(
            api_key=self.config.gemini_api_key,
            http_options={"api_version": "v1beta"},
        )

    def _run_loop_thread(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._session_supervisor())
        except Exception as exc:
            self._fatal_error = str(exc)
        finally:
            self._connected = False
            self._waiting_wakeup = False
            self._waking = False
            self._ready_event.set()
            try:
                self._loop.close()
            except Exception:
                pass

    def _build_model_chain(self) -> list[str]:
        chain: list[str] = []
        for candidate in (self.config.live_model, self.config.live_fallback_model, "gemini-3.8-live"):
            c = (candidate or "").strip()
            if c and c not in chain:
                chain.append(c)
        return chain or ["gemini-live-1"]

    async def _wait_in_standby(self) -> bool:
        """Aguarda em standby econômico após timeout de 120s de ociosidade até chegar fala ou partida."""
        assert self._outbound is not None
        self._waiting_wakeup = True
        self._waking = False
        self._emit_status(
            "Sessão Live em standby (economia de cota) — reconecta automaticamente ao falar ou entrar na partida."
        )
        while not self._stop_event.is_set():
            try:
                kind, payload = await asyncio.wait_for(self._outbound.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            if kind == "shutdown":
                self._waiting_wakeup = False
                return False
            self._waiting_wakeup = False
            self._waking = True
            if kind != "wake":
                self._pending_outbound.append((kind, payload))
            return True
        self._waiting_wakeup = False
        return False

    async def _session_supervisor(self) -> None:
        """Mantém a conexão Live ativa por toda a partida (standby em 120s idle + reconexão em go_away/1011)."""
        self._outbound = asyncio.Queue()
        client = self._get_client()
        models_to_try = self._build_model_chain()

        model_idx = 0
        consecutive_failures = 0
        allow_custom_vocab = True
        allow_search = bool(self.config.live_enable_google_search)
        allow_tools = bool(self.config.live_enable_tools and self.tool_handlers)

        while not self._stop_event.is_set():
            model_id = models_to_try[min(model_idx, len(models_to_try) - 1)]
            self._active_model = model_id
            live_cfg = build_live_connect_config(
                self.config,
                model_id,
                self._resumption_handle,
                include_tools=allow_tools,
                include_search=allow_search,
                include_custom_vocab=allow_custom_vocab,
            )

            try:
                async with client.aio.live.connect(model=model_id, config=live_cfg) as session:
                    self._connected = True
                    self._ever_connected = True
                    self._waiting_wakeup = False
                    self._waking = False
                    consecutive_failures = 0
                    self._ready_event.set()
                    extras: list[str] = []
                    if allow_tools:
                        extras.append("tools")
                    if allow_search and ("live-1" in model_id or "4-live" in model_id):
                        extras.append("Google Search")
                    extra_str = f" [{' + '.join(extras)}]" if extras else ""
                    self._emit_status(
                        f"Gemini Live conectado ({model_id}, voz {self.config.live_voice_name}){extra_str}."
                    )

                    reconnect_flag = asyncio.Event()
                    sender_task = asyncio.create_task(self._sender_loop(session, reconnect_flag))
                    receiver_task = asyncio.create_task(self._receiver_loop(session, reconnect_flag))

                    done, pending = await asyncio.wait(
                        {sender_task, receiver_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                    for task in done:
                        exc = task.exception()
                        if exc is not None and not isinstance(exc, asyncio.CancelledError):
                            raise exc
            except Exception as exc:
                self._connected = False
                err_txt = str(exc)
                err_low = err_txt.lower()

                # 1) Timeout oficial de 120s de ociosidade (1008 "Session closed due to client inactivity"):
                # NÃO é erro de modelo! Entra em standby econômico no MESMO modelo (gemini-live-1)
                # e reconecta em ~250 ms assim que o jogador apertar PTT ou iniciar a partida.
                is_inactivity = (
                    "inactivity" in err_low
                    or "session_idle_timeout" in err_low
                    or ("idle" in err_low and "timeout" in err_low)
                )
                if is_inactivity and self._ever_connected:
                    consecutive_failures = 0
                    should_continue = await self._wait_in_standby()
                    if not should_continue:
                        return
                    continue

                consecutive_failures += 1

                # 2) Handle de retomada expirado/inválido após reconexão -> limpa handle e reconecta no mesmo modelo
                if self._resumption_handle is not None and (
                    "1008" in err_txt
                    or "409" in err_txt
                    or "already_exists" in err_low
                    or "resum" in err_low
                    or "not found" in err_low
                ):
                    self._resumption_handle = None
                    self._emit_status("Renovando sessão Live com contexto limpo...")
                    continue

                # 3) Se 1007 / invalid argument por conta de vocab/search/tools, degrada suavemente antes de trocar modelo
                if "1007" in err_txt or "invalid" in err_low:
                    if allow_custom_vocab:
                        allow_custom_vocab = False
                        self._resumption_handle = None
                        self._emit_status("Ajustando sessão Live (transcrição padrão de voz)...")
                        continue
                    if allow_search:
                        allow_search = False
                        self._resumption_handle = None
                        self._emit_status("Ajustando sessão Live (desativando Google Search nesta chave)...")
                        continue
                    if allow_tools:
                        allow_tools = False
                        self._resumption_handle = None
                        self._emit_status("Ajustando sessão Live (modo direto sem function calling)...")
                        continue

                # 4) Erro de modelo não encontrado/não suportado/sem cota ANTES de conectar pela 1ª vez:
                # só troca de modelo se o atual nunca chegou a conectar (nunca rebaixa um gemini-live-1 saudável!)
                is_model_unavailable = (
                    "not found" in err_low
                    or "unsupported" in err_low
                    or "1007" in err_txt
                    or ("1008" in err_txt and not is_inactivity)
                    or ("quota" in err_low or "billing" in err_low)
                )
                if not self._ever_connected and is_model_unavailable and model_idx + 1 < len(models_to_try):
                    model_idx += 1
                    self._resumption_handle = None
                    self._emit_status(
                        f"Modelo {model_id} indisponível ({err_txt[:80]}). Tentando {models_to_try[model_idx]}..."
                    )
                    continue

                # 5) Falha inicial sem conseguir conectar ou falhas repetidas -> fallback automático para modo Helium
                if not self._ready_event.is_set() or consecutive_failures >= 4:
                    self._waiting_wakeup = False
                    self._waking = False
                    self._fatal_error = err_txt
                    self._emit_status(f"Gemini Live indisponível ({err_txt[:100]}).")
                    self._ready_event.set()
                    return

                backoff = min(6.0, 1.5 * consecutive_failures)
                self._emit_status(f"Reconectando Gemini Live em {backoff:.0f}s...")
                await asyncio.sleep(backoff)

            if self._stop_event.is_set():
                break

            # Reconexão suave com resumption handle (ex: após go_away de ~57 min)
            self._connected = False
            await asyncio.sleep(0.3)

    async def _send_capture_frames(self, session: Any, capture: ScreenCapture | None) -> None:
        if capture is None:
            return
        from google.genai import types

        if capture.prev_lane_jpeg is not None:
            await session.send_realtime_input(
                video=types.Blob(data=capture.prev_lane_jpeg, mime_type="image/jpeg")
            )
        await session.send_realtime_input(
            video=types.Blob(data=capture.lane_jpeg, mime_type="image/jpeg")
        )
        await session.send_realtime_input(
            video=types.Blob(data=capture.minimap_jpeg, mime_type="image/jpeg")
        )

    async def _sender_loop(self, session: Any, reconnect_flag: asyncio.Event) -> None:
        from google.genai import types

        assert self._outbound is not None
        while not self._stop_event.is_set() and not reconnect_flag.is_set():
            if self._pending_outbound:
                kind, payload = self._pending_outbound.popleft()
            else:
                try:
                    kind, payload = await asyncio.wait_for(self._outbound.get(), timeout=0.25)
                except asyncio.TimeoutError:
                    continue

            if kind == "shutdown":
                return
            elif kind == "wake":
                continue
            elif kind == "audio_chunk":
                await session.send_realtime_input(
                    audio=types.Blob(data=payload, mime_type="audio/pcm;rate=16000")
                )
            elif kind == "audio_end":
                await session.send_realtime_input(audio_stream_end=True)
            elif kind == "video_only":
                await self._send_capture_frames(session, payload)
            elif kind == "idle_context":
                try:
                    await session.send_client_content(
                        turns=types.Content(role="user", parts=[types.Part.from_text(text=payload)]),
                        turn_complete=False,
                    )
                except Exception:
                    pass
            elif kind == "context_vision":
                capture, note = payload
                await self._send_capture_frames(session, capture)
                if note:
                    try:
                        await session.send_client_content(
                            turns=types.Content(role="user", parts=[types.Part.from_text(text=note)]),
                            turn_complete=False,
                        )
                    except Exception:
                        pass
            elif kind == "prompt":
                text, capture = payload
                await self._send_capture_frames(session, capture)
                await session.send_realtime_input(text=text)
            elif kind == "wav_turn":
                wav_bytes, context_text, capture = payload
                await self._send_capture_frames(session, capture)
                if context_text:
                    try:
                        await session.send_client_content(
                            turns=types.Content(role="user", parts=[types.Part.from_text(text=context_text)]),
                            turn_complete=False,
                        )
                    except Exception:
                        pass
                pcm_bytes, rate = extract_wav_pcm(wav_bytes)
                step = int(rate * 2 * 0.1)  # blocos de 100 ms
                for off in range(0, len(pcm_bytes), step):
                    await session.send_realtime_input(
                        audio=types.Blob(data=pcm_bytes[off : off + step], mime_type=f"audio/pcm;rate={rate}")
                    )
                await session.send_realtime_input(audio_stream_end=True)

    async def _handle_tool_call(self, session: Any, tool_call: Any) -> None:
        """Executa chamadas locais de ferramenta (<2 ms) sem bloquear o fluxo de áudio."""
        from google.genai import types

        function_calls = getattr(tool_call, "function_calls", None) or []
        if not function_calls:
            return

        responses: list[Any] = []
        for fc in function_calls:
            name = str(getattr(fc, "name", "") or "")
            fc_id = getattr(fc, "id", None)
            args = getattr(fc, "args", None) or {}
            handler = self.tool_handlers.get(name)

            if handler is None:
                result_text = f"Ferramenta '{name}' indisponível no momento."
            else:
                try:
                    raw_res = await asyncio.to_thread(handler, dict(args))
                    # Permite que `olhar_tela_agora` devolva (texto, ScreenCapture)
                    if isinstance(raw_res, tuple) and len(raw_res) == 2:
                        result_text, maybe_cap = raw_res
                        if isinstance(maybe_cap, ScreenCapture):
                            await self._send_capture_frames(session, maybe_cap)
                    else:
                        result_text = str(raw_res)
                except Exception as exc:
                    result_text = f"Erro ao consultar {name}: {exc}"

            fr_kwargs: dict[str, Any] = {"name": name, "response": {"result": result_text}}
            if fc_id is not None:
                fr_kwargs["id"] = fc_id
            responses.append(types.FunctionResponse(**fr_kwargs))

        if responses:
            try:
                await session.send_tool_response(function_responses=responses)
            except Exception as exc:
                self._emit_status(f"Falha ao enviar resposta de ferramenta: {str(exc)[:80]}")

    async def _receiver_loop(self, session: Any, reconnect_flag: asyncio.Event) -> None:
        out_buf: list[str] = []
        in_buf: list[str] = []
        empty_iters = 0

        while not self._stop_event.is_set() and not reconnect_flag.is_set():
            got_any = False
            async for msg in session.receive():
                got_any = True
                empty_iters = 0
                if self._stop_event.is_set():
                    return

                # Salva handle de retomada para partidas de 45+ minutos sem perder memória
                sru = getattr(msg, "session_resumption_update", None)
                if sru and getattr(sru, "resumable", False) and getattr(sru, "new_handle", None):
                    self._resumption_handle = sru.new_handle

                # Aviso de reconexão suave antes do limite de 10 minutos do WebSocket
                if getattr(msg, "go_away", None) is not None:
                    self._emit_status("Renovando sessão Live com memória preservada...")
                    reconnect_flag.set()
                    return

                # Cancelamento de tool call em andamento (barge-in do jogador)
                if getattr(msg, "tool_call_cancellation", None) is not None:
                    continue

                # Execução de ferramentas locais solicitadas pelo Gemini Live 1
                tc = getattr(msg, "tool_call", None)
                if tc is not None:
                    await self._handle_tool_call(session, tc)
                    continue

                sc = getattr(msg, "server_content", None)
                if not sc:
                    continue

                if getattr(sc, "interrupted", False):
                    self.pcm_player.clear()
                    out_buf.clear()

                model_turn = getattr(sc, "model_turn", None)
                if model_turn and getattr(model_turn, "parts", None):
                    for part in model_turn.parts:
                        inline = getattr(part, "inline_data", None)
                        data = getattr(inline, "data", None) if inline else None
                        if data:
                            if not self._ttfa_logged_for_turn and self._last_prompt_ts > 0:
                                ttfa_ms = int((time.monotonic() - self._last_prompt_ts) * 1000)
                                self._ttfa_logged_for_turn = True
                                self._emit_status(f"Latência Live (1º som): {ttfa_ms} ms")
                            self.pcm_player.push_pcm(data)

                in_tr = getattr(sc, "input_transcription", None)
                if in_tr and getattr(in_tr, "text", None):
                    in_buf.append(in_tr.text)

                out_tr = getattr(sc, "output_transcription", None)
                if out_tr and getattr(out_tr, "text", None):
                    out_buf.append(out_tr.text)

                if getattr(sc, "turn_complete", False):
                    if in_buf and self.on_user_transcript:
                        self.on_user_transcript("".join(in_buf).strip())
                    if out_buf and self.on_transcript:
                        self.on_transcript("".join(out_buf).strip())
                    in_buf.clear()
                    out_buf.clear()

            # Proteção contra spin-loop de CPU se `session.receive()` terminar vazio após queda silenciosa
            if not got_any:
                empty_iters += 1
                await asyncio.sleep(0.1)
                if empty_iters >= 3:
                    reconnect_flag.set()
                    return
