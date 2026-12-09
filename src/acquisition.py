"""Adquisición concurrente Dual UNO R4 Minima (v2, v1, Chords y Simulador Esports Bilateral)."""
from __future__ import annotations

import math
import queue
import random
import threading
import time

from .protocol import (
    BAUD_CHORDS,
    BAUD_V1,
    BAUD_V2,
    Packet,
    ProtocolParser,
)
from .sync_engine import DeviceProcessor


def _synthetic_esports_packet(
    side: str,
    index: int,
    channels: int,
    fs: int,
    start_time_s: float = 0.0,
) -> Packet:
    """Genera señal sEMG sintética realista de jugador competitivo (Derecha=Mouse, Izquierda=Teclado).

    Simula:
      - Ráfagas rápidas de clics en antebrazo derecho (extensores/flexores)
      - Ráfagas de habilidades/movimiento en antebrazo izquierdo (teclado)
      - Compresión espectral progresiva (fatiga muscular realista: MDF baja ligeramente con el tiempo)
    """
    t = index / fs
    fatigue_factor = max(0.75, 1.0 - 0.0008 * (t + start_time_s))  # Leve descenso espectral

    if side == "right":
        phase = t % 3.2
        burst = (
            math.exp(-((phase - 0.7) / 0.11) ** 2)
            + 0.85 * math.exp(-((phase - 1.5) / 0.09) ** 2)
            + 0.65 * math.exp(-((phase - 2.4) / 0.15) ** 2)
        )
        f1, f2 = 135.0 * fatigue_factor, 248.0 * fatigue_factor
        amp1, amp2 = 1450.0, 980.0
    else:
        phase = (t + 0.35) % 3.6
        burst = (
            0.9 * math.exp(-((phase - 0.9) / 0.16) ** 2)
            + 0.75 * math.exp(-((phase - 2.2) / 0.20) ** 2)
        )
        f1, f2 = 122.0 * fatigue_factor, 215.0 * fatigue_factor
        amp1, amp2 = 1200.0, 860.0

    # Ruido fisiológico determinista + armónicos EMG
    carrier1 = (
        math.sin(2 * math.pi * f1 * t)
        + 0.42 * math.sin(2 * math.pi * f2 * t + 0.7)
        + 0.22 * math.sin(2 * math.pi * (f1 * 0.62) * t + 1.9)
    )
    carrier2 = (
        math.sin(2 * math.pi * (f1 * 1.12) * t + 0.4)
        + 0.35 * math.sin(2 * math.pi * (f2 * 0.95) * t + 1.2)
    )
    noise1 = 35.0 * math.sin(2 * math.pi * 317 * t + index * 0.13)
    noise2 = 30.0 * math.cos(2 * math.pi * 283 * t + index * 0.17)

    c1 = int(max(10, min(16370, 8192 + (55 + amp1 * burst) * carrier1 + noise1)))
    c2 = int(max(10, min(16370, 8192 + (50 + amp2 * burst) * carrier2 + noise2))) if channels == 2 else 65535
    step_us = int(round(1_000_000 / fs))
    return Packet(
        sequence=index & 0xFFFFFFFF,
        micros=(index * step_us) & 0xFFFFFFFF,
        ch1=c1,
        ch2=c2,
        delta_us=22 if channels == 2 else 0,
        channels=channels,
        adc_bits=14,
        protocol="demo",
        sample_rate_hz=fs,
        board_side="R" if side == "right" else "L",
        hw_sync=True,
    )


