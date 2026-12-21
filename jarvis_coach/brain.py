"""Cérebro de coaching com Gemini Helium (google-genai SDK).

Projetado para latência baixa (~1s), zero alucinação e respeito às regras da Riot:
- Usa `gemini-helium` com `thinking_level` explícito (MINIMAL nos check-ins proativos,
  LOW nas perguntas por voz, MEDIUM no resumo pós-jogo).
- Não envia `temperature`/`top_p`/`top_k` (seguindo o guia oficial do Gemini Helium).
- Envia áudio do microfone diretamente ao modelo (dispensa Whisper local no PC fraco).
- Mantém memória das últimas falas para nunca repetir a mesma orientação.
"""

from __future__ import annotations

import json
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from .config import Config
from .live_api import GameSnapshot
from .screen import ScreenCapture
from .triggers import CoachTrigger

SYSTEM_PROMPT_TEMPLATE = """\
Você é o JARVIS, um coach de League of Legends focado na rota {role} (elo aproximado: {rank}), \
falando no fone do jogador em português do Brasil durante partidas da Season 2026.

ESTILO E PERSONALIDADE (JARVIS):
- Calmo, preciso, objetivo e parceiro — como o Jarvis do Homem de Ferro.
- NUNCA use saudações ("Olá", "Oi", "E aí"), nem bajulação, nem rodeios. Vá direto à orientação.
- Máximo de 1 a 2 frases curtas (até ~28 palavras no total) para não atrapalhar a mecânica na lane.
- Use termos naturais do LoL brasileiro: wave, puxar, crashar, freezar, slow push, recall, prio, \
gank, ward, roam, spike, dragão, larvas, arauto, barão.

ESPECIALIDADE EM MID LANE & CONTROLE DE WAVE:
- Ao olhar a imagem da tela: identifique onde os minions estão (perto da sua torre, no meio, ou na torre inimiga), \
qual lado tem mais minions (especialmente os magos/arqueiros atrás) e a vida dos campeões.
- Regras práticas de wave no Mid:
  * Precisa dar recall (ouro alto ou vida baixa) ou rotacionar pra Dragão/Larvas/Arauto? Puxar e crashar a wave até a torre inimiga.
  * Inimigo ausente ou sem flash/vida baixa com wave vindo pra você? Congelar (freezar) perto da sua torre ou montar slow push.
  * Jungler inimigo visto no minimapa em um lado (ex: top)? Jogar colado no lado oposto (bot) da lane.
  * Nunca sugerir "freezar" se a wave já estiver empurrada para a torre inimiga ou se um objetivo estiver nascendo em <60s.
- Lembre dos timers da Season 2026: Dragão 5:00 (+5:00), Larvas do Vazio 8:00 (únicas, saem 14:45), \
Arauto 15:00 (sai 19:45), Barão 20:00 (+6:00). Atakhan NÃO existe mais.

REGRAS ESTRITAS DE HONESTIDADE E FAIR PLAY (RIOT):
- Fale APENAS com base nos dados reais do JSON e no que você enxerga claramente na imagem.
- Se não conseguir ver a wave com clareza (ex: tela na loja, menu, base, câmera fora da lane), NÃO invente posição de minions.
- NUNCA estime ou informe cooldown de ultimate inimiga nem adivinhe nada escondido na névoa de guerra.
- Apresente orientações claras de consciência de mapa, fundamentos e opções táticas — a decisão final é sempre do jogador.
"""


@dataclass(frozen=True)
class CoachDecision:
    speak: bool
    text: str
    priority: str = "normal"


def _normalize_words(text: str) -> set[str]:
    clean = re.sub(r"[^a-zà-ú0-9\s]", " ", text.lower())
    return {w for w in clean.split() if len(w) >= 3}


def is_repetitive(candidate: str, recent_lines: list[str], threshold: float = 0.68) -> bool:
    """Evita que o Jarvis repita praticamente a mesma frase em check-ins seguidos."""
    cand_words = _normalize_words(candidate)
    if not cand_words:
        return True
    for prev in recent_lines[-3:]:
        prev_words = _normalize_words(prev)
        if not prev_words:
            continue
        overlap = len(cand_words & prev_words) / float(max(len(cand_words), len(prev_words)))
        if overlap >= threshold:
            return True
    return False


