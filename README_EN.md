<div align="center">

# VFX Audio Foundry (`vfx-audio-foundry`)

[**中文**](./README.md) · **English (current)** · [**For AI Agents (`AGENTS.md`)**](./AGENTS.md)

[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](./LICENSE)
[![48kHz PCM16 / BS.1770-5](https://img.shields.io/badge/Audio-48kHz%20PCM16%20%C2%B7%20BS.1770--5-61e1c3)](./docs/ARCHITECTURE.md)
[![Zero API Key Required](https://img.shields.io/badge/Offline-Zero%20API%20Key%20Ready-ffb36a)](#quick-start)

**VFX-Synchronized Procedural SFX Compiler, ITU-R BS.1770-5 5-Gate Audio QA Engine & Anti-Bias 5-Key Blind-Listening Workbench**  
240 Hz canonical clock alignment · 3-layer deterministic synthesis (Transient / Body / Sub) · 30 → 10 stratified selection · SQLite blind-listening tournament · visual dual-track game trimmer & DAW dry stem exporter.  
**Lightweight pure-code distribution — runs 100% offline with zero API keys.**

[Technical Architecture (EN)](./docs/ARCHITECTURE.md) · [技术架构规范 (中文)](./docs/ARCHITECTURE_CN.md) · [Optional Local AI Audio API](./docs/LOCAL_AUDIO_API.md)

</div>

---

## Features

- **VFX Preview & 240 Hz Keyframe Timeline**
  - Includes 6 lightweight pure-code procedural Three.js VFX demos (`fireball`, `ice-shard`, `thunder-strike`, `arcane-vortex`, `plasma-beam`, `heavy-explosion`) with an automatic offline Canvas 2D fallback renderer.
  - Drag-and-drop upload for custom **`.js` / `.mjs` / `.html` / `.zip`** (Three.js VFX) and **`.mp4` / `.webm`** gameplay captures, isolated inside `iframe sandbox="allow-scripts"` with strict CSP.
  - Annotate `anticipation`, `impact_peak`, `sustain_tail`, and `fade_out` on a 240 Hz canonical clock (`1 tick = 200 samples @ 48 kHz`).
- **Deterministic 3-Layer SFX Compilation (`30 → 10`)**
  - Layers independent **Transient + Body + Sub** stems with per-layer filtering, resampling, event-window envelopes, RMS bus compression, and look-ahead soft limiting.
  - Generates 30 stratified mixes (`12 safe`, `12 variant` [heavy / arcade / starlight / tight], `6 wildcard` [cross-material transient + reversed body]) and promotes 10 (`4/4/2`) enforced by a Z-normalized acoustic distance matrix (`>= 0.08`) and SHA-256 deduplication.
  - **Works out of the box**: automatically generates a 12-file procedural CC0 starter audio pack if no local library is configured; easily mount your own SFX folder (`--library-dir`), Freesound CC0 API, or optional local AI audio sidecar.
- **ITU-R BS.1770-5 / EBU R128 5-Gate Hard QA & Clean-Source Auto-Patch**
  - **G1 Format & Signal**: Strict `48 kHz / Stereo / PCM_16 / WAV` (metadata-stripped RIFF) and non-silent finite signal.
  - **G2 Headroom & Integrity**: Zero clipping, 4× polyphase oversampled True Peak ceiling, and DC offset guard.
  - **G3 Loudness**: Integrated LUFS (with `padded_400ms_proxy` for short cues `< 400 ms`) against combat (`-26` to `-16 LUFS`) or generic profiles.
  - **G4 Sync & Tail Discipline**: Onset latency (`<= 5 ms`), prominence-gated impact alignment (ignoring steady tones), and `-50 dB` tail deadline.
  - **G5 Rapid-Fire Spam Test**: Simulates overlapping pitch-randomized bursts with oldest-live voice stealing to guarantee zero bus clipping during combat spam.
  - Repairable failures automatically apply whitelisted DSP patches (max 2 per lineage), always replayed cleanly from immutable original source audio.
- **Anti-Bias 5-Key Blind-Listening Arena**
  - **Attenuation-Only Loudness Matching**: Equalizes all slots in a ballot to a single LUFS level without boosting, eliminating loudness bias, with one-click toggles for **True Master Level** and **4 × 240 ms Burst** auditioning.
  - **Strict Blind Isolation**: Active ballots expose only opaque 22-char random media tokens—no pool names, scores, sources, or agent traces leak before voting locks.
  - **Elimination + Feedback Evolution**: `Group A (5→2)` → `Group B (5→2)` → `Finals (4→1)` → write natural-language feedback (e.g., *"too long, harsh, needs more bass"*) to spawn 4 mutated challengers against the anonymously shuffled champion. Two consecutive defenses or explicit lock saves a reusable **Style Anchor**; 3 unlocked rounds automatically rotate sources via cooldown.
- **Game-Ready Delivery: Dual-Track Visual Trimmer, DAW Dry Stems & macOS Apple AU**
  - Interactive waveform trimmer exports re-verified (`±0.5 LU`) **`cast.wav` + `impact.wav` + `game_pair.zip`**.
  - One-click **`daw_stems.zip`** (`01_transient.wav`, `02_body.wav`, `03_sub.wav`) dry stem bundle for GarageBand, Logic Pro, REAPER, or Ableton Live.
  - On macOS, optionally renders through native **Apple AudioUnit** (`AVAudioEngine` offline Swift renderer with `AUNBandEQ`, `AUReverb2`, `AUNewTimePitch`, `AUMultiChannelMixer`), with automatic cross-platform fallback to Python DSP.
- **Optional Bounded Multi-Agent Collaboration**
  - Opt-in **Ollama** (auto-detects local models and unloads VRAM via `keep_alive: 0` immediately), **Gemini CLI**, and read-only **Codex CLI** directors for planning, red-team review, and mutation guidance—with strict JSON validation, numeric clamping, and secret scrubbing. Audio files never leave your machine.

---

## Quick Start

### Requirements
- **Python 3.9+** (3.10–3.12 recommended)
- Core DSP dependencies: `numpy`, `scipy`, `soundfile`, `pyloudnorm`, `soxr`
- **No API keys required** to run offline.

### Install & Launch

```bash
git clone https://github.com/948245132/vfx-audio-foundry.git
cd vfx-audio-foundry

python3 -m venv .venv
source .venv/bin/activate
pip install -e .

audio-foundry serve
```

Open **`http://127.0.0.1:8191/`** in your browser.

> On first launch with an empty library, Audio Foundry automatically synthesizes 12 procedural CC0 starter audio samples in `./.audio_foundry/starter_pack/` and indexes them so you can click **Generate 30 → 10** right away.

### CLI Usage

```bash
# Detect installed audio tools, DAWs, Apple AU, and optional AI agents
audio-foundry detect

# Index your own local SFX library (.wav/.ogg/.flac/.mp3/.m4a)
audio-foundry scan /path/to/sfx_library

# Launch workbench with your own SFX library and optional local Three.js / VFX catalog
audio-foundry serve \
  --library-dir /path/to/sfx_library \
  --three-dir /path/to/node_modules/three \
  --vfx-catalog-dir /path/to/external-vfx-catalog

# Headless 30 -> 10 SFX compilation (offline)
audio-foundry generate \
  --description "warm magic fireball with tight bass punch and soft tail" \
  --category light_cast \
  --offline \
  --out ./out_fireball

# Run BS.1770-5 + 5-gate hard QA inspection on a WAV file
audio-foundry inspect ./out_fireball/take_xxx.wav \
  --anticipation-ms 40 --impact-ms 650 --fade-out-ms 1120
```

---

## Optional Environment Variables

Copy `.env.example` to `.env` if you want to enable optional integrations (never commit `.env`):

| Variable | Default | Purpose |
|---|---|---|
| `AUDIO_FOUNDRY_HOME` | `./.audio_foundry` | Directory for SQLite DB, caches, runs, exports & style anchors |
| `FOUNDRY_LIBRARY_DIRS` | empty | Extra local SFX directories (`:` separated on Unix, `;` on Windows) |
| `FREESOUND_API_KEY` | empty | Optional Freesound APIv2 token for live CC0 recording search |
| `FREESOUND_CLIENT_ID` / `FREESOUND_REDIRECT_URI` | empty | Optional Freesound OAuth 2.0 PKCE settings for original downloads |
| `FOUNDRY_THREE_DIR` | auto (`./vendor/three`) | Optional local Three.js root for 100% air-gapped 3D preview |
| `FOUNDRY_VFX_CATALOG_DIR` | empty | Optional external `catalog.json` VFX library directory |
| `FOUNDRY_LOCAL_AUDIO_URL` | `http://127.0.0.1:8189` | Optional local generative audio sidecar (see [docs/LOCAL_AUDIO_API.md](./docs/LOCAL_AUDIO_API.md)) |
| `FOUNDRY_OLLAMA_URL` | `http://127.0.0.1:11434` | Optional local Ollama endpoint |
| `FOUNDRY_OLLAMA_CREATIVE_MODELS` / `FOUNDRY_OLLAMA_CRITIC_MODELS` | standard defaults | Comma-separated preferred Ollama models |
| `GEMINI_API_KEY` / `FOUNDRY_GEMINI_BIN` | empty / `PATH` | Optional Gemini CLI director |
| `FOUNDRY_CODEX_BIN` / `FOUNDRY_CODEX_MODEL` | `PATH` / default | Optional read-only Codex CLI director |

---

## Running Tests

All unit and end-to-end server tests run 100% offline with outbound sockets patched out:

```bash
python3 -B -m unittest discover -s tests -v
```

---

## License & Commercial Use

- **Source Code**: Licensed under the **[Apache License 2.0](./LICENSE)** — free for personal and commercial use, modification, and redistribution.
- **Built-in Procedural Starter Pack**: Synthesized locally by `sources.generate_starter_pack()` under **CC0 1.0** (Public Domain Dedication).
- **Generated SFX Provenance & Rights**:
  - Outputs compiled strictly from your own commercially cleared local recordings, the built-in CC0 starter pack, or Freesound **CC0** samples are tagged `commercial_cleared` and ready for personal or commercial games.
  - Outputs incorporating optional local generative audio sidecars such as **TangoFlux** are automatically tagged `contains_tangoflux: true` and `usage_status: "research_only"` across recipes, reports, and exports — **do not ship `research_only` takes commercially**.
  - Unverified local recordings or ACE-Step textures are tagged `license_review`; verify upstream licensing before commercial release.
