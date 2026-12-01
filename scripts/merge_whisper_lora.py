"""
Gộp (merge) LoRA adapter đã fine-tune vào base model `openai/whisper-large-v3-turbo`
để chạy inference nhanh không cần PEFT runtime, và tùy chọn chuyển sang CTranslate2
(`faster-whisper`) để chạy siêu nhanh trên CPU/GPU.

Ví dụ chạy:
    # 1. Chỉ gộp sang HuggingFace merged model:
    python scripts/merge_whisper_lora.py

    # 2. Gộp + chuyển sang CTranslate2 (int8 cho CPU hoặc float16 cho GPU):
    python scripts/merge_whisper_lora.py --ct2 --quantization int8
"""
import argparse
import os
import subprocess
import sys

BE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ADAPTER = os.path.join(BE_ROOT, "finetune_whisper_turbo", "whisper_turbo_voicecash_lora_v2")
DEFAULT_MERGED = os.path.join(BE_ROOT, "finetune_whisper_turbo", "whisper_turbo_voicecash_v2_merged")
DEFAULT_CT2 = os.path.join(BE_ROOT, "finetune_whisper_turbo", "whisper_turbo_voicecash_v2_ct2")


def merge_lora(base_model_id: str, adapter_dir: str, output_dir: str) -> None:
    import torch
    from peft import PeftModel
    from transformers import WhisperForConditionalGeneration, WhisperProcessor

    if not os.path.exists(adapter_dir):
        raise FileNotFoundError(f"Không tìm thấy thư mục LoRA adapter: {adapter_dir}")

    dtype = torch.float16 if torch.cuda.is_available() else torch.float32
    print(f"[1/3] Đang tải base model: {base_model_id} (dtype={dtype})...")
    processor = WhisperProcessor.from_pretrained(adapter_dir)
    base_model = WhisperForConditionalGeneration.from_pretrained(
        base_model_id,
        torch_dtype=dtype,
    )

    print(f"[2/3] Đang gắn & gộp LoRA adapter từ: {adapter_dir}...")
    peft_model = PeftModel.from_pretrained(base_model, adapter_dir)
    merged_model = peft_model.merge_and_unload()
    merged_model.generation_config.language = "vi"
    merged_model.generation_config.task = "transcribe"
    merged_model.generation_config.forced_decoder_ids = None

    os.makedirs(output_dir, exist_ok=True)
    print(f"[3/3] Đang lưu merged model tại: {output_dir}...")
    merged_model.save_pretrained(output_dir, safe_serialization=True)
    processor.save_pretrained(output_dir)
    print(f"Hoàn tất merge LoRA -> {output_dir}")


def convert_to_ct2(merged_dir: str, ct2_dir: str, quantization: str) -> None:
    print(f"[CT2] Đang convert sang CTranslate2 ({quantization}): {ct2_dir}...")
    cmd = [
        sys.executable,
        "-m",
        "ctranslate2.converters.transformers",
        "--model",
        merged_dir,
        "--output_dir",
        ct2_dir,
        "--quantization",
        quantization,
        "--copy_files",
        "tokenizer.json",
        "preprocessor_config.json",
        "--force",
    ]
    res = subprocess.run(cmd)
    if res.returncode != 0:
        raise RuntimeError(
            "Convert CTranslate2 thất bại. Hãy cài `pip install faster-whisper ctranslate2`."
        )
    print(f"Hoàn tất convert CTranslate2 -> {ct2_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge Whisper LoRA adapter for VoiceCashBook")
    parser.add_argument("--base-model", default="openai/whisper-large-v3-turbo")
    parser.add_argument("--adapter-dir", default=DEFAULT_ADAPTER)
    parser.add_argument("--output-dir", default=DEFAULT_MERGED)
    parser.add_argument("--ct2", action="store_true", help="Convert thêm sang CTranslate2 (faster-whisper)")
    parser.add_argument("--ct2-dir", default=DEFAULT_CT2)
    parser.add_argument("--quantization", default="int8", choices=["int8", "int8_float16", "float16", "float32"])
    args = parser.parse_args()

    merge_lora(args.base_model, args.adapter_dir, args.output_dir)
    if args.ct2:
        convert_to_ct2(args.output_dir, args.ct2_dir, args.quantization)


if __name__ == "__main__":
    main()
