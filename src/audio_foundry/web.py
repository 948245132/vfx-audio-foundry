"""Loopback Audio Foundry web backend. Only public projections cross the HTTP boundary."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import html
import json
import math
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import threading
from urllib.parse import quote, unquote
import zipfile

import audio_foundry as foundry
from audio_foundry import agents, config, contracts, engines, sources, tournament as t

WEB_ASSETS = Path(__file__).resolve().parent / "web_assets"
DEMOS_DIR = WEB_ASSETS / "demos"
ASSETS = {".js", ".mjs", ".json", ".png", ".jpg", ".webp", ".glsl", ".frag", ".vert", ".wasm", ".css"}
MODULES = {".js", ".mjs"}
VIDEOS = {".mp4", ".webm"}
MAX_BYTES = 30_000_000
MAX_VIDEO = 256_000_000
ID = r"[a-f0-9]{32}"
TOKEN = r"[A-Za-z0-9_-]{22}"
CALLBACKS = ("/oauth/freesound/callback", "/auth/freesound/callback")
SCRIPT = "/arena/arena.js"
CATEGORIES = ("light_cast", "light_impact", "heavy_cast", "heavy_impact", "ultimate", "charge_loop")
SUMMARY = ("stage", "cycle_id", "round_id", "state_version")
PROGRESS = dict(foundry.PROGRESS)
DELIVERIES = {"cast": "cast.wav", "impact": "impact.wav", "zip": "game_pair.zip", "daw": "daw_stems.zip"}


class Invalid(ValueError):
    """Safe, fixed messages for users. Worker and filesystem errors remain private."""


def pick(data, keys):
    return {key: data[key] for key in keys}


def asset_request(route):
    return route == SCRIPT or route.startswith(("/arena/vendor/", "/arena/demos/", "/arena/files/"))


def parts(name):
    items = name.split("/")
    if (len(items) > 20 or len(name) > 1024 or re.search(r'[\\:\x00-\x1f\x7f?#%]', name)
            or any(not p or p.startswith(".") or p != p.strip() or p.endswith(".") for p in items)):
        raise Invalid("文件路径不安全")
    return items


def asset_path(root, name, allowed):
    path = root.joinpath(*parts(unquote(name, errors="strict")))
    if path.suffix.lower() not in allowed or path.resolve() != path or not path.is_file():
        raise KeyError
    return path


def unpack(archive, folder):
    with zipfile.ZipFile(archive) as package:
        files = package.infolist()
        if len(files) > 100 or sum(i.file_size for i in files) > MAX_BYTES:
            raise Invalid("ZIP 最多包含 100 项，解压总量不超过 30 MB")
        entries, seen = [], set()
        for item in files:
            name = item.filename.removesuffix("/")
            path = folder.joinpath(*parts(name))
            kind = stat.S_IFMT(item.external_attr >> 16)
            if (kind not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)
                    or item.orig_filename != item.filename or name.casefold() in seen
                    or item.flag_bits & 1 or path.resolve() != path or item.file_size > MAX_BYTES):
                raise Invalid("ZIP 不允许链接、重复路径或加密文件")
            seen.add(name.casefold())
            if item.is_dir():
                continue
            ext = path.suffix.lower()
            if ext not in ASSETS | {".html"}:
                raise Invalid("ZIP 包含不支持的文件类型")
            if ext in MODULES | {".html"}:
                rank = ["index.html", "main.js", "main.mjs", "index.js", "index.mjs", "app.js", "app.mjs"]
                base = path.name.lower()
                entries.append((rank.index(base) if base in rank else len(rank), name.count("/"), name))
        if not entries:
            raise Invalid("ZIP 缺少 HTML 或 JS 入口")
        remaining = MAX_BYTES
        for item in files:
            if item.is_dir():
                continue
            dest = folder / item.filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            with package.open(item) as src, dest.open("xb") as out:
                while True:
                    block = src.read(131072)
                    if not block:
                        break
                    remaining -= len(block)
                    if remaining < 0:
                        raise Invalid("解压数据超过 30 MB")
                    out.write(block)
        return min(entries)[2]


def ingest(stream, size, filename, root):
    if len(parts(filename)) != 1:
        raise Invalid("请上传单个文件")
    ext = Path(filename).suffix.lower()
    if ext not in VIDEOS | MODULES | {".zip", ".html"}:
        raise Invalid("支持 JS、MJS、HTML、ZIP、MP4 和 WebM")
    if not 0 < size <= (MAX_VIDEO if ext in VIDEOS else MAX_BYTES):
        raise Invalid("特效上限 30 MB，视频上限 256 MB")
    uid = secrets.token_hex(16)
    folder = root / uid
    if folder.resolve() != folder:
        raise Invalid("隔离目录不可用")
    folder.mkdir(parents=True, exist_ok=False)
    try:
        entry = "main" + ext
        path = folder / entry
        with path.open("xb") as out:
            while size:
                block = stream.read(min(size, 131072))
                if not block:
                    raise Invalid("上传中断")
                size -= len(block)
                out.write(block)
        if ext == ".zip":
            entry = unpack(path, folder)
            path.unlink()
        if ext in VIDEOS:
            with path.open("rb") as video:
                header = video.read(12)
            if not (header[4:8] == b"ftyp" if ext == ".mp4" else header.startswith(b"\x1aE\xdf\xa3")):
                raise Invalid("视频格式不匹配")
        else:
            (folder / entry).read_text(encoding="utf-8-sig")
    except Exception as exc:
        shutil.rmtree(folder, ignore_errors=True)
        if isinstance(exc, Invalid):
            raise
        raise Invalid("文件损坏或格式不受支持") from None
    return uid, entry


# Rewrite public Three.js CDN URLs to our configured importmap targets (local or pinned CDN).
_CDN = re.compile(
    r"""(?:https?:)?//(?:(?:cdn\.jsdelivr\.net/npm/|unpkg\.com/|esm\.sh/|cdn\.skypack\.dev/)three(?:@[\w.^~-]+)?"""
    r"""|cdnjs\.cloudflare\.com/ajax/libs/three\.js/[\w.-]+)"""
    r"""(?:/(?:build/)?three(?:\.module)?(?:\.min)?\.(?:m?js)|/\+esm|/(?:examples/jsm|addons)/|/?(?=["']))""", re.I)


