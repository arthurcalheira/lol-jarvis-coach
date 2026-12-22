"""Cérebro Gemini Helium (google-genai SDK) com streaming por frase e visão temporal de 2 quadros.

Funções na arquitetura v2:
- Triagem silenciosa anti-spam (JSON estrito `falar: true/false`) para check-ins periódicos de wave
  com 2 quadros 720p espaçados (~2,2s) — nunca fala "Silêncio" em voz alta.
- Modo `helium` completo (e fallback automático do modo `live`) com streaming por frase
  (`generate_content_stream`) que reduz a latência percebida pela metade.
- Coaching de Champ Select (via LCU) e Relatório Pós-Jogo estruturado em Markdown.
"""

from __future__ import annotations

import json
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from .config import Config
from .claude_api import ClaudeClient, ClaudeError
from .ddragon import DataDragonClient
from .facts import contradiction, is_generic, is_repetitive
from .lcu import DraftSnapshot
from .live_api import GameSnapshot
from .mid_knowledge import analyze_draft_for_pool
from .macro_guide import PRINCIPLES
from .prompts import GAME_PLAN_RULES, build_match_context
from .screen import ScreenCapture
from .strategist import (
    DEATH_RULE,
    PLAN_SCHEMA,
    SILENT_DEATH_RULE,
    STRATEGIST_FORMAT,
    STRATEGIST_SYSTEM,
    StrategicPlan,
    conditions_text,
    parse_plan,
)
from .triggers import CoachTrigger

SYSTEM_PROMPT_TEMPLATE = """\
Você é o JARVIS, um coach pessoal de League of Legends com visão tática de nível Challenger/Pro \
(estilo Faker assistindo por cima do ombro na rota {role}, elo do jogador: {rank}), falando no fone \
em português do Brasil durante partidas da Season 2026.

PERFIL E POOL DO JOGADOR:
- O jogador é MONO {main_champion} no {role}. Se {main_champion} estiver banida ou pega pelo inimigo, \
as reservas oficiais dele são: {backup_champions}.
- No Champ Select, recomende APENAS dentro dessa pool ({main_champion} se livre; ou escolha entre {backup_champions} \
conforme a comp inimiga). Na partida, calibre a call pela mecânica do campeão que ele está jogando (veja PLAYBOOK DO CAMPEÃO).

VOZ, RITMO E PERSONALIDADE (JARVIS + PRO COACH):
- Calmo, cirúrgico, confiante e parceiro — como o Jarvis do Homem de Ferro com leitura de jogo de pro player.
- NUNCA use saudações ("Olá", "Oi", "E aí"), nem clichês genéricos ("farme bem", "tenha cuidado"). Vá direto à ação exata.
- Máximo de 1 a 2 frases curtas (até ~26 palavras no total) para não atrapalhar a mecânica.
- Use termos naturais do LoL brasileiro: wave, puxar, crashar, freezar, slow push, tempo, recall, prio, \
gank, ward, roam, spike, canhão, side, dragão, larvas, arauto, barão.

- Quando houver 2 quadros, compare Imagem 1 e Imagem 2 para saber a direção real dos minions.

{game_plan_rules}"""

# Check-ins de rotina: podem ficar calados e são pulados com a tela parada.
PERIODIC_TRIGGERS = frozenset({"WAVE_CHECK"})

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class CoachDecision:
    speak: bool
    text: str
    priority: str = "normal"


def split_ready_sentences(buffer: str, min_chars: int = 18) -> tuple[list[str], str]:
    """Separa frases completas de um buffer de streaming para TTS imediato."""
    parts = _SENTENCE_SPLIT_RE.split(buffer)
    if len(parts) <= 1:
        return [], buffer

    ready: list[str] = []
    acc = ""
    for chunk in parts[:-1]:
        piece = chunk.strip()
        if not piece:
            continue
        acc = f"{acc} {piece}".strip() if acc else piece
        if len(acc) >= min_chars:
            ready.append(acc)
            acc = ""

    remainder = parts[-1]
    if acc:
        remainder = f"{acc} {remainder}".strip()
    return ready, remainder


def _quota_detail(message: str) -> str:
    """O que interessa num 429 é QUAL limite estourou (por minuto ou por dia), e isso vem no fim da mensagem."""
    ids = re.findall(r"quotaId['\"]?: ?['\"]([^'\"]+)", message)
    return f"limite {', '.join(sorted(set(ids)))}" if ids else message[:160]


