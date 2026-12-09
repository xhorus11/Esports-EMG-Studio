"""Motor de medición de APM, APM Máximo (Peak 5s/10s) y EAPM (APM Efectivo) en tiempo real.

Basado en el reloj monotónico real del PC (segundos tipo cronómetro), garantizando
comparabilidad exacta entre distintos videojuegos (LoL, Valorant, StarCraft, RTS/MOBA)
sin depender de relojes internos acelerados del juego.

Reglas de conteo (100% pasivas a nivel SO, seguras con anticheats como Riot Vanguard):
  - Cuenta cada pulsación ('press') de botón del mouse (sin contar movimiento sin clic)
    y cada pulsación ('press') de tecla/atajo de juego (excluyendo los bindeos propios
    de Esports EMG Studio como F6/F7/F8/F9/F10/F12).
  - APM promedio total = total_acciones / (duración_total_s / 60).
  - APM promedio activo = acciones_vivo / (duración_vivo_s / 60) [excluye periodos MUERTO].
  - APM máximo (Peak) = máximo en ventanas deslizantes de 5 s (×12) y 10 s (×6).
  - EAPM (APM efectivo) filtra acciones de "spam" que mantienen las manos activas pero no
    aportan órdenes nuevas:
      1. Repetición idéntica (mismo botón/tecla) en < spam_repeat_ms (defecto 250 ms).
      2. Cambio de grupo/selección consecutivo (1-7, Tab) sin orden intermedia en < 500 ms.
      3. Orden cancelada de inmediato con Esc en < 200 ms.
"""
from __future__ import annotations

from collections import deque
import csv
from dataclasses import dataclass
from pathlib import Path

SELECTION_KEYS = {"1", "2", "3", "4", "5", "6", "7", "Tab"}
CANCEL_KEYS = {"Esc"}


def classify_apm_tier(avg_apm: float) -> str:
    if avg_apm >= 250.0:
        return "Profesional (250–400+ APM)"
    if avg_apm >= 100.0:
        return "Competitivo intermedio (100–200 APM)"
    if avg_apm >= 30.0:
        return "Casual (30–80 APM)"
    return "Bajo (<30 APM)"


@dataclass
class ActionRecord:
    pc_ns: int
    time_s: float
    source: str          # "mouse" | "key"
    code: str            # "left", "right", "Q", "1", etc.
    effective: bool
    discard_reason: str  # "" | "repeat_spam" | "selection_spam" | "immediate_cancel"


