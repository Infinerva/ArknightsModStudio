"""Windows global hotkey listener (RegisterHotKey + GetAsyncKeyState) with arbitrary custom key/combo support."""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from typing import Callable, Dict, Optional, Tuple

from PyQt5.QtCore import QAbstractNativeEventFilter, QObject, QTimer, Qt, pyqtSignal


WM_HOTKEY = 0x0312
KEYEVENTF_KEYUP = 0x0002
INPUT_KEYBOARD = 1

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

VK_MBUTTON = 0x04
VK_XBUTTON1 = 0x05
VK_XBUTTON2 = 0x06
MOUSE_VKS = {VK_MBUTTON, VK_XBUTTON1, VK_XBUTTON2}

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt

# Quick-pick hotkey presets: canonical_key_name -> (vk_code, modifiers, display_label)
HOTKEY_PRESETS: Dict[str, Tuple[int, int, str]] = {
    "F11": (0x7A, 0, "F11（推荐）"),
    "鼠标中键": (VK_MBUTTON, 0, "鼠标中键（滚轮按下）"),
    "鼠标侧键1": (VK_XBUTTON1, 0, "鼠标侧键1（后退）"),
    "鼠标侧键2": (VK_XBUTTON2, 0, "鼠标侧键2（前进）"),
    "F12": (0x7B, 0, "F12"),
    "F9": (0x78, 0, "F9"),
    "F8": (0x77, 0, "F8"),
    "Pause": (0x13, 0, "Pause / Break"),
    "Insert": (0x2D, 0, "Insert"),
    "Home": (0x24, 0, "Home"),
    "Alt+Z": (ord("Z"), MOD_ALT, "Alt + Z"),
    "Alt+Q": (ord("Q"), MOD_ALT, "Alt + Q"),
    "Ctrl+Shift+H": (ord("H"), MOD_CONTROL | MOD_SHIFT, "Ctrl + Shift + H"),
}

VK_BY_M4A_KEY: Dict[str, int] = {
    "F9": 0x78,
    "F10": 0x79,
    "F11": 0x7A,
    "F12": 0x7B,
}

# Named virtual keys for parsing arbitrary user-recorded shortcuts
_NAME_TO_VK: Dict[str, int] = {
    **{f"F{i}": 0x6F + i for i in range(1, 25)},
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
    "SPACE": 0x20,
    "TAB": 0x09,
    "RETURN": 0x0D,
    "ENTER": 0x0D,
    "BACKSPACE": 0x08,
    "PAUSE": 0x13,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PGUP": 0x21,
    "PAGEUP": 0x21,
    "PGDOWN": 0x22,
    "PAGEDOWN": 0x22,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "`": 0xC0,
    "~": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    "鼠标中键": VK_MBUTTON,
    "MOUSEMIDDLE": VK_MBUTTON,
    "MBUTTON": VK_MBUTTON,
    "MIDMOUSE": VK_MBUTTON,
    "鼠标侧键1": VK_XBUTTON1,
    "MOUSEX1": VK_XBUTTON1,
    "XBUTTON1": VK_XBUTTON1,
    "鼠标侧键2": VK_XBUTTON2,
    "MOUSEX2": VK_XBUTTON2,
    "XBUTTON2": VK_XBUTTON2,
    **{f"NUM{i}": 0x60 + i for i in range(10)},
}

_QT_KEY_TO_NAME: Dict[int, str] = {
    **{getattr(Qt, f"Key_F{i}"): f"F{i}" for i in range(1, 25)},
    **{getattr(Qt, f"Key_{chr(c)}"): chr(c) for c in range(ord("A"), ord("Z") + 1)},
    **{getattr(Qt, f"Key_{i}"): str(i) for i in range(10)},
    Qt.Key_Space: "Space",
    Qt.Key_Tab: "Tab",
    Qt.Key_Return: "Enter",
    Qt.Key_Enter: "Enter",
    Qt.Key_Backspace: "Backspace",
    Qt.Key_Pause: "Pause",
    Qt.Key_Insert: "Insert",
    Qt.Key_Delete: "Delete",
    Qt.Key_Home: "Home",
    Qt.Key_End: "End",
    Qt.Key_PageUp: "PageUp",
    Qt.Key_PageDown: "PageDown",
    Qt.Key_Up: "Up",
    Qt.Key_Down: "Down",
    Qt.Key_Left: "Left",
    Qt.Key_Right: "Right",
    Qt.Key_QuoteLeft: "`",
    Qt.Key_AsciiTilde: "`",
    Qt.Key_Minus: "-",
    Qt.Key_Equal: "=",
    Qt.Key_BracketLeft: "[",
    Qt.Key_BracketRight: "]",
    Qt.Key_Backslash: "\\",
    Qt.Key_Semicolon: ";",
    Qt.Key_Apostrophe: "'",
    Qt.Key_Comma: ",",
    Qt.Key_Period: ".",
    Qt.Key_Slash: "/",
}