def parse_proactive_json(raw_text: str) -> CoachDecision:
    """Extrai a decisão estruturada JSON de forma resiliente."""
    text = (raw_text or "").strip()
    if not text:
        return CoachDecision(speak=False, text="")

    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text).strip()

    start = text.find("{")
    end = text.rfind("}")
    candidate = text[start : end + 1] if (start != -1 and end != -1 and end > start) else text

    try:
        data = json.loads(candidate)
        if isinstance(data, dict):
            speak = bool(data.get("falar", False))
            fala = str(data.get("fala", "") or "").strip()
            prio = str(data.get("prioridade", "normal") or "normal").lower()
            if prio not in {"alta", "normal"}:
                prio = "normal"
            if not speak or not fala or fala.upper() == "SILENCIO":
                return CoachDecision(speak=False, text="", priority=prio)
            return CoachDecision(speak=True, text=fala, priority=prio)
    except json.JSONDecodeError:
        pass

    if "SILENCIO" in text.upper() or len(text) < 4:
        return CoachDecision(speak=False, text="")
    return CoachDecision(speak=True, text=text, priority="normal")


REQUEST_TIMEOUT_MS = 15_000
POSTGAME_TIMEOUT_MS = 60_000
PROACTIVE_TIMEOUT_MS = 10_000  # o mínimo que o Gemini aceita; abaixo disso ele recusa o pedido (erro 400)
PROACTIVE_BUDGET_S = 5.0  # passou disso, não vale começar a tentar outro modelo
FAST_TOKENS = 1500
FAST_TIMEOUT_S = 7.0

DECISION_SCHEMA = {
    "type": "object",
    "properties": {"falar": {"type": "boolean"}, "prioridade": {"type": "string", "enum": ["alta", "normal"]}, "fala": {"type": "string"}},
    "required": ["falar", "prioridade", "fala"],
    "additionalProperties": False,
}
REPORT_TOKENS = 4000
_TEXT_LIST = {"type": "array", "items": {"type": "string"}}
REPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "resumo_voz": {"type": "string"},
        "o_que_foi_bem": _TEXT_LIST,
        "o_que_melhorar": _TEXT_LIST,
        "foco_proxima_partida": {"type": "string"},
    },
    "required": ["resumo_voz", "o_que_foi_bem", "o_que_melhorar", "foco_proxima_partida"],
    "additionalProperties": False,
}
GLANCE_SCHEMA = {
    "type": "object",
    "properties": {
        "o_que_vejo": {"type": "string"},
        "problema": {"type": "string", "enum": ["nenhum", "lutando", "ja_esta_fazendo"]},
    },
    "required": ["o_que_vejo", "problema"],
    "additionalProperties": False,
}
GLANCE_TIMEOUT_S = 4.0  # mais que isso e a call já passou da hora
GLANCE_SYSTEM = """\
Você olha um quadro de League of Legends e diz o que o jogador, de {champion}, está fazendo NESTE instante. A imagem 1 é a \
tela dele (ele fica perto do centro); a imagem 2 é o minimapa ampliado (borda vermelha = inimigo, borda azul = aliado).

Há um inimigo por perto. Escolha "problema":
- "lutando": campeões trocando dano de verdade com o jogador, fuga ou perseguição. Farmar minion com o oponente do outro \
lado da wave NÃO é luta; efeito de habilidade em minion também não.
- "ja_esta_fazendo": ele já está fazendo exatamente o que a frase manda.
- "nenhum": o resto, inclusive quando não dá para ter certeza.
Quem está vivo, morto e onde está cada um vem nos dados, que são exatos: não julgue a frase por isso. \
Em "o_que_vejo", até 12 palavras."""
STRATEGIST_TIMEOUT_MS = 50_000
MAX_COOLDOWN_S = 900.0

