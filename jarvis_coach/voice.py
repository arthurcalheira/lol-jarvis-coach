"""Voz PT-BR de estúdio com pronúncia nativa de jargões de LoL, 100% em RAM e <10 ms de barge-in.

Cadeia de voz à prova de falhas (R$ 0 no Free Tier):
1. Gemini 3.8 Flash-Lite TTS (`gemini-3.8-flash-lite-tts` via Interactions API) — mesma voz neural
   natural de estúdio do Gemini Live (`Orus`, `Charon` ou qualquer uma das 107 vozes nativas `pt-BR`),
   que pronuncia jargões em inglês do LoL (wave, slow push, freeze, gank, ward, BORK, spike) com
   naturalidade brasileira, mais filtro de corte de ruído final (fade-out 15 ms) e cache WAV em RAM/disco.
2. Fallback automático para `edge-tts` em RAM + `miniaudio` -> `sounddevice`, aplicando um dicionário
   fonético de LoL BR quando a voz selecionada é monolíngue (`pt-BR-AntonioNeural`) para evitar
   leituras robóticas dos termos em inglês.
3. Fallback 100% offline para a voz nativa do Windows 11 (System.Speech / SAPI PT-BR) com fonética LoL BR.

Também fornece reprodução direta de PCM 24 kHz mono (para o modo `gemini-live-1` em ~0,4s!).
"""

from __future__ import annotations

import array
import asyncio
import base64
import hashlib
import io
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Config

CURATED_JARVIS_VOICES: tuple[tuple[str, str], ...] = (
    ("Orus", "Masculina firme, calma e limpa (padrão estilo Jarvis)"),
    ("Charon", "Masculina grave, informativa e serena"),
    ("Alnilam", "Masculina decidida e direta para calls rápidas"),
    ("Fenrir", "Masculina enérgica e marcante"),
    ("Puck", "Masculina jovem, leve e ágil"),
    ("Gacrux", "Feminina madura, calma e analítica"),
    ("Kore", "Feminina firme e objetiva"),
)

_TTS_REPLACEMENTS: list[tuple[str, str]] = [
    (r"\b(\d+)\.(\d{3})g\b", r"\1\2 de ouro"),
    (r"\b(\d+)g\b", r"\1 de ouro"),
    (r"\bHP\b", "vida"),
    (r"\bTP\b", "teleporte"),
    (r"\bCD\b", "tempo de recarga"),
    (r"\bCS/min\b", "de farm por minuto"),
    (r"\bCS\b", "farm"),
    (r"\bKDA\b", "K D A"),
    (r"\bAD\b", "dano físico"),
    (r"\bAP\b", "poder de habilidade"),
    (r"\bMR\b", "resistência mágica"),
    (r"\bCC\b", "controle de grupo"),
    (r"\bJG\b", "jungler"),
    (r"\bSUP\b", "suporte"),
    (r"\bADC\b", "atirador"),
    (r"\bnv(\d+)\b", r"nível \1"),
    (r"\b(\d+)s\b", r"\1 segundos"),
]