class DeviceSource(threading.Thread):
    """Hilo de adquisición para un Arduino UNO R4 Minima (Derecho o Izquierdo) o modo Demo."""

    def __init__(
        self,
        side: str,
        inbox: queue.Queue,
        protocol_mode: str,
        port: str,
        channels: int,
        sample_rate_hz: int,
        notch_hz: int,
        calibration_s: float = 1.0,
    ):
        super().__init__(daemon=True, name=f"EMG-{side}")
        self.side = side
        self.inbox = inbox
        self.protocol_mode = protocol_mode  # auto | v2 | v1 | chords | demo
        self.detected_protocol = "demo" if protocol_mode == "demo" else protocol_mode
        self.port = port or ("DEMO-DER" if side == "right" else "DEMO-IZQ")
        self.channels = channels
        self.requested_fs = sample_rate_hz
        self.actual_fs = 500 if protocol_mode == "chords" else (2000 if protocol_mode == "v1" else sample_rate_hz)
        self.notch_hz = notch_hz
        self.stop_event = threading.Event()
        self.processor = DeviceProcessor(
            side=side,
            channels=channels,
            sample_rate_hz=self.actual_fs,
            notch_hz=notch_hz,
            calibration_s=calibration_s,
        )
        self.parser = ProtocolParser(
            protocol="v2" if self.detected_protocol in ("auto", "demo", "v2") else self.detected_protocol,
            expected_channels=channels,
        )
        self.error: str | None = None
        self.received = 0
        self._hw_sync_request = threading.Event()

    def request_hw_sync_pulse(self):
        self._hw_sync_request.set()

    def _emit(self, samples):
        if not samples:
            return
        try:
            self.inbox.put_nowait(("samples", (self.side, samples)))
        except queue.Full:
            raise RuntimeError(
                f"[{self.side.upper()}] La aplicación no drenó las muestras a tiempo. Captura detenida para evitar pérdida silenciosa."
            )

    def _consume(self, packets: list[Packet], rx_ns: int):
        out = []
        for pkt in packets:
            sample = self.processor.update(pkt, rx_ns)
            self.received += 1
            if sample is not None:
                out.append(sample)
        self._emit(out)

    def run(self):
        try:
            if self.protocol_mode == "demo":
                self._run_demo()
            else:
                self._run_serial()
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.stop_event.set()

    def _run_demo(self):
        self.detected_protocol = "demo"
        self.actual_fs = self.requested_fs
        self.processor.set_ping_calibration(rtt_ms=0.45 if self.side == "right" else 0.52, offset_ns=0)
        self.processor.offset_ns = None  # Deja calibrar en la envolvente inicial
        origin = time.perf_counter_ns()
        index = 0
        rng = random.Random(42 if self.side == "right" else 99)
        while not self.stop_event.wait(0.01):
            now = time.perf_counter_ns()
            end = int((now - origin) / 1e9 * self.actual_fs)
            if end <= index:
                continue
            # Pequeño jitter USB realista (< 1.5 ms) para probar validaciones reales
            jitter_ns = int(rng.uniform(0, 1_200_000))
            pkts = [_synthetic_esports_packet(self.side, i, self.channels, self.actual_fs) for i in range(index, end)]
            self._consume(pkts, now + jitter_ns)
            index = end

    def _probe_and_configure(self, conn):
        """Detecta automáticamente firmware v2 / Chords / v1 y realiza calibración PING/PONG en v2."""
        conn.write(b"S\nSTOP\n")
        if self.stop_event.wait(0.6):
            return None
        conn.reset_input_buffer()

        mode = self.protocol_mode
        if mode in ("auto", "v2"):
            conn.write(b"INFO\n")
            deadline = time.monotonic() + 0.6
            reply = b""
            while time.monotonic() < deadline and not self.stop_event.is_set():
                chunk = conn.read(conn.in_waiting or 1)
                if chunk:
                    reply += chunk
                    if b"ESPORTS_EMG_V2" in reply:
                        break
            if b"ESPORTS_EMG_V2" in reply:
                self.detected_protocol = "v2"
                self.actual_fs = self.requested_fs
                if self.actual_fs == 4000 and self.channels > 1:
                    self.actual_fs = 2000
                side_char = "R" if self.side == "right" else "L"
                for cmd in (
                    f"SIDE:{side_char}\n",
                    f"RATE:{self.actual_fs}\n",
                    f"CH:{self.channels}\n",
                ):
                    conn.write(cmd.encode("ascii"))
                    time.sleep(0.05)
                conn.reset_input_buffer()
                # Calibración activa NTP-style (5 rondas PING/PONG)
                best_rtt_ns = None
                best_offset_ns = None
                for k in range(5):
                    t0 = time.perf_counter_ns()
                    conn.write(f"PING:{k}\n".encode("ascii"))
                    line = conn.readline().decode("ascii", errors="ignore").strip()
                    t1 = time.perf_counter_ns()
                    if line.startswith(f"PONG:{k}:"):
                        try:
                            dev_us = int(line.split(":")[2])
                            rtt_ns = t1 - t0
                            if best_rtt_ns is None or rtt_ns < best_rtt_ns:
                                best_rtt_ns = rtt_ns
                                best_offset_ns = ((t0 + t1) // 2) - dev_us * 1000
                        except (ValueError, IndexError):
                            pass
                self.processor = DeviceProcessor(
                    side=self.side,
                    channels=self.channels,
                    sample_rate_hz=self.actual_fs,
                    notch_hz=self.notch_hz,
                    calibration_s=1.0,
                )
                if best_rtt_ns is not None and best_offset_ns is not None:
                    self.processor.set_ping_calibration(best_rtt_ns / 1e6, best_offset_ns)
                self.parser = ProtocolParser("v2", self.channels)
                conn.reset_input_buffer()
                conn.write(b"START\n")
                return "v2"
            if mode == "v2":
                raise RuntimeError(
                    "No respondió el firmware v2 (esports_emg_r4_v2.ino). Carga el sketch v2 o selecciona modo Auto/v1."
                )

        if mode in ("auto", "chords"):
            conn.reset_input_buffer()
            conn.write(b"WHORU\n")
            deadline = time.monotonic() + 0.45
            reply = b""
            while time.monotonic() < deadline and not self.stop_event.is_set():
                chunk = conn.read(conn.in_waiting or 1)
                if chunk:
                    reply += chunk
                    if b"UNO-R4" in reply:
                        break
            if b"UNO-R4" in reply:
                self.detected_protocol = "chords"
                self.actual_fs = 500
                self.processor = DeviceProcessor(
                    side=self.side,
                    channels=self.channels,
                    sample_rate_hz=500,
                    notch_hz=self.notch_hz,
                    calibration_s=1.0,
                )
                self.parser = ProtocolParser("chords", self.channels)
                conn.reset_input_buffer()
                conn.write(b"START\n")
                return "chords"
            if mode == "chords":
                raise RuntimeError("La placa no respondió 'UNO-R4' al protocolo Chords.")

        # Fallback: protocolo v1 (emg_live-main / emg_capture.ino)
        self.detected_protocol = "v1"
        self.actual_fs = 2000
        self.processor = DeviceProcessor(
            side=self.side,
            channels=self.channels,
            sample_rate_hz=2000,
            notch_hz=self.notch_hz,
            calibration_s=1.0,
        )
        self.parser = ProtocolParser("v1", self.channels)
        conn.write(b"S")
        if self.stop_event.wait(0.8):
            return None
        conn.reset_input_buffer()
        conn.write(str(self.channels).encode("ascii"))
        return "v1"

    def _run_serial(self):
        import serial

        baud = BAUD_CHORDS if self.protocol_mode == "chords" else BAUD_V2
        with serial.Serial(self.port, baud, timeout=0.05, write_timeout=0.5) as conn:
            proto = self._probe_and_configure(conn)
            if proto is None:
                return
            last_pkt = time.monotonic()
            try:
                while not self.stop_event.is_set():
                    if self._hw_sync_request.is_set() and proto == "v2":
                        self._hw_sync_request.clear()
                        # Emisión de pulso maestro hardware en D2 solo cuando está pausado o por comando
                    raw = conn.read(min(4096, conn.in_waiting or 1))
                    rx_ns = time.perf_counter_ns()
                    if raw:
                        pkts = self.parser.feed(raw)
                        if pkts:
                            last_pkt = time.monotonic()
                            self._consume(pkts, rx_ns)
                    if time.monotonic() - last_pkt > 4.0:
                        raise RuntimeError(
                            f"Sin paquetes válidos en {self.port} ({proto}). Verifica el firmware cargado, "
                            "cierra Chords/Monitor Serie y revisa el cable USB."
                        )
            finally:
                try:
                    conn.write(b"STOP\n" if proto == "chords" else b"S")
                except Exception:
                    pass

    def telemetry(self) -> dict:
        clk = self.processor.estimate_clock_metrics()
        return {
            "side": self.side,
            "port": self.port,
            "protocol": self.detected_protocol,
            "sample_rate_hz": self.actual_fs,
            "channels": self.channels,
            "offset_ns": self.processor.offset_ns,
            "lost": self.processor.clock.lost,
            "bad_frames": self.parser.bad_frames,
            "received": self.received,
            "ready": self.processor.ready,
            "ping_rtt_ms": self.processor.ping_rtt_ms,
            "hw_sync_seen": self.processor.hw_sync_seen,
            "drift_ppm": clk["drift_ppm"],
            "usb_jitter_ms": clk["usb_jitter_ms"],
        }


class DualAcquisitionManager:
    """Administra la adquisición simultánea de 2 Arduino UNO R4 Minima (Derecho + Izquierdo) o 1 placa.

    Permite configurar 1 o 2 canales de forma independiente por cada Arduino (ej. Der=2 ch, Izq=1 ch).
    """

    def __init__(
        self,
        inbox: queue.Queue,
        dual_device: bool,
        protocol_mode: str,
        port_right: str,
        port_left: str,
        channels_per_board: int = 1,
        sample_rate_hz: int = 2000,
        notch_hz: int = 50,
        channels_right: int | None = None,
        channels_left: int | None = None,
    ):
        self.dual_device = dual_device
        self.protocol_mode = protocol_mode
        self.channels_right = int(channels_right if channels_right is not None else channels_per_board)
        self.channels_left = int(channels_left if channels_left is not None else channels_per_board)
        self.sources: dict[str, DeviceSource] = {
            "right": DeviceSource(
                side="right",
                inbox=inbox,
                protocol_mode=protocol_mode,
                port=port_right,
                channels=self.channels_right,
                sample_rate_hz=sample_rate_hz,
                notch_hz=notch_hz,
            )
        }
        if dual_device:
            self.sources["left"] = DeviceSource(
                side="left",
                inbox=inbox,
                protocol_mode=protocol_mode,
                port=port_left,
                channels=self.channels_left,
                sample_rate_hz=sample_rate_hz,
                notch_hz=notch_hz,
            )

    def start(self):
        for src in self.sources.values():
            src.start()

    def stop(self, timeout: float = 2.0):
        for src in self.sources.values():
            src.stop_event.set()
        for src in self.sources.values():
            src.join(timeout=timeout)

    def all_alive(self) -> bool:
        return all(src.is_alive() for src in self.sources.values())

    def any_alive(self) -> bool:
        return any(src.is_alive() for src in self.sources.values())

    def all_ready(self) -> bool:
        return all(src.processor.ready for src in self.sources.values())

    @property
    def error(self) -> str | None:
        for side, src in self.sources.items():
            if src.error:
                label = "Derecho (Mouse)" if side == "right" else "Izquierdo (Teclado)"
                return f"{label} [{src.port}]: {src.error}"
        return None

    def telemetry(self) -> dict[str, dict]:
        return {side: src.telemetry() for side, src in self.sources.items()}