class APMEngine:
    """Calcula APM bruto, Peak APM (5s y 10s), EAPM efectivo y ratio de spam en vivo y post-sesión."""

    def __init__(
        self,
        start_ns: int,
        spam_repeat_ms: float = 250.0,
        selection_spam_ms: float = 500.0,
        cancel_ms: float = 200.0,
    ):
        self.start_ns = start_ns
        self.spam_repeat_s = spam_repeat_ms / 1000.0
        self.selection_spam_s = selection_spam_ms / 1000.0
        self.cancel_s = cancel_ms / 1000.0

        self.actions: list[ActionRecord] = []
        self._win5: deque[ActionRecord] = deque()
        self._win10: deque[ActionRecord] = deque()

        self.total_actions = 0
        self.effective_actions = 0
        self.mouse_actions = 0
        self.key_actions = 0
        self.peak_apm_5s = 0.0
        self.peak_eapm_5s = 0.0
        self.peak_apm_10s = 0.0
        self.peak_eapm_10s = 0.0

    def register_action(self, pc_ns: int, source: str, code: str) -> ActionRecord | None:
        if pc_ns < self.start_ns:
            return None
        t_s = (pc_ns - self.start_ns) / 1e9
        effective = True
        reason = ""

        if self.actions:
            prev = self.actions[-1]
            dt = t_s - prev.time_s
            # Regla 1: acción idéntica repetida en intervalo muy corto (ej. spam de clic derecho)
            if prev.source == source and prev.code == code and dt < self.spam_repeat_s:
                effective = False
                reason = "repeat_spam"
            # Regla 2: cambios de selección consecutivos sin ninguna orden intermedia
            elif (
                source == "key"
                and code in SELECTION_KEYS
                and prev.source == "key"
                and prev.code in SELECTION_KEYS
                and dt < self.selection_spam_s
            ):
                effective = False
                reason = "selection_spam"
            # Regla 3: cancelación inmediata con Esc invalida la orden previa
            elif source == "key" and code in CANCEL_KEYS and dt < self.cancel_s:
                if prev.effective:
                    prev.effective = False
                    prev.discard_reason = "immediate_cancel"
                    self.effective_actions = max(0, self.effective_actions - 1)
                effective = False
                reason = "immediate_cancel"

        rec = ActionRecord(
            pc_ns=pc_ns,
            time_s=t_s,
            source=source,
            code=code,
            effective=effective,
            discard_reason=reason,
        )
        self.actions.append(rec)
        self.total_actions += 1
        if effective:
            self.effective_actions += 1
        if source == "mouse":
            self.mouse_actions += 1
        else:
            self.key_actions += 1

        # Actualizar ventanas deslizantes de 5 s y 10 s para Peak APM / Peak EAPM
        self._win5.append(rec)
        while self._win5 and (t_s - self._win5[0].time_s) > 5.0:
            self._win5.popleft()
        cur_apm5 = len(self._win5) * 12.0
        cur_eapm5 = sum(1 for a in self._win5 if a.effective) * 12.0
        if cur_apm5 > self.peak_apm_5s:
            self.peak_apm_5s = cur_apm5
        if cur_eapm5 > self.peak_eapm_5s:
            self.peak_eapm_5s = cur_eapm5

        self._win10.append(rec)
        while self._win10 and (t_s - self._win10[0].time_s) > 10.0:
            self._win10.popleft()
        cur_apm10 = len(self._win10) * 6.0
        cur_eapm10 = sum(1 for a in self._win10 if a.effective) * 6.0
        if cur_apm10 > self.peak_apm_10s:
            self.peak_apm_10s = cur_apm10
        if cur_eapm10 > self.peak_eapm_10s:
            self.peak_eapm_10s = cur_eapm10

        return rec

    def live_snapshot(self, now_ns: int) -> dict:
        """Retorna APM instantáneo (5 s), EAPM instantáneo (5 s), promedio y peak para mostrar en vivo."""
        elapsed_s = max(1e-6, (now_ns - self.start_ns) / 1e9)
        while self._win5 and (elapsed_s - self._win5[0].time_s) > 5.0:
            self._win5.popleft()
        while self._win10 and (elapsed_s - self._win10[0].time_s) > 10.0:
            self._win10.popleft()

        win5_eff_denom = min(5.0, max(1.0, elapsed_s))
        scale5 = 60.0 / win5_eff_denom
        inst_apm = len(self._win5) * scale5
        inst_eapm = sum(1 for a in self._win5 if a.effective) * scale5
        avg_apm = self.total_actions / (elapsed_s / 60.0) if elapsed_s >= 1.0 else inst_apm
        avg_eapm = self.effective_actions / (elapsed_s / 60.0) if elapsed_s >= 1.0 else inst_eapm
        spam_pct = ((self.total_actions - self.effective_actions) / self.total_actions * 100.0) if self.total_actions else 0.0
        return {
            "inst_apm_5s": round(inst_apm, 1),
            "inst_eapm_5s": round(inst_eapm, 1),
            "avg_apm": round(avg_apm, 1),
            "avg_eapm": round(avg_eapm, 1),
            "peak_apm_5s": round(self.peak_apm_5s, 1),
            "peak_eapm_5s": round(self.peak_eapm_5s, 1),
            "spam_pct": round(spam_pct, 1),
        }

    def summarize(self, duration_s: float, intervals: list[dict] | None = None) -> dict:
        """Calcula resumen completo de APM/EAPM total y activo (excluyendo periodos MUERTO)."""
        dur_min = max(1e-6, duration_s / 60.0)
        avg_apm = self.total_actions / dur_min
        avg_eapm = self.effective_actions / dur_min

        dead_ivs = [iv for iv in (intervals or []) if iv.get("kind") == "DEAD"]
        dead_s = sum(max(0.0, float(iv["end_s"]) - float(iv["start_s"])) for iv in dead_ivs)
        alive_s = max(1e-6, duration_s - dead_s)

        def _is_dead(t_s: float) -> bool:
            return any(float(iv["start_s"]) <= t_s <= float(iv["end_s"]) for iv in dead_ivs)

        alive_total = sum(1 for a in self.actions if not _is_dead(a.time_s))
        alive_eff = sum(1 for a in self.actions if a.effective and not _is_dead(a.time_s))
        active_apm = alive_total / (alive_s / 60.0)
        active_eapm = alive_eff / (alive_s / 60.0)
        spam_pct = ((self.total_actions - self.effective_actions) / self.total_actions * 100.0) if self.total_actions else 0.0

        return {
            "clock_basis": "real_monotonic_stopwatch_seconds",
            "total_actions": self.total_actions,
            "effective_actions": self.effective_actions,
            "mouse_actions": self.mouse_actions,
            "key_actions": self.key_actions,
            "avg_apm_total": round(avg_apm, 2),
            "avg_eapm_total": round(avg_eapm, 2),
            "avg_apm_active_alive": round(active_apm, 2),
            "avg_eapm_active_alive": round(active_eapm, 2),
            "peak_apm_5s": round(self.peak_apm_5s, 1),
            "peak_eapm_5s": round(self.peak_eapm_5s, 1),
            "peak_apm_10s": round(self.peak_apm_10s, 1),
            "peak_eapm_10s": round(self.peak_eapm_10s, 1),
            "spam_pct": round(spam_pct, 2),
            "reference_tier": classify_apm_tier(active_apm),
            "eapm_rules": {
                "spam_repeat_ms": round(self.spam_repeat_s * 1000.0, 1),
                "selection_spam_ms": round(self.selection_spam_s * 1000.0, 1),
                "cancel_ms": round(self.cancel_s * 1000.0, 1),
            },
        }

    def build_timeline(self, duration_s: float, intervals: list[dict] | None = None, step_s: float = 1.0) -> list[dict]:
        """Genera serie temporal segundo a segundo de APM (5s/10s), EAPM (5s) y % spam."""
        ivs = intervals or []
        rows: list[dict] = []
        t = 0.0
        n = len(self.actions)
        left5 = left10 = right = 0
        while t <= duration_s + 1e-6:
            while right < n and self.actions[right].time_s <= t:
                right += 1
            while left5 < right and (t - self.actions[left5].time_s) > 5.0:
                left5 += 1
            while left10 < right and (t - self.actions[left10].time_s) > 10.0:
                left10 += 1

            seg5 = self.actions[left5:right]
            seg10 = self.actions[left10:right]
            c5 = len(seg5)
            e5 = sum(1 for a in seg5 if a.effective)
            m5 = sum(1 for a in seg5 if a.source == "mouse")
            k5 = c5 - m5
            c10 = len(seg10)

            apm5 = c5 * 12.0
            eapm5 = e5 * 12.0
            apm10 = c10 * 6.0
            spam_pct = ((c5 - e5) / c5 * 100.0) if c5 else 0.0
            dead = any(iv.get("kind") == "DEAD" and float(iv["start_s"]) <= t <= float(iv["end_s"]) for iv in ivs)
            proto = any(iv.get("kind") == "PROTOCOL" and float(iv["start_s"]) <= t <= float(iv["end_s"]) for iv in ivs)
            rows.append({
                "time_s": round(t, 3),
                "apm_5s": round(apm5, 1),
                "eapm_5s": round(eapm5, 1),
                "apm_10s": round(apm10, 1),
                "clicks_5s": m5,
                "keys_5s": k5,
                "spam_pct": round(spam_pct, 1),
                "is_dead": int(dead),
                "in_protocol": int(proto),
            })
            t += step_s
        return rows

    def write_timeline_csv(self, path: Path, duration_s: float, intervals: list[dict] | None = None) -> list[dict]:
        rows = self.build_timeline(duration_s, intervals)
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["time_s", "apm_5s", "eapm_5s", "apm_10s", "clicks_5s", "keys_5s", "spam_pct", "is_dead", "in_protocol"])
            for r in rows:
                w.writerow([
                    r["time_s"], r["apm_5s"], r["eapm_5s"], r["apm_10s"],
                    r["clicks_5s"], r["keys_5s"], r["spam_pct"], r["is_dead"], r["in_protocol"],
                ])
        return rows


