#!/usr/bin/env bash
set -e

echo "====================================================================="
echo "   YOUTUBE TO TIKTOK 24/7 MONITOR & PUBLISHER (LINUX VPS)"
echo "====================================================================="

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [ ! -f .env ]; then
    echo "[i] Tạo file .env từ .env.example..."
    cp .env.example .env
fi

# Check Docker
if command -v docker >/dev/null 2>&1; then
    echo "[✓] Docker đã được cài đặt. Khởi chạy bằng Docker Compose..."
    docker compose up -d --build
    echo "[*] Hệ thống đã chạy ngầm trong container 'yt2tiktok_app'."
    echo "[*] Xem logs bằng lệnh: docker compose logs -f"
    echo "[*] Truy cập giao diện: http://YOUR_VPS_IP:8000"
else
    echo "[i] Không tìm thấy Docker. Khởi chạy trực tiếp bằng Python..."
    if [ ! -d "venv" ]; then
        python3 -m venv venv
    fi
    source venv/bin/activate
    pip install -r requirements.txt
    uvicorn backend.main:app --host 0.0.0.0 --port 8000 --workers 1
fi
