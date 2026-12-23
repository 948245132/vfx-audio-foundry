"""Local audio adapters and game delivery. HTTP clients never supply filesystem paths."""
from concurrent.futures import ThreadPoolExecutor, wait
import hashlib
from http.client import HTTPConnection, HTTPException
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

from . import HOME, agents, config, contracts, meter, sources

RATE = contracts.SAMPLE_RATE_HZ
MS = RATE // 1000
ENGINES = ("freesound_cc0_dsp", "garageband_au", "local_tangoflux", "local_hybrid", "local_acestep")
SOURCES = ("freesound_cc0", "local_tangoflux", "local_acestep")
MODES = ("pair", "cast", "impact")
MODELS = ("tangoflux-sfx", "ace-step-1.5-mlx", "hunyuanvideo-foley-mlx")
SWIFT = Path(__file__).resolve().parent / "native" / "apple_au_renderer.swift"
APPS = Path("/Applications")
STEMS = ("transient", "body", "sub")
AU_CODES = {"AUNBandEQ": "nbeq", "AUReverb2": "rvb2", "AUNewTimePitch": "nutp",
            "AUMultiChannelMixer": "mcmx", "AUDynamicsProcessor": "dcmp", "AUNewPitch": "nutp"}
_BUILD_LOCK = threading.Lock()
_PROBES = ThreadPoolExecutor(max_workers=4, thread_name_prefix="foundry-probe")


def normalize_pipeline(cfg):
    """Accept a legacy engine, full generation request, or the three selection lists."""
    if isinstance(cfg, str):
        cfg = {"engine": cfg}
    if not isinstance(cfg, dict):
        raise ValueError("invalid pipeline")
    if "pipeline" in cfg:
        cfg = cfg["pipeline"]
        if not isinstance(cfg, dict) or "sources" not in cfg:
            raise ValueError("missing sources")
    elif "engine" in cfg or not cfg:
        engine = cfg.get("engine", ENGINES[0])
        hybrid_au = cfg.get("hybrid_au", False)
        if engine not in ENGINES or type(hybrid_au) is not bool:
            raise ValueError("invalid engine")
        selected = {"local_tangoflux": [SOURCES[1]], "local_acestep": [SOURCES[2]],
                    "local_hybrid": list(SOURCES[:2])}.get(engine, [SOURCES[0]])
        au = engine == "garageband_au" or (engine == "local_hybrid" and hybrid_au)
        cfg = dict(sources=selected, processors=["apple_au"] if au else [])
    groups = dict(sources=SOURCES, processors=("python_dsp", "apple_au"), agents=agents.ROLES)
    if cfg.keys() - groups.keys() - {"creative_model"}:
        raise ValueError("unknown pipeline field")
    result = {}
    for group, allowed in groups.items():
        values = cfg.get(group, [])
        if not isinstance(values, list) or any(v not in allowed for v in values):
            raise ValueError("invalid pipeline selection")
        result[group] = [v for v in allowed if v in values or v == "python_dsp"]
    if not result["sources"]:
        raise ValueError("select at least one source")
    if "creative_model" in cfg and cfg["creative_model"]:
        model = cfg["creative_model"]
        if not isinstance(model, str) or not agents.CREATIVE_MODEL_RE.fullmatch(model):
            raise ValueError("invalid creative model")
        result["creative_model"] = model
    return result


