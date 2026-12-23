"""Environment-driven configuration for VFX Audio Foundry.

Zero hardcoded workspace paths or embedded credentials. Every external service,
library directory, and optional agent binary is opt-in via environment variables
or CLI flags.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

DEFAULT_PORT = 8191
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_LOCAL_AUDIO_URL = "http://127.0.0.1:8189"
DEFAULT_THREE_CDN = "https://cdn.jsdelivr.net/npm/three@0.171.0"
DEFAULT_CREATIVE_MODELS = ("qwen3:8b", "qwen3:32b", "qwen2.5:14b", "llama3.1:8b")
DEFAULT_CRITIC_MODELS = ("qwen3-coder:30b", "qwen3:32b", "qwen3:8b", "qwen2.5:14b")


def default_home() -> Path:
    raw = os.getenv("AUDIO_FOUNDRY_HOME", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.cwd() / ".audio_foundry").resolve()


def config_dir() -> Path:
    raw = os.getenv("FOUNDRY_CONFIG_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".config/vfx_audio_foundry"


def dsp_python() -> str:
    return os.getenv("FOUNDRY_DSP_PYTHON", "").strip() or sys.executable


def pyav_python() -> str:
    return os.getenv("FOUNDRY_PYAV_PYTHON", "").strip()


def _parse_list(env_name: str, defaults: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(env_name, "").strip()
    if not raw:
        return defaults
    items = tuple(part.strip() for part in raw.split(",") if part.strip())
    return items or defaults


def creative_models() -> tuple[str, ...]:
    return _parse_list("FOUNDRY_OLLAMA_CREATIVE_MODELS", DEFAULT_CREATIVE_MODELS)


def critic_models() -> tuple[str, ...]:
    return _parse_list("FOUNDRY_OLLAMA_CRITIC_MODELS", DEFAULT_CRITIC_MODELS)


def parse_http_endpoint(raw: str, default_host: str, default_port: int) -> tuple[str, int]:
    text = (raw or "").strip()
    if not text:
        return default_host, default_port
    if "://" not in text:
        text = "http://" + text
    parts = urlsplit(text)
    if parts.scheme != "http" or not parts.hostname:
        raise ValueError("expected an http:// host[:port] endpoint")
    port = parts.port or default_port
    return parts.hostname, port


def ollama_endpoint() -> tuple[str, int]:
    raw = os.getenv("FOUNDRY_OLLAMA_URL") or os.getenv("OLLAMA_HOST") or DEFAULT_OLLAMA_URL
    return parse_http_endpoint(raw, "127.0.0.1", 11434)


def local_audio_endpoint() -> tuple[str, int]:
    raw = os.getenv("FOUNDRY_LOCAL_AUDIO_URL") or DEFAULT_LOCAL_AUDIO_URL
    return parse_http_endpoint(raw, "127.0.0.1", 8189)


def library_dirs() -> list[Path]:
    dirs: list[Path] = []
    raw_multi = os.getenv("FOUNDRY_LIBRARY_DIRS", "").strip()
    if raw_multi:
        for item in raw_multi.split(os.pathsep):
            item = item.strip()
            if item:
                dirs.append(Path(item).expanduser())
    raw_single = os.getenv("FOUNDRY_LIBRARY", "").strip()
    if raw_single:
        dirs.append(Path(raw_single).expanduser())
    return dirs


def _existing_dir(candidates: list[Path]) -> Path | None:
    for candidate in candidates:
        if candidate and candidate.is_dir():
            return candidate.resolve()
    return None


def three_vendor_dir() -> Path | None:
    candidates: list[Path] = []
    raw = os.getenv("FOUNDRY_THREE_DIR", "").strip()
    if raw:
        candidates.append(Path(raw).expanduser())
    cwd = Path.cwd()
    candidates.extend([cwd / "vendor/three", cwd / "node_modules/three"])
    found = _existing_dir(candidates)
    if found and (found / "build/three.module.js").is_file():
        return found
    return None


def external_vfx_catalog_dir() -> Path | None:
    raw = os.getenv("FOUNDRY_VFX_CATALOG_DIR", "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser().resolve()
    if path.is_dir() and (path / "catalog.json").is_file():
        return path
    return None


def read_env_file(path: Path, allowed_names: tuple[str, ...]) -> dict[str, str]:
    """Parse KEY=VALUE lines strictly for allowed variable names. Never executes shell."""
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return values
    allowed = set(allowed_names)
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        name, sep, value = stripped.removeprefix("export ").partition("=")
        key = name.strip()
        if sep and key in allowed:
            cleaned = value.partition("#")[0].strip()
            if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
                cleaned = cleaned[1:-1]
            values[key] = cleaned.strip()
    return values
