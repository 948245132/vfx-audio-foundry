"""Measurement of decoded samples and post-quantization delivery checks."""
import math
from pathlib import Path
import random

from .contracts import (BANDS, METER_PROFILE, SAMPLE_RATE_HZ as RATE, build_vfx_timeline,
                        normalize_keyframes, normalize_spam_profile, tail_limit, validate_vfx_timeline)

MS = RATE // 1000
BLOCK = 400 * MS


def db(value):
    return 20 * math.log10(value) if value > 0 else None


def integrated_lufs(audio):
    import numpy as np
    import pyloudnorm

    padded = len(audio) < BLOCK
    if padded:
        audio = np.pad(audio, ((0, BLOCK - len(audio)), (0, 0)))
    value = float(pyloudnorm.Meter(RATE).integrated_loudness(audio))
    return (value if math.isfinite(value) else None,
            "padded_400ms_proxy" if padded else "integrated")


def true_peak_dbtp(audio):
    import numpy as np
    from scipy.signal import resample_poly

    return db(np.abs(resample_poly(audio, 4, 1, axis=0)).max()) if len(audio) else None


def _spectrum(audio):
    import numpy as np
    from scipy.signal import welch

    freq, power = welch(audio, fs=RATE, axis=0, nperseg=min(len(audio), 4096), nfft=8192)
    power = power.sum(axis=1)
    edges = (20, 150, 2500, 8000, 20000)
    energies = [float(power[(freq >= lo) & (freq < hi)].sum())
                for lo, hi in zip(edges, edges[1:])]
    total = sum(energies) or 1.
    result = {k: e / total for k, e in zip(BANDS, energies)}
    result["spectral_centroid_hz"] = float((freq * power).sum() / (power.sum() or 1.))
    return result


def _sync(envelope, frames, tail):
    """Match prominent peaks first. A flat sustained tone has no interior impact."""
    import numpy as np
    from scipy.ndimage import uniform_filter1d
    from scipy.signal import find_peaks

    rms = np.sqrt(np.maximum(0., uniform_filter1d(envelope ** 2, 5 * MS, mode="constant")))
    top = float(rms.max())
    peak_ms = float(rms.argmax() / MS) if top else None
    if not frames:
        return peak_ms, []
    # Include a peak cut by the clip boundary. Require local contrast for impacts.
    peaks, props = find_peaks(np.r_[0., rms, 0.], distance=5 * MS,
                              height=top * .035, prominence=max(1e-10, top * .015))
    peaks = peaks - 1
    # Padding creates artificial prominence at the ends of a steady tone.
    # Check for energy contrast over a longer window to reject carrier ripple.
    sustained = uniform_filter1d(envelope ** 2, 25 * MS, mode="nearest")
    interior = sustained[15 * MS:-15 * MS]
    flat = (len(interior) >= 5 * MS and interior.max() > .25 * top ** 2
            and interior.min() >= .94 * interior.max())
    hits = {int(p) for p, prominence in zip(peaks, props["prominences"])
            if not flat and rms[p] >= top * .25 and prominence >= .12 * top}
    matches = []
    for frame in frames:
        t = frame["t_ms"]
        early, late = frame["sync_window_ms"]
        kind = frame["kind"]
        if kind == "fade_out":
            point = tail if top else None
        else:
            candidates = hits if kind == "impact_peak" else peaks

            # Prefer peaks in-window, then the dominant local event, then proximity.
            def priority(p):
                dt = p / MS - t
                return (not early <= dt <= late, abs(dt) > 20, -rms[p] / (1 + abs(dt) / 25), abs(dt), p)

            p = min(candidates, key=priority, default=None)
            point = float(p / MS) if p is not None else None
            if kind == "impact_peak" and p is not None:
                # Do not spend a later impact on an earlier missing anchor.
                if any(abs(f["t_ms"] - point) < abs(t - point)
                       for f in frames if f["kind"] == kind and f["t_ms"] > t):
                    point = None
                else:
                    hits.remove(p)
        delta = None if point is None else point - t
        matches.append(dict(frame, peak_ms=point, peak_delta_vs_vfx_ms=delta,
                            in_window=bool(delta is not None and early <= delta <= late)))
    return peak_ms, matches


def measure_audio(audio, keyframes=None):
    """Measure a 48 kHz floating-point (frames, 2) array. Silence uses JSON null."""
    import numpy as np

    audio = np.asarray(audio, dtype=np.float64)
    if audio.ndim != 2 or audio.shape[1] != 2 or not np.isfinite(audio).all():
        raise ValueError("expected finite stereo samples")
    frames = normalize_keyframes(keyframes) if keyframes else []
    duration = len(audio) / MS
    if not len(audio):
        audio = np.zeros((1, 2))
    env = np.max(np.abs(audio), axis=1)
    peak = float(env.max())
    onset = float(np.argmax(env >= peak * .1) / MS) if peak else None
    tail = float((len(env) - np.argmax(env[::-1] >= peak * 10 ** (-50 / 20))) / MS) if peak else 0.
    peak_time, sync = _sync(env, frames, tail)
    lufs, mode = integrated_lufs(audio)
    rms = math.sqrt(float(np.mean(audio ** 2)))
    return dict(duration_ms=duration, measurement_mode=mode, lufs=lufs,
                sample_peak_dbfs=db(peak), true_peak_dbtp=true_peak_dbtp(audio),
                clipped_samples=int(np.count_nonzero(np.abs(audio) >= .9999)),
                dc_offset_max_abs=float(np.abs(audio.mean(axis=0)).max()),
                onset_ms=onset, first_40ms_rms_db=db(math.sqrt(np.mean(audio[:40 * MS] ** 2))),
                crest_factor_db=db(peak / rms) if rms else None, effective_tail_ms=tail,
                peak_ms=peak_time, sync=sync, **_spectrum(audio))