def reconstruct_apm_from_session(session_dir: Path) -> tuple[APMEngine, dict, list[dict]]:
    """Reconstruye APM/EAPM post-hoc desde clicks.csv + keys.csv (útil para sesiones antiguas o análisis)."""
    import json

    session_dir = Path(session_dir)
    meta = json.loads((session_dir / "metadata.json").read_text(encoding="utf-8"))
    start_ns = int(meta.get("start_pc_monotonic_ns", 0))
    duration_s = float(meta.get("duration_s", 0.0))

    raw_events: list[tuple[int, str, str]] = []
    clicks_p = session_dir / "clicks.csv"
    if clicks_p.is_file():
        with clicks_p.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("action") == "press":
                    try:
                        ns = int(row["pc_ns"]) if "pc_ns" in row else start_ns + int(float(row["time_s"]) * 1e9)
                        raw_events.append((ns, "mouse", row.get("button", "left")))
                    except ValueError:
                        continue
    keys_p = session_dir / "keys.csv"
    if keys_p.is_file():
        with keys_p.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("action") == "press":
                    try:
                        ns = int(row["pc_ns"]) if "pc_ns" in row else start_ns + int(float(row["time_s"]) * 1e9)
                        raw_events.append((ns, "key", row.get("key", "")))
                    except ValueError:
                        continue

    raw_events.sort(key=lambda item: item[0])
    engine = APMEngine(start_ns=start_ns)
    for ns, src, code in raw_events:
        engine.register_action(ns, src, code)

    intervals = []
    iv_p = session_dir / "intervals.csv"
    if iv_p.is_file():
        with iv_p.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    intervals.append({
                        "kind": row.get("kind", ""),
                        "start_s": float(row["start_s"]),
                        "end_s": float(row["end_s"]),
                    })
                except ValueError:
                    continue

    summary = engine.summarize(duration_s, intervals)
    timeline = engine.build_timeline(duration_s, intervals)
    return engine, summary, timeline
