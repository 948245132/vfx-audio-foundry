"""Canonical JSON documents shared by the workbench, renderer and QA.

Windows are signed [earliest, latest] in ms relative to a keyframe. All time
coordinates (including the tail deadline) are relative to the start of the clip.
"""
from dataclasses import asdict, dataclass
import copy
import math
import re

TICK_RATE_HZ = 240
SAMPLE_RATE_HZ = 48000
SAMPLES_PER_TICK = SAMPLE_RATE_HZ // TICK_RATE_HZ
METER_PROFILE = "bs1770_5_sfx_v1"
DEFAULT_PROFILE = "godot_combat.v1"
POOLS = ("safe", "variant", "wildcard")
QUOTAS = dict(zip(POOLS, (4, 4, 2)))
ROUTES = ("PROMOTE_TO_ARENA", "AUTO_PATCH_PYTHON", "REJECT_REGEN")
WEIGHTS = {"Sync": .30, "Semantic": .25, "Punch": .20, "Fatigue": .15, "Diversity": .10}
BANDS = ("sub_low_20_150hz", "mid_150_2500hz", "harsh_high_2500_8000hz", "air_8000_20000hz")
WINDOWS = {"anticipation": (-30, 30), "impact_peak": (-8, 12),
           "sustain_tail": (-60, 60), "fade_out": (-120, 10)}


@dataclass(frozen=True)
class RuntimeProfile:
    targets: dict
    max_true_peak_dbtp: float
    max_onset_ms: float
    tolerance_lu: float = 1.5
    final_tolerance_lu: float = 0.5


RUNTIME_PROFILES = {
    DEFAULT_PROFILE: RuntimeProfile({
        "light_cast": -26., "movement": -24., "light_impact": -23., "heavy_cast": -21.,
        "heavy_impact": -19., "ultimate": -16., "charge_loop": -32., "channel_loop": -31.,
    }, -1.5, 5.),
    "generic.v1": RuntimeProfile({"default": -14.}, -1., 25.),
}


@dataclass(frozen=True)
class SpamProfile:
    count: int = 40
    interval_ms: tuple = (220., 250.)
    pitch_range: tuple = (.94, 1.06)
    max_voices: int = 6
    seed: int = 0


@dataclass(frozen=True)
class Keyframe:
    kind: str
    tick: int
    t_ms: float
    sync_window_ms: list


def _number(value, low=0, high=math.inf):
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        raise ValueError("expected finite number in range")
    return value


def _integer(value, low=0, high=math.inf):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("expected integer in range")
    return value


def tick_to_sample_frame(tick):
    return _integer(tick) * SAMPLES_PER_TICK


def tick_to_ms(tick):
    return _integer(tick) * 1000 / TICK_RATE_HZ


def loudness_spec(runtime_profile=DEFAULT_PROFILE, category=None):
    if not isinstance(runtime_profile, str) or runtime_profile not in RUNTIME_PROFILES:
        raise ValueError("unknown runtime_profile")
    profile = RUNTIME_PROFILES[runtime_profile]
    if category is None:
        category = next(iter(profile.targets))
    if not isinstance(category, str) or category not in profile.targets:
        raise ValueError("unknown loudness category")
    limits = asdict(profile)
    del limits["targets"]
    return dict(limits, category=category, target_lufs=profile.targets[category])


def normalize_spam_profile(profile=None):
    result = asdict(SpamProfile())
    if profile is not None:
        if not isinstance(profile, dict) or profile.keys() - result.keys():
            raise ValueError("invalid spam_profile")
        result.update(profile)
    _integer(result["count"], 1, 200)
    _integer(result["max_voices"], 1, 64)
    _integer(result["seed"])
    for key, low, high in (("interval_ms", 0, 2000), ("pitch_range", .25, 4)):
        pair = result[key]
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(key)
        result[key] = [_number(pair[0], low, high), _number(pair[1], pair[0], high)]
    return result


