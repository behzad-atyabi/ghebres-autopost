"""Background music for news Reels, composed and synthesized in code at run time (numpy only).
Nothing is sampled or copied from any song, so Instagram / YouTube cannot match it (no copyright claim at
any length).

Each story gets:
  1. a style chosen from the story's topic, among styles that trend on Reels / Shorts / TikTok
     (lo-fi, dark trap, drift phonk, afro house, amapiano, deep house, tropical house, synthwave,
     cinematic, solo piano, upbeat pop);
  2. its own random key, tempo, chord progression, groove, sound colour and melody.
So no two Reels have the same music. Styles used in the last few Reels are skipped (`recent`)."""
import hashlib
import re
import wave
from pathlib import Path

import numpy as np

SR = 44100
SCALES = {"major": [0, 2, 4, 5, 7, 9, 11], "minor": [0, 2, 3, 5, 7, 8, 10], "dorian": [0, 2, 3, 5, 7, 9, 10],
          "harmonic": [0, 2, 3, 5, 7, 8, 11], "phrygian": [0, 1, 3, 5, 7, 8, 10], "mixolydian": [0, 2, 4, 5, 7, 9, 10]}


def hz(n):
    return 440.0 * 2 ** ((n - 69) / 12)


def T(d):
    return np.arange(max(int(d * SR), 1)) / SR


def adsr(n, a=0.005, d=0.1, s=0.7, r=0.05):
    e = np.full(n, s, float)
    ai, di, ri = int(a * SR), int(d * SR), int(r * SR)
    ai = min(ai, n)
    e[:ai] = np.linspace(0, 1, ai) if ai else e[:ai]
    di = min(di, n - ai)
    e[ai:ai + di] = np.linspace(1, s, di) if di else e[ai:ai + di]
    ri = min(ri, n)
    if ri:
        e[-ri:] *= np.linspace(1, 0, ri)
    return e


# ------------------------------------------------------------------ filters (FFT, whole-buffer)
def lp(x, fc, order=2):
    X = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    H = 1 / np.sqrt(1 + (f / max(fc, 20)) ** (2 * order))
    return np.fft.irfft(X * (H[:, None] if x.ndim > 1 else H), n=len(x), axis=0)


def hp(x, fc, order=2):
    X = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(len(x), 1 / SR) + 1e-9
    H = 1 / np.sqrt(1 + (fc / f) ** (2 * order))
    return np.fft.irfft(X * (H[:, None] if x.ndim > 1 else H), n=len(x), axis=0)


def bp(x, lo, hi):
    return hp(lp(x, hi), lo)


def sweep(x, f0, f1):
    """Filter opening/closing over the buffer: blend of a few fixed low-passes."""
    fs = np.geomspace(f0, f1, 5)
    ys = [lp(x, f) for f in fs]
    pos = np.linspace(0, len(fs) - 1, len(x))
    out = np.zeros_like(x)
    for i, y in enumerate(ys):
        w = np.clip(1 - np.abs(pos - i), 0, 1)
        out += y * (w[:, None] if x.ndim > 1 else w)
    return out


# ------------------------------------------------------------------ oscillators / instruments (mono)
def _blep(ph, dt):
    out = np.zeros_like(ph)
    m = ph < dt
    t = ph[m] / dt
    out[m] = t + t - t * t - 1
    m = ph > 1 - dt
    t = (ph[m] - 1) / dt
    out[m] = t * t + t + t + 1
    return out


def saw(f, t, phase=0.0):
    dt = f / SR
    ph = (phase + f * t) % 1
    return 2 * ph - 1 - _blep(ph, dt)


def square(f, t, pw=0.5):
    dt = f / SR
    ph = (f * t) % 1
    ph2 = (ph + 1 - pw) % 1
    return (np.where(ph < pw, 1.0, -1.0) + _blep(ph, dt) - _blep(ph2, dt))


def supersaw(f, dur, rng, voices=5, spread=0.18):
    t = T(dur)
    s = sum(saw(f * 2 ** (d / 12), t, rng.random()) for d in np.linspace(-spread, spread, voices))
    return s / voices


def additive(f, dur, partials):
    """partials: (ratio, amp, decay/s)"""
    t = T(dur)
    s = np.zeros_like(t)
    for r, a, d in partials:
        if f * r < SR / 2.2:
            s += a * np.sin(2 * np.pi * f * r * t) * np.exp(-t * d)
    return s


def piano(f, dur, bright=1.0):
    p = [(k * (1 + 0.0004 * k * k), (1 / k ** 1.2) * (bright if k > 2 else 1), 1.2 + 0.9 * k) for k in range(1, 10)]
    x = additive(f, dur, p)
    return x * adsr(len(x), 0.003, 0.05, 1, 0.08)


def rhodes(f, dur, bright=1.0):
    t = T(dur)
    mod = np.sin(2 * np.pi * f * t) * (1.6 * bright) * np.exp(-t * 5)
    x = np.sin(2 * np.pi * f * t + mod) * np.exp(-t * 1.1) + 0.15 * np.sin(2 * np.pi * f * 7 * t) * np.exp(-t * 20)
    return x * adsr(len(t), 0.002, 0.05, 1, 0.12)


def pluck(f, dur, bright=1.0):
    x = additive(f, dur, [(k, 1 / k, 5 + 4 * k / bright) for k in range(1, 12)])
    return x * adsr(len(x), 0.002, 0.02, 1, 0.03)


def marimba(f, dur):
    x = additive(f, dur, [(1, 1, 6), (3.93, 0.35, 22), (9.2, 0.12, 50)])
    return x * adsr(len(x), 0.001, 0.01, 1, 0.02)