def run_spam_test(audio, spam_profile=None):
    """Schedule pitched voices, stealing the oldest *live* voice at the cap."""
    import numpy as np

    cfg = normalize_spam_profile(spam_profile)
    rng = random.Random(cfg["seed"])
    voices, live = [], []
    steals = offset = 0
    for _ in range(cfg["count"]):
        pitch = rng.uniform(*cfg["pitch_range"])
        live = [v for v in live if v[1] > offset]
        if len(live) >= cfg["max_voices"]:
            live.pop(0)[1] = offset
            steals += 1
        voice = [offset, offset + math.ceil(len(audio) / pitch), pitch]
        live.append(voice)
        voices.append(voice)
        offset += round(rng.uniform(*cfg["interval_ms"]) * MS)
    mix = np.zeros((max(v[1] for v in voices), 2))
    samples = np.arange(len(audio))
    for start, end, pitch in voices:
        if end <= start:
            continue
        positions = np.arange(end - start) * pitch
        for ch in (0, 1):
            mix[start:end, ch] += np.interp(positions, samples, audio[:, ch])
    return dict(spam_true_peak_dbtp=true_peak_dbtp(mix),
                spam_clipped_samples=int(np.count_nonzero(np.abs(mix) >= .9999)),
                voice_steals=steals)


def hard_gate(metrics, timeline, *, format_ok=True, final=False):
    rules = []

    def rule(name, observed, expected, passed, fix=False, reason=""):
        rules.append(dict(rule_id=name, observed=observed, expected=expected, passed=bool(passed),
                          repairable=bool(not passed and fix), reason_code="OK" if passed else reason))

    m = metrics
    spec = timeline["loudness_spec"]
    rule("G1.format", format_ok, "48000/stereo/PCM_16/WAV", format_ok, reason="INVALID_FORMAT")
    rule("G1.signal", m["lufs"], "audible", m["lufs"] is not None, reason="EMPTY_OR_SILENT")
    clip, tp = m["clipped_samples"], m["true_peak_dbtp"]
    ceiling = spec["max_true_peak_dbtp"]
    rule("G2.clipping", clip, 0, clip == 0, clip <= 2, "CLIPPED" if clip <= 2 else "SEVERE_CLIPPING")
    rule("G2.true_peak", tp, ceiling, tp is not None and tp <= ceiling, True, "TRUE_PEAK")
    rule("G2.dc", m["dc_offset_max_abs"], .015, m["dc_offset_max_abs"] <= .015, False, "DC_OFFSET")
    tolerance = spec["final_tolerance_lu" if final else "tolerance_lu"]
    target = spec["target_lufs"]
    rule("G3.loudness", m["lufs"], [target - tolerance, target + tolerance],
         m["lufs"] is not None and abs(m["lufs"] - target) <= tolerance, True, "LOUDNESS")
    onset = m["onset_ms"]
    maximum = spec["max_onset_ms"]
    rule("G4.onset", onset, maximum, onset is not None and onset <= maximum,
         onset is not None and onset <= maximum + 20, "LEADING_SILENCE")
    for i, match in enumerate(m["sync"]):
        if match["kind"] == "impact_peak":
            delta = match["peak_delta_vs_vfx_ms"]
            rule("G4.sync." + str(i), delta, match["sync_window_ms"], match["in_window"],
                 delta is not None and abs(delta) <= 20,
                 "MISSING_IMPACT" if delta is None else "IMPACT_OFFSET")
    deadline = tail_limit(timeline)
    rule("G4.tail", m["effective_tail_ms"], deadline, m["effective_tail_ms"] <= deadline + .5 / MS,
         True, "TAIL_TOO_LONG")
    spam_tp = m["spam_true_peak_dbtp"]
    rule("G5.spam_peak", spam_tp, 0., spam_tp is not None and spam_tp <= 0., True, "SPAM_PEAK")
    rule("G5.spam_clips", m["spam_clipped_samples"], 0, m["spam_clipped_samples"] == 0, True, "SPAM_CLIPS")
    failures = [r for r in rules if not r["passed"]]
    return dict(passed=not failures, repairable=bool(failures) and all(r["repairable"] for r in failures),
                rules=rules)


def inspect_audio(audio, vfx_timeline=None, *, sample_rate=RATE, final=False):
    """File inputs enforce WAV encoding. Arrays represent already decoded PCM."""
    import numpy as np
    import soundfile as sf

    timeline = validate_vfx_timeline(vfx_timeline) if vfx_timeline is not None else build_vfx_timeline()
    valid = sample_rate == RATE
    if isinstance(audio, (str, Path)):
        try:
            with sf.SoundFile(audio) as stream:
                valid = (stream.format, stream.subtype, stream.samplerate, stream.channels) == (
                    "WAV", "PCM_16", RATE, 2)
                audio = stream.read(always_2d=True)
        except (ValueError, OSError, RuntimeError):
            audio, valid = np.empty((0, 2)), False
    audio = np.asarray(audio, dtype=np.float64)
    if audio.ndim != 2 or audio.shape[1] != 2 or not np.isfinite(audio).all():
        audio, valid = np.empty((0, 2)), False
    m = measure_audio(audio, timeline["keyframes"])
    if m["lufs"] is not None:
        m.update(run_spam_test(audio, timeline["spam_profile"]))
    else:
        m.update(spam_true_peak_dbtp=None, spam_clipped_samples=0, voice_steals=0)
    return dict(meter_profile=METER_PROFILE, metrics=m,
                hard_gate=hard_gate(m, timeline, format_ok=valid, final=final))