def import_map(local_three):
    if local_three:
        return {
            "three": "/arena/vendor/three/build/three.module.js",
            "three/addons/": "/arena/vendor/three/examples/jsm/",
        }
    return {
        "three": config.DEFAULT_THREE_CDN + "/build/three.module.js",
        "three/addons/": config.DEFAULT_THREE_CDN + "/examples/jsm/",
    }


def rewrite_imports(source, local_three=False, has_ext_catalog=False):
    imports = import_map(local_three)
    source = _CDN.sub(lambda m: imports["three/addons/"] if m[0].endswith(("jsm/", "addons/"))
                      else imports["three"], source)
    if has_ext_catalog:
        source = re.sub(r"""(?<=["'])\.\./\.\./runtime/""", "/arena/vendor/ext/runtime/", source)
    return source


def page(source="", module="", category="", effect="", *, local_three=False, has_ext_catalog=False):
    imports = import_map(local_three)
    head = ('<meta charset="utf-8"><meta name="referrer" content="no-referrer">'
            '<style>html,body{background:#0c1119;margin:0;overflow:hidden;height:100%}canvas{display:block}</style>'
            '<script type="importmap">' + json.dumps({"imports": imports}) + '</script>'
            f'<script src="{SCRIPT}" data-player="{html.escape(module, quote=True)}" '
            f'data-category="{html.escape(category, quote=True)}" data-effect="{html.escape(effect, quote=True)}"></script>')
    if module:
        return "<!doctype html><html><head>" + head + "</head><body></body></html>"
    source = rewrite_imports(source, local_three=local_three, has_ext_catalog=has_ext_catalog)
    prefix = re.match(r"(?is)\s*(?:<!doctype\s+html[^>]*>\s*)?(?:<html\b[^>]*>\s*)?(?:<head\b[^>]*>)?", source)
    return source[:prefix.end()] + head + source[prefix.end():]


def send(handler, data, mime, *, headers=None, cors=False):
    if isinstance(data, str):
        data = data.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", mime)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    if cors:
        handler.send_header("Access-Control-Allow-Origin", "*")
    for k, v in (headers or {}).items():
        handler.send_header(k, v)
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(data)


def frame(handler, document, uid=None, *, local_three=False):
    # The HTTP sandbox also applies to direct navigations to an uploaded HTML file.
    origin = "http://" + handler.headers["Host"]
    paths = [origin + "/arena/demos/", origin + "/arena/vendor/"]
    if uid:
        paths.append(origin + "/arena/files/" + uid + "/")
    cdn = "" if local_three else " " + config.DEFAULT_THREE_CDN + "/"
    joined = " ".join(paths)
    policy = (f"sandbox allow-scripts; default-src 'none'; frame-ancestors {origin}; base-uri 'none'; "
              f"form-action 'none'; script-src 'unsafe-inline' blob: {origin}{SCRIPT} {joined}{cdn}; "
              f"style-src 'unsafe-inline' {joined}; img-src data: blob: {joined}; connect-src blob: data: {joined}")
    send(handler, document, "text/html; charset=utf-8", headers={"Content-Security-Policy": policy})