def _local_api(path, payload=None, timeout=1.2):
    """Direct HTTP connection to the optional local generative audio sidecar."""
    host, port = config.local_audio_endpoint()
    conn = HTTPConnection(host, port, timeout=timeout)
    try:
        body = json.dumps(payload).encode() if payload is not None else None
        conn.request("POST" if body else "GET", path, body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise OSError("local audio server unavailable")
        data = json.loads(response.read(2_000_000))
        if not isinstance(data, dict):
            raise ValueError("invalid local audio response")
        return data
    finally:
        conn.close()


def _ai_status():
    try:
        status = _local_api("/api/status", timeout=1.2)
    except (OSError, HTTPException, ValueError):
        status = {}
    online = bool(status) and status.get("online", status.get("ok", True)) is True
    models = status.get("models", {})
    if isinstance(models, list):
        models = {x.get("id", x.get("name")) if isinstance(x, dict) else x: x
                  for x in models if isinstance(x, (str, dict))}
    availability = {}
    for model in MODELS:
        item = models.get(model) if isinstance(models, dict) else None
        if isinstance(item, dict):
            item = item.get("online", item.get("available", True))
        availability[model] = online and bool(item)
    return dict(online=online, busy=bool(status.get("active_job")), models=availability)


def _components():
    if sys.platform != "darwin" or not Path("/usr/bin/auval").is_file():
        return dict.fromkeys(AU_CODES, False)
    try:
        proc = subprocess.run(["/usr/bin/auval", "-a"], capture_output=True, timeout=1.1)
        codes = set(re.findall(r"^\s*\w+\s+(\w+)\s+appl\b", proc.stdout.decode(errors="replace"), re.M))
    except (OSError, subprocess.SubprocessError):
        codes = set()
    return {name: code in codes for name, code in AU_CODES.items()}


def detect_engines(index_path=None):
    """Read only installed names, counts and boolean capabilities, even on provider errors."""
    deadline = time.monotonic() + 1.2
    ai, au = _PROBES.submit(_ai_status), _PROBES.submit(_components)
    models = _PROBES.submit(agents.detect_agents)
    if sys.platform == "darwin" and APPS.is_dir():
        apps = {name: (APPS / (name + ".app")).is_dir() for name in ("GarageBand", "Logic Pro", "REAPER")}
        apps["Ableton Live"] = any(APPS.glob("Ableton Live*.app"))
    else:
        apps = {name: False for name in ("GarageBand", "Logic Pro", "REAPER", "Ableton Live")}
    swift = sys.platform == "darwin" and bool(shutil.which("swift") and shutil.which("swiftc"))
    rows = sources.AudioRAGIndex(index_path or HOME / "acoustic_index.json").records
    cleared = sum(row["usage_status"] == "commercial_cleared" and not row["contains_tangoflux"] for row in rows)
    configured = bool(sources.load_freesound_config().api_key)
    done, remaining = wait([ai, au, models], timeout=max(0, deadline - time.monotonic()))
    for future in remaining:
        future.cancel()
    status = (ai.result() if ai in done and not ai.exception() else
              dict(online=False, busy=False, models=dict.fromkeys(MODELS, False)))
    components = au.result() if au in done and not au.exception() else dict.fromkeys(AU_CODES, False)
    roles = models.result() if models in done and not models.exception() else agents.detect_agents(probe=False)
    native = swift and SWIFT.is_file() and all(components[k] for k in
             ("AUNBandEQ", "AUReverb2", "AUNewTimePitch", "AUMultiChannelMixer"))
    return dict(freesound_cc0=dict(configured=configured, indexed=len(rows), cleared=cleared),
                apps=apps, swift=swift, swift_renderer=SWIFT.is_file(), apple_au=components, agents=roles,
                local_ai=status,
                engines=dict(freesound_cc0_dsp=True, garageband_au=native,
                             local_acestep=status["online"], local_tangoflux=status["online"],
                             local_hybrid=status["online"] and bool(cleared or configured)))


def usage(recipe):
    layers = recipe["layers"]
    tango = bool(recipe.get("contains_tangoflux") or recipe.get("engine") == "local_tangoflux"
                 or any(x.get("contains_tangoflux") or x["source_id"].startswith("tangoflux:") for x in layers))
    statuses = {x["usage_status"] for x in layers}
    status = ("research_only" if tango or "research_only" in statuses or recipe.get("usage_status") == "research_only" else
              "commercial_cleared" if statuses == {"commercial_cleared"} else "license_review")
    return dict(contains_tangoflux=tango, usage_status=status)


def _cache_ai(result, tmp, cache, provider, prompt, tags, role):
    if result.get("ok") is not True:
        raise ValueError("generation failed")
    path = Path(result["output_wav"]).resolve()
    if path.parent != Path(tmp).resolve() or path.suffix.lower() != ".wav" or not path.is_file():
        raise ValueError("invalid output")
    raw = sources.pcm_wav(sources.decode_audio(path, cache))
    sha = hashlib.sha256(raw).hexdigest()
    tango = provider == "tangoflux"
    target = cache / (("tf_" if tango else "ace_") + sha + ".wav")
    status = "research_only" if tango else "license_review"
    if not target.exists() or not target.with_suffix(".json").exists():
        sources.atomic_write(target, raw)
        sources.save_json(target.with_suffix(".json"), dict(
            source_id=provider + ":" + sha, source_sha256=sha, raw_sha256=sources.file_sha256(path),
            prompt=prompt, tags=tags, usage_status=status, contains_tangoflux=tango))
    record = sources._index_record(target, cache)
    if record["source_sha256"] != sha or record["source_id"] != provider + ":" + sha:
        raise ValueError("changed AI cache file")
    record.update(roles=[role], usage_status=status, contains_tangoflux=tango,
                  match_score=10, tag_matches=len(tags))
    return record


def tango_materials(timeline, cue_mode, tags, home=HOME, prompts=None):
    """Three distinct isolated gestures, generated serially once per batch, never per redraw."""
    cache = Path(home) / "ai_cache"
    cache.mkdir(parents=True, exist_ok=True)
    duration = max(1.2, contracts.tail_limit(timeline) / 1000 + .3)
    tone = " ".join(tags[:18]) or "organic fantasy magic"
    cast = "spell launch, fast directional whoosh with a rounded flick"
    hit = "impact burst, focused punch with a short resonant decay"
    gestures = (hit if cue_mode == "impact" else cast, cast if cue_mode == "cast" else hit)
    defaults = (f"{gestures[1]}, crisp dry close-miked attack, detailed high frequency snap",
                f"{gestures[0]}, textured midrange air displacement, soft pressure swell",
                f"{gestures[1]}, dense low frequency thump, tight bass, tactile weight")
    rows = []
    try:
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            for role, direction in zip(STEMS, defaults):
                prompt = (prompts or {}).get(role) or (
                    f"Isolated game sound effect, {tone}. Single {direction}. No music, speech or ambience.")
                payload = dict(prompt=prompt, duration=duration, steps=30, guidance=4.2,
                               out_dir=tmp, output_name="tf_" + role)
                result = _local_api("/api/sfx/generate", payload, timeout=120)
                rows.append(_cache_ai(result, tmp, cache, "tangoflux", prompt, tags, role))
    except (OSError, HTTPException, ValueError, KeyError, TypeError, sources.SourceError):
        _, port = config.local_audio_endpoint()
        raise ValueError(f"TangoFlux :{port} unavailable, switch to freesound_cc0_dsp") from None
    return rows


def acestep_texture(tags, home=HOME, *, seed=0):
    """One instrumental texture per batch. The local runner's minimum clip is 10s."""
    cache = Path(home) / "ai_cache"
    cache.mkdir(parents=True, exist_ok=True)
    prompt = ("Short magical harmonic swell, isolated resonant chimes, soft orchestral low end, "
              "instrumental, no vocals or percussion. " + " ".join(tags[:18]))
    try:
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            result = _local_api("/api/bgm/generate", dict(prompt=prompt, duration=10, steps=8,
                                seed=seed, out_dir=tmp, output_name="ace_body"), timeout=180)
            return _cache_ai(result, tmp, cache, "acestep", prompt, tags, "body")
    except (OSError, HTTPException, ValueError, KeyError, TypeError, sources.SourceError):
        _, port = config.local_audio_endpoint()
        raise ValueError(f"ACE-Step :{port} unavailable") from None


def _au_binary(home):
    folder = Path(home) / "bin"
    dest = folder / "au_render"
    with _BUILD_LOCK:
        if dest.is_file() and dest.stat().st_mtime_ns >= SWIFT.stat().st_mtime_ns:
            return dest
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            binary = Path(tmp) / "au_render"
            subprocess.run(["swiftc", "-module-cache-path", str(folder / "modules"), str(SWIFT),
                            "-o", str(binary)], capture_output=True, check=True, timeout=120)
            os.replace(binary, dest)
    return dest


def render_au(tracks, scratch, home=HOME, au_params=None):
    """Return a float premaster or None when CoreAudio is unavailable (including exit 69)."""
    if sys.platform != "darwin":
        return None
    import numpy as np
    import soundfile as sf

    pre = 150 * MS
    frames = len(tracks["body"]) + pre
    params = agents.clamp_au(au_params)
    cents = params.pop("body_cents")
    try:
        binary = _au_binary(home)
        with tempfile.TemporaryDirectory(dir=scratch or home) as tmp:
            folder = Path(tmp)
            edits = []
            for role in STEMS:
                name = role + ".wav"
                sf.write(folder / name, np.pad(tracks[role], ((pre, 0), (0, 0))), RATE, subtype="FLOAT")
                edits.append(dict(file=name, cents=cents if role == "body" else 0))
            sources.save_json(folder / "session.json", [dict(name="mix", frames=frames, tracks=edits, **params)])
            proc = subprocess.run([str(binary), tmp], capture_output=True, timeout=30)
            if proc.returncode:
                return None
            audio, rate = sf.read(folder / "mix.caf", always_2d=True)
            if rate == RATE and audio.shape == (frames, 2) and np.isfinite(audio).all() and audio[pre:].any():
                return audio[pre:]
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        pass
    return None


def default_ranges(timeline, duration_ms, cue_mode="pair", *, legacy=False):
    """Authoritative bounds in file time, also used to draw the initial selection."""
    end = min(duration_ms, contracts.tail_limit(timeline))
    times = {f["kind"]: f["t_ms"] for f in timeline["keyframes"]}
    start = 0 if legacy else times.get("anticipation", 0)
    impact = times.get("impact_peak", 0)
    heavy = timeline["loudness_spec"]["category"].startswith(("heavy", "ultimate"))
    if cue_mode != "pair" or not 0 <= start < impact < end:
        start = impact = 0
        cast_end = end
    else:
        cast_end = min(impact, start + min(340, max(140, (impact - start) * .65)))
        end = min(end, impact + 650)
    result = {}
    for name, a, b, fade in (("cast", start, cast_end, 45), ("impact", impact, end, 65)):
        result[name + "_range"] = dict(start_ms=int(a), end_ms=min(round(b), int(duration_ms)),
                                      fade_ms=min(fade, max(1, int((b - a) / 3))),
                                      category=("heavy_" if heavy else "light_") + name)
    return result


def checked_ranges(defaults, duration_ms, cast_range=None, impact_range=None):
    ranges = {}
    for role, requested in (("cast", cast_range), ("impact", impact_range)):
        default = defaults[role + "_range"]
        if requested is None:
            requested = {}
        if not isinstance(requested, dict) or requested.keys() - default.keys():
            raise ValueError("invalid trim fields")
        item = dict(default, **requested)
        a, b, fade = (item[k] for k in ("start_ms", "end_ms", "fade_ms"))
        if (any(type(v) not in (int, float) for v in (a, b, fade))
                or not 0 <= a < b <= duration_ms or b - a < 5
                or ("fade_ms" in requested and not 0 <= fade <= b - a)
                or item["category"] not in ("light_" + role, "heavy_" + role)):
            raise ValueError("invalid trim range or category")
        if "fade_ms" not in requested:
            item["fade_ms"] = min(fade, (b - a) / 3)
        ranges[role] = item
    return ranges


def _cut(audio, item, timeline):
    import numpy as np
    import soundfile as sf
    from . import generator

    x = audio[round(item["start_ms"] * MS):round(item["end_ms"] * MS)]
    # Use the same stereo -20 dB relative onset threshold as meter.measure_audio.
    env = np.max(np.abs(x), axis=1)
    onset = int(np.argmax(env >= env.max() * .1))
    attack = round(1.5 * MS)
    skip = onset - attack if onset > 4 * MS else 0
    x = generator._filter(x[skip:], "highpass", 24)
    ramp = min(attack, len(x))
    x[:ramp] *= (.5 - .5 * np.cos(np.linspace(0, np.pi, ramp)))[:, None]
    generator._fade(x, round(item["fade_ms"] * MS))
    local = contracts.build_vfx_timeline("edit", [dict(kind="anticipation", tick=0)],
                                         duration_ms=len(x) / MS, category=item["category"],
                                         spam_profile=timeline["spam_profile"])
    wav = sources.pcm_wav(generator._master(x, local, 1.65))
    decoded, sr = sf.read(io.BytesIO(wav), always_2d=True)
    check = meter.inspect_audio(decoded, local, sample_rate=sr, final=True)
    m = check["metrics"]
    stats = {k: m[k] for k in ("duration_ms", "onset_ms", "true_peak_dbtp", "clipped_samples",
                               "dc_offset_max_abs", "measurement_mode", "spam_true_peak_dbtp")}
    failed = [r["reason_code"] for r in check["hard_gate"]["rules"] if not r["passed"]]
    stats.update(integrated_lufs=m["lufs"], passed=not failed, failed=failed, selection=item,
                 trimmed_ms=skip / MS, target_lufs=local["loudness_spec"]["target_lufs"])
    return wav, stats


def _archive(path, files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as package:
        for name, content in files.items():
            package.writestr(name, content)
    sources.atomic_write(path, data.getvalue())


def trim_game_pair(wav_path, timeline, output_dir, cast_range=None, impact_range=None,
                   *, recipe=None, cue_mode="pair"):
    timeline = contracts.validate_vfx_timeline(timeline)
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    audio = sources.decode_audio(wav_path, folder)
    duration = len(audio) / MS
    metadata = {}
    if recipe is None:
        metadata = sources._sidecar(Path(wav_path).with_suffix(".json"))
        if metadata.get("layers"):
            recipe = metadata
    if recipe:
        cue_mode = recipe.get("cue_mode", cue_mode)
    defaults = default_ranges(timeline, duration, cue_mode, legacy=bool(recipe and "cue_mode" not in recipe))
    ranges = checked_ranges(defaults, duration, cast_range, impact_range)
    if recipe:
        rights = usage(recipe)
    else:
        tango = sources._tango(wav_path, metadata)
        rights = dict(contains_tangoflux=tango, usage_status="research_only" if tango else "license_review")
    report = dict(**rights, passed=True)
    files = {}
    for role, item in ranges.items():
        files[role + ".wav"], report[role] = _cut(audio, item, timeline)
        report["passed"] &= report[role]["passed"]
    files["trim_report.json"] = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False).encode()
    if report["passed"]:
        for name, content in files.items():
            sources.atomic_write(folder / name, content)
        _archive(folder / "game_pair.zip", files)
    return report


def _archived_stems(recipe, folder):
    """Replay legacy pre-cue-mode edit lists for historical DAW exports."""
    import numpy as np
    import soxr
    from . import generator as g

    timeline = recipe["vfx_timeline"]
    hits = [contracts.tick_to_sample_frame(f["tick"]) for f in timeline["keyframes"]
            if f["kind"] == "impact_peak"] or [0]
    end = round(contracts.tail_limit(timeline) * MS)
    size = min(end, hits[-1] + max(10 * MS, round((end - hits[-1]) * recipe["tail_scale"])))
    tracks, cache = {}, {}
    for layer in recipe["layers"]:
        role = layer["role"]
        track = tracks[role] = np.zeros((size, 2))
        x = g._source_slice(layer, cache, folder)
        shift = round(layer["shift_ms"] * MS)
        if role == "body":
            texture = np.pad(x, ((0, max(0, size - len(x))), (0, 0)), mode="reflect")[:size]
            positions = np.arange(size) / MS
            envelope = np.zeros(size)
            for hit in hits:
                dt = positions - hit / MS
                decay = max(50., (size - hit) / MS * .53)
                curve = np.where(dt < 0, .28, .86 * np.exp(-np.maximum(dt, 0) / decay))
                if layer["reverse"]:
                    curve *= .69 + .31 * np.cos(dt * .061)
                    n = min(105 * MS, len(x))
                    g._add(track, x[:n] * np.linspace(0, .8, n)[:, None] ** 2, max(0, hit - n))
                envelope = np.maximum(envelope, curve)
            for f in timeline["keyframes"]:
                if f["kind"] in ("anticipation", "sustain_tail"):
                    envelope += .22 * np.exp(-.5 * ((positions - f["t_ms"]) / 14) ** 2)
            part = texture * envelope[:, None]
            g._add(track, part, shift)
            if recipe["direction"] == "starlight":
                g._add(track, soxr.resample(part, RATE, RATE / 1.5) * .28, 9 * MS)
        else:
            attack = role == "transient"
            x = x[:(299 if attack else 320) * MS]
            ms = np.arange(len(x)) / MS
            env = .68 * np.exp(-ms / 12) + .32 * np.exp(-ms / 54) if attack else np.exp(-ms / 99)
            part = x * env[:, None]
            n = min(len(x), 6 * MS)
            part[-n:] *= np.linspace(1, 0, n)[:, None]
            for hit in hits:
                g._add(track, part, max(0, hit - 5 * MS // 2) + shift)
            if attack and hits[0] > 5 * MS:
                pickup = part[:30 * MS].copy()
                n = min(len(pickup), 10 * MS)
                pickup[-n:] *= np.linspace(1, 0, n)[:, None]
                g._add(track, pickup * .36, 0)
        g._fade(track, min(60 * MS, size // 5))
    return tracks


def export_daw_stems(recipe, output_dir):
    """Replay hash-checked sources without bus compression, AU, reverb or limiting."""
    import numpy as np
    from . import generator

    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    tracks = (generator._dry_tracks(recipe, {}, folder) if "cue_mode" in recipe
              else _archived_stems(recipe, folder))
    for edit in [recipe.get("mutation", {}), *recipe["patches"]]:
        timing = {k: v for k, v in edit.items() if k in ("trim_leading_ms", "shift_ms", "fade_tail_to_ms")}
        if timing:
            tracks = {k: generator._process_patch(x, timing) for k, x in tracks.items()}
    gain = .96 / max(1., *(float(np.abs(x).max()) for x in tracks.values()))
    files = {f"{i:02d}_{name}.wav": sources.pcm_wav(tracks[name] * gain)
             for i, name in enumerate(STEMS, 1)}
    rights = usage(recipe)
    files["README_DAW.txt"] = (
        "DAW Stems (GarageBand / Logic / REAPER / Ableton) · 48 kHz · Stereo PCM16\n"
        "Drag all 3 WAV files to bar 1 / sample 0 on separate tracks (01 transient, 02 body, 03 sub).\n"
        "Disable tempo-follow / auto-stretch. Relative gains and sample alignment are preserved dry.\n"
        f"Usage: {rights['usage_status']}\nTangoFlux: {rights['contains_tangoflux']}\n")
    _archive(folder / "daw_stems.zip", files)
    return dict(file="daw_stems.zip", **rights)
