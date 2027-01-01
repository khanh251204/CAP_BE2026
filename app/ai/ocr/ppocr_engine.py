"""
Engine PP-OCRv6 small (ONNX Runtime, chỉ cần CPU): tìm dòng chữ -> đọc từng dòng -> ghép theo hàng ngang.

- Model 30 MB nằm ở OCR_PPOCR_DIR, không đưa lên git. Tải bằng: python scripts/download_ocr_models.py
- Bộ chữ của model không có các chữ tiếng Việt nhiều dấu (ạ, ế, ộ, ự...), nên tên hàng hay mất dấu hoặc rơi chữ.
  Chữ số đọc tốt. Tên được sửa ở receipt_parser, số thì không.
- Bộ chữ có hàng nghìn chữ Hán, hay bị nhầm "1" -> "一", "0" -> "。": chỉ cho chọn chữ Latin, số và dấu câu.
"""
import logging
import os
import threading
import time
from typing import Dict, List

logger = logging.getLogger(__name__)

_BE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
THRESH, BOX_THRESH, UNCLIP = 0.2, 0.45, 1.4   # theo inference.yml của bản small
MIN_LINE_CONF = 0.5
MAX_REC_WIDTH = 3200
REC_BATCH = 6
FLIP_MARGIN = 1.05   # đọc ngược phải hơn hẳn mới xoay, tránh lật nhầm ảnh thẳng


def model_dir(root: str, kind: str) -> str:
    base = root if os.path.isabs(root) else os.path.join(_BE_ROOT, root)
    return os.path.join(base, f"PP-OCRv6_small_{kind}")


def is_installed(root: str) -> bool:
    files = [("det", "inference.onnx"), ("rec", "inference.onnx"), ("rec", "inference.yml")]
    return all(os.path.isfile(os.path.join(model_dir(root, k), f)) for k, f in files)


def allowed_char(ch: str) -> bool:
    """Chữ có thể in trên hóa đơn Việt: Latin (kể cả có dấu), số, dấu câu, ký hiệu tiền."""
    return all(ord(c) < 0x250 or 0x1E00 <= ord(c) <= 0x1EFF or c in "₫–—‘’“”•…€" for c in ch)


def _order(points):
    import numpy as np
    p = points[np.argsort(points[:, 0])]
    left, right = p[:2][np.argsort(p[:2, 1])], p[2:][np.argsort(p[2:, 1])]
    return np.array([left[0], right[0], right[1], left[1]], np.float32)


def join_rows(items: List) -> List[str]:
    """Ghép các khung cùng hàng ngang (tên hàng | SL | giá), bù độ nghiêng chung của phiếu. items: [(4 góc, chữ)]."""
    import numpy as np
    if not items:
        return []
    wide = [p for p, _ in items if np.linalg.norm(p[1] - p[0]) > 3 * np.linalg.norm(p[3] - p[0])]
    slope = float(np.median([(p[1][1] - p[0][1]) / max(1, p[1][0] - p[0][0]) for p in wide])) if wide else 0.0
    info = sorted((float(p[:, 1].mean() - slope * p[:, 0].mean()), float(np.linalg.norm(p[3] - p[0])), float(p[0][0]), t)
                  for p, t in items)
    rows: List[List] = []
    for box in info:
        y, h = box[0], box[1]
        if rows and abs(y - np.mean([r[0] for r in rows[-1]])) < 0.5 * min(h, rows[-1][-1][1]):
            rows[-1].append(box)
        else:
            rows.append([box])
    return [" ".join(r[3] for r in sorted(row, key=lambda r: r[2])) for row in rows]