def normalize_keyframes(keyframes):
    """Accept tick, or quantize an ms-only input. Reject contradictory pairs."""
    if not isinstance(keyframes, (list, tuple)) or not keyframes:
        raise ValueError("keyframes required")
    frames = []
    for frame in keyframes:
        if not isinstance(frame, dict) or set(frame) - {"kind", "type", "tick", "t_ms", "sync_window_ms"}:
            raise ValueError("invalid keyframe fields")
        kind = frame.get("kind", frame.get("type"))
        if not isinstance(kind, str) or kind not in WINDOWS or frame.get("type", kind) != kind:
            raise ValueError("unknown keyframe kind")
        if "tick" in frame:
            tick = _integer(frame["tick"])
            if "t_ms" in frame and abs(_number(frame["t_ms"]) - tick_to_ms(tick)) > .001:
                raise ValueError("tick and t_ms disagree")
        else:
            tick = round(_number(frame.get("t_ms")) * TICK_RATE_HZ / 1000)
        window = frame.get("sync_window_ms", WINDOWS[kind])
        if isinstance(window, dict) and set(window) == {"early_ms", "late_ms"}:
            window = [-_number(window["early_ms"]), window["late_ms"]]
        if not isinstance(window, (list, tuple)) or len(window) != 2:
            raise ValueError("expected [early, late] sync_window_ms")
        bounds = [_number(window[0], -math.inf, 0), _number(window[1])]
        frames.append(asdict(Keyframe(kind, tick, tick_to_ms(tick), bounds)))
    if len({(f["kind"], f["tick"]) for f in frames}) != len(frames):
        raise ValueError("duplicate keyframe")
    return sorted(frames, key=lambda f: f["tick"])


def build_vfx_timeline(vfx_id="cue", keyframes=None, *, description="", duration_ms=None,
                       runtime_profile=DEFAULT_PROFILE, category=None, max_safe_tail_ms=None,
                       spam_profile=None):
    if not isinstance(vfx_id, str) or not vfx_id.strip() or not isinstance(description, str):
        raise ValueError("invalid vfx_id or description")
    if keyframes is None:
        keyframes = [{"kind": "impact_peak", "tick": 0}]
    frames = normalize_keyframes(keyframes)
    if duration_ms is None:
        duration_ms = max(600., frames[-1]["t_ms"] + 300.)
    _number(duration_ms, max(1., frames[-1]["t_ms"]))
    if max_safe_tail_ms is None:
        max_safe_tail_ms = duration_ms
    _number(max_safe_tail_ms, 1.)
    last = min([duration_ms, max_safe_tail_ms] +
               [f["t_ms"] for f in frames if f["kind"] == "fade_out"])
    if sum(f["kind"] == "fade_out" for f in frames) > 1 or last <= 0:
        raise ValueError("invalid fade_out")
    if any(f["t_ms"] >= last for f in frames if f["kind"] == "impact_peak"):
        raise ValueError("impact outside audible range")
    return dict(schema_version="vfx_timeline.v1", vfx_id=vfx_id, description=description,
                runtime_profile=runtime_profile, tick_rate_hz=TICK_RATE_HZ,
                sample_rate_hz=SAMPLE_RATE_HZ, duration_ms=duration_ms, max_safe_tail_ms=max_safe_tail_ms,
                loudness_spec=loudness_spec(runtime_profile, category), keyframes=frames,
                spam_profile=normalize_spam_profile(spam_profile))


def tail_limit(timeline):
    return min([timeline["duration_ms"], timeline["max_safe_tail_ms"]] +
               [f["t_ms"] for f in timeline["keyframes"] if f["kind"] == "fade_out"])


# The same closed object definitions drive schema export and runtime validation.
def _obj(**properties):
    return {"type": "object", "additionalProperties": False, "properties": properties,
            "required": list(properties)}


def _array(items, size=None):
    schema = {"type": "array", "items": items}
    if size is not None:
        schema.update(minItems=size, maxItems=size)
    return schema