# Dicionário fonético PT-BR aplicado APENAS em vozes monolíngues (ex: pt-BR-AntonioNeural / SAPI),
# nunca no Gemini TTS ou em vozes multilíngues que já pronunciam inglês naturalmente.
_LOL_BR_PHONETICS: list[tuple[str, str]] = [
    # Expressões compostas primeiro
    (r"\bslow\s+push\b", "slou pâsh"),
    (r"\bfast\s+push\b", "fést pâsh"),
    (r"\bhard\s+push\b", "rard pâsh"),
    (r"\bpower\s+spike\b", "páuer ispaiki"),
    (r"\bside\s+lane\b", "sáide lêine"),
    (r"\bcontrol\s+ward\b", "control uórde"),
    (r"\bpink\s+ward\b", "pinque uórde"),
    (r"\blast\s+hit\b", "lést rít"),
    (r"\ball[\s-]in\b", "ól in"),
    (r"\bteam\s*fight\b", "tím fáite"),
    (r"\bpick\s*off\b", "picófi"),
    (r"\bearly\s+game\b", "ârli guêime"),
    (r"\bmid\s+game\b", "mid guêime"),
    (r"\blate\s+game\b", "lêite guêime"),
    (r"\bsplit\s*push\b", "isplít pâsh"),
    (r"\bkill\s+window\b", "quíl uíndou"),
    (r"\bLee\s+Sin\b", "Lí Sín"),
    # Termos de wave, macro e combate
    (r"\bwaves\b", "uêives"),
    (r"\bwave\b", "uêive"),
    (r"\bfreezando\b", "frizando"),
    (r"\bfreezada\b", "frizada"),
    (r"\bfreezado\b", "frizado"),
    (r"\bfreezar\b", "frizar"),
    (r"\bfreeza\b", "friza"),
    (r"\bfreeze\b", "fríze"),
    (r"\bcrashando\b", "creshando"),
    (r"\bcrashada\b", "creshada"),
    (r"\bcrashar\b", "creshar"),
    (r"\bcrasha\b", "cresha"),
    (r"\bcrash\b", "crésh"),
    (r"\bpush\b", "pâsh"),
    (r"\bshove\b", "shâve"),
    (r"\bbounce\b", "báunce"),
    (r"\brecall\b", "ricól"),
    (r"\bgankando\b", "guencando"),
    (r"\bgankado\b", "guencado"),
    (r"\bgankar\b", "guencar"),
    (r"\bganka\b", "guenca"),
    (r"\bganks\b", "guênques"),
    (r"\bgank\b", "guênque"),
    (r"\bwardado\b", "uardado"),
    (r"\bwardada\b", "uardada"),
    (r"\bwardar\b", "uardar"),
    (r"\bwarda\b", "uarda"),
    (r"\bwards\b", "uórdes"),
    (r"\bward\b", "uórde"),
    (r"\broaming\b", "rôuming"),
    (r"\broamar\b", "rôumar"),
    (r"\broam\b", "rôum"),
    (r"\bspikes\b", "ispaikis"),
    (r"\bspike\b", "ispaiki"),
    (r"\bdaivar\b", "dáivar"),
    (r"\bdivar\b", "dáivar"),
    (r"\bdive\b", "dáive"),
    (r"\bside\b", "sáide"),
    (r"\btrades\b", "trêides"),
    (r"\btrade\b", "trêide"),
    (r"\bstacks\b", "istéques"),
    (r"\bstackar\b", "istecar"),
    (r"\bstacar\b", "istecar"),
    (r"\bstack\b", "istéque"),
    (r"\bdashes\b", "déshes"),
    (r"\bdash\b", "désh"),
    (r"\brange\b", "rêndge"),
    (r"\bpoke\b", "pôuque"),
    (r"\bpeel\b", "píl"),
    (r"\bkiting\b", "cáiting"),
    (r"\bkite\b", "cáite"),
    (r"\bdisengage\b", "disenguêidge"),
    (r"\bengage\b", "enguêidge"),
    (r"\bbaitar\b", "bêitar"),
    (r"\bbait\b", "bêite"),
    (r"\bchase\b", "tchêise"),
    (r"\bsplit\b", "isplít"),
    (r"\bsmite\b", "ismáite"),
    (r"\bignite\b", "ignáite"),
    (r"\bflash\b", "flésh"),
    (r"\bexhaust\b", "egzóste"),
    (r"\bcleanse\b", "clênze"),
    (r"\bghost\b", "gôust"),
    (r"\bburst\b", "bârst"),
    (r"\bscaling\b", "isquêiling"),
    (r"\bscale\b", "isquêil"),
    (r"\bsnowball\b", "isnouból"),
    (r"\bmatchups\b", "métchâps"),
    (r"\bmatchup\b", "métchâp"),
    (r"\bleash\b", "lísh"),
    (r"\bcheese\b", "tchíze"),
    (r"\breset\b", "rizéti"),
    (r"\boverextend\b", "ôuver extênde"),
    (r"\bBotRK\b", "bórqui"),
    (r"\bBORK\b", "bórqui"),
    (r"\bQSS\b", "quê ésse ésse"),
    (r"\bjungler\b", "jângler"),
    (r"\bjungle\b", "jângou"),
    (r"\blane\b", "lêine"),
    (r"\bminions\b", "mínions"),
    (r"\bminion\b", "mínion"),
    (r"\bearly\b", "ârli"),
    (r"\blate\b", "lêite"),
    (r"\bprio\b", "prío"),
    # Campeões comuns no Mid (evita sílaba tônica errada em vozes PT-BR simples)
    (r"\bIrelia\b", "Irélia"),
    (r"\bAkali\b", "Acáli"),
    (r"\bAhri\b", "Ári"),
    (r"\bYasuo\b", "Yásuo"),
    (r"\bYone\b", "Yône"),
    (r"\bSyndra\b", "Síndra"),
    (r"\bOrianna\b", "Oriâna"),
    (r"\bLeBlanc\b", "Leblânc"),
    (r"\bHwei\b", "Ruêi"),
]


def needs_ptbr_lol_phonetics(voice_name: str) -> bool:
    """Vozes monolíngues (ex: pt-BR-AntonioNeural) se beneficiam da adaptação fonética de LoL BR."""
    return "multilingual" not in (voice_name or "").lower()


def apply_lol_ptbr_phonetics(text: str) -> str:
    """Adapta jargões de LoL em inglês para pronúncia natural em motores TTS monolíngues PT-BR."""
    out = text
    for pattern, repl in _LOL_BR_PHONETICS:
        out = re.sub(pattern, repl, out, flags=re.IGNORECASE)
    return out