def qt_key_event_to_hotkey_string(key: int, modifiers: int) -> Optional[str]:
    """Convert a PyQt5 QKeyEvent (key, modifiers) into a canonical hotkey string like 'Alt+Z' or 'F11'."""
    if key in (Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta, Qt.Key_Escape, Qt.Key_unknown):
        return None
    key_name = _QT_KEY_TO_NAME.get(int(key))
    if not key_name:
        return None
    parts = []
    if modifiers & Qt.ControlModifier:
        parts.append("Ctrl")
    if modifiers & Qt.AltModifier:
        parts.append("Alt")
    if modifiers & Qt.ShiftModifier:
        parts.append("Shift")
    parts.append(key_name)
    return "+".join(parts)


def qt_mouse_event_to_hotkey_string(button: int, modifiers: int) -> Optional[str]:
    """Convert a PyQt5 QMouseEvent (middle or side button + modifiers) into a canonical hotkey string."""
    btn_map = {
        int(Qt.MiddleButton): "鼠标中键",
        int(Qt.XButton1): "鼠标侧键1",
        int(Qt.XButton2): "鼠标侧键2",
    }
    btn_name = btn_map.get(int(button))
    if not btn_name:
        return None
    parts = []
    if modifiers & Qt.ControlModifier:
        parts.append("Ctrl")
    if modifiers & Qt.AltModifier:
        parts.append("Alt")
    if modifiers & Qt.ShiftModifier:
        parts.append("Shift")
    parts.append(btn_name)
    return "+".join(parts)


def parse_hotkey_string(hotkey_str: str) -> Optional[Tuple[int, int, str]]:
    """Parse a preset or custom hotkey string (e.g. 'F11', 'Ctrl+Shift+H', 'Alt+`') into (vk, mods, canonical)."""
    raw = (hotkey_str or "").strip()
    if not raw:
        return None
    if raw in HOTKEY_PRESETS:
        vk, mods, _lbl = HOTKEY_PRESETS[raw]
        return vk, mods, raw

    tokens = [t.strip() for t in raw.split("+") if t.strip()]
    if not tokens:
        return None

    mods = 0
    mod_labels = []
    main_token = ""
    for tok in tokens:
        up = tok.upper()
        if up in ("CTRL", "CONTROL"):
            if not (mods & MOD_CONTROL):
                mods |= MOD_CONTROL
                mod_labels.append("Ctrl")
        elif up in ("ALT", "MENU"):
            if not (mods & MOD_ALT):
                mods |= MOD_ALT
                mod_labels.append("Alt")
        elif up == "SHIFT":
            if not (mods & MOD_SHIFT):
                mods |= MOD_SHIFT
                mod_labels.append("Shift")
        else:
            main_token = tok

    if not main_token:
        return None
    vk = _NAME_TO_VK.get(main_token.upper())
    if vk is None:
        return None
    canonical = "+".join(mod_labels + [main_token])
    return vk, mods, canonical


def is_running_as_admin() -> bool:
    """Return True if the current Windows process has Administrator privileges."""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(script_path: str) -> bool:
    """Relaunch the current app (frozen EXE or Python script) elevated via UAC ShellExecuteW('runas')."""
    try:
        exe = sys.executable
        if getattr(sys, "frozen", False):
            params = ""
        else:
            if exe.lower().endswith("python.exe"):
                pw = exe[:-10] + "pythonw.exe"
                import os

                if os.path.isfile(pw):
                    exe = pw
            params = f'"{script_path}"'
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
        return int(rc) > 32
    except Exception:
        return False


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


def send_virtual_key(vk_code: int, hold_ms: int = 35) -> bool:
    """Send a synthetic key press/release via Win32 SendInput (triggers M4A hot reload)."""
    try:
        user32 = ctypes.windll.user32
        scan = user32.MapVirtualKeyW(vk_code, 0)

        down = _INPUT(type=INPUT_KEYBOARD)
        down.u.ki = _KEYBDINPUT(wVk=vk_code, wScan=scan, dwFlags=0, time=0, dwExtraInfo=None)

        up = _INPUT(type=INPUT_KEYBOARD)
        up.u.ki = _KEYBDINPUT(
            wVk=vk_code, wScan=scan, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=None
        )

        sent1 = user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(_INPUT))
        time.sleep(max(0.01, hold_ms / 1000.0))
        sent2 = user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(_INPUT))
        return bool(sent1 and sent2)
    except Exception:
        return False