class PPOcrEngine:
    def __init__(self, root: str, threads: int = 4):
        self.root, self.threads = root, threads
        self._lock = threading.Lock()
        self._ready = False

    def _load(self) -> None:
        from app.ai.ocr.engine import OcrUnavailableError
        if not is_installed(self.root):
            raise OcrUnavailableError(f"Chưa có model PP-OCRv6 trong {self.root}; chạy scripts/download_ocr_models.py")
        try:
            import cv2
            import numpy as np
            import onnxruntime as ort
            import yaml
        except ImportError as e:
            raise OcrUnavailableError(f"Thiếu gói OCR ({e.name}); cài requirements.txt") from e
        self.cv2, self.np = cv2, np
        options = ort.SessionOptions()
        options.intra_op_num_threads = self.threads
        try:
            self.det, self.rec = (
                ort.InferenceSession(os.path.join(model_dir(self.root, k), "inference.onnx"), options,
                                     providers=["CPUExecutionProvider"]) for k in ("det", "rec"))
            with open(os.path.join(model_dir(self.root, "rec"), "inference.yml"), encoding="utf-8") as f:
                chars = yaml.load(f, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))["PostProcess"]["character_dict"]
        except Exception as e:  # noqa: BLE001
            raise OcrUnavailableError(f"Không nạp được model PP-OCRv6: {str(e)[:200]}") from e
        every = [""] + [str(c) for c in chars] + [" "]
        self.keep = np.array([i for i, c in enumerate(every) if allowed_char(c)])
        self.chars = [every[i] for i in self.keep]   # chars[0] là ô trống của CTC
        self.mean = np.array([0.485, 0.456, 0.406], np.float32)
        self.std = np.array([0.229, 0.224, 0.225], np.float32)
        self._ready = True
        logger.info("[OCR] Đã nạp PP-OCRv6 small, %d luồng CPU", self.threads)

    def _detect(self, bgr) -> List:
        cv2, np = self.cv2, self.np
        h, w = bgr.shape[:2]
        nw, nh = (max(32, round(v / 32) * 32) for v in (w, h))
        x = (cv2.resize(bgr, (nw, nh)).astype(np.float32) / 255 - self.mean) / self.std
        prob = self.det.run(None, {"x": x.transpose(2, 0, 1)[None]})[0][0, 0]
        contours, _ = cv2.findContours((prob > THRESH).astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        boxes = []
        for c in contours:
            (cx, cy), (bw, bh), angle = cv2.minAreaRect(c)
            if min(bw, bh) < 3:
                continue
            x0, y0, cw, ch = cv2.boundingRect(c)
            mask = np.zeros((ch, cw), np.uint8)
            cv2.fillPoly(mask, [c - [x0, y0]], 1)
            if cv2.mean(prob[y0:y0 + ch, x0:x0 + cw], mask)[0] < BOX_THRESH:
                continue
            grow = bw * bh * UNCLIP / (bw + bh)
            p = cv2.boxPoints(((cx, cy), (bw + grow, bh + grow), angle)) * [w / nw, h / nh]
            boxes.append(_order(p.astype(np.float32)))
        return boxes

    def _crop(self, bgr, p):
        cv2, np = self.cv2, self.np
        w = max(1, int(max(np.linalg.norm(p[0] - p[1]), np.linalg.norm(p[3] - p[2]))))
        h = max(1, int(max(np.linalg.norm(p[0] - p[3]), np.linalg.norm(p[1] - p[2]))))
        m = cv2.getPerspectiveTransform(p, np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float32))
        crop = cv2.warpPerspective(bgr, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        return np.rot90(crop).copy() if h >= 1.5 * w else crop

    def _recognize(self, crops: List) -> List:
        cv2, np = self.cv2, self.np
        out = [("", 0.0)] * len(crops)
        order = sorted(range(len(crops)), key=lambda i: crops[i].shape[1] / crops[i].shape[0])
        for at in range(0, len(order), REC_BATCH):
            batch = order[at:at + REC_BATCH]
            widths = [min(MAX_REC_WIDTH, max(16, int(np.ceil(48 * crops[i].shape[1] / crops[i].shape[0])))) for i in batch]
            x = np.zeros((len(batch), 3, 48, max(320, max(widths))), np.float32)
            for k, (i, width) in enumerate(zip(batch, widths)):
                x[k, :, :, :width] = ((cv2.resize(crops[i], (width, 48)).astype(np.float32) / 255 - 0.5) / 0.5).transpose(2, 0, 1)
            y = self.rec.run(None, {"x": x})[0][:, :, self.keep]
            ids, conf = y.argmax(2), y.max(2)
            for k, i in enumerate(batch):
                seen = (ids[k] != 0) & np.concatenate([[True], ids[k][1:] != ids[k][:-1]])
                if seen.any():
                    out[i] = ("".join(self.chars[j] for j in ids[k][seen]), float(conf[k][seen].mean()))
        return out

    def _upright(self, bgr) -> tuple:
        """
        Xoay ảnh về đúng chiều rồi trả (ảnh, các khung chữ). Phiếu chụp ngang / lộn ngược nếu để nguyên sẽ đọc ra
        chữ rác mà độ tin cậy vẫn đủ lọt qua. Ngang: đa số khung chữ đứng dọc. Lộn ngược: đọc thử vài dòng dài
        nhất ở cả hai chiều, chiều nào tin cậy hơn thì chọn (ảnh thẳng chỉ tốn thêm một lượt đọc thử).
        """
        np = self.np
        boxes = self._detect(bgr)
        size = lambda p: (np.linalg.norm(p[1] - p[0]), np.linalg.norm(p[3] - p[0]))
        if boxes and sum(h >= 1.5 * w for w, h in map(size, boxes)) * 2 > len(boxes):
            bgr = np.rot90(bgr).copy()
            boxes = self._detect(bgr)
        longest = [self._crop(bgr, p) for p in sorted(boxes, key=lambda p: size(p)[0], reverse=True)[:REC_BATCH]]
        score = lambda crops: sum(c for _, c in self._recognize(crops))
        if longest and score([np.rot90(c, 2).copy() for c in longest]) > FLIP_MARGIN * score(longest):
            bgr = np.rot90(bgr, 2).copy()
            boxes = self._detect(bgr)
        return bgr, boxes

    def extract_text(self, image) -> Dict:
        """Ảnh PIL (cạnh dài đã thu về <= 1800) -> {"text", "confidence", "latency_ms", "n_tiles"}."""
        with self._lock:
            if not self._ready:
                self._load()
            start = time.perf_counter()
            bgr = self.cv2.cvtColor(self.np.asarray(image), self.cv2.COLOR_RGB2BGR)
            bgr, boxes = self._upright(bgr)
            read = self._recognize([self._crop(bgr, p) for p in boxes])
            kept = [(p, t.strip(), c) for p, (t, c) in zip(boxes, read) if t.strip() and c >= MIN_LINE_CONF]
            text = "\n".join(join_rows([(p, t) for p, t, _ in kept]))
        return {"text": text, "n_tiles": None,
                "confidence": round(sum(c for _, _, c in kept) / len(kept), 3) if kept else 0.0,
                "latency_ms": round((time.perf_counter() - start) * 1000, 1)}