def sanitize_for_tts(text: str, apply_lol_phonetics: bool = False) -> str:
    """Limpa markdown, expande siglas e (opcionalmente) adapta jargões de LoL para vozes monolíngues."""
    cleaned = text.strip()
    cleaned = re.sub(r"[*_`#>~]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    for pattern, repl in _TTS_REPLACEMENTS:
        cleaned = re.sub(pattern, repl, cleaned, flags=re.IGNORECASE)
    if apply_lol_phonetics:
        cleaned = apply_lol_ptbr_phonetics(cleaned)
    return cleaned.strip()


def trim_tts_tail_artifact(pcm_bytes: bytes, sample_rate: int = 24000, channels: int = 1) -> bytes:
    """Remove chiado residual no final de respostas do Gemini 3.8 TTS e aplica fade-out suave de 15 ms."""
    frame_bytes = max(2, channels * 2)
    usable = len(pcm_bytes) - (len(pcm_bytes) % frame_bytes)
    if usable <= frame_bytes * 4:
        return pcm_bytes[:usable]

    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    total_frames = len(samples) // channels
    block_frames = max(1, int(sample_rate * 0.010))  # blocos de 10 ms

    # Analisa apenas os últimos 360 ms (custo <0.3 ms) para detectar "fala -> pausa curta -> ruído final"
    window_blocks = min(36, total_frames // block_frames)
    if window_blocks >= 6:
        start_frame = total_frames - (window_blocks * block_frames)
        rms_list: list[float] = []
        for b in range(window_blocks):
            s0 = (start_frame + b * block_frames) * channels
            s1 = s0 + block_frames * channels
            acc = 0
            for v in samples[s0:s1]:
                acc += v * v
            rms_list.append(math.sqrt(acc / float(max(1, s1 - s0))))

        # 1) Procura uma pausa de silêncio (>=30 ms, rms < 180) seguida por chiado curto (<=140 ms) no fim
        cut_block = window_blocks
        quiet_run = 0
        for idx in range(window_blocks - 1, -1, -1):
            if rms_list[idx] < 180.0:
                quiet_run += 1
            else:
                if quiet_run >= 3 and (window_blocks - (idx + 1 + quiet_run)) <= 14:
                    # Verifica se antes dessa pausa havia fala real (rms >= 320)
                    if any(r >= 320.0 for r in rms_list[: idx + 1]):
                        cut_block = min(window_blocks, idx + 2)
                        break
                quiet_run = 0

        # 2) Apara silêncio puro sobrando no final deixando 20 ms de respiro
        while cut_block > 2 and rms_list[cut_block - 1] < 140.0 and rms_list[cut_block - 2] < 140.0:
            cut_block -= 1

        new_total_frames = start_frame + cut_block * block_frames
        if 0 < new_total_frames < total_frames:
            del samples[new_total_frames * channels :]
            total_frames = new_total_frames

    # 3) Fade-out suave nos últimos 15 ms para eliminar qualquer estalo/click ao encerrar o stream
    fade_frames = min(total_frames, max(1, int(sample_rate * 0.015)))
    fade_start = total_frames - fade_frames
    for f in range(fade_frames):
        gain = (fade_frames - 1 - f) / float(max(1, fade_frames))
        base = (fade_start + f) * channels
        for ch in range(channels):
            samples[base + ch] = int(samples[base + ch] * gain)

    return samples.tobytes()


def encode_pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 24000, channels: int = 1) -> bytes:
    """Empacota PCM16 little-endian em um buffer WAV na memória (para cache em disco)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def decode_wav_to_pcm16(wav_bytes: bytes) -> tuple[bytes, int, int] | None:
    """Extrai (pcm16_bytes, sample_rate, channels) de um buffer WAV na memória."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            if wf.getsampwidth() != 2:
                return None
            return wf.readframes(wf.getnframes()), int(wf.getframerate()), int(wf.getnchannels())
    except Exception:
        return None


def _extract_interaction_audio_b64(data: dict[str, Any]) -> tuple[str | None, str]:
    """Localiza o áudio base64 e o mime_type na resposta JSON da Interactions API.

    Na REST API bruta (`POST /v1beta/interactions`), o áudio vem em:
    `steps[]` (type == "model_output") -> `content[]` (type == "audio") -> `.data`.
    Também aceita `output_audio` (SDK), `outputs[]` e busca recursiva de segurança.
    """
    out_audio = data.get("output_audio")
    if isinstance(out_audio, dict) and out_audio.get("data"):
        return str(out_audio["data"]), str(out_audio.get("mime_type") or out_audio.get("mimeType") or "audio/wav")

    # Formato REST oficial do Gemini 3.8 TTS: steps[].content[] (pega o último bloco de áudio)
    found_in_steps: list[tuple[str, str]] = []
    for step in data.get("steps") or []:
        if not isinstance(step, dict):
            continue
        step_type = str(step.get("type") or "")
        if step_type and step_type not in {"model_output", "audio", "output"}:
            continue
        smime = str(step.get("mime_type") or step.get("mimeType") or "")
        if (step_type == "audio" or smime.startswith("audio/")) and step.get("data"):
            found_in_steps.append((str(step["data"]), smime or "audio/wav"))
        for sub in step.get("content") or []:
            if not isinstance(sub, dict):
                continue
            cmime = str(sub.get("mime_type") or sub.get("mimeType") or "")
            if (sub.get("type") == "audio" or cmime.startswith("audio/")) and sub.get("data"):
                found_in_steps.append((str(sub["data"]), cmime or "audio/wav"))
    if found_in_steps:
        return found_in_steps[-1]

    # Formato alternativo: outputs[]
    found_in_outputs: list[tuple[str, str]] = []
    for item in data.get("outputs") or []:
        if not isinstance(item, dict):
            continue
        mime = str(item.get("mime_type") or item.get("mimeType") or "")
        if (item.get("type") == "audio" or mime.startswith("audio/")) and item.get("data"):
            found_in_outputs.append((str(item["data"]), mime or "audio/wav"))
        for sub in item.get("content") or []:
            if not isinstance(sub, dict):
                continue
            smime = str(sub.get("mime_type") or sub.get("mimeType") or "")
            if (sub.get("type") == "audio" or smime.startswith("audio/")) and sub.get("data"):
                found_in_outputs.append((str(sub["data"]), smime or "audio/wav"))
    if found_in_outputs:
        return found_in_outputs[-1]

    # Busca recursiva limitada (protege contra pequenas mudanças de schema futuro)
    def _walk(node: Any, depth: int = 0) -> tuple[str | None, str]:
        if depth > 6:
            return None, ""
        if isinstance(node, dict):
            mime = str(node.get("mime_type") or node.get("mimeType") or "")
            if (node.get("type") == "audio" or mime.startswith("audio/")) and isinstance(node.get("data"), str) and node["data"]:
                return node["data"], mime or "audio/wav"
            for val in node.values():
                if isinstance(val, (dict, list)):
                    hit = _walk(val, depth + 1)
                    if hit[0]:
                        return hit
        elif isinstance(node, list):
            for elem in reversed(node):
                if isinstance(elem, (dict, list)):
                    hit = _walk(elem, depth + 1)
                    if hit[0]:
                        return hit
        return None, ""

    return _walk(data)


def synthesize_gemini_tts_audio(
    text: str,
    api_key: str,
    model: str = "gemini-3.8-flash-lite-tts",
    voice_name: str = "Orus",
    timeout_s: float = 12.0,
) -> tuple[tuple[bytes, int, int] | None, str | None, int | None]:
    """Sintetiza fala PT-BR natural via Gemini 3.8 TTS (Interactions API, Free Tier R$ 0).

    Retorna `((pcm16_bytes, sample_rate, channels) | None, erro_ou_None, http_status_ou_None)`.
    Usa apenas `urllib.request` da biblioteca padrão (100% compatível com Python 3.15).
    """
    spoken = sanitize_for_tts(text, apply_lol_phonetics=False)
    if not spoken:
        return None, None, None
    if not api_key or "COLE_SUA_CHAVE" in api_key.upper():
        return None, "GEMINI_API_KEY ausente.", None

    payload = {
        "model": model,
        "input": [
            {
                "type": "user_input",
                "content": [
                    {
                        "type": "text",
                        "text": spoken,
                        "annotations": [
                            {
                                "type": "speech_metadata",
                                "style": (
                                    "Brazilian Portuguese esports coach in Jarvis style: calm, firm, crisp "
                                    "and brisk; pronounce English League of Legends jargon naturally as a "
                                    "Brazilian Challenger player on Discord"
                                ),
                            }
                        ],
                    }
                ],
            }
        ],
        "response_format": {"type": "audio"},
        "generation_config": {
            "speech_config": [{"voice": voice_name}],
        },
    }

    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="ignore")[:180]
        except Exception:
            pass
        return None, f"Gemini TTS HTTP {exc.code}: {detail or exc.reason}", int(exc.code)
    except Exception as exc:
        return None, f"Gemini TTS falhou ({type(exc).__name__}: {exc})", None

    b64_data, mime = _extract_interaction_audio_b64(body if isinstance(body, dict) else {})
    if not b64_data:
        keys = list(body.keys()) if isinstance(body, dict) else []
        return None, f"Gemini TTS retornou resposta sem áudio (chaves: {keys}).", None

    try:
        raw_audio = base64.b64decode(b64_data)
    except Exception as exc:
        return None, f"Gemini TTS base64 inválido: {exc}", None

    if raw_audio[:4] == b"RIFF":
        decoded = decode_wav_to_pcm16(raw_audio)
        if decoded is None:
            return None, "Gemini TTS retornou WAV inválido.", None
        pcm_bytes, sample_rate, channels = decoded
    elif "mpeg" in mime.lower() or "mp3" in mime.lower():
        decoded = decode_mp3_to_pcm16(raw_audio)
        if decoded is None:
            return None, "Falha ao decodificar MP3 do Gemini TTS.", None
        pcm_bytes, sample_rate, channels = decoded
    else:
        rate_match = re.search(r"rate=(\d+)", mime)
        sample_rate = int(rate_match.group(1)) if rate_match else 24000
        channels = 1
        pcm_bytes = raw_audio

    clean_pcm = trim_tts_tail_artifact(pcm_bytes, sample_rate=sample_rate, channels=channels)
    return (clean_pcm, sample_rate, channels), None, 200


