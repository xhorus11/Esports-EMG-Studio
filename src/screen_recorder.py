"""Grabación de pantalla sincronizada y tolerante a fallos mediante FFmpeg (gdigrab + fMP4).

Características clave:
  - Resuelve automáticamente el binario FFmpeg incluido en imageio-ffmpeg (o empaquetado en el .exe).
  - Graba en formato MP4 fragmentado (+frag_keyframe+empty_moov+default_base_moof):
    incluso ante un cierre inesperado o corte eléctrico, el video hasta el último segundo sigue siendo reproducible.
  - Registra el instante monotónico exacto de arranque respecto a la sesión EMG (video_sync.json)
    para alinear cuadros de video, señal EMG bilateral, clics, teclas y periodos muerto.
  - Genera subtítulos sincronizados (telemetria.srt) para inspección directa en VLC/MPV.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time


def resolve_ffmpeg_exe() -> str | None:
    """Encuentra el ejecutable ffmpeg empaquetado en PyInstaller, imageio-ffmpeg o PATH."""
    # 1. Carpeta temporal de PyInstaller (_MEIPASS) o carpeta del .exe
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "ffmpeg.exe")
        candidates.append(Path(sys.executable).resolve().parent / "ffmpeg.exe")
    for c in candidates:
        if c.is_file():
            return str(c)

    # 2. imageio-ffmpeg instalado en Python
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass

    # 3. PATH del sistema
    found = shutil.which("ffmpeg")
    if found:
        return found
    return None


def _fmt_srt_time(seconds: float) -> str:
    s = max(0.0, seconds)
    ms_total = int(round(s * 1000))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def write_telemetry_srt(
    srt_path: Path,
    duration_s: float,
    video_offset_s: float,
    markers: list[dict],
    intervals: list[dict],
    apm_timeline: list[dict] | None = None,
):
    """Crea un archivo .srt sincronizado con el video mostrando tiempo EMG, APM/EAPM, protocolo y periodos muerto."""
    total_video_s = max(1.0, duration_s - video_offset_s)
    apm_by_sec = {int(round(r["time_s"])): r for r in (apm_timeline or [])}
    lines: list[str] = []
    idx = 1

    # Subtítulo cada segundo indicando tiempo EMG exacto, APM/EAPM y estado actual
    step = 1.0
    t_vid = 0.0
    while t_vid < total_video_s:
        t_emg = t_vid + video_offset_s
        dead_active = any(
            iv.get("kind") == "DEAD" and iv["start_s"] <= t_emg <= iv.get("end_s", duration_s)
            for iv in intervals
        )
        proto_active = any(
            iv.get("kind") == "PROTOCOL" and iv["start_s"] <= t_emg <= iv.get("end_s", duration_s)
            for iv in intervals
        )
        recent_markers = [
            m["label"] for m in markers if abs(m["time_s"] - t_emg) <= 1.2
        ]
        state_txt = "MUERTO" if dead_active else "VIVO"
        proto_txt = "PROTO:ON" if proto_active else "PROTO:OFF"
        mm, ss = divmod(int(max(0, t_emg)), 60)
        hh, mm = divmod(mm, 60)
        apm_row = apm_by_sec.get(int(round(t_emg)))
        apm_txt = f" | APM:{apm_row['apm_5s']:.0f} EAPM:{apm_row['eapm_5s']:.0f}" if apm_row else ""
        caption = f"EMG {hh:02d}:{mm:02d}:{ss:02d}{apm_txt} | {proto_txt} | {state_txt}"
        if recent_markers:
            caption += " | [" + ", ".join(recent_markers[-2:]) + "]"

        lines.append(str(idx))
        lines.append(f"{_fmt_srt_time(t_vid)} --> {_fmt_srt_time(min(total_video_s, t_vid + step))}")
        lines.append(caption)
        lines.append("")
        idx += 1
        t_vid += step

    srt_path.write_text("\n".join(lines), encoding="utf-8")


class ScreenRecorder:
    """Controlador de grabación de pantalla en segundo plano (FFmpeg gdigrab)."""

    def __init__(
        self,
        output_mp4: Path,
        session_start_ns: int,
        fps: int = 20,
        scale: str = "1280x720",
        window_title: str | None = None,
        crop: tuple[int, int] | None = None,
    ):
        self.window_title = window_title
        self.crop = crop
        self.output_mp4 = output_mp4
        self.session_start_ns = session_start_ns
        self.fps = max(5, min(60, int(fps)))
        self.scale = scale
        self.ffmpeg_exe = resolve_ffmpeg_exe()
        self.process: subprocess.Popen | None = None
        self.launch_pc_ns: int | None = None
        self.first_frame_pc_ns: int | None = None
        self.stop_pc_ns: int | None = None
        self.frames_encoded: int = 0
        self.error: str | None = None
        self._stderr_lines: list[str] = []
        self._reader_thread: threading.Thread | None = None

    @property
    def is_available(self) -> bool:
        return self.ffmpeg_exe is not None

    def start(self) -> bool:
        if not self.ffmpeg_exe:
            self.error = "FFmpeg no encontrado; la grabación de pantalla se omitió."
            return False

        vf_parts = ["pad=ceil(iw/2)*2:ceil(ih/2)*2"]
        if self.crop:
            cw, ch = (self.crop[0] // 2) * 2, (self.crop[1] // 2) * 2
            vf_parts = [f"crop={cw}:{ch}:0:0"]
        if self.scale and self.scale.lower() != "native" and "x" in self.scale.lower():
            w, h = self.scale.lower().split("x", 1)
            if w.isdigit() and h.isdigit():
                vf_parts = [f"scale={w}:{h}:force_original_aspect_ratio=decrease", "pad=ceil(iw/2)*2:ceil(ih/2)*2"]

        cmd = [
            self.ffmpeg_exe,
            "-y",
            "-hide_banner",
            "-loglevel", "info",
            "-f", "gdigrab",
            "-framerate", str(self.fps),
            "-draw_mouse", "1",
            "-i", (f"title={self.window_title}" if self.window_title else "desktop"),
            "-vf", ",".join(vf_parts),
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-tune", "zerolatency",
            "-crf", "26",
            "-pix_fmt", "yuv420p",
            "-g", str(self.fps * 2),
            # MP4 fragmentado: resistente a cortes repentinos o cierre forzado
            "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
            str(self.output_mp4),
        ]

        creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        try:
            self.launch_pc_ns = time.perf_counter_ns()
            self.process = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=creationflags,
            )
            self._reader_thread = threading.Thread(target=self._watch_stderr, daemon=True, name="FFmpegWatcher")
            self._reader_thread.start()
            return True
        except Exception as exc:
            self.error = f"Error al iniciar FFmpeg: {exc}"
            self.process = None
            return False

    def _watch_stderr(self):
        assert self.process is not None and self.process.stderr is not None
        try:
            while True:
                chunk = self.process.stderr.readline()
                if not chunk:
                    break
                text = chunk.decode("utf-8", errors="ignore").strip()
                if not text:
                    continue
                if "Press [q]" in text and self.first_frame_pc_ns is None:
                    # FFmpeg ya inicializó la captura: los cuadros empiezan inmediatamente
                    self.first_frame_pc_ns = time.perf_counter_ns()
                if "frame=" in text:
                    if self.first_frame_pc_ns is None:
                        self.first_frame_pc_ns = time.perf_counter_ns()
                    try:
                        after = text.split("frame=", 1)[1].strip()
                        n_str = after.split()[0]
                        if n_str.isdigit():
                            self.frames_encoded = int(n_str)
                    except Exception:
                        pass
                else:
                    self._stderr_lines.append(text)
                    if len(self._stderr_lines) > 40:
                        self._stderr_lines = self._stderr_lines[-30:]
        except Exception:
            pass

    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self) -> dict:
        """Detiene FFmpeg limpiamente enviando 'q' para cerrar el contenedor sin pérdida de cuadros."""
        self.stop_pc_ns = time.perf_counter_ns()
        if self.process is not None:
            if self.process.poll() is None:
                try:
                    if self.process.stdin:
                        self.process.stdin.write(b"q\n")
                        self.process.stdin.flush()
                        self.process.stdin.close()
                except Exception:
                    pass
                try:
                    self.process.wait(timeout=6.0)
                except subprocess.TimeoutExpired:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
            if self._reader_thread:
                self._reader_thread.join(timeout=2.0)

        ref_start_ns = self.first_frame_pc_ns or self.launch_pc_ns or self.session_start_ns
        offset_s = (ref_start_ns - self.session_start_ns) / 1e9
        exists = self.output_mp4.is_file()
        size_bytes = self.output_mp4.stat().st_size if exists else 0
        sync_info = {
            "video_file": self.output_mp4.name,
            "exists": exists,
            "size_bytes": size_bytes,
            "fps": self.fps,
            "scale": self.scale,
            "launch_pc_ns": self.launch_pc_ns,
            "first_frame_pc_ns": self.first_frame_pc_ns,
            "stop_pc_ns": self.stop_pc_ns,
            "video_offset_from_session_start_s": round(offset_s, 6),
            "frames_encoded_reported": self.frames_encoded,
            "container_mode": "fragmented_mp4_crash_safe",
            "error": self.error,
        }
        sync_path = self.output_mp4.parent / "video_sync.json"
        sync_path.write_text(json.dumps(sync_info, ensure_ascii=False, indent=2), encoding="utf-8")
        return sync_info
