"""Procesamiento biomédico de sEMG en tiempo real y análisis de fatiga muscular (SENIAM / JASA)."""
from __future__ import annotations

from collections import deque
import math
import numpy as np
from scipy import signal as sp_signal


class ChannelFilter:
    """Filtro pasa-altos 20 Hz (eliminación DC/artefacto de movimiento) + Notch 50/60 Hz + RMS 100 ms."""

    def __init__(self, sample_rate_hz: int = 2000, notch_hz: int = 50, highpass_hz: float = 20.0, rms_ms: int = 100):
        self.fs = max(100, int(sample_rate_hz))
        self.notch_hz = int(notch_hz)
        self.highpass_hz = float(highpass_hz)
        self.rms_samples = max(1, int(round(self.fs * rms_ms / 1000.0)))
        self.alpha = math.exp(-2.0 * math.pi * self.highpass_hz / self.fs)

        # Biquad IIR notch (Q = 30) para red eléctrica 50 o 60 Hz
        if self.notch_hz > 0 and self.notch_hz < self.fs / 2:
            w = 2.0 * math.pi * self.notch_hz / self.fs
            a = math.sin(w) / (2.0 * 30.0)
            self.b0 = 1.0 / (1.0 + a)
            self.b1 = -2.0 * math.cos(w) / (1.0 + a)
            self.b2 = self.b0
            self.a1 = self.b1
            self.a2 = (1.0 - a) / (1.0 + a)
        else:
            self.notch_hz = 0
            self.b0 = 1.0
            self.b1 = self.b2 = self.a1 = self.a2 = 0.0
        self.reset()

    def reset(self):
        self.previous_x: float | None = None
        self.previous_y = 0.0
        self.z1 = 0.0
        self.z2 = 0.0
        self.sum_squares = 0.0
        self.squares: deque[float] = deque()

    def update(self, raw: int) -> tuple[float, float]:
        if self.previous_x is None:
            self.previous_x = float(raw)
        high = self.alpha * (self.previous_y + raw - self.previous_x)
        self.previous_x = float(raw)
        self.previous_y = high
        if self.notch_hz:
            value = self.b0 * high + self.z1
            self.z1 = self.b1 * high - self.a1 * value + self.z2
            self.z2 = self.b2 * high - self.a2 * value
        else:
            value = high
        sq = value * value
        self.squares.append(sq)
        self.sum_squares += sq
        if len(self.squares) > self.rms_samples:
            self.sum_squares -= self.squares.popleft()
        rms = math.sqrt(max(0.0, self.sum_squares) / len(self.squares))
        return value, rms


def compute_spectral_fatigue(
    filtered_signal: np.ndarray,
    sample_rate_hz: float,
    band: tuple[float, float] = (20.0, 450.0),
) -> tuple[float, float, float]:
    """Calcula MDF (Frecuencia Mediana), MNF (Frecuencia Media) y RMS sobre una ventana sEMG.

    En estudios de fatiga muscular (Luttmann / JASA), la fatiga periférica se manifiesta
    típicamente por un descenso progresivo de MDF/MNF (compresión espectral hacia bajas
    frecuencias) acompañado de un incremento en la amplitud RMS.

    Retorna: (mdf_hz, mnf_hz, rms)
    """
    arr = np.asarray(filtered_signal, dtype=np.float64)
    if arr.size < 64:
        return float("nan"), float("nan"), float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0

    rms = float(np.sqrt(np.mean(arr * arr)))
    high_cut = min(band[1], sample_rate_hz * 0.45)
    low_cut = min(band[0], high_cut * 0.5)
    nperseg = min(arr.size, max(128, int(round(sample_rate_hz * 0.5))))
    freqs, psd = sp_signal.welch(arr, fs=sample_rate_hz, nperseg=nperseg, detrend="constant")
    mask = (freqs >= low_cut) & (freqs <= high_cut)
    f_band = freqs[mask]
    p_band = psd[mask]
    total_power = float(np.sum(p_band))
    if f_band.size < 2 or total_power <= 1e-12:
        return float("nan"), float("nan"), rms

    mnf = float(np.sum(f_band * p_band) / total_power)
    cumulative = np.cumsum(p_band)
    half_power = 0.5 * cumulative[-1]
    idx = int(np.searchsorted(cumulative, half_power))
    if idx == 0:
        mdf = float(f_band[0])
    elif idx >= f_band.size:
        mdf = float(f_band[-1])
    else:
        # Interpolación lineal para MDF precisa
        p0, p1 = cumulative[idx - 1], cumulative[idx]
        frac = (half_power - p0) / max(1e-12, p1 - p0)
        mdf = float(f_band[idx - 1] + frac * (f_band[idx] - f_band[idx - 1]))
    return mdf, mnf, rms


def estimate_fatigue_slope_hz_per_min(times_s: np.ndarray, mdf_values: np.ndarray) -> float:
    """Regresión lineal de MDF vs tiempo (Hz/min). Pendiente negativa sugiere fatiga muscular."""
    t = np.asarray(times_s, dtype=np.float64)
    y = np.asarray(mdf_values, dtype=np.float64)
    valid = np.isfinite(t) & np.isfinite(y)
    if np.count_nonzero(valid) < 3:
        return float("nan")
    t_v = t[valid]
    y_v = y[valid]
    if np.ptp(t_v) < 1.0:
        return float("nan")
    slope_hz_per_s = float(np.polyfit(t_v, y_v, 1)[0])
    return slope_hz_per_s * 60.0


def compute_cross_correlation_lag_ms(
    t_a: np.ndarray,
    env_a: np.ndarray,
    t_b: np.ndarray,
    env_b: np.ndarray,
    grid_hz: float = 500.0,
    max_lag_ms: float = 150.0,
) -> tuple[float, float]:
    """Calcula el desfase (ms) y correlación máxima (0..1) entre dos envolventes RMS.

    Útil para la prueba de contracción simultánea bilateral durante la validación de sincronización.
    """
    if len(t_a) < 20 or len(t_b) < 20:
        return float("nan"), 0.0
    t0 = max(float(t_a[0]), float(t_b[0]))
    t1 = min(float(t_a[-1]), float(t_b[-1]))
    if t1 - t0 < 0.5:
        return float("nan"), 0.0
    n = int((t1 - t0) * grid_hz)
    if n < 50:
        return float("nan"), 0.0
    grid = np.linspace(t0, t1, n)
    a = np.interp(grid, t_a, env_a)
    b = np.interp(grid, t_b, env_b)
    a = a - np.mean(a)
    b = b - np.mean(b)
    norm = float(np.linalg.norm(a) * np.linalg.norm(b))
    if norm <= 1e-9:
        return 0.0, 0.0
    corr = sp_signal.correlate(a, b, mode="full") / norm
    lags = sp_signal.correlation_lags(n, n, mode="full") / grid_hz * 1000.0
    mask = np.abs(lags) <= max_lag_ms
    if not np.any(mask):
        return 0.0, 0.0
    sub_corr = corr[mask]
    sub_lags = lags[mask]
    best = int(np.argmax(sub_corr))
    return float(sub_lags[best]), float(sub_corr[best])
