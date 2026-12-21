"""Yerel 7/24 Çalışma Yardımcıları — Windows Uyanık Tutma, Tekil Kilit & Cloudflare Quick Tunnel.

- `enable_windows_keep_awake()`: Windows `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`
  çağrısıyla bilgisayarın uyku/Modern Standby moduna geçmesini engeller (ekran kapanabilir,
  CPU ve ağ uyanık kalır; yönetici yetkisi gerektirmez).
- `find_cloudflared()` + `start_cloudflare_tunnel()`: Ücretsiz, hesapsız Cloudflare Quick Tunnel
  (`https://*.trycloudflare.com`) açar, canlı adresi yakalar ve callback ile Telegram'a bildirir.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
TRY_CF_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")


def enable_windows_keep_awake() -> bool:
    """Windows üzerinde sistem uykusunu engeller (ekran kapanabilir). Başarılıysa True döner."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        res = ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        return bool(res)
    except Exception:
        return False


def disable_windows_keep_awake() -> None:
    """Normal Windows güç politikasına geri döner."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
    except Exception:
        pass


def find_cloudflared() -> str | None:
    """Sistemde kurulu `cloudflared` ikilisinin yolunu bulur."""
    found = shutil.which("cloudflared")
    if found:
        return found
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "cloudflared" / "cloudflared.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "cloudflared" / "cloudflared.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "cloudflared.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "cloudflared" / "cloudflared.exe",
    ]
    for p in candidates:
        if p.is_file():
            return str(p)
    return None


def parse_tunnel_url(text: str) -> str | None:
    """cloudflared çıktısındaki `https://*.trycloudflare.com` adresini çıkarır."""
    m = TRY_CF_RE.search(text or "")
    return m.group(0) if m else None


class CloudflareTunnel:
    """Arka planda çalışan Cloudflare Quick Tunnel süreç yöneticisi."""

    def __init__(
        self,
        port: int,
        url_file: Path | None = None,
        on_url: Callable[[str], None] | None = None,
        binary: str | None = None,
    ):
        self.port = port
        self.url_file = url_file
        self.on_url = on_url
        self.binary = binary or find_cloudflared()
        self.proc: subprocess.Popen | None = None
        self.public_url: str | None = None
        self._ready = threading.Event()

    def start(self, wait_sec: float = 20.0) -> str | None:
        if not self.binary:
            return None
        cmd = [
            self.binary,
            "tunnel",
            "--no-autoupdate",
            "--url",
            f"http://127.0.0.1:{self.port}",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        self.proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        t = threading.Thread(target=self._reader, name="cloudflared-reader", daemon=True)
        t.start()
        self._ready.wait(timeout=wait_sec)
        return self.public_url

    def _reader(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        for line in self.proc.stdout:
            if self.public_url is None:
                url = parse_tunnel_url(line)
                if url:
                    self.public_url = url
                    if self.url_file is not None:
                        try:
                            self.url_file.parent.mkdir(parents=True, exist_ok=True)
                            self.url_file.write_text(url + "\n", encoding="utf-8")
                        except OSError:
                            pass
                    self._ready.set()
                    if self.on_url is not None:
                        try:
                            self.on_url(url)
                        except Exception:
                            pass

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass


def ensure_env_token(env_path: Path = Path(".env"), key: str = "ARENA_WEB_TOKEN") -> str:
    """`.env` içinde `ARENA_WEB_TOKEN` yoksa güvenli rastgele bir anahtar üretip kalıcı yazar."""
    import secrets

    existing = os.environ.get(key, "").strip()
    if existing:
        return existing

    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    for ln in lines:
        s = ln.strip()
        if s.startswith(f"{key}="):
            val = s.split("=", 1)[1].strip().strip('"').strip("'")
            if val:
                os.environ[key] = val
                return val

    tok = secrets.token_urlsafe(12)
    out_lines: list[str] = []
    replaced = False
    for ln in lines:
        if ln.strip().startswith(f"{key}="):
            out_lines.append(f"{key}={tok}")
            replaced = True
        else:
            out_lines.append(ln)
    if not replaced:
        out_lines.append(f"{key}={tok}")
    env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    os.environ[key] = tok
    return tok
