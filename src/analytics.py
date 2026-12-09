"""Análisis biomédico de fatiga muscular (JASA: RMS + MDF/MNF + Espectrograma)
y generador del Visor Interactivo Sincronizado Video + EMG + Clics + Periodos Muerto.
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import numpy as np
from scipy import signal as sp_signal

from .apm_engine import reconstruct_apm_from_session
from .dsp import compute_spectral_fatigue, estimate_fatigue_slope_hz_per_min


def _load_or_reconstruct_apm(session_dir: Path, meta: dict) -> tuple[dict, list[dict]]:
    apm_csv = session_dir / "apm_timeline.csv"
    summary = meta.get("apm_summary")
    timeline: list[dict] = []
    if apm_csv.is_file():
        with apm_csv.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    timeline.append({
                        "time_s": float(row["time_s"]),
                        "apm_5s": float(row["apm_5s"]),
                        "eapm_5s": float(row["eapm_5s"]),
                        "apm_10s": float(row.get("apm_10s", 0.0)),
                        "spam_pct": float(row.get("spam_pct", 0.0)),
                    })
                except (KeyError, ValueError):
                    continue
    if not timeline or not summary:
        try:
            _, rec_sum, rec_tl = reconstruct_apm_from_session(session_dir)
            summary = summary or rec_sum
            if not timeline:
                timeline = rec_tl
        except Exception:
            summary = summary or {}
    return summary or {}, timeline


def _read_emg_csv(path: Path):
    if not path.is_file():
        return None
    times, filt1, rms1, filt2, rms2, missing = [], [], [], [], [], []
    has_ch2 = False
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                t = float(row["time_s_est"])
                f1 = float(row["ch1_filtered"])
                r1 = float(row["ch1_rms_100ms"])
                m = int(row.get("missing_before") or 0)
            except (KeyError, ValueError):
                continue
            times.append(t)
            filt1.append(f1)
            rms1.append(r1)
            missing.append(m)
            c2_raw = (row.get("ch2_filtered") or "").strip()
            r2_raw = (row.get("ch2_rms_100ms") or "").strip()
            if c2_raw and r2_raw:
                try:
                    filt2.append(float(c2_raw))
                    rms2.append(float(r2_raw))
                    has_ch2 = True
                except ValueError:
                    filt2.append(float("nan"))
                    rms2.append(float("nan"))
            else:
                filt2.append(float("nan"))
                rms2.append(float("nan"))
    if len(times) < 2:
        return None
    out = {
        "times": np.asarray(times, dtype=np.float64),
        "filtered": np.asarray(filt1, dtype=np.float64),
        "rms": np.asarray(rms1, dtype=np.float64),
        "missing": np.asarray(missing, dtype=np.int64),
        "has_ch2": has_ch2,
    }
    if has_ch2:
        out["filtered_ch2"] = np.asarray(filt2, dtype=np.float64)
        out["rms_ch2"] = np.asarray(rms2, dtype=np.float64)
    return out


def _read_events_csv(path: Path, action_filter: str | None = "press"):
    if not path.is_file():
        return []
    out = []
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if action_filter and row.get("action") != action_filter:
                continue
            try:
                out.append((float(row["time_s"]), row.get("button") or row.get("key") or "", row.get("action", "")))
            except (KeyError, ValueError):
                continue
    return out


def _read_markers_and_intervals(session_dir: Path):
    markers = []
    m_path = session_dir / "markers.csv"
    if m_path.is_file():
        with m_path.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    markers.append({
                        "time_s": float(row["time_s"]),
                        "category": row.get("category", "custom"),
                        "label": row.get("label", ""),
                    })
                except (KeyError, ValueError):
                    continue
    intervals = []
    i_path = session_dir / "intervals.csv"
    if i_path.is_file():
        with i_path.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    intervals.append({
                        "kind": row.get("kind", ""),
                        "start_s": float(row["start_s"]),
                        "end_s": float(row["end_s"]),
                        "duration_s": float(row["duration_s"]),
                        "note": row.get("note", ""),
                    })
                except (KeyError, ValueError):
                    continue
    return markers, intervals


def _decimate_minmax(times: np.ndarray, values: np.ndarray, max_points: int = 4000):
    if len(times) <= max_points:
        return times, values
    stride = max(1, len(times) // (max_points // 2))
    idx = []
    for start in range(0, len(times), stride):
        seg = values[start:start + stride]
        if seg.size == 0:
            continue
        i_min = start + int(np.argmin(seg))
        i_max = start + int(np.argmax(seg))
        if i_min <= i_max:
            idx.extend((i_min, i_max))
        else:
            idx.extend((i_max, i_min))
    idx_arr = np.asarray(idx, dtype=np.int64)
    return times[idx_arr], values[idx_arr]


def _compute_windowed_fatigue(
    emg: dict,
    fs: float,
    intervals: list[dict],
    events: list[tuple],
    mvc_rms: float | None = None,
    window_s: float = 2.0,
    step_s: float = 1.0,
    sig_key: str = "filtered",
) -> list[dict]:
    times = emg["times"]
    sig = emg[sig_key]
    t_start = float(times[0])
    t_end = float(times[-1])
    rows = []
    t = t_start
    ev_times = np.asarray([e[0] for e in events], dtype=np.float64) if events else np.empty(0)
    while t + window_s <= t_end + 1e-6:
        i0 = int(np.searchsorted(times, t))
        i1 = int(np.searchsorted(times, t + window_s))
        if i1 - i0 >= max(64, int(fs * 0.25)):
            center = t + window_s * 0.5
            mdf, mnf, rms_val = compute_spectral_fatigue(sig[i0:i1], fs)
            dead = any(iv["kind"] == "DEAD" and iv["start_s"] <= center <= iv["end_s"] for iv in intervals)
            proto = any(iv["kind"] == "PROTOCOL" and iv["start_s"] <= center <= iv["end_s"] for iv in intervals)
            ev_count = int(np.sum((ev_times >= t) & (ev_times < t + window_s))) if ev_times.size else 0
            ev_per_min = ev_count * (60.0 / window_s)
            pct_mvc = (rms_val / mvc_rms * 100.0) if (mvc_rms and mvc_rms > 0) else float("nan")
            rows.append({
                "time_s": round(center, 3),
                "rms_adc": round(rms_val, 3),
                "pct_mvc": round(pct_mvc, 2) if math.isfinite(pct_mvc) else "",
                "mdf_hz": round(mdf, 2) if math.isfinite(mdf) else "",
                "mnf_hz": round(mnf, 2) if math.isfinite(mnf) else "",
                "events_per_min": round(ev_per_min, 1),
                "is_dead": int(dead),
                "in_protocol": int(proto),
            })
        t += step_s
    return rows


def generate_fatigue_report(session_dir: Path) -> dict:
    """Genera fatiga_metricas.csv y analisis_fatiga.png dentro de la carpeta de sesión."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    session_dir = Path(session_dir)
    meta = json.loads((session_dir / "metadata.json").read_text(encoding="utf-8"))
    fs = float(meta.get("sample_rate_hz", 2000))
    emg_r = _read_emg_csv(session_dir / "emg_right.csv")
    emg_l = _read_emg_csv(session_dir / "emg_left.csv")
    if emg_r is None and emg_l is None:
        raise ValueError("No se encontraron archivos emg_right.csv ni emg_left.csv válidos.")

    clicks = _read_events_csv(session_dir / "clicks.csv", action_filter="press")
    keys = _read_events_csv(session_dir / "keys.csv", action_filter="press")
    markers, intervals = _read_markers_and_intervals(session_dir)
    apm_summary, apm_timeline = _load_or_reconstruct_apm(session_dir, meta)
    apm_by_sec = {int(round(r["time_s"])): r for r in apm_timeline}

    mvc_r = meta.get("mvc_rms_right")
    mvc_l = meta.get("mvc_rms_left")
    win_r = _compute_windowed_fatigue(emg_r, fs, intervals, clicks, mvc_r) if emg_r else []
    win_r2 = _compute_windowed_fatigue(emg_r, fs, intervals, clicks, None, sig_key="filtered_ch2") if (emg_r and emg_r.get("has_ch2")) else []
    win_l = _compute_windowed_fatigue(emg_l, fs, intervals, keys, mvc_l) if emg_l else []
    win_l2 = _compute_windowed_fatigue(emg_l, fs, intervals, keys, None, sig_key="filtered_ch2") if (emg_l and emg_l.get("has_ch2")) else []

    # Exportar CSV estructurado para análisis estadístico (R / SPSS / Python) incluyendo APM/EAPM
    csv_out = session_dir / "fatiga_metricas.csv"
    with csv_out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "side", "time_s", "rms_adc", "pct_mvc", "mdf_hz", "mnf_hz",
            "events_per_min", "apm_5s", "eapm_5s", "spam_pct", "is_dead", "in_protocol",
        ])
        for side_name, rows in (("right_ch1", win_r), ("right_ch2", win_r2), ("left_ch1", win_l), ("left_ch2", win_l2)):
            for r in rows:
                ar = apm_by_sec.get(int(round(r["time_s"])))
                w.writerow([
                    side_name, r["time_s"], r["rms_adc"], r["pct_mvc"], r["mdf_hz"], r["mnf_hz"],
                    r["events_per_min"],
                    ar["apm_5s"] if ar else "",
                    ar["eapm_5s"] if ar else "",
                    ar["spam_pct"] if ar else "",
                    r["is_dead"], r["in_protocol"],
                ])

    def _slope_alive(rows):
        alive = [r for r in rows if r["is_dead"] == 0 and isinstance(r["mdf_hz"], float)]
        if len(alive) < 3:
            alive = [r for r in rows if isinstance(r["mdf_hz"], float)]
        if len(alive) < 3:
            return float("nan")
        return estimate_fatigue_slope_hz_per_min(
            np.array([r["time_s"] for r in alive]),
            np.array([r["mdf_hz"] for r in alive]),
        )

    slope_r = _slope_alive(win_r)
    slope_l = _slope_alive(win_l)

    # Construcción de figura multipanel de alta resolución (incluye CH1/CH2, APM/EAPM, MDF y Espectrograma)
    has_r2 = bool(emg_r and emg_r.get("has_ch2"))
    has_l2 = bool(emg_l and emg_l.get("has_ch2"))
    has_apm = bool(apm_timeline and (clicks or keys))
    num_panels = (
        int(emg_r is not None) + int(has_r2)
        + int(emg_l is not None) + int(has_l2)
        + int(has_apm)
        + 2  # MDF + Espectrograma
    )
    fig, axes = plt.subplots(num_panels, 1, figsize=(15, 2.9 * num_panels), sharex=True)
    if num_panels == 1:
        axes = [axes]

    ax_idx = 0
    dead_intervals = [iv for iv in intervals if iv["kind"] == "DEAD"]
    proto_starts = [m["time_s"] for m in markers if m["label"] == "PROTOCOL_START"]
    proto_ends = [m["time_s"] for m in markers if m["label"] == "PROTOCOL_END"]

    def _decorate_timeline(ax):
        for k, iv in enumerate(dead_intervals):
            ax.axvspan(iv["start_s"], iv["end_s"], color="#ef4444", alpha=0.16,
                       label="Periodo MUERTO" if k == 0 else None)
        for k, ts in enumerate(proto_starts):
            ax.axvline(ts, color="#16a34a", linestyle="--", lw=1.6,
                       label="Inicio Protocolo" if k == 0 else None)
        for k, te in enumerate(proto_ends):
            ax.axvline(te, color="#dc2626", linestyle="--", lw=1.6,
                       label="Fin Protocolo" if k == 0 else None)

    if emg_r is not None:
        ax = axes[ax_idx]
        ax_idx += 1
        tr, vr = _decimate_minmax(emg_r["times"], emg_r["filtered"], 5000)
        tr_rms, v_rms = _decimate_minmax(emg_r["times"], emg_r["rms"], 3000)
        ax.plot(tr, vr, color="#0284c7", lw=0.6, alpha=0.85, label="EMG Der CH1 (A0)")
        ax.plot(tr_rms, v_rms, color="#f97316", lw=1.2, label="RMS 100 ms")
        if clicks:
            ymax = float(np.percentile(np.abs(vr), 99.5)) if vr.size else 500.0
            ax.scatter([c[0] for c in clicks], [ymax * 1.05] * len(clicks), s=10, marker="v",
                       color="#10b981", alpha=0.75, label=f"Clics ({len(clicks)})", zorder=4)
        _decorate_timeline(ax)
        ax.set_ylabel("Amplitud (cuentas ADC)")
        ax.set_title(f"{meta.get('game_name', 'Esports')} · Sujeto {meta.get('subject_initials', '')} · Antebrazo Derecho CH1 (Mouse · A0)")
        ax.grid(alpha=0.2)
        ax.legend(loc="upper right", fontsize=8, ncol=3)

        if has_r2:
            ax = axes[ax_idx]
            ax_idx += 1
            tr2, vr2 = _decimate_minmax(emg_r["times"], emg_r["filtered_ch2"], 5000)
            tr2_rms, v2_rms = _decimate_minmax(emg_r["times"], emg_r["rms_ch2"], 3000)
            ax.plot(tr2, vr2, color="#6366f1", lw=0.6, alpha=0.85, label="EMG Der CH2 (A2)")
            ax.plot(tr2_rms, v2_rms, color="#ec4899", lw=1.2, label="RMS 100 ms")
            _decorate_timeline(ax)
            ax.set_ylabel("Amplitud (cuentas ADC)")
            ax.set_title("Antebrazo Derecho CH2 (Mouse · A2 / BioAmp EXG Pill)")
            ax.grid(alpha=0.2)
            ax.legend(loc="upper right", fontsize=8, ncol=3)

    if emg_l is not None:
        ax = axes[ax_idx]
        ax_idx += 1
        tl, vl = _decimate_minmax(emg_l["times"], emg_l["filtered"], 5000)
        tl_rms, vl_rms = _decimate_minmax(emg_l["times"], emg_l["rms"], 3000)
        ax.plot(tl, vl, color="#0d9488", lw=0.6, alpha=0.85, label="EMG Izq CH1 (A0)")
        ax.plot(tl_rms, vl_rms, color="#eab308", lw=1.2, label="RMS 100 ms")
        if keys:
            ymax = float(np.percentile(np.abs(vl), 99.5)) if vl.size else 500.0
            ax.scatter([k[0] for k in keys], [ymax * 1.05] * len(keys), s=10, marker="v",
                       color="#8b5cf6", alpha=0.75, label=f"Teclas ({len(keys)})", zorder=4)
        _decorate_timeline(ax)
        ax.set_ylabel("Amplitud (cuentas ADC)")
        ax.set_title("Antebrazo Izquierdo CH1 (Teclado · A0)")
        ax.grid(alpha=0.2)
        ax.legend(loc="upper right", fontsize=8, ncol=3)

        if has_l2:
            ax = axes[ax_idx]
            ax_idx += 1
            tl2, vl2 = _decimate_minmax(emg_l["times"], emg_l["filtered_ch2"], 5000)
            tl2_rms, vl2_rms = _decimate_minmax(emg_l["times"], emg_l["rms_ch2"], 3000)
            ax.plot(tl2, vl2, color="#10b981", lw=0.6, alpha=0.85, label="EMG Izq CH2 (A2)")
            ax.plot(tl2_rms, vl2_rms, color="#f59e0b", lw=1.2, label="RMS 100 ms")
            _decorate_timeline(ax)
            ax.set_ylabel("Amplitud (cuentas ADC)")
            ax.set_title("Antebrazo Izquierdo CH2 (Teclado · A2 / BioAmp EXG Pill)")
            ax.grid(alpha=0.2)
            ax.legend(loc="upper right", fontsize=8, ncol=3)

    # Panel APM Bruto vs EAPM Efectivo (si hubo clics/teclas registrados)
    if has_apm:
        ax_apm = axes[ax_idx]
        ax_idx += 1
        ta = np.array([r["time_s"] for r in apm_timeline])
        y_apm = np.array([r["apm_5s"] for r in apm_timeline])
        y_eapm = np.array([r["eapm_5s"] for r in apm_timeline])
        ax_apm.plot(ta, y_apm, color="#2563eb", lw=1.4, label=f"APM Bruto 5s (Prom {apm_summary.get('avg_apm_active_alive', 0):.0f} · Peak {apm_summary.get('peak_apm_5s', 0):.0f})")
        ax_apm.plot(ta, y_eapm, color="#16a34a", lw=1.4, label=f"EAPM Efectivo 5s (Prom {apm_summary.get('avg_eapm_active_alive', 0):.0f} · Spam {apm_summary.get('spam_pct', 0):.1f}%)")
        ax_apm.fill_between(ta, y_eapm, y_apm, color="#f59e0b", alpha=0.18, label="Brecha Spam (APM − EAPM)")
        _decorate_timeline(ax_apm)
        ax_apm.set_ylabel("Acciones / min (APM)")
        ax_apm.set_title("Carga Motora: APM Bruto vs EAPM Efectivo (ventana 5 s · reloj real)")
        ax_apm.grid(alpha=0.2)
        ax_apm.legend(loc="upper right", fontsize=8, ncol=3)

    # Panel MDF (Curva de fatiga espectral)
    ax_mdf = axes[ax_idx]
    ax_idx += 1
    for rows, color, name, slope in (
        (win_r, "#0284c7", "MDF Derecho (Mouse)", slope_r),
        (win_l, "#0d9488", "MDF Izquierdo (Teclado)", slope_l),
    ):
        pts = [(r["time_s"], r["mdf_hz"]) for r in rows if isinstance(r["mdf_hz"], float)]
        if pts:
            xs = np.array([p[0] for p in pts])
            ys = np.array([p[1] for p in pts])
            slope_txt = f" ({slope:+.2f} Hz/min)" if math.isfinite(slope) else ""
            ax_mdf.plot(xs, ys, "-o", markersize=2.5, lw=1.3, color=color, label=f"{name}{slope_txt}")
    _decorate_timeline(ax_mdf)
    ax_mdf.set_ylabel("Frecuencia Mediana MDF (Hz)")
    ax_mdf.set_title("Biomarcador de Fatiga Muscular (Frecuencia Mediana MDF · descenso = fatiga periférica)")
    ax_mdf.grid(alpha=0.2)
    ax_mdf.legend(loc="upper right", fontsize=8)

    # Panel Espectrograma Tiempo-Frecuencia (20..450 Hz)
    ax_spec = axes[ax_idx]
    primary = emg_r if emg_r is not None else emg_l
    sig = primary["filtered"]
    t_arr = primary["times"]
    nperseg = min(len(sig), max(128, int(round(fs * 0.25))))
    if len(sig) >= 128:
        freqs, stft_t, sxx = sp_signal.spectrogram(
            sig, fs=fs, window="hann", nperseg=nperseg, noverlap=nperseg // 2, mode="psd",
        )
        band_mask = (freqs >= 20) & (freqs <= min(450, fs * 0.45))
        f_b = freqs[band_mask]
        p_b = sxx[band_mask, :]
        if f_b.size > 1 and p_b.size > 0:
            p_max = max(float(np.max(p_b)), 1e-12)
            db = 10.0 * np.log10(np.maximum(p_b / p_max, 1e-6))
            mesh = ax_spec.pcolormesh(t_arr[0] + stft_t, f_b, db, shading="auto", cmap="magma", vmin=-40, vmax=0)
            fig.colorbar(mesh, ax=ax_spec, pad=0.01, label="Potencia rel. (dB)")
    _decorate_timeline(ax_spec)
    ax_spec.set_ylabel("Frecuencia (Hz)")
    ax_spec.set_xlabel("Tiempo desde Grabar (segundos [s])")
    ax_spec.xaxis.set_major_formatter(FuncFormatter(lambda x, _pos: f"{x:.1f} s"))
    ax_spec.set_title("Espectrograma Tiempo-Frecuencia sEMG (20–450 Hz · Antebrazo Principal)")
    ax_spec.grid(alpha=0.15)

    fig.tight_layout()
    png_out = session_dir / "analisis_fatiga.png"
    fig.savefig(png_out, dpi=150)
    plt.close(fig)

    return {
        "png_path": str(png_out),
        "csv_path": str(csv_out),
        "mdf_slope_right_hz_min": round(slope_r, 3) if math.isfinite(slope_r) else None,
        "mdf_slope_left_hz_min": round(slope_l, 3) if math.isfinite(slope_l) else None,
        "apm_summary": apm_summary,
        "dead_intervals": len(dead_intervals),
        "clicks": len(clicks),
        "keys": len(keys),
    }


