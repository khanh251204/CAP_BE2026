#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -f ".env" ]; then
  echo "[LỖI] Chưa có file .env! Hãy chạy: cp .env.example .env && nano .env"
  exit 1
fi

set -a
source .env
set +a

echo "=== 1. Kiểm tra GPU NVIDIA ==="
nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv

MODE="${DEPLOY_MODE:-base}"
echo "=== 2. Khởi chạy vLLM 4B (chế độ: ${MODE}) ==="

if [ "${MODE}" = "lora" ]; then
  mkdir -p ./lora_adapter
  docker compose --profile lora up -d vllm-4b-lora
  CONTAINER="voicecashbook-vllm-4b-lora"
else
  docker compose up -d vllm-4b
  CONTAINER="voicecashbook-vllm-4b"
fi

echo "=== 3. Đang chờ vLLM tải model 4B và khởi động (lần đầu mất ~1-3 phút)... ==="
for i in $(seq 1 90); do
  if curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1; then
    echo ""
    echo "[OK] vLLM 4B đã sẵn sàng!"
    echo "=== Danh sách model đang phục vụ (/v1/models) ==="
    curl -sS -H "Authorization: Bearer ${VLLM_API_KEY}" http://127.0.0.1:8000/v1/models
    echo ""
    exit 0
  fi
  printf "."
  sleep 2
done

echo ""
echo "[CẢNH BÁO] Quá 3 phút chưa thấy /health OK. Xem log bằng lệnh:"
echo "  docker logs -f ${CONTAINER}"
exit 1
