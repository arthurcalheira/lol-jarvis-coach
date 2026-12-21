"""Carregamento e validação das configurações do Jarvis a partir do .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

VALID_THINKING_LEVELS = {"MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH"}
VALID_ROLES = {"MID", "TOP", "JUNGLE", "ADC", "SUP"}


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
    """Configuração imutável do LoL Jarvis Coach."""

    gemini_api_key: str
    gemini_model: str = "gemini-helium"
    thinking_proactive: str = "MINIMAL"
    thinking_voice: str = "LOW"
    thinking_postgame: str = "MEDIUM"

    role: str = "MID"
    player_rank: str = "Prata/Ouro"

    ptt_keys: tuple[str, ...] = ("MOUSE4", "CAPSLOCK")
    inspect_keys: tuple[str, ...] = ("MOUSE5", "F8")
    mute_keys: tuple[str, ...] = ("F9",)

    voice_name: str = "pt-BR-AntonioNeural"
    voice_rate: str = "+12%"
    voice_volume: float = 0.85
    enable_beep: bool = True

    enable_vision: bool = True
    monitor_index: int = 1
    minimap_side: str = "right"
    minimap_ratio: float = 0.22

    lane_check_interval_s: int = 35
    macro_check_interval_s: int = 55
    min_proactive_gap_s: int = 25
    high_gold_threshold: int = 1300
    poll_interval_s: float = 1.5

    save_postgame_report: bool = True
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
    def cache_dir(self) -> Path:
        return self.base_dir / "cache" / "voz"


def load_config(env_path: str | Path | None = None) -> Config:
    """Carrega configuração a partir do arquivo .env e variáveis de ambiente."""
    root = Path.cwd()
    path = Path(env_path) if env_path is not None else root / ".env"
    _load_dotenv_file(path)

    role = os.environ.get("ROLE", "MID").strip().upper()
    if role not in VALID_ROLES:
        role = "MID"

    minimap_side = os.environ.get("MINIMAP_SIDE", "right").strip().lower()
    if minimap_side not in {"right", "left"}:
        minimap_side = "right"

    return Config(
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-helium").strip() or "gemini-helium",
        thinking_proactive=_env_thinking("GEMINI_THINKING_PROACTIVE", "MINIMAL"),
        thinking_voice=_env_thinking("GEMINI_THINKING_VOICE", "LOW"),
        thinking_postgame=_env_thinking("GEMINI_THINKING_POSTGAME", "MEDIUM"),
        role=role,
        player_rank=os.environ.get("PLAYER_RANK", "Prata/Ouro").strip() or "Prata/Ouro",
        ptt_keys=_env_keys("PTT_KEYS", "MOUSE4,CAPSLOCK"),
        inspect_keys=_env_keys("INSPECT_KEYS", "MOUSE5,F8"),
        mute_keys=_env_keys("MUTE_KEYS", "F9"),
        voice_name=os.environ.get("VOICE_NAME", "pt-BR-AntonioNeural").strip() or "pt-BR-AntonioNeural",
        voice_rate=os.environ.get("VOICE_RATE", "+12%").strip() or "+12%",
        voice_volume=_env_float("VOICE_VOLUME", 0.85, minimum=0.0, maximum=1.0),
        enable_beep=_env_bool("ENABLE_BEEP", True),
        enable_vision=_env_bool("ENABLE_VISION", True),
        monitor_index=_env_int("MONITOR_INDEX", 1, minimum=1),
        minimap_side=minimap_side,
        minimap_ratio=_env_float("MINIMAP_RATIO", 0.22, minimum=0.12, maximum=0.40),
        lane_check_interval_s=_env_int("LANE_CHECK_INTERVAL_S", 35, minimum=15),
        macro_check_interval_s=_env_int("MACRO_CHECK_INTERVAL_S", 55, minimum=20),
        min_proactive_gap_s=_env_int("MIN_PROACTIVE_GAP_S", 25, minimum=10),
        high_gold_threshold=_env_int("HIGH_GOLD_THRESHOLD", 1300, minimum=500),
        poll_interval_s=_env_float("POLL_INTERVAL_S", 1.5, minimum=0.5, maximum=5.0),
        save_postgame_report=_env_bool("SAVE_POSTGAME_REPORT", True),
        live_api_url=os.environ.get(
            "LIVE_API_URL", "https://127.0.0.1:2999/liveclientdata/allgamedata"
        ).strip(),
        base_dir=root,
    )