_NUM = {"type": "number"}
_POS = {"type": "number", "minimum": 0}
_NULLABLE = {"type": ["number", "null"]}
_TEXT = {"type": "string", "minLength": 1}
_SHA = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
_BOOL = {"type": "boolean"}
_INT = {"type": "integer", "minimum": 0}
_PAIR = _array(_NUM, 2)
_FRAME = _obj(kind={"enum": list(WINDOWS)}, tick=_INT, t_ms=_POS, sync_window_ms=_PAIR)
_TIMELINE = _obj(
    schema_version={"const": "vfx_timeline.v1"}, vfx_id=_TEXT, description={"type": "string"},
    runtime_profile={"enum": list(RUNTIME_PROFILES)}, tick_rate_hz={"const": TICK_RATE_HZ},
    sample_rate_hz={"const": SAMPLE_RATE_HZ}, duration_ms=_POS, max_safe_tail_ms=_POS,
    keyframes=dict(_array(_FRAME), minItems=1),
    loudness_spec=_obj(category=_TEXT, target_lufs=_NUM, max_onset_ms=_POS,
                       max_true_peak_dbtp=_NUM, tolerance_lu=_POS, final_tolerance_lu=_POS),
    spam_profile=_obj(count=_INT, max_voices=_INT, interval_ms=_PAIR, pitch_range=_PAIR, seed=_INT),
)
_RULE = _obj(rule_id=_TEXT, observed={}, expected={}, passed=_BOOL, repairable=_BOOL, reason_code=_TEXT)
_GATE = _obj(passed=_BOOL, repairable=_BOOL, rules=dict(_array(_RULE), minItems=5))
_SYNC = _obj(**_FRAME["properties"], peak_ms=_NULLABLE, peak_delta_vs_vfx_ms=_NULLABLE,
             in_window=_BOOL)
_METRICS = _obj(
    measurement_mode={"enum": ["padded_400ms_proxy", "integrated"]},
    duration_ms=_POS, lufs=_NULLABLE, true_peak_dbtp=_NULLABLE, sample_peak_dbfs=_NULLABLE,
    clipped_samples=_INT, dc_offset_max_abs=_POS, onset_ms=_NULLABLE, peak_ms=_NULLABLE,
    first_40ms_rms_db=_NULLABLE, crest_factor_db=_NULLABLE, effective_tail_ms=_POS,
    sync=_array(_SYNC), spectral_centroid_hz=_POS, spam_true_peak_dbtp=_NULLABLE,
    spam_clipped_samples=_INT, voice_steals=_INT, **{key: dict(_POS, maximum=1.) for key in BANDS},
)
_REPORT = _obj(
    schema_version={"const": "audio_inspection_report.v1"}, meter_profile={"const": METER_PROFILE},
    vfx_timeline=_TIMELINE, takes=_array(_obj(take_id=_TEXT, assigned_pool={"enum": list(POOLS)},
                                            sha256=_SHA, metrics=_METRICS, hard_gate=_GATE)),
    batch_context=_obj(take_ids=_array(_TEXT), distance_matrix=_array(_array(_POS))),
)
_SCORE = dict(_POS, maximum=100.)
_VERDICT = _obj(
    schema_version={"const": "llm_qa_verdict.v1"},
    verdicts=_array(_obj(take_id=_TEXT, route={"enum": list(ROUTES)}, selected=_BOOL,
                         scores=_obj(**{k: _SCORE for k in WEIGHTS}), total_score=_SCORE,
                         patch_count=dict(_INT, maximum=2),
                         history=dict(_array(_obj(route={"enum": list(ROUTES)}, hard_gate=_GATE)),
                                      maxItems=2))),
    promoted_ids=_array(_TEXT, 10),
)
SCHEMAS = {"vfx_timeline": _TIMELINE, "audio_inspection_report": _REPORT, "llm_qa_verdict": _VERDICT}


def json_schemas():
    return {name: {"$schema": "https://json-schema.org/draft/2020-12/schema", **copy.deepcopy(schema)}
            for name, schema in SCHEMAS.items()}