class _WinHotkeyEventFilter(QAbstractNativeEventFilter):
    def __init__(self, hotkey_id: int, callback: Callable[[], None]) -> None:
        super().__init__()
        self._hotkey_id = hotkey_id
        self._callback = callback

    def nativeEventFilter(self, eventType, message):
        if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam == self._hotkey_id:
                    self._callback()
                    return True, 0
            except Exception:
                pass
        return False, 0


class GlobalHotkeyManager(QObject):
    """Registers a system-wide Windows hotkey with GetAsyncKeyState rising-edge fallback.

    Uses BOTH Win32 RegisterHotKey and a lightweight 35ms GetAsyncKeyState edge poller
    (mirroring M4A's own hotkey thread) with deduplication so the Boss Key still fires
    reliably even when another app occupies the key or an elevated game window has focus.
    """

    triggered = pyqtSignal()

    _HOTKEY_ID = 0x414B  # 'AK'

    def __init__(self, app, parent=None) -> None:
        super().__init__(parent)
        self._app = app
        self._registered = False
        self._current_key = ""
        self._active_vk: int = 0
        self._active_mods: int = 0
        self._was_down: bool = False
        self._last_emit_ts: float = 0.0
        self._filter = _WinHotkeyEventFilter(self._HOTKEY_ID, self._on_hotkey)
        if app is not None:
            app.installNativeEventFilter(self._filter)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(35)
        self._poll_timer.timeout.connect(self._poll_async_key)

    def _emit_deduped(self) -> None:
        now = time.monotonic()
        if now - self._last_emit_ts < 0.35:
            return
        self._last_emit_ts = now
        self.triggered.emit()

    def _on_hotkey(self) -> None:
        self._emit_deduped()

    def _modifiers_match(self) -> bool:
        if not self._active_mods:
            return True
        u32 = ctypes.windll.user32
        if (self._active_mods & MOD_CONTROL) and not (u32.GetAsyncKeyState(VK_CONTROL) & 0x8000):
            return False
        if (self._active_mods & MOD_ALT) and not (u32.GetAsyncKeyState(VK_MENU) & 0x8000):
            return False
        if (self._active_mods & MOD_SHIFT) and not (u32.GetAsyncKeyState(VK_SHIFT) & 0x8000):
            return False
        return True

    def _poll_async_key(self) -> None:
        if not self._active_vk:
            return
        try:
            state = ctypes.windll.user32.GetAsyncKeyState(self._active_vk)
        except Exception:
            return
        is_down = bool(state & 0x8000)
        if is_down and not self._was_down:
            self._was_down = True
            if self._modifiers_match():
                self._emit_deduped()
        elif not is_down:
            self._was_down = False

    def unregister(self) -> None:
        self._poll_timer.stop()
        self._active_vk = 0
        self._active_mods = 0
        self._was_down = False
        if self._registered:
            try:
                ctypes.windll.user32.UnregisterHotKey(None, self._HOTKEY_ID)
            except Exception:
                pass
            self._registered = False
            self._current_key = ""

    def register(self, key_name: str, enabled: bool = True) -> Tuple[bool, str]:
        self.unregister()
        if not enabled or not key_name:
            return True, "全局快捷键已关闭"
        parsed = parse_hotkey_string(key_name)
        if parsed is None:
            return False, f"不支持的快捷键：{key_name}"
        vk, mods, canonical = parsed
        self._current_key = canonical
        self._active_vk = vk
        self._active_mods = mods
        # Seed initial key state so binding a mouse button or key doesn't fire while still held down
        try:
            self._was_down = bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
        except Exception:
            self._was_down = False

        reg_ok = False
        if vk not in MOUSE_VKS:
            try:
                reg_ok = bool(
                    ctypes.windll.user32.RegisterHotKey(None, self._HOTKEY_ID, mods | MOD_NOREPEAT, vk)
                )
            except Exception:
                reg_ok = False
        self._registered = reg_ok

        # Always start lightweight rising-edge GetAsyncKeyState poller (natively handles mouse + keyboard VKs)
        self._poll_timer.start()
        if vk in MOUSE_VKS:
            return True, f"全局鼠标快捷键「{canonical}」已启用"
        if reg_ok:
            return True, f"全局快捷键「{canonical}」已启用"
        return True, f"全局快捷键「{canonical}」已启用（兼容轮询模式）"
