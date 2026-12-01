"""
Script bổ sung thông tin khu vực (Huế vs Tỉnh khác) và thông tin liên hệ người dùng vào:
  1. datasets/datalake_voice_labeled.csv (863 mẫu)
  2. datasets/datalake_voice_labeled_review.csv (863 mẫu)
  3. datasets/datalake_voice_labeled_863.xlsx (Excel chia sheet Tổng hợp / Huế / Tỉnh khác / Thống kê liên hệ)
  4. Toàn bộ các tệp JSON snapshot hiện có trong data_lake/ (raw, processed, feedback, dataset)
"""
import csv
import glob
import json
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app.configs.database import SessionLocal
from app.models.transaction_model import Transaction
from app.models.user_model import User
from app.models.voice_record_model import VoiceRecord
from app.services.data_lake_service import DataLakeService
from app.utils.region_helper import build_user_region_contact


def _extract_vid(raw_vid, dataset_id=None):
    if raw_vid and str(raw_vid).strip().isdigit():
        return int(str(raw_vid).strip())
    if dataset_id and str(dataset_id).startswith("DS-"):
        tail = str(dataset_id)[3:].strip()
        if tail.isdigit():
            return int(tail)
    return None


def main():
    db = SessionLocal()
    try:
        users = {u.user_id: u for u in db.query(User).all()}
        vrs = {v.voice_id: v for v in db.query(VoiceRecord).all()}
        txs = {t.transaction_id: t for t in db.query(Transaction).all()}
        registry = DataLakeService.load_training_registry()

        def resolve_meta_for_vid(vid: int, fallback_uid=None):
            vr = vrs.get(vid)
            tx = txs.get(vr.transaction_id) if (vr and vr.transaction_id) else None
            uid = (vr.user_id if vr else None) or (tx.user_id if tx else None) or fallback_uid
            user = users.get(int(uid)) if uid and int(uid) in users else None
            t_meta = DataLakeService.get_training_meta(vid, registry=registry)
            meta = build_user_region_contact(user, fallback_region=t_meta.get("labeled_region"))
            if not meta["user_id"] and uid:
                meta["user_id"] = int(uid)
            return meta

        # -----------------------------------------------------------------
        # 1. Cập nhật datasets/datalake_voice_labeled.csv (863 dòng)
        # -----------------------------------------------------------------
        labeled_csv = os.path.join(ROOT, "datasets", "datalake_voice_labeled.csv")
        labeled_rows = []
        if os.path.exists(labeled_csv):
            with open(labeled_csv, "r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                old_cols = list(reader.fieldnames or [])
                raw_rows = list(reader)

            extra_cols = [
                "user_id",
                "user_name",
                "user_phone",
                "user_email",
                "user_contact",
                "store_name",
                "region",
                "region_group",
            ]
            # Đặt ngay sau data_type để mở CSV/Excel nhìn thấy ngay Khu vực & Liên hệ
            base_without_extra = [c for c in old_cols if c not in extra_cols]
            if "data_type" in base_without_extra:
                idx = base_without_extra.index("data_type") + 1
                new_cols = base_without_extra[:idx] + extra_cols + base_without_extra[idx:]
            else:
                new_cols = extra_cols + base_without_extra

            for r in raw_rows:
                vid = _extract_vid(r.get("voice_record_id"), r.get("dataset_id"))
                meta = resolve_meta_for_vid(vid) if vid else build_user_region_contact(None)
                r["user_id"] = meta["user_id"] or ""
                r["user_name"] = meta["user_name"] or ""
                r["user_phone"] = meta["user_phone"] or ""
                r["user_email"] = meta["user_email"] or ""
                r["user_contact"] = meta["user_contact"] or ""
                r["store_name"] = meta["store_name"] or ""
                r["region"] = meta["region"] or ""
                r["region_group"] = meta["region_group_label"]
                labeled_rows.append(r)

            with open(labeled_csv, "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=new_cols)
                writer.writeheader()
                writer.writerows(labeled_rows)
            print(f"[1/4] Updated {labeled_csv}: {len(labeled_rows)} rows.")

        # -----------------------------------------------------------------
        # 2. Cập nhật datasets/datalake_voice_labeled_review.csv (863 dòng)
        # -----------------------------------------------------------------
        review_csv = os.path.join(ROOT, "datasets", "datalake_voice_labeled_review.csv")
        if os.path.exists(review_csv):
            with open(review_csv, "r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                old_r_cols = list(reader.fieldnames or [])
                rev_rows = list(reader)

            rev_extra = ["voice_record_id", "user_id", "user_name", "user_contact", "region", "region_group"]
            base_rev = [c for c in old_r_cols if c not in rev_extra]
            if "dataset_id" in base_rev:
                idx = base_rev.index("dataset_id") + 1
                new_r_cols = base_rev[:idx] + rev_extra + base_rev[idx:]
            else:
                new_r_cols = rev_extra + base_rev

            for r in rev_rows:
                vid = _extract_vid(r.get("voice_record_id"), r.get("dataset_id"))
                meta = resolve_meta_for_vid(vid) if vid else build_user_region_contact(None)
                r["voice_record_id"] = vid or ""
                r["user_id"] = meta["user_id"] or ""
                r["user_name"] = meta["user_name"] or ""
                r["user_contact"] = meta["user_contact"] or ""
                r["region"] = meta["region"] or ""
                r["region_group"] = meta["region_group_label"]

            with open(review_csv, "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=new_r_cols)
                writer.writeheader()
                writer.writerows(rev_rows)
            print(f"[2/4] Updated {review_csv}: {len(rev_rows)} rows.")

        # -----------------------------------------------------------------
        # 3. Xuất thêm file Excel 863 mẫu phân tách Huế vs Tỉnh khác + Liên hệ
        # -----------------------------------------------------------------
        if labeled_rows:
            xlsx_path = os.path.join(ROOT, "datasets", "datalake_voice_labeled_863.xlsx")
            wb = Workbook()
            wb.remove(wb.active)

            header_font = Font(bold=True, color="0F172A")
            header_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
            hue_fill = PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid")
            other_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
            link_font = Font(color="1D4ED8", underline="single")

            hue_rows = [r for r in labeled_rows if r.get("region_group") == "Huế"]
            other_rows = [r for r in labeled_rows if r.get("region_group") != "Huế"]

            # Sheet thống kê theo người dùng để liên hệ nhanh
            ws_sum = wb.create_sheet(title="Thong_Ke_Lien_He")
            sum_headers = [
                "User ID",
                "Họ tên",
                "Cửa hàng",
                "Số điện thoại",
                "Email",
                "Khu vực / Tỉnh thành",
                "Phân nhóm (Huế / Tỉnh khác)",
                "Số mẫu trong 863 Dataset",
            ]
            ws_sum.append(sum_headers)
            ws_sum.freeze_panes = "A2"
            for ci in range(1, len(sum_headers) + 1):
                c = ws_sum.cell(row=1, column=ci)
                c.font = header_font
                c.fill = header_fill
                ws_sum.column_dimensions[c.column_letter].width = 24

            per_user = Counter(int(r["user_id"]) for r in labeled_rows if str(r.get("user_id")).isdigit())
            for uid, cnt in per_user.most_common():
                u = users.get(uid)
                m = build_user_region_contact(u)
                ws_sum.append([
                    uid,
                    m["user_name"] or "",
                    m["store_name"] or "",
                    m["user_phone"] or "",
                    m["user_email"] or "",
                    m["region"] or "",
                    m["region_group_label"],
                    cnt,
                ])
                grp_cell = ws_sum.cell(row=ws_sum.max_row, column=7)
                grp_cell.fill = hue_fill if m["region_group"] == "HUE" else other_fill
            ws_sum.auto_filter.ref = ws_sum.dimensions

            sheets = [
                ("Tong_Hop_863", labeled_rows),
                (f"Khu_Vuc_Hue_{len(hue_rows)}", hue_rows),
                (f"Tinh_Khac_{len(other_rows)}", other_rows),
            ]
            col_widths = {
                "dataset_id": 12,
                "voice_record_id": 14,
                "data_type": 13,
                "user_id": 11,
                "user_name": 20,
                "user_phone": 15,
                "user_email": 26,
                "user_contact": 30,
                "store_name": 20,
                "region": 22,
                "region_group": 14,
                "audio_file": 22,
                "audio_source": 34,
                "transcript": 40,
                "labeled_transcript": 40,
                "final_transcript": 40,
                "intent": 18,
                "labeled_intent": 18,
                "final_intent": 18,
                "entities": 38,
            }

            for s_name, s_rows in sheets:
                ws = wb.create_sheet(title=s_name)
                ws.append(new_cols)
                ws.freeze_panes = "A2"
                for ci, cname in enumerate(new_cols, start=1):
                    c = ws.cell(row=1, column=ci)
                    c.font = header_font
                    c.fill = header_fill
                    c.alignment = Alignment(vertical="center")
                    ws.column_dimensions[c.column_letter].width = col_widths.get(cname, 16)

                rg_idx = new_cols.index("region_group") + 1
                as_idx = new_cols.index("audio_source") + 1 if "audio_source" in new_cols else None

                for r_idx, row in enumerate(s_rows, start=2):
                    ws.append([row.get(c, "") for c in new_cols])
                    rg_cell = ws.cell(row=r_idx, column=rg_idx)
                    rg_cell.fill = hue_fill if row.get("region_group") == "Huế" else other_fill
                    if as_idx:
                        as_val = row.get("audio_source", "")
                        if isinstance(as_val, str) and as_val.startswith(("http://", "https://")):
                            ac = ws.cell(row=r_idx, column=as_idx)
                            ac.hyperlink = as_val
                            ac.font = link_font
                if s_rows:
                    ws.auto_filter.ref = ws.dimensions

            wb.save(xlsx_path)
            print(
                f"[3/4] Generated {xlsx_path}: Total={len(labeled_rows)}, "
                f"Huế={len(hue_rows)}, Tỉnh khác={len(other_rows)}"
            )

        # -----------------------------------------------------------------
        # 4. Backfill các tệp JSON trong data_lake/ (raw, processed, feedback, dataset)
        # -----------------------------------------------------------------
        lake_base = DataLakeService.get_base_dir()
        updated_json = 0
        for zone in ("raw/voice", "processed/ai_result", "feedback/correction", "dataset"):
            pattern = os.path.join(lake_base, zone, "**", "*.json")
            for jpath in glob.glob(pattern, recursive=True):
                try:
                    with open(jpath, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if not isinstance(data, dict):
                        continue
                    vid = _extract_vid(data.get("voice_record_id"), data.get("dataset_id"))
                    fallback_uid = data.get("user_id")
                    if vid:
                        meta = resolve_meta_for_vid(vid, fallback_uid=fallback_uid)
                    elif fallback_uid and int(fallback_uid) in users:
                        meta = build_user_region_contact(users[int(fallback_uid)])
                    else:
                        continue

                    data["user_id"] = meta["user_id"]
                    data["user_name"] = meta["user_name"]
                    data["user_phone"] = meta["user_phone"]
                    data["user_email"] = meta["user_email"]
                    data["region"] = meta["region"]
                    data["region_group"] = meta["region_group"]

                    with open(jpath, "w", encoding="utf-8") as f:
                        json.dump(data, f, ensure_ascii=False, indent=2)
                    updated_json += 1
                except Exception as exc:
                    print(f"  [WARN] Skip {jpath}: {exc}")

        print(f"[4/4] Backfilled region & contact into {updated_json} Data Lake JSON files.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
