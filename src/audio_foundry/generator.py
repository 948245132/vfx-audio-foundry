"""Deterministic sample layering, objective QA, stratified selection and evolution.

All rendering is from original sources. Published WAVs and recipes are create-only.
Paths, recipes, full reports and source provenance are server-side data.
"""
import copy
import hashlib
import io
from itertools import zip_longest
import json
import math
from pathlib import Path
import random
import re
import secrets

from . import HOME, agents, engines, meter, sources
from .contracts import (BANDS, METER_PROFILE, QUOTAS, ROUTES, SAMPLE_RATE_HZ as RATE,
                        WEIGHTS, build_vfx_timeline, tail_limit, tick_to_sample_frame,
                        validate_audio_inspection_report, validate_llm_qa_verdict,
                        validate_vfx_timeline)

MS = RATE // 1000
DRAWS = {"safe": 12, "variant": 12, "wildcard": 6}
DIRECTIONS = ("heavy", "arcade", "starlight", "tight")
PATCH_LIMITS = {
    "trim_leading_ms": (0, 50), "shift_ms": (-20, 20), "fade_tail_to_ms": (1, 60000),
    "high_shelf_db": (-12, 6), "low_shelf_db": (-9, 9), "gain_db": (-24, 24),
    "compress_gentle": (1.5, 2.),
}
LEXICON = (
    ("火", "fire flame whoosh burst ember"), ("冰霜", "ice crystal shatter frost"),
    ("雷电", "thunder spark crackle"), ("柔暖", "warm soft gentle"),
    ("重爆", "heavy boom impact"), ("风", "wind gust"), ("星光魔法奥术", "magic sparkle chime"),
)


def intent_tags(description):
    words = []
    for chars, tags in LEXICON:
        if any(c in description for c in chars):
            words.extend(tags.split())
    words.extend(re.findall(r"[a-z]+", description.lower()))
    return list(dict.fromkeys(words))


def _queries(tags):
    # Freesound ANDs terms. Use different gestures plus a broad material fallback.
    for keywords, queries in (
        (("fire", "flame"), ("fire whoosh", "fire burst", "flame")),
        (("ice", "frost"), ("ice crack", "glass shatter", "ice")),
        (("thunder", "lightning"), ("thunder clap", "electric spark", "thunder")),
        (("wind",), ("wind gust", "wind whoosh", "wind")),
        (("heavy", "boom"), ("heavy impact", "boom")),
        (("magic", "sparkle"), ("magic whoosh", "magic chime", "sparkle")),
    ):
        if any(word in tags for word in keywords):
            return queries
    return tuple(dict.fromkeys([" ".join(tags[:2]), *tags[:2], "whoosh", "impact"]))[:3]


def _catalog(index, tags, online, excluded_ids, excluded_hashes, commercial_only, queries=None):
    options = dict(exclude_source_ids=excluded_ids, exclude_sha256s=excluded_hashes,
                   commercial_only=commercial_only)
    cache = index.path.parent / "freesound_cache"
    if online and (tags or queries):
        groups = []
        for query in queries or _queries(tags):
            try:
                groups.append(sources.search_freesound_cc0(query))
            except (sources.SourceError, OSError, ValueError):
                break  # No repeated timeouts when offline.
        unique = {}
        for group in zip_longest(*groups):
            for row in group:
                if row and f"freesound:{row['id']}" not in excluded_ids:
                    unique.setdefault(row["id"], row)
        for row in list(unique.values())[:6]:
            try:
                sources.download_freesound_preview(row, cache)
            except (sources.SourceError, ValueError, OSError):
                continue
        if unique and cache.is_dir():
            try:
                index.scan(cache, append=True)
            except (sources.SourceError, OSError, ValueError):
                pass
    # Never silently mix research material into a recording-only pool. Prefer cleared
    # recordings, retaining the original offline library workflow when none are available.
    index = copy.copy(index)
    index.records = [r for r in index.records if not r["contains_tangoflux"] and r["usage_status"] != "research_only"]
    if index.query_sources(tags, "body", **dict(options, commercial_only=True)):
        options["commercial_only"] = True
    choices = {}
    for role in ("transient", "body", "sub"):
        rows = index.query_sources(tags, role, **options)
        if not rows:
            raise ValueError("no eligible sources after usage and cooldown filters")
        if role == "sub":
            # Prefer measured bass content to amplifying low-pass leakage.
            rows = [r for r in rows if r[BANDS[0]] >= .1] or rows
        choices[role] = rows
    other_materials = {"wood", "metal", "glass", "stone", "water", "ice", "fire", "mech"} - set(tags)
    alternatives = index.query_sources(other_materials, "transient", **options)
    choices["cross"] = [dict(r, tag_matches=0) for r in alternatives
                        if r["tag_matches"] and not set(tags).intersection(r["tags"])]
    return choices


