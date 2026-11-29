"""Procedural natural-sounds renderer — the numpy half of generation.

ffmpeg's noise colors cover the three plain sounds (white, pink, brown
noise). Everything with a character of its own is synthesized here, the
way sound designers build them: a noise BED for the body of the sound,
EVENTS for the things you actually notice (drops, waves, bubbles,
chirps, thunder), and TONES for anything that keeps a steady pitch.

  fan           air with less sub-bass than brown noise, a soft blade
                flutter, a quiet motor hum and a slow oscillating sweep
  ocean         individual waves, 7-13 s apart and uneven: each builds,
                brightens, crashes into foam and fizzes back out
  rain          a soft patter, audible near drops (ticks and ringing
                plinks), drips from a few spots off the roof, and a
                shower that comes and goes
  thunderstorm  heavier rain plus rolling thunder, sometimes distant,
                sometimes a close crack with a deep roll after it
  wind          gusts with real dynamics: quiet lulls, loud peaks that
                brighten, a whistle that rises with the gust, leaves at
                the peaks
  crickets      a few individuals, each with its own steady chirp
                rhythm, pitch and place, over a faint distant chorus
  campfire      warm rumble, crackle, pops and the odd hiss of sap
  stream        hundreds of tiny rising-pitch bubbles a second over a
                light wash: what makes water sound like water

How a file is built (kept deliberately scipy-free):

* The file is made of 30 s HOPS. Each layer is rendered so the joins
  can't be heard:
    - the BED is block-local noise (frequency-domain shaped: random
      phases against a magnitude envelope, then irfft), rendered a
      little longer than the hop and joined with an equal-power
      crossfade; noise-on-noise crossfades are inaudible;
    - EVENTS are owned by the hop their start falls in and may ring on
      past its end: the spill carries into the next hop, so a wave or
      a thunder roll is never cut at a join;
    - TONES and slow modulations (gusts, rain coming and going, a
      cricket's rhythm) are functions of the absolute time, so they run
      on unbroken across hops.
* Everything is seeded from ``(sound, NATURAL_VERSION, hop)`` or the
  sound alone: the output for a given version is deterministic.
* ``LEVELS`` sets each sound to the same loudness, so switching sounds
  changes the sound, not the volume.
* Output is streamed to a 16-bit WAV hop by hop — an hour of audio never
  lives in memory — then encoded to OGG by the caller (ffmpeg).

numpy is imported lazily inside the render path (core import-budget
rule); everything here is pure CPU and fully offline.
"""

from __future__ import annotations

import logging
import math
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

NATURAL_VERSION = 2

SAMPLE_RATE = 44100
_HOP_SEC = 30.0
_XFADE_SEC = 0.25
# The longest an event may ring on past the hop it started in.
_TAIL_SEC = 16.0
_CEILING = 0.98

# key → (title, filename stem, seed). Titles follow the catalog rules.
NATURAL_SOUNDS: dict[str, tuple[str, str, int]] = {
    "fan": ("Soft fan", "soft-fan", 107),
    "ocean": ("Ocean", "ocean", 108),
    "rain": ("Rain", "rain", 101),
    "thunderstorm": ("Thunderstorm", "thunderstorm", 102),
    "wind": ("Wind", "wind", 103),
    "crickets": ("Crickets", "crickets", 104),
    "campfire": ("Campfire", "campfire", 105),
    "stream": ("Stream", "stream", 106),
}

# Output gain per sound, measured so every sound plays at about the same
# loudness (-22 LUFS integrated over two minutes of mono, the level the
# plain noises in sounds.py are set to). Re-measure with ``loudness_report`` after
# changing a recipe.
LEVELS: dict[str, float] = {
    "fan": 0.923,
    "ocean": 1.047,
    "rain": 1.862,
    "thunderstorm": 1.303,
    "wind": 1.445,
    "crickets": 3.199,
    "campfire": 1.641,
    "stream": 2.213,
}


# ─── building blocks ─────────────────────────────────────────────────────

