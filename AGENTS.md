# AGENTS.md — Machine-First Instructions for AI Coding Agents

> **Audience**: AI Coding Agents (Codex, Claude Code, Cursor, Antigravity, Windsurf, Cline).  
> **For Humans**: Read [README.md](./README.md) (中文) or [README_EN.md](./README_EN.md) (English).

---

## 1. Repository Map

- `src/audio_foundry/config.py` — Centralized env/path configuration (no hardcoded machine paths or credentials).
- `src/audio_foundry/contracts.py` — 240 Hz canonical clock, loudness profiles (`godot_combat.v1`, `generic.v1`), and closed JSON schemas (`vfx_timeline.v1`, `audio_inspection_report.v1`, `llm_qa_verdict.v1`).
- `src/audio_foundry/meter.py` — ITU-R BS.1770-5 loudness, 4× polyphase True Peak, spectral bands, sync matching, rapid-fire spam simulation, and 5-gate hard QA (`G1`–`G5`).
- `src/audio_foundry/sources.py` — Freesound CC0 client (Token + OAuth 2.0 PKCE), multi-backend audio decoder (`soundfile` → `afconvert` → `ffmpeg` → `av`), `AudioRAGIndex`, and 12-file CC0 procedural starter pack generator.
- `src/audio_foundry/engines.py` — Pipeline normalizer, environment capability probe, optional local AI audio sidecar (`:8189`), macOS Apple AU wrapper, dual-track `trim_game_pair`, and dry `export_daw_stems`.
- `src/audio_foundry/agents.py` — Bounded advisory multi-agent hooks (`ollama_creative`, `ollama_critic`, `gemini_director`, `codex_director`) with strict JSON validation, numeric clamping, and secret scrubbing.
- `src/audio_foundry/generator.py` — Deterministic 3-layer synthesis, bus mastering, clean-source auto-patch repair (`<= 2`), Z-normalized acoustic distance matrix, stratified 4/4/2 (`30 → 10`) promotion, feedback mutation, and attenuation-only loudness-matched listening copies.
- `src/audio_foundry/tournament.py` — Private SQLite tournament state machine, optimistic concurrency (`state_version`), idempotency receipts, blind media tokens, source cooldowns, transactional deletion, and style anchor extraction.
- `src/audio_foundry/web.py` & `server.py` — Standalone loopback HTTP server (`127.0.0.1`), upload/ZIP security guard, sandboxed iframe CSP, and API routing.
- `src/audio_foundry/cli.py` — CLI (`audio-foundry serve|seed-demo|scan|detect|inspect|generate`).
- `src/audio_foundry/native/apple_au_renderer.swift` — macOS offline `AVAudioEngine` AudioUnit renderer.
- `src/audio_foundry/web_assets/` — `arena.html`, `arena.js`, and 6 pure-code procedural Three.js VFX demos (`demos/`).
- `tests/` — Offline acceptance & server E2E test suites (`test_foundry.py`, `test_server.py`).

---

## 2. Verification Command

Always verify changes offline before finishing:

```bash
python3 -B -m unittest discover -s tests -v
```

---

## 3. Non-Negotiable Architecture & Security Invariants

1. **Zero Secret Leakage**: Never read, log, commit, or transmit real API keys (`FREESOUND_*`, `GEMINI_*`, `GOOGLE_*`) in responses, prompts, recipes, or git history. Strip credential env vars before spawning child decoders or agent CLIs.
2. **Strict Blind Isolation**: While a tournament ballot is active (`state["ballot"] is not None`), HTTP responses MUST NEVER expose `assigned_pool`, `scores`, `source_ids`, `file_path`, `recipe_path`, or `agent_trace`. Only opaque 22-char tokens and ballot metadata may be projected.
3. **Clean-Source Determinism**: Auto-patches (`AUTO_PATCH_PYTHON`) and mutations MUST always replay from original hash-verified source slices, capped at 2 patches per lineage. Published WAVs and recipes are create-only (`xb`).
4. **Attenuation-Only Blind Copies**: Loudness-matched blind listening copies MUST only apply nonpositive gain (`gain_db <= 0`) so True Peak limits are never violated.
5. **Loopback & Sandbox Boundaries**: The web server binds strictly to `127.0.0.1` with `Host`/`Origin`/`Sec-Fetch-Site` enforcement. Uploaded VFX run in `iframe sandbox="allow-scripts"` (NEVER `allow-same-origin`) and MUST NOT be granted access to `/api/*`.
6. **Project-Agnostic Portability**: Never hardcode external mount paths, machine-specific virtualenvs, private model names, or game-specific asset catalogs. All optional integrations MUST degrade gracefully to offline Python DSP.