def list_gemini_ptbr_voices(
    api_key: str,
    page_size: int = 50,
    timeout_s: float = 8.0,
) -> tuple[list[dict[str, str]], str | None]:
    """Lista vozes nativas `pt-BR` da Extended Voice Library do Google (usáveis no Live e no 3.8 TTS)."""
    if not api_key or "COLE_SUA_CHAVE" in api_key.upper():
        return [], "GEMINI_API_KEY não configurada."

    url = f"https://generativelanguage.googleapis.com/v1beta/voices?language_code=pt-BR&page_size={int(page_size)}"
    req = urllib.request.Request(
        url,
        headers={"x-goog-api-key": api_key},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return [], f"HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        return [], f"{type(exc).__name__}: {exc}"

    voices_out: list[dict[str, str]] = []
    for item in data.get("voices") or []:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("voiceId") or item.get("id") or item.get("name") or "").strip()
        if not vid:
            continue
        if vid.startswith("voices/"):
            vid = vid.split("/", 1)[1]
        voices_out.append(
            {
                "id": vid,
                "display_name": str(item.get("displayName") or item.get("display_name") or vid),
                "gender": str(item.get("gender") or ""),
                "description": str(item.get("description") or ""),
            }
        )
    return voices_out, None


def scale_pcm16(pcm_bytes: bytes, volume: float) -> bytes:
    """Aplica ganho de volume seguro em PCM16 little-endian usando array C nativo."""
    vol = max(0.0, min(1.0, float(volume)))
    if vol >= 0.99 or not pcm_bytes:
        return pcm_bytes
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if vol <= 0.01:
        return b"\x00" * usable
    for i in range(len(samples)):
        val = int(samples[i] * vol)
        if val > 32767:
            val = 32767
        elif val < -32768:
            val = -32768
        samples[i] = val
    return samples.tobytes()


