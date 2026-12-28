"""Tải model PP-OCRv6 small (~30 MB, giấy phép Apache 2.0) vào OCR_PPOCR_DIR. Chạy: python scripts/download_ocr_models.py"""
import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.ai.ocr.ppocr_engine import model_dir  # noqa: E402

FILES = [("det", "inference.onnx"), ("det", "inference.yml"), ("rec", "inference.onnx"), ("rec", "inference.yml")]


def main(root: str) -> None:
    for kind, name in FILES:
        target = os.path.join(model_dir(root, kind), name)
        if os.path.isfile(target):
            print("đã có", target)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        url = f"https://huggingface.co/PaddlePaddle/PP-OCRv6_small_{kind}_onnx/resolve/main/{name}"
        with httpx.stream("GET", url, follow_redirects=True, timeout=60) as r:
            r.raise_for_status()
            with open(target + ".part", "wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
        os.replace(target + ".part", target)
        print("đã tải", target)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.getenv("OCR_PPOCR_DIR", "models/ocr"))