@dataclass
class _Hop:
    """What a renderer gets for one hop."""
    rng: Any            # numpy Generator, exclusive to this hop
    seed: int           # the sound's own seed (for hop-independent state)
    index: int          # hop number
    n: int              # hop length, samples
    nf: int             # crossfade length, samples (the bed is n + nf)
    nt: int             # event tail, samples (events are n + nt)
    ch: int             # 1 or 2
    t0: float           # absolute start of the hop, seconds

    def times(self, length: int) -> Any:
        """Absolute times (s) of this hop's first ``length`` samples."""
        import numpy as np
        return self.t0 + np.arange(length, dtype=np.float64) / SAMPLE_RATE

    def bed(self) -> Any:
        import numpy as np
        return np.zeros((self.ch, self.n + self.nf))

    def events(self) -> Any:
        import numpy as np
        return np.zeros((self.ch, self.n + self.nt))


def _shaped(rng: Any, n: int, shape: Callable[[Any], Any]) -> Any:
    """``n`` samples of noise whose magnitude spectrum follows
    ``shape(freqs_hz)`` (arbitrary scale), unit-RMS normalized."""
    import numpy as np

    freqs = np.fft.rfftfreq(n, d=1.0 / SAMPLE_RATE)
    mags = shape(np.maximum(freqs, 1.0)).astype(np.float64)
    mags[0] = 0.0                                   # no DC
    phases = rng.uniform(0.0, 2.0 * np.pi, len(mags))
    x = np.fft.irfft(mags * np.exp(1j * phases), n)
    rms = float(np.sqrt(np.mean(x * x))) or 1.0
    return x / rms


def _noise(h: _Hop, shape: Callable[[Any], Any], n: int | None = None) -> Any:
    """Independent shaped noise per channel: (ch, n)."""
    import numpy as np
    n = h.n + h.nf if n is None else n
    return np.stack([_shaped(h.rng, n, shape) for _ in range(h.ch)])


def _band(f: Any, lo: float, hi: float, tilt: float = 0.0) -> Any:
    """Smooth log-domain band from ``lo``..``hi`` Hz with an optional
    power-law tilt (f^tilt) inside the band."""
    import numpy as np

    center = math.sqrt(lo * hi)
    width = math.log(hi / lo) / 2.0
    envelope = np.exp(-((np.log(f / center)) ** 2) / (2.0 * (width * 0.6) ** 2))
    return envelope * (f / center) ** tilt


def _lfo(seed: int, tag: int, times: Any, cutoff_hz: float) -> Any:
    """A smooth, never-repeating modulation in -1..1 as a function of
    ABSOLUTE time: a sum of slow sines with incommensurate rates, fixed
    by ``(seed, tag)``. Continuous across hops by construction."""
    import numpy as np

    r = np.random.default_rng((seed, 9000 + tag))
    k = 7
    freqs = cutoff_hz * r.uniform(0.12, 1.0, k)
    phases = r.uniform(0.0, 2.0 * np.pi, k)
    amps = r.uniform(0.5, 1.0, k)
    t = np.asarray(times, dtype=np.float64)
    # Evaluate at 50 Hz and interpolate: an LFO has nothing above that.
    if t.ndim == 1 and len(t) > 4096:
        coarse = np.arange(t[0], t[-1] + 0.04, 0.02)
        y = (amps[:, None] * np.sin(2 * np.pi * freqs[:, None] * coarse + phases[:, None])).sum(0)
        y = np.interp(t, coarse, y)
    else:
        y = (amps[:, None] * np.sin(2 * np.pi * freqs[:, None] * t[None] + phases[:, None])).sum(0) \
            if t.ndim == 1 else sum(a * np.sin(2 * np.pi * f * t + p) for a, f, p in zip(amps, freqs, phases))
    return np.clip(y / (0.55 * amps.sum()), -1.0, 1.0)


def _local_lfo(rng: Any, n: int, cutoff_hz: float) -> Any:
    """A block-local smooth modulation in -1..1 (fast wobbles that need
    no continuity: they live inside the crossfaded bed)."""
    import numpy as np

    rate = max(cutoff_hz * 20.0, 20.0)
    m = max(int(n / SAMPLE_RATE * rate), 16)
    freqs = np.fft.rfftfreq(m, d=1.0 / rate)
    mags = np.exp(-np.maximum(freqs, 1e-3) / cutoff_hz)
    mags[0] = 0.0
    curve = np.fft.irfft(mags * np.exp(1j * rng.uniform(0, 2 * np.pi, len(mags))), m)
    curve /= max(float(np.max(np.abs(curve))), 1e-9)
    return np.interp(np.linspace(0.0, m - 1.0, n), np.arange(m, dtype=np.float64), curve)