def _choose_recipe(timeline, catalog, pool, ordinal, seed, style_anchor=None):
    rng = random.Random(seed)
    direction = DIRECTIONS[ordinal % 4] if pool == "variant" else pool
    warm = "warm" in intent_tags(timeline["description"])
    cutoff = 5100 if warm else 7500
    ratio = {"safe": (0, -3, -9), "heavy": (-1, -4, -2), "arcade": (1, -5, -14),
             "starlight": (-.5, -2, -11), "tight": (1, -6, -8), "wildcard": (0, -3, -6)}
    pitch_bias = {"heavy": .80, "arcade": 1.24, "starlight": 1.50, "tight": 1.08}
    layers = []
    for i, role in enumerate(("transient", "body", "sub")):
        rows = catalog[role]
        if pool == "wildcard" and role == "transient" and catalog["cross"]:
            src = rng.choice(catalog["cross"])
        elif pool == "wildcard" and i != 1:
            src = rng.choice(rows[len(rows) // 2:])
        else:
            # Prefer role and intention without always picking the same recording.
            src = rng.choices(rows, weights=[1 / (1 + rows[0]["match_score"] - x["match_score"]) ** 2
                                             for x in rows])[0]
        pitch = rng.uniform(.93, 1.07) * (pitch_bias.get(direction, 1.) if i != 2 else .93)
        if pool == "wildcard":
            pitch *= rng.uniform(.65, 1.48)
        # Reference only the winning mix. Keep fresh sources, timing and wildcard exploration.
        weight = (.5 if pool == "safe" else .25) if style_anchor and pool != "wildcard" else 0
        if weight:
            pitch += weight * (style_anchor[role]["pitch"] - pitch)
        total = round(src["duration_ms"] * MS)
        # Start around a real energy maximum. Keep a little preroll for filtering.
        span = (rng.uniform(85, 210), max(350, tail_limit(timeline)), rng.uniform(125, 300))[i]
        length = min(total, round((span + 10) * MS * pitch))
        start = max(0, min(total - length, round((src["peak_ms"] - rng.uniform(6, 24)) * MS)))
        eq = ({"highpass_hz": 180}, {"bandpass_hz": [150, cutoff]}, {"lowpass_hz": 120})[i]
        gain = ratio[direction][i] + rng.uniform(-1.6, 1.6)
        if weight:
            gain += weight * (style_anchor[role]["gain_db"] - gain)
        layers.append(dict(role=role, source_path=src["path"], source_id=src["source_id"],
                           source_sha256=src["source_sha256"], raw_sha256=src["raw_sha256"],
                           usage_status=src["usage_status"], contains_tangoflux=src["contains_tangoflux"],
                           start_frame=start, end_frame=start + length, eq=eq,
                           gain_db=gain,
                           pitch=pitch, shift_ms=0., reverse=pool == "wildcard" and i == 1,
                           tag_matches=src["tag_matches"], role_match=role in src["roles"]))
    return dict(seed=seed, assigned_pool=pool, direction=direction, vfx_timeline=timeline,
                source_ids=[layer["source_id"] for layer in layers], layers=layers,
                tail_scale=rng.uniform(.51, .7) if direction == "tight" else rng.uniform(.88, 1.),
                room_mix=rng.uniform(.025, .07) if direction in ("wildcard", "starlight") else 0.,
                ratio=rng.uniform(1.5, 2.), patches=[])


def _gain(db):
    return 10 ** (db / 20)


def _filter(x, band, hz):
    from scipy.signal import butter, sosfilt
    return sosfilt(butter(4, hz, btype=band, fs=RATE, output="sos"), x, axis=0)


def _source_slice(layer, cache, scratch):
    import numpy as np
    from scipy.ndimage import uniform_filter1d
    import soxr

    key = (layer["source_path"], layer["source_sha256"])
    if key not in cache:
        if sources.file_sha256(key[0]) != key[1]:
            raise ValueError("source changed since recipe was created")
        cache[key] = sources.decode_audio(key[0], scratch)
    x = cache[key][layer["start_frame"]:layer["end_frame"]]
    if len(x) < 2:
        raise ValueError("empty source slice")
    if layer["reverse"]:
        x = x[::-1]
    x = soxr.resample(np.ascontiguousarray(x), RATE, RATE / layer["pitch"])
    for kind, hz in layer["eq"].items():
        x = _filter(x, kind.removesuffix("_hz"), hz)
    # Align the strongest 5 ms in the slice to the attack, independent of file head silence.
    power = uniform_filter1d(np.max(np.abs(x), axis=1) ** 2, 5 * MS, mode="constant")
    start = max(0, int(power.argmax()) - 5 * MS // 2)
    # For a reversed body keep its build-up rather than just its final peak.
    if layer["reverse"]:
        start = 0
    x = x[start:]
    x = x / max(1e-9, float(abs(x).max()))
    return x * _gain(layer["gain_db"])


def _fade(x, length):
    import numpy as np
    length = max(1, min(length, len(x)))
    x[-length:] *= (.5 + .5 * np.cos(np.linspace(0, np.pi, length)))[:, None]
    x[-1] = 0
    return x


def _add(bus, track, at):
    begin = max(0, at)
    end = min(len(bus), at + len(track))
    if end > begin:
        bus[begin:end] += track[begin - at:end - at]


def _cue_timeline(timeline, mode):
    """Single cues use file-local time, including the peak window and the tail gate."""
    if mode == "pair":
        return timeline
    times = {k["kind"]: k["t_ms"] for k in timeline["keyframes"]}
    last = tail_limit(timeline)
    peak = times.get("impact_peak", 0)
    if mode == "cast":
        span = min(450, max(260, (peak - times.get("anticipation", 0)) * .65))
    else:
        span = min(650, max(320, last - peak))
    if last < (260 if mode == "cast" else 320):
        raise ValueError("fade_out is too early for the single cue")
    return build_vfx_timeline(timeline["vfx_id"], description=timeline["description"],
                              runtime_profile=timeline["runtime_profile"], duration_ms=min(span, last),
                              category=timeline["loudness_spec"]["category"], spam_profile=timeline["spam_profile"])


def _events(recipe):
    timeline = recipe["vfx_timeline"]
    mode = recipe.get("cue_mode", "pair")
    end = round(tail_limit(timeline) * MS)
    if mode != "pair":
        return [(mode, 0, end)]
    frames = timeline["keyframes"]
    impacts = [tick_to_sample_frame(f["tick"]) for f in frames if f["kind"] == "impact_peak"]
    start = next((tick_to_sample_frame(f["tick"]) for f in frames if f["kind"] == "anticipation"), 0)
    events = []
    if not impacts or start < impacts[0]:
        gap = (impacts or [end])[0] - start
        span = min(gap, 340 * MS, max(140 * MS, round(gap * .65)))
        if span > 0:
            events.append(("cast", start, start + span))
    for i, anchor in enumerate(impacts):
        events.append(("impact", anchor, impacts[i + 1] if i + 1 < len(impacts) else end))
    return events


def _dry_tracks(recipe, cache, scratch):
    """Sample-aligned, unmastered stems shared by the Python, AU and DAW paths."""
    import numpy as np
    import soxr

    events = _events(recipe)
    fade_out_frame = round(tail_limit(recipe["vfx_timeline"]) * MS)
    tracks = {}
    for layer in recipe["layers"]:
        role = layer["role"]
        x = _source_slice(layer, cache, scratch)
        track = tracks[role] = np.zeros((fade_out_frame, 2))
        for kind, start, end in events:
            cast = kind == "cast"
            size = end - start
            scale = max(.08, recipe["tail_scale"])
            if role == "body":
                # Restart the sampled gesture at each event. Nothing sustains across flight.
                texture = np.pad(x, ((0, max(0, size - len(x))), (0, 0)), mode="reflect")[:size]
                t_ms = np.arange(size) / MS
                decay = max(12, min(165 if cast else 230, size / MS * .36) * scale)
                env = (.48 if cast else .81) * np.exp(-t_ms / decay)
                if layer["reverse"]:
                    env *= .69 + .31 * np.cos(t_ms * .061)
                part = texture * env[:, None]
                if recipe["direction"] == "starlight":
                    _add(part, soxr.resample(part, RATE, RATE / 1.5) * .28, 9 * MS)
            else:
                attack = role == "transient"
                samples = x[:min(size, (195 if attack else 320) * MS)]
                t_ms = np.arange(len(samples)) / (MS * scale)
                if attack:
                    env = (.54 if cast else 1.) * (.68 * np.exp(-t_ms / 12) + .32 * np.exp(-t_ms / 54))
                else:
                    env = (.14 if cast else 1.) * np.exp(-t_ms / (52 if cast else 99))
                part = samples * env[:, None]
            _fade(part, min(len(part) // 3, (45 if role == "body" else 6) * MS))
            dest = track[start:end]
            _add(dest, part, round(layer["shift_ms"] * MS))
            ramp = min(18, size)
            dest[:ramp] *= np.linspace(0, 1, ramp)[:, None]
    return tracks


def _mix(recipe, cache, scratch):
    import numpy as np

    tracks = _dry_tracks(recipe, cache, scratch)
    bus = None
    if recipe.get("use_au") and recipe.get("renderer") != "python_fallback_from_au":
        if not cache.get("au_disabled"):
            bus = engines.render_au(tracks, scratch, au_params=recipe.get("au_params"))
        if bus is None:
            cache["au_disabled"] = True
            recipe["renderer"] = "python_fallback_from_au"
        else:
            recipe["renderer"] = "apple_au"
    if bus is None:
        recipe.setdefault("renderer", "python_dsp")
        bus = sum(tracks.values())
        if recipe["room_mix"]:
            dry = bus.copy()
            for ms, scale in ((7, 1.), (13, .65), (21, .4)):
                _add(bus, dry[:, ::-1] * (scale * recipe["room_mix"]), ms * MS)
    # Enforce the event windows again after the reverb and DC filter, including AU spill.
    bus = _filter(bus, "highpass", 24)
    previous = 0
    for _, start, end in _events(recipe):
        bus[previous:start] = 0
        ramp = min(12, end - start)
        bus[start:start + ramp] *= np.linspace(0, 1, ramp)[:, None]
        _fade(bus[start:end], min(65 * MS, (end - start) // 3))
        previous = end
    bus[previous:] = 0
    return bus


def _compress(audio, ratio):
    """Stereo-linked RMS compressor with a 6 dB quadratic knee and no makeup."""
    import numpy as np
    from scipy.ndimage import uniform_filter1d

    rms2 = uniform_filter1d(np.max(np.abs(audio), axis=1) ** 2, 8 * MS)
    over = 10 * np.log10(np.maximum(1.e-12, rms2)) + 18
    knee = np.where(over > 3, over, np.maximum(0, over + 3) ** 2 / 12)
    return audio * _gain(-knee * (1 - 1 / ratio))[:, None]


def _limit(audio, ceiling):
    import numpy as np
    from scipy.ndimage import maximum_filter1d, uniform_filter1d

    # Look forward 3 ms and hold the linked gain through the transient.
    env = maximum_filter1d(np.max(np.abs(audio), axis=1), 12 * MS, origin=3 * MS)
    limit = _gain(ceiling)
    excess = np.maximum(0., env / limit - .85)
    soft = (.85 + .15 * np.tanh(excess / .15)) / (.85 + excess)
    return audio * uniform_filter1d(soft, 2 * MS)[:, None]


def _master(bus, timeline, ratio):
    spec = timeline["loudness_spec"]
    spam = timeline["spam_profile"]
    target = spec["target_lufs"]
    ceiling = spec["max_true_peak_dbtp"] - .25
    # Reserve crest headroom for overlapping loud cues. Very short clips do
    # not need this reserve and need more peak for the padded 400 ms meter.
    if len(bus) > min(spam["interval_ms"]) * MS and spam["max_voices"] > 1:
        ceiling = min(ceiling, -1.75 - .8 * max(0, target + 19))
    dry = _compress(bus, ratio)
    loudness = meter.integrated_lufs(dry)[0]
    if loudness is None:
        return dry
    drive = target - loudness
    for _ in range(10):
        # Recalculate from the same dry mix to avoid repeated saturation.
        x = _limit(dry * _gain(drive), ceiling)
        measured = meter.integrated_lufs(x)[0]
        if measured is None or abs(target - measured) < .03:
            break
        drive += (target - measured) * 1.25
    true_peak = meter.true_peak_dbtp(x)
    if true_peak is not None:
        x *= _gain(min(0., spec["max_true_peak_dbtp"] - true_peak - .03))
    return x


def _validate_patch(patch):
    if not isinstance(patch, dict) or not patch or set(patch) - PATCH_LIMITS.keys():
        raise ValueError("unknown DSP patch")
    for op, value in patch.items():
        lo, hi = PATCH_LIMITS[op]
        if type(value) not in (int, float) or not lo <= value <= hi:
            raise ValueError("out-of-range DSP patch")


def apply_dsp_patch(recipe, patch):
    """Return a derived recipe. The renderer replays all operations from clean sources."""
    _validate_patch(patch)
    if len(recipe["patches"]) >= 2:
        raise ValueError("lineage patch limit")
    new = copy.deepcopy(recipe)
    new["patches"].append(dict(patch))
    return new


def _process_patch(audio, patch):
    import numpy as np

    _validate_patch(patch)
    x = audio[round(patch.get("trim_leading_ms", 0) * MS):].copy()
    if not len(x):
        raise ValueError("patch removes the entire clip")
    shift = round(patch.get("shift_ms", 0) * MS)
    if shift:
        moved = np.zeros_like(x)
        _add(moved, x, shift)
        x = _fade(moved, 2 * MS)
    if "fade_tail_to_ms" in patch:
        x = _fade(x[:round(patch["fade_tail_to_ms"] * MS)], 25 * MS)
    for op, freq, kind in (("low_shelf_db", 150, "lowpass"), ("high_shelf_db", 2500, "highpass")):
        if op in patch:
            from scipy.signal import butter, sosfiltfilt
            band = sosfiltfilt(butter(2, freq, fs=RATE, btype=kind, output="sos"), x, axis=0,
                               padlen=min(len(x) - 1, 12))
            x += band * (_gain(patch[op]) - 1.)
    if "compress_gentle" in patch:
        x = _compress(x, patch["compress_gentle"])
    return x * _gain(patch.get("gain_db", 0.))


def render_recipe(recipe, cache=None, scratch=None):
    if len(recipe["patches"]) > 2:
        raise ValueError("lineage patch limit")
    bus = _mix(recipe, {} if cache is None else cache, scratch)
    if recipe.get("mutation"):
        bus = _process_patch(bus, recipe["mutation"])
    # Timing, EQ and dynamic repairs precede loudness measurement. A gain
    # correction remains an explicit trim at the output of the linked bus.
    trim_db = 0.
    for patch in recipe["patches"]:
        _validate_patch(patch)
        operations = dict(patch)
        trim_db += operations.pop("gain_db", 0.)
        if operations:
            bus = _process_patch(bus, operations)
    # EQ or a timing repair can put energy back on the final sample.
    if recipe.get("mutation") or recipe["patches"]:
        _fade(bus, min(6 * MS, len(bus) // 3))
    x = _master(bus, recipe["vfx_timeline"], recipe["ratio"])
    return sources.pcm_wav(x * _gain(trim_db))


def _route(gate, patch_count):
    if gate["passed"]:
        return ROUTES[0]
    if gate["repairable"] and patch_count < 2:
        return ROUTES[1]
    return ROUTES[2]


def _repair(inspection, timeline):
    m = inspection["metrics"]
    spec = timeline["loudness_spec"]
    failed = {r["reason_code"] for r in inspection["hard_gate"]["rules"] if not r["passed"]}
    patch = {}
    trim = 0
    if "LEADING_SILENCE" in failed:
        trim = max(0, m["onset_ms"] - 1)
        patch["trim_leading_ms"] = trim
    if "IMPACT_OFFSET" in failed:
        offsets = [f["peak_delta_vs_vfx_ms"] for f in m["sync"]
                   if f["kind"] == "impact_peak" and not f["in_window"]]
        patch["shift_ms"] = min(20, max(-20, trim - sum(offsets) / len(offsets)))
    if "TAIL_TOO_LONG" in failed:
        patch["fade_tail_to_ms"] = tail_limit(timeline)
    if failed & {"LOUDNESS", "TRUE_PEAK", "CLIPPED", "SPAM_CLIPS", "SPAM_PEAK"}:
        wanted = spec["target_lufs"] - m["lufs"]
        headroom = spec["max_true_peak_dbtp"] - m["true_peak_dbtp"] - .06
        if m["spam_true_peak_dbtp"] is not None:
            headroom = min(headroom, -.1 - m["spam_true_peak_dbtp"])
        if wanted > headroom:
            patch["compress_gentle"] = 1.8
        patch["gain_db"] = max(-24., min(24., wanted, headroom))
    return patch


def _render_take(recipe, folder, cache, *, exclude_hashes=None):
    import soundfile as sf

    history = []
    recipe.update(engines.usage(recipe))
    start_ms = _events(recipe)[0][1] / MS
    while True:
        wav = render_recipe(recipe, cache, folder)
        # Measure the exact delivery quantization on every attempt.
        audio, sr = sf.read(io.BytesIO(wav), always_2d=True)
        result = meter.inspect_audio(audio, recipe["vfx_timeline"], sample_rate=sr)
        repair_metrics = result["metrics"]
        delay = 0
        if start_ms and result["metrics"]["onset_ms"] is not None:
            # Intentional visual preroll is not input lag. Keep absolute file times
            # in metrics and measure the G4 attack delay from the first cue.
            delay = result["metrics"]["onset_ms"] - start_ms
            repair_metrics = dict(result["metrics"], onset_ms=abs(delay))
            result["hard_gate"] = meter.hard_gate(repair_metrics, recipe["vfx_timeline"], format_ok=sr == RATE)
        gate = result["hard_gate"]
        route = _route(gate, len(recipe["patches"]))
        if route != ROUTES[1]:
            break
        patch = _repair(dict(result, metrics=repair_metrics), recipe["vfx_timeline"])
        if "trim_leading_ms" in patch and start_ms and delay < 0:
            del patch["trim_leading_ms"]
            patch["shift_ms"] = min(20, -delay)
        history.append(dict(route=route, hard_gate=gate))
        recipe = apply_dsp_patch(recipe, patch)

    digest = hashlib.sha256(wav).hexdigest()
    if exclude_hashes is not None and (digest in exclude_hashes or route != ROUTES[0]):
        return None
    recipe_digest = hashlib.sha256(json.dumps(recipe, sort_keys=True, allow_nan=False).encode()).hexdigest()
    take_id = "take_" + recipe_digest[:24]
    path = folder / (take_id + ".wav")
    recipe_path = path.with_suffix(".json")
    sources.save_json(recipe_path, recipe, exclusive=True)
    with path.open("xb") as f:
        f.write(wav)
    return dict(take_id=take_id, assigned_pool=recipe["assigned_pool"], direction=recipe["direction"],
                renderer=recipe["renderer"], engine=recipe.get("engine", "freesound_cc0_dsp"),
                cue_mode=recipe.get("cue_mode", "pair"), **engines.usage(recipe),
                file_path=str(path), sha256=digest, recipe_path=str(recipe_path),
                recipe_sha256=sources.file_sha256(recipe_path), source_ids=recipe["source_ids"],
                source_sha256s=sorted({l[k] for l in recipe["layers"] for k in ("source_sha256", "raw_sha256")}),
                route=route, history=history, patch_count=len(recipe["patches"]),
                semantic_matches=sum(min(2, l["tag_matches"]) + l["role_match"] for l in recipe["layers"]),
                **result)


def distance_matrix(takes):
    """Z-normalize each physical feature across the batch before combining distances."""
    import numpy as np

    def vector(m):
        onset = m["onset_ms"] or 0.
        attack = (m["peak_ms"] or 0.) - onset
        return [*(m[k] for k in BANDS), m["spectral_centroid_hz"], onset, attack,
                m["crest_factor_db"] or 0., m["effective_tail_ms"]]

    x = np.array([vector(t["metrics"]) for t in takes])
    z = (x - x.mean(axis=0)) / np.maximum(x.std(axis=0), 1e-9)
    euclid = np.linalg.norm(z[:, None, :] - z[None, :, :], axis=2) / math.sqrt(z.shape[1])
    unit = z / np.maximum(np.linalg.norm(z, axis=1, keepdims=True), 1e-12)
    cosine = 1 - np.clip(unit @ unit.T, -1, 1)
    distance = np.where(euclid < 1e-10, 0., .65 * euclid + .35 * cosine)
    return ((distance + distance.T) / 2).tolist()


def _clamp(value):
    return min(100., max(0., value))


def _score(take, distances):
    m = take["metrics"]
    sync = m["sync"]
    penalty = sum(100 if f["peak_ms"] is None else min(100, abs(f["peak_delta_vs_vfx_ms"]) *
                  (4 if f["kind"] == "impact_peak" else .6)) for f in sync) / max(1, len(sync))
    # Include zero distances to other takes. Only remove the diagonal.
    near = sorted(distances)[1:5]
    scores = dict(
        Sync=_clamp(100 - penalty),
        Semantic=_clamp(37 + 7 * take["semantic_matches"]),
        Punch=_clamp(100 - 3 * abs((m["crest_factor_db"] or 0) - 13)
                     - max(0, -28 - (m["first_40ms_rms_db"] or -100))),
        Fatigue=_clamp(100 - 155 * m[BANDS[2]] - 80 * m[BANDS[3]]
                       - 2 * max(0, (m["spam_true_peak_dbtp"] or 0) + 3)),
        Diversity=_clamp(100 * (1 - math.exp(-sum(near) / max(1, len(near))))),
    )
    if take.get("score_adjustment"):
        scores = {k: _clamp(v + take["score_adjustment"]) for k, v in scores.items()}
    take.update(scores=scores, total_score=sum(w * scores[k] for k, w in WEIGHTS.items()))


def _rank(takes):
    matrix = distance_matrix(takes)
    for i, t in enumerate(takes):
        _score(t, matrix[i])
    selected = []
    missing = {}
    for pool, quota in QUOTAS.items():
        eligible = [i for i, t in enumerate(takes) if t["assigned_pool"] == pool and t["route"] == ROUTES[0]]
        styles = set()
        for filled in range(quota):
            available = [i for i in eligible if all(takes[i]["sha256"] != takes[j]["sha256"]
                                                    and matrix[i][j] >= .08 for j in selected)]
            if not available:
                missing[pool] = quota - filled
                break
            best = max(available, key=lambda i: (takes[i]["direction"] not in styles, takes[i]["total_score"]))
            selected.append(best)
            styles.add(takes[best]["direction"])
    for i, t in enumerate(takes):
        t["selected"] = i in selected
    return dict(distance_matrix=matrix, take_ids=[t["take_id"] for t in takes]), [takes[i] for i in selected], missing


def _write_reports(folder, timeline, takes, promoted, context):
    fields = ("take_id", "assigned_pool", "sha256", "metrics", "hard_gate")
    report = dict(schema_version="audio_inspection_report.v1", meter_profile=METER_PROFILE,
                  vfx_timeline=timeline, takes=[{k: t[k] for k in fields} for t in takes],
                  batch_context=context)
    verdict_fields = ("take_id", "selected", "route", "scores", "total_score", "patch_count", "history")
    verdict = dict(schema_version="llm_qa_verdict.v1", promoted_ids=[t["take_id"] for t in promoted],
                   verdicts=[{k: t[k] for k in verdict_fields} for t in takes])
    sources.save_json(folder / "audio_inspection_report.json", validate_audio_inspection_report(report), exclusive=True)
    sources.save_json(folder / "llm_qa_verdict.json", validate_llm_qa_verdict(verdict), exclusive=True)
    # Preserve the closed v1 inspection schema. Keep renderer and rights in a sidecar.
    fields = ("take_id", "engine", "cue_mode", "renderer", "contains_tangoflux", "usage_status")
    sources.save_json(folder / "render_report.json", [{k: t[k] for k in fields} for t in takes], exclusive=True)


def _output(output_dir):
    if output_dir is None:
        output_dir = HOME / "runs" / secrets.token_urlsafe(12)
    folder = Path(output_dir).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _progress(folder):
    def stage(name, role=None):
        code = name if role is None else name + ":" + role
        sources.atomic_write(folder / "progress", code.encode("ascii"))
    return stage


def _catalogs(selection, index, timeline, cue_mode, tags, plan, seed, progress,
              online, exclude_source_ids, exclude_sha256s, commercial_only):
    recordings = "freesound_cc0" in selection
    tango = "local_tangoflux" in selection
    ace = "local_acestep" in selection
    if recordings:
        progress("catalog")
        real = _catalog(index, tags, online, exclude_source_ids, exclude_sha256s,
                        commercial_only, plan.get("freesound_queries"))
        if not (tango or ace):
            return dict.fromkeys(DRAWS, real)
    progress("release")
    used = [r["model"] for r in plan["agent_trace"] if r["agent"].startswith("ollama") and r["model"]]
    agents.unload_ollama_idle(used)
    home = index.path.parent
    rows = []
    if tango:
        progress("tango")
        rows = engines.tango_materials(timeline, cue_mode, tags, home, prompts=plan.get("tango_prompts"))
        synth = {role: [row] for role, row in zip(engines.STEMS, rows)}
        synth["cross"] = []
    if ace:
        progress("ace")
        texture = engines.acestep_texture(tags, home, seed=random.Random(seed).getrandbits(31))
        rows = [*rows, texture]
    for row in rows:
        if row["source_id"] in exclude_source_ids or any(row[k] in exclude_sha256s
                for k in ("source_sha256", "raw_sha256")):
            raise ValueError("AI source on cooldown")
    if not recordings and not tango:
        # One harmonic recording, three independently cut and filtered gestures.
        return dict.fromkeys(DRAWS, dict.fromkeys(engines.STEMS, [texture]) | {"cross": []})
    base = real if recordings else synth
    catalogs = dict.fromkeys(DRAWS, base)
    if recordings and tango:
        catalogs["variant"] = dict(synth, sub=real["sub"])
        catalogs["wildcard"] = dict(synth, transient=real["transient"], cross=real["cross"])
    if ace:
        for pool in ("variant", "wildcard"):
            catalogs[pool] = dict(catalogs[pool], body=[texture])
    return catalogs


def _apply_review(takes, review, folder, cache):
    # _rank replaces scores and selection flags. Keep the unadjusted shortlist intact.
    original = [r.copy() for r in takes]
    patches = review.get("patch_suggestions", {})
    for i, take in enumerate(original):
        if take["route"] != ROUTES[0] or not take["hard_gate"]["passed"]:
            continue
        key = take["take_id"]
        if key in patches and take["patch_count"] < 2:
            try:
                recipe = json.loads(Path(take["recipe_path"]).read_bytes())
                edited = apply_dsp_patch(recipe, patches[key])
                revised = _render_take(edited, folder, cache,
                                       exclude_hashes={r["sha256"] for r in takes})
                if revised:
                    revised["history"] = take["history"] + revised["history"]
                    takes[i] = revised
            except ValueError:
                pass
        delta = review.get("score_adjustments", {}).get(key, 0)
        if type(delta) in (int, float) and math.isfinite(delta):
            takes[i]["score_adjustment"] = max(-8, min(8, delta))
    ranked = _rank(takes)
    if ranked[2]:  # Diversity or quotas must survive an optional edit.
        takes[:] = original
        ranked = _rank(takes)
    return ranked


def run_generation_pipeline(vfx_timeline=None, output_dir=None, *, description=None, seed=0,
                            index=None, source_dirs=None, online=True, commercial_only=False,
                            exclude_source_ids=(), exclude_sha256s=(), style_anchor=None,
                            engine="freesound_cc0_dsp", cue_mode="pair", hybrid_au=False, pipeline=None):
    """Return a private batch for Tournament.create. Use a fresh output_dir per run."""
    timeline = build_vfx_timeline() if vfx_timeline is None else validate_vfx_timeline(vfx_timeline)
    if description is not None:
        timeline = validate_vfx_timeline(dict(timeline, description=description))
    if cue_mode not in engines.MODES:
        raise ValueError("invalid cue mode")
    config = engines.normalize_pipeline(dict(engine=engine, hybrid_au=hybrid_au) if pipeline is None
                                        else dict(pipeline=pipeline))
    selected = config["sources"]
    use_au = "apple_au" in config["processors"]
    if commercial_only and selected != ["freesound_cc0"]:
        raise ValueError("AI materials require license review or are research_only")
    if len(selected) > 1:
        engine = "local_hybrid"
    elif selected == ["freesound_cc0"]:
        engine = "garageband_au" if use_au else "freesound_cc0_dsp"
    else:
        engine = selected[0]
    original_timeline = timeline
    timeline = _cue_timeline(timeline, cue_mode)
    folder = _output(output_dir)
    sources.save_json(folder / "vfx_timeline.json", timeline, exclusive=True)
    progress = _progress(folder)
    options = dict(progress=progress, creative_model=config.get("creative_model"))
    tags = intent_tags(timeline["description"])
    plan = agents.plan_sound_design(original_timeline, cue_mode, config["agents"], tags, **options)
    trace = plan["agent_trace"]
    auto_corpus = False
    if not isinstance(index, sources.AudioRAGIndex):
        index = sources.AudioRAGIndex(index or HOME / "acoustic_index.json")
        if source_dirs is None:
            auto_corpus = True
            source_dirs = sources.default_roots(index.path.parent)
    if "freesound_cc0" in selected and source_dirs is not None:
        progress("catalog")
        index.scan(source_dirs)
        if auto_corpus and not index.records:
            sources.ensure_starter_pack(index.path.parent)
            index.scan(source_dirs)
    catalogs = _catalogs(selected, index, original_timeline, cue_mode, tags, plan, seed, progress,
                         online, exclude_source_ids, exclude_sha256s,
                         commercial_only or ("freesound_cc0" in selected and len(selected) > 1))
    progress("render")
    rng = random.Random(seed)
    takes, cache = [], {}
    draws = DRAWS
    for batch in range(3):
        for pool, count in draws.items():
            for i in range(count):
                recipe = _choose_recipe(timeline, catalogs[pool], pool, i,
                                        rng.getrandbits(63), style_anchor)
                recipe.update(engine=engine, cue_mode=cue_mode, pipeline=config, use_au=use_au,
                              au_params=plan["au_params"])
                takes.append(_render_take(recipe, folder, cache))
        context, promoted, missing = _rank(takes)
        if not missing:
            break
        draws = {pool: max(4, deficit * 3) for pool, deficit in missing.items()}
    if missing:
        raise ValueError("stratified quota not met after two redraws: " + ", ".join(missing))
    if set(config["agents"]).intersection(agents.STAGE_ROLES["review"]):
        review = agents.review_batch(timeline, dict(takes=takes, batch_context=context),
                                     dict(verdicts=takes), config["agents"], **options)
        trace.extend(review["agent_trace"])
        if review.get("score_adjustments") or review.get("patch_suggestions"):
            progress("repair")
            context, promoted, missing = _apply_review(takes, review, folder, cache)
    _write_reports(folder, timeline, takes, promoted, context)
    sources.save_json(folder / "agent_trace.json", trace, exclusive=True)
    return dict(output_dir=str(folder), vfx_timeline=timeline, candidates=takes, promoted=promoted,
                batch_context=context, redraw_batches=batch, agent_trace=trace, pipeline=config)


def parse_feedback(feedback):
    text = feedback.lower()
    axes = {}
    for pattern, key, value in (
        (r"尾巴太长|拖沓|尾音.*长|太长|shorter|long tail|too long|tail.*long", "tail_scale", .72),
        (r"吵|刺耳|harsh|shrill|piercing|too loud", "high_shelf_db", -4.),
        (r"不够重|软|不够厚|thin|heavier|weak|more bass|too soft", "low_shelf_db", 4.),
        (r"慢|粘手|黏手|slow|late|earlier|sluggish", "shift_ms", -2.),
        (r"太闷|muffled|dull|brighter", "high_shelf_db", 2.5),
    ):
        if re.search(pattern, text):
            axes.setdefault(key, value)
    return axes or {"tail_scale": .9}


def _mutant_recipe(base, champion, axes, version, rng, depth, direction=None):
    recipe = copy.deepcopy(base)
    recipe.update(parent_take_id=champion["take_id"], version=version, seed=rng.getrandbits(63),
                  round_id=champion.get("round_id", 1) + 1)
    primary = next(iter(axes))
    variation = random.Random(recipe["seed"])
    strength = variation.uniform(.88, 1.10) * depth
    changes = ({primary: axes[primary]}, {"tail_scale": axes.get("tail_scale", .82) * .85},
               {}, axes)[version - 1].copy()
    if direction:
        changes = direction["axes"].copy()
        params = agents.clamp_au(base.get("au_params"))
        for key, value in direction["au_params"].items():
            params[key] += (value - params[key]) * depth
        recipe["au_params"] = agents.clamp_au(params)
        if recipe.get("use_au"):
            recipe.pop("renderer", None)
    recipe["tail_scale"] *= 1 + (changes.pop("tail_scale", 1.) - 1) * strength
    mutation = recipe.setdefault("mutation", {})
    for op, amount in changes.items():
        lo, hi = PATCH_LIMITS[op]
        mutation[op] = max(lo, min(hi, mutation.get(op, 0.) + amount * strength))
    if version >= 3:
        for layer, gain in zip(recipe["layers"], (1.5, -2., 3.)):
            layer["gain_db"] += gain * strength * (1 if version == 3 else .7)
            if version == 4:
                layer["pitch"] *= 1 + variation.uniform(-.14, .15) * depth
    return recipe


def mutate_from_champion(champion, feedback, output_dir=None, *, seed=0, pipeline=None):
    """Use the locked recipe, never decode or overwrite the champion as a source."""
    folder = _output(output_dir)
    if (sources.file_sha256(champion["file_path"]) != champion["sha256"] or
            sources.file_sha256(champion["recipe_path"]) != champion["recipe_sha256"]):
        raise ValueError("champion changed")
    base = json.loads(Path(champion["recipe_path"]).read_bytes())
    base.setdefault("cue_mode", "pair")
    config = engines.normalize_pipeline(pipeline or base.get("pipeline") or base.get("engine", "freesound_cc0_dsp"))
    if pipeline is not None or "pipeline" in base:
        base.update(pipeline=config, use_au="apple_au" in config["processors"])
        base.pop("renderer", None)
    progress = _progress(folder)
    plan = agents.plan_mutation(champion["metrics"], feedback, config["agents"],
                                creative_model=config.get("creative_model"), progress=progress)
    directions = plan.get("directions", [])
    progress("render")
    axes = parse_feedback(feedback)
    rng = random.Random(f"{seed}:{champion.get('cycle_id', 1)}:{champion.get('round_id', 1)}")
    excluded = set(champion.get("heard_sha256s", ())) | {champion["sha256"]}
    cache, takes = {}, []
    for version in range(1, 5):
        # Reject a failed or previously heard mix and redraw the same axis
        # at a smaller magnitude. Every sibling inherits its parent's repair count.
        for depth in (1., .55, .2, .06):
            direction = directions[version - 1] if directions and depth > .06 else None
            recipe = _mutant_recipe(base, champion, axes, version, rng, depth, direction)
            take = _render_take(recipe, folder, cache, exclude_hashes=excluded)
            if take is not None:
                break
        else:
            raise ValueError("could not produce a distinct passing challenger")
        excluded.add(take["sha256"])
        take["version"] = version
        takes.append(take)
    matrix = distance_matrix([champion] + takes)
    for i, take in enumerate(takes):
        _score(take, matrix[i + 1])
    if plan["agent_trace"]:
        sources.save_json(folder / "agent_trace.json", plan["agent_trace"], exclusive=True)
        takes[0]["agent_trace"] = plan["agent_trace"]
    return takes


def build_loudness_matched_copies(takes, output_dir, ceiling_dbtp=-1.5):
    """Compute one common listening level using only nonpositive gain."""
    import soundfile as sf

    if not takes or not math.isfinite(ceiling_dbtp) or ceiling_dbtp > 0:
        raise ValueError("invalid listening set")
    folder = _output(output_dir)
    items = []
    for take in takes:
        path = Path(take["file_path"] if isinstance(take, dict) else take)
        raw = path.read_bytes()
        if isinstance(take, dict) and hashlib.sha256(raw).hexdigest() != take["sha256"]:
            raise ValueError("master changed")
        audio, rate = sf.read(io.BytesIO(raw), always_2d=True)
        if rate != RATE or audio.shape[1] != 2:
            raise ValueError("invalid master format")
        lufs = meter.integrated_lufs(audio)[0]
        peak = meter.true_peak_dbtp(audio)
        if lufs is None or peak is None:
            raise ValueError("silent master")
        items.append((audio, lufs, peak))
    level = min(min(l, l + ceiling_dbtp - p) for _, l, p in items)
    copies = []
    for audio, lufs, _ in items:
        gain = level - lufs
        raw = sources.pcm_wav(audio * _gain(gain))
        measured = sf.read(io.BytesIO(raw), always_2d=True)[0]
        actual = meter.integrated_lufs(measured)[0]
        if actual is None or abs(actual - level) > .25:
            raise ValueError("matched copy outside loudness tolerance")
        path = folder / (secrets.token_urlsafe(16) + ".wav")
        with path.open("xb") as out:
            out.write(raw)
        copies.append(dict(file_path=str(path), lufs=actual, gain_db=gain,
                           sha256=hashlib.sha256(raw).hexdigest()))
    return dict(matched_lufs=level, copies=copies)