def bell(f, dur):
    x = additive(f, dur, [(1, 1, 2.5), (2.76, 0.5, 4), (5.4, 0.3, 7), (8.9, 0.15, 11)])
    return x * adsr(len(x), 0.001, 0.01, 1, 0.05)


def cowbell(f, dur):
    t = T(dur)
    x = square(f, t) + square(f * 1.48, t)
    return bp(x * np.exp(-t * 7), 350, 4000)


def pad(freqs, dur, rng, cutoff=1800, attack=0.5):
    x = sum(supersaw(f, dur, rng, 5, 0.12) for f in freqs) / len(freqs)
    return lp(x, cutoff) * adsr(len(x), attack, 0.3, 0.9, min(0.6, dur / 3))


def stab(freqs, dur, kind, rng, cutoff=2500):
    if kind == "saw":
        x = sum(supersaw(f, dur, rng, 3, 0.1) for f in freqs)
        x = lp(x, cutoff) * adsr(len(x), 0.003, 0.12, 0.25, 0.05)
    elif kind == "organ":
        t = T(dur)
        x = sum(np.sin(2 * np.pi * f * t) + 0.5 * np.sin(4 * np.pi * f * t) + 0.25 * np.sin(6 * np.pi * f * t)
                for f in freqs)
        x = x * adsr(len(t), 0.004, 0.15, 0.3, 0.05)
    else:
        x = sum(globals()[kind](f, dur) for f in freqs)
    return x / len(freqs)


def sub(f, dur, glide_from=None, drive=1.0, decay=1.5):
    t = T(dur)
    if glide_from:
        fr = f + (glide_from - f) * np.exp(-t * 18)
        ph = 2 * np.pi * np.cumsum(fr) / SR
    else:
        ph = 2 * np.pi * f * t
    x = np.sin(ph) * np.exp(-t * decay)
    x = np.tanh(x * drive) / np.tanh(drive)
    return x * adsr(len(t), 0.003, 0.01, 1, 0.04)


def logdrum(f, dur):
    t = T(min(dur, 0.6))
    fr = f * (1 + 0.6 * np.exp(-t * 30))
    x = np.sin(2 * np.pi * np.cumsum(fr) / SR) * np.exp(-t * 7)
    return np.tanh(2.2 * x)


# drums
def kick(rng, punch=1.0, decay=8.0, tune=1.0):
    t = T(0.5)
    fr = (45 + 110 * punch * np.exp(-t * 35)) * tune
    x = np.sin(2 * np.pi * np.cumsum(fr) / SR) * np.exp(-t * decay)
    click = rng.standard_normal(len(t)) * np.exp(-t * 300) * 0.3
    return np.tanh(1.5 * (x + click))


def snare(rng, tone=190, decay=14, noise=1.0):
    t = T(0.35)
    n = hp(rng.standard_normal(len(t)), 1200) * np.exp(-t * decay) * noise
    b = np.sin(2 * np.pi * tone * t) * np.exp(-t * 25)
    return 0.6 * n + 0.6 * b


def clap(rng):
    t = T(0.3)
    n = bp(rng.standard_normal(len(t)), 900, 5000)
    e = np.exp(-t * 18)
    for o in (0.0, 0.011, 0.022):
        e += np.where((t >= o) & (t < o + 0.01), np.exp(-(t - o) * 200), 0)
    return n * e * 0.7


def hat(rng, open_=False, tone=7000):
    d = 0.35 if open_ else 0.06
    t = T(d)
    n = hp(rng.standard_normal(len(t)), tone)
    return n * np.exp(-t * (9 if open_ else 70)) * 0.45


def shaker(rng):
    t = T(0.08)
    n = bp(rng.standard_normal(len(t)), 4000, 11000)
    return n * np.sin(np.pi * np.clip(t / 0.08, 0, 1)) ** 2 * 0.35


def rim(rng):
    t = T(0.08)
    return bp(np.sin(2 * np.pi * 1700 * t) + rng.standard_normal(len(t)) * 0.4, 700, 6000) * np.exp(-t * 60)


def tom(rng, f=110):
    t = T(0.7)
    fr = f * (1 + 0.5 * np.exp(-t * 20))
    x = np.sin(2 * np.pi * np.cumsum(fr) / SR) * np.exp(-t * 5)
    return np.tanh(1.8 * x + 0.2 * lp(rng.standard_normal(len(t)), 600) * np.exp(-t * 15))


def impact(rng):
    t = T(2.5)
    x = np.sin(2 * np.pi * np.cumsum(30 + 60 * np.exp(-t * 6)) / SR) * np.exp(-t * 1.6)
    n = lp(rng.standard_normal(len(t)), 900) * np.exp(-t * 3) * 0.5
    return np.tanh(2 * (x + n))


def riser(rng, dur):
    t = T(dur)
    n = rng.standard_normal(len(t))
    y = sweep(n, 300, 9000) * (t / dur) ** 2
    return y * 0.35


def crackle(rng, dur):
    n = len(T(dur))
    x = np.zeros(n)
    idx = rng.integers(0, n, int(dur * 25))
    x[idx] = rng.uniform(-1, 1, len(idx))
    return lp(x, 6000) * 0.5 + lp(rng.standard_normal(n), 3000) * 0.004


