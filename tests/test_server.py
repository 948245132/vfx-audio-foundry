"""Standalone HTTP server, sandbox CSP, CLI, and end-to-end Blind Arena tests."""
from http.client import HTTPConnection
import io
import json
from pathlib import Path
import re
import secrets
import socket
import sys
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import patch
import wave
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from audio_foundry import agents, cli, engines, server, sources, web  # noqa: E402


class TestStandaloneServerAndCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "foundry_home"
        self.http = server.create_server(0, home=self.home, bind=False, seed_demo_if_empty=True)
        self.addCleanup(self.http.server_close)
        try:
            self.http.server_bind()
            self.http.server_activate()
        except PermissionError:
            self.listener = None
        else:
            self.listener = Thread(target=self.http.serve_forever, daemon=True)
            self.listener.start()
            self.addCleanup(self._stop_listener)

    def _stop_listener(self):
        self.http.shutdown()
        self.listener.join()

    def request(self, path, obj=None, status=200, headers=None, method=None):
        client = HTTPConnection("127.0.0.1", self.http.server_port if self.listener else 8191, timeout=60)
        if not self.listener:
            client.sock, peer = socket.socketpair()
            client.sock.settimeout(60)
            Thread(target=self.http.process_request_thread, args=(peer, ("127.0.0.1", 0)), daemon=True).start()
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8") if isinstance(obj, dict) else obj
        mime = "application/json" if isinstance(obj, dict) else "application/octet-stream"
        try:
            client.request(method or ("GET" if obj is None else "POST"), path, data,
                           {"Content-Type": mime, **(headers or {})})
            with client.getresponse() as res:
                payload = res.read()
                self.assertEqual(res.status, status, (path, res.status, payload[:200]))
                if res.getheader("Content-Type", "").startswith("application/json"):
                    return json.loads(payload)
                return payload, res.headers
        finally:
            client.close()

    def test_ui_catalog_sandbox_uploads_and_security(self):
        for route in ("/", "/arena"):
            panel, headers = self.request(route)
            self.assertIn(b'sandbox="allow-scripts"', panel)
            self.assertIn(b"VFX AUDIO FOUNDRY", panel)
            self.assertNotIn("对点审听台".encode("utf-8"), panel)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])

        effects = self.request("/api/arena/catalog")["effects"]
        self.assertEqual(len(effects), 6)
        self.assertEqual(effects[0]["id"], "fireball")

        sandbox = {"Origin": "null"}
        self.assertIn(b"createVFX", self.request("/arena/demos/fireball.js", headers=sandbox)[0])
        self.assertIn(b"OrbitControls", self.request(web.SCRIPT, headers=sandbox)[0])
        self.request("/arena/demos/%2e%2e/arena.html", status=400)
        self.request("/api/arena/tournaments", headers=sandbox, status=403)
        self.request("/api/arena/engines", headers=sandbox, status=403)
        self.request("/api/arena/generate", {}, headers=sandbox, status=403)

        for callback in web.CALLBACKS:
            body, _ = self.request(callback + "?code=secret-code&token=secret-token")
            self.assertNotIn(b"secret-code", body)

        upload = "/api/arena/upload?name="
        effect = self.request(upload + "custom.js", b"export default function createVFX(){return {group:null}}", 201)
        doc, headers = self.request(effect["url"])
        self.assertIn("sandbox allow-scripts;", headers["Content-Security-Policy"])
        self.assertNotIn("allow-same-origin", headers["Content-Security-Policy"])
        self.assertIn(b"importmap", doc)

        sample = b'<script type="module">import * as THREE from "https://unpkg.com/three@0.171.0/build/three.module.js"</script>'
        standalone = self.request(upload + "effect.html", sample, 201)
        html_doc, _ = self.request(standalone["url"])
        self.assertNotIn(b"unpkg", html_doc)
        self.assertIn(b"data-player", html_doc)

        for entry in ("../index.html", "/index.html", "C:/index.html", "foo\\x.html", "symlink.js", "fx/index.html"):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as archive:
                member = zipfile.ZipInfo(entry)
                if entry == "symlink.js":
                    member.external_attr = 0o120777 << 16
                archive.writestr(member, sample)
            ok = entry == "fx/index.html"
            res = self.request(upload + "vfx.zip", buf.getvalue(), 201 if ok else 400)
            if ok:
                zdoc, zheaders = self.request(res["url"])
                self.assertIn(b"data-player", zdoc)
                self.assertNotIn("allow-same-origin", zheaders["Content-Security-Policy"])

        fake_mp4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
        video = self.request(upload + "clip.mp4", fake_mp4, 201)
        chunk, _ = self.request(video["url"], status=206, headers={"Range": "bytes=4-7"})
        self.assertEqual(chunk, b"ftyp")

    def test_end_to_end_blind_arena_trim_export_and_delete(self):
        def wait_job(path, body):
            row = self.request(path, body, 202)
            deadline = time.monotonic() + 180
            while row["status"] in ("queued", "running") and time.monotonic() < deadline:
                self.assertNotIn("agent_trace", row)
                self.assertNotIn("pool", row)
                time.sleep(.2)
                row = self.request("/api/arena/jobs/" + row["job_id"])
            self.assertEqual(row["status"], "done", row["phase"])
            return row["tournament_id"]

        config = dict(
            vfx_id="fireball",
            description="温暖魔法火球",
            online=False,
            category="light_cast",
            engine="freesound_cc0_dsp",
            cue_mode="pair",
            total_duration_ms=1350,
            keyframes=dict(anticipation=40, impact_peak=650, sustain_tail=860, fade_out=1120),
        )
        tid = wait_job("/api/arena/generate", config)
        base, blind = "/api/arena/tournaments/" + tid, "/api/blind/tournaments/" + tid
        self.request(base + "/export", status=409)
        self.request(base + "/champion", status=409)

        def vote(count, action="select"):
            ballot = self.request(blind + "/ballot")
            self.assertEqual(len(ballot["slots"]), count)
            for slot in ballot["slots"]:
                self.assertEqual(set(slot), {"key", "blind_slot_token", "matched_token", "mastered_token"})
                self.assertTrue(all(re.fullmatch(web.TOKEN, v) for k, v in slot.items() if k != "key"))
            media_url = "/api/blind/media/" + ballot["slots"][0]["matched_token"]
            wav_bytes, headers = self.request(media_url)
            self.assertTrue(wav_bytes.startswith(b"RIFF"))
            self.assertEqual(headers["Cache-Control"], "no-store")
            picks = [] if action == "veto_all" else [s["blind_slot_token"] for s in ballot["slots"][:ballot["selection_count"]]]
            body = dict(ballot_id=ballot["ballot_id"], selections=picks, state_version=ballot["state_version"],
                        idempotency_key=secrets.token_hex(16), action=action, feedback="")
            outcome = self.request(blind + "/vote", body)
            self.assertEqual(outcome, self.request(blind + "/vote", body))
            self.request(media_url, status=404)
            return outcome

        self.assertEqual(vote(5)["stage"], web.t.B)
        self.assertEqual(vote(5)["stage"], web.t.FINALS)
        champ = vote(4)
        self.assertEqual(len(champ["reveal"]), 10)
        self.assertEqual(sum(x["champion"] for x in champ["reveal"]), 1)

        cuts = dict(champ["trim"], state_version=champ["state_version"])
        exported = self.request(base + "/trim-export", cuts)
        self.assertTrue(exported["passed"], exported)
        self.assertEqual(set(exported["downloads"]), set(web.DELIVERIES))
        daw_zip, _ = self.request(exported["downloads"]["daw"])
        with zipfile.ZipFile(io.BytesIO(daw_zip)) as pkg:
            self.assertEqual(set(pkg.namelist()), {"01_transient.wav", "02_body.wav", "03_sub.wav", "README_DAW.txt"})

        wait_job(base + "/evolve", dict(state_version=champ["state_version"], feedback="尾巴太长，稍微收短"))
        locked = vote(5, "finalize")
        self.assertEqual(locked["stage"], web.t.LOCKED)
        master_wav, _ = self.request(base + "/export")
        with wave.open(io.BytesIO(master_wav)) as audio:
            self.assertEqual((audio.getframerate(), audio.getsampwidth(), audio.getnchannels()), (48000, 2, 2))
        anchors = self.request("/api/arena/anchors")["anchors"]
        self.assertEqual(anchors[0]["id"], tid)

        self.assertTrue(self.request(base, method="DELETE")["deleted"])
        self.request(base + "/state", status=404)
        self.assertEqual(self.request("/api/arena/anchors")["anchors"], anchors)

    def test_cli_subcommands_offline(self):
        cli_home = self.root / "cli_home"
        out_dir = self.root / "cli_run"
        with patch.object(agents, "_ollama", side_effect=ConnectionRefusedError), \
                patch.object(engines, "_local_api", side_effect=ConnectionRefusedError):
            self.assertEqual(cli.main(["seed-demo", "--home", str(cli_home)]), 0)
            self.assertEqual(cli.main(["detect", "--home", str(cli_home)]), 0)
            self.assertEqual(cli.main([
                "generate",
                "--home", str(cli_home),
                "--out", str(out_dir),
                "--description", "温暖魔法火球",
                "--offline",
            ]), 0)
            promoted = sorted(out_dir.glob("take_*.wav"))
            self.assertGreaterEqual(len(promoted), 10)
            self.assertEqual(cli.main([
                "inspect", str(promoted[0]),
                "--anticipation-ms", "40", "--impact-ms", "650", "--fade-out-ms", "1120",
            ]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
