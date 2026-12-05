"""Original background music for news Reels, synthesized in code (no samples, so no copyright claims).
One of four moods is chosen per story; the same story always gets the same music."""
import hashlib
import wave
from pathlib import Path

import numpy as np

SR = 44100
MAJ, MIN = (0, 4, 7), (0, 3, 7)


def _ch(off, q):
    return [off + q[0], off + q[1], off + q[2]]


# name: (root midi note, chord progression, bpm, 8th-note arpeggio pattern, drums, brightness)
PRESETS = {
    "bright_harbour": (60, [_ch(0, MAJ), _ch(7, MAJ), _ch(9, MIN), _ch(5, MAJ)], 104, [0, 1, 2, 3, 2, 1, 0, 1], True, 1.0),
    "calm_morning": (57, [_ch(0, MIN), _ch(8, MAJ), _ch(3, MAJ), _ch(10, MAJ)], 88, [0, 2, 1, 3, 2, None, 1, None], False, 0.6),
    "steady_update": (62, [_ch(0, MAJ), _ch(9, MIN), _ch(5, MAJ), _ch(7, MAJ)], 112, [0, 2, 3, 2, 1, 2, 3, 4], True, 1.0),
    "warm_sunset": (55, [_ch(0, MAJ), _ch(5, MAJ), _ch(9, MIN), _ch(7, MAJ)], 96, [0, 1, 2, 1, 3, 2, 1, 2], True, 0.8),
}


def _hz(n):
    return 440.0 * 2 ** ((n - 69) / 12)


def _env(n, a, r):
    e = np.ones(n)
    ai, ri = int(a * SR), int(r * SR)
    if ai:
        e[:ai] = np.linspace(0, 1, ai)
    if ri:
        e[-ri:] *= np.linspace(1, 0, ri)
    return e


def _track(rng, root, prog, bpm, pattern, drums, bright, length):
    t_ = lambda d: np.arange(int(d * SR)) / SR

    def pad(freqs, dur):
        t = t_(dur)
        s = np.zeros_like(t)
        for f in freqs:
            for d in (-0.15, 0.0, 0.15):
                ph, ff = rng.uniform(0, 2 * np.pi), f * 2 ** (d / 12)
                s += np.sin(2 * np.pi * ff * t + ph) + 0.25 * np.sin(4 * np.pi * ff * t + ph) + 0.1 * np.sin(6 * np.pi * ff * t)
        return s * _env(len(t), 0.4, 0.4) / (len(freqs) * 3)

    def pluck(f, dur):
        t = t_(dur)
        s = (np.sin(2 * np.pi * f * t) + 0.5 * bright * np.sin(4 * np.pi * f * t) * np.exp(-t * 10)
             + 0.25 * bright * np.sin(6 * np.pi * f * t) * np.exp(-t * 14))
        return s * np.exp(-t * 6) * _env(len(t), 0.004, 0.02)

    def bass(f, dur):
        t = t_(dur)
        return (np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t)) * np.exp(-t * 2.2) * _env(len(t), 0.01, 0.05)

    def kick():
        t = t_(0.35)
        return np.sin(2 * np.pi * np.cumsum(50 + 90 * np.exp(-t * 30)) / SR) * np.exp(-t * 9)

    def hat():
        n = int(0.06 * SR)
        x = np.diff(np.concatenate([[0], rng.standard_normal(n)]))
        return x * np.exp(-np.arange(n) / SR * 60) * 0.25

    out = np.zeros(int(length * SR) + 2 * SR)

    def add(x, at, g):
        i = int(at * SR)
        j = min(len(out), i + len(x))
        if i < len(out):
            out[i:j] += g * x[:j - i]

    beat = 60 / bpm
    bar, t, k = 4 * beat, 0.0, 0
    while t < length:
        chord = [root + d for d in prog[k % len(prog)]]
        add(pad([_hz(n) for n in chord], bar + 0.4), t, 0.55)
        add(bass(_hz(chord[0] - 12), bar), t, 0.5)
        for s, step in enumerate(pattern):
            if step is not None:
                add(pluck(_hz(chord[step % 3] + 12 * (1 + step // 3)), beat * 1.5), t + s * beat / 2, 0.28)
        if drums:
            for b in range(4):
                if b in (0, 2):
                    add(kick(), t + b * beat, 0.45)
                add(hat(), t + b * beat + beat / 2, 0.5)
        t, k = t + bar, k + 1
    out = out[: int(length * SR)]
    for d, g in ((0.11, 0.18), (0.23, 0.1)):  # small room echo
        i = int(d * SR)
        out[i:] += g * out[:-i]
    out = np.tanh(out * 1.2)
    return out / (np.max(np.abs(out)) + 1e-9) * 0.8


def make(name, seconds, folder):
    """Write a WAV of `seconds` length for story `name` into `folder`; returns (path, mood)."""
    h = int(hashlib.md5(name.encode()).hexdigest(), 16)
    mood = sorted(PRESETS)[h % len(PRESETS)]
    x = _track(np.random.default_rng(h % 2 ** 32), *PRESETS[mood], length=seconds + 1)
    st = np.stack([x, np.roll(x, int(0.012 * SR)) * 0.95], axis=1)
    path = Path(folder) / f"{name}_music.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((st * 32767).astype("<i2").tobytes())
    return path, mood
