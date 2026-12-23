"""Standalone loopback-only HTTP server for VFX Audio Foundry (stdlib only)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from . import config, sources, web as arena


def _encode(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")


def _safe(path: Path) -> Path:
    if path.resolve() != path:
        raise ValueError("redirected path")
    return path


class FoundryHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Never print request URLs, OAuth callbacks or blind media tokens to stderr.
        pass

    def respond(self, obj, status=200):
        body = _encode(obj)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def stream(self, path: Path, *, public=False):
        size = _safe(path).stat().st_size
        start, end = 0, size - 1
        interval = self.headers.get("Range")
        if interval:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", interval)
            if match and any(match.groups()):
                left, right = match.groups()
                if left:
                    start = int(left)
                    if right:
                        end = min(end, int(right))
                else:
                    start = max(0, size - int(right))
            else:
                start = size
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
        self.send_response(206 if interval else 200)
        if interval:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Accept-Ranges", "bytes")
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if public:
            self.send_header("Access-Control-Allow-Origin", "*")
            if path.suffix.lower() in (".js", ".mjs"):
                mime = "text/javascript; charset=utf-8"
        self.send_header("Content-Type", mime)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        if self.command != "HEAD":
            with path.open("rb") as f:
                f.seek(start)
                while start <= end:
                    chunk = f.read(min(131072, end - start + 1))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    start += len(chunk)

    def dispatch(self):
        self.close_connection = True
        try:
            host = self.headers.get("Host", "")
            url = urlsplit(self.path)
            route = url.path
            reading = self.command in ("GET", "HEAD")
            public = reading and arena.asset_request(route)
            origin = self.headers.get("Origin")
            if (not re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]+)?", host)
                    or self.headers.get("Service-Worker") or self.headers.get("Transfer-Encoding")
                    or (origin not in (None, "http://" + host) and not (public and origin == "null"))
                    or (self.headers.get("Sec-Fetch-Site") == "cross-site" and not public
                        and route.startswith("/api/"))):
                return self.respond(dict(ok=False, errors=["loopback origin required"]), 403)
            if reading:
                return self.server.arena.get(self, route, parse_qs(url.query))
            n = int(self.headers.get("Content-Length", 0))
            if self.command == "DELETE":
                return self.server.arena.delete(self, route)
            if (self.command == "POST" and n == 0 and
                    re.fullmatch(rf"/api/arena/tournaments/({arena.ID})/delete", route)):
                return self.server.arena.post(self, route, {})
            if route == "/api/arena/upload" and self.command == "POST":
                params = parse_qs(url.query)
                filename = (params.get("name") or params.get("filename") or [self.headers.get("X-Filename", "")])[0]
                return self.respond(self.server.arena.upload(self.rfile, n, filename), 201)
            if self.command != "POST":
                raise KeyError
            if not 0 < n <= 256000 or self.headers.get_content_type() != "application/json":
                raise ValueError("expected JSON body up to 256000 bytes")
            body = json.loads(self.rfile.read(n))
            if not isinstance(body, dict):
                raise ValueError("object required")
            return self.server.arena.post(self, route, body)
        except arena.t.Busy:
            self.respond(dict(ok=False, errors=["任务正在排队、生成或导出，请稍后再试"]), 409)
        except arena.t.Conflict:
            self.respond(dict(ok=False, errors=["选票过期或当前阶段不支持此操作，请恢复任务"]), 409)
        except arena.Invalid as exc:
            self.respond(dict(ok=False, errors=[str(exc)]), 400)
        except (FileNotFoundError, KeyError):
            self.respond(dict(ok=False, errors=["unknown resource"]), 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (ValueError, TypeError, OverflowError, RecursionError):
            self.respond(dict(ok=False, errors=["请求参数无效"]), 400)
        except OSError as exc:
            self.respond(dict(ok=False, errors=[exc.strerror or "I/O error"]), 500)
        except Exception:
            self.respond(dict(ok=False, errors=["审听任务暂时不可用"]), 500)

    do_GET = do_HEAD = do_POST = do_DELETE = dispatch


class FoundryServer(ThreadingHTTPServer):
    def server_close(self):
        if hasattr(self, "arena"):
            self.arena.queue.shutdown(wait=True)
        super().server_close()


def create_server(port=config.DEFAULT_PORT, *, home=None, bind=True, source_dirs=None,
                  three_dir=None, vfx_catalog_dir=None, seed_demo_if_empty=False):
    resolved_home = Path(home).resolve() if home is not None else config.default_home()
    resolved_home.mkdir(parents=True, exist_ok=True)
    if seed_demo_if_empty and source_dirs is None:
        idx = sources.AudioRAGIndex(resolved_home / "acoustic_index.json")
        if not idx.records:
            idx.scan(sources.default_roots(resolved_home))
        if not idx.records:
            sources.ensure_starter_pack(resolved_home)
            idx.scan(sources.default_roots(resolved_home))
    http = FoundryServer(("127.0.0.1", port), FoundryHandler, bind_and_activate=bind)
    http.arena = arena.Arena(resolved_home, source_dirs=source_dirs,
                             three_dir=three_dir, vfx_catalog_dir=vfx_catalog_dir)
    return http
