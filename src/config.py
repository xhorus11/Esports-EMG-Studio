"""Configuración persistente del usuario (carpetas, bindeos, protocolos y video)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import sys


def get_app_base_dir() -> Path:
    """Retorna el directorio donde reside el ejecutable (.exe) o la raíz del proyecto."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


DEFAULT_GAMES = [
    "League of Legends",
    "Valorant",
    "Teamfight Tactics",
    "2XKO",
    "Counter-Strike 2",
    "Overwatch 2",
    "Dota 2",
    "Aim Lab / Entrenamiento",
    "Otro",
]

FOLDER_LAYOUTS = {
    "game_then_subject": "Base / Videojuego / Iniciales_Fecha / Sesion_Hora",
    "subject_then_game": "Base / Iniciales_Fecha / Videojuego / Sesion_Hora",
    "game_flat": "Base / Videojuego / Iniciales_Fecha_Sesion_Hora",
}

DEFAULT_HOTKEYS = {
    "toggle_record": "F8",
    "protocol_start": "F6",
    "protocol_end": "F7",
    "toggle_dead": "F9",
    "custom_marker": "F10",
    "safe_finalize": "F12",
}

HOTKEY_LABELS = {
    "toggle_record": "Iniciar / Detener Grabación",
    "protocol_start": "Marcar Inicio de Protocolo",
    "protocol_end": "Marcar Fin de Protocolo",
    "toggle_dead": "Toggle Jugador Muerto (Inicio/Fin)",
    "custom_marker": "Marcar Evento Personalizado",
    "safe_finalize": "Guardar y Finalizar Seguro (sin pérdidas)",
}


@dataclass
class AppConfig:
    output_base_dir: str = ""
    folder_layout: str = "game_then_subject"
    game_name: str = "League of Legends"
    subject_initials: str = "PG"
    session_label: str = "Partida1"
    protocol_mode: str = "auto"  # auto | v2 | v1 | chords | demo
    dual_device: bool = True
    port_right: str = ""
    port_left: str = ""
    channels_right: int = 1
    channels_left: int = 1
    channels_per_board: int = 1  # Compatibilidad con configuraciones anteriores
    sample_rate_hz: int = 2000
    notch_hz: int = 50
    right_ch1_name: str = "DER-CH1 · Extensores (Mouse)"
    right_ch2_name: str = "DER-CH2 · Flexores (Mouse)"
    left_ch1_name: str = "IZQ-CH1 · Extensores (Teclado)"
    left_ch2_name: str = "IZQ-CH2 · Flexores (Teclado)"
    capture_mouse: bool = True
    capture_keyboard: bool = True
    keyboard_game_keys_only: bool = True
    record_screen: bool = True
    video_fps: int = 20
    video_scale: str = "1280x720"  # native | 1280x720 | 1920x1080
    audio_feedback: bool = True
    show_hud_overlay: bool = True
    require_sync_validation: bool = True
    theme: str = "light"  # light | dark
    y_min: float = -2000.0
    y_max: float = 2000.0
    finger_mapping: str = "Izq=índice / Der=medio"
    hotkeys: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_HOTKEYS))

    def __post_init__(self):
        if not self.output_base_dir:
            self.output_base_dir = str(get_app_base_dir() / "Grabaciones_Esports")
        merged = dict(DEFAULT_HOTKEYS)
        merged.update(self.hotkeys or {})
        self.hotkeys = merged

    @classmethod
    def config_path(cls) -> Path:
        return get_app_base_dir() / "esports_emg_config.json"

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        target = path or cls.config_path()
        if not target.is_file():
            return cls()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
            filtered = {k: v for k, v in raw.items() if k in valid_fields}
            return cls(**filtered)
        except Exception:
            return cls()

    def save(self, path: Path | None = None) -> Path:
        target = path or self.config_path()
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(target)
        return target
