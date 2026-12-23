"""VFX Audio Foundry — VFX-synchronized SFX compiler & blind-listening workbench.

Importable without the optional audio DSP stack for lightweight tooling; set
FOUNDRY_DSP_PYTHON to delegate DSP actions to a dedicated virtualenv, or run
directly inside an environment with numpy/scipy/soundfile/pyloudnorm/soxr.
"""
import importlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

from . import config

__version__ = "0.1.0"

HOME = config.default_home()
DSP_PYTHON = config.dsp_python()

_ACTIONS = {
    "run_generation_pipeline": "generator",
    "mutate_from_champion": "generator",
    "build_loudness_matched_copies": "generator",
    "inspect_audio": "meter",
    "download_freesound_preview": "sources",
    "scan_sources": "sources",
    "detect_engines": "engines",
    "detect_agents": "agents",
    "normalize_pipeline": "engines",
    "trim_game_pair": "engines",
    "export_daw_stems": "engines",
}

# Only these stage codes may cross the DSP worker boundary during a blind job.
PROGRESS = {
    "plan:ollama_creative": (4, "本地创意策划"),
    "plan:gemini_director": (7, "Gemini 总监策划"),
    "plan:codex_director": (9, "总监精炼方案"),
    "catalog": (14, "索引实录与采样"),
    "release": (17, "释放本地模型显存"),
    "tango": (20, "生成三层音效底材"),
    "ace": (24, "生成和声纹理"),
    "render": (28, "混音与体检"),
    "review:ollama_critic": (80, "本地红队复核"),
    "review:gemini_director": (83, "Gemini 总监复核"),
    "review:codex_director": (85, "总监复核"),
    "repair": (89, "复测与校验"),
    "mutation:ollama_creative": (11, "本地策划变异"),
    "mutation:ollama_critic": (17, "红队复核变异"),
    "mutation:gemini_director": (20, "Gemini 总监规划变异"),
    "mutation:codex_director": (22, "总监精炼变异"),
}


def run_dsp(action, **kwargs):
    if action not in _ACTIONS:
        raise ValueError("unknown DSP action")
    if (action in ("detect_engines", "detect_agents", "normalize_pipeline")
            or importlib.util.find_spec("pyloudnorm") is not None):
        module = importlib.import_module("." + _ACTIONS[action], __name__)
        return getattr(module, action)(**kwargs)
    dsp_py = config.dsp_python()
    if os.path.abspath(sys.executable) == os.path.abspath(dsp_py):
        raise RuntimeError("missing audio dependencies (install numpy, scipy, soundfile, pyloudnorm, soxr)")
    worker = (
        "import sys,json; sys.path.insert(0,sys.argv[1]); import audio_foundry; "
        "result=audio_foundry.run_dsp(sys.argv[2],**json.load(sys.stdin)); "
        "json.dump(result,sys.stdout,allow_nan=False)"
    )
    result = subprocess.run(
        [dsp_py, "-B", "-c", worker, str(Path(__file__).resolve().parent.parent), action],
        input=json.dumps(kwargs, allow_nan=False),
        capture_output=True,
        text=True,
        timeout=2100 if action == "run_generation_pipeline" else 900,
    )
    if result.returncode:
        raise RuntimeError("DSP worker failed: " + action)
    return json.loads(result.stdout)
