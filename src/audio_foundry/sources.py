"""CC0 acquisition, audio decoding, procedural starter pack and local acoustic RAG index."""
import base64
from dataclasses import dataclass, field
import hashlib
from http.client import HTTPException
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import wave

from . import HOME, config
from .contracts import BANDS, SAMPLE_RATE_HZ as RATE
from .meter import integrated_lufs, measure_audio

API = "https://freesound.org/apiv2/"
FIELDS = ("id", "name", "url", "username", "license", "tags", "duration", "previews", "gen_ai_preference")
AUDIO_TYPES = {".wav", ".ogg", ".flac", ".mp3", ".m4a", ".aif", ".aiff", ".opus"}


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def save_json(path, value, *, exclusive=False):
    path = Path(path)
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
    if exclusive:
        with path.open("xb") as out:
            out.write(encoded)
    else:
        atomic_write(path, encoded)


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def pcm_wav(audio):
    """Always write a new fmt/data-only RIFF. No tags or source chunks survive."""
    import numpy as np

    if audio.ndim != 2 or audio.shape[1] != 2 or not np.isfinite(audio).all():
        raise ValueError("invalid PCM")
    pcm = np.clip(np.rint(audio * 32768.), -32768, 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams((2, 2, RATE, 0, "NONE", ""))
        out.writeframes(pcm.tobytes())
    return buf.getvalue()


@dataclass(frozen=True)
class FreesoundConfig:
    api_key: str = field(default="", repr=False)
    redirect_uri: str = ""
    client_id: str = ""


@dataclass(frozen=True, repr=False)
class OAuthTokens:
    access_token: str
    refresh_token: str
    expires_in: int


def load_freesound_config():
    names = ("FREESOUND_API_KEY", "FREESOUND_REDIRECT_URI", "FREESOUND_CLIENT_ID")
    values = config.read_env_file(config.config_dir() / "freesound.env", names)
    local_env = config.read_env_file(Path.cwd() / ".env", names)
    merged = {**local_env, **values}
    return FreesoundConfig(*(os.getenv(k, merged.get(k, "")).strip() for k in names))


class SourceError(RuntimeError):
    pass


class _Redirect(HTTPRedirectHandler):
    """Never forward credentials when a download redirects to a storage host."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https" or req.get_method() != "GET":
            raise SourceError("unexpected redirect")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected and urlsplit(newurl).netloc != urlsplit(req.full_url).netloc:
            redirected.remove_header("Authorization")
        return redirected


def _request(url, *, authorization=None, form=None, binary=False):
    try:
        data = urlencode(form).encode() if form else None
        req = Request(url, data=data, headers={"Authorization": authorization} if authorization else {})
        with build_opener(_Redirect()).open(req, timeout=8) as response:
            limit = (96 if binary else 4) * 1024 ** 2
            payload = response.read(limit + 1)
            if len(payload) <= limit:
                return payload if binary else json.loads(payload)
    except (HTTPException, OSError, ValueError, RuntimeError, TypeError):
        pass
    # Do not attach the transport exception or response body to an API error.
    raise SourceError("Freesound request failed")


def _pkce(code_verifier):
    cfg = load_freesound_config()
    if not cfg.client_id or cfg.client_id == cfg.api_key or not cfg.redirect_uri:
        raise SourceError("OAuth requires FREESOUND_CLIENT_ID and FREESOUND_REDIRECT_URI")
    if not isinstance(code_verifier, str) or not re.fullmatch(r"[a-zA-Z0-9._~-]{43,128}", code_verifier):
        raise ValueError("invalid PKCE verifier")
    return {"client_id": cfg.client_id, "redirect_uri": cfg.redirect_uri}


def build_oauth_authorize_url(state, code_verifier):
    """The callback must compare state to its session before exchanging the code."""
    params = _pkce(code_verifier)
    if not isinstance(state, str) or not state:
        raise ValueError("missing OAuth state")
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    params.update(response_type="code", state=state, code_challenge=challenge, code_challenge_method="S256")
    return API + "oauth2/authorize/?" + urlencode(params)


def exchange_oauth_code(code, code_verifier):
    params = _pkce(code_verifier)
    params.update(grant_type="authorization_code", code=code, code_verifier=code_verifier)
    result = _request(API + "oauth2/access_token/", form=params)
    if not isinstance(result, dict) or not result.get("access_token"):
        raise SourceError("OAuth exchange failed")
    return OAuthTokens(result["access_token"], result.get("refresh_token", ""), result.get("expires_in", 0))


def _cc0(license_text):
    return isinstance(license_text, str) and bool(re.fullmatch(
        r"(?:Creative Commons 0|https?://(?:www\.)?creativecommons\.org/publicdomain/zero/1\.0/?)",
        license_text.strip(), re.I))


def _preview_url(url):
    if not isinstance(url, str):
        return False
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.hostname and
            (parts.hostname == "freesound.org" or parts.hostname.endswith(".freesound.org"))
            and not parts.username and not parts.password and not parts.query and not parts.fragment)


def _metadata(sound):
    if (not isinstance(sound, dict) or not _cc0(sound.get("license"))
            or type(sound.get("id")) is not int or sound["id"] <= 0):
        raise ValueError("expected a CC0 sound with numeric id")
    meta = {key: sound.get(key) for key in FIELDS}
    if not isinstance(meta["tags"], list) or not all(isinstance(tag, str) for tag in meta["tags"]):
        meta["tags"] = []
    previews = meta["previews"] if isinstance(meta["previews"], dict) else {}
    meta["previews"] = {k: v for k, v in previews.items() if k.startswith("preview-") and _preview_url(v)}
    return meta


def search_freesound_cc0(query, min_duration=.08, max_duration=4.5, page_size=15):
    cfg = load_freesound_config()
    if not cfg.api_key:
        return []
    if not 0 <= min_duration <= max_duration or not 1 <= page_size <= 150:
        raise ValueError("invalid search range")
    params = dict(query=query, page_size=page_size, fields=",".join(FIELDS),
                  filter=f'license:"Creative Commons 0" duration:[{min_duration} TO {max_duration}]')
    result = _request(API + "search/?" + urlencode(params), authorization="Token " + cfg.api_key)
    rows = result.get("results") if isinstance(result, dict) else None
    valid = []
    for row in rows if isinstance(rows, list) else []:
        try:
            meta = _metadata(row)
            if min_duration <= meta["duration"] <= max_duration:
                valid.append(meta)
        except (ValueError, TypeError):
            continue
    return valid[:page_size]


_PYAV = """
import av, sys
with av.open(sys.argv[1]) as src:
    converter = av.AudioResampler(format='flt', layout='stereo', rate=48000)
    for frame in src.decode(audio=0):
        for out in converter.resample(frame):
            sys.stdout.buffer.write(bytes(out.planes[0])[:8*out.samples])
    for out in converter.resample(None):
        sys.stdout.buffer.write(bytes(out.planes[0])[:8*out.samples])
"""


def _decoder_run(args):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env={k: v for k, v in os.environ.items()
                               if not k.upper().startswith(("FREESOUND_", "GEMINI_", "GOOGLE_"))},
                          timeout=60, check=True).stdout


def _afconvert(path, scratch):
    import soundfile as sf

    if not Path("/usr/bin/afconvert").is_file():
        raise FileNotFoundError("afconvert unavailable")
    Path(scratch).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        wav = Path(tmp) / "decoded.wav"
        _decoder_run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@48000", "-c", "2",
                      str(path), str(wav)])
        return sf.read(wav, always_2d=True)


def _ffmpeg(path):
    import numpy as np

    binary = shutil.which("ffmpeg")
    if not binary:
        raise FileNotFoundError("ffmpeg unavailable")
    data = _decoder_run([
        binary, "-v", "error", "-i", str(path),
        "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "2", "-ar", str(RATE), "pipe:1"
    ])
    return np.frombuffer(data, dtype="<f4").reshape(-1, 2).astype(float), RATE


def _pyav(path):
    import numpy as np

    python_bin = config.pyav_python()
    if python_bin:
        data = _decoder_run([python_bin, "-B", "-c", _PYAV, str(path)])
        return np.frombuffer(data, dtype="<f4").reshape(-1, 2).astype(float), RATE
    import av  # optional dependency

    chunks = []
    with av.open(str(path)) as src:
        converter = av.AudioResampler(format="flt", layout="stereo", rate=RATE)
        for frame in src.decode(audio=0):
            for out in converter.resample(frame):
                chunks.append(bytes(out.planes[0])[:8 * out.samples])
        for out in converter.resample(None):
            chunks.append(bytes(out.planes[0])[:8 * out.samples])
    return np.frombuffer(b"".join(chunks), dtype="<f4").reshape(-1, 2).astype(float), RATE


def decode_audio(path, scratch=None):
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly

    path = Path(path).resolve()
    for decode in (lambda: sf.read(path, always_2d=True),
                   lambda: _afconvert(path, scratch or HOME),
                   lambda: _ffmpeg(path),
                   lambda: _pyav(path)):
        try:
            audio, sr = decode()
            if not len(audio) or not np.isfinite(audio).all() or sr <= 0:
                continue
            if audio.shape[1] == 1:
                audio = np.repeat(audio, 2, axis=1)
            if sr != RATE:
                gcd = math.gcd(sr, RATE)
                audio = resample_poly(audio, RATE // gcd, sr // gcd, axis=0)
            return np.ascontiguousarray(audio[:, :2], dtype=np.float64)
        except (OSError, RuntimeError, ValueError, ImportError, subprocess.SubprocessError):
            continue
    raise SourceError("no decoder accepted the audio")


def _download(meta, cache_dir, tokens=None):
    meta = _metadata(meta)
    folder = Path(cache_dir).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    sound_id = meta["id"]
    variant = "original" if tokens else "preview"
    wav = folder / f"fs_{sound_id}_{variant}.wav"
    sidecar = wav.with_suffix(".json")
    cached = _sidecar(sidecar)
    if (wav.is_file() and cached.get("source_sha256") == file_sha256(wav)
            and cached.get("source") == meta and cached.get("raw_sha256")):
        return cached
    if tokens:
        urls = [("original", API + f"sounds/{sound_id}/download/")]
    else:
        urls = [(k, meta["previews"].get(k)) for k in ("preview-hq-ogg", "preview-hq-mp3")]
    for fmt, url in urls:
        if not url:
            continue
        try:
            raw = _request(url, binary=True, authorization="Bearer " + tokens.access_token if tokens else None)
            suffix = Path(meta["name"] or "").suffix.lower() if tokens else "." + fmt.split("-")[-1]
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                original = Path(tmp) / ("source" + (suffix if suffix in AUDIO_TYPES else ".bin"))
                original.write_bytes(raw)
                audio = decode_audio(original, tmp)
            raw_lufs = integrated_lufs(audio)[0]
            if raw_lufs is None:
                continue
        except SourceError:
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if tokens:
            # Preserve the actual original as well as the standardized working copy.
            atomic_write(folder / (digest + ".original"), raw)
        atomic_write(wav, pcm_wav(audio / max(1., float(abs(audio).max()) / .999)))
        record = dict(source=meta, source_id=f"freesound:{sound_id}", path=str(wav), format=fmt,
                      source_sha256=file_sha256(wav), raw_sha256=digest, raw_lufs=raw_lufs,
                      usage_status="commercial_cleared", contains_tangoflux=_tango(wav, meta))
        if record["contains_tangoflux"]:
            record["usage_status"] = "research_only"
        save_json(sidecar, record)
        return record
    raise SourceError("no usable CC0 download")


def download_freesound_preview(sound_meta, cache_dir=HOME / "freesound_cache"):
    return _download(sound_meta, cache_dir)


def download_freesound_original(sound_meta, tokens, cache_dir=HOME / "freesound_cache"):
    return _download(sound_meta, cache_dir, tokens)


def _sidecar(path):
    try:
        data = json.loads(Path(path).read_bytes())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _tango(path, metadata):
    text = (str(path) + json.dumps(metadata, ensure_ascii=False)).lower()
    # Ignore the name of the boolean flag itself.
    text = text.replace('"contains_tangoflux"', "")
    return bool(metadata.get("contains_tangoflux") or "tango" in text or "tf_" in text)


def _roles(m, text):
    roles = []
    if m["duration_ms"] <= 350 or (m["peak_ms"] < 100 and m["crest_factor_db"] > 7):
        roles.append("transient")
    if m["mid_150_2500hz"] > .15 or m["duration_ms"] > 300:
        roles.append("body")
    if m[BANDS[0]] >= .32:
        roles.append("sub")
    if "loop" in text or m["duration_ms"] > 1800 and m["crest_factor_db"] < 14:
        roles.append("loop")
    return roles or ["body"]


def _index_record(path, scratch):
    meta = _sidecar(path.with_suffix(".json"))
    source = meta.get("source", meta)
    if not isinstance(source, dict):
        source = {}
    digest = file_sha256(path)
    tango = _tango(path, meta)
    status = meta.get("usage_status", "license_review")
    if status not in ("research_only", "commercial_cleared", "license_review"):
        status = "license_review"
    if _cc0(source.get("license")) and status != "research_only":
        status = "commercial_cleared"
    if tango or meta.get("source_sha256", digest) != digest:
        status = "research_only" if tango else "license_review"
    m = measure_audio(decode_audio(path, scratch))
    if m["lufs"] is None:
        raise SourceError("silent source")
    tags = source.get("tags", [])
    words = " ".join([path.parent.name, path.stem, str(source.get("name", "")),
                      " ".join(map(str, tags)) if isinstance(tags, list) else ""]).lower()
    fallback = "local:" + hashlib.sha256(str(path).encode()).hexdigest()[:24]
    return dict(path=str(path), source_id=str(meta.get("source_id") or fallback), source_sha256=digest,
                raw_sha256=meta.get("raw_sha256") or digest, usage_status=status, contains_tangoflux=tango,
                tags=re.findall(r"[^\W_]+", words), roles=_roles(m, words),
                **{key: m[key] for key in (*BANDS, "duration_ms", "onset_ms", "peak_ms",
                                           "true_peak_dbtp", "lufs", "spectral_centroid_hz", "crest_factor_db")})


def generate_starter_pack(dest_dir):
    """Synthesize a self-contained CC0 procedural starter corpus (12 stereo 48 kHz WAVs).

    Allows immediate offline out-of-the-box evaluation without external API keys or
    bundled binary audio blobs in git.
    """
    import numpy as np
    from scipy.signal import butter, sosfilt

    folder = Path(dest_dir).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    ms = RATE // 1000

    def bp(x, lo, hi):
        return sosfilt(butter(4, [lo, hi], btype="bandpass", fs=RATE, output="sos"), x, axis=0)

    def lp(x, hz):
        return sosfilt(butter(4, hz, btype="lowpass", fs=RATE, output="sos"), x, axis=0)

    def hp(x, hz):
        return sosfilt(butter(4, hz, btype="highpass", fs=RATE, output="sos"), x, axis=0)

    def stereo_noise(rng, n):
        return np.column_stack((rng.standard_normal(n), rng.standard_normal(n)))

    def norm_stereo(x, peak=0.78):
        x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
        m = float(np.abs(x).max())
        return x * (peak / max(m, 1e-9))

    specs = [
        ("fire_whoosh_body", ["fire", "flame", "whoosh", "warm", "soft"], 900, "fire_whoosh"),
        ("fire_crackle_transient", ["fire", "flame", "ember", "burst", "snap"], 260, "fire_snap"),
        ("fire_boom_sub", ["fire", "heavy", "boom", "impact", "warm"], 720, "sub_boom"),
        ("ice_shatter_transient", ["ice", "crystal", "glass", "frost", "shatter"], 280, "ice_snap"),
        ("ice_shimmer_body", ["ice", "crystal", "frost", "magic", "sparkle"], 880, "ice_body"),
        ("thunder_crack_transient", ["thunder", "lightning", "spark", "crackle", "metal"], 300, "thunder_snap"),
        ("thunder_rumble_sub", ["thunder", "heavy", "boom", "impact", "stone"], 820, "thunder_sub"),
        ("wind_gust_body", ["wind", "gust", "whoosh", "soft", "gentle"], 950, "wind_body"),
        ("magic_chime_body", ["magic", "sparkle", "chime", "warm", "gentle"], 860, "magic_body"),
        ("metal_clang_transient", ["metal", "impact", "spark", "hit", "mech"], 250, "metal_snap"),
        ("wood_knock_transient", ["wood", "stone", "impact", "punch"], 240, "wood_snap"),
        ("deep_impact_sub", ["heavy", "boom", "impact", "sub", "punch"], 680, "deep_sub"),
    ]
    created = []
    for idx, (stem, tags, dur_ms, kind) in enumerate(specs):
        wav_path = folder / f"{stem}.wav"
        meta_path = wav_path.with_suffix(".json")
        if wav_path.is_file() and meta_path.is_file():
            created.append(wav_path)
            continue
        rng = np.random.default_rng(1000 + idx * 97)
        n = dur_ms * ms
        t = np.arange(n) / RATE
        if kind == "fire_whoosh":
            noise = stereo_noise(rng, n)
            env = np.exp(-((t - 0.14) / 0.19) ** 2) * 0.6 + np.exp(-t / 0.34) * 0.5
            x = bp(noise, 180, 2200) * env[:, None] + lp(noise, 240) * (np.exp(-t / 0.28) * 0.65)[:, None]
        elif kind == "fire_snap":
            noise = stereo_noise(rng, n)
            env = np.exp(-t / 0.025) + 0.35 * np.exp(-t / 0.085)
            x = bp(noise, 650, 5200) * env[:, None]
        elif kind == "sub_boom":
            freq = 115 * np.exp(-t / 0.12) + 42
            phase = 2 * np.pi * np.cumsum(freq) / RATE
            tone = np.sin(phase)
            env = np.exp(-t / 0.19) * (1 - np.exp(-t / 0.004))
            x = np.column_stack((tone, tone * 0.96)) * env[:, None] + lp(stereo_noise(rng, n), 130) * (env * 0.25)[:, None]
        elif kind == "ice_snap":
            noise = hp(stereo_noise(rng, n), 2200) * np.exp(-t / 0.032)[:, None]
            partials = sum(np.sin(2 * np.pi * f * t + i) * np.exp(-t / (0.045 + 0.01 * i))
                           for i, f in enumerate((2180, 3310, 4760, 6120)))
            x = noise * 0.45 + np.column_stack((partials, partials * 0.92)) * 0.35
        elif kind == "ice_body":
            chimes = sum(np.sin(2 * np.pi * f * t + i * 0.7) * np.exp(-t / (0.28 + 0.04 * i))
                         for i, f in enumerate((740, 1110, 1480, 2220)))
            air = bp(stereo_noise(rng, n), 900, 4600) * np.exp(-t / 0.26)[:, None]
            x = np.column_stack((chimes, np.roll(chimes, 19))) * 0.3 + air * 0.5
        elif kind == "thunder_snap":
            noise = bp(stereo_noise(rng, n), 420, 6200)
            burst = np.exp(-t / 0.018) + 0.5 * np.exp(-np.maximum(0, t - 0.045) / 0.04) * (t >= 0.045)
            x = noise * burst[:, None]
        elif kind == "thunder_sub":
            freq = 92 * np.exp(-t / 0.16) + 34
            phase = 2 * np.pi * np.cumsum(freq) / RATE
            rumble = lp(stereo_noise(rng, n), 140)
            env = np.exp(-t / 0.26) * (1 - np.exp(-t / 0.005))
            x = (np.column_stack((np.sin(phase), np.sin(phase + 0.12))) * 0.65 + rumble * 0.55) * env[:, None]
        elif kind == "wind_body":
            noise = bp(stereo_noise(rng, n), 220, 1900)
            mod = 0.55 + 0.45 * np.sin(2 * np.pi * 2.4 * t)
            env = (1 - np.exp(-t / 0.06)) * np.exp(-t / 0.38)
            x = noise * (env * mod)[:, None]
        elif kind == "magic_body":
            chord = sum(np.sin(2 * np.pi * f * t + i * 0.4) * np.exp(-t / (0.30 + 0.03 * i))
                        for i, f in enumerate((523.25, 659.25, 783.99, 1046.5, 1318.5)))
            shimmer = bp(stereo_noise(rng, n), 600, 3400) * np.exp(-t / 0.24)[:, None]
            x = np.column_stack((chord, np.roll(chord, 29))) * 0.24 + shimmer * 0.3
        elif kind == "metal_snap":
            ring = sum(np.sin(2 * np.pi * f * t) * np.exp(-t / (0.055 + 0.015 * i))
                       for i, f in enumerate((540, 1185, 2040, 3420)))
            hit = bp(stereo_noise(rng, n), 500, 4800) * np.exp(-t / 0.014)[:, None]
            x = np.column_stack((ring, np.roll(ring, 11))) * 0.35 + hit * 0.65
        elif kind == "wood_snap":
            tone = np.sin(2 * np.pi * (380 * np.exp(-t / 0.03) + 190) * t) * np.exp(-t / 0.04)
            knock = bp(stereo_noise(rng, n), 240, 1800) * np.exp(-t / 0.022)[:, None]
            x = np.column_stack((tone, tone * 0.94)) * 0.55 + knock * 0.55
        else:  # deep_sub
            freq = 135 * np.exp(-t / 0.09) + 46
            phase = 2 * np.pi * np.cumsum(freq) / RATE
            env = np.exp(-t / 0.16) * (1 - np.exp(-t / 0.003))
            x = np.column_stack((np.sin(phase), np.sin(phase))) * env[:, None]
        raw = pcm_wav(norm_stereo(x))
        atomic_write(wav_path, raw)
        sha = hashlib.sha256(raw).hexdigest()
        save_json(meta_path, dict(
            source_id="starter:" + stem,
            source_sha256=sha,
            raw_sha256=sha,
            usage_status="commercial_cleared",
            contains_tangoflux=False,
            source=dict(
                name=stem.replace("_", " "),
                license="Creative Commons 0",
                tags=tags,
            ),
        ))
        created.append(wav_path)
    return created


def ensure_starter_pack(home):
    dest = Path(home).resolve() / "starter_pack"
    return generate_starter_pack(dest)


def default_roots(home):
    home = Path(home).resolve()
    roots = list(config.library_dirs())
    roots.extend([home / "freesound_cache", home / "uploads", home / "starter_pack"])
    return roots


class AudioRAGIndex:
    """Incremental scan. Explicit roots restrict the corpus, including on a rescan."""
    def __init__(self, index_path=HOME / "acoustic_index.json"):
        self.path = Path(index_path).resolve()
        self.records = _sidecar(self.path).get("sources", [])

    def scan(self, roots=None, *, append=False):
        home = self.path.parent
        home.mkdir(parents=True, exist_ok=True)
        if roots is None:
            roots = default_roots(home)
        if isinstance(roots, (str, Path)):
            roots = [roots]
        previous = {r["path"]: r for r in self.records}
        records = previous.copy() if append else {}
        for root in map(Path, roots):
            if not root.exists():
                continue
            paths = [root] if root.is_file() else sorted(root.rglob("*"))
            for path in paths:
                if path.name.startswith(".") or path.suffix.lower() not in AUDIO_TYPES or not path.is_file():
                    continue
                path = path.resolve()
                key, sidecar = str(path), path.with_suffix(".json")
                try:
                    stamp = [path.stat().st_mtime_ns, path.stat().st_size,
                             file_sha256(sidecar) if sidecar.is_file() else ""]
                    record = previous.get(key)
                    if not record or record["stamp"] != stamp or record["source_sha256"] != file_sha256(path):
                        record = dict(_index_record(path, home), stamp=stamp)
                    records[key] = record
                except (OSError, SourceError, ValueError):
                    records.pop(key, None)
        self.records = sorted(records.values(), key=lambda r: r["path"])
        save_json(self.path, {"sources": self.records})
        return self.records

    def query_sources(self, intent_tags, role, exclude_source_ids=(), exclude_sha256s=(),
                      commercial_only=False, limit=12):
        if role not in ("transient", "body", "sub", "loop"):
            raise ValueError("invalid acoustic role")
        tags = set(t.lower() for t in (intent_tags.split() if isinstance(intent_tags, str) else intent_tags))
        ids, hashes = set(exclude_source_ids), set(exclude_sha256s)
        matches = []
        for r in self.records:
            if r["source_id"] in ids or r["source_sha256"] in hashes or r["raw_sha256"] in hashes:
                continue
            if commercial_only and (r["usage_status"] != "commercial_cleared" or r["contains_tangoflux"]):
                continue
            words = set(r["tags"])
            overlap = sum(any(w.startswith(t) for w in words) for t in tags)
            score = 3 * (role in r["roles"]) + 2 * overlap + (r["usage_status"] == "commercial_cleared")
            if role == "sub":
                score += 5 * r[BANDS[0]]
            matches.append(dict(r, match_score=score, tag_matches=overlap))
        matches.sort(key=lambda r: (-r["match_score"], r["source_id"]))
        unique = {}
        for row in matches:
            unique.setdefault(row["source_sha256"], row)
        return list(unique.values())[:max(0, limit)]


def scan_sources(index_path=HOME / "acoustic_index.json", roots=None):
    return AudioRAGIndex(index_path).scan(roots)
