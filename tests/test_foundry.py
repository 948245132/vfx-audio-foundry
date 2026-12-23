"""Offline acceptance test suite for VFX Audio Foundry core modules."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
import copy
import hashlib
from http.client import IncompleteRead
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import wave
import zipfile

import numpy as np
import pyloudnorm
import soundfile as sf
from scipy.signal import resample_poly

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from audio_foundry import (  # noqa: E402
    agents,
    contracts as c,
    engines as e,
    generator as g,
    meter,
    sources as s,
    tournament as t,
    web,
)

RATE = 48000
MS = 48


def setUpModule():
    # A test may substitute a fake response, but may never open a real network socket.
    network = patch("socket.socket.connect", side_effect=AssertionError("offline suite"))
    network.start()
    unittest.addModuleCleanup(network.stop)
    guard = patch.object(agents, "_ollama", side_effect=ConnectionRefusedError)
    guard.start()
    unittest.addModuleCleanup(guard.stop)


def fixture(duration=300, freq=800):
    seconds = np.arange(round(duration * MS)) / RATE
    samples = .12 * np.sin(seconds * freq * 2 * np.pi)
    return np.column_stack((samples, -samples))


def bursts(*times):
    x = np.zeros((MS * 500, 2))
    for ms in times:
        first = round(ms * MS) - 4 * MS
        x[first:first + 8 * MS] = fixture(8, 1000) * np.hanning(8 * MS)[:, None]
    return x


def read_json(path):
    return json.loads(Path(path).read_bytes(), parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))


class TestContractsAndMeter(unittest.TestCase):
    def test_clock_windows_and_contracts(self):
        self.assertEqual(c.tick_to_sample_frame(95), 19000)
        self.assertAlmostEqual(c.tick_to_ms(95), 395.83333333)
        doc = c.build_vfx_timeline("fire", [
            {"kind": "impact_peak", "tick": 95, "t_ms": 395.833,
             "sync_window_ms": {"early_ms": 4, "late_ms": 12}},
            {"type": "anticipation", "t_ms": 0}, {"kind": "sustain_tail", "tick": 127},
            {"kind": "fade_out", "tick": 190}])
        self.assertEqual(c.validate_vfx_timeline(doc), doc)
        self.assertEqual(doc["keyframes"][1]["sync_window_ms"], [-4, 12])
        self.assertEqual(c.loudness_spec()["target_lufs"], -26)
        self.assertEqual(c.loudness_spec("generic.v1")["target_lufs"], -14)
        self.assertEqual(c.loudness_spec(category="ultimate")["target_lufs"], -16)
        self.assertEqual(len(json.loads(json.dumps(c.json_schemas()))), 3)
        for changed in (dict(doc, bad=1), dict(doc, duration_ms=5), dict(doc, tick_rate_hz=60),
                        dict(doc, spam_profile=dict(doc["spam_profile"], max_voices=True))):
            with self.assertRaises(ValueError):
                c.validate_vfx_timeline(changed)
        for bad in ({"tick": True}, {"tick": 1.2}, {"tick": 95, "t_ms": 395},
                    {"tick": 9, "sync_window_ms": [3, 4]}, {"t_ms": float("nan")}):
            with self.assertRaises(ValueError):
                c.normalize_keyframes([dict(kind="impact_peak", **bad)])

    def test_padded_lufs_true_peak_and_inverted_stereo(self):
        for frames in (19199, 19200, 24000):
            x = fixture(500, 10300)[:frames]
            expected = np.pad(x, ((0, max(0, 19200 - frames)), (0, 0)))
            m = meter.measure_audio(x)
            self.assertEqual(m["measurement_mode"], "padded_400ms_proxy" if frames < 19200 else "integrated")
            self.assertAlmostEqual(m["lufs"], pyloudnorm.Meter(RATE).integrated_loudness(expected), places=9)
            self.assertAlmostEqual(m["true_peak_dbtp"], 20 * np.log10(abs(resample_poly(x, 4, 1, axis=0)).max()))
            self.assertAlmostEqual(m["sample_peak_dbfs"], 20 * np.log10(abs(x).max()))
            self.assertAlmostEqual(m["onset_ms"], 1 / MS)
            self.assertAlmostEqual(sum(m[k] for k in c.BANDS), 1)
            self.assertAlmostEqual(m["spectral_centroid_hz"], 10300, delta=5)
            self.assertGreater(m[c.BANDS[3]], .99)
        for i, freq in enumerate([80, 450, 4520, 12000]):
            self.assertGreater(meter.measure_audio(fixture(500, freq))[c.BANDS[i]], .98)
        irregular = np.tile([.8, .8, -.8, -.8], 200)
        m = meter.measure_audio(np.column_stack([irregular, -irregular]))
        self.assertGreater(m["true_peak_dbtp"], m["sample_peak_dbfs"] + 2)

    def test_sync_signed_and_distinct_peak_assignment(self):
        keys = [dict(kind="impact_peak", tick=tick, sync_window_ms=[-3, 7]) for tick in (24, 36)]
        a, b = meter.measure_audio(bursts(95, 155), keys)["sync"]
        self.assertAlmostEqual(a["peak_delta_vs_vfx_ms"], -5, delta=.1)
        self.assertAlmostEqual(b["peak_delta_vs_vfx_ms"], 5, delta=.1)
        self.assertFalse(a["in_window"])
        self.assertTrue(b["in_window"])
        solo = meter.measure_audio(bursts(100), keys)["sync"]
        self.assertIsNone(solo[1]["peak_ms"])
        self.assertFalse(solo[1]["in_window"])

    def test_spam_steals_before_mixing(self):
        x = 5 * fixture(300)
        profile = dict(interval_ms=[50, 50], pitch_range=[1, 1], max_voices=1, count=4)
        m = meter.run_spam_test(x, profile)
        self.assertEqual((m["voice_steals"], m["spam_clipped_samples"]), (3, 0))
        m = meter.run_spam_test(x, dict(profile, max_voices=4))
        self.assertGreater(m["spam_clipped_samples"], 0)
        self.assertGreater(m["spam_true_peak_dbtp"], 0)

    def test_no_false_impact_from_sustained_carrier(self):
        keys = [{"kind": "impact_peak", "tick": 0}]
        for freq in (60, 500, 1000):
            measures = meter.measure_audio(fixture(freq=freq), keys)
            self.assertIsNone(measures["sync"][0]["peak_ms"])
        hit = np.zeros((MS * 200, 2))
        hit[:2 * MS] = fixture(2, 2000)
        self.assertTrue(meter.measure_audio(hit, keys)["sync"][0]["in_window"])

    def test_gate_reasons_format_signal_onset_dc_loudness_and_spam(self):
        tl = c.build_vfx_timeline(spam_profile={"count": 2})

        def inspect(x, **kw):
            report = meter.inspect_audio(x, tl, **kw)
            json.dumps(report, allow_nan=False)
            gate = report["hard_gate"]
            self.assertEqual({r["rule_id"][:2] for r in gate["rules"]}, {"G1", "G2", "G3", "G4", "G5"})
            for r in gate["rules"]:
                self.assertEqual(set(r), {"rule_id", "observed", "expected", "passed", "repairable", "reason_code"})
            return gate, {r["reason_code"] for r in gate["rules"] if not r["passed"]}

        for x in (np.zeros((0, 2)), np.zeros((900, 2)), np.full((900, 2), np.nan)):
            gate, reasons = inspect(x)
            self.assertFalse(gate["repairable"])
            self.assertIn("EMPTY_OR_SILENT", reasons)
            self.assertIn("MISSING_IMPACT", reasons)
        self.assertIn("INVALID_FORMAT", inspect(fixture()[:, 0])[1])
        self.assertIn("INVALID_FORMAT", inspect(fixture(), sample_rate=44100)[1])
        self.assertIn("DC_OFFSET", inspect(np.full((MS * 500, 2), [.04, -.04]))[1])
        gate, reasons = inspect(fixture() * 10)
        self.assertIn("SEVERE_CLIPPING", reasons)
        self.assertIn("SPAM_CLIPS", reasons)
        self.assertFalse(gate["repairable"])
        x = bursts(16)
        gate, reasons = inspect(x)
        self.assertIn("IMPACT_OFFSET", reasons)
        self.assertIn("LEADING_SILENCE", reasons)
        self.assertTrue(gate["repairable"])
        self.assertFalse(inspect(bursts(100))[0]["repairable"])
        x = fixture(300)
        x *= 10 ** ((-25 - meter.integrated_lufs(x)[0]) / 20)
        self.assertNotIn("LOUDNESS", inspect(x)[1])
        self.assertIn("LOUDNESS", inspect(x, final=True)[1])

    def test_standard_library_worker_bridge(self):
        py = "/usr/bin/python3"
        if Path(py).exists():
            command = ("import audio_foundry; from audio_foundry import generator, meter, sources, tournament; "
                       "assert audio_foundry.run_dsp('inspect_audio', audio=[[0, 0]])['hard_gate']['passed'] is False")
            env = dict(os.environ, FOUNDRY_DSP_PYTHON=sys.executable, PYTHONPATH=str(ROOT / "src"))
            subprocess.run([py, "-B", "-c", command], cwd=ROOT, check=True, env=env)


class TestSources(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.sound = dict(id=42, name="warm flame", url="https://freesound.org/s/42/",
                          username="sample", duration=.3, tags=["flame", "fire"],
                          license="https://creativecommons.org/publicdomain/zero/1.0/",
                          gen_ai_preference="no-gen-ai",
                          previews={"preview-hq-ogg": "https://cdn.freesound.org/42.ogg",
                                    "preview-hq-mp3": "https://cdn.freesound.org/42.mp3"})
        home = patch.object(Path, "home", return_value=self.root)
        home.start()
        self.addCleanup(home.stop)
        env = patch.dict(os.environ, FREESOUND_API_KEY="", FREESOUND_REDIRECT_URI="",
                         FREESOUND_CLIENT_ID="", FOUNDRY_CONFIG_DIR="")
        env.start()
        self.addCleanup(env.stop)

    def test_config_search_and_pkce_no_secret_leakage(self):
        fake = "unit-test-placeholder"
        self.assertEqual(s.search_freesound_cc0("flame"), [])
        conf = self.root / ".config/vfx_audio_foundry/freesound.env"
        conf.parent.mkdir(parents=True)
        conf.write_text("export FREESOUND_API_KEY='test-only'\n")
        del os.environ["FREESOUND_API_KEY"]
        self.assertEqual(s.load_freesound_config().api_key, "test-only")
        os.environ.update(FREESOUND_API_KEY=fake, FREESOUND_REDIRECT_URI="http://127.0.0.1:8191/callback")
        self.assertNotIn(fake, repr(s.load_freesound_config()))
        verifier = "v" * 50
        with self.assertRaises(s.SourceError):
            s.build_oauth_authorize_url("state", verifier)
        os.environ["FREESOUND_CLIENT_ID"] = "public-app"
        url = s.build_oauth_authorize_url("state", verifier)
        self.assertNotIn(fake, url)
        params = parse_qs(urlsplit(url).query)
        self.assertEqual(params["code_challenge_method"], ["S256"])
        import base64
        self.assertEqual(params["code_challenge"][0],
                         base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="))
        with patch.object(s, "_request", return_value={"access_token": fake}) as post:
            token = s.exchange_oauth_code("callback", verifier)
            self.assertNotIn(fake, repr(token))
            self.assertEqual(post.call_args.kwargs["form"]["code_verifier"], verifier)
            self.assertNotIn("client_secret", post.call_args.kwargs["form"])
        result = {"results": [self.sound, dict(self.sound, license="CC BY"), dict(self.sound, duration=7)]}
        with patch.object(s, "_request", return_value=result) as get:
            matches = s.search_freesound_cc0("fire")
            self.assertEqual(matches, [self.sound])
            query = parse_qs(urlsplit(get.call_args.args[0]).query)
            self.assertIn('license:"Creative Commons 0"', query["filter"][0])
            self.assertNotIn(fake, get.call_args.args[0])
            self.assertEqual(get.call_args.kwargs["authorization"], "Token " + fake)
        for exc in (OSError(fake), IncompleteRead(fake.encode())):
            with patch.object(s, "build_opener", side_effect=exc):
                with self.assertRaises(s.SourceError) as ctx:
                    s.search_freesound_cc0("fire")
                self.assertNotIn(fake, str(ctx.exception))
                self.assertIsNone(ctx.exception.__context__)

    def test_preview_recheck_fallback_cache_and_provenance(self):
        raw = io.BytesIO()
        sf.write(raw, fixture()[:, 0], 24000, format="OGG")
        with patch.object(s, "_request", side_effect=[s.SourceError(), raw.getvalue()]) as fetch:
            with self.assertRaises(ValueError):
                s.download_freesound_preview(dict(self.sound, license="CC BY"), self.root)
            self.assertFalse(fetch.called)
            item = s.download_freesound_preview(self.sound, self.root)
            self.assertEqual(item, s.download_freesound_preview(self.sound, self.root))
            self.assertEqual([call.args[0][-3:] for call in fetch.call_args_list], ["ogg", "mp3"])
        info = sf.info(item["path"])
        self.assertEqual((info.samplerate, info.channels, info.subtype), (48000, 2, "PCM_16"))
        self.assertEqual(item["raw_sha256"], hashlib.sha256(raw.getvalue()).hexdigest())
        self.assertEqual(item["source"], self.sound)
        self.assertIsNotNone(item["raw_lufs"])
        idx = s.AudioRAGIndex(self.root / "acoustic_index.json")
        idx.scan(self.root)
        self.assertEqual(idx.query_sources(["fire"], "body", commercial_only=True)[0]["source_id"], "freesound:42")
        with patch.object(s, "_request", return_value=raw.getvalue()):
            original = s.download_freesound_original(self.sound, s.OAuthTokens("test", "", 0), self.root)
            self.assertEqual((self.root / (original["raw_sha256"] + ".original")).read_bytes(), raw.getvalue())

    def test_decoder_order(self):
        path = self.root / "a.wav"
        path.write_bytes(s.pcm_wav(fixture()))
        with patch.object(s, "_afconvert") as af:
            self.assertEqual(s.decode_audio(path).shape, (14400, 2))
            self.assertFalse(af.called)
        with patch.object(sf, "read", side_effect=RuntimeError()), \
             patch.object(s, "_afconvert", return_value=(fixture(), RATE)) as af, \
             patch.object(s, "_ffmpeg", return_value=(fixture(), RATE)) as ff, \
             patch.object(s, "_pyav", return_value=(fixture(), RATE)) as av:
            s.decode_audio(path)
            self.assertTrue(af.called)
            self.assertFalse(ff.called)
            af.side_effect = OSError()
            self.assertEqual(s.decode_audio(path).shape, (14400, 2))
            self.assertTrue(ff.called)
            self.assertFalse(av.called)
            ff.side_effect = OSError()
            self.assertEqual(s.decode_audio(path).shape, (14400, 2))
            self.assertTrue(av.called)

    def test_starter_pack_auto_generation_and_zero_config_run(self):
        home = self.root / "zero_cfg"
        created = s.ensure_starter_pack(home)
        self.assertEqual(len(created), 12)
        idx = s.AudioRAGIndex(home / "acoustic_index.json")
        rows = idx.scan(s.default_roots(home))
        self.assertEqual(len(rows), 12)
        self.assertTrue(all(r["usage_status"] == "commercial_cleared" and not r["contains_tangoflux"] for r in rows))
        tl = c.build_vfx_timeline("fireball", description="温暖魔法火球", keyframes=[
            dict(kind="anticipation", tick=10), dict(kind="impact_peak", tick=156),
            dict(kind="sustain_tail", tick=206), dict(kind="fade_out", tick=268)],
            duration_ms=1350, max_safe_tail_ms=1120)
        batch = g.run_generation_pipeline(tl, home / "run1", index=home / "fresh_index.json", online=False)
        self.assertEqual(len(batch["promoted"]), 10)
        self.assertTrue(all(take["usage_status"] == "commercial_cleared" for take in batch["promoted"]))

    def test_index_status_tags_and_renamed_sources(self):
        for i, filename in enumerate(["a", "tAnGo", "TF_glass", "fire", "renamed", "meta"]):
            path = self.root / (filename + ".wav")
            path.write_bytes(s.pcm_wav(fixture(freq=200 + (3 if i == 4 else i) * 200)))
            if i:
                s.save_json(path.with_suffix(".json"), dict(usage_status="commercial_cleared",
                            notes="TF_design" if i == 5 else ""))
        idx = s.AudioRAGIndex(self.root / "acoustic_index.json")
        rows = idx.scan(self.root)
        self.assertEqual(Counter(r["usage_status"] for r in rows),
                         dict(research_only=3, license_review=1, commercial_cleared=2))
        self.assertEqual(sum(r["contains_tangoflux"] for r in rows), 3)
        idx = s.AudioRAGIndex(idx.path)
        first = idx.query_sources(["fire"], "body", commercial_only=True)[0]
        self.assertTrue(first["path"].endswith("fire.wav"))
        self.assertFalse(idx.query_sources(["fire"], "body", [], [first["source_sha256"]], True))
        self.assertNotIn(first["source_id"], [r["source_id"] for r in
                         idx.query_sources([], "body", [first["source_id"]], [])])


class TestGeminiDirector(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.binary = "/mock/bin/gemini"
        self.timeline = dict(description="火焰", keyframes=[])
        stack.enter_context(patch.dict(os.environ, {"HOME": str(self.home), "PATH": "/usr/bin"}, clear=True))
        stack.enter_context(patch.object(agents.shutil, "which", return_value=self.binary))
        self.run_cli = stack.enter_context(patch.object(agents.subprocess, "run"))

    def detect(self):
        return agents.detect_agents(probe=False)["gemini_director"]

    def plan(self):
        return agents.plan_sound_design(self.timeline, "pair", ["gemini_director"], [])

    def test_probe_binary_login_settings_and_keys_without_launch(self):
        pending = dict(available=False, installed=True, auth_ready=False, model="gemini-cli",
                       label=agents.AGENTS["gemini_director"])
        ready = dict(pending, available=True, auth_ready=True)
        self.assertEqual(agents._gemini_bin(), self.binary)
        self.assertEqual(self.detect(), pending)
        self.assertEqual(self.plan()["agent_trace"][0]["notes"], agents.GEMINI_LOGIN)
        folder = self.home / ".gemini"
        folder.mkdir()
        for name in ("oauth_creds.json", "google_accounts.json"):
            path = folder / name
            path.write_text("private-credentials")
            self.assertEqual(self.detect(), ready)
            path.unlink()
        settings = folder / "settings.json"
        for data in ({"selectedAuthType": "oauth-personal"}, {"auth": "oauth-personal"},
                     {"security": {"auth": {"selectedType": "oauth-personal"}}}):
            settings.write_text(json.dumps(data))
            self.assertEqual(self.detect(), ready)
        settings.write_text("{broken")
        self.assertEqual(self.detect(), pending)
        config_file = self.home / ".config/vfx_audio_foundry/gemini.env"
        config_file.parent.mkdir(parents=True)
        for name in agents.GEMINI_KEYS:
            with patch.dict(os.environ, {name: "private-key"}):
                self.assertEqual(self.detect(), ready)
                self.assertNotIn(name, agents._clean_subprocess_env())
            config_file.write_text(f'export {name}="private-key" # test\nPATH=/untrusted')
            self.assertEqual(self.detect(), ready)
            config_file.write_text(f'{name}=""\nOTHER=private-key')
            self.assertEqual(self.detect(), pending)
        self.run_cli.assert_not_called()

    def test_stdin_isolated_cli_json_and_private_output(self):
        key = "fake-google-credential"
        self.timeline["description"] += key
        config_file = self.home / ".config/vfx_audio_foundry/gemini.env"
        config_file.parent.mkdir(parents=True)
        config_file.write_text(f"GOOGLE_API_KEY={key}\nNODE_OPTIONS=untrusted")
        os.environ["FREESOUND_API_KEY"] = "private-freesound"
        design = dict(au_params=dict(hp=76), tango_prompts=dict(body="warm flame"),
                      freesound_queries=["flame burst"], notes="收短尾音")

        def reply(cmd, **kw):
            self.assertEqual(cmd, [self.binary, "-p", "请严格按输入要求仅返回纯 JSON，不要输出多余说明。",
                                   "-o", "json", "--approval-mode", "plan", "--skip-trust"])
            self.assertEqual(kw["timeout"], 90)
            self.assertTrue(kw["capture_output"])
            self.assertNotIn(key, kw["input"])
            self.assertIn("火焰", kw["input"])
            self.assertEqual(list(Path(kw["cwd"]).iterdir()), [])
            env = kw["env"]
            self.assertEqual(env["GEMINI_API_KEY"], key)
            self.assertFalse({"FREESOUND_API_KEY", "NODE_OPTIONS"} & env.keys())
            raw = json.dumps(dict(response="```json\n" + json.dumps(design) + "\n```", stats=key))
            return subprocess.CompletedProcess(cmd, 0, raw, "private-diagnostic")

        self.run_cli.side_effect = reply
        plan = self.plan()
        self.assertFalse(Path(self.run_cli.call_args.kwargs["cwd"]).exists())
        self.assertEqual(plan["agent_trace"][0]["status"], "ok")
        self.assertEqual(plan["au_params"]["hp"], 76)
        self.assertEqual(plan["tango_prompts"], design["tango_prompts"])
        self.assertNotIn("GEMINI_API_KEY", os.environ)
        self.assertNotIn(key, json.dumps(plan))
        self.assertNotIn("private-diagnostic", json.dumps(plan))
        self.run_cli.side_effect = None
        for token in (key, "ya29.fake-private-token", "Bearer private-token"):
            raw = json.dumps(dict(response=json.dumps(dict(design, notes=token))))
            self.run_cli.return_value = subprocess.CompletedProcess([], 0, raw, "")
            plan = self.plan()
            self.assertNotIn(token, json.dumps([plan, agents.public_trace(plan["agent_trace"])]))

    def test_auth_error_and_bad_envelopes_keep_previous_plan(self):
        folder = self.home / ".gemini"
        folder.mkdir()
        (folder / "google_accounts.json").touch()
        private = "private-oauth-diagnostic"
        error = json.dumps(dict(error=dict(code=41, message=private)))
        with patch.object(agents, "_models", return_value=["qwen3:8b"]), \
                patch.object(agents, "_chat", return_value='{"au_params":{"hp":72}}'):
            for code, out, err, status in (
                    (1, error, "", "auth_required"), (1, "", error, "auth_required"),
                    (41, "", private, "auth_required"), (0, "broken", private, "fallback"),
                    (0, '{"response":"not JSON"}', "", "fallback"),
                    (0, '{"response":"[]"}', "", "fallback")):
                self.run_cli.return_value = subprocess.CompletedProcess([], code, out, err)
                plan = agents.plan_sound_design(self.timeline, "pair", ["gemini_director", "ollama_creative"], [])
                self.assertEqual(self.run_cli.call_args.kwargs["env"]["GOOGLE_GENAI_USE_GCA"], "true")
                self.assertEqual(plan["au_params"]["hp"], 72)
                self.assertNotIn(private, json.dumps(plan))
                row = agents.public_trace(plan["agent_trace"])[-1]
                self.assertEqual(row["status"], status)
                if status == "auth_required":
                    self.assertEqual(row["notes"], agents.GEMINI_LOGIN)
        self.run_cli.side_effect = subprocess.TimeoutExpired("gemini", 90)
        self.assertEqual(self.plan()["agent_trace"][0]["status"], "timeout")


class TestArenaEngines(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.tl = c.build_vfx_timeline("fireball", [dict(kind=k, t_ms=ms) for k, ms in
            zip(c.WINDOWS, [40, 650, 860, 1120])], duration_ms=1350, max_safe_tail_ms=1120,
            description="温暖魔法火球，猛烈爆破", spam_profile=dict(count=4, interval_ms=[240, 240]))
        recordings = cls.root / "recordings"
        recordings.mkdir()
        for i, freq in enumerate((88, 270, 440, 1910, 4330)):
            path = recordings / f"fire{i}.wav"
            path.write_bytes(s.pcm_wav(fixture(750, freq)))
            s.save_json(path.with_suffix(".json"), dict(usage_status="commercial_cleared",
                                                        source_id=f"freesound:{i}"))
        cls.index = s.AudioRAGIndex(cls.root / "acoustic_index.json")
        cls.index.scan(recordings)

    def test_detect_engines_projects_only_capabilities(self):
        fake = "never-publish-this"
        apps = self.root / "apps"
        for name in ("GarageBand", "Logic Pro", "REAPER", "Ableton Live 12 Suite"):
            (apps / (name + ".app")).mkdir(parents=True)
        status = dict(online=True, jobs=[fake], models={k: dict(total_runs=2) for k in e.MODELS})
        with patch.dict(os.environ, FREESOUND_API_KEY=fake), \
                patch.object(e.sys, "platform", "darwin"), \
                patch.object(e, "APPS", apps), patch.object(e.shutil, "which", return_value="swift"), \
                patch.object(e, "_components", return_value=dict.fromkeys(e.AU_CODES, True)), \
                patch.object(e, "_local_api", return_value=status) as probe:
            data = e.detect_engines(self.index.path)
            probe.assert_called_once_with("/api/status", timeout=1.2)
            self.assertTrue(all(data["engines"].values()) and all(data["apps"].values()))
            self.assertTrue(all(data["local_ai"]["models"].values()))
            self.assertEqual(data["freesound_cc0"], dict(configured=True, indexed=5, cleared=5))
            self.assertNotIn(fake, json.dumps(data))
        with patch.object(e, "_local_api", side_effect=TimeoutError), \
                patch.object(e, "_components", return_value=dict.fromkeys(e.AU_CODES, False)):
            self.assertFalse(e.detect_engines(self.index.path)["engines"]["local_tangoflux"])
            with self.assertRaisesRegex(ValueError, "8189"):
                g.run_generation_pipeline(self.tl, self.root / "offline", engine="local_tangoflux", index=self.index)

    def test_fireball_tight_events_and_dry_stems(self):
        batch = g.run_generation_pipeline(self.tl, self.root / "pair", index=self.index, online=False)
        self.assertEqual(len(batch["promoted"]), 10)
        for take in batch["promoted"]:
            x = sf.read(take["file_path"])[0]
            self.assertEqual(len(x), 1120 * MS)
            self.assertFalse(x[:40 * MS].any() or x[400 * MS:650 * MS].any() or x[-1].any())
            self.assertGreater(np.abs(x[41 * MS:55 * MS]).max(), .001)
            self.assertGreater(np.abs(x[650 * MS:660 * MS]).max(), .001)
            self.assertTrue(take["hard_gate"]["passed"])
            self.assertTrue(take["metrics"]["sync"][1]["in_window"])
        recipe = read_json(take["recipe_path"])
        e.export_daw_stems(recipe, self.root)
        with zipfile.ZipFile(self.root / "daw_stems.zip") as archive:
            self.assertEqual(set(archive.namelist()), {"01_transient.wav", "02_body.wav", "03_sub.wav", "README_DAW.txt"})
            hashes = set()
            for name in archive.namelist():
                if not name.endswith(".wav"):
                    continue
                raw = archive.read(name)
                hashes.add(hashlib.sha256(raw).hexdigest())
                x, rate = sf.read(io.BytesIO(raw))
                self.assertEqual((x.shape, rate, len(raw)), ((1120 * MS, 2), RATE, 44 + 1120 * MS * 4))
                self.assertTrue(x.any())
                self.assertFalse(x[450 * MS:600 * MS].any())
            self.assertEqual(len(hashes), 3)

    def test_pair_strip_silence_master_and_measure_pcm(self):
        folder = self.root / "cuts"
        wav = self.root / "delayed.wav"
        x = np.zeros((1120 * MS, 2))
        x[65 * MS:365 * MS] = fixture(300, 688)
        x[700 * MS:1100 * MS] = fixture(400, 219)
        wav.write_bytes(s.pcm_wav(x))
        a = dict(start_ms=15, end_ms=365, fade_ms=47, category="heavy_cast")
        b = dict(start_ms=645, end_ms=1100, fade_ms=72, category="heavy_impact")
        report = e.trim_game_pair(wav, self.tl, folder, a, b)
        self.assertTrue(report["passed"], report)
        with zipfile.ZipFile(folder / "game_pair.zip") as archive:
            self.assertEqual(set(archive.namelist()), {"cast.wav", "impact.wav", "trim_report.json"})
            self.assertEqual(json.loads(archive.read("trim_report.json")), report)
            for key, target in (("cast", -21), ("impact", -19)):
                path = folder / (key + ".wav")
                self.assertEqual(archive.read(path.name), path.read_bytes())
                info = sf.info(path)
                self.assertEqual((info.channels, info.samplerate, info.subtype), (2, RATE, "PCM_16"))
                self.assertEqual(path.stat().st_size, 44 + info.frames * 4)
                decoded = sf.read(path)[0]
                self.assertFalse(decoded[[0, -1]].any())
                m = meter.measure_audio(decoded)
                self.assertGreater(report[key]["trimmed_ms"], 45)
                self.assertAlmostEqual(m["lufs"], target, delta=.5)
                self.assertEqual(report[key]["integrated_lufs"], m["lufs"])
                self.assertLessEqual(m["onset_ms"], 5)
                self.assertLessEqual(m["true_peak_dbtp"], -1.5)
                self.assertLessEqual(m["dc_offset_max_abs"], .015)
                self.assertEqual(m["clipped_samples"], 0)
        for invalid in (dict(a, start_ms=False), dict(a, end_ms=1300), dict(a, fade_ms=-1), dict(a, category="light_impact")):
            with self.assertRaises(ValueError):
                e.trim_game_pair(wav, self.tl, folder, invalid, b)
        silent = dict(start_ms=450, end_ms=610, fade_ms=40)
        bad = e.trim_game_pair(wav, self.tl, folder / "silent", silent, b)
        self.assertFalse(bad["cast"]["passed"])
        self.assertFalse((folder / "silent" / "game_pair.zip").exists())

    def test_apple_session_preroll_and_binary_cache(self):
        calls = []

        def swift(args, **kwargs):
            if args[0] == "swiftc":
                calls.append("build")
                Path(args[-1]).write_bytes(b"mock-only")
            else:
                calls.append("render")
                folder = Path(args[-1])
                cue, = read_json(folder / "session.json")
                self.assertEqual(len(cue["tracks"]), 3)
                if calls.count("render") == 2:
                    self.assertEqual([cue[k] for k in ("hp", "warmth", "shelf", "wet")], [180, -3, 2, 12])
                    self.assertEqual([t["cents"] for t in cue["tracks"]], [0, -120, 0])
                self.assertTrue(any(t["cents"] for t in cue["tracks"]))
                tracks = [sf.read(folder / t["file"])[0] for t in cue["tracks"]]
                self.assertTrue(all(len(x) == cue["frames"] and not x[:7200].any() for x in tracks))
                sf.write(folder / "mix.caf", sum(tracks), RATE, subtype="FLOAT")
            return subprocess.CompletedProcess(args, 0)

        inputs = dict.fromkeys(e.STEMS, fixture())
        with patch.object(e.sys, "platform", "darwin"), patch.object(e.subprocess, "run", side_effect=swift):
            for params in (None, dict(hp=999, warmth=-20, shelf=20, wet=40, body_cents=-300)):
                result = e.render_au(inputs, self.root, self.root, params)
                np.testing.assert_allclose(result, fixture() * 3, atol=1e-6)
        self.assertEqual(calls, ["build", "render", "render"])
        self.assertEqual(agents.clamp_au(dict(hp=True, wet=float("nan"), shelf="6")), agents.clamp_au())
        self.assertEqual(agents.clamp_au(dict(hp=-9, warmth=99, shelf=-19, wet=-2, body_cents=121)),
                         dict(hp=20, warmth=4, shelf=-6, wet=0, body_cents=120))

    def test_pipeline_validation_and_dynamic_ollama_models(self):
        self.assertEqual(e.normalize_pipeline("garageband_au"), dict(
            sources=["freesound_cc0"], processors=["python_dsp", "apple_au"], agents=[]))
        self.assertEqual(e.normalize_pipeline(dict(engine="local_hybrid", hybrid_au=True)),
                         e.normalize_pipeline(dict(sources=["local_tangoflux", "freesound_cc0", "local_tangoflux"],
                                                   processors=["apple_au"])))
        for bad in (dict(pipeline={}), dict(sources=[]), dict(sources="local_acestep"),
                    dict(sources=["freesound_cc0"], agents=["unknown"]),
                    dict(sources=["local_tangoflux"], processors=["shell"]),
                    dict(sources=["local_acestep"], creative_model="../bad model")):
            with self.assertRaises(ValueError):
                e.normalize_pipeline(bad)
        installed = [dict(name=m) for m in ("qwen3:8b", "qwen3:32b", "qwen3-coder:30b", "nomic-embed-text")]
        with patch.object(agents, "_ollama", return_value=dict(models=installed)) as tags:
            info = agents.detect_agents("qwen3:32b")
            tags.assert_called_once_with("/api/tags", timeout=1.0)
            self.assertEqual(info["ollama_creative"]["model"], "qwen3:32b")
            self.assertEqual(info["ollama_critic"]["model"], "qwen3-coder:30b")
            self.assertNotIn("nomic-embed-text", json.dumps(info))
            self.assertEqual(agents.detect_agents()["ollama_creative"]["model"], "qwen3:8b")

    def test_director_read_only_json_timeout_and_fallback(self):
        fake = "do-not-forward-this-secret"
        with patch.dict(os.environ, FREESOUND_API_KEY=fake, FOUNDRY_CODEX_MODEL="o4-mini"), \
                patch.object(agents, "HOME", self.root), \
                patch.object(agents, "_codex_bin", return_value="/mock/codex"), \
                patch.object(agents, "_models", return_value=["qwen3:8b"]), \
                patch.object(agents, "_chat", return_value='{"au_params":{"hp":85}}'), \
                patch.object(agents.subprocess, "Popen") as popen:
            def reply(data, timeout):
                self.assertEqual(timeout, 150)
                self.assertNotIn(fake, data.decode())
                self.assertIn('"hp": 85', data.decode())
                args, = popen.call_args.args
                self.assertEqual(args[:5], ["/mock/codex", "exec", "--sandbox", "read-only", "--ephemeral"])
                self.assertIn("o4-mini", args)
                self.assertNotIn("FREESOUND_API_KEY", popen.call_args.kwargs["env"])
                out = Path(args[args.index("-o") + 1])
                out.write_text('{"au_params":{"shelf":-2}}')

            child = popen.return_value
            child.returncode = 0
            child.communicate.side_effect = reply
            args = (dict(self.tl, description=fake), "pair", ["ollama_creative", "codex_director"], [])
            plan = agents.plan_sound_design(*args)
            self.assertEqual((plan["au_params"]["hp"], plan["au_params"]["shelf"]), (85, -2))
            self.assertNotIn(fake, json.dumps(plan))
            child.communicate.side_effect = subprocess.TimeoutExpired("mock", 150)
            with patch.object(agents.os, "killpg") as kill:
                result = agents.plan_sound_design(*args)
                self.assertEqual(result["agent_trace"][-1]["status"], "timeout")
                self.assertEqual(result["au_params"]["hp"], 85)
                kill.assert_called_once()
            with patch.object(agents, "_chat", side_effect=TimeoutError), \
                    patch.object(agents, "_codex", return_value="not JSON"):
                result = agents.plan_sound_design(*args)
                self.assertEqual([r["status"] for r in result["agent_trace"]], ["timeout", "fallback"])
                self.assertEqual(result["au_params"], agents.clamp_au())
                mutation = agents.plan_mutation({}, "太长", args[2])
                self.assertNotIn("directions", mutation)

    def test_three_sources_all_au_agent_order_and_recheck(self):
        calls, resident, seen = [], {"qwen3:8b", "qwen3-coder:30b"}, {}
        prompts = dict(transient="hot ignition", body="warm fire surge", sub="deep thump")

        def ollama(path, payload=None, timeout=1):
            if path == "/api/tags":
                return dict(models=[dict(name=m) for m in ("qwen3:8b", "qwen3-coder:30b")])
            if path == "/api/ps":
                return dict(models=[dict(name=m) for m in resident])
            if path == "/api/generate":
                self.assertEqual(payload["keep_alive"], 0)
                resident.discard(payload["model"])
                calls.append("unload")
                return {"done": True}
            if payload["model"] == "qwen3:8b":
                calls.append("creative")
                draft = dict(freesound_queries=["warm burst"], tango_prompts=prompts, au_params=dict(hp=88))
            else:
                calls.append("critic")
                report = json.loads(payload["messages"][0]["content"].splitlines()[-1])["input"]
                brief = report["takes"]
                self.assertEqual(len(brief), 12)
                self.assertEqual(np.shape(report["distance_matrix"]), (12, 12))
                seen["report"] = report
                ids = [v["take_id"] for v in brief]
                seen["ids"] = ids
                draft = dict(score_adjustments={ids[0]: 90, ids[1]: -60, "unknown": 8},
                             patch_suggestions={ids[0]: {"high_shelf_db": -1}, ids[1]: {"plugin": 1},
                                                ids[2]: {"shift_ms": 900}, "unknown": {"gain_db": -2}})
            return dict(message=dict(content=json.dumps(draft)))

        def gemini(prompt):
            calls.append("gemini")
            data = json.loads(prompt.splitlines()[-1])
            draft = data["draft"]
            if "tango_prompts" in draft:
                return dict(au_params=dict(warmth=3), notes="保留火焰质感")
            first, second = seen["ids"][:2]
            return dict(score_adjustments={first: 81, second: -19, "unknown": 3},
                        patch_suggestions={first: {"high_shelf_db": -1}, second: {"shell": 1}},
                        notes="降低刺耳频段")

        def director(prompt):
            calls.append("director")
            data = json.loads(prompt.splitlines()[-1])
            draft = data["draft"]
            if "tango_prompts" in draft:
                return json.dumps(dict(au_params=dict(wet=100), tango_prompts=dict(body="refined fire")))
            return json.dumps(dict(draft, notes="收紧高频。"))

        def audio(path, payload, timeout):
            self.assertFalse(resident)
            calls.append(path)
            role = payload["output_name"].split("_")[-1]
            out = Path(payload["out_dir"]) / "audio.wav"
            freq = 421 if "bgm" in path else dict(transient=1460, body=454, sub=77)[role]
            sf.write(out, fixture(900, freq), RATE)
            return dict(ok=True, output_wav=str(out))

        def au(tracks, scratch, au_params):
            self.assertEqual((au_params["hp"], au_params["warmth"], au_params["wet"]), (88, 3, 12))
            calls.append("au")
            return sum(tracks.values())

        cfg = dict(sources=list(e.SOURCES), processors=["apple_au"], agents=list(reversed(agents.ROLES)))
        folder = self.root / "agents"
        with patch.object(agents, "_ollama", side_effect=ollama), \
                patch.object(agents, "_gemini_bin", return_value="mock"), \
                patch.object(agents, "_gemini_auth_ready", return_value=True), \
                patch.object(agents, "_call_gemini", side_effect=gemini), \
                patch.object(agents, "_codex_bin", return_value="mock"), \
                patch.object(agents, "_codex", side_effect=director), \
                patch.object(e, "_local_api", side_effect=audio), patch.object(e, "render_au", side_effect=au), \
                patch.object(s, "search_freesound_cc0", return_value=[]) as search:
            batch = g.run_generation_pipeline(self.tl, folder, pipeline=cfg, index=self.index)
        search.assert_called_once_with("warm burst")
        self.assertEqual(calls[:9], ["creative", "gemini", "director", "unload", "unload"]
                         + ["/api/sfx/generate"] * 3 + ["/api/bgm/generate"])
        self.assertEqual([r["status"] for r in batch["agent_trace"]], ["ok"] * 6)
        c.validate_llm_qa_verdict(read_json(folder / "llm_qa_verdict.json"))
        c.validate_audio_inspection_report(read_json(folder / "audio_inspection_report.json"))
        handle = t.Tournament(self.root / "private.db", "agent_test")
        ballot = handle.create(batch)
        for count in (2, 2, 1):
            public = json.dumps([handle.get_state(), web.reveal(handle._read()), ballot], ensure_ascii=False)
            for key in ("agent_trace", "assigned_pool", "safe", "tango_prompts", "source_ids", "score_adjustments",
                        "gemini_director", "保留火焰质感", "降低刺耳频段", "distance_matrix"):
                self.assertNotIn('"' + key + '"', public)
            ballot = handle.submit_ballot(
                ballot["ballot_id"],
                [item["blind_slot_token"] for item in ballot["slots"][:count]],
                state_version=ballot["state_version"],
                idempotency_key=ballot["ballot_id"],
            )
        self.assertEqual(len(ballot["agent_trace"]), 6)
        self.assertNotIn("take_", json.dumps(web.reveal(handle._read())["agent_trace"]))

    def test_vram_guard_blocks_resident_models_and_ace_alone(self):
        with patch.object(agents, "_models", return_value=["qwen3-coder:30b"]), \
                patch.object(agents, "_ollama", return_value={}), patch.object(e, "_local_api") as service:
            with self.assertRaises(RuntimeError):
                g.run_generation_pipeline(self.tl, self.root / "busy", pipeline=dict(sources=["local_acestep"]),
                                          index=self.index)
            service.assert_not_called()

        def bgm(path, payload, timeout):
            self.assertEqual(path, "/api/bgm/generate")
            out = Path(payload["out_dir"]) / "ace.wav"
            sf.write(out, fixture(1000, 330), RATE)
            return dict(ok=True, output_wav=str(out))

        with patch.object(e, "_local_api", side_effect=bgm) as service:
            batch = g.run_generation_pipeline(self.tl, self.root / "ace", pipeline=dict(sources=["local_acestep"]),
                                              index=self.index, cue_mode="impact")
            service.assert_called_once()
            self.assertTrue(all(r["usage_status"] == "license_review" and not r["contains_tangoflux"]
                                for r in batch["promoted"]))

    def test_au_fallback_and_single_impact(self):
        with patch.object(e.sys, "platform", "darwin"), \
                patch.object(e, "_au_binary", return_value="mock"), \
                patch.object(e.subprocess, "run", return_value=subprocess.CompletedProcess([], 69)) as render:
            batch = g.run_generation_pipeline(self.tl, self.root / "au", index=self.index, online=False,
                                              engine="garageband_au", cue_mode="impact")
        self.assertEqual(render.call_count, 1)
        self.assertTrue(all(r["renderer"] == "python_fallback_from_au"
                            for r in read_json(self.root / "au" / "render_report.json")))
        self.check_single(batch, 320, 650)

    def check_single(self, batch, lo, hi):
        self.assertEqual(len(batch["promoted"]), 10)
        for take in batch["promoted"]:
            result = meter.inspect_audio(take["file_path"], batch["vfx_timeline"])
            self.assertTrue(result["hard_gate"]["passed"])
            m = result["metrics"]
            self.assertLessEqual(m["onset_ms"], 5)
            self.assertTrue(lo <= m["duration_ms"] <= hi)
            self.assertEqual(m["sync"][0]["t_ms"], 0)
            self.assertTrue(m["sync"][0]["in_window"])
            self.assertFalse(sf.read(take["file_path"])[0][-1].any())

    def test_tango_batch_cap_and_hybrid_provenance(self):
        def generate(path, body, timeout):
            self.assertEqual(path, "/api/sfx/generate")
            output = Path(body["out_dir"]) / (body["output_name"] + ".wav")
            role = body["output_name"].split("_")[-1]
            sf.write(output, fixture(900, dict(transient=1460, body=454, sub=77)[role]), 44100)
            return dict(ok=True, output_wav=str(output))

        for engine in ("local_tangoflux", "local_hybrid"):
            hybrid = engine == "local_hybrid"
            with patch.object(e, "_local_api", side_effect=generate) as api, \
                    patch.object(e, "render_au", return_value=None) as au:
                result = g.run_generation_pipeline(self.tl, self.root / engine, engine=engine,
                    cue_mode="cast" if hybrid else "pair", hybrid_au=hybrid, index=self.index, online=False)
            self.assertEqual(api.call_count, 3)
            self.assertEqual(au.call_count, int(hybrid))
            self.assertEqual(Counter(t["assigned_pool"] for t in result["promoted"]), c.QUOTAS)
            for take in result["candidates"]:
                research = not hybrid or take["assigned_pool"] != "safe"
                recipe = read_json(take["recipe_path"])
                for doc in (take, recipe):
                    self.assertEqual(doc["contains_tangoflux"], research)
                    self.assertEqual(doc["usage_status"], "research_only" if research else "commercial_cleared")


class TestPipelineAndTournament(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.tl = c.build_vfx_timeline("burst", description="柔暖火球", keyframes=[
            dict(kind="anticipation", tick=0), dict(kind="impact_peak", tick=95),
            dict(kind="sustain_tail", tick=123), dict(kind="fade_out", tick=176)])
        cls.idx = s.AudioRAGIndex(cls.root / "acoustic_index.json")
        assets = cls.root / "sources"
        assets.mkdir()
        for i in range(8):
            (assets / f"fire{i}.wav").write_bytes(s.pcm_wav(fixture(620, 100 + 250 * i)))
        cls.idx.scan([assets])
        with patch.object(s, "search_freesound_cc0", side_effect=s.SourceError("offline")) as search:
            cls.batch = g.run_generation_pipeline(cls.tl, cls.root / "batch", index=cls.idx)
            search.assert_called_once()
        cls.candidates = cls.batch["candidates"]
        cls.promoted = cls.batch["promoted"]
        cls.db = cls.root / "foundry.db"

    def test_30_to_10_reports_determinism_and_dedup(self):
        self.assertEqual(Counter(r["assigned_pool"] for r in self.candidates), g.DRAWS)
        self.assertEqual(Counter(r["assigned_pool"] for r in self.promoted), c.QUOTAS)
        self.assertEqual(len({r["sha256"] for r in self.promoted}), 10)
        self.assertTrue(all(r["hard_gate"]["passed"] for r in self.promoted))
        folder = Path(self.batch["output_dir"])
        report = c.validate_audio_inspection_report(read_json(folder / "audio_inspection_report.json"))
        c.validate_llm_qa_verdict(read_json(folder / "llm_qa_verdict.json"))
        matrix = np.array(report["batch_context"]["distance_matrix"])
        self.assertEqual(matrix.shape, (30, 30))
        np.testing.assert_array_equal(matrix, matrix.T)
        self.assertTrue((matrix.diagonal() == 0).all())
        other = g.run_generation_pipeline(self.tl, self.root / "same-seed", index=self.idx, online=False)
        self.assertEqual([r["sha256"] for r in self.candidates], [r["sha256"] for r in other["candidates"]])

    def test_patch_whitelist_and_two_attempt_cap(self):
        original = read_json(self.promoted[0]["recipe_path"])
        for operator in ({"plugin": 1}, {"shift_ms": 21}, {"gain_db": float("nan")}, {}, {"gain_db": True}):
            with self.assertRaises(ValueError):
                g.apply_dsp_patch(original, operator)
        rec = g.apply_dsp_patch(original, {"trim_leading_ms": 1, "shift_ms": 1, "fade_tail_to_ms": 650,
                                           "high_shelf_db": -1, "low_shelf_db": 1, "compress_gentle": 1.6})
        rec = g.apply_dsp_patch(rec, {"gain_db": -2})
        self.assertTrue(g.render_recipe(rec).startswith(b"RIFF"))
        with self.assertRaises(ValueError):
            g.apply_dsp_patch(rec, {"gain_db": -1})

    def test_mutation_and_attenuation_only_listening_copies(self):
        champ = self.promoted[0]
        before = Path(champ["file_path"]).read_bytes()
        self.assertEqual(g.parse_feedback("尾巴太长，刺耳，太软，慢"), g.parse_feedback("too long, harsh, weak, slow"))
        group = [champ] + g.mutate_from_champion(champ, "拖沓，太吵，不够重", self.root / "mutate")
        self.assertEqual(len({r["sha256"] for r in group}), 5)
        self.assertTrue(all(r["hard_gate"]["passed"] for r in group))
        result = g.build_loudness_matched_copies(group, self.root / "copies", -17.)
        for take, match in zip(group, result["copies"]):
            self.assertLessEqual(match["gain_db"], 0)
            x = sf.read(match["file_path"])[0]
            self.assertAlmostEqual(meter.integrated_lufs(x)[0], result["matched_lufs"], delta=.25)
        self.assertEqual(before, Path(champ["file_path"]).read_bytes())

    def _vote(self, handle, ballot, indices, action="continue"):
        args = dict(ballot_id=ballot["ballot_id"], state_version=ballot["state_version"],
                    selections=[ballot["slots"][i]["blind_slot_token"] for i in indices],
                    action=action, idempotency_key=ballot["ballot_id"])
        result = handle.submit_ballot(**args)
        self.assertEqual(handle.submit_ballot(**args), result)
        return result

    def _round_one(self):
        handle = t.Tournament(self.db, self._testMethodName)
        ballot = handle.create(self.batch)
        for count in (2, 2, 1):
            ballot = self._vote(handle, ballot, list(range(count)))
        self.assertEqual(ballot["stage"], t.CHAMPION)
        return handle, ballot

    def test_defense_lock_cooldown_and_delete_rollback(self):
        handle, state = self._round_one()
        locked = handle.finalize(state_version=state["state_version"], idempotency_key="finish")
        self.assertEqual(locked["stage"], t.LOCKED)
        with self.assertRaises(t.Conflict):
            handle.begin_feedback("late", state_version=locked["state_version"], idempotency_key="late")

        home = self.root / "deletion"
        app = web.Arena(home)
        self.addCleanup(app.queue.shutdown)
        tid = "a" * 32
        wh = web.WebTournament(app.db, tid)
        ballot = wh.create(self.batch)
        for count in (2, 2, 1):
            ballot = self._vote(wh, ballot, list(range(count)))
        wh.finalize(state_version=ballot["state_version"], idempotency_key="lock")
        mix = t.style_mix(wh._read())
        with closing(app.connect()) as db:
            db.execute("INSERT INTO arena_projects VALUES (?,?)",
                       (tid, json.dumps(dict(vfx=dict(name="fire"), description="fire", category="light_cast"))))
        self.assertTrue(app.delete_tournament(tid)["deleted"])
        self.assertEqual(app.anchors()[0]["id"], tid)
        self.assertEqual(app.style_mix(tid), mix)

    def test_concurrent_double_click_idempotency(self):
        a = t.Tournament(self.db, "concurrent")
        ballot = a.create(self.batch)
        tokens = [slot["blind_slot_token"] for slot in ballot["slots"][:2]]
        args = dict(ballot_id=ballot["ballot_id"], state_version=1, idempotency_key="doubleclick")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: t.Tournament(self.db, a.id).submit_ballot(selections=tokens, **args),
                                    range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0]["stage"], t.B)


if __name__ == "__main__":
    unittest.main(verbosity=2)