# ------------------------------------------------------------------ song builder
class Song:
    def __init__(self, rng, bpm, length, root, mode, swing=0.0):
        self.rng, self.bpm, self.L = rng, bpm, length
        self.beat = 60 / bpm
        self.bar = 4 * self.beat
        self.bars = int(np.ceil(length / self.bar)) + 1
        self.root, self.scale, self.swing = root, SCALES[mode], swing
        self.n = int((length + 3) * SR)
        self.stems = {}

    def at(self, bar, step):  # step = 16th note
        t = bar * self.bar + step * self.beat / 4
        if step % 2 == 1:
            t += self.swing * self.beat / 4
        return t

    def add(self, stem, x, t, g=1.0, pan=0.0):
        buf = self.stems.setdefault(stem, np.zeros((self.n, 2)))
        i = int(t * SR)
        if i >= self.n or i < 0:
            return
        j = min(self.n, i + len(x))
        a = (pan + 1) * np.pi / 4
        buf[i:j, 0] += g * np.cos(a) * 1.414 * x[:j - i]
        buf[i:j, 1] += g * np.sin(a) * 1.414 * x[:j - i]

    def note(self, deg, octave=0):
        s = self.scale
        return self.root + s[deg % 7] + 12 * (deg // 7 + octave)

    def chord(self, deg, size=3, octave=0):
        return [self.note(deg + 2 * i, octave) for i in range(size)]

    def prog(self, options):
        return options[self.rng.integers(len(options))]

    def melody(self, prog, inst, stem, octave=1, density=0.55, g=0.3, pan=0.15, dur_mul=1.6, start_bar=0,
               rhythm=None):
        """Generates a 2-bar motif from chord tones + passing notes, repeats it with variation."""
        rng = self.rng
        if rhythm is None:
            rhythm = [s for s in range(32) if rng.random() < (density * (1.6 if s % 4 == 0 else 0.7 if s % 2 == 0 else 0.35))]
            rhythm = rhythm or [0, 6, 12]
        motif, deg = [], prog[0] + 2 * rng.integers(0, 3)
        for s in rhythm:
            c = prog[(s // 16) % len(prog)]
            if s % 4 == 0:  # strong: chord tone near current
                opts = [c + 2 * k + 7 * o for k in range(3) for o in (-1, 0, 1)]
                deg = min(opts, key=lambda d: abs(d - deg) + rng.random() * 2)
            else:
                deg += rng.choice([-2, -1, 1, 2, 0], p=[0.15, 0.3, 0.3, 0.15, 0.1])
            motif.append((s, deg))
        for b0 in range(start_bar, self.bars, 2):
            vary = (b0 // 2) % 2 == 1
            for i, (s, d) in enumerate(motif):
                if vary and i >= len(motif) // 2 and rng.random() < 0.5:
                    d += rng.choice([-1, 1, 2])
                nxt = motif[i + 1][0] if i + 1 < len(motif) else 32
                dur = max((nxt - s) * self.beat / 4 * dur_mul, 0.12)
                self.add(stem, inst(hz(self.note(d, octave)), dur), self.at(b0 + s // 16, s % 16), g, pan)

    def mix(self, gains, reverb=None, master_lp=None, sidechain=None, width=1.0):
        rng = self.rng
        out = np.zeros((self.n, 2))
        send = np.zeros((self.n, 2))
        for name, buf in self.stems.items():
            g, rv = gains.get(name, (1.0, 0.0))
            if sidechain is not None and name in sidechain[1]:
                buf = buf * sidechain[0][:, None]
            out += g * buf
            send += g * rv * buf
        if reverb and np.any(send):
            dur, tone = reverb
            t = T(dur)
            ir = rng.standard_normal((len(t), 2)) * np.exp(-t * 6.9 / dur)[:, None]
            ir = lp(ir, tone)
            m = 1 << int(np.ceil(np.log2(self.n + len(t))))
            wet = np.fft.irfft(np.fft.rfft(send, m, axis=0) * np.fft.rfft(ir, m, axis=0), m, axis=0)[:self.n]
            out += wet / (np.max(np.abs(wet)) + 1e-9) * np.max(np.abs(send)) * 0.6
        if master_lp:
            out = lp(out, master_lp)
        out = hp(out, 30)
        mid, side = (out[:, 0] + out[:, 1]) / 2, (out[:, 0] - out[:, 1]) / 2 * width
        out = np.stack([mid + side, mid - side], axis=1)
        out = out[: int(self.L * SR)]
        out = out / (np.sqrt(np.mean(out ** 2)) + 1e-9) * 0.2  # loudness match between styles
        out = np.tanh(out * 1.6) / np.tanh(1.6)
        return out / (np.max(np.abs(out)) + 1e-9) * 0.89

    def pump(self, every=4, depth=0.65, speed=7.0):
        e = np.ones(self.n)
        t = np.arange(self.n) / SR
        for k in range(int(self.n / SR / (self.beat * 4 / every)) + 1):
            i = int(k * self.beat * 4 / every * SR)
            seg = t[i:] - t[i]
            m = min(len(seg), int(self.beat * SR))
            e[i:i + m] = np.minimum(e[i:i + m], 1 - depth * np.exp(-seg[:m] * speed))
        return e


def _key(rng, lo=52, hi=63):
    return int(rng.integers(lo, hi + 1))


# ------------------------------------------------------------------ styles
def lofi(rng, L):
    s = Song(rng, rng.uniform(72, 88), L, _key(rng, 55, 64), rng.choice(["dorian", "minor", "major"]),
             swing=rng.uniform(0.25, 0.45))
    prog = s.prog([[1, 4, 0, 0], [3, 2, 1, 4], [5, 1, 4, 0], [0, 5, 3, 4], [1, 4, 2, 5]])
    keys = rng.choice(["rhodes", "piano"])
    k = rhodes if keys == "rhodes" else piano
    kp = rng.random() < 0.5
    for b in range(s.bars):
        c = prog[b % 4]
        for i, n in enumerate(s.chord(c, 4)):
            s.add("keys", k(hz(n), s.bar * 1.1, 0.7), s.at(b, 0) + i * 0.012, 0.32, -0.2)
        s.add("bass", sub(hz(s.note(c, -2)), s.bar * 0.9, decay=1.2), s.at(b, 0), 0.55)
        if b % 2 == 1 and rng.random() < 0.6:
            s.add("bass", sub(hz(s.note(c + 4, -2)), s.beat, decay=3), s.at(b, 10), 0.4)
        s.add("drums", kick(rng, 0.6, 9), s.at(b, 0), 0.7)
        s.add("drums", kick(rng, 0.6, 9), s.at(b, 10 if kp else 7), 0.55)
        s.add("drums", snare(rng, 180, 18, 0.8), s.at(b, 4), 0.45)
        s.add("drums", snare(rng, 180, 18, 0.8), s.at(b, 12), 0.45)
        for st in range(0, 16, 2):
            s.add("hats", hat(rng, tone=6000), s.at(b, st), 0.35 * (1 if st % 4 == 0 else 0.6), 0.3)
    s.melody(prog, lambda f, d: piano(f, d, 0.5) if keys == "rhodes" else rhodes(f, d, 0.6), "lead", 1, 0.3, 0.18,
             0.25, 2.0, start_bar=1)
    s.add("vinyl", crackle(rng, L + 2), 0, 0.6)
    return s.mix({"keys": (1, 0.35), "lead": (1, 0.5), "bass": (1, 0), "drums": (1, 0.05), "hats": (1, 0),
                  "vinyl": (1, 0)}, reverb=(1.6, 3000), master_lp=rng.uniform(4200, 7000)), "lofi"


def trap(rng, L):
    s = Song(rng, rng.uniform(132, 150), L, _key(rng, 50, 58), rng.choice(["minor", "harmonic", "phrygian"]))
    prog = s.prog([[0, 5, 3, 4], [0, 0, 5, 6], [0, 3, 5, 4], [0, 5, 2, 6]])
    lead = rng.choice(["bell", "pluck", "piano"])
    inst = {"bell": bell, "pluck": lambda f, d: pluck(f, d, 0.7), "piano": piano}[lead]
    half = s.bar  # halftime: one chord per bar
    for b in range(s.bars):
        c = prog[b % 4]
        s.add("pad", pad([hz(n) for n in s.chord(c, 3)], half * 1.05, rng, 1400, 0.3), s.at(b, 0), 0.22)
        pat = s.prog([[0, 7, 10], [0, 6, 11, 14], [0, 3, 10], [0, 8, 11]])
        prev = None
        for st in pat:
            n = hz(s.note(c, -2))
            glide = prev if prev and rng.random() < 0.4 else None
            s.add("808", sub(n, s.beat * 1.6, glide, drive=2.5, decay=1.0), s.at(b, st), 0.8)
            s.add("drums", kick(rng, 1.1, 10), s.at(b, st), 0.6)
            prev = n * rng.choice([1.5, 2, 0.75])
        s.add("drums", clap(rng), s.at(b, 8), 0.75)
        s.add("drums", snare(rng, 200, 16), s.at(b, 8), 0.3)
        st = 0
        while st < 16:  # hats with triplet rolls
            if rng.random() < 0.18 and st % 4 == 2:
                for r in range(3 if rng.random() < 0.5 else 4):
                    s.add("hats", hat(rng, tone=8000), s.at(b, st) + r * s.beat / (6 if r < 3 else 8), 0.33, 0.25)
                st += 2
            else:
                s.add("hats", hat(rng, tone=8000), s.at(b, st), 0.42 if st % 4 == 0 else 0.28, 0.25)
                st += 2 if rng.random() < 0.8 else 1
    s.melody(prog, inst, "lead", 1, 0.35, 0.22, -0.2, 1.4, rhythm=None)
    return s.mix({"pad": (1, 0.4), "808": (1, 0), "drums": (1, 0.08), "hats": (1, 0), "lead": (1, 0.45)},
                 reverb=(2.0, 4000)), "dark trap"


def phonk(rng, L):
    s = Song(rng, rng.uniform(125, 145), L, _key(rng, 52, 58), rng.choice(["phrygian", "harmonic", "minor"]))
    prog = s.prog([[0, 0, 1, 0], [0, 5, 1, 4], [0, 3, 1, 0]])
    rhythm = s.prog([[0, 3, 6, 8, 10, 12, 14, 16, 19, 22, 24, 26, 28, 30],
                     [0, 2, 3, 6, 8, 11, 12, 14, 16, 18, 19, 22, 24, 27, 28, 30],
                     [0, 3, 6, 9, 12, 14, 16, 19, 22, 25, 28, 30]])
    for b in range(s.bars):
        c = prog[b % 4]
        for st in (0, 6, 10, 14) if rng.random() < 0.7 else (0, 3, 8, 11):
            s.add("808", sub(hz(s.note(c, -2)), s.beat * 0.9, drive=5, decay=2.2), s.at(b, st), 0.7)
            s.add("drums", kick(rng, 1.2, 11), s.at(b, st), 0.6)
        s.add("drums", clap(rng), s.at(b, 4), 0.6)
        s.add("drums", clap(rng), s.at(b, 12), 0.6)
        for st in range(0, 16, 1 if rng.random() < 0.3 else 2):
            s.add("hats", hat(rng, tone=9000), s.at(b, st), 0.3, -0.3)
        if rng.random() < 0.5:
            s.add("drums", hat(rng, True), s.at(b, 14), 0.25, 0.3)
    s.melody(prog, lambda f, d: cowbell(f, min(d, 0.35)), "cowbell", 1, rhythm=rhythm, g=0.32, pan=0.0, dur_mul=1.0)
    return s.mix({"808": (1.1, 0), "drums": (1, 0.05), "hats": (1, 0), "cowbell": (1, 0.25)},
                 reverb=(1.2, 5000)), "drift phonk"


def afro_house(rng, L):
    s = Song(rng, rng.uniform(118, 124), L, _key(rng, 50, 60), rng.choice(["minor", "dorian"]))
    prog = s.prog([[0, 5, 3, 4], [0, 3, 4, 3], [5, 3, 0, 4], [0, 6, 5, 6]])
    perc = s.prog([[3, 6, 10, 13], [2, 7, 10, 14], [3, 7, 11, 14]])
    sc = s.pump(4, 0.55)
    for b in range(s.bars):
        c = prog[b % 4]
        for st in (0, 4, 8, 12):
            s.add("drums", kick(rng, 0.9, 9), s.at(b, st), 0.7)
        s.add("drums", clap(rng), s.at(b, 4), 0.35)
        s.add("drums", clap(rng), s.at(b, 12), 0.35)
        for st in range(16):
            s.add("shaker", shaker(rng), s.at(b, st), 0.45 if st % 4 == 2 else 0.25, 0.35)
        for st in perc:
            s.add("perc", rim(rng), s.at(b, st), 0.3, -0.4)
            s.add("perc", tom(rng, rng.choice([140, 180, 220])), s.at(b, st), 0.15, 0.4)
        for st in (2, 6, 10, 14):
            s.add("bass", sub(hz(s.note(c, -2)), s.beat * 0.4, decay=4, drive=1.5), s.at(b, st), 0.55)
        s.add("pad", pad([hz(n) for n in s.chord(c, 3)], s.bar * 1.05, rng, 1200, 0.2), s.at(b, 0), 0.22)
    s.melody(prog, marimba if rng.random() < 0.6 else (lambda f, d: pluck(f, d, 1.3)), "lead", 1, 0.5, 0.3, 0.2, 1.0)
    return s.mix({"drums": (1, 0), "shaker": (1, 0), "perc": (1, 0.25), "bass": (1, 0), "pad": (1, 0.5),
                  "lead": (1, 0.35)}, reverb=(1.5, 5000), sidechain=(sc, {"pad", "bass"})), "afro house"


def amapiano(rng, L):
    s = Song(rng, rng.uniform(110, 115), L, _key(rng, 52, 62), rng.choice(["dorian", "major", "minor"]))
    prog = s.prog([[1, 4, 0, 5], [0, 3, 1, 4], [5, 4, 3, 1], [1, 2, 3, 4]])
    log_rh = s.prog([[0, 3, 6, 10, 11, 14], [0, 3, 7, 10, 13], [2, 6, 9, 12, 14]])
    for b in range(s.bars):
        c = prog[b % 4]
        s.add("drums", kick(rng, 0.7, 10), s.at(b, 0), 0.55)
        s.add("drums", kick(rng, 0.7, 10), s.at(b, 8), 0.45)
        s.add("drums", clap(rng), s.at(b, 12), 0.35)
        for st in range(16):
            s.add("shaker", shaker(rng), s.at(b, st), 0.4 if st % 2 else 0.22, 0.3)
        for st in log_rh:
            s.add("log", logdrum(hz(s.note(c + rng.choice([0, 0, 4]), -2)), s.beat), s.at(b, st), 0.6)
        for i, n in enumerate(s.chord(c, 4)):
            s.add("keys", piano(hz(n), s.beat * 2.5, 0.6), s.at(b, 0) + i * 0.008, 0.25, -0.15)
            s.add("keys", piano(hz(n), s.beat * 1.5, 0.6), s.at(b, 6) + i * 0.008, 0.18, -0.15)
        s.add("pad", pad([hz(n) for n in s.chord(c, 3, 1)], s.bar, rng, 2200, 0.4), s.at(b, 0), 0.12)
    s.melody(prog, lambda f, d: rhodes(f, d, 0.8), "lead", 1, 0.25, 0.22, 0.25, 1.8, start_bar=1)
    return s.mix({"drums": (1, 0.05), "shaker": (1, 0), "log": (1, 0.05), "keys": (1, 0.4), "pad": (1, 0.6),
                  "lead": (1, 0.5)}, reverb=(1.8, 4500)), "amapiano"


def deep_house(rng, L):
    s = Song(rng, rng.uniform(118, 124), L, _key(rng, 52, 60), rng.choice(["minor", "dorian"]))
    prog = s.prog([[0, 5, 3, 4], [0, 3, 0, 4], [1, 4, 0, 5], [0, 6, 5, 3]])
    stab_kind = rng.choice(["organ", "rhodes", "saw"])
    stab_rh = s.prog([[3, 10], [2, 7, 10], [0, 6, 11], [3, 6, 11, 14]])
    sc = s.pump(4, 0.7)
    for b in range(s.bars):
        c = prog[b % 4]
        for st in (0, 4, 8, 12):
            s.add("drums", kick(rng, 1.0, 8), s.at(b, st), 0.75)
        for st in (4, 12):
            s.add("drums", clap(rng), s.at(b, st), 0.45)
        for st in (2, 6, 10, 14):
            s.add("hats", hat(rng, True, 8000), s.at(b, st), 0.3, 0.2)
        for st in range(0, 16, 1):
            if rng.random() < 0.3:
                s.add("hats", hat(rng), s.at(b, st), 0.15, -0.3)
        for st in stab_rh:
            s.add("stab", stab([hz(n) for n in s.chord(c, 4)], s.beat * 0.7, stab_kind, rng, 2200), s.at(b, st), 0.4)
        for st in (0, 3, 6, 10, 14) if rng.random() < 0.5 else (2, 6, 10, 14):
            s.add("bass", sub(hz(s.note(c, -2)), s.beat * 0.6, decay=3, drive=1.8), s.at(b, st), 0.6)
    if rng.random() < 0.6:
        s.melody(prog, lambda f, d: pluck(f, d, 1.0), "lead", 1, 0.3, 0.17, 0.3, 1.2, start_bar=2)
    return s.mix({"drums": (1, 0), "hats": (1, 0), "stab": (1, 0.4), "bass": (1, 0), "lead": (1, 0.45)},
                 reverb=(1.4, 5000), sidechain=(sc, {"stab", "bass"})), "deep house"


def tropical(rng, L):
    s = Song(rng, rng.uniform(98, 112), L, _key(rng, 55, 65), rng.choice(["major", "mixolydian"]))
    prog = s.prog([[0, 4, 5, 3], [5, 3, 0, 4], [0, 3, 4, 3], [3, 4, 5, 0]])
    lead = rng.choice(["marimba", "pluck", "bell"])
    inst = {"marimba": marimba, "pluck": lambda f, d: pluck(f, d, 1.5), "bell": bell}[lead]
    sc = s.pump(4, 0.5, 9)
    dembow = rng.random() < 0.4
    for b in range(s.bars):
        c = prog[b % 4]
        for st in (0, 4, 8, 12):
            s.add("drums", kick(rng, 0.8, 9), s.at(b, st), 0.6)
        for st in ((3, 6, 11, 14) if dembow else (4, 12)):
            s.add("drums", snare(rng, 230, 22, 0.7) if dembow else clap(rng), s.at(b, st), 0.4)
        for st in range(0, 16, 2):
            s.add("hats", shaker(rng), s.at(b, st + 1), 0.4, 0.3)
        for st in (0, 3, 6, 10, 12):
            s.add("chords", stab([hz(n) for n in s.chord(c, 3, 1)], s.beat * 0.5, "pluck", rng), s.at(b, st), 0.3, -0.25)
        s.add("bass", sub(hz(s.note(c, -2)), s.bar * 0.9, decay=1.5), s.at(b, 0), 0.5)
    s.melody(prog, inst, "lead", 1, 0.5, 0.3, 0.2, 1.0)
    return s.mix({"drums": (1, 0.03), "hats": (1, 0), "chords": (1, 0.35), "bass": (1, 0), "lead": (1, 0.4)},
                 reverb=(1.5, 6000), sidechain=(sc, {"chords", "bass"})), "tropical house"


def synthwave(rng, L):
    s = Song(rng, rng.uniform(95, 115), L, _key(rng, 50, 60), rng.choice(["minor", "dorian", "major"]))
    prog = s.prog([[0, 5, 2, 6], [0, 3, 5, 4], [5, 3, 0, 4], [0, 6, 5, 4]])
    for b in range(s.bars):
        c = prog[b % 4]
        ch = s.chord(c, 3, 1)
        s.add("pad", pad([hz(n) for n in s.chord(c, 3)], s.bar * 1.05, rng, 2500, 0.3), s.at(b, 0), 0.25)
        arp = s.prog([[0, 1, 2, 1], [0, 1, 2, 3], [2, 1, 0, 1]])
        for st in range(16):
            i = arp[st % 4]
            n = ch[i % 3] + 12 * (i // 3)
            s.add("arp", lp(supersaw(hz(n), s.beat / 4, rng, 2, 0.08), 3500) * adsr(len(T(s.beat / 4)), 0.002, 0.05, 0.4, 0.02),
                  s.at(b, st), 0.18, 0.3 if st % 2 else -0.3)
        for st in range(0, 16, 2):
            s.add("bass", sub(hz(s.note(c, -2)), s.beat * 0.45, decay=4, drive=2), s.at(b, st), 0.45)
        for st in (0, 8):
            s.add("drums", kick(rng, 1.0, 7), s.at(b, st), 0.7)
        for st in (4, 12):
            s.add("snare", snare(rng, 180, 13, 1.0), s.at(b, st), 0.4)
        for st in range(0, 16, 2):
            s.add("drums", hat(rng), s.at(b, st), 0.22, 0.2)
    s.melody(prog, lambda f, d: lp(square(f, T(d), 0.3), 3000) * adsr(len(T(d)), 0.01, 0.2, 0.6, 0.1), "lead",
             1, 0.3, 0.12, 0.0, 1.0, start_bar=2)
    return s.mix({"pad": (1, 0.4), "arp": (1, 0.3), "bass": (1, 0), "drums": (1, 0), "snare": (1, 0.45),
                  "lead": (1, 0.45)}, reverb=(2.2, 5000), width=1.3), "synthwave"


def cinematic(rng, L):
    s = Song(rng, rng.uniform(85, 105), L, _key(rng, 45, 52), rng.choice(["minor", "harmonic", "phrygian"]))
    prog = s.prog([[0, 0, 5, 4], [0, 5, 3, 4], [0, 1, 0, 5], [0, 3, 5, 6]])
    s.add("fx", impact(rng), 0, 0.8)
    s.add("drone", lp(supersaw(hz(s.note(0, -1)), L + 2, rng, 5, 0.06), 500) * adsr(len(T(L + 2)), 1.0, 0.1, 1, 1.0),
          0, 0.35)
    for b in range(s.bars):
        c = prog[b % 4]
        for st in range(16):  # string ostinato 16ths
            n = s.note(c + (0 if st % 4 != 2 else 2), 0)
            x = lp(supersaw(hz(n), s.beat / 4 * 0.9, rng, 3, 0.1), 1800) * adsr(len(T(s.beat / 4 * 0.9)), 0.005, 0.04, 0.6, 0.02)
            s.add("ostinato", x, s.at(b, st), 0.2 * (1.3 if st % 4 == 0 else 1), 0.25 if st % 2 else -0.25)
        for st in s.prog([[0, 6, 10], [0, 3, 8, 11], [0, 8, 10, 14]]):
            s.add("perc", tom(rng, rng.choice([70, 90, 110])), s.at(b, st), 0.55)
        s.add("pad", pad([hz(n) for n in s.chord(c, 3)], s.bar, rng, 1400, 0.5), s.at(b, 0), 0.2)
    if L > 6:
        s.add("fx", riser(rng, 3.0), max(s.bar * 2 - 3.0, 0), 0.22)
        s.add("fx", impact(rng), s.bar * 2, 0.6)
    return s.mix({"fx": (1, 0.3), "drone": (1, 0.3), "ostinato": (1, 0.3), "perc": (1, 0.25), "pad": (1, 0.6)},
                 reverb=(2.8, 3000), width=1.3), "cinematic"


def piano_solo(rng, L):
    s = Song(rng, rng.uniform(64, 80), L, _key(rng, 52, 62), rng.choice(["minor", "major", "dorian"]))
    prog = s.prog([[0, 5, 3, 4], [5, 3, 0, 4], [0, 4, 5, 3], [0, 2, 5, 4]])
    style = rng.integers(3)
    for b in range(s.bars):
        c = prog[b % 4]
        ch = s.chord(c, 3)
        s.add("left", piano(hz(s.note(c, -1)), s.bar * 1.2, 0.6), s.at(b, 0), 0.4, -0.3)
        if style == 0:  # broken chords
            for i, st in enumerate((2, 4, 6, 8, 10, 12, 14)):
                s.add("left", piano(hz(ch[i % 3]), s.beat * 2, 0.5), s.at(b, st), 0.22, -0.2)
        elif style == 1:  # block chords
            for n in ch:
                s.add("left", piano(hz(n), s.bar, 0.5), s.at(b, 0), 0.22, -0.2)
                s.add("left", piano(hz(n), s.bar / 2, 0.5), s.at(b, 8), 0.15, -0.2)
        else:
            for st in (0, 4, 8, 12):
                s.add("left", piano(hz(ch[(st // 4) % 3]), s.beat * 1.5, 0.5), s.at(b, st), 0.22, -0.2)
        s.add("pad", pad([hz(n) for n in ch], s.bar * 1.05, rng, 900, 0.8), s.at(b, 0), 0.08)
    s.melody(prog, lambda f, d: piano(f, d, 0.8), "right", 1, 0.32, 0.34, 0.15, 1.8)
    return s.mix({"left": (1, 0.5), "right": (1, 0.55), "pad": (1, 0.5)}, reverb=(2.5, 4000)), "solo piano"


def pop_upbeat(rng, L):
    s = Song(rng, rng.uniform(108, 124), L, _key(rng, 55, 64), rng.choice(["major", "major", "mixolydian"]))
    prog = s.prog([[0, 4, 5, 3], [0, 3, 4, 4], [5, 3, 0, 4], [0, 5, 3, 4]])
    for b in range(s.bars):
        c = prog[b % 4]
        for st in range(0, 16, 2):
            for i, n in enumerate(s.chord(c, 3, 0)):
                s.add("keys", piano(hz(n), s.beat * 0.6, 1.1), s.at(b, st) + i * 0.004, 0.18 * (1.2 if st % 4 == 0 else 0.8), -0.2)
        for st in (0, 4, 8, 12) if rng.random() < 0.6 else (0, 6, 8):
            s.add("drums", kick(rng, 0.9, 9), s.at(b, st), 0.65)
        for st in (4, 12):
            s.add("drums", clap(rng), s.at(b, st), 0.5)
        for st in range(0, 16, 2):
            s.add("hats", hat(rng), s.at(b, st + 1), 0.28, 0.3)
        for st in (0, 6, 8, 14):
            s.add("bass", sub(hz(s.note(c, -2)), s.beat * 0.8, decay=2.5, drive=1.3), s.at(b, st), 0.5)
    s.melody(prog, rng.choice([bell, lambda f, d: pluck(f, d, 1.6), marimba]), "lead", 1, 0.45, 0.25, 0.25, 1.2)
    return s.mix({"keys": (1, 0.25), "drums": (1, 0.03), "hats": (1, 0), "bass": (1, 0), "lead": (1, 0.4)},
                 reverb=(1.4, 6000)), "upbeat pop"


STYLES = {"lofi": lofi, "trap": trap, "phonk": phonk, "afro_house": afro_house, "amapiano": amapiano,
          "deep_house": deep_house, "tropical": tropical, "synthwave": synthwave, "cinematic": cinematic,
          "piano": piano_solo, "pop": pop_upbeat}

# topic -> styles that fit it (first ones a bit more likely). Words are Turkish + English (the caption has both).
TOPICS = [
    ("sad", ["öldü", "hayatını kaybet", "yaşamını yitir", "cenaze", "yas ", "taziye", "vefat", " died", "death",
             "funeral", "mourning", "killed", "lost his life", "lost her life", "passed away"],
     ["piano", "cinematic", "lofi"]),
    ("alert", ["uyarı", "fırtına", "sel ", "yangın", "deprem", "kaza", "polis", "tutuklan", "gözaltı", "acil",
               "warning", "storm", "flood", "fire", "earthquake", "accident", "crash", "police", "arrest",
               "emergency", "alert", "court", "mahkeme", "outage", "kesinti"],
     ["cinematic", "trap", "synthwave"]),
    ("sport", ["maç", "lig", "futbol", "spor", "şampiyon", "gol", "turnuva", "basketbol", "match", "league",
               "football", "sport", "champion", "goal", "tournament", "athlete", "marathon", "maraton"],
     ["phonk", "trap", "afro_house", "pop"]),
    ("fun", ["festival", "konser", "etkinlik", "turizm", "tatil", "otel", "plaj", "sahil", "bayram", "yılbaşı",
             "noel", "kutlama", "sergi", "concert", "event", "tourism", "tourist", "holiday", "hotel", "beach",
             "celebrat", "christmas", "new year", "exhibition", "music", "culture", "kültür", "sanat", "art"],
     ["tropical", "afro_house", "amapiano", "pop", "deep_house"]),
    ("money", ["fiyat", "zam", "ücret", "döviz", "sterlin", "euro", "dolar", "ekonomi", "bütçe", "vergi", "yatırım",
               "banka", "kredi", "enflasyon", "konut", "emlak", "price", "wage", "salary", "currency", "sterling",
               "economy", "budget", "tax", "investment", "bank", "loan", "inflation", "housing", "property"],
     ["deep_house", "pop", "synthwave", "lofi", "amapiano"]),
    ("tech", ["havaliman", "ercan", "uçuş", "feribot", "liman", "trafik", "yol ", "elektrik", "internet",
              "teknoloji", "airport", "flight", "ferry", "port", "traffic", "road", "electric", "technology",
              "digital", "dijital", "energy", "enerji"],
     ["synthwave", "deep_house", "pop", "lofi"]),
    ("politics", ["bakan", "başbakan", "cumhurbaşkan", "meclis", "hükümet", "seçim", "parti", "minister",
                  "president", "parliament", "government", "election", "party", "talks", "görüşme"],
     ["cinematic", "lofi", "deep_house", "synthwave"]),
    ("people", ["öğrenci", "üniversite", "okul", "sağlık", "hastane", "doktor", "çocuk", "student", "university",
                "school", "health", "hospital", "doctor", "children", "community", "volunteer", "gönüllü"],
     ["lofi", "pop", "amapiano", "piano"]),
]
DEFAULT = ["lofi", "deep_house", "afro_house", "amapiano", "pop", "synthwave", "tropical", "phonk", "trap"]


def _low(s):
    return (s or "").replace("İ", "i").replace("I", "ı").lower()


def topic_of(text):
    t = _low(re.sub(r"<[^>]+>", " ", text or "")) + " "
    best, score = None, 0
    for name, words, _ in TOPICS:
        n = sum(t.count(w) for w in words)
        if n > score:
            best, score = name, n
    return best


def pick_style(text, rng, recent):
    topic = topic_of(text)
    cands = next((st for n, _, st in TOPICS if n == topic), DEFAULT)
    if topic and len(cands) < 5:  # a little variety outside the topic too, but less likely
        cands = cands + [s for s in DEFAULT if s not in cands][:2]
    avoid = set((recent or [])[-5:])
    fresh = [c for c in cands if c not in avoid] or [c for c in DEFAULT if c not in avoid] or cands
    w = np.array([1.0 / (1 + 0.35 * i) for i in range(len(fresh))])
    return topic or "general", fresh[rng.choice(len(fresh), p=w / w.sum())]


# ------------------------------------------------------------------ track library (real, licence-safe music files)
# Put MP3/WAV/M4A files into music/<mood>/ in the repo (e.g. from the YouTube Audio Library, or your own
# AI-made tracks with commercial rights). When a mood folder has files, a random part of a track is used;
# otherwise the music is synthesized as above.
LIBRARY = Path(__file__).resolve().parent.parent / "music"
MOODS = {"sad": ["sad", "calm"], "alert": ["serious"], "sport": ["energetic"], "fun": ["happy", "energetic"],
         "money": ["calm", "happy", "energetic"], "tech": ["energetic", "calm", "happy"],
         "politics": ["serious", "calm"], "people": ["calm", "happy"], None: ["happy", "calm", "energetic"]}
AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}


def _library_track(text, rng, recent):
    topic = topic_of(text)
    def collect(moods):
        return [f for m in moods if (LIBRARY / m).is_dir()
                for f in sorted((LIBRARY / m).iterdir()) if f.suffix.lower() in AUDIO]
    files = collect(MOODS.get(topic, MOODS[None]))
    if not files:  # no folder for this mood: use every track in the library (e.g. only music/calm exists)
        files = collect(sorted(p.name for p in LIBRARY.iterdir() if p.is_dir()) if LIBRARY.is_dir() else [])
    if not files:
        return None
    avoid = set((recent or [])[-max(1, min(15, len(files) // 2)):])
    fresh = [f for f in files if f"{f.parent.name}/{f.name}" not in avoid] or files
    return topic or "general", fresh[rng.integers(len(fresh))]


def _duration(path):
    import subprocess
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def _from_library(name, seconds, folder, text, recent, rng):
    import subprocess
    pick = _library_track(text, rng, recent)
    if not pick:
        return None
    topic, f = pick
    dur = _duration(f)
    # skip the intro, start somewhere in the first two thirds so the same track sounds different each time
    start = 0.0 if dur < seconds + 10 else float(rng.uniform(min(8, dur * 0.1), max(dur * 0.66 - seconds, 8.5)))
    path = Path(folder) / f"{name}_music.wav"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{start:.2f}", "-i", str(f), "-t", str(seconds + 1),
                    "-ac", "2", "-ar", str(SR), str(path)], check=True)
    if recent is not None:
        recent.append(f"{f.parent.name}/{f.name}")
        del recent[:-30]
    return path, f"{f.parent.name}/{f.name} from {start:.0f}s (topic {topic})"


def make(name, seconds, folder, text="", recent=None):
    """Write a WAV of `seconds` length for story `name` into `folder`; returns (path, label).
    text = the story text (picks the mood/style); recent = what was used lately (updated in place)."""
    h = int(hashlib.md5(f"{name}|{text}".encode()).hexdigest(), 16)
    rng = np.random.default_rng(h % 2 ** 63)
    try:
        got = _from_library(name, seconds, folder, text, recent, rng)
        if got:
            return got
    except Exception:  # a broken file -> fall back to synthesized music
        pass
    topic, style = pick_style(text, rng, recent)
    x, label = STYLES[style](rng, seconds + 1)
    if recent is not None:
        recent.append(style)
        del recent[:-12]
    path = Path(folder) / f"{name}_music.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    return path, f"{label} (topic {topic})"
