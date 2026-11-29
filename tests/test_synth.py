"""Natural-pack synthesizer tests — real numpy DSP on short renders:
exact lengths, determinism, clipping bounds, WAV shape, and spectral
sanity (rain must actually sound bright, wind low, crickets chirpy)."""

from __future__ import annotations

import wave

import numpy as np
import pytest

from domovoi_plugin_sleep import synth


def _render(key: str, seconds: float = 4.0) -> np.ndarray:
    hops = list(synth.render_blocks(key, duration_sec=seconds, channels=1))
    return np.concatenate([h[0] for h in hops])


def _band_energy(x: np.ndarray, lo: float, hi: float) -> float:
    spectrum = np.abs(np.fft.rfft(x)) ** 2
    freqs = np.fft.rfftfreq(len(x), d=1.0 / synth.SAMPLE_RATE)
    mask = (freqs >= lo) & (freqs < hi)
    return float(spectrum[mask].sum())


@pytest.mark.parametrize("key", list(synth.NATURAL_SOUNDS))
def test_render_length_bounds_and_determinism(key):
    a = _render(key, 2.0)
    b = _render(key, 2.0)
    assert len(a) == 2 * synth.SAMPLE_RATE
    assert np.array_equal(a, b)                     # seeded → reproducible
    assert float(np.max(np.abs(a))) <= 0.98         # clip ceiling
    assert float(np.sqrt(np.mean(a * a))) > 0.01    # actually audible


def test_stereo_channels_are_decorrelated():
    hops = list(synth.render_blocks("rain", duration_sec=2.0, channels=2))
    x = np.concatenate(hops, axis=1)
    corr = float(np.corrcoef(x[0], x[1])[0, 1])
    assert abs(corr) < 0.3


def test_multi_block_render_spans_joints():
    """A render longer than one block exercises the crossfade path and
    still lands sample-exact."""
    seconds = 35.0                                   # a hop is 30 s
    x = _render("stream", seconds)
    assert len(x) == int(seconds * synth.SAMPLE_RATE)
    # No dead zone or blowup around the joint region.
    joint = x[int(29.0 * synth.SAMPLE_RATE): int(31.0 * synth.SAMPLE_RATE)]
    assert float(np.sqrt(np.mean(joint * joint))) > 0.01
    assert float(np.max(np.abs(joint))) <= 0.98


# ─── spectral sanity: each sound lives where it should ───────────────────

def test_rain_is_brighter_than_wind():
    rain, wind = _render("rain"), _render("wind")
    rain_hf = _band_energy(rain, 2000, 8000) / _band_energy(rain, 20, 8000)
    wind_hf = _band_energy(wind, 2000, 8000) / _band_energy(wind, 20, 8000)
    assert rain_hf > 0.15
    assert wind_hf < 0.05
    assert rain_hf > 5 * wind_hf


def test_thunderstorm_adds_low_end_to_rain():
    rain = _render("rain", 120.0)
    # Rumbles are Poisson: four hops' worth holds some.
    storm = _render("thunderstorm", 120.0)
    rain_low = _band_energy(rain, 20, 150) / _band_energy(rain, 20, 8000)
    storm_low = _band_energy(storm, 20, 150) / _band_energy(storm, 20, 8000)
    assert storm_low > rain_low


def test_crickets_chirp_near_carrier():
    x = _render("crickets")
    chirp_band = _band_energy(x, 3800, 5200)
    rest_high = _band_energy(x, 5600, 9000)
    assert chirp_band > 5 * rest_high


def test_campfire_has_crackle_transients():
    """Crackle is spiky: above the warm low rumble, the fire's high band
    (the first difference) is heavy-tailed, where a fan's is gaussian
    (kurtosis about 3)."""
    def kurtosis(x):
        x = x - x.mean()
        return float((x ** 4).mean() / (x ** 2).mean() ** 2)
    fire, fan = np.diff(_render("campfire")), np.diff(_render("fan"))
    assert kurtosis(fire) > 10 * kurtosis(fan)


def test_stream_lives_in_the_midband():
    x = _render("stream")
    mid = _band_energy(x, 400, 2500)
    low = _band_energy(x, 20, 200)
    assert mid > 5 * low


# ─── WAV writer ──────────────────────────────────────────────────────────

def test_render_wav_mono_and_stereo(tmp_path):
    mono = tmp_path / "m.wav"
    stereo = tmp_path / "s.wav"
    synth.render_wav("wind", mono, duration_sec=1.0, stereo=False)
    synth.render_wav("wind", stereo, duration_sec=1.0, stereo=True)

    with wave.open(str(mono), "rb") as w:
        assert w.getnchannels() == 1
        assert w.getframerate() == synth.SAMPLE_RATE
        assert w.getnframes() == synth.SAMPLE_RATE
        assert w.getsampwidth() == 2
    with wave.open(str(stereo), "rb") as w:
        assert w.getnchannels() == 2
        assert w.getnframes() == synth.SAMPLE_RATE


# ─── the redesign: each sound has its own shape ──────────────────────────

def _envelope(x: np.ndarray, win_sec: float = 0.5) -> np.ndarray:
    n = int(win_sec * synth.SAMPLE_RATE)
    frames = x[: len(x) // n * n].reshape(-1, n)
    return np.sqrt((frames ** 2).mean(axis=1))


def test_ocean_comes_in_waves():
    """Waves: the level swings by more than 2x between crest and lull,
    and there's a crest in every ~16 s stretch."""
    env = _envelope(_render("ocean", 60.0))
    assert env.max() / np.percentile(env, 10) > 2.0
    per_16s = env[: len(env) // 32 * 32].reshape(-1, 32)
    assert (per_16s.max(axis=1) > 1.6 * np.median(env)).all()


def test_wind_has_lulls_and_gusts():
    env = _envelope(_render("wind", 60.0))
    assert np.percentile(env, 95) / np.percentile(env, 5) > 2.5


def test_fan_is_steady_and_not_brown_noise():
    """A fan holds a steady level, and keeps less sub-bass than the
    brown noise it used to be."""
    x = _render("fan", 20.0)
    env = _envelope(x)
    assert np.percentile(env, 95) / np.percentile(env, 5) < 1.5
    assert _band_energy(x, 20, 80) / _band_energy(x, 20, 8000) < 0.1


def test_stream_is_bubbly():
    """Bubbles are short ringing tones: the stream's fine-grained level
    jumps around far more than a steady noise bed's."""
    stream, fan = _render("stream", 10.0), _render("fan", 10.0)
    def jitter(x):
        e = _envelope(x, 0.01)
        return float(np.std(np.diff(e)) / np.mean(e))
    assert jitter(stream) > 1.3 * jitter(fan)


def test_renders_are_continuous_across_hops():
    """No step at a hop join: the level just before and after 30 s
    matches its neighbourhood."""
    for key in ("ocean", "wind", "crickets", "fan"):
        x = _render(key, 32.0)
        env = _envelope(x, 0.05)
        at = int(30.0 / 0.05)
        jump = abs(env[at] - env[at - 1])
        typical = np.median(np.abs(np.diff(env[at - 40:at + 20])))
        assert jump < 8 * typical + 1e-3, key


@pytest.mark.parametrize("key", list(synth.NATURAL_SOUNDS))
def test_every_sound_is_set_to_the_same_loudness(key):
    """RMS within a few dB of the others (a coarse stand-in for the
    LUFS measurement behind LEVELS)."""
    x = _render(key, 30.0)
    rms_db = 20 * np.log10(np.sqrt(np.mean(x * x)))
    assert -34.0 < rms_db < -16.0
