"""Punto de entrada principal de Esports EMG Studio (GUI y modo verificación headless)."""
from __future__ import annotations

import argparse
from pathlib import Path
import queue
import sys
import time


def _ensure_src_on_path():
    root = Path(__file__).resolve().parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))


def run_headless_demo(output_dir: Path, seconds: float = 5.0, fs: int = 2000):
    """Ejecuta una simulación bilateral completa sin GUI: adquisición, validación, eventos, análisis y visor HTML."""
    from src.acquisition import DualAcquisitionManager
    from src.analytics import generate_fatigue_report, generate_synced_video_player
    from src.session_manager import SessionManager, build_session_directory
    from src.sync_engine import validate_synchronization

    inbox: queue.Queue = queue.Queue(maxsize=8000)
    acq = DualAcquisitionManager(
        inbox=inbox,
        dual_device=True,
        protocol_mode="demo",
        port_right="DEMO-DER",
        port_left="DEMO-IZQ",
        channels_per_board=1,
        sample_rate_hz=fs,
        notch_hz=50,
    )
    acq.start()
    val_buf = {"right": [], "left": []}
    t0 = time.monotonic()
    # Espera calibración + 2.0 s de validación
    while time.monotonic() - t0 < 3.2:
        try:
            kind, payload = inbox.get(timeout=0.05)
            if kind == "samples":
                side, samples = payload
                val_buf[side].extend(samples)
        except queue.Empty:
            pass

    report = validate_synchronization(val_buf, acq.telemetry(), duration_s=2.0, dual_mode=True, run_cross_corr=True)
    if not report.can_record:
        acq.stop()
        raise RuntimeError(f"La validación de sincronización falló: {report.summary_lines}")

    start_ns = time.perf_counter_ns()
    sess_dir = build_session_directory(
        base_dir=output_dir,
        layout="game_then_subject",
        game_name="League of Legends",
        subject_initials="DEMO",
        date_str="2026-12-07",
        session_label="Verificacion_Dual",
        is_demo=True,
    )
    session = SessionManager(
        session_dir=sess_dir,
        metadata={
            "game_name": "League of Legends",
            "subject_initials": "DEMO",
            "session_label": "Verificacion_Dual",
            "demo": True,
            "sample_rate_hz": fs,
            "notch_hz": 50,
            "finger_mapping": {"left": "indice", "right": "medio"},
        },
        dual_device=True,
        capture_mouse=True,
        capture_keyboard=True,
        sync_report=report,
        start_ns=start_ns,
    )

    session.mark_protocol_start(start_ns + int(0.5 * 1e9))
    dead_started = False
    dead_ended = False
    rec_t0 = time.monotonic()
    click_tick = 0
    while time.monotonic() - rec_t0 < seconds:
        elapsed = time.monotonic() - rec_t0
        now_ns = time.perf_counter_ns()
        if not dead_started and elapsed >= seconds * 0.4:
            session.toggle_dead_period(now_ns)
            dead_started = True
        if dead_started and not dead_ended and elapsed >= seconds * 0.65:
            session.toggle_dead_period(now_ns)
            dead_ended = True
        if int(elapsed * 4) > click_tick:
            click_tick = int(elapsed * 4)
            session.write_click(now_ns, "left" if click_tick % 2 == 0 else "right", True)
            session.write_click(now_ns + 40_000_000, "left" if click_tick % 2 == 0 else "right", False)
            session.write_key(now_ns + 10_000_000, ["Q", "W", "E", "R"][click_tick % 4], True)
            session.write_key(now_ns + 60_000_000, ["Q", "W", "E", "R"][click_tick % 4], False)
        try:
            kind, payload = inbox.get(timeout=0.02)
            if kind == "samples":
                _, samples = payload
                for s in samples:
                    session.write_sample(s)
        except queue.Empty:
            pass

    session.mark_protocol_end()
    acq.stop()
    meta = session.close(safe_finalize=True)
    fatigue = generate_fatigue_report(session.path)
    html_player = generate_synced_video_player(session.path)
    print(f"OK Dual Demo: {session.path}")
    print(f"Sync: {report.overall_status} | Muestras Der={meta['samples_right']} Izq={meta['samples_left']}")
    print(f"Fatiga PNG: {fatigue['png_path']} | Visor HTML: {html_player}")


def main():
    _ensure_src_on_path()
    parser = argparse.ArgumentParser(description="Esports EMG Studio — Dual UNO R4 Minima")
    parser.add_argument("--demo", action="store_true", help="Iniciar con modo Demo Esports seleccionado")
    parser.add_argument("--demo-headless", action="store_true", help="Ejecutar prueba integral sin ventana")
    parser.add_argument("--seconds", type=float, default=5.0, help="Duración de prueba headless (s)")
    parser.add_argument("--fs", type=int, choices=[1000, 2000, 4000], default=2000, help="Frecuencia de muestreo demo")
    parser.add_argument("--tour", type=Path, help="Ejecuta un recorrido guiado automatico (JSON) y graba la ventana")
    parser.add_argument("--tour-out", type=Path, help="Carpeta de salida del recorrido guiado")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent / "test_demo_out")
    args = parser.parse_args()

    if args.demo_headless:
        run_headless_demo(args.output, seconds=args.seconds, fs=args.fs)
        return

    import tkinter as tk
    from src.gui import EsportsEMGApp

    root = tk.Tk()
    app = EsportsEMGApp(root, demo_startup=args.demo, tour=bool(args.tour))
    if args.tour:
        out_dir = args.tour_out or (Path(__file__).resolve().parent / "tutorial" / "output")
        app.start_tour(args.tour, out_dir)
    root.mainloop()


if __name__ == "__main__":
    main()
