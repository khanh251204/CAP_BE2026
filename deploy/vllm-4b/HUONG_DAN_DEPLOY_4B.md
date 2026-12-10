# Báo Cáo & Hướng Dẫn Triển Khai Model Qwen3-4B Fine-tune (`voicecash-4b`) — VoiceCashBook V1.2

Tài liệu này tổng hợp **quy trình đã triển khai và kiểm chứng chạy thực tế thành công** cho hệ thống VoiceCashBook V1.2 theo kiến trúc:

```text
[App / 5 User test]
       │  (HTTPS qua ngrok static domain)
       ▼
[Laptop: BE FastAPI (:8002) + MySQL + STT Zipformer Local (CPU)]
       │  (SSH Tunnel riêng cổng 8001 -> 127.0.0.1:8000, bảo mật 3 lớp)
       ▼
[GPU Server Vast.ai (RTX 3090 24GB): Qwen/Qwen3-4B (BF16) + LoRA v1.1]
```

---

## 1. Cấu trúc thư mục đóng gói (`deploy/vllm-4b/`)

| File | Vai trò |
|---|---|
| `serve_4b.py` | **Server chính (đã chạy thành công):** FastAPI + PyTorch BF16 + PEFT LoRA + ModelScope, khởi động trong ~2–10s, tự tắt `<think>`, khóa API Key & CORS |
| `qwen3_4b_voicecash_lora_v1.1.zip` | Bản nén gọn LoRA fine-tune mới nhất (**51.45 MB**, `base=Qwen/Qwen3-4B`, `r=16`, đã bỏ các thư mục `checkpoint-*`) |
| `connect_tunnel.ps1` | Script PowerShell mở SSH Tunnel từ laptop Windows vào server GPU |
| `colab_vllm_4b.ipynb` | Phương án dự phòng **0 đồng** chạy trên Google Colab (T4 16GB) + Choose Files + ngrok |
| `docker-compose.yml` / `.env.example` / `start.sh` | Cấu hình vLLM Docker (dành cho server VM có Docker đầy đủ) |

---

## 2. Quy trình triển khai thực tế trên Vast.ai (5 bước — mất ~5 phút)

### Bước 1: Tạo SSH Key 1 lần trên Laptop & nạp tiền Vast.ai
1. Nạp tối thiểu **\$5 (~128k)** tại **Vast.ai → Billing → Add Credit** *(tắt `Auto-billing`)*.
2. Mở PowerShell trên Windows tạo SSH key (lưu ý dùng `'""'` trên PowerShell 5.1):
   ```powershell
   ssh-keygen -t ed25519 -f "$env:USERPROFILE\.ssh\id_ed25519" -N '""'
   Get-Content "$env:USERPROFILE\.ssh\id_ed25519.pub"
   ```
3. Copy dòng `ssh-ed25519 ...` dán vào **Vast.ai → Keys → Add SSH Key**.

### Bước 2: Thuê GPU trên Vast.ai
- **Template:** `PyTorch (Vast)`
- **Filters:**
  - `Container Size`: **35 GB – 40 GB** *(không để 16 GB vì sẽ thiếu chỗ tải model 8 GB)*
  - `GPU`: **1x RTX 3090 (24GB)** (~**\$0.17 – \$0.30/giờ**, đã test thực tế \$0.174/giờ) hoặc **RTX 3060 (12GB)** (~**\$0.12 – \$0.16/giờ**)
  - `Reliability`: `> 96%`, `Max CUDA ≥ 12.4`, `Download ≥ 300 Mbps`
- Bấm **Rent** → vào **Instances** chờ ~1 phút chuyển sang `Running` → bấm nút **`>_`** lấy thông tin **Proxy SSH Connect** (`<PROXY_HOST>` và `<PROXY_PORT>`, ví dụ `ssh6.vast.ai` cổng `22895`).

> [!TIP]
> **Kinh nghiệm thực tế:** Nếu máy thuê đặt ở **China**, upload `scp` thẳng qua IP trực tiếp có thể bị bóp còn ~30 KB/s. Luôn dùng **Proxy SSH** (`ssh6.vast.ai`) để `scp` 51 MB xong trong vài giây!

### Bước 3: Copy LoRA + `serve_4b.py` lên Server & Khởi chạy
1. Từ **PowerShell trên laptop**:
   ```powershell
   scp -P <PROXY_PORT> "d:\Huy_Rearch\BE\deploy\vllm-4b\qwen3_4b_voicecash_lora_v1.1.zip" "d:\Huy_Rearch\BE\deploy\vllm-4b\serve_4b.py" root@<PROXY_HOST>:/root/
   ```
2. **SSH vào server** (không gắn `-L 8000` ở cửa sổ này để tránh đụng cổng BE):
   ```powershell
   ssh -p <PROXY_PORT> root@<PROXY_HOST>
   ```
