"""Monitor de atalhos globais para Windows sem hooks de baixo nível.

Usa polling leve da API Win32 `GetAsyncKeyState` (somente leitura, ~35 ms):
- Não instala WH_KEYBOARD_LL/WH_MOUSE_LL (zero impacto no input do LoL e amigável ao Vanguard);
- Suporta botões laterais do mouse (MOUSE4 / MOUSE5) e teclas do teclado (CAPSLOCK, F8, F9, etc.).
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Callable

# Códigos Virtual-Key oficiais do Windows (WinUser.h)
VK_MAP: dict[str, int] = {
    "MOUSE4": 0x05,
    "XBUTTON1": 0x05,
    "MOUSE5": 0x06,
    "XBUTTON2": 0x06,
    "MBUTTON": 0x04,
    "TAB": 0x09,
    "SHIFT": 0x10,
    "LSHIFT": 0xA0,
    "RSHIFT": 0xA1,
    "CTRL": 0x11,
    "LCTRL": 0xA2,
    "RCTRL": 0xA3,
    "ALT": 0x12,
    "LALT": 0xA4,
    "RALT": 0xA5,
    "ALTGR": 0xA5,
    "CAPSLOCK": 0x14,
    "CAPS": 0x14,
    "SPACE": 0x20,
    "INSERT": 0x2D,
    "HOME": 0x24,
    "END": 0x23,
    "PGUP": 0x21,
    "PGDN": 0x22,
    "TILDE": 0xC0,
    "F1": 0x70,
    "F2": 0x71,
    "F3": 0x72,
    "F4": 0x73,
    "F5": 0x74,
    "F6": 0x75,
    "F7": 0x76,
    "F8": 0x77,
    "F9": 0x78,
    "F10": 0x79,
    "F11": 0x7A,
    "F12": 0x7B,
}

# Letras A-Z e dígitos 0-9
for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
    VK_MAP[_ch] = ord(_ch)


def parse_vk_codes(names: tuple[str, ...] | list[str]) -> tuple[int, ...]:
    """Converte nomes de teclas/botões para Virtual-Key codes do Windows."""
    codes: list[int] = []
    for raw in names:
        key = raw.strip().upper().replace(" ", "").replace("-", "").replace("_", "")
        if key in VK_MAP:
            vk = VK_MAP[key]
            if vk not in codes:
                codes.append(vk)
    return tuple(codes)


class GlobalHotkeyMonitor:
    """Monitora Push-to-Talk, Inspeção Imediata e Mute em segundo plano no Windows."""

    def __init__(
        self,
        ptt_keys: tuple[str, ...],
        inspect_keys: tuple[str, ...],
        mute_keys: tuple[str, ...],
        on_ptt_down: Callable[[], None],
        on_ptt_up: Callable[[], None],
        on_inspect: Callable[[], None],
        on_mute_toggle: Callable[[], None],
        poll_interval_s: float = 0.035,
    ) -> None:
        self.ptt_vks = parse_vk_codes(ptt_keys)
        self.inspect_vks = parse_vk_codes(inspect_keys)
        self.mute_vks = parse_vk_codes(mute_keys)
        self.on_ptt_down = on_ptt_down
        self.on_ptt_up = on_ptt_up
        self.on_inspect = on_inspect
        self.on_mute_toggle = on_mute_toggle
        self.poll_interval_s = poll_interval_s

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def supported(self) -> bool:
        return sys.platform == "win32"

    def start(self) -> bool:
        if not self.supported:
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="jarvis-hotkeys", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def _any_pressed(self, get_state: Callable[[int], int], vks: tuple[int, ...]) -> bool:
        return any(bool(get_state(vk) & 0x8000) for vk in vks)

    def _loop(self) -> None:
        get_state = ctypes.windll.user32.GetAsyncKeyState
        ptt_active = False
        inspect_active = False
        mute_active = False

        while not self._stop_event.is_set():
            ptt_now = self._any_pressed(get_state, self.ptt_vks)
            if ptt_now and not ptt_active:
                ptt_active = True
                threading.Thread(target=self._safe_call, args=(self.on_ptt_down,), daemon=True).start()
            elif not ptt_now and ptt_active:
                ptt_active = False
                threading.Thread(target=self._safe_call, args=(self.on_ptt_up,), daemon=True).start()

            inspect_now = self._any_pressed(get_state, self.inspect_vks)
            if inspect_now and not inspect_active:
                inspect_active = True
                threading.Thread(target=self._safe_call, args=(self.on_inspect,), daemon=True).start()
            elif not inspect_now and inspect_active:
                inspect_active = False

            mute_now = self._any_pressed(get_state, self.mute_vks)
            if mute_now and not mute_active:
                mute_active = True
                threading.Thread(target=self._safe_call, args=(self.on_mute_toggle,), daemon=True).start()
            elif not mute_now and mute_active:
                mute_active = False

            time.sleep(self.poll_interval_s)

    @staticmethod
    def _safe_call(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception as exc:
            print(f"[AVISO] Erro no atalho: {exc}")
