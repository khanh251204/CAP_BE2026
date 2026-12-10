"""
OpenAI-compatible FastAPI Server chạy Qwen3-4B (BF16) + LoRA Fine-tune trên GPU Server (RTX 3090 / A4000 / 4090).
Ưu điểm so với vLLM trên container Vast.ai:
- Khởi động chỉ ~2-10 giây (không bị treo torch.compile / V1 multiprocessing).
- Tự tải Qwen/Qwen3-4B qua ModelScope (siêu nhanh kể cả trên server China).
- Tự tắt thinking mode (enable_thinking=False) để trả thẳng JSON nhanh gấp 3-5 lần.
- Khóa API Key + CORS chặt.

Chạy trên GPU server:
    pip install -q modelscope peft fastapi uvicorn -i https://pypi.tuna.tsinghua.edu.cn/simple
    uvicorn serve_4b:app --app-dir /root --host 127.0.0.1 --port 8000 --timeout-keep-alive 120
"""

import os
import time
import threading
import torch
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from modelscope import snapshot_download
from transformers import AutoTokenizer, AutoModelForCausalLM
from peft import PeftModel

API_KEY = os.getenv("VLLM_API_KEY", "vcb-secret-key-2026")
BASE_MODEL = os.getenv("VLLM_BASE_MODEL", "Qwen/Qwen3-4B")
MODEL_NAME = os.getenv("VLLM_MODEL", "voicecash-4b")
LORA_PATH = os.getenv("VLLM_LORA_PATH", "/root/lora_v1.1")

print(f"[1/3] Đang tải/lấy cache {BASE_MODEL} qua ModelScope...")
try:
    # VLLM_BASE_MODEL là thư mục đã tải sẵn (vd. /root/qwen9b) -> dùng thẳng, không tải lại
    base_dir = BASE_MODEL if os.path.isdir(BASE_MODEL) else snapshot_download(BASE_MODEL)
except Exception as _e:  # ModelScope không có model / bị chặn -> lấy từ Hugging Face
    print("ModelScope lỗi:", _e, "-> tải từ Hugging Face")
    from huggingface_hub import snapshot_download as hf_snapshot_download
    base_dir = hf_snapshot_download(BASE_MODEL)

print("[2/3] Đang nạp base model vào GPU (BF16 + SDPA)...")
tokenizer = AutoTokenizer.from_pretrained(base_dir)
base_model = AutoModelForCausalLM.from_pretrained(
    base_dir,
    dtype=torch.bfloat16,
    device_map="cuda",
    attn_implementation="sdpa",
)

print(f"[3/3] Đang gộp thẳng LoRA vào VRAM (merge_and_unload): {LORA_PATH}")
model = PeftModel.from_pretrained(base_model, LORA_PATH).merge_and_unload()
model.eval()
gen_lock = threading.Lock()
print("=== SAN SANG (MERGED IN VRAM)! DANG MO CONG 8000 ===")

app = FastAPI(title="VoiceCashBook 4B Inference Server")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:8000",
        "http://127.0.0.1:8001",
        "http://127.0.0.1:8002",
    ],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "ngrok-skip-browser-warning"],
)


def check_auth(req: Request) -> None:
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
    max_tokens = min(int(body.get("max_tokens", 352)), 384)
    temperature = float(body.get("temperature", 0.0))

    try:
        prompt = tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=False,
        )
    except TypeError:
        prompt = tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
        )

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
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": int(len(new_tokens)),
            "total_tokens": prompt_tokens + int(len(new_tokens)),
        },
    }