3. **Trong terminal của server**, giải nén LoRA, cài thư viện qua mirror Tsinghua và bật server *(đã tối ưu **gộp thẳng LoRA vào VRAM bằng `merge_and_unload()` + `SDPA` + `torch.inference_mode()`**, không tốn ổ cứng lưu bản merged, khởi động trong ~3 giây)*:
   ```bash
   mkdir -p /root/lora_v1.1 && unzip -o /root/qwen3_4b_voicecash_lora_v1.1.zip -d /root/lora_v1.1
   pip install -q modelscope peft fastapi uvicorn -i https://pypi.tuna.tsinghua.edu.cn/simple
   uvicorn serve_4b:app --app-dir /root --host 127.0.0.1 --port 8000 --timeout-keep-alive 120
   ```
   *(Hoặc nếu bạn chưa `scp` file `serve_4b.py`, dán trực tiếp khối tạo & chạy nhanh dưới đây vào terminal server):*
   ```bash
   cat << 'EOF' > /root/serve_4b.py
   import time, torch, threading
   from fastapi import FastAPI, HTTPException, Request
   from fastapi.middleware.cors import CORSMiddleware
   from modelscope import snapshot_download
   from transformers import AutoTokenizer, AutoModelForCausalLM
   from peft import PeftModel

   API_KEY = "vcb-secret-key-2026"
   MODEL_NAME = "voicecash-4b"
   LORA_PATH = "/root/lora_v1.1"

   print("[1/3] Lấy Qwen/Qwen3-4B từ cache...")
   base_dir = snapshot_download("Qwen/Qwen3-4B")
   tokenizer = AutoTokenizer.from_pretrained(base_dir)
   print("[2/3] Nạp base BF16 + SDPA vào GPU...")
   base = AutoModelForCausalLM.from_pretrained(
       base_dir, dtype=torch.bfloat16, device_map="cuda", attn_implementation="sdpa"
   )
   print("[3/3] Gộp thẳng LoRA vào VRAM (merge_and_unload)...")
   model = PeftModel.from_pretrained(base, LORA_PATH).merge_and_unload()
   model.eval()
   gen_lock = threading.Lock()
   print("=== SAN SANG (MERGED IN VRAM)! DANG MO CONG 8000 ===")

   app = FastAPI()
   app.add_middleware(
       CORSMiddleware,
       allow_origins=["http://localhost:3000", "http://localhost:5173", "http://127.0.0.1:8000", "http://127.0.0.1:8001", "http://127.0.0.1:8002"],
       allow_methods=["GET", "POST", "OPTIONS"],
       allow_headers=["Authorization", "Content-Type", "ngrok-skip-browser-warning"],
   )

   def check_auth(req: Request):
       if req.headers.get("authorization") != f"Bearer {API_KEY}":
           raise HTTPException(status_code=401, detail="Invalid API key")

   @app.get("/health")
   def health():
       return {"status": "ok", "model": MODEL_NAME}

   @app.get("/v1/models")
   def list_models(req: Request):
       check_auth(req)
       return {"object": "list", "data": [{"id": MODEL_NAME, "object": "model"}]}

   @app.post("/v1/chat/completions")
   async def chat_completions(req: Request):
       check_auth(req)
       body = await req.json()
       messages = body.get("messages", [])
       max_tokens = min(int(body.get("max_tokens", 256)), 384)
       temperature = float(body.get("temperature", 0.0))

       try:
           prompt = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True, enable_thinking=False)
       except TypeError:
           prompt = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)

       inputs = tokenizer(prompt, return_tensors="pt").to("cuda")
       prompt_tokens = int(inputs["input_ids"].shape[1])

       with gen_lock, torch.inference_mode():
           out = model.generate(
               **inputs,
               max_new_tokens=max_tokens,
               use_cache=True,
               do_sample=(temperature > 0),
               temperature=temperature if temperature > 0 else None,
               pad_token_id=tokenizer.eos_token_id,
           )
       new_tokens = out[0][prompt_tokens:]
       content = tokenizer.decode(new_tokens, skip_special_tokens=True).strip()
       return {
           "id": f"chatcmpl-{int(time.time())}",
           "object": "chat.completion",
           "model": MODEL_NAME,
           "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
           "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": int(len(new_tokens)), "total_tokens": prompt_tokens + int(len(new_tokens))},
       }
   EOF
   uvicorn serve_4b:app --app-dir /root --host 127.0.0.1 --port 8000 --timeout-keep-alive 120
   ```
4. Chờ ~3–30 giây (tải `Qwen/Qwen3-4B` qua ModelScope lần đầu và nạp 398 tensors trong 2 giây) tới khi thấy:
   ```text
   === SAN SANG (MERGED IN VRAM)! DANG MO CONG 8000 ===
   INFO:     Application startup complete.
   INFO:     Uvicorn running on http://127.0.0.1:8000
   ```
   *(Giữ nguyên cửa sổ này mở, hoặc bấm `Ctrl+B` rồi `D` nếu đang ở trong `tmux` để chạy ngầm).*

