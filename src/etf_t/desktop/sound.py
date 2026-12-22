"""Zero-dependency offline musical WAV chime synthesizer & cross-platform async audio player.

Generates crisp, pleasant multi-tone WAV chimes using Python's standard library (`wave`, `math`, `struct`)
and plays them asynchronously:
- Windows 10/11: `winsound.PlaySound(..., SND_FILENAME | SND_ASYNC)`
- macOS: `afplay`
- Linux: `paplay` / `aplay` / terminal bell fallback
"""

from __future__ import annotations

import math
import platform
import shutil
import struct
import subprocess
import wave
from pathlib import Path
from typing import Dict, List, Tuple

from etf_t.config import CACHE_DIR

SOUND_DIR = CACHE_DIR / "sounds"

# Tone specifications: (frequency_hz, duration_sec, gap_after_sec, amplitude)
CHIME_PATTERNS: Dict[str, List[Tuple[float, float, float, float]]] = {
    # Ascending triad: 低吸 / 反T接回 / 逆势吸筹
    "buy": [(523.25, 0.16, 0.03, 0.42), (659.25, 0.16, 0.03, 0.45), (880.0, 0.26, 0.02, 0.48)],
    # Descending bell: 反T高抛 / 顶背离 / 诱多预警
    "sell": [(880.0, 0.16, 0.03, 0.46), (698.46, 0.16, 0.03, 0.44), (523.25, 0.26, 0.02, 0.44)],
    # Double pulse: IOPV折溢价异常 / 风控提醒
    "warn": [(740.0, 0.15, 0.08, 0.45), (740.0, 0.20, 0.02, 0.45)],
    # Friendly preview chime
    "test": [(587.33, 0.14, 0.04, 0.42), (880.0, 0.22, 0.02, 0.44)],
    # Distinct 4-note fanfare chimes for triggered AI Daily Battle Plan directives
    "plan_buy": [(523.25, 0.13, 0.03, 0.48), (659.25, 0.13, 0.03, 0.50), (783.99, 0.13, 0.03, 0.52), (1046.5, 0.30, 0.02, 0.55)],
    "plan_sell": [(1046.5, 0.13, 0.03, 0.52), (783.99, 0.13, 0.03, 0.50), (659.25, 0.13, 0.03, 0.48), (523.25, 0.30, 0.02, 0.48)],
    "plan_stop": [(880.0, 0.13, 0.06, 0.55), (622.25, 0.13, 0.06, 0.55), (880.0, 0.13, 0.06, 0.55), (622.25, 0.28, 0.02, 0.55)],
    # Crisp urgent bull-trap high-sell alert (诱多假突破高抛提醒)
    "bull_trap": [(987.77, 0.11, 0.03, 0.52), (880.0, 0.11, 0.03, 0.50), (698.46, 0.12, 0.03, 0.48), (523.25, 0.26, 0.02, 0.48)],
}


def _synthesize_wav(path: Path, notes: List[Tuple[float, float, float, float]], sample_rate: int = 22050) -> Path:
    """Write a smooth, click-free 16-bit mono PCM WAV file from note specifications."""
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = bytearray()
    for freq, dur, gap, amp in notes:
        n_samples = int(sample_rate * dur)
        attack = max(1, int(sample_rate * 0.015))
        release = max(1, int(sample_rate * 0.06))
        for i in range(n_samples):
            env = 1.0
            if i < attack:
                env = i / attack
            elif i > n_samples - release:
                env = max(0.0, (n_samples - i) / release)
            # Gentle harmonic blend (fundamental + subtle 2nd harmonic) for warm bell timbre
            t = i / sample_rate
            val = math.sin(2.0 * math.pi * freq * t) + 0.18 * math.sin(4.0 * math.pi * freq * t)
            sample = max(-1.0, min(1.0, val * 0.82 * amp * env))
            frames.extend(struct.pack("<h", int(sample * 32767)))
        gap_samples = int(sample_rate * gap)
        frames.extend(b"\x00\x00" * gap_samples)

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path


def ensure_chime_wav(kind: str = "buy") -> Path:
    """Return path to cached WAV file for `kind` (`buy`/`sell`/`warn`/`test`), synthesizing if absent."""
    k = kind if kind in CHIME_PATTERNS else "test"
    wav_path = SOUND_DIR / f"etf_t_{k}.wav"
    if not wav_path.exists() or wav_path.stat().st_size < 100:
        _synthesize_wav(wav_path, CHIME_PATTERNS[k])
    return wav_path


def play_chime(kind: str = "buy") -> bool:
    """Play an offline chime asynchronously without blocking the UI thread. Returns True if playback launched."""
    try:
        wav_path = ensure_chime_wav(kind)
    except Exception:
        return False

    sys_name = platform.system().lower()
    try:
        if sys_name == "windows":
            import winsound  # type: ignore[import-not-found]

            winsound.PlaySound(str(wav_path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            return True
        if sys_name == "darwin":
            if shutil.which("afplay"):
                subprocess.Popen(["afplay", str(wav_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
        for player in ("paplay", "aplay"):
            if shutil.which(player):
                subprocess.Popen([player, str(wav_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
    except Exception:
        return False
    return False
