"""Hooks globales nativos de Windows (ctypes Win32 WH_KEYBOARD_LL + WH_MOUSE_LL).

Ventajas para investigación en Esports:
  - Cero dependencias externas (100% compatible con PyInstaller .exe).
  - Bindeos globales que funcionan SIN salir del videojuego (League of Legends, Valorant, etc.).
  - Captura clics de mouse (Izquierdo, Derecho, Medio, X1/X2 laterales) con perf_counter_ns().
  - Captura opcional de teclado (para correlación con antebrazo izquierdo) con modo seguro
    "Solo teclas de juego" para proteger privacidad (no registra contraseñas ni chat libre).
  - Retroalimentación sonora sutil opcional (winsound) para confirmar marcas sin cambiar de ventana.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import queue
import threading
import time

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
WM_QUIT = 0x0012

# Mapeo de Virtual Key Codes de Windows a nombres legibles
VK_NAMES: dict[int, str] = {
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x10: "Shift", 0x11: "Ctrl",
    0x12: "Alt", 0x13: "Pause", 0x14: "CapsLock", 0x1B: "Esc", 0x20: "Space",
    0x21: "PageUp", 0x22: "PageDown", 0x23: "End", 0x24: "Home",
    0x25: "Left", 0x26: "Up", 0x27: "Right", 0x28: "Down",
    0x2C: "PrintScreen", 0x2D: "Insert", 0x2E: "Delete",
    0xA0: "LShift", 0xA1: "RShift", 0xA2: "LCtrl", 0xA3: "RCtrl",
    0xA4: "LAlt", 0xA5: "RAlt",
}
for _i in range(1, 13):
    VK_NAMES[0x6F + _i] = f"F{_i}"
for _i in range(10):
    VK_NAMES[0x30 + _i] = str(_i)
    VK_NAMES[0x60 + _i] = f"Num{_i}"
for _c in range(ord("A"), ord("Z") + 1):
    VK_NAMES[_c] = chr(_c)

MODIFIER_VKS = {0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}

# Conjunto de teclas típicas de Esports (LoL / Valorant / CS2 / FPS / MOBA) para privacidad
ESPORTS_GAME_KEYS = {
    "Q", "W", "E", "R", "D", "F", "A", "S", "Z", "X", "C", "V", "G", "B", "P",
    "1", "2", "3", "4", "5", "6", "7",
    "Space", "Tab", "LShift", "Shift", "LCtrl", "Ctrl", "LAlt", "Alt", "Esc",
}


def play_beep(kind: str, enabled: bool = True):
    """Emite tonos discretos en hilo separado para confirmar bindeos sin congelar la UI."""
    if not enabled:
        return

    def _run():
        try:
            import winsound
            patterns = {
                "start": [(880, 90), (1175, 110)],
                "stop": [(784, 90), (523, 120)],
                "protocol_start": [(1046, 80), (1318, 120)],
                "protocol_end": [(1318, 80), (880, 130)],
                "dead_on": [(440, 110), (330, 140)],
                "dead_off": [(523, 80), (784, 110)],
                "marker": [(988, 70)],
                "finalize": [(784, 70), (988, 70), (1318, 140)],
            }
            for freq, dur in patterns.get(kind, [(800, 70)]):
                winsound.Beep(freq, dur)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def normalize_combo(combo: str) -> str:
    """Normaliza una combinación de teclas (ej. 'ctrl+shift+f8' -> 'Ctrl+Shift+F8')."""
    parts = [p.strip() for p in combo.replace(" ", "").split("+") if p.strip()]
    mods = []
    main_key = ""
    for p in parts:
        low = p.lower()
        if low in ("ctrl", "control"):
            if "Ctrl" not in mods:
                mods.append("Ctrl")
        elif low == "shift":
            if "Shift" not in mods:
                mods.append("Shift")
        elif low == "alt":
            if "Alt" not in mods:
                mods.append("Alt")
        else:
            # Buscar nombre canónico
            matched = next((v for v in VK_NAMES.values() if v.lower() == low), p.upper())
            main_key = matched
    order = {"Ctrl": 0, "Shift": 1, "Alt": 2}
    mods.sort(key=lambda m: order[m])
    return "+".join(mods + ([main_key] if main_key else []))


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", _POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class GlobalInputMonitor:
    """Monitor global no bloqueante de hotkeys, clics del mouse y teclas del juego."""

    def __init__(self, event_queue: queue.Queue):
        self.event_queue = event_queue
        self._lock = threading.Lock()
        self._hotkeys: dict[str, str] = {}  # combo normalizado -> action_name
        self.log_mouse = False
        self.log_keyboard = False
        self.game_keys_only = True
        self._capture_bind_callback = None

        self._pressed_keys: set[int] = set()
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._started = threading.Event()
        self._stop_flag = False
        self.error: str | None = None

    def set_hotkeys(self, action_to_combo: dict[str, str]):
        with self._lock:
            self._hotkeys = {}
            for action, combo in action_to_combo.items():
                norm = normalize_combo(combo)
                if norm:
                    self._hotkeys[norm] = action

    def set_logging(self, log_mouse: bool, log_keyboard: bool, game_keys_only: bool = True):
        with self._lock:
            self.log_mouse = log_mouse
            self.log_keyboard = log_keyboard
            self.game_keys_only = game_keys_only

    def capture_next_hotkey(self, callback):
        """La próxima pulsación global de tecla se enviará al callback para rebindear en la UI."""
        with self._lock:
            self._capture_bind_callback = callback

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_flag = False
        self._started.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="GlobalInputHooks")
        self._thread.start()
        self._started.wait(timeout=2.0)

    def stop(self):
        self._stop_flag = True
        if self._thread_id is not None:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread:
            self._thread.join(timeout=1.5)
            self._thread = None
            self._thread_id = None

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _current_modifiers(self) -> list[str]:
        mods = []
        if 0x11 in self._pressed_keys or 0xA2 in self._pressed_keys or 0xA3 in self._pressed_keys:
            mods.append("Ctrl")
        if 0x10 in self._pressed_keys or 0xA0 in self._pressed_keys or 0xA1 in self._pressed_keys:
            mods.append("Shift")
        if 0x12 in self._pressed_keys or 0xA4 in self._pressed_keys or 0xA5 in self._pressed_keys:
            mods.append("Alt")
        return mods

    def _push(self, kind: str, payload):
        try:
            self.event_queue.put_nowait((kind, payload))
        except queue.Full:
            pass

    def _run_loop(self):
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL

        self._thread_id = kernel32.GetCurrentThreadId()

        def kb_proc(nCode, wParam, lParam):
            if nCode >= 0:
                now_ns = time.perf_counter_ns()
                kb = ctypes.cast(lParam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                vk = int(kb.vkCode)
                is_down = wParam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                is_up = wParam in (WM_KEYUP, WM_SYSKEYUP)
                key_name = VK_NAMES.get(vk, f"VK_{vk:02X}")

                was_down = vk in self._pressed_keys
                if is_down:
                    self._pressed_keys.add(vk)
                elif is_up:
                    self._pressed_keys.discard(vk)

                # Detección de hotkey solo en flanco de bajada (evita autorepeat)
                matched_app_hotkey = False
                if is_down and not was_down and vk not in MODIFIER_VKS:
                    mods = self._current_modifiers()
                    combo = normalize_combo("+".join(mods + [key_name]))
                    with self._lock:
                        bind_cb = self._capture_bind_callback
                        if bind_cb is not None:
                            self._capture_bind_callback = None
                        action = self._hotkeys.get(combo)
                    if bind_cb is not None:
                        matched_app_hotkey = True
                        self._push("bind_captured", (combo, bind_cb))
                    elif action is not None:
                        matched_app_hotkey = True
                        self._push("hotkey", (now_ns, action, combo))

                # Registro de teclas del juego (antebrazo izquierdo / APM) excluyendo atajos de la app
                if not matched_app_hotkey and ((is_down and not was_down) or is_up):
                    with self._lock:
                        do_kb = self.log_keyboard
                        only_game = self.game_keys_only
                    if do_kb and (not only_game or key_name in ESPORTS_GAME_KEYS):
                        self._push("key", (now_ns, key_name, is_down))

            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        def mouse_proc(nCode, wParam, lParam):
            if nCode >= 0:
                with self._lock:
                    do_mouse = self.log_mouse
                if do_mouse:
                    button = None
                    pressed = None
                    if wParam == WM_LBUTTONDOWN:
                        button, pressed = "left", True
                    elif wParam == WM_LBUTTONUP:
                        button, pressed = "left", False
                    elif wParam == WM_RBUTTONDOWN:
                        button, pressed = "right", True
                    elif wParam == WM_RBUTTONUP:
                        button, pressed = "right", False
                    elif wParam == WM_MBUTTONDOWN:
                        button, pressed = "middle", True
                    elif wParam == WM_MBUTTONUP:
                        button, pressed = "middle", False
                    elif wParam in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                        ms = ctypes.cast(lParam, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                        xbtn = (ms.mouseData >> 16) & 0xFFFF
                        button = f"x{xbtn}"
                        pressed = wParam == WM_XBUTTONDOWN
                    if button is not None:
                        self._push("click", (time.perf_counter_ns(), button, pressed))
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        kb_cb = HOOKPROC(kb_proc)
        ms_cb = HOOKPROC(mouse_proc)
        kb_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_cb, None, 0)
        ms_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, ms_cb, None, 0)

        if not kb_hook or not ms_hook:
            self.error = "No se pudieron instalar los hooks globales de Windows."
        self._started.set()

        msg = wintypes.MSG()
        try:
            while not self._stop_flag:
                res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if kb_hook:
                user32.UnhookWindowsHookEx(kb_hook)
            if ms_hook:
                user32.UnhookWindowsHookEx(ms_hook)