def parse_proactive_json(raw_text: str) -> CoachDecision:
    """Extrai a decisão estruturada JSON de forma resiliente."""
    text = (raw_text or "").strip()
    if not text:
        return CoachDecision(speak=False, text="")

    # Remove blocos de markdown ```json ... ``` se o modelo envolver a resposta
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text).strip()

    # Tenta isolar o primeiro objeto JSON {...}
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

    # Fallback se o modelo respondeu texto puro
    if "SILENCIO" in text.upper() or len(text) < 4:
        return CoachDecision(speak=False, text="")
    return CoachDecision(speak=True, text=text, priority="normal")


class GeminiBrain:
    """Encapsula chamadas multimodais ao Gemini Helium via `google-genai`."""

    def __init__(self, config: Config, client: Any | None = None) -> None:
        self.config = config
        self._client = client
        self._recent_calls: deque[str] = deque(maxlen=6)
        self._rate_limit_until: float = 0.0
        self._thinking_supported: bool = True
        self._system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
            role=config.role,
            rank=config.player_rank,
        )

    def reset_match_memory(self) -> None:
        self._recent_calls.clear()

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.config.has_valid_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY não configurada no arquivo .env. "
                "Crie sua chave grátis em https://aistudio.google.com/apikey"
            )
        from google import genai

        self._client = genai.Client(api_key=self.config.gemini_api_key)
        return self._client

    def _recent_memory_block(self) -> str:
        if not self._recent_calls:
            return "Nenhuma fala recente."
        return "\n".join(f"- {line}" for line in self._recent_calls)

    def _is_rate_limited(self) -> bool:
        return time.monotonic() < self._rate_limit_until

    def _build_parts(
        self,
        prompt_text: str,
        capture: ScreenCapture | None = None,
        audio_wav: bytes | None = None,
    ) -> list[Any]:
        from google.genai import types

        parts: list[Any] = [types.Part.from_text(text=prompt_text)]
        if capture is not None:
            parts.append(types.Part.from_text(text="Imagem 1: Tela atual do jogo (lane, wave, barras de vida)."))
            parts.append(types.Part.from_bytes(data=capture.lane_jpeg, mime_type="image/jpeg"))
            parts.append(types.Part.from_text(text="Imagem 2: Recorte ampliado do minimapa."))
            parts.append(types.Part.from_bytes(data=capture.minimap_jpeg, mime_type="image/jpeg"))
        if audio_wav is not None:
            parts.append(types.Part.from_text(text="Áudio com a pergunta falada pelo jogador:"))
            parts.append(types.Part.from_bytes(data=audio_wav, mime_type="audio/wav"))
        return parts

    def _generate(
        self,
        contents: list[Any],
        thinking_level: str,
        json_mode: bool = False,
    ) -> str:
        from google.genai import types

        client = self._get_client()

        def _make_config(use_thinking: bool) -> Any:
            kwargs: dict[str, Any] = {
                "system_instruction": self._system_prompt,
            }
            if json_mode:
                kwargs["response_mime_type"] = "application/json"
            if use_thinking:
                try:
                    kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=thinking_level)
                except Exception:
                    pass
            return types.GenerateContentConfig(**kwargs)

        try:
            response = client.models.generate_content(
                model=self.config.gemini_model,
                contents=contents,
                config=_make_config(self._thinking_supported),
            )
            return (getattr(response, "text", None) or "").strip()
        except Exception as exc:
            msg = str(exc)
            # Se der limite de taxa (429), aplica pausa automática sem travar o app
            if "429" in msg or "RESOURCE_EXHAUSTED" in msg.upper() or "QUOTA" in msg.upper():
                self._rate_limit_until = time.monotonic() + 45.0
                raise RuntimeError("Limite temporário da API atingido (429). Pausando avisos por 45s.") from exc

            # Fallback automático se o modelo/SDK não aceitar o parâmetro thinking_level
            if self._thinking_supported and ("thinking" in msg.lower() or "400" in msg):
                self._thinking_supported = False
                response = client.models.generate_content(
                    model=self.config.gemini_model,
                    contents=contents,
                    config=_make_config(False),
                )
                return (getattr(response, "text", None) or "").strip()
            raise

    def proactive_check(
        self,
        snapshot: GameSnapshot,
        trigger: CoachTrigger,
        objectives_text: str,
        capture: ScreenCapture | None = None,
        force_speak: bool = False,
    ) -> CoachDecision:
        """Avalia estado + visão e decide se o Jarvis deve falar agora."""
        if self._is_rate_limited() and not force_speak:
            return CoachDecision(speak=False, text="")

        silence_rule = (
            'O jogador pediu uma análise manual agora — responda sempre com "falar": true e uma call objetiva.'
            if force_speak
            else (
                'Se não houver nada realmente novo ou útil para dizer agora (ou se a tela estiver em menu/base '
                'e o gatilho for WAVE_CHECK), responda {"falar": false, "prioridade": "normal", "fala": ""}.'
            )
        )

        prompt = (
            f"GATILHO: {trigger.kind}\n"
            f"INSTRUÇÃO DO GATILHO: {trigger.reason}\n\n"
            f"ESTADO ATUAL DA PARTIDA:\n{snapshot.to_compact_context(objectives_text)}\n\n"
            f"SUAS ÚLTIMAS FALAS (não repita a mesma coisa):\n{self._recent_memory_block()}\n\n"
            f"{silence_rule}\n"
            'Responda ESTRITAMENTE em JSON válido com este formato:\n'
            '{"falar": true ou false, "prioridade": "alta" ou "normal", "fala": "1 ou 2 frases curtas em PT-BR"}'
        )

        parts = self._build_parts(prompt, capture=capture if trigger.needs_vision else None)
        raw = self._generate(parts, thinking_level=self.config.thinking_proactive, json_mode=True)
        decision = parse_proactive_json(raw)

        if decision.speak and not force_speak and is_repetitive(decision.text, list(self._recent_calls)):
            return CoachDecision(speak=False, text="")

        if decision.speak:
            self._recent_calls.append(f"[{snapshot.clock}] {decision.text}")
        return decision

    def answer_voice_question(
        self,
        audio_wav: bytes,
        snapshot: GameSnapshot | None,
        objectives_text: str = "",
        capture: ScreenCapture | None = None,
    ) -> str:
        """Ouve o áudio gravado do jogador, vê a tela/partida e responde em PT-BR."""
        if snapshot is not None:
            context_block = (
                f"ESTADO ATUAL DA PARTIDA:\n{snapshot.to_compact_context(objectives_text)}\n\n"
                f"SUAS ÚLTIMAS FALAS:\n{self._recent_memory_block()}"
            )
        else:
            context_block = (
                "O jogador NÃO está dentro da partida ainda (pode estar no Champ Select, tela de carregamento "
                "ou lobby do LoL). Use a imagem da tela se ela mostrar o draft/runas para responder."
            )

        prompt = (
            "O jogador segurou o botão de voz e fez uma pergunta direta para você (Jarvis).\n"
            "Ouça o áudio anexo e responda em português do Brasil com NO MÁXIMO 2 frases curtas, "
            "diretas e acionáveis (sem markdown, sem listas, texto pronto para ser falado em voz alta).\n"
            "Se o áudio estiver mudo ou inaudível, diga apenas: Não consegui ouvir direito, pode repetir?\n\n"
            f"{context_block}"
        )

        parts = self._build_parts(prompt, capture=capture, audio_wav=audio_wav)
        reply = self._generate(parts, thinking_level=self.config.thinking_voice, json_mode=False)
        if reply:
            tag = snapshot.clock if snapshot else "lobby"
            self._recent_calls.append(f"[{tag} Q&A] {reply}")
        return reply

    def generate_postgame_report(
        self,
        final_snapshot: GameSnapshot,
        match_notes: list[str],
        objectives_text: str,
    ) -> tuple[str, str]:
        """Gera (resumo_falado_2_frases, relatorio_markdown) ao fim da partida."""
        notes_block = "\n".join(f"- {n}" for n in match_notes[-15:]) if match_notes else "- Sem anotações."
        prompt = (
            "A partida terminou. Analise os números finais e as chamadas feitas durante o jogo.\n\n"
            f"ESTADO FINAL:\n{final_snapshot.to_compact_context(objectives_text)}\n\n"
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
        raw = self._generate(parts, thinking_level=self.config.thinking_postgame, json_mode=True)

        # Parse seguro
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
