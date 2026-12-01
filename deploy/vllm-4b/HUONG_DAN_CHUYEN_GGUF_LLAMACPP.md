# Hướng Dẫn Chuyển `Qwen3-4B + LoRA v1.1` Sang `GGUF` & Chạy Bằng `llama.cpp` (`llama-server`)

Chuyển sang **`GGUF` + `llama-server` (`llama.cpp`)** giúp:
- **Tốc độ nhảy vọt:** trên RTX 3090 đạt **130 – 160 token/giây** → **~0.7 – 1.0 giây / giao dịch** *(nhanh gấp ~4–5 lần `transformers.generate()`)*.
- **Xử lý song song cho nhiều user (`--parallel 8`)** + **tự cache System Prompt** trên VRAM.
- **Đóng gói gọn thành ĐÚNG 1 FILE `.gguf` duy nhất:**
  - Bản **`Q8_0`** (~**4.3 GB**): giữ ~99.9% độ chính xác bản BF16 *(khuyên dùng cho RTX 3090 / A4000 / 3060 12GB)*.
  - Bản **`Q4_K_M`** (~**2.5 GB**): siêu nhẹ, chạy được cả trên card 8GB VRAM hoặc CPU.
- **Tương thích 100% với BE local hiện tại:** `llama-server` mở đúng chuẩn `/v1/chat/completions` + `--api-key` → **không cần sửa 1 dòng code hay `.env` nào ở BE!**

---

## GIAI ĐOẠN 1: GỘP LORA & CHUYỂN SANG `.gguf` (CHỈ LÀM 1 LẦN DUY NHẤT!)

> [!IMPORTANT]
> Cần ổ đĩa trống tối thiểu **25 GB** để lưu bản merged (8 GB) + file F16 (8 GB) + file Q8_0 (4.3 GB). Nếu làm trên Vast.ai, nhớ đặt `Container Size ≥ 35 GB` (máy Taiwan 16 GB hiện tại sẽ thiếu ổ đĩa cho bước convert; có thể làm trên **Google Colab Free** hoặc 1 máy Vast.ai ổ 35 GB rồi tải file `.gguf` về máy dùng mãi mãi!).

### Bước 1.1: Gộp LoRA `v1.1` vào `Qwen/Qwen3-4B`
Chạy trên Linux GPU server (hoặc Colab):
```bash
mkdir -p /root/lora_v1.1 && unzip -o /root/qwen3_4b_voicecash_lora_v1.1.zip -d /root/lora_v1.1
pip install -q modelscope peft transformers safetensors sentencepiece gguf

python3 - << 'EOF'
import torch
from modelscope import snapshot_download
from transformers import AutoTokenizer, AutoModelForCausalLM
from peft import PeftModel

base_dir = snapshot_download("Qwen/Qwen3-4B")
tok = AutoTokenizer.from_pretrained(base_dir)
base = AutoModelForCausalLM.from_pretrained(base_dir, dtype=torch.bfloat16, device_map="auto")

merged = PeftModel.from_pretrained(base, "/root/lora_v1.1").merge_and_unload()
merged.save_pretrained("/root/voicecash-4b-merged", safe_serialization=True)
tok.save_pretrained("/root/voicecash-4b-merged")
print("=== [OK] Đã lưu bản merged tại /root/voicecash-4b-merged ===")
EOF
```

### Bước 1.2: Cài `llama.cpp` (bật CUDA) & Convert sang `.gguf`
```bash
git clone --depth 1 https://github.com/ggml-org/llama.cpp /root/llama.cpp
cd /root/llama.cpp

# Build với hỗ trợ NVIDIA CUDA (mất ~2-3 phút)
cmake -B build -DGGML_CUDA=ON -DLLAMA_CURL=OFF
cmake --build build --config Release -j $(nproc) --target llama-server llama-quantize

# 1. Convert HuggingFace -> GGUF F16 (~8 GB)
python3 convert_hf_to_gguf.py /root/voicecash-4b-merged \
  --outfile /root/voicecash-4b-f16.gguf \
  --outtype f16

# 2. Lượng tử hóa sang Q8_0 (~4.3 GB, chuẩn nhất) và/hoặc Q4_K_M (~2.5 GB, nhẹ nhất)
./build/bin/llama-quantize /root/voicecash-4b-f16.gguf /root/voicecash-4b-q8_0.gguf Q8_0
./build/bin/llama-quantize /root/voicecash-4b-f16.gguf /root/voicecash-4b-q4_k_m.gguf Q4_K_M

# 3. Xóa file trung gian cho nhẹ ổ cứng
rm -rf /root/voicecash-4b-merged /root/voicecash-4b-f16.gguf
ls -lh /root/*.gguf
```

