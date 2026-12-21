"""Detector ultraleve de janela ativa + ativação de DPI awareness no Windows 11.

- `enable_windows_dpi_awareness()` evita erro de recorte do minimapa em notebooks com
  escala de tela 125% ou 150% no Windows 11!
- `is_lol_window_focused()` usa apenas Win32 `GetForegroundWindow` (~0,01 ms, somente leitura).
"""

from __future__ import annotations

import ctypes
import sys

LOL_GAME_TITLE_HINTS = ("league of legends (tm) client", "league of legends")
_DPI_INITIALIZED = False


def enable_windows_dpi_awareness() -> bool:
    """Ativa Per-Monitor DPI Awareness no Windows 11 para que o `mss` leia pixels reais."""
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED or sys.platform != "win32":
        return _DPI_INITIALIZED
    try:
        # Per-Monitor v2 (-4) no Windows 10/11
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        _DPI_INITIALIZED = True
        return True
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        _DPI_INITIALIZED = True
        return True
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        _DPI_INITIALIZED = True
        return True
    except Exception:
        return False


def get_foreground_window_title() -> str:
    """Retorna o título da janela atualmente em foco no Windows (ou '' fora do Windows)."""
    if sys.platform != "win32":
        return ""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value
    except Exception:
        return ""


def is_lol_window_focused(title: str | None = None, require_focus: bool = True) -> bool:
    """Retorna True se o League of Legends está em foco (ou fora do Windows/quando desativado)."""
    if not require_focus:
        return True
    if title is None:
        if sys.platform != "win32":
            return True
        title = get_foreground_window_title()
    lowered = (title or "").strip().lower()
    if not lowered:
        return False
    browser_hints = ("chrome", "edge", "firefox", "opera", "brave", "youtube", "discord")
    if any(b in lowered for b in browser_hints):
        return False
    return any(hint in lowered for hint in LOL_GAME_TITLE_HINTS)