async def _synthesize_edge_tts_bytes_async(text: str, voice: str, rate: str) -> bytes:
    import edge_tts

    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    chunks: list[bytes] = []
    async for chunk in communicate.stream():
        if chunk.get("type") == "audio":
            data = chunk.get("data")
            if data:
                chunks.append(data)
    return b"".join(chunks)


def synthesize_mp3_bytes(text: str, voice: str, rate: str) -> tuple[bytes | None, str | None]:
    """Retorna (mp3_bytes, erro_ou_None) gerados via edge-tts diretamente na RAM."""
    spoken = sanitize_for_tts(text, apply_lol_phonetics=needs_ptbr_lol_phonetics(voice))
    if not spoken:
        return None, None
    try:
        data = asyncio.run(_synthesize_edge_tts_bytes_async(spoken, voice=voice, rate=rate))
        if not data:
            return None, "edge-tts retornou áudio vazio."
        return data, None
    except Exception as exc:
        return None, f"edge-tts falhou ({type(exc).__name__}: {exc})"


def decode_mp3_to_pcm16(mp3_bytes: bytes) -> tuple[bytes, int, int] | None:
    """Decodifica MP3 em memória para (pcm16_bytes, sample_rate, channels) usando miniaudio."""
    try:
        import miniaudio

        decoded = miniaudio.decode(mp3_bytes, output_format=miniaudio.SampleFormat.SIGNED16)
        return bytes(decoded.samples), int(decoded.sample_rate), int(decoded.nchannels)
    except Exception:
        return None


def play_beep(freq_hz: int = 780, duration_ms: int = 55, enabled: bool = True) -> None:
    """Sinal sonoro sutil no Windows para confirmar início/fim do Push-to-Talk."""
    if not enabled or sys.platform != "win32":
        return

    def _run() -> None:
        try:
            import winsound

            winsound.Beep(freq_hz, duration_ms)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


class LivePCMPlayer:
    """Toca chunks PCM16 em tempo real (24 kHz mono do Gemini 4 Live) com barge-in em <10 ms."""

    def __init__(self, sample_rate: int = 24000, volume: float = 0.85) -> None:
        self.sample_rate = sample_rate
        self.volume = volume
        self._queue: queue.Queue[tuple[int, bytes] | None] = queue.Queue()
        self._stop_event = threading.Event()
        self._is_playing = threading.Event()
        self._clear_generation = 0
        self._gen_lock = threading.Lock()
        self._stream: Any | None = None
        self._worker = threading.Thread(target=self._run, name="jarvis-pcm-out", daemon=True)
        self._worker.start()

    @property
    def is_playing(self) -> bool:
        return self._is_playing.is_set()

    def push_pcm(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes or self._stop_event.is_set():
            return
        # Cada pedaço leva a geração em que nasceu: um corte descarta os velhos, nunca o começo do novo.
        self._queue.put((self._clear_generation, pcm_bytes))

    def clear(self) -> None:
        """Barge-in instantâneo: descarta fila e corta reprodução em <10 ms."""
        with self._gen_lock:
            self._clear_generation += 1
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except queue.Empty:
                break
        stream = self._stream
        if stream is not None:
            try:
                stream.abort()
            except Exception:
                pass
        self._is_playing.clear()

    def close(self) -> None:
        self.clear()
        self._stop_event.set()
        self._queue.put(None)
        self._worker.join(timeout=1.5)

    def _run(self) -> None:
        try:
            import sounddevice as sd
        except ImportError:
            # Consome fila silenciosamente se sounddevice não estiver instalado (ex: CI Linux)
            while not self._stop_event.is_set():
                item = self._queue.get()
                self._queue.task_done()
                if item is None:
                    break
            return

        carried: tuple[int, bytes] | None = None  # 1º pedaço de uma fala nova achado no fim da anterior
        while not self._stop_event.is_set():
            item, carried = carried, None
            if item is None:
                try:
                    item = self._queue.get(timeout=0.15)
                except queue.Empty:
                    self._is_playing.clear()
                    continue
                self._queue.task_done()
                if item is None:
                    break
            my_gen, first_chunk = item
            if my_gen != self._clear_generation:
                continue

            self._is_playing.set()
            stream = None
            try:
                stream = sd.RawOutputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=1024,
                )
                self._stream = stream
                stream.start()
                stream.write(scale_pcm16(first_chunk, self.volume))

                while not self._stop_event.is_set() and self._clear_generation == my_gen:
                    try:
                        # 0.85s absorve oscilação de Wi-Fi sem fechar/reabrir o stream no meio da frase
                        item = self._queue.get(timeout=0.85)
                    except queue.Empty:
                        break
                    self._queue.task_done()
                    if item is None:
                        self._stop_event.set()
                        break
                    if item[0] != my_gen or self._clear_generation != my_gen:
                        carried = item
                        break
                    stream.write(scale_pcm16(item[1], self.volume))
            except Exception as exc:
                if self._clear_generation == my_gen:  # senão foi só o corte de voz abortando o stream
                    print(f"[AVISO VOZ] Erro no stream PCM Live: {exc}", flush=True)
            finally:
                self._stream = None
                if stream is not None:
                    try:
                        stream.stop()
                        stream.close()
                    except Exception:
                        pass
                self._is_playing.clear()


