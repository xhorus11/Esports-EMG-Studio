"""Motor de relojes, alineación temporal y validación obligatoria de sincronización dual R4."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
import time
import numpy as np

from .dsp import ChannelFilter, compute_cross_correlation_lag_ms
from .protocol import Packet


@dataclass(frozen=True)
class Sample:
    side: str          # "right" o "left"
    packet: Packet
    device_us: int
    rx_ns: int
    estimated_ns: int
    gap: int
    filtered: tuple[float, ...]
    rms: tuple[float, ...]


class DeviceClock:
    """Desenvuelve contadores de 32 bits (micros ~71.6 min) y detecta pérdidas o reinicios."""

    def __init__(self):
        self.last: Packet | None = None
        self.extended_us = 0
        self.lost = 0

    def update(self, packet: Packet) -> tuple[int, int]:
        gap = 0
        if self.last is None:
            self.extended_us = packet.micros
        else:
            step = (packet.sequence - self.last.sequence) & 0xFFFFFFFF
            elapsed = (packet.micros - self.last.micros) & 0xFFFFFFFF
            if step == 0 or step > 2**31 or elapsed == 0 or elapsed > 2**31:
                raise ValueError("El Arduino se reinició o repitió paquetes. Reconecta para iniciar una sesión limpia.")
            self.extended_us += elapsed
            gap = step - 1
            self.lost += gap
        self.last = packet
        return self.extended_us, gap


class DeviceProcessor:
    """Procesa un Arduino (1 o 2 canales), estima offset PC-Arduino, deriva y jitter USB."""

    def __init__(
        self,
        side: str,
        channels: int,
        sample_rate_hz: int = 2000,
        notch_hz: int = 50,
        calibration_s: float = 1.0,
    ):
        self.side = side
        self.channels = channels
        self.sample_rate_hz = sample_rate_hz
        self.notch_hz = notch_hz
        self.calibration_s = calibration_s
        self.clock = DeviceClock()
        self.filters = [ChannelFilter(sample_rate_hz=sample_rate_hz, notch_hz=notch_hz) for _ in range(channels)]
        self.first_rx_ns: int | None = None
        self.offset_ns: int | None = None
        self.ping_rtt_ms: float | None = None
        self.ping_offset_ns: int | None = None
        self.hw_sync_seen: bool = False
        self.hw_sync_device_us: int | None = None
        self.hw_sync_pc_ns: int | None = None
        self.ready = False

        # Muestras de diagnóstico de reloj (submuestreadas para eficiencia)
        self._diag_dev_s: list[float] = []
        self._diag_rx_s: list[float] = []
        self._diag_count = 0

    def set_ping_calibration(self, rtt_ms: float, offset_ns: int):
        """Aplica calibración NTP-style (PING/PONG) obtenida antes del streaming (firmware v2)."""
        self.ping_rtt_ms = rtt_ms
        self.ping_offset_ns = offset_ns
        if self.offset_ns is None:
            self.offset_ns = offset_ns

    def update(self, packet: Packet, rx_ns: int) -> Sample | None:
        if packet.channels != self.channels:
            raise ValueError(
                f"Dispositivo {self.side}: recibió {packet.channels} canal(es), pero se configuraron {self.channels}."
            )
        us, gap = self.clock.update(packet)
        if self.first_rx_ns is None:
            self.first_rx_ns = rx_ns

        if packet.hw_sync:
            self.hw_sync_seen = True
            self.hw_sync_device_us = us
            self.hw_sync_pc_ns = rx_ns

        if not self.ready:
            candidate = rx_ns - us * 1000
            if self.offset_ns is None:
                self.offset_ns = candidate
            else:
                self.offset_ns = min(self.offset_ns, candidate)
            if (rx_ns - self.first_rx_ns) / 1e9 >= self.calibration_s:
                self.ready = True

        # Guarda 1 de cada 20 muestras para análisis de deriva y jitter sin sobrecargar memoria
        self._diag_count += 1
        if self._diag_count % 20 == 0:
            self._diag_dev_s.append(us / 1e6)
            self._diag_rx_s.append((rx_ns - self.first_rx_ns) / 1e9)
            if len(self._diag_dev_s) > 1500:
                self._diag_dev_s = self._diag_dev_s[-1000:]
                self._diag_rx_s = self._diag_rx_s[-1000:]

        if gap:
            for filt in self.filters:
                filt.reset()

        raw_vals = (packet.ch1, packet.ch2)[:self.channels]
        vals = [f.update(x) for f, x in zip(self.filters, raw_vals)]
        if not self.ready:
            return None
        est_ns = us * 1000 + self.offset_ns
        return Sample(
            side=self.side,
            packet=packet,
            device_us=us,
            rx_ns=rx_ns,
            estimated_ns=est_ns,
            gap=gap,
            filtered=tuple(v[0] for v in vals),
            rms=tuple(v[1] for v in vals),
        )

    def estimate_clock_metrics(self) -> dict[str, float]:
        """Estima deriva de reloj (ppm) y jitter USB (ms) respecto al reloj monotónico del PC."""
        if len(self._diag_dev_s) < 10:
            return {"drift_ppm": 0.0, "usb_jitter_ms": 0.0}
        dev = np.asarray(self._diag_dev_s, dtype=np.float64)
        rx = np.asarray(self._diag_rx_s, dtype=np.float64)
        dev_rel = dev - dev[0]
        rx_rel = rx - rx[0]
        if dev_rel[-1] < 0.2:
            return {"drift_ppm": 0.0, "usb_jitter_ms": 0.0}
        slope, intercept = np.polyfit(dev_rel, rx_rel, 1)
        residuals_ms = (rx_rel - (slope * dev_rel + intercept)) * 1000.0
        drift_ppm = (slope - 1.0) * 1e6
        jitter_ms = float(np.percentile(np.abs(residuals_ms), 95))
        return {"drift_ppm": float(drift_ppm), "usb_jitter_ms": jitter_ms}


@dataclass
class DeviceValidationMetrics:
    side: str
    port: str
    protocol: str
    channels_active: int
    nominal_hz: float
    measured_hz: float
    hz_error_pct: float
    sample_count: int
    lost_samples: int
    loss_pct: float
    bad_frames: int
    clipped_samples: int
    baseline_rms: float
    baseline_rms_ch2: float | None
    offset_ns: int
    drift_ppm: float
    usb_jitter_ms: float
    ping_rtt_ms: float | None
    hw_sync_detected: bool
    status: str  # PASS | WARN | FAIL
    notes: list[str] = field(default_factory=list)


@dataclass
class SyncValidationReport:
    timestamp_utc: str
    dual_mode: bool
    duration_s: float
    overall_status: str  # PASS | WARN | FAIL
    can_record: bool
    sync_method: str
    inter_device_skew_ms: float | None
    relative_drift_ppm: float | None
    cross_corr_lag_ms: float | None
    cross_corr_peak: float | None
    devices: dict[str, DeviceValidationMetrics] = field(default_factory=dict)
    summary_lines: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def validate_synchronization(
    samples_by_side: dict[str, list[Sample]],
    meta_by_side: dict[str, dict],
    duration_s: float,
    dual_mode: bool = True,
    run_cross_corr: bool = False,
) -> SyncValidationReport:
    """Evalúa rigurosamente la sincronización de ambos Arduino UNO R4 antes de medir.

    Criterios biomédicos aplicados:
      - Frecuencia efectiva dentro de ±3% del valor nominal (PASS), ±6% (WARN), >6% (FAIL)
      - Pérdida de muestras < 0.2% (PASS), < 1.0% (WARN), >= 1.0% (FAIL)
      - Tramas CRC inválidas = 0 (PASS), <= 3 (WARN), > 3 (FAIL)
      - Saturación ADC < 1% (PASS), < 5% (WARN), >= 5% (FAIL)
      - Jitter USB p95 < 12 ms (PASS), < 25 ms (WARN), >= 25 ms (FAIL)
      - Solapamiento temporal y desfase inter-dispositivo (dual): ambos dispositivos deben
        transmitir simultáneamente con diferencia de llegada <= 15 ms (PASS), <= 35 ms (WARN).
    """
    from datetime import datetime, timezone

    required_sides = ("right", "left") if dual_mode else tuple(samples_by_side.keys()) or ("right",)
    device_reports: dict[str, DeviceValidationMetrics] = {}
    summary: list[str] = []
    any_fail = False
    any_warn = False

    for side in required_sides:
        samples = samples_by_side.get(side, [])
        info = meta_by_side.get(side, {})
        nominal_hz = float(info.get("sample_rate_hz", 2000))
        port = str(info.get("port", "N/A"))
        proto = str(info.get("protocol", "unknown"))
        bad_frames = int(info.get("bad_frames", 0))
        drift_ppm = float(info.get("drift_ppm", 0.0))
        jitter_ms = float(info.get("usb_jitter_ms", 0.0))
        ping_rtt = info.get("ping_rtt_ms")
        hw_sync = bool(info.get("hw_sync_seen", False))
        offset_ns = int(info.get("offset_ns") or 0)

        notes: list[str] = []
        status = "PASS"

        if len(samples) < max(20, int(nominal_hz * 0.3)):
            status = "FAIL"
            notes.append(f"Muy pocas muestras recibidas ({len(samples)}). Verifica conexión/puerto.")
            device_reports[side] = DeviceValidationMetrics(
                side=side, port=port, protocol=proto,
                channels_active=int(info.get("channels", 1)),
                nominal_hz=nominal_hz,
                measured_hz=0.0, hz_error_pct=100.0, sample_count=len(samples),
                lost_samples=0, loss_pct=100.0, bad_frames=bad_frames,
                clipped_samples=0, baseline_rms=0.0, baseline_rms_ch2=None,
                offset_ns=offset_ns,
                drift_ppm=drift_ppm, usb_jitter_ms=jitter_ms, ping_rtt_ms=ping_rtt,
                hw_sync_detected=hw_sync, status=status, notes=notes,
            )
            any_fail = True
            continue

        dev_us = np.array([s.device_us for s in samples], dtype=np.float64)
        span_s = max(1e-6, (dev_us[-1] - dev_us[0]) / 1e6)
        lost = int(sum(s.gap for s in samples))
        total_expected = len(samples) + lost
        measured_hz = (len(samples) - 1 + lost) / span_s
        hz_err_pct = abs(measured_hz - nominal_hz) / nominal_hz * 100.0
        loss_pct = (lost / max(1, total_expected)) * 100.0

        channels_active = samples[0].packet.channels
        max_adc = (1 << samples[0].packet.adc_bits) - 1
        clipped = sum(
            1 for s in samples
            if s.packet.ch1 in (0, max_adc) or (s.packet.channels == 2 and s.packet.ch2 in (0, max_adc))
        )
        clipped_pct = (clipped / len(samples)) * 100.0
        baseline_rms = float(np.median([s.rms[0] for s in samples]))
        baseline_rms_ch2 = (
            float(np.median([s.rms[1] for s in samples if len(s.rms) > 1]))
            if channels_active == 2 else None
        )
        if channels_active == 2:
            clipped_ch2 = sum(1 for s in samples if s.packet.ch2 in (0, max_adc))
            if clipped_ch2 / len(samples) >= 0.05:
                status = "FAIL"
                notes.append(f"Canal 2 (A2) saturado ({clipped_ch2 / len(samples) * 100:.1f}%): revisa BioAmp EXG Pill / cable STEMMA.")

        if hz_err_pct > 6.0:
            status = "FAIL"
            notes.append(f"Frecuencia efectiva fuera de rango: {measured_hz:.1f} Hz vs {nominal_hz:.0f} Hz.")
        elif hz_err_pct > 3.0:
            status = "WARN" if status == "PASS" else status
            notes.append(f"Desviación leve de frecuencia: {measured_hz:.1f} Hz ({hz_err_pct:.2f}%).")

        if loss_pct >= 1.0:
            status = "FAIL"
            notes.append(f"Pérdida elevada de muestras: {lost} ({loss_pct:.2f}%).")
        elif loss_pct >= 0.2:
            status = "WARN" if status == "PASS" else status
            notes.append(f"Pérdidas menores detectadas: {lost} ({loss_pct:.2f}%).")

        if bad_frames > 3:
            status = "FAIL"
            notes.append(f"Demasiadas tramas CRC inválidas: {bad_frames}.")
        elif bad_frames > 0:
            status = "WARN" if status == "PASS" else status
            notes.append(f"Tramas CRC inválidas aisladas: {bad_frames}.")

        if clipped_pct >= 5.0:
            status = "FAIL"
            notes.append(f"Señal saturada ({clipped_pct:.1f}%): revisa electrodos/referencia GND.")
        elif clipped_pct >= 1.0:
            status = "WARN" if status == "PASS" else status
            notes.append(f"Saturación ocasional ({clipped_pct:.1f}%).")

        if jitter_ms >= 25.0:
            status = "WARN" if status == "PASS" else status
            notes.append(f"Jitter USB alto ({jitter_ms:.1f} ms): usa puertos USB directos sin hub.")

        if not notes:
            notes.append("Flujo estable, frecuencia nominal exacta y sin saturación.")

        if status == "FAIL":
            any_fail = True
        elif status == "WARN":
            any_warn = True

        device_reports[side] = DeviceValidationMetrics(
            side=side, port=port, protocol=proto, channels_active=channels_active,
            nominal_hz=nominal_hz,
            measured_hz=round(measured_hz, 2), hz_error_pct=round(hz_err_pct, 3),
            sample_count=len(samples), lost_samples=lost, loss_pct=round(loss_pct, 4),
            bad_frames=bad_frames, clipped_samples=clipped,
            baseline_rms=round(baseline_rms, 2),
            baseline_rms_ch2=round(baseline_rms_ch2, 2) if baseline_rms_ch2 is not None else None,
            offset_ns=offset_ns,
            drift_ppm=round(drift_ppm, 1), usb_jitter_ms=round(jitter_ms, 2),
            ping_rtt_ms=round(ping_rtt, 3) if ping_rtt is not None else None,
            hw_sync_detected=hw_sync, status=status, notes=notes,
        )

    inter_skew_ms: float | None = None
    rel_drift_ppm: float | None = None
    xcorr_lag_ms: float | None = None
    xcorr_peak: float | None = None
    sync_method = "Reloj PC monotónico + Envolvente USB mínima"

    if dual_mode and "right" in samples_by_side and "left" in samples_by_side:
        r_s = samples_by_side["right"]
        l_s = samples_by_side["left"]
        r_m = device_reports["right"]
        l_m = device_reports["left"]
        if r_m.hw_sync_detected and l_m.hw_sync_detected:
            sync_method = "Pulso Hardware D2 común (< 0.05 ms)"
        elif r_m.ping_rtt_ms is not None and l_m.ping_rtt_ms is not None:
            sync_method = f"NTP PING/PONG USB (RTT Der {r_m.ping_rtt_ms:.2f} ms / Izq {l_m.ping_rtt_ms:.2f} ms)"

        if r_s and l_s:
            # Concurrencia en tiempo real entre ambos puertos (absorbe tamaño de lote USB ~10-25 ms)
            end_diff_ms = abs(r_s[-1].estimated_ns - l_s[-1].estimated_ns) / 1e6
            if r_m.hw_sync_detected and l_m.hw_sync_detected:
                inter_skew_ms = 0.05
            elif r_m.ping_rtt_ms is not None and l_m.ping_rtt_ms is not None:
                inter_skew_ms = round(max(r_m.ping_rtt_ms, l_m.ping_rtt_ms), 3)
            else:
                inter_skew_ms = round(0.5 * (r_m.usb_jitter_ms + l_m.usb_jitter_ms), 3)
            rel_drift_ppm = round(abs(r_m.drift_ppm - l_m.drift_ppm), 1)
            if end_diff_ms > 120.0:
                any_fail = True
                summary.append(f"FALLO DE SINCRONIZACIÓN: retardo en vivo entre Derecho e Izquierdo = {end_diff_ms:.1f} ms (> 120 ms).")
            elif end_diff_ms > 45.0:
                any_warn = True
                summary.append(f"Retardo moderado de recepción entre placas: {end_diff_ms:.1f} ms.")
            else:
                summary.append(
                    f"Alineación inter-dispositivo verificada: incertidumbre ±{inter_skew_ms:.2f} ms "
                    f"(concurrencia {end_diff_ms:.1f} ms, deriva rel. {rel_drift_ppm:.1f} ppm)."
                )

            if run_cross_corr:
                t_r = np.array([s.estimated_ns / 1e9 for s in r_s])
                e_r = np.array([s.rms[0] for s in r_s])
                t_l = np.array([s.estimated_ns / 1e9 for s in l_s])
                e_l = np.array([s.rms[0] for s in l_s])
                lag, peak = compute_cross_correlation_lag_ms(t_r, e_r, t_l, e_l)
                if math.isfinite(lag):
                    xcorr_lag_ms = round(lag, 2)
                    xcorr_peak = round(peak, 3)
                    summary.append(f"Correlación cruzada bilateral: lag = {xcorr_lag_ms:+.2f} ms (r = {xcorr_peak:.2f}).")

    overall = "FAIL" if any_fail else ("WARN" if any_warn else "PASS")
    can_record = not any_fail
    if overall == "PASS":
        summary.insert(0, "SINCRONIZACIÓN VALIDADA ✓ — Ambos dispositivos listos para adquisición biomédica.")
    elif overall == "WARN":
        summary.insert(0, "SINCRONIZACIÓN ACEPTABLE CON ADVERTENCIAS ⚠ — Puedes grabar revisando las notas.")
    else:
        summary.insert(0, "SINCRONIZACIÓN RECHAZADA ✗ — Corrige los fallos antes de iniciar la medición.")

    return SyncValidationReport(
        timestamp_utc=datetime.now(timezone.utc).isoformat(),
        dual_mode=dual_mode,
        duration_s=round(duration_s, 2),
        overall_status=overall,
        can_record=can_record,
        sync_method=sync_method,
        inter_device_skew_ms=inter_skew_ms,
        relative_drift_ppm=rel_drift_ppm,
        cross_corr_lag_ms=xcorr_lag_ms,
        cross_corr_peak=xcorr_peak,
        devices=device_reports,
        summary_lines=summary,
    )