### Bước 4: Mở SSH Tunnel cổng `8001` về Laptop (Bảo mật 3 lớp — Chỉ máy bạn chạy được)
Mở **1 cửa sổ PowerShell mới trên laptop** (`PS C:\Users\ADMIN>`):
```powershell
ssh -N -L 8001:127.0.0.1:8000 -p <PROXY_PORT> root@<PROXY_HOST>
```
- **Lớp 1:** Server GPU chỉ lắng nghe `127.0.0.1:8000` (không mở port ra Internet).
- **Lớp 2:** Bắt buộc `Authorization: Bearer vcb-secret-key-2026`.
- **Lớp 3:** CORS khóa chặt chỉ cho `localhost` / `127.0.0.1`.

### Bước 5: Cấu hình BE Local & Mở ngrok cho App / 5 User Test
1. Trong file `d:\Huy_Rearch\BE\.env`:
   ```env
   ACTIVE_AI_MODEL=vllm:voicecash-4b
   VLLM_BASE_URL=http://127.0.0.1:8001/v1
   VLLM_API_KEY=vcb-secret-key-2026
   VLLM_MODEL=voicecash-4b
   VLLM_TIMEOUT=10
   LOCAL_STT_ENABLED=true
   # GPU lỗi / bị tắt -> tự gọi Groq 27B cho câu đó, rồi bỏ qua GPU 120 giây trước khi thử lại
   AI_FALLBACK_MODEL=qwen_27b
   AI_FALLBACK_COOLDOWN_SECONDS=120
   ```
   Đổi model chính / dự phòng: sửa 2 dòng `ACTIVE_AI_MODEL`, `AI_FALLBACK_MODEL` rồi khởi động lại BE.
   Không thuê GPU nữa: `ACTIVE_AI_MODEL=qwen_27b` (để trống hoặc xóa `AI_FALLBACK_MODEL`).
   Có `AI_FALLBACK_MODEL` thì để `VLLM_TIMEOUT` ngắn (khoảng 10 giây) để GPU treo không giữ người dùng lâu.
2. Chạy BE local ở cổng **`8002`** (tách biệt hoàn toàn với cổng `8000` và `8001`):
   ```powershell
   uvicorn app.main:app --host 0.0.0.0 --port 8002 --reload
   ```
3. Mở ngrok trỏ vào cổng **`8002`** với static domain cố định:
   ```powershell
   ngrok http --domain=chef-refueling-sworn.ngrok-free.dev 8002
   ```

---

## 3. Các tích hợp đã hoàn thiện trong Backend (`v1.2`)

1. **Provider `VLLMModel`:** `app/ai/models/vllm_model.py` + đăng ký trong `app/ai/models/__init__.py` & `app/ai/llm/groq_service.py` (hỗ trợ `ACTIVE_AI_MODEL=vllm:<ten_model>`, tự gắn header `ngrok-skip-browser-warning: true`).
2. **Cấu hình chuẩn Pydantic:** `app/configs/settings.py` đã khai báo `ACTIVE_AI_MODEL`, `VLLM_BASE_URL`, `VLLM_API_KEY`, `VLLM_MODEL`, `VLLM_TIMEOUT`.
3. **STT Zipformer Local:** `LOCAL_STT_ENABLED=true` tự động nhận `finetune_whisper_turbo/zipformer_vi_voicecash_v1` (INT8 ONNX trên CPU).
4. **Đo thời gian toàn bộ Pipeline (STT + NLP):** `app/routes/groq_route.py` tự động cộng thời gian `transaction_agent.run(...)` vào `VoiceRecord.processing_time` và lưu chi tiết `stt_ms`, `nlp_ms`, `total_ms` trong `llm_output["_pipeline_timing"]`.

---

## 4. Kết quả kiểm chứng thực tế & Lưu ý vận hành

- **Kiểm chứng End-to-End (BE Local → SSH Tunnel `:8001` → RTX 3090 `voicecash-4b`):**
  - Input: *"Bán 3 ký thịt ba rọi giá 145k cho Quán cơm Chị Hoa, ghi nợ"*
  - Output: `status: "success"`, `intent: "ban_hang"`, `entities: {product: "thịt ba rọi", quantity: 3, unit: "ký", customer: "Quán cơm Chị Hoa", payment: "PENDING"}` (`input_tokens: 3443`, `output_tokens: 129`, JSON hợp lệ 100%).
- **Các lỗi đã gặp & cách tránh:**
  - *Tránh `vllm 0.34.0` trên container Vast.ai:* hay bị treo ở `compilation.py:393` → dùng **`serve_4b.py`** (PyTorch + PEFT) lên sóng trong 2 giây.
  - *Tránh trùng cổng `8000`:* luôn mở SSH Tunnel ở cổng **`8001`** và chạy BE + ngrok ở cổng **`8002`** (hoặc đóng cửa sổ SSH có `-L 8000` trước khi chạy BE cổng `8000`).
- **Ngưng tính tiền sau khi test xong (QUAN TRỌNG):**
  - Vào **Vast.ai → Instances → bấm nút Thùng rác `Destroy` 🗑️** để xóa máy về **\$0/giờ** (không chỉ bấm `Stop`, vì `Stop` vẫn tính phí ổ cứng). Số dư còn lại trong ví Vast.ai được giữ nguyên 100% cho lần test tiếp theo.