### Bước 1.3: Lưu file `.gguf` lại để dùng mãi mãi
- **Đẩy lên HuggingFace Private (khuyên dùng — lần sau tải về server GPU chỉ mất 10 giây):**
  ```bash
  pip install -q huggingface_hub
  hf auth login
  hf upload <username>/voicecash-4b-gguf /root/voicecash-4b-q8_0.gguf voicecash-4b-q8_0.gguf --private
  ```
- **Hoặc tải về laptop bằng `scp`:**
  ```powershell
  scp -P <PORT> root@<IP>:/root/voicecash-4b-q8_0.gguf "d:\Huy_Rearch\BE\deploy\vllm-4b\"
  ```

---

## GIAI ĐOẠN 2: CHẠY `llama-server` TRÊN GPU SERVER (~0.8 GIÂY / CÂU)

Khi đã có file `voicecash-4b-q8_0.gguf`, mỗi lần thuê GPU mới (chỉ cần ổ **16 GB** là dư sức!), bạn chạy đúng 1 lệnh:

```bash
/root/llama.cpp/build/bin/llama-server \
  -m /root/voicecash-4b-q8_0.gguf \
  --alias voicecash-4b \
  -ngl 99 \
  --ctx-size 4096 \
  --parallel 8 \
  --cont-batching \
  --flash-attn on \
  --reasoning-budget 0 \
  --host 127.0.0.1 \
  --port 8000 \
  --api-key "vcb-secret-key-2026"
```

**Giải thích nhanh các cờ tối ưu tốc độ:**
- `-ngl 99`: Đẩy 100% toàn bộ 36 layer lên GPU VRAM.
- `--alias voicecash-4b`: Trùng khớp tên model trong `.env` (`ACTIVE_AI_MODEL=vllm:voicecash-4b`).
- `--parallel 8 --cont-batching`: Phục vụ **8 user song song cùng lúc**, không phải xếp hàng như `gen_lock`.
- `--flash-attn on`: Bật FlashAttention tăng tốc prefill & giảm VRAM KV cache.
- `--reasoning-budget 0`: Tắt hoàn toàn `<think>...</think>` của Qwen3 → trả thẳng JSON ngay lập tức.
- `--host 127.0.0.1 --port 8000 --api-key ...`: Chỉ nhận kết nối qua SSH Tunnel từ máy bạn.

---

## GIAI ĐOẠN 3: KẾT NỐI VỀ BE LOCAL (GIỮ NGUYÊN 100% CẤU HÌNH CŨ!)

1. **Mở SSH Tunnel cổng `8001` từ laptop Windows:**
   ```powershell
   ssh -N -L 8001:127.0.0.1:8000 -o ServerAliveInterval=30 -p <PORT> root@<IP_SERVER>
   ```
2. **File `d:\Huy_Rearch\BE\.env` giữ nguyên y hệt hiện tại (không cần đổi gì!):**
   ```env
   ACTIVE_AI_MODEL=vllm:voicecash-4b
   VLLM_BASE_URL=http://127.0.0.1:8001/v1
   VLLM_API_KEY=vcb-secret-key-2026
   LOCAL_STT_ENABLED=true
   ```
3. **Test nhanh bằng PowerShell:**
   ```powershell
   $headers = @{ "Authorization" = "Bearer vcb-secret-key-2026" }
   Invoke-RestMethod -Uri "http://127.0.0.1:8001/v1/models" -Headers $headers
   ```

> [!TIP]
> **Mẹo siêu nhanh không cần tự biên dịch `llama.cpp`:** Nếu dùng Docker trên server, thay toàn bộ bước `cmake` bằng 1 lệnh chạy image chính chủ `ghcr.io/ggml-org/llama.cpp:server-cuda` gắn file `/root/voicecash-4b-q8_0.gguf` là chạy ngay trong 5 giây!
