"""Hafif, bağımlılıksız Canlı Arena Web Sunucusu (Cloud VM + Lokal tarayıcı erişimi).

`ARENA_WEB_TOKEN` ile korunur; telefon veya bilgisayar tarayıcısından tek tıkla
Janitor vs RC Hawk canlı panosunu, JSON özeti ve AI analizi için JSONL günlüklerini sunar.
"""
from __future__ import annotations

import hmac
import json
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def start_arena_web_server(
    scanner_dir: Path,
    host: str = "0.0.0.0",
    port: int = 8080,
    token: str = "",
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    """Arka planda çalışan daemon HTTP sunucusu başlatır."""
    base_dir = Path(scanner_dir)

    class ArenaHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return  # Log kirliliğini önle

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self, query: dict[str, list[str]]) -> bool:
            if not token:
                return True
            got = (query.get("token") or [""])[0] or self.headers.get("X-Arena-Token", "")
            return hmac.compare_digest(got, token)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path == "/health":
                self._send(HTTPStatus.OK, b'{"status":"ok"}', "application/json; charset=utf-8")
                return

            if not self._authorized(qs):
                self._send(
                    HTTPStatus.UNAUTHORIZED,
                    b"Yetkisiz erisim. Adresin sonuna ?token=ANAHTARINIZ ekleyin.",
                    "text/plain; charset=utf-8",
                )
                return

            routes: dict[str, tuple[Path, str]] = {
                "/": (base_dir / "arena_dashboard.html", "text/html; charset=utf-8"),
                "/index.html": (base_dir / "arena_dashboard.html", "text/html; charset=utf-8"),
                "/api/summary": (base_dir / "arena_summary.json", "application/json; charset=utf-8"),
                "/export/janitor.jsonl": (base_dir / "paper_trades.jsonl", "application/x-ndjson; charset=utf-8"),
                "/export/hawk.jsonl": (base_dir / "hawk_trades.jsonl", "application/x-ndjson; charset=utf-8"),
                "/export/vst.json": (base_dir / "vst_status.json", "application/json; charset=utf-8"),
            }
            target = routes.get(path)
            if target is None:
                self._send(HTTPStatus.NOT_FOUND, b"Sayfa bulunamadi.", "text/plain; charset=utf-8")
                return

            fpath, ctype = target
            if not fpath.exists():
                if ctype.startswith("application/json"):
                    self._send(HTTPStatus.OK, json.dumps({"status": "initializing"}).encode("utf-8"), ctype)
                elif ctype.startswith("application/x-ndjson"):
                    self._send(HTTPStatus.OK, b"", ctype)
                else:
                    self._send(
                        HTTPStatus.OK,
                        "<html><body style='background:#0b1019;color:#e6edf7;font-family:sans-serif;padding:30px'>"
                        "<h2>Janitor vs RC Hawk Arena başlatılıyor...</h2>"
                        "<p>İlk tarama tamamlanınca bu sayfa otomatik güncellenecektir.</p></body></html>".encode("utf-8"),
                        "text/html; charset=utf-8",
                    )
                return

            self._send(HTTPStatus.OK, fpath.read_bytes(), ctype)

    srv = ThreadingHTTPServer((host, port), ArenaHandler)
    thr = threading.Thread(target=srv.serve_forever, name="arena-web", daemon=True)
    thr.start()
    return srv, thr
