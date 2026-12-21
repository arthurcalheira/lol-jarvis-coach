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


def get_lol_window_rect() -> tuple[int, int, int, int] | None:
    """Retorna (left, top, right, bottom) da área útil da janela do LoL em pixels físicos.

    Usa apenas chamadas Win32 somente leitura (`FindWindowW`, `GetClientRect`, `ClientToScreen`),
    100% passivo e compatível com setups de 2+ monitores (inclusive coordenadas X negativas).
    Retorna `None` se a partida não estiver aberta ou estiver minimizada.
    """
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, "League of Legends (TM) Client")
        if not hwnd:
            return None
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return None

        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class _POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        # Prefere área útil (client rect) para evitar barra de título/bordas em modo Janela
        crect = _RECT()
        pt = _POINT(0, 0)
        if user32.GetClientRect(hwnd, ctypes.byref(crect)) and user32.ClientToScreen(hwnd, ctypes.byref(pt)):
            w = int(crect.right - crect.left)
            h = int(crect.bottom - crect.top)
            if w >= 640 and h >= 480 and pt.x > -20000 and pt.y > -20000:
                return (int(pt.x), int(pt.y), int(pt.x + w), int(pt.y + h))

        # Fallback: GetWindowRect (idêntico à client rect em Sem Moldura / Tela Cheia)
        wrect = _RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
            w = int(wrect.right - wrect.left)
            h = int(wrect.bottom - wrect.top)
            if w >= 640 and h >= 480 and wrect.left > -20000 and wrect.top > -20000:
                return (int(wrect.left), int(wrect.top), int(wrect.right), int(wrect.bottom))
    except Exception:
        return None
    return None


def is_exclusive_fullscreen() -> bool:
    """True se o Windows informa um jogo em Tela Cheia exclusiva (a captura GDI não funciona nela)."""
    if sys.platform != "win32":
        return False
    try:
        state = ctypes.c_int(0)
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) != 0:
            return False
        return state.value == 3  # QUNS_RUNNING_D3D_FULL_SCREEN
    except Exception:
        return False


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
