FROM python:3.12-slim

# Cài đặt FFmpeg và các công cụ hệ thống cần thiết
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Cài đặt thư viện Python
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy toàn bộ mã nguồn
COPY . .

# Tạo thư mục dữ liệu và lưu trữ
RUN mkdir -p /app/data/storage

# Biến môi trường mặc định
ENV PYTHONUNBUFFERED=1
ENV ENV=production
ENV STORAGE_DIR=/app/data/storage
ENV DATABASE_URL=sqlite:////app/data/app.db

EXPOSE 8000

# Health check định kỳ
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
  CMD curl -f http://localhost:8000/healthz || exit 1

# Khởi chạy ứng dụng
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