def _put(buf: Any, start: int, sig: Any, pan: float = 0.0) -> None:
    """Add a mono ``sig`` into ``buf`` (ch, L) at ``start``, panned
    -1 (left) .. 1 (right) with equal power. Mono takes it whole."""
    end = min(start + len(sig), buf.shape[1])
    if end <= start or start < 0:
        return
    s = sig[: end - start]
    if buf.shape[0] == 1:
        buf[0, start:end] += s
        return
    a = (max(-1.0, min(1.0, pan)) + 1.0) * math.pi / 4.0
    buf[0, start:end] += s * (math.cos(a) * math.sqrt(2.0))
    buf[1, start:end] += s * (math.sin(a) * math.sqrt(2.0))


def _scatter(rng: Any, n: int, rate: float, lo: float, hi: float,
             density: Any = None) -> Any:
    """An impulse train: ~``rate`` impulses a second of random height,
    thinned by ``density`` (0..1 per sample) when given."""
    import numpy as np

    x = np.zeros(n)
    count = int(rng.poisson(rate * n / SAMPLE_RATE))
    if count == 0:
        return x
    idx = rng.integers(0, n, count)
    amps = rng.uniform(lo, hi, count)
    if density is not None:
        keep = rng.random(count) < density[idx]
        idx, amps = idx[keep], amps[keep]
    np.add.at(x, idx, amps)
    return x


def _convolve(x: Any, kernel: Any) -> Any:
    """``x`` convolved with a short ``kernel``, same length as ``x``."""
    import numpy as np

    size = len(x) + len(kernel) - 1
    nfft = 1 << (size - 1).bit_length()
    y = np.fft.irfft(np.fft.rfft(x, nfft) * np.fft.rfft(kernel, nfft), nfft)
    return y[: len(x)]


def _decay(n: int, tau_samples: float) -> Any:
    import numpy as np
    return np.exp(-np.arange(n, dtype=np.float64) / max(tau_samples, 1.0))


def _tick(rng: Any, ms: float, sharpness: float = 6.0) -> Any:
    """A short bright click: differentiated decaying noise, peak 1."""
    import numpy as np

    n = max(int(ms * SAMPLE_RATE / 1000.0), 8)
    x = np.diff(rng.standard_normal(n) * np.exp(-np.linspace(0, sharpness, n)), prepend=0.0)
    return x / (np.max(np.abs(x)) + 1e-9)


def _plink(f0: float, tau_s: float, rise: float = 0.0, click: float = 0.0,
           rng: Any = None) -> Any:
    """A ringing drop or bubble: a decaying sine whose pitch rises by
    ``rise`` (fraction) over its life, with an optional click on top.
    Peak about 1."""
    import numpy as np

    n = int(min(tau_s * 5.0, 0.25) * SAMPLE_RATE) + 16
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    freq = f0 * (1.0 + rise * t / max(tau_s * 5.0, 1e-3))
    phase = 2.0 * np.pi * np.cumsum(freq) / SAMPLE_RATE
    attack = np.minimum(t / 0.0008, 1.0)
    x = np.sin(phase) * np.exp(-t / tau_s) * attack
    if click and rng is not None:
        c = _tick(rng, 2.0)
        x[: len(c)] += c * click
    return x / (np.max(np.abs(x)) + 1e-9)


# ─── the sounds ──────────────────────────────────────────────────────────
#
# Each renderer takes a _Hop and returns (bed, events, tones): bed is
# (ch, n + nf), events (ch, n + nt), tones (ch, n); any may be None.