def checked_text(value, limit=600):
    if not isinstance(value, str) or len(value) > limit:
        raise Invalid("文字长度或格式不正确")
    value.encode("utf-8")
    return value.strip()


def timeline(cfg):
    values = cfg["keyframes"]
    if (not isinstance(values, dict) or set(values) != contracts.WINDOWS.keys()
            or cfg["category"] not in CATEGORIES or type(cfg["online"]) is not bool):
        raise Invalid("请填写四个关键帧与战斗档位")
    if (cfg.get("engine", "freesound_cc0_dsp") not in engines.ENGINES
            or cfg.get("cue_mode", "pair") not in engines.MODES or type(cfg.get("hybrid_au", False)) is not bool):
        raise Invalid("请选择有效的生成引擎与目标")
    duration = cfg["total_duration_ms"]
    if type(duration) not in (int, float) or not 100 <= duration <= 30000:
        raise Invalid("总时长须在 100 至 30000 ms 之间")
    times = [values[kind] for kind in contracts.WINDOWS]
    if (any(type(v) not in (int, float) or not 0 <= v <= duration for v in times)
            or times != sorted(times) or times[-1] - times[1] < 10):
        raise Invalid("关键帧须依次排列，爆发峰须早于收尾至少 10 ms")
    minimum = {"cast": 260, "impact": 320}.get(cfg.get("cue_mode"), 0)
    if times[-1] < minimum:
        raise Invalid(f"当前单段音效至少需要 {minimum} ms，请延后收尾点。")
    frames = [dict(kind=k, t_ms=values[k]) for k in contracts.WINDOWS]
    end_tick = math.ceil(times[-1] * .24)
    frames[-1] = dict(kind="fade_out", tick=end_tick)
    return contracts.build_vfx_timeline(
        cfg["vfx"]["id"], frames, duration_ms=max(duration, contracts.tick_to_ms(end_tick)),
        max_safe_tail_ms=times[-1], category=cfg["category"], description=cfg["description"],
        spam_profile=dict(count=4, interval_ms=[240, 240], pitch_range=[1, 1]))


def _trim_defaults(take, recipe):
    return engines.default_ranges(recipe["vfx_timeline"], take["metrics"]["duration_ms"],
                                  recipe.get("cue_mode", "pair"), legacy="cue_mode" not in recipe)


def reveal(state):
    """A detached projection of completed rounds. Never return private takes or recipes."""
    public = pick(state, SUMMARY)
    if state["ballot"] or not state["champion_id"]:
        return public
    results = state["results"]
    defense = results[-1]["stage"] == t.DEFENSE
    previous = next((a["take_id"] for a in reversed(state["anchors"]) if defense
                     and a["cycle_id"] == state["cycle_id"] and a["round_id"] == state["round_id"] - 1), None)
    order = results[-1]["order"] if defense else results[0]["order"] + results[1]["order"]
    rows = []
    for i, tid in enumerate(order):
        take = state["takes"][tid]
        recipe = t._eligible(take)
        src_list = []
        for layer in recipe["layers"]:
            match = re.fullmatch(r"freesound:(\d+)", layer["source_id"])
            src_list.append(dict(role=layer["role"], usage=layer["usage_status"],
                                 name="Freesound #" + match[1] if match else Path(layer["source_path"]).stem,
                                 url="https://freesound.org/s/" + match[1] + "/" if match else None))
        label = str(i + 1) if defense else ("A" if i < 5 else "B") + str(i % 5 + 1)
        final_key = results[2]["order"].index(tid) + 1 if tid in state["finalists"] and not defense else None
        rows.append(dict(key=label, finals_key=final_key, pool=take["assigned_pool"],
                         renderer=take.get("renderer", "python_dsp"), **engines.usage(recipe),
                         scores=take["scores"], total_score=take["total_score"], metrics=take["metrics"],
                         sources=src_list, is_prev_champion=tid == previous, champion=tid == state["champion_id"]))
        if tid == state["champion_id"]:
            public["trim"] = _trim_defaults(take, recipe)
    public.update(reveal=rows, defense_streak=state["defense_streak"], feedback=state["feedback"],
                  agent_trace=agents.public_trace(state.get("agent_trace", [])))
    return public


