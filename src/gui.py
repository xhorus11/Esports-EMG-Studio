"""Interfaz gráfica principal de Esports EMG Studio (Tkinter + Matplotlib + Mini-HUD flotante)."""
from __future__ import annotations

from collections import deque
from datetime import datetime
import math
import os
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

import numpy as np

from . import __version__
from .acquisition import DualAcquisitionManager
from .analytics import generate_fatigue_report, generate_synced_video_player
from .config import (
    DEFAULT_GAMES,
    DEFAULT_HOTKEYS,
    FOLDER_LAYOUTS,
    HOTKEY_LABELS,
    AppConfig,
)
from .dsp import compute_spectral_fatigue
from .input_hooks import GlobalInputMonitor, play_beep
from .screen_recorder import ScreenRecorder, resolve_ffmpeg_exe, write_telemetry_srt
from .session_manager import SessionManager, build_session_directory
from .sync_engine import Sample, SyncValidationReport, validate_synchronization

THEMES = {
    "light": {
        "bg": "#f5f7fa",
        "panel": "#e7edf5",
        "card": "#ffffff",
        "action_bar": "#eef2f7",
        "input_bg": "#ffffff",
        "code_bg": "#f1f5f9",
        "code_fg": "#0f172a",
        "fg": "#0f172a",
        "muted": "#475569",
        "accent": "#0369a1",
        "border": "#cbd5e1",
        "btn_bg": "#dce4ef",
        "btn_fg": "#0f172a",
        "btn_active": "#cbd5e1",
        "btn_disabled_bg": "#e2e8f0",
        "btn_disabled_fg": "#94a3b8",
        "tab_bg": "#dde5f0",
        "tab_fg": "#334155",
        "timer_bg": "#ffffff",
        "timer_fg": "#0f172a",
        "plot_fig_bg": "#f5f7fa",
        "plot_ax_bg": "#ffffff",
        "plot_grid": "#cbd5e1",
        "plot_zero": "#64748b",
        "plot_spine": "#94a3b8",
        "legend_bg": "#ffffff",
        "legend_edge": "#cbd5e1",
        "ch_colors": [
            ("#1872a2", "#df8312"),  # Der CH1 (inspirado en emg_live)
            ("#4f46e5", "#db2777"),  # Der CH2
            ("#0d9488", "#d97706"),  # Izq CH1
            ("#059669", "#b45309"),  # Izq CH2
        ],
    },
    "dark": {
        "bg": "#0f172a",
        "panel": "#1e293b",
        "card": "#162033",
        "action_bar": "#162033",
        "input_bg": "#1e293b",
        "code_bg": "#090d16",
        "code_fg": "#cbd5e1",
        "fg": "#f1f5f9",
        "muted": "#94a3b8",
        "accent": "#38bdf8",
        "border": "#334155",
        "btn_bg": "#334155",
        "btn_fg": "#ffffff",
        "btn_active": "#475569",
        "btn_disabled_bg": "#1e293b",
        "btn_disabled_fg": "#64748b",
        "tab_bg": "#1e293b",
        "tab_fg": "#94a3b8",
        "timer_bg": "#090d16",
        "timer_fg": "#f8fafc",
        "plot_fig_bg": "#0f172a",
        "plot_ax_bg": "#0b1120",
        "plot_grid": "#1e293b",
        "plot_zero": "#475569",
        "plot_spine": "#334155",
        "legend_bg": "#0f172a",
        "legend_edge": "#334155",
        "ch_colors": [
            ("#38bdf8", "#fb923c"),
            ("#818cf8", "#f472b6"),
            ("#2dd4bf", "#facc15"),
            ("#34d399", "#fbbf24"),
        ],
    },
}


def format_duration(seconds: float) -> str:
    tenths = max(0, int(seconds * 10))
    hours, rem = divmod(tenths, 36000)
    minutes, rem = divmod(rem, 600)
    secs, frac = divmod(rem, 10)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{frac}"


class FloatingHUD:
    """Mini-HUD compacto siempre visible encima del juego para confirmar estado sin Alt-Tab."""

    def __init__(self, parent: tk.Tk):
        self.win = tk.Toplevel(parent)
        self.win.title("HUD")
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        try:
            self.win.attributes("-alpha", 0.88)
        except Exception:
            pass
        self.win.configure(bg="#090d16")
        self.win.geometry("+24+24")

        frame = tk.Frame(self.win, bg="#090d16", highlightbackground="#38bdf8", highlightthickness=1, padx=10, pady=5)
        frame.pack(fill="both", expand=True)

        self.rec_lbl = tk.Label(frame, text="● EN ESPERA", fg="#94a3b8", bg="#090d16", font=("Consolas", 10, "bold"))
        self.rec_lbl.pack(side="left", padx=(0, 8))
        self.timer_lbl = tk.Label(frame, text="00:00:00.0", fg="#f8fafc", bg="#090d16", font=("Consolas", 10, "bold"))
        self.timer_lbl.pack(side="left", padx=(0, 8))
        self.proto_lbl = tk.Label(frame, text="PROTO: OFF", fg="#94a3b8", bg="#090d16", font=("Segoe UI", 9, "bold"))
        self.proto_lbl.pack(side="left", padx=(0, 8))
        self.life_lbl = tk.Label(frame, text="VIVO", fg="#22c55e", bg="#090d16", font=("Segoe UI", 9, "bold"))
        self.life_lbl.pack(side="left", padx=(0, 8))
        self.apm_lbl = tk.Label(frame, text="APM: 0 | EAPM: 0", fg="#38bdf8", bg="#090d16", font=("Consolas", 9, "bold"))
        self.apm_lbl.pack(side="left", padx=(0, 8))
        self.vid_lbl = tk.Label(frame, text="VID: OFF", fg="#94a3b8", bg="#090d16", font=("Segoe UI", 9))
        self.vid_lbl.pack(side="left")

        self._drag_x = 0
        self._drag_y = 0
        for w in (frame, self.rec_lbl, self.timer_lbl, self.proto_lbl, self.life_lbl, self.apm_lbl, self.vid_lbl):
            w.bind("<Button-1>", self._start_drag)
            w.bind("<B1-Motion>", self._on_drag)
        self.win.withdraw()

    def _start_drag(self, event):
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_drag(self, event):
        x = self.win.winfo_x() + (event.x - self._drag_x)
        y = self.win.winfo_y() + (event.y - self._drag_y)
        self.win.geometry(f"+{x}+{y}")

    def set_visible(self, visible: bool):
        if visible:
            self.win.deiconify()
            self.win.lift()
        else:
            self.win.withdraw()

    def update_state(self, recording: bool, timer_txt: str, proto_on: bool, dead_on: bool, video_on: bool, apm_txt: str = "APM: --"):
        self.rec_lbl.configure(
            text="● REC" if recording else "○ LISTO",
            fg="#ef4444" if recording else "#38bdf8",
        )
        self.timer_lbl.configure(text=timer_txt)
        self.proto_lbl.configure(
            text="PROTO: ON" if proto_on else "PROTO: OFF",
            fg="#22c55e" if proto_on else "#94a3b8",
        )
        self.life_lbl.configure(
            text="☠ MUERTO" if dead_on else "● VIVO",
            fg="#ef4444" if dead_on else "#22c55e",
        )
        self.apm_lbl.configure(text=apm_txt)
        self.vid_lbl.configure(
            text="VID ●" if video_on else "VID ○",
            fg="#f59e0b" if video_on else "#64748b",
        )

    def destroy(self):
        try:
            self.win.destroy()
        except Exception:
            pass


