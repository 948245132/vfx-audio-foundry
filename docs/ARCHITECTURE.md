# VFX Audio Foundry — Technical Architecture

> **Language**: English (current) · [**中文**](./ARCHITECTURE_CN.md)

This document specifies the internal architecture, timing contracts, acoustic measurement gates, blind-listening state machine, and security boundaries of **VFX Audio Foundry** (`vfx-audio-foundry`).

---

## 1. System Overview & Pipeline Topology

VFX Audio Foundry treats game sound effect authoring as a **deterministic compilation and verification pipeline**, followed by an **anti-bias blind-listening tournament**:

```mermaid
flowchart TB
    subgraph INPUT["1. VFX & Keyframe Specification (240 Hz Canonical Clock)"]
        VFX["Built-in 3D VFX / Uploaded JS, HTML, ZIP, MP4, WebM"]
        KF["4 Keyframes: anticipation, impact_peak, sustain_tail, fade_out"]
        TL["vfx_timeline.v1 (48 kHz / 240 Hz / Runtime Loudness Profile)"]
        VFX --> KF --> TL
    end

    subgraph PLAN["2. Optional Bounded Multi-Agent Planning"]
        OC["Ollama Creative (Local)"]
        GD["Gemini Director (CLI)"]
        CD["Codex Director (Read-Only CLI)"]
        OC --> GD --> CD
    end

    subgraph COMPILE["3. Three-Layer Synthesis & 5-Gate Objective QA (30 -> 10)"]
        RAG["AudioRAGIndex (CC0 / Local / Starter Pack)"]
        AI["Optional Local AI Sidecar (TangoFlux / ACE-Step)"]
        MIX["3-Layer Mixer: Transient + Body + Sub"]
        AU["Optional macOS Apple AU (AVAudioEngine Offline)"]
        MASTER["Linked RMS Comp + Lookahead Soft Limiter + BS.1770-5 Target"]
        GATE["5-Gate Hard Gate (G1..G5) + Max 2 Clean-Source Auto-Patches"]
        RANK["Z-Normalized Distance Matrix + Stratified 4/4/2 Selection"]
        RAG --> MIX
        AI --> MIX
        MIX --> AU --> MASTER --> GATE --> RANK
    end

    subgraph ARENA["4. Anti-Bias 5-Key Blind-Listening Arena (SQLite)"]
        BALLOT["Group A (5->2) -> Group B (5->2) -> Finals (4->1)"]
        MUT["Feedback Mutation (4 Challengers) + Anonymous Defense"]
        LOCK["Lock Final + Save Style Anchor + Dual-Track Trim & DAW Stems"]
        RANK --> BALLOT --> MUT --> LOCK
    end

    TL --> PLAN --> COMPILE
```

---

## 2. Canonical Timebase & Contracts (`contracts.py`)

- **Canonical Clock**: `240 Hz` (`1 tick = 4.1667 ms`), exact integer ratio with `48,000 Hz` audio (`200 samples/tick`).
- **Closed JSON Schemas** (validated at runtime and exportable via `contracts.json_schemas()`):
  1. `vfx_timeline.v1`: Effect ID, description, runtime profile (`godot_combat.v1` or `generic.v1`), keyframes with signed `[early_ms, late_ms]` sync windows, and rapid-fire `spam_profile`.
  2. `audio_inspection_report.v1`: Complete per-take acoustic metrics, 5-gate pass/fail ledger, and symmetric `N x N` batch acoustic distance matrix.
  3. `llm_qa_verdict.v1`: Final routing decisions (`PROMOTE_TO_ARENA`, `AUTO_PATCH_PYTHON`, `REJECT_REGEN`), 5-axis objective scores, repair count (`<= 2`), and the exact 10 promoted take IDs.

### Built-in Loudness Profiles (`godot_combat.v1`)

| Category | Target LUFS | Max True Peak | Max Onset | Candidate Tolerance | Final Trim Tolerance |
|---|---:|---:|---:|---:|---:|
| `light_cast` | `-26.0` | `-1.5 dBTP` | `5.0 ms` | `±1.5 LU` | `±0.5 LU` |
| `movement` | `-24.0` | `-1.5 dBTP` | `5.0 ms` | `±1.5 LU` | `±0.5 LU` |
| `light_impact` | `-23.0` | `-1.5 dBTP` | `5.0 ms` | `±1.5 LU` | `±0.5 LU` |
| `heavy_cast` | `-21.0` | `-1.5 dBTP` | `5.0 ms` | `±1.5 LU` | `±0.5 LU` |
| `heavy_impact` | `-19.0` | `-1.5 dBTP` | `5.0 ms` | `±1.5 LU` | `±0.5 LU` |
| `ultimate` | `-16.0` | `-1.5 dBTP` | `5.0 ms` | `±1.5 LU` | `±0.5 LU` |
| `charge_loop` | `-32.0` | `-1.5 dBTP` | `5.0 ms` | `±1.5 LU` | `±0.5 LU` |
| `channel_loop` | `-31.0` | `-1.5 dBTP` | `5.0 ms` | `±1.5 LU` | `±0.5 LU` |

