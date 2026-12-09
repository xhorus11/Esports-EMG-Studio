"""Suite de pruebas unitarias e integración para Esports EMG Studio."""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.analytics import generate_fatigue_report, generate_synced_video_player
from src.apm_engine import APMEngine, classify_apm_tier
from src.config import AppConfig
from src.dsp import (
    ChannelFilter,
    compute_cross_correlation_lag_ms,
    compute_spectral_fatigue,
    estimate_fatigue_slope_hz_per_min,
)
from src.input_hooks import normalize_combo
from src.protocol import (
    Packet,
    ProtocolParser,
    encode_chords,
    encode_v1,
    encode_v2,
)
from src.screen_recorder import resolve_ffmpeg_exe, write_telemetry_srt
from src.session_manager import SessionManager, build_session_directory
from src.sync_engine import DeviceClock, DeviceProcessor, validate_synchronization


class ProtocolTests(unittest.TestCase):
    def test_v2_roundtrip_corruption_and_resync(self):
        p0 = Packet(0, 1000, 8192, 65535, 0, 1, 14, "v2", 4000, "R", True)
        p1 = Packet(1, 1250, 9000, 65535, 0, 1, 14, "v2", 4000, "R", False)
        p2 = Packet(2, 1500, 8500, 65535, 0, 1, 14, "v2", 4000, "R", False)
        corrupt = bytearray(encode_v2(p1))
        corrupt[11] ^= 0xFF
        stream = b"noise_header" + encode_v2(p0) + bytes(corrupt) + encode_v2(p2)
        parser = ProtocolParser("v2", 1)
        out = []
        for b in stream:
            out.extend(parser.feed(bytes([b])))
        self.assertEqual([p.sequence for p in out], [0, 2])
        self.assertTrue(out[0].hw_sync)
        self.assertEqual(out[0].sample_rate_hz, 4000)
        self.assertEqual(out[0].board_side, "R")
        self.assertGreater(parser.bad_frames, 0)

    def test_v1_and_chords_compatibility(self):
        p_v1 = Packet(10, 5000, 8192, 7900, 25, 2, 14, "v1", 2000)
        out_v1 = ProtocolParser("v1", 2).feed(encode_v1(p_v1))
        self.assertEqual(len(out_v1), 1)
        self.assertEqual((out_v1[0].ch1, out_v1[0].ch2), (8192, 7900))

        p_c = Packet(5, 10000, 7500, 8100, 0, 2, 14, "chords", 500)
        out_c = ProtocolParser("chords", 2).feed(encode_chords(p_c))
        self.assertEqual(len(out_c), 1)
        self.assertEqual(out_c[0].sample_rate_hz, 500)
        self.assertEqual((out_c[0].ch1, out_c[0].ch2), (7500, 8100))


