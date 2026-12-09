"""Genera el video tutorial: voz neuronal -> recorrido automatico del .exe -> mezcla final.

Uso (desde Esports_EMG_Studio\\tutorial):
  python build_tutorial.py audio                 # genera la voz (requiere internet, edge-tts)
  python build_tutorial.py tour  [--exe RUTA] [--speed 1.0]   # ejecuta y graba el recorrido
  python build_tutorial.py mux                   # une video + narracion -> MP4 final
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import wave

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from tour_scenes import RATE, SCENES, VOICE  # noqa: E402

OUT = HERE / "output"
AUDIO = OUT / "audio"
SR = 24000
GAP_S = 1.0       # pausa entre escenas
PRE_S = 0.6       # pausa inicial


def ffmpeg_exe() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def stage_audio(only: str | None = None):
    import edge_tts
    AUDIO.mkdir(parents=True, exist_ok=True)

    async def one(scene):
        mp3 = AUDIO / f"{scene['id']}.mp3"
        await edge_tts.Communicate(scene["text"], VOICE, rate=RATE).save(str(mp3))
        wav = AUDIO / f"{scene['id']}.wav"
        subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(mp3),
                        "-ar", str(SR), "-ac", "1", str(wav)], check=True)
        print("OK", scene["id"], f"{wav_duration(wav):.1f}s")

    async def main():
        for sc in SCENES:
            if only and sc["id"] != only:
                continue
            await one(sc)

    asyncio.run(main())


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / w.getframerate()


def scene_timeline(speed: float = 1.0):
    t = PRE_S
    rows = []
    for sc in SCENES:
        dur = wav_duration(AUDIO / f"{sc['id']}.wav") / speed
        rows.append((sc, t, dur))
        t += dur + GAP_S
    return rows, t


def stage_tour(exe: str | None, speed: float):
    rows, total = scene_timeline(speed)
    events = []
    for sc, start, dur in rows:
        events.append({"t": round(start, 3), "do": "caption", "arg": sc["caption"]})
        for frac, act, arg in sc["actions"]:
            if isinstance(arg, str) and arg.startswith("@"):
                arg = round(float(arg[1:]) * dur, 2)
            events.append({"t": round(start + frac * dur, 3), "do": act, "arg": arg})
    events.append({"t": round(total + 1.0, 3), "do": "quit", "arg": None})
    events.sort(key=lambda e: e["t"])
    OUT.mkdir(parents=True, exist_ok=True)
    tour_json = OUT / "tour.json"
    tour_json.write_text(json.dumps({"events": events}, ensure_ascii=False, indent=1), encoding="utf-8")
    for f in ("tour_raw.mp4", "tour_meta.json"):
        (OUT / f).unlink(missing_ok=True)
    if exe:
        cmd = [exe, "--tour", str(tour_json), "--tour-out", str(OUT)]
    else:
        cmd = [sys.executable, str(HERE.parent / "main.py"), "--tour", str(tour_json), "--tour-out", str(OUT)]
    print("Ejecutando:", " ".join(cmd))
    subprocess.run(cmd, check=True)
    print("Recorrido terminado. Duracion estimada:", round(total + 1.0, 1), "s")


def stage_mux():
    meta = json.loads((OUT / "tour_meta.json").read_text(encoding="utf-8"))
    lead = float(meta["lead_s"])
    rows, total = scene_timeline(1.0)
    n = int((lead + total + 3.0) * SR)
    mix = np.zeros(n, dtype=np.float32)
    for sc, start, _dur in rows:
        with wave.open(str(AUDIO / f"{sc['id']}.wav"), "rb") as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
        i0 = int((lead + start) * SR)
        mix[i0:i0 + len(pcm)] += pcm
    mix = np.clip(mix, -32768, 32767).astype(np.int16)
    narration = OUT / "narracion.wav"
    with wave.open(str(narration), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(mix.tobytes())
    final = HERE / "Tutorial_Esports_EMG_Studio.mp4"
    subprocess.run([
        ffmpeg_exe(), "-y", "-loglevel", "error",
        "-i", str(OUT / "tour_raw.mp4"), "-i", str(narration),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(final),
    ], check=True)
    print("VIDEO FINAL:", final, f"({final.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["audio", "tour", "mux"])
    ap.add_argument("--exe", default=None)
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--only", default=None, help="Regenera solo la voz de una escena")
    a = ap.parse_args()
    if a.stage == "audio":
        stage_audio(a.only)
    elif a.stage == "tour":
        stage_tour(a.exe, a.speed)
    else:
        stage_mux()