class WebTournament(t.Tournament):
    """Keep version check, cooldown and receipt in one SQLite transaction."""
    note = ""
    vote_action = None

    def replace_sources(self, version, key):
        def retire(db, state):
            if state["stage"] in (t.LOCKED, t.RESET):
                raise t.Conflict
            for kind, field in (("id", "source_ids"), ("sha256", "source_sha256s")):
                db.executemany("INSERT OR IGNORE INTO cooldown VALUES(?,?,?,?)",
                               ((self.id, state["cycle_id"], kind, v) for v in state[field]))
            state.update(ballot=None, champion_id=None, stage=t.RESET)
        return self._transition("retire", None, version, key, retire)

    def vote(self, body):
        version, key = body["state_version"], checked_text(body["idempotency_key"], 128)
        action, selections = body.get("action", "select"), body.get("selections", [])
        self.note = checked_text(body.get("feedback", ""))
        self.vote_action = action
        if action == "finalize" and not body.get("ballot_id") and selections == []:
            result = self.finalize(state_version=version, idempotency_key=key)
        else:
            if action == "select" or (action == "finalize" and self._read()["stage"] == t.FINALS):
                action = "continue"
            result = self.submit_ballot(body.get("ballot_id"), selections,
                                        action=action,
                                        state_version=version, idempotency_key=key)
        state = self._read()
        if state["state_version"] != result["state_version"]:
            raise t.Conflict
        return t._public_ballot(state) or reveal(state)

    def _transition(self, op, payload, version, key, edit):
        if op not in ("vote", "finalize"):
            return super()._transition(op, payload, version, key, edit)
        if op == "vote":
            payload = [*payload[:2], self.vote_action or payload[2]]

        def apply(db, state):
            if self.note:
                state["feedback"] = self.note
            lock = self.vote_action == "finalize" and state["stage"] == t.FINALS
            edit(db, state)
            if lock:
                state["stage"] = t.LOCKED
                self._anchor(state, "finalize")
        return super()._transition(op, [payload, self.note], version, key, apply)