class DSPAndSyncTests(unittest.TestCase):
    def test_clock_wrap_and_reset_detection(self):
        clk = DeviceClock()
        clk.update(Packet(0xFFFFFFFE, 0xFFFFFE0C, 8192, 65535, 0, 1, 14))
        us, gap = clk.update(Packet(0, 500, 8192, 65535, 0, 1, 14))
        self.assertEqual(us, 2**32 + 500)
        self.assertEqual(gap, 1)
        with self.assertRaises(ValueError):
            clk.update(Packet(0, 100, 8192, 65535, 0, 1, 14))

    def test_notch_and_spectral_fatigue_shift(self):
        fs = 2000
        f = ChannelFilter(sample_rate_hz=fs, notch_hz=50)
        vals_50 = [f.update(int(8192 + 500 * math.sin(2 * math.pi * 50 * i / fs)))[0] for i in range(6000)]
        rms_50 = math.sqrt(sum(x * x for x in vals_50[-2000:]) / 2000)
        self.assertLess(rms_50, 25.0)

        t = np.arange(fs * 2) / fs
        fresh = np.sin(2 * math.pi * 160 * t) + 0.5 * np.sin(2 * math.pi * 240 * t)
        fatigued = np.sin(2 * math.pi * 80 * t) + 0.5 * np.sin(2 * math.pi * 120 * t)
        mdf_fresh, _, _ = compute_spectral_fatigue(fresh, fs)
        mdf_fatigued, _, _ = compute_spectral_fatigue(fatigued, fs)
        self.assertGreater(mdf_fresh, mdf_fatigued + 40.0)

        slope = estimate_fatigue_slope_hz_per_min(np.array([0.0, 30.0, 60.0]), np.array([150.0, 140.0, 130.0]))
        self.assertAlmostEqual(slope, -20.0, places=2)

    def test_cross_correlation_lag_estimation(self):
        t = np.linspace(0, 3.0, 1500)
        a = np.exp(-((t - 1.5) / 0.08) ** 2)
        b = np.exp(-((t - 1.52) / 0.08) ** 2)  # b delayed by +20 ms -> lag(a vs b) = -20 ms
        lag_ms, peak = compute_cross_correlation_lag_ms(t, a, t, b)
        self.assertAlmostEqual(abs(lag_ms), 20.0, delta=3.0)
        self.assertGreater(peak, 0.95)

    def test_dual_sync_validation_pass_and_fail(self):
        fs = 2000
        pr = DeviceProcessor("right", 1, fs, 50, calibration_s=0.0)
        pl = DeviceProcessor("left", 1, fs, 50, calibration_s=0.0)
        base_ns = 10_000_000_000
        sr, sl = [], []
        for i in range(1200):
            rx = base_ns + i * 500_000
            sr.append(pr.update(Packet(i, i * 500, 8192 + (i % 100), 65535, 0, 1, 14, "v2", fs, "R", True), rx))
            sl.append(pl.update(Packet(i, i * 500, 8192 + (i % 90), 65535, 0, 1, 14, "v2", fs, "L", True), rx + 300_000))

        meta = {
            "right": {"port": "COM3", "protocol": "v2", "sample_rate_hz": fs, "bad_frames": 0, "drift_ppm": 12.0, "usb_jitter_ms": 1.2, "hw_sync_seen": True},
            "left": {"port": "COM4", "protocol": "v2", "sample_rate_hz": fs, "bad_frames": 0, "drift_ppm": 15.0, "usb_jitter_ms": 1.4, "hw_sync_seen": True},
        }
        rep_ok = validate_synchronization({"right": sr, "left": sl}, meta, duration_s=0.6, dual_mode=True)
        self.assertEqual(rep_ok.overall_status, "PASS")
        self.assertTrue(rep_ok.can_record)

        # Caso de fallo: dispositivo izquierdo sin muestras
        rep_fail = validate_synchronization({"right": sr, "left": []}, meta, duration_s=0.6, dual_mode=True)
        self.assertEqual(rep_fail.overall_status, "FAIL")
        self.assertFalse(rep_fail.can_record)


