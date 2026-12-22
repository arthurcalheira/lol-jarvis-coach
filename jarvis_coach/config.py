"""Carregamento e validação das configurações do Jarvis a partir do .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

VALID_THINKING_LEVELS = {"MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH"}
VALID_ROLES = {"MID", "TOP", "JUNGLE", "ADC", "SUP"}
# Apelidos para o jogador não precisar decorar o nome técnico do modelo.
CLAUDE_ALIASES = {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6", "haiku": "claude-haiku-5-5", "fable": "claude-fable-5-2"}
VALID_COACH_MODES = {"live", "helium"}


def _load_dotenv_file(env_path: Path) -> None:
    """Carrega .env usando python-dotenv ou fallback em biblioteca padrão."""
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_path, override=False)
        return
    except ImportError:
        pass

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "sim", "yes", "on", "s"}


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


def _env_float(name: str, default: float, minimum: float = 0.0, maximum: float | None = None) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = float(raw.strip().replace(",", "."))
    except ValueError:
        return default
    val = max(minimum, val)
    if maximum is not None:
        val = min(maximum, val)
    return val


def _env_keys(name: str, default: str) -> tuple[str, ...]:
    raw = os.environ.get(name, default)
    parts = [p.strip().upper() for p in raw.split(",") if p.strip()]
    return tuple(parts) if parts else tuple(p.strip().upper() for p in default.split(","))


def _env_thinking(name: str, default: str) -> str:
    raw = os.environ.get(name, default).strip().upper()
    return raw if raw in VALID_THINKING_LEVELS else default


@dataclass(frozen=True)
class Config:
    """Configuração imutável do LoL Jarvis Coach v3."""

    gemini_api_key: str

    # Modo principal: "live" (gemini-live-1 GA ~0.4s com áudio nativo) ou "helium" (streaming + TTS)
    coach_mode: str = "live"

    # Modelos (dez/2026: gemini-live-1 GA + failover automático para 503/429 no Helium)
    gemini_model: str = "gemini-helium"
    gemini_fallback_models: tuple[str, ...] = ("gemini-3.8-flash", "gemini-3.5-flash-lite")
    live_model: str = "gemini-live-1"
    live_fallback_model: str = "gemini-4-live"
    live_voice_name: str = "Orus"
    live_enable_google_search: bool = True
    live_enable_tools: bool = True

    # Níveis de raciocínio
    thinking_proactive: str = "MINIMAL"
    thinking_voice: str = "MINIMAL"
    thinking_postgame: str = "MEDIUM"

    # Estrategista: modelo forte pensando no macro em segundo plano (não atrasa nenhuma fala)
    enable_strategist: bool = True
    death_calls: bool = False  # comentar a morte na tela cinza
    strategist_model: str = "gemini-helium"
    thinking_strategist: str = "HIGH"
    strategist_interval_s: int = 90
    # Claude no lugar do Gemini só no estrategista (pago). Sem chave, fica desligado.
    # Prefixo JARVIS_ de propósito: outros programas usam ANTHROPIC_API_KEY e CLAUDE_*, e herdar deles
    # gastaria crédito sem o jogador saber.
    claude_api_key: str = ""
    claude_model: str = "claude-opus-5-6"
    claude_effort: str = "medium"
    claude_fast_model: str = "claude-haiku-5-5"  # olha a tela antes de cada call de macro e lê a wave
    claude_max_usd_per_match: float = 1.0

    # Perfil do jogador (Mono Irelia Mid + reservas Akali / Ahri)
    role: str = "MID"
    player_rank: str = "Prata/Ouro"
    main_champion: str = "Irelia"
    backup_champions: tuple[str, ...] = ("Akali", "Ahri")

    # Atalhos globais (sem CAPSLOCK por padrão para não alternar maiúsculas!)
    ptt_keys: tuple[str, ...] = ("MOUSE4", "F6")
    hands_free_keys: tuple[str, ...] = ("F7",)
    inspect_keys: tuple[str, ...] = ("MOUSE5", "F8")
    mute_keys: tuple[str, ...] = ("F9",)

    # Modo Mãos-Livres (VAD leve por RMS)
    hands_free_default: bool = False
    wake_word_required: bool = True
    vad_silence_s: float = 0.75
    vad_energy_multiplier: float = 2.6

    # Voz PT-BR para modo Helium / fallback:
    # tts_engine="auto" usa Gemini 3.8 Flash-Lite TTS (mesma voz de estúdio, entende jargões do LoL!)
    # com fallback automático para edge-tts (com fonética LoL BR) -> Windows 11 SAPI offline.
    tts_engine: str = "auto"  # "auto", "gemini", "edge"
    gemini_tts_model: str = "gemini-3.8-flash-lite-tts"
    voice_name: str = "pt-BR-AntonioNeural"
    voice_rate: str = "+14%"
    voice_volume: float = 0.85
    enable_beep: bool = True

    # Visão 720p nativa + 2 frames temporais + rastreador de minimapa a 2 FPS
    enable_vision: bool = True
    enable_minimap_tracker: bool = True
    minimap_fps: float = 2.0
    enable_lcu_draft: bool = True
    lol_install_dir: str = ""
    monitor_index: int = 1
    minimap_side: str = "right"
    minimap_ratio: float = 0.22
    minimap_auto_size: bool = True  # descobre sozinho tamanho/lado do minimapa na tela
    minimap_debug: bool = False  # salva recortes do minimapa em logs/minimapa para calibrar
    capture_backend: str = "auto"  # "auto", "mss" (janela/sem borda) ou "dxgi" (tela cheia)
    lane_max_width: int = 1280
    wave_frame_gap_s: float = 1.2
    require_lol_focus: bool = True

    # Ritmo do modo proativo (anti-spam)
    lane_check_interval_s: int = 60
    min_proactive_gap_s: int = 25
    high_gold_threshold: int = 1300
    poll_interval_s: float = 1.0

    # Persistência e API local
    save_postgame_report: bool = True
    match_log: bool = True  # logs/partidas/*_log.txt com tudo que ele viu, falou e quanto demorou
    live_api_url: str = "https://127.0.0.1:2999/liveclientdata/allgamedata"
    base_dir: Path = Path(".")

    @property
    def has_valid_api_key(self) -> bool:
        key = self.gemini_api_key.strip()
        return bool(key) and "COLE_SUA_CHAVE" not in key.upper()

    @property
    def logs_dir(self) -> Path:
        return self.base_dir / "logs" / "partidas"

    @property
    def minimap_debug_dir(self) -> Path:
        return self.base_dir / "logs" / "minimapa"

    @property
    def cache_dir(self) -> Path:
        return self.base_dir / "cache" / "voz"

    @property
    def ddragon_cache_dir(self) -> Path:
        return self.base_dir / "cache" / "ddragon"


def load_config(env_path: str | Path | None = None) -> Config:
    """Carrega configuração a partir do arquivo .env e variáveis de ambiente."""
    root = Path.cwd()
    path = Path(env_path) if env_path is not None else root / ".env"
    _load_dotenv_file(path)

    role = os.environ.get("ROLE", "MID").strip().upper()
    if role not in VALID_ROLES:
        role = "MID"

    coach_mode = os.environ.get("COACH_MODE", "live").strip().lower()
    if coach_mode not in VALID_COACH_MODES:
        coach_mode = "live"

    minimap_side = os.environ.get("MINIMAP_SIDE", "right").strip().lower()
    if minimap_side not in {"right", "left"}:
        minimap_side = "right"

    capture_backend = os.environ.get("CAPTURE_BACKEND", "auto").strip().lower()
    if capture_backend not in {"auto", "mss", "dxgi"}:
        capture_backend = "auto"

    tts_engine = os.environ.get("TTS_ENGINE", "auto").strip().lower()
    if tts_engine not in {"auto", "gemini", "edge"}:
        tts_engine = "auto"

    claude_model = os.environ.get("JARVIS_CLAUDE_MODEL", "").strip() or "opus"
    claude_fast = os.environ.get("JARVIS_CLAUDE_FAST_MODEL", "").strip() or "haiku"
    claude_effort = os.environ.get("JARVIS_CLAUDE_EFFORT", "medium").strip().lower()
    if claude_effort not in {"low", "medium", "high", "xhigh", "max"}:
        claude_effort = "medium"

    fallback_models = tuple(
        m.strip()
        for m in os.environ.get("GEMINI_FALLBACK_MODELS", "gemini-3.8-flash,gemini-3.5-flash-lite").split(",")
        if m.strip()
    ) or ("gemini-3.8-flash", "gemini-3.5-flash-lite")

    # Os limites de wave, lane e poll também corrigem quem ainda tem os valores antigos no .env.
    return Config(
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        coach_mode=coach_mode,
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-helium").strip() or "gemini-helium",
        gemini_fallback_models=fallback_models,
        live_model=os.environ.get("LIVE_MODEL", "gemini-live-1").strip() or "gemini-live-1",
        live_fallback_model=os.environ.get("LIVE_FALLBACK_MODEL", "gemini-4-live").strip() or "gemini-4-live",
        live_voice_name=os.environ.get("LIVE_VOICE_NAME", "Orus").strip() or "Orus",
        live_enable_google_search=_env_bool("LIVE_ENABLE_GOOGLE_SEARCH", True),
        live_enable_tools=_env_bool("LIVE_ENABLE_TOOLS", True),
        thinking_proactive=_env_thinking("GEMINI_THINKING_PROACTIVE", "MINIMAL"),
        thinking_voice=_env_thinking("GEMINI_THINKING_VOICE", "MINIMAL"),
        thinking_postgame=_env_thinking("GEMINI_THINKING_POSTGAME", "MEDIUM"),
        enable_strategist=_env_bool("ENABLE_STRATEGIST", True),
        death_calls=_env_bool("DEATH_CALLS", False),
        strategist_model=os.environ.get("STRATEGIST_MODEL", "gemini-helium").strip() or "gemini-helium",
        thinking_strategist=_env_thinking("GEMINI_THINKING_STRATEGIST", "HIGH"),
        strategist_interval_s=_env_int("STRATEGIST_INTERVAL_S", 90, minimum=45),
        claude_api_key=os.environ.get("JARVIS_CLAUDE_API_KEY", "").strip(),
        claude_model=CLAUDE_ALIASES.get(claude_model.lower(), claude_model),
        claude_effort=claude_effort,
        claude_fast_model=CLAUDE_ALIASES.get(claude_fast.lower(), claude_fast),
        claude_max_usd_per_match=_env_float("JARVIS_CLAUDE_MAX_USD_PER_MATCH", 1.0, minimum=0.0),
        role=role,
        player_rank=os.environ.get("PLAYER_RANK", "Prata/Ouro").strip() or "Prata/Ouro",
        main_champion=os.environ.get("MAIN_CHAMPION", "Irelia").strip() or "Irelia",
        backup_champions=tuple(
            p.strip()
            for p in os.environ.get("BACKUP_CHAMPIONS", "Akali,Ahri").split(",")
            if p.strip()
        )
        or ("Akali", "Ahri"),
        ptt_keys=_env_keys("PTT_KEYS", "MOUSE4,F6"),
        hands_free_keys=_env_keys("HANDS_FREE_KEYS", "F7"),
        inspect_keys=_env_keys("INSPECT_KEYS", "MOUSE5,F8"),
        mute_keys=_env_keys("MUTE_KEYS", "F9"),
        hands_free_default=_env_bool("HANDS_FREE_DEFAULT", False),
        wake_word_required=_env_bool("WAKE_WORD_REQUIRED", True),
        vad_silence_s=_env_float("VAD_SILENCE_S", 0.75, minimum=0.35, maximum=2.0),
        vad_energy_multiplier=_env_float("VAD_ENERGY_MULTIPLIER", 2.6, minimum=1.4, maximum=8.0),
        tts_engine=tts_engine,
        gemini_tts_model=os.environ.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts").strip()
        or "gemini-3.8-flash-lite-tts",
        voice_name=os.environ.get("VOICE_NAME", "pt-BR-AntonioNeural").strip() or "pt-BR-AntonioNeural",
        voice_rate=os.environ.get("VOICE_RATE", "+14%").strip() or "+14%",
        voice_volume=_env_float("VOICE_VOLUME", 0.85, minimum=0.0, maximum=1.0),
        enable_beep=_env_bool("ENABLE_BEEP", True),
        enable_vision=_env_bool("ENABLE_VISION", True),
        enable_minimap_tracker=_env_bool("ENABLE_MINIMAP_TRACKER", True),
        minimap_fps=_env_float("MINIMAP_FPS", 2.0, minimum=0.5, maximum=4.0),
        enable_lcu_draft=_env_bool("ENABLE_LCU_DRAFT", True),
        lol_install_dir=os.environ.get("LOL_INSTALL_DIR", "").strip(),
        monitor_index=_env_int("MONITOR_INDEX", 1, minimum=1),
        minimap_side=minimap_side,
        minimap_ratio=_env_float("MINIMAP_RATIO", 0.22, minimum=0.12, maximum=0.40),
        minimap_auto_size=_env_bool("MINIMAP_AUTO_SIZE", True),
        minimap_debug=_env_bool("MINIMAP_DEBUG", False),
        capture_backend=capture_backend,
        lane_max_width=_env_int("LANE_MAX_WIDTH", 1280, minimum=640),
        wave_frame_gap_s=_env_float("WAVE_FRAME_GAP_S", 1.2, minimum=0.8, maximum=1.2),
        require_lol_focus=_env_bool("REQUIRE_LOL_FOCUS", True),
        lane_check_interval_s=_env_int("LANE_CHECK_INTERVAL_S", 60, minimum=60),
        min_proactive_gap_s=_env_int("MIN_PROACTIVE_GAP_S", 25, minimum=10),
        high_gold_threshold=_env_int("HIGH_GOLD_THRESHOLD", 1300, minimum=500),
        poll_interval_s=_env_float("POLL_INTERVAL_S", 1.0, minimum=0.5, maximum=1.0),
        save_postgame_report=_env_bool("SAVE_POSTGAME_REPORT", True),
        match_log=_env_bool("MATCH_LOG", True),
        live_api_url=os.environ.get(
            "LIVE_API_URL", "https://127.0.0.1:2999/liveclientdata/allgamedata"
        ).strip(),
        base_dir=root,
    )
