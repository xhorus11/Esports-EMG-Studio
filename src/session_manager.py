"""Gestor duradero de sesiones, organización jerárquica de carpetas e integridad de archivos."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time

from .apm_engine import APMEngine
from .sync_engine import Sample, SyncValidationReport


RESERVED_WIN_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)
}


def sanitize_folder_part(text: str, fallback: str = "SinNombre", max_len: int = 48) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (text or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._ ")
    if not cleaned or cleaned.split(".")[0].upper() in RESERVED_WIN_NAMES:
        cleaned = fallback
    return cleaned[:max_len]


def build_session_directory(
    base_dir: Path,
    layout: str,
    game_name: str,
    subject_initials: str,
    date_str: str,
    session_label: str,
    is_demo: bool = False,
    time_stamp: str | None = None,
) -> Path:
    """Construye la ruta estructurada de la sesión según videojuego, iniciales y fecha."""
    game = sanitize_folder_part(game_name, "SinJuego")
    initials = sanitize_folder_part(subject_initials.upper(), "SUJ")
    date_clean = sanitize_folder_part(date_str or datetime.now().strftime("%Y-%m-%d"), "Fecha")
    label = sanitize_folder_part(session_label, "Sesion")
    stamp = time_stamp or datetime.now().strftime("%H%M%S")
    prefix = "DEMO_" if is_demo else ""
    subject_date = f"{initials}_{date_clean}"

    if layout == "subject_then_game":
        return base_dir / subject_date / game / f"{prefix}{label}_{stamp}"
    if layout == "game_flat":
        return base_dir / game / f"{prefix}{subject_date}_{label}_{stamp}"
    # Por defecto: game_then_subject
    return base_dir / game / subject_date / f"{prefix}{label}_{stamp}"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class SessionManager:
    """Escritor tolerante a fallos para EMG bilateral, clics, teclas, marcas, intervalos y video."""

    def __init__(
        self,
        session_dir: Path,
        metadata: dict,
        dual_device: bool,
        capture_mouse: bool,
        capture_keyboard: bool,
        sync_report: SyncValidationReport | None = None,
        start_ns: int | None = None,
    ):
        self.start_ns = time.perf_counter_ns() if start_ns is None else start_ns
        # Garantiza que jamás sobrescribimos una grabación previa
        candidate = session_dir
        suffix = 1
        while candidate.exists():
            candidate = session_dir.parent / f"{session_dir.name}_{suffix:02d}"
            suffix += 1
        self.path = candidate
        self.path.mkdir(parents=True, exist_ok=False)

        self.dual_device = dual_device
        self.capture_mouse = capture_mouse
        self.capture_keyboard = capture_keyboard
        self.closed = False
        self.last_flush = time.monotonic()

        self.samples_right = 0
        self.samples_left = 0
        self.lost_right = 0
        self.lost_left = 0
        self.clipped_right = 0
        self.clipped_left = 0
        self.click_presses = 0
        self.key_presses = 0
        self.apm = APMEngine(start_ns=self.start_ns)
        self.apm_timeline: list[dict] = []

        self.markers_log: list[dict] = []
        self.intervals_log: list[dict] = []
        self._active_dead_start_ns: int | None = None
        self._active_protocol_start_ns: int | None = None

        self.metadata = dict(
            metadata,
            started_utc=datetime.now(timezone.utc).isoformat(),
            start_pc_monotonic_ns=self.start_ns,
            dual_device=dual_device,
            capture_mouse_events=capture_mouse,
            capture_keyboard_events=capture_keyboard,
            complete=False,
            finalized_safely=False,
        )

        self._handles: list = []
        self._emg_writers: dict[str, csv.writer] = {}
        try:
            header_emg = [
                "sequence", "device_us", "ch2_delta_us", "pc_rx_ns", "pc_est_ns",
                "time_s_est", "ch1_adc", "ch2_adc", "ch1_filtered", "ch2_filtered",
                "ch1_rms_100ms", "ch2_rms_100ms", "missing_before", "adc_bits",
                "sample_rate_hz", "hw_sync",
            ]
            # Antebrazo derecho (Mouse)
            f_r = (self.path / "emg_right.csv").open("w", newline="", encoding="utf-8")
            self._handles.append(f_r)
            w_r = csv.writer(f_r)
            w_r.writerow(header_emg)
            self._emg_writers["right"] = w_r

            # Antebrazo izquierdo (Teclado)
            if dual_device:
                f_l = (self.path / "emg_left.csv").open("w", newline="", encoding="utf-8")
                self._handles.append(f_l)
                w_l = csv.writer(f_l)
                w_l.writerow(header_emg)
                self._emg_writers["left"] = w_l

            # Marcas puntuales
            f_m = (self.path / "markers.csv").open("w", newline="", encoding="utf-8")
            self._handles.append(f_m)
            self._markers_writer = csv.writer(f_m)
            self._markers_writer.writerow(["pc_ns", "time_s", "category", "label"])

            # Intervalos temporales (DEAD / PROTOCOL)
            f_i = (self.path / "intervals.csv").open("w", newline="", encoding="utf-8")
            self._handles.append(f_i)
            self._intervals_writer = csv.writer(f_i)
            self._intervals_writer.writerow(["kind", "start_pc_ns", "end_pc_ns", "start_s", "end_s", "duration_s", "note"])

            # Clics mouse (opcional)
            self._clicks_writer = None
            if capture_mouse:
                f_c = (self.path / "clicks.csv").open("w", newline="", encoding="utf-8")
                self._handles.append(f_c)
                self._clicks_writer = csv.writer(f_c)
                self._clicks_writer.writerow(["pc_ns", "time_s", "button", "action", "assigned_finger"])

            # Teclas juego (opcional)
            self._keys_writer = None
            if capture_keyboard:
                f_k = (self.path / "keys.csv").open("w", newline="", encoding="utf-8")
                self._handles.append(f_k)
                self._keys_writer = csv.writer(f_k)
                self._keys_writer.writerow(["pc_ns", "time_s", "key", "action"])

            if sync_report is not None:
                (self.path / "sync_validation.json").write_text(
                    json.dumps(sync_report.to_dict(), ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                self.metadata["sync_validation_summary"] = {
                    "status": sync_report.overall_status,
                    "sync_method": sync_report.sync_method,
                    "inter_device_skew_ms": sync_report.inter_device_skew_ms,
                    "relative_drift_ppm": sync_report.relative_drift_ppm,
                }
            self.write_metadata()
        except Exception:
            for h in self._handles:
                h.close()
            raise

    @property
    def is_dead_active(self) -> bool:
        return self._active_dead_start_ns is not None

    @property
    def is_protocol_active(self) -> bool:
        return self._active_protocol_start_ns is not None

    def write_metadata(self):
        tmp = self.path / "metadata.tmp"
        tmp.write_text(json.dumps(self.metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path / "metadata.json")

    def write_sample(self, s: Sample):
        if self.closed or s.estimated_ns < self.start_ns:
            return
        writer = self._emg_writers.get(s.side)
        if writer is None:
            return
        p = s.packet
        second = p.channels == 2
        t_s = (s.estimated_ns - self.start_ns) / 1e9
        writer.writerow([
            p.sequence, s.device_us, p.delta_us, s.rx_ns, s.estimated_ns,
            f"{t_s:.9f}",
            p.ch1, p.ch2 if second else "",
            f"{s.filtered[0]:.6f}", f"{s.filtered[1]:.6f}" if second else "",
            f"{s.rms[0]:.6f}", f"{s.rms[1]:.6f}" if second else "",
            s.gap, p.adc_bits, p.sample_rate_hz, int(p.hw_sync),
        ])
        max_adc = (1 << p.adc_bits) - 1
        clipped = int(p.ch1 in (0, max_adc) or (second and p.ch2 in (0, max_adc)))
        if s.side == "right":
            self.samples_right += 1
            self.lost_right += s.gap
            self.clipped_right += clipped
        else:
            self.samples_left += 1
            self.lost_left += s.gap
            self.clipped_left += clipped

        if time.monotonic() - self.last_flush >= 1.0:
            self.flush()

    def write_click(self, ns: int, button: str, pressed: bool):
        if self.closed or not self._clicks_writer or ns < self.start_ns:
            return
        finger = self.metadata.get("finger_mapping", {}).get(button, "no_asignado")
        t_s = (ns - self.start_ns) / 1e9
        self._clicks_writer.writerow([ns, f"{t_s:.9f}", button, "press" if pressed else "release", finger])
        if pressed:
            self.click_presses += 1
            self.apm.register_action(ns, "mouse", button)

    def write_key(self, ns: int, key: str, pressed: bool):
        if self.closed or not self._keys_writer or ns < self.start_ns:
            return
        t_s = (ns - self.start_ns) / 1e9
        self._keys_writer.writerow([ns, f"{t_s:.9f}", key, "press" if pressed else "release"])
        if pressed:
            self.key_presses += 1
            self.apm.register_action(ns, "key", key)

    def add_marker(self, label: str, category: str = "custom", ns: int | None = None) -> dict:
        ns = time.perf_counter_ns() if ns is None else ns
        t_s = max(0.0, (ns - self.start_ns) / 1e9)
        entry = {"pc_ns": ns, "time_s": t_s, "category": category, "label": label}
        self.markers_log.append(entry)
        if not self.closed:
            self._markers_writer.writerow([ns, f"{t_s:.9f}", category, label])
            self.flush()
        return entry

    def mark_protocol_start(self, ns: int | None = None) -> dict:
        ns = time.perf_counter_ns() if ns is None else ns
        if self._active_protocol_start_ns is None:
            self._active_protocol_start_ns = ns
        return self.add_marker("PROTOCOL_START", category="protocol", ns=ns)

    def mark_protocol_end(self, ns: int | None = None) -> dict:
        ns = time.perf_counter_ns() if ns is None else ns
        entry = self.add_marker("PROTOCOL_END", category="protocol", ns=ns)
        if self._active_protocol_start_ns is not None:
            self._record_interval("PROTOCOL", self._active_protocol_start_ns, ns, "Protocolo completo")
            self._active_protocol_start_ns = None
        return entry

    def toggle_dead_period(self, ns: int | None = None) -> tuple[bool, dict]:
        """Alterna estado MUERTO (True=inició muerte, False=revivió/cerró intervalo)."""
        ns = time.perf_counter_ns() if ns is None else ns
        if self._active_dead_start_ns is None:
            self._active_dead_start_ns = ns
            entry = self.add_marker("DEAD_START", category="dead", ns=ns)
            return True, entry
        start_ns = self._active_dead_start_ns
        self._active_dead_start_ns = None
        entry = self.add_marker("DEAD_END", category="dead", ns=ns)
        self._record_interval("DEAD", start_ns, ns, "Jugador muerto en partida")
        return False, entry

    def _record_interval(self, kind: str, start_ns: int, end_ns: int, note: str):
        s_s = max(0.0, (start_ns - self.start_ns) / 1e9)
        e_s = max(s_s, (end_ns - self.start_ns) / 1e9)
        dur = e_s - s_s
        entry = {
            "kind": kind,
            "start_pc_ns": start_ns,
            "end_pc_ns": end_ns,
            "start_s": s_s,
            "end_s": e_s,
            "duration_s": dur,
            "note": note,
        }
        self.intervals_log.append(entry)
        if not self.closed:
            self._intervals_writer.writerow([
                kind, start_ns, end_ns, f"{s_s:.6f}", f"{e_s:.6f}", f"{dur:.6f}", note,
            ])
            self.flush()

    def flush(self):
        for h in self._handles:
            if not h.closed:
                h.flush()
        self.last_flush = time.monotonic()

    def close(
        self,
        error: str | None = None,
        end_ns: int | None = None,
        video_sync_info: dict | None = None,
        safe_finalize: bool = True,
    ) -> dict:
        if self.closed:
            return self.metadata
        end_ns = time.perf_counter_ns() if end_ns is None else end_ns
        # Cierra intervalos abiertos para que no queden truncados
        if self._active_dead_start_ns is not None:
            self._record_interval("DEAD", self._active_dead_start_ns, end_ns, "Cerrado automáticamente al finalizar")
            self._active_dead_start_ns = None
        if self._active_protocol_start_ns is not None:
            self._record_interval("PROTOCOL", self._active_protocol_start_ns, end_ns, "Cerrado automáticamente al finalizar")
            self._active_protocol_start_ns = None

        self.closed = True
        try:
            self.flush()
        finally:
            for h in self._handles:
                try:
                    h.close()
                except Exception:
                    pass

        duration_s = max(0.0, (end_ns - self.start_ns) / 1e9)
        apm_summary = self.apm.summarize(duration_s, self.intervals_log)
        try:
            self.apm_timeline = self.apm.write_timeline_csv(
                self.path / "apm_timeline.csv", duration_s, self.intervals_log
            )
        except Exception:
            self.apm_timeline = []

        self.metadata.update(
            complete=error is None,
            finalized_safely=bool(safe_finalize and error is None),
            error=error,
            ended_utc=datetime.now(timezone.utc).isoformat(),
            end_pc_monotonic_ns=end_ns,
            duration_s=round(duration_s, 6),
            samples_right=self.samples_right,
            samples_left=self.samples_left,
            lost_right=self.lost_right,
            lost_left=self.lost_left,
            clipped_right=self.clipped_right,
            clipped_left=self.clipped_left,
            click_presses=self.click_presses,
            key_presses=self.key_presses,
            apm_summary=apm_summary,
            markers_count=len(self.markers_log),
            dead_intervals_count=sum(1 for iv in self.intervals_log if iv["kind"] == "DEAD"),
            total_dead_time_s=round(sum(iv["duration_s"] for iv in self.intervals_log if iv["kind"] == "DEAD"), 3),
            video_sync=video_sync_info,
        )
        self.write_metadata()

        # Verificación de integridad de archivos guardados (cero pérdidas silenciosas)
        integrity = {"verified_utc": datetime.now(timezone.utc).isoformat(), "files": {}}
        for p in sorted(self.path.iterdir()):
            if p.is_file() and p.name != "session_integrity.json":
                size = p.stat().st_size
                # SHA-256 rápido para CSV/JSON (evita leer MP4 gigante entero en memoria)
                digest = _sha256_file(p) if size < 50 * 1024 * 1024 else "skipped_large_media"
                integrity["files"][p.name] = {"size_bytes": size, "sha256": digest}
        (self.path / "session_integrity.json").write_text(
            json.dumps(integrity, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return self.metadata