def _check(value, schema, path):
    if "const" in schema and value != schema["const"] or "enum" in schema and value not in schema["enum"]:
        raise ValueError(path)
    kind = schema.get("type")
    if kind is None or kind == ["number", "null"] and value is None:
        return
    if kind == "object":
        if not isinstance(value, dict) or value.keys() != schema["properties"].keys():
            raise ValueError(path + " fields")
        for key, child in schema["properties"].items():
            _check(value[key], child, path + "." + key)
    elif kind == "array":
        if not isinstance(value, list) or not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", math.inf):
            raise ValueError(path)
        for item in value:
            _check(item, schema["items"], path + "[]")
    elif kind == "string":
        if not isinstance(value, str) or len(value) < schema.get("minLength", 0):
            raise ValueError(path)
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            raise ValueError(path)
    elif kind == "boolean":
        if type(value) is not bool:
            raise ValueError(path)
    else:
        check = _integer if kind == "integer" else _number
        check(value, schema.get("minimum", -math.inf), schema.get("maximum", math.inf))


def validate_vfx_timeline(doc):
    _check(doc, _TIMELINE, "vfx_timeline")
    canonical = build_vfx_timeline(**{k: doc[k] for k in (
        "vfx_id", "description", "duration_ms", "runtime_profile", "max_safe_tail_ms",
        "spam_profile", "keyframes")}, category=doc["loudness_spec"]["category"])
    if doc["loudness_spec"] != canonical["loudness_spec"]:
        raise ValueError("loudness_spec conflicts with runtime_profile")
    return canonical


def _validate_gate(gate):
    failures = [r for r in gate["rules"] if not r["passed"]]
    rule_ids = [r["rule_id"] for r in gate["rules"]]
    if len(set(rule_ids)) != len(rule_ids) or {k.split(".")[0] for k in rule_ids} != {
            "G1", "G2", "G3", "G4", "G5"}:
        raise ValueError("incomplete hard gate")
    if (gate["passed"] != (not failures)
            or gate["repairable"] != (bool(failures) and all(r["repairable"] for r in failures))):
        raise ValueError("contradictory gate")
    for rule in gate["rules"]:
        if rule["passed"] != (rule["reason_code"] == "OK") or rule["passed"] and rule["repairable"]:
            raise ValueError("contradictory gate rule")


def validate_audio_inspection_report(doc):
    _check(doc, _REPORT, "report")
    validate_vfx_timeline(doc["vfx_timeline"])
    ids = [t["take_id"] for t in doc["takes"]]
    ctx = doc["batch_context"]
    matrix = ctx["distance_matrix"]
    if ids != ctx["take_ids"] or len(set(ids)) != len(ids) or not ids:
        raise ValueError("take order")
    if len(matrix) != len(ids) or any(len(row) != len(ids) for row in matrix):
        raise ValueError("distance matrix shape")
    for i, row in enumerate(matrix):
        if row[i] != 0 or any(d != matrix[j][i] for j, d in enumerate(row)):
            raise ValueError("distance matrix symmetry")
        take = doc["takes"][i]
        _validate_gate(take["hard_gate"])
        anchors = [{k: f[k] for k in _FRAME["properties"]} for f in take["metrics"]["sync"]]
        if anchors != doc["vfx_timeline"]["keyframes"]:
            raise ValueError("sync measurements must cover the timeline")
    return doc


def validate_llm_qa_verdict(doc):
    _check(doc, _VERDICT, "verdict")
    rows = doc["verdicts"]
    selected = {r["take_id"] for r in rows if r["selected"]}
    if (len({r["take_id"] for r in rows}) != len(rows) or len(selected) != 10
            or selected != set(doc["promoted_ids"])):
        raise ValueError("invalid selection")
    for row in rows:
        if len(row["history"]) > row["patch_count"]:
            raise ValueError("unrecorded repair")
        for attempt in row["history"]:
            _validate_gate(attempt["hard_gate"])
            if attempt["route"] != ROUTES[1] or not attempt["hard_gate"]["repairable"]:
                raise ValueError("invalid repair route")
        total = sum(row["scores"][k] * w for k, w in WEIGHTS.items())
        if abs(total - row["total_score"]) > .001 or row["selected"] and row["route"] != ROUTES[0]:
            raise ValueError("invalid verdict")
    return doc