---

## 3. Objective Acoustic Meter & 5-Gate Hard Gate (`meter.py`)

Every rendered candidate is quantized to **48 kHz / Stereo / PCM16 WAV** (stripped of RIFF metadata chunks) and re-decoded before measurement so the metrics match the exact shipped bytes:

- **G1 — Format & Signal**: Exact `48000 / 2ch / PCM_16 / WAV` format and non-silent finite signal.
- **G2 — Integrity & Headroom**: Zero clipped samples (`|x| >= 0.9999`), 4× polyphase oversampled True Peak `<= max_true_peak_dbtp`, and DC offset `<= 0.015`.
- **G3 — ITU-R BS.1770-5 Loudness**: Integrated loudness (with `padded_400ms_proxy` for clips `< 400 ms`) within profile tolerance.
- **G4 — Temporal Sync & Tail Discipline**:
  - Leading silence onset (`-20 dB` relative to clip peak) `<= max_onset_ms`.
  - Prominence-gated impact peak matching against every `impact_peak` keyframe window (rejecting flat sustained tones).
  - Effective tail (`-50 dB` decay point) strictly within `tail_limit(timeline)`.
- **G5 — Multi-Voice Rapid-Fire Spam Stress Test**: Simulates overlapping pitch-randomized rapid-fire bursts with oldest-live voice stealing; rejects clips whose stacked bus clips or exceeds `0.0 dBTP`.

### Clean-Source Auto-Patch Repair (`generator.py`)

Repairable gate failures route to `AUTO_PATCH_PYTHON` with a strict parameter whitelist (`trim_leading_ms`, `shift_ms`, `fade_tail_to_ms`, `high_shelf_db`, `low_shelf_db`, `gain_db`, `compress_gentle`). Patches are **always replayed from original immutable source slices** (never destructively re-processing a quantized WAV) and capped at **2 repairs per lineage**.

---

## 4. Stratified 30 → 10 Selection & Anti-Bias Blind Arena (`tournament.py`)

1. **Stratified Generation**: 30 initial mixes across three pools (`12 safe`, `12 variant` [heavy / arcade / starlight / tight], `6 wildcard` [cross-material transient + reversed body]) are scored on 5 weighted axes:
   - `Sync` (`30%`), `Semantic` (`25%`), `Punch` (`20%`), `Fatigue` (`15%`), `Diversity` (`10%`).
2. **Diversity Guard**: A Z-normalized Euclidean + Cosine distance matrix enforces minimum acoustic separation (`>= 0.08`) and SHA-256 uniqueness across the 10 promoted takes (`4 safe / 4 variant / 2 wildcard`), with up to 2 targeted pool redraws.
3. **Attenuation-Only Loudness Matching**: For each blind ballot, listening copies are attenuated (never boosted) to a single common LUFS level respecting the True Peak ceiling, eliminating "louder sounds better" bias.
4. **Tournament State Machine (SQLite)**:
   - `BLIND_SET_A` (5→2) → `BLIND_SET_B` (5→2) → `FINALS_4_TO_1` (4→1) → `ROUND_1_CHAMPION`
   - Optional feedback-driven 4-challenger mutation → `DEFENSE_BALLOT` (anonymous mix of defending champion + 4 mutants)
   - Champion locks automatically after **2 consecutive defenses** or explicit `finalize`, extracting a path-free **Style Anchor** (layered `gain_db` and `pitch` balance) for future tasks.
   - After 3 rounds without lock, all cycle sources enter `cooldown` (`SOURCE_RESET_REQUIRED`) so the next cycle is guaranteed fresh source recordings.

---

## 5. Security & Isolation Invariants

- **Loopback-Only HTTP**: Binds strictly to `127.0.0.1`, validates `Host`, `Origin`, and `Sec-Fetch-Site`, and disables request URL logging so OAuth codes and blind tokens never hit terminal logs.
- **Sandboxed VFX Previews**: Uploaded `.js`/`.mjs`/`.html`/`.zip` VFX execute inside `iframe sandbox="allow-scripts"` (never `allow-same-origin`) with strict CSP blocking `/api/*` access; ZIP ingestion enforces zip-slip, symlink, encryption, 100-file, and 30 MB decompression caps.
- **Blind Token Isolation**: Active ballots expose only opaque 22-char URL-safe tokens (`blind_slot_token`, `matched_token`, `mastered_token`). Pool labels, scores, provenance, file paths, and agent traces are stripped from every HTTP response until voting completes.
- **Bounded Advisory Agents**: Local Ollama, Gemini CLI, and Codex CLI run in ephemeral empty temp directories with stripped credential environments, strict JSON schema validation, numeric clamping, and secret redaction on both prompts and replies.