def generate_synced_video_player(session_dir: Path) -> Path:
    """Genera visor_sincronizado.html: reproductor interactivo Video + EMG Bilateral + Clics + Periodos Muerto.

    - Al hacer clic en cualquier instante del gráfico EMG, el video salta exactamente a ese segundo.
    - Mientras se reproduce el video, un cursor vertical rojo recorre sincronizadamente todos los canales.
    - Incluye botones de salto directo a Inicio/Fin de Protocolo y cada periodo MUERTO.
    """
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    session_dir = Path(session_dir)
    meta = json.loads((session_dir / "metadata.json").read_text(encoding="utf-8"))
    emg_r = _read_emg_csv(session_dir / "emg_right.csv")
    emg_l = _read_emg_csv(session_dir / "emg_left.csv")
    clicks = _read_events_csv(session_dir / "clicks.csv", action_filter=None)
    keys = _read_events_csv(session_dir / "keys.csv", action_filter="press")
    markers, intervals = _read_markers_and_intervals(session_dir)
    apm_summary, apm_timeline = _load_or_reconstruct_apm(session_dir, meta)
    has_apm = bool(apm_timeline and (clicks or keys))

    video_sync = meta.get("video_sync") or {}
    if not video_sync and (session_dir / "video_sync.json").is_file():
        video_sync = json.loads((session_dir / "video_sync.json").read_text(encoding="utf-8"))
    video_file = video_sync.get("video_file", "gameplay.mp4")
    has_video = (session_dir / video_file).is_file() and (session_dir / video_file).stat().st_size > 1024
    video_offset_s = float(video_sync.get("video_offset_from_session_start_s", 0.0))

    rows = []
    if emg_r is not None:
        rows.append("Antebrazo Derecho CH1 (A0 · Mouse) · EMG + RMS")
        if emg_r.get("has_ch2"):
            rows.append("Antebrazo Derecho CH2 (A2 · Mouse) · EMG + RMS")
    if emg_l is not None:
        rows.append("Antebrazo Izquierdo CH1 (A0 · Teclado) · EMG + RMS")
        if emg_l.get("has_ch2"):
            rows.append("Antebrazo Izquierdo CH2 (A2 · Teclado) · EMG + RMS")
    if has_apm:
        rows.append("APM Bruto vs EAPM Efectivo (Acciones/min · Ventana 5 s)")
    rows.append("Eventos Sincronizados (Clics Mouse + Teclas Juego)")

    fig = make_subplots(
        rows=len(rows), cols=1, shared_xaxes=True,
        vertical_spacing=0.06, subplot_titles=rows,
    )

    cur_row = 1
    if emg_r is not None:
        tr, vr = _decimate_minmax(emg_r["times"], emg_r["filtered"], 6000)
        tr_r, vr_r = _decimate_minmax(emg_r["times"], emg_r["rms"], 3000)
        fig.add_trace(go.Scattergl(x=tr.tolist(), y=vr.tolist(), mode="lines", name="EMG Der CH1",
                                   line=dict(color="#38bdf8", width=1)), row=cur_row, col=1)
        fig.add_trace(go.Scattergl(x=tr_r.tolist(), y=vr_r.tolist(), mode="lines", name="RMS Der CH1",
                                   line=dict(color="#fb923c", width=1.6)), row=cur_row, col=1)
        fig.update_yaxes(title_text="Amplitud (cuentas ADC)", row=cur_row, col=1)
        cur_row += 1
        if emg_r.get("has_ch2"):
            tr2, vr2 = _decimate_minmax(emg_r["times"], emg_r["filtered_ch2"], 6000)
            tr2_r, vr2_r = _decimate_minmax(emg_r["times"], emg_r["rms_ch2"], 3000)
            fig.add_trace(go.Scattergl(x=tr2.tolist(), y=vr2.tolist(), mode="lines", name="EMG Der CH2",
                                       line=dict(color="#818cf8", width=1)), row=cur_row, col=1)
            fig.add_trace(go.Scattergl(x=tr2_r.tolist(), y=vr2_r.tolist(), mode="lines", name="RMS Der CH2",
                                       line=dict(color="#f472b6", width=1.6)), row=cur_row, col=1)
            fig.update_yaxes(title_text="Amplitud (cuentas ADC)", row=cur_row, col=1)
            cur_row += 1

    if emg_l is not None:
        tl, vl = _decimate_minmax(emg_l["times"], emg_l["filtered"], 6000)
        tl_r, vl_r = _decimate_minmax(emg_l["times"], emg_l["rms"], 3000)
        fig.add_trace(go.Scattergl(x=tl.tolist(), y=vl.tolist(), mode="lines", name="EMG Izq CH1",
                                   line=dict(color="#2dd4bf", width=1)), row=cur_row, col=1)
        fig.add_trace(go.Scattergl(x=tl_r.tolist(), y=vl_r.tolist(), mode="lines", name="RMS Izq CH1",
                                   line=dict(color="#facc15", width=1.6)), row=cur_row, col=1)
        fig.update_yaxes(title_text="Amplitud (cuentas ADC)", row=cur_row, col=1)
        cur_row += 1
        if emg_l.get("has_ch2"):
            tl2, vl2 = _decimate_minmax(emg_l["times"], emg_l["filtered_ch2"], 6000)
            tl2_r, vl2_r = _decimate_minmax(emg_l["times"], emg_l["rms_ch2"], 3000)
            fig.add_trace(go.Scattergl(x=tl2.tolist(), y=vl2.tolist(), mode="lines", name="EMG Izq CH2",
                                       line=dict(color="#34d399", width=1)), row=cur_row, col=1)
            fig.add_trace(go.Scattergl(x=tl2_r.tolist(), y=vl2_r.tolist(), mode="lines", name="RMS Izq CH2",
                                       line=dict(color="#fbbf24", width=1.6)), row=cur_row, col=1)
            fig.update_yaxes(title_text="Amplitud (cuentas ADC)", row=cur_row, col=1)
            cur_row += 1

    # Panel APM / EAPM sincronizado (si hubo clics/teclas)
    if has_apm:
        ta = [r["time_s"] for r in apm_timeline]
        fig.add_trace(go.Scatter(x=ta, y=[r["apm_5s"] for r in apm_timeline], mode="lines", name="APM Bruto (5s)",
                                 line=dict(color="#60a5fa", width=1.8)), row=cur_row, col=1)
        fig.add_trace(go.Scatter(x=ta, y=[r["eapm_5s"] for r in apm_timeline], mode="lines", name="EAPM Efectivo (5s)",
                                 line=dict(color="#22c55e", width=1.8)), row=cur_row, col=1)
        fig.update_yaxes(title_text="Acciones / min", row=cur_row, col=1)
        cur_row += 1

    # Panel de eventos (Clics + Teclas)
    left_press = [c[0] for c in clicks if c[1] == "left" and c[2] == "press"]
    right_press = [c[0] for c in clicks if c[1] == "right" and c[2] == "press"]
    key_press_t = [k[0] for k in keys]
    key_press_lbl = [k[1] for k in keys]
    if left_press:
        fig.add_trace(go.Scatter(x=left_press, y=[2] * len(left_press), mode="markers", name="Clic Izq",
                                 marker=dict(color="#10b981", size=7, symbol="circle")), row=cur_row, col=1)
    if right_press:
        fig.add_trace(go.Scatter(x=right_press, y=[1] * len(right_press), mode="markers", name="Clic Der",
                                 marker=dict(color="#a855f7", size=7, symbol="diamond")), row=cur_row, col=1)
    if key_press_t:
        fig.add_trace(go.Scatter(x=key_press_t, y=[0] * len(key_press_t), mode="markers", name="Teclas",
                                 text=key_press_lbl, marker=dict(color="#f43f5e", size=6, symbol="square")), row=cur_row, col=1)
    fig.update_yaxes(title_text="Eventos", tickvals=[0, 1, 2], ticktext=["Teclado", "Mouse Der", "Mouse Izq"], range=[-0.6, 2.6], row=cur_row, col=1)
    fig.update_xaxes(title_text="Tiempo desde Grabar (segundos [s]) — haz clic para saltar el video", ticksuffix=" s", row=cur_row, col=1)

    # Sombreados de periodos MUERTO y líneas de PROTOCOLO
    shapes = []
    for iv in intervals:
        if iv["kind"] == "DEAD":
            shapes.append(dict(
                type="rect", xref="x", yref="paper",
                x0=iv["start_s"], x1=iv["end_s"], y0=0, y1=1,
                fillcolor="rgba(239,68,68,0.20)", line=dict(color="rgba(239,68,68,0.6)", width=1),
                layer="below",
            ))
    for m in markers:
        if m["label"] == "PROTOCOL_START":
            shapes.append(dict(type="line", xref="x", yref="paper", x0=m["time_s"], x1=m["time_s"], y0=0, y1=1,
                               line=dict(color="#22c55e", width=2, dash="dash")))
        elif m["label"] == "PROTOCOL_END":
            shapes.append(dict(type="line", xref="x", yref="paper", x0=m["time_s"], x1=m["time_s"], y0=0, y1=1,
                               line=dict(color="#ef4444", width=2, dash="dash")))
        elif m["category"] == "custom":
            shapes.append(dict(type="line", xref="x", yref="paper", x0=m["time_s"], x1=m["time_s"], y0=0, y1=1,
                               line=dict(color="#f59e0b", width=1.5, dash="dot")))

    # Último shape: cursor sincronizado móvil del video (índice fijo al final)
    cursor_shape_index = len(shapes)
    shapes.append(dict(
        type="line", xref="x", yref="paper", x0=0, x1=0, y0=0, y1=1,
        line=dict(color="#ff2e63", width=2.5),
    ))

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#0f172a",
        plot_bgcolor="#111827",
        height=640,
        margin=dict(l=60, r=25, t=45, b=50),
        hovermode="x unified",
        shapes=shapes,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )

    plot_div = fig.to_html(full_html=False, include_plotlyjs=True, div_id="emgPlot")

    # Botones de navegación rápida a eventos relevantes
    jump_buttons = []
    for m in markers:
        lbl = f"{m['label']} ({m['time_s']:.1f}s)"
        jump_buttons.append(f'<button class="jump-btn" onclick="seekToEmgTime({m["time_s"]:.3f})">{lbl}</button>')
    for idx_d, iv in enumerate([i for i in intervals if i["kind"] == "DEAD"], start=1):
        lbl = f"MUERTO #{idx_d}: {iv['start_s']:.1f}s – {iv['end_s']:.1f}s ({iv['duration_s']:.1f}s)"
        jump_buttons.append(f'<button class="jump-btn dead-btn" onclick="seekToEmgTime({iv["start_s"]:.3f})">{lbl}</button>')

    video_block = (
        f"""
        <div class="video-card">
          <video id="gameVideo" controls preload="metadata">
            <source src="{video_file}" type="video/mp4">
            Tu navegador no pudo reproducir el archivo {video_file}.
          </video>
          <div class="sync-bar">
            <span>⏱ Tiempo EMG sincronizado: <strong id="emgClock">0.00 s</strong></span>
            <span>Offset video→EMG: <strong>{video_offset_s:+.3f} s</strong></span>
            <span>Velocidad:
              <button onclick="setRate(0.5)">0.5x</button>
              <button onclick="setRate(1.0)">1x</button>
              <button onclick="setRate(1.5)">1.5x</button>
              <button onclick="setRate(2.0)">2x</button>
            </span>
          </div>
        </div>
        """
        if has_video
        else '<div class="no-video">Sin grabación de video en esta sesión (solo telemetría EMG + eventos sincronizados).</div>'
    )

    title = f"Visor Sincronizado · {meta.get('game_name', 'Esports')} · {meta.get('subject_initials', '')} · {session_dir.name}"
    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
  body {{ margin: 0; font-family: 'Segoe UI', system-ui, sans-serif; background: #0b1120; color: #e2e8f0; }}
  header {{ padding: 14px 22px; background: #111827; border-bottom: 1px solid #1e293b; display: flex; justify-content: space-between; align-items: center; }}
  header h1 {{ margin: 0; font-size: 18px; color: #38bdf8; }}
  .meta {{ font-size: 13px; color: #94a3b8; }}
  .container {{ padding: 14px 20px; max-width: 1560px; margin: 0 auto; }}
  .video-card {{ background: #111827; border: 1px solid #1e293b; border-radius: 10px; padding: 12px; margin-bottom: 12px; }}
  video {{ width: 100%; max-height: 430px; background: #000; border-radius: 6px; }}
  .sync-bar {{ display: flex; gap: 18px; align-items: center; margin-top: 8px; font-size: 13px; flex-wrap: wrap; }}
  .sync-bar button {{ background: #1e293b; color: #e2e8f0; border: 1px solid #334155; border-radius: 5px; padding: 4px 9px; cursor: pointer; }}
  .sync-bar button:hover {{ background: #38bdf8; color: #0f172a; }}
  .jumps {{ display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }}
  .jump-btn {{ background: #1e293b; color: #e2e8f0; border: 1px solid #334155; border-radius: 6px; padding: 5px 10px; font-size: 12px; cursor: pointer; }}
  .jump-btn:hover {{ background: #0284c7; }}
  .dead-btn {{ border-color: #ef4444; color: #fca5a5; }}
  .dead-btn:hover {{ background: #b91c1c; color: #fff; }}
  .no-video {{ padding: 12px; background: #1e293b; border-radius: 8px; margin-bottom: 12px; color: #94a3b8; }}
</style>
</head>
<body>
<header>
  <h1>Esports EMG Studio · Visor Sincronizado Video + sEMG + APM</h1>
  <div class="meta">Juego: <b>{meta.get('game_name', '-')}</b> | Sujeto: <b>{meta.get('subject_initials', '-')}</b> | Duración: <b>{meta.get('duration_s', 0):.1f} s</b> | APM Activo: <b>{apm_summary.get('avg_apm_active_alive', 0):.0f}</b> (EAPM: <b>{apm_summary.get('avg_eapm_active_alive', 0):.0f}</b> · Peak 5s: <b>{apm_summary.get('peak_apm_5s', 0):.0f}</b>)</div>
</header>
<div class="container">
  {video_block}
  <div class="jumps">{''.join(jump_buttons) if jump_buttons else '<span class="meta">Sin marcadores guardados en esta sesión.</span>'}</div>
  <div id="plotWrap">{plot_div}</div>
</div>
<script>
const VIDEO_OFFSET_S = {video_offset_s:.6f};
const CURSOR_IDX = {cursor_shape_index};
const video = document.getElementById('gameVideo');
const plotEl = document.getElementById('emgPlot');
const clockEl = document.getElementById('emgClock');

function updateCursor(emgTimeS) {{
  if (clockEl) clockEl.textContent = emgTimeS.toFixed(2) + ' s';
  if (plotEl && plotEl.layout && plotEl.layout.shapes) {{
    const upd = {{}};
    upd['shapes[' + CURSOR_IDX + '].x0'] = emgTimeS;
    upd['shapes[' + CURSOR_IDX + '].x1'] = emgTimeS;
    Plotly.relayout(plotEl, upd);
  }}
}}

function seekToEmgTime(emgTimeS) {{
  updateCursor(emgTimeS);
  if (video) {{
    video.currentTime = Math.max(0, emgTimeS - VIDEO_OFFSET_S);
  }}
}}

function setRate(r) {{ if (video) video.playbackRate = r; }}

if (plotEl) {{
  plotEl.on('plotly_click', function(ev) {{
    if (ev && ev.points && ev.points.length > 0) {{
      seekToEmgTime(ev.points[0].x);
    }}
  }});
}}

if (video) {{
  let lastPaint = 0;
  function tick(ts) {{
    if (!video.paused && ts - lastPaint > 60) {{
      updateCursor(video.currentTime + VIDEO_OFFSET_S);
      lastPaint = ts;
    }}
    requestAnimationFrame(tick);
  }}
  video.addEventListener('seeked', () => updateCursor(video.currentTime + VIDEO_OFFSET_S));
  requestAnimationFrame(tick);
}}
</script>
</body>
</html>
"""
    out_path = session_dir / "visor_sincronizado.html"
    out_path.write_text(html, encoding="utf-8")
    return out_path
