"""Windows desktop launcher for the local YouTube-to-TikTok manager."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import dotenv_values


APP_ROOT = Path(__file__).resolve().parent
PYTHON_EXE = APP_ROOT / "python" / "python.exe"
CLOUDFLARED_EXE = APP_ROOT / "bin" / "cloudflared.exe"
_CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/download/2026.12.0/cloudflared-windows-amd64.exe"
_CLOUDFLARED_SHA256 = "d0e5ea55d46d0d28e5b55029f5a960b08751594634eb75e43652aeeb0082bcba"
LOG_DIR = APP_ROOT / "data" / "logs"
LOG_PATH = LOG_DIR / "desktop-app.log"
QUICK_TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_log_lock = threading.Lock()
_processes: list[subprocess.Popen] = []
_log_file = None
_mutex_handle = None
_backend_process: subprocess.Popen | None = None
_management_port: int | None = None


def _log(message: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with _log_lock:
        with LOG_PATH.open("a", encoding="utf-8") as log_file:
            log_file.write(f"{timestamp} {message.rstrip()}\n")


def _message_box(message: str, title: str = "YouTube to TikTok 24/7", error: bool = True) -> None:
    style = 0x10 if error else 0x40
    try:
        ctypes.windll.user32.MessageBoxW(None, message, title, style)
    except Exception:
        _log(message)


def _acquire_single_instance() -> bool:
    global _mutex_handle
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    _mutex_handle = kernel32.CreateMutexW(None, False, "Local\\ReupYtbDesktopApp")
    return bool(_mutex_handle) and ctypes.get_last_error() != 183


def _port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _choose_port(preferred: int, excluded: set[int]) -> int:
    candidates = [preferred, *range(8000, 8101)]
    for port in candidates:
        if port not in excluded and _port_is_free(port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _existing_reup_server(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.8) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
            return payload.get("service") == "management_api"
    except Exception:
        return False


def _ensure_cloudflared() -> None:
    if CLOUDFLARED_EXE.is_file():
        digest = hashlib.sha256(CLOUDFLARED_EXE.read_bytes()).hexdigest()
        if digest == _CLOUDFLARED_SHA256:
            return
        _log("Bundled cloudflared checksum mismatch; downloading a verified copy.")

    CLOUDFLARED_EXE.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = CLOUDFLARED_EXE.with_suffix(".download")
    _message_box(
        "Lần đầu mở ứng dụng, hệ thống cần tải thành phần Cloudflare Tunnel (~56 MB).\n"
        "Ứng dụng sẽ tự xác minh file và chạy nền; anh không cần cài hay gõ lệnh Cloudflare.",
        error=False,
    )
    digest = hashlib.sha256()
    try:
        request = urllib.request.Request(_CLOUDFLARED_URL, headers={"User-Agent": "ReupYtbDesktop/1.1.1"})
        with urllib.request.urlopen(request, timeout=60) as response, temporary_file.open("wb") as target:
            total_bytes = 0
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                total_bytes += len(block)
                if total_bytes > 100 * 1024 * 1024:
                    raise RuntimeError("Kích thước cloudflared tải về vượt giới hạn an toàn.")
                target.write(block)
                digest.update(block)
        if digest.hexdigest() != _CLOUDFLARED_SHA256:
            raise RuntimeError("SHA-256 cloudflared không khớp bản phát hành chính thức.")
        if temporary_file.stat().st_size < 2 or temporary_file.read_bytes()[:2] != b"MZ":
            raise RuntimeError("File cloudflared tải về không phải ứng dụng Windows hợp lệ.")
        os.replace(temporary_file, CLOUDFLARED_EXE)
        _log(f"Verified cloudflared downloaded successfully ({total_bytes} bytes).")
    except Exception:
        temporary_file.unlink(missing_ok=True)
        raise


def _wait_for_tunnel_url(proc: subprocess.Popen, timeout: int = 60) -> str:
    lines: queue.Queue[str] = queue.Queue()

    def read_output() -> None:
        if proc.stdout is None:
            return
        for line in proc.stdout:
            _log(f"[cloudflared] {line}")
            lines.put(line)

    threading.Thread(target=read_output, name="cloudflared-log-reader", daemon=True).start()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("cloudflared đã thoát trước khi tạo được Quick Tunnel. Xem data/logs/desktop-app.log.")
        try:
            line = lines.get(timeout=0.25)
        except queue.Empty:
            continue
        match = QUICK_TUNNEL_RE.search(line)
        if match:
            return match.group(0).rstrip(".,)")
    raise TimeoutError("Cloudflare không tạo được Quick Tunnel trong 60 giây. Kiểm tra mạng rồi mở lại app.")


def _wait_for_health(port: int, expected_service: str, proc: subprocess.Popen, timeout: int = 120) -> None:
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("Máy chủ backend đã dừng trong lúc khởi động. Xem data/logs/desktop-app.log.")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1.0) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
            if payload.get("status") == "healthy" and payload.get("service") == expected_service:
                return
            last_error = f"Dịch vụ trả về trạng thái không mong đợi: {payload.get('service')}"
        except (OSError, urllib.error.URLError, ValueError) as exc:
            last_error = type(exc).__name__
        time.sleep(0.4)
    raise TimeoutError(f"Dịch vụ {expected_service} không sẵn sàng sau {timeout} giây ({last_error}).")


def _stop_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


def _stop_services() -> None:
    global _backend_process
    if _backend_process and _backend_process.poll() is None and _management_port:
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{_management_port}/api/internal/shutdown",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=2) as response:
                _log(f"Backend graceful shutdown requested (HTTP {response.status}).")
            _backend_process.wait(timeout=20)
        except Exception as exc:
            _log(f"Backend graceful shutdown did not finish ({type(exc).__name__}); forcing stop.")
            _stop_process(_backend_process)
        _backend_process = None
    for proc in reversed(_processes):
        _stop_process(proc)
    _processes.clear()


def _start_desktop_app() -> None:
    global _backend_process, _management_port
    if not _acquire_single_instance():
        _message_box("Ứng dụng đã mở rồi. Hãy dùng cửa sổ đang chạy.", error=False)
        return
    if not PYTHON_EXE.is_file():
        raise FileNotFoundError("Không tìm thấy Python runtime đi kèm trong thư mục cài đặt.")
    env_file = APP_ROOT / ".env"
    if not env_file.exists():
        example_file = APP_ROOT / ".env.example"
        if not example_file.is_file():
            raise FileNotFoundError("Không tìm thấy .env.example để khởi tạo cấu hình lần đầu.")
        env_file.write_bytes(example_file.read_bytes())

    env_values = dotenv_values(env_file)
    management_port = _choose_port(int(env_values.get("PORT") or 8000), set())
    _management_port = management_port
    websub_port = _choose_port(int(env_values.get("WEBSUB_PORT") or 8001), {management_port})
    if any(_existing_reup_server(port) for port in {8000, 8002, management_port}):
        raise RuntimeError("Đã phát hiện server Reup cũ đang chạy. Hãy đóng cửa sổ server cũ rồi mở lại app để tránh chạy trùng worker.")
    _ensure_cloudflared()

    cloudflared = subprocess.Popen(
        [str(CLOUDFLARED_EXE), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{websub_port}"],
        cwd=str(APP_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=CREATE_NO_WINDOW,
    )
    _processes.append(cloudflared)
    tunnel_url = _wait_for_tunnel_url(cloudflared)
    _log(f"Quick Tunnel ready: {tunnel_url}")

    server_env = os.environ.copy()
    server_env.update({
        "PORT": str(management_port),
        "WEBSUB_PORT": str(websub_port),
        "WEBHOOK_BASE_URL": tunnel_url,
        "DESKTOP_TUNNEL_URL": tunnel_url,
        "DESKTOP_APP_MODE": "1",
        "DESKTOP_APP_PID": str(os.getpid()),
    })
    redirect_uri = (env_values.get("TIKTOK_REDIRECT_URI") or "").strip()
    if not redirect_uri or redirect_uri in {
        "http://localhost:8000/api/tiktok/oauth/callback",
        "http://127.0.0.1:8000/api/tiktok/oauth/callback",
    }:
        server_env["TIKTOK_REDIRECT_URI"] = f"http://127.0.0.1:{management_port}/api/tiktok/oauth/callback"
    backend_log = LOG_PATH.open("a", encoding="utf-8")
    backend = subprocess.Popen(
        [str(PYTHON_EXE), "desktop_server.py"],
        cwd=str(APP_ROOT),
        env=server_env,
        stdout=backend_log,
        stderr=subprocess.STDOUT,
        creationflags=CREATE_NO_WINDOW,
    )
    _backend_process = backend
    _processes.append(backend)
    _wait_for_health(websub_port, "websub_receiver", backend)
    _wait_for_health(management_port, "management_api", backend)

    import webview

    window = webview.create_window(
        "YT → TikTok 24/7",
        f"http://127.0.0.1:{management_port}",
        width=1360,
        height=900,
        min_size=(1024, 680),
    )
    window.events.closed += _stop_services
    monitor_stop = threading.Event()

    def close_window_when_backend_stops() -> None:
        while not monitor_stop.wait(0.5):
            if backend.poll() is not None:
                _log("Backend stopped; closing the desktop window for maintenance/update.")
                try:
                    window.destroy()
                except Exception as exc:
                    _log(f"Could not close desktop window after backend shutdown ({type(exc).__name__}).")
                return

    monitor = threading.Thread(target=close_window_when_backend_stops, name="backend-window-monitor", daemon=True)
    monitor.start()
    try:
        webview.start(gui="edgechromium", debug=False)
    finally:
        monitor_stop.set()


def main() -> int:
    try:
        _start_desktop_app()
        return 0
    except Exception as exc:
        _log(f"Desktop startup failed ({type(exc).__name__}): {exc}")
        _stop_services()
        _message_box(
            f"Không thể mở ứng dụng.\n\n{exc}\n\nNhật ký: {LOG_PATH}",
            title="Không mở được YouTube to TikTok 24/7",
        )
        return 1
    finally:
        _stop_services()


if __name__ == "__main__":
    raise SystemExit(main())