@dataclass
class _SpeechJob:
    text: str
    cache_key: str | None = None
    interrupt: bool = False
    expires_at: float = float("inf")


class JarvisSpeaker:
    """Fila de fala assíncrona com Gemini 3.8 TTS em RAM, fallback Edge TTS (fonética LoL) e Windows SAPI."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._queue: queue.Queue[_SpeechJob | None] = queue.Queue()
        self._ram_cache: dict[str, bytes] = {}
        self._pcm_ram_cache: dict[str, tuple[bytes, int, int]] = {}
        self._gemini_tts_cooldown_until: float = 0.0
        self._last_engine_used: str = ""
        self._stop_event = threading.Event()
        self._interrupt_event = threading.Event()
        self._is_speaking = threading.Event()
        self._active_lock = threading.Lock()
        self._current_proc: subprocess.Popen[bytes] | None = None
        self._current_sd_stream: Any | None = None
        self._worker = threading.Thread(target=self._run_worker, name="jarvis-voice", daemon=True)
        self._worker.start()

    @property
    def is_speaking(self) -> bool:
        """Falando, gerando o áudio ou com frase na fila (tudo isso conta como ocupado)."""
        return self._is_speaking.is_set() or self._pending_jobs > 0

    @property
    def _pending_jobs(self) -> int:
        return self._queue.unfinished_tasks

    @property
    def last_engine_used(self) -> str:
        return self._last_engine_used

    def _can_try_gemini_tts(self) -> bool:
        return (
            self.config.tts_engine in {"auto", "gemini"}
            and self.config.has_valid_api_key
            and time.monotonic() >= self._gemini_tts_cooldown_until
        )

    def speak(
        self, text: str, interrupt: bool = False, cache_key: str | None = None, ttl_s: float | None = None
    ) -> None:
        """Põe uma frase na fila. Com `ttl_s`, ela é descartada se não começar a tocar a tempo."""
        cleaned = text.strip()
        if not cleaned:
            return
        if interrupt:
            self.interrupt()
        expires_at = time.monotonic() + ttl_s if ttl_s is not None else float("inf")
        self._queue.put(_SpeechJob(cleaned, cache_key, interrupt, expires_at))

    def prewarm_phrase(self, cache_key: str, text: str) -> None:
        """Pré-gera uma frase tática recorrente em background para resposta em <20 ms."""
        def _bg() -> None:
            job = _SpeechJob(text=text, cache_key=cache_key)
            if self._can_try_gemini_tts():
                pcm, _, _ = self._resolve_gemini_pcm(job)
                if pcm is not None:
                    return
            self._resolve_mp3_bytes(job)

        threading.Thread(target=_bg, daemon=True).start()

    def interrupt(self) -> None:
        """Corta a fala atual e limpa a fila em <10 ms (barge-in)."""
        self._interrupt_event.set()
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except queue.Empty:
                break
        with self._active_lock:
            if self._current_sd_stream is not None:
                try:
                    self._current_sd_stream.abort()
                except Exception:
                    pass
            if self._current_proc is not None and self._current_proc.poll() is None:
                try:
                    self._current_proc.terminate()
                except Exception:
                    pass

    def wait_idle(self, timeout_s: float = 15.0) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not self.is_speaking:
                return
            time.sleep(0.04)

    def close(self) -> None:
        self.interrupt()
        self._stop_event.set()
        self._queue.put(None)
        self._worker.join(timeout=2.0)

    def _resolve_gemini_pcm(
        self, job: _SpeechJob
    ) -> tuple[tuple[bytes, int, int] | None, str | None, int | None]:
        """Resolve áudio PCM16 via Gemini 3.8 TTS (com cache WAV em RAM/disco para frases fixas)."""
        model = self.config.gemini_tts_model
        voice = self.config.live_voice_name

        if job.cache_key:
            sig = hashlib.sha1(f"gem:{model}:{voice}:{job.text}".encode()).hexdigest()[:12]
            mem_id = f"{job.cache_key}_{sig}"
            if mem_id in self._pcm_ram_cache:
                return self._pcm_ram_cache[mem_id], None, 200

            self.config.cache_dir.mkdir(parents=True, exist_ok=True)
            cached_path = self.config.cache_dir / f"{mem_id}.wav"
            if cached_path.exists() and cached_path.stat().st_size > 44:
                decoded = decode_wav_to_pcm16(cached_path.read_bytes())
                if decoded is not None:
                    self._pcm_ram_cache[mem_id] = decoded
                    return decoded, None, 200

            decoded, err, status = synthesize_gemini_tts_audio(
                job.text,
                api_key=self.config.gemini_api_key,
                model=model,
                voice_name=voice,
            )
            if decoded is not None:
                self._pcm_ram_cache[mem_id] = decoded
                try:
                    cached_path.write_bytes(encode_pcm16_to_wav(*decoded))
                except OSError:
                    pass
            return decoded, err, status

        return synthesize_gemini_tts_audio(
            job.text,
            api_key=self.config.gemini_api_key,
            model=model,
            voice_name=voice,
        )

    def _resolve_mp3_bytes(self, job: _SpeechJob) -> tuple[bytes | None, str | None]:
        if job.cache_key:
            sig = hashlib.sha1(f"{self.config.voice_name}:{self.config.voice_rate}:{job.text}".encode()).hexdigest()[:12]
            mem_id = f"{job.cache_key}_{sig}"
            if mem_id in self._ram_cache:
                return self._ram_cache[mem_id], None

            self.config.cache_dir.mkdir(parents=True, exist_ok=True)
            cached_path = self.config.cache_dir / f"{mem_id}.mp3"
            if cached_path.exists() and cached_path.stat().st_size > 0:
                data = cached_path.read_bytes()
                self._ram_cache[mem_id] = data
                return data, None

            data, err = synthesize_mp3_bytes(job.text, self.config.voice_name, self.config.voice_rate)
            if data:
                self._ram_cache[mem_id] = data
                try:
                    cached_path.write_bytes(data)
                except OSError:
                    pass
            return data, err

        return synthesize_mp3_bytes(job.text, self.config.voice_name, self.config.voice_rate)

    def _run_worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                job = self._queue.get(timeout=0.15)
            except queue.Empty:
                continue
            if job is None:
                self._queue.task_done()
                break

            self._interrupt_event.clear()
            try:
                self._process_job(job)
            except Exception as exc:
                # Sem isto, um erro qualquer matava esta thread e o Jarvis ficava mudo até reiniciar.
                print(f"[AVISO VOZ] Falha ao falar: {type(exc).__name__}: {exc}", flush=True)
            finally:
                self._is_speaking.clear()
                self._queue.task_done()

    def _should_drop(self, job: _SpeechJob) -> bool:
        return self._interrupt_event.is_set() or time.monotonic() > job.expires_at

    def _process_job(self, job: _SpeechJob) -> None:
        # 1) Caminho principal: Gemini 3.8 Flash-Lite TTS (voz natural de estúdio + jargões de LoL!)
        if self._can_try_gemini_tts():
            pcm_tuple, gemini_err, status = self._resolve_gemini_pcm(job)
            if pcm_tuple is None and gemini_err:
                if status in {400, 403, 404, 429, 500, 502, 503, 504}:
                    cooldown = 180.0 if status in {403, 404} else 60.0
                    self._gemini_tts_cooldown_until = time.monotonic() + cooldown
                print(f"[AVISO VOZ] {gemini_err} -> usando fallback Edge TTS.", flush=True)
            if self._should_drop(job):
                return
            if pcm_tuple is not None:
                self._is_speaking.set()
                self._last_engine_used = f"{self.config.gemini_tts_model} ({self.config.live_voice_name})"
                if not self._play_pcm16_in_memory(*pcm_tuple) and not self._play_wav_short_temp_fallback(*pcm_tuple):
                    self._last_engine_used = "windows-sapi"
                    self._play_windows_sapi(job.text)
                return

        # 2) Fallback: edge-tts em RAM (com fonética LoL BR para vozes monolíngues) -> Windows SAPI
        if self._should_drop(job):
            return
        mp3_bytes, tts_err = self._resolve_mp3_bytes(job)
        if self._should_drop(job):
            return
        self._is_speaking.set()
        if mp3_bytes:
            self._last_engine_used = f"edge-tts ({self.config.voice_name})"
            if self._play_mp3_in_memory(mp3_bytes) or self._play_mp3_short_temp_fallback(mp3_bytes):
                return
            print("[AVISO VOZ] Reprodução MP3 falhou; usando voz nativa do Windows.", flush=True)
        elif tts_err:
            print(f"[AVISO VOZ] {tts_err} -> usando voz nativa do Windows.", flush=True)
        self._last_engine_used = "windows-sapi"
        self._play_windows_sapi(job.text)

    def _play_pcm16_in_memory(self, pcm_bytes: bytes, sample_rate: int, channels: int) -> bool:
        """Toca PCM16 direto na RAM via sounddevice com corte imediato (<10 ms) em barge-in."""
        try:
            import sounddevice as sd
        except ImportError:
            return False

        scaled = scale_pcm16(pcm_bytes, self.config.voice_volume)
        frame_bytes = max(2, channels * 2)
        chunk_frames = max(512, sample_rate // 20)  # blocos de ~50 ms para corte imediato
        step = chunk_frames * frame_bytes

        stream = None
        try:
            stream = sd.RawOutputStream(
                samplerate=sample_rate,
                channels=channels,
                dtype="int16",
                blocksize=chunk_frames,
            )
            with self._active_lock:
                self._current_sd_stream = stream
            stream.start()
            for offset in range(0, len(scaled), step):
                if self._interrupt_event.is_set() or self._stop_event.is_set():
                    break
                stream.write(scaled[offset : offset + step])
            return True
        except Exception as exc:
            if self._interrupt_event.is_set():
                return True  # foi o corte de voz que abortou o stream; não toca de novo no plano B
            print(f"[AVISO VOZ] Falha no sounddevice: {exc}", flush=True)
            return False
        finally:
            with self._active_lock:
                self._current_sd_stream = None
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass

    def _play_mp3_in_memory(self, mp3_bytes: bytes) -> bool:
        """Caminho fallback MP3: decodifica na RAM (miniaudio) e toca no sounddevice (<10 ms barge-in)."""
        decoded = decode_mp3_to_pcm16(mp3_bytes)
        if decoded is None:
            return False
        return self._play_pcm16_in_memory(*decoded)

    def _play_wav_short_temp_fallback(self, pcm_bytes: bytes, sample_rate: int, channels: int) -> bool:
        """Fallback seguro em WAV curto caso sounddevice não esteja disponível."""
        wav_bytes = encode_pcm16_to_wav(scale_pcm16(pcm_bytes, self.config.voice_volume), sample_rate, channels)
        fd, raw_path = tempfile.mkstemp(prefix="jv_", suffix=".wav", dir=tempfile.gettempdir())
        os.close(fd)
        tmp_path = Path(raw_path)
        try:
            tmp_path.write_bytes(wav_bytes)
            if sys.platform == "win32":
                return self._play_windows_mci(tmp_path, media_type="waveaudio")
            return self._play_posix(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def _play_mp3_short_temp_fallback(self, mp3_bytes: bytes) -> bool:
        """Fallback seguro em arquivo curto no tempdir (evita o bug de 127 chars do MCI)."""
        fd, raw_path = tempfile.mkstemp(prefix="jv_", suffix=".mp3", dir=tempfile.gettempdir())
        os.close(fd)
        tmp_path = Path(raw_path)
        try:
            tmp_path.write_bytes(mp3_bytes)
            if sys.platform == "win32":
                return self._play_windows_mci(tmp_path, media_type="mpegvideo")
            return self._play_posix(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def _play_windows_mci(self, audio_path: Path, media_type: str = "mpegvideo") -> bool:
        import ctypes

        mci = ctypes.windll.winmm.mciSendStringW
        alias = f"jv_{int(time.monotonic() * 1000) % 100000}"
        buf = ctypes.create_unicode_buffer(128)
        vol = int(max(0.0, min(1.0, self.config.voice_volume)) * 1000)
        safe_path = str(audio_path.resolve()).replace('"', "")

        if mci(f'open "{safe_path}" type {media_type} alias {alias}', None, 0, None) != 0:
            return False
        try:
            if media_type == "mpegvideo":
                mci(f"setaudio {alias} volume to {vol}", None, 0, None)
            if mci(f"play {alias}", None, 0, None) != 0:
                return False
            while not self._interrupt_event.is_set() and not self._stop_event.is_set():
                mci(f"status {alias} mode", buf, len(buf), None)
                if buf.value.strip().lower() != "playing":
                    break
                time.sleep(0.04)
            mci(f"stop {alias}", None, 0, None)
            return True
        finally:
            mci(f"close {alias}", None, 0, None)

    def _play_windows_sapi(self, text: str) -> bool:
        """Fallback 100% offline usando System.Speech do próprio Windows 11 (texto via stdin seguro)."""
        if sys.platform != "win32":
            return False
        spoken = sanitize_for_tts(text, apply_lol_phonetics=True)
        if not spoken:
            return False
        vol = int(max(0.0, min(1.0, self.config.voice_volume)) * 100)
        ps_script = (
            "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
            "$t = [Console]::In.ReadToEnd(); "
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.Volume = {vol}; $s.Rate = 2; "
            "$v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'pt*' } | Select-Object -First 1; "
            "if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }; "
            "if ($t) { $s.Speak($t) };"
        )
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with self._active_lock:
                self._current_proc = proc
            if proc.stdin is not None:
                try:
                    proc.stdin.write(spoken.encode("utf-8"))
                    proc.stdin.close()
                except Exception:
                    pass
            while proc.poll() is None:
                if self._interrupt_event.is_set() or self._stop_event.is_set():
                    proc.terminate()
                    break
                time.sleep(0.04)
            return True
        except Exception as exc:
            print(f"[AVISO VOZ] Fallback SAPI do Windows falhou: {exc}", flush=True)
            return False
        finally:
            with self._active_lock:
                self._current_proc = None

    def _play_posix(self, mp3_path: Path) -> bool:
        cmd: list[str] | None = None
        if sys.platform == "darwin" and shutil.which("afplay"):
            cmd = ["afplay", "-v", str(self.config.voice_volume), str(mp3_path)]
        elif shutil.which("ffplay"):
            vol = int(self.config.voice_volume * 100)
            cmd = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-volume", str(vol), str(mp3_path)]
        elif shutil.which("mpg123"):
            cmd = ["mpg123", "-q", str(mp3_path)]
        if cmd is None:
            return False

        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with self._active_lock:
            self._current_proc = proc
        try:
            while proc.poll() is None:
                if self._interrupt_event.is_set() or self._stop_event.is_set():
                    proc.terminate()
                    break
                time.sleep(0.04)
            return True
        finally:
            with self._active_lock:
                self._current_proc = None