class Arena:
    def __init__(self, home=None, *, source_dirs=None, three_dir=None, vfx_catalog_dir=None):
        self.home = Path(home).resolve() if home is not None else config.default_home()
        self.uploads = self.home / "vfx_uploads"
        self.db = self.home / "foundry.db"
        self.source_dirs = [str(Path(d).expanduser().resolve()) for d in source_dirs] if source_dirs is not None else None
        self.three_dir = Path(three_dir).expanduser().resolve() if three_dir else config.three_vendor_dir()
        if self.three_dir and not (self.three_dir / "build/three.module.js").is_file():
            self.three_dir = None
        self.ext_catalog_dir = (Path(vfx_catalog_dir).expanduser().resolve()
                                if vfx_catalog_dir else config.external_vfx_catalog_dir())
        if self.ext_catalog_dir and not (self.ext_catalog_dir / "catalog.json").is_file():
            self.ext_catalog_dir = None
        self.jobs = {}
        self.exporting = set()
        self.lock = threading.RLock()
        self.queue = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audio-foundry")
        t.Tournament(self.db)
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS arena_uploads(id TEXT PRIMARY KEY, name TEXT, entry TEXT);
                CREATE TABLE IF NOT EXISTS arena_projects(tid TEXT PRIMARY KEY, config TEXT);
            """)

    def connect(self):
        return sqlite3.connect(self.db, timeout=30, isolation_level=None)

    def _catalog_entries(self):
        raw = json.loads((DEMOS_DIR / "catalog.json").read_bytes())
        effects, specs = [], {}
        for item in raw["effects"]:
            eid = item["id"]
            spec = raw["specs"][eid]
            name = item["name"]["zh"] if isinstance(item["name"], dict) else str(item["name"])
            effects.append(dict(id=eid, name=name, category=item["category"],
                                tags=spec.get("tags", []), url="/arena/preview/" + eid,
                                source="builtin"))
            specs[eid] = dict(spec, module="/arena/demos/" + spec["file"])
        if self.ext_catalog_dir:
            try:
                ext = json.loads((self.ext_catalog_dir / "catalog.json").read_bytes())
                for item in ext.get("effects", []):
                    eid = item["id"]
                    if eid in specs:
                        continue
                    spec = ext.get("specs", {}).get(eid)
                    if not spec or not spec.get("file"):
                        continue
                    name = item["name"].get("zh") or item["name"].get("en") if isinstance(item["name"], dict) else str(item["name"])
                    effects.append(dict(id=eid, name=name, category=item.get("category", "burst"),
                                        tags=spec.get("tags", []), url="/arena/preview/" + eid,
                                        source="external"))
                    specs[eid] = dict(spec, module="/arena/vendor/ext/" + spec["file"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return effects, specs

    def catalog(self):
        return self._catalog_entries()[0]

    def static(self, handler, route, query):
        local_three = self.three_dir is not None
        has_ext = self.ext_catalog_dir is not None
        if route in CALLBACKS:
            received = bool(query.get("code", [""])[0]) and "error" not in query
            status = "已收到授权码，尚未交换令牌。" if received else "未收到授权码，请重新授权。"
            return send(handler, '<!doctype html><meta charset="utf-8"><title>Freesound</title>'
                        '<h1>Freesound</h1><p>' + status + '</p><a href="/">返回音效锻造台</a>',
                        "text/html; charset=utf-8", headers={"Content-Security-Policy": "default-src 'none'"})
        if route in ("/", "/arena", "/arena/"):
            return send(handler, (WEB_ASSETS / "arena.html").read_bytes(), "text/html; charset=utf-8",
                        headers={"Content-Security-Policy": "default-src 'self'; script-src 'self'; "
                                 "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"})
        if route == SCRIPT:
            return send(handler, (WEB_ASSETS / "arena.js").read_bytes(), "text/javascript; charset=utf-8", cors=True)
        if route.startswith("/arena/preview/"):
            effect = route.split("/")[-1]
            _, specs = self._catalog_entries()
            if effect not in specs:
                raise KeyError
            spec = specs[effect]
            return frame(handler, page(module=spec["module"], category=spec.get("category", ""),
                                       effect=effect, local_three=local_three, has_ext_catalog=has_ext),
                         local_three=local_three)
        match = re.fullmatch(r"/arena/demos/(.+)", route)
        if match:
            path = asset_path(DEMOS_DIR, match[1], ASSETS)
            return handler.stream(path, public=True)
        match = re.fullmatch(r"/arena/vendor/(three|ext)/(.+)", route)
        if match:
            root = self.three_dir if match[1] == "three" else self.ext_catalog_dir
            if not root:
                raise KeyError
            path = asset_path(root, match[2], ASSETS)
            return handler.stream(path, public=True)
        match = re.fullmatch(rf"/arena/(files|module)/({ID})/(.+)", route)
        if not match:
            raise KeyError
        kind, uid, name = match.groups()
        path = asset_path(self.uploads / uid, name, ASSETS | VIDEOS | {".html"})
        ext = path.suffix.lower()
        if kind == "module":
            if ext not in MODULES:
                raise KeyError
            return frame(handler, page(module=f"/arena/files/{uid}/{quote(unquote(name))}",
                                       local_three=local_three, has_ext_catalog=has_ext),
                         uid, local_three=local_three)
        if ext == ".html":
            return frame(handler, page(source=path.read_text(encoding="utf-8-sig"),
                                       local_three=local_three, has_ext_catalog=has_ext),
                         uid, local_three=local_three)
        if ext in MODULES:
            rewritten = rewrite_imports(path.read_text(encoding="utf-8-sig"),
                                        local_three=local_three, has_ext_catalog=has_ext)
            return send(handler, rewritten, "text/javascript; charset=utf-8",
                        cors=True, headers={"Content-Security-Policy": "sandbox"})
        return handler.stream(path, public=ext not in VIDEOS)

    def tournament(self, tid):
        with closing(self.connect()) as db:
            if not db.execute("SELECT 1 FROM arena_projects WHERE tid=?", (tid,)).fetchone():
                raise KeyError
        return WebTournament(self.db, tid)

    def upload(self, stream, size, name):
        uid, entry = ingest(stream, size, name, self.uploads)
        with closing(self.connect()) as db:
            db.execute("INSERT INTO arena_uploads VALUES(?,?,?)", (uid, name, entry))
        return self.visual(uid)

    def visual(self, uid):
        if re.fullmatch(ID, uid):
            with closing(self.connect()) as db:
                row = db.execute("SELECT name,entry FROM arena_uploads WHERE id=?", (uid,)).fetchone()
            if not row:
                raise Invalid("未找到上传的特效")
            name, entry = row
            ext = Path(entry).suffix.lower()
            kind = "video" if ext in VIDEOS else "upload"
            prefix = "module" if ext in MODULES else "files"
            return dict(id=uid, category=kind, name=name, url=f"/arena/{prefix}/{uid}/{quote(entry)}")
        for effect in self.catalog():
            if effect["id"] == uid:
                return effect
        raise Invalid("未找到目录特效")

    def history(self):
        with closing(self.connect()) as db:
            columns = ",".join(f"json_extract(s.state,'$.{field}')" for field in SUMMARY)
            rows = db.execute(f"SELECT p.tid,p.config,{columns} FROM arena_projects p "
                              "JOIN tournaments s USING(tid) ORDER BY p.rowid DESC")
            return [dict(tournament_id=tid, config=json.loads(cfg), **dict(zip(SUMMARY, values)))
                    for tid, cfg, *values in rows]

    def anchors(self):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            rows = db.execute("SELECT tid,config,json_extract(state,'$.anchors') FROM arena_projects p "
                              "JOIN tournaments USING(tid) WHERE json_extract(state,'$.stage')=? "
                              "ORDER BY p.rowid DESC", (t.LOCKED,))
            items = []
            for tid, cfg_text, anchors in rows:
                cfg = json.loads(cfg_text)
                items.append(dict(id=tid, name=cfg["vfx"]["name"], description=cfg["description"],
                                  category=cfg["category"], anchors=json.loads(anchors)))
            items.extend(pick(json.loads(row[0]), ("id", "name", "description", "category", "anchors"))
                         for row in db.execute("SELECT profile FROM saved_styles ORDER BY rowid DESC"))
        for item in items:
            item["anchors"] = [pick(a, ("cycle_id", "round_id", "action", "feedback", "scores", "metrics"))
                               for a in item["anchors"]]
        return items

    def style_mix(self, tid):
        with self.lock, closing(self.connect()) as db:
            row = db.execute("SELECT profile FROM saved_styles WHERE tid=?", (tid,)).fetchone()
            if row:
                return json.loads(row[0])["mix"]
            return t.style_mix(self.tournament(tid)._read())

    def delete_tournament(self, tid):
        with self.lock:
            if tid in self.exporting:
                raise t.Busy
            result = t.delete_tournament(tid, self.db, jobs=self.jobs.values())
            for key in [k for k, j in self.jobs.items() if j["tournament_id"] == tid]:
                del self.jobs[key]
            return result

    def config(self, tid):
        with closing(self.connect()) as db:
            row = db.execute("SELECT config FROM arena_projects WHERE tid=?", (tid,)).fetchone()
            if row:
                return dict({"engine": "freesound_cc0_dsp", "cue_mode": "pair", "hybrid_au": False},
                            **json.loads(row[0]))
        raise KeyError

    def media(self, token):
        with closing(self.connect()) as db:
            rows = db.execute("SELECT tid FROM tournaments JOIN arena_projects USING(tid) WHERE instr(state,?)",
                              (token,)).fetchall()
        for tid, in rows:
            try:
                return self.tournament(tid).resolve_audio(token)
            except t.Conflict:
                continue
        raise KeyError

    def job(self, jid):
        with self.lock:
            result = self.jobs[jid].copy()
        if result["status"] == "running" and result["progress"] < 90:
            folder = self.home / "runs" / jid
            try:
                code = (folder / "progress").read_text("ascii")
            except (OSError, UnicodeError):
                code = ""
            if code in PROGRESS:
                result["progress"], result["phase"] = PROGRESS[code]
            count = sum(1 for _ in folder.glob("take_*.wav"))
            goal = 4 if result["operation"] == "evolve" else 30
            if count and code == "render":
                result.update(progress=28 + min(50, count * 50 // goal),
                              phase=f"渲染与体检 · {count} / {goal}" if count <= goal else "补抽与体检")
        return result

    def enqueue(self, operation, body, tid=None):
        if not tid:
            tid = secrets.token_hex(16)
            cfg = dict(vfx=self.visual(body.get("vfx_id", "fireball")),
                       total_duration_ms=body["total_duration_ms"], keyframes=body["keyframes"],
                       description=checked_text(body.get("description", "")),
                       engine=body.get("engine", "freesound_cc0_dsp"), cue_mode=body.get("cue_mode", "pair"),
                       hybrid_au=body.get("hybrid_au", False),
                       category=body.get("category", "light_impact" if body.get("cue_mode") == "impact" else "light_cast"),
                       online=body.get("online", True))
            try:
                cfg["pipeline"] = engines.normalize_pipeline(body if "pipeline" in body else cfg)
            except ValueError:
                raise Invalid("请至少选择一种音源，并检查精修和协作选项") from None
            anchor = body.get("anchor_id")
            if anchor:
                style = next((a for a in self.anchors() if a["id"] == anchor), None)
                if not style:
                    raise Invalid("风格锚点不可用")
                cfg["anchor_id"] = anchor
                cfg["description"] = cfg["description"] or style["description"]
                cfg["category"] = body.get("category", style["category"])
            timeline(cfg)
            version, feedback = 0, ""
        else:
            cfg = self.config(tid)
            cfg["pipeline"] = engines.normalize_pipeline(cfg)
            state = self.tournament(tid)._read()
            version = body.get("state_version")
            if type(version) is not int or version != state["state_version"] or state["stage"] == t.LOCKED:
                raise t.Conflict
            if operation == "evolve" and state["stage"] not in (t.CHAMPION, t.FEEDBACK):
                raise t.Conflict
            feedback = checked_text(body.get("feedback", ""))
        jid = secrets.token_hex(16)
        with self.lock:
            if operation != "generate":
                self.config(tid)
            active = [j for j in self.jobs.values() if j["status"] in ("queued", "running")]
            if len(active) >= 8 or any(j["tournament_id"] == tid for j in active):
                raise t.Conflict
            if len(self.jobs) >= 128:
                del self.jobs[next(k for k, j in self.jobs.items() if j not in active)]
            self.jobs[jid] = dict(job_id=jid, tournament_id=tid, operation=operation, status="queued",
                                  phase="等待音频工作线程", progress=0)
            self.queue.submit(self.run, jid, operation, tid, cfg, version, feedback)
            return self.jobs[jid].copy()

    def run(self, jid, operation, tid, cfg, version, feedback):
        def progress(phase, percent, status="running"):
            with self.lock:
                self.jobs[jid].update(status=status, phase=phase, progress=percent)
        try:
            output = str(self.home / "runs" / jid)
            handle = WebTournament(self.db, tid)
            opts = dict(output_dir=output, seed=secrets.randbits(63), pipeline=cfg["pipeline"])
            with closing(self.connect()) as db:
                db.execute("INSERT INTO arena_runs VALUES(?,?)", (tid, jid))
            if operation == "evolve":
                progress("按批注重混四条挑战音效", 10)
                response = handle.begin_feedback(feedback, state_version=version, idempotency_key=jid + "-note")
                challengers = foundry.run_dsp("mutate_from_champion", champion=handle.get_champion(),
                                              feedback=feedback, **opts)
                progress("混入原版并随机排位", 92)
                handle.start_defense(challengers, state_version=response["state_version"], idempotency_key=jid)
            else:
                progress("准备生成方案", 2)
                if operation == "reset-cycle":
                    state = handle._read()
                    if state["stage"] != t.RESET:
                        version = handle.replace_sources(version, jid + "-retire")["state_version"]
                    opts.update(handle.get_cooldown())
                if cfg.get("anchor_id"):
                    opts["style_anchor"] = self.style_mix(cfg["anchor_id"])
                batch = foundry.run_dsp("run_generation_pipeline", vfx_timeline=timeline(cfg),
                                        index=str(self.home / "acoustic_index.json"), online=cfg["online"],
                                        source_dirs=self.source_dirs, engine=cfg["engine"], cue_mode=cfg["cue_mode"],
                                        hybrid_au=cfg["hybrid_au"], **opts)
                if any(take["renderer"] == "python_fallback_from_au" for take in batch["candidates"]):
                    with self.lock:
                        self.jobs[jid]["notice"] = "Apple AU 不可用，本轮已回退到 Python DSP。"
                progress("制作等响副本", 92)
                if operation == "generate":
                    with closing(self.connect()) as db:
                        db.execute("INSERT INTO arena_projects VALUES(?,?)", (tid, json.dumps(cfg, allow_nan=False)))
                    handle.create(batch, idempotency_key=jid)
                else:
                    handle.start_new_cycle(batch, state_version=version, idempotency_key=jid)
            progress("盲听就绪", 100, "done")
        except t.Conflict:
            progress("选票已更新，请恢复最新任务", 0, "error")
        except Exception:
            if any(s.startswith("local_") for s in cfg["pipeline"]["sources"]):
                _, port = config.local_audio_endpoint()
                progress(f"生成失败，请检查本地音频服务 (:{port})、显存占用和所选底材。", 0, "error")
            else:
                progress("生成失败，请检查底材、主峰与收尾间隔或重试", 0, "error")

    def champion(self, tid, version=None):
        state = self.tournament(tid)._read()
        if (state["ballot"] or not state["champion_id"] or
                (version is not None and str(state["state_version"]) != str(version))):
            raise t.Conflict
        take = state["takes"][state["champion_id"]]
        recipe = t._eligible(take)
        root = self.home / "tournaments" / tid / "exports" / take["recipe_sha256"]
        if root.resolve() != root:
            raise Invalid("导出目录不可用")
        return take, recipe, root, state["state_version"]

    def trim_export(self, tid, body):
        with self.lock:
            if tid in self.exporting:
                raise t.Busy
            self.exporting.add(tid)
        try:
            return self._trim_export(tid, body)
        finally:
            with self.lock:
                self.exporting.discard(tid)

    def _trim_export(self, tid, body):
        if (body.keys() - {"state_version", "cast_range", "impact_range", "daw_only"}
                or type(body.get("daw_only", False)) is not bool):
            raise Invalid("剪辑参数不正确")
        take, recipe, root, version = self.champion(tid, body.get("state_version"))
        tl = recipe["vfx_timeline"]
        mode = recipe.get("cue_mode", "pair")
        duration = take["metrics"]["duration_ms"]
        prefix = f"/api/arena/tournaments/{tid}/trim-download/"
        result = dict(passed=True, **engines.usage(recipe))
        downloads = {}
        if not body.get("daw_only"):
            try:
                ranges = engines.checked_ranges(_trim_defaults(take, recipe), duration,
                                                body.get("cast_range"), body.get("impact_range"))
            except ValueError:
                raise Invalid("请检查入出点、淡出长度和档位。选区最短 5 ms，不能越过音频末尾。") from None
            edit = hashlib.sha256(json.dumps(ranges, sort_keys=True).encode()).hexdigest()[:32]
            folder = root / edit
            if folder.resolve() != folder:
                raise Invalid("导出目录不可用")
            result = foundry.run_dsp("trim_game_pair", wav_path=take["file_path"], timeline=tl,
                                     output_dir=str(folder), recipe=recipe, cue_mode=mode,
                                     cast_range=ranges["cast"], impact_range=ranges["impact"])
            if result["passed"]:
                sources.atomic_write(root / "latest", edit.encode())
                downloads.update({k: prefix + k + f"?edit={edit}&v={version}" for k in ("cast", "impact", "zip")})
        try:
            if not (root / DELIVERIES["daw"]).is_file():
                foundry.run_dsp("export_daw_stems", recipe=recipe, output_dir=str(root))
            downloads["daw"] = prefix + f"daw?v={version}"
        except (OSError, RuntimeError, ValueError):
            result["daw_error"] = "原始底材不可用或已变更，无法重建干分轨。"
        return dict(result, downloads=downloads)

    def trim_download(self, handler, tid, kind, query):
        take, _, folder, _ = self.champion(tid, query.get("v", [None])[0])
        if kind == "champion":
            return send(handler, Path(take["file_path"]).read_bytes(), "audio/wav")
        if kind != "daw":
            edit = query["edit"][0] if "edit" in query else (folder / "latest").read_text()
            if not re.fullmatch(ID, edit):
                raise KeyError
            folder = folder / edit
        name = DELIVERIES[kind]
        path = folder / name
        if path.resolve() != path or not path.is_file():
            raise KeyError
        return send(handler, path.read_bytes(), "audio/wav" if name.endswith(".wav") else "application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})

    def get(self, handler, route, query):
        if route in ("/", "/arena", "/arena/") or route.startswith("/arena/") or route in CALLBACKS:
            return self.static(handler, route, query)
        if route == "/api/arena/catalog":
            return handler.respond(dict(effects=self.catalog()))
        if route == "/api/arena/engines":
            return handler.respond(foundry.run_dsp("detect_engines", index_path=str(self.home / "acoustic_index.json")))
        if route == "/api/arena/tournaments":
            return handler.respond(dict(tournaments=self.history()))
        if route == "/api/arena/anchors":
            return handler.respond(dict(anchors=self.anchors()))
        match = re.fullmatch(rf"/api/arena/jobs/({ID})", route)
        if match:
            return handler.respond(self.job(match[1]))
        match = re.fullmatch(rf"/api/blind/media/({TOKEN})", route)
        if match:
            return send(handler, self.media(match[1]), "audio/wav")
        match = re.fullmatch(rf"/api/blind/tournaments/({ID})/ballot", route)
        if match:
            ballot = self.tournament(match[1]).get_active_ballot()
            if not ballot:
                raise t.Conflict
            return handler.respond(ballot)
        match = re.fullmatch(rf"/api/arena/tournaments/({ID})/(champion|trim-download/(cast|impact|zip|daw))", route)
        if match:
            return self.trim_download(handler, match[1], match[3] or "champion", query)
        match = re.fullmatch(rf"/api/arena/tournaments/({ID})/(state|export)", route)
        if match:
            handle = self.tournament(match[1])
            state = handle._read()
            if match[2] == "state":
                return handler.respond(pick(state, SUMMARY) if state["ballot"] else reveal(state))
            if state["stage"] != t.LOCKED:
                raise t.Conflict
            take = state["takes"][state["champion_id"]]
            data = Path(take["file_path"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != take["sha256"]:
                raise t.Conflict
            return send(handler, data, "audio/wav",
                        headers={"Content-Disposition": 'attachment; filename="foundry-master.wav"'})
        raise KeyError

    def delete(self, handler, route):
        match = re.fullmatch(rf"/api/arena/tournaments/({ID})", route)
        if not match:
            raise KeyError
        return handler.respond(self.delete_tournament(match[1]))

    def post(self, handler, route, body):
        if route.endswith("/delete"):
            return self.delete(handler, route.removesuffix("/delete"))
        if route == "/api/arena/generate":
            return handler.respond(self.enqueue("generate", body), 202)
        match = re.fullmatch(rf"/api/arena/tournaments/({ID})/trim-export", route)
        if match:
            return handler.respond(self.trim_export(match[1], body))
        match = re.fullmatch(rf"/api/arena/tournaments/({ID})/(evolve|reset-cycle)", route)
        if match:
            return handler.respond(self.enqueue(match[2], body, match[1]), 202)
        match = re.fullmatch(rf"/api/blind/tournaments/({ID})/vote", route)
        if match:
            return handler.respond(self.tournament(match[1]).vote(body))
        raise KeyError