def _fan(h: _Hop):
    import numpy as np

    nb = h.n + h.nf
    t = h.times(nb)
    air = _noise(h, lambda f: _band(f, 90.0, 3000.0, tilt=-0.45))
    upper = _noise(h, lambda f: _band(f, 600.0, 4000.0, tilt=-0.2))
    # Blade flutter: ~14 Hz, felt more than heard, only in the upper band.
    flutter = 1.0 + 0.35 * np.sin(2 * np.pi * 14.3 * t)
    # The head oscillates slowly: when it faces you it's a bit louder and
    # brighter, and in stereo it sweeps across.
    sweep = np.sin(2 * np.pi * t / 26.0)
    facing = 0.5 + 0.5 * sweep
    bed = air * 0.085 * (0.92 + 0.08 * facing) + upper * 0.03 * flutter * (0.6 + 0.4 * facing)
    if h.ch == 2:
        bed[0] *= 1.0 - 0.18 * sweep
        bed[1] *= 1.0 + 0.18 * sweep

    tt = h.times(h.n)
    wob = 1.0 + 0.15 * _lfo(h.seed, 1, tt, 0.05)
    hum = (0.0045 * np.sin(2 * np.pi * 118.0 * tt)
           + 0.0025 * np.sin(2 * np.pi * 236.0 * tt + 0.7)
           + 0.0012 * np.sin(2 * np.pi * 354.5 * tt + 1.9)) * wob
    tones = np.tile(hum, (h.ch, 1))
    return bed, None, tones


def _ocean(h: _Hop):
    import numpy as np

    nb = h.n + h.nf
    t = h.times(nb)
    surf = _noise(h, lambda f: _band(f, 60.0, 700.0, tilt=-0.6))
    hiss = _noise(h, lambda f: _band(f, 2000.0, 8000.0))
    swell = 0.8 + 0.2 * _lfo(h.seed, 1, t, 0.05)
    bed = surf * 0.05 * swell + hiss * 0.005

    ev = h.events()
    # About one wave every 8 s, never on the beat: the next one builds
    # while the last one is still draining back.
    period = 8.0
    first = int(math.floor(h.t0 / period)) - 1
    last = int(math.ceil((h.t0 + h.n / SAMPLE_RATE) / period)) + 1
    for k in range(first, last + 1):
        if k < 0:
            continue
        r = np.random.default_rng((h.seed, NATURAL_VERSION, 1, k))
        start_t = k * period + r.uniform(-2.0, 2.0)
        start = int(round((start_t - h.t0) * SAMPLE_RATE))
        lull = r.random() < 0.06                        # a pause now and then
        owned = 0 <= start < h.n or (h.index == 0 and start < 0)
        if not owned or lull:
            continue
        big = r.random() < 0.12
        amp = 1.25 if big else r.uniform(0.5, 1.0)
        wave = _wave(r, r.uniform(8.0, 13.0), amp)
        if start < 0:                                   # the file opens mid-wave
            wave, start = wave[-start:], 0
        _put(ev, start, wave, pan=r.uniform(-0.55, 0.55))
    return bed, ev, None


