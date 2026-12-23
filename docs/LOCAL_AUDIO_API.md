# Optional Local Generative Audio Sidecar API Contract

VFX Audio Foundry works **100% standalone** using local recordings, Freesound CC0, or the built-in procedural starter pack.

If you also run a local generative audio inference server (for example **TangoFlux** for text-to-SFX and/or **ACE-Step** for harmonic textures), point `FOUNDRY_LOCAL_AUDIO_URL` at it (defaults to `http://127.0.0.1:8189`). Audio Foundry probes and calls the following minimal HTTP JSON contract.

---

## 1. `GET /api/status`

Used by `detect_engines()` to display online status and available models in the workbench UI.

**Response (`200 OK`, `application/json`):**

```json
{
  "online": true,
  "active_job": false,
  "models": {
    "tangoflux-sfx": { "available": true },
    "ace-step-1.5-mlx": { "available": true }
  }
}
```

---

## 2. `POST /api/sfx/generate` (TangoFlux 3-Layer Stems)

Called at most **3 times per generation batch** (once each for `transient`, `body`, and `sub`—never per candidate or redraw).

**Request (`application/json`):**

```json
{
  "prompt": "Isolated game sound effect, fire flame whoosh. Single impact burst, crisp dry close-miked attack. No music, speech or ambience.",
  "duration": 1.42,
  "steps": 30,
  "guidance": 4.2,
  "out_dir": "/tmp/foundry-ai-cache-xxxx",
  "output_name": "tf_transient"
}
```

**Response (`200 OK`, `application/json`):**

```json
{
  "ok": true,
  "output_wav": "/tmp/foundry-ai-cache-xxxx/tf_transient.wav"
}
```

> **Security check**: `output_wav` MUST reside inside the requested `out_dir` and have a `.wav` extension. Audio Foundry decodes it, normalizes to 48 kHz stereo PCM16, strips metadata chunks, and tags all downstream mixes with `contains_tangoflux: true` and `usage_status: "research_only"` so license provenance is never lost.

---

## 3. `POST /api/bgm/generate` (ACE-Step Harmonic Texture)

Called at most **once per generation batch** to generate an instrumental harmonic body layer.

**Request (`application/json`):**

```json
{
  "prompt": "Short magical harmonic swell, isolated resonant chimes, soft orchestral low end, instrumental, no vocals or percussion. fire magic",
  "duration": 10,
  "steps": 8,
  "seed": 123456,
  "out_dir": "/tmp/foundry-ai-cache-xxxx",
  "output_name": "ace_body"
}
```

**Response (`200 OK`, `application/json`):**

```json
{
  "ok": true,
  "output_wav": "/tmp/foundry-ai-cache-xxxx/ace_body.wav"
}
```

> **VRAM Management**: If local Ollama models were used during the planning phase, Audio Foundry automatically unloads all resident Ollama models (`keep_alive: 0`) before calling `/api/sfx/generate` or `/api/bgm/generate` so your GPU/unified memory is completely free.