class EsportsEMGApp:
    def __init__(self, root: tk.Tk, demo_startup: bool = False, tour: bool = False):
        self.root = root
        self.tour_mode = tour
        self.cfg = AppConfig.load()
        if demo_startup:
            self.cfg.protocol_mode = "demo"
        if tour:
            # Recorrido guiado: configuracion limpia y sin tocar la configuracion real del usuario
            self.cfg = AppConfig()
            self.cfg.protocol_mode = "demo"
            self.cfg.record_screen = False
            self.cfg.show_hud_overlay = False
            self.cfg.audio_feedback = False
            self.cfg.theme = "light"
            self.cfg.save = lambda *a, **k: None

        self.inbox: queue.Queue = queue.Queue(maxsize=6000)
        self.acq: DualAcquisitionManager | None = None
        self.session: SessionManager | None = None
        self.screen_rec: ScreenRecorder | None = None
        self.last_session_dir: Path | None = None

        self.sync_report: SyncValidationReport | None = None
        self._validating = False
        self._val_start_mono = 0.0
        self._val_duration_s = 3.0
        self._val_xcorr = False
        self._val_buf: dict[str, list[Sample]] = {"right": [], "left": []}

        # Calibración MVC opcional (5 segundos)
        self._mvc_calibrating = False
        self._mvc_start_mono = 0.0
        self._mvc_buf: dict[str, list[float]] = {"right": [], "left": []}
        self.mvc_rms: dict[str, float | None] = {"right": None, "left": None}

        # Buffers de visualización en vivo (últimos 10 s)
        self.hist_right: deque[Sample] = deque(maxlen=40000)
        self.hist_left: deque[Sample] = deque(maxlen=40000)
        self.live_clicks: deque[tuple[int, str, bool]] = deque(maxlen=2000)
        self.live_keys: deque[tuple[int, str, bool]] = deque(maxlen=2000)
        self.live_markers: list[dict] = []
        self.live_intervals: list[dict] = []
        self._live_dead_start_s: float | None = None

        self.origin_ns = 0
        self.recording_end_ns: int | None = None
        self.last_plot_mono = 0.0
        self.last_mdf_mono = 0.0
        self.mdf_right_hz = float("nan")
        self.mdf_left_hz = float("nan")
        self.y_limits = (float(self.cfg.y_min), float(self.cfg.y_max))
        self.binding_action: str | None = None
        self.sidebar_visible = True
        self.show_events_panel = True
        self.theme_name = self.cfg.theme if self.cfg.theme in THEMES else "light"
        self.t = THEMES[self.theme_name]
        self._hk_badge_labels: list[tk.Label] = []

        # Hooks globales (siempre activos para bindeos globales; logging mouse/teclado solo al grabar)
        self.input_monitor = GlobalInputMonitor(self.inbox)
        self.input_monitor.set_hotkeys(self.cfg.hotkeys)
        self.input_monitor.start()

        self._setup_styles()
        self._build_ui()
        self.hud = FloatingHUD(self.root)
        self.hud.set_visible(bool(self.cfg.show_hud_overlay))

        self.refresh_ports()
        self._update_path_preview()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(30, self.poll)

    def _setup_styles(self):
        self.root.title(f"Esports EMG Studio v{__version__} · Dual UNO R4 Minima · LaTSIB")
        self.root.geometry("1420x880")
        self.root.minsize(1150, 740)
        self.style = ttk.Style(self.root)
        self.style.theme_use("clam")
        self._apply_ttk_theme()

    def _apply_ttk_theme(self):
        t = self.t
        self.root.configure(bg=t["bg"])
        s = self.style
        s.configure(".", background=t["bg"], foreground=t["fg"], fieldbackground=t["input_bg"], font=("Segoe UI", 9))
        s.configure("TFrame", background=t["bg"])
        s.configure("Card.TFrame", background=t["card"])
        s.configure("TPanedwindow", background=t["bg"])
        s.configure("TLabel", background=t["bg"], foreground=t["fg"])
        s.configure("Muted.TLabel", background=t["bg"], foreground=t["muted"], font=("Segoe UI", 8))
        s.configure("Card.TLabel", background=t["card"], foreground=t["fg"])
        s.configure("Header.TLabel", background=t["panel"], foreground=t["accent"], font=("Segoe UI", 13, "bold"))
        s.configure("TNotebook", background=t["bg"], borderwidth=0)
        s.configure("TNotebook.Tab", background=t["tab_bg"], foreground=t["tab_fg"], padding=[10, 6], font=("Segoe UI", 9, "bold"))
        s.map("TNotebook.Tab", background=[("selected", "#0284c7")], foreground=[("selected", "#ffffff")])
        s.configure("TButton", background=t["btn_bg"], foreground=t["btn_fg"], padding=[8, 5], borderwidth=0)
        s.map("TButton", background=[("active", t["btn_active"]), ("disabled", t["btn_disabled_bg"])], foreground=[("disabled", t["btn_disabled_fg"])])
        s.configure("Accent.TButton", background="#0284c7", foreground="#ffffff", font=("Segoe UI", 9, "bold"))
        s.map("Accent.TButton", background=[("active", "#0369a1"), ("disabled", t["btn_disabled_bg"])], foreground=[("disabled", t["btn_disabled_fg"])])
        s.configure("Rec.TButton", background="#dc2626", foreground="#ffffff", font=("Segoe UI", 9, "bold"))
        s.map("Rec.TButton", background=[("active", "#b91c1c"), ("disabled", t["btn_disabled_bg"])], foreground=[("disabled", t["btn_disabled_fg"])])
        s.configure("Ok.TButton", background="#15803d", foreground="#ffffff", font=("Segoe UI", 9, "bold"))
        s.map("Ok.TButton", background=[("active", "#166534"), ("disabled", t["btn_disabled_bg"])], foreground=[("disabled", t["btn_disabled_fg"])])
        s.configure("Warn.TButton", background="#b45309", foreground="#ffffff", font=("Segoe UI", 9, "bold"))
        s.map("Warn.TButton", background=[("active", "#92400e"), ("disabled", t["btn_disabled_bg"])], foreground=[("disabled", t["btn_disabled_fg"])])
        s.configure("TCheckbutton", background=t["bg"], foreground=t["fg"])
        s.map("TCheckbutton", background=[("active", t["bg"])])
        s.configure("Card.TCheckbutton", background=t["card"], foreground=t["fg"])
        s.map("Card.TCheckbutton", background=[("active", t["card"])])
        s.configure("TLabelframe", background=t["bg"], foreground=t["accent"], bordercolor=t["border"])
        s.configure("TLabelframe.Label", background=t["bg"], foreground=t["accent"], font=("Segoe UI", 9, "bold"))
        s.configure("TCombobox", fieldbackground=t["input_bg"], background=t["btn_bg"], foreground=t["fg"], arrowcolor=t["fg"])
        s.map("TCombobox", fieldbackground=[("readonly", t["input_bg"]), ("disabled", t["btn_disabled_bg"])], foreground=[("readonly", t["fg"]), ("disabled", t["btn_disabled_fg"])])
        s.configure("TEntry", fieldbackground=t["input_bg"], foreground=t["fg"], insertcolor=t["fg"])

    def toggle_theme(self):
        """Alterna instantáneamente entre Modo Claro y Modo Oscuro sin reiniciar la aplicación."""
        self.theme_name = "dark" if self.theme_name == "light" else "light"
        self.cfg.theme = self.theme_name
        self.t = THEMES[self.theme_name]
        self._apply_ttk_theme()
        self._refresh_tk_theme_widgets()
        self._build_plot()
        self._redraw_plot(time.perf_counter_ns())
        self.cfg.save()

    def _refresh_tk_theme_widgets(self):
        t = self.t
        self.top_bar.configure(bg=t["panel"])
        self.title_box.configure(bg=t["panel"])
        self.title_main_lbl.configure(fg=t["accent"], bg=t["panel"])
        self.title_sub_lbl.configure(fg=t["muted"], bg=t["panel"])
        self.badges_box.configure(bg=t["panel"])
        self.timer_lbl.configure(fg=t["timer_fg"], bg=t["timer_bg"], highlightbackground=t["border"])
        self.action_bar.configure(bg=t["action_bar"])
        self.live_bar.configure(bg=t["card"])
        self.live_cards_lbl.configure(fg=t["fg"], bg=t["card"])
        self.live_ctrl.configure(bg=t["card"])
        self.win_lbl.configure(fg=t["muted"], bg=t["card"])
        self.footer_bar.configure(bg=t["panel"])
        self.status_lbl.configure(fg=t["fg"], bg=t["panel"])
        self.stats_lbl.configure(fg=t["accent"], bg=t["panel"])
        self.sync_text.configure(bg=t["code_bg"], fg=t["code_fg"], insertbackground=t["fg"])
        self.post_text.configure(bg=t["code_bg"], fg=t["code_fg"], insertbackground=t["fg"])
        self.path_preview_lbl.configure(fg=t["accent"], bg=t["code_bg"])
        for lbl in self._hk_badge_labels:
            lbl.configure(fg=t["accent"], bg=t["code_bg"])
        self.btn_theme.configure(text="🌙 Modo Oscuro" if self.theme_name == "light" else "☀ Modo Claro")

    def _build_ui(self):
        t = self.t
        # ── BARRA SUPERIOR COMPACTA DE ESTADO ──────────────────────────────
        self.top_bar = tk.Frame(self.root, bg=t["panel"], padx=12, pady=6)
        self.top_bar.pack(fill="x")

        self.title_box = tk.Frame(self.top_bar, bg=t["panel"])
        self.title_box.pack(side="left")
        self.title_main_lbl = tk.Label(self.title_box, text="ESPORTS EMG STUDIO", fg=t["accent"], bg=t["panel"], font=("Segoe UI", 12, "bold"))
        self.title_main_lbl.pack(side="left")
        self.title_sub_lbl = tk.Label(self.title_box, text="  ·  Dual UNO R4 Minima · LaTSIB", fg=t["muted"], bg=t["panel"], font=("Segoe UI", 8))
        self.title_sub_lbl.pack(side="left", pady=(2, 0))

        # Badges de estado en tiempo real + botón Modo Claro / Oscuro
        self.badges_box = tk.Frame(self.top_bar, bg=t["panel"])
        self.badges_box.pack(side="right")

        self.btn_theme = ttk.Button(
            self.badges_box,
            text="🌙 Modo Oscuro" if self.theme_name == "light" else "☀ Modo Claro",
            command=self.toggle_theme,
        )
        self.btn_theme.pack(side="left", padx=(0, 8))

        self.timer_var = tk.StringVar(value="00:00:00.0")
        self.timer_lbl = tk.Label(
            self.badges_box, textvariable=self.timer_var,
            fg=t["timer_fg"], bg=t["timer_bg"], font=("Consolas", 15, "bold"),
            padx=9, pady=2, highlightthickness=1, highlightbackground=t["border"],
        )
        self.timer_lbl.pack(side="left", padx=5)

        self.sync_badge = tk.Label(self.badges_box, text="SYNC: SIN VALIDAR", fg="#92400e", bg="#fef3c7", font=("Segoe UI", 8, "bold"), padx=7, pady=4)
        self.sync_badge.pack(side="left", padx=3)

        self.proto_badge = tk.Label(self.badges_box, text="PROTO: OFF", fg="#475569", bg="#e2e8f0", font=("Segoe UI", 8, "bold"), padx=7, pady=4)
        self.proto_badge.pack(side="left", padx=3)

        self.dead_badge = tk.Label(self.badges_box, text="● VIVO", fg="#166534", bg="#dcfce7", font=("Segoe UI", 8, "bold"), padx=7, pady=4)
        self.dead_badge.pack(side="left", padx=3)

        self.vid_badge = tk.Label(self.badges_box, text="VID: LISTO", fg="#075985", bg="#e0f2fe", font=("Segoe UI", 8, "bold"), padx=7, pady=4)
        self.vid_badge.pack(side="left", padx=3)

        # ── BARRA DE ACCIONES DE PARTIDA Y AJUSTE DE VISTA ─────────────────
        self.action_bar = tk.Frame(self.root, bg=t["action_bar"], padx=10, pady=5)
        self.action_bar.pack(fill="x")

        self.btn_toggle_panel = ttk.Button(self.action_bar, text="◧ Ocultar Panel", command=self.toggle_sidebar)
        self.btn_toggle_panel.pack(side="left", padx=(0, 8))

        self.btn_record = ttk.Button(self.action_bar, text=f"● Grabar [{self.cfg.hotkeys['toggle_record']}]", style="Rec.TButton", command=self.toggle_record, state="disabled")
        self.btn_record.pack(side="left", padx=(0, 5))

        self.btn_proto_start = ttk.Button(self.action_bar, text=f"▶ Proto [{self.cfg.hotkeys['protocol_start']}]", style="Ok.TButton", command=self.action_protocol_start, state="disabled")
        self.btn_proto_start.pack(side="left", padx=3)

        self.btn_proto_end = ttk.Button(self.action_bar, text=f"■ Fin Proto [{self.cfg.hotkeys['protocol_end']}]", command=self.action_protocol_end, state="disabled")
        self.btn_proto_end.pack(side="left", padx=3)

        self.btn_dead = ttk.Button(self.action_bar, text=f"☠ Muerto [{self.cfg.hotkeys['toggle_dead']}]", style="Warn.TButton", command=self.action_toggle_dead, state="disabled")
        self.btn_dead.pack(side="left", padx=3)

        self.custom_marker_var = tk.StringVar(value="teamfight")
        ttk.Combobox(self.action_bar, textvariable=self.custom_marker_var, values=["teamfight", "fatiga", "dolor_muneca", "pausa", "objetivo", "reposo"], width=12).pack(side="left", padx=(8, 3))
        self.btn_marker = ttk.Button(self.action_bar, text=f"⚑ Marca [{self.cfg.hotkeys['custom_marker']}]", command=self.action_custom_marker, state="disabled")
        self.btn_marker.pack(side="left", padx=3)

        self.btn_finalize = ttk.Button(self.action_bar, text=f"💾 Guardar y Finalizar [{self.cfg.hotkeys['safe_finalize']}]", style="Accent.TButton", command=self.action_safe_finalize, state="disabled")
        self.btn_finalize.pack(side="right")

        # ── CUERPO PRINCIPAL REDIMENSIONABLE (PANEL IZQUIERDO OCULTABLE + GRÁFICAS) ──
        body = ttk.Frame(self.root, padding=6)
        body.pack(fill="both", expand=True)

        self.paned = ttk.PanedWindow(body, orient="horizontal")
        self.paned.pack(fill="both", expand=True)

        self.left_panel = ttk.Frame(self.paned, width=375)
        self.paned.add(self.left_panel, weight=0)

        self.notebook = ttk.Notebook(self.left_panel)
        self.notebook.pack(fill="both", expand=True)

        self._build_tab_devices()
        self._build_tab_session()
        self._build_tab_hotkeys()
        self._build_tab_analytics()

        # Panel derecho: Barra de telemetría en tiempo real + Gráfica Matplotlib amplia
        self.right_panel = ttk.Frame(self.paned)
        self.paned.add(self.right_panel, weight=1)

        # Barra superior de vista en tiempo real (ventana temporal, autoescala 1-clic, panel eventos y métricas)
        self.live_bar = tk.Frame(self.right_panel, bg=t["card"], padx=10, pady=5)
        self.live_bar.pack(fill="x", pady=(0, 5))

        self.live_cards_var = tk.StringVar(value="Paso 1: Conectar → Paso 2: Validar Sync → Paso 3: Grabar [F8]")
        self.live_cards_lbl = tk.Label(self.live_bar, textvariable=self.live_cards_var, fg=t["fg"], bg=t["card"], font=("Consolas", 9, "bold"))
        self.live_cards_lbl.pack(side="left")

        self.live_ctrl = tk.Frame(self.live_bar, bg=t["card"])
        self.live_ctrl.pack(side="right")
        self.show_events_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(self.live_ctrl, text="Panel Eventos", style="Card.TCheckbutton", variable=self.show_events_var, command=self._toggle_events_panel).pack(side="left", padx=(0, 8))
        self.win_lbl = tk.Label(self.live_ctrl, text="Ventana (s):", fg=t["muted"], bg=t["card"], font=("Segoe UI", 8))
        self.win_lbl.pack(side="left", padx=(0, 4))
        self.window_s_var = tk.StringVar(value="8")
        cb_win = ttk.Combobox(self.live_ctrl, textvariable=self.window_s_var, values=["4", "8", "15", "30"], width=4, state="readonly")
        cb_win.pack(side="left", padx=(0, 6))
        ttk.Button(self.live_ctrl, text="↕ Auto-Escala Y", command=self.autoscale_y_now).pack(side="left", padx=(0, 4))
        ttk.Button(self.live_ctrl, text="⛶ Vista Amplia", command=self.toggle_sidebar).pack(side="left")

        self.plot_container = ttk.Frame(self.right_panel)
        self.plot_container.pack(fill="both", expand=True)
        self._build_plot()

        # Barra inferior de telemetría
        self.footer_bar = tk.Frame(self.root, bg=t["panel"], padx=12, pady=5)
        self.footer_bar.pack(fill="x")
        self.status_var = tk.StringVar(value="Conecta ambos Arduino UNO R4 Minima (o elige modo Demo) y valida la sincronización antes de grabar.")
        self.status_lbl = tk.Label(self.footer_bar, textvariable=self.status_var, fg=t["fg"], bg=t["panel"], font=("Segoe UI", 8))
        self.status_lbl.pack(side="left")
        self.stats_var = tk.StringVar(value="DER MDF: -- Hz | IZQ MDF: -- Hz")
        self.stats_lbl = tk.Label(self.footer_bar, textvariable=self.stats_var, fg=t["accent"], bg=t["panel"], font=("Consolas", 9, "bold"))
        self.stats_lbl.pack(side="right")

    def _build_tab_devices(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="1. Hardware y Sync")

        self.conn_controls = []

        # Configuración de adquisición
        box_hw = ttk.LabelFrame(tab, text="Dispositivos UNO R4 Minima", padding=8)
        box_hw.pack(fill="x", pady=(0, 8))

        self.dual_var = tk.BooleanVar(value=self.cfg.dual_device)
        chk_dual = ttk.Checkbutton(
            box_hw,
            text="Modo Dual R4 (Antebrazo Derecho Mouse + Izquierdo Teclado)",
            variable=self.dual_var,
            command=self._on_channel_config_changed,
        )
        chk_dual.pack(anchor="w", pady=(0, 6))
        self.conn_controls.append(chk_dual)

        grid = ttk.Frame(box_hw)
        grid.pack(fill="x")

        self.proto_var = tk.StringVar(value=self.cfg.protocol_mode)
        self.fs_var = tk.StringVar(value=str(self.cfg.sample_rate_hz))
        self.ch_r_var = tk.StringVar(value=str(self.cfg.channels_right))
        self.ch_l_var = tk.StringVar(value=str(self.cfg.channels_left))
        self.notch_var = tk.StringVar(value=str(self.cfg.notch_hz))
        self.port_r_var = tk.StringVar(value=self.cfg.port_right)
        self.port_l_var = tk.StringVar(value=self.cfg.port_left)

        rows = [
            ("Protocolo:", self.proto_var, ["auto", "v2", "v1", "chords", "demo"], "readonly"),
            ("Puerto Der (Mouse):", self.port_r_var, [], "normal"),
            ("Canales Der (A0 / A0+A2):", self.ch_r_var, ["1", "2"], "readonly"),
            ("Puerto Izq (Teclado):", self.port_l_var, [], "normal"),
            ("Canales Izq (A0 / A0+A2):", self.ch_l_var, ["1", "2"], "readonly"),
            ("Frecuencia (Hz):", self.fs_var, ["1000", "2000", "4000"], "readonly"),
            ("Filtro Notch (Hz):", self.notch_var, ["50", "60", "0"], "readonly"),
        ]
        for idx, (lbl, var, vals, state) in enumerate(rows):
            ttk.Label(grid, text=lbl).grid(row=idx, column=0, sticky="w", pady=2)
            cb = ttk.Combobox(grid, textvariable=var, values=vals, state=state, width=20)
            cb.grid(row=idx, column=1, sticky="ew", padx=(6, 0), pady=2)
            self.conn_controls.append(cb)
            if lbl.startswith("Puerto Der"):
                self.cb_port_r = cb
            elif lbl.startswith("Puerto Izq"):
                self.cb_port_l = cb
            elif lbl.startswith("Canales"):
                cb.bind("<<ComboboxSelected>>", lambda _e: self._on_channel_config_changed())
        grid.columnconfigure(1, weight=1)

        btn_row = ttk.Frame(box_hw)
        btn_row.pack(fill="x", pady=(8, 0))
        self.btn_refresh = ttk.Button(btn_row, text="Buscar COM", command=self.refresh_ports)
        self.btn_refresh.pack(side="left")
        self.btn_connect = ttk.Button(btn_row, text="Conectar", style="Accent.TButton", command=self.connect_devices)
        self.btn_connect.pack(side="left", padx=6, expand=True, fill="x")
        self.btn_disconnect = ttk.Button(btn_row, text="Desconectar", command=self.disconnect_devices, state="disabled")
        self.btn_disconnect.pack(side="left")

        ttk.Button(
            box_hw,
            text="⏱ ¿Cómo se obtiene la unidad de tiempo (cronómetro vs muestras)?",
            command=self.show_timing_help,
        ).pack(fill="x", pady=(6, 0))

        # Validación obligatoria de sincronización
        box_sync = ttk.LabelFrame(tab, text="Validación de Sincronización Pre-Medición", padding=8)
        box_sync.pack(fill="both", expand=True, pady=(0, 8))

        self.req_sync_var = tk.BooleanVar(value=self.cfg.require_sync_validation)
        ttk.Checkbutton(box_sync, text="Exigir sincronización validada antes de permitir Grabar", variable=self.req_sync_var).pack(anchor="w")

        self.xcorr_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(box_sync, text="Incluir prueba de contracción bilateral simultánea (cross-corr)", variable=self.xcorr_var).pack(anchor="w", pady=(2, 6))

        sync_btns = ttk.Frame(box_sync)
        sync_btns.pack(fill="x", pady=(0, 6))
        self.btn_validate = ttk.Button(sync_btns, text="✓ Validar Sincronización (3 s)", style="Ok.TButton", command=self.start_sync_validation, state="disabled")
        self.btn_validate.pack(side="left", fill="x", expand=True)
        self.btn_mvc = ttk.Button(sync_btns, text="Calibrar MVC (5 s)", command=self.start_mvc_calibration, state="disabled")
        self.btn_mvc.pack(side="left", padx=(6, 0))

        self.sync_text = tk.Text(box_sync, height=13, bg=self.t["code_bg"], fg=self.t["code_fg"], font=("Consolas", 8), relief="solid", bd=1, wrap="word")
        self.sync_text.pack(fill="both", expand=True)
        self._set_sync_text(
            "Estado: Esperando conexión.\n\n"
            "Procedimiento recomendado:\n"
            "1. Conecta UNO R4 Derecho (Mouse) e Izquierdo (Teclado).\n"
            "   (O selecciona protocolo 'demo' para pruebas sin hardware).\n"
            "2. Pulsa 'Conectar'.\n"
            "3. Pulsa 'Validar Sincronización (3 s)' para verificar Hz reales,\n"
            "   pérdidas, deriva (ppm), jitter USB y desfase entre placas.\n"
            "4. Opcional: 'Calibrar MVC (5 s)' contrayendo ambos antebrazos."
        )

    def _build_tab_session(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="2. Sesión y Carpetas")

        box_dir = ttk.LabelFrame(tab, text="Organización de Carpetas y Metadatos", padding=8)
        box_dir.pack(fill="x", pady=(0, 8))

        ttk.Label(box_dir, text="Carpeta base de grabaciones:").pack(anchor="w")
        r_base = ttk.Frame(box_dir)
        r_base.pack(fill="x", pady=(2, 6))
        self.base_dir_var = tk.StringVar(value=self.cfg.output_base_dir)
        ttk.Entry(r_base, textvariable=self.base_dir_var).pack(side="left", fill="x", expand=True)
        ttk.Button(r_base, text="...", width=3, command=self.browse_base_dir).pack(side="left", padx=(4, 0))

        ttk.Label(box_dir, text="Estructura de subcarpetas:").pack(anchor="w")
        self.layout_var = tk.StringVar(value=FOLDER_LAYOUTS.get(self.cfg.folder_layout, FOLDER_LAYOUTS["game_then_subject"]))
        cb_layout = ttk.Combobox(box_dir, textvariable=self.layout_var, values=list(FOLDER_LAYOUTS.values()), state="readonly")
        cb_layout.pack(fill="x", pady=(2, 6))

        g = ttk.Frame(box_dir)
        g.pack(fill="x")
        self.game_var = tk.StringVar(value=self.cfg.game_name)
        self.initials_var = tk.StringVar(value=self.cfg.subject_initials)
        self.date_var = tk.StringVar(value=datetime.now().strftime("%Y-%m-%d"))
        self.label_var = tk.StringVar(value=self.cfg.session_label)

        ttk.Label(g, text="Videojuego:").grid(row=0, column=0, sticky="w", pady=2)
        ttk.Combobox(g, textvariable=self.game_var, values=DEFAULT_GAMES, width=22).grid(row=0, column=1, sticky="ew", padx=(6, 0), pady=2)
        ttk.Label(g, text="Iniciales sujeto:").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(g, textvariable=self.initials_var).grid(row=1, column=1, sticky="ew", padx=(6, 0), pady=2)
        ttk.Label(g, text="Fecha:").grid(row=2, column=0, sticky="w", pady=2)
        ttk.Entry(g, textvariable=self.date_var).grid(row=2, column=1, sticky="ew", padx=(6, 0), pady=2)
        ttk.Label(g, text="Etiqueta partida:").grid(row=3, column=0, sticky="w", pady=2)
        ttk.Entry(g, textvariable=self.label_var).grid(row=3, column=1, sticky="ew", padx=(6, 0), pady=2)
        g.columnconfigure(1, weight=1)

        for v in (self.base_dir_var, self.layout_var, self.game_var, self.initials_var, self.date_var, self.label_var):
            v.trace_add("write", lambda *_: self._update_path_preview())

        ttk.Label(box_dir, text="Ruta destino estimada:", style="Muted.TLabel").pack(anchor="w", pady=(6, 0))
        self.path_preview_var = tk.StringVar(value="")
        self.path_preview_lbl = tk.Label(box_dir, textvariable=self.path_preview_var, fg=self.t["accent"], bg=self.t["code_bg"], font=("Consolas", 8), wraplength=340, justify="left", anchor="w", padx=6, pady=4)
        self.path_preview_lbl.pack(fill="x", pady=(2, 0))

        # Capturas complementarias (Clics, Teclado y Grabación de Pantalla)
        box_cap = ttk.LabelFrame(tab, text="Sincronización Multimodal (Mouse, Teclado y Video)", padding=8)
        box_cap.pack(fill="x", pady=(0, 8))

        self.cap_mouse_var = tk.BooleanVar(value=self.cfg.capture_mouse)
        self.cap_kb_var = tk.BooleanVar(value=self.cfg.capture_keyboard)
        self.kb_game_only_var = tk.BooleanVar(value=self.cfg.keyboard_game_keys_only)
        self.rec_screen_var = tk.BooleanVar(value=self.cfg.record_screen)
        self.vid_fps_var = tk.StringVar(value=str(self.cfg.video_fps))
        self.vid_scale_var = tk.StringVar(value=self.cfg.video_scale)
        self.finger_map_var = tk.StringVar(value=self.cfg.finger_mapping)

        ttk.Checkbutton(box_cap, text="Registrar clics globales del Mouse (clicks.csv)", variable=self.cap_mouse_var).pack(anchor="w")
        ttk.Checkbutton(box_cap, text="Registrar teclas globales del Teclado (keys.csv · Brazo Izq)", variable=self.cap_kb_var).pack(anchor="w")
        ttk.Checkbutton(box_cap, text="Privacidad: registrar solo teclas de juego (QWER/WASD/Space/1-6)", variable=self.kb_game_only_var).pack(anchor="w", padx=(16, 0))

        ff_ok = resolve_ffmpeg_exe() is not None
        ff_lbl = "Grabar pantalla sincronizada MP4 (crash-safe)" + (" [FFmpeg OK]" if ff_ok else " [FFmpeg no detectado]")
        ttk.Checkbutton(box_cap, text=ff_lbl, variable=self.rec_screen_var).pack(anchor="w", pady=(6, 2))

        vf = ttk.Frame(box_cap)
        vf.pack(fill="x", pady=2)
        ttk.Label(vf, text="FPS:").pack(side="left")
        ttk.Combobox(vf, textvariable=self.vid_fps_var, values=["15", "20", "30"], width=5, state="readonly").pack(side="left", padx=(4, 10))
        ttk.Label(vf, text="Resolución:").pack(side="left")
        ttk.Combobox(vf, textvariable=self.vid_scale_var, values=["1280x720", "1920x1080", "native"], width=11, state="readonly").pack(side="left", padx=4)

        fm = ttk.Frame(box_cap)
        fm.pack(fill="x", pady=(6, 0))
        ttk.Label(fm, text="Dedos Mouse:").pack(side="left")
        ttk.Combobox(fm, textvariable=self.finger_map_var, values=["Izq=índice / Der=medio", "Izq=medio / Der=índice", "Sin asignar"], state="readonly", width=22).pack(side="left", padx=6)

        ttk.Button(tab, text="Guardar Configuración", command=self.save_config_ui).pack(fill="x", pady=(4, 0))

    def _build_tab_hotkeys(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="3. Bindeos y Vista")

        box_hk = ttk.LabelFrame(tab, text="Bindeos Globales (Funcionan dentro del juego)", padding=8)
        box_hk.pack(fill="x", pady=(0, 8))

        self.hk_vars: dict[str, tk.StringVar] = {}
        self.hk_btns: dict[str, ttk.Button] = {}
        for idx, (action, desc) in enumerate(HOTKEY_LABELS.items()):
            row = ttk.Frame(box_hk)
            row.pack(fill="x", pady=3)
            ttk.Label(row, text=desc, width=29).pack(side="left")
            var = tk.StringVar(value=self.cfg.hotkeys.get(action, DEFAULT_HOTKEYS[action]))
            self.hk_vars[action] = var
            hk_lbl = tk.Label(row, textvariable=var, fg=self.t["accent"], bg=self.t["code_bg"], font=("Consolas", 9, "bold"), width=10, pady=2)
            hk_lbl.pack(side="left", padx=4)
            self._hk_badge_labels.append(hk_lbl)
            btn = ttk.Button(row, text="Rebindear", width=9, command=lambda a=action: self.begin_rebind(a))
            btn.pack(side="right")
            self.hk_btns[action] = btn

        self.bind_hint_var = tk.StringVar(value="Haz clic en 'Rebindear' y presiona la nueva tecla o combinación (ej. F9 o Ctrl+Shift+M).")
        ttk.Label(box_hk, textvariable=self.bind_hint_var, style="Muted.TLabel", wraplength=380).pack(anchor="w", pady=(6, 2))
        ttk.Button(box_hk, text="Restaurar Bindeos por Defecto", command=self.reset_hotkeys).pack(anchor="e", pady=(2, 0))

        # Opciones de UX en partida
        box_ux = ttk.LabelFrame(tab, text="Asistencia en Partida y Escala Gráfica", padding=8)
        box_ux.pack(fill="x", pady=(0, 8))

        self.audio_var = tk.BooleanVar(value=self.cfg.audio_feedback)
        self.hud_var = tk.BooleanVar(value=self.cfg.show_hud_overlay)
        ttk.Checkbutton(box_ux, text="Confirmación sonora discreta (beeps al usar bindeos)", variable=self.audio_var).pack(anchor="w")
        ttk.Checkbutton(box_ux, text="Mostrar Mini-HUD flotante siempre visible sobre el juego", variable=self.hud_var, command=self._toggle_hud).pack(anchor="w", pady=(2, 6))

        yrow = ttk.Frame(box_ux)
        yrow.pack(fill="x", pady=(4, 0))
        ttk.Label(yrow, text="Eje Y (ADC):").pack(side="left")
        self.ymin_var = tk.StringVar(value=str(int(self.y_limits[0])))
        self.ymax_var = tk.StringVar(value=str(int(self.y_limits[1])))
        ttk.Entry(yrow, textvariable=self.ymin_var, width=8).pack(side="left", padx=4)
        ttk.Label(yrow, text="a").pack(side="left")
        ttk.Entry(yrow, textvariable=self.ymax_var, width=8).pack(side="left", padx=4)
        ttk.Button(yrow, text="Aplicar", command=self.apply_y_limits).pack(side="left", padx=4)

    def _build_tab_analytics(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="4. Análisis y Visor")

        box_post = ttk.LabelFrame(tab, text="Herramientas Post-Sesión (Sincronización Video + EMG)", padding=8)
        box_post.pack(fill="x", pady=(0, 8))

        ttk.Button(box_post, text="🎬 Abrir Visor Sincronizado Video + EMG (HTML)", style="Accent.TButton", command=self.open_synced_player).pack(fill="x", pady=3)
        ttk.Button(box_post, text="📊 Generar Reporte de Fatiga Muscular (PNG + CSV)", style="Ok.TButton", command=self.run_fatigue_report).pack(fill="x", pady=3)
        ttk.Button(box_post, text="📂 Abrir Carpeta de la Última Sesión", command=self.open_session_folder).pack(fill="x", pady=3)
        ttk.Button(box_post, text="🔍 Seleccionar Otra Sesión Guardada...", command=self.pick_other_session).pack(fill="x", pady=3)

        box_log = ttk.LabelFrame(tab, text="Resumen e Integridad de Sesión", padding=8)
        box_log.pack(fill="both", expand=True)
        self.post_text = tk.Text(box_log, bg=self.t["code_bg"], fg=self.t["code_fg"], font=("Consolas", 8), relief="solid", bd=1, wrap="word")
        self.post_text.pack(fill="both", expand=True)
        self.post_text.insert("1.0", "Aquí aparecerá el resumen de archivos guardados, verificación de integridad y métricas de fatiga (pendiente MDF Hz/min) al finalizar cada partida.\n")

    def _compute_active_plot_channels(self) -> list[tuple[str, int, str, str, str]]:
        """Construye la lista exacta de canales EMG activos según el montaje Derecho/Izquierdo (1 o 2 ch c/u)."""
        dual = bool(self.dual_var.get()) if hasattr(self, "dual_var") else self.cfg.dual_device
        ch_r = int(self.ch_r_var.get()) if hasattr(self, "ch_r_var") else self.cfg.channels_right
        ch_l = int(self.ch_l_var.get()) if hasattr(self, "ch_l_var") else self.cfg.channels_left

        ch_cols = self.t["ch_colors"]
        specs = [
            ("right", 0, f"{self.cfg.right_ch1_name} [A0]", ch_cols[0][0], ch_cols[0][1]),
        ]
        if ch_r >= 2:
            specs.append(("right", 1, f"{self.cfg.right_ch2_name} [A2]", ch_cols[1][0], ch_cols[1][1]))
        if dual:
            specs.append(("left", 0, f"{self.cfg.left_ch1_name} [A0]", ch_cols[2][0], ch_cols[2][1]))
            if ch_l >= 2:
                specs.append(("left", 1, f"{self.cfg.left_ch2_name} [A2]", ch_cols[3][0], ch_cols[3][1]))
        return specs

    def _on_channel_config_changed(self):
        if self.acq is None:
            self._build_plot()

    def toggle_sidebar(self):
        """Alterna entre vista completa con pestañas y Vista Amplia enfocada en las gráficas."""
        if self.sidebar_visible:
            self.paned.forget(self.left_panel)
            self.sidebar_visible = False
            self.btn_toggle_panel.configure(text="◨ Mostrar Panel")
        else:
            self.paned.insert(0, self.left_panel, weight=0)
            self.sidebar_visible = True
            self.btn_toggle_panel.configure(text="◧ Ocultar Panel")

    def _toggle_events_panel(self):
        self.show_events_panel = bool(self.show_events_var.get())
        self._build_plot()
        self._redraw_plot(time.perf_counter_ns())

    def show_timing_help(self):
        messagebox.showinfo(
            "¿Cómo se obtiene la unidad de tiempo?",
            "1) Eje X y Cronómetro: ¿Es tiempo real o conteo de muestras?\n"
            "• Es TIEMPO REAL tipo cronómetro, NO un conteo simple de muestras (i / fs).\n\n"
            "2) ¿Cómo se obtiene exactamente cada segundo?\n"
            "• El cronómetro superior usa el reloj monotónico de alta resolución del PC\n"
            "  (time.perf_counter_ns()), que funciona como un cronómetro de hardware\n"
            "  inmune a cambios de hora del sistema.\n"
            "• En los protocolos v2 y v1, cada muestra enviada por el Arduino UNO R4\n"
            "  incluye su sello de tiempo real de hardware micros() (extendido a 64 bits\n"
            "  para sesiones de varias horas sin desbordamiento).\n"
            "• Al conectar, se calibra el offset entre el reloj del Arduino y el reloj\n"
            "  monotónico del PC (y con Firmware v2 se refina con PING/PONG RTT o pulso D2).\n"
            "• Fórmula exacta guardada en time_s_est:\n"
            "    time_s_est = ((device_us * 1000 + offset_ns) - start_ns) / 1e9\n\n"
            "3) Ventaja biomédica:\n"
            "• Si se pierde algún paquete USB, el eje X NO se atrasa ni se comprime:\n"
            "  se muestra una interrupción limpia en la curva y el tiempo sigue coincidiendo\n"
            "  con los clics, teclas, marcadores y el video de la partida.\n"
            "  (Solo en el protocolo heredado Chords 500 Hz, al no enviar micros(),\n"
            "  se estima a partir del contador de tramas × 2 ms).",
        )

    def _build_plot(self):
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
        from matplotlib.figure import Figure
        from matplotlib.ticker import FuncFormatter

        for child in self.plot_container.winfo_children():
            child.destroy()

        self.active_plot_channels = self._compute_active_plot_channels()
        n_emg = len(self.active_plot_channels)
        show_ev = bool(self.show_events_panel)
        total_rows = n_emg + int(show_ev)
        ratios = [1.35] * n_emg + ([0.75] if show_ev else [])

        t = self.t
        self.fig = Figure(figsize=(9.5, 5.2), dpi=100, facecolor=t["plot_fig_bg"])
        axes_raw = self.fig.subplots(total_rows, 1, sharex=True, gridspec_kw={"height_ratios": ratios})
        self.axes = list(np.atleast_1d(axes_raw))
        # Márgenes generosos inspirados en emg_live para que jamás se recorten etiquetas X e Y
        self.fig.subplots_adjust(
            left=0.095, right=0.98, top=0.95, bottom=0.105,
            hspace=0.36 if total_rows <= 3 else 0.44,
        )

        self.raw_lines = []
        self.rms_lines = []
        sec_formatter = FuncFormatter(lambda x, _pos: f"{x:.1f} s")

        for i, (_side, _ch_idx, title, col_raw, col_rms) in enumerate(self.active_plot_channels):
            ax = self.axes[i]
            ax.set_facecolor(t["plot_ax_bg"])
            ax.set_title(title, loc="left", color=t["fg"], fontsize=9.5 if total_rows <= 3 else 8.5, fontweight="bold")
            ax.set_ylabel("Amplitud (cuentas ADC)", color=t["muted"], fontsize=8.5)
            ax.set_ylim(*self.y_limits)
            ax.set_autoscaley_on(False)
            ax.tick_params(colors=t["muted"], labelsize=8)
            ax.xaxis.set_major_formatter(sec_formatter)
            ax.grid(color=t["plot_grid"], alpha=0.65)
            ax.axhline(0, color=t["plot_zero"], lw=0.7, alpha=0.7)
            for spine in ax.spines.values():
                spine.set_color(t["plot_spine"])
            l_raw, = ax.plot([], [], color=col_raw, lw=0.75, label="EMG filtrada (ADC)")
            l_rms, = ax.plot([], [], color=col_rms, lw=1.35, label="RMS 100 ms (ADC)")
            ax.legend(loc="upper right", fontsize=7.5, facecolor=t["legend_bg"], edgecolor=t["legend_edge"], labelcolor=t["fg"])
            self.raw_lines.append(l_raw)
            self.rms_lines.append(l_rms)

        self.ev_left = self.ev_right = self.ev_keys = None
        if show_ev:
            ev_ax = self.axes[-1]
            ev_ax.set_facecolor(t["plot_ax_bg"])
            ev_ax.set_title(
                "Eventos Sincronizados · Sombreado rojo = Periodo MUERTO",
                loc="left", color=t["fg"], fontsize=8.5, fontweight="bold",
            )
            ev_ax.set_ylabel("Eventos", color=t["muted"], fontsize=8.5)
            ev_ax.set_yticks([0, 1, 2], ["Teclado", "Mouse Der", "Mouse Izq"])
            ev_ax.set_ylim(-0.6, 2.6)
            ev_ax.tick_params(colors=t["muted"], labelsize=8)
            ev_ax.xaxis.set_major_formatter(sec_formatter)
            ev_ax.grid(color=t["plot_grid"], alpha=0.65)
            for spine in ev_ax.spines.values():
                spine.set_color(t["plot_spine"])
            self.ev_left, = ev_ax.plot([], [], ls="none", marker="o", ms=5, color="#059669", label="Clic Izq")
            self.ev_right, = ev_ax.plot([], [], ls="none", marker="D", ms=5, color="#9333ea", label="Clic Der")
            self.ev_keys, = ev_ax.plot([], [], ls="none", marker="s", ms=4, color="#e11d48", label="Tecla Juego")
            ev_ax.legend(loc="upper right", ncol=3, fontsize=7.5, facecolor=t["legend_bg"], edgecolor=t["legend_edge"], labelcolor=t["fg"])

        self.axes[-1].set_xlabel("Vista previa en tiempo real · Tiempo respecto de ahora (segundos [s])", color=t["fg"], fontsize=9)
        self._overlay_artists: list = []

        self.canvas = FigureCanvasTkAgg(self.fig, master=self.plot_container)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        self.canvas.draw()

    # ── CONFIGURACIÓN Y CARPETAS ───────────────────────────────────────────
    def _current_layout_key(self) -> str:
        val = self.layout_var.get()
        for k, desc in FOLDER_LAYOUTS.items():
            if desc == val:
                return k
        return "game_then_subject"

    def _update_path_preview(self):
        base = Path(self.base_dir_var.get().strip() or self.cfg.output_base_dir)
        target = build_session_directory(
            base_dir=base,
            layout=self._current_layout_key(),
            game_name=self.game_var.get(),
            subject_initials=self.initials_var.get(),
            date_str=self.date_var.get(),
            session_label=self.label_var.get(),
            is_demo=(self.proto_var.get() == "demo"),
            time_stamp="HHMMSS",
        )
        self.path_preview_var.set(str(target))

    def browse_base_dir(self):
        chosen = filedialog.askdirectory(title="Selecciona la carpeta base de grabaciones", initialdir=self.base_dir_var.get())
        if chosen:
            self.base_dir_var.set(chosen)

    def save_config_ui(self):
        self.cfg.output_base_dir = self.base_dir_var.get().strip() or self.cfg.output_base_dir
        self.cfg.folder_layout = self._current_layout_key()
        self.cfg.game_name = self.game_var.get().strip() or "Esports"
        self.cfg.subject_initials = self.initials_var.get().strip().upper() or "SUJ"
        self.cfg.session_label = self.label_var.get().strip() or "Sesion"
        self.cfg.protocol_mode = self.proto_var.get()
        self.cfg.dual_device = self.dual_var.get()
        self.cfg.port_right = self.port_r_var.get().strip()
        self.cfg.port_left = self.port_l_var.get().strip()
        self.cfg.channels_right = int(self.ch_r_var.get())
        self.cfg.channels_left = int(self.ch_l_var.get())
        self.cfg.channels_per_board = self.cfg.channels_right
        self.cfg.sample_rate_hz = int(self.fs_var.get())
        self.cfg.notch_hz = int(self.notch_var.get())
        self.cfg.capture_mouse = self.cap_mouse_var.get()
        self.cfg.capture_keyboard = self.cap_kb_var.get()
        self.cfg.keyboard_game_keys_only = self.kb_game_only_var.get()
        self.cfg.record_screen = self.rec_screen_var.get()
        self.cfg.video_fps = int(self.vid_fps_var.get())
        self.cfg.video_scale = self.vid_scale_var.get()
        self.cfg.finger_mapping = self.finger_map_var.get()
        self.cfg.audio_feedback = self.audio_var.get()
        self.cfg.show_hud_overlay = self.hud_var.get()
        self.cfg.require_sync_validation = self.req_sync_var.get()
        self.cfg.theme = self.theme_name
        self.cfg.y_min, self.cfg.y_max = self.y_limits
        self.cfg.hotkeys = {k: v.get() for k, v in self.hk_vars.items()}
        self.cfg.save()
        self.status_var.set("Configuración guardada en esports_emg_config.json.")

    def _refresh_hotkey_labels(self):
        hk = {k: v.get() for k, v in self.hk_vars.items()}
        self.input_monitor.set_hotkeys(hk)
        rec_txt = f"■ Detener [{hk['toggle_record']}]" if self.session else f"● Grabar [{hk['toggle_record']}]"
        self.btn_record.configure(text=rec_txt)
        self.btn_proto_start.configure(text=f"▶ Proto [{hk['protocol_start']}]")
        self.btn_proto_end.configure(text=f"■ Fin Proto [{hk['protocol_end']}]")
        self.btn_dead.configure(text=f"☠ Muerto [{hk['toggle_dead']}]")
        self.btn_marker.configure(text=f"⚑ Marca [{hk['custom_marker']}]")
        self.btn_finalize.configure(text=f"💾 Guardar y Finalizar [{hk['safe_finalize']}]")

    def begin_rebind(self, action: str):
        self.binding_action = action
        self.bind_hint_var.set(f"Presiona ahora la nueva tecla o combinación para: {HOTKEY_LABELS[action]}...")
        self.input_monitor.capture_next_hotkey(action)

    def reset_hotkeys(self):
        for k, v in DEFAULT_HOTKEYS.items():
            self.hk_vars[k].set(v)
        self._refresh_hotkey_labels()
        self.save_config_ui()

    def _toggle_hud(self):
        self.hud.set_visible(bool(self.hud_var.get()))

    def apply_y_limits(self):
        try:
            lo, hi = float(self.ymin_var.get()), float(self.ymax_var.get())
            if not (math.isfinite(lo) and math.isfinite(hi) and lo < hi):
                raise ValueError
        except ValueError:
            messagebox.showerror("Escala Y", "Introduce límites numéricos válidos (Mínimo < Máximo).")
            return
        self.y_limits = (lo, hi)
        for i in range(len(self.active_plot_channels)):
            self.axes[i].set_ylim(lo, hi)
        self.canvas.draw_idle()

    def autoscale_y_now(self):
        """Ajusta cómodamente en 1 clic el eje Y según los picos visibles en tiempo real."""
        peaks = []
        for side, ch_idx, _t, _cr, _crms in self.active_plot_channels:
            buf = self.hist_right if side == "right" else self.hist_left
            recent = list(buf)[-4000:]
            vals = [abs(s.filtered[ch_idx]) for s in recent if ch_idx < len(s.filtered)]
            if vals:
                peaks.append(float(np.percentile(vals, 99.5)))
        if not peaks:
            return
        span = max(250.0, round(max(peaks) * 1.35, -1))
        self.y_limits = (-span, span)
        self.ymin_var.set(str(int(-span)))
        self.ymax_var.set(str(int(span)))
        for i in range(len(self.active_plot_channels)):
            self.axes[i].set_ylim(-span, span)
        self.canvas.draw_idle()

    # ── PUERTOS, CONEXIÓN Y VALIDACIÓN DE SINCRONIZACIÓN ───────────────────
    def refresh_ports(self):
        try:
            from serial.tools import list_ports
            ports = [p.device for p in list_ports.comports()]
        except Exception:
            ports = []
        self.cb_port_r["values"] = ports
        self.cb_port_l["values"] = ports
        if not self.port_r_var.get() and ports:
            self.port_r_var.set(ports[0])
        if not self.port_l_var.get() and len(ports) > 1:
            self.port_l_var.set(ports[1])

    def _set_sync_text(self, text: str):
        self.sync_text.configure(state="normal")
        self.sync_text.delete("1.0", "end")
        self.sync_text.insert("1.0", text)
        self.sync_text.configure(state="disabled")

    def connect_devices(self):
        if self.acq is not None:
            return
        proto = self.proto_var.get()
        dual = self.dual_var.get()
        pr = self.port_r_var.get().strip()
        pl = self.port_l_var.get().strip()
        if proto != "demo":
            if not pr:
                messagebox.showinfo("Puerto Derecho", "Selecciona el puerto COM del Arduino Derecho (Mouse) o cambia a protocolo 'demo'.")
                return
            if dual and (not pl or pr.lower() == pl.lower()):
                messagebox.showinfo("Modo Dual R4", "Selecciona dos puertos COM distintos (uno para antebrazo derecho y otro para izquierdo).")
                return

        self.save_config_ui()
        self.hist_right.clear()
        self.hist_left.clear()
        self.live_clicks.clear()
        self.live_keys.clear()
        self.live_markers.clear()
        self.live_intervals.clear()
        self.sync_report = None
        self._validating = False
        self.origin_ns = time.perf_counter_ns()
        self.recording_end_ns = None
        self.timer_var.set("00:00:00.0")
        # Reconstruye siempre las gráficas según los canales activos (CH1 y CH2 por cada Arduino)
        self._build_plot()

        self.acq = DualAcquisitionManager(
            inbox=self.inbox,
            dual_device=dual,
            protocol_mode=proto,
            port_right=pr,
            port_left=pl,
            channels_right=int(self.ch_r_var.get()),
            channels_left=int(self.ch_l_var.get()),
            sample_rate_hz=int(self.fs_var.get()),
            notch_hz=int(self.notch_var.get()),
        )
        self.acq.start()
        for w in self.conn_controls:
            w.configure(state="disabled")
        self.btn_refresh.configure(state="disabled")
        self.btn_connect.configure(state="disabled")
        self.btn_disconnect.configure(state="normal")
        self.sync_badge.configure(text="SYNC: CONECTANDO...", fg="#38bdf8", bg="#0c2538")
        self.status_var.set("Conectando placas UNO R4 Minima y calibrando desfase USB inicial...")
        self._set_sync_text("Conectando dispositivos y esperando estabilidad de flujo (1 s)...\nLuego pulsa 'Validar Sincronización (3 s)'.")

    def disconnect_devices(self, error: str | None = None):
        if self.session is not None:
            self.stop_record(error=error, safe_finalize=(error is None))
        if self.acq is not None:
            self.acq.stop(timeout=2.0)
            error = error or self.acq.error
            self.acq = None
        self._validating = False
        self._mvc_calibrating = False
        self.sync_report = None
        for w in self.conn_controls:
            cls = w.winfo_class()
            if cls == "TCombobox" and w not in (self.cb_port_r, self.cb_port_l):
                w.configure(state="readonly")
            else:
                w.configure(state="normal")
        self.btn_refresh.configure(state="normal")
        self.btn_connect.configure(state="normal")
        self.btn_disconnect.configure(state="disabled")
        self.btn_validate.configure(state="disabled")
        self.btn_mvc.configure(state="disabled")
        self.btn_record.configure(state="disabled")
        self.sync_badge.configure(text="SYNC: DESCONECTADO", fg="#94a3b8", bg="#1e293b")
        self.status_var.set(f"Desconectado: {error}" if error else "Desconectado correctamente. Todos los datos guardados están intactos.")

    def start_sync_validation(self):
        if not self.acq or not self.acq.all_ready() or self.session is not None:
            return
        self._validating = True
        self._val_start_mono = time.monotonic()
        self._val_duration_s = 3.0
        self._val_xcorr = bool(self.xcorr_var.get())
        self._val_buf = {"right": [], "left": []}
        self.sync_badge.configure(text="SYNC: VALIDANDO (3s)...", fg="#fbbf24", bg="#3b2f0b")
        msg = "Validando sincronización durante 3.0 segundos...\n"
        if self._val_xcorr:
            msg += ">>> REALIZA UNA CONTRACCIÓN SIMULTÁNEA BREVE CON AMBOS ANTEBRAZOS AHORA <<<\n"
        else:
            msg += "Mantén ambos sensores conectados y estables..."
        self._set_sync_text(msg)

    def _finish_sync_validation(self):
        self._validating = False
        if not self.acq:
            return
        elapsed = time.monotonic() - self._val_start_mono
        report = validate_synchronization(
            samples_by_side=self._val_buf,
            meta_by_side=self.acq.telemetry(),
            duration_s=elapsed,
            dual_mode=self.acq.dual_device,
            run_cross_corr=self._val_xcorr,
        )
        self.sync_report = report
        lines = list(report.summary_lines)
        lines.append(f"Método: {report.sync_method}")
        if report.inter_device_skew_ms is not None:
            lines.append(f"Desfase inter-placa: {report.inter_device_skew_ms:.2f} ms | Deriva rel.: {report.relative_drift_ppm:.1f} ppm")
        if report.cross_corr_lag_ms is not None:
            lines.append(f"Contracción simultánea: lag = {report.cross_corr_lag_ms:+.2f} ms (r = {report.cross_corr_peak:.2f})")
        lines.append("-" * 46)
        for side, dm in report.devices.items():
            tag = "DERECHO (Mouse)" if side == "right" else "IZQUIERDO (Teclado)"
            lines.append(f"[{dm.status}] {tag} ({dm.port}, {dm.protocol}, {dm.channels_active} ch):")
            lines.append(f"  Fs real: {dm.measured_hz:.1f}/{dm.nominal_hz:.0f} Hz (err {dm.hz_error_pct:.2f}%)")
            lines.append(f"  Pérdidas: {dm.lost_samples} ({dm.loss_pct:.3f}%) | CRC bad: {dm.bad_frames} | Sat: {dm.clipped_samples}")
            ch2_txt = f" | CH2 RMS: {dm.baseline_rms_ch2:.1f}" if dm.baseline_rms_ch2 is not None else ""
            lines.append(f"  Jitter USB p95: {dm.usb_jitter_ms:.2f} ms | Deriva: {dm.drift_ppm:+.1f} ppm | CH1 RMS: {dm.baseline_rms:.1f}{ch2_txt}")
            for note in dm.notes:
                lines.append(f"  • {note}")
        self._set_sync_text("\n".join(lines))

        if report.overall_status == "PASS":
            self.sync_badge.configure(text="SYNC: VALIDADA ✓", fg="#22c55e", bg="#0c2e1c")
            play_beep("protocol_start", self.audio_var.get())
        elif report.overall_status == "WARN":
            self.sync_badge.configure(text="SYNC: ADVERTENCIA ⚠", fg="#fbbf24", bg="#3b2f0b")
            play_beep("marker", self.audio_var.get())
        else:
            self.sync_badge.configure(text="SYNC: RECHAZADA ✗", fg="#ef4444", bg="#3b0c0c")
            play_beep("dead_on", self.audio_var.get())
        self._update_record_gate()

    def start_mvc_calibration(self):
        if not self.acq or not self.acq.all_ready() or self.session is not None:
            return
        self._mvc_calibrating = True
        self._mvc_start_mono = time.monotonic()
        self._mvc_buf = {"right": [], "left": []}
        self.status_var.set("Calibración MVC (5 s): realiza contracción máxima voluntaria con ambos antebrazos...")

    def _finish_mvc_calibration(self):
        self._mvc_calibrating = False
        for side in ("right", "left"):
            if self._mvc_buf[side]:
                self.mvc_rms[side] = round(float(np.percentile(self._mvc_buf[side], 98)), 2)
        self.status_var.set(
            f"MVC calibrada ✓ · Der={self.mvc_rms['right']} ADC · Izq={self.mvc_rms['left']} ADC (se guardará para %MVC)."
        )
        play_beep("protocol_start", self.audio_var.get())

    def _update_record_gate(self):
        if not self.acq or not self.acq.all_ready():
            self.btn_record.configure(state="disabled")
            return
        if self.session is not None:
            self.btn_record.configure(state="normal")
            return
        if self.req_sync_var.get():
            ok = self.sync_report is not None and self.sync_report.can_record
            self.btn_record.configure(state="normal" if ok else "disabled")
        else:
            self.btn_record.configure(state="normal")

    # ── GRABACIÓN, PROTOCOLO, PERIODOS MUERTO Y FINALIZACIÓN SEGURA ────────
    def toggle_record(self):
        if self.session is not None:
            self.stop_record(safe_finalize=True)
            return
        if not self.acq or not self.acq.all_ready():
            return
        if self.req_sync_var.get() and (self.sync_report is None or not self.sync_report.can_record):
            messagebox.showwarning(
                "Validación requerida",
                "Debes ejecutar y aprobar 'Validar Sincronización (3 s)' antes de iniciar una medición.",
            )
            return

        self.save_config_ui()
        start_ns = time.perf_counter_ns()
        target_dir = build_session_directory(
            base_dir=Path(self.cfg.output_base_dir),
            layout=self.cfg.folder_layout,
            game_name=self.cfg.game_name,
            subject_initials=self.cfg.subject_initials,
            date_str=self.date_var.get().strip(),
            session_label=self.cfg.session_label,
            is_demo=(self.cfg.protocol_mode == "demo"),
        )

        fmap = {"left": "indice", "right": "medio"}
        if self.cfg.finger_mapping.startswith("Izq=medio"):
            fmap = {"left": "medio", "right": "indice"}
        elif self.cfg.finger_mapping.startswith("Sin"):
            fmap = {}

        telem = self.acq.telemetry()
        fs_eff = telem["right"]["sample_rate_hz"]
        meta = {
            "app_version": __version__,
            "game_name": self.cfg.game_name,
            "subject_initials": self.cfg.subject_initials,
            "session_label": self.cfg.session_label,
            "date_str": self.date_var.get().strip(),
            "demo": self.cfg.protocol_mode == "demo",
            "sample_rate_hz": fs_eff,
            "channels_right": self.cfg.channels_right,
            "channels_left": self.cfg.channels_left,
            "channels_per_board": self.cfg.channels_right,
            "notch_hz": self.cfg.notch_hz,
            "highpass_hz": 20,
            "rms_window_ms": 100,
            "finger_mapping": fmap,
            "keyboard_game_keys_only": self.cfg.keyboard_game_keys_only,
            "mvc_rms_right": self.mvc_rms["right"],
            "mvc_rms_left": self.mvc_rms["left"],
            "devices_at_start": telem,
        }

        try:
            self.session = SessionManager(
                session_dir=target_dir,
                metadata=meta,
                dual_device=self.acq.dual_device,
                capture_mouse=self.cfg.capture_mouse,
                capture_keyboard=self.cfg.capture_keyboard,
                sync_report=self.sync_report,
                start_ns=start_ns,
            )
        except Exception as exc:
            messagebox.showerror("Error al crear sesión", str(exc))
            return

        # Iniciar grabación de pantalla sincronizada si está habilitada
        self.screen_rec = None
        if self.cfg.record_screen:
            rec = ScreenRecorder(
                output_mp4=self.session.path / "gameplay.mp4",
                session_start_ns=start_ns,
                fps=self.cfg.video_fps,
                scale=self.cfg.video_scale,
            )
            if rec.start():
                self.screen_rec = rec
                self.vid_badge.configure(text="VID: ● GRABANDO", fg="#ef4444", bg="#3b0c0c")
            else:
                self.vid_badge.configure(text="VID: OMITIDO", fg="#fbbf24", bg="#3b2f0b")
        else:
            self.vid_badge.configure(text="VID: OFF", fg="#94a3b8", bg="#1e293b")

        self.input_monitor.set_logging(
            log_mouse=self.cfg.capture_mouse,
            log_keyboard=self.cfg.capture_keyboard,
            game_keys_only=self.cfg.keyboard_game_keys_only,
        )

        self.origin_ns = start_ns
        self.recording_end_ns = None
        self.live_clicks.clear()
        self.live_keys.clear()
        self.live_markers.clear()
        self.live_intervals.clear()
        self._live_dead_start_s = None

        self.btn_proto_start.configure(state="normal")
        self.btn_proto_end.configure(state="normal")
        self.btn_dead.configure(state="normal")
        self.btn_marker.configure(state="normal")
        self.btn_finalize.configure(state="normal")
        self.btn_validate.configure(state="disabled")
        self.btn_mvc.configure(state="disabled")
        self._refresh_hotkey_labels()
        self.proto_badge.configure(text="PROTO: OFF", fg="#94a3b8", bg="#1e293b")
        self.dead_badge.configure(text="● VIVO", fg="#22c55e", bg="#0c2e1c")
        self.status_var.set(f"GRABANDO en: {self.session.path}")
        play_beep("start", self.audio_var.get())

    def action_protocol_start(self, ns: int | None = None):
        if not self.session:
            return
        entry = self.session.mark_protocol_start(ns)
        self.live_markers.append(entry)
        self.proto_badge.configure(text="PROTO: ACTIVO", fg="#22c55e", bg="#0c2e1c")
        self.status_var.set(f"▶ INICIO DE PROTOCOLO marcado en t = {entry['time_s']:.2f} s")
        play_beep("protocol_start", self.audio_var.get())

    def action_protocol_end(self, ns: int | None = None):
        if not self.session:
            return
        entry = self.session.mark_protocol_end(ns)
        self.live_markers.append(entry)
        self.live_intervals = list(self.session.intervals_log)
        self.proto_badge.configure(text="PROTO: FINALIZADO", fg="#38bdf8", bg="#0c2538")
        self.status_var.set(f"■ FIN DE PROTOCOLO marcado en t = {entry['time_s']:.2f} s")
        play_beep("protocol_end", self.audio_var.get())

    def action_toggle_dead(self, ns: int | None = None):
        if not self.session:
            return
        started, entry = self.session.toggle_dead_period(ns)
        self.live_markers.append(entry)
        self.live_intervals = list(self.session.intervals_log)
        if started:
            self._live_dead_start_s = entry["time_s"]
            self.dead_badge.configure(text="☠ MUERTO", fg="#ef4444", bg="#3b0c0c")
            self.status_var.set(f"☠ Periodo MUERTO iniciado en t = {entry['time_s']:.2f} s (vuelve a pulsar para cerrar)")
            play_beep("dead_on", self.audio_var.get())
        else:
            self._live_dead_start_s = None
            self.dead_badge.configure(text="● VIVO", fg="#22c55e", bg="#0c2e1c")
            self.status_var.set(f"● Periodo MUERTO cerrado en t = {entry['time_s']:.2f} s")
            play_beep("dead_off", self.audio_var.get())

    def action_custom_marker(self, ns: int | None = None):
        if not self.session:
            return
        lbl = self.custom_marker_var.get().strip() or "marca"
        entry = self.session.add_marker(lbl, category="custom", ns=ns)
        self.live_markers.append(entry)
        self.status_var.set(f"⚑ Marca '{lbl}' guardada en t = {entry['time_s']:.2f} s")
        play_beep("marker", self.audio_var.get())

    def action_safe_finalize(self):
        if self.session is None:
            return
        self.stop_record(safe_finalize=True)
        play_beep("finalize", self.audio_var.get())

    def stop_record(self, error: str | None = None, safe_finalize: bool = True):
        if self.session is None:
            return
        end_ns = time.perf_counter_ns()
        self.input_monitor.set_logging(False, False, True)
        self.recording_end_ns = end_ns
        session = self.session

        # 1. Drenar cola pendiente hasta end_ns
        try:
            self._drain_inbox(stop_ns=end_ns)
        except Exception as exc:
            error = error or str(exc)

        # 2. Cerrar video limpiamente (sin corrupción)
        video_sync = None
        if self.screen_rec is not None:
            self.status_var.set("Finalizando grabación de video de forma segura...")
            self.root.update_idletasks()
            video_sync = self.screen_rec.stop()
            self.screen_rec = None

        # 3. Cerrar CSVs, escribir metadata atómica e integridad SHA-256
        self.session = None
        if self.acq:
            session.metadata["devices_at_end"] = self.acq.telemetry()
        meta = session.close(error=error, end_ns=end_ns, video_sync_info=video_sync, safe_finalize=safe_finalize)
        self.last_session_dir = session.path

        # 4. Generar subtítulos sincronizados .srt si hubo video
        if video_sync and video_sync.get("exists"):
            try:
                write_telemetry_srt(
                    session.path / "telemetria.srt",
                    duration_s=meta["duration_s"],
                    video_offset_s=video_sync.get("video_offset_from_session_start_s", 0.0),
                    markers=session.markers_log,
                    intervals=session.intervals_log,
                    apm_timeline=session.apm_timeline,
                )
            except Exception:
                pass

        self.live_intervals = list(session.intervals_log)
        self._live_dead_start_s = None

        # Actualizar UI
        for btn in (self.btn_proto_start, self.btn_proto_end, self.btn_dead, self.btn_marker, self.btn_finalize):
            btn.configure(state="disabled")
        if self.acq and self.acq.all_ready():
            self.btn_validate.configure(state="normal")
            self.btn_mvc.configure(state="normal")
        self._refresh_hotkey_labels()
        self.vid_badge.configure(text="VID: GUARDADO ✓" if (video_sync and video_sync.get("exists")) else "VID: LISTO", fg="#22c55e", bg="#0c2e1c")
        self.dead_badge.configure(text="● VIVO", fg="#22c55e", bg="#0c2e1c")

        apm_s = meta.get("apm_summary") or {}
        summary = (
            f"SESIÓN FINALIZADA {'CON ERROR' if error else 'DE FORMA SEGURA ✓'}\n"
            f"Carpeta: {session.path}\n"
            f"Duración: {meta['duration_s']:.2f} s\n"
            f"Muestras Der: {meta['samples_right']} (pérdidas: {meta['lost_right']})\n"
            f"Muestras Izq: {meta['samples_left']} (pérdidas: {meta['lost_left']})\n"
            f"Clics Mouse: {meta['click_presses']} | Teclas: {meta['key_presses']}\n"
            f"APM Prom (Total / Activo vivo): {apm_s.get('avg_apm_total', 0):.1f} / {apm_s.get('avg_apm_active_alive', 0):.1f}\n"
            f"EAPM Efectivo (Total / Activo): {apm_s.get('avg_eapm_total', 0):.1f} / {apm_s.get('avg_eapm_active_alive', 0):.1f} (Spam: {apm_s.get('spam_pct', 0):.1f}%)\n"
            f"APM Peak (5s / 10s): {apm_s.get('peak_apm_5s', 0):.0f} / {apm_s.get('peak_apm_10s', 0):.0f} · Nivel: {apm_s.get('reference_tier', '-')}\n"
            f"Marcas: {meta['markers_count']} | Periodos Muerto: {meta['dead_intervals_count']} ({meta['total_dead_time_s']:.1f} s)\n"
        )
        if video_sync and video_sync.get("exists"):
            mb = video_sync["size_bytes"] / (1024 * 1024)
            summary += f"Video MP4: {video_sync['video_file']} ({mb:.2f} MB, offset {video_sync['video_offset_from_session_start_s']:+.3f} s)\n"
        summary += "Integridad verificada en session_integrity.json.\n"
        self.post_text.delete("1.0", "end")
        self.post_text.insert("1.0", summary)
        self.status_var.set(f"Grabación guardada sin pérdidas: {session.path.name}")
        if not error:
            play_beep("stop", self.audio_var.get())
        self._redraw_plot(end_ns)

    # ── BUCLE PRINCIPAL DE EVENTOS Y GRÁFICA ───────────────────────────────
    def _drain_inbox(self, stop_ns: int | None = None):
        for _ in range(4000):
            try:
                kind, payload = self.inbox.get_nowait()
            except queue.Empty:
                break
            if kind == "samples":
                side, samples = payload
                buf = self.hist_right if side == "right" else self.hist_left
                for s in samples:
                    buf.append(s)
                    if self._validating and side in self._val_buf:
                        self._val_buf[side].append(s)
                    if self._mvc_calibrating and side in self._mvc_buf:
                        self._mvc_buf[side].append(s.rms[0])
                    if self.session and (stop_ns is None or s.estimated_ns <= stop_ns):
                        self.session.write_sample(s)
            elif kind == "click":
                ns, btn, pressed = payload
                if self.session and ns >= self.session.start_ns and (stop_ns is None or ns <= stop_ns):
                    self.live_clicks.append(payload)
                    self.session.write_click(ns, btn, pressed)
            elif kind == "key":
                ns, key_name, pressed = payload
                if self.session and ns >= self.session.start_ns and (stop_ns is None or ns <= stop_ns):
                    self.live_keys.append(payload)
                    self.session.write_key(ns, key_name, pressed)
            elif kind == "bind_captured":
                combo, action = payload
                self.binding_action = None
                if action in self.hk_vars:
                    self.hk_vars[action].set(combo)
                    self._refresh_hotkey_labels()
                    self.save_config_ui()
                    self.bind_hint_var.set(f"Bindeo actualizado: {HOTKEY_LABELS[action]} → {combo}")
            elif kind == "hotkey":
                ns, action, _combo = payload
                self._dispatch_hotkey(action, ns)

    def _dispatch_hotkey(self, action: str, ns: int):
        if action == "toggle_record":
            self.toggle_record()
        elif action == "protocol_start":
            self.action_protocol_start(ns)
        elif action == "protocol_end":
            self.action_protocol_end(ns)
        elif action == "toggle_dead":
            self.action_toggle_dead(ns)
        elif action == "custom_marker":
            self.action_custom_marker(ns)
        elif action == "safe_finalize":
            self.action_safe_finalize()

    def poll(self):
        try:
            self._drain_inbox()
            now_ns = time.perf_counter_ns()
            now_mono = time.monotonic()

            apm_hud = "APM: --"
            if self.session:
                elapsed = max(0.0, (now_ns - self.session.start_ns) / 1e9)
                self.timer_var.set(format_duration(elapsed))
                snap = self.session.apm.live_snapshot(now_ns)
                apm_hud = f"APM:{snap['inst_apm_5s']:.0f} EAPM:{snap['inst_eapm_5s']:.0f}"

            self.hud.update_state(
                recording=self.session is not None,
                timer_txt=self.timer_var.get(),
                proto_on=bool(self.session and self.session.is_protocol_active),
                dead_on=bool(self.session and self.session.is_dead_active),
                video_on=bool(self.screen_rec and self.screen_rec.is_running()),
                apm_txt=apm_hud,
            )

            if self.acq:
                if self.acq.error:
                    self.disconnect_devices(self.acq.error)
                elif not self.acq.all_alive():
                    self.disconnect_devices("Uno de los dispositivos Arduino detuvo la comunicación.")
                elif self.acq.all_ready():
                    if not self.session:
                        self.btn_validate.configure(state="normal")
                        self.btn_mvc.configure(state="normal")
                    self._update_record_gate()

                    if self._validating and (now_mono - self._val_start_mono >= self._val_duration_s):
                        self._finish_sync_validation()
                    if self._mvc_calibrating and (now_mono - self._mvc_start_mono >= 5.0):
                        self._finish_mvc_calibration()

                    # Cálculo de MDF en vivo cada 1 segundo (biomarcador de fatiga)
                    if now_mono - self.last_mdf_mono >= 1.0:
                        self.last_mdf_mono = now_mono
                        self._update_live_mdf()

                    if self.recording_end_ns is None and now_mono - self.last_plot_mono >= 0.11:
                        self.last_plot_mono = now_mono
                        self._redraw_plot(now_ns)
        except Exception as exc:
            self.disconnect_devices(str(exc))
        self.root.after(30, self.poll)

    def _update_live_mdf(self):
        if not self.acq:
            return
        telem = self.acq.telemetry()
        fs_r = telem["right"]["sample_rate_hz"]
        if len(self.hist_right) >= fs_r:
            arr = np.fromiter((s.filtered[0] for s in list(self.hist_right)[-fs_r * 2:]), dtype=np.float64)
            self.mdf_right_hz, _, _ = compute_spectral_fatigue(arr, fs_r)
        if "left" in telem and len(self.hist_left) >= telem["left"]["sample_rate_hz"]:
            fs_l = telem["left"]["sample_rate_hz"]
            arr = np.fromiter((s.filtered[0] for s in list(self.hist_left)[-fs_l * 2:]), dtype=np.float64)
            self.mdf_left_hz, _, _ = compute_spectral_fatigue(arr, fs_l)

        r_txt = f"{self.mdf_right_hz:.1f} Hz" if math.isfinite(self.mdf_right_hz) else "-- Hz"
        l_txt = f"{self.mdf_left_hz:.1f} Hz" if math.isfinite(self.mdf_left_hz) else "-- Hz"
        r_lost = telem["right"]["lost"]
        l_lost = telem["left"]["lost"] if "left" in telem else 0
        self.stats_var.set(f"DER MDF: {r_txt} (pérd {r_lost})  |  IZQ MDF: {l_txt} (pérd {l_lost})")

    def _redraw_plot(self, now_ns: int):
        try:
            window = float(self.window_s_var.get())
        except Exception:
            window = 8.0
        preview = self.session is None and self.recording_end_ns is None
        bottom_ax = self.axes[-1]
        if preview:
            origin = now_ns
            start_s, end_s = -window, 0.0
            bottom_ax.set_xlabel("Vista previa en tiempo real · Tiempo respecto de ahora (segundos [s])", color=self.t["fg"], fontsize=9)
        else:
            origin = self.origin_ns
            ref_end = self.recording_end_ns if self.recording_end_ns is not None else now_ns
            end_s = max(0.0, (ref_end - origin) / 1e9)
            start_s = max(0.0, end_s - window)
            bottom_ax.set_xlabel("Tiempo desde Grabar (segundos [s] · reloj hardware micros())", color=self.t["fg"], fontsize=9)

        # Actualizar barra rápida de telemetría en vivo (RMS por canal, clics, teclas, muertos)
        rms_parts = []
        for side, ch_idx, _t, _cr, _crms in self.active_plot_channels:
            buf = self.hist_right if side == "right" else self.hist_left
            tag = f"{'DER' if side == 'right' else 'IZQ'}-CH{ch_idx + 1}"
            if buf and ch_idx < len(buf[-1].rms):
                rms_parts.append(f"{tag}:{buf[-1].rms[ch_idx]:.0f}")
            else:
                rms_parts.append(f"{tag}:--")
        if self.session:
            dead_n = sum(1 for iv in self.session.intervals_log if iv["kind"] == "DEAD") + int(self.session.is_dead_active)
            snap = self.session.apm.live_snapshot(now_ns)
            self.live_cards_var.set(
                f"APM:{snap['inst_apm_5s']:.0f} (EAPM:{snap['inst_eapm_5s']:.0f} · Peak:{snap['peak_apm_5s']:.0f})  |  "
                "RMS [" + " · ".join(rms_parts) + f"]  |  Muertos:{dead_n}"
            )
        elif self.acq and self.acq.all_ready():
            step_hint = "LISTO PARA GRABAR [F8]" if (self.sync_report and self.sync_report.can_record) else "Pulsa 'Validar Sincronización (3 s)'"
            self.live_cards_var.set("RMS [" + " · ".join(rms_parts) + f"]  |  {step_hint}")

        # Selecciona una sola vez por dispositivo y grafica tanto CH1 (A0) como CH2 (A2) si está activo
        selected_by_side = {
            "right": [s for s in self.hist_right if start_s <= (s.estimated_ns - origin) / 1e9 <= end_s],
            "left": [s for s in self.hist_left if start_s <= (s.estimated_ns - origin) / 1e9 <= end_s],
        }
        for plot_idx, (side, ch_idx, _title, _cr, _crms) in enumerate(self.active_plot_channels):
            selected = [s for s in selected_by_side.get(side, []) if ch_idx < len(s.filtered)]
            if selected:
                times = np.array([(s.estimated_ns - origin) / 1e9 for s in selected])
                vals = np.array([s.filtered[ch_idx] for s in selected], dtype=np.float64)
                rms = np.array([s.rms[ch_idx] for s in selected], dtype=np.float64)
                stride = max(1, len(vals) // 900)
                pick = []
                for b in range(0, len(vals), stride):
                    part = vals[b:b + stride]
                    pick.extend(sorted({b + int(part.argmin()), b + int(part.argmax())}))
                # Inserta NaN explícito donde hubo pérdida de paquetes para no dibujar líneas falsas
                gap_indices = {j for j, s in enumerate(selected) if s.gap > 0}
                pick = sorted(set(pick) | gap_indices)
                y_draw = vals[pick].copy()
                r_draw = rms[pick].copy()
                for k, j in enumerate(pick):
                    if j in gap_indices:
                        y_draw[k] = float("nan")
                        r_draw[k] = float("nan")
                self.raw_lines[plot_idx].set_data(times[pick], y_draw)
                self.rms_lines[plot_idx].set_data(times[pick], r_draw)
            else:
                self.raw_lines[plot_idx].set_data([], [])
                self.rms_lines[plot_idx].set_data([], [])

        # Eventos en panel inferior (si está visible)
        if self.ev_left is not None and self.ev_right is not None and self.ev_keys is not None:
            lx = [(ns - origin) / 1e9 for ns, b, p in self.live_clicks if p and b == "left" and start_s <= (ns - origin) / 1e9 <= end_s]
            rx = [(ns - origin) / 1e9 for ns, b, p in self.live_clicks if p and b == "right" and start_s <= (ns - origin) / 1e9 <= end_s]
            kx = [(ns - origin) / 1e9 for ns, _k, p in self.live_keys if p and start_s <= (ns - origin) / 1e9 <= end_s]
            self.ev_left.set_data(lx, [2] * len(lx))
            self.ev_right.set_data(rx, [1] * len(rx))
            self.ev_keys.set_data(kx, [0] * len(kx))

        # Sombreado visible de periodos MUERTO y líneas verticales de PROTOCOLO / MARCAS
        for art in self._overlay_artists:
            try:
                art.remove()
            except Exception:
                pass
        self._overlay_artists.clear()

        if not preview:
            # Intervalos MUERTO cerrados y el actualmente abierto
            dead_spans = [(iv["start_s"], iv["end_s"]) for iv in self.live_intervals if iv["kind"] == "DEAD"]
            if self._live_dead_start_s is not None:
                dead_spans.append((self._live_dead_start_s, end_s))
            for s0, s1 in dead_spans:
                if s1 >= start_s and s0 <= end_s:
                    for ax in self.axes:
                        self._overlay_artists.append(ax.axvspan(max(start_s, s0), min(end_s, s1), color="#ef4444", alpha=0.22))

            for m in self.live_markers:
                mt = m["time_s"]
                if start_s <= mt <= end_s:
                    if m["label"] == "PROTOCOL_START":
                        col, ls = "#22c55e", "--"
                    elif m["label"] == "PROTOCOL_END":
                        col, ls = "#ef4444", "--"
                    elif m["category"] == "dead":
                        continue
                    else:
                        col, ls = "#f59e0b", ":"
                    for ax in self.axes:
                        self._overlay_artists.append(ax.axvline(mt, color=col, linestyle=ls, lw=1.4))

        bottom_ax.set_xlim(start_s, 0.0 if preview else max(window, end_s))
        self.canvas.draw_idle()

    # ── POST-ANÁLISIS Y VISOR SINCRONIZADO ─────────────────────────────────
    def _resolve_target_session_dir(self) -> Path | None:
        if self.session is not None:
            messagebox.showinfo("Grabación en curso", "Detén y guarda la grabación antes de abrir el análisis post-sesión.")
            return None
        if self.last_session_dir and (self.last_session_dir / "metadata.json").is_file():
            return self.last_session_dir
        return self.pick_other_session()

    def pick_other_session(self) -> Path | None:
        chosen = filedialog.askdirectory(title="Selecciona una carpeta de sesión grabada", initialdir=self.cfg.output_base_dir)
        if chosen:
            p = Path(chosen)
            if (p / "metadata.json").is_file():
                self.last_session_dir = p
                self.status_var.set(f"Sesión cargada para análisis: {p}")
                return p
            messagebox.showwarning("Sesión inválida", "La carpeta seleccionada no contiene metadata.json.")
        return None

    def open_synced_player(self):
        target = self._resolve_target_session_dir()
        if not target:
            return
        try:
            html_path = generate_synced_video_player(target)
            webbrowser.open(html_path.resolve().as_uri())
            self.status_var.set(f"Visor sincronizado abierto: {html_path.name}")
        except Exception as exc:
            messagebox.showerror("Visor Sincronizado", f"No se pudo generar el visor: {exc}")

    def run_fatigue_report(self):
        target = self._resolve_target_session_dir()
        if not target:
            return
        try:
            res = generate_fatigue_report(target)
            msg = (
                f"\n--- REPORTE DE FATIGA GENERADO ✓ ---\n"
                f"Gráfica: {res['png_path']}\n"
                f"Tabla CSV: {res['csv_path']}\n"
                f"Pendiente MDF Derecho (Mouse): {res['mdf_slope_right_hz_min']} Hz/min\n"
                f"Pendiente MDF Izquierdo (Teclado): {res['mdf_slope_left_hz_min']} Hz/min\n"
                f"Periodos Muerto excluidos de la pendiente activa: {res['dead_intervals']}\n"
            )
            self.post_text.insert("end", msg)
            os.startfile(res["png_path"])
        except Exception as exc:
            messagebox.showerror("Análisis de Fatiga", f"Error al analizar sesión: {exc}")

    def open_session_folder(self):
        target = self._resolve_target_session_dir()
        if target:
            try:
                os.startfile(str(target))
            except Exception as exc:
                messagebox.showerror("Abrir Carpeta", str(exc))

    # ── RECORRIDO GUIADO AUTOMÁTICO (para videos tutoriales) ──────────────────────────
    def start_tour(self, tour_path: Path, out_dir: Path):
        import json
        self.tour = json.loads(Path(tour_path).read_text(encoding="utf-8"))
        self.tour_out = Path(out_dir)
        self.tour_out.mkdir(parents=True, exist_ok=True)
        self.cfg.output_base_dir = str(self.tour_out / "sesiones_demo")
        self.base_dir_var.set(self.cfg.output_base_dir)
        self.root.title("EsportsEMGTour")
        self.root.geometry("1280x840+0+0")
        self.tour_banner = tk.Label(
            self.root, text="", bg="#0f172a", fg="#ffffff", font=("Segoe UI", 13, "bold"),
            wraplength=1200, padx=16, pady=8, justify="center",
        )
        self.tour_banner.pack(side="bottom", fill="x", before=self.top_bar)
        self.root.update()
        self.tour_rec = ScreenRecorder(
            self.tour_out / "tour_raw.mp4", time.perf_counter_ns(), fps=20,
            scale="native", window_title="EsportsEMGTour",
            crop=(self.root.winfo_width(), self.root.winfo_height()),
        )
        if not self.tour_rec.start():
            raise RuntimeError(self.tour_rec.error or "No se pudo iniciar la grabación del recorrido.")
        self._tour_wait_started = time.monotonic()
        self.root.after(100, self._tour_wait_first_frame)

    def _tour_wait_first_frame(self):
        rec = self.tour_rec
        if rec.first_frame_pc_ns is None and time.monotonic() - self._tour_wait_started < 8.0:
            self.root.after(100, self._tour_wait_first_frame)
            return
        import json
        lead_s = 0.8
        t0_ns = time.perf_counter_ns() + int(lead_s * 1e9)
        first = rec.first_frame_pc_ns or rec.launch_pc_ns or time.perf_counter_ns()
        meta = {"lead_s": (t0_ns - first) / 1e9, "fps": rec.fps}
        (self.tour_out / "tour_meta.json").write_text(json.dumps(meta), encoding="utf-8")
        for ev in self.tour["events"]:
            delay_ms = int((lead_s + float(ev["t"])) * 1000)
            self.root.after(delay_ms, lambda e=ev: self._tour_do(e))

    def _tour_do(self, ev: dict):
        act, arg = ev.get("do"), ev.get("arg")
        try:
            if act == "caption":
                self.tour_banner.configure(text=str(arg))
            elif act == "tab":
                self.notebook.select(int(arg))
            elif act == "set_channels":
                self.ch_r_var.set(str(arg[0]))
                self.ch_l_var.set(str(arg[1]))
                self._on_channel_config_changed()
            elif act == "set":
                getattr(self, arg[0]).set(arg[1])
            elif act == "connect":
                self.connect_devices()
            elif act == "validate":
                self.start_sync_validation()
            elif act == "mvc":
                self.start_mvc_calibration()
            elif act == "record":
                if self.sync_report is None or not self.sync_report.can_record:
                    self.req_sync_var.set(False)
                self._update_record_gate()
                self.toggle_record()
            elif act == "proto_start":
                self.action_protocol_start()
            elif act == "proto_end":
                self.action_protocol_end()
            elif act == "dead":
                self.action_toggle_dead()
            elif act == "marker":
                self.action_custom_marker()
            elif act == "finalize":
                self.action_safe_finalize()
            elif act == "synth":
                self._tour_synth(float(arg))
            elif act == "theme":
                if self.theme_name != str(arg):
                    self.toggle_theme()
            elif act == "sidebar":
                if self.sidebar_visible != bool(arg):
                    self.toggle_sidebar()
            elif act == "autoscale":
                self.autoscale_y_now()
            elif act == "window":
                self.window_s_var.set(str(arg))
            elif act == "events_panel":
                self.show_events_var.set(bool(arg))
                self._toggle_events_panel()
            elif act == "quit":
                self._tour_finish()
            self.root.update_idletasks()
        except Exception as exc:  # el recorrido nunca debe congelar la aplicación
            print(f"[tour] error en {act}: {exc}")

    def _tour_synth(self, seconds: float):
        """Inyecta clics y teclas sintéticos (solo en el recorrido) para mostrar APM/EAPM en vivo."""
        end = time.monotonic() + seconds
        state = {"i": 0}

        def tick():
            if time.monotonic() >= end or self.session is None:
                return
            now = time.perf_counter_ns()
            i = state["i"]
            state["i"] += 1
            btn = "left" if i % 3 else "right"
            key = ["Q", "W", "E", "R", "1", "2"][i % 6]
            try:
                self.inbox.put_nowait(("click", (now, btn, True)))
                self.inbox.put_nowait(("click", (now + 30_000_000, btn, False)))
                self.inbox.put_nowait(("key", (now + 8_000_000, key, True)))
                self.inbox.put_nowait(("key", (now + 60_000_000, key, False)))
            except queue.Full:
                pass
            self.root.after(150 if (i // 14) % 2 == 0 else 360, tick)

        tick()

    def _tour_finish(self):
        try:
            if self.session is not None:
                self.stop_record()
            self.tour_rec.stop()
        finally:
            self.on_close()

    def on_close(self):
        try:
            self.disconnect_devices()
        finally:
            self.input_monitor.stop()
            self.hud.destroy()
            self.root.destroy()
