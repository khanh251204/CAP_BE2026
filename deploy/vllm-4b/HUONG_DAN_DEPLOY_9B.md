# Deploy Qwen3.5-9B LoRA v4 (`voicecash-9b`) lên GPU server

Cách làm giống `HUONG_DAN_DEPLOY_4B.md` (Vast.ai + SSH tunnel + BE trên laptop), chỉ khác các điểm dưới.

## Khác với bản 4B
| | 4B | 9B v4 |
|---|---|---|
| GPU | RTX 3060 12GB được | **tối thiểu 24GB** (RTX 3090 / 4090 / A5000). 9B BF16 cần ~19GB |
| Container Size | 35–40 GB | **60 GB** (model ~19GB) |
| File adapter | `qwen3_4b_voicecash_lora_v1.1.zip` | `qwen3_5_9b_voicecash_lora_v4_hang_ngay.zip` (43,6 MB) |
| Tên model | `voicecash-4b` | `voicecash-9b` |

## Bước 1–2: thuê GPU như bản 4B (chọn GPU 24GB, Container 60GB)

## Bước 3: chép file lên server (PowerShell trên laptop)
```powershell
scp -P <PROXY_PORT> "D:\Huy_Rearch\BE\deploy\vllm-4b\qwen3_5_9b_voicecash_lora_v4_hang_ngay.zip" "D:\Huy_Rearch\BE\deploy\vllm-4b\serve_4b.py" root@<PROXY_HOST>:/root/
```

## Bước 4: trên server
```bash
mkdir -p /root/lora_v4 && unzip -o /root/qwen3_5_9b_voicecash_lora_v4_hang_ngay.zip -d /root/lora_v4
pip install -q modelscope peft fastapi uvicorn huggingface_hub -i https://pypi.tuna.tsinghua.edu.cn/simple
pip install -q -U transformers   # Qwen3.5 cần transformers mới
export VLLM_BASE_MODEL=Qwen/Qwen3.5-9B VLLM_MODEL=voicecash-9b VLLM_LORA_PATH=/root/lora_v4
export VLLM_API_KEY=<khóa giống VLLM_API_KEY trong BE/.env>
uvicorn serve_4b:app --app-dir /root --host 127.0.0.1 --port 8000 --timeout-keep-alive 120
```
Chờ dòng `=== SAN SANG (MERGED IN VRAM)! ===`. Lần đầu tải model ~19GB mất vài phút.
Nếu ModelScope không có Qwen3.5-9B, server tự chuyển sang tải từ Hugging Face.

## Bước 5: tunnel (PowerShell mới trên laptop)
```powershell
ssh -N -L 8001:127.0.0.1:8000 -p <PROXY_PORT> root@<PROXY_HOST>
```

## Bước 6: kiểm tra rồi mới đổi BE
```powershell
curl.exe -s http://127.0.0.1:8001/health
```
Phải thấy `"model":"voicecash-9b"`. Sau đó trong `BE\.env` đổi:
```env
ACTIVE_AI_MODEL=vllm:voicecash-9b
```
rồi khởi động lại BE. Nói thử 1 câu bán hàng và 1 câu nhiều món trên app.

## Lưu ý
- Không có tự chuyển về Groq khi GPU tắt: tắt máy GPU thì phải đổi lại `ACTIVE_AI_MODEL=qwen_27b`.
- BE gửi `max_tokens=352` (đổi bằng `VLLM_MAX_TOKENS`); câu nhiều món dài tới ~290 token.
- Câu nói của người dùng vẫn ghi vào Data Lake như cũ để thu thập lại dữ liệu.
- Nhớ tắt / Destroy instance Vast.ai khi không dùng để không tốn tiền.