# Só estes aceitam raciocínio "minimal"; nos outros o pedido dá erro 400 e a repetição sai lenta.
_MINIMAL_OK = ("gemini-helium", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3-flash")


def thinking_level_for(model: str, level: str) -> str:
    return "LOW" if level == "MINIMAL" and not model.startswith(_MINIMAL_OK) else level
FAILOVER_BUDGET_S = 20.0  # depois disso a resposta já não serve: não tenta mais um modelo


def is_network_error(exc: BaseException) -> tuple[bool, bool]:
    """(é falha de rede, foi por tempo esgotado). Olha os nomes para não depender do httpx aqui."""
    names = {cls.__name__ for cls in type(exc).__mro__}
    timed_out = isinstance(exc, TimeoutError) or bool(names & {"TimeoutException", "ServerTimeoutError"})
    return timed_out or isinstance(exc, ConnectionError) or "TransportError" in names, timed_out


class GeminiBrain:
    """Encapsula chamadas multimodais (streaming e JSON) ao Gemini Helium via `google-genai`."""

    def __init__(
        self,
        config: Config,
        client: Any | None = None,
        ddragon: DataDragonClient | None = None,
    ) -> None:
        self.config = config
        self._client = client
        self._ddragon = ddragon
        self._recent_calls: deque[str] = deque(maxlen=6)
        self._rate_limit_until: float = 0.0
        self._model_cooldown_until: dict[str, float] = {}
        self._model_strikes: dict[str, int] = {}
        self._thinking_unsupported_models: set[str] = set()
        self.on_log: Callable[[str], None] = lambda msg: print(f"[CÉREBRO] {msg}")
        self.claude = ClaudeClient(
            config.claude_api_key,
            config.claude_model,
            config.claude_effort,
            config.claude_max_usd_per_match,
            on_log=lambda msg: self.on_log(msg),
        )
        self._active_model: str = config.gemini_model
        self._system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
            role=config.role,
            rank=config.player_rank,
            main_champion=config.main_champion,
            backup_champions=" ou ".join(config.backup_champions),
            game_plan_rules=GAME_PLAN_RULES,
        )

    @property
    def active_model(self) -> str:
        """Último modelo Gemini que respondeu com sucesso."""
        return self._active_model

    def reset_match_memory(self) -> None:
        self._recent_calls.clear()
        self.claude.new_match()

    def remember_spoken(self, tag: str, text: str) -> None:
        """Sincroniza memória quando a fala veio do modo Live ou do rastreador do minimapa."""
        clean = text.strip()
        # A call que o próprio cérebro gerou volta pela transcrição da voz Live: não guarda em dobro.
        if clean and not is_repetitive(clean, list(self._recent_calls)):
            self._recent_calls.append(f"[{tag}] {clean}")

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.config.has_valid_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY não configurada no arquivo .env. "
                "Crie sua chave grátis em https://aistudio.google.com/apikey"
            )
        from google import genai

        # Sem limite, uma conexão que morre no meio trava a análise (e o Jarvis inteiro) para sempre.
        self._client = genai.Client(
            api_key=self.config.gemini_api_key, http_options={"timeout": REQUEST_TIMEOUT_MS}
        )
        return self._client

    def _recent_memory_block(self) -> str:
        if not self._recent_calls:
            return "Nenhuma fala recente."
        return "\n".join(f"- {line}" for line in self._recent_calls)

    def _is_rate_limited(self) -> bool:
        return time.monotonic() < self._rate_limit_until

    def _candidate_models(self, preferred: str = "", only_ready: bool = False) -> list[str]:
        """Ordena modelo principal + fallbacks, priorizando modelos fora de cooldown."""
        ordered: list[str] = []
        for model_name in (preferred, self.config.gemini_model, *self.config.gemini_fallback_models):
            clean = (model_name or "").strip()
            if clean and clean not in ordered:
                ordered.append(clean)
        now = time.monotonic()
        ready = [m for m in ordered if now >= self._model_cooldown_until.get(m, 0.0)]
        if only_ready:
            return ready
        cooling = sorted(
            [m for m in ordered if now < self._model_cooldown_until.get(m, 0.0)],
            key=lambda m: self._model_cooldown_until.get(m, 0.0),
        )
        return ready + cooling

    def _rest_model(self, model: str, base_s: float) -> float:
        """Tira o modelo de uso, dobrando o tempo a cada falha seguida (cota do dia não volta em 45s)."""
        strikes = self._model_strikes[model] = self._model_strikes.get(model, 0) + 1
        wait = min(MAX_COOLDOWN_S, base_s * 2 ** (strikes - 1))
        self._model_cooldown_until[model] = time.monotonic() + wait
        return wait

    @staticmethod
    def _classify_api_error(exc: Exception) -> tuple[bool, bool, bool]:
        """Retorna (should_failover, is_rate_limit, is_thinking_error)."""
        msg = str(exc)
        upper = msg.upper()
        lower = msg.lower()
        code = getattr(exc, "code", None) or getattr(exc, "status_code", None)

        is_rate_limit = (
            code == 429
            or "429" in msg
            or "RESOURCE_EXHAUSTED" in upper
            or "QUOTA" in upper
        )
        is_unavailable = (
            code in {404, 500, 502, 503, 504}
            or "503" in msg
            or "500" in msg
            or "502" in msg
            or "504" in msg
            or "404" in msg
            or "UNAVAILABLE" in upper
            or "OVERLOADED" in upper
            or "HIGH DEMAND" in upper
            or "NOT_FOUND" in upper
        )
        is_thinking_err = (
            "thinking" in lower
            or code == 400
            or "400" in msg
            or "INVALID_ARGUMENT" in upper
        )
        return (is_rate_limit or is_unavailable), is_rate_limit, is_thinking_err

    def _build_parts(
        self,
        prompt_text: str,
        capture: ScreenCapture | None = None,
        audio_wav: bytes | None = None,
    ) -> list[Any]:
        from google.genai import types

        parts: list[Any] = [types.Part.from_text(text=prompt_text)]
        if capture is not None:
            if capture.prev_lane_jpeg is not None:
                parts.append(
                    types.Part.from_text(
                        text=f"Imagem 1 ({capture.frame_gap_s:.1f}s atrás): estado anterior da lane/wave."
                    )
                )
                parts.append(types.Part.from_bytes(data=capture.prev_lane_jpeg, mime_type="image/jpeg"))
                parts.append(
                    types.Part.from_text(
                        text="Imagem 2 (AGORA, 720p nítido): compare com a Imagem 1 para ver a direção real da wave."
                    )
                )
                parts.append(types.Part.from_bytes(data=capture.lane_jpeg, mime_type="image/jpeg"))
                parts.append(types.Part.from_text(text="Imagem 3: Recorte ampliado do minimapa atual."))
                parts.append(types.Part.from_bytes(data=capture.minimap_jpeg, mime_type="image/jpeg"))
            else:
                parts.append(types.Part.from_text(text="Imagem 1 (720p nítido): Tela atual do jogo."))
                parts.append(types.Part.from_bytes(data=capture.lane_jpeg, mime_type="image/jpeg"))
                parts.append(types.Part.from_text(text="Imagem 2: Recorte ampliado do minimapa."))
                parts.append(types.Part.from_bytes(data=capture.minimap_jpeg, mime_type="image/jpeg"))

        if audio_wav is not None:
            parts.append(types.Part.from_text(text="Áudio com a fala do jogador:"))
            parts.append(types.Part.from_bytes(data=audio_wav, mime_type="audio/wav"))
        return parts

    def _make_config(
        self,
        thinking_level: str,
        json_mode: bool,
        use_thinking: bool,
        timeout_ms: int | None = None,
        system: str = "",
    ) -> Any:
        from google.genai import types

        kwargs: dict[str, Any] = {"system_instruction": system or self._system_prompt}
        if json_mode:
            kwargs["response_mime_type"] = "application/json"
        if timeout_ms is not None:
            kwargs["http_options"] = {"timeout": timeout_ms}
        if use_thinking:
            try:
                kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=thinking_level)
            except Exception:
                pass
        return types.GenerateContentConfig(**kwargs)

    def _run_with_failover(
        self,
        attempt: Callable[[str, bool], str],
        can_retry: Callable[[], bool],
        candidates: list[str] | None = None,
        budget_s: float = FAILOVER_BUDGET_S,
    ) -> str:
        """Tenta `attempt(modelo, usa_thinking)` em cada modelo, respeitando cooldown e erros de parâmetro.

        `can_retry` devolve False quando a resposta já começou a ser falada: trocar de modelo nessa
        hora faria o jogador ouvir duas respostas.
        """
        candidates = self._candidate_models() if candidates is None else candidates
        last_exc: Exception | None = None
        saw_rate_limit = False
        started = time.monotonic()

        for idx, model_name in enumerate(candidates):
            use_thinking = model_name not in self._thinking_unsupported_models
            while True:
                try:
                    text = attempt(model_name, use_thinking)
                    self._active_model = model_name
                    self._model_strikes.pop(model_name, None)
                    return text
                except Exception as exc:
                    if not can_retry():
                        raise
                    network, timed_out = is_network_error(exc)
                    if network:
                        last_exc = exc
                        if timed_out:
                            self._rest_model(model_name, 60.0)
                        if time.monotonic() - started >= budget_s:
                            raise
                        break
                    should_failover, is_rl, is_thinking_err = self._classify_api_error(exc)
                    # Erro de parâmetro thinking nesse modelo: tenta o mesmo modelo sem thinking_config.
                    if use_thinking and is_thinking_err and not should_failover:
                        self._thinking_unsupported_models.add(model_name)
                        use_thinking = False
                        continue
                    if not should_failover:
                        raise
                    last_exc = exc
                    saw_rate_limit = saw_rate_limit or is_rl
                    wait = self._rest_model(model_name, 45.0 if is_rl else 60.0)
                    reason = "limite do plano grátis (429)" if is_rl else "indisponível (503)"
                    then = f", usando {candidates[idx + 1]}" if idx + 1 < len(candidates) else ""
                    self.on_log(f"{model_name}: {reason}; descansa {int(wait)}s{then}. Detalhe: {_quota_detail(str(exc))}")
                    break

        if saw_rate_limit:
            self._rate_limit_until = time.monotonic() + 45.0
            raise RuntimeError(
                "Limite temporário da API atingido em todos os modelos (429). Pausando avisos por 45s."
            ) from last_exc
        self._rate_limit_until = time.monotonic() + 30.0
        if last_exc is not None and is_network_error(last_exc)[0]:
            raise RuntimeError("Sem resposta do Gemini (internet instável).") from last_exc
        raise RuntimeError(
            "Servidores do Gemini temporariamente sobrecarregados (503) em todos os modelos de fallback. "
            "Tente novamente em alguns segundos."
        ) from last_exc

    def _generate(
        self,
        contents: list[Any],
        thinking_level: str,
        json_mode: bool = False,
        timeout_ms: int | None = None,
        candidates: list[str] | None = None,
        system: str = "",
        budget_s: float = FAILOVER_BUDGET_S,
    ) -> str:
        client = self._get_client()

        def _attempt(model_name: str, use_thinking: bool) -> str:
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=self._make_config(
                    thinking_level_for(model_name, thinking_level), json_mode, use_thinking, timeout_ms, system
                ),
            )
            return (getattr(response, "text", None) or "").strip()

        return self._run_with_failover(_attempt, can_retry=lambda: True, candidates=candidates, budget_s=budget_s)

    def _generate_stream(
        self,
        contents: list[Any],
        thinking_level: str,
        on_sentence: Callable[[str], None] | None = None,
    ) -> str:
        """Usa generate_content_stream com failover automático e dispara TTS na 1ª frase."""
        client = self._get_client()
        stream_fn = getattr(client.models, "generate_content_stream", None)
        if stream_fn is None or on_sentence is None:
            full = self._generate(contents, thinking_level=thinking_level, json_mode=False)
            if full and on_sentence is not None and "SILENCIO" not in full.upper():
                on_sentence(full)
            return full

        emitted = False

        def _emit(sentence: str) -> None:
            nonlocal emitted
            emitted = True
            on_sentence(sentence)

        def _attempt(model_name: str, use_thinking: bool) -> str:
            buf = ""
            full_parts: list[str] = []
            for chunk in stream_fn(
                model=model_name,
                contents=contents,
                config=self._make_config(thinking_level_for(model_name, thinking_level), False, use_thinking),
            ):
                piece = getattr(chunk, "text", None) or ""
                if not piece:
                    continue
                full_parts.append(piece)
                buf += piece
                if "SILENCIO" in buf.upper():
                    continue
                ready, buf = split_ready_sentences(buf)
                for sentence in ready:
                    _emit(sentence)

            full_text = "".join(full_parts).strip()
            if "SILENCIO" in full_text.upper():
                return ""
            if buf.strip():
                _emit(buf.strip())
            return full_text

        return self._run_with_failover(_attempt, can_retry=lambda: not emitted)

    def proactive_check(
        self,
        snapshot: GameSnapshot,
        trigger: CoachTrigger,
        objectives_text: str,
        capture: ScreenCapture | None = None,
        map_memory: str = "",
        match_memory: str = "",
        analysis: str = "",
        force_speak: bool = False,
    ) -> CoachDecision:
        """Avalia estado + visão temporal (2 frames) e decide se o Jarvis deve falar agora."""
        if self._is_rate_limited() and not force_speak:
            return CoachDecision(speak=False, text="")

        # Tela completamente parada (menu/pausa/loading) no check-in periódico -> pula sem gastar cota!
        if (
            trigger.kind in PERIODIC_TRIGGERS
            and not force_speak
            and capture is not None
            and capture.prev_lane_jpeg is not None
            and capture.motion_score < 1.0
        ):
            return CoachDecision(speak=False, text="")

        silence_rule = (
            'O jogador pediu uma análise manual agora — responda sempre com "falar": true e uma call objetiva.'
            if force_speak
            else (
                'Se não houver nada realmente novo ou útil para dizer agora (ou se a tela estiver em menu/loja/base '
                'ou no meio de uma luta), responda {"falar": false, "prioridade": "normal", "fala": ""}.'
            )
        )

        context = build_match_context(
            snapshot, objectives_text, map_memory, match_memory, analysis, ddragon=self._ddragon
        )
        prompt = (
            f"GATILHO: {trigger.kind}\n"
            f"INSTRUÇÃO DO GATILHO: {trigger.reason}\n\n"
            f"{context}\n\n"
            f"SUAS ÚLTIMAS FALAS (não repita a mesma coisa):\n{self._recent_memory_block()}\n\n"
            f"{silence_rule}\n"
            'Responda ESTRITAMENTE em JSON válido com este formato:\n'
            '{"falar": true ou false, "prioridade": "alta" ou "normal", "fala": "1 ou 2 frases curtas em PT-BR"}'
        )

        parts = self._build_parts(prompt, capture=capture if trigger.needs_vision else None)
        # Aviso que ninguém pediu tem pressa: só modelos que estão bem, e uma espera esgotada encerra.
        quick = not force_speak
        candidates = self._candidate_models(only_ready=True) if quick else None
        timeout_ms = PROACTIVE_TIMEOUT_MS if quick else None
        level = self.config.thinking_proactive
        budget_s = PROACTIVE_BUDGET_S if quick else FAILOVER_BUDGET_S
        raw = self._claude_quick(self._system_prompt, prompt, DECISION_SCHEMA, capture) if quick else ""
        if not raw:
            if quick and not candidates:
                return CoachDecision(speak=False, text="")
            raw = self._generate(
                parts, level, json_mode=True, timeout_ms=timeout_ms, candidates=candidates, budget_s=budget_s
            )
        decision = parse_proactive_json(raw)

        wrong = contradiction(decision.text, snapshot) if decision.speak else ""
        if wrong:
            self.on_log(f"Call barrada ({wrong}): {decision.text}")
            if quick:
                return CoachDecision(speak=False, text="")
            parts.append(self._text_part(f'Sua resposta "{decision.text}" está errada: {wrong}. Corrija usando SITUAÇÃO AGORA.'))
            decision = parse_proactive_json(self._generate(parts, level, json_mode=True))
            if decision.speak and contradiction(decision.text, snapshot):
                return CoachDecision(speak=False, text="")

        if decision.speak and quick:
            if is_generic(decision.text):
                self.on_log(f"Call genérica descartada: {decision.text}")
                return CoachDecision(speak=False, text="")
            if is_repetitive(decision.text, list(self._recent_calls)[-4:]):
                return CoachDecision(speak=False, text="")

        # Não guarda em _recent_calls aqui: a call ainda pode ser descartada antes de ser falada.
        # Quem fala chama `remember_spoken`.
        return decision

    @staticmethod
    def _text_part(text: str) -> Any:
        from google.genai import types

        return types.Part.from_text(text=text)

    def _claude_quick(
        self, system: str, prompt: str, schema: dict[str, Any], capture: ScreenCapture | None, timeout_s: float = FAST_TIMEOUT_S
    ) -> str:
        """Pergunta rápida ao modelo barato do Claude ("" se não há chave ou se ele falhou)."""
        model = self.config.claude_fast_model
        if not self.claude.available(model, FAST_TOKENS):
            return ""
        images = []
        if capture is not None:
            images = [j for j in (capture.prev_lane_jpeg, capture.lane_jpeg, capture.minimap_jpeg) if j is not None]
            if capture.prev_lane_jpeg is not None:
                prompt = f"Imagem 1: {capture.frame_gap_s:.1f}s atrás. Imagem 2: agora. Imagem 3: minimapa.\n\n{prompt}"
        try:
            return self.claude.ask_json(
                system, prompt, schema, images, model=model, effort="low", max_tokens=FAST_TOKENS, timeout_s=timeout_s
            )
        except ClaudeError as exc:
            self.on_log(f"Claude rápido: {exc}")
            return ""

    def glance(self, line: str, snapshot: GameSnapshot, facts: str, capture: ScreenCapture | None) -> str:
        """Olha a tela antes de uma call de macro. Devolve o motivo para NÃO falar, ou "" se pode.

        Só pergunta o que a imagem mostra e os dados não: se ele está lutando ou já fazendo aquilo. Quando o
        modelo podia julgar a frase inteira, barrou 23 de 23 calls numa partida, quase sempre por engano.
        """
        if capture is None:
            return ""
        system = GLANCE_SYSTEM.format(champion=snapshot.me.champion)
        raw = self._claude_quick(system, f'{facts}\n\nFRASE: "{line}"', GLANCE_SCHEMA, capture, GLANCE_TIMEOUT_S)
        try:
            seen = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return ""
        if not isinstance(seen, dict) or not seen:
            return ""
        problem = str(seen.get("problema") or "nenhum")
        self.on_log(f"Olhei a tela ({problem}): {seen.get('o_que_vejo', '')}")
        return {"lutando": "o jogador está lutando", "ja_esta_fazendo": "ele já está fazendo isso"}.get(problem, "")

    def strategic_plan(
        self, context: str, capture: ScreenCapture | None = None, only_claude: bool = False
    ) -> StrategicPlan | None:
        """Análise de macro com raciocínio alto. Lenta por natureza: rode em segundo plano."""
        system = STRATEGIST_SYSTEM.format(
            role=self.config.role,
            rank=self.config.player_rank,
            main_champion=self.config.main_champion,
            principles=PRINCIPLES,
            game_plan_rules=GAME_PLAN_RULES,
            conditions=conditions_text(self.config.death_calls),
            death_rule=DEATH_RULE if self.config.death_calls else SILENT_DEATH_RULE,
        )
        memory = f"SUAS ÚLTIMAS FALAS (não repita):\n{self._recent_memory_block()}"
        plan = self._claude_plan(system, f"{context}\n\n{memory}", capture)
        if plan is None and not only_claude:
            plan = self._gemini_plan(system, f"{context}\n\n{memory}\n\n{STRATEGIST_FORMAT}", capture)
        if plan is not None:
            plan.calls = [c for c in plan.calls if not is_repetitive(c.text, list(self._recent_calls)[-4:])]
        return plan

    def _claude_plan(self, system: str, prompt: str, capture: ScreenCapture | None) -> StrategicPlan | None:
        if not self.claude.available():
            return None
        images = [capture.lane_jpeg, capture.minimap_jpeg] if capture is not None else []
        if images:
            prompt = f"Imagem 1: a tela do jogo agora. Imagem 2: o minimapa ampliado.\n\n{prompt}"
        try:
            return parse_plan(self.claude.ask_json(system, prompt, PLAN_SCHEMA, images))
        except ClaudeError as exc:
            self.on_log(f"Claude: {exc} O Gemini faz esta análise.")
            return None

    def _gemini_plan(self, system: str, prompt: str, capture: ScreenCapture | None) -> StrategicPlan | None:
        candidates = self._candidate_models(preferred=self.config.strategist_model, only_ready=True)
        if not candidates:
            return None
        raw = self._generate(
            self._build_parts(prompt, capture=capture),
            thinking_level=self.config.thinking_strategist,
            json_mode=True,
            timeout_ms=STRATEGIST_TIMEOUT_MS,
            candidates=candidates[:2],
            system=system,
        )
        return parse_plan(raw)

    def answer_voice_question(
        self,
        audio_wav: bytes,
        snapshot: GameSnapshot | None,
        objectives_text: str = "",
        capture: ScreenCapture | None = None,
        map_memory: str = "",
        match_memory: str = "",
        analysis: str = "",
        draft: DraftSnapshot | None = None,
        hands_free_wake_word: bool = False,
        on_sentence: Callable[[str], None] | None = None,
    ) -> str:
        """Ouve o áudio do jogador, vê a tela/partida e responde com streaming por frase."""
        if snapshot is not None:
            context = build_match_context(
            snapshot, objectives_text, map_memory, match_memory, analysis, ddragon=self._ddragon
        )
            context_block = f"{context}\n\nSUAS ÚLTIMAS FALAS:\n{self._recent_memory_block()}"
        elif draft is not None:
            context_block = f"ESTADO DO CHAMP SELECT:\n{draft.to_prompt_context()}"
        else:
            context_block = (
                "O jogador NÃO está dentro da partida ainda (pode estar no Champ Select ou lobby). "
                "Use a imagem da tela se ela mostrar o draft/runas para responder."
            )

        wake_rule = (
            "MODO MÃOS-LIVRES ATIVO: só responda se o jogador chamou 'Jarvis' ou fez uma pergunta clara sobre o jogo. "
            "Se for ruído de fundo, tosse ou conversa aleatória que não é com você, responda EXATAMENTE: SILENCIO.\n"
            if hands_free_wake_word
            else "Se o áudio estiver mudo ou inaudível, diga apenas: Não consegui ouvir direito, pode repetir?\n"
        )

        prompt = (
            "O jogador falou com você (Jarvis).\n"
            "Ouça o áudio anexo e responda em português do Brasil com NO MÁXIMO 2 frases curtas, "
            "diretas e acionáveis (texto limpo pronto para ser falado em voz alta, sem markdown).\n"
            f"{wake_rule}\n"
            f"{context_block}"
        )

        parts = self._build_parts(prompt, capture=capture, audio_wav=audio_wav)
        reply = self._generate_stream(
            parts,
            thinking_level=self.config.thinking_voice,
            on_sentence=on_sentence,
        )
        if reply and "SILENCIO" not in reply.upper():
            tag = snapshot.clock if snapshot else "lobby"
            self._recent_calls.append(f"[{tag} Q&A] {reply}")
            return reply
        return ""

    def advise_champ_select(self, draft: DraftSnapshot, capture: ScreenCapture | None = None) -> str:
        """Gera orientação curta (1-2 frases) automática durante o Champ Select respeitando a pool."""
        pool_note = analyze_draft_for_pool(
            my_champion=draft.my_champion,
            enemy_champions=tuple(e.champion_name for e in draft.enemies if e.champion_name),
            bans=draft.bans,
            main_champion=self.config.main_champion,
            backup_champions=self.config.backup_champions,
            ddragon=self._ddragon,
        )
        prompt = (
            "Você está acompanhando o Champ Select do jogador como coach Challenger da rota dele.\n"
            f"{draft.to_prompt_context()}\n"
            f"{pool_note}\n\n"
            "Dê uma orientação cirúrgica de 1 a 2 frases curtas em PT-BR: se ele ainda não escolheu, diga "
            "exatamente qual campeão da pool dele escolher (Irelia se livre, ou Akali vs Ahri se Irelia banida); "
            "se já escolheu, dê a dica principal de runa/feitiço (TP vs Ignite) e plano de wave nos níveis 1 a 3."
        )
        parts = self._build_parts(prompt, capture=capture)
        reply = self._generate(parts, thinking_level=self.config.thinking_proactive, json_mode=False)
        if reply:
            self._recent_calls.append(f"[draft] {reply}")
        return reply

    def build_pregame_scouting_brief(self, draft: DraftSnapshot) -> str:
        """Gera um dossiê tático enxuto (4 linhas) no fim do draft para alimentar o Gemini Live na partida."""
        pool_note = analyze_draft_for_pool(
            my_champion=draft.my_champion,
            enemy_champions=tuple(e.champion_name for e in draft.enemies if e.champion_name),
            bans=draft.bans,
            main_champion=self.config.main_champion,
            backup_champions=self.config.backup_champions,
            ddragon=self._ddragon,
        )
        prompt = (
            "Prepare um dossiê ultra-enxuto (máximo 4 linhas curtas, estilo notas de coach Challenger) "
            "para você mesmo consultar durante a partida que vai começar:\n"
            f"{draft.to_prompt_context()}\n"
            f"{pool_note}\n\n"
            "Inclua apenas: 1) Plano níveis 1-3 da wave na rota dele; 2) Principal condição de vitória da rota; "
            "3) Ameaça de gank/comp inimiga; 4) Item situacional chave se o inimigo ficar forte."
        )
        parts = self._build_parts(prompt)
        return self._generate(parts, thinking_level=self.config.thinking_proactive, json_mode=False)

    def _claude_report(self, prompt: str) -> str:
        model = self.config.claude_fast_model
        if not self.claude.available(model, REPORT_TOKENS):
            return ""
        try:
            return self.claude.ask_json(
                self._system_prompt, prompt, REPORT_SCHEMA, [], model=model, effort="medium", max_tokens=REPORT_TOKENS
            )
        except ClaudeError as exc:
            self.on_log(f"Claude: {exc}")
            return ""

    def generate_postgame_report(
        self,
        final_snapshot: GameSnapshot,
        match_notes: list[str],
        objectives_text: str,
        match_memory: str = "",
    ) -> tuple[str, str]:
        """Gera (resumo_falado_2_frases, relatorio_markdown) ao fim da partida."""
        notes_block = "\n".join(f"- {n}" for n in match_notes[-40:]) if match_notes else "- Sem anotações."
        prompt = (
            "A partida terminou. Analise os números finais e as chamadas feitas durante o jogo.\n\n"
            f"ESTADO FINAL:\n{final_snapshot.to_compact_context(objectives_text)}\n\n"
            f"{match_memory}\n\n"
            "Baseie os pontos nos fatos da memória acima (cite minuto e campeão quando ajudar).\n\n"
            f"CHAMADAS DO JARVIS NA PARTIDA:\n{notes_block}\n\n"
            'Responda ESTRITAMENTE em JSON válido com este formato:\n'
            '{\n'
            '  "resumo_voz": "2 frases curtas em PT-BR resumindo o ponto forte e o 1 hábito para focar na próxima partida",\n'
            '  "o_que_foi_bem": ["ponto 1", "ponto 2"],\n'
            '  "o_que_melhorar": ["ponto 1", "ponto 2"],\n'
            '  "foco_proxima_partida": "1 único hábito concreto e mensurável para treinar no próximo jogo"\n'
            '}'
        )
        parts = self._build_parts(prompt)
        try:
            raw = self._generate(
                parts, thinking_level=self.config.thinking_postgame, json_mode=True, timeout_ms=POSTGAME_TIMEOUT_MS
            )
        except Exception as exc:
            # A cota grátis do Gemini é diária e costuma acabar no meio da noite de jogo.
            raw = self._claude_report(prompt)
            if not raw:
                raise
            self.on_log(f"Relatório feito pelo Claude: o Gemini não respondeu ({type(exc).__name__}).")

        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\s*```$", "", cleaned).strip()
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start : end + 1]

        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError:
            data = {}

        spoken = str(
            data.get("resumo_voz")
            or f"Partida encerrada com {final_snapshot.me.kda_str} e {final_snapshot.cs_per_min} de farm por minuto."
        ).strip()
        good = data.get("o_que_foi_bem") or ["Relatório detalhado salvo."]
        improve = data.get("o_que_melhorar") or ["Revisar timings de recall e controle de wave antes dos objetivos."]
        focus = str(data.get("foco_proxima_partida") or "Preparar a wave do Mid 45 segundos antes do Dragão.").strip()

        md_lines = [
            f"# Relatório Pós-Jogo — {final_snapshot.me.champion} ({final_snapshot.me.position})",
            "",
            f"- **Duração:** {final_snapshot.clock}",
            f"- **KDA:** {final_snapshot.me.kda_str}",
            f"- **Farm (CS):** {final_snapshot.me.cs} ({final_snapshot.cs_per_min}/min)",
            f"- **Placar de visão:** {final_snapshot.me.ward_score:.0f}",
            f"- **Itens finais:** {final_snapshot.me.short_items_str()}",
            f"- **Objetivos:** {objectives_text}",
            "",
            "## O que funcionou bem",
            *[f"- {item}" for item in good],
            "",
            "## O que ajustar",
            *[f"- {item}" for item in improve],
            "",
            "## Foco único para a próxima partida",
            f"> **{focus}**",
            "",
        ]
        return spoken, "\n".join(md_lines)