def _wave(r: Any, dur: float, amp: float) -> Any:
    """One wave: it builds, brightens, crashes into foam, fizzes out."""
    import numpy as np

    n = int(dur * SAMPLE_RATE)
    u = np.arange(n, dtype=np.float64) / n
    p = r.uniform(0.42, 0.58)                       # where it breaks
    rise = np.sin(np.minimum(u / p, 1.0) * np.pi / 2.0) ** 2
    fall = np.where(u < p, 1.0, np.exp(-(u - p) / 0.16))
    env = rise * fall

    body = _shaped(r, n, lambda f: _band(f, 70.0, 1200.0, tilt=-0.5))
    bright = _shaped(r, n, lambda f: _band(f, 800.0, 6000.0, tilt=-0.2))
    out = body * 0.11 * env + bright * 0.05 * env ** 2.5

    crash_at = int(p * n)
    foam_n = n - crash_at
    foam = _shaped(r, foam_n, lambda f: _band(f, 400.0, 9000.0, tilt=-0.1))
    tf = np.arange(foam_n, dtype=np.float64) / SAMPLE_RATE
    foam_env = np.minimum(tf / 0.12, 1.0) * np.exp(-tf / r.uniform(1.0, 1.8))
    out[crash_at:] += foam * 0.10 * foam_env

    # The retreat: a fizz of tiny pops thinning out as the water drains.
    fizz_env = np.exp(-tf / r.uniform(2.0, 3.5)) * np.minimum(tf / 0.6, 1.0)
    pops = _scatter(r, foam_n, 1400.0, 0.2, 1.0, density=fizz_env)
    fizz = _convolve(pops, _tick(r, 1.5, 8.0))
    out[crash_at:] += fizz * 0.022

    fade = min(int(0.3 * SAMPLE_RATE), n // 4)
    out[:fade] *= np.linspace(0.0, 1.0, fade)
    out[-fade:] *= np.linspace(1.0, 0.0, fade)
    return out * amp


def _rain(h: _Hop, heavy: float = 1.0):
    import numpy as np

    nb = h.n + h.nf
    t = h.times(nb)
    # The shower comes and goes (absolute time, so it never jumps).
    inten = 0.72 + 0.28 * _lfo(h.seed, 1, t, 0.025)
    bed = _noise(h, lambda f: _band(f, 500.0, 9000.0, tilt=-0.3)) * 0.04 * heavy * inten
    for c in range(h.ch):
        patter = _scatter(h.rng, nb, 900.0 * heavy, 0.15, 1.0, density=inten)
        bed[c] += _convolve(patter, _tick(h.rng, 3.0)) * 0.018 * heavy
        # A duller layer: drops landing on soft things.
        thud = _scatter(h.rng, nb, 120.0 * heavy, 0.2, 1.0, density=inten)
        soft = _shaped(h.rng, 400, lambda f: _band(f, 150.0, 900.0)) * _decay(400, 80.0)
        bed[c] += _convolve(thud, soft / (np.max(np.abs(soft)) + 1e-9)) * 0.02 * heavy

    ev = h.events()
    # Near drops you can pick out: clicks and ringing plinks.
    for _ in range(int(h.rng.poisson(7.0 * heavy * h.n / SAMPLE_RATE))):
        start = int(h.rng.integers(0, h.n))
        if h.rng.random() < 0.55:
            sig = _tick(h.rng, h.rng.uniform(2.0, 6.0)) * h.rng.uniform(0.05, 0.14)
        else:
            sig = _plink(h.rng.uniform(1800.0, 4500.0), h.rng.uniform(0.006, 0.018),
                         rise=0.25, click=0.4, rng=h.rng) * h.rng.uniform(0.025, 0.07)
        _put(ev, start, sig, pan=h.rng.uniform(-0.9, 0.9))

    # Drips off the roof: a few spots, each with its own pitch and slow
    # rhythm, that start and stop as the shower changes.
    spots = np.random.default_rng((h.seed, 2))
    for s in range(3):
        period = spots.uniform(1.1, 3.2)
        pitch = spots.uniform(850.0, 1700.0)
        pan = spots.uniform(-0.8, 0.8)
        level = spots.uniform(0.04, 0.08)
        phase = spots.uniform(0.0, period)
        k0 = int(math.ceil((h.t0 - phase) / period))
        k1 = int(math.floor((h.t0 + h.n / SAMPLE_RATE - phase) / period))
        for k in range(max(k0, 0), k1 + 1):
            r = np.random.default_rng((h.seed, 3, s, k))
            at = phase + k * period + r.uniform(-0.06, 0.06) * period
            if _lfo(h.seed, 10 + s, np.array([at]), 0.02)[0] < -0.1:
                continue                               # this spot is dry for now
            start = int(round((at - h.t0) * SAMPLE_RATE))
            if not 0 <= start < h.n:
                continue
            sig = _plink(pitch * r.uniform(0.96, 1.04), r.uniform(0.03, 0.05),
                         rise=0.15, click=0.3, rng=r)
            _put(ev, start, sig * level * r.uniform(0.8, 1.0), pan=pan)
    return bed, ev, None


def _thunderstorm(h: _Hop):
    import numpy as np

    bed, ev, _ = _rain(h, heavy=1.5)
    for _ in range(int(h.rng.poisson(0.9))):
        start = int(h.rng.integers(0, h.n))
        close = h.rng.random() < 0.3
        _put(ev, start, _thunder(h.rng, close), pan=h.rng.uniform(-0.7, 0.7))
    return bed, ev, None


def _thunder(r: Any, close: bool) -> Any:
    """A roll of thunder: several overlapping rumbles, lumpy, low. A
    close one starts with a crack."""
    import numpy as np

    dur = r.uniform(6.0, 12.0) if close else r.uniform(5.0, 11.0)
    n = int(dur * SAMPLE_RATE)
    hi = 400.0 if close else 180.0
    rumble = _shaped(r, n, lambda f: _band(f, 25.0, hi, tilt=-0.6))
    tt = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    env = np.zeros(n)
    for _ in range(int(r.integers(3, 7))):
        at = r.uniform(0.0, 0.55 * dur) if not close else r.uniform(0.0, 0.4 * dur)
        attack = r.uniform(0.08, 0.4)
        tau = r.uniform(0.8, 2.6)
        x = tt - at
        bump = np.where(x < 0, 0.0, np.minimum(x / attack, 1.0) * np.exp(-np.maximum(x, 0) / tau))
        env += bump * r.uniform(0.4, 1.0)
    env /= max(float(np.max(env)), 1e-9)
    lumpy = 0.65 + 0.35 * _local_lfo(r, n, 3.0)
    # Kept well short of startling: a close roll sits ~10 dB over the rain.
    out = rumble * env * lumpy * (r.uniform(0.17, 0.24) if close else r.uniform(0.09, 0.17))
    if close:
        cn = int(0.35 * SAMPLE_RATE)
        crack = _shaped(r, cn, lambda f: _band(f, 300.0, 7000.0, tilt=-0.2))
        crack *= _decay(cn, 0.06 * SAMPLE_RATE) * np.minimum(np.arange(cn) / 40.0, 1.0)
        out[:cn] += crack * 0.16
    fade = int(0.4 * SAMPLE_RATE)
    out[-fade:] *= np.linspace(1.0, 0.0, fade)
    return out


def _wind(h: _Hop):
    import numpy as np

    nb = h.n + h.nf
    t = h.times(nb)
    bed = h.bed()
    for c in range(h.ch):
        # A gust reaches one ear a moment before the other.
        g = (0.5 + 0.5 * _lfo(h.seed, 1, t - 0.8 * c, 0.07)) ** 1.6
        low = _shaped(h.rng, nb, lambda f: _band(f, 40.0, 500.0, tilt=-0.6))
        high = _shaped(h.rng, nb, lambda f: _band(f, 400.0, 3000.0, tilt=-0.3))
        level = 0.15 + 0.85 * g
        x = low * 0.12 * level + high * 0.05 * level * g

        # The whistle: narrowband noise whose pitch rides the gust.
        for f0, amt in ((620.0, 0.05), (950.0, 0.025)):
            i = _shaped(h.rng, nb, lambda f: np.exp(-f / 14.0))
            q = _shaped(h.rng, nb, lambda f: np.exp(-f / 14.0))
            freq = f0 * (0.82 + 0.4 * g)
            phase = 2 * np.pi * np.cumsum(freq) / SAMPLE_RATE
            x += (i * np.cos(phase) - q * np.sin(phase)) * amt * np.clip(g - 0.3, 0, 1) ** 1.5

        # Leaves at the peaks.
        rustle = _scatter(h.rng, nb, 500.0, 0.2, 1.0, density=np.clip((g - 0.5) * 2.5, 0, 1))
        x += _convolve(rustle, _tick(h.rng, 2.5, 7.0)) * 0.025
        bed[c] = x
    return bed, None, None


def _crickets(h: _Hop):
    import numpy as np

    nb = h.n + h.nf
    t = h.times(nb)
    night = _noise(h, lambda f: _band(f, 60.0, 500.0, tilt=-0.5)) * 0.025
    chorus = _noise(h, lambda f: _band(f, 3900.0, 4900.0))
    pulse = 0.55 + 0.45 * np.sin(2 * np.pi * 21.0 * t)
    swell = 0.6 + 0.4 * _lfo(h.seed, 1, t, 0.03)
    bed = night + chorus * 0.01 * pulse * swell

    ev = h.events()
    who = np.random.default_rng((h.seed, 2))
    for i in range(5):
        near = i < 2
        carrier = who.uniform(3900.0, 5100.0)
        period = who.uniform(0.55, 1.3)
        pulses = int(who.integers(2, 5))
        pulse_len = who.uniform(0.018, 0.028)
        gap = who.uniform(0.035, 0.05)
        level = who.uniform(0.04, 0.06) if near else who.uniform(0.012, 0.025)
        pan = who.uniform(-0.9, 0.9)
        phase = who.uniform(0.0, period)
        pn = int(pulse_len * SAMPLE_RATE)
        tp = np.arange(pn) / SAMPLE_RATE
        one = (np.sin(2 * np.pi * carrier * tp) + 0.2 * np.sin(4 * np.pi * carrier * tp)) * np.hanning(pn)
        chirp = np.zeros(int((pulses * gap + pulse_len) * SAMPLE_RATE) + 1)
        for p in range(pulses):
            s = int(p * gap * SAMPLE_RATE)
            chirp[s:s + pn] += one
        k0 = int(math.ceil((h.t0 - phase) / period))
        k1 = int(math.floor((h.t0 + h.n / SAMPLE_RATE - phase) / period))
        for k in range(max(k0, 0), k1 + 1):
            at = phase + k * period
            r = np.random.default_rng((h.seed, 3, i, k))
            at += r.uniform(-0.03, 0.03) * period
            # Each cricket rests now and then.
            if _lfo(h.seed, 20 + i, np.array([at]), 0.015)[0] < -0.35:
                continue
            start = int(round((at - h.t0) * SAMPLE_RATE))
            if 0 <= start < h.n:
                _put(ev, start, chirp * level * r.uniform(0.85, 1.0), pan=pan)
    return bed, ev, None


def _campfire(h: _Hop):
    import numpy as np

    nb = h.n + h.nf
    warm = _noise(h, lambda f: _band(f, 30.0, 500.0, tilt=-1.0))
    hiss = _noise(h, lambda f: _band(f, 1000.0, 4000.0))
    bed = h.bed()
    for c in range(h.ch):
        breathing = 0.8 + 0.2 * _local_lfo(h.rng, nb, 0.3)
        bed[c] = warm[c] * 0.075 * breathing + hiss[c] * 0.012

    ev = h.events()
    # Crackle must stand PROUD of the bed (a gaussian bed's own peaks
    # reach ~4x RMS), or the fire reads as plain noise.
    for _ in range(int(h.rng.poisson(8.0 * h.n / SAMPLE_RATE))):
        tick = _tick(h.rng, h.rng.uniform(1.0, 5.0), 8.0) * h.rng.uniform(0.12, 0.3)
        _put(ev, int(h.rng.integers(0, h.n)), tick, pan=h.rng.uniform(-0.4, 0.4))
    # Crackle comes in little bursts too.
    for _ in range(int(h.rng.poisson(0.25 * h.n / SAMPLE_RATE))):
        start = int(h.rng.integers(0, h.n))
        pan = h.rng.uniform(-0.4, 0.4)
        for _ in range(int(h.rng.integers(4, 12))):
            start += int(h.rng.uniform(0.01, 0.07) * SAMPLE_RATE)
            tick = _tick(h.rng, h.rng.uniform(1.0, 3.0), 8.0) * h.rng.uniform(0.06, 0.16)
            _put(ev, start, tick, pan=pan)
    # Pops: rarer, fatter, unmistakably above the bed.
    for _ in range(int(h.rng.poisson(0.3 * h.n / SAMPLE_RATE))):
        length = int(h.rng.uniform(0.010, 0.030) * SAMPLE_RATE)
        pop = h.rng.standard_normal(length) * _decay(length, length / 5.0)
        pop *= h.rng.uniform(0.25, 0.45) / (np.max(np.abs(pop)) + 1e-9)
        _put(ev, int(h.rng.integers(0, h.n)), pop, pan=h.rng.uniform(-0.4, 0.4))
    # Now and then a hiss of sap.
    for _ in range(int(h.rng.poisson(0.04 * h.n / SAMPLE_RATE))):
        dur = h.rng.uniform(0.6, 2.0)
        sn = int(dur * SAMPLE_RATE)
        f0 = h.rng.uniform(2200.0, 3400.0)
        sap = _shaped(h.rng, sn, lambda f: _band(f, f0 * 0.85, f0 * 1.15))
        env = np.sin(np.linspace(0, np.pi, sn)) ** 2 * (0.7 + 0.3 * _local_lfo(h.rng, sn, 6.0))
        _put(ev, int(h.rng.integers(0, h.n)), sap * env * 0.02, pan=h.rng.uniform(-0.4, 0.4))
    return bed, ev, None


def _stream(h: _Hop):
    import numpy as np

    nb = h.n + h.nf
    t = h.times(nb)
    wash = _noise(h, lambda f: _band(f, 250.0, 3500.0, tilt=-0.2))
    flow = 0.85 + 0.15 * _lfo(h.seed, 1, t, 0.04)
    bed = wash * 0.03 * flow
    for c in range(h.ch):
        # Babbling: the bubbles come in clusters.
        gurgle = 0.25 + 0.75 * (0.5 + 0.5 * _local_lfo(h.rng, nb, 2.0)) ** 1.5
        count = int(h.rng.poisson(160.0 * nb / SAMPLE_RATE))
        starts = h.rng.integers(0, nb, count)
        keep = h.rng.random(count) < gurgle[starts]
        for start in starts[keep]:
            f0 = math.exp(h.rng.uniform(math.log(350.0), math.log(2600.0)))
            tau = h.rng.uniform(0.008, 0.022) * math.sqrt(800.0 / f0)
            amp = min(0.012 * math.exp(h.rng.exponential(0.8)), 0.08)
            sig = _plink(f0, tau, rise=h.rng.uniform(0.15, 0.6)) * amp
            end = min(start + len(sig), nb)
            bed[c, start:end] += sig[: end - start]
    return bed, None, None


_RENDERERS: dict[str, Callable[[_Hop], tuple]] = {
    "fan": _fan,
    "ocean": _ocean,
    "rain": _rain,
    "thunderstorm": _thunderstorm,
    "wind": _wind,
    "crickets": _crickets,
    "campfire": _campfire,
    "stream": _stream,
}


# ─── hop joiner + WAV streaming ──────────────────────────────────────────

def render_blocks(key: str, *, duration_sec: float, channels: int = 1):
    """Yield successive float64 (channels, samples) hops of ``key``,
    totalling ``duration_sec`` of audio, joined as the module docstring
    describes and set to the sound's level."""
    import numpy as np

    renderer = _RENDERERS[key]
    _, _, seed = NATURAL_SOUNDS[key]
    level = LEVELS[key]
    n = int(_HOP_SEC * SAMPLE_RATE)
    nf = int(_XFADE_SEC * SAMPLE_RATE)
    nt = int(_TAIL_SEC * SAMPLE_RATE)
    total = int(duration_sec * SAMPLE_RATE)

    fade_in = np.sqrt(np.linspace(0.0, 1.0, nf))     # equal-power
    fade_out = np.sqrt(np.linspace(1.0, 0.0, nf))

    emitted = 0
    index = 0
    bed_tail = None
    carry = None
    while emitted < total:
        hop = _Hop(
            rng=np.random.default_rng((seed, NATURAL_VERSION, index)),
            seed=seed, index=index, n=n, nf=nf, nt=nt, ch=channels,
            t0=index * _HOP_SEC,
        )
        bed, ev, tones = renderer(hop)
        out = np.zeros((channels, n))
        if bed is not None:
            if bed_tail is not None:
                bed[:, :nf] = bed[:, :nf] * fade_in + bed_tail * fade_out
            bed_tail = bed[:, n:n + nf].copy()
            out += bed[:, :n]
        if ev is None:
            ev = np.zeros((channels, n + nt))
        if carry is not None:
            ev[:, : carry.shape[1]] += carry
        out += ev[:, :n]
        carry = ev[:, n:].copy()
        if tones is not None:
            out += tones
        out = out[:, : max(total - emitted, 0)] * level
        emitted += out.shape[1]
        index += 1
        yield _limit(out)


def _limit(x: Any) -> Any:
    """Soft ceiling: untouched below 0.7, then bent smoothly so nothing
    passes ``_CEILING`` (a close thunder crack, a big pop) — no hard
    clipping click."""
    import numpy as np

    knee = 0.7
    room = _CEILING - knee
    mag = np.abs(x)
    over = mag > knee
    if over.any():
        x = x.copy()
        x[over] = np.sign(x[over]) * (knee + room * np.tanh((mag[over] - knee) / room))
    return x


def render_wav(
    key: str,
    out_path: Path,
    *,
    duration_sec: float,
    stereo: bool = False,
) -> None:
    """Stream one natural sound to a 16-bit WAV at ``out_path``."""
    import numpy as np

    channels = 2 if stereo else 1
    with wave.open(str(out_path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        for hop in render_blocks(key, duration_sec=duration_sec, channels=channels):
            wav.writeframes((hop.T * 32767.0).astype(np.int16).tobytes())
    log.info("sleep: rendered %s (%.0f min, %s)", key, duration_sec / 60.0,
             "stereo" if stereo else "mono")