class SessionAndAnalyticsTests(unittest.TestCase):
    def test_folder_layouts_and_sanitization(self):
        base = Path("C:/Grabaciones")
        p1 = build_session_directory(base, "game_then_subject", "League of Legends", "pg", "2026-12-07", "Match 1", False, "143000")
        self.assertEqual(p1, base / "League_of_Legends" / "PG_2026-12-07" / "Match_1_143000")
        p2 = build_session_directory(base, "subject_then_game", "Valorant", "ab", "2026-12-07", "Ranked", True, "150000")
        self.assertEqual(p2, base / "AB_2026-12-07" / "Valorant" / "DEMO_Ranked_150000")
        p3 = build_session_directory(base, "game_flat", "CON", "a:b", "2026-12-07", "test", False, "160000")
        self.assertIn("SinJuego", str(p3))

    def test_full_session_intervals_analytics_and_html_player(self):
        with tempfile.TemporaryDirectory() as tmp:
            origin = 5_000_000_000
            fs = 1000
            sdir = build_session_directory(Path(tmp), "game_then_subject", "Valorant", "JR", "2026-12-07", "Test", True, "120000")
            sess = SessionManager(
                session_dir=sdir,
                metadata={"game_name": "Valorant", "subject_initials": "JR", "sample_rate_hz": fs, "mvc_rms_right": 500.0},
                dual_device=True,
                capture_mouse=True,
                capture_keyboard=True,
                start_ns=origin,
            )
            pr = DeviceProcessor("right", 1, fs, 50, calibration_s=0.0)
            pl = DeviceProcessor("left", 1, fs, 50, calibration_s=0.0)
            sess.mark_protocol_start(origin + 200_000_000)
            for i in range(4000):  # 4 segundos
                ns = origin + i * 1_000_000
                t = i / fs
                val_r = int(8192 + 700 * math.sin(2 * math.pi * 130 * t))
                val_l = int(8192 + 600 * math.sin(2 * math.pi * 115 * t))
                sess.write_sample(pr.update(Packet(i, i * 1000, val_r, 65535, 0, 1, 14, "v2", fs, "R"), ns))
                sess.write_sample(pl.update(Packet(i, i * 1000, val_l, 65535, 0, 1, 14, "v2", fs, "L"), ns))
            started, _ = sess.toggle_dead_period(origin + 1_500_000_000)
            self.assertTrue(started)
            started2, _ = sess.toggle_dead_period(origin + 2_500_000_000)
            self.assertFalse(started2)
            sess.write_click(origin + 800_000_000, "left", True)
            sess.write_key(origin + 900_000_000, "Q", True)
            sess.mark_protocol_end(origin + 3_800_000_000)
            meta = sess.close(end_ns=origin + 4_000_000_000, safe_finalize=True)

            self.assertTrue(meta["complete"])
            self.assertTrue(meta["finalized_safely"])
            self.assertEqual(meta["dead_intervals_count"], 1)
            self.assertAlmostEqual(meta["total_dead_time_s"], 1.0, places=2)
            self.assertTrue((sess.path / "session_integrity.json").is_file())
            self.assertTrue((sess.path / "apm_timeline.csv").is_file())
            self.assertIn("apm_summary", meta)

            srt_path = sess.path / "telemetria.srt"
            write_telemetry_srt(srt_path, 4.0, 0.0, sess.markers_log, sess.intervals_log, sess.apm_timeline)
            srt_txt = srt_path.read_text(encoding="utf-8")
            self.assertIn("MUERTO", srt_txt)
            self.assertIn("APM:", srt_txt)

            rep = generate_fatigue_report(sess.path)
            self.assertTrue(Path(rep["png_path"]).is_file())
            self.assertTrue(Path(rep["csv_path"]).is_file())
            self.assertIn("eapm_5s", Path(rep["csv_path"]).read_text(encoding="utf-8"))

            html_path = generate_synced_video_player(sess.path)
            self.assertTrue(html_path.is_file())
            html_content = html_path.read_text(encoding="utf-8")
            self.assertIn("seekToEmgTime", html_content)
            self.assertIn("APM Bruto (5s)", html_content)

    def test_apm_peak_eapm_rules_and_active_alive(self):
        # 1) Ejemplo exacto del PDF: 3000 acciones en 12 minutos = 250 APM
        eng = APMEngine(start_ns=0)
        for i in range(3000):
            # 3000 acciones uniformes en 720 s (cada 240 ms alternando mouse/key)
            src = "mouse" if i % 2 == 0 else "key"
            code = "right" if src == "mouse" else "Q"
            eng.register_action(int(i * 240_000_000), src, code)
        s1 = eng.summarize(duration_s=720.0)
        self.assertAlmostEqual(s1["avg_apm_total"], 250.0, places=1)
        self.assertEqual(s1["reference_tier"], classify_apm_tier(250.0))

        # 2) Ejemplo exacto de Peak APM del PDF: 40 acciones en 5 s = 480 APM
        eng_peak = APMEngine(start_ns=0)
        for i in range(40):
            eng_peak.register_action(int(i * 120_000_000), "mouse" if i % 2 == 0 else "key", "left" if i % 2 == 0 else "Q")
        s_peak = eng_peak.summarize(duration_s=60.0)
        self.assertAlmostEqual(s_peak["peak_apm_5s"], 480.0, places=1)

        # 3) Reglas EAPM (spam de clic idéntico <250ms, ciclo de grupos 1-2 sin orden, cancelación Esc <200ms)
        eng_e = APMEngine(start_ns=0)
        eng_e.register_action(1_000_000_000, "mouse", "right")   # efectiva #1
        eng_e.register_action(1_100_000_000, "mouse", "right")   # repeat_spam (<250ms)
        eng_e.register_action(2_000_000_000, "key", "1")         # efectiva #2
        eng_e.register_action(2_200_000_000, "key", "2")         # selection_spam (<500ms)
        eng_e.register_action(3_000_000_000, "key", "Q")         # cancelada por Esc <200ms
        eng_e.register_action(3_100_000_000, "key", "Esc")       # immediate_cancel
        s_e = eng_e.summarize(duration_s=60.0, intervals=[{"kind": "DEAD", "start_s": 30.0, "end_s": 60.0}])
        self.assertEqual(s_e["total_actions"], 6)
        self.assertEqual(s_e["effective_actions"], 2)
        self.assertAlmostEqual(s_e["avg_apm_total"], 6.0, places=1)
        self.assertAlmostEqual(s_e["avg_apm_active_alive"], 12.0, places=1)  # 6 acciones en 30 s vivos = 12 APM activo
        self.assertGreater(s_e["spam_pct"], 60.0)

    def test_combo_normalization_and_config_persistence(self):
        self.assertEqual(normalize_combo("shift+ctrl+f9"), "Ctrl+Shift+F9")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "cfg.json"
            c = AppConfig(game_name="Valorant", subject_initials="XY", sample_rate_hz=4000, channels_right=2, channels_left=1)
            c.save(p)
            c2 = AppConfig.load(p)
            self.assertEqual(c2.game_name, "Valorant")
            self.assertEqual(c2.sample_rate_hz, 4000)
            self.assertEqual((c2.channels_right, c2.channels_left), (2, 1))
        self.assertIsNotNone(resolve_ffmpeg_exe())

    def test_asymmetric_ch2_validation_and_analytics(self):
        with tempfile.TemporaryDirectory() as tmp:
            origin = 8_000_000_000
            fs = 1000
            sdir = build_session_directory(Path(tmp), "game_then_subject", "League of Legends", "CH", "2026-12-07", "DualCH2", True, "170000")
            pr = DeviceProcessor("right", 2, fs, 50, calibration_s=0.0)
            pl = DeviceProcessor("left", 1, fs, 50, calibration_s=0.0)
            sr, sl = [], []
            sess = SessionManager(
                session_dir=sdir,
                metadata={"game_name": "League of Legends", "subject_initials": "CH", "sample_rate_hz": fs, "channels_right": 2, "channels_left": 1},
                dual_device=True,
                capture_mouse=False,
                capture_keyboard=False,
                start_ns=origin,
            )
            for i in range(3000):
                ns = origin + i * 1_000_000
                t = i / fs
                c1_r = int(8192 + 650 * math.sin(2 * math.pi * 140 * t))
                c2_r = int(8192 + 520 * math.sin(2 * math.pi * 175 * t))
                c1_l = int(8192 + 580 * math.sin(2 * math.pi * 120 * t))
                s_r = pr.update(Packet(i, i * 1000, c1_r, c2_r, 25, 2, 14, "v2", fs, "R", True), ns)
                s_l = pl.update(Packet(i, i * 1000, c1_l, 65535, 0, 1, 14, "v2", fs, "L", True), ns)
                sr.append(s_r)
                sl.append(s_l)
                sess.write_sample(s_r)
                sess.write_sample(s_l)
            rep = validate_synchronization(
                {"right": sr[:1000], "left": sl[:1000]},
                {
                    "right": {"port": "COM3", "protocol": "v2", "channels": 2, "sample_rate_hz": fs, "bad_frames": 0, "drift_ppm": 5.0, "usb_jitter_ms": 1.0, "hw_sync_seen": True},
                    "left": {"port": "COM4", "protocol": "v2", "channels": 1, "sample_rate_hz": fs, "bad_frames": 0, "drift_ppm": 6.0, "usb_jitter_ms": 1.0, "hw_sync_seen": True},
                },
                duration_s=1.0,
                dual_mode=True,
            )
            self.assertEqual(rep.overall_status, "PASS")
            self.assertEqual(rep.devices["right"].channels_active, 2)
            self.assertIsNotNone(rep.devices["right"].baseline_rms_ch2)
            self.assertIsNone(rep.devices["left"].baseline_rms_ch2)
            sess.close(end_ns=origin + 3_000_000_000, safe_finalize=True)

            fat = generate_fatigue_report(sess.path)
            csv_txt = Path(fat["csv_path"]).read_text(encoding="utf-8")
            self.assertIn("right_ch2", csv_txt)
            self.assertIn("left_ch1", csv_txt)

            html_txt = generate_synced_video_player(sess.path).read_text(encoding="utf-8")
            self.assertIn("EMG Der CH2", html_txt)


if __name__ == "__main__":
    unittest.main()
